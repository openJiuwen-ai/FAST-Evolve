# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Unit tests for ``evotrias.evaluator``."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from evotrias.evaluator import BaseEvaluator, EvalResult, run_python_candidate


class _SimpleEval(BaseEvaluator):
    description = "Simple test evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        print("noisy debug line inside evaluate")
        value = run_python_candidate(artifact_ref, entrypoint="solve", timeout=10)
        return EvalResult.ok(
            fitness=float(value),
            metrics={"raw": value, "nan_metric": float("nan"), "inf_metric": float("inf")},
        )


class _ExtraArgsEval(BaseEvaluator):
    def add_extra_args(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--problem-id", required=True)
        parser.add_argument("--scale", type=float, default=1.0)

    def evaluate(self, artifact_ref: str) -> EvalResult:
        value = run_python_candidate(artifact_ref, entrypoint="solve", timeout=10)
        return EvalResult.ok(
            fitness=float(value) * self.extra_args.scale,
            metrics={"scaled": float(value) * self.extra_args.scale},
            misc={"problem_id": self.extra_args.problem_id},
        )


class _ConflictingArgsEval(BaseEvaluator):
    def add_extra_args(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument("--out", default="nope")

    def evaluate(self, artifact_ref: str) -> EvalResult:
        return EvalResult.ok(1.0)


class _CrashingEval(BaseEvaluator):
    def evaluate(self, artifact_ref: str) -> EvalResult:
        raise RuntimeError("boom in evaluator")


class _BadReturnEval(BaseEvaluator):
    def evaluate(self, artifact_ref: str) -> EvalResult:  # type: ignore[return-value]
        return {"fitness": 1.0}  # type: ignore[return-value]


class _ProfileEval(BaseEvaluator):
    def evaluate(self, artifact_ref: str) -> EvalResult:
        return EvalResult.ok(2.5, metrics={"score": 2.5}, profile={"track": "algo"})


def _write_candidate(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def test_eval_result_rejects_non_finite_or_bool_fitness():
    with pytest.raises(ValueError):
        EvalResult.ok(float("nan"))
    with pytest.raises(ValueError):
        EvalResult.ok(float("inf"))
    with pytest.raises(ValueError):
        EvalResult.ok(True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        EvalResult.ok("not-a-number")  # type: ignore[arg-type]


def test_success_contract_stdout_isolation_and_nan_cleaning(tmp_path: Path, capsys):
    candidate = _write_candidate(
        tmp_path / "solution.py",
        'def solve():\n    print("candidate noisy stdout")\n    return 3.5\n',
    )
    out = tmp_path / "nested" / "eval_result.json"

    exit_code = _SimpleEval().execute(
        ["--run-id", "run_1", "--task-id", "task_001", "--artifact-ref", str(candidate), "--out", str(out)]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.out.strip() == str(out)
    assert "candidate noisy stdout" in captured.err
    assert "noisy debug line inside evaluate" in captured.err

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "success"
    assert payload["artifact_ref"] == str(candidate)
    assert payload["fitness"] == pytest.approx(3.5)
    assert payload["metrics"]["validity"] == 1.0
    assert payload["metrics"]["eval_time"] >= 0.0
    assert payload["metrics"]["raw"] == pytest.approx(3.5)
    assert payload["metrics"]["nan_metric"] is None
    assert payload["metrics"]["inf_metric"] is None
    assert "profile" not in payload
    assert payload["misc"]["run_id"] == "run_1"
    assert payload["misc"]["task_id"] == "task_001"
    assert payload["misc"]["timestamp"].endswith("+00:00")


def test_optional_profile_is_emitted_only_when_requested(tmp_path: Path):
    candidate = _write_candidate(tmp_path / "solution.py", "def solve():\n    return 1\n")
    out = tmp_path / "eval_result.json"

    exit_code = _ProfileEval().execute(
        ["--run-id", "r", "--task-id", "t", "--artifact-ref", str(candidate), "--out", str(out)]
    )

    assert exit_code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["profile"] == {"track": "algo"}


def test_missing_artifact_writes_failure_json_and_exits_one(tmp_path: Path, capsys):
    missing = tmp_path / "does_not_exist.py"
    out = tmp_path / "eval_result.json"

    exit_code = _SimpleEval().execute(
        ["--run-id", "run_1", "--task-id", "task_002", "--artifact-ref", str(missing), "--out", str(out)]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert "Artifact not found" in captured.out

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "failure"
    assert payload["fitness"] is None
    assert payload["metrics"]["validity"] == 0.0
    assert "Artifact not found" in payload["misc"]["error"]


def test_unhandled_exception_writes_failure_json_with_traceback(tmp_path: Path, capsys):
    candidate = _write_candidate(tmp_path / "solution.py", "def solve():\n    return 1\n")
    out = tmp_path / "eval_result.json"

    exit_code = _CrashingEval().execute(
        ["--run-id", "run_1", "--task-id", "task_003", "--artifact-ref", str(candidate), "--out", str(out)]
    )

    assert exit_code == 1
    assert "boom in evaluator" in capsys.readouterr().out
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "failure"
    assert payload["fitness"] is None
    assert payload["misc"]["error"] == "boom in evaluator"
    assert "RuntimeError: boom in evaluator" in payload["misc"]["traceback"]


def test_candidate_exception_keeps_error_single_line_and_preserves_candidate_traceback(tmp_path: Path, capsys):
    candidate = _write_candidate(
        tmp_path / "broken.py",
        'def solve():\n    raise ValueError("bad candidate state")\n',
    )
    out = tmp_path / "eval_result.json"

    exit_code = _SimpleEval().execute(
        ["--run-id", "run_1", "--task-id", "task_004", "--artifact-ref", str(candidate), "--out", str(out)]
    )

    assert exit_code == 1
    assert capsys.readouterr().out.strip() == "bad candidate state"
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "failure"
    assert payload["fitness"] is None
    assert payload["misc"]["error"] == "bad candidate state"
    assert "\n" not in payload["misc"]["error"]
    assert "ValueError: bad candidate state" in payload["misc"]["traceback"]


def test_non_eval_result_return_is_converted_to_failure(tmp_path: Path):
    candidate = _write_candidate(tmp_path / "solution.py", "x = 1\n")
    out = tmp_path / "eval_result.json"

    exit_code = _BadReturnEval().execute(
        ["--run-id", "r", "--task-id", "t", "--artifact-ref", str(candidate), "--out", str(out)]
    )

    assert exit_code == 1
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "failure"
    assert payload["fitness"] is None
    assert "EvalResult" in payload["misc"]["error"]


def test_extra_args_and_reserved_flag_collision(tmp_path: Path):
    candidate = _write_candidate(tmp_path / "solution.py", "def solve():\n    return 4.0\n")
    out = tmp_path / "eval_result.json"

    exit_code = _ExtraArgsEval().execute(
        [
            "--run-id",
            "r",
            "--task-id",
            "t",
            "--artifact-ref",
            str(candidate),
            "--out",
            str(out),
            "--problem-id",
            "101",
            "--scale",
            "2.5",
        ]
    )

    assert exit_code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["fitness"] == pytest.approx(10.0)
    assert payload["misc"]["problem_id"] == "101"

    with pytest.raises(argparse.ArgumentError, match="--out"):
        _ConflictingArgsEval().execute(
            ["--run-id", "r", "--task-id", "t", "--artifact-ref", str(candidate), "--out", str(out)]
        )


def test_standard_four_args_are_all_required(tmp_path: Path):
    candidate = _write_candidate(tmp_path / "solution.py", "def solve():\n    return 1\n")
    with pytest.raises(SystemExit) as exc:
        _SimpleEval().execute(["--run-id", "r", "--task-id", "t", "--artifact-ref", str(candidate)])
    assert exc.value.code == 2


def test_run_python_candidate_enforces_hard_subprocess_timeout(tmp_path: Path):
    candidate = _write_candidate(
        tmp_path / "infinite.py",
        "import time\ndef solve():\n    while True:\n        time.sleep(0.2)\n",
    )
    started = time.perf_counter()
    with pytest.raises(TimeoutError, match="timed out"):
        run_python_candidate(candidate, entrypoint="solve", timeout=1.0)
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0


def test_run_python_candidate_passes_args_kwargs_extra_sys_paths_and_env(tmp_path: Path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "helper_mod.py").write_text("OFFSET = 7\n", encoding="utf-8")
    candidate = _write_candidate(
        tmp_path / "Users" / "unicode_dir" / "solution.py",
        (
            "import os\n"
            "import helper_mod\n"
            "def solve(x, bonus=0):\n"
            '    scale = int(os.environ["CANDIDATE_SCALE"])\n'
            "    return (x + helper_mod.OFFSET + bonus) * scale\n"
        ),
    )

    val = run_python_candidate(
        candidate,
        entrypoint="solve",
        timeout=30.0,
        args=(3,),
        kwargs={"bonus": 5},
        extra_sys_paths=[assets],
        env={"CANDIDATE_SCALE": "2"},
    )
    assert val == 30
    assert "CANDIDATE_SCALE" not in os.environ


def _pid_alive(pid: int) -> bool:
    """Whether a process is still executing (a Linux zombie counts as terminated)."""
    if os.name == "nt":
        result = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH", "/FO", "CSV"],
            capture_output=True,
            check=False,
        )
        output = (result.stdout or b"").decode("utf-8", errors="replace")
        return f'"{pid}"' in output
    stat_file = Path(f"/proc/{pid}/stat")
    if stat_file.is_file():
        try:
            # comm may contain spaces/parentheses, so parse after the last ') '.
            state = stat_file.read_text(encoding="ascii").rsplit(") ", 1)[1].split()[0]
            return state != "Z"
        except (OSError, IndexError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_until_exit(pid: int, budget: float = 2.0) -> bool:
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline and _pid_alive(pid):
        time.sleep(0.05)
    return not _pid_alive(pid)


def _read_pid_file(pid_file: Path, budget: float = 5.0) -> int:
    """Read the pid the candidate writes, tolerating the write/read race.

    The candidate writes the file after spawning the grandchild, so a timeout
    shorter than that handshake can return before the write happened; polling
    keeps the assertion about the kill, not about file visibility.
    """
    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        if pid_file.is_file():
            text = pid_file.read_text(encoding="utf-8").strip()
            if text:
                return int(text)
        time.sleep(0.05)
    raise AssertionError(f"candidate never wrote {pid_file}")


def test_run_python_candidate_timeout_kills_descendants(tmp_path: Path):
    """A live candidate plus its ``subprocess`` descendant die together on timeout.

    The grandchild inherits the runner's stdout/stderr, so the direct child alone
    dying would leave ``communicate()`` blocked; the threshold below separates
    "process group killed" (~1s) from "only the 5s reap bound returned" (~6s).
    """
    pid_file = tmp_path / "grandchild.pid"
    candidate = _write_candidate(
        tmp_path / "spawner.py",
        "import os, subprocess, sys, time\n"
        "def solve():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    with open(os.environ['GRANDCHILD_PID_FILE'], 'w', encoding='utf-8') as fh:\n"
        "        fh.write(str(child.pid))\n"
        "    time.sleep(30)\n",
    )

    started = time.perf_counter()
    with pytest.raises(TimeoutError, match="timed out"):
        run_python_candidate(
            candidate,
            entrypoint="solve",
            timeout=1.0,
            env={"GRANDCHILD_PID_FILE": str(pid_file)},
        )
    elapsed = time.perf_counter() - started
    assert elapsed < 3.5, f"descendant kill did not work; reap fallback takes ~6s (elapsed={elapsed:.2f})"

    grandchild_pid = _read_pid_file(pid_file)
    assert _wait_until_exit(grandchild_pid), f"descendant {grandchild_pid} still alive"


@pytest.mark.skipif(
    os.name == "nt",
    reason="Windows has no group kill once the direct child is gone; Job Objects are the follow-up fix",
)
def test_run_python_candidate_timeout_kills_descendants_after_child_exit(tmp_path: Path):
    """The group kill also reaches descendants whose parent already exited."""
    pid_file = tmp_path / "orphan_grandchild.pid"
    candidate = _write_candidate(
        tmp_path / "orphan_spawner.py",
        "import os, subprocess, sys\n"
        "def solve():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    with open(os.environ['GRANDCHILD_PID_FILE'], 'w', encoding='utf-8') as fh:\n"
        "        fh.write(str(child.pid))\n"
        "    return 0\n",
    )

    with pytest.raises(TimeoutError, match="timed out"):
        run_python_candidate(
            candidate,
            entrypoint="solve",
            timeout=1.0,
            env={"GRANDCHILD_PID_FILE": str(pid_file)},
        )

    grandchild_pid = _read_pid_file(pid_file)
    assert _wait_until_exit(grandchild_pid), f"orphaned descendant {grandchild_pid} still alive"


def test_terminate_is_bounded_and_kills_the_tree(tmp_path: Path):
    """``_terminate`` must stay bounded and kill descendants on the interruption path.

    ``KeyboardInterrupt`` cannot be injected into ``communicate()`` portably from
    a test, so this exercises the cleanup helper the interruption branch calls
    with the same live-tree setup.
    """
    from evotrias.evaluator.base import _popen_isolation_kwargs, _terminate

    pid_file = tmp_path / "interrupt_grandchild.pid"
    candidate = _write_candidate(
        tmp_path / "interrupt_spawner.py",
        "import os, subprocess, sys, time\n"
        "def solve():\n"
        "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
        "    with open(os.environ['GRANDCHILD_PID_FILE'], 'w', encoding='utf-8') as fh:\n"
        "        fh.write(str(child.pid))\n"
        "    time.sleep(30)\n",
    )
    bootstrap = (
        "import importlib.util, sys\n"
        f"spec = importlib.util.spec_from_file_location('cand', {str(candidate)!r})\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "mod.solve()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", bootstrap],
        **_popen_isolation_kwargs(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={**os.environ, "GRANDCHILD_PID_FILE": str(pid_file)},
    )
    grandchild_pid = _read_pid_file(pid_file)

    started = time.perf_counter()
    _terminate(process)
    elapsed = time.perf_counter() - started

    assert elapsed < 3.5, f"interruption cleanup is not bounded (elapsed={elapsed:.2f})"
    assert process.returncode is not None, "direct child was not reaped"
    assert _wait_until_exit(grandchild_pid), f"descendant {grandchild_pid} survived the interruption cleanup"


def test_run_python_candidate_supports_dataclasses_with_postponed_annotations(tmp_path: Path):
    candidate = _write_candidate(
        tmp_path / "dataclass_candidate.py",
        (
            "from __future__ import annotations\n"
            "from dataclasses import dataclass\n"
            "@dataclass\n"
            "class Item:\n"
            "    value: int\n"
            "def solve():\n"
            "    return Item(42).value\n"
        ),
    )
    assert run_python_candidate(candidate, entrypoint="solve", timeout=30.0) == 42
