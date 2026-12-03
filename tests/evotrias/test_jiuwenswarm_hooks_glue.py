# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for evotrias.hooks.jiuwenswarm glue (scheduler), work mode.

Payload fixtures mirror what jiuwenswarm's UserHookRail sends (workswarm 0.2.8,
facts H-77, H-94): ``{event, tool_name, tool_input, tool_result?, error?, session_id,
subagent_type?}``.  Host properties that shape the cases here:

* the orchestrator dispatches executors with the synchronous ``task_tool``
  (``subagent_type`` + ``task_description``), called directly;
* the rail reaches into subagents: a call inside an executor carries
  ``subagent_type`` and the sub-session id ``{parent}_sub_{type}_{hex8}``;
* MCP tools reach the orchestrator through the ``tool_call`` proxy (``{name, args}``);
* a failed call fires ``PostToolUseFailure`` (with ``error``) and then ``PostToolUse``
  (with ``success: false``); an executor's Stop arrives just before its dispatch returns.
"""

from __future__ import annotations

import importlib
import json
import os

import pytest

from evotrias import scheduler as sched
from evotrias.db.agent_index import AgentInfo
from evotrias.db.attempts import AttemptRecord, Attempts
from evotrias.db.session_map import SessionMap
from evotrias.enums_and_consts import Agents
from evotrias.hooks import broker, hook_manager
from evotrias.hooks.jiuwenswarm import scheduler_hooks as jw_glue

_PARENT = "web_1a21b1dc93e_7d6dedfa91fb"
_EXECUTOR = "evotrias-task-executor"
_SUB = f"{_PARENT}_sub_{_EXECUTOR}_7fa25646"


def _record_success(run_id: str, task_id: str, fitness: float) -> None:
    """Stand in for the controller's record_attempt: one successful attempt on disk."""
    Attempts(run_id).append(
        AttemptRecord(
            id="attempt_001",
            run_id=run_id,
            task_id=task_id,
            subagent_id="agent",
            artifact_ref=f"evotrias_runs/{run_id}/tasks/{task_id}/attempts/attempt_001/solution.py",
            parent_id=None,
            inspiration_ids=[],
            generation=0,
            verification_result={"status": "success", "fitness": fitness},
            in_success_pool=True,
        )
    )


def _fitness(bucket):
    return {tid: done.fitness for tid, done in bucket.items()}


@pytest.fixture
def tmp_env(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    os.makedirs(repo, exist_ok=True)
    # .evotrias is cwd-relative: chdir into the temp dir so db state lands there.
    monkeypatch.chdir(repo)
    # Reset handler registry and re-import the glue module so its @register
    # side effects repopulate the broker against a clean slate.
    broker._handlers.clear()
    importlib.reload(jw_glue)
    return repo


@pytest.fixture
def run(tmp_env):
    """An orchestrator session driving run-Z, with two created tasks."""
    sched.remember_session_run(_PARENT, "run-Z")
    sched.top_up_tasks("run-Z", target=2, max_tasks=100)
    return "run-Z"


def _dispatch(subagent=_EXECUTOR, **overrides):
    """task_tool arguments of an orchestrator dispatching one agent."""
    return {
        "subagent_type": subagent,
        "task_description": "task_description: evolve circle-packing\nmax_attempts: 10",
        **overrides,
    }


def _event(event, tool_name, tool_input, session=_PARENT, **extra):
    return {"event": event, "tool_name": tool_name, "tool_input": tool_input, "session_id": session, **extra}


def _pre(tool_input, tool_name="task_tool"):
    return hook_manager.dispatch("jiuwenswarm", "pre_tool_use", _event("PreToolUse", tool_name, tool_input))


def _post(tool_input, tool_result, tool_name="task_tool", session=_PARENT, **extra):
    payload = _event("PostToolUse", tool_name, tool_input, session, tool_result=tool_result, **extra)
    return hook_manager.dispatch("jiuwenswarm", "post_tool_use", payload)


def _failure(tool_input, error, tool_name="task_tool"):
    payload = _event("PostToolUseFailure", tool_name, tool_input, error=error)
    return hook_manager.dispatch("jiuwenswarm", "post_tool_use_failure", payload)


def _stop(session=_SUB, subagent=_EXECUTOR, final="done"):
    payload = {"event": "Stop", "session_id": session, "subagent_type": subagent, "final_response": final}
    return hook_manager.dispatch("jiuwenswarm", "stop", payload)


def _select_parent(task_id, run_id="run-Z", session=_SUB):
    """The executor's first control-plane call, made directly in its sub-session."""
    return _post(
        {"run_id": run_id, "task_id": task_id},
        {"success": True, "data": {"parent": None}},
        tool_name="mcp_evotrias_select_parent",
        session=session,
        subagent_type=_EXECUTOR,
    )


def _stamped():
    """Dispatch one executor and return the arguments the host actually ran it with."""
    return _pre(_dispatch())["modifiedInput"]


_DONE = {"success": True, "data": {"output": "report", "agent_id": "subagent_evotrias-task-executor"}}


# ---- configure_run: session -> run registration ----


def test_configure_run_records_session_run(tmp_env):
    out = _post(
        {"name": "mcp_evotrias_configure_run", "args": {"run_id": "run-9", "max_total_tasks": 2}},
        {"success": True, "data": {"name": "mcp_evotrias_configure_run", "result": {"configured": True}}},
        tool_name="tool_call",
    )

    assert out is None
    assert sched.lookup_run_by_session(_PARENT) == "run-9"


# ---- allocation ----


def test_allocation_stamps_only_the_task_description(run):
    args = _pre(_dispatch())["modifiedInput"]

    # task_tool's schema has no slot for a task id: the stamp rides in the prompt, nothing else is added
    assert set(args) == {"subagent_type", "task_description"}
    assert args["task_description"].endswith("\nrun_id:run-Z\ntask_id:task_001\n")
    snap = sched.pool_snapshot("run-Z")
    assert snap.pending == ["task_001"] and snap.created == ["task_002"]


def test_allocation_through_the_progressive_proxy_repacks_the_envelope(run):
    out = _pre({"name": "task_tool", "args": _dispatch()}, tool_name="tool_call")

    assert out["modifiedInput"]["name"] == "task_tool"
    assert out["modifiedInput"]["args"]["task_description"].endswith("task_id:task_001\n")


def test_allocation_tolerates_json_string_tool_input(run):
    # PreToolUse hands the hook its tool input as a JSON string (facts H-77)
    out = _pre(json.dumps(_dispatch()))

    assert out["modifiedInput"]["task_description"].endswith("task_id:task_001\n")


def test_an_already_stamped_dispatch_does_not_allocate_again(run):
    # the proxy's second event, or a retry of a call that never ran: its stamp names a pending task
    assert _pre(_stamped()) is None

    assert sched.pool_snapshot("run-Z").pending == ["task_001"]
    assert sched.pool_snapshot("run-Z").created == ["task_002"]


@pytest.mark.parametrize("guessed", ["task_002", "task_009"], ids=["created-task", "unknown-task"])
def test_a_stamp_the_model_wrote_itself_is_replaced_by_an_allocation(run, guessed):
    # Seen on the host: the orchestrator copies the stamp format from an earlier dispatch
    # and guesses the next id.  Only the allocation hands out task ids.
    written = _dispatch(
        task_description=f"task_description: evolve circle-packing\nmax_attempts: 10\nrun_id:run-Z\ntask_id:{guessed}"
    )

    args = _pre(written)["modifiedInput"]

    assert args["task_description"] == (
        "task_description: evolve circle-packing\nmax_attempts: 10\nrun_id:run-Z\ntask_id:task_001\n"
    )
    snap = sched.pool_snapshot("run-Z")
    assert snap.pending == ["task_001"] and snap.created == ["task_002"]


def test_a_copied_stamp_of_a_running_task_is_replaced_too(run):
    first = _background()
    copy = _dispatch(task_description=first["task_description"])  # the model reuses the whole text

    args = _pre(copy)["modifiedInput"]

    assert args["task_description"].count("task_id:") == 1
    assert args["task_description"].endswith("task_id:task_002\n")


def test_a_dispatch_with_no_task_waiting_is_blocked(run):
    _pre(_dispatch())
    _pre(_dispatch())

    out = _pre(_dispatch())

    assert out["decision"] == "block" and "tasks_to_create" in out["reason"]
    assert "modifiedInput" not in out
    assert sched.pool_snapshot("run-Z").pending == ["task_001", "task_002"]


def test_non_executor_dispatches_are_not_allocated(run):
    assert _pre(_dispatch(subagent="evotrias-init-explorer")) is None
    assert _pre(_dispatch(subagent="general-purpose")) is None
    assert sched.pool_snapshot("run-Z").pending == []


def test_dispatch_outside_a_run_is_left_alone(tmp_env):
    assert _pre(_dispatch()) is None


# ---- the synchronous path: the dispatch returns once the executor is done ----


def test_finished_dispatch_binds_and_settles_from_attempts(run):
    stamped = _stamped()
    _record_success("run-Z", "task_001", 0.9985)

    assert _post(stamped, _DONE) is None

    assert sched.lookup_agent("run-Z", "sync:task_001") == AgentInfo(Agents.TASK_EXECUTOR, {"task_id": "task_001"})
    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.9985}
    assert snap.pending == [] and snap.queued == {} and snap.running == {}


def test_finished_dispatch_without_a_successful_attempt_fails_the_task(run):
    _post(_stamped(), _DONE)

    snap = sched.pool_snapshot("run-Z")
    assert "task_001" in snap.failed and snap.running == {}


def test_an_unstamped_dispatch_never_binds_anything(run):
    # Only the allocation's stamp names a task; without it there is nothing to settle.
    _stamped()
    _record_success("run-Z", "task_001", 0.5)

    _post(_dispatch(), _DONE)

    assert sched.lookup_agent("run-Z", "sync:task_001") is None
    assert sched.pool_snapshot("run-Z").pending == ["task_001"]


def test_truncated_executor_round_is_named_in_the_fail_reason(run):
    # A task-loop round cut at completion_timeout comes back as a *successful*
    # dispatch carrying the notice (observed under code mode; the patch Rail turns
    # the task loop off, but the reason stays self-explaining if it ever recurs).
    _post(_stamped(), {"success": True, "data": {"output": "Task loop round timed out after 600 seconds."}})

    reason = sched.pool_snapshot("run-Z").failed["task_001"].reason
    assert "truncated by the host" in reason and "600 seconds" in reason


# ---- binding inside the executor, then settlement ----


def test_select_parent_in_the_executor_binds_its_sub_session(run):
    _stamped()

    _select_parent("task_001")

    assert sched.lookup_agent("run-Z", _SUB) == AgentInfo(Agents.TASK_EXECUTOR, {"task_id": "task_001"})
    assert sched.lookup_run_by_session(_SUB) == "run-Z"
    assert list(sched.pool_snapshot("run-Z").running) == ["task_001"]


def test_stop_then_dispatch_return_settle_the_task_once(run):
    # Observed order: select_parent, ..., the executor's Stop, then its dispatch returns.
    stamped = _stamped()
    _select_parent("task_001")
    _record_success("run-Z", "task_001", 0.7)

    _stop()
    _post(stamped, _DONE)

    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.7}
    assert snap.failed == {}
    # one task, one agent: the return did not bind a second, synthetic one
    assert sched.lookup_agent("run-Z", "sync:task_001") is None


def test_dispatch_return_settles_a_task_bound_in_the_sub_session(run):
    stamped = _stamped()
    _select_parent("task_001")
    _record_success("run-Z", "task_001", 0.6)

    _post(stamped, _DONE)

    assert _fitness(sched.pool_snapshot("run-Z").completed) == {"task_001": 0.6}
    assert sched.lookup_agent("run-Z", "sync:task_001") is None


@pytest.mark.parametrize(
    ("final", "reason"),
    [
        # an answer or an error: the host hands over the invoke result, whose text is output
        ({"output": "Let me proceed to Step 7.", "result_type": "answer"}, "Let me proceed to Step 7."),
        # an interrupt result has no output: kept whole, so the reason still says interrupt
        (
            {"result_type": "interrupt", "interrupt_ids": ["i1"]},
            "{'result_type': 'interrupt', 'interrupt_ids': ['i1']}",
        ),
        (None, "no successful attempt recorded on agent stop"),
        ("plain text", "plain text"),
    ],
    ids=["answer", "interrupt", "none", "string"],
)
def test_stop_without_a_success_fails_the_task_with_the_executors_last_words(run, final, reason):
    _stamped()
    _select_parent("task_001")

    _stop(final=final)

    assert sched.pool_snapshot("run-Z").failed["task_001"].reason == reason


def test_stop_of_an_executor_that_never_bound_leaves_settlement_to_the_return(run):
    stamped = _stamped()
    _record_success("run-Z", "task_001", 0.4)

    _stop()
    assert list(sched.pool_snapshot("run-Z").pending) == ["task_001"]

    _post(stamped, _DONE)
    assert _fitness(sched.pool_snapshot("run-Z").completed) == {"task_001": 0.4}


def test_select_parent_with_a_run_the_parent_does_not_drive_is_ignored(run):
    _stamped()

    _select_parent("task_001", run_id="run-OTHER")

    assert sched.lookup_agent("run-OTHER", _SUB) is None
    assert sched.pool_snapshot("run-Z").pending == ["task_001"]


def test_select_parent_for_a_task_that_is_not_waiting_binds_nothing(run):
    # a task id the run never handed out (or one already bound elsewhere)
    _select_parent("task_002")

    assert sched.lookup_agent("run-Z", _SUB) is None
    assert sched.pool_snapshot("run-Z").created == ["task_001", "task_002"]


def test_select_parent_from_the_orchestrator_is_not_a_binding(run):
    _stamped()
    _post(
        {"name": "mcp_evotrias_select_parent", "args": {"run_id": "run-Z", "task_id": "task_001"}},
        {"success": True},
        tool_name="tool_call",
    )

    assert sched.lookup_agent("run-Z", _PARENT) is None


def test_stop_of_the_orchestrator_is_ignored(run):
    assert _stop(session=_PARENT, subagent=None) is None


# ---- a dispatch call that fails ----


def test_raised_dispatch_settles_the_task_the_executor_finished(run):
    # A call-level deadline can fire while the executor keeps running and records its
    # attempt through MCP; the task must not stay pending, holding a concurrency slot.
    stamped = _stamped()
    _record_success("run-Z", "task_001", 0.3929)

    assert _failure(stamped, "Tool 'task_tool' timed out after 3600.0s") is None

    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.3929}
    assert snap.pending == [] and snap.running == {}
    assert sched.top_up_tasks("run-Z", target=2, max_tasks=100) == ["task_003"]


def test_raised_dispatch_with_no_attempt_gives_the_task_back(run):
    # Nothing ran: the task goes back to the head of created, so the model's retry,
    # stamped or not, is allocated that same task.
    stamped = _stamped()

    _failure(stamped, "deferred tool rejected")
    _post(stamped, {"success": False, "error": "deferred tool rejected"})

    snap = sched.pool_snapshot("run-Z")
    assert snap.pending == [] and snap.created == ["task_001", "task_002"]
    assert snap.completed == {} and snap.failed == {}
    retried = _pre(stamped)["modifiedInput"]
    assert retried["task_description"].count("task_id:") == 1
    assert retried["task_description"].endswith("task_id:task_001\n")


def test_failure_and_the_post_event_that_follows_it_settle_once(run):
    # The host fires PostToolUseFailure and then PostToolUse (success false) for one failure.
    stamped = _stamped()
    _record_success("run-Z", "task_001", 0.77)

    for _ in range(2):
        _failure(stamped, "timed out")
        _post(stamped, {"success": False, "error": "timed out"})

    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.77}
    assert snap.failed == {}


def test_failure_on_an_unrelated_tool_is_ignored(run):
    assert _failure({"command": "ls"}, "boom", tool_name="bash") is None
    assert SessionMap().sessions == {_PARENT: "run-Z"}


# ---- background dispatch (the evotrias_background_dispatch extension) ----


def _started(task_id):
    """What the extension answers a background dispatch with: the executor has only started."""
    text = f"[background] {_EXECUTOR} started in the background (task_id: {task_id}). Call evotrias_background_wait"
    return {"success": True, "data": {"output": text}}


def _waited(*entries, running=0):
    """evotrias_background_wait's answer: (task_id, subagent_type, status) per finished dispatch."""
    lines = [f"{len(entries)} finished, {running} still running."]
    for task_id, subagent, status in entries:
        lines.append(f"- task_id: {task_id} | {subagent} | {status} | 42s\n  result: report of {task_id}")
    return _post(
        {"timeout_s": 600}, {"success": True, "data": {"content": "\n".join(lines)}}, "evotrias_background_wait"
    )


def _background():
    """Dispatch one executor in the background; the stamped arguments it ran with."""
    stamped = _pre(_dispatch(background=True))["modifiedInput"]
    assert stamped["background"] is True  # the flag rides along untouched
    _post(stamped, _started("task_001"))
    return stamped


def test_a_started_background_dispatch_runs_its_task_until_the_executor_names_itself(run):
    _background()

    snap = sched.pool_snapshot("run-Z")
    assert snap.pending == [] and snap.running["task_001"].agent_id == "background:task_001"
    assert snap.completed == {} and snap.failed == {}

    _select_parent("task_001")

    assert sched.pool_snapshot("run-Z").running["task_001"].agent_id == _SUB
    assert sched.lookup_agent("run-Z", _SUB) == AgentInfo(Agents.TASK_EXECUTOR, {"task_id": "task_001"})
    assert sched.lookup_run_by_session(_SUB) == "run-Z"


def test_the_executors_stop_settles_a_task_it_took_over(run):
    _background()
    _select_parent("task_001")
    _record_success("run-Z", "task_001", 0.66)

    _stop()

    assert _fitness(sched.pool_snapshot("run-Z").completed) == {"task_001": 0.66}


def test_the_wait_settles_a_background_task_whose_executor_never_named_itself(run):
    _background()

    _waited(("task_001", _EXECUTOR, "error"))

    snap = sched.pool_snapshot("run-Z")
    assert list(snap.failed) == ["task_001"] and snap.running == {}


def test_a_second_executor_cannot_take_over_a_task_held_by_another(run):
    _background()
    _select_parent("task_001")
    other = f"{_PARENT}_sub_{_EXECUTOR}_0badc0de"

    _select_parent("task_001", session=other)

    assert sched.pool_snapshot("run-Z").running["task_001"].agent_id == _SUB
    assert sched.lookup_agent("run-Z", other) is None


def test_the_model_guessing_a_task_id_no_longer_strands_it(run):
    # The third Web trial: the second dispatch carried a stamp the orchestrator wrote,
    # the allocation skipped it, and the task stayed created although its executor ran.
    first = _background()
    guessed = _dispatch(background=True, task_description=first["task_description"].replace("task_001", "task_002"))
    second = _pre(guessed)["modifiedInput"]
    _post(second, _started("task_002"))
    _select_parent("task_002")
    _record_success("run-Z", "task_002", 0.95)

    _waited(("task_002", _EXECUTOR, "ok"), ("task_001", _EXECUTOR, "ok"), running=0)

    snap = sched.pool_snapshot("run-Z")
    assert snap.created == [] and snap.pending == [] and snap.running == {}
    assert _fitness(snap.completed) == {"task_002": 0.95} and list(snap.failed) == ["task_001"]


def test_the_wait_settles_each_executor_it_reports_finished(run):
    stamped = _pre(_dispatch(background=True))["modifiedInput"]
    _post(stamped, _started("task_001"))
    second = _pre(_dispatch(background=True))["modifiedInput"]
    _post(second, _started("task_002"))
    _record_success("run-Z", "task_001", 0.91)

    _waited(("task_001", _EXECUTOR, "ok"), ("task_002", _EXECUTOR, "timeout"))

    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.91}
    assert list(snap.failed) == ["task_002"]
    assert "timeout" in snap.failed["task_002"].reason


def test_the_wait_settles_a_task_its_executor_bound_and_stopped_once(run):
    _background()
    _select_parent("task_001")
    _record_success("run-Z", "task_001", 0.5)

    _stop()
    _waited(("task_001", _EXECUTOR, "ok"))
    _waited(("task_001", _EXECUTOR, "ok"))

    snap = sched.pool_snapshot("run-Z")
    assert _fitness(snap.completed) == {"task_001": 0.5}
    assert snap.running == {} and snap.failed == {}


def test_the_wait_ignores_other_subagents_and_other_sessions(run):
    _background()

    _waited(("bg-1a2b3c4d", "general-purpose", "ok"))
    _post(
        {"timeout_s": 5},
        {
            "success": True,
            "data": {"content": f"1 finished, 0 still running.\n- task_id: task_001 | {_EXECUTOR} | ok | 1s"},
        },
        "evotrias_background_wait",
        session="another_session",
    )

    assert list(sched.pool_snapshot("run-Z").running) == ["task_001"]
