---
name: kernel-builder
description: Use when the user wants to solve or evolve the kernel_builder VLIW SIMD tree-traversal instruction-scheduling benchmark.
---

# VLIW SIMD Kernel Builder

Optimize a VLIW SIMD kernel for a binary tree traversal algorithm on a simulated machine by minimizing total execution cycles while matching the reference output on every test case.

You are an expert compiler and systems engineer specializing in VLIW instruction scheduling, SIMD vectorization, and low-level kernel optimization. Your task is to evolve `KernelBuilder.build_kernel(...)` to produce a valid, high-throughput VLIW instruction schedule with the lowest possible cycle count.

## Evaluator

When this benchmark is used by `evotrias-task-executor`, use the standard attempt-local artifact contract:

```text
main_artifact_name = solution.py
artifact_ref = runs/<run_id>/tasks/<task_id>/attempts/<attempt_id>/solution.py
initial_program_reference = <skill_dir>/initial_program.py
```

For each attempt, write the candidate program to that exact `artifact_ref`.
The `attempt_id` comes from the `evotrias-task-executor` workflow (`attempt_001`, `attempt_002`, ...).
The verifier evaluates the attempt-local artifact path directly.

In the commands below, `<skill_dir>` is the directory containing this `SKILL.md`.

**IMPORTANT**: To evaluate a program, run the evaluator script directly:

```bash
python <skill_dir>/scripts/evaluator.py --run-id <run_id> --task-id <task_id> --artifact-ref <artifact_ref> --out runs/<run_id>/tasks/<task_id>/attempts/<attempt_id>/eval_result.json
```

The command arguments:
- `--run-id`: The run identifier (e.g., `kernel_builder_test`)
- `--task-id`: The task identifier (e.g., `task_001`)
- `--artifact-ref`: The attempt-local program file path, normally `runs/<run_id>/tasks/<task_id>/attempts/<attempt_id>/solution.py`
- `--out`: Output JSON file path for the evaluation result

The evaluator will:
1. Load `KernelBuilder` from `artifact_ref` in an isolated subprocess with a bounded timeout (default 120s).
2. Run 8 correctness iterations with random binary trees (`forest_height=10`, `n_nodes=2047`, `batch_size=256`, `rounds=16`) on the frozen VLIW SIMD simulator and compare final output values against the reference kernel.
3. Compute `fitness = 1363 / cycles` (higher is better; `1.0` matches the best-known 1,363-cycle reference, while the naive scalar baseline is 147,734 cycles).
4. Write the standardized result JSON to `--out` and print that path on success (exit code 0), or print the error message on failure (exit code 1).

For the self-evolution workflow, evaluator success means the candidate is valid and the evaluator exits with code 0 / writes `"status": "success"`. The 1,363-cycle reference is a benchmark target, not a pass/fail threshold. If the evaluator succeeds, stop this task attempt and record it through MCP; do not keep editing and rerunning the same attempt just because the fitness could be higher.

Do not run extra shell commands to probe the Python environment. The verifier command above is the only execution command needed by `evotrias-task-executor`.

## Problem Context

### Simulated Machine Architecture

The simulator models a single-core (`N_CORES = 1`) VLIW SIMD machine with 32-bit unsigned modular arithmetic (`mod 2**32`), flat memory `mem: list[int]`, and a scratchpad of `SCRATCH_SIZE = 1536` words (`VLEN = 8`).

Each instruction bundle is a `dict[str, list[tuple]]` mapping engine names to lists of operation slots executed in parallel in one cycle. All slot inputs are read before any scratch or memory writes commit at the end of the cycle.

Slot limits per cycle:
- `alu`: 12 scalar operations
- `valu`: 6 vector operations (each operating on `VLEN = 8` contiguous scratch words)
- `load`: 2 memory reads / constant loads
- `store`: 2 memory writes
- `flow`: 1 control-flow / select operation

Supported operations:
- `alu`: `(op, dest, a1, a2)` where `op` is one of `+`, `-`, `*`, `//`, `cdiv`, `^`, `&`, `|`, `<<`, `>>`, `%`, `<`, `==`
- `valu`:
  - `("vbroadcast", dest, src)` — broadcast scalar scratch word `src` to `dest..dest+7`
  - `("multiply_add", dest, a, b, c)` — lane-wise `(a * b + c) mod 2**32`
  - `(op, dest, a1, a2)` — lane-wise application of any `alu` binary op on 8 lanes
- `load`:
  - `("load", dest, addr)` — `scratch[dest] = mem[scratch[addr]]`
  - `("load_offset", dest, addr, offset)` — `scratch[dest + offset] = mem[scratch[addr + offset]]`
  - `("vload", dest, addr)` — contiguous 8-word load from `mem[scratch[addr] .. scratch[addr] + 7]`
  - `("const", dest, val)` — `scratch[dest] = val % 2**32`
- `store`:
  - `("store", addr, src)` — `mem[scratch[addr]] = scratch[src]`
  - `("vstore", addr, src)` — contiguous 8-word store to `mem[scratch[addr] .. scratch[addr] + 7]`
- `flow`:
  - `("select", dest, cond, a, b)` — scalar ternary select (`a` if `cond != 0` else `b`)
  - `("vselect", dest, cond, a, b)` — 8-lane ternary select
  - `("add_imm", dest, a, imm)` — `(scratch[a] + imm) % 2**32`
  - `("halt",)`, `("pause",)`, `("jump", addr)`, `("cond_jump", cond, addr)`, `("cond_jump_rel", cond, offset)`, `("jump_indirect", addr)`, `("coreid", dest)`, `("trace_write", val)`

### Memory Layout and Algorithm

The initial flat memory header (`mem[0..6]`) stores:
- `mem[0] = rounds`
- `mem[1] = n_nodes`
- `mem[2] = batch_size`
- `mem[3] = forest_height`
- `mem[4] = forest_values_p` (pointer to `n_nodes` tree node values)
- `mem[5] = inp_indices_p` (pointer to `batch_size` initial node indices, starting at 0)
- `mem[6] = inp_values_p` (pointer to `batch_size` initial values)

For `rounds` iterations and each batch element `i` in `0 .. batch_size - 1`:
1. `node_val = mem[forest_values_p + idx]`
2. `val = myhash(val ^ node_val)` (6 hash stages, 32-bit unsigned arithmetic)
3. `idx = 2 * idx + (1 if val % 2 == 0 else 2)`
4. `idx = 0 if idx >= n_nodes else idx`

The 6 hash stages are `(op1, val1, op2, op3, val3)`, each computing `val = op2(op1(val, val1), op3(val, val3))` mod `2**32`:
1. `("+", 0x7ED55D16, "+", "<<", 12)`
2. `("^", 0xC761C23C, "^", ">>", 19)`
3. `("+", 0x165667B1, "+", "<<", 5)`
4. `("+", 0xD3A2646C, "^", "<<", 9)`
5. `("+", 0xFD7046C5, "+", "<<", 3)`
6. `("^", 0xB55A4F09, "^", ">>", 16)`

At completion, `mem[inp_values_p : inp_values_p + batch_size]` must exactly match the reference kernel output.

## Program Interface

Your program must be self-contained (standard library only, no external dependencies required) and define:

```python
class KernelBuilder:
    def __init__(self):
        self.instrs = []
        ...

    def debug_info(self):
        # Return an object with a `scratch_map: dict[int, tuple[str, int]]` attribute
        ...

    def build_kernel(self, forest_height: int, n_nodes: int, batch_size: int, rounds: int):
        # Populate self.instrs with VLIW instruction dicts
        ...
```

`initial_program.py` beside this `SKILL.md` is the starting reference implementation.

## Optimization Guidance

- **Software pipelining and batch interleaving**: Overlap gather loads for one vector group with VALU hashing for other vector groups to saturate both `load` (2/cycle) and `valu` (6/cycle) engines.
- **Top-of-tree caching**: Because every batch element starts at index `0` and wraps back to `0` after `forest_height + 1` rounds, rounds at shallow depths (`0`, `1`, `2`, ...) only access a tiny set of tree nodes that can be preloaded into scratch and selected via `valu`/`vselect` arithmetic instead of scattered `load_offset` gathers.
- **Fused `multiply_add` hash lowering**: Hash stages of the form `(val + c) + (val << k)` equal `val * (1 + 2**k) + c` and can collapse 3 VALU ops into 1 `multiply_add` VALU op.
- **Dependency-aware VLIW list scheduling**: A DAG/list scheduler that tracks true (RAW), anti (WAR), and output (WAW) dependencies and honors `SCRATCH_SIZE = 1536` can pack slots far tighter than greedy in-order bundling.
- **Keep scratch within 1536 words and instruction counts strictly valid** (never exceed per-engine slot limits).
