# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Standardized base evaluator and subprocess candidate runner for EvoTrias benchmarks.

This module uses the Python standard library only so benchmark skills can depend
on ``evotrias.evaluator`` without pulling in extra runtime packages.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.machinery
import importlib.util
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


# Globals a candidate result may reference while the evaluator rebuilds it.
# Candidate code is untrusted, so the parent process must never resolve an
# attacker-chosen callable (for example ``builtins.exec``) from a pickled
# result. Only pure-data stdlib types and NumPy array reconstruction helpers
# are allowed by default; benchmark-provided helper classes are allowed via
# ``extra_sys_paths``, and callers can declare more with ``extra_result_globals``
# (see ``_CandidateResultUnpickler``).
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


def _merge_result_globals(extra: Mapping[str, Iterable[str]] | None) -> dict[str, frozenset[str]]:
    """Default allowlist plus caller-declared ``extra_result_globals``."""
    if not extra:
        return _SAFE_RESULT_GLOBALS
    merged = {module: set(names) for module, names in _SAFE_RESULT_GLOBALS.items()}
    for module, names in extra.items():
        merged.setdefault(module, set()).update(names)
    return {module: frozenset(names) for module, names in merged.items()}

# Protocol 5 pickles NumPy arrays through out-of-band buffers; protocol 4 uses
# only the reconstruction helpers above, so pin the child writer to protocol 4.
_RESULT_PICKLE_PROTOCOL = 4


def _is_within(path: str | os.PathLike[str], root: Path) -> bool:
    """Whether ``path`` resolves inside ``root`` — both sides are resolved.

    The root is resolved too: a trusted root reached through a symlink (macOS
    ``/tmp -> /private/tmp``, a benchmark directory linked onto shared storage)
    would otherwise never match the resolved ``module.__file__`` and legitimate
    benchmark helper classes would be rejected.
    """
    try:
        Path(path).resolve().relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False
    return True


def _file_digest(path: str | os.PathLike[str]) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _trusted_module_manifest(roots: Sequence[Path]) -> dict[str, str]:
    """Digest every ``.py`` file under the trusted roots before the candidate starts.

    The candidate runs as the same user as the evaluator, so it can write into
    the benchmark asset directories that are trusted for result classes: drop
    ``evil_helper.py`` there, return a reference to its class, and the evaluator
    would execute candidate-authored code. Trusting a directory therefore means
    trusting its *content at run start*: only modules that already existed, with
    the recorded digest, may be loaded in the evaluator process.

    The walk uses ``os.scandir`` (directory entries carry their stat data) and
    ``hashlib.file_digest`` so the cost stays a few milliseconds for the flat
    asset directories benchmarks actually use (measured: 20 files ≈ 31 ms,
    1000 files ≈ 1.5 s on Windows).
    """
    manifest: dict[str, str] = {}
    for root in roots:
        stack = [str(root)]
        while stack:
            directory = stack.pop()
            try:
                entries = os.scandir(directory)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        if not entry.name.endswith(".py") or not entry.is_file():
                            continue
                        path = os.path.realpath(entry.path) if entry.is_symlink() else entry.path
                        with open(entry.path, "rb") as fh:
                            manifest[path] = hashlib.file_digest(fh, "sha256").hexdigest()
                    except OSError:
                        continue
    return manifest


def _locate_trusted_module(
    module: str,
    roots: Sequence[Path],
    manifest: Mapping[str, str],
) -> tuple[str, list[str]] | None:
    """Resolve ``module`` to a validated file without importing it.

    ``importlib.machinery.PathFinder`` only searches the directories passed in,
    so no candidate-chosen module name is imported — and no module top-level
    code runs — before its origin has been checked against the roots and the
    manifest. Dotted names are validated one package level at a time.
    """
    parts = module.split(".")
    search = [str(root) for root in roots]
    origin = ""
    locations: list[str] = []
    for depth in range(len(parts)):
        spec = importlib.machinery.PathFinder.find_spec(".".join(parts[: depth + 1]), search)
        if spec is None or not spec.origin:
            return None
        origin = spec.origin
        if not any(_is_within(origin, root) for root in roots):
            return None
        digest = _file_digest(origin)
        if digest is None or manifest.get(str(Path(origin).resolve())) != digest:
            return None
        locations = [str(loc) for loc in (spec.submodule_search_locations or ())]
        if depth < len(parts) - 1 and not locations:
            return None
        search = locations
    return origin, locations


class _CandidateResultUnpickler(pickle.Unpickler):
    """Rebuild candidate return values without executing untrusted code.

    ``json`` cannot carry benchmark return values such as NumPy arrays or
    benchmark-provided custom objects, so results travel back as pickle. The
    unpickler refuses every global except:

    * pure-data stdlib constructors (``_SAFE_RESULT_GLOBALS``);
    * NumPy's array/scalar reconstruction helpers;
    * globals declared by the caller through ``extra_result_globals``;
    * classes/functions defined in modules that live under ``extra_sys_paths``
      (trusted benchmark helper directories, e.g. Cloudcast's ``_eval``) *and*
      whose file digest was recorded before the candidate started.

    A malicious candidate that returns an object whose ``__reduce__`` points at
    ``builtins.exec`` (or any other global) is rejected before the callable is
    resolved, keeping the evaluator process free of candidate-controlled code
    execution.
    """

    def __init__(
        self,
        file,
        *,
        trusted_roots: Sequence[Path],
        trusted_digests: Mapping[str, str],
        allowed_globals: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        super().__init__(file)
        self._trusted_roots = tuple(trusted_roots)
        self._trusted_digests = dict(trusted_digests)
        self._allowed_globals = _SAFE_RESULT_GLOBALS if allowed_globals is None else allowed_globals

    def find_class(self, module: str, name: str):
        if name in self._allowed_globals.get(module, ()):
            return super().find_class(module, name)
        target = self._trusted_global(module, name)
        if target is None:
            raise pickle.UnpicklingError(f"refusing to unpickle candidate result global {module}.{name}")
        return target

    def _trusted_global(self, module: str, name: str):
        if not self._trusted_roots:
            return None
        located = _locate_trusted_module(module, self._trusted_roots, self._trusted_digests)
        if located is None:
            return None
        origin, locations = located
        loaded = self._cached_module(module, origin) or self._load_module(module, origin, locations)
        try:
            target = getattr(loaded, name)
        except AttributeError:
            return None
        owner = getattr(target, "__module__", None)
        if not isinstance(owner, str) or not (owner == module or owner.startswith(module + ".")):
            return None
        return target

    @staticmethod
    def _cached_module(module: str, origin: str):
        """Reuse an already imported module only when it *is* the validated file."""
        loaded = sys.modules.get(module)
        file = getattr(loaded, "__file__", None) if loaded is not None else None
        if not file:
            return None
        try:
            return loaded if Path(file).resolve() == Path(origin).resolve() else None
        except OSError:
            return None

    @staticmethod
    def _load_module(module: str, origin: str, locations: Sequence[str]):
        spec = importlib.util.spec_from_file_location(module, origin, submodule_search_locations=locations or None)
        if spec is None or spec.loader is None:
            raise pickle.UnpicklingError(f"trusted module {module} cannot be loaded from {origin}")
        module_obj = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module_obj)
        except Exception as exc:
            # A broken benchmark helper is an environment problem, not an
            # attack: report it as such instead of "refusing to unpickle".
            raise pickle.UnpicklingError(f"trusted module {module} failed to import: {exc}") from exc
        sys.modules.setdefault(module, module_obj)
        return module_obj


def _load_candidate_result(
    path: str,
    *,
    trusted_roots: Sequence[Path],
    trusted_digests: Mapping[str, str],
    allowed_globals: Mapping[str, frozenset[str]] | None = None,
) -> Any:
    try:
        with open(path, "rb") as fh:
            payload = _CandidateResultUnpickler(
                fh,
                trusted_roots=trusted_roots,
                trusted_digests=trusted_digests,
                allowed_globals=allowed_globals,
            ).load()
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
    extra_result_globals: Mapping[str, Iterable[str]] | None = None,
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

    ``extra_result_globals`` extends the default pure-data allowlist with
    ``{module: [global names]}`` for trusted third-party return types a
    benchmark needs (helpers under ``extra_sys_paths`` need no declaration).
    Only list modules whose files the candidate cannot modify.
    """
    program_abs = os.path.abspath(os.fspath(artifact_ref))
    extra_paths = [os.path.abspath(os.fspath(p)) for p in extra_sys_paths]
    sys_paths = [os.path.dirname(program_abs), *extra_paths]
    trusted_roots = tuple(Path(p).resolve() for p in extra_paths)
    # Snapshot before the candidate exists: anything it adds later must not be
    # loadable in the evaluator process.
    trusted_digests = _trusted_module_manifest(trusted_roots)
    allowed_globals = _merge_result_globals(extra_result_globals)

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
            # there shadow the modules the evaluator resolves for the result.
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
            return _load_candidate_result(
                output_path,
                trusted_roots=trusted_roots,
                trusted_digests=trusted_digests,
                allowed_globals=allowed_globals,
            )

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
