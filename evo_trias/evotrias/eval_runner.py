# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Standardized base evaluator and subprocess candidate runner for EvoTrias benchmarks.

This module uses the Python standard library only so benchmark skills can depend
on ``evotrias.eval_runner`` without pulling in extra runtime packages.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import pickle
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

STANDARD_ARG_FLAGS = frozenset({"--run-id", "--task-id", "--artifact-ref", "--out"})
STANDARD_ARG_DESTS = frozenset({"run_id", "task_id", "artifact_ref", "out"})
DEADLINE_ENV_VAR = "EVOTRIAS_EVAL_DEADLINE_EPOCH"


def _json_safe(value: Any) -> Any:
    """Recursively normalize values for strict JSON (NaN/Inf -> None)."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    # Support numpy scalars/arrays or custom numeric types without importing numpy.
    if hasattr(value, "item") and callable(value.item):
        try:
            return _json_safe(value.item())
        except Exception:
            pass
    if hasattr(value, "tolist") and callable(value.tolist):
        try:
            return _json_safe(value.tolist())
        except Exception:
            pass
    return str(value)


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class EvalResult:
    """Normalized outcome returned by ``BaseEvaluator.evaluate``."""

    status: str
    fitness: float | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    misc: dict[str, Any] = field(default_factory=dict)
    profile: dict[str, Any] | None = None

    @classmethod
    def ok(
        cls,
        fitness: float,
        *,
        metrics: Mapping[str, Any] | None = None,
        profile: Mapping[str, Any] | None = None,
        misc: Mapping[str, Any] | None = None,
    ) -> EvalResult:
        """Create a successful evaluation result with a finite maximization fitness."""
        if isinstance(fitness, bool):
            raise ValueError(f"fitness must be numeric, not bool (got {fitness!r})")
        try:
            numeric = float(fitness)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"fitness must be numeric, got {fitness!r}") from exc
        if not math.isfinite(numeric):
            raise ValueError(f"fitness must be finite, got {fitness!r}")
        return cls(
            status="success",
            fitness=numeric,
            metrics=dict(metrics) if metrics else {},
            misc=dict(misc) if misc else {},
            profile=dict(profile) if profile is not None else None,
        )

    @classmethod
    def fail(
        cls,
        error: str,
        *,
        traceback_text: str | None = None,
        metrics: Mapping[str, Any] | None = None,
        profile: Mapping[str, Any] | None = None,
        misc: Mapping[str, Any] | None = None,
    ) -> EvalResult:
        """Create a failed evaluation result with ``fitness=None``."""
        merged_misc = dict(misc) if misc else {}
        merged_misc["error"] = str(error) or "Unknown evaluation failure"
        if traceback_text:
            merged_misc["traceback"] = str(traceback_text)
        return cls(
            status="failure",
            fitness=None,
            metrics=dict(metrics) if metrics else {},
            misc=merged_misc,
            profile=dict(profile) if profile is not None else None,
        )

    @property
    def is_success(self) -> bool:
        return self.status == "success" and self.fitness is not None and math.isfinite(self.fitness)


class _CandidateExecutionError(RuntimeError):
    """Internal error carrying a candidate subprocess's message and traceback separately."""

    def __init__(self, message: str, candidate_traceback: str | None = None) -> None:
        super().__init__(message)
        self.candidate_traceback = candidate_traceback


def run_python_candidate(
    artifact_ref: str | os.PathLike[str],
    entrypoint: str,
    *,
    timeout: float,
    args: Sequence[Any] = (),
    kwargs: Mapping[str, Any] | None = None,
    extra_sys_paths: Iterable[str | os.PathLike[str]] = (),
    env: Mapping[str, str] | None = None,
    deadline_margin: float = 0.0,
) -> Any:
    """Run ``entrypoint`` from a candidate Python file inside an isolated subprocess.

    Candidate stdout is redirected to stderr so debug prints never pollute the
    evaluator's stdout contract. Paths are passed via ``repr()`` literals so
    Windows backslashes are always escaped safely.
    """
    if timeout <= 0:
        raise ValueError(f"timeout must be positive, got {timeout!r}")

    program_abs = os.path.abspath(os.fspath(artifact_ref))
    sys_paths = [os.path.dirname(program_abs)]
    for extra in extra_sys_paths:
        sys_paths.append(os.path.abspath(os.fspath(extra)))

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", encoding="utf-8", delete=False) as temp_file:
        script_path = temp_file.name
        input_path = f"{script_path}.in.pkl"
        output_path = f"{script_path}.out.pkl"

        runner_code = textwrap.dedent(f"""\
            import importlib.util
            import pickle
            import sys
            import traceback

            PROGRAM_PATH = {program_abs!r}
            ENTRYPOINT = {entrypoint!r}
            SYS_PATHS = {sys_paths!r}
            INPUT_PATH = {input_path!r}
            OUTPUT_PATH = {output_path!r}

            sys.stdout = sys.stderr
            for _p in reversed(SYS_PATHS):
                if _p and _p not in sys.path:
                    sys.path.insert(0, _p)

            try:
                with open(INPUT_PATH, "rb") as _fh:
                    _args, _kwargs = pickle.load(_fh)
                _spec = importlib.util.spec_from_file_location("candidate_program", PROGRAM_PATH)
                if _spec is None or _spec.loader is None:
                    raise RuntimeError(f"Unable to load candidate module from {{PROGRAM_PATH}}")
                _module = importlib.util.module_from_spec(_spec)
                _spec.loader.exec_module(_module)
                if not hasattr(_module, ENTRYPOINT):
                    raise AttributeError(f"Candidate program does not define {{ENTRYPOINT!r}}")
                _fn = getattr(_module, ENTRYPOINT)
                _value = _fn(*_args, **_kwargs)
                with open(OUTPUT_PATH, "wb") as _fh:
                    pickle.dump({{"ok": True, "value": _value}}, _fh)
            except Exception as _exc:
                with open(OUTPUT_PATH, "wb") as _fh:
                    pickle.dump({{"ok": False, "error": str(_exc), "traceback": traceback.format_exc()}}, _fh)
            """)
        temp_file.write(runner_code)

    child_env = dict(os.environ)
    safe_margin = min(max(float(deadline_margin), 0.0), max(0.0, float(timeout) * 0.25))
    child_env[DEADLINE_ENV_VAR] = str(time.time() + max(0.0, float(timeout) - safe_margin))
    if env:
        child_env.update({str(k): str(v) for k, v in env.items()})

    try:
        with open(input_path, "wb") as fh:
            pickle.dump((tuple(args), dict(kwargs or {})), fh)

        process = subprocess.Popen(
            [sys.executable, script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=child_env,
        )
        try:
            stdout_bytes, stderr_bytes = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise TimeoutError(f"Execution timed out after {timeout:g} seconds") from exc

        if stderr_bytes:
            sys.stderr.write(stderr_bytes.decode("utf-8", errors="replace"))
        if stdout_bytes:
            sys.stderr.write(stdout_bytes.decode("utf-8", errors="replace"))

        if os.path.exists(output_path):
            with open(output_path, "rb") as fh:
                payload = pickle.load(fh)
            if payload.get("ok"):
                return payload["value"]
            err_msg = payload.get("error") or "Candidate execution failed"
            tb_text = payload.get("traceback")
            raise _CandidateExecutionError(err_msg, candidate_traceback=tb_text)

        if process.returncode != 0:
            err_text = stderr_bytes.decode("utf-8", errors="replace").strip()[-2000:]
            raise RuntimeError(err_text or f"Candidate subprocess exited with code {process.returncode}")

        raise RuntimeError("Candidate subprocess exited without writing a result")
    finally:
        for path in (script_path, input_path, output_path):
            if os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass


class BaseEvaluator(ABC):
    """Template-method base class enforcing EvoTrias's evaluator CLI & JSON contract.

    Subclasses implement ``evaluate(self, artifact_ref) -> EvalResult`` and, when
    the benchmark requires extra dynamic options, override ``add_extra_args(parser)``.
    Invoke ``MyEvaluator().run()`` under ``if __name__ == "__main__":``.
    """

    description: str = "EvoTrias Benchmark Evaluator"

    def __init__(self) -> None:
        self.run_id: str = ""
        self.task_id: str = ""
        self.artifact_ref: str = ""
        self.out_path: str = ""
        self.extra_args: argparse.Namespace = argparse.Namespace()

    @abstractmethod
    def evaluate(self, artifact_ref: str) -> EvalResult:
        """Evaluate one candidate artifact and return an ``EvalResult``."""

    def add_extra_args(self, parser: argparse.ArgumentParser) -> None:
        """Register optional benchmark-specific CLI arguments.

        Registered flags must not collide with the 4 standard reserved flags
        (``--run-id``, ``--task-id``, ``--artifact-ref``, ``--out``).
        """

    def _build_parser(self) -> argparse.ArgumentParser:
        extra_parser = argparse.ArgumentParser(add_help=False)
        self.add_extra_args(extra_parser)
        for action in extra_parser._actions:
            if action.dest == "help":
                continue
            overlap_flags = set(action.option_strings) & STANDARD_ARG_FLAGS
            if overlap_flags or action.dest in STANDARD_ARG_DESTS:
                raise ValueError(
                    f"Extra argument {action.option_strings or action.dest!r} conflicts with standard evaluator args"
                )

        parser = argparse.ArgumentParser(description=self.description, parents=[extra_parser])
        parser.add_argument("--run-id", required=True, help="Evolution run identifier")
        parser.add_argument("--task-id", required=True, help="Evolution task identifier")
        parser.add_argument("--artifact-ref", required=True, help="Candidate artifact path")
        parser.add_argument("--out", required=True, help="Output JSON file path")
        return parser

    def _serialize(self, result: EvalResult, eval_time: float) -> dict[str, Any]:
        success = result.is_success
        status = "success" if success else "failure"
        fitness = float(result.fitness) if success and result.fitness is not None else None

        metrics = dict(result.metrics)
        metrics["validity"] = 1.0 if success else 0.0
        metrics.setdefault("eval_time", float(eval_time))

        misc = dict(result.misc)
        misc.update(
            {
                "run_id": self.run_id,
                "task_id": self.task_id,
                "timestamp": _utc_now_iso(),
            }
        )
        if not success and not misc.get("error"):
            misc["error"] = "Unknown evaluation failure"

        payload: dict[str, Any] = {
            "status": status,
            "artifact_ref": self.artifact_ref,
            "fitness": fitness,
            "metrics": metrics,
            "misc": misc,
        }
        if result.profile is not None:
            payload["profile"] = dict(result.profile)
        return _json_safe(payload)

    def _write_output(self, payload: dict[str, Any]) -> None:
        out_path = Path(self.out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    def execute(self, argv: Sequence[str] | None = None) -> int:
        """Parse CLI arguments, run evaluation, persist JSON, and return exit code."""
        parser = self._build_parser()
        parsed = parser.parse_args(argv)

        self.run_id = str(parsed.run_id)
        self.task_id = str(parsed.task_id)
        self.artifact_ref = str(parsed.artifact_ref)
        self.out_path = str(parsed.out)

        extra_dict = {k: v for k, v in vars(parsed).items() if k not in STANDARD_ARG_DESTS}
        self.extra_args = argparse.Namespace(**extra_dict)

        start = time.perf_counter()
        if not os.path.exists(self.artifact_ref):
            result = EvalResult.fail(f"Artifact not found: {self.artifact_ref}")
        else:
            real_stdout = sys.stdout
            sys.stdout = sys.stderr
            try:
                raw = self.evaluate(self.artifact_ref)
                if not isinstance(raw, EvalResult):
                    result = EvalResult.fail(f"evaluate() must return EvalResult, got {type(raw).__name__}")
                else:
                    result = raw
            except _CandidateExecutionError as exc:
                result = EvalResult.fail(str(exc), traceback_text=exc.candidate_traceback)
            except Exception as exc:
                result = EvalResult.fail(str(exc), traceback_text=traceback.format_exc())
            finally:
                sys.stdout = real_stdout

        eval_time = time.perf_counter() - start
        payload = self._serialize(result, eval_time)
        self._write_output(payload)

        if payload["status"] == "success":
            print(self.out_path)
            return 0
        print(payload["misc"].get("error") or "Unknown evaluation failure")
        return 1

    def run(self, argv: Sequence[str] | None = None) -> None:
        """CLI entrypoint that exits the process with the evaluation exit code."""
        raise SystemExit(self.execute(argv))
