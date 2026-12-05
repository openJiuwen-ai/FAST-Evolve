# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""A run's workspace: the directory it was started from (``configure_run(workspace=...)``).

On jiuwenswarm the controller runs in the host's data root while each session works
in its own project, so the controller's cwd (the state root) and the run's outputs
differ.  These tests run the controller from one directory and the run from another.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evotrias.db import paths
from evotrias.db.attempts import Attempts
from evotrias.db.config import Config
from evotrias.evolve_ctrl import controller as ctrl
from evotrias.evolve_ctrl.meta_guidance import _read_artifact_excerpt
from evotrias.mcp import public_tools

RUN_ID = "run_workspace_test"


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    state_root, project = tmp_path / "data_root", tmp_path / "project"
    state_root.mkdir()
    project.mkdir()
    monkeypatch.chdir(state_root)
    monkeypatch.setenv("EVOTRIAS_NOTES_ENABLED", "0")
    monkeypatch.setattr(
        public_tools,
        "start_dashboard",
        lambda run_id=None, **kwargs: type(
            "FakeDashboard",
            (),
            {"url": "http://127.0.0.1:4000", "port": 4000, "run_url": staticmethod(lambda rid=None: f"http://127.0.0.1:4000/?run={rid}" if rid else "http://127.0.0.1:4000")},
        )(),
    )
    return state_root, project


def _configure(workspace: str, run_id: str = RUN_ID) -> dict:
    return public_tools.evolve_configure_run(run_id, max_total_tasks=4, task_description="t", workspace=workspace)


def test_configure_run_records_the_workspace(dirs):
    _state_root, project = dirs

    result = _configure(str(project))

    assert result["configured"] is True
    assert Config(RUN_ID).workspace.root == project.resolve().as_posix()
    assert Config(RUN_ID).workspace_dir() == project.resolve()


def test_without_a_workspace_the_run_keeps_the_controllers_cwd(dirs):
    state_root, _project = dirs

    assert _configure("")["configured"] is True

    assert Config(RUN_ID).workspace.root == ""
    assert Config(RUN_ID).workspace_dir() == state_root
    assert paths.public_run_dir(RUN_ID, Config(RUN_ID).workspace.root) == Path("runs") / RUN_ID


@pytest.mark.parametrize("bad", ["relative/dir", "missing"], ids=["relative", "missing"])
def test_an_unusable_workspace_is_refused_and_nothing_is_written(dirs, bad):
    _state_root, project = dirs
    workspace = bad if bad == "relative/dir" else str(project / "missing")

    result = _configure(workspace)

    assert result["configured"] is False
    assert "workspace" in result["message"]
    assert Config(RUN_ID).created_at == ""


def test_a_run_id_from_another_project_is_refused(dirs, tmp_path):
    _state_root, project = dirs
    other = tmp_path / "other"
    other.mkdir()
    assert _configure(str(project))["configured"] is True

    again = _configure(str(project))
    elsewhere = _configure(str(other))

    assert again["configured"] is False and "locked" in again["message"]
    assert elsewhere["configured"] is False and "new run_id" in elsewhere["message"]
    assert Config(RUN_ID).workspace.root == project.resolve().as_posix()


def test_relative_paths_reported_by_agents_resolve_against_the_workspace(dirs):
    _state_root, project = dirs
    _configure(str(project))
    result = project / "runs" / RUN_ID / "tasks/task_001/attempts/attempt_01/result.json"
    result.parent.mkdir(parents=True)
    result.write_text(json.dumps({"status": "failure", "artifact_ref": "x.py", "fitness": None}), encoding="utf-8")

    ctrl.record_attempt(
        RUN_ID,
        task_id="task_001",
        verification_result_ref=f"runs/{RUN_ID}/tasks/task_001/attempts/attempt_01/result.json",
        attempt_id="attempt_01",
        artifact_ref=None,
        max_attempts=3,
    )

    assert len(Attempts(RUN_ID)) == 1


def test_the_run_summary_is_written_into_the_workspace(dirs):
    state_root, project = dirs
    _configure(str(project))

    refs = ctrl.finalize_run(RUN_ID, "budget")

    assert Path(refs["summary_ref"]) == project.resolve() / "runs" / RUN_ID / paths.RUN_SUMMARY_JSON
    assert Path(refs["summary_ref"]).is_file()
    assert not (state_root / "runs").exists()


def test_the_meta_guidance_worker_reads_candidate_code_from_the_workspace(dirs):
    state_root, project = dirs
    (project / "candidate.py").write_text("print('best')\n", encoding="utf-8")

    assert _read_artifact_excerpt("candidate.py", project) == ("print('best')\n", False)
    assert _read_artifact_excerpt("candidate.py", state_root) == ("", False)


def test_public_run_dir_is_under_the_given_root():
    assert paths.public_run_dir("abc", "/w") == Path("/w") / "runs" / "abc"
    assert paths.public_run_dir("abc") == Path("runs") / "abc"
