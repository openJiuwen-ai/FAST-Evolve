# FAST-Evolve Benchmarks & Evaluator Standard

**English** | [中文](README.zh.md)

Each benchmark under `benchmarks/skills/<name>/` is packaged as a standalone, harness-neutral skill so users can copy any single benchmark directory into any supported coding agent's skills directory or workspace and run it directly.

## Directory Layout

```text
benchmarks/skills/<kebab-case-name>/
├── SKILL.md                  # [public] Problem spec, artifact contract, and eval command
├── initial_program.<ext>     # [public, optional] Root-task starting reference program
├── assets/                   # [public, optional] Shared helper modules or public data readable by candidates
└── scripts/
    ├── evaluator.py          # [protected] Single evaluation entrypoint
    ├── download_data.py      # [ops, optional] Offline dataset preparation script
    └── _eval/                # [protected, optional] Private simulators, hidden tests, or judge helpers
```

Permission hooks (`NoEvaluatorAccess`) block agents from reading `scripts/evaluator.py` and anything under `scripts/_eval/`, while allowing `SKILL.md`, `initial_program.*`, and `assets/`.

## CLI Contract

Every evaluator exposes the 4 required dynamic arguments:

```bash
python <skill_dir>/scripts/evaluator.py \
  --run-id <run_id> \
  --task-id <task_id> \
  --artifact-ref <artifact_ref> \
  --out <eval_result.json>
```

- Static or problem-coupled settings (such as execution timeout) belong inside the evaluator code, not as standard CLI flags.
- Benchmarks that require extra dynamic inputs (such as multi-problem suites) register them via `BaseEvaluator.add_extra_args(parser)`. Multi-problem suites should name the instance selector `--problem-id`.

## Output JSON & Process Contract

Evaluators always write UTF-8 JSON (with no `NaN`/`Infinity`) to `--out`:

```json
{
  "status": "success",
  "artifact_ref": "runs/r1/tasks/task_001/attempts/attempt_001/solution.py",
  "fitness": 0.9421,
  "metrics": {
    "validity": 1.0,
    "eval_time": 2.34,
    "target_ratio": 0.9421
  },
  "misc": {
    "run_id": "r1",
    "task_id": "task_001",
    "timestamp": "2026-12-13T04:00:00Z"
  }
}
```

- `status`: `"success"` or `"failure"`.
- `fitness`: finite maximization scalar on success; `null` on failure.
- `metrics`: always includes `validity` (`1.0` / `0.0`) and `eval_time` (seconds), plus domain metrics.
- `misc`: includes `run_id`, `task_id`, `timestamp`, and on failure a concise `error` string (plus optional `traceback`).
- `profile`: optional and omitted by default unless a benchmark explicitly supplies extra metadata.
- **Stdout & exit code**: candidate output is redirected to `stderr`. On success, `stdout` prints only the `--out` path and exits `0`. On failure, `--out` is still written and the process prints a short error message and exits `1`.

## Minimal `BaseEvaluator` Template

Python benchmarks inherit from `evotrias.eval_runner.BaseEvaluator` (stdlib-only, installed with `evotrias`):

```python
#!/usr/bin/env python
from evotrias.eval_runner import BaseEvaluator, EvalResult, run_python_candidate


class MyBenchmarkEval(BaseEvaluator):
    description = "My Benchmark Evaluator"

    def evaluate(self, artifact_ref: str) -> EvalResult:
        output = run_python_candidate(artifact_ref, entrypoint="solve", timeout=600)
        err = validate(output)
        if err is not None:
            return EvalResult.fail(err)
        score = compute_score(output)
        return EvalResult.ok(fitness=score, metrics={"raw_score": score})


if __name__ == "__main__":
    MyBenchmarkEval().run()
```

Benchmarks written in other languages or external toolchains do not need `evotrias.eval_runner` as long as they conform to the CLI, JSON, stdout, and exit-code contract above.

## Verification

Run the unit and contract test suites from the repository root:

```bash
uv run pytest tests/evotrias/test_eval_runner.py tests/benchmarks/test_evaluator_contract.py
```
