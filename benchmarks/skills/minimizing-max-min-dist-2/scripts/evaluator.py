#!/usr/bin/env python
"""Minimizing Max-Min Distance (2D, 16 points) Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

NUM_POINTS = 16
DIMENSION = 2
BENCHMARK = 1 / 12.889266112
EVAL_TIMEOUT_SECONDS = 600


class MinMaxDistDim2Evaluator(BaseEvaluator):
    description = "Minimizing Max-Min Distance (2D, 16 points) Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np
        import scipy.spatial.distance as sp_dist

        points_raw = run_python_candidate(
            artifact_ref,
            entrypoint="min_max_dist_dim2_16",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        points = np.asarray(points_raw, dtype=float)
        if points.shape != (NUM_POINTS, DIMENSION):
            return EvalResult.fail(f"Invalid shapes: points = {points.shape}, expected {(NUM_POINTS, DIMENSION)}")
        if not np.isfinite(points).all():
            return EvalResult.fail("Points contain NaN or Inf values")

        pairwise_distances = sp_dist.pdist(points)
        min_distance = float(np.min(pairwise_distances))
        max_distance = float(np.max(pairwise_distances))
        inv_ratio_squared = (min_distance / max_distance) ** 2 if max_distance > 0 else 0.0
        score = float(inv_ratio_squared / BENCHMARK)
        return EvalResult.ok(
            fitness=score,
            metrics={"min_max_ratio": float(inv_ratio_squared)},
        )


if __name__ == "__main__":
    MinMaxDistDim2Evaluator().run()
