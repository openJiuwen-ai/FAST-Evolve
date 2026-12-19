#!/usr/bin/env python
"""Circle Packing Rectangle Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from typing import TYPE_CHECKING

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

if TYPE_CHECKING:
    import numpy as np

# Benchmark from AlphaEvolve
TARGET_VALUE = 2.3658321334167627
NUM_CIRCLES = 21
PERIMETER = 4.0  # width + height = 2, so perimeter = 4
TOL = 1e-6
EVAL_TIMEOUT_SECONDS = 600


def minimum_circumscribing_rectangle(circles: np.ndarray) -> tuple[float, float]:
    """Return the width and height of the minimum circumscribing rectangle."""
    import numpy as np

    min_x = float(np.min(circles[:, 0] - circles[:, 2]))
    max_x = float(np.max(circles[:, 0] + circles[:, 2]))
    min_y = float(np.min(circles[:, 1] - circles[:, 2]))
    max_y = float(np.max(circles[:, 1] + circles[:, 2]))
    return max_x - min_x, max_y - min_y


def validate_packing(circles: np.ndarray, tol: float = TOL) -> bool:
    """Validate that circles don't overlap and fit inside a rectangle of perimeter 4."""
    import numpy as np

    n = circles.shape[0]
    if not np.isfinite(circles).all():
        return False

    for i in range(n):
        if circles[i, 2] <= 0:
            return False

    width, height = minimum_circumscribing_rectangle(circles)
    if width + height > (PERIMETER / 2 + tol):
        return False

    for i in range(n):
        for j in range(i + 1, n):
            dist = np.sqrt(np.sum((circles[i, :2] - circles[j, :2]) ** 2))
            if dist < circles[i, 2] + circles[j, 2] - tol:
                return False

    return True


class CirclePackingRectEvaluator(BaseEvaluator):
    description = "Circle Packing Rectangle Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        circles_raw = run_python_candidate(
            artifact_ref,
            entrypoint="circle_packing21",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        circles = np.asarray(circles_raw, dtype=float)
        if circles.shape != (NUM_CIRCLES, 3):
            return EvalResult.fail(
                f"Invalid shape: expected ({NUM_CIRCLES}, 3), got {circles.shape}",
                metrics={"radii_sum": 0.0, "target_ratio": 0.0},
            )

        if not validate_packing(circles):
            return EvalResult.fail(
                "Validity check failed: circles overlap, have non-positive radii, or exceed perimeter 4",
                metrics={"radii_sum": 0.0, "target_ratio": 0.0},
            )

        radii_sum = float(np.sum(circles[:, -1]))
        target_ratio = radii_sum / TARGET_VALUE
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "radii_sum": radii_sum,
                "target_ratio": target_ratio,
            },
        )


if __name__ == "__main__":
    CirclePackingRectEvaluator().run()
