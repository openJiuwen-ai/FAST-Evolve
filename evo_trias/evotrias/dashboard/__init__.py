# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Read-only workspace dashboard: a small HTTP server plus the static UI in ``static/``.

It only reads run state under ``.evotrias/db`` and never writes anything;
dependency direction is ``dashboard -> db``.  It can be launched standalone via
``evotrias dashboard`` or reused/started by MCP ``configure_run``; observability
is never run-critical.
"""
