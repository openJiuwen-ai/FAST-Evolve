#!/usr/bin/env python
"""Sums and Differences of Finite Sets Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 1.158417281556896
EVAL_TIMEOUT_SECONDS = 600


def validate_sums_diffs(u_set, c6_bound: float) -> bool:
    """Validate the C6 solution."""
    import numpy as np

    if not np.isfinite(u_set).all() or not np.isfinite(c6_bound):
        return False
    if not isinstance(u_set, np.ndarray) or u_set.ndim != 1 or len(u_set) == 0:
        return False
    if 0 not in u_set or np.any(u_set < 0):
        return False
    u_plus_u = np.unique(u_set[:, None] + u_set[None, :])
    u_minus_u = np.unique(u_set[:, None] - u_set[None, :])
    size_u_plus_u = len(u_plus_u)
    size_u_minus_u = len(u_minus_u)
    max_u = int(np.max(u_set))
    if max_u <= 0 or size_u_plus_u <= 0 or size_u_minus_u <= 0:
        return False
    ratio = size_u_minus_u / size_u_plus_u
    computed_c6 = 1.0 + np.log(ratio) / np.log(2 * max_u + 1)
    return bool(np.isclose(computed_c6, c6_bound))


class SumsDiffsFiniteSetsEvaluator(BaseEvaluator):
    description = "Sums and Differences of Finite Sets Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        u_set_raw, c6_bound_raw = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        u_set = np.asarray(u_set_raw, dtype=int)
        c6_bound = float(c6_bound_raw)

        if c6_bound <= 0 or not validate_sums_diffs(u_set, c6_bound):
            return EvalResult.fail(
                f"Validity check failed for C6 set (c6_bound={c6_bound}, set_size={len(u_set)})",
                metrics={"c6_bound": c6_bound, "target_ratio": 0.0, "set_size": int(len(u_set))},
            )

        target_ratio = float(BENCHMARK / c6_bound)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c6_bound": c6_bound,
                "target_ratio": target_ratio,
                "set_size": int(len(u_set)),
                "max_val": int(np.max(u_set)),
            },
        )


if __name__ == "__main__":
    SumsDiffsFiniteSetsEvaluator().run()
