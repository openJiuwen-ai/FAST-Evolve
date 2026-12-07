# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Tests for evotrias.dashboard.dashboard_tui driven headless through Textual's Pilot."""

from __future__ import annotations

import asyncio
import socket
import time
import urllib.request

import pytest
from textual.widgets import RichLog, Static

from evotrias.dashboard import dashboard_tui as tui_module
from evotrias.dashboard.dashboard_tui import LEFT_PANEL_WIDTH, MIN_PANEL_HEIGHT, DashboardApp
from evotrias.dashboard.server import DashboardServer, ExistingDashboard


@pytest.fixture(autouse=True)
def _cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_dashboard_tui_renders_left_panel_and_streams_request_logs():
    port = _free_port()
    server = DashboardServer(host="0.0.0.0", port=port)

    async def scenario():
        app = DashboardApp(server)
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause(0.05)

            left = app.query_one("#left")
            right = app.query_one("#right")
            assert left.outer_size.width == LEFT_PANEL_WIDTH
            assert right.outer_size.width > LEFT_PANEL_WIDTH
            assert left.outer_size.height >= MIN_PANEL_HEIGHT
            assert right.outer_size.height >= MIN_PANEL_HEIGHT

            meta = str(app.query_one("#meta", Static).content)
            assert f"Dashboard -> http://127.0.0.1:{port}" in meta
            assert "Listening on all IPv4 interfaces." in meta

            log_widget = app.query_one("#request-log", RichLog)
            assert log_widget.auto_scroll is True

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=3) as response:
                assert response.status == 200
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/runs", timeout=3) as response:
                assert response.status == 200

            deadline = time.monotonic() + 3.0
            while len(log_widget.lines) < 2 and time.monotonic() < deadline:
                await pilot.pause(0.05)

            rendered_lines = [line.text for line in log_widget.lines]
            assert any("/api/health" in line and "200" in line for line in rendered_lines)
            assert any("/api/runs" in line and "200" in line for line in rendered_lines)

    try:
        asyncio.run(scenario())
    finally:
        if server.is_alive:
            server.stop()


def test_dashboard_tui_switches_to_compact_mode_on_short_terminal():
    port = _free_port()
    server = DashboardServer(host="0.0.0.0", port=port)

    async def scenario():
        app = DashboardApp(server)
        async with app.run_test(size=(120, 8)) as pilot:
            await pilot.pause(0.05)

            root = app.query_one("#root")
            assert root.has_class("compact")
            assert app.query_one("#dino").display is False
            assert app.query_one("#log-title").display is False
            assert app.query_one("#meta").display is True
            assert app.query_one("#request-log").display is True

            await pilot.resize_terminal(120, 32)
            await pilot.pause(0.05)

            assert not root.has_class("compact")
            assert app.query_one("#dino").display is True
            assert app.query_one("#log-title").display is True

    try:
        asyncio.run(scenario())
    finally:
        if server.is_alive:
            server.stop()


def test_dashboard_tui_falls_back_to_plain_mode_when_not_tty(monkeypatch):
    calls = []
    monkeypatch.setattr(tui_module.sys.stdout, "isatty", lambda: False)
    monkeypatch.setattr(tui_module, "serve_dashboard", lambda *, host, port: calls.append((host, port)) or 0)

    assert tui_module.dashboard_tui(host="127.0.0.1", port=4020) == 0
    assert calls == [("127.0.0.1", 4020)]


def test_dashboard_tui_reports_existing_instance_without_launching_app(monkeypatch, capsys):
    monkeypatch.setattr(tui_module.sys.stdout, "isatty", lambda: True)
    existing = ExistingDashboard(host="127.0.0.1", public_host="127.0.0.1", port=4000, url="http://127.0.0.1:4000")
    monkeypatch.setattr(tui_module, "prepare_dashboard", lambda *, host, port: (None, existing))

    assert tui_module.dashboard_tui() == 0
    assert "http://127.0.0.1:4000" in capsys.readouterr().out
