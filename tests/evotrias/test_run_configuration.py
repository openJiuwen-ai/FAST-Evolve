# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for decoupled run-shape configuration.

``lineage_root_number`` (root-phase mint cap: at most this many tasks exist
until all of them finish) and ``max_concurrent_tasks`` (in-flight target,
enforced in every phase) are independent knobs recorded by ``configure_run``
and consumed by ``check_convergence``.
"""

from __future__ import annotations

import json

import pytest

from evotrias import scheduler as sched
from evotrias.db import paths
from evotrias.db.attempts import AttemptRecord, Attempts
from evotrias.db.config import Config
from evotrias.db.run_state import RunState
from evotrias.evolve_ctrl import controller as ctrl
from evotrias.mcp import public_tools as public_tools_module

RUN_ID = "run_shape_test"


@pytest.fixture
def run_env(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("EVOTRIAS_NOTES_ENABLED", "0")
    monkeypatch.setattr(
        public_tools_module,
        "start_dashboard",
        lambda run_id=None, **kwargs: type(
            "FakeDashboard",
            (),
            {"url": "http://127.0.0.1:4000", "port": 4000, "run_url": staticmethod(lambda rid=None: f"http://127.0.0.1:4000/?run={rid}" if rid else "http://127.0.0.1:4000")},
        )(),
    )
    yield


def _start_one_task(run_id: str, agent_id: str) -> str:
    """Walk one pool task through allocate -> queue -> start."""
    task_id = sched.allocate_task(run_id)
    sched.queue_task(run_id, task_id, agent_id)
    sched.start_task(run_id, agent_id)
    return task_id


def _finish_one_task(run_id: str, agent_id: str, *, fitness=1.0) -> str:
    """Walk one pool task through allocate -> queue -> start -> complete."""
    task_id = _start_one_task(run_id, agent_id)
    sched.complete_task(run_id, task_id, fitness)
    return task_id


def test_configure_run_records_and_returns_run_shape(run_env):
    result = public_tools_module.evolve_configure_run(
        RUN_ID,
        max_total_tasks=30,
        lineage_root_number=6,
        max_concurrent_tasks=2,
        task_description="decouple the knobs",
    )

    assert result["configured"] is True
    assert result["max_total_tasks"] == 30
    assert result["lineage_root_number"] == 6
    assert result["max_concurrent_tasks"] == 2
    config = Config(RUN_ID)
    assert (
        config.budget.max_total_tasks,
        config.scheduler.lineage_root_number,
        config.scheduler.max_concurrent_tasks,
    ) == (30, 6, 2)


def test_configure_run_returns_locked_config_with_message(run_env):
    knobs = {"max_total_tasks": 30, "lineage_root_number": 6, "max_concurrent_tasks": 2}
    first = ctrl.configure_run(RUN_ID, {"task_description": "first"}, knobs)
    second = ctrl.configure_run(
        RUN_ID,
        {"task_description": "second"},
        {"max_total_tasks": 99, "lineage_root_number": 1, "max_concurrent_tasks": 9},
    )

    assert first[0] is True and first[2] == "Run configured."
    assert second[0] is False and second[2]
    assert second[1].budget.max_total_tasks == 30
    assert second[1].scheduler.lineage_root_number == 6
    assert RunState(RUN_ID).task_description == "first"


def test_configure_run_is_locked_in_process(run_env):
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=6, max_concurrent_tasks=2)
    second = public_tools_module.evolve_configure_run(
        RUN_ID, max_total_tasks=99, lineage_root_number=1, max_concurrent_tasks=9
    )

    assert second["configured"] is False
    assert second["max_total_tasks"] == 30
    assert second["lineage_root_number"] == 6
    assert second["max_concurrent_tasks"] == 2


def test_configure_run_is_locked_across_process_restarts(run_env):
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=6, max_concurrent_tasks=2)
    # Nothing is cached in-process: the lock is config.json on disk, so a
    # restarted MCP server sees exactly the same answer.
    second = public_tools_module.evolve_configure_run(
        RUN_ID, max_total_tasks=99, lineage_root_number=1, max_concurrent_tasks=9
    )

    assert second["configured"] is False
    assert second["max_total_tasks"] == 30
    assert second["lineage_root_number"] == 6
    assert second["max_concurrent_tasks"] == 2


def test_invalid_run_shape_values_are_clamped(run_env):
    result = public_tools_module.evolve_configure_run(RUN_ID, lineage_root_number=0, max_concurrent_tasks=-2)

    assert result["lineage_root_number"] == 1
    assert result["max_concurrent_tasks"] == 1


@pytest.mark.parametrize(
    ("max_total_tasks", "lineage_root_number", "rounds"),
    [
        (50, 4, (10, 11, 50)),  # the baseline the defaults were tuned for
        (100, 8, (20, 21, 100)),
        (20, 2, (4, 5, 20)),
        (5, 5, (5, 6, 6)),  # warmup capped at the budget: Notes stay idle
    ],
)
def test_notes_rounds_scale_with_roots_and_budget(run_env, max_total_tasks, lineage_root_number, rounds):
    ctrl.configure_run(
        RUN_ID,
        {"task_description": "scale notes"},
        {"max_total_tasks": max_total_tasks, "lineage_root_number": lineage_root_number, "max_concurrent_tasks": 2},
    )

    notes = Config(RUN_ID).notes
    assert (notes.warmup_tasks, notes.active_start_round, notes.active_end_round) == rounds


@pytest.mark.parametrize(
    ("lineage_root_number", "window_patience"),
    [
        (1, (3, 2)),  # both floors
        (3, (4, 3)),
        (4, (5, 4)),  # the baseline the defaults were tuned for
        (8, (10, 8)),
    ],
)
def test_plateau_scales_with_roots(run_env, lineage_root_number, window_patience):
    ctrl.configure_run(
        RUN_ID,
        {"task_description": "scale plateau"},
        {"max_total_tasks": 50, "lineage_root_number": lineage_root_number, "max_concurrent_tasks": 2},
    )

    plateau = Config(RUN_ID).plateau
    assert (plateau.window, plateau.patience) == window_patience


def test_scaling_rules_are_persisted_with_the_run(run_env, tmp_path):
    ctrl.configure_run(
        RUN_ID,
        {"task_description": "persist scaling rules"},
        {"max_total_tasks": 50, "lineage_root_number": 4, "max_concurrent_tasks": 2},
    )

    saved = json.loads((tmp_path / paths.run_dir(RUN_ID) / paths.CONFIG).read_text(encoding="utf-8"))
    assert saved["notes"]["warmup_budget_fraction"] == 0.12
    assert (
        saved["plateau"]["base_root_number"],
        saved["plateau"]["min_window"],
        saved["plateau"]["min_patience"],
    ) == (4, 3, 2)


def test_root_phase_caps_minting_and_barrier_gates_evolution(run_env):
    # max_concurrent_tasks=2, lineage_root_number=3: create 2, then 1, then
    # wait for all 3 roots before evolution tasks flow at concurrency 2.
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=3, max_concurrent_tasks=2)

    def check():
        result = public_tools_module.evolve_check_convergence(RUN_ID, concurrency=2)
        assert result["action"] == "continue"
        return result["tasks_to_create"]

    assert check() == 2  # root fill respects the concurrency cap, not 3
    _finish_one_task(RUN_ID, "agent_0")
    assert check() == 1  # top back to 2 in flight, but mint no 4th root
    assert check() == 0  # barrier: all 3 roots minted, 2 still unfinished
    _finish_one_task(RUN_ID, "agent_1")
    assert check() == 0  # barrier: 1 root still unfinished
    _finish_one_task(RUN_ID, "agent_2")
    assert check() == 2  # every root finished: evolution fill to concurrency
    _finish_one_task(RUN_ID, "agent_3")
    assert check() == 1  # steady state: top up to 2 after each completion
    # check_convergence rewrites run state; the recorded shape lives in
    # config.json and must be untouched by it.
    config = Config(RUN_ID)
    assert (
        config.budget.max_total_tasks,
        config.scheduler.lineage_root_number,
        config.scheduler.max_concurrent_tasks,
    ) == (30, 3, 2)


def test_small_root_budget_finishes_before_wider_concurrency(run_env):
    # max_concurrent_tasks=3, lineage_root_number=2: create 2, wait for both,
    # then evolution tasks flow at concurrency 3.
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=2, max_concurrent_tasks=3)

    def check():
        result = public_tools_module.evolve_check_convergence(RUN_ID, concurrency=3)
        assert result["action"] == "continue"
        return result["tasks_to_create"]

    assert check() == 2  # root budget caps the fill below concurrency 3
    _finish_one_task(RUN_ID, "agent_0")
    assert check() == 0  # barrier: the other root is still unfinished
    _finish_one_task(RUN_ID, "agent_1")
    assert check() == 3  # both roots finished: evolution fill to concurrency
    _finish_one_task(RUN_ID, "agent_2")
    assert check() == 1  # steady state: top up to 3 after each completion


def test_check_convergence_rejects_non_positive_concurrency(run_env):
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=1, max_concurrent_tasks=3)

    with pytest.raises(ValueError, match="concurrency must be a positive integer"):
        public_tools_module.evolve_check_convergence(RUN_ID, concurrency=0)
    with pytest.raises(ValueError, match="concurrency must be a positive integer"):
        public_tools_module.evolve_check_convergence(RUN_ID, concurrency=-2)


def test_root_tasks_get_no_parent_even_after_early_root_success(run_env):
    # max_concurrent_tasks=2, lineage_root_number=3: task_003 is minted after
    # task_001 already succeeded, yet it is still a root — no parent, no
    # inspirations, regardless of success pool content.
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=3, max_concurrent_tasks=2)
    assert public_tools_module.evolve_check_convergence(RUN_ID, concurrency=2)["tasks_to_create"] == 2
    task_1 = _start_one_task(RUN_ID, "agent_0")
    task_2 = _start_one_task(RUN_ID, "agent_1")
    Attempts(RUN_ID).append(
        AttemptRecord(
            id="attempt_001",
            run_id=RUN_ID,
            task_id=task_1,
            subagent_id="agent",
            artifact_ref="a.py",
            parent_id=None,
            inspiration_ids=[],
            generation=0,
            verification_result={"status": "success", "fitness": 1.0},
            in_success_pool=True,
        )
    )
    sched.complete_task(RUN_ID, task_1, fitness=1.0)

    assert public_tools_module.evolve_check_convergence(RUN_ID, concurrency=2)["tasks_to_create"] == 1
    task_3 = _start_one_task(RUN_ID, "agent_2")

    root_parent = public_tools_module.evolve_select_parent(RUN_ID, task_3)
    assert root_parent["parent_id"] is None
    assert public_tools_module.evolve_select_inspirations(RUN_ID, task_3) == {"inspirations": []}

    sched.complete_task(RUN_ID, task_2, fitness=0.5)
    sched.complete_task(RUN_ID, task_3, fitness=0.7)
    assert public_tools_module.evolve_check_convergence(RUN_ID, concurrency=2)["tasks_to_create"] == 2
    task_4 = _start_one_task(RUN_ID, "agent_3")

    # Evolution tasks select parents normally once every root has finished.
    assert public_tools_module.evolve_select_parent(RUN_ID, task_4)["parent_id"] == task_1


def test_restarted_controller_recovers_recorded_config(run_env):
    public_tools_module.evolve_configure_run(RUN_ID, max_total_tasks=30, lineage_root_number=6, max_concurrent_tasks=2)

    restarted = Config(RUN_ID)

    assert restarted.budget.max_total_tasks == 30
    assert restarted.scheduler.lineage_root_number == 6
    assert restarted.scheduler.max_concurrent_tasks == 2
