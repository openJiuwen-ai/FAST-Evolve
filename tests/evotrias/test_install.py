# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for evotrias.setup.install: the install strategies, the JSON merge rules, and a workspace
set up end to end for each harness."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jinja2 import UndefinedError

from evotrias import cli
from evotrias.enums_and_consts import MCP_SERVER_NAME, InstallMode
from evotrias.setup.harness.claude import ClaudeHarness
from evotrias.setup.harness.deepseek import DeepseekHarness
from evotrias.setup.harness.jiuwenswarm import JiuwenswarmHarness
from evotrias.setup.harness.opencode import OpencodeHarness
from evotrias.setup.harness.registry import HARNESSES
from evotrias.setup.install import (
    STRATEGIES,
    TEMPLATES,
    install,
    merge_dotenv,
    merge_json,
    merge_json_data,
    merge_yaml,
    overwrite,
    render_jinja,
)

# ---- strategies: render_jinja ----


def _write(path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def test_jinja_file_is_rendered_and_suffix_dropped(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "agent.md.jinja", "harness={{ harness }}\n")

    render_jinja(src, dst, {"harness": "claude"})

    assert not (dst / "agent.md.jinja").exists()
    assert (dst / "agent.md").read_bytes() == b"harness=claude\n"


def test_other_files_are_copied_byte_for_byte(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "plain.md", "{{ not_a_variable }}\r\n")
    blob = bytes(range(256))
    (src / "logo.png").write_bytes(blob)

    render_jinja(src, dst, {})

    assert (dst / "plain.md").read_bytes() == b"{{ not_a_variable }}\r\n"
    assert (dst / "logo.png").read_bytes() == blob


def test_nested_directories_are_recreated(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "skills" / "evolve" / "SKILL.md.jinja", "x\n")
    _write(src / "plugins" / "bridge.ts", "y\n")

    render_jinja(src, dst, {})

    assert (dst / "skills" / "evolve" / "SKILL.md").read_text(encoding="utf-8") == "x\n"
    assert (dst / "plugins" / "bridge.ts").read_text(encoding="utf-8") == "y\n"


def test_undefined_variable_raises(tmp_path):
    src = tmp_path / "src"
    _write(src / "a.md.jinja", "{{ tool.reed }}\n")

    with pytest.raises(UndefinedError):
        render_jinja(src, tmp_path / "dst", {"tool": {"read": "Read"}})


def test_block_tags_leave_no_blank_lines(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "a.md.jinja", 'before\n    {% if harness == "claude" %}\nclaude only\n    {% endif %}\nafter\n')

    render_jinja(src, dst, {"harness": "claude"})
    assert (dst / "a.md").read_text(encoding="utf-8") == "before\nclaude only\nafter\n"

    render_jinja(src, dst, {"harness": "opencode"})
    assert (dst / "a.md").read_text(encoding="utf-8") == "before\nafter\n"


def test_rendered_output_keeps_trailing_newline_and_uses_lf(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "a.md.jinja", "line1\r\nline2\r\n")

    render_jinja(src, dst, {})

    assert (dst / "a.md").read_bytes() == b"line1\nline2\n"


def test_existing_files_not_in_template_are_kept(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "a.md", "new\n")
    _write(dst / "a.md", "old\n")
    _write(dst / "user-skill" / "SKILL.md", "mine\n")

    render_jinja(src, dst, {})

    assert (dst / "a.md").read_text(encoding="utf-8") == "new\n"
    assert (dst / "user-skill" / "SKILL.md").read_text(encoding="utf-8") == "mine\n"


def test_renders_nested_directories(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    _write(src / "a.md.jinja", "a\n")
    _write(src / "sub" / "b.txt", "b\n")

    render_jinja(src, dst, {})

    assert sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file()) == ["a.md", "sub/b.txt"]


# ---- merge_json_data ----


def test_merge_objects_keeps_user_keys():
    user = {"mcpServers": {"github": {"command": "gh"}}, "theme": "dark"}
    template = {"mcpServers": {"evotrias": {"command": "python"}}}

    assert merge_json_data(user, template) == {
        "mcpServers": {"github": {"command": "gh"}, "evotrias": {"command": "python"}},
        "theme": "dark",
    }


def test_merge_arrays_appends_missing_elements_only():
    user = {"allow": ["Bash(ls *)", "Skill(evolve)"]}
    template = {"allow": ["Skill(evolve)", "mcp__evotrias__*"]}

    assert merge_json_data(user, template) == {"allow": ["Bash(ls *)", "Skill(evolve)", "mcp__evotrias__*"]}


def test_merge_arrays_dedupes_equal_objects():
    hook = {"matcher": "*", "hooks": [{"type": "command", "command": "python -m evotrias.hooks claude pre_tool_use"}]}
    mine = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-check"}]}

    assert merge_json_data({"PreToolUse": [mine, hook]}, {"PreToolUse": [hook]}) == {"PreToolUse": [mine, hook]}


@pytest.mark.parametrize(
    ("user", "template"),
    [("ask", "allow"), ({"bash": "ask"}, "allow"), ("x", {"k": 1}), ([1], {"k": 1})],
    ids=["scalar", "object-to-scalar", "scalar-to-object", "array-to-object"],
)
def test_merge_scalar_or_type_mismatch_takes_template(user, template):
    assert merge_json_data({"permission": user}, {"permission": template}) == {"permission": template}


def test_merge_does_not_modify_inputs():
    user = {"a": {"b": [1]}}
    template = {"a": {"b": [2], "c": 3}}

    merge_json_data(user, template)

    assert user == {"a": {"b": [1]}}
    assert template == {"a": {"b": [2], "c": 3}}


# ---- merge_json / overwrite / STRATEGIES ----


def test_merge_json_creates_missing_file(tmp_path, log):
    src, dst = tmp_path / "t.json", tmp_path / "ws" / "settings.json"
    _write(src, '{"k": [1]}')

    merge_json(src, dst, {})

    assert json.loads(dst.read_text(encoding="utf-8")) == {"k": [1]}


def test_merge_json_keeps_user_key_order(tmp_path, log):
    src, dst = tmp_path / "t.json", tmp_path / "settings.json"
    _write(src, '{"a": 1}')
    _write(dst, '{"z": 0, "b": 0}')

    merge_json(src, dst, {})

    assert list(json.loads(dst.read_text(encoding="utf-8"))) == ["z", "b", "a"]


def test_merge_json_skips_write_when_nothing_changes(tmp_path, log):
    src, dst = tmp_path / "t.json", tmp_path / "settings.json"
    _write(src, '{"a": [1]}')
    _write(dst, '{"a": [1, 2]}')
    mtime = dst.stat().st_mtime_ns

    merge_json(src, dst, {})

    assert dst.read_text(encoding="utf-8") == '{"a": [1, 2]}'
    assert dst.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("content", ["{not json", "[1, 2]", ""], ids=["invalid", "top-level-array", "empty"])
def test_merge_json_replaces_unusable_user_file(tmp_path, log, content):
    src, dst = tmp_path / "t.json", tmp_path / "settings.json"
    _write(src, '{"a": 1}')
    _write(dst, content)

    merge_json(src, dst, {})

    assert json.loads(dst.read_text(encoding="utf-8")) == {"a": 1}
    assert log.warnings  # the user's content is dropped, so say so in the log


def test_merge_json_keeps_a_user_file_written_with_a_bom(tmp_path, log):
    # PowerShell writes UTF-8 with a BOM; reading that as unusable would drop the user's records
    src, dst = tmp_path / "t.json", tmp_path / "state.json"
    _write(src, '{"a": 1}')
    dst.write_bytes(b"\xef\xbb\xbf" + b'{"z": 0}')

    merge_json(src, dst, {})

    assert json.loads(dst.read_text(encoding="utf-8")) == {"z": 0, "a": 1}
    assert not log.warnings


def test_overwrite_copies_bytes(tmp_path):
    src, dst = tmp_path / "bridge.ts", tmp_path / "ws" / "plugins" / "bridge.ts"
    src.write_bytes(b"line\r\n")
    _write(dst, "old\n")

    overwrite(src, dst, {})

    assert dst.read_bytes() == b"line\r\n"


# ---- strategies: merge_yaml ----

_HOOK_TEMPLATE = """\
hooks:
  PreToolUse:
    - matcher: "task_tool"
      hooks:
        - type: command
          command: "python -m evotrias.hooks jiuwenswarm pre_tool_use"
"""


def _pre_tool_use(path) -> list:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]


def test_merge_yaml_keeps_the_users_own_hooks_and_comments(tmp_path):
    src, dst = tmp_path / "config.yaml", tmp_path / "config.yaml.user"
    _write(src, _HOOK_TEMPLATE)
    _write(
        dst,
        "# my instance\n"
        "hooks:\n"
        "  PreToolUse:\n"
        "    - matcher: '*'  # audit everything\n"
        "      hooks:\n"
        "        - type: command\n"
        "          command: my-audit\n",
    )

    merge_yaml(src, dst, {})
    merge_yaml(src, dst, {})  # a second setup adds nothing

    text = dst.read_text(encoding="utf-8")
    assert "# my instance" in text and "# audit everything" in text
    commands = [entry["hooks"][0]["command"] for entry in _pre_tool_use(dst)]
    assert commands == ["my-audit", "python -m evotrias.hooks jiuwenswarm pre_tool_use"]


def test_merge_yaml_skips_write_when_nothing_changes(tmp_path):
    src, dst = tmp_path / "config.yaml", tmp_path / "data" / "config.yaml"
    _write(src, _HOOK_TEMPLATE)
    merge_yaml(src, dst, {})
    _write(dst, dst.read_text(encoding="utf-8") + "# a comment the user added\n")
    before = dst.read_bytes()

    merge_yaml(src, dst, {})

    assert dst.read_bytes() == before


def test_merge_yaml_leaves_an_unparseable_file_alone(tmp_path, capsys):
    src, dst = tmp_path / "config.yaml", tmp_path / "config.yaml.user"
    _write(src, _HOOK_TEMPLATE)
    _write(dst, "hooks: [unclosed\n")

    merge_yaml(src, dst, {})

    assert dst.read_text(encoding="utf-8") == "hooks: [unclosed\n"
    assert "Merge the following into it by hand" in capsys.readouterr().err


# ---- strategies: merge_dotenv ----

_DOTENV_TEMPLATE = "# explained in the template\nA_TIMEOUT=3600\nB_TIMEOUT=3600\n"


def test_merge_dotenv_creates_a_missing_file_without_the_templates_comments(tmp_path):
    src, dst = tmp_path / "env", tmp_path / "config" / ".env"
    _write(src, _DOTENV_TEMPLATE)

    merge_dotenv(src, dst, {})

    assert dst.read_text(encoding="utf-8") == "A_TIMEOUT=3600\nB_TIMEOUT=3600\n"


def test_merge_dotenv_sets_keys_in_place_and_keeps_every_other_line(tmp_path):
    src, dst = tmp_path / "env", tmp_path / ".env"
    _write(src, _DOTENV_TEMPLATE)
    _write(dst, "# model\nAPI_KEY=secret\nexport A_TIMEOUT=300\n\nPORT=19001")

    merge_dotenv(src, dst, {})

    assert dst.read_text(encoding="utf-8") == (
        "# model\nAPI_KEY=secret\nA_TIMEOUT=3600\n\nPORT=19001\nB_TIMEOUT=3600\n"
    )


def test_merge_dotenv_keeps_crlf_line_endings(tmp_path):
    src, dst = tmp_path / "env", tmp_path / ".env"
    _write(src, _DOTENV_TEMPLATE)
    dst.write_bytes(b"API_KEY=secret\r\nA_TIMEOUT=300\r\n")

    merge_dotenv(src, dst, {})

    assert dst.read_bytes() == b"API_KEY=secret\r\nA_TIMEOUT=3600\r\nB_TIMEOUT=3600\r\n"


def test_merge_dotenv_updates_every_assignment_of_a_key(tmp_path):
    # dotenv lets the last assignment win; leaving an earlier stale one would only confuse
    src, dst = tmp_path / "env", tmp_path / ".env"
    _write(src, _DOTENV_TEMPLATE)
    _write(dst, "A_TIMEOUT=1\nA_TIMEOUT=2\nB_TIMEOUT=3600\n")

    merge_dotenv(src, dst, {})

    assert dst.read_text(encoding="utf-8") == "A_TIMEOUT=3600\nA_TIMEOUT=3600\nB_TIMEOUT=3600\n"


def test_merge_dotenv_skips_write_when_nothing_changes(tmp_path):
    src, dst = tmp_path / "env", tmp_path / ".env"
    _write(src, _DOTENV_TEMPLATE)
    _write(dst, "B_TIMEOUT=3600\nA_TIMEOUT=3600\n")
    before = dst.stat().st_mtime_ns

    merge_dotenv(src, dst, {})

    assert dst.stat().st_mtime_ns == before


def test_every_install_mode_has_a_strategy():
    assert set(STRATEGIES) == set(InstallMode)


# ---- install ----

SHARED_FILES = [
    "agents/evotrias-init-explorer.md",
    "agents/evotrias-meta-guidance-generator.md",
    "agents/evotrias-task-executor.md",
    "skills/evolve/SKILL.md",
    "skills/evotrias-init-explore/SKILL.md",
    "skills/evotrias-task-exec/SKILL.md",
]
EXPECTED_FILES = {
    "claude": {
        *(f".claude/{rel}" for rel in SHARED_FILES),
        ".claude/settings.json",
        ".mcp.json",
        ".evotrias/active_harness",
    },
    "opencode": {
        *(f".opencode/{rel}" for rel in SHARED_FILES),
        "opencode.json",
        ".opencode/plugins/evotrias-bridge.ts",
        ".evotrias/active_harness",
    },
    # jiuwenswarm installs into the host instance's data root (its fixed workspace):
    # skills and agent definitions under the host's agent workspace, config at the root.
    "jiuwenswarm": {
        *(f"agent/workspace/.jiuwenswarm/{rel}" for rel in SHARED_FILES if rel.startswith("agents/")),
        *(f"agent/workspace/{rel}" for rel in SHARED_FILES if rel.startswith("skills/")),
        "config/config.yaml",
        "config/.env",
        "agent/workspace/extensions/evotrias_subagent_config/rail.py",
        "agent/workspace/extensions/evotrias_background_dispatch/rail.py",
        "agent/workspace/extensions/extensions_config.json",
        "agent/workspace/mcp/state.json",
        ".evotrias/active_harness",
    },
    "deepseek": {
        *(f"evotrias/{rel}" for rel in SHARED_FILES if rel.startswith("agents/")),
        *(rel for rel in SHARED_FILES if rel.startswith("skills/")),
        "evotrias/plugin/package.json",
        "evotrias/plugin/cordis.patch.yml",
        "evotrias/plugin/index.js",
        "evotrias/plugin/icon.svg",
        "evotrias/plugin/locale/en.json",
        "evotrias/plugin/locale/zh.json",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/package.json",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/cordis.patch.yml",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/index.js",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/icon.svg",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/locale/en.json",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/locale/zh.json",
        "profiles/desktop/package.json",
        ".evotrias/active_harness",
    },
}


@pytest.fixture(autouse=True)
def _quiet(log, monkeypatch, tmp_path):
    # keep evotrias.logger / any cwd-relative path away from the repository
    monkeypatch.chdir(tmp_path)


def _install(harness, workspace: Path) -> None:
    """Run the install generator to the end."""
    for _step in install(harness, workspace):
        pass


def _files(root: Path) -> set[str]:
    return {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}


def _snapshot(root: Path) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in _files(root)}


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _template_json(rel: str) -> dict:
    return json.loads((TEMPLATES / rel).read_text(encoding="utf-8"))


@pytest.mark.parametrize("harness", HARNESSES, ids=lambda h: h.name)
def test_install_into_empty_workspace(harness, tmp_path):
    workspace = tmp_path / "ws"

    _install(harness, workspace)

    assert _files(workspace) == EXPECTED_FILES[harness.name]
    assert (workspace / ".evotrias/active_harness").read_text(encoding="utf-8") == f"{harness.name}\n"


@pytest.mark.parametrize("harness", HARNESSES, ids=lambda h: h.name)
def test_agents_are_rendered_for_the_harness(harness, tmp_path):
    _install(harness, tmp_path)

    agents_dir = next(dst for src, dst, _mode in harness.install_entries if src == "agents")
    text = (tmp_path / agents_dir / "evotrias-task-executor.md").read_text(encoding="utf-8")
    metadata = yaml.safe_load(text.split("---")[1])
    assert set(metadata) == set(harness.agent_frontmatter_fields(name="n", description="d"))


def test_claude_config_files_equal_templates_in_empty_workspace(tmp_path):
    _install(ClaudeHarness(), tmp_path)

    assert _json(tmp_path / ".claude/settings.json") == _template_json("claude/settings.json")
    assert _json(tmp_path / ".mcp.json") == _template_json("claude/mcp.json")


def test_claude_setup_twice_registers_stop_failure_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ClaudeHarness, "detect", lambda self: "2.1.226 (Claude Code)")
    assert cli.main(["setup", "claude"]) == 0
    assert cli.main(["setup", "claude"]) == 0

    hooks = _json(tmp_path / ".claude/settings.json")["hooks"]
    assert hooks["StopFailure"] == [
        {"matcher": "*", "hooks": [{"type": "command", "command": "python -m evotrias.hooks claude stop_failure"}]}
    ]


def test_opencode_files_equal_templates_in_empty_workspace(tmp_path):
    _install(OpencodeHarness(), tmp_path)

    assert _json(tmp_path / "opencode.json") == _template_json("opencode/opencode.json")
    bridge = (TEMPLATES / "opencode/plugins/evotrias-bridge.ts").read_bytes()
    assert (tmp_path / ".opencode/plugins/evotrias-bridge.ts").read_bytes() == bridge


def test_jiuwenswarm_workspace_is_the_data_root(tmp_path, monkeypatch):
    # The whole host instance is the unit of installation: its config, hooks and
    # skill library are instance-wide.  The root follows the host's own
    # JIUWENSWARM_DATA_DIR / JIUWENSWARM_HOME contract.
    data_root = tmp_path / "elsewhere"
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(data_root))
    harness = JiuwenswarmHarness()

    _install(harness, harness.workspace)

    assert harness.workspace == data_root
    assert (data_root / "agent/workspace/skills/evolve/SKILL.md").is_file()
    assert (data_root / "agent/workspace/.jiuwenswarm/agents/evotrias-task-executor.md").is_file()
    assert "evotrias" in (data_root / "config/config.yaml").read_text(encoding="utf-8")
    assert (data_root / ".evotrias/active_harness").read_text(encoding="utf-8") == "jiuwenswarm\n"


def test_jiuwenswarm_data_root_follows_jiuwenswarm_home(tmp_path, monkeypatch):
    monkeypatch.delenv("JIUWENSWARM_DATA_DIR", raising=False)
    monkeypatch.setenv("JIUWENSWARM_HOME", str(tmp_path / "fakehome"))

    assert JiuwenswarmHarness().workspace == tmp_path / "fakehome" / ".jiuwenswarm"


def test_per_project_harnesses_have_no_fixed_workspace():
    assert ClaudeHarness().workspace is None
    assert OpencodeHarness().workspace is None


def test_jiuwenswarm_setup_twice_keeps_one_hook_per_event():
    # Every setup renders the same entries (no interpreter path in them), so each event
    # keeps exactly one evotrias hook; two would make the host run it twice.
    harness = JiuwenswarmHarness()
    _install(harness, harness.workspace)

    _install(harness, harness.workspace)

    hooks = yaml.safe_load((harness.workspace / "config/config.yaml").read_text(encoding="utf-8"))["hooks"]
    for event, entries in hooks.items():
        ours = [entry for entry in entries if "evotrias.hooks" in json.dumps(entry)]
        assert len(ours) == 1, event


def test_jiuwenswarm_setup_writes_no_interpreter_path(tmp_path, monkeypatch):
    # The user starts the host in the environment that has evotrias; setup names none.
    monkeypatch.setattr("sys.executable", str(tmp_path / "setup-env-7f3a" / "python.exe"))
    harness = JiuwenswarmHarness()

    _install(harness, harness.workspace)

    for path in harness.workspace.rglob("*"):
        if path.is_file():
            assert "setup-env-7f3a" not in path.read_text(encoding="utf-8", errors="replace"), path


def test_jiuwenswarm_hooks_run_in_the_python_on_path_without_a_shell():
    # The host runs `<shell> -c <command>`: the shell is the python on the host's PATH and
    # the command is Python code, so no bash is needed on any platform.
    harness = JiuwenswarmHarness()
    _install(harness, harness.workspace)

    hooks = yaml.safe_load((harness.workspace / "config/config.yaml").read_text(encoding="utf-8"))["hooks"]
    for event, entries in hooks.items():
        [hook] = [hook for entry in entries for hook in entry["hooks"]]
        assert hook["shell"] == "python", event
        compile(hook["command"], event, "exec")
        assert "evotrias.hooks" in hook["command"], event


def test_jiuwenswarm_writes_its_timeouts_into_the_hosts_dotenv(tmp_path):
    # The host reads <data root>/config/.env at start-up, however it is launched.
    harness = JiuwenswarmHarness()
    env_file = harness.workspace / "config/.env"
    _write(env_file, "API_KEY=secret\n")

    _install(harness, harness.workspace)

    lines = env_file.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "API_KEY=secret"
    assert {
        "OPENJIUWEN_SUBAGENT_TASK_TIMEOUT_S=3600",
        "DEFAULT_TOOL_CALL_TIMEOUT=3600",
        "JW_EXECUTE_CMD_MAX_TIMEOUT=3600",
    } <= set(lines)


def test_jiuwenswarm_installs_its_extensions_beside_the_users_own(tmp_path):
    # The host loads rail extensions from <agent workspace>/extensions/<name>/rail.py,
    # as registered in extensions_config.json; the user's own extensions stay registered.
    harness = JiuwenswarmHarness()
    extensions = harness.workspace / "agent/workspace/extensions"
    mine = {"name": "mine", "class_name": "MineRail", "enabled": False, "description": "", "priority": 10}
    _write(extensions / "extensions_config.json", json.dumps({"mine": mine}))

    _install(harness, harness.workspace)
    _install(harness, harness.workspace)

    for name in ("evotrias_subagent_config", "evotrias_background_dispatch"):
        rail = (TEMPLATES / f"jiuwenswarm/extensions/{name}/rail.py").read_bytes()
        assert (extensions / f"{name}/rail.py").read_bytes() == rail
    registered = _json(extensions / "extensions_config.json")
    assert registered == {"mine": mine, **_template_json("jiuwenswarm/extensions_config.json")}
    assert registered["evotrias_subagent_config"]["enabled"] is True
    assert registered["evotrias_background_dispatch"]["enabled"] is True


def test_jiuwenswarm_registers_its_mcp_server_as_a_connector_beside_the_users_own(tmp_path):
    # The Web UI lists connectors from <agent workspace>/mcp/state.json, not from
    # config.yaml; the record carries no arguments, so the server starts in the data root.
    harness = JiuwenswarmHarness()
    state_file = harness.workspace / "agent/workspace/mcp/state.json"
    other = {"transport": "stdio", "command": "uvx", "args": ["other"], "state": "connected"}
    _write(state_file, json.dumps({"version": 7, "mcp": {"other": other}, "mounts": {"m": {"k": 1}}}))

    _install(harness, harness.workspace)

    state = _json(state_file)
    assert state["version"] == 7  # the host's own bookkeeping is left alone
    assert state["mounts"] == {"m": {"k": 1}}
    assert state["mcp"]["other"] == other
    record = state["mcp"][MCP_SERVER_NAME]
    assert record["command"] == "python"
    assert record["args"] == ["-m", "evotrias.mcp"]
    assert record["server_id_scope"] == f"mcp:{MCP_SERVER_NAME}"
    assert (record["transport"], record["state"]) == ("stdio", "connected")
    config = yaml.safe_load((harness.workspace / "config/config.yaml").read_text(encoding="utf-8"))
    assert "mcp" not in config


def test_claude_install_keeps_user_config(tmp_path):
    user_hook = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-check"}]}
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/settings.json").write_text(
        json.dumps(
            {
                "model": "opus",
                "permissions": {"allow": ["Bash(ls *)"], "deny": ["Read(.env)"]},
                "hooks": {"PreToolUse": [user_hook]},
                "enabledMcpjsonServers": ["github"],
            }
        ),
        encoding="utf-8",
    )
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"github": {"command": "gh"}}}), encoding="utf-8")

    _install(ClaudeHarness(), tmp_path)

    settings = _json(tmp_path / ".claude/settings.json")
    template = _template_json("claude/settings.json")
    assert settings["model"] == "opus"
    assert settings["permissions"]["deny"] == ["Read(.env)"]
    assert settings["permissions"]["allow"] == ["Bash(ls *)", *template["permissions"]["allow"]]
    assert settings["hooks"]["PreToolUse"] == [user_hook, *template["hooks"]["PreToolUse"]]
    assert settings["enabledMcpjsonServers"] == ["github", "evotrias"]
    assert set(_json(tmp_path / ".mcp.json")["mcpServers"]) == {"github", "evotrias"}


def test_opencode_install_keeps_user_config_but_forces_permission(tmp_path):
    (tmp_path / "opencode.json").write_text(
        json.dumps({"model": "x/y", "permission": {"bash": "ask"}, "mcp": {"other": {"type": "remote"}}}),
        encoding="utf-8",
    )

    _install(OpencodeHarness(), tmp_path)

    config = _json(tmp_path / "opencode.json")
    assert config["model"] == "x/y"
    assert config["permission"] == "allow"
    assert set(config["mcp"]) == {"other", "evotrias"}


@pytest.mark.parametrize("harness", HARNESSES, ids=lambda h: h.name)
def test_install_leaves_user_files_alone(harness, tmp_path):
    problem_skill = tmp_path / harness.skills_dir / "circle-packing" / "SKILL.md"
    problem_skill.parent.mkdir(parents=True)
    problem_skill.write_text("mine\n", encoding="utf-8")
    notes = tmp_path / "notes.txt"
    notes.write_text("keep\n", encoding="utf-8")

    _install(harness, tmp_path)

    assert problem_skill.read_text(encoding="utf-8") == "mine\n"
    assert notes.read_text(encoding="utf-8") == "keep\n"


def test_unusable_user_json_is_replaced(tmp_path):
    (tmp_path / ".mcp.json").write_text("{ // comments are not JSON\n}", encoding="utf-8")

    _install(ClaudeHarness(), tmp_path)

    assert _json(tmp_path / ".mcp.json") == _template_json("claude/mcp.json")


@pytest.mark.parametrize("harness", HARNESSES, ids=lambda h: h.name)
def test_install_twice_changes_nothing(harness, tmp_path):
    _install(harness, tmp_path)
    before = _snapshot(tmp_path)
    merged = [tmp_path / dst for _src, dst, mode in harness.install_entries if mode == InstallMode.MERGE_JSON]
    mtimes = [path.stat().st_mtime_ns for path in merged]

    _install(harness, tmp_path)

    assert _snapshot(tmp_path) == before
    # merged JSON is not even rewritten when nothing changes
    assert [path.stat().st_mtime_ns for path in merged] == mtimes


def test_switching_harness_keeps_the_previous_one(tmp_path):
    _install(ClaudeHarness(), tmp_path)
    claude_files = {rel: data for rel, data in _snapshot(tmp_path).items() if not rel.startswith(".evotrias/")}

    _install(OpencodeHarness(), tmp_path)

    after = _snapshot(tmp_path)
    assert {rel: after[rel] for rel in claude_files} == claude_files
    assert after[".evotrias/active_harness"] == b"opencode\n"


@pytest.mark.parametrize("harness", HARNESSES, ids=lambda h: h.name)
def test_install_steps_one_entry_at_a_time(harness, tmp_path):
    steps = install(harness, tmp_path)

    assert list(tmp_path.iterdir()) == []  # lazy: nothing happens before iterating
    assert list(steps) == [dst for _src, dst, _mode in harness.install_entries] + [".evotrias/active_harness"]


def test_deepseek_workspace_follows_dsh_home_and_preserves_existing_bundles(tmp_path, monkeypatch):
    dsh_home = tmp_path / "custom-dsh"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    harness = DeepseekHarness()

    profile_manifest = dsh_home / "profiles/desktop/package.json"
    _write(
        profile_manifest,
        json.dumps(
            {
                "name": "dsh-profile-desktop",
                "private": True,
                "dependencies": {"@other/plugin": "^1.0.0"},
                "dsh": {
                    "profile": {
                        "bundles": [
                            "@deepseek-ai/dsh-base",
                            "@deepseek-ai/dsh-web-app",
                            "@deepseek-ai/dsh-desktop-host",
                            "@other/plugin",
                        ]
                    }
                },
            }
        ),
    )

    _install(harness, harness.workspace)

    assert harness.workspace == dsh_home.resolve()
    merged = _json(profile_manifest)
    assert merged["dependencies"] == {
        "@other/plugin": "^1.0.0",
        "@local/evotrias-dsh-plugin": "file:../../evotrias/plugin",
    }
    assert merged["dsh"]["profile"]["bundles"] == [
        "@deepseek-ai/dsh-base",
        "@deepseek-ai/dsh-web-app",
        "@deepseek-ai/dsh-desktop-host",
        "@other/plugin",
        "@local/evotrias-dsh-plugin",
    ]
    assert (dsh_home / "evotrias/plugin/index.js").read_bytes() == (
        dsh_home / "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/index.js"
    ).read_bytes()
    assert (dsh_home / ".evotrias/active_harness").read_text(encoding="utf-8") == "deepseek\n"


@pytest.mark.parametrize(
    "fake_python",
    [
        "/opt/homebrew/Caskroom/miniconda/base/envs/AgentEvolve/bin/python",
        r"C:\Program Files\Python Env\python.exe",
    ],
    ids=["posix-conda", "windows-spaces-backslashes"],
)
def test_deepseek_install_renders_python_executable_into_cordis_patch(tmp_path, monkeypatch, fake_python):
    monkeypatch.setattr("sys.executable", fake_python)
    dsh_home = tmp_path / "dsh"
    monkeypatch.setenv("DSH_HOME", str(dsh_home))
    harness = DeepseekHarness()

    _install(harness, harness.workspace)

    expected = json.dumps(fake_python)
    for rel in (
        "evotrias/plugin/cordis.patch.yml",
        "profiles/desktop/node_modules/@local/evotrias-dsh-plugin/cordis.patch.yml",
    ):
        text = (dsh_home / rel).read_text(encoding="utf-8")
        assert f"command: {expected}" in text
        assert f"pythonExecutable: {expected}" in text
        assert "{{" not in text


