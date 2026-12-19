#!/usr/bin/env python
"""First Autocorrelation Inequality Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 1.5052939684401607  # Lower is better
EVAL_TIMEOUT_SECONDS = 600


def validate_autocorr(f_values, c1_achieved: float, n_points: int) -> bool:
    """Validate the C1 autocorrelation solution."""
    import numpy as np

    f_arr = np.asarray(f_values, dtype=float)
    if not np.isfinite(f_arr).all() or not np.isfinite(c1_achieved):
        return False
    if f_arr.shape != (n_points,) or n_points <= 0:
        return False
    if np.any(f_arr < 0.0):
        return False
    dx = 0.5 / n_points
    f_nonneg = np.maximum(f_arr, 0.0)
    autoconv = np.convolve(f_nonneg, f_nonneg, mode="full") * dx
    integral_sq = (np.sum(f_nonneg) * dx) ** 2
    if integral_sq < 1e-8:
        return False
    computed_c1 = float(np.max(autoconv / integral_sq))
    return abs(computed_c1 - c1_achieved) <= 1e-6


class FirstAutocorrIneqEvaluator(BaseEvaluator):
    description = "First Autocorrelation Inequality Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        f_values, c1_achieved, loss, n_points = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        c1_val = float(c1_achieved)
        loss_val = float(loss)
        n_pts = int(n_points)

        if c1_val <= 0 or not validate_autocorr(f_values, c1_val, n_pts):
            return EvalResult.fail(
                f"Validity check failed for C1 solution (c1={c1_val}, n_points={n_pts})",
                metrics={"c1": c1_val, "target_ratio": 0.0, "loss": loss_val, "n_points": n_pts},
            )

        target_ratio = float(BENCHMARK / c1_val)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c1": c1_val,
                "target_ratio": target_ratio,
                "loss": loss_val,
                "n_points": n_pts,
            },
        )


if __name__ == "__main__":
    FirstAutocorrIneqEvaluator().run()
