#!/usr/bin/env python
"""Erdős Minimum Overlap Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

# Benchmark from AlphaEvolve (lower is better - we want to minimize C5)
BENCHMARK = 0.38092303510845016
EVAL_TIMEOUT_SECONDS = 600


def verify_c5_solution(h_values, c5_achieved: float, n_points: int) -> None:
    """Verify the C5 upper-bound solution."""
    import numpy as np

    h_arr = np.asarray(h_values, dtype=float)
    if not np.isfinite(h_arr).all() or not np.isfinite(c5_achieved):
        raise ValueError("h_values or c5_bound contains NaN or Inf")
    if h_arr.shape != (n_points,):
        raise ValueError(f"Expected h shape ({n_points},), got {h_arr.shape}")
    if np.any(h_arr < 0) or np.any(h_arr > 1):
        raise ValueError(f"h(x) is not in [0, 1]. Range: [{h_arr.min()}, {h_arr.max()}]")

    dx = 2.0 / n_points
    integral_h = float(np.sum(h_arr) * dx)
    if not np.isclose(integral_h, 1.0, atol=1e-3):
        raise ValueError(f"Integral of h is not close to 1. Got: {integral_h:.6f}")

    j_values = 1.0 - h_arr
    correlation = np.correlate(h_arr, j_values, mode="full") * dx
    computed_c5 = float(np.max(correlation))
    if not np.isclose(computed_c5, c5_achieved, atol=1e-4):
        raise ValueError(f"C5 mismatch: reported {c5_achieved:.6f}, computed {computed_c5:.6f}")


class ErdosMinOverlapEvaluator(BaseEvaluator):
    description = "Erdős Minimum Overlap Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        h_values, c5_bound, n_points = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        c5_val = float(c5_bound)
        n_pts = int(n_points)
        verify_c5_solution(h_values, c5_val, n_pts)
        if c5_val <= 0:
            return EvalResult.fail(
                f"c5_bound must be positive, got {c5_val}",
                metrics={"c5_bound": c5_val, "target_ratio": 0.0, "n_points": n_pts},
            )

        target_ratio = float(BENCHMARK / c5_val)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c5_bound": c5_val,
                "target_ratio": target_ratio,
                "n_points": n_pts,
            },
        )


if __name__ == "__main__":
    ErdosMinOverlapEvaluator().run()
