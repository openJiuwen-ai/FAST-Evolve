# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Scheduler hooks for the jiuwenswarm harness (work mode).

One executor task's lifecycle:

* PreToolUse ``task_tool``: allocate a created task and stamp its id onto the prompt;
* PostToolUse ``task_tool``: a background dispatch runs the task under a placeholder, a
  synchronous one is settled at once;
* PostToolUse ``select_parent``: the executor's sub-session takes the task over;
* PostToolUse ``evotrias_background_wait`` / Stop: settle the finished tasks;
* PostToolUseFailure ``task_tool``: settle from Attempts, or give the task back.
"""

from __future__ import annotations

import re
from typing import Any

from evotrias import scheduler
from evotrias.db.agent_index import AgentInfo
from evotrias.db.attempts import Attempts
from evotrias.db.task_pool import TaskAssigned, TaskPool
from evotrias.enums_and_consts import Agents
from evotrias.hooks import hook_manager
from evotrias.hooks.jiuwenswarm.common import DISPATCH_FIELDS as _DISPATCH_FIELDS
from evotrias.hooks.jiuwenswarm.common import SUB_SESSION_SEP as _SUB_SESSION_SEP
from evotrias.hooks.jiuwenswarm.common import WRAPPER as _WRAPPER
from evotrias.hooks.jiuwenswarm.common import as_dict as _as_dict
from evotrias.hooks.jiuwenswarm.common import resolve_agent_name as _resolve_agent_name
from evotrias.hooks.jiuwenswarm.common import unwrap_input as _unwrap_input
from evotrias.logger import logger

_CONFIGURE_RUN = "mcp_evotrias_configure_run"
_SELECT_PARENT = "mcp_evotrias_select_parent"
# registered by the evotrias_background_dispatch extension, as is task_tool's background flag
_BACKGROUND_WAIT = "evotrias_background_wait"
# how that extension answers a background dispatch, which has only started
_BACKGROUND_STARTED = "[background]"
# one finished dispatch in the wait tool's answer: "- task_id: <id> | <subagent type> | <status> | <n>s"
_WAITED = re.compile(r"^- task_id: (\S+) \| (\S+) \| (\w+) \| ", re.MULTILINE)
# written by the allocation, and by nothing else
_TASK_STAMP = "\ntask_id:"
# a run_id / task_id line in a dispatch prompt: the allocation drops the ones the model wrote
_MODEL_STAMP = re.compile(r"^[ \t]*(?:run_id|task_id)[ \t]*:.*(?:\n|$)", re.MULTILINE)
# placeholder holders: a background dispatch's task until its executor names itself, and a
# synchronous dispatch's task when its executor never did
_BACKGROUND = "background:"
_SYNC = "sync:"
# why an executor dispatch is refused when no task waits for one
_NO_TASK = (
    "No evotrias task is waiting for an executor, so this dispatch was not run. Dispatch "
    "exactly as many executors as check_convergence reported in tasks_to_create, then wait."
)
# the host's notice for a subagent whose task-loop round hit completion_timeout;
# it arrives inside an otherwise *successful* dispatch result
_ROUND_TRUNCATED = "Task loop round timed out"


def _repack(outer: dict[str, Any] | None, inner: dict[str, Any]) -> dict[str, Any]:
    """Rebuild a modifiedInput for the surface the model actually called."""
    if outer is None:
        return inner
    return outer | {"args": inner}


def _executor_dispatch(name: str, args: dict[str, Any]) -> str | None:
    """The prompt argument of an executor dispatch, None for any other call."""
    fields = _DISPATCH_FIELDS.get(name)
    if fields is None:
        return None
    type_key, prompt_key = fields
    if _resolve_agent_name(args.get(type_key)) != Agents.TASK_EXECUTOR:
        return None
    return prompt_key


def _stamped_task_id(prompt: Any) -> str:
    """The task id the allocation stamped onto a dispatch prompt, "" when unstamped."""
    _, separator, tail = str(prompt or "").partition(_TASK_STAMP)
    if not separator:
        return ""
    return tail.split("\n", 1)[0].strip()


def _unwrap_result_data(payload: dict) -> dict[str, Any]:
    """The target tool's ToolOutput ``data``, unwrapping the proxy when present."""
    tool_result = _as_dict(payload.get("tool_result"))
    if not tool_result:
        return {}
    data = _as_dict(tool_result.get("data")) or tool_result
    # proxy output: {name: <target>, result: <target ToolOutput>}
    if payload.get("tool_name") == _WRAPPER and "result" in data:
        inner = _as_dict(data.get("result"))
        return _as_dict(inner.get("data")) or inner
    return data


def _dispatch_reported_failure(payload: dict) -> bool:
    """Whether the dispatch call reported failure (``success: false``), proxy or not.

    The host raises ``PostToolUse`` for a failed call too, right after
    ``PostToolUseFailure``; and the proxy reports its *own* success, so only the
    unwrapped inner ``ToolOutput`` tells a failed target apart.
    """
    tool_result = _as_dict(payload.get("tool_result"))
    if not tool_result:
        return False
    if tool_result.get("success") is False:
        return True
    if payload.get("tool_name") != _WRAPPER:
        return False
    data = _as_dict(tool_result.get("data")) or tool_result
    inner = _as_dict(data.get("result"))
    return bool(inner) and inner.get("success") is False


def _dispatch_failure_reason(data: dict[str, Any]) -> str:
    """Why a finished dispatch has no successful attempt, quoting the host when it said why."""
    output = str(data.get("output") or "").strip()
    if _ROUND_TRUNCATED in output:
        return f"executor round truncated by the host before it recorded a result: {output[:160]}"
    return "no successful attempt recorded (synchronous dispatch)"


def _release(run_id: str, task_id: str) -> bool:
    """Put an allocated task whose dispatch never started back at the head of ``created``,
    so the next allocation -- the retried dispatch -- takes it again; whether it was pending.

    A transition only this host needs (its dispatch can fail before the executor starts),
    so it lives here rather than in ``evotrias.scheduler``.
    """
    with TaskPool(run_id) as pool:
        released = task_id in pool.pending
        if released:
            pool.pending.remove(task_id)
            pool.created.insert(0, task_id)
    if released:
        logger.info(f"scheduler hook: task {task_id} back to created in run {run_id}")
    return released


def _hand_over(run_id: str, task_id: str, agent_id: str) -> bool:
    """Move a running task from the placeholder its background dispatch started it under
    to the executor that named itself; whether the task was running.

    Only this host starts a task before its executor is known (a background dispatch
    returns before the sub-session id exists), so this lives here too.
    """
    with TaskPool(run_id) as pool:
        held = pool.running.get(task_id)
        if held is not None:
            pool.running[task_id] = TaskAssigned(agent_id=str(agent_id))
    if held is None:
        logger.info(f"scheduler hook: task {task_id} is not running in run {run_id}; not handed over")
        return False
    logger.info(f"scheduler hook: task {task_id} moved from {held.agent_id} to {agent_id} in run {run_id}")
    return True


def _holder(run_id: str, task_id: str) -> str | None:
    """The agent a task is bound to, None while it is unbound or after it settled."""
    pool = scheduler.pool_snapshot(run_id)
    held = pool.running.get(task_id) or pool.queued.get(task_id)
    return held.agent_id if held is not None else None


def _bind(run_id: str, task_id: str, agent_id: str) -> bool:
    """Bind an allocated, still unbound task to one executor; whether it was bound.

    Moves the task pending -> queued -> running, indexes the agent with its task, and
    maps the agent's session to the run so its Stop can find the run.
    """
    if task_id not in scheduler.pool_snapshot(run_id).pending:
        logger.info(f"scheduler hook: task {task_id!r} is not waiting for an executor in run {run_id}; not bound")
        return False
    scheduler.queue_task(run_id, task_id, agent_id)
    agent_info = AgentInfo(agent_type=Agents.TASK_EXECUTOR)
    agent_info.attrs["task_id"] = scheduler.start_task(run_id, agent_id)
    scheduler.remember_agent(run_id, agent_id, agent_info)
    scheduler.remember_session_run(agent_id, run_id)
    return True


def _settle(run_id: str, agent_id: str, fallback_reason: str) -> None:
    """Complete or fail the task bound to one executor from its Attempts; safe to repeat."""
    agent_info = scheduler.lookup_agent(run_id, agent_id)
    if agent_info is None or agent_info.agent_type != Agents.TASK_EXECUTOR:
        return
    task_id = agent_info.attrs.get("task_id")
    if not task_id:
        logger.error(f"scheduler hook: agent {agent_id} has no task_id in run {run_id}")
        return
    if task_id not in scheduler.pool_snapshot(run_id).running:
        return  # already settled through another event
    success = Attempts(run_id).successes.get(task_id)
    if success is not None:
        fitness = success.verification_result.get("fitness")
        scheduler.complete_task(run_id, task_id, fitness)
        logger.info(f"scheduler hook: settle complete run={run_id} task={task_id} fitness={fitness!r}")
    else:
        scheduler.fail_task(run_id, task_id, fallback_reason)
        logger.info(f"scheduler hook: settle fail run={run_id} task={task_id} reason={fallback_reason[:80]!r}")


def _finish(run_id: str, task_id: str, reason: str) -> None:
    """Settle a task whose dispatch has returned: under its executor if one bound it,
    else under ``sync:<task_id>``.  A task that already settled is left alone."""
    agent_id = _holder(run_id, task_id)
    if agent_id is None:
        agent_id = f"{_SYNC}{task_id}"
        if not _bind(run_id, task_id, agent_id):
            return
    _settle(run_id, agent_id, reason)


def _attach(run_id: str, task_id: str, agent_id: str) -> None:
    """The executor in sub-session ``agent_id`` named its task: bind it, or take it over
    from the placeholder its background dispatch started it under."""
    holder = _holder(run_id, task_id)
    if holder is None:
        _bind(run_id, task_id, agent_id)
        return
    if not holder.startswith(_BACKGROUND):
        logger.info(f"scheduler hook: task {task_id!r} is held by {holder} in run {run_id}; {agent_id} not bound")
        return
    if _hand_over(run_id, task_id, agent_id):
        agent_info = AgentInfo(agent_type=Agents.TASK_EXECUTOR)
        agent_info.attrs["task_id"] = task_id
        scheduler.remember_agent(run_id, agent_id, agent_info)
        scheduler.remember_session_run(agent_id, run_id)


@hook_manager.register("jiuwenswarm", "post_tool_use", priority=10)
def remember_session_run(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    name, args, _outer = _unwrap_input(payload, result)
    if name != _CONFIGURE_RUN:
        return result
    scheduler.remember_session_run(str(payload.get("session_id") or ""), str(args.get("run_id") or ""))
    return result


@hook_manager.register("jiuwenswarm", "pre_tool_use", priority=0)
def executor_allocate_task(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    name, args, outer = _unwrap_input(payload, result)
    prompt_key = _executor_dispatch(name, args)
    if prompt_key is None:
        return result
    run_id = scheduler.lookup_run_by_session(str(payload.get("session_id") or ""))
    if not run_id:
        return result
    prompt = str(args.get(prompt_key) or "")
    stamped = _stamped_task_id(prompt)
    if stamped and stamped in scheduler.pool_snapshot(run_id).pending:
        # the proxy's second event for this call, or a retry of a dispatch that never ran
        return result
    # the allocation owns the stamp: run_id/task_id lines the model wrote itself (copied
    # from an earlier dispatch, its task id guessed) are dropped, never trusted
    body = _MODEL_STAMP.sub("", prompt)
    if body != prompt:
        body = body.rstrip("\n")
        logger.info(f"scheduler hook: dropped the run_id/task_id lines the model wrote ({stamped!r}) run={run_id}")
    task_id = scheduler.allocate_task(run_id)
    if task_id is None:
        logger.critical(
            f"scheduler hook: no created task available (created pool exhausted — "
            f"check_convergence should have topped it up) run={run_id}"
        )
        return result | {"decision": "block", "reason": _NO_TASK}
    updated = dict(args)
    updated[prompt_key] = f"{body}\nrun_id:{run_id}{_TASK_STAMP}{task_id}\n"
    logger.info(f"scheduler hook: executor dispatch allocated run={run_id} task={task_id} via={name}")
    return result | {"modifiedInput": _repack(outer, updated)}


@hook_manager.register("jiuwenswarm", "post_tool_use", priority=0)
def executor_bind_agent(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    name, args, _outer = _unwrap_input(payload, result)

    # preferred binding: the executor's first control-plane call, made in its sub-session
    if name == _SELECT_PARENT:
        if _resolve_agent_name(payload.get("subagent_type")) != Agents.TASK_EXECUTOR:
            return result
        agent_id = str(payload.get("session_id") or "")
        run_id = str(args.get("run_id") or "")
        task_id = str(args.get("task_id") or "")
        if not run_id or not task_id or not agent_id:
            return result
        if scheduler.lookup_agent(run_id, agent_id) is not None:
            return result
        if _SUB_SESSION_SEP in agent_id:
            # cross-check against the model relaying a wrong run_id
            parent_run = scheduler.lookup_run_by_session(agent_id.split(_SUB_SESSION_SEP, 1)[0])
            if parent_run and parent_run != run_id:
                logger.error(
                    f"scheduler hook: select_parent run mismatch agent={agent_id} "
                    f"claimed={run_id} parent_run={parent_run}; ignored"
                )
                return result
        _attach(run_id, task_id, agent_id)
        return result

    prompt_key = _executor_dispatch(name, args)
    if prompt_key is None:
        return result
    run_id = scheduler.lookup_run_by_session(str(payload.get("session_id") or ""))
    if not run_id:
        return result
    task_id = _stamped_task_id(args.get(prompt_key))
    if not task_id:
        logger.info(f"scheduler hook: executor dispatch carries no task stamp (tool={name}) run={run_id}")
        return result
    if _dispatch_reported_failure(payload):
        _settle_recorded(run_id, task_id, "dispatch reported failure")
        return result
    data = _unwrap_result_data(payload)
    if str(data.get("output") or "").startswith(_BACKGROUND_STARTED):
        # the executor runs now; it takes the task over when it names itself (select_parent),
        # and evotrias_background_wait reports when it finishes
        _bind(run_id, task_id, f"{_BACKGROUND}{task_id}")
        logger.info(f"scheduler hook: executor dispatch started in the background run={run_id} task={task_id}")
        return result
    # a synchronous dispatch: by now the executor has run to completion
    _finish(run_id, task_id, _dispatch_failure_reason(data))
    return result


@hook_manager.register("jiuwenswarm", "post_tool_use", priority=0)
def executor_settle_waited(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    """Settle the executor tasks ``evotrias_background_wait`` reports finished."""
    name, _args, _outer = _unwrap_input(payload, result)
    if name != _BACKGROUND_WAIT:
        return result
    run_id = scheduler.lookup_run_by_session(str(payload.get("session_id") or ""))
    if not run_id:
        return result
    content = str(_unwrap_result_data(payload).get("content") or "")
    for task_id, subagent_type, status in _WAITED.findall(content):
        if _resolve_agent_name(subagent_type) != Agents.TASK_EXECUTOR:
            continue
        reason = "no successful attempt recorded (background dispatch)"
        if status != "ok":
            reason = f"background dispatch ended {status}; no successful attempt recorded"
        _finish(run_id, task_id, reason)
    return result


def _settle_recorded(run_id: str, task_id: str, cause: str) -> bool:
    """Settle a task whose dispatch failed but whose executor recorded a success anyway.

    A dispatch can die while its executor keeps running and records attempts straight
    through MCP (a call-level deadline is the usual case).  Without a successful
    attempt nothing is settled, so the model's retry -- which carries the stamp and so
    reuses the task -- stays possible.  Returns whether the task was settled.
    """
    if not task_id or Attempts(run_id).successes.get(task_id) is None:
        return False
    logger.info(f"scheduler hook: {cause} for task {task_id} but a successful attempt is on record; settling")
    _finish(run_id, task_id, cause)
    return True


@hook_manager.register("jiuwenswarm", "post_tool_use_failure", priority=0)
def executor_recover_failed_dispatch(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    """A dispatch that raised: settle from Attempts if the executor got a success recorded."""
    name, args, _outer = _unwrap_input(payload, result)
    prompt_key = _executor_dispatch(name, args)
    if prompt_key is None:
        return result
    run_id = scheduler.lookup_run_by_session(str(payload.get("session_id") or ""))
    if not run_id:
        return result
    error = str(payload.get("error") or "").strip()
    task_id = _stamped_task_id(args.get(prompt_key))
    if _settle_recorded(run_id, task_id, f"dispatch failed: {error[:120]}"):
        return result
    # nothing ran, or it ran without a success: a dispatch that never started gives its
    # task back, so the model's retry -- stamped or not -- is allocated this same task
    # (the allocation takes the oldest created one)
    released = bool(task_id) and _release(run_id, task_id)
    logger.info(
        f"scheduler hook: dispatch of task {task_id!r} failed with no successful attempt on record"
        f"{'; task back to created' if released else ''} run={run_id} error={error[:120]!r}"
    )
    return result


@hook_manager.register("jiuwenswarm", "stop", priority=0)
def executor_report_complete(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    if _resolve_agent_name(payload.get("subagent_type")) != Agents.TASK_EXECUTOR:
        return result
    agent_id = str(payload.get("session_id") or "")
    if not agent_id:
        return result
    run_id = scheduler.lookup_run_by_session(agent_id)
    if not run_id and _SUB_SESSION_SEP in agent_id:
        # the executor never bound (no select_parent): find the run from its parent session;
        # an unbound executor has nothing to settle here, its dispatch's return settles it
        run_id = scheduler.lookup_run_by_session(agent_id.split(_SUB_SESSION_SEP, 1)[0])
    if not run_id:
        return result
    # final_response is the executor's invoke result: {"output", "result_type"} for an answer
    # or an error, but an interrupt result has no output, and it can be missing altogether
    final = payload.get("final_response")
    if isinstance(final, dict) and isinstance(final.get("output"), str):
        last_msg = final["output"]
    else:
        last_msg = str(final or "")  # as before: an interrupt result keeps its result_type
    _settle(run_id, agent_id, last_msg[:200] if last_msg else "no successful attempt recorded on agent stop")
    return result
