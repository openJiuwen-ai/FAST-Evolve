#!/usr/bin/env python
"""EPLB Benchmark Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any

from evotrias.eval_runner import BaseEvaluator, EvalResult

BENCHMARK_DIR = Path(__file__).resolve().parents[1]
WORKLOAD_PATH = os.environ.get("ADRS_EPLB_WORKLOAD", str(BENCHMARK_DIR / "expert-load.json"))
EVAL_TIMEOUT_SECONDS = 360

REBALANCE_INTERVAL = 100
NUM_REPLICAS = 288
NUM_GROUPS = 8
NUM_GPUS = 32
NUM_NODES = 4


def _run_eplb_in_subprocess(program_path: str, workload_path: str, timeout_seconds: float) -> dict[str, Any]:
    program_abs = os.path.abspath(os.fspath(program_path))
    workload_abs = os.path.abspath(os.fspath(workload_path))

    with tempfile.NamedTemporaryFile(mode="w", suffix=".py", encoding="utf-8", delete=False) as temp_file:
        script_path = temp_file.name
        results_path = f"{script_path}.json"
        runner = textwrap.dedent(
            f"""\
            import importlib.util
            import json
            import os
            import sys
            import time
            import traceback
            import torch

            PROGRAM_PATH = {program_abs!r}
            WORKLOAD_PATH = {workload_abs!r}
            RESULTS_PATH = {results_path!r}
            REBALANCE_INTERVAL = {REBALANCE_INTERVAL}
            NUM_REPLICAS = {NUM_REPLICAS}
            NUM_GROUPS = {NUM_GROUPS}
            NUM_GPUS = {NUM_GPUS}
            NUM_NODES = {NUM_NODES}

            sys.stdout = sys.stderr

            def _write(payload):
                with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)

            def load_workloads(path):
                with open(path, encoding="utf-8") as fh:
                    data = json.load(fh)
                total_len = len(data["load_history"])
                workloads = []
                for i in range(0, total_len, REBALANCE_INTERVAL):
                    end = min(i + REBALANCE_INTERVAL, total_len)
                    load = torch.tensor([x["logical_expert_load"] for x in data["load_history"][i:end]]).sum(dim=0)
                    workloads.append(load)
                return workloads

            def simulate_inference(log2phy, logcnt, workload):
                num_layers, num_logical_experts = workload.shape
                total_physical_load = torch.zeros(
                    num_layers, NUM_REPLICAS, dtype=torch.float, device=workload.device
                )
                for layer_id in range(num_layers):
                    for logical_id in range(num_logical_experts):
                        logical_load = workload[layer_id][logical_id].item()
                        if logical_load <= 0:
                            continue
                        num_replicas = int(logcnt[layer_id][logical_id].item())
                        if num_replicas <= 0:
                            continue
                        physical_ids = log2phy[layer_id][logical_id][:num_replicas]
                        total_physical_load[layer_id, physical_ids] += logical_load / num_replicas
                if total_physical_load.sum() == 0:
                    return 0.0, 0.0
                expert_layer_avg = total_physical_load.mean(dim=1).sum().item()
                expert_layer_max = total_physical_load.max(dim=1).values.sum().item()
                balancedness_expert = expert_layer_avg / expert_layer_max if expert_layer_max > 0 else 0.0
                gpu_load = total_physical_load.view(num_layers, NUM_GPUS, -1).sum(dim=2)
                avg_load = gpu_load.mean(dim=1).sum().item()
                max_load = gpu_load.max(dim=1).values.sum().item()
                balancedness_gpu = avg_load / max_load if max_load > 0 else 0.0
                return balancedness_gpu, balancedness_expert

            try:
                workloads = load_workloads(WORKLOAD_PATH)
                sys.path.insert(0, os.path.dirname(PROGRAM_PATH))
                spec = importlib.util.spec_from_file_location("program", PROGRAM_PATH)
                if spec is None or spec.loader is None:
                    _write({{"ok": False, "error": f"Unable to load candidate from {{PROGRAM_PATH}}"}})
                    sys.exit(0)
                program = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(program)
                if not hasattr(program, "rebalance_experts"):
                    _write({{"ok": False, "error": "Missing `rebalance_experts` function"}})
                    sys.exit(0)

                balancedness_scores_gpu = []
                balancedness_scores_expert = []
                times_algorithm = []
                times_inference = []
                for i in range(len(workloads) - 1):
                    start_time = time.perf_counter()
                    phy2log, log2phy, logcnt = program.rebalance_experts(
                        workloads[i], NUM_REPLICAS, NUM_GROUPS, NUM_NODES, NUM_GPUS
                    )
                    end_time_algorithm = time.perf_counter()

                    if phy2log.shape[1] != NUM_REPLICAS:
                        _write({{"ok": False, "error": f"phy2log shape wrong: {{tuple(phy2log.shape)}}"}})
                        sys.exit(0)
                    if not torch.all(logcnt.sum(dim=1) == NUM_REPLICAS):
                        sums = logcnt.sum(dim=1)
                        _write({{"ok": False, "error": f"logcnt sums != {{NUM_REPLICAS}}: {{sums[:5].tolist()}}..."}})
                        sys.exit(0)
                    if (logcnt < 0).any():
                        _write({{"ok": False, "error": "logcnt contains negative values"}})
                        sys.exit(0)
                    unhandled = (workloads[i + 1] > 0) & (logcnt == 0)
                    if unhandled.any():
                        _write({{
                            "ok": False,
                            "error": f"Unhandled load: {{int(unhandled.sum().item())}} experts have load but 0 replicas",
                        }})
                        sys.exit(0)

                    gpu_score, expert_score = simulate_inference(log2phy, logcnt, workloads[i + 1])
                    end_time = time.perf_counter()
                    balancedness_scores_gpu.append(gpu_score)
                    balancedness_scores_expert.append(expert_score)
                    times_algorithm.append(end_time_algorithm - start_time)
                    times_inference.append(end_time - start_time)

                avg_gpu = sum(balancedness_scores_gpu) / len(balancedness_scores_gpu)
                avg_expert = sum(balancedness_scores_expert) / len(balancedness_scores_expert)
                avg_time_alg = sum(times_algorithm) / len(times_algorithm)
                avg_time_inf = sum(times_inference) / len(times_inference)
                speed_score = 0.002 / avg_time_inf
                combined_score = (avg_expert + speed_score) / 2
                _write({{
                    "ok": True,
                    "balancedness_score_gpu": float(avg_gpu),
                    "balancedness_score_expert": float(avg_expert),
                    "times_algorithm": float(avg_time_alg),
                    "times_inference": float(avg_time_inf),
                    "speed_score": float(speed_score),
                    "combined_score": float(combined_score),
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
        raise RuntimeError("EPLB subprocess finished without writing results")
    finally:
        for path in (script_path, results_path):
            if os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass


class EPLBEvaluator(BaseEvaluator):
    description = "EPLB Benchmark Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        if not os.path.exists(WORKLOAD_PATH):
            return EvalResult.fail(
                f"EPLB workload not found: {WORKLOAD_PATH}. Download expert-load.json into the benchmark directory."
            )

        raw = _run_eplb_in_subprocess(artifact_ref, WORKLOAD_PATH, timeout_seconds=EVAL_TIMEOUT_SECONDS)
        if not raw.get("ok"):
            return EvalResult.fail(
                str(raw.get("error") or "EPLB evaluation failed"),
                traceback_text=raw.get("traceback"),
            )

        return EvalResult.ok(
            fitness=float(raw["combined_score"]),
            metrics={
                "balancedness_score_gpu": float(raw["balancedness_score_gpu"]),
                "balancedness_score_expert": float(raw["balancedness_score_expert"]),
                "times_algorithm": float(raw["times_algorithm"]),
                "times_inference": float(raw["times_inference"]),
                "speed_score": float(raw["speed_score"]),
            },
        )


if __name__ == "__main__":
    EPLBEvaluator().run()
