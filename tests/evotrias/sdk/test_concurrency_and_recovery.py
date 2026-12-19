# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Multiprocess/multithread concurrency, crash-recovery, and dependency-boundary tests."""

from __future__ import annotations

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from evotrias.sdk import EvaluationResult, EvolutionController, RunConfig


def _run_workers(scripts: list[str]) -> list[dict]:
    procs = [
        subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for script in scripts
    ]
    results = []
    for proc in procs:
        stdout, stderr = proc.communicate(timeout=30)
        assert proc.returncode == 0, stderr
        results.append(json.loads(stdout.strip()))
    return results


def test_multiprocess_create_run_race(tmp_path: Path):
    scripts = [
        "\n".join(
            [
                "import json",
                "from evotrias.sdk import EvolutionController, RunConfig",
                f"ctrl = EvolutionController({str(tmp_path)!r})",
                "try:",
                f"    ctrl.create_run('race_run', RunConfig(max_total_tasks={3 + i}, lineage_root_number=1))",
                f"    print(json.dumps({{'status': 'ok', 'max_tasks': {3 + i}}}))",
                "except FileExistsError:",
                f"    print(json.dumps({{'status': 'exists', 'max_tasks': {3 + i}}}))",
            ]
        )
        for i in range(4)
    ]
    outcomes = _run_workers(scripts)
    winners = [item for item in outcomes if item["status"] == "ok"]
    losers = [item for item in outcomes if item["status"] == "exists"]
    assert len(winners) == 1
    assert len(losers) == 3

    reopened = EvolutionController(tmp_path).open_run("race_run")
    assert reopened.get_best() is None


def test_multiprocess_competing_success_attempts_single_winner(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("attempt_race", RunConfig(max_total_tasks=2, lineage_root_number=1))
    run.select_context(1)

    scripts = [
        "\n".join(
            [
                "import json",
                "from evotrias.sdk import EvaluationResult, EvolutionController",
                f"run = EvolutionController({str(tmp_path)!r}).open_run('attempt_race')",
                "try:",
                f"    run.record_attempt(1, {i + 1}, EvaluationResult(status='success', fitness={10.0 * (i + 1)}, artifact_ref='a:{i + 1}'))",
                f"    print(json.dumps({{'status': 'ok', 'attempt_id': {i + 1}, 'fitness': {10.0 * (i + 1)}}}))",
                "except RuntimeError:",
                f"    print(json.dumps({{'status': 'rejected', 'attempt_id': {i + 1}, 'fitness': {10.0 * (i + 1)}}}))",
            ]
        )
        for i in range(4)
    ]
    outcomes = _run_workers(scripts)
    winners = [item for item in outcomes if item["status"] == "ok"]
    rejected = [item for item in outcomes if item["status"] == "rejected"]
    assert len(winners) == 1
    assert len(rejected) == 3

    run.finish_task(1)
    best = ctrl.open_run("attempt_race").get_best()
    assert best is not None
    assert best.task_id == 1
    assert best.fitness == winners[0]["fitness"]
    assert best.artifact_ref == f"a:{winners[0]['attempt_id']}"


def test_multiprocess_independent_workers_full_run(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    ctrl.create_run("parallel", RunConfig(max_total_tasks=6, lineage_root_number=3))

    def worker_script(task_id: int) -> str:
        return (
            "import json; from evotrias.sdk import EvaluationResult, EvolutionController; "
            f"run = EvolutionController({str(tmp_path)!r}).open_run('parallel'); "
            f"ctx = run.select_context({task_id}); "
            "base = 0.0 if ctx.parent is None else ctx.parent.fitness; "
            f"fitness = base + {task_id}; "
            f"run.record_attempt({task_id}, 1, EvaluationResult(status='success', fitness=fitness, artifact_ref='task:{task_id}')); "
            f"run.finish_task({task_id}); "
            f"print(json.dumps({{'task_id': {task_id}, 'fitness': fitness}}))"
        )

    root_outcomes = _run_workers([worker_script(tid) for tid in (1, 2, 3)])
    evo_outcomes = _run_workers([worker_script(tid) for tid in (4, 5, 6)])
    expected_max = max(item["fitness"] for item in root_outcomes + evo_outcomes)

    best = ctrl.open_run("parallel").get_best()
    assert best is not None
    assert best.fitness == expected_max


def test_multithread_concurrent_writes(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    ctrl.create_run("threaded", RunConfig(max_total_tasks=8, lineage_root_number=4))

    def run_task(task_id: int) -> float:
        run = ctrl.open_run("threaded")
        ctx = run.select_context(task_id)
        score = (0.0 if ctx.parent is None else ctx.parent.fitness) + task_id
        run.record_attempt(task_id, 1, EvaluationResult(status="success", fitness=score, artifact_ref=f"t:{task_id}"))
        run.finish_task(task_id)
        return score

    with ThreadPoolExecutor(max_workers=4) as pool:
        root_scores = list(pool.map(run_task, (1, 2, 3, 4)))
        evo_scores = list(pool.map(run_task, (5, 6, 7, 8)))

    best = ctrl.open_run("threaded").get_best()
    assert best is not None
    assert best.fitness == max(root_scores + evo_scores)


def test_crash_recovery_sequence(tmp_path: Path):
    ctrl = EvolutionController(tmp_path)
    run = ctrl.create_run("recover", RunConfig(max_total_tasks=5, lineage_root_number=2))

    for tid in (1, 2):
        run.select_context(tid)
        run.record_attempt(tid, 1, EvaluationResult(status="success", fitness=float(tid), artifact_ref=f"r{tid}"))
        run.finish_task(tid)

    # Task 3 selected context, then crashed before recording.
    ctx3_before = run.select_context(3)
    # Task 4 failed once, then crashed before retry.
    run.select_context(4)
    run.record_attempt(4, 1, EvaluationResult(status="failure"))
    # Task 5 succeeded, then crashed before caller observed return / before finish_task.
    run.select_context(5)
    pending_res = EvaluationResult(status="success", fitness=99.0, artifact_ref="r5")
    run.record_attempt(5, 1, pending_res)

    reopened = EvolutionController(tmp_path).open_run("recover")
    assert reopened.select_context(3) == ctx3_before
    reopened.record_attempt(4, 2, EvaluationResult(status="success", fitness=50.0, artifact_ref="r4"))
    reopened.finish_task(4)
    # Task 5 already recorded attempt 1 before crash -> duplicate raises, finish_task completes it idempotently.
    try:
        reopened.record_attempt(5, 1, pending_res)
    except RuntimeError:
        pass
    else:
        raise AssertionError("duplicate attempt should raise RuntimeError")
    reopened.finish_task(5)
    reopened.finish_task(5)

    best = reopened.get_best()
    assert best is not None and best.task_id == 5 and best.fitness == 99.0


def test_sdk_import_has_no_heavy_runtime_dependencies(tmp_path: Path):
    code = (
        "import sys; "
        "from evotrias.sdk import EvolutionController, RunConfig, EvaluationResult; "
        f"c = EvolutionController({str(tmp_path)!r}); "
        "r = c.create_run('dep_check', RunConfig(max_total_tasks=2, lineage_root_number=1)); "
        "r.select_context(1); "
        "r.record_attempt(1, 1, EvaluationResult(status='success', fitness=1.0, artifact_ref='x')); "
        "r.finish_task(1); "
        "assert r.get_best().task_id == 1; "
        "heavy = sorted(m for m in sys.modules if m.split('.')[0] in {'fastmcp', 'textual', 'jinja2', 'ruamel'}); "
        "assert not heavy, heavy"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
