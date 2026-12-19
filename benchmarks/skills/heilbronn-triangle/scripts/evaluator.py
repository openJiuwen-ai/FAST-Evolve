#!/usr/bin/env python
"""Heilbronn Triangle Evaluator (11 points) - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

if TYPE_CHECKING:
    import numpy as np

BENCHMARK = 0.036529889880030156
NUM_POINTS = 11
TOL = 1e-6
EVAL_TIMEOUT_SECONDS = 600


def validate_heilbronn(points: np.ndarray) -> bool:
    import numpy as np

    if not np.isfinite(points).all():
        return False
    if points.shape != (NUM_POINTS, 2):
        return False
    sqrt3 = np.sqrt(3)
    for x, y in points:
        cond1 = y >= -TOL
        cond2 = sqrt3 * x <= sqrt3 - y + TOL
        cond3 = y <= sqrt3 * x + TOL
        if not (cond1 and cond2 and cond3):
            return False
    return True


def triangle_area(a: np.ndarray, b: np.ndarray, c: np.ndarray) -> float:
    return float(abs(a[0] * (b[1] - c[1]) + b[0] * (c[1] - a[1]) + c[0] * (a[1] - b[1])) / 2)


class HeilbronnTriangleEvaluator(BaseEvaluator):
    description = "Heilbronn Triangle Evaluator (11 points)"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        points_raw = run_python_candidate(
            artifact_ref,
            entrypoint="heilbronn_triangle11",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        points = np.asarray(points_raw, dtype=float)
        if not validate_heilbronn(points):
            return EvalResult.fail(
                f"Validity check failed: expected ({NUM_POINTS}, 2) finite points inside the unit equilateral triangle",
                metrics={"min_area_normalized": 0.0, "target_ratio": 0.0},
            )

        a, b, c = np.array([0.0, 0.0]), np.array([1.0, 0.0]), np.array([0.5, np.sqrt(3) / 2])
        min_triangle_area = min(triangle_area(p1, p2, p3) for p1, p2, p3 in itertools.combinations(points, 3))
        min_area_normalized = float(min_triangle_area / triangle_area(a, b, c))
        target_ratio = float(min_area_normalized / BENCHMARK)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "min_area_normalized": min_area_normalized,
                "target_ratio": target_ratio,
            },
        )


if __name__ == "__main__":
    HeilbronnTriangleEvaluator().run()
