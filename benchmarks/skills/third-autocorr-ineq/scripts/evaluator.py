#!/usr/bin/env python
"""Third Autocorrelation Inequality Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 1.4556427953745406  # Lower is better
EVAL_TIMEOUT_SECONDS = 600


def validate_c3(f_values, c3_achieved: float, n_points: int) -> tuple[bool, str, float]:
    """Validate the C3 upper-bound solution."""
    import numpy as np

    f_arr = np.asarray(f_values, dtype=float)
    if f_arr.shape != (n_points,) or n_points <= 0:
        return False, f"Expected f_values shape {(n_points,)}, got {f_arr.shape}", 0.0
    if not np.all(np.isfinite(f_arr)):
        return False, "f_values contains NaN or infinite values", 0.0
    if not np.isfinite(c3_achieved):
        return False, f"c3_achieved is not finite: {c3_achieved}", 0.0

    dx = 0.5 / n_points
    integral_sq = (np.sum(f_arr) * dx) ** 2
    if integral_sq < 1e-9:
        return False, "Function integral is close to zero, ratio is unstable", 0.0

    conv = np.convolve(f_arr, f_arr, mode="full")
    scaled_conv = conv * dx
    computed_c3 = float(np.max(np.abs(scaled_conv)) / integral_sq)

    delta = abs(computed_c3 - float(c3_achieved))
    if delta > 1e-3:
        return (
            False,
            f"C3 mismatch: reported {float(c3_achieved):.12g}, computed {computed_c3:.12g}, delta {delta:.12g}",
            computed_c3,
        )
    return True, "", computed_c3


def _unpack_run_result(run_result):
    if isinstance(run_result, dict):
        required_keys = ("f_values", "c3_achieved", "loss", "n_points")
        missing = [key for key in required_keys if key not in run_result]
        if missing:
            raise ValueError(f"run() returned a dict missing keys: {missing}")
        return (
            run_result["f_values"],
            run_result["c3_achieved"],
            run_result["loss"],
            run_result["n_points"],
        )
    try:
        f_values, c3_achieved, loss, n_points = run_result
    except Exception as exc:
        raise ValueError("run() must return (f_values, c3_achieved, loss, n_points) or a dict with those keys") from exc
    return f_values, c3_achieved, loss, n_points


class ThirdAutocorrIneqEvaluator(BaseEvaluator):
    description = "Third Autocorrelation Inequality Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        raw = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        f_values, c3_achieved, loss, n_points = _unpack_run_result(raw)
        c3_val = float(c3_achieved)
        loss_val = float(loss)
        n_pts = int(n_points)

        valid, validation_error, computed_c3 = validate_c3(f_values, c3_val, n_pts)
        if not valid or c3_val <= 0:
            return EvalResult.fail(
                validation_error or f"Invalid C3 value: {c3_val}",
                metrics={
                    "c3": c3_val,
                    "computed_c3": float(computed_c3),
                    "target_ratio": 0.0,
                    "loss": loss_val,
                    "n_points": n_pts,
                },
            )

        target_ratio = float(BENCHMARK / c3_val)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c3": c3_val,
                "computed_c3": float(computed_c3),
                "target_ratio": target_ratio,
                "loss": loss_val,
                "n_points": n_pts,
            },
        )


if __name__ == "__main__":
    ThirdAutocorrIneqEvaluator().run()
