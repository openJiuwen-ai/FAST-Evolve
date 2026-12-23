# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Standardized evaluator abstractions and candidate runner helpers for EvoTrias benchmarks.

This package uses the Python standard library only so benchmark skills can depend
on ``evotrias.evaluator`` without pulling in extra runtime packages.
"""

from evotrias.evaluator.base import (
    BaseEvaluator,
    EvalResult,
    run_python_candidate,
)

__all__ = [
    "BaseEvaluator",
    "EvalResult",
    "run_python_candidate",
]
