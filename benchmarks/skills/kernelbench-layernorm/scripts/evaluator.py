#!/usr/bin/env python
"""KernelBench LayerNorm Evaluator - Standardized EvoTrias benchmark evaluator."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from evotrias.eval_runner import BaseEvaluator, EvalResult

EVAL_TIMEOUT_SECONDS = 300


def ensure_run_and_check(evaluator_dir: Path) -> Path:
    """Download run_and_check.py if not present."""
    run_and_check_path = evaluator_dir / "run_and_check.py"
    if not run_and_check_path.exists():
        import urllib.request

        commit = "423217d"
        url = f"https://raw.githubusercontent.com/ScalingIntelligence/KernelBench/{commit}/scripts/run_and_check.py"
        print(f"[INFO] Downloading run_and_check.py from KernelBench (commit {commit})...", file=sys.stderr)
        try:
            urllib.request.urlretrieve(url, run_and_check_path)
            print(f"[INFO] Downloaded to {run_and_check_path}", file=sys.stderr)
        except Exception as exc:
            raise RuntimeError(f"Failed to download run_and_check.py: {exc}") from exc
    return run_and_check_path


class KernelBenchLayerNormEvaluator(BaseEvaluator):
    description = "KernelBench LayerNorm Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        level = int(os.environ.get("KERNELBENCH_LEVEL", "1"))
        problem_id = int(os.environ.get("KERNELBENCH_PROBLEM_ID", "40"))
        eval_mode = os.environ.get("KERNELBENCH_EVAL_MODE", "local")
        gpu = os.environ.get("KERNELBENCH_GPU", "H100")
        num_correct_trials = int(os.environ.get("KERNELBENCH_NUM_CORRECT_TRIALS", "5"))
        num_perf_trials = int(os.environ.get("KERNELBENCH_NUM_PERF_TRIALS", "100"))
        timeout = int(os.environ.get("KERNELBENCH_TIMEOUT", str(EVAL_TIMEOUT_SECONDS)))

        program_content = Path(artifact_ref).read_text(encoding="utf-8")
        is_triton = bool(re.search(r"^(import triton|from triton)", program_content, flags=re.MULTILINE))

        converted_content = program_content
        if "class ModelNew" not in converted_content:
            converted_content = re.sub(
                r"^class Model(?=[(:])", "class ModelNew", converted_content, flags=re.MULTILINE
            )
            converted_content = re.sub(r"super\(Model,\s*self\)", "super()", converted_content)
            converted_content = re.sub(r"super\(Model,\s*cls\)", "super()", converted_content)

        with tempfile.NamedTemporaryFile(mode="w", suffix=".py", encoding="utf-8", delete=False) as tmp_file:
            tmp_file.write(converted_content)
            kernel_src_path = tmp_file.name

        try:
            evaluator_dir = Path(__file__).resolve().parent
            run_and_check_path = ensure_run_and_check(evaluator_dir)
            cmd = [
                sys.executable,
                str(run_and_check_path),
                "ref_origin=kernelbench",
                f"level={level}",
                f"problem_id={problem_id}",
                f"kernel_src_path={kernel_src_path}",
                f"eval_mode={eval_mode}",
                f"gpu={gpu}",
                f"num_correct_trials={num_correct_trials}",
                f"num_perf_trials={num_perf_trials}",
                f"timeout={timeout}",
                "check_kernel=False",
            ]
            if is_triton:
                cmd.append("backend=triton")

            print(f"[INFO] Running evaluation command: {' '.join(cmd)}", file=sys.stderr)
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout,
                    cwd=str(evaluator_dir),
                    env=os.environ.copy(),
                )
            except subprocess.TimeoutExpired:
                return EvalResult.fail(
                    f"Evaluation timed out after {timeout} seconds",
                    misc={"timeout": True, "eval_mode": eval_mode, "gpu": gpu},
                )
        finally:
            try:
                os.unlink(kernel_src_path)
            except OSError:
                pass

        stdout = result.stdout
        stderr = result.stderr
        if result.returncode != 0:
            return EvalResult.fail(
                f"Evaluation subprocess failed (code {result.returncode}): {stderr[:500].strip()}",
                misc={"return_code": result.returncode, "eval_mode": eval_mode, "gpu": gpu},
            )

        speedup_eager: float | None = None
        speedup_compile: float | None = None
        kernel_time: float | None = None
        ref_eager_time: float | None = None

        for line in stdout.splitlines():
            if "Speedup over eager:" in line:
                match = re.search(r"([0-9.]+)x", line)
                if match:
                    speedup_eager = float(match.group(1))
            elif "Speedup over torch.compile:" in line:
                match = re.search(r"([0-9.]+)x", line)
                if match:
                    speedup_compile = float(match.group(1))
            elif "Custom Kernel exec time:" in line:
                match = re.search(r"([0-9.]+) ms", line)
                if match:
                    kernel_time = float(match.group(1))
            elif "PyTorch Reference Eager exec time:" in line:
                match = re.search(r"([0-9.]+) ms", line)
                if match:
                    ref_eager_time = float(match.group(1))

        if speedup_eager is not None and speedup_eager > 0:
            metrics: dict[str, float] = {"speedup_over_eager": speedup_eager}
            if speedup_compile is not None:
                metrics["speedup_over_compile"] = speedup_compile
            if kernel_time is not None:
                metrics["kernel_time_ms"] = kernel_time
            if ref_eager_time is not None:
                metrics["ref_eager_time_ms"] = ref_eager_time
            return EvalResult.ok(
                fitness=float(speedup_eager),
                metrics=metrics,
                misc={"eval_mode": eval_mode, "gpu": gpu},
            )

        stdout_excerpt = stdout[stdout.find("[Eval]") :] if "[Eval]" in stdout else stdout
        if len(stdout_excerpt) > 5000:
            stdout_excerpt = stdout_excerpt[-5000:]
        return EvalResult.fail(
            "Kernel failed correctness check or did not compile",
            misc={"stdout_excerpt": stdout_excerpt, "eval_mode": eval_mode, "gpu": gpu},
        )


if __name__ == "__main__":
    KernelBenchLayerNormEvaluator().run()
