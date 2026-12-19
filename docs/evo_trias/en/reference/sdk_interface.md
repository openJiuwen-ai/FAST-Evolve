# Python SDK Reference

EvoTrias provides an in-process Python SDK (`evotrias.sdk`) for embedding evolution control directly into caller-orchestrated workflows. This document lists every public type, interface, data structure, behavioral constraint, and usage example.

EvoTrias Python SDK maintains lineage information, internal state, and logs under `<workspace>/.evotrias/`, supporting concurrent multi-thread, multi-process, and multi-handle reads and writes on a local filesystem so callers do not need to build their own evolution control system.

## Responsibilities

- **Caller owns**:
  - Task scheduling: task ID allocation, execution scheduling (parallel or sequential), and failure retries
  - Artifact generation and evaluation: artifact generation and persistent storage, and evaluator execution
- **SDK owns**: task configuration management, parent and inspiration selection, attempt recording and success-pool maintenance, and same-host multi-process/multi-thread write consistency.

## Call Flow

```text
Initialize (once)
  EvolutionController(workspace).create_run(run_id, config)

Load from multiple workers / after restart
  EvolutionController(workspace).open_run(run_id)

Single-task lifecycle
  select_context(task_id)
    ─► generate artifact & evaluate ─► record_attempt(task_id, attempt_id, EvaluationResult(...))
                                         ├─ status == "success": first success enters pool; further attempts rejected
                                         └─ status == "failure": increment attempt_id to retry, or give up
    ─► finish_task(task_id) (must be called explicitly on success, failure, or timeout)

Query current best
  get_best() ─► Candidate | None
```

## API Overview

| Interface | Description |
| --- | --- |
| [`EvolutionController(workspace=".")`](#evolutioncontroller) | Bind to an existing local workspace directory |
| [`EvolutionController.create_run(run_id, config)`](#evolutioncontrollercreate_run) | Create a new run and lock its configuration |
| [`EvolutionController.open_run(run_id)`](#evolutioncontrolleropen_run) | Open an existing run and restore its configuration and state |
| [`EvolutionRun.select_context(task_id)`](#evolutionrunselect_context) | Register a task and select its parent and inspirations in one step |
| [`EvolutionRun.record_attempt(task_id, attempt_id, result)`](#evolutionrunrecord_attempt) | Record a single evaluation result; the first valid success enters the pool |
| [`EvolutionRun.finish_task(task_id)`](#evolutionrunfinish_task) | Explicitly mark a task finished and advance the root-phase barrier |
| [`EvolutionRun.get_best()`](#evolutionrunget_best) | Query the best candidate among finished tasks |

---

## Entry Points

### `EvolutionController`

```python
class EvolutionController(workspace: str | os.PathLike[str] = ".")
```

Manages multiple evolution runs within a single workspace. Resolves `workspace` to an absolute path on construction **without writing to disk**; `<workspace>/.evotrias/` is created or reused on demand by the first `create_run()`. One workspace can hold multiple runs with distinct `run_id`s, and identically named runs in different workspaces are isolated from each other.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `workspace` | `str \| os.PathLike[str]` | ✗ | `"."` | Path to an existing local directory; not created automatically |

**Raises**

- `TypeError`: `workspace` is neither `str` nor `os.PathLike[str]`.
- `FileNotFoundError`: workspace path does not exist.
- `NotADirectoryError`: workspace path points to a regular file rather than a directory.

---

### `EvolutionController.create_run`

```python
EvolutionController.create_run(run_id: str, config: RunConfig) -> EvolutionRun
```

Creates a new run in the current workspace and persists its immutable configuration snapshot.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `run_id` | `str` | ✓ | — | Run identifier; must strictly match `^[A-Za-z0-9_-][A-Za-z0-9_.-]*$` (cannot start with `.` or contain leading/trailing whitespace) |
| `config` | [`RunConfig`](#runconfig) | ✓ | — | Top-level run configuration; may be passed positionally or by keyword |

**Returns**: an `EvolutionRun` handle bound to the run.

**Raises**

- `TypeError`: `run_id` is not `str`, `config` is not `RunConfig`, or required arguments are missing.
- `ValueError`: `run_id` does not match the naming rule.
- `FileExistsError`: a run with the same `run_id` already exists in this workspace (when multiple processes concurrently create the same `run_id`, only one succeeds and the rest raise this exception).
- `NotADirectoryError` / `TimeoutError` / `OSError`: `<workspace>/.evotrias` is a regular file, lock acquisition timed out, or storage failed.

---

### `EvolutionController.open_run`

```python
EvolutionController.open_run(run_id: str) -> EvolutionRun
```

Opens an existing run in the current workspace, restoring the locked configuration snapshot and persisted state. Used by multi-process workers joining the same run or after a process restart to resume execution and queries.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `run_id` | `str` | ✓ | — | Run identifier; validated with the same rules as `create_run()` |

**Returns**: an `EvolutionRun` handle bound to the run.

**Raises**

- `TypeError` / `ValueError`: invalid `run_id` type or format.
- `FileNotFoundError`: the run does not exist (never created implicitly).
- `TimeoutError` / `OSError`: lock acquisition timed out or storage failed.

---

### `EvolutionRun.select_context`

```python
EvolutionRun.select_context(task_id: int) -> EvolutionContext
```

Registers a task and selects its parent and inspiration candidates in one step. The selected context is persisted and cached; repeated calls with the same `task_id` idempotently return the cached context without resampling or double-counting annealing progress.

- `1 <= task_id <= lineage_root_number` are **root tasks** and always return `phase="root"`, `parent=None`, `inspirations=()`.
- `lineage_root_number < task_id <= max_total_tasks` are **evolution tasks** and can only be selected after every root task has called `finish_task()`.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | Positive integer (rejects `bool` and floats) in `1 <= task_id <= config.max_total_tasks`; gaps allowed |

**Returns**: [`EvolutionContext`](#evolutioncontext).

**Raises**

- `TypeError`: `task_id` is not `int` (including `bool`, floats, strings).
- `ValueError`: `task_id <= 0` or `task_id > config.max_total_tasks`.
- `RuntimeError`:
  - an evolution task is requested while root tasks remain unfinished (the message lists unfinished root IDs and completion counts);
  - `finish_task()` was already called on this task before selecting a context.
- `FileNotFoundError` / `TimeoutError` / `OSError`: run does not exist, lock timed out, or storage failed.

---

### `EvolutionRun.record_attempt`

```python
EvolutionRun.record_attempt(
    task_id: int,
    attempt_id: int,
    result: EvaluationResult,
) -> None
```

Records a single evaluation attempt. Each task supports only one **valid successful attempt** (`result.status == "success"`). Once a successful attempt is recorded, the task rejects all further attempts.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | Task ID, positive integer in `1 .. max_total_tasks` |
| `attempt_id` | `int` | ✓ | — | Per-task positive integer attempt ID; no retry limit; gaps and out-of-order IDs allowed |
| `result` | [`EvaluationResult`](#evaluationresult) | ✓ | — | Evaluation result object |

**Returns**: `None`.

**Raises**

- `TypeError`: `task_id`/`attempt_id` is not `int`, `result` is not `EvaluationResult`, or payload content (such as `artifact_ref`) is not JSON-serializable when writing to disk.
- `ValueError`: `task_id` out of budget or `attempt_id <= 0`.
- `RuntimeError`:
  - duplicate recording for the same `(task_id, attempt_id)`;
  - task has already been finished via `finish_task()`;
  - task already has a successful attempt in the success pool;
  - `select_context()` has not been called for the task yet.
- `FileNotFoundError` / `TimeoutError` / `OSError`: run does not exist, lock timed out, or storage failed.

---

### `EvolutionRun.finish_task`

```python
EvolutionRun.finish_task(task_id: int) -> None
```

Explicitly marks a task as finished.

**Parameters**

| Parameter | Type | Required | Default | Description |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | Task ID, positive integer in `1 .. max_total_tasks` |

**Returns**: `None`.

**Task State Matrix**

| Task Has Recorded Success | Task Finished | `record_attempt()` | `finish_task()` |
| :---: | :---: | --- | --- |
| No | No | Accepts record | Marks task finished |
| Yes | No | `RuntimeError` | Marks task finished |
| No | Yes | `RuntimeError` | No-op |
| Yes | Yes | `RuntimeError` | No-op |

**Raises**

- `TypeError` / `ValueError`: invalid or out-of-budget `task_id`.
- `FileNotFoundError` / `TimeoutError` / `OSError`: run does not exist, lock timed out, or storage failed.

---

### `EvolutionRun.get_best`

```python
EvolutionRun.get_best() -> Candidate | None
```

Read-only lookup returning the candidate with the highest `fitness` among currently **finished tasks**. Returns `None` when no finished task has succeeded; when different tasks tie on fitness, keeps the one that entered the success pool first in persisted order.

**Parameters**: none.

**Returns**: [`Candidate`](#candidate) or `None`.

**Raises**

- `FileNotFoundError` / `TimeoutError` / `OSError`: run does not exist, lock timed out, or storage failed.

---

## Data Structures

All 6 public data structures are frozen dataclasses (`@dataclass(frozen=True)`). Nested `dict`/`list` containers in inputs and outputs are recursively deep-copied so mutating returned containers never affects internal SDK state.

Numeric validation rules:
- Fields typed as `int` are strictly validated (rejecting `bool`, floats, strings, and `None`).
- Fields typed as `float` accept finite `int` or `float` (rejecting `bool`, strings, `None`, `NaN`, and `±inf`).

### `RunConfig`

Immutable top-level configuration for a run. Use `dataclasses.replace` to construct a new configuration for a new run when tuning parameters.

| Field | Type | Required | Default | Constraints & Description |
| --- | --- | :---: | --- | --- |
| `max_total_tasks` | `int` | ✓ | — | Total task budget, positive integer; multiple attempts within one task occupy only 1 slot |
| `lineage_root_number` | `int` | ✓ | — | Initial root task count; must satisfy `1 <= lineage_root_number <= max_total_tasks` |
| `parent_selection` | [`ParentSelectionConfig`](#parentselectionconfig) | ✗ | `ParentSelectionConfig()` | Parent selection policy parameters |
| `inspiration` | [`InspirationConfig`](#inspirationconfig) | ✗ | `InspirationConfig()` | Inspiration selection policy parameters |

### `ParentSelectionConfig`

Two-stage soft-island parent selection parameters: first select a lineage by lineage potential and exploration deficit, then select a parent within that lineage by rank quality and local UCB.

| Field | Type | Default | Range | Description |
| --- | --- | --- | --- | --- |
| `tau_start` | `float` | `1.5` | `> 0` | Initial lineage softmax temperature |
| `tau_end` | `float` | `0.5` | `> 0` | Final lineage softmax temperature, exponentially annealed with progress |
| `c_local_start` | `float` | `1.5` | Both `> 0` with `c_local_end`, or both `0` | Initial in-lineage UCB exploration coefficient; both `0` disables exploration |
| `c_local_end` | `float` | `0.5` | Both `> 0` with `c_local_start`, or both `0` | Final in-lineage UCB exploration coefficient |
| `p_exploit` | `float` | `0.7` | `[0, 1]` | Probability of greedy quality-bonused lineage pick vs. roulette sampling |
| `quality_bonus_strength` | `float` | `0.3` | `>= 0` | Quality bonus weight in the greedy exploit branch |
| `elite_rank_fraction` | `float` | `0.15` | `(0, 1]` | Top fraction of global ranks treated as elites |
| `elite_selection_shield` | `float` | `0.6` | `[0, 1]` | Discount factor protecting elite candidates' historical selection counts |

### `InspirationConfig`

Same-lineage local Boltzmann sampling and cross-lineage elite migration parameters.

| Field | Type | Default | Range | Description |
| --- | --- | --- | --- | --- |
| `inspiration_sample_num` | `int` | `3` | `>= 0` | Maximum number of inspirations selected per task; `0` disables selection |
| `p_migrate` | `float` | `0.1` | `[0, 1]` | Probability per inspiration slot of migrating an elite from another lineage |
| `foreign_elite_num` | `int` | `2` | `>= 1` | Top candidate count per non-parent lineage entering the foreign elite pool |
| `T_start` | `float` | `1.5` | `> 0` | Initial Boltzmann sampling temperature |
| `T_end` | `float` | `0.5` | `> 0` | Final Boltzmann sampling temperature, exponentially annealed with progress |

### `EvaluationResult`

Single evaluation outcome passed to `record_attempt()`.

| Field | Type | Required | Default | Constraints & Description |
| --- | --- | :---: | --- | --- |
| `status` | `AttemptStatus` | ✓ | — | `"success"` or `"failure"` |
| `fitness` | `float \| None` | ✗ | `None` | Fitness score, **higher is better** (`0` and negative values allowed); finite number required when `status="success"`, optional on `"failure"` |
| `artifact_ref` | `Any` | ✗ | `None` | Caller-managed artifact reference (e.g. path, URI, dict, or `None`); no type/non-empty check, passed through verbatim |
| `metrics` | `dict[str, Any]` | ✗ | `{}` | Evaluation metrics dictionary; keys must be `str` |
| `summary` | `str` | ✗ | `""` | Evaluation summary text |
| `extra` | `dict[str, Any]` | ✗ | `{}` | Additional evaluation fields; keys must be `str` |

### `EvolutionContext`

Evolution context returned by `select_context(task_id)`.

| Field | Type | Description |
| --- | --- | --- |
| `task_id` | `int` | Current task ID |
| `phase` | `Phase` | `"root"` or `"evolution"` |
| `parent` | [`Candidate`](#candidate) `\| None` | Selected parent candidate; `None` for root tasks or empty-pool evolution tasks |
| `inspirations` | `tuple[`[`Candidate`](#candidate)`, ...]` | Selected inspiration candidates, excluding `parent` and deduplicated; `()` when none |

### `Candidate`

A candidate stored in the success pool, shared across `EvolutionContext.parent`, `EvolutionContext.inspirations`, and `get_best()`.

| Field | Type | Description |
| --- | --- | --- |
| `task_id` | `int` | Task ID that produced this candidate |
| `artifact_ref` | `Any` | Stored artifact reference (returned verbatim) |
| `fitness` | `float` | Fitness score |
| `metrics` | `dict[str, Any]` | Copy of evaluation metrics |

---

## Usage Examples

### 1. General Integration Skeleton

The following example strips away business-specific logic; caller-supplied parts are marked with `...` and annotated with their responsibilities:

```python
from evotrias.sdk import EvaluationResult, EvolutionController, RunConfig

workspace = ...            # Caller provides: path to an existing workspace directory
run_id = ...               # Caller provides: unique run identifier within the workspace
max_total_tasks = ...      # Caller provides: total task budget (positive int)
lineage_root_number = ...  # Caller provides: root task count (1 <= roots <= budget)

ctrl = EvolutionController(workspace)
config = RunConfig(
    max_total_tasks=max_total_tasks,
    lineage_root_number=lineage_root_number,
)
run = ctrl.create_run(run_id, config)

for task_id in range(1, max_total_tasks + 1):
    # All root tasks must finish_task() before entering the evolution phase
    ctx = run.select_context(task_id)

    attempt_id = 1
    while True:
        # Caller provides: generate an artifact from ctx.parent & ctx.inspirations and store it persistently
        artifact_ref = ...  # Caller provides: any managed reference locating this artifact

        # Caller provides: evaluate the artifact, producing status, fitness (higher is better), and optional metrics
        status = ...   # "success" or "failure"
        fitness = ...  # required finite number on success; may be None on failure
        metrics = ...  # JSON-serializable metrics dict, or {} when none

        result = EvaluationResult(
            status=status,
            fitness=fitness,
            artifact_ref=artifact_ref,
            metrics=metrics,
        )
        run.record_attempt(task_id, attempt_id, result)

        # First valid success enters the pool; no further attempts are accepted for this task
        if status == "success":
            break

        # Caller decides whether to retry; break out and finish the task on timeout or abandonment
        should_retry = ...
        if not should_retry:
            break
        attempt_id += 1

    # Must explicitly finish the task on both success and abandonment
    run.finish_task(task_id)

# Query the current best candidate during a run or after a process restart
best = ctrl.open_run(run_id).get_best()
if best is not None:
    # Caller reads the best artifact via best.artifact_ref
    ...
```

### 2. Multi-Process Parallel Workers

In multi-process parallel scheduling, the coordinator handles `create_run()` and `task_id` assignment, while each independent worker process opens the run with the same `workspace` and `run_id` and writes concurrently:

```python
from evotrias.sdk import EvaluationResult, EvolutionController


def worker_run_task(workspace: str, run_id: str, task_id: int) -> None:
    run = EvolutionController(workspace).open_run(run_id)
    ctx = run.select_context(task_id)

    # Artifact generation and evaluation run outside the SDK lock to avoid blocking other workers
    artifact_ref, status, fitness, metrics = ...  # Caller-implemented

    run.record_attempt(
        task_id,
        1,
        EvaluationResult(status=status, fitness=fitness, artifact_ref=artifact_ref, metrics=metrics),
    )
    run.finish_task(task_id)
```
