#!/usr/bin/env python
"""Matrix Multiplication Tensor Decomposition Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate

BENCHMARK = 32  # Best known rank from Google
TARGET_VALUE = BENCHMARK
EVAL_TIMEOUT_SECONDS = 600


def validate_matrices(decomposition, n: int, m: int, p: int, rank: int) -> bool:
    """Validate tensor decomposition matrices."""
    import numpy as np

    if not decomposition or len(decomposition) != 3:
        return False
    if not all(isinstance(arr, np.ndarray) for arr in decomposition):
        return False
    if any(arr.size == 0 or not np.isfinite(arr).all() for arr in decomposition):
        return False
    factor_matrix_1, factor_matrix_2, factor_matrix_3 = decomposition
    if factor_matrix_1.shape != (n * m, rank):
        return False
    if factor_matrix_2.shape != (m * p, rank):
        return False
    if factor_matrix_3.shape != (n * p, rank):
        return False
    return True


def verify_tensor_decomposition(decomposition, n: int, m: int, p: int, rank: int) -> None:
    import numpy as np

    if not decomposition or len(decomposition) != 3 or not all(isinstance(arr, np.ndarray) for arr in decomposition):
        raise ValueError("Decomposition must be a 3-tuple of NumPy arrays.")
    if any(arr.size == 0 for arr in decomposition):
        raise ValueError("One or more decomposition arrays are empty.")
    factor_matrix_1, factor_matrix_2, factor_matrix_3 = decomposition
    if factor_matrix_1.shape != (n * m, rank):
        raise ValueError(f"Expected shape {(n * m, rank)}, got {factor_matrix_1.shape}")
    if factor_matrix_2.shape != (m * p, rank):
        raise ValueError(f"Expected shape {(m * p, rank)}, got {factor_matrix_2.shape}")
    if factor_matrix_3.shape != (n * p, rank):
        raise ValueError(f"Expected shape {(n * p, rank)}, got {factor_matrix_3.shape}")
    matmul_tensor = np.zeros((n * m, m * p, n * p), dtype=np.float32)
    for i in range(n):
        for j in range(m):
            for k in range(p):
                matmul_tensor[i * m + j, j * p + k, k * n + i] = 1
    constructed_tensor = np.einsum("ir,jr,kr -> ijk", *decomposition)
    if not np.array_equal(constructed_tensor, matmul_tensor):
        diff = float(np.max(np.abs(constructed_tensor - matmul_tensor)))
        raise ValueError(f"Tensor does not match. Max diff: {diff:.6e}")


class MatmulEvaluator(BaseEvaluator):
    description = "Matrix Multiplication Tensor Decomposition Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        decomposition, n, m, p, loss, rank = run_python_candidate(
            artifact_ref,
            entrypoint="run",
            timeout=EVAL_TIMEOUT_SECONDS,
        )
        n_int, m_int, p_int, rank_int = int(n), int(m), int(p), int(rank)
        loss_val = float(loss)

        if rank_int <= 0 or not validate_matrices(decomposition, n_int, m_int, p_int, rank_int):
            return EvalResult.fail(
                f"Invalid tensor decomposition matrices (n={n_int}, m={m_int}, p={p_int}, rank={rank_int})",
                metrics={"inverse_rank": 0.0, "target_ratio": 0.0, "loss": loss_val, "rank": rank_int},
            )

        verify_tensor_decomposition(decomposition, n_int, m_int, p_int, rank_int)
        inverse_rank = float(BENCHMARK / rank_int)
        target_ratio = float(inverse_rank / TARGET_VALUE)
        return EvalResult.ok(
            fitness=target_ratio,
            metrics={
                "inverse_rank": inverse_rank,
                "target_ratio": target_ratio,
                "loss": loss_val,
                "rank": rank_int,
            },
        )


if __name__ == "__main__":
    MatmulEvaluator().run()
