# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Payload handling for the jiuwenswarm hooks: agent names, JSON-or-dict tool input,
and the progressive-tool proxy that wraps deferred tools."""

from __future__ import annotations

import json
from typing import Any

from evotrias.enums_and_consts import Agents

# the progressive-tool proxy that executes deferred tools on their behalf
WRAPPER = "tool_call"
# work mode's task_tool runs a subagent under the session id {parent}_sub_{type}_{hex8}
SUB_SESSION_SEP = "_sub_"
# dispatch tool -> (argument naming the subagent type, argument carrying its prompt).
# Only the synchronous ``task_tool``: the host's subagent runtime (``subagent_spawn``)
# stays off, and with it on a custom agent cannot be spawned at all (facts H-75; the
# patch Rail only repairs the ``task_tool`` path), so there is nothing to support there.
DISPATCH_FIELDS: dict[str, tuple[str, str]] = {
    "task_tool": ("subagent_type", "task_description"),
}

AGENT_TYPE_MAP: dict[str, Agents] = {
    "evotrias-task-executor": Agents.TASK_EXECUTOR,
    "evotrias-init-explorer": Agents.INIT_EXPLORER,
    "evotrias-meta-guidance-generator": Agents.META_GUIDANCE_GENERATOR,
}


def resolve_agent_name(raw: Any) -> Agents:
    """The evotrias agent an ``subagent_type`` (or agent name) names."""
    return AGENT_TYPE_MAP.get(str(raw or "").strip().lower(), Agents.UNKNOWN)


def as_dict(value: Any) -> dict[str, Any]:
    """A mapping from ``value``: dicts pass through, JSON strings are parsed.

    This channel serializes tool arguments (and the proxy's nested payloads) as
    JSON strings in some positions; tolerate both shapes everywhere.
    """
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.lstrip().startswith("{"):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def current_tool_input(payload: dict, result: dict) -> dict[str, Any]:
    """The tool input as left by earlier handlers in the chain, else the original one."""
    updated = result.get("modifiedInput")
    if isinstance(updated, dict):
        return updated
    return as_dict(payload.get("tool_input"))


def unwrap_input(payload: dict, result: dict) -> tuple[str, dict[str, Any], dict[str, Any] | None]:
    """(inner tool name, inner args, outer args when wrapped else None)."""
    name = str(payload.get("tool_name") or "")
    args = current_tool_input(payload, result)
    if name == WRAPPER:
        return str(args.get("name") or ""), as_dict(args.get("args")), dict(args)
    return name, args, None
