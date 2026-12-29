# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for evotrias.hooks.deepseek scheduler glue."""

from __future__ import annotations

import importlib
import os

import pytest

from evotrias import scheduler as sched
from evotrias.db.attempts import AttemptRecord, Attempts
from evotrias.db.session_map import SessionMap
from evotrias.enums_and_consts import Agents
from evotrias.hooks import broker, hook_manager
from evotrias.hooks.deepseek import scheduler_hooks as ds_glue

_PARENT = "dsh-session-root-001"
_CHILD = "dsh-child-exec-001"
_EXECUTOR = "evotrias-task-executor"


def _record_success(run_id: str, task_id: str, fitness: float) -> None:
    Attempts(run_id).append(
        AttemptRecord(
            id="attempt_001",
            run_id=run_id,
            task_id=task_id,
            subagent_id=_CHILD,
            artifact_ref=f"runs/{run_id}/tasks/{task_id}/attempts/attempt_001/solution.py",
            parent_id=None,
            inspiration_ids=[],
            generation=0,
            verification_result={"status": "success", "fitness": fitness},
            in_success_pool=True,
        )
    )


@pytest.fixture
def tmp_env(monkeypatch, tmp_path):
    repo = tmp_path / "dsh_home"
    os.makedirs(repo, exist_ok=True)
    monkeypatch.chdir(repo)
    broker._handlers.clear()
    importlib.reload(ds_glue)
    return repo


@pytest.fixture
def run(tmp_env):
    sched.remember_session_run(_PARENT, "run-ds-1")
    sched.top_up_tasks("run-ds-1", target=2, max_tasks=10)
    return "run-ds-1"


def _pre(subagent_type=_EXECUTOR, session_id=_PARENT, agent_id=_CHILD, tool_name="evotrias_dispatch"):
    payload = {
        "tool_name": tool_name,
        "tool_input": {
            "subagent_type": subagent_type,
            "prompt": "task_description: evolve circle-packing\nmax_attempts: 10",
            "background": True,
        },
        "session_id": session_id,
        "agent_id": agent_id,
    }
    return hook_manager.dispatch("deepseek", "pre_tool_use", payload)


def _end(agent_id=_CHILD, session_id=_PARENT, run_id="run-ds-1", stop_reason="completed", last_msg=""):
    payload = {
        "session_id": session_id,
        "agent_id": agent_id,
        "stop_reason": stop_reason,
        "last_assistant_message": last_msg,
    }
    if run_id is not None:
        payload["run_id"] = run_id
    return hook_manager.dispatch("deepseek", "subagent_end", payload)


def test_post_tool_use_records_session_run_for_configure_run(tmp_env):
    payload = {
        "tool_name": "mcp__evotrias__configure_run",
        "tool_input": {"run_id": "run-abc"},
        "session_id": _PARENT,
    }

    hook_manager.dispatch("deepseek", "post_tool_use", payload)

    assert SessionMap().sessions[_PARENT] == "run-abc"


def test_post_tool_use_ignores_other_tools(tmp_env):
    payload = {
        "tool_name": "mcp__evotrias__check_convergence",
        "tool_input": {"run_id": "run-abc"},
        "session_id": _PARENT,
    }

    hook_manager.dispatch("deepseek", "post_tool_use", payload)

    assert SessionMap().sessions == {}


def test_pre_tool_use_allocates_queues_starts_and_indexes_executor_in_one_step(run):
    res = _pre()

    assert res == {"run_id": run, "task_id": "task_001"}
    pool = sched.pool_snapshot(run)
    assert pool.created == ["task_002"]
    assert pool.pending == []
    assert pool.queued == {}
    assert set(pool.running) == {"task_001"}
    assert pool.running["task_001"].agent_id == _CHILD
    info = sched.lookup_agent(run, _CHILD)
    assert info is not None
    assert info.agent_type == Agents.TASK_EXECUTOR
    assert info.attrs["task_id"] == "task_001"


@pytest.mark.parametrize("role", ["evotrias-init-explorer", "evotrias-meta-guidance-generator"])
def test_pre_tool_use_ignores_non_executor_roles(run, role):
    assert _pre(subagent_type=role) is None
    assert sched.pool_snapshot(run).created == ["task_001", "task_002"]


def test_pre_tool_use_blocks_when_created_pool_is_exhausted(run):
    assert _pre(agent_id="child-1") == {"run_id": run, "task_id": "task_001"}
    assert _pre(agent_id="child-2") == {"run_id": run, "task_id": "task_002"}

    blocked = _pre(agent_id="child-3")

    assert blocked is not None
    assert blocked["decision"] == "block"
    assert "No evotrias task" in blocked["reason"]
    assert sched.lookup_agent(run, "child-3") is None


def test_pre_tool_use_ignores_unknown_session(tmp_env):
    assert _pre(session_id="unknown-session") is None


def test_subagent_end_completes_task_when_successful_attempt_exists(run):
    _pre()
    _record_success(run, "task_001", fitness=2.635)

    _end()

    pool = sched.pool_snapshot(run)
    assert pool.running == {}
    assert "task_001" in pool.completed
    assert pool.completed["task_001"].fitness == 2.635


def test_subagent_end_fails_task_without_successful_attempt_and_resolves_run_by_session(run):
    _pre()

    _end(run_id=None, stop_reason="error", last_msg="startActivation failed: boom")

    pool = sched.pool_snapshot(run)
    assert pool.running == {}
    assert "task_001" in pool.failed
    assert "startActivation failed: boom" in pool.failed["task_001"].reason


def test_subagent_end_is_idempotent_on_duplicate_settlement(run):
    _pre()
    _record_success(run, "task_001", fitness=1.5)

    _end()
    _end(stop_reason="error", last_msg="late duplicate")

    pool = sched.pool_snapshot(run)
    assert "task_001" in pool.completed
    assert pool.failed == {}
