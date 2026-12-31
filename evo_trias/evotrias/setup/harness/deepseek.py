# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from evotrias.enums_and_consts import MCP_SERVER_NAME, InstallMode
from evotrias.setup.harness.base import Harness

_DETECT_TIMEOUT_S = 10
_BUNDLE_NODE_MODULES = "profiles/desktop/node_modules/@local/evotrias-dsh-plugin"
_PROFILE_MANIFEST = Path("profiles") / "desktop" / "package.json"


def _candidate_executables() -> list[str]:
    """Candidate paths for the ``dsh`` CLI: PATH first, then platform app bundles."""
    candidates: list[str] = []
    on_path = shutil.which("dsh")
    if on_path:
        candidates.append(on_path)

    if sys.platform == "darwin":
        app_cli = Path("/Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh")
        user_app_cli = Path.home() / "Applications/DeepSeek Harness.app/Contents/Resources/runtime/cli/bin/dsh"
        for candidate in (app_cli, user_app_cli):
            if candidate.is_file():
                candidates.append(str(candidate))
    elif sys.platform == "win32":
        local_app = os.getenv("LOCALAPPDATA")
        if local_app:
            win_cli = Path(local_app) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "cli" / "bin" / "dsh.cmd"
            if win_cli.is_file():
                candidates.append(str(win_cli))

    return candidates


def _profile_is_initialized(dsh_home: Path) -> bool:
    """True when ``profiles/desktop/package.json`` exists and parses as a JSON object."""
    manifest = dsh_home / _PROFILE_MANIFEST
    if not manifest.is_file():
        return False
    try: # 
        data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict)


class DeepseekHarness(Harness):
    name = "deepseek"
    tool_names = {
        "skill": "skill",
        "read": "read",
        "write": "write",
        "edit": "edit",
        "glob": "glob",
        "grep": "grep",
        "bash": "bash",
        "webfetch": "web_fetch",
    }
    background_arg = "background"
    executable = "dsh"
    setup_notes = (
        "Restart DeepSeek Harness Desktop so the EvoTrias plugin bundle loads. "
        "EvoTrias is bound to the Python interpreter used during setup; if you switch virtual environments later, "
        "re-run `evotrias setup` from the new environment.",
        "In DeepSeek Harness Desktop, open a project workspace, choose an appropriate session permission mode "
        "(background subagents cannot open interactive approval dialogs), and start evolution with `/evolve`.",
    )

    @staticmethod
    def _dsh_home() -> Path:
        """Resolve the DeepSeek Harness home directory, mirroring ``@deepseek-ai/dsh-home-paths``."""
        raw = os.getenv("DSH_HOME")
        if raw is not None and raw.strip():
            return Path(raw.strip()).expanduser().resolve()
        return (Path.home() / ".dsh").resolve()

    @property
    def workspace(self) -> Path:
        """DeepSeek Harness Desktop is a single-instance host installed globally under ``$DSH_HOME``."""
        return self._dsh_home()

    skills_dir = "skills"
    install_entries = [
        ("agents", "evotrias/agents", InstallMode.RENDER_JINJA),
        ("skills", skills_dir, InstallMode.RENDER_JINJA),
        ("deepseek/plugin", "evotrias/plugin", InstallMode.RENDER_JINJA),
        ("deepseek/plugin", _BUNDLE_NODE_MODULES, InstallMode.RENDER_JINJA),
        ("deepseek/package.json", "profiles/desktop/package.json", InstallMode.MERGE_JSON),
    ]

    def mcp(self, tool: str) -> str:
        return f"mcp__{MCP_SERVER_NAME}__{tool}"

    def agent_frontmatter_fields(self, **fields: str) -> dict[str, str]:
        return {
            "name": fields["name"],
            "description": fields["description"],
        }

    def template_context(self) -> dict[str, object]:
        # Bind MCP and hook processes to the interpreter that ran setup (without resolving symlinks,
        # which would escape venvs), because Desktop's login-shell probe overwrites activated PATHs.
        return {
            **super().template_context(),
            "python_executable": json.dumps(sys.executable),
        }

    def detect(self) -> str | None:
        """Detect a runnable ``dsh`` installation with an initialized Desktop profile."""
        if not _profile_is_initialized(self.workspace):
            return None
        for path in _candidate_executables():
            try:
                done = subprocess.run(
                    [path, "--version"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=_DETECT_TIMEOUT_S,
                )
            except (OSError, subprocess.TimeoutExpired):
                continue
            if done.returncode != 0:
                continue
            version_line = next((line.strip() for line in done.stdout.splitlines() if line.strip()), None)
            if version_line:
                return version_line
        return None
