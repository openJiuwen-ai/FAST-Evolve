# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Standardized base evaluator and subprocess candidate runner for EvoTrias benchmarks.

This module uses the Python standard library only so benchmark skills can depend
on ``evotrias.evaluator`` without pulling in extra runtime packages.
"""

from __future__ import annotations

import argparse
import importlib
import json
import math
import os
import pickle
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from evotrias.utils.time import utc_now_iso

_STANDARD_ARG_DESTS = frozenset({"run_id", "task_id", "artifact_ref", "out"})


def _clean_non_finite(value: Any) -> Any:
    """Recursively replace NaN/Inf floats with ``None`` for strict JSON."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {k: _clean_non_finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean_non_finite(item) for item in value]
    return value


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


class _CandidateExecutionError(RuntimeError):
    """Internal error carrying a candidate subprocess's message and traceback separately."""

    def __init__(self, message: str, candidate_traceback: str | None = None) -> None:
        super().__init__(message)
        self.candidate_traceback = candidate_traceback


def _kill_direct(process: subprocess.Popen) -> None:
    """Best-effort kill of the direct child when process-tree termination fails."""
    try:
        process.kill()
    except (OSError, ProcessLookupError):
        pass


def _kill_process_tree(process: subprocess.Popen) -> None:
    """Terminate the candidate and any descendants it spawned."""
    if os.name == "nt":
        killed = False
        try:
            completed = subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
            killed = completed.returncode == 0
        except (OSError, subprocess.SubprocessError):
            pass
        if not killed:
            _kill_direct(process)
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except OSError:
            _kill_direct(process)


def _reap(process: subprocess.Popen) -> None:
    """Wait for pipes to close with a hard bound, then reap and release handles."""
    try:
        process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        _kill_process_tree(process)
        try:
            process.wait(timeout=2)
        except (subprocess.TimeoutExpired, OSError):
            pass
        finally:
            for stream in (process.stdout, process.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass


# Globals a candidate result may reference while the evaluator rebuilds it.
# Candidate code is untrusted, so the parent process must never resolve an
# attacker-chosen callable (for example ``builtins.exec``) from a pickled
# result. Only pure-data stdlib types and NumPy array reconstruction helpers
# are allowed by default; benchmark-provided helper classes are allowed via
# ``extra_sys_paths`` (see ``_CandidateResultUnpickler``).
_SAFE_RESULT_GLOBALS: dict[str, frozenset[str]] = {
    "builtins": frozenset({"bytearray", "bytes", "complex", "frozenset", "range", "set", "slice"}),
    "collections": frozenset({"Counter", "OrderedDict", "defaultdict", "deque"}),
    "datetime": frozenset({"date", "datetime", "time", "timedelta", "timezone"}),
    "decimal": frozenset({"Decimal"}),
    "fractions": frozenset({"Fraction"}),
    "numpy": frozenset({"dtype", "ndarray"}),
    "numpy.core.multiarray": frozenset({"_reconstruct", "scalar"}),
    "numpy._core.multiarray": frozenset({"_reconstruct", "scalar"}),
    "numpy.core.numeric": frozenset({"_frombuffer"}),
    "numpy._core.numeric": frozenset({"_frombuffer"}),
}

# Protocol 5 pickles NumPy arrays through out-of-band buffers; protocol 4 uses
# only the reconstruction helpers above, so pin the child writer to protocol 4.
_RESULT_PICKLE_PROTOCOL = 4


def _is_within(path: str | os.PathLike[str], root: Path) -> bool:
    try:
        Path(path).resolve().relative_to(root)
    except (OSError, ValueError):
        return False
    return True


class _CandidateResultUnpickler(pickle.Unpickler):
    """Rebuild candidate return values without executing untrusted code.

    ``json`` cannot carry benchmark return values such as NumPy arrays or
    benchmark-provided custom objects, so results travel back as pickle. The
    unpickler refuses every global except:

    * pure-data stdlib constructors (``_SAFE_RESULT_GLOBALS``);
    * NumPy's array/scalar reconstruction helpers;
    * classes/functions defined in modules that live under ``extra_sys_paths``
      (trusted benchmark helper directories, e.g. Cloudcast's ``_eval``).

    A malicious candidate that returns an object whose ``__reduce__`` points at
    ``builtins.exec`` (or any other global) is rejected before the callable is
    resolved, keeping the evaluator process free of candidate-controlled code
    execution.
    """

    def __init__(self, file, *, trusted_roots: Sequence[Path]) -> None:
        super().__init__(file)
        self._trusted_roots = tuple(trusted_roots)

    def find_class(self, module: str, name: str):
        if name in _SAFE_RESULT_GLOBALS.get(module, ()):
            return super().find_class(module, name)
        if self._is_trusted_global(module, name):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"refusing to unpickle candidate result global {module}.{name}")

    def _is_trusted_global(self, module: str, name: str) -> bool:
        if not self._trusted_roots:
            return False
        loaded = sys.modules.get(module)
        added: list[str] = []
        if loaded is None:
            for root in reversed(self._trusted_roots):
                root_str = str(root)
                if root_str not in sys.path:
                    sys.path.insert(0, root_str)
                    added.append(root_str)
            try:
                loaded = importlib.import_module(module)
            except Exception:
                loaded = None
            finally:
                for entry in added:
                    try:
                        sys.path.remove(entry)
                    except ValueError:
                        pass
        if loaded is None:
            return False
        origin = getattr(loaded, "__file__", None)
        if not origin or not any(_is_within(origin, root) for root in self._trusted_roots):
            return False
        try:
            target = getattr(loaded, name)
        except AttributeError:
            return False
        owner = getattr(target, "__module__", None)
        return isinstance(owner, str) and (owner == module or owner.startswith(module + "."))


def _load_candidate_result(path: str, *, trusted_roots: Sequence[Path]) -> Any:
    try:
        with open(path, "rb") as fh:
            payload = _CandidateResultUnpickler(fh, trusted_roots=trusted_roots).load()
    except Exception as exc:
        raise _CandidateExecutionError(f"Candidate result rejected: {exc}") from exc
    if not isinstance(payload, Mapping) or "ok" not in payload:
        raise _CandidateExecutionError("Candidate result has an unexpected format")
    if payload.get("ok"):
        return payload.get("value")
    raise _CandidateExecutionError(
        payload.get("error") or "Candidate execution failed",
        candidate_traceback=payload.get("traceback"),
    )


def run_python_candidate(
    artifact_ref: str | os.PathLike[str],
    entrypoint: str,
    *,
    timeout: float,
    args: Sequence[Any] = (),
    kwargs: Mapping[str, Any] | None = None,
    extra_sys_paths: Iterable[str | os.PathLike[str]] = (),
    env: Mapping[str, str] | None = None,
) -> Any:
    """Run ``entrypoint`` from a candidate Python file inside an isolated subprocess.

    Candidate stdout is redirected to stderr so debug prints never pollute the
    evaluator's stdout contract. Paths are passed via ``repr()`` literals so
    Windows backslashes are always escaped safely.

    Inputs are pickled from the trusted evaluator into the child. Results may
    be arbitrary picklable Python objects (NumPy arrays, benchmark-provided
    helper classes, custom objects from ``extra_sys_paths``), but the evaluator
    never calls plain ``pickle.load`` on them: the result is rebuilt through
    ``_CandidateResultUnpickler``, which refuses untrusted globals so a
    candidate's ``__reduce__`` cannot execute code in the evaluator process.
    """
    program_abs = os.path.abspath(os.fspath(artifact_ref))
    extra_paths = [os.path.abspath(os.fspath(p)) for p in extra_sys_paths]
    sys_paths = [os.path.dirname(program_abs), *extra_paths]
    trusted_roots = tuple(Path(p) for p in extra_paths)

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", encoding="utf-8", delete=False) as temp_file:
        script_path = temp_file.name
        input_path = f"{script_path}.in.pkl"
        output_path = f"{script_path}.out.pkl"

        runner_code = textwrap.dedent(f"""\
            import importlib.util
            import os
            import pickle
            import sys
            import traceback

            PROGRAM_PATH = {program_abs!r}
            ENTRYPOINT = {entrypoint!r}
            SYS_PATHS = {sys_paths!r}
            INPUT_PATH = {input_path!r}
            OUTPUT_PATH = {output_path!r}

            # The runner script itself lives in the system temp directory;
            # leaving that directory on sys.path would let unrelated files
            # there shadow standard-library modules imported by the candidate.
            _SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
            sys.path[:] = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != _SCRIPT_DIR]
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
                _value = getattr(_module, ENTRYPOINT)(*_args, **_kwargs)
                try:
                    _data = pickle.dumps({{"ok": True, "value": _value}}, protocol={_RESULT_PICKLE_PROTOCOL})
                except Exception as _exc:
                    raise TypeError(f"Candidate result cannot be pickled: {{_exc}}") from _exc
            except Exception as _exc:
                _data = pickle.dumps(
                    {{"ok": False, "error": str(_exc), "traceback": traceback.format_exc()}},
                    protocol={_RESULT_PICKLE_PROTOCOL},
                )
            with open(OUTPUT_PATH, "wb") as _fh:
                _fh.write(_data)
            """)
        temp_file.write(runner_code)

    child_env = {**os.environ, **env} if env else None

    try:
        with open(input_path, "wb") as fh:
            pickle.dump((tuple(args), dict(kwargs or {})), fh)

        popen_kwargs: dict[str, Any] = {
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "env": child_env,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True
        process = subprocess.Popen([sys.executable, script_path], **popen_kwargs)
        try:
            stdout_bytes, stderr_bytes = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_tree(process)
            _reap(process)
            raise TimeoutError(f"Execution timed out after {timeout:g} seconds") from exc

        if stderr_bytes:
            sys.stderr.write(stderr_bytes.decode("utf-8", errors="replace"))
        if stdout_bytes:
            sys.stderr.write(stdout_bytes.decode("utf-8", errors="replace"))

        if os.path.exists(output_path):
            return _load_candidate_result(output_path, trusted_roots=trusted_roots)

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
        """Register optional benchmark-specific CLI arguments."""

    def _build_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(description=self.description)
        parser.add_argument("--run-id", required=True, help="Evolution run identifier")
        parser.add_argument("--task-id", required=True, help="Evolution task identifier")
        parser.add_argument("--artifact-ref", required=True, help="Candidate artifact path")
        parser.add_argument("--out", required=True, help="Output JSON file path")
        self.add_extra_args(parser)
        return parser

    def _serialize(self, result: EvalResult, eval_time: float) -> dict[str, Any]:
        success = result.status == "success"

        metrics = dict(result.metrics)
        metrics["validity"] = 1.0 if success else 0.0
        metrics.setdefault("eval_time", float(eval_time))

        misc = {
            **result.misc,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "timestamp": utc_now_iso(),
        }

        payload: dict[str, Any] = {
            "status": result.status,
            "artifact_ref": self.artifact_ref,
            "fitness": result.fitness if success else None,
            "metrics": metrics,
            "misc": misc,
        }
        if result.profile is not None:
            payload["profile"] = dict(result.profile)
        return _clean_non_finite(payload)

    def _write_output(self, payload: dict[str, Any]) -> None:
        out_path = Path(self.out_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
            encoding="utf-8",
        )

    def execute(self, argv: Sequence[str] | None = None) -> int:
        """Parse CLI arguments, run evaluation, persist JSON, and return exit code."""
        parsed = self._build_parser().parse_args(argv)

        self.run_id = str(parsed.run_id)
        self.task_id = str(parsed.task_id)
        self.artifact_ref = str(parsed.artifact_ref)
        self.out_path = str(parsed.out)

        extra_dict = {k: v for k, v in vars(parsed).items() if k not in _STANDARD_ARG_DESTS}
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
        print(payload["misc"]["error"])
        return 1

    def run(self, argv: Sequence[str] | None = None) -> None:
        """CLI entrypoint that exits the process with the evaluation exit code."""
        raise SystemExit(self.execute(argv))
