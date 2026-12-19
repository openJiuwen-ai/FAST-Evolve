#!/usr/bin/env python
"""Hexagon Packing (12 unit hexagons) Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import math

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

N_HEX = 12
BENCHMARK = 1 / 3.9419123
EVAL_TIMEOUT_SECONDS = 600


def hexagon_vertices(
    center_x: float,
    center_y: float,
    side_length: float,
    angle_degrees: float,
) -> list[tuple[float, float]]:
    """Generate the vertices of a regular hexagon."""
    vertices = []
    angle_radians = math.radians(angle_degrees)
    for i in range(6):
        angle = angle_radians + 2 * math.pi * i / 6
        x = center_x + side_length * math.cos(angle)
        y = center_y + side_length * math.sin(angle)
        vertices.append((x, y))
    return vertices


def normalize_vector(v: tuple[float, float]) -> tuple[float, float]:
    """Normalize a 2D vector."""
    magnitude = math.sqrt(v[0] ** 2 + v[1] ** 2)
    return (v[0] / magnitude, v[1] / magnitude) if magnitude != 0 else (0.0, 0.0)


def get_normals(vertices: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Get the outward normals of a polygon's edges."""
    normals = []
    for i in range(len(vertices)):
        p1 = vertices[i]
        p2 = vertices[(i + 1) % len(vertices)]
        edge = (p2[0] - p1[0], p2[1] - p1[1])
        normal = normalize_vector((-edge[1], edge[0]))
        normals.append(normal)
    return normals


def project_polygon(
    vertices: list[tuple[float, float]],
    axis: tuple[float, float],
) -> tuple[float, float]:
    """Project a polygon onto an axis and return the min/max values."""
    min_proj = float("inf")
    max_proj = float("-inf")
    for vertex in vertices:
        projection = vertex[0] * axis[0] + vertex[1] * axis[1]
        min_proj = min(min_proj, projection)
        max_proj = max(max_proj, projection)
    return min_proj, max_proj


def overlap_1d(min1: float, max1: float, min2: float, max2: float, tol: float = 1e-6) -> bool:
    """Determine whether two 1D intervals overlap, allowing for numerical tolerance."""
    return max1 >= min2 - tol and max2 >= min1 - tol


def polygons_intersect(
    vertices1: list[tuple[float, float]],
    vertices2: list[tuple[float, float]],
    tol: float = 1e-6,
) -> bool:
    """Determine if two polygons intersect using the Separating Axis Theorem."""
    axes = get_normals(vertices1) + get_normals(vertices2)
    for axis in axes:
        min1, max1 = project_polygon(vertices1, axis)
        min2, max2 = project_polygon(vertices2, axis)
        if not overlap_1d(min1, max1, min2, max2, tol):
            return False
    return True


def hexagons_are_disjoint(
    hex1_params: tuple[float, float, float, float],
    hex2_params: tuple[float, float, float, float],
    tol: float = 1e-6,
) -> bool:
    """Determine if two hexagons are disjoint given their parameters."""
    return not polygons_intersect(hexagon_vertices(*hex1_params), hexagon_vertices(*hex2_params), tol)


def is_inside_hexagon(
    point: tuple[float, float],
    hex_params: tuple[float, float, float, float],
    tol: float = 1e-6,
) -> bool:
    """Check if a point is inside a hexagon."""
    hex_vertices = hexagon_vertices(*hex_params)
    for i in range(len(hex_vertices)):
        p1 = hex_vertices[i]
        p2 = hex_vertices[(i + 1) % len(hex_vertices)]
        edge_vector = (p2[0] - p1[0], p2[1] - p1[1])
        point_vector = (point[0] - p1[0], point[1] - p1[1])
        cross_product = edge_vector[0] * point_vector[1] - edge_vector[1] * point_vector[0]
        if cross_product < -tol:
            return False
    return True


def all_hexagons_contained(
    inner_hex_params_list: list[tuple[float, float, float, float]],
    outer_hex_params: tuple[float, float, float, float],
    tol: float = 1e-6,
) -> bool:
    """Check if all inner hexagons are contained within the outer hexagon."""
    for inner_hex_params in inner_hex_params_list:
        for vertex in hexagon_vertices(*inner_hex_params):
            if not is_inside_hexagon(vertex, outer_hex_params, tol):
                return False
    return True


def verify_construction(
    inner_hex_data,
    outer_hex_center,
    outer_hex_side_length: float,
    outer_hex_angle_degrees: float,
    tol: float = 1e-6,
) -> None:
    """Verify the hexagon packing construction with a rotated outer hexagon."""
    inner_hex_params_list = [(float(x), float(y), 1.0, float(angle)) for x, y, angle in inner_hex_data]
    outer_hex_params = (
        float(outer_hex_center[0]),
        float(outer_hex_center[1]),
        float(outer_hex_side_length),
        float(outer_hex_angle_degrees),
    )
    for i in range(len(inner_hex_params_list)):
        for j in range(i + 1, len(inner_hex_params_list)):
            if not hexagons_are_disjoint(inner_hex_params_list[i], inner_hex_params_list[j], tol):
                raise AssertionError(f"Hexagons {i + 1} and {j + 1} intersect!")
    if not all_hexagons_contained(inner_hex_params_list, outer_hex_params, tol):
        raise AssertionError("Not all inner hexagons are contained in the outer hexagon!")


class HexagonPacking12Evaluator(BaseEvaluator):
    description = "Hexagon Packing 12 Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        import numpy as np

        inner_raw, outer_raw, outer_hex_side_length = run_python_candidate(
            artifact_ref,
            entrypoint="hexagon_packing_12",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        inner_hex_data = np.asarray(inner_raw, dtype=float)
        outer_hex_data = np.asarray(outer_raw, dtype=float)
        outer_side = float(outer_hex_side_length)

        if inner_hex_data.shape != (N_HEX, 3):
            return EvalResult.fail(
                f"Invalid shapes: inner_hex_data = {inner_hex_data.shape}, expected {(N_HEX, 3)}"
            )
        if outer_hex_data.shape != (3,):
            return EvalResult.fail(
                f"Invalid shapes: outer_hex_data = {outer_hex_data.shape}, expected {(3,)}"
            )
        if not (np.isfinite(inner_hex_data).all() and np.isfinite(outer_hex_data).all() and math.isfinite(outer_side)):
            return EvalResult.fail("Construction contains NaN or Inf values")
        if outer_side <= 0:
            return EvalResult.fail(f"outer_hex_side_length must be positive, got {outer_side}")

        verify_construction(inner_hex_data, outer_hex_data[:2], outer_side, float(outer_hex_data[-1]))

        inv_outer_hex_side_length = float(1.0 / outer_side)
        score = float(inv_outer_hex_side_length / BENCHMARK)
        return EvalResult.ok(
            fitness=score,
            metrics={"inv_outer_hex_side_length": inv_outer_hex_side_length},
        )


if __name__ == "__main__":
    HexagonPacking12Evaluator().run()
