# Python SDK 接口参考

EvoTrias 提供进程内 Python SDK（`evotrias.sdk`），用于将进化控制能力直接嵌入由调用方自行编排调度的工作流中。本文档列出全部公开类型、接口、数据结构、行为约束及使用案例。

EvoTrias Python SDK 在 `<workspace>/.evotrias/` 目录下维护谱系信息与内部状态和日志，支持本地文件系统下的多线程、多进程、多句柄并发读写。调用方进而无需自行搭建进化控制系统。

## 职责边界

- **调用方负责**：
    - 任务调度：任务编号分配、执行调度（并发或串行）、失败重试
    - 产物生成与评估：产物生成与持久化保管、评估器执行
- **SDK 负责**：任务配置管理、父代与灵感（inspiration）选择、尝试记录与候选池维护、同机多进程/多线程写入一致性。


## 调用流程

```text
初始化（一次）
  EvolutionController(workspace).create_run(run_id, config)

多 worker / 重启后加载
  EvolutionController(workspace).open_run(run_id)

单个任务生命周期
  select_context(task_id)
    ─► 生成产物并评测 ─► record_attempt(task_id, attempt_id, EvaluationResult(...))
                          ├─ status == "success"：首次成功即入池，不再接受新尝试
                          └─ status == "failure"：可递增 attempt_id 重试，或放弃
    ─► finish_task(task_id)（无论成功、失败或超时均须显式结束）

查询当前最优
  get_best() ─► Candidate | None
```

## 接口概览

| 接口 | 说明 |
| --- | --- |
| [`EvolutionController(workspace=".")`](#evolutioncontroller) | 绑定已存在的本地工作区目录 |
| [`EvolutionController.create_run(run_id, config)`](#evolutioncontrollercreate_run) | 创建新运行并锁定配置 |
| [`EvolutionController.open_run(run_id)`](#evolutioncontrolleropen_run) | 打开已有运行并恢复配置与状态 |
| [`EvolutionRun.select_context(task_id)`](#evolutionrunselect_context) | 登记任务并一次性选定父代与灵感 |
| [`EvolutionRun.record_attempt(task_id, attempt_id, result)`](#evolutionrunrecord_attempt) | 记录单次评测结果，首次有效成功即入池 |
| [`EvolutionRun.finish_task(task_id)`](#evolutionrunfinish_task) | 显式标记任务结束，推进根阶段屏障 |
| [`EvolutionRun.get_best()`](#evolutionrunget_best) | 查询当前已结束任务中的最优候选 |

---

## 控制入口

### `EvolutionController`

```python
class EvolutionController(workspace: str | os.PathLike[str] = ".")
```

管理单个工作区内的多次进化运行。实例化时解析为绝对路径，**不写入磁盘**；首次 `create_run()` 时按需创建或复用 `<workspace>/.evotrias/`。同一工作区可容纳多个不同 `run_id` 的运行，不同工作区的同名运行彼此隔离。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `workspace` | `str \| os.PathLike[str]` | ✗ | `"."` | 已存在的本地目录路径，不会自动创建 |

**异常**

- `TypeError`：`workspace` 不是 `str` 或 `os.PathLike[str]`。
- `FileNotFoundError`：工作区路径不存在。
- `NotADirectoryError`：工作区路径指向普通文件而非目录。

---

### `EvolutionController.create_run`

```python
EvolutionController.create_run(run_id: str, config: RunConfig) -> EvolutionRun
```

在当前工作区创建新运行并持久化不可变配置快照。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `run_id` | `str` | ✓ | — | 运行标识，须严格匹配 `^[A-Za-z0-9_-][A-Za-z0-9_.-]*$`（不以 `.` 开头、无首尾空白） |
| `config` | [`RunConfig`](#runconfig) | ✓ | — | 顶层运行配置，可按位置或关键字传入 |

**返回值**：绑定到该运行的 `EvolutionRun` 句柄。

**异常**

- `TypeError`：`run_id` 非 `str`、`config` 非 `RunConfig`，或缺少必填参数。
- `ValueError`：`run_id` 不符合命名规则。
- `FileExistsError`：同工作区已存在同 `run_id` 的运行（多进程并发创建同一 `run_id` 时仅一个成功，其余抛此异常）。
- `NotADirectoryError` / `TimeoutError` / `OSError`：`<workspace>/.evotrias` 为普通文件、锁超时或存储失败。

---

### `EvolutionController.open_run`

```python
EvolutionController.open_run(run_id: str) -> EvolutionRun
```

打开当前工作区中已存在的运行，恢复创建时锁定的配置快照与持久化状态。供多进程 worker 加入同一运行，或进程重启后恢复执行与查询。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `run_id` | `str` | ✓ | — | 运行标识，校验规则与 `create_run()` 一致 |

**返回值**：绑定到该运行的 `EvolutionRun` 句柄。

**异常**

- `TypeError` / `ValueError`：`run_id` 类型或格式非法。
- `FileNotFoundError`：运行不存在（不会隐式创建）。
- `TimeoutError` / `OSError`：锁超时或存储失败。

---

### `EvolutionRun.select_context`

```python
EvolutionRun.select_context(task_id: int) -> EvolutionContext
```

登记任务并一次性选定其父代与灵感候选。选定结果持久化缓存，后续用相同 `task_id` 重复调用幂等返回原缓存，不重抽、不重复计入退火进度。

- `1 <= task_id <= lineage_root_number` 为**根任务**，始终返回 `phase="root"`、`parent=None`、`inspirations=()`。
- `lineage_root_number < task_id <= max_total_tasks` 为**进化任务**，须等所有根任务全部调用 `finish_task()` 后方可选取。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | 正整数（拒绝 `bool` 与浮点），范围 `1 <= task_id <= config.max_total_tasks`，允许跳号 |

**返回值**：[`EvolutionContext`](#evolutioncontext)。

**异常**

- `TypeError`：`task_id` 非 `int`（含 `bool`、浮点、字符串）。
- `ValueError`：`task_id <= 0` 或 `task_id > config.max_total_tasks`。
- `RuntimeError`：
  - 进化任务调用时仍有根任务未结束（异常消息列出未结束的根编号与完成计数）；
  - 该任务在未选定上下文前已调用 `finish_task()`。
- `FileNotFoundError` / `TimeoutError` / `OSError`：运行不存在、锁超时或存储失败。

---

### `EvolutionRun.record_attempt`

```python
EvolutionRun.record_attempt(
    task_id: int,
    attempt_id: int,
    result: EvaluationResult,
) -> None
```

记录单次评测尝试。每个任务只支持一次**有效成功尝试**（`result.status == "success"`）。成功尝试被记录后，该任务拒绝一切新尝试。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | 任务编号，正整数，范围 `1 .. max_total_tasks` |
| `attempt_id` | `int` | ✓ | — | 按任务独立编号的正整数，不设重试次数上限，允许跳号或乱序 |
| `result` | [`EvaluationResult`](#evaluationresult) | ✓ | — | 评测结果对象 |

**返回值**：`None`。

**异常**

- `TypeError`：`task_id`/`attempt_id` 非 `int`、`result` 非 `EvaluationResult`，或 `artifact_ref` 等内容在 JSON 落盘时不可序列化。
- `ValueError`：`task_id` 越界或 `attempt_id <= 0`。
- `RuntimeError`：
  - 同一 `(task_id, attempt_id)` 重复记录；
  - 任务已调用 `finish_task()` 结束；
  - 任务已有成功尝试进入候选池；
  - 任务尚未调用 `select_context()`。
- `FileNotFoundError` / `TimeoutError` / `OSError`：运行不存在、锁超时或存储失败。

---

### `EvolutionRun.finish_task`

```python
EvolutionRun.finish_task(task_id: int) -> None
```

显式标记任务结束。

**参数**

| 参数 | 类型 | 必填 | 默认值 | 说明 |
| --- | --- | :---: | --- | --- |
| `task_id` | `int` | ✓ | — | 任务编号，正整数，范围 `1 .. max_total_tasks` |

**返回值**：`None`。

**任务状态矩阵**

| 任务已有成功记录 | 任务已结束 | `record_attempt()` | `finish_task()` |
| :---: | :---: | --- | --- |
| 否 | 否 | 接受记录 | 标记任务结束 |
| 是 | 否 | `RuntimeError` | 标记任务结束 |
| 否 | 是 | `RuntimeError` | 无事发生 |
| 是 | 是 | `RuntimeError` | 无事发生 |

**异常**

- `TypeError` / `ValueError`：`task_id` 非法或超出预算。
- `FileNotFoundError` / `TimeoutError` / `OSError`：运行不存在、锁超时或存储失败。

---

### `EvolutionRun.get_best`

```python
EvolutionRun.get_best() -> Candidate | None
```

只读返回当前**已结束任务**中 `fitness` 最高的候选。无已结束的成功候选时返回 `None`；不同任务平分时，按持久化入池顺序保留最先入池者。

**参数**：无。

**返回值**：[`Candidate`](#candidate) 或 `None`。

**异常**

- `FileNotFoundError` / `TimeoutError` / `OSError`：运行不存在、锁超时或存储失败。

---

## 数据结构

全部 6 个公开数据结构均为冻结数据类（`@dataclass(frozen=True)`）。输入与输出中的嵌套 `dict`/`list` 均做递归深拷贝，修改返回对象中的容器不会影响 SDK 内部状态。

数值校验规则：
- 标为 `int` 的字段严格校验（拒绝 `bool`、浮点、字符串和 `None`）。
- 标为 `float` 的字段接受有限 `int` 或 `float`（拒绝 `bool`、字符串、`None`、`NaN` 和 `±inf`）。

### `RunConfig`

一次运行的顶层不可变配置。调参请使用 `dataclasses.replace` 构造新配置用于新运行。

| 字段 | 类型 | 必填 | 默认值 | 约束与说明 |
| --- | --- | :---: | --- | --- |
| `max_total_tasks` | `int` | ✓ | — | 任务总预算，正整数；同一任务的多次尝试只占 1 个名额 |
| `lineage_root_number` | `int` | ✓ | — | 初始根任务数，须满足 `1 <= lineage_root_number <= max_total_tasks` |
| `parent_selection` | [`ParentSelectionConfig`](#parentselectionconfig) | ✗ | `ParentSelectionConfig()` | 父代选择策略参数 |
| `inspiration` | [`InspirationConfig`](#inspirationconfig) | ✗ | `InspirationConfig()` | 灵感选择策略参数 |

### `ParentSelectionConfig`

两阶段软岛（Soft-Island）父代选择参数：先按谱系潜力与探索赤字选谱系，再在谱系内按排名质量与本地 UCB 选父代。

| 字段 | 类型 | 默认值 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `tau_start` | `float` | `1.5` | `> 0` | 谱系 softmax 初始温度 |
| `tau_end` | `float` | `0.5` | `> 0` | 谱系 softmax 终止温度，随进度指数退火 |
| `c_local_start` | `float` | `1.5` | 与 `c_local_end` 均 `> 0`，或同为 `0` | 谱系内 UCB 初始探索系数；同为 `0` 时关闭探索项 |
| `c_local_end` | `float` | `0.5` | 与 `c_local_start` 均 `> 0`，或同为 `0` | 谱系内 UCB 终止探索系数 |
| `p_exploit` | `float` | `0.7` | `[0, 1]` | 谱系阶段按质量加成贪心选取的概率，否则轮盘抽样 |
| `quality_bonus_strength` | `float` | `0.3` | `>= 0` | 贪心利用分支中的质量加成权重 |
| `elite_rank_fraction` | `float` | `0.15` | `(0, 1]` | 全局排名视为精英的头部比例 |
| `elite_selection_shield` | `float` | `0.6` | `[0, 1]` | 精英候选历史选中次数的折减保护系数 |

### `InspirationConfig`

同谱系局部 Boltzmann 抽样与跨谱系精英迁移参数。

| 字段 | 类型 | 默认值 | 范围 | 说明 |
| --- | --- | --- | --- | --- |
| `inspiration_sample_num` | `int` | `3` | `>= 0` | 每次选取的灵感数量上限，`0` 表示不选 |
| `p_migrate` | `float` | `0.1` | `[0, 1]` | 每个灵感槽位从跨谱系精英迁移的概率 |
| `foreign_elite_num` | `int` | `2` | `>= 1` | 每个非父代谱系进入精英池的头部候选数 |
| `T_start` | `float` | `1.5` | `> 0` | Boltzmann 抽样初始温度 |
| `T_end` | `float` | `0.5` | `> 0` | Boltzmann 抽样终止温度，随进度指数退火 |

### `EvaluationResult`

单次评测结果，传给 `record_attempt()`。

| 字段 | 类型 | 必填 | 默认值 | 约束与说明 |
| --- | --- | :---: | --- | --- |
| `status` | `AttemptStatus` | ✓ | — | `"success"` 或 `"failure"` |
| `fitness` | `float \| None` | ✗ | `None` | 适应度分数，**越大越好**（允许 `0` 和负数）；`status="success"` 时必填有限数值，`failure` 时可选 |
| `artifact_ref` | `Any` | ✗ | `None` | 调用方托管的产物引用（如路径、URI、字典或 `None`），SDK 不做类型/非空校验，原样透传 |
| `metrics` | `dict[str, Any]` | ✗ | `{}` | 评测指标字典，键须为 `str` |
| `summary` | `str` | ✗ | `""` | 评测摘要文本 |
| `extra` | `dict[str, Any]` | ✗ | `{}` | 附加评测字段，键须为 `str` |

### `EvolutionContext`

`select_context(task_id)` 返回的进化上下文。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `task_id` | `int` | 当前任务编号 |
| `phase` | `Phase` | `"root"` 或 `"evolution"` |
| `parent` | [`Candidate`](#candidate) `\| None` | 选定的父代候选；根任务或空候选池进化任务时为 `None` |
| `inspirations` | `tuple[`[`Candidate`](#candidate)`, ...]` | 选定的灵感候选元组，已排除 `parent` 并去重；无参考时为空元组 `()` |

### `Candidate`

候选池中的一个已入池候选，统一用于 `EvolutionContext.parent`、`EvolutionContext.inspirations` 及 `get_best()` 返回值。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `task_id` | `int` | 产出该候选的任务编号 |
| `artifact_ref` | `Any` | 提交时托管的产物引用（原样返回） |
| `fitness` | `float` | 适应度分数 |
| `metrics` | `dict[str, Any]` | 评测指标副本 |

---

## 使用案例

### 1. 通用集成骨架

以下示例去除具体业务逻辑，调用方需自行实现的部分以 `...` 占位并标注职责：

```python
from evotrias.sdk import EvaluationResult, EvolutionController, RunConfig

workspace = ...            # 调用方提供：已存在的工作区目录路径
run_id = ...               # 调用方提供：工作区内唯一的运行标识
max_total_tasks = ...      # 调用方提供：任务总预算（正整数）
lineage_root_number = ...  # 调用方提供：根任务数量（1 <= 根任务数 <= 总预算）

ctrl = EvolutionController(workspace)
config = RunConfig(
    max_total_tasks=max_total_tasks,
    lineage_root_number=lineage_root_number,
)
run = ctrl.create_run(run_id, config)

for task_id in range(1, max_total_tasks + 1):
    # 根任务全部 finish_task 后方可进入进化阶段
    ctx = run.select_context(task_id)

    attempt_id = 1
    while True:
        # 调用方提供：基于 ctx.parent 与 ctx.inspirations 生成产物并持久化存储
        artifact_ref = ...  # 调用方提供：定位产物的任意托管引用

        # 调用方提供：执行评估，产出状态、适应度（越大越好）与可选指标
        status = ...   # "success" 或 "failure"
        fitness = ...  # 成功时必填有限数值；失败时可为 None
        metrics = ...  # 可 JSON 序列化的指标字典，无指标时传 {}

        result = EvaluationResult(
            status=status,
            fitness=fitness,
            artifact_ref=artifact_ref,
            metrics=metrics,
        )
        run.record_attempt(task_id, attempt_id, result)

        # 首次有效成功即入池，之后该任务不再接受新尝试
        if status == "success":
            break

        # 调用方决定是否重试；超时或放弃时跳出循环并结束任务
        should_retry = ...
        if not should_retry:
            break
        attempt_id += 1

    # 无论成功还是放弃重试，均须显式结束任务
    run.finish_task(task_id)

# 运行中或进程重启后均可查询当前最优候选
best = ctrl.open_run(run_id).get_best()
if best is not None:
    # 调用方根据 best.artifact_ref 读取最优产物
    ...
```

### 2. 多进程并发 Worker 接入

在多进程并行调度场景下，协调进程负责 `create_run()` 与分配 `task_id`，各独立 worker 进程通过同一 `workspace` 与 `run_id` 打开运行并安全并发写入：

```python
from evotrias.sdk import EvaluationResult, EvolutionController


def worker_run_task(workspace: str, run_id: str, task_id: int) -> None:
    run = EvolutionController(workspace).open_run(run_id)
    ctx = run.select_context(task_id)

    # 产物生成与评估在 SDK 锁外执行，避免阻塞其他 worker
    artifact_ref, status, fitness, metrics = ...  # 调用方实现

    run.record_attempt(
        task_id,
        1,
        EvaluationResult(status=status, fitness=fitness, artifact_ref=artifact_ref, metrics=metrics),
    )
    run.finish_task(task_id)
```
