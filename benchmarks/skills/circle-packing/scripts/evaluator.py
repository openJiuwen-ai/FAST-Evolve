#!/usr/bin/env python
"""Circle Packing Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

if TYPE_CHECKING:
    import numpy as np

TARGET_VALUE = 2.635  # AlphaEvolve result for n=26
TOL = 1e-6
EVAL_TIMEOUT_SECONDS = 600


def _validation_failure(failure_type: str, message: str, **details: Any) -> dict[str, Any]:
    return {
        "valid": False,
        "failure_type": failure_type,
        "message": message,
        **details,
    }


def _safe_float(value: Any) -> Any:
    numeric = float(value)
    if math.isfinite(numeric):
        return numeric
    return str(numeric)


def _safe_vector(values: Any) -> list[Any]:
    return [_safe_float(value) for value in values]


def validate_packing_details(centers: np.ndarray, radii: np.ndarray) -> dict[str, Any]:
    """Validate circle packing and return structured failure details."""
    import numpy as np

    if centers.shape != (26, 2) or radii.shape != (26,):
        return _validation_failure(
            "invalid_shape",
            "Expected centers shape (26, 2) and radii shape (26,).",
            centers_shape=list(centers.shape),
            radii_shape=list(radii.shape),
        )

    n = centers.shape[0]

    if not np.isfinite(centers).all():
        index = np.argwhere(~np.isfinite(centers))[0]
        circle_index = int(index[0])
        return _validation_failure(
            "nan_or_inf",
            f"Circle {circle_index} center contains NaN or Inf.",
            circle_indices=[circle_index],
            center=_safe_vector(centers[circle_index]),
        )
    if not np.isfinite(radii).all():
        circle_index = int(np.argwhere(~np.isfinite(radii))[0][0])
        return _validation_failure(
            "nan_or_inf",
            f"Circle {circle_index} radius is NaN or Inf.",
            circle_indices=[circle_index],
            radius=_safe_float(radii[circle_index]),
        )

    for i in range(n):
        if radii[i] < 0:
            return _validation_failure(
                "negative_radius",
                f"Circle {i} has a negative radius.",
                circle_indices=[i],
                center=_safe_vector(centers[i]),
                radius=_safe_float(radii[i]),
            )

    for i in range(n):
        x, y = centers[i]
        r = radii[i]
        margins = {
            "left": _safe_float(x - r),
            "right": _safe_float(1 - (x + r)),
            "bottom": _safe_float(y - r),
            "top": _safe_float(1 - (y + r)),
        }
        boundary_margin = min(margins.values())
        if boundary_margin < -TOL:
            side = min(margins, key=lambda key: margins[key])
            return _validation_failure(
                "boundary_violation",
                f"Circle {i} crosses the unit square boundary on the {side} side.",
                circle_indices=[i],
                center=_safe_vector(centers[i]),
                radius=_safe_float(r),
                boundary_margin=boundary_margin,
                margins=margins,
                tolerance=TOL,
            )

    for i in range(n):
        for j in range(i + 1, n):
            dist = np.sqrt(np.sum((centers[i] - centers[j]) ** 2))
            required_dist = radii[i] + radii[j]
            overlap_amount = required_dist - dist
            if overlap_amount > TOL:
                return _validation_failure(
                    "overlap",
                    f"Circles {i} and {j} overlap.",
                    circle_indices=[i, j],
                    centers=[_safe_vector(centers[i]), _safe_vector(centers[j])],
                    radii=[_safe_float(radii[i]), _safe_float(radii[j])],
                    distance=_safe_float(dist),
                    required_distance=_safe_float(required_dist),
                    overlap_amount=_safe_float(overlap_amount),
                    tolerance=TOL,
                )

    return {"valid": True}


def validate_packing(centers: np.ndarray, radii: np.ndarray) -> bool:
    """Validate that circles don't overlap and are inside the unit square."""
    return bool(validate_packing_details(centers, radii)["valid"])


def _format_validation_error(error: dict[str, Any]) -> str:
    """Return a compact one-line validation summary for subagent debugging."""
    parts = [f"type={error.get('failure_type', 'unknown')}"]
    if "circle_indices" in error:
        parts.append(f"circles={error['circle_indices']}")
    for key in (
        "center",
        "radius",
        "boundary_margin",
        "distance",
        "required_distance",
        "overlap_amount",
        "centers_shape",
        "radii_shape",
    ):
        if key in error:
            parts.append(f"{key}={error[key]}")
    if error.get("message"):
        parts.append(f"message={error['message']}")
    return "; ".join(parts)


class CirclePackingEvaluator(BaseEvaluator):
    description = "Circle Packing Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        raw = run_python_candidate(
            artifact_ref,
            entrypoint="run_packing",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        try:
            centers_raw, radii_raw, _reported_sum = raw
        except (TypeError, ValueError) as exc:
            return EvalResult.fail(
                f"run_packing() must return a 3-tuple (centers, radii, sum_radii): {exc}",
                metrics={"sum_radii": 0.0, "target_ratio": 0.0},
            )

        try:
            centers = np.asarray(centers_raw, dtype=float)
            radii = np.asarray(radii_raw, dtype=float)
        except (TypeError, ValueError) as exc:
            validation_error = _validation_failure(
                "invalid_shape",
                "Centers and radii must be numeric array-like values.",
                error=str(exc),
            )
            return EvalResult.fail(
                f"Validity check failed: {_format_validation_error(validation_error)}",
                metrics={"sum_radii": 0.0, "target_ratio": 0.0},
                misc={"validation_error": validation_error},
            )

        validation = validate_packing_details(centers, radii)
        if not validation["valid"]:
            return EvalResult.fail(
                f"Validity check failed: {_format_validation_error(validation)}",
                metrics={"sum_radii": 0.0, "target_ratio": 0.0},
                misc={"validation_error": validation},
            )

        sum_radii = float(np.sum(radii))
        target_ratio = sum_radii / TARGET_VALUE
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "sum_radii": sum_radii,
                "target_ratio": target_ratio,
            },
        )


if __name__ == "__main__":
    CirclePackingEvaluator().run()
