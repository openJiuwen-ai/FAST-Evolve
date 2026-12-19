#!/usr/bin/env python
"""Heilbronn Convex 14-Point Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import itertools
from typing import TYPE_CHECKING

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

if TYPE_CHECKING:
    import numpy as np

BENCHMARK = 0.027835571458482138
NUM_POINTS = 14
EVAL_TIMEOUT_SECONDS = 600


def triangle_area(p1: np.ndarray, p2: np.ndarray, p3: np.ndarray) -> float:
    """Calculate the area of a triangle given its vertices p1, p2, and p3."""
    return float(abs(p1[0] * (p2[1] - p3[1]) + p2[0] * (p3[1] - p1[1]) + p3[0] * (p1[1] - p2[1])) / 2)


class HeilbronnConvex14Evaluator(BaseEvaluator):
    description = "Heilbronn Convex 14-Point Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np
        from scipy.spatial import ConvexHull

        points_raw = run_python_candidate(
            artifact_ref,
            entrypoint="heilbronn_convex14",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        points = np.asarray(points_raw, dtype=float)
        if points.shape != (NUM_POINTS, 2):
            return EvalResult.fail(f"Invalid shapes: points = {points.shape}, expected {(NUM_POINTS, 2)}")
        if not np.isfinite(points).all():
            return EvalResult.fail("Points contain NaN or Inf values")

        min_triangle_area = min(triangle_area(p1, p2, p3) for p1, p2, p3 in itertools.combinations(points, 3))
        convex_hull_area = float(ConvexHull(points).volume)
        if convex_hull_area <= 0:
            return EvalResult.fail(f"Degenerate convex hull area: {convex_hull_area}")

        min_area_normalized = float(min_triangle_area / convex_hull_area)
        score = float(min_area_normalized / BENCHMARK)
        return EvalResult.ok(
            fitness=score,
            metrics={"min_area_normalized": min_area_normalized},
        )


if __name__ == "__main__":
    HeilbronnConvex14Evaluator().run()
