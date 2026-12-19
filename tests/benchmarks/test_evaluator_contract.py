# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""Contract tests for benchmark skills under ``benchmarks/skills/``.

Structural checks run across every benchmark skill directory. Strict CLI/JSON
contract checks run automatically for every benchmark that has migrated onto
``evotrias.eval_runner.BaseEvaluator``.
"""

from __future__ import annotations

import importlib.util
import json
import math
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILLS_ROOT = REPO_ROOT / "benchmarks" / "skills"

# Benchmarks migrated to ``BaseEvaluator`` that cannot run an offline
# ``initial_program.py`` smoke test without external services, datasets, GPUs,
# or whose reference ``initial_program.py`` is intentionally a zero-radius stub.
SKIP_INITIAL_SMOKE: set[str] = {
    "circle-packing-rect",
    "cloudcast",
    "eplb",
    "frontier-cs-algo",
    "kernelbench-layernorm",
    "llm-sql",
}

# Optional third-party Python packages required by specific benchmarks' initial_program
# smoke runs (evotrias itself does not install scientific/ML packages by default).
REQUIRED_SMOKE_MODULES: dict[str, tuple[str, ...]] = {
    "circle-packing": ("numpy",),
    "circle-packing-rect": ("numpy",),
    "erdos-min-overlap": ("numpy", "jax", "optax"),
    "first-autocorr-ineq": ("numpy", "jax", "optax"),
    "heilbronn-convex-13": ("numpy", "scipy"),
    "heilbronn-convex-14": ("numpy", "scipy"),
    "heilbronn-triangle": ("numpy",),
    "hexagon-packing-11": ("numpy",),
    "hexagon-packing-12": ("numpy",),
    "matmul": ("numpy", "jax", "optax"),
    "minimizing-max-min-dist-2": ("numpy", "scipy"),
    "minimizing-max-min-dist-3": ("numpy", "scipy"),
    "prism": ("numpy",),
    "second-autocorr-ineq": ("numpy", "jax", "optax"),
    "signal-processing": ("numpy", "scipy"),
    "sums-diffs-finite-sets": ("numpy", "jax"),
    "third-autocorr-ineq": ("numpy", "jax", "optax"),
    "uncertainty-ineq": ("numpy", "sympy", "jax", "optax"),
}

# Extra CLI args required by specific suite benchmarks during missing-artifact tests.
EXTRA_TEST_ARGS: dict[str, list[str]] = {
    "frontier-cs-algo": ["--problem-id", "0"],
}


def _all_skill_dirs() -> list[Path]:
    return sorted(p for p in SKILLS_ROOT.iterdir() if p.is_dir())


def _is_migrated(skill_dir: Path) -> bool:
    evaluator = skill_dir / "scripts" / "evaluator.py"
    if not evaluator.is_file():
        return False
    text = evaluator.read_text(encoding="utf-8", errors="replace")
    return "BaseEvaluator" in text and "evotrias.eval_runner" in text


def _migrated_skill_dirs() -> list[Path]:
    return [d for d in _all_skill_dirs() if _is_migrated(d)]


@pytest.mark.parametrize("skill_dir", _all_skill_dirs(), ids=lambda p: p.name)
def test_skill_directory_structure_and_frontmatter(skill_dir: Path):
    skill_md = skill_dir / "SKILL.md"
    evaluator = skill_dir / "scripts" / "evaluator.py"
    assert skill_md.is_file(), f"Missing SKILL.md in {skill_dir}"
    assert evaluator.is_file(), f"Missing scripts/evaluator.py in {skill_dir}"

    raw = skill_md.read_text(encoding="utf-8")
    parts = raw.split("---", 2)
    assert len(parts) >= 3, f"SKILL.md missing YAML frontmatter in {skill_dir}"
    meta = yaml.safe_load(parts[1])
    assert isinstance(meta, dict), f"Invalid frontmatter in {skill_md}"
    assert meta.get("name") == skill_dir.name, f"Frontmatter name {meta.get('name')!r} != dir {skill_dir.name!r}"
    assert meta.get("description"), f"Missing description in {skill_md}"


def test_all_benchmarks_migrated_to_base_evaluator():
    unmigrated = [d.name for d in _all_skill_dirs() if not _is_migrated(d)]
    assert unmigrated == [], f"Benchmarks not yet migrated to BaseEvaluator: {unmigrated}"


def _migrated_ids() -> list[str]:
    return [p.name for p in _migrated_skill_dirs()]


@pytest.mark.parametrize("skill_dir", _migrated_skill_dirs(), ids=_migrated_ids())
def test_migrated_evaluator_missing_artifact_contract(skill_dir: Path, tmp_path: Path):
    evaluator = skill_dir / "scripts" / "evaluator.py"
    missing = tmp_path / "missing_solution.py"
    out = tmp_path / "eval_result.json"
    extra = EXTRA_TEST_ARGS.get(skill_dir.name, [])

    proc = subprocess.run(
        [
            sys.executable,
            str(evaluator),
            "--run-id",
            "contract_test",
            "--task-id",
            "task_001",
            "--artifact-ref",
            str(missing),
            "--out",
            str(out),
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert proc.returncode == 1, f"{skill_dir.name}: expected exit 1, got {proc.returncode}"
    assert out.is_file(), f"{skill_dir.name}: failure must still write --out JSON"

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "failure"
    assert payload["artifact_ref"] == str(missing)
    assert payload["fitness"] is None
    assert payload["metrics"]["validity"] == 0.0
    assert isinstance(payload["metrics"]["eval_time"], (int, float))
    assert payload["misc"].get("error")
    assert payload["misc"]["run_id"] == "contract_test"
    assert payload["misc"]["task_id"] == "task_001"


@pytest.mark.parametrize(
    "skill_dir",
    [d for d in _migrated_skill_dirs() if d.name not in SKIP_INITIAL_SMOKE],
    ids=[d.name for d in _migrated_skill_dirs() if d.name not in SKIP_INITIAL_SMOKE],
)
def test_migrated_evaluator_initial_program_smoke(skill_dir: Path, tmp_path: Path):
    initial = skill_dir / "initial_program.py"
    if not initial.is_file():
        pytest.skip(f"{skill_dir.name} has no initial_program.py")

    missing_modules = [
        mod for mod in REQUIRED_SMOKE_MODULES.get(skill_dir.name, ()) if importlib.util.find_spec(mod) is None
    ]
    if missing_modules:
        pytest.skip(f"{skill_dir.name} smoke test requires optional package(s): {', '.join(missing_modules)}")

    evaluator = skill_dir / "scripts" / "evaluator.py"
    out = tmp_path / "eval_result.json"
    extra = EXTRA_TEST_ARGS.get(skill_dir.name, [])

    proc = subprocess.run(
        [
            sys.executable,
            str(evaluator),
            "--run-id",
            "contract_smoke",
            "--task-id",
            "task_001",
            "--artifact-ref",
            str(initial),
            "--out",
            str(out),
            *extra,
        ],
        capture_output=True,
        text=True,
        timeout=120,
    )

    assert proc.returncode == 0, f"{skill_dir.name} failed: stdout={proc.stdout!r} stderr={proc.stderr!r}"
    assert proc.stdout.strip() == str(out), f"{skill_dir.name}: stdout must contain only --out path"

    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == "success"
    assert payload["artifact_ref"] == str(initial)
    assert isinstance(payload["fitness"], (int, float)) and math.isfinite(payload["fitness"])
    assert payload["metrics"]["validity"] == 1.0
    assert isinstance(payload["metrics"]["eval_time"], (int, float))
    assert payload["misc"]["run_id"] == "contract_smoke"
    assert payload["misc"]["task_id"] == "task_001"
