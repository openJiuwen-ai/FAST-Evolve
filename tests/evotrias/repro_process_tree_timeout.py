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
``--mode legacy``      pre-fix cleanup: ``process.kill()`` + unbounded ``communicate()``.
``--mode current``     this PR: the *production* helpers (``_popen_isolation_kwargs``
                       and ``_terminate`` imported from
                       ``evotrias.evaluator.base``), so the numbers and the
                       behaviour cannot drift from the shipped code.

Each run happens in a worker process guarded by a 40s watchdog; a run that does
not finish in time is reported as ``"hung": true`` instead of blocking the
caller.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "evo_trias"))

from evotrias.evaluator.base import _popen_isolation_kwargs, _terminate  # noqa: E402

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


def _legacy_cleanup(process: subprocess.Popen) -> None:
    """The pre-fix cleanup, kept verbatim: kill the child, then drain without a bound.

    This is the only place where a copy of the old logic is justified — the
    production code no longer contains it, and the point of the script is to
    measure it as the before side of the comparison.
    """
    process.kill()
    process.communicate()


def _run_worker(scenario: str, mode: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        program, pid_file = _write_candidate(root, scenario)
        popen_kwargs: dict = {"stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
        if mode == "current":
            popen_kwargs.update(_popen_isolation_kwargs())

        started = time.perf_counter()
        process = subprocess.Popen([sys.executable, "-c", _runner(program)], **popen_kwargs)
        timed_out = False
        try:
            process.communicate(timeout=1.0)
        except subprocess.TimeoutExpired:
            timed_out = True
            if mode == "legacy":
                _legacy_cleanup(process)
            else:
                _terminate(process)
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

    report = {"scenario": args.scenario, "mode": args.mode}
    try:
        completed = subprocess.run(
            [sys.executable, __file__, "--scenario", args.scenario, "--mode", args.mode, "--worker"],
            capture_output=True,
            timeout=args.watchdog,
            check=False,
        )
    except subprocess.TimeoutExpired:
        report.update(hung=True, elapsed=round(args.watchdog, 2))
        print(json.dumps(report, ensure_ascii=False))
        return 0

    if completed.returncode != 0:
        report.update(hung=False, error=completed.stderr.decode("utf-8", "replace")[-400:])
    else:
        report.update(json.loads(completed.stdout.decode("utf-8", "replace").strip().splitlines()[-1]))
        report["hung"] = False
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

