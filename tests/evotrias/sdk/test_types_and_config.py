# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Contract tests for SDK public exports, frozen dataclasses, and strict validation."""

from __future__ import annotations

import math
from dataclasses import FrozenInstanceError, replace

import pytest

import evotrias.sdk as sdk
from evotrias.sdk import (
    Candidate,
    EvaluationResult,
    EvolutionContext,
    EvolutionController,
    EvolutionRun,
    InspirationConfig,
    ParentSelectionConfig,
    RunConfig,
)


def test_public_exports():
    expected = {
        "AttemptStatus",
        "Candidate",
        "EvaluationResult",
        "EvolutionContext",
        "EvolutionController",
        "EvolutionRun",
        "InspirationConfig",
        "ParentSelectionConfig",
        "Phase",
        "RunConfig",
    }
    assert set(sdk.__all__) == expected
    for name in expected:
        assert hasattr(sdk, name)


def test_default_algorithm_configs_match_existing_defaults():
    cfg = RunConfig(max_total_tasks=10, lineage_root_number=4)
    assert cfg.parent_selection == ParentSelectionConfig(
        tau_start=1.5,
        tau_end=0.5,
        c_local_start=1.5,
        c_local_end=0.5,
        p_exploit=0.7,
        quality_bonus_strength=0.3,
        elite_rank_fraction=0.15,
        elite_selection_shield=0.6,
    )
    assert cfg.inspiration == InspirationConfig(
        inspiration_sample_num=3,
        p_migrate=0.1,
        foreign_elite_num=2,
        T_start=1.5,
        T_end=0.5,
    )


def test_configs_are_frozen_and_replaceable():
    cfg = RunConfig(max_total_tasks=5, lineage_root_number=2)
    with pytest.raises(FrozenInstanceError):
        cfg.max_total_tasks = 6  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        cfg.parent_selection.p_exploit = 0.5  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        cfg.inspiration.p_migrate = 0.2  # type: ignore[misc]

    updated = replace(cfg, inspiration=replace(cfg.inspiration, p_migrate=0.0))
    assert updated.inspiration.p_migrate == 0.0
    assert cfg.inspiration.p_migrate == 0.1


def test_run_config_budget_and_root_validation():
    # Equal roots and budget is valid (all tasks are roots).
    cfg = RunConfig(max_total_tasks=4, lineage_root_number=4)
    assert cfg.lineage_root_number == 4

    with pytest.raises(ValueError, match="lineage_root_number"):
        RunConfig(max_total_tasks=3, lineage_root_number=4)

    for bad_int in (True, False, 4.0, "4", None):
        with pytest.raises(TypeError):
            RunConfig(max_total_tasks=bad_int, lineage_root_number=1)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            RunConfig(max_total_tasks=4, lineage_root_number=bad_int)  # type: ignore[arg-type]

    for non_pos in (0, -1):
        with pytest.raises(ValueError):
            RunConfig(max_total_tasks=non_pos, lineage_root_number=1)
        with pytest.raises(ValueError):
            RunConfig(max_total_tasks=4, lineage_root_number=non_pos)

    with pytest.raises(TypeError):
        RunConfig(max_total_tasks=4, lineage_root_number=1, parent_selection={})  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        RunConfig(max_total_tasks=4, lineage_root_number=1, inspiration={})  # type: ignore[arg-type]


def test_parent_selection_config_validation():
    # Accepting int as float and disabling exploration with (0, 0).
    cfg = ParentSelectionConfig(tau_start=4, tau_end=2, c_local_start=0, c_local_end=0, p_exploit=1, quality_bonus_strength=0)
    assert cfg.tau_start == 4.0
    assert cfg.c_local_start == 0.0 and cfg.c_local_end == 0.0

    # Mixed zero/non-zero c_local is rejected.
    with pytest.raises(ValueError):
        ParentSelectionConfig(c_local_start=0.0, c_local_end=0.5)
    with pytest.raises(ValueError):
        ParentSelectionConfig(c_local_start=1.0, c_local_end=0.0)

    for bad_float in (True, False, "1.0", None):
        with pytest.raises(TypeError):
            ParentSelectionConfig(tau_start=bad_float)  # type: ignore[arg-type]

    for non_finite in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError):
            ParentSelectionConfig(tau_start=non_finite)

    with pytest.raises(ValueError):
        ParentSelectionConfig(tau_end=0.0)
    with pytest.raises(ValueError):
        ParentSelectionConfig(p_exploit=1.1)
    with pytest.raises(ValueError):
        ParentSelectionConfig(p_exploit=-0.1)
    with pytest.raises(ValueError):
        ParentSelectionConfig(quality_bonus_strength=-0.01)
    with pytest.raises(ValueError):
        ParentSelectionConfig(elite_rank_fraction=0.0)
    with pytest.raises(ValueError):
        ParentSelectionConfig(elite_selection_shield=1.5)


def test_inspiration_config_validation():
    cfg = InspirationConfig(inspiration_sample_num=0, p_migrate=0, foreign_elite_num=1, T_start=2, T_end=1)
    assert cfg.inspiration_sample_num == 0
    assert cfg.p_migrate == 0.0

    with pytest.raises(ValueError):
        InspirationConfig(inspiration_sample_num=-1)
    with pytest.raises(TypeError):
        InspirationConfig(inspiration_sample_num=3.0)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        InspirationConfig(foreign_elite_num=0)
    with pytest.raises(ValueError):
        InspirationConfig(p_migrate=1.2)
    with pytest.raises(ValueError):
        InspirationConfig(T_start=0.0)


def test_evaluation_result_validation_and_deep_copy():
    metrics = {"nested": [1, 2]}
    ref = {"bucket": "b", "key": "k"}
    res = EvaluationResult(status="success", fitness=-3, artifact_ref=ref, metrics=metrics, summary="ok")
    assert res.fitness == -3.0

    # Mutating caller dicts must not leak into frozen result.
    metrics["nested"].append(3)
    ref["key"] = "mutated"
    assert res.metrics == {"nested": [1, 2]}
    assert res.artifact_ref == {"bucket": "b", "key": "k"}

    # Zero fitness and empty/None artifact_ref are valid for success and failure.
    assert EvaluationResult(status="success", fitness=0, artifact_ref=None).fitness == 0.0
    assert EvaluationResult(status="success", fitness=1.0, artifact_ref="").artifact_ref == ""
    assert EvaluationResult(status="failure", artifact_ref={"err": "oom"}).artifact_ref == {"err": "oom"}

    with pytest.raises(ValueError):
        EvaluationResult(status="success")  # missing fitness
    with pytest.raises(ValueError):
        EvaluationResult(status="other", fitness=1.0)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        EvaluationResult(status="success", fitness=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        EvaluationResult(status="success", fitness=math.nan)
    with pytest.raises(TypeError):
        EvaluationResult(status="failure", metrics={1: "bad"})  # type: ignore[dict-item]


def test_output_dataclasses_copy_containers():
    m = {"a": [1]}
    r = {"p": "v"}
    cand = Candidate(task_id=1, artifact_ref=r, fitness=1.0, metrics=m)
    insp = Candidate(task_id=2, artifact_ref=r, fitness=2.0, metrics=m)
    ctx = EvolutionContext(task_id=3, phase="evolution", parent=cand, inspirations=(insp,))

    m["a"].append(2)
    r["p"] = "changed"
    assert cand.metrics == {"a": [1]}
    assert cand.artifact_ref == {"p": "v"}
    assert ctx.parent is not None and ctx.parent.metrics == {"a": [1]}
    assert ctx.inspirations[0].artifact_ref == {"p": "v"}
    assert isinstance(EvolutionController, type)
    assert isinstance(EvolutionRun, type)
