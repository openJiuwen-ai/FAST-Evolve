# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
from __future__ import annotations

import os
import shutil
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from evotrias.enums_and_consts import MCP_SERVER_NAME, InstallMode
from evotrias.setup.harness.base import Harness

# jiuwenswarm installs from the PyPI distribution "workswarm"
_DIST_NAME = "workswarm"


class JiuwenswarmHarness(Harness):
    name = "jiuwenswarm"
    tool_names = {
        "skill": "skill_tool",
        "read": "read_file",
        "write": "write_file",
        "edit": "edit_file",
        "glob": "glob",
        "grep": "grep",
        "bash": "bash",
        "webfetch": "web_fetch",
    }
    background_arg = "background"
    setup_notes = (
        "In the Web UI, start a new work mode session and pick its project directory. Enable evotrias under Extensions > Connectors "
        "(once per session), then ask for the evolve skill.",
    )
    # the host's own launcher, looked up only to detect the host: the user starts jiuwenswarm
    # on its own (fixed workspace), never through the evotrias launcher, so the timeouts go
    # into the host's own .env (templates/jiuwenswarm/env) rather than a launch env
    executable = "jiuwenswarm-start"

    @staticmethod
    def _data_root() -> Path:
        """The host instance's data root.

        Mirrors jiuwenswarm's own resolution order (``common.utils``):
        ``JIUWENSWARM_DATA_DIR``, else ``JIUWENSWARM_HOME/.jiuwenswarm``, else
        ``~/.jiuwenswarm``.  Reading the environment on every access rather than
        once at construction matters because the registry instantiates every
        harness at import time, long before a caller could point us at the
        instance it actually means to set up.
        """
        data_dir = os.getenv("JIUWENSWARM_DATA_DIR")
        if data_dir:
            return Path(data_dir)
        return Path(os.getenv("JIUWENSWARM_HOME") or Path.home()) / ".jiuwenswarm"

    @property
    def workspace(self) -> Path:
        """The whole host instance is the unit of installation, not a project.

        Its config, hooks and skill library are instance-wide, so setup writes into
        the data root wherever it is run, and evotrias' own state lives there too;
        each run's outputs go to the project the run was started from instead.
        """
        return self._data_root()

    # under the data root; the host reads skills, agent definitions, extensions and
    # connector records from its agent workspace, ``agent/workspace``
    skills_dir = "agent/workspace/skills"
    install_entries = [
        ("agents", "agent/workspace/.jiuwenswarm/agents", InstallMode.RENDER_JINJA),
        ("skills", skills_dir, InstallMode.RENDER_JINJA),
        ("jiuwenswarm/config.yaml", "config/config.yaml", InstallMode.MERGE_YAML),
        ("jiuwenswarm/env", "config/.env", InstallMode.MERGE_DOTENV),
        (
            "jiuwenswarm/extensions/evotrias_subagent_config/rail.py",
            "agent/workspace/extensions/evotrias_subagent_config/rail.py",
            InstallMode.OVERWRITE,
        ),
        (
            "jiuwenswarm/extensions/evotrias_background_dispatch/rail.py",
            "agent/workspace/extensions/evotrias_background_dispatch/rail.py",
            InstallMode.OVERWRITE,
        ),
        (
            "jiuwenswarm/extensions_config.json",
            "agent/workspace/extensions/extensions_config.json",
            InstallMode.MERGE_JSON,
        ),
        ("jiuwenswarm/mcp_state.json", "agent/workspace/mcp/state.json", InstallMode.MERGE_JSON),
    ]

    def mcp(self, tool: str) -> str:
        return f"mcp_{MCP_SERVER_NAME}_{tool}"

    def agent_frontmatter_fields(self, **fields: str) -> dict[str, str]:
        return {
            "name": fields["name"],
            "description": fields["description"],
            # tells the model when to delegate to this agent; reuse the description
            "when_to_use": fields["description"],
        }

    def detect(self) -> str | None:
        """The jiuwenswarm CLI has no ``--version``; detect the executable on PATH and
        read the version from this environment's installed distribution instead."""
        if shutil.which(self.executable) is None:
            return None
        try:
            return f"{_DIST_NAME} {version(_DIST_NAME)}"
        except PackageNotFoundError:
            # executable found but metadata missing (foreign environment); still usable
            return self.executable
