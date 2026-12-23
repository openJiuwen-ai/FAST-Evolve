# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Contract tests for workspace, run lifecycle, barrier, attempts, and get_best."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from evotrias.sdk import (
    EvalResult,
    EvolutionController,
    InspirationConfig,
    ParentSelectionConfig,
    RunConfig,
)


def test_workspace_validation_and_lazy_creation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        EvolutionController(missing)
    assert not missing.exists()

    regular_file = tmp_path / "file.txt"
    regular_file.write_text("hi", encoding="utf-8")
    with pytest.raises(NotADirectoryError):
        EvolutionController(regular_file)

    with pytest.raises(TypeError):
        EvolutionController(123)  # type: ignore[arg-type]

    # Construction must not create any files under workspace.
    ws = tmp_path / "ws"
    ws.mkdir()
    ctrl = EvolutionController(ws)
    assert list(ws.iterdir()) == []

    # Switching cwd must not affect bound controller or runs.
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)

    cfg = RunConfig(max_total_tasks=2, lineage_root_number=1)
    run = ctrl.create_run("exp_1", cfg)
    assert (ws / ".evotrias" / "db" / "runs" / "exp_1").is_dir()
    assert not (other / ".evotrias").exists()

    run.select_context(1)
    assert ctrl.open_run("exp_1").select_context(1).phase == "root"


def test_dot_evotrias_regular_file_fails_without_overwrite(tmp_path: Path):
    blocker = tmp_path / ".evotrias"
    blocker.write_text("keep-me", encoding="utf-8")
    ctrl = EvolutionController(tmp_path)
    with pytest.raises(OSError):
        ctrl.create_run("r1", RunConfig(max_total_tasks=2, lineage_root_number=1))
    assert blocker.read_text(encoding="utf-8") == "keep-me"


@pytest.mark.parametrize("valid_id", ["experiment_001", "trial-2.v1", "_run", "7"])
def test_valid_run_ids_create_and_open(tmp_path: Path, valid_id: str):
    ctrl = EvolutionController(tmp_path)
    cfg = RunConfig(max_total_tasks=2, lineage_root_number=1)
    ctrl.create_run(valid_id, cfg)
    reopened = ctrl.open_run(valid_id)
    assert reopened.get_best() is None


@pytest.mark.parametrize("bad_id", ["", ".", "..", ".hidden", "运行1", " run", "run ", "a/b", "a b"])
def test_invalid_run_ids_rejected(tmp_path: Path, bad_id: str):
    ctrl = EvolutionController(tmp_path)
    cfg = RunConfig(max_total_tasks=2, lineage_root_number=1)
    with pytest.raises(ValueError):
        ctrl.create_run(bad_id, cfg)
    with pytest.raises(ValueError):
        ctrl.open_run(bad_id)


def test_run_id_type_errors_and_create_open_semantics(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    cfg1 = RunConfig(max_total_tasks=3, lineage_root_number=1)
    cfg2 = RunConfig(max_total_tasks=5, lineage_root_number=2)

    for non_str in (None, 123):
        with pytest.raises(TypeError):
            ctrl.create_run(non_str, cfg1)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            ctrl.open_run(non_str)  # type: ignore[arg-type]

    # open_run does not create .evotrias when run does not exist.
    with pytest.raises(FileNotFoundError):
        ctrl.open_run("missing")
    assert not (tmp_path / ".evotrias").exists()

    # Positional and keyword config both work; duplicate create raises FileExistsError.
    ctrl.create_run("r_pos", cfg1)
    ctrl.create_run("r_kw", config=cfg2)
    with pytest.raises(FileExistsError):
        ctrl.create_run("r_pos", cfg1)
    with pytest.raises(FileExistsError):
        ctrl.create_run("r_pos", cfg2)

    # Non-RunConfig rejected.
    with pytest.raises(TypeError):
        ctrl.create_run("r_bad", None)  # type: ignore[arg-type]


def test_full_evolution_loop_and_root_barrier(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    cfg = RunConfig(max_total_tasks=4, lineage_root_number=2)
    run = ctrl.create_run("demo", cfg)

    ctx1 = run.select_context(1)
    ctx2 = run.select_context(2)
    assert ctx1.phase == "root" and ctx1.parent is None and ctx1.inspirations == ()
    assert ctx2.phase == "root" and ctx2.parent is None and ctx2.inspirations == ()

    # Task 1 fails first, then succeeds; task 2 times out without attempts.
    assert run.record_attempt(1, 1, EvalResult.fail("invalid"), artifact_ref="failed_ref") is None
    assert run.get_best() is None
    assert run.record_attempt(1, 2, EvalResult.ok(10), artifact_ref="art:1") is None

    # Task 1 succeeded, so new attempts are rejected even before finish_task.
    with pytest.raises(RuntimeError, match="already succeeded"):
        run.record_attempt(1, 3, EvalResult.ok(99), artifact_ref="art:1b")

    # Per RFC, get_best only considers finished tasks.
    assert run.get_best() is None

    # Evolution task blocked while root tasks 1 and 2 are unfinished.
    with pytest.raises(RuntimeError, match=r"unfinished root_ids=\[1, 2\]"):
        run.select_context(3)

    assert run.finish_task(1) is None
    best = run.get_best()
    assert best is not None and best.task_id == 1 and best.fitness == 10.0 and best.artifact_ref == "art:1"

    # Root 2 still blocks task 3.
    with pytest.raises(RuntimeError, match=r"unfinished root_ids=\[2\]"):
        run.select_context(3)

    # Finishing root 2 unlocks evolution phase; repeated finish_task is idempotent.
    assert run.finish_task(2) is None
    assert run.finish_task(2) is None

    ctx3 = run.select_context(3)
    assert ctx3.phase == "evolution"
    assert ctx3.parent is not None and ctx3.parent.task_id == 1 and ctx3.parent.artifact_ref == "art:1"
    assert ctx3.inspirations == ()
    # Repeated select_context returns cached context.
    assert run.select_context(3) == ctx3

    run.record_attempt(3, 1, EvalResult.ok(12), artifact_ref={"id": 3})
    # Task 3 not finished yet -> get_best still returns task 1.
    assert run.get_best().task_id == 1  # type: ignore[union-attr]
    run.finish_task(3)

    best_reopened = ctrl.open_run("demo").get_best()
    assert best_reopened is not None
    assert best_reopened.task_id == 3
    assert best_reopened.fitness == 12.0
    assert best_reopened.artifact_ref == {"id": 3}

    # Task 4 sees both task 1 and task 3 in the pool.
    ctx4 = run.select_context(4)
    assert ctx4.phase == "evolution"
    assert ctx4.parent is not None and ctx4.parent.task_id in (1, 3)
    assert all(i.task_id != ctx4.parent.task_id for i in ctx4.inspirations)


def test_all_roots_empty_allows_evolution_from_scratch(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("empty_roots", RunConfig(max_total_tasks=4, lineage_root_number=2))

    # Finish roots directly without registering or recording attempts.
    run.finish_task(1)
    run.finish_task(2)

    # Finished without context -> select_context raises RuntimeError.
    with pytest.raises(RuntimeError, match="already finished"):
        run.select_context(1)

    ctx3 = run.select_context(3)
    assert ctx3.phase == "evolution"
    assert ctx3.parent is None
    assert ctx3.inspirations == ()

    # Task 4 also selects while pool is empty -> keeps empty cached context even after task 3 succeeds.
    ctx4 = run.select_context(4)
    assert ctx4.parent is None

    run.record_attempt(3, 1, EvalResult.ok(5.0), artifact_ref="r3")
    run.finish_task(3)
    assert run.select_context(4) == ctx4
    assert run.get_best().task_id == 3  # type: ignore[union-attr]


def test_record_attempt_duplicate_and_call_order(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("attempts", RunConfig(max_total_tasks=3, lineage_root_number=2))

    # Non-EvalResult rejected.
    with pytest.raises(TypeError):
        run.record_attempt(1, 1, {"status": "failure"})  # type: ignore[arg-type]

    # Invalid task_id / attempt_id.
    with pytest.raises(TypeError):
        run.record_attempt(True, 1, EvalResult.fail("invalid"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run.record_attempt(4, 1, EvalResult.fail("invalid"))
    with pytest.raises(TypeError):
        run.record_attempt(1, True, EvalResult.fail("invalid"))  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        run.record_attempt(1, 0, EvalResult.fail("invalid"))

    # Recording before select_context raises RuntimeError.
    with pytest.raises(RuntimeError, match="select_context"):
        run.record_attempt(1, 1, EvalResult.fail("invalid"))

    run.select_context(1)
    fail_res = EvalResult.fail("invalid", metrics={"step": 1})
    ok_res = EvalResult.ok(80, metrics={"acc": 0.8})

    run.record_attempt(1, 1, fail_res, artifact_ref={"log": "l1"})
    # Duplicate (task_id, attempt_id) always raises RuntimeError per RFC.
    with pytest.raises(RuntimeError, match="already recorded"):
        run.record_attempt(1, 1, fail_res, artifact_ref={"log": "l1"})
    with pytest.raises(RuntimeError, match="already recorded"):
        run.record_attempt(1, 1, EvalResult.fail("invalid"), artifact_ref={"log": "l2"})

    run.record_attempt(1, 2, ok_res, artifact_ref="v2")
    run.finish_task(1)

    # Duplicate attempt or new attempt after finish raises RuntimeError.
    with pytest.raises(RuntimeError, match="already recorded"):
        run.record_attempt(1, 2, ok_res, artifact_ref="v2")
    with pytest.raises(RuntimeError, match="already finished"):
        run.record_attempt(1, 3, EvalResult.fail("invalid"))


@pytest.mark.parametrize(
    ("result", "error"),
    [
        (EvalResult("unknown"), ValueError),
        (EvalResult("success"), ValueError),
        (EvalResult("success", True), TypeError),
        (EvalResult("success", float("nan")), ValueError),
        (EvalResult("success", float("inf")), ValueError),
        (EvalResult("failure", 0.0), ValueError),
        (EvalResult.ok(1, misc={"summary": 123}), TypeError),
    ],
)
def test_invalid_result_does_not_consume_attempt(tmp_path: Path, result: EvalResult, error: type[Exception]):
    run = EvolutionController(tmp_path).create_run("invalid", RunConfig(1, 1))
    run.select_context(1)
    with pytest.raises(error):
        run.record_attempt(1, 1, result)
    run.record_attempt(1, 1, EvalResult.ok(0))
    run.finish_task(1)
    best = run.get_best()
    assert best is not None and best.fitness == 0 and best.artifact_ref is None


@pytest.mark.parametrize("field", ["metrics", "misc", "profile"])
def test_record_attempt_revalidates_mutated_result(tmp_path: Path, field: str):
    run = EvolutionController(tmp_path).create_run("mutated", RunConfig(1, 1))
    run.select_context(1)
    result = EvalResult.ok(1)
    for invalid in ([], {1: "bad"}):
        setattr(result, field, invalid)
        with pytest.raises(TypeError, match=field):
            run.record_attempt(1, 1, result)


def test_record_attempt_preserves_evaluator_fields(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("results", RunConfig(1, 1))
    run.select_context(1)
    run.record_attempt(1, 1, EvalResult.fail("timeout", traceback_text="trace"))
    ref = {"key": "solution"}
    result = EvalResult.ok(-3, metrics={"steps": [1]}, misc={"summary": "done", "cost": 2}, profile={"size": 7})
    run.record_attempt(1, 2, result, artifact_ref=ref)
    result.metrics["steps"].append(2)
    ref["key"] = "changed"
    run.finish_task(1)

    log = tmp_path / ".evotrias" / "db" / "runs" / "results" / "attempts.jsonl"
    failure, success = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    failed = failure["verification_result"]
    assert failed["fitness"] is None and failed["misc"] == {"error": "timeout", "traceback": "trace"}
    assert "profile" not in failed
    saved = success["verification_result"]
    assert saved["misc"] == {"summary": "done", "cost": 2}
    assert saved["summary"] == success["sketch"] == "done"
    assert saved["profile"] == {"size": 7}
    best = ctrl.open_run("results").get_best()
    assert best is not None and best.fitness == -3 and best.metrics == {"steps": [1]}
    assert best.artifact_ref == {"key": "solution"}


def test_artifact_ref_passthrough_and_non_serializable_error(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("refs", RunConfig(max_total_tasks=4, lineage_root_number=4))

    for tid, ref in (
        (1, "./out/solution.py"),
        (2, {"bucket": "b", "key": "k"}),
        (3, None),
        (4, ""),
    ):
        run.select_context(tid)
        run.record_attempt(tid, 1, EvalResult.ok(float(tid)), artifact_ref=ref)
        run.finish_task(tid)

    reopened = ctrl.open_run("refs")
    best = reopened.get_best()
    assert best is not None and best.task_id == 4 and best.artifact_ref == ""

    # Non-JSON-serializable artifact_ref raises TypeError during persistence without corrupting the log.
    run2 = ctrl.create_run("bad_ref", RunConfig(max_total_tasks=1, lineage_root_number=1))
    run2.select_context(1)
    with pytest.raises(TypeError):
        run2.record_attempt(1, 1, EvalResult.ok(1.0), artifact_ref=object())
    # Subsequent valid attempt still succeeds cleanly.
    run2.record_attempt(1, 1, EvalResult.ok(1.0), artifact_ref="ok")
    run2.finish_task(1)
    assert run2.get_best().artifact_ref == "ok"  # type: ignore[union-attr]


def test_tie_breaking_follows_pool_entry_order_and_mutation_isolation(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("ties", RunConfig(max_total_tasks=2, lineage_root_number=2))

    run.select_context(1)
    run.select_context(2)
    # Task 2 enters pool first; task 1 enters second with same fitness, finishes first.
    run.record_attempt(2, 1, EvalResult.ok(50.0, metrics={"k": [1]}), artifact_ref={"v": 2})
    run.record_attempt(1, 1, EvalResult.ok(50.0, metrics={"k": [2]}), artifact_ref={"v": 1})
    run.finish_task(1)
    assert run.get_best().task_id == 1  # type: ignore[union-attr]

    run.finish_task(2)
    best = run.get_best()
    assert best is not None and best.task_id == 2
    # Mutating returned containers must not affect subsequent reads.
    best.metrics["k"].append(99)
    best.artifact_ref["v"] = 999
    again = run.get_best()
    assert again is not None and again.metrics == {"k": [1]} and again.artifact_ref == {"v": 2}


def test_persisted_state_uses_existing_db_stores_and_isolates_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ws = tmp_path / "ws"
    cwd = tmp_path / "cwd"
    ws.mkdir()
    cwd.mkdir()
    monkeypatch.chdir(cwd)

    ctrl = EvolutionController(ws)
    cfg = RunConfig(
        max_total_tasks=5,
        lineage_root_number=2,
        parent_selection=ParentSelectionConfig(p_exploit=0.25, c_local_start=0.0, c_local_end=0.0),
        inspiration=InspirationConfig(inspiration_sample_num=2, p_migrate=0.0),
    )
    run = ctrl.create_run("custom", cfg)
    for tid in (1, 2):
        run.select_context(tid)
        run.record_attempt(tid, 1, EvalResult.ok(float(tid)), artifact_ref=f"r{tid}")
        run.finish_task(tid)
    ctx3 = run.select_context(3)
    assert ctx3.phase == "evolution"
    assert ctx3.parent is not None

    # Config snapshot is persisted in the standard evotrias config.json and restored on open_run.
    run_dir = ws / ".evotrias" / "db" / "runs" / "custom"
    raw_cfg = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert raw_cfg["budget"]["max_total_tasks"] == 5
    assert raw_cfg["scheduler"]["lineage_root_number"] == 2
    assert raw_cfg["parent_selection"]["p_exploit"] == 0.25
    assert raw_cfg["inspiration"]["p_migrate"] == 0.0
    assert (run_dir / "task_contexts.json").is_file()
    assert (run_dir / "attempts.jsonl").is_file()

    # Reopening preserves locked budget & algorithm configs and never pollutes host cwd.
    reopened = ctrl.open_run("custom")
    assert reopened.select_context(3) == ctx3
    assert not (cwd / ".evotrias").exists()
