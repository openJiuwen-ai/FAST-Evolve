# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Scheduler hooks for the DeepSeek Harness Desktop host.

One executor task's lifecycle:

* ``post_tool_use`` (``mcp__evotrias__configure_run``): map the orchestrator's session_id to run_id;
* ``pre_tool_use`` (``evotrias_dispatch`` for ``evotrias-task-executor``): with the plugin's
  pre-allocated ``agent_id``, move one created task straight through
  ``allocate_task -> queue_task -> start_task -> remember_agent`` and return ``{run_id, task_id}``
  (or ``{decision: "block", reason}`` when the pool has no created task);
* ``subagent_end``: settle the task from ``Attempts`` (``completed`` or ``failed``), idempotently.
"""

from __future__ import annotations

from typing import Any

from evotrias import scheduler
from evotrias.db.agent_index import AgentInfo
from evotrias.db.attempts import Attempts
from evotrias.enums_and_consts import Agents
from evotrias.hooks import hook_manager
from evotrias.logger import logger

_CONFIGURE_RUN_TOOL = "mcp__evotrias__configure_run"
_DISPATCH_TOOL = "evotrias_dispatch"

_AGENT_TYPE_MAP: dict[str, Agents] = {
    "evotrias-task-executor": Agents.TASK_EXECUTOR,
    "evotrias-init-explorer": Agents.INIT_EXPLORER,
    "evotrias-meta-guidance-generator": Agents.META_GUIDANCE_GENERATOR,
}

_NO_TASK = (
    "No evotrias task is waiting for an executor, so this dispatch was not run. Dispatch "
    "exactly as many executors as check_convergence reported in tasks_to_create, then wait."
)


def _resolve_agent_name(raw: Any) -> Agents:
    return _AGENT_TYPE_MAP.get(str(raw or "").strip().lower(), Agents.UNKNOWN)


def _is_executor_dispatch(payload: dict) -> bool:
    if payload.get("tool_name") != _DISPATCH_TOOL:
        return False
    tool_input = payload.get("tool_input") or {}
    return _resolve_agent_name(tool_input.get("subagent_type")) == Agents.TASK_EXECUTOR


@hook_manager.register("deepseek", "post_tool_use", priority=0)
def remember_session_run(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    if payload.get("tool_name") != _CONFIGURE_RUN_TOOL:
        return result
    tool_input = payload.get("tool_input") or {}
    run_id = str(tool_input.get("run_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    if not session_id or not run_id:
        return result
    scheduler.remember_session_run(session_id, run_id)
    return result


@hook_manager.register("deepseek", "pre_tool_use", priority=0)
def executor_allocate_and_start(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    if not _is_executor_dispatch(payload):
        return result

    session_id = str(payload.get("session_id") or "").strip()
    agent_id = str(payload.get("agent_id") or "").strip()
    if not session_id or not agent_id:
        logger.error(f"scheduler hook: pre_tool_use missing session_id/agent_id {session_id=!r} {agent_id=!r}")
        return result

    run_id = scheduler.lookup_run_by_session(session_id)
    if not run_id:
        return result

    task_id = scheduler.allocate_task(run_id)
    if task_id is None:
        logger.critical(
            f"scheduler hook: no created task available (created pool exhausted — "
            f"check_convergence should have topped it up) run={run_id}"
        )
        return result | {"decision": "block", "reason": _NO_TASK}

    scheduler.queue_task(run_id, task_id, agent_id)
    started_task_id = scheduler.start_task(run_id, agent_id)
    agent_info = AgentInfo(agent_type=Agents.TASK_EXECUTOR)
    agent_info.attrs["task_id"] = started_task_id or task_id
    scheduler.remember_agent(run_id, agent_id, agent_info)

    logger.info(f"scheduler hook: executor allocated and started run={run_id} task={task_id} agent={agent_id}")
    return result | {"run_id": run_id, "task_id": task_id}


@hook_manager.register("deepseek", "subagent_end", priority=0)
def executor_report_complete(payload: dict, result: dict, extra_data: Any) -> dict[str, Any] | None:
    agent_id = str(payload.get("agent_id") or "").strip()
    session_id = str(payload.get("session_id") or "").strip()
    if not agent_id:
        return result

    run_id = str(payload.get("run_id") or "").strip()
    if not run_id and session_id:
        run_id = scheduler.lookup_run_by_session(session_id) or ""
    if not run_id:
        return result

    agent_info = scheduler.lookup_agent(run_id, agent_id)
    if agent_info is None or agent_info.agent_type != Agents.TASK_EXECUTOR:
        return result

    task_id = agent_info.attrs.get("task_id")
    if not task_id:
        logger.error(f"scheduler hook: agent {agent_id} has no task_id in run {run_id}")
        return result

    if task_id not in scheduler.pool_snapshot(run_id).running:
        return result

    success = Attempts(run_id).successes.get(task_id)
    if success is not None:
        fitness = success.verification_result.get("fitness")
        scheduler.complete_task(run_id, task_id, fitness)
        logger.info(f"scheduler hook: subagent_end complete run={run_id} task={task_id} fitness={fitness!r}")
    else:
        last_msg = str(payload.get("last_assistant_message") or "").strip()
        stop_reason = str(payload.get("stop_reason") or "").strip()
        if last_msg:
            reason = last_msg[:200]
        elif stop_reason:
            reason = f"subagent ended ({stop_reason}); no successful attempt recorded"
        else:
            reason = "no successful attempt recorded on subagent_end"
        scheduler.fail_task(run_id, task_id, reason)
        logger.info(f"scheduler hook: subagent_end fail run={run_id} task={task_id} reason={reason[:80]!r}")
    return result
