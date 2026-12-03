# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Non-interactive ``evotrias setup <harness>``."""

from __future__ import annotations

import sys
from pathlib import Path

from evotrias.setup.harness.registry import get_harness
from evotrias.setup.install import install
from evotrias.setup.workspace import read_active_harness


def setup_cmd(name: str, workspace: Path) -> int:
    """Install the harness ``name`` into ``workspace`` (or fixed workspace for gateways).

    Returns 0 when the harness is installed, otherwise 1."""
    harness = get_harness(name)
    found = harness.detect()
    if found is None:
        print(
            f'"{harness.executable}" not found or not runnable. '
            f'Install it, then re-run "evotrias setup {harness.name}".',
            file=sys.stderr,
        )
        return 1
    target = harness.workspace or workspace
    where = "this directory" if harness.workspace is None else str(target)
    previous = read_active_harness(target)
    if previous is not None:
        print(
            f"warning: {where} is already set up for {previous}; setting it up for {harness.name}.",
            file=sys.stderr,
        )
    for _step in install(harness, target):
        pass
    print(f"Set up for {harness.name} ({found}).")
    if harness.workspace is not None:
        print(f"Installed into {target}. Restart the {harness.name} gateway if it is already running.")
    for note in harness.setup_notes:
        print(note)
    if harness.workspace is None:
        print('Run "evotrias" to start.')
    return 0
