#!/usr/bin/env python
"""
VLIW SIMD Kernel Builder Evaluator - Standalone evaluation script.

Evaluates a candidate `KernelBuilder` implementation against the frozen VLIW
SIMD tree-traversal simulator in an isolated subprocess.

Usage:
    python evaluator.py --run-id <run_id> --task-id <task_id> --artifact-ref <artifact_ref> [--out <path>]

Output:
    - Success: prints result JSON path, exit code 0
    - Failure: prints error message, exit code 1
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import time
import traceback
from typing import Any

# Reference cycle thresholds for forest_height=10, rounds=16, batch_size=256.
BASELINE_CYCLES = 147_734
BEST_KNOWN_CYCLES = 1_363
DEFAULT_TIMEOUT_SECONDS = 120

REAL_PARAMS = {
    "forest_height": 10,
    "rounds": 16,
    "batch_size": 256,
    "iterations": 8,
}

TUNE_PARAMS = {
    "forest_height": 10,
    "rounds": 4,
    "batch_size": 64,
    "iterations": 2,
}

# =============================================================================
# Frozen VLIW SIMD Simulator (embedded so the evaluator is self-contained and
# isolated from agent read access by NoEvaluatorAccess)
# =============================================================================

_FROZEN_SIMULATOR_SOURCE = r'''
from copy import copy
from dataclasses import dataclass
from enum import Enum
import random
from typing import Any, Literal

Engine = Literal["alu", "valu", "load", "store", "flow", "debug"]
Instruction = dict[Engine, list[tuple]]


class CoreState(Enum):
    RUNNING = 1
    PAUSED = 2
    STOPPED = 3


@dataclass
class Core:
    id: int
    scratch: list[int]
    trace_buf: list[int]
    pc: int = 0
    state: CoreState = CoreState.RUNNING


@dataclass
class DebugInfo:
    scratch_map: dict[int, tuple[str, int]]


def cdiv(a: int, b: int) -> int:
    return (a + b - 1) // b


SLOT_LIMITS = {
    "alu": 12,
    "valu": 6,
    "load": 2,
    "store": 2,
    "flow": 1,
    "debug": 64,
}

VLEN = 8
N_CORES = 1
SCRATCH_SIZE = 1536


class Machine:
    """Simulator for the custom VLIW SIMD architecture."""

    def __init__(
        self,
        mem_dump: list[int],
        program: list[Instruction],
        debug_info: DebugInfo,
        n_cores: int = 1,
        scratch_size: int = SCRATCH_SIZE,
        value_trace: dict[Any, int] | None = None,
    ):
        self.cores = [
            Core(id=i, scratch=[0] * scratch_size, trace_buf=[]) for i in range(n_cores)
        ]
        self.mem = copy(mem_dump)
        self.program = program
        self.debug_info = debug_info
        self.value_trace = {} if value_trace is None else value_trace
        self.cycle = 0
        self.enable_pause = True
        self.enable_debug = True

    def run(self) -> None:
        for core in self.cores:
            if core.state == CoreState.PAUSED:
                core.state = CoreState.RUNNING
        while any(c.state == CoreState.RUNNING for c in self.cores):
            has_non_debug = False
            for core in self.cores:
                if core.state != CoreState.RUNNING:
                    continue
                if core.pc >= len(self.program):
                    core.state = CoreState.STOPPED
                    continue
                instr = self.program[core.pc]
                core.pc += 1
                self.step(instr, core)
                if any(name != "debug" for name in instr.keys()):
                    has_non_debug = True
            if has_non_debug:
                self.cycle += 1

    def alu(self, core: Core, op: str, dest: int, a1: int, a2: int) -> None:
        v1 = core.scratch[a1]
        v2 = core.scratch[a2]
        if op == "+":
            res = v1 + v2
        elif op == "-":
            res = v1 - v2
        elif op == "*":
            res = v1 * v2
        elif op == "//":
            res = v1 // v2
        elif op == "cdiv":
            res = cdiv(v1, v2)
        elif op == "^":
            res = v1 ^ v2
        elif op == "&":
            res = v1 & v2
        elif op == "|":
            res = v1 | v2
        elif op == "<<":
            res = v1 << v2
        elif op == ">>":
            res = v1 >> v2
        elif op == "%":
            res = v1 % v2
        elif op == "<":
            res = int(v1 < v2)
        elif op == "==":
            res = int(v1 == v2)
        else:
            raise NotImplementedError(f"Unknown alu op {op}")
        self.scratch_write[dest] = res % (2**32)

    def valu(self, core: Core, *slot: Any) -> None:
        op = slot[0]
        if op == "vbroadcast" and len(slot) == 3:
            _, dest, src = slot
            val = core.scratch[src]
            for i in range(VLEN):
                self.scratch_write[dest + i] = val
        elif op == "multiply_add" and len(slot) == 5:
            _, dest, a, b, c = slot
            for i in range(VLEN):
                mul = (core.scratch[a + i] * core.scratch[b + i]) % (2**32)
                self.scratch_write[dest + i] = (mul + core.scratch[c + i]) % (2**32)
        elif len(slot) == 4:
            _, dest, a1, a2 = slot
            for i in range(VLEN):
                self.alu(core, op, dest + i, a1 + i, a2 + i)
        else:
            raise NotImplementedError(f"Unknown valu op {slot}")

    def load(self, core: Core, *slot: Any) -> None:
        op = slot[0]
        if op == "load" and len(slot) == 3:
            _, dest, addr = slot
            self.scratch_write[dest] = self.mem[core.scratch[addr]]
        elif op == "load_offset" and len(slot) == 4:
            _, dest, addr, offset = slot
            self.scratch_write[dest + offset] = self.mem[core.scratch[addr + offset]]
        elif op == "vload" and len(slot) == 3:
            _, dest, addr = slot
            base = core.scratch[addr]
            for vi in range(VLEN):
                self.scratch_write[dest + vi] = self.mem[base + vi]
        elif op == "const" and len(slot) == 3:
            _, dest, val = slot
            self.scratch_write[dest] = val % (2**32)
        else:
            raise NotImplementedError(f"Unknown load op {slot}")

    def store(self, core: Core, *slot: Any) -> None:
        op = slot[0]
        if op == "store" and len(slot) == 3:
            _, addr, src = slot
            self.mem_write[core.scratch[addr]] = core.scratch[src]
        elif op == "vstore" and len(slot) == 3:
            _, addr, src = slot
            base = core.scratch[addr]
            for vi in range(VLEN):
                self.mem_write[base + vi] = core.scratch[src + vi]
        else:
            raise NotImplementedError(f"Unknown store op {slot}")

    def flow(self, core: Core, *slot: Any) -> None:
        op = slot[0]
        if op == "select" and len(slot) == 5:
            _, dest, cond, a, b = slot
            self.scratch_write[dest] = (
                core.scratch[a] if core.scratch[cond] != 0 else core.scratch[b]
            )
        elif op == "add_imm" and len(slot) == 4:
            _, dest, a, imm = slot
            self.scratch_write[dest] = (core.scratch[a] + imm) % (2**32)
        elif op == "vselect" and len(slot) == 5:
            _, dest, cond, a, b = slot
            for vi in range(VLEN):
                self.scratch_write[dest + vi] = (
                    core.scratch[a + vi]
                    if core.scratch[cond + vi] != 0
                    else core.scratch[b + vi]
                )
        elif op == "halt" and len(slot) == 1:
            core.state = CoreState.STOPPED
        elif op == "pause" and len(slot) == 1:
            if self.enable_pause:
                core.state = CoreState.PAUSED
        elif op == "trace_write" and len(slot) == 2:
            _, val = slot
            core.trace_buf.append(core.scratch[val])
        elif op == "cond_jump" and len(slot) == 3:
            _, cond, addr = slot
            if core.scratch[cond] != 0:
                core.pc = addr
        elif op == "cond_jump_rel" and len(slot) == 3:
            _, cond, offset = slot
            if core.scratch[cond] != 0:
                core.pc += offset
        elif op == "jump" and len(slot) == 2:
            _, addr = slot
            core.pc = addr
        elif op == "jump_indirect" and len(slot) == 2:
            _, addr = slot
            core.pc = core.scratch[addr]
        elif op == "coreid" and len(slot) == 2:
            _, dest = slot
            self.scratch_write[dest] = core.id
        else:
            raise NotImplementedError(f"Unknown flow op {slot}")

    def step(self, instr: Instruction, core: Core) -> None:
        engine_fns = {
            "alu": self.alu,
            "valu": self.valu,
            "load": self.load,
            "store": self.store,
            "flow": self.flow,
        }
        self.scratch_write: dict[int, int] = {}
        self.mem_write: dict[int, int] = {}
        for name, slots in instr.items():
            if name == "debug":
                if not self.enable_debug:
                    continue
                for slot in slots:
                    if slot[0] == "compare":
                        loc, key = slot[1], slot[2]
                        ref = self.value_trace[key]
                        res = core.scratch[loc]
                        assert res == ref, f"{res} != {ref} for {key} at pc={core.pc}"
                    elif slot[0] == "vcompare":
                        loc, keys = slot[1], slot[2]
                        ref = [self.value_trace[key] for key in keys]
                        res = core.scratch[loc : loc + VLEN]
                        assert res == ref, f"{res} != {ref} for {keys} at pc={core.pc} loc={loc}"
                continue
            if name not in SLOT_LIMITS:
                raise ValueError(f"Unknown engine: {name}")
            if len(slots) > SLOT_LIMITS[name]:
                raise ValueError(
                    f"Engine {name!r} slot limit exceeded: {len(slots)} > {SLOT_LIMITS[name]}"
                )
            fn = engine_fns[name]
            for slot in slots:
                fn(core, *slot)
        for addr, val in self.scratch_write.items():
            core.scratch[addr] = val
        for addr, val in self.mem_write.items():
            self.mem[addr] = val
        del self.scratch_write
        del self.mem_write


@dataclass
class Tree:
    height: int
    values: list[int]

    @staticmethod
    def generate(height: int) -> "Tree":
        n_nodes = 2 ** (height + 1) - 1
        values = [random.randint(0, 2**30 - 1) for _ in range(n_nodes)]
        return Tree(height, values)


@dataclass
class Input:
    indices: list[int]
    values: list[int]
    rounds: int

    @staticmethod
    def generate(forest: Tree, batch_size: int, rounds: int) -> "Input":
        indices = [0 for _ in range(batch_size)]
        values = [random.randint(0, 2**30 - 1) for _ in range(batch_size)]
        return Input(indices, values, rounds)


HASH_STAGES = [
    ("+", 0x7ED55D16, "+", "<<", 12),
    ("^", 0xC761C23C, "^", ">>", 19),
    ("+", 0x165667B1, "+", "<<", 5),
    ("+", 0xD3A2646C, "^", "<<", 9),
    ("+", 0xFD7046C5, "+", "<<", 3),
    ("^", 0xB55A4F09, "^", ">>", 16),
]


def myhash(a: int) -> int:
    fns = {
        "+": lambda x, y: x + y,
        "^": lambda x, y: x ^ y,
        "<<": lambda x, y: x << y,
        ">>": lambda x, y: x >> y,
    }
    mask = 2**32
    for op1, val1, op2, op3, val3 in HASH_STAGES:
        a = fns[op2](fns[op1](a, val1) % mask, fns[op3](a, val3) % mask) % mask
    return a


def build_mem_image(t: Tree, inp: Input) -> list[int]:
    header = 7
    extra_room = len(t.values) + len(inp.indices) * 2 + VLEN * 2 + 32
    mem = [0] * (header + len(t.values) + len(inp.indices) + len(inp.values) + extra_room)
    forest_values_p = header
    inp_indices_p = forest_values_p + len(t.values)
    inp_values_p = inp_indices_p + len(inp.values)
    extra_room_p = inp_values_p + len(inp.values)

    mem[0] = inp.rounds
    mem[1] = len(t.values)
    mem[2] = len(inp.indices)
    mem[3] = t.height
    mem[4] = forest_values_p
    mem[5] = inp_indices_p
    mem[6] = inp_values_p
    mem[7] = extra_room_p

    mem[header:inp_indices_p] = t.values
    mem[inp_indices_p:inp_values_p] = inp.indices
    mem[inp_values_p : inp_values_p + len(inp.values)] = inp.values
    return mem


def reference_kernel2(mem: list[int]):
    rounds = mem[0]
    n_nodes = mem[1]
    batch_size = mem[2]
    forest_values_p = mem[4]
    inp_indices_p = mem[5]
    inp_values_p = mem[6]
    yield mem
    for _ in range(rounds):
        for i in range(batch_size):
            idx = mem[inp_indices_p + i]
            val = mem[inp_values_p + i]
            node_val = mem[forest_values_p + idx]
            val = myhash(val ^ node_val)
            idx = 2 * idx + (1 if val % 2 == 0 else 2)
            idx = 0 if idx >= n_nodes else idx
            mem[inp_values_p + i] = val
            mem[inp_indices_p + i] = idx
    yield mem
'''


def _run_kernel_in_subprocess(
    program_path: str,
    params: dict[str, int],
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Execute the candidate KernelBuilder in an isolated subprocess."""
    program_abs = os.path.abspath(os.fspath(program_path))
    forest_height = int(params["forest_height"])
    rounds = int(params["rounds"])
    batch_size = int(params["batch_size"])
    iterations = int(params["iterations"])

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".py", encoding="utf-8", delete=False
    ) as temp_file:
        results_path = f"{temp_file.name}.json"
        runner_script = (
            _FROZEN_SIMULATOR_SOURCE
            + "\n"
            + textwrap.dedent(
                f"""\
                import importlib.util
                import json
                import os
                import sys
                import traceback

                PROGRAM_PATH = {program_abs!r}
                RESULTS_PATH = {results_path!r}

                def _write(payload):
                    with open(RESULTS_PATH, "w", encoding="utf-8") as fh:
                        json.dump(payload, fh)

                try:
                    sys.path.insert(0, os.path.dirname(PROGRAM_PATH))
                    spec = importlib.util.spec_from_file_location("candidate_kernel", PROGRAM_PATH)
                    if spec is None or spec.loader is None:
                        _write({{"error": f"Unable to load module from {{PROGRAM_PATH}}"}})
                        sys.exit(0)
                    mod = importlib.util.module_from_spec(spec)
                    spec.loader.exec_module(mod)

                    if not hasattr(mod, "KernelBuilder"):
                        _write({{"error": "KernelBuilder class not found in program"}})
                        sys.exit(0)

                    KernelBuilder = mod.KernelBuilder

                    def do_kernel_test(forest_height, rounds, batch_size):
                        forest = Tree.generate(forest_height)
                        inp = Input.generate(forest, batch_size, rounds)
                        mem = build_mem_image(forest, inp)

                        kb = KernelBuilder()
                        kb.build_kernel(forest.height, len(forest.values), len(inp.indices), rounds)

                        if not hasattr(kb, "instrs") or not isinstance(kb.instrs, list):
                            return 0, False, "KernelBuilder.instrs must be a list of instruction dicts", 0

                        debug_info = kb.debug_info() if hasattr(kb, "debug_info") else DebugInfo(scratch_map={{}})
                        machine = Machine(mem, kb.instrs, debug_info, n_cores=N_CORES)
                        machine.enable_pause = False
                        machine.enable_debug = False
                        machine.run()

                        ref_mem = None
                        for ref_mem in reference_kernel2(list(mem)):
                            pass

                        inp_values_p = ref_mem[6]
                        actual = machine.mem[inp_values_p : inp_values_p + len(inp.values)]
                        expected = ref_mem[inp_values_p : inp_values_p + len(inp.values)]
                        if actual != expected:
                            mismatch_idx = next(
                                (idx for idx, (a, b) in enumerate(zip(actual, expected)) if a != b),
                                -1,
                            )
                            return (
                                machine.cycle,
                                False,
                                f"Incorrect output values (first mismatch at batch index {{mismatch_idx}})",
                                len(kb.instrs),
                            )
                        return machine.cycle, True, "", len(kb.instrs)

                    cycles = 0
                    num_instrs = 0
                    for iteration in range({iterations}):
                        cycles, is_correct, error_msg, num_instrs = do_kernel_test(
                            {forest_height}, {rounds}, {batch_size}
                        )
                        if not is_correct:
                            _write({{
                                "cycles": int(cycles),
                                "num_instrs": int(num_instrs),
                                "is_correct": False,
                                "iterations_passed": iteration,
                                "iterations_total": {iterations},
                                "error_msg": f"Iteration {{iteration}}: {{error_msg}}",
                            }})
                            sys.exit(0)

                    _write({{
                        "cycles": int(cycles),
                        "num_instrs": int(num_instrs),
                        "is_correct": True,
                        "iterations_passed": {iterations},
                        "iterations_total": {iterations},
                        "error_msg": "",
                    }})
                except Exception as exc:
                    _write({{"error": str(exc), "traceback": traceback.format_exc()}})
                """
            )
        )
        temp_file.write(runner_script)
        temp_file_path = temp_file.name

    try:
        process = subprocess.Popen(
            [sys.executable, temp_file_path],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            _, stderr = process.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise TimeoutError(f"Execution timed out after {timeout_seconds} seconds")

        if os.path.exists(results_path):
            with open(results_path, encoding="utf-8") as fh:
                return json.load(fh)

        if process.returncode != 0:
            err_text = stderr.strip()[-2000:] if stderr else f"Process exited with code {process.returncode}"
            raise RuntimeError(err_text)

        raise RuntimeError("Evaluation subprocess finished without writing results")
    finally:
        if os.path.exists(temp_file_path):
            os.unlink(temp_file_path)
        if os.path.exists(results_path):
            os.unlink(results_path)


def evaluate(
    program_path: str,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    mode: str = "full",
) -> dict[str, Any]:
    """Evaluate a candidate kernel program and return metrics."""
    start_time = time.perf_counter()
    params = TUNE_PARAMS if mode == "tune" else REAL_PARAMS

    try:
        raw = _run_kernel_in_subprocess(
            program_path,
            params=params,
            timeout_seconds=timeout_seconds,
        )
        eval_time = time.perf_counter() - start_time

        if "error" in raw:
            result: dict[str, Any] = {
                "cycles": 0,
                "num_instrs": 0,
                "speedup_vs_baseline": 0.0,
                "target_ratio": 0.0,
                "validity": 0.0,
                "eval_time": float(eval_time),
                "combined_score": 0.0,
                "error": str(raw["error"]),
            }
            if raw.get("traceback"):
                result["traceback"] = raw["traceback"]
            return result

        cycles = int(raw.get("cycles", 0))
        num_instrs = int(raw.get("num_instrs", 0))
        is_correct = bool(raw.get("is_correct", False))
        error_msg = str(raw.get("error_msg", ""))

        if not is_correct or cycles <= 0:
            return {
                "cycles": cycles,
                "num_instrs": num_instrs,
                "speedup_vs_baseline": 0.0,
                "target_ratio": 0.0,
                "validity": 0.0,
                "eval_time": float(eval_time),
                "combined_score": 0.0,
                "iterations_passed": int(raw.get("iterations_passed", 0)),
                "iterations_total": int(raw.get("iterations_total", params["iterations"])),
                "error": error_msg or f"Invalid cycle count: {cycles}",
            }

        target_ratio = float(BEST_KNOWN_CYCLES / cycles)
        speedup_vs_baseline = float(BASELINE_CYCLES / cycles)
        combined_score = target_ratio

        return {
            "cycles": cycles,
            "num_instrs": num_instrs,
            "speedup_vs_baseline": speedup_vs_baseline,
            "target_ratio": target_ratio,
            "validity": 1.0,
            "eval_time": float(eval_time),
            "combined_score": combined_score,
            "iterations_passed": int(raw.get("iterations_passed", params["iterations"])),
            "iterations_total": int(raw.get("iterations_total", params["iterations"])),
        }

    except TimeoutError as exc:
        return {
            "cycles": 0,
            "num_instrs": 0,
            "speedup_vs_baseline": 0.0,
            "target_ratio": 0.0,
            "validity": 0.0,
            "eval_time": float(time.perf_counter() - start_time),
            "combined_score": 0.0,
            "timeout": True,
            "error": str(exc),
        }
    except Exception as exc:
        return {
            "cycles": 0,
            "num_instrs": 0,
            "speedup_vs_baseline": 0.0,
            "target_ratio": 0.0,
            "validity": 0.0,
            "eval_time": float(time.perf_counter() - start_time),
            "combined_score": 0.0,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }


# =============================================================================
# Output Formatting
# =============================================================================


def is_successful(result: dict[str, Any]) -> bool:
    """Check if evaluation succeeded."""
    if result.get("traceback"):
        return False
    if result.get("error"):
        return False
    validity = result.get("validity")
    if validity is None or validity < 1.0:
        return False
    return True


def get_error_message(result: dict[str, Any]) -> str:
    """Extract a readable error message from a failed evaluation result."""
    if result.get("traceback"):
        return str(result["traceback"])
    if result.get("error"):
        return str(result["error"])
    validity = result.get("validity")
    if validity is not None and validity < 1.0:
        return f"Validity check failed: validity={validity}"
    return "Unknown evaluation error"


def format_result(result: dict[str, Any], artifact_ref: str) -> dict[str, Any]:
    """Format raw evaluation output into the standard EvoTrias JSON contract."""
    success = is_successful(result)
    status = "success" if success else "failure"
    fitness = float(result.get("combined_score", 0.0)) if success else None

    metric_keys = [
        "validity",
        "eval_time",
        "cycles",
        "num_instrs",
        "speedup_vs_baseline",
        "target_ratio",
        "iterations_passed",
        "iterations_total",
    ]
    metrics = {key: result[key] for key in metric_keys if key in result}
    profile = {key: result[key] for key in ("validity", "eval_time") if key in result}

    exclude_keys = {"combined_score", *metric_keys}
    misc = {key: value for key, value in result.items() if key not in exclude_keys}

    return {
        "status": status,
        "artifact_ref": artifact_ref,
        "fitness": fitness,
        "metrics": metrics,
        "profile": profile,
        "misc": misc,
    }


def save_result(result: dict[str, Any], output_path: str, artifact_ref: str) -> None:
    """Persist formatted evaluation result to JSON."""
    output_dir = os.path.dirname(output_path)
    if output_dir:
        os.makedirs(output_dir, exist_ok=True)

    formatted = format_result(result, artifact_ref)
    with open(output_path, "w", encoding="utf-8") as fh:
        json.dump(formatted, fh, indent=2, ensure_ascii=False)


# =============================================================================
# Main Entry Point
# =============================================================================


def main() -> None:
    parser = argparse.ArgumentParser(description="VLIW SIMD Kernel Builder Evaluator")
    parser.add_argument("--run-id", required=True, help="Run identifier")
    parser.add_argument("--task-id", required=True, help="Task identifier")
    parser.add_argument("--subagent-id", default="", help="Subagent identifier")
    parser.add_argument("--artifact-ref", required=True, help="Program artifact path")
    parser.add_argument("--mode", default="full", help="Evaluation mode (full or tune)")
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="Timeout in seconds",
    )
    parser.add_argument("--out", help="Output JSON file path")

    args = parser.parse_args()
    program_path = args.artifact_ref

    if not os.path.exists(program_path):
        print(f"Program file not found: {program_path}")
        sys.exit(1)

    result = evaluate(program_path, timeout_seconds=args.timeout, mode=args.mode)
    result["run_id"] = args.run_id
    result["task_id"] = args.task_id
    result["subagent_id"] = args.subagent_id
    result["mode"] = args.mode
    result["timestamp"] = time.strftime("%Y-%m-%d %H:%M:%S")

    output_path = args.out or os.path.join(os.path.dirname(program_path), "eval_result.json")
    save_result(result, output_path, program_path)

    if is_successful(result):
        print(output_path)
        sys.exit(0)

    print(get_error_message(result))
    sys.exit(1)


if __name__ == "__main__":
    main()
