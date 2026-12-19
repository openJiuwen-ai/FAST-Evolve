#!/usr/bin/env python
"""LLM-SQL Benchmark Evaluator - Standardized EvoTrias benchmark evaluator."""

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
ASSETS_DIR = BENCHMARK_DIR / "assets"
EVAL_TIMEOUT_SECONDS = 360

DATASET_SPECS = [
    ("movies.csv", [["movieinfo", "movietitle", "rottentomatoeslink"]]),
    ("beer.csv", [["beer/beerId", "beer/name"]]),
    ("BIRD.csv", [["PostId", "Body"]]),
    (
        "PDMX.csv",
        [
            ["path", "metadata"],
            ["hasmetadata", "isofficial", "isuserpublisher", "isdraft", "hasannotations", "subsetall"],
        ],
    ),
    ("products.csv", [["product_title", "parent_asin"]]),
]


def _run_llm_sql_in_subprocess(program_path: str, datasets_dir: Path, timeout_seconds: float) -> dict[str, Any]:
    program_abs = os.path.abspath(os.fspath(program_path))
    assets_abs = os.path.abspath(os.fspath(ASSETS_DIR))
    datasets_abs = os.path.abspath(os.fspath(datasets_dir))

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
            from pathlib import Path

            PROGRAM_PATH = {program_abs!r}
            ASSETS_DIR = {assets_abs!r}
            DATASETS_DIR = Path({datasets_abs!r})
            RESULTS_PATH = {results_path!r}
            DATASET_SPECS = {DATASET_SPECS!r}

            sys.stdout = sys.stderr
            sys.path.insert(0, ASSETS_DIR)
            sys.path.insert(0, os.path.dirname(PROGRAM_PATH))

            def _write(payload):
                with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
                    json.dump(payload, fh)

            try:
                import pandas as pd
                from utils import evaluate_df_prefix_hit_cnt

                spec = importlib.util.spec_from_file_location("program", PROGRAM_PATH)
                if spec is None or spec.loader is None:
                    _write({{"ok": False, "error": f"Unable to load candidate from {{PROGRAM_PATH}}"}})
                    sys.exit(0)
                program = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(program)

                if not hasattr(program, "Evolved"):
                    _write({{"ok": False, "error": "Missing Evolved class"}})
                    sys.exit(0)

                hit_rates = []
                total_runtime = 0.0
                for filename, col_merge in DATASET_SPECS:
                    dataset_path = DATASETS_DIR / filename
                    if not dataset_path.exists():
                        _write({{"ok": False, "error": f"Dataset not found: {{dataset_path}}"}})
                        sys.exit(0)

                    master_df = pd.read_csv(dataset_path)
                    total_chars_before = master_df.astype(str).apply(lambda x: x.str.len().sum(), axis=1).sum()
                    original_row_count = len(master_df)

                    st = time.time()
                    reordered, _ = program.Evolved().reorder(
                        master_df,
                        early_stop=100000,
                        distinct_value_threshold=0.7,
                        row_stop=4,
                        col_stop=2,
                        col_merge=col_merge,
                    )
                    runtime = time.time() - st

                    reordered_row_count = len(reordered)
                    if reordered_row_count != original_row_count:
                        diff = reordered_row_count - original_row_count
                        if diff < 0:
                            err = f"Evaluation failed on {{filename}}: row count decreased by {{abs(diff)}} rows."
                        else:
                            err = f"Evaluation failed on {{filename}}: row count increased by {{diff}} rows."
                        _write({{"ok": False, "error": err}})
                        sys.exit(0)

                    total_chars_after = reordered.astype(str).apply(lambda x: x.str.len().sum(), axis=1).sum()
                    if total_chars_after < total_chars_before:
                        char_diff = total_chars_before - total_chars_after
                        pct = (char_diff / total_chars_before * 100) if total_chars_before > 0 else 0.0
                        _write({{"ok": False, "error": f"Evaluation failed on {{filename}}: character count decreased by {{pct:.2f}}%."}})
                        sys.exit(0)

                    results = evaluate_df_prefix_hit_cnt(reordered)
                    hit_rates.append(float(results[1] / 100.0))
                    total_runtime += float(runtime)

                successful_files = len(hit_rates)
                average_hit_rate = sum(hit_rates) / successful_files
                average_runtime = total_runtime / successful_files
                score = 0.95 * average_hit_rate + 0.05 * (12.0 - min(12.0, average_runtime)) / 12.0
                _write({{
                    "ok": True,
                    "combined_score": float(score),
                    "runs_successfully": 1.0,
                    "hit_rates": hit_rates,
                    "total_runtime": float(total_runtime),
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
        raise RuntimeError("LLM-SQL subprocess finished without writing results")
    finally:
        for path in (script_path, results_path):
            if os.path.exists(path):
                try:
                    os.unlink(path)
                except OSError:
                    pass


class LLMSQLEvaluator(BaseEvaluator):
    description = "LLM-SQL Benchmark Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        datasets_dir = Path(os.environ.get("ADRS_LLM_SQL_DATASETS_DIR", str(BENCHMARK_DIR / "datasets")))
        raw = _run_llm_sql_in_subprocess(artifact_ref, datasets_dir, timeout_seconds=EVAL_TIMEOUT_SECONDS)
        if not raw.get("ok"):
            return EvalResult.fail(
                str(raw.get("error") or "LLM-SQL evaluation failed"),
                traceback_text=raw.get("traceback"),
                metrics={"runs_successfully": 0.0},
            )

        return EvalResult.ok(
            fitness=float(raw["combined_score"]),
            metrics={
                "runs_successfully": float(raw["runs_successfully"]),
                "hit_rates": raw["hit_rates"],
                "total_runtime": float(raw["total_runtime"]),
            },
        )


if __name__ == "__main__":
    LLMSQLEvaluator().run()
