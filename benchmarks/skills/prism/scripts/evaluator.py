#!/usr/bin/env python
"""Prism Model Placement Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from typing import Any

from evotrias.eval_runner import BaseEvaluator, EvalResult

GPU_MEM_SIZE = 80  # GB
NUM_TESTS = 50
EVAL_TIMEOUT_SECONDS = 360


def _run_prism_in_subprocess(program_path: str, timeout_seconds: float) -> dict[str, Any]:
    program_abs = os.path.abspath(os.fspath(program_path))

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", encoding="utf-8", delete=False) as temp_file:
        script_path = temp_file.name
        results_path = f"{script_path}.json"
        runner = textwrap.dedent(
            f"""\
            import importlib.util
            import json
            import math
            import os
            import sys
            import time
            import traceback
            from dataclasses import dataclass
            import numpy as np

            PROGRAM_PATH = {program_abs!r}
            RESULTS_PATH = {results_path!r}
            GPU_MEM_SIZE = {GPU_MEM_SIZE}
            NUM_TESTS = {NUM_TESTS}

            sys.stdout = sys.stderr

            @dataclass
            class Model:
                model_name: str
                model_size: int
                req_rate: int
                slo: int
                cur_gpu_id: int

            def _write(payload):
                with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)

            def safe_float(value):
                try:
                    num = float(value)
                    return num if math.isfinite(num) else 0.0
                except (TypeError, ValueError):
                    return 0.0

            def verify_gpu_mem_constraint(placement_data):
                if placement_data is None:
                    return False
                for _gpu_id, models in placement_data.items():
                    if sum(model.model_size for model in models) > GPU_MEM_SIZE:
                        return False
                return True

            def calculate_kvcache_pressure(placement_data):
                max_kvpr = float("-inf")
                for _gpu_id, models in placement_data.items():
                    total_model_size = sum(model.model_size for model in models)
                    total_weighted_req_rate = sum(model.req_rate / model.slo for model in models)
                    if GPU_MEM_SIZE - total_model_size > 0:
                        kvpr = total_weighted_req_rate / (GPU_MEM_SIZE - total_model_size)
                    else:
                        kvpr = 1000000.0
                    max_kvpr = max(max_kvpr, kvpr)
                return max_kvpr

            def generate_test_gpu_models(num_tests):
                test_cases = []
                np.random.seed(42)
                for _i in range(num_tests):
                    gpu_num = int(np.random.randint(5, 10))
                    gpu_models = []
                    for j in range(gpu_num * 2):
                        model_size = int(np.random.randint(10, 30))
                        req_rate = int(np.random.randint(1, 10))
                        slo = int(np.random.randint(5, 10))
                        gpu_models.append(
                            Model(
                                model_name=f"model_{{j}}",
                                model_size=model_size,
                                req_rate=req_rate,
                                slo=slo,
                                cur_gpu_id=j,
                            )
                        )
                    test_cases.append((gpu_num, gpu_models))
                return test_cases

            try:
                sys.path.insert(0, os.path.dirname(PROGRAM_PATH))
                spec = importlib.util.spec_from_file_location("program", PROGRAM_PATH)
                if spec is None or spec.loader is None:
                    _write({{"ok": False, "error": f"Unable to load candidate from {{PROGRAM_PATH}}"}})
                    sys.exit(0)
                program = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(program)

                if not hasattr(program, "compute_model_placement"):
                    _write({{"ok": False, "error": "Missing compute_model_placement function"}})
                    sys.exit(0)

                test_cases = generate_test_gpu_models(NUM_TESTS)
                all_kvpr = []
                all_times = []
                successful_runs = 0

                for i, (gpu_num, gpu_models) in enumerate(test_cases):
                    start_time = time.perf_counter()
                    try:
                        result = program.compute_model_placement(gpu_num=gpu_num, models=gpu_models)
                    except Exception:
                        continue
                    exec_time = time.perf_counter() - start_time

                    if not isinstance(result, dict):
                        _write({{"ok": False, "error": f"Placement {{i}}: Expected dict, got {{type(result).__name__}}"}})
                        sys.exit(0)
                    placed_models = []
                    for gpu_id, assigned_models in result.items():
                        if not isinstance(assigned_models, list):
                            _write({{"ok": False, "error": f"GPU {{gpu_id}} value must be list, got {{type(assigned_models).__name__}}"}})
                            sys.exit(0)
                        placed_models.extend(assigned_models)
                    if len(placed_models) != len(gpu_models):
                        _write({{"ok": False, "error": f"Not all models placed: {{len(placed_models)}}/{{len(gpu_models)}}"}})
                        sys.exit(0)
                    placed_ids = [id(m) for m in placed_models]
                    if len(set(placed_ids)) != len(placed_ids):
                        _write({{"ok": False, "error": "Duplicate models detected"}})
                        sys.exit(0)
                    if set(placed_ids) != {{id(m) for m in gpu_models}}:
                        _write({{"ok": False, "error": "Placed models don't match input models"}})
                        sys.exit(0)
                    if not verify_gpu_mem_constraint(result):
                        _write({{"ok": False, "error": "GPU memory constraint violated"}})
                        sys.exit(0)

                    all_kvpr.append(safe_float(calculate_kvcache_pressure(result)))
                    all_times.append(safe_float(exec_time))
                    successful_runs += 1

                if successful_runs == 0:
                    _write({{"ok": False, "error": "All test placements failed"}})
                    sys.exit(0)

                avg_kvpr = float(np.mean(all_kvpr))
                inv_kvpr = 1.0 / avg_kvpr if avg_kvpr != 0 else 0.0
                avg_exec_time = float(np.mean(all_times))
                success_rate = successful_runs / len(test_cases)
                _write({{
                    "ok": True,
                    "max_kvpr": safe_float(inv_kvpr),
                    "execution_time": safe_float(avg_exec_time),
                    "success_rate": safe_float(success_rate),
                    "combined_score": safe_float(inv_kvpr) + safe_float(success_rate),
                }})
            except Exception as exc:
                _write({{"ok": False, "error": str(exc), "traceback": traceback.format_exc()}})
            """
        )
        temp_file.write(runner)

    try:
        process = subprocess.Popen(
            [sys.executable, script_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            stdout_text, stderr_text = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            process.kill()
            process.communicate()
            raise TimeoutError(f"Execution timed out after {timeout_seconds:g} seconds") from exc

        if stderr_text:
            sys.stderr.write(stderr_text)
        if stdout_text:
            sys.stderr.write(stdout_text)

        if os.path.exists(results_path):
            with open(results_path, encoding="utf-8") as fh:
                return json.load(fh)
        if process.returncode != 0:
            err_text = stderr_text.strip()[-2000:] if stderr_text else f"Process exited with code {process.returncode}"
            raise RuntimeError(err_text)
        raise RuntimeError("Prism subprocess finished without writing results")
    finally:
        for path in (script_path, results_path):
            if os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass


class PrismEvaluator(BaseEvaluator):
    description = "Prism Model Placement Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        raw = _run_prism_in_subprocess(artifact_ref, timeout_seconds=EVAL_TIMEOUT_SECONDS)
        if not raw.get("ok"):
            return EvalResult.fail(
                str(raw.get("error") or "Prism evaluation failed"),
                traceback_text=raw.get("traceback"),
                metrics={"max_kvpr": 0.0, "success_rate": 0.0},
            )

        return EvalResult.ok(
            fitness=float(raw["combined_score"]),
            metrics={
                "max_kvpr": float(raw["max_kvpr"]),
                "execution_time": float(raw["execution_time"]),
                "success_rate": float(raw["success_rate"]),
            },
        )


if __name__ == "__main__":
    PrismEvaluator().run()
