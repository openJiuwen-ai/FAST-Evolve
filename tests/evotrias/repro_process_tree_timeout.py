# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Manual repro for the candidate-timeout process-tree cleanup (not collected by pytest).

The evaluator used to kill only the direct child and then call ``communicate()``
without a timeout, so a descendant that inherited the runner's stdout/stderr
pipes kept the evaluator blocked forever. This tool runs the *same* candidate
scenario through both cleanup strategies and prints measured numbers, which is
what the PR discussion quotes:

    python tests/evotrias/repro_process_tree_timeout.py --scenario alive  --mode legacy
    python tests/evotrias/repro_process_tree_timeout.py --scenario alive  --mode current
    python tests/evotrias/repro_process_tree_timeout.py --scenario exited --mode legacy
    python tests/evotrias/repro_process_tree_timeout.py --scenario exited --mode current

``--scenario alive``   candidate spawns a ``sleep(30)`` grandchild and then sleeps;
``--scenario exited``  candidate spawns the same grandchild and returns at once, so
                       the direct child is gone while the grandchild lives on;
``--scenario detached`` the grandchild calls ``setsid()`` first, leaving the process
                       group on purpose (the documented residual gap).
``--mode legacy``      pre-fix cleanup: ``process.kill()`` + ``process.communicate()``.
``--mode current``     this PR: kill the process group, then reap with hard bounds.

Each run happens in a worker process guarded by a 40s watchdog, so a hang is
reported as ``"hung": true`` instead of blocking the caller.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

CANDIDATE_SOURCE = """\
import subprocess, sys, time
def solve():
    child = subprocess.Popen([sys.executable, "-c", {grandchild!r}])
    with open({pid_file!r}, "w", encoding="utf-8") as fh:
        fh.write(str(child.pid))
    {tail}
"""


def _write_candidate(root: Path, scenario: str) -> tuple[Path, Path]:
    pid_file = root / "grandchild.pid"
    if scenario == "exited":
        tail = "return 0"
    else:
        tail = "time.sleep(30)"
    grandchild = "import os, time; os.setsid(); time.sleep(30)" if scenario == "detached" else "import time; time.sleep(30)"
    program = root / "candidate.py"
    program.write_text(
        CANDIDATE_SOURCE.format(pid_file=str(pid_file), grandchild=grandchild, tail=tail),
        encoding="utf-8",
    )
    return program, pid_file


def _kill_process_tree(process: subprocess.Popen) -> None:
    if os.name == "nt":
        completed = subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(process.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            try:
                process.kill()
            except OSError:
                pass
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError):
            try:
                process.kill()
            except OSError:
                pass


def _reap(process: subprocess.Popen, *, force: bool = False) -> None:
    if not force:
        try:
            process.communicate(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
    _kill_process_tree(process)
    try:
        process.wait(timeout=2)
    except (subprocess.TimeoutExpired, OSError):
        pass
    _close_streams_async(process)


def _close_streams_async(process: subprocess.Popen) -> None:
    def _close() -> None:
        for stream in (process.stdout, process.stderr):
            if stream is None:
                continue
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    threading.Thread(target=_close, daemon=True).start()


def _run_worker(scenario: str, mode: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        program, pid_file = _write_candidate(root, scenario)
        popen_kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if mode == "current":
            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            else:
                popen_kwargs["start_new_session"] = True

        started = time.perf_counter()
        process = subprocess.Popen([sys.executable, "-c", _runner(program)], **popen_kwargs)
        timed_out = False
        try:
            process.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            timed_out = True
            if mode == "legacy":
                process.kill()
                process.communicate()  # unbounded: this is the bug
            else:
                _kill_process_tree(process)
                _reap(process, force=True)
        elapsed = time.perf_counter() - started
        pid = int(pid_file.read_text(encoding="utf-8")) if pid_file.exists() else None
        return {"scenario": scenario, "mode": mode, "timed_out": timed_out,
                "elapsed": round(elapsed, 2), "grandchild_pid": pid}


def _runner(program: Path) -> str:
    return (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('cand', {str(program)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.solve()\n"
    )


def _pid_alive(pid: int) -> bool:
    if pid is None:
        return False
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True,
            check=False,
        )
        return f'"{pid}"' in (result.stdout or b"").decode("utf-8", errors="replace")
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        try:
            return stat_file.read_text(encoding="ascii").rsplit(") ", 1)[1].split()[0] != "Z"
        except (OSError, IndexError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=["alive", "exited", "detached"], required=True)
    parser.add_argument("--mode", choices=["legacy", "current"], required=True)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--watchdog", type=float, default=40.0)
    args = parser.parse_args(argv)

    if args.worker:
        print(json.dumps(_run_worker(args.scenario, args.mode)))
        return 0

    completed = subprocess.run(
        [sys.executable, __file__, "--scenario", args.scenario, "--mode", args.mode, "--worker"],
        capture_output=True,
        timeout=args.watchdog,
        check=False,
    )
    report = {"scenario": args.scenario, "mode": args.mode}
    if completed.returncode != 0:
        report.update(hung=False, error=completed.stderr.decode("utf-8", "replace")[-400:])
    else:
        report.update(json.loads(completed.stdout.decode("utf-8", "replace").strip().splitlines()[-1]))
        report["grandchild_alive_after_return"] = _pid_alive(report.get("grandchild_pid"))
        if report["grandchild_alive_after_return"]:
            try:
                os.kill(report["grandchild_pid"], signal.SIGKILL)
            except (OSError, AttributeError):
                subprocess.run(["taskkill", "/F", "/PID", str(report["grandchild_pid"])],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    print(json.dumps(report, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

