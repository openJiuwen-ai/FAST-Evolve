# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Public types, frozen data structures, and strict validation for ``evotrias.sdk``."""

from __future__ import annotations

import math
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Literal, TypeAlias

Phase: TypeAlias = Literal["root", "evolution"]
AttemptStatus: TypeAlias = Literal["success", "failure"]


def _check_int(name: str, value: Any, *, min_value: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int (not bool), got {type(value).__name__}: {value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{name} must be >= {min_value}, got {value}")
    return value


def _check_float(
    name: str,
    value: Any,
    *,
    gt: float | None = None,
    ge: float | None = None,
    le: float | None = None,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite number (not bool), got {type(value).__name__}: {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}")
    if gt is not None and not (result > gt):
        raise ValueError(f"{name} must be > {gt}, got {value}")
    if ge is not None and result < ge:
        raise ValueError(f"{name} must be >= {ge}, got {value}")
    if le is not None and result > le:
        raise ValueError(f"{name} must be <= {le}, got {value}")
    return result


def _check_dict(name: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be a dict, got {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise TypeError(f"{name} keys must be str, got {type(key).__name__}")
    return deepcopy(value)


@dataclass(frozen=True)
class ParentSelectionConfig:
    """Lineage-aware parent selection parameters."""

    tau_start: float = 1.5
    tau_end: float = 0.5
    c_local_start: float = 1.5
    c_local_end: float = 0.5
    p_exploit: float = 0.7
    quality_bonus_strength: float = 0.3
    elite_rank_fraction: float = 0.15
    elite_selection_shield: float = 0.6

    def __post_init__(self) -> None:
        object.__setattr__(self, "tau_start", _check_float("parent_selection.tau_start", self.tau_start, gt=0.0))
        object.__setattr__(self, "tau_end", _check_float("parent_selection.tau_end", self.tau_end, gt=0.0))
        c_start = _check_float("parent_selection.c_local_start", self.c_local_start, ge=0.0)
        c_end = _check_float("parent_selection.c_local_end", self.c_local_end, ge=0.0)
        if (c_start == 0.0) != (c_end == 0.0):
            raise ValueError(
                "parent_selection.c_local_start and c_local_end must both be > 0 or both be 0, "
                f"got ({self.c_local_start}, {self.c_local_end})"
            )
        object.__setattr__(self, "c_local_start", c_start)
        object.__setattr__(self, "c_local_end", c_end)
        object.__setattr__(
            self, "p_exploit", _check_float("parent_selection.p_exploit", self.p_exploit, ge=0.0, le=1.0)
        )
        object.__setattr__(
            self,
            "quality_bonus_strength",
            _check_float("parent_selection.quality_bonus_strength", self.quality_bonus_strength, ge=0.0),
        )
        object.__setattr__(
            self,
            "elite_rank_fraction",
            _check_float("parent_selection.elite_rank_fraction", self.elite_rank_fraction, gt=0.0, le=1.0),
        )
        object.__setattr__(
            self,
            "elite_selection_shield",
            _check_float("parent_selection.elite_selection_shield", self.elite_selection_shield, ge=0.0, le=1.0),
        )


@dataclass(frozen=True)
class InspirationConfig:
    """Lineage-local Boltzmann inspiration sampling parameters."""

    inspiration_sample_num: int = 3
    p_migrate: float = 0.1
    foreign_elite_num: int = 2
    T_start: float = 1.5
    T_end: float = 0.5

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "inspiration_sample_num",
            _check_int("inspiration.inspiration_sample_num", self.inspiration_sample_num, min_value=0),
        )
        object.__setattr__(self, "p_migrate", _check_float("inspiration.p_migrate", self.p_migrate, ge=0.0, le=1.0))
        object.__setattr__(
            self,
            "foreign_elite_num",
            _check_int("inspiration.foreign_elite_num", self.foreign_elite_num, min_value=1),
        )
        object.__setattr__(self, "T_start", _check_float("inspiration.T_start", self.T_start, gt=0.0))
        object.__setattr__(self, "T_end", _check_float("inspiration.T_end", self.T_end, gt=0.0))


@dataclass(frozen=True)
class RunConfig:
    """Immutable top-level configuration locked at ``create_run`` time."""

    max_total_tasks: int
    lineage_root_number: int
    parent_selection: ParentSelectionConfig = field(default_factory=ParentSelectionConfig)
    inspiration: InspirationConfig = field(default_factory=InspirationConfig)

    def __post_init__(self) -> None:
        max_tasks = _check_int("max_total_tasks", self.max_total_tasks, min_value=1)
        roots = _check_int("lineage_root_number", self.lineage_root_number, min_value=1)
        if roots > max_tasks:
            raise ValueError(f"lineage_root_number ({roots}) must be <= max_total_tasks ({max_tasks})")
        if not isinstance(self.parent_selection, ParentSelectionConfig):
            raise TypeError(
                f"parent_selection must be ParentSelectionConfig, got {type(self.parent_selection).__name__}"
            )
        if not isinstance(self.inspiration, InspirationConfig):
            raise TypeError(f"inspiration must be InspirationConfig, got {type(self.inspiration).__name__}")
        object.__setattr__(self, "max_total_tasks", max_tasks)
        object.__setattr__(self, "lineage_root_number", roots)


@dataclass(frozen=True)
class EvaluationResult:
    """Caller-supplied outcome for a single attempt."""

    status: AttemptStatus
    fitness: float | None = None
    artifact_ref: Any = None
    metrics: dict[str, Any] = field(default_factory=dict)
    summary: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.status, str):
            raise TypeError(f"status must be str, got {type(self.status).__name__}")
        if self.status not in ("success", "failure"):
            raise ValueError(f"status must be 'success' or 'failure', got {self.status!r}")
        if self.status == "success":
            if self.fitness is None:
                raise ValueError("fitness is required when status == 'success'")
            fitness: float | None = _check_float("fitness", self.fitness)
        else:
            fitness = None if self.fitness is None else _check_float("fitness", self.fitness)
        if not isinstance(self.summary, str):
            raise TypeError(f"summary must be str, got {type(self.summary).__name__}")
        object.__setattr__(self, "fitness", fitness)
        object.__setattr__(self, "artifact_ref", deepcopy(self.artifact_ref))
        object.__setattr__(self, "metrics", _check_dict("metrics", self.metrics))
        object.__setattr__(self, "extra", _check_dict("extra", self.extra))


@dataclass(frozen=True)
class Candidate:
    """One candidate stored in the success pool."""

    task_id: int
    artifact_ref: Any
    fitness: float
    metrics: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "artifact_ref", deepcopy(self.artifact_ref))
        object.__setattr__(self, "metrics", deepcopy(self.metrics))


@dataclass(frozen=True)
class EvolutionContext:
    """Evolutionary context assigned to one task."""

    task_id: int
    phase: Phase
    parent: Candidate | None
    inspirations: tuple[Candidate, ...]
