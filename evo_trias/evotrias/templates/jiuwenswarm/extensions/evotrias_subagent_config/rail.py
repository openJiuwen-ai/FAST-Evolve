# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""evotrias: complete the subagent settings of evotrias' custom agents for task_tool.

In work mode, jiuwenswarm (workswarm 0.2.8) describes a custom agent's tools by name in
its ``SubAgentConfig`` and turns the task loop on.  A dispatch through task_tool takes the
tools as ToolCards and, since task_tool does not give the child a session of its own,
runs the child in single-round mode.

Right before task_tool dispatches one of evotrias' agents, this rail completes that agent's
settings in the parent's ``deep_config.subagents``:

* the tool names become the parent's ToolCards (connected MCP tools included, minus the
  tools a subagent should not get), and the child runs in single-round mode;
* the child sees the same installed skills as the parent.  The host gives a custom agent
  no skill list of its own, so the child would not know the problem skill's name; and a
  problem skill writes its commands relative to its own directory, which ``skill_tool``
  does not show.  A template ``SkillUseRail`` goes into the settings' ``rails``: the host
  calls ``fork_for_agent()`` on it for every child it creates -- as it does for its own
  hook rail -- and the fork mirrors the parent's ``SkillUseRail`` at that moment (its
  directories, including the skill directories of the connectors a Web session ticked,
  its mode and its allow/deny lists).  Its skill list also gives each ``SKILL.md`` path.

Every other field stays as the host set it.  Settings that already have this shape are left
alone, so once the host provides them itself the rail does nothing and can be removed.

``evotrias setup`` installs it into ``<agent workspace>/extensions/``.  The host
reads the class name, the description and the priority from this file's text with regular
expressions, so keep the class statement, its docstring and the priority line as they are:
no comment between the class statement and its docstring, and no double quote inside it.

Runs inside the host process, which has evotrias in the same environment.  It logs through
evotrias' logger: the host process's working directory is the data root, so the records
land in ``<data root>/.evotrias/logs/latest.log`` beside the hooks' and the MCP server's.
"""

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from openjiuwen.core.foundation.tool import ToolCard
from openjiuwen.harness.prompts.sections.skills import build_skill_line, build_skill_lines, build_skills_section
from openjiuwen.harness.rails import SkillUseRail
from openjiuwen.harness.rails.base import DeepAgentRail
from openjiuwen.harness.schema.config import SubAgentConfig

from evotrias.logger import logger

# evotrias' custom agents; the user's own custom agents are left alone
TARGETS = frozenset({"evotrias-task-executor", "evotrias-init-explorer", "evotrias-meta-guidance-generator"})

# Tools a subagent should not get: dispatch, the progressive-tool entry points, mode
# switches, asking the user (executors run unattended), schedules and heartbeats,
# cross-session messaging, the skill marketplace, goal reports, long-term memory writes, and
# the background dispatch's wait tool.  search_skill searches skills to install, not the
# installed ones; given it, an agent tends to look its workflow skill up there instead of
# loading it with skill_tool.
EXCLUDED_NAMES = frozenset(
    {
        "task_tool",
        "tool_search",
        "tool_call",
        "switch_mode",
        "enter_plan_mode",
        "exit_plan_mode",
        "ask_user",
        "acp_chat",
        "search_skill",
        "install_skill",
        "uninstall_skill",
        "submit_goal_report",
        "get_current_goal",
        "write_memory",
        "edit_memory",
        "evotrias_background_wait",
    }
)
EXCLUDED_PREFIXES = ("subagent_", "sessions_", "session_", "cron", "heartbeat_")


def _excluded(name: str) -> bool:
    return name in EXCLUDED_NAMES or name.startswith(EXCLUDED_PREFIXES)


def _arguments(raw: Any) -> dict[str, Any]:
    """Tool arguments arrive as a dict or as a JSON string."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _dirs(raw: Any) -> list[str]:
    """A SkillUseRail's ``skills_dir``, which may be one path or a list, as a list."""
    if raw is None:
        return []
    return [str(raw)] if isinstance(raw, (str, bytes)) else [str(item) for item in raw]


def _parent_skill_rail(owner: Any) -> Any:
    """The parent's own SkillUseRail, None when it has none."""
    find: Any = getattr(owner, "find_rails_by_type", None)
    rails: list[Any] = list(find((SkillUseRail,))) if find is not None else []
    return next((rail for rail in rails if not isinstance(rail, _InheritedSkills)), None)


class _InheritedSkills(SkillUseRail):
    """A child's copy of its parent's skill view.

    The instance placed in the child's settings is only a template: the host calls
    ``fork_for_agent()`` on it each time it creates the child, and the fork, built from the
    parent's SkillUseRail at that moment, is what the child runs.  ``include_tools`` is off:
    the child already has read_file and bash among its tool cards, and the parent's
    skill_tool, which resolves names against the same skills this view lists.
    """

    def __init__(self, parent_agent: Any, **kwargs: Any):
        super().__init__(**kwargs)
        self._parent_agent = parent_agent

    def fork_for_agent(self) -> "_InheritedSkills":
        parent = _parent_skill_rail(self._parent_agent)
        if parent is None:
            logger.warning("evotrias_subagent_config: the parent has no skill rail; the subagent sees no skills")
            return _InheritedSkills(self._parent_agent, skills_dir=[], include_tools=False)
        dirs = _dirs(parent.skills_dir)
        logger.info(f"evotrias_subagent_config: subagent skill view from {len(dirs)} dirs, mode={parent.skill_mode}")
        return _InheritedSkills(
            self._parent_agent,
            skills_dir=dirs,
            skill_mode=parent.skill_mode,
            list_skill_model=parent.list_skill_model,
            include_tools=False,
            enabled_skills=sorted(parent.enabled_skills or ()) or None,
            disabled_skills=sorted(parent.disabled_skills or ()) or None,
            multimodal_skill_mode=parent.multimodal_skill_mode,
            max_skills=parent.max_skills,
            max_total_chars=parent.max_total_chars,
        )

    def _build_skills_section(self, skills: Any = None, query: Any = None) -> Any:
        """As the host builds it, but each skill line carries its SKILL.md path.

        ``skill_tool`` shows the model a skill's text and its directory tree, not where the
        directory is; a problem skill writes its commands relative to that directory
        (``<skill_dir>/scripts/...``).  The host's own ``build_skill_line`` renders the path.
        """
        if self.skill_mode != self.SKILL_MODE_ALL:
            return super()._build_skills_section(skills, query=query)
        skills = self.skills if skills is None else skills
        skills = self._apply_skill_budget(skills, query)
        language = self.system_prompt_builder.language if self.system_prompt_builder is not None else "cn"
        lines = [
            build_skill_line(
                index=index,
                skill_name=skill.name,
                description=skill.description,
                skill_md_path=Path(str(self._skill_md_path(skill))).as_posix(),
                language=language,
            )
            for index, skill in enumerate(skills)
        ]
        return build_skills_section(skill_lines=build_skill_lines(lines), language=language, mode="all")


class EvotriasSubagentConfigRail(DeepAgentRail):
    """evotrias: complete the subagent settings of evotrias' agents for dispatch through task_tool."""

    priority: int = 50

    def __init__(self):
        super().__init__()
        self._owner = None

    def init(self, agent):
        super().init(agent)
        self._owner = agent

    async def before_tool_call(self, ctx):
        try:
            if getattr(ctx.inputs, "tool_name", None) != "task_tool":
                return
            subagent_type = str(_arguments(getattr(ctx.inputs, "tool_args", None)).get("subagent_type") or "")
            if subagent_type in TARGETS:
                self._complete(subagent_type)
        except Exception:
            # never interrupt the host's turn; the dispatch goes ahead with the host's own settings
            logger.error("evotrias_subagent_config: could not complete the subagent settings", exc_info=True)

    def _complete(self, subagent_type: str) -> None:
        """Replace the settings named ``subagent_type`` with a completed copy, in place.

        Done at dispatch time rather than at session start, so the MCP tools a Web session
        connects later are included, and settings the host rebuilds are completed again on
        the next dispatch.
        """
        owner = self._owner
        if owner is None:
            return
        specs = getattr(getattr(owner, "deep_config", None), "subagents", None) or []
        for index, spec in enumerate(specs):
            if not (isinstance(spec, SubAgentConfig) and spec.agent_card.name == subagent_type):
                continue
            changes: dict[str, Any] = {}
            named = [tool for tool in (spec.tools or []) if isinstance(tool, str)]
            if named or spec.enable_task_loop:
                tools = spec.tools
                if named:
                    cards = [
                        ability
                        for ability in owner.ability_manager.list()
                        if isinstance(ability, ToolCard) and not _excluded(ability.name)
                    ]
                    if named != ["*"]:  # the agent definition lists its tools
                        cards = [card for card in cards if card.name in named]
                    tools = cards
                changes.update(tools=tools, enable_task_loop=False)
                logger.info(
                    f"evotrias_subagent_config: completed {subagent_type} ({len(tools or [])} tools, single-round)"
                )
            rails = list(spec.rails or [])
            if not any(isinstance(rail, SkillUseRail) for rail in rails):
                changes["rails"] = [*rails, _InheritedSkills(owner, skills_dir=[], include_tools=False)]
                logger.info(f"evotrias_subagent_config: {subagent_type} sees the parent's skills")
            if changes:
                specs[index] = replace(spec, **changes)
            return
        logger.warning(f"evotrias_subagent_config: {subagent_type} is not among the parent's subagents")
