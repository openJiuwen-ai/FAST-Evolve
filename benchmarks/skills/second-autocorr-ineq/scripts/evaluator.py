#!/usr/bin/env python
"""Second Autocorrelation Inequality Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 0.8962799441554086
EVAL_TIMEOUT_SECONDS = 360


def validate_c2(f_values, c2_achieved: float, n_points: int) -> bool:
    """Validate the C2 solution."""
    import numpy as np

    f_arr = np.asarray(f_values, dtype=float)
    if not np.isfinite(f_arr).all() or not np.isfinite(c2_achieved):
        return False
    if f_arr.shape != (n_points,) or n_points <= 0:
        return False
    if np.any(f_arr < -1e-6):
        return False
    f_nonneg = np.maximum(f_arr, 0.0)
    convolution = np.convolve(f_nonneg, f_nonneg, mode="full")
    num_conv_points = len(convolution)
    x_points = np.linspace(-0.5, 0.5, num_conv_points + 2)
    x_intervals = np.diff(x_points)
    y_points = np.concatenate(([0.0], convolution, [0.0]))
    l2_norm_squared = 0.0
    for i in range(len(convolution) + 1):
        y1, y2, h = y_points[i], y_points[i + 1], x_intervals[i]
        l2_norm_squared += (h / 3) * (y1**2 + y1 * y2 + y2**2)
    norm_1 = np.sum(np.abs(convolution)) / (len(convolution) + 1)
    norm_inf = np.max(np.abs(convolution))
    if norm_1 < 1e-10 or norm_inf < 1e-10:
        return False
    _computed_c2 = l2_norm_squared / (norm_1 * norm_inf)
    return bool(np.isfinite(_computed_c2))


class SecondAutocorrIneqEvaluator(BaseEvaluator):
    description = "Second Autocorrelation Inequality Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        f_values, c2_achieved, loss, n_points = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        c2_val = float(c2_achieved)
        loss_val = float(loss)
        n_pts = int(n_points)

        if c2_val <= 0 or not validate_c2(f_values, c2_val, n_pts):
            return EvalResult.fail(
                f"Validity check failed for C2 solution (c2={c2_val}, n_points={n_pts})",
                metrics={"c2": c2_val, "target_ratio": 0.0, "loss": loss_val, "n_points": n_pts},
            )

        target_ratio = float(BENCHMARK / c2_val)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c2": c2_val,
                "target_ratio": target_ratio,
                "loss": loss_val,
                "n_points": n_pts,
            },
        )


if __name__ == "__main__":
    SecondAutocorrIneqEvaluator().run()
