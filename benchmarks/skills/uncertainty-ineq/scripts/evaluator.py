#!/usr/bin/env python
"""Uncertainty Inequality Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import math

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 0.3215872333529007
EVAL_TIMEOUT_SECONDS = 600


def _hermite_4k_polys(m: int):
    import sympy as sp

    x = sp.symbols("x")
    degrees = [4 * k for k in range(m)]
    hs = [sp.polys.orthopolys.hermite_poly(n=d, x=x, polys=False) for d in degrees]
    return x, hs, degrees


def _construct_P_with_forced_zero(coeffs):
    import sympy as sp

    m = len(coeffs)
    x, hs, _ = _hermite_4k_polys(m + 1)
    rc = [sp.Rational(c) for c in coeffs]

    partial = sum(rc[i] * hs[i] for i in range(m))
    a = hs[m].subs(x, 0)
    b = -partial.subs(x, 0)
    c_last = sp.Rational(b) / sp.Rational(a)

    poly = partial + c_last * hs[m]
    if sp.limit(poly, x, sp.oo) < 0:
        poly = -poly
    return x, sp.simplify(poly)


def _largest_positive_root_of_P_over_x2(x, poly) -> float:
    import sympy as sp

    gq = sp.exquo(poly, x**2)
    roots = sp.real_roots(gq, x)
    if not roots:
        raise ValueError("No real roots for P(x)/x^2.")

    best = None
    for r in roots:
        r_approx = r.eval_rational(n=200)
        eps = sp.Rational(1, 10**198)
        left = gq.subs(x, r_approx - eps)
        right = gq.subs(x, r_approx + eps)
        if (left > 0 and right < 0) or (left < 0 and right > 0):
            if best is None or r_approx > best:
                best = r_approx

    if best is None:
        raise ValueError("No root with a verified sign change for P(x)/x^2.")
    return float(best)


def compute_c4_and_rmax(input_coeffs) -> tuple[float, float]:
    import numpy as np
    import sympy as sp

    x, poly = _construct_P_with_forced_zero(input_coeffs)
    if poly.subs(x, 0) != 0:
        raise ValueError("P(0) != 0 after forcing.")
    if sp.limit(poly, x, sp.oo) <= 0:
        raise ValueError("Limit at +inf is not positive.")
    rmax = _largest_positive_root_of_P_over_x2(x, poly)
    c4 = (rmax**2) / (2.0 * np.pi)
    return float(c4), float(rmax)


def verify_c4_solution_strict(
    user_coeffs,
    reported_c4: float,
    reported_rmax: float,
    atol: float = 1e-9,
    rtol: float = 1e-9,
) -> tuple[float, float]:
    import numpy as np

    c4, rmax = compute_c4_and_rmax(np.asarray(user_coeffs, dtype=float))
    if not np.isclose(c4, reported_c4, rtol=rtol, atol=atol):
        raise ValueError(f"C4 mismatch: reported {reported_c4:.12f}, recomputed {c4:.12f}")
    if not np.isclose(rmax, reported_rmax, rtol=rtol, atol=atol):
        raise ValueError(f"r_max mismatch: reported {reported_rmax:.12f}, recomputed {rmax:.12f}")
    return c4, rmax


class UncertaintyIneqEvaluator(BaseEvaluator):
    description = "Uncertainty Inequality Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        coeffs_raw, c4_bound_raw, r_max_raw = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        coeffs = np.asarray(coeffs_raw, dtype=float)
        reported_c4 = float(c4_bound_raw)
        reported_rmax = float(r_max_raw)

        c4, rmax = verify_c4_solution_strict(coeffs, reported_c4, reported_rmax)
        if not (math.isfinite(c4) and math.isfinite(reported_c4)) or c4 <= 0 or reported_c4 <= 0:
            return EvalResult.fail(
                f"Invalid C4 bound: c4={c4}, reported={reported_c4}",
                metrics={"c4_bound": 0.0, "target_ratio": 0.0},
            )

        target_ratio = float(BENCHMARK / c4)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "c4_bound": float(c4),
                "target_ratio": target_ratio,
                "r_max": float(rmax),
            },
        )


if __name__ == "__main__":
    UncertaintyIneqEvaluator().run()
