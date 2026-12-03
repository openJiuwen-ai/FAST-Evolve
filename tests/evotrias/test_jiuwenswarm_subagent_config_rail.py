# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""The jiuwenswarm subagent-config rail extension (RFC §6.3), against the host's real types.

The rail runs inside the host process, so these tests need openjiuwen and skip without it.
The template file is executed from source rather than imported: importing would leave a
``__pycache__`` inside the templates tree, which setup would then copy into the host.
"""

from __future__ import annotations

import asyncio
import json
import types
from dataclasses import fields, replace
from types import SimpleNamespace

import pytest

pytest.importorskip("openjiuwen")

from openjiuwen.core.foundation.tool import McpServerConfig, ToolCard  # noqa: E402
from openjiuwen.core.single_agent.schema.agent_card import AgentCard  # noqa: E402
from openjiuwen.harness.rails import SkillUseRail  # noqa: E402
from openjiuwen.harness.schema.config import SubAgentConfig  # noqa: E402

from evotrias.hooks.jiuwenswarm.common import AGENT_TYPE_MAP  # noqa: E402
from evotrias.setup.install import TEMPLATES  # noqa: E402

RAIL_FILE = TEMPLATES / "jiuwenswarm/extensions/evotrias_subagent_config/rail.py"
SOURCE = RAIL_FILE.read_text(encoding="utf-8")


def _load():
    module = types.ModuleType("evotrias_subagent_config_rail")
    # as the host loads it: not in sys.modules, and without this test module's __future__ flags
    exec(compile(SOURCE, str(RAIL_FILE), "exec", dont_inherit=True), module.__dict__)
    return module


rail_module = _load()

KEPT = ["read_file", "bash", "skill_tool", "mcp_evotrias_select_parent", "mcp_evotrias_record_attempt"]
DROPPED = [
    "task_tool",
    "tool_call",
    "tool_search",
    "subagent_spawn",
    "sessions_spawn",
    "session_send",
    "cron",
    "cron_create_job",
    "heartbeat_get_job",
    "ask_user",
    "switch_mode",
    "acp_chat",
    "search_skill",
    "install_skill",
    "write_memory",
    "submit_goal_report",
    "evotrias_background_wait",
]
MARKER_RAILS = [object()]


def _card(name: str) -> ToolCard:
    return ToolCard(id=name, name=name)


def _spec(name: str, tools, task_loop: bool = True) -> SubAgentConfig:
    return SubAgentConfig(
        agent_card=AgentCard(name=name, description=f"{name} agent"),
        system_prompt=f"You are {name}.",
        tools=tools,
        rails=MARKER_RAILS,
        workspace="W",
        enable_task_loop=task_loop,
        max_iterations=7,
    )


def _agent(specs: list, abilities: list | None = None):
    if abilities is None:
        abilities = [_card(name) for name in KEPT + DROPPED]
        abilities.append(McpServerConfig(server_name="evotrias", server_path="python"))
    return SimpleNamespace(
        deep_config=SimpleNamespace(subagents=specs),
        ability_manager=SimpleNamespace(list=lambda: list(abilities)),
    )


class _Recorder:
    """Stands in for evotrias' logger, which writes to ./.evotrias/logs relative to cwd."""

    def __init__(self):
        self.records: list[tuple[str, str, dict]] = []

    def __getattr__(self, level):
        return lambda msg, **kwargs: self.records.append((level, msg, kwargs))


@pytest.fixture(autouse=True)
def log(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(rail_module, "logger", recorder)
    return recorder


def test_logs_through_evotrias_logger():
    from evotrias.logger import logger

    # the records land in <data root>/.evotrias/logs beside the hooks' and the MCP server's
    assert _load().logger is logger


def _call(agent, tool_name: str = "task_tool", subagent_type: str = "evotrias-task-executor", as_json=False):
    rail = rail_module.EvotriasSubagentConfigRail()
    rail.init(agent)
    args = {"subagent_type": subagent_type, "task_description": "go"}
    ctx = SimpleNamespace(inputs=SimpleNamespace(tool_name=tool_name, tool_args=json.dumps(args) if as_json else args))
    asyncio.run(rail.before_tool_call(ctx))


@pytest.mark.parametrize("as_json", [False, True], ids=["dict-args", "json-args"])
def test_incomplete_settings_get_tool_cards_and_run_single_round(as_json, log):
    spec = _spec("evotrias-task-executor", ["*"])
    agent = _agent([spec])

    _call(agent, as_json=as_json)

    completed = agent.deep_config.subagents[0]
    assert [card.name for card in completed.tools] == KEPT
    assert all(isinstance(card, ToolCard) for card in completed.tools)
    assert completed.enable_task_loop is False
    # every other field is the host's own
    for field in fields(SubAgentConfig):
        if field.name not in ("tools", "enable_task_loop", "rails"):
            assert getattr(completed, field.name) == getattr(spec, field.name), field.name
    # the host's rails are kept, in order; the skill-view template is added after them
    assert completed.rails[:-1] == MARKER_RAILS and spec.rails is MARKER_RAILS
    assert isinstance(completed.rails[-1], SkillUseRail)
    assert log.records == [
        ("info", f"evotrias_subagent_config: completed evotrias-task-executor ({len(KEPT)} tools, single-round)", {}),
        ("info", "evotrias_subagent_config: evotrias-task-executor sees the parent's skills", {}),
    ]


def test_a_tool_list_in_the_agent_definition_still_filters():
    agent = _agent([_spec("evotrias-init-explorer", ["bash", "mcp_evotrias_select_parent", "task_tool"])])

    _call(agent, subagent_type="evotrias-init-explorer")

    # the listed tools that exist, minus the ones a subagent must not get
    assert [card.name for card in agent.deep_config.subagents[0].tools] == ["bash", "mcp_evotrias_select_parent"]


def test_only_single_round_is_set_when_the_tools_are_already_cards():
    cards = [_card("bash")]
    agent = _agent([_spec("evotrias-meta-guidance-generator", cards)])

    _call(agent, subagent_type="evotrias-meta-guidance-generator")

    completed = agent.deep_config.subagents[0]
    assert completed.tools == cards
    assert completed.enable_task_loop is False


def test_complete_settings_are_left_alone(log):
    template = rail_module._InheritedSkills(None, skills_dir=[], include_tools=False)
    spec = replace(_spec("evotrias-task-executor", [_card("bash")], task_loop=False), rails=[template])
    agent = _agent([spec])

    _call(agent)
    _call(agent)

    assert agent.deep_config.subagents[0] is spec
    assert log.records == []


def test_settings_already_complete_in_tools_still_get_the_skill_view_once(log):
    spec = _spec("evotrias-task-executor", [_card("bash")], task_loop=False)
    agent = _agent([spec])

    _call(agent)
    _call(agent)

    completed = agent.deep_config.subagents[0]
    assert completed.tools == spec.tools and completed.enable_task_loop is False
    assert [type(rail).__name__ for rail in completed.rails] == ["object", "_InheritedSkills"]
    assert log.records == [("info", "evotrias_subagent_config: evotrias-task-executor sees the parent's skills", {})]


def test_a_skill_rail_the_host_already_gave_the_agent_is_kept_and_nothing_added():
    own = SkillUseRail(skills_dir=[], include_tools=False)
    spec = replace(_spec("evotrias-task-executor", [_card("bash")], task_loop=False), rails=[own])
    agent = _agent([spec])

    _call(agent)

    assert agent.deep_config.subagents[0] is spec


# ---- the skill view a subagent inherits ----


def _skill(root, name: str, description: str) -> None:
    (root / name).mkdir(parents=True)
    (root / name / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nbody of {name}\n", encoding="utf-8"
    )


@pytest.fixture
def parent_skills(tmp_path):
    """The parent's SkillUseRail over the skill library and a connector's skill directory."""
    library, connector = tmp_path / "skills", tmp_path / "mcp" / "skills" / "bench"
    _skill(library, "evotrias-task-exec", "the executor workflow")
    _skill(library, "switched-off", "disabled in skill management")
    _skill(connector, "demo-problem", "a problem a connector brings")
    rail = SkillUseRail(
        skills_dir=[str(library), str(connector)],
        skill_mode="all",
        disabled_skills=["switched-off"],
        max_skills=50,
    )
    asyncio.run(rail.reload_skills())
    return SimpleNamespace(rail=rail, library=library, connector=connector)


def _template(parent_rail):
    owner = SimpleNamespace(find_rails_by_type=lambda types_: [parent_rail])
    return rail_module._InheritedSkills(owner, skills_dir=[], include_tools=False)


def test_each_fork_mirrors_the_parents_skill_rail_at_that_moment(parent_skills, log):
    template = _template(parent_skills.rail)

    first, second = template.fork_for_agent(), template.fork_for_agent()

    assert first is not second and first is not template  # one per subagent created
    assert first.skills_dir == [str(parent_skills.library), str(parent_skills.connector)]
    assert (first.skill_mode, first.disabled_skills, first.max_skills) == ("all", {"switched-off"}, 50)
    assert first.include_tools is False  # read_file, bash and skill_tool come with the tool cards
    # a connector ticked (or a plugin mounted) later reaches the next subagent
    parent_skills.rail.skills_dir = [*parent_skills.rail.skills_dir, "later/skills"]
    assert template.fork_for_agent().skills_dir[-1] == "later/skills"
    assert ("info", "evotrias_subagent_config: subagent skill view from 2 dirs, mode=all", {}) in log.records


def test_a_parent_without_a_skill_rail_gives_an_empty_view(log):
    fork = rail_module._InheritedSkills(SimpleNamespace(), skills_dir=[], include_tools=False).fork_for_agent()

    assert fork.skills_dir == [] and fork.include_tools is False
    assert log.records == [
        ("warning", "evotrias_subagent_config: the parent has no skill rail; the subagent sees no skills", {})
    ]


def test_the_inherited_skill_list_gives_each_skill_md_path(parent_skills):
    fork = _template(parent_skills.rail).fork_for_agent()
    fork.system_prompt_builder = SimpleNamespace(language="en")
    asyncio.run(fork.reload_skills())

    text = " ".join(fork._build_skills_section().content.values())

    assert "`demo-problem`" in text and "`evotrias-task-exec`" in text and "switched-off" not in text
    paths = [line.strip() for line in text.splitlines() if line.strip().startswith("Path:")]
    expected = (parent_skills.connector / "demo-problem" / "SKILL.md").as_posix()
    assert f"Path: {expected}" in paths and len(paths) == 2
    assert all("\\" not in line for line in paths)  # POSIX form, as the bash tool takes it


def test_the_host_takes_the_fork_as_the_subagents_skill_rail(parent_skills):
    # the host's own assembly adds a default SkillUseRail only when none is given
    factory = pytest.importorskip("openjiuwen.harness.factory")
    fork = _template(parent_skills.rail).fork_for_agent()

    parts = factory.resolve_deep_agent_parts(None, rails=[fork], enable_task_loop=False)

    assert [rail for rail in parts.rails if isinstance(rail, SkillUseRail)] == [fork]


@pytest.mark.parametrize(
    ("tool_name", "subagent_type"),
    [("bash", "evotrias-task-executor"), ("task_tool", "my-own-agent"), ("task_tool", "general-purpose")],
)
def test_other_tools_and_other_agents_are_not_touched(tool_name, subagent_type):
    specs = [_spec("evotrias-task-executor", ["*"]), _spec("my-own-agent", ["*"])]
    agent = _agent(list(specs))

    _call(agent, tool_name=tool_name, subagent_type=subagent_type)

    assert agent.deep_config.subagents == specs


def test_an_unknown_agent_or_a_failure_never_interrupts_the_turn(log):
    _call(_agent([]))  # evotrias' agent missing from the parent's list
    assert log.records == [
        ("warning", "evotrias_subagent_config: evotrias-task-executor is not among the parent's subagents", {})
    ]
    _call(SimpleNamespace())  # no deep_config at all

    failing = SimpleNamespace(
        deep_config=SimpleNamespace(subagents=[_spec("evotrias-task-executor", ["*"])]),
        ability_manager=SimpleNamespace(list=lambda: 1 / 0),
    )
    log.records.clear()
    _call(failing)  # raises inside; must be swallowed, with its traceback logged
    assert failing.deep_config.subagents[0].enable_task_loop is True
    assert log.records == [
        ("error", "evotrias_subagent_config: could not complete the subagent settings", {"exc_info": True})
    ]


def test_targets_are_evotrias_agents():
    assert rail_module.TARGETS == set(AGENT_TYPE_MAP)


def test_the_host_reads_the_registered_class_description_and_priority_from_the_source():
    rail_manager = pytest.importorskip("jiuwenswarm.agents.harness.common.plugins.rail_manager")
    manager = rail_manager.RailManager
    registered = json.loads((TEMPLATES / "jiuwenswarm/extensions_config.json").read_text(encoding="utf-8"))
    entry = registered["evotrias_subagent_config"]

    assert entry["name"] == RAIL_FILE.parent.name
    assert manager._extract_class_name(SOURCE, "x") == entry["class_name"] == "EvotriasSubagentConfigRail"
    assert manager._extract_description(SOURCE) == entry["description"]
    assert manager._extract_priority(SOURCE) == entry["priority"]
    assert entry["description"] == rail_module.EvotriasSubagentConfigRail.__doc__
