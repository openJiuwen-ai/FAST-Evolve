# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""evotrias: background dispatch for task_tool, and a tool that waits for any background dispatch.

In work mode, jiuwenswarm's task_tool returns when its subagent has finished, so the
orchestrator could only run executors in batches.  The evolve skill keeps a rolling
pool instead: executors run in the background and a new one starts as soon as any
finishes.  This rail adds what that needs, on top of the host's own task_tool:

- a boolean ``background`` argument on task_tool.  With it the dispatch runs in a
  background asyncio task, under the host's own task_tool and with its usual
  per-dispatch time limit, and the call returns at once.  Without it task_tool works
  exactly as before.  task_tool is also marked not parallel-safe, so several
  dispatches in one reply run one after another, each with its own hook stamp;
- the tool ``evotrias_background_wait``: it returns as soon as any background dispatch
  of the session finishes, listing the finished ones and how many still run.

Background dispatches keep running when the orchestrator's turn ends or is stopped;
their results wait for the next ``evotrias_background_wait`` of that session.  Nothing
wakes the orchestrator up, so the evolve skill keeps it waiting while executors run.

``evotrias setup`` installs it into ``<agent workspace>/extensions/``.  The host
reads the class name, the description and the priority from this file's text with regular
expressions, so keep the class statement, its docstring and the priority line as they are:
no comment between the class statement and its docstring, and no double quote inside it.

Runs inside the host process, which has evotrias in the same environment.  It logs through
evotrias' logger: the host process's working directory is the data root, so the records
land in ``<data root>/.evotrias/logs/latest.log`` beside the hooks' and the MCP server's.
"""

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from openjiuwen.core.common.exception.codes import StatusCode
from openjiuwen.core.common.exception.errors import build_error
from openjiuwen.core.foundation.tool import Tool, ToolCard, ToolExposure, ToolOutput
from openjiuwen.core.runner import Runner
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.tools.subagent.task_tool import resolve_subagent_task_timeout_s

from evotrias.logger import logger

BACKGROUND_ARG = "background"  # the jiuwenswarm harness' background_arg
WAIT_TOOL = "evotrias_background_wait"
WAIT_DEFAULT_S = 1800
WAIT_MAX_S = 3000  # stays below the wait tool's own call limit
WAIT_CALL_LIMIT_S = 3300  # below the host's hard ceiling for any tool call (3600)
RESULT_CHARS = 1500  # of each finished dispatch's result, in the wait tool's answer
EXECUTOR = "evotrias-task-executor"
# stamped onto an executor dispatch by evotrias' scheduler hook; the hook settles by it
_STAMP = re.compile(r"(?:^|\n)task_id:\s*(\S+)")
# set on the task_tool instance once patched; holds its original invoke
_PATCHED = "_evotrias_background_original"

BACKGROUND_DESC = (
    "true: run this subagent in the background and return at once; then call evotrias_background_wait "
    "to wait for it and get its result. Use it to run several subagents at the same time. "
    "Omitted or false: run it as usual and return when it has finished."
)
TOOL_DESC_SUFFIX = (
    "\n\nBackground dispatch: with background=true the call returns at once while the subagent runs "
    "in the background; evotrias_background_wait waits for any background subagent to finish."
)
WAIT_DESC = (
    "Wait until any subagent dispatched with task_tool(background=true) in this session finishes, then "
    "return the finished ones (task_id, status, result) and how many are still running. Returns at once "
    "when none is running. One call may return several results; each result is returned once. If none "
    "finishes within timeout_s, it returns no result and the number still running: call it again."
)


def _arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments arrive as a dict or as a JSON string."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


def _stamp(text: Any) -> str | None:
    match = _STAMP.search(str(text or ""))
    return match.group(1) if match else None


@dataclass
class _Job:
    """One background dispatch."""

    label: str  # the stamped task id; a generated id for an unstamped dispatch
    session_id: str
    subagent_type: str
    started: float = field(default_factory=time.time)
    finished: float | None = None
    status: str = "running"  # running | ok | error | timeout | cancelled
    result: str = ""
    reported: bool = False
    task: asyncio.Task | None = None  # held so the task is not garbage-collected


class _WaitTool(Tool):
    def __init__(self, card: ToolCard, rail: "EvotriasBackgroundDispatchRail"):
        super().__init__(card)
        self._rail = rail

    async def invoke(self, inputs, **kwargs):
        return await self._rail.wait(_arguments(inputs), kwargs.get("session"))

    async def stream(self, inputs, **kwargs):
        raise NotImplementedError


class EvotriasBackgroundDispatchRail(DeepAgentRail):
    """evotrias: background dispatch for task_tool, plus a tool that waits for any background dispatch."""

    priority: int = 50

    def __init__(self):
        super().__init__()
        self._owner = None
        self._jobs: dict[str, list[_Job]] = {}

    def init(self, agent):
        super().init(agent)
        self._owner = agent
        try:
            card = self._wait_card()
            agent.ability_manager.add_ability(card, _WaitTool(card, self))
            # task_tool is usually not registered yet at this point; before_invoke patches it
            self._patch_task_tool()
        except Exception:
            logger.error("evotrias_background_dispatch: could not set up", exc_info=True)

    def uninit(self, agent):
        try:
            agent.ability_manager.remove_ability(WAIT_TOOL)
            self._unpatch_task_tool()
        except Exception:
            logger.error("evotrias_background_dispatch: could not tear down", exc_info=True)
        super().uninit(agent)

    async def before_invoke(self, ctx):
        # every turn: the host may have rebuilt task_tool since the last one
        try:
            self._patch_task_tool()
        except Exception:
            logger.error("evotrias_background_dispatch: could not extend task_tool", exc_info=True)

    # ---- task_tool ---------------------------------------------------------------

    @staticmethod
    def _wait_card() -> ToolCard:
        return ToolCard(
            id=WAIT_TOOL,
            name=WAIT_TOOL,
            description=WAIT_DESC,
            input_params={
                "type": "object",
                "properties": {
                    "timeout_s": {
                        "type": "integer",
                        "description": f"Seconds to wait at most; default {WAIT_DEFAULT_S}, at most {WAIT_MAX_S}.",
                    }
                },
                "required": [],
            },
            exposure=ToolExposure.DIRECT,  # not folded behind tool_search / tool_call
            parallel_safe=False,
            properties={"resilience": {"timeout_s": WAIT_CALL_LIMIT_S}},
        )

    def _task_tool(self) -> Tool | None:
        card = self._owner.ability_manager.get("task_tool") if self._owner is not None else None
        tool = Runner.resource_mgr.get_tool(tool_id=card.id) if card is not None else None
        return tool if isinstance(tool, Tool) else None

    def _patch_task_tool(self) -> None:
        tool = self._task_tool()
        if tool is None or getattr(tool, _PATCHED, None) is not None:
            return
        original = tool.invoke
        rail = self

        async def invoke(inputs, **kwargs):
            args = _arguments(inputs)
            background = _truthy(args.pop(BACKGROUND_ARG, False))  # the host's task_tool does not know it
            if not background:
                return await original(args, **kwargs)
            return rail._start(tool, original, args, kwargs)

        setattr(tool, _PATCHED, original)
        tool.invoke = invoke
        params = tool.card.input_params
        if isinstance(params, dict):
            params.setdefault("properties", {})[BACKGROUND_ARG] = {"type": "boolean", "description": BACKGROUND_DESC}
        if TOOL_DESC_SUFFIX not in (tool.card.description or ""):
            tool.card.description = (tool.card.description or "") + TOOL_DESC_SUFFIX
        tool.card.parallel_safe = False
        logger.info("evotrias_background_dispatch: task_tool takes background=true")

    def _unpatch_task_tool(self) -> None:
        tool = self._task_tool()
        if tool is None:
            return
        original = getattr(tool, _PATCHED, None)
        if original is None:
            return
        tool.invoke = original
        delattr(tool, _PATCHED)
        params = tool.card.input_params
        if isinstance(params, dict):
            params.get("properties", {}).pop(BACKGROUND_ARG, None)
        tool.card.description = (tool.card.description or "").replace(TOOL_DESC_SUFFIX, "")
        tool.card.parallel_safe = True

    def _start(self, tool, original, args: dict[str, Any], kwargs: dict[str, Any]) -> ToolOutput:
        session = kwargs.get("session")
        subagent_type = str(args.get("subagent_type") or "")
        stamp = _stamp(args.get("task_description"))
        if session is None or (subagent_type == EXECUTOR and stamp is None):
            # an executor dispatch carries its task assignment; without it the dispatch would be lost
            logger.warning(f"evotrias_background_dispatch: refused {subagent_type} (session={session is not None})")
            raise build_error(
                StatusCode.TOOL_TASK_TOOL_INVOKED,
                reason="background dispatch refused: the task_description carries no task_id line; dispatch again",
            )
        session_id = session.get_session_id()
        job = _Job(label=stamp or f"bg-{uuid.uuid4().hex[:8]}", session_id=session_id, subagent_type=subagent_type)
        self._jobs.setdefault(session_id, []).append(job)
        job.task = asyncio.create_task(self._run(job, tool, original, args, kwargs))
        logger.info(f"evotrias_background_dispatch: started {subagent_type} task_id={job.label} session={session_id}")
        text = (
            f"[background] {subagent_type} started in the background (task_id: {job.label}). "
            f"Call {WAIT_TOOL} to wait for it to finish."
        )
        # only "output": task_tool renders any other key as a browser orchestration result
        return ToolOutput(success=True, data={"output": text})

    async def _run(self, job: _Job, tool, original, args: dict[str, Any], kwargs: dict[str, Any]) -> None:
        limit = resolve_subagent_task_timeout_s()
        try:
            # the host's per-call limit only covered the call that returned at once
            async with asyncio.timeout(limit):
                output = await original(args, **kwargs)
            job.status = "ok"
            job.result = tool.render_for_llm(output) if isinstance(output, ToolOutput) else str(output)
        except TimeoutError:
            job.status, job.result = "timeout", f"timed out after {limit:.0f}s"
        except asyncio.CancelledError:
            job.status, job.result = "cancelled", "cancelled"
            raise
        except Exception as exc:
            job.status, job.result = "error", f"{type(exc).__name__}: {exc}"
        finally:
            job.finished = time.time()
            logger.info(
                f"evotrias_background_dispatch: {job.subagent_type} task_id={job.label} {job.status} "
                f"after {job.finished - job.started:.0f}s"
            )

    # ---- evotrias_background_wait ------------------------------------------------

    async def wait(self, args: dict[str, Any], session) -> ToolOutput:
        if session is None:
            return ToolOutput(success=False, error="no session")
        session_id = session.get_session_id()
        try:
            timeout = min(max(int(args.get("timeout_s") or WAIT_DEFAULT_S), 1), WAIT_MAX_S)
        except (TypeError, ValueError):
            timeout = WAIT_DEFAULT_S
        jobs = self._jobs.get(session_id, [])
        deadline = time.time() + timeout
        while True:
            done = [job for job in jobs if job.status != "running" and not job.reported]
            running = [job for job in jobs if job.status == "running"]
            left = deadline - time.time()
            if done or not running or left <= 0:
                break
            # a dispatch's status is set before its task finishes; a cancelled wait (the
            # user stopped the turn) leaves the dispatches running
            tasks = {job.task for job in running if job.task is not None}
            if not tasks:
                break
            await asyncio.wait(tasks, timeout=left, return_when=asyncio.FIRST_COMPLETED)
        for job in done:
            job.reported = True
        self._jobs[session_id] = [job for job in jobs if not job.reported]
        running = [job for job in jobs if job.status == "running"]
        head = f"{len(done)} finished, {len(running)} still running"
        head += f" ({', '.join(job.label for job in running)})." if running else "."
        if not done and running:
            head = f"No background task finished within {timeout}s; {head}"
        lines = [
            f"- task_id: {job.label} | {job.subagent_type} | {job.status} | "
            f"{(job.finished or job.started) - job.started:.0f}s\n  result: {job.result[:RESULT_CHARS]}"
            for job in done
        ]
        return ToolOutput(success=True, data={"content": "\n".join([head, *lines])})
