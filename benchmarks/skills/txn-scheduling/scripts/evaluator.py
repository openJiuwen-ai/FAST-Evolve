#!/usr/bin/env python
"""Transaction Scheduling Benchmark Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import sys
import time
from pathlib import Path

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

ASSETS_DIR = Path(__file__).resolve().parents[1] / "assets"
EVAL_TIMEOUT_SECONDS = 600.0
DEADLINE_SAFETY_MARGIN_SECONDS = 15.0


def _load_workloads():
    assets_str = str(ASSETS_DIR)
    if assets_str not in sys.path:
        sys.path.insert(0, assets_str)
    from txn_simulator import Workload
    from workloads import WORKLOAD_1, WORKLOAD_2, WORKLOAD_3

    return Workload, (WORKLOAD_1, WORKLOAD_2, WORKLOAD_3)


def validate_schedule(txn_seq) -> bool:
    return set(txn_seq) == set(range(len(txn_seq)))


def _workload_makespans(schedule) -> list[float]:
    Workload, workloads = _load_workloads()
    if len(schedule) != len(workloads):
        raise ValueError(f"Expected {len(workloads)} schedules, received {len(schedule)}")
    return [float(Workload(workload_data).get_opt_seq_cost(txn_seq)) for workload_data, txn_seq in zip(workloads, schedule)]


class TxnSchedulingEvaluator(BaseEvaluator):
    description = "Transaction Scheduling Benchmark Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        safe_margin = min(DEADLINE_SAFETY_MARGIN_SECONDS, max(0.0, EVAL_TIMEOUT_SECONDS * 0.05))
        legacy_deadline = str(time.time() + max(0.0, EVAL_TIMEOUT_SECONDS - safe_margin))
        try:
            _reported_makespan, schedule = run_python_candidate(
                artifact_ref,
                entrypoint="get_random_costs",
                timeout=EVAL_TIMEOUT_SECONDS,
                extra_sys_paths=[ASSETS_DIR],
                env={"TXN_EVAL_DEADLINE_EPOCH": legacy_deadline},
                deadline_margin=safe_margin,
            )
        except TimeoutError as exc:
            return EvalResult.fail(
                str(exc),
                metrics={"makespan": 0.0, "schedule": 0.0},
                misc={"timeout": True},
            )

        if not isinstance(schedule, (list, tuple)) or not all(validate_schedule(s) for s in schedule):
            return EvalResult.fail(
                "Invalid transaction schedule returned by get_random_costs()",
                metrics={"makespan": 0.0, "schedule": 0.0},
            )

        workload_makespans = _workload_makespans(schedule)
        makespan = float(sum(workload_makespans))
        combined_score = float(1000.0 / (1.0 + makespan) * 1000.0)
        return EvalResult.ok(
            fitness=combined_score,
            metrics={
                "makespan": makespan,
                "schedule": float(len(schedule)),
                **{f"workload_{index}_makespan": value for index, value in enumerate(workload_makespans, start=1)},
            },
        )


if __name__ == "__main__":
    TxnSchedulingEvaluator().run()
