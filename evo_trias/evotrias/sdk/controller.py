# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Thin Python SDK facade over ``evotrias.evolve_ctrl.controller`` and ``evotrias.scheduler``."""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any

from evotrias import scheduler
from evotrias.db import paths
from evotrias.db.attempts import Attempts
from evotrias.db.config import Config
from evotrias.db.task_contexts import TaskContexts
from evotrias.evaluator import EvalResult
from evotrias.evolve_ctrl import controller as ctrl
from evotrias.evolve_ctrl.success_pool import SuccessPool
from evotrias.sdk.types import (
    Candidate,
    EvolutionContext,
    InspirationConfig,
    ParentSelectionConfig,
    Phase,
    RunConfig,
    _check_dict,
    _check_float,
    _check_int,
)
from evotrias.utils.filelock import blocking_filelock

RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.-]*$")

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[tuple[Path, str], threading.Lock] = {}


def _validate_run_id(run_id: Any) -> str:
    if not isinstance(run_id, str):
        raise TypeError(f"run_id must be str, got {type(run_id).__name__}")
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError(f"Invalid run_id {run_id!r}: must match {RUN_ID_PATTERN.pattern}")
    return run_id


def _task_key(task_id: int) -> str:
    return f"task_{task_id:03d}"


def _attempt_key(attempt_id: int) -> str:
    return f"attempt_{attempt_id:03d}"


def _parse_task_id(key: str) -> int:
    return int(key.split("_", 1)[1])


def _require_config(run_id: str) -> Config:
    config = Config(run_id)
    if not config.created_at:
        raise FileNotFoundError(f"Run {run_id!r} not found.")
    return config


def _thread_lock_for(workspace: Path, run_id: str) -> threading.Lock:
    lock_key = (workspace, run_id.casefold())
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(lock_key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[lock_key] = lock
        return lock


@contextmanager
def _run_scope(workspace: Path, run_id: str, *, timeout: float = 30.0) -> Iterator[None]:
    """Scope ``paths.WORKSPACE_ROOT`` to ``workspace`` under a thread + cross-process file lock."""
    evotrias_dir = workspace / ".evotrias"
    if evotrias_dir.exists() and not evotrias_dir.is_dir():
        raise NotADirectoryError(f"{evotrias_dir} exists and is not a directory")
    tlock = _thread_lock_for(workspace, run_id)
    if not tlock.acquire(timeout=timeout):
        raise TimeoutError(f"Timed out waiting for in-process lock on run {run_id!r}")
    token = paths.WORKSPACE_ROOT.set(workspace)
    try:
        lock_path = workspace / paths.LOCKS_ROOT / f"run_{run_id}.lock"
        with blocking_filelock(lock_path, timeout=timeout) as held:
            if not held:
                raise TimeoutError(f"Timed out waiting for file lock on run {run_id!r}")
            yield
    finally:
        paths.WORKSPACE_ROOT.reset(token)
        tlock.release()


def _run_config_from_db(db_config: Config) -> RunConfig:
    ps = db_config.parent_selection
    insp = db_config.inspiration
    return RunConfig(
        max_total_tasks=db_config.budget.max_total_tasks,
        lineage_root_number=db_config.scheduler.lineage_root_number,
        parent_selection=ParentSelectionConfig(
            tau_start=ps.tau_start,
            tau_end=ps.tau_end,
            c_local_start=ps.c_local_start,
            c_local_end=ps.c_local_end,
            p_exploit=ps.p_exploit,
            quality_bonus_strength=ps.quality_bonus_strength,
            elite_rank_fraction=ps.elite_rank_fraction,
            elite_selection_shield=ps.elite_selection_shield,
        ),
        inspiration=InspirationConfig(
            inspiration_sample_num=insp.inspiration_sample_num,
            p_migrate=insp.p_migrate,
            foreign_elite_num=insp.foreign_elite_num,
            T_start=insp.T_start,
            T_end=insp.T_end,
        ),
    )


def _verification_result(result: EvalResult) -> dict[str, Any]:
    """Validate the caller's result and snapshot it for the attempt log."""
    if not isinstance(result, EvalResult):
        raise TypeError(f"result must be EvalResult, got {type(result).__name__}")
    status, fitness = result.status, result.fitness
    if not isinstance(status, str):
        raise TypeError(f"status must be str, got {type(status).__name__}")
    if status == "success":
        if fitness is None:
            raise ValueError("fitness is required for success")
        fitness = _check_float("fitness", fitness)
    elif status == "failure":
        if fitness is not None:
            raise ValueError("fitness must be None for failure")
    else:
        raise ValueError(f"status must be 'success' or 'failure', got {status!r}")

    misc = _check_dict("misc", result.misc)
    summary = misc.get("summary", "")
    if not isinstance(summary, str):
        raise TypeError("misc.summary must be str")
    verification = {
        "status": status,
        "fitness": fitness,
        "metrics": _check_dict("metrics", result.metrics),
        "misc": misc,
        "summary": summary,
    }
    if result.profile is not None:
        verification["profile"] = _check_dict("profile", result.profile)
    return verification


def _to_candidate(data: dict[str, Any], id_key: str) -> Candidate:
    return Candidate(
        task_id=_parse_task_id(data[id_key]),
        artifact_ref=data["artifact_ref"],
        fitness=float(data["fitness"]),
        metrics=data["metrics"],
    )


class EvolutionController:
    """Entry point bound to an existing local workspace directory."""

    def __init__(self, workspace: str | os.PathLike[str] = ".") -> None:
        if not isinstance(workspace, (str, os.PathLike)):
            raise TypeError(f"workspace must be str or os.PathLike[str], got {type(workspace).__name__}")
        path = Path(os.fspath(workspace))
        if not path.exists():
            raise FileNotFoundError(f"Workspace does not exist: {path}")
        if not path.is_dir():
            raise NotADirectoryError(f"Workspace is not a directory: {path}")
        self._workspace = path.resolve()

    def create_run(self, run_id: str, config: RunConfig) -> EvolutionRun:
        """Create a new evolution run and lock its configuration."""
        validated_id = _validate_run_id(run_id)
        if not isinstance(config, RunConfig):
            raise TypeError(f"config must be RunConfig, got {type(config).__name__}")
        with _run_scope(self._workspace, validated_id):
            configured, _, message = ctrl.configure_run(
                validated_id,
                task_info={"task_description": ""},
                configs={
                    "max_total_tasks": config.max_total_tasks,
                    "lineage_root_number": config.lineage_root_number,
                    "max_concurrent_tasks": 1,
                    "parent_selection": asdict(config.parent_selection),
                    "inspiration": asdict(config.inspiration),
                    "meta_evolve_enabled": False,
                    "notes_enabled": False,
                },
                workspace=str(self._workspace),
            )
            if not configured:
                raise FileExistsError(f"Run {validated_id!r} cannot be created: {message}")
        return EvolutionRun(self._workspace, validated_id, config)

    def open_run(self, run_id: str) -> EvolutionRun:
        """Open an existing evolution run and restore its locked configuration."""
        validated_id = _validate_run_id(run_id)
        token = paths.WORKSPACE_ROOT.set(self._workspace)
        try:
            if not (paths.run_dir(validated_id) / paths.CONFIG).is_file():
                raise FileNotFoundError(f"Run {validated_id!r} not found in {self._workspace}")
        finally:
            paths.WORKSPACE_ROOT.reset(token)
        with _run_scope(self._workspace, validated_id):
            config = _run_config_from_db(_require_config(validated_id))
        return EvolutionRun(self._workspace, validated_id, config)


class EvolutionRun:
    """Concurrency-safe handle for one evolution run."""

    def __init__(self, workspace: Path, run_id: str, config: RunConfig) -> None:
        self._workspace = workspace
        self._run_id = run_id
        self._config = config

    def _validate_task_id(self, task_id: Any) -> int:
        tid = _check_int("task_id", task_id, min_value=1)
        if tid > self._config.max_total_tasks:
            raise ValueError(
                f"task_id {tid} exceeds max_total_tasks ({self._config.max_total_tasks}) for run {self._run_id!r}"
            )
        return tid

    def select_context(self, task_id: int) -> EvolutionContext:
        """Register ``task_id`` and select its parent and inspirations once."""
        tid = self._validate_task_id(task_id)
        key = _task_key(tid)
        phase: Phase = "root" if tid <= self._config.lineage_root_number else "evolution"

        with _run_scope(self._workspace, self._run_id):
            _require_config(self._run_id)
            existing = TaskContexts(self._run_id).get(key)
            if existing is not None and existing.parent_selected and existing.inspirations_selected:
                parent_data = ctrl.select_parent(self._run_id, key)
                insps = ctrl.select_inspirations(self._run_id, key)["inspirations"]
            else:
                task_pool = scheduler.pool_snapshot(self._run_id)
                if scheduler.is_finished(task_pool, key):
                    raise RuntimeError(
                        f"Task {key} in run {self._run_id!r} is already finished without a selected context."
                    )
                if phase == "evolution":
                    root_count = self._config.lineage_root_number
                    unfinished = [
                        rid for rid in range(1, root_count + 1) if not scheduler.is_finished(task_pool, _task_key(rid))
                    ]
                    if unfinished:
                        raise RuntimeError(
                            f"Root phase not finished for run {self._run_id!r}: "
                            f"{root_count - len(unfinished)}/{root_count} finished, unfinished root_ids={unfinished}"
                        )
                scheduler.register_sdk_task(self._run_id, key)
                if phase == "root":
                    with TaskContexts(self._run_id) as saved:
                        ctx = saved.get(key, create=True)
                        ctx.parent_id = None
                        ctx.inspiration_ids = []
                        ctx.parent_selected = True
                        ctx.inspirations_selected = True
                    return EvolutionContext(task_id=tid, phase=phase, parent=None, inspirations=())
                parent_data = ctrl.select_parent(self._run_id, key)
                insps = ctrl.select_inspirations(self._run_id, key)["inspirations"]

        parent = None if parent_data["parent_id"] is None else _to_candidate(parent_data, "parent_id")
        inspirations = tuple(_to_candidate(item, "inspiration_id") for item in insps)
        return EvolutionContext(task_id=tid, phase=phase, parent=parent, inspirations=inspirations)

    def record_attempt(self, task_id: int, attempt_id: int, result: EvalResult, *, artifact_ref: Any = None) -> None:
        """Persist one attempt; the first valid success enters the success pool immediately."""
        tid = self._validate_task_id(task_id)
        aid = _check_int("attempt_id", attempt_id, min_value=1)
        verification = _verification_result(result)
        artifact_ref = deepcopy(artifact_ref)
        key = _task_key(tid)
        attempt_key = _attempt_key(aid)

        with _run_scope(self._workspace, self._run_id):
            _require_config(self._run_id)
            attempts = Attempts(self._run_id)
            if attempts.find_by_task_attempt(key, attempt_key) is not None:
                raise RuntimeError(f"Attempt {attempt_key} for task {key} in run {self._run_id!r} already recorded.")
            if scheduler.is_finished(scheduler.pool_snapshot(self._run_id), key):
                raise RuntimeError(f"Task {key} in run {self._run_id!r} is already finished.")
            pool = SuccessPool(self._run_id)
            if key in pool:
                raise RuntimeError(f"Task {key} in run {self._run_id!r} already succeeded and entered the pool.")
            context = TaskContexts(self._run_id).get(key)
            if context is None or not (context.parent_selected and context.inspirations_selected):
                raise RuntimeError(f"Task {key} in run {self._run_id!r} must call select_context() first.")
            ctrl.save_attempt(
                self._run_id,
                key,
                attempt_key,
                artifact_ref=artifact_ref,
                verification_result=verification,
                context=context,
                pool=pool,
                attempts=attempts,
            )

    def finish_task(self, task_id: int) -> None:
        """Explicitly mark ``task_id`` as finished without altering the success pool."""
        tid = self._validate_task_id(task_id)
        key = _task_key(tid)
        with _run_scope(self._workspace, self._run_id):
            _require_config(self._run_id)
            if scheduler.is_finished(scheduler.pool_snapshot(self._run_id), key):
                return
            scheduler.register_sdk_task(self._run_id, key)
            success = Attempts(self._run_id).successes.get(key)
            if success is not None:
                scheduler.complete_task(self._run_id, key, fitness=float(success.verification_result["fitness"]))
            else:
                scheduler.fail_task(self._run_id, key, reason="")

    def get_best(self) -> Candidate | None:
        """Return the highest-fitness candidate among finished tasks, or ``None``."""
        with _run_scope(self._workspace, self._run_id):
            _require_config(self._run_id)
            task_pool = scheduler.pool_snapshot(self._run_id)
            eligible = [
                attempt
                for task_id, attempt in Attempts(self._run_id).successes.items()
                if scheduler.is_finished(task_pool, task_id)
            ]
        if not eligible:
            return None
        best = max(eligible, key=lambda attempt: float(attempt.verification_result["fitness"]))
        return Candidate(
            task_id=_parse_task_id(best.task_id),
            artifact_ref=best.artifact_ref,
            fitness=float(best.verification_result["fitness"]),
            metrics=dict(best.verification_result.get("metrics") or {}),
        )
