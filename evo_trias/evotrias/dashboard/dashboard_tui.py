# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Interactive TUI for ``evotrias dashboard``: left dino/status column, right live request log."""

from __future__ import annotations

import sys

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Resize
from textual.message import Message
from textual.widgets import RichLog, Static

from evotrias.dashboard.server import DashboardServer, RequestLogEntry, prepare_dashboard, serve_dashboard
from evotrias.tui_art import (
    AMBER,
    BG,
    CLAY,
    CYAN,
    DIM,
    FAINT,
    INK,
    LEFT_HEIGHT,
    LINE,
    PANEL,
    TEAL,
    render_dino,
)

LEFT_PANEL_WIDTH = 40
MIN_PANEL_HEIGHT = LEFT_HEIGHT + 6
COMPACT_HEIGHT_THRESHOLD = MIN_PANEL_HEIGHT + 2


def _status_style(status: int) -> str:
    if status >= 500:
        return f"bold {CLAY}"
    if status >= 400:
        return f"bold {AMBER}"
    if status >= 300:
        return CYAN
    if status >= 200:
        return TEAL
    return DIM


def format_request_log(entry: RequestLogEntry) -> Text:
    """Format one HTTP request entry for the right-hand log pane."""
    line = Text()
    line.append(f"{entry.timestamp} ", style=DIM)
    line.append(f"{entry.status} ", style=_status_style(entry.status))
    line.append(f"{entry.client} ", style=DIM)
    line.append(entry.request, style=INK)
    return line


def format_left_info(url: str, *, listening_all_ipv4: bool = False) -> Text:
    """Build the bottom-left status lines under the dino and banner."""
    info = Text()
    info.append("Dashboard -> ", style=f"bold {CYAN}")
    info.append(url, style=f"bold {INK}")
    if listening_all_ipv4:
        info.append("\nListening on all IPv4 interfaces.", style=AMBER)
    info.append("\nPress Ctrl+C to stop.", style=DIM)
    return info


class _RequestLogged(Message):
    """Non-blocking message carrying one HTTP request log entry into the TUI."""

    def __init__(self, entry: RequestLogEntry) -> None:
        super().__init__()
        self.entry = entry


class DashboardApp(App[int]):
    """Split-pane TUI hosting a live EvoTrias dashboard server."""

    TITLE = "evotrias dashboard"
    CSS = f"""
    Screen {{ background: {BG}; color: {INK}; }}
    #root {{ height: 100%; min-height: {MIN_PANEL_HEIGHT}; padding: 1 3; }}
    #left {{
        width: {LEFT_PANEL_WIDTH};
        height: 100%;
        min-height: {MIN_PANEL_HEIGHT};
        align: center middle;
        padding: 1 1;
        margin-right: 2;
    }}
    #dino {{ width: auto; height: {LEFT_HEIGHT}; padding-left: 3; }}
    #meta {{ width: 100%; height: auto; margin-top: 1; text-align: center; }}
    #right {{
        width: 1fr;
        height: 100%;
        min-height: {MIN_PANEL_HEIGHT};
        border: round {LINE};
        background: {PANEL};
        padding: 0 2;
    }}
    #log-title {{ color: {CYAN}; text-style: bold; margin-bottom: 0; }}
    #request-log {{
        width: 1fr;
        height: 1fr;
        background: {PANEL};
        scrollbar-size: 1 1;
        scrollbar-background: {PANEL};
        scrollbar-background-hover: {PANEL};
        scrollbar-background-active: {PANEL};
        scrollbar-color: {FAINT};
        scrollbar-color-hover: {CYAN};
        scrollbar-color-active: {CYAN};
    }}
    #root.compact {{ min-height: 0; padding: 0 2; }}
    #root.compact #left {{ min-height: 0; padding: 0 1; }}
    #root.compact #dino {{ display: none; }}
    #root.compact #meta {{ margin-top: 0; }}
    #root.compact #right {{ min-height: 0; padding: 0 1; }}
    #root.compact #log-title {{ display: none; }}
    """
    BINDINGS = [
        Binding("ctrl+c", "quit", "Quit", priority=True),
        Binding("escape", "quit", "Quit"),
    ]

    def __init__(self, server: DashboardServer) -> None:
        super().__init__()
        self.server = server

    def compose(self) -> ComposeResult:
        with Horizontal(id="root"):
            with Vertical(id="left"):
                yield Static(render_dino("happy"), id="dino")
                yield Static(
                    format_left_info(self.server.url, listening_all_ipv4=self.server.listening_all_ipv4),
                    id="meta",
                )
            with Vertical(id="right"):
                yield Static("Request Log", id="log-title")
                yield RichLog(id="request-log", auto_scroll=True, wrap=True, highlight=False, markup=False)

    def on_mount(self) -> None:
        self._apply_layout(self.size.height)
        self.server.set_request_listener(self._handle_request)
        if not self.server.is_alive:
            self.server.start()

    def on_resize(self, event: Resize) -> None:
        self._apply_layout(event.size.height)

    def _apply_layout(self, height: int) -> None:
        self.query_one("#root").set_class(height < COMPACT_HEIGHT_THRESHOLD, "compact")

    def on_unmount(self) -> None:
        self.server.set_request_listener(None)
        if self.server.is_alive:
            self.server.stop()

    def _handle_request(self, entry: RequestLogEntry) -> None:
        try:
            self.post_message(_RequestLogged(entry))
        except RuntimeError:
            pass

    def on__request_logged(self, event: _RequestLogged) -> None:
        if not self.is_mounted:
            return
        self.query_one("#request-log", RichLog).write(format_request_log(event.entry))


def dashboard_tui(*, host: str | None = None, port: int | None = None) -> int:
    """Launch the standalone dashboard TUI, falling back to plain mode when stdout is not a TTY."""
    if not sys.stdout.isatty():
        return serve_dashboard(host=host, port=port)
    try:
        server, existing = prepare_dashboard(host=host, port=port)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if existing is not None:
        print(f"EvoTrias Dashboard is already running for this workspace: {existing.url}", flush=True)
        return 0
    assert server is not None
    try:
        DashboardApp(server).run()
    finally:
        server.set_request_listener(None)
        if server.is_alive:
            server.stop()
        else:
            server._httpd.server_close()
    return 0
