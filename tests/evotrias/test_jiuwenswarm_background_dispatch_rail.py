# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""The jiuwenswarm background-dispatch rail extension (RFC §6.5), against the host's real types.

Uses the host's ``Tool``, ``ToolCard`` and resource manager with a stand-in task_tool that
sleeps.  The template file is executed from source rather than imported, so no
``__pycache__`` is left inside the templates tree for setup to copy into the host.
"""

from __future__ import annotations

import asyncio
import json
import time
import types
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("openjiuwen")

from openjiuwen.core.foundation.tool import Tool, ToolCard, ToolExposure, ToolOutput  # noqa: E402
from openjiuwen.core.runner import Runner  # noqa: E402

from evotrias.setup.install import TEMPLATES  # noqa: E402

RAIL_FILE = TEMPLATES / "jiuwenswarm/extensions/evotrias_background_dispatch/rail.py"
SOURCE = RAIL_FILE.read_text(encoding="utf-8")
EXECUTOR = "evotrias-task-executor"


def _load():
    module = types.ModuleType("evotrias_background_dispatch_rail")
    # as the host loads it: not in sys.modules, and without this test module's __future__ flags
    exec(compile(SOURCE, str(RAIL_FILE), "exec", dont_inherit=True), module.__dict__)
    return module


rail_module = _load()


class _Recorder:
    def __init__(self):
        self.records: list[tuple[str, str]] = []

    def __getattr__(self, level):
        return lambda msg, **kwargs: self.records.append((level, msg))


class FakeTaskTool(Tool):
    """task_tool stand-in: ``SLEEP=<s>`` in the description sets its run time, ``FAIL`` makes it raise."""

    def __init__(self, card):
        super().__init__(card)
        self.calls: list[dict] = []

    async def invoke(self, inputs, **kwargs):
        self.calls.append(dict(inputs))
        description = str(inputs.get("task_description", ""))
        if "FAIL" in description:
            raise RuntimeError("boom")
        if "SLEEP=" in description:
            await asyncio.sleep(float(description.split("SLEEP=")[1].split()[0]))
        return ToolOutput(success=True, data={"output": f"done {description.splitlines()[0]}"})

    async def stream(self, inputs, **kwargs):
        pass

    def render_for_llm(self, output):
        return output.data["output"]


class FakeAbilities:
    def __init__(self, card):
        self.card = card
        self.added: dict[str, tuple] = {}
        self.removed: list[str] = []

    def get(self, name):
        return self.card if name == "task_tool" else None

    def add_ability(self, card, tool):
        self.added[card.name] = (card, tool)

    def remove_ability(self, name):
        self.removed.append(name)


class Session:
    def __init__(self, sid):
        self.sid = sid

    def get_session_id(self):
        return self.sid


@pytest.fixture
def log(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(rail_module, "logger", recorder)
    return recorder


@pytest.fixture
def host():
    """A task_tool registered in the host's resource manager, and an agent that owns it."""
    card = ToolCard(
        id=f"task_tool_{uuid.uuid4().hex[:8]}",
        name="task_tool",
        description="dispatch a subagent",
        input_params={"type": "object", "properties": {"subagent_type": {"type": "string"}}},
    )
    tool = FakeTaskTool(card)
    Runner.resource_mgr.add_tool(tool)
    agent = SimpleNamespace(ability_manager=FakeAbilities(card))
    yield SimpleNamespace(card=card, tool=tool, agent=agent)
    Runner.resource_mgr.remove_tool(card.id)


def _rail(host):
    rail = rail_module.EvotriasBackgroundDispatchRail()
    rail.init(host.agent)
    return rail


def _wait_tool(host):
    return host.agent.ability_manager.added[rail_module.WAIT_TOOL][1]


def _task(desc, stamp=None, subagent=EXECUTOR, background=True):
    text = desc if stamp is None else f"{desc}\nrun_id:run-Z\ntask_id:{stamp}\n"
    args = {"subagent_type": subagent, "task_description": text}
    if background is not None:
        args["background"] = background
    return args


def test_init_registers_the_wait_tool_and_extends_task_tool_once(host, log):
    rail = _rail(host)

    card, tool = host.agent.ability_manager.added["evotrias_background_wait"]
    assert tool.card is card
    assert card.exposure == ToolExposure.DIRECT and card.parallel_safe is False
    assert card.properties["resilience"]["timeout_s"] < 3600
    assert Runner.resource_mgr.get_tool(tool_id=host.card.id) is host.tool
    assert host.card.input_params["properties"]["background"]["type"] == "boolean"
    assert host.card.description.endswith(rail_module.TOOL_DESC_SUFFIX)
    assert host.card.parallel_safe is False  # several dispatches in one reply run one by one
    patched = host.tool.invoke
    asyncio.run(rail.before_invoke(None))  # every turn checks again
    assert host.tool.invoke is patched
    assert host.card.description.count("Background dispatch:") == 1


def test_without_the_flag_task_tool_works_as_before(host, log):
    _rail(host)

    out = asyncio.run(host.tool.invoke(_task("sync", background=None), session=Session("s1")))
    asyncio.run(host.tool.invoke(_task("sync false", background=False), session=Session("s1")))

    assert out.data["output"] == "done sync"
    assert all("background" not in call for call in host.tool.calls)


def test_background_dispatches_return_at_once_and_the_wait_reports_them_in_finish_order(host, log):
    _rail(host)
    s1, s2 = Session("s1"), Session("s2")

    async def scenario():
        started = time.time()
        for name, sleep in (("a", 0.6), ("b", 0.2), ("c", 1.0)):
            out = await host.tool.invoke(_task(f"{name} SLEEP={sleep}", stamp=f"task_{name}"), session=s1)
            assert out.success and set(out.data) == {"output"}  # any other key renders as a browser result
            assert out.data["output"].startswith("[background] evotrias-task-executor started")
        assert time.time() - started < 0.2
        await host.tool.invoke(_task("other SLEEP=0.1", stamp="task_x"), session=s2)

        wait = _wait_tool(host)
        first = (await wait.invoke({"timeout_s": 5}, session=s1)).data["content"]
        second = (await wait.invoke({"timeout_s": 5}, session=s1)).data["content"]
        third = (await wait.invoke({}, session=s1)).data["content"]
        empty = (await wait.invoke({}, session=s1)).data["content"]
        other = (await wait.invoke({}, session=s2)).data["content"]
        return first, second, third, empty, other

    first, second, third, empty, other = asyncio.run(scenario())

    assert first.startswith("1 finished, 2 still running (task_a, task_c).")
    assert f"- task_id: task_b | {EXECUTOR} | ok | " in first and "result: done b SLEEP=0.2" in first
    assert "task_a" in second.splitlines()[1] and "task_b" not in second
    assert "- task_id: task_c" in third and third.startswith("1 finished, 0 still running.")
    assert empty == "0 finished, 0 still running."
    assert "- task_id: task_x" in other  # sessions are kept apart
    assert all("background" not in call for call in host.tool.calls)


def test_timeouts_and_failures_are_reported(host, log, monkeypatch):
    _rail(host)
    monkeypatch.setattr(rail_module, "resolve_subagent_task_timeout_s", lambda: 0.2)
    s1 = Session("s1")

    async def scenario():
        await host.tool.invoke(_task("slow SLEEP=5", stamp="task_slow"), session=s1)
        await host.tool.invoke(_task("FAIL", stamp="task_fail"), session=s1)
        wait = _wait_tool(host)
        started = time.time()
        quick = (await wait.invoke({"timeout_s": 1}, session=s1)).data["content"]
        later = (await wait.invoke({"timeout_s": 2}, session=s1)).data["content"]
        return quick, later, time.time() - started

    quick, later, elapsed = asyncio.run(scenario())

    assert f"- task_id: task_fail | {EXECUTOR} | error | " in quick and "RuntimeError: boom" in quick
    assert f"- task_id: task_slow | {EXECUTOR} | timeout | " in quick + later
    assert elapsed < 2


def test_the_wait_returns_empty_after_its_timeout(host, log):
    _rail(host)
    s1 = Session("s1")

    async def scenario():
        await host.tool.invoke(_task("slow SLEEP=3", stamp="task_slow"), session=s1)
        started = time.time()
        content = (await _wait_tool(host).invoke({"timeout_s": 1}, session=s1)).data["content"]
        return content, time.time() - started

    content, elapsed = asyncio.run(scenario())

    assert content == "No background task finished within 1s; 0 finished, 1 still running (task_slow)."
    assert 0.9 < elapsed < 1.6


def test_an_executor_dispatch_without_its_task_stamp_is_refused(host, log):
    _rail(host)

    with pytest.raises(Exception, match="no task_id line"):
        asyncio.run(host.tool.invoke(_task("unstamped"), session=Session("s1")))
    out = asyncio.run(host.tool.invoke(_task("helper", subagent="general-purpose"), session=Session("s1")))

    assert out.data["output"].startswith("[background] general-purpose started in the background (task_id: bg-")
    assert ("warning", "evotrias_background_dispatch: refused evotrias-task-executor (session=True)") in log.records


def test_a_cancelled_wait_leaves_the_dispatch_running_for_the_next_wait(host, log):
    # the user stopping the orchestrator's turn cancels its wait, not its executors
    _rail(host)
    s1 = Session("s1")

    async def scenario():
        await host.tool.invoke(_task("run SLEEP=0.5", stamp="task_r"), session=s1)
        wait = _wait_tool(host)
        waiting = asyncio.create_task(wait.invoke({"timeout_s": 10}, session=s1))
        await asyncio.sleep(0.1)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        return (await wait.invoke({"timeout_s": 5}, session=s1)).data["content"]

    assert f"- task_id: task_r | {EXECUTOR} | ok | " in asyncio.run(scenario())


def test_uninit_restores_task_tool_and_removes_the_wait_tool(host, log):
    rail = _rail(host)
    original_description = "dispatch a subagent"

    rail.uninit(host.agent)

    assert host.agent.ability_manager.removed == ["evotrias_background_wait"]
    assert "background" not in host.card.input_params["properties"]
    assert host.card.description == original_description
    assert host.card.parallel_safe is True
    out = asyncio.run(host.tool.invoke(_task("plain", background=None), session=Session("s1")))
    assert out.data["output"] == "done plain"


def test_logs_through_evotrias_logger():
    from evotrias.logger import logger

    assert _load().logger is logger


def test_the_host_reads_the_registered_class_description_and_priority_from_the_source():
    rail_manager = pytest.importorskip("jiuwenswarm.agents.harness.common.plugins.rail_manager")
    manager = rail_manager.RailManager
    registered = json.loads((TEMPLATES / "jiuwenswarm/extensions_config.json").read_text(encoding="utf-8"))
    entry = registered["evotrias_background_dispatch"]

    assert entry["name"] == RAIL_FILE.parent.name
    assert manager._extract_class_name(SOURCE, "x") == entry["class_name"] == "EvotriasBackgroundDispatchRail"
    assert manager._extract_description(SOURCE) == entry["description"]
    assert manager._extract_priority(SOURCE) == entry["priority"]
    assert entry["description"] == rail_module.EvotriasBackgroundDispatchRail.__doc__
