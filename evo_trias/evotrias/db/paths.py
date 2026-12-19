# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Every on-disk location EvoTrias owns, relative to the working directory.

Three roots::

    runs/<run_id>/          agent workspace; Python only reads here, except the
                            finalize report
    .evotrias/db/           all Python-side state, per run under runs/<run_id>/
    .evotrias/locks/        cross-process locks

Paths are relative on purpose: they resolve against the cwd when a file is
opened, so tests redirect everything with ``monkeypatch.chdir``.  This module
must stay free of ``evotrias`` imports -- ``evotrias.logger`` will read
``LOGS_LOCK`` from here while ``evotrias.db.base`` imports the logger.
"""

from __future__ import annotations

import re
from contextvars import ContextVar
from pathlib import Path

WORKSPACE_ROOT: ContextVar[Path] = ContextVar("evotrias_workspace_root", default=Path("."))

DB_ROOT = Path(".evotrias") / "db"
HOOKS_ROOT = Path(".evotrias") / "hooks"
LOCKS_ROOT = Path(".evotrias") / "locks"
LOGS_ROOT = Path(".evotrias") / "logs"
RUNS_ROOT = Path("runs")

SESSION_MAP = DB_ROOT / "session_map.json"
OPENCODE_REGISTRY = HOOKS_ROOT / "opencode_registry.json"
HOOK_QUEUE_LOCK = LOCKS_ROOT / "hook_queue.lock"
LOGS_LOCK = LOCKS_ROOT / "logs.lock"

# Per-run files: join with run_dir() / public_run_dir().
CONFIG = "config.json"
RUN_STATE = "run_state.json"
TASK_CONTEXTS = "task_contexts.json"
ATTEMPTS = "attempts.jsonl"
NOTES = "notes.jsonl"
NOTE_REQUESTS = "note_requests.jsonl"
NOTES_EVENTS = "notes_events.jsonl"
META_GUIDANCE_STATE = "meta_guidance_state.json"
META_GUIDANCE_EVENTS = "meta_guidance_events.jsonl"
TASK_POOL = "task_pool.json"
AGENT_INDEX = "agent_index.json"
RUN_SUMMARY_MD = "run_summary.md"
RUN_SUMMARY_JSON = "run_summary.json"


def _safe_name(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return safe or "default"


def run_dir(run_id: str) -> Path:
    return WORKSPACE_ROOT.get() / DB_ROOT / "runs" / _safe_name(run_id)


def log_paths() -> tuple[Path, Path, Path]:
    """Return ``(log_dir, latest_log_path, logs_lock_path)`` under the active workspace."""
    root = WORKSPACE_ROOT.get()
    log_dir = root / LOGS_ROOT
    return log_dir, log_dir / "latest.log", root / LOGS_LOCK


def public_run_dir(run_id: str, root: str | Path = "") -> Path:
    """``runs/<run_id>`` under ``root``."""
    return Path(root or ".") / RUNS_ROOT / _safe_name(run_id)
