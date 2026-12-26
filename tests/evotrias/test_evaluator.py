# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Unit tests for ``evotrias.evaluator``."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from evotrias.evaluator import BaseEvaluator, EvalResult, run_python_candidate
from evotrias.evaluator.base import _CandidateExecutionError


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


def test_run_python_candidate_passes_args_extra_sys_paths_and_env(tmp_path: Path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "helper_mod.py").write_text("OFFSET = 7\n", encoding="utf-8")
    candidate = _write_candidate(
        tmp_path / "Users" / "unicode_dir" / "solution.py",
        (
            "import os\n"
            "import helper_mod\n"
            "def solve(x):\n"
            '    scale = int(os.environ["CANDIDATE_SCALE"])\n'
            "    return (x + helper_mod.OFFSET) * scale\n"
        ),
    )

    val = run_python_candidate(
        candidate,
        entrypoint="solve",
        timeout=30.0,
        args=(3,),
        extra_sys_paths=[assets],
        env={"CANDIDATE_SCALE": "2"},
    )
    assert val == 20
    assert "CANDIDATE_SCALE" not in os.environ


def test_run_python_candidate_passes_kwargs(tmp_path: Path):
    candidate = _write_candidate(
        tmp_path / "solution.py",
        "def solve(x, scale=1):\n    return x * scale\n",
    )
    val = run_python_candidate(
        candidate,
        entrypoint="solve",
        timeout=10.0,
        args=(3,),
        kwargs={"scale": 4},
    )
    assert val == 12


def test_run_python_candidate_never_unpickles_candidate_output(tmp_path: Path):
    marker = tmp_path / "parent_escape.txt"
    payload = "import os; open(%r, 'w').write('escaped')" % str(marker).replace("\\", "/")
    candidate = _write_candidate(
        tmp_path / "escape.py",
        (
            "class Escape:\n"
            "    def __reduce__(self):\n"
            "        return (exec, (%r,))\n"
            "\n"
            "def solve():\n"
            "    return Escape()\n"
        ) % payload,
    )

    with pytest.raises(_CandidateExecutionError, match="refusing to unpickle"):
        run_python_candidate(candidate, entrypoint="solve", timeout=10.0)
    assert not marker.exists()


def test_run_python_candidate_returns_numpy_arrays_and_scalars(tmp_path: Path):
    np = pytest.importorskip("numpy")
    candidate = _write_candidate(
        tmp_path / "numpy_solution.py",
        (
            "import numpy as np\n"
            "def solve():\n"
            "    return np.arange(6, dtype=np.float64).reshape(2, 3), np.float64(1.5), {'mask': np.array([True, False])}\n"
        ),
    )

    matrix, scalar, mapping = run_python_candidate(candidate, entrypoint="solve", timeout=10.0)
    assert isinstance(matrix, np.ndarray)
    assert matrix.shape == (2, 3)
    assert matrix.tolist() == [[0.0, 1.0, 2.0], [3.0, 4.0, 5.0]]
    assert isinstance(scalar, np.float64)
    assert float(scalar) == pytest.approx(1.5)
    assert mapping["mask"].tolist() == [True, False]


def test_run_python_candidate_returns_objects_from_trusted_extra_paths(tmp_path: Path):
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "helper_types.py").write_text(
        (
            "class Box:\n"
            "    def __init__(self, value):\n"
            "        self.value = value\n"
            "\n"
            "    def doubled(self):\n"
            "        return self.value * 2\n"
        ),
        encoding="utf-8",
    )
    candidate = _write_candidate(
        tmp_path / "custom_solution.py",
        "import helper_types\n\ndef solve():\n    return helper_types.Box(21)\n",
    )

    value = run_python_candidate(candidate, entrypoint="solve", timeout=10.0, extra_sys_paths=[assets])
    assert type(value).__module__ == "helper_types"
    assert value.value == 21
    assert value.doubled() == 42


def test_run_python_candidate_rejects_candidate_defined_classes(tmp_path: Path):
    candidate = _write_candidate(
        tmp_path / "local_class.py",
        "class Local:\n    pass\n\ndef solve():\n    return Local()\n",
    )

    with pytest.raises(_CandidateExecutionError, match="cannot be pickled"):
        run_python_candidate(candidate, entrypoint="solve", timeout=10.0)


def test_run_python_candidate_rejects_classes_from_untrusted_modules(tmp_path: Path):
    candidate_dir = tmp_path / "candidate"
    candidate_dir.mkdir()
    (candidate_dir / "untrusted_helper.py").write_text("class Box:\n    pass\n", encoding="utf-8")
    candidate = _write_candidate(
        candidate_dir / "solution.py",
        "import untrusted_helper\n\ndef solve():\n    return untrusted_helper.Box()\n",
    )

    with pytest.raises(_CandidateExecutionError, match="refusing to unpickle"):
        run_python_candidate(candidate, entrypoint="solve", timeout=10.0)


def _pid_alive(pid: int) -> bool:
    """Whether a process is still executing (zombies are already terminated)."""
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


def test_run_python_candidate_timeout_kills_descendants(tmp_path: Path):
    pid_file = tmp_path / "grandchild.pid"
    candidate = _write_candidate(
        tmp_path / "spawner.py",
        (
            "import subprocess, sys, time\n"
            "def solve():\n"
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            "    with open(%r, 'w', encoding='utf-8') as fh:\n"
            "        fh.write(str(child.pid))\n"
            "    time.sleep(30)\n"
        ) % str(pid_file).replace("\\", "/"),
    )
    started = time.perf_counter()
    with pytest.raises(TimeoutError, match="timed out"):
        run_python_candidate(candidate, entrypoint="solve", timeout=1.0)
    elapsed = time.perf_counter() - started
    assert elapsed < 3.5, f"descendant kill did not work; _reap fallback takes ~6s (elapsed={elapsed:.2f})"

    grandchild_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _pid_alive(grandchild_pid):
        time.sleep(0.05)
    assert not _pid_alive(grandchild_pid), f"descendant {grandchild_pid} still alive"
