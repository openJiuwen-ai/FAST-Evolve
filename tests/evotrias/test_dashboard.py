# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
import json
import socket
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import quote

import pytest

import evotrias.dashboard.server as dashboard_module
import evotrias.mcp.public_tools as public_tools_module
from evotrias.dashboard.server import (
    DASHBOARD_SERVICE,
    DashboardServer,
    build_snapshot,
    list_runs,
    workspace_fingerprint,
)
from evotrias.db.attempts import AttemptRecord, Attempts
from evotrias.db.config import Config
from evotrias.db.meta_guidance_state import Assignment, Guidance, MetaGuidanceState
from evotrias.db.notes import Note, Notes
from evotrias.db.run_state import RunState
from evotrias.db.task_contexts import TaskContexts
from evotrias.db.task_pool import TaskAssigned, TaskCompleted, TaskFailed, TaskPool
from evotrias.enums_and_consts import SearchState

RUN_ID = "signal_processing_20260715010101"


@pytest.fixture(autouse=True)
def cwd(monkeypatch, tmp_path):
    # db paths are cwd-relative; every test gets a fresh workspace.
    monkeypatch.chdir(tmp_path)
    yield tmp_path
    with dashboard_module._servers_lock:
        for server in list(dashboard_module._servers.values()):
            server.stop()
        dashboard_module._servers.clear()


def _attempt(
    run_id: str, task_id: str, *, fitness: float, generation: int, parent_id, created_at: str, metrics=None
) -> AttemptRecord:
    return AttemptRecord(
        id="attempt_001",
        run_id=run_id,
        task_id=task_id,
        subagent_id="agent",
        artifact_ref=f"runs/{run_id}/tasks/{task_id}/attempts/attempt_001/solution.py",
        parent_id=parent_id,
        inspiration_ids=[],
        generation=generation,
        verification_result={"status": "success", "fitness": fitness, "metrics": metrics or {}},
        in_success_pool=True,
        created_at=created_at,
    )


def _seed_run():
    """A run mid-flight: two successes, one running task under meta-guidance."""
    with Config(RUN_ID) as config:
        config.budget.max_total_tasks = 50
        config.meta_evolve.enabled = True
        config.notes.enabled = False
    with TaskPool(RUN_ID) as pool:
        pool.running["task_003"] = TaskAssigned(agent_id="agent-live-3", at="2026-07-15T01:02:50+00:00")
    log = Attempts(RUN_ID)
    log.append(
        _attempt(
            RUN_ID,
            "task_001",
            fitness=0.4,
            generation=0,
            parent_id=None,
            created_at="2026-07-15T01:01:00+00:00",
            metrics={"accuracy_score": 0.4, "bad": float("nan")},
        )
    )
    log.append(
        _attempt(
            RUN_ID,
            "task_002",
            fitness=0.7,
            generation=1,
            parent_id="task_001",
            created_at="2026-07-15T01:02:00+00:00",
            metrics={"accuracy_score": 0.7, "bad": float("nan")},
        )
    )
    with RunState(RUN_ID) as state:
        state.created_at = "2026-07-15T01:01:00+00:00"
        state.search_state = SearchState.WATCHING
        state.task_description = "Improve the benchmark candidate."
        state.diagnostics = {"plateau_count": 3, "patience": 4, "current_diversity": 0.82}
    with TaskContexts(RUN_ID) as contexts:
        context = contexts.get("task_003", create=True)
        context.parent_id = "task_002"
        context.inspiration_ids = ["task_001"]
    Notes(RUN_ID).append(
        Note(
            note_id="note_positive_1",
            note_type="positive",
            title="Keep the stable update",
            lesson="It improved fitness.",
            created_at="2026-07-15T01:02:30+00:00",
        )
    )
    with MetaGuidanceState(RUN_ID) as meta:
        meta.active_guidance = [
            Guidance(
                idea="Try a new search family",
                description="Escape the current plateau.",
                novelty_claim="",
                approach_type="",
                guidance_id="mg_0001",
                created_at="2026-07-15T01:02:40+00:00",
                uses=1,
                max_uses=2,
            )
        ]
        meta.task_assignments = {
            "task_003": Assignment(task_id="task_003", guidance_id="mg_0001", anchor_parent_id="task_002")
        }


def _seed_history_run() -> str:
    run_id = "run_20260714010101"
    with TaskPool(run_id):
        pass
    Attempts(run_id).append(
        _attempt(run_id, "task_001", fitness=0.2, generation=0, parent_id=None, created_at="2026-07-14T01:02:00+00:00")
    )
    with RunState(run_id) as state:
        state.created_at = "2026-07-14T01:01:00+00:00"
        state.search_state = SearchState.STOPPED
        state.task_description = "An older persisted run."
    return run_id


def test_build_snapshot_aggregates_live_run_state(tmp_path):
    _seed_run()

    snapshot = build_snapshot(RUN_ID)

    assert snapshot["run"]["completed_tasks"] == 2
    assert snapshot["run"]["max_total_tasks"] == 50
    assert snapshot["best"]["task_id"] == "task_002"
    assert snapshot["best"]["fitness"] == 0.7
    assert snapshot["progress"][0]["is_new_best"] is True
    assert snapshot["progress"][1]["best_so_far"] == 0.7
    assert snapshot["agents"][0]["agent_id"] == "agent-live-3"
    assert snapshot["agents"][0]["activity"] == "Applying meta-guidance"
    assert snapshot["notes"][0]["note_id"] == "note_positive_1"
    assert snapshot["guidance"][0]["guidance_id"] == "mg_0001"
    assert snapshot["features"] == {"meta_guidance": True, "notes": False}
    assert any(item["kind"] == "agent" for item in snapshot["activity"])
    assert [node["id"] for node in snapshot["lineage"]["nodes"]] == [
        "task_001",
        "task_002",
        "task_003",
    ]
    assert snapshot["lineage"]["best_id"] == "task_002"
    assert snapshot["lineage"]["parent_edges"] == [
        {"source": "task_001", "target": "task_002", "kind": "parent"},
        {"source": "task_002", "target": "task_003", "kind": "parent"},
    ]
    assert snapshot["lineage"]["inspiration_edges"] == [
        {"source": "task_001", "target": "task_003", "kind": "inspiration"}
    ]
    assert snapshot["lineage"]["nodes"][-1]["status"] == "running"


def test_infer_activity_recognizes_cpp_candidate(tmp_path):
    task_dir = tmp_path / "task_001"
    attempt_dir = task_dir / "attempts" / "attempt_001"
    attempt_dir.mkdir(parents=True)
    (attempt_dir / "solution.cpp").write_text("int main() { return 0; }\n", encoding="utf-8")

    activity, detail = dashboard_module._infer_activity(task_dir, None, None, None)

    assert activity == "Verifying candidate"
    assert "attempt_001" in detail


def test_recent_activity_links_to_evotrias_state_machine(tmp_path):
    """§5.4: Recent activity shows completed(fitness) / failed(reason) sourced
    from .evotrias/db/runs/<run_id>/task_pool.json, not just the legacy
    success log."""
    _seed_run()

    # Seed the evotrias task pool with a completed task (fitness) and a failed
    # task (reason). The dashboard must surface both in Recent activity.
    with TaskPool(RUN_ID) as pool:
        pool.running.clear()
        pool.completed["task_004"] = TaskCompleted(fitness=0.91)
        pool.failed["task_005"] = TaskFailed(reason="candidate did not compile")

    snapshot = build_snapshot(RUN_ID)
    activity = snapshot["activity"]
    titles = {item["title"] for item in activity}

    assert "task_004 completed" in titles
    completed_row = next(item for item in activity if item["title"] == "task_004 completed")
    assert completed_row["status"] == "success"
    assert "0.91" in completed_row["detail"]

    assert "task_005 failed" in titles
    failed_row = next(item for item in activity if item["title"] == "task_005 failed")
    assert failed_row["status"] == "failed"
    assert "did not compile" in failed_row["detail"]


def test_configure_run_freezes_feature_flags_into_config(tmp_path, monkeypatch):
    run_id = "feature_flags_20260722010101"
    captured = {}

    class FakeDashboardServer:
        url = "http://127.0.0.1:4567"
        port = 4567

    def fake_start_dashboard(*args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        return FakeDashboardServer()

    monkeypatch.setenv("EVOTRIAS_META_EVOLVE_ENABLED", "0")
    monkeypatch.setenv("EVOTRIAS_NOTES_ENABLED", "0")
    monkeypatch.setattr(public_tools_module, "start_dashboard", fake_start_dashboard)

    result = public_tools_module.evolve_configure_run(run_id, max_total_tasks=20)

    assert result["meta_evolve"]["enabled"] is False
    config = Config(run_id)
    assert config.meta_evolve.enabled is False
    assert config.notes.enabled is False
    # The dashboard reads flags from config.json itself; nothing is passed in.
    assert captured == {"args": (run_id,), "kwargs": {}}


def test_list_runs_returns_flat_history_for_named_and_legacy_ids(tmp_path, monkeypatch):
    _seed_run()
    history_run_id = _seed_history_run()
    monkeypatch.setattr(
        dashboard_module,
        "_utc_now",
        lambda: datetime(2026, 7, 15, 1, 4, tzinfo=UTC),
    )

    history = list_runs()

    assert "current" not in history
    assert [item["id"] for item in history["runs"]] == [RUN_ID, history_run_id]
    assert all("is_launch_run" not in item for item in history["runs"])
    assert history["runs"][0]["label"] == "signal_processing"
    assert history["runs"][0]["timestamp"] == "20260715010101"
    assert history["runs"][0]["status"] == "running"
    assert history["runs"][0]["completed_tasks"] == 2
    assert history["runs"][0]["best_fitness"] == 0.7
    assert history["runs"][1]["label"] == "run"
    assert history["runs"][1]["status"] == "stopped"


def test_list_runs_orders_by_started_at_with_updated_at_fallback_and_invalid_last(tmp_path):
    runs_root = tmp_path / ".evotrias" / "db" / "runs"
    fixtures = [
        ("legacy_newest_stopped", {"created_at": "2026-07-20T10:00:00+00:00", "updated_at": "2026-07-20T10:05:00+00:00"}),
        ("missing_started_valid_updated", {"created_at": "", "updated_at": "2026-07-19T12:00:00+00:00"}),
        ("invalid_started_valid_updated", {"created_at": "not-a-timestamp", "updated_at": "2026-07-18T12:00:00+00:00"}),
        ("older_started", {"created_at": "2026-07-17T08:00:00+00:00", "updated_at": "2026-07-25T08:00:00+00:00"}),
        ("both_invalid", {"created_at": "bad-start", "updated_at": "bad-update"}),
        ("both_missing", {"created_at": "", "updated_at": ""}),
    ]
    for run_id, payload in fixtures:
        run_dir = runs_root / run_id
        run_dir.mkdir(parents=True)
        (run_dir / "run_state.json").write_text(json.dumps(payload), encoding="utf-8")

    history = list_runs()
    ordered_ids = [item["id"] for item in history["runs"]]

    assert ordered_ids[:4] == [
        "legacy_newest_stopped",
        "missing_started_valid_updated",
        "invalid_started_valid_updated",
        "older_started",
    ]
    assert set(ordered_ids[4:]) == {"both_invalid", "both_missing"}


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_dashboard_uses_next_port_and_serves_snapshot(tmp_path, monkeypatch):
    _seed_run()
    history_run_id = _seed_history_run()
    # Symlink run directory must be rejected by /api/snapshot.
    symlink_run = tmp_path / ".evotrias" / "db" / "runs" / "symlink_run"
    symlink_run.symlink_to(tmp_path / ".evotrias" / "db" / "runs" / RUN_ID)

    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    base_port = blocker.getsockname()[1]
    if base_port >= 65530:
        blocker.close()
        return

    monkeypatch.setattr(dashboard_module, "DEFAULT_DASHBOARD_PORT", base_port)
    monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT_SEARCH_LIMIT", 5)

    server = DashboardServer().start()
    try:
        assert server.port > base_port
        with urllib.request.urlopen(f"{server.url}/api/health", timeout=3) as response:
            raw_health = response.read().decode("utf-8")
            health = json.loads(raw_health)
        assert health == {
            "status": "ok",
            "service": DASHBOARD_SERVICE,
            "workspace_fingerprint": workspace_fingerprint(tmp_path),
        }
        assert str(tmp_path) not in raw_health

        # Missing, empty, path-traversal, symlink, and unknown run_id all return 404.
        for bad_query in ("", "?run_id=", "?run_id=../escape", "?run_id=symlink_run", "?run_id=missing_run"):
            with pytest.raises(urllib.error.HTTPError) as missing:
                urllib.request.urlopen(f"{server.url}/api/snapshot{bad_query}", timeout=3)
            assert missing.value.code == 404

        with urllib.request.urlopen(f"{server.url}/api/runs", timeout=3) as response:
            history = json.loads(response.read())
        assert "current" not in history
        assert [item["id"] for item in history["runs"]] == [RUN_ID, history_run_id]

        current_url = f"{server.url}/api/snapshot?run_id={quote(RUN_ID)}"
        with urllib.request.urlopen(current_url, timeout=3) as response:
            snapshot = json.loads(response.read())
        assert snapshot["best"]["fitness"] == 0.7
        assert snapshot["best"]["metrics"]["bad"] is None

        history_url = f"{server.url}/api/snapshot?run_id={quote(history_run_id)}"
        with urllib.request.urlopen(history_url, timeout=3) as response:
            historical_snapshot = json.loads(response.read())
        assert historical_snapshot["run"]["id"] == history_run_id
        assert historical_snapshot["best"]["fitness"] == 0.2
    finally:
        server.stop()
        blocker.close()


def test_dashboard_empty_workspace_serves_empty_runs(tmp_path):
    server = DashboardServer(port=0).start()
    try:
        with urllib.request.urlopen(f"{server.url}/api/runs", timeout=3) as response:
            assert json.loads(response.read()) == {"runs": []}
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(f"{server.url}/api/snapshot", timeout=3)
        assert missing.value.code == 404
    finally:
        server.stop()


def test_dashboard_explicit_port_fails_fast_without_probing(tmp_path, monkeypatch, capsys):
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    busy_port = blocker.getsockname()[1]

    probed = []
    monkeypatch.setattr(dashboard_module, "_probe_existing_dashboard", lambda **kw: probed.append(kw))
    try:
        assert dashboard_module.run_dashboard_cli(host="127.0.0.1", port=busy_port) == 1
        assert "Failed to bind dashboard" in capsys.readouterr().err
        assert probed == []
    finally:
        blocker.close()


def test_dashboard_default_scan_reuses_same_workspace_for_cli_and_mcp(tmp_path, monkeypatch, capsys):
    existing = DashboardServer(host="127.0.0.1", port=0).start()
    try:
        monkeypatch.setattr(dashboard_module, "DEFAULT_DASHBOARD_PORT", existing.port)
        monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT_SEARCH_LIMIT", 4)

        # CLI detects the running dashboard for the same workspace, prints its URL, and exits 0.
        assert dashboard_module.run_dashboard_cli() == 0
        output = capsys.readouterr().out
        assert existing.url in output
        assert "already running" in output

        # MCP start_dashboard also reuses it without creating a second server thread.
        handle = dashboard_module.start_dashboard(RUN_ID)
        assert handle.reused is True
        assert handle.port == existing.port
        assert handle.run_url(RUN_ID) == f"{existing.url}/?run={quote(RUN_ID)}"
        assert dashboard_module._servers == {}
    finally:
        existing.stop()


def test_dashboard_default_scan_skips_other_workspace_and_foreign_http(tmp_path, monkeypatch):
    other_workspace = tmp_path / "other_ws"
    other_workspace.mkdir()

    class ForeignHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"not json")

        def log_message(self, format, *args):
            return

    # Find three adjacent free ports for deterministic ordering.
    base = None
    for candidate in range(25000, 26000, 5):
        sockets = []
        try:
            for offset in range(3):
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.bind(("127.0.0.1", candidate + offset))
                sockets.append(s)
            base = candidate
            break
        except OSError:
            pass
        finally:
            for s in sockets:
                s.close()
    assert base is not None

    other_dashboard = DashboardServer(host="127.0.0.1", port=base, workspace=other_workspace).start()
    foreign_httpd = HTTPServer(("127.0.0.1", base + 1), ForeignHandler)
    foreign_thread = threading.Thread(target=foreign_httpd.serve_forever, daemon=True)
    foreign_thread.start()
    try:
        monkeypatch.setattr(dashboard_module, "DEFAULT_DASHBOARD_PORT", base)
        monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT_SEARCH_LIMIT", 5)

        handle = dashboard_module._acquire_dashboard()
        assert isinstance(handle, DashboardServer)
        try:
            assert handle.port == base + 2
        finally:
            handle.close()
    finally:
        other_dashboard.stop()
        foreign_httpd.shutdown()
        foreign_httpd.server_close()


def test_dashboard_probe_bypasses_system_proxy(tmp_path, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    server = DashboardServer(host="127.0.0.1", port=0).start()
    try:
        endpoint = dashboard_module._probe_existing_dashboard(
            bind_host="127.0.0.1",
            port=server.port,
            expected_fingerprint=workspace_fingerprint(tmp_path),
            public_host="127.0.0.1",
        )
        assert endpoint is not None
        assert endpoint.port == server.port
        assert endpoint.reused is True
    finally:
        server.stop()


def test_dashboard_wildcard_bind_uses_loopback_url_and_notes_all_ipv4(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("EVOTRIAS_UI_PUBLIC_HOST", raising=False)
    monkeypatch.setattr(dashboard_module, "DEFAULT_DASHBOARD_PORT", _free_port())
    monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT_SEARCH_LIMIT", 5)

    def stop_immediately(self):
        raise KeyboardInterrupt

    monkeypatch.setattr(DashboardServer, "serve_forever", stop_immediately)

    assert dashboard_module.run_dashboard_cli(host="0.0.0.0") == 0
    output = capsys.readouterr().out
    assert "http://127.0.0.1:" in output
    assert "all IPv4 interfaces" in output


def test_dashboard_uses_remote_bind_and_public_hosts_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("EVOTRIAS_UI_HOST", "0.0.0.0")
    monkeypatch.setenv("EVOTRIAS_UI_PUBLIC_HOST", "gpu.example.test")

    server = dashboard_module.start_dashboard(RUN_ID, port=0)
    try:
        assert server.host == "0.0.0.0"
        assert server.public_host == "gpu.example.test"
        assert server.url == f"http://gpu.example.test:{server.port}"
        assert server.run_url(RUN_ID) == f"http://gpu.example.test:{server.port}/?run={quote(RUN_ID)}"
        with urllib.request.urlopen(f"http://127.0.0.1:{server.port}/api/health", timeout=3) as response:
            assert json.loads(response.read()) == {
                "status": "ok",
                "service": DASHBOARD_SERVICE,
                "workspace_fingerprint": workspace_fingerprint(tmp_path),
            }
    finally:
        server.stop()


def test_dashboard_keeps_loopback_default_when_remote_hosts_are_unset(tmp_path, monkeypatch):
    monkeypatch.delenv("EVOTRIAS_UI_HOST", raising=False)
    monkeypatch.delenv("EVOTRIAS_UI_PUBLIC_HOST", raising=False)

    server = dashboard_module.start_dashboard(RUN_ID, port=0)
    try:
        assert server.host == dashboard_module.DEFAULT_DASHBOARD_HOST
        assert server.public_host == dashboard_module.DEFAULT_DASHBOARD_HOST
        assert server.url == f"http://127.0.0.1:{server.port}"
    finally:
        server.stop()


def test_configure_run_reuses_workspace_dashboard_with_run_query(tmp_path, monkeypatch):
    monkeypatch.setattr(dashboard_module, "DEFAULT_DASHBOARD_PORT", _free_port())
    monkeypatch.setattr(dashboard_module, "DASHBOARD_PORT_SEARCH_LIMIT", 5)
    monkeypatch.setenv("EVOTRIAS_NOTES_ENABLED", "0")

    first = public_tools_module.evolve_configure_run("run_alpha_20260715010101", max_total_tasks=4)
    second = public_tools_module.evolve_configure_run("run_beta_20260715010202", max_total_tasks=4)

    assert first["dashboard"]["started"] is True
    assert second["dashboard"]["started"] is True
    assert first["dashboard"]["port"] == second["dashboard"]["port"]
    assert first["dashboard"]["url"].endswith("/?run=run_alpha_20260715010101")
    assert second["dashboard"]["url"].endswith("/?run=run_beta_20260715010202")


def test_dashboard_frontend_handles_runs_first_empty_and_not_found():
    static_root = Path(dashboard_module.__file__).with_name("static")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")

    assert "data.current" not in javascript
    assert "function renderEmptyWorkspace" in javascript
    assert "function renderRunNotFound" in javascript
    assert "state.runHistory[0].id" in javascript
    assert "response.status === 404" in javascript


def test_dashboard_includes_robust_chart_scale_controls():
    static_root = Path(dashboard_module.__file__).with_name("static")
    html = (static_root / "index.html").read_text(encoding="utf-8")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")

    assert 'id="chart-scale-focus"' in html
    assert 'id="chart-scale-full"' in html
    assert "function computeChartDomain" in javascript
    assert "1.5 * iqr" in javascript
    assert "rawSpan < focusSpan * 2.4" in javascript
    assert "drawBoundaryMarker" in javascript


def test_dashboard_includes_flat_run_history_selector():
    static_root = Path(dashboard_module.__file__).with_name("static")
    html = (static_root / "index.html").read_text(encoding="utf-8")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")
    stylesheet = (static_root / "styles.css").read_text(encoding="utf-8")

    assert 'id="run-selector-trigger"' in html
    assert 'id="run-history-list"' in html
    assert 'id="run-history-count"' in html
    assert 'fetch("/api/runs"' in javascript
    assert "function switchRun" in javascript
    assert "URLSearchParams(window.location.search)" in javascript
    assert 'data-run-id="${escapeHtml(run.id)}"' in javascript
    assert ".run-menu" in stylesheet
    assert ".run-history-item.current" in stylesheet


def test_dashboard_shows_feature_status_badges():
    static_root = Path(dashboard_module.__file__).with_name("static")
    html = (static_root / "index.html").read_text(encoding="utf-8")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")
    stylesheet = (static_root / "styles.css").read_text(encoding="utf-8")

    assert 'id="guidance-status"' in html
    assert 'id="notes-status"' in html
    assert "function renderFeatureStatus" in javascript
    assert "features.meta_guidance" in javascript
    assert "features.notes" in javascript
    assert ".feature-status.enabled" in stylesheet
    assert ".feature-status.disabled" in stylesheet


def test_dashboard_uses_evotrias_branding():
    static_root = Path(dashboard_module.__file__).with_name("static")
    html = (static_root / "index.html").read_text(encoding="utf-8")
    stylesheet = (static_root / "styles.css").read_text(encoding="utf-8")

    assert "<strong>EvoTrias</strong>" in html
    assert 'src="/assets/evotrias-logo.png"' in html
    assert "Run Observatory" not in html
    assert (static_root / "evotrias-logo.png").is_file()
    assert ".brand-logo" in stylesheet


def test_lineage_tooltip_avoids_native_duplicate_and_wraps_inspirations():
    static_root = Path(dashboard_module.__file__).with_name("static")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")
    stylesheet = (static_root / "styles.css").read_text(encoding="utf-8")

    assert "<title>${escapeHtml(title)}</title>" not in javascript
    assert 'role="img" aria-label="${escapeHtml(title)}"' in javascript
    assert "overflow-wrap: anywhere" in stylesheet
    assert (
        "text-overflow: ellipsis"
        not in stylesheet.split(".lineage-tooltip-grid span:nth-child(even)", 1)[1].split("}", 1)[0]
    )


def test_dashboard_includes_interactive_lineage_controls():
    static_root = Path(dashboard_module.__file__).with_name("static")
    html = (static_root / "index.html").read_text(encoding="utf-8")
    javascript = (static_root / "app.js").read_text(encoding="utf-8")
    stylesheet = (static_root / "styles.css").read_text(encoding="utf-8")

    assert 'id="lineage-viewport"' in html
    assert 'id="lineage-fullscreen"' in html
    assert 'id="lineage-fit"' in html
    assert html.index('class="knowledge-grid"') < html.index('class="lineage-section"')
    assert "function computeLineageLayout" in javascript
    assert "function showLineageHover" in javascript
    assert "requestFullscreen()" in javascript
    assert "data-inspiration-target" in javascript
    assert "lineageSuppressClick" in javascript
    assert 'addEventListener("selectstart"' in javascript
    assert "lineage-best-trophy" in javascript
    assert ".lineage-inspiration-edge.visible" in stylesheet
    assert ".lineage-node.is-best .lineage-node-shell" in stylesheet
    assert "-webkit-user-drag: none" in stylesheet
    assert ".lineage-card:fullscreen" in stylesheet
