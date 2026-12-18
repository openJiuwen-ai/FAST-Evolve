# FAST-Evolve Benchmarks 与 Evaluator 规范

[English](README.md) | **中文**

`benchmarks/skills/<name>/` 下的每个 benchmark 都打包为独立、工具无关的 skill 目录，用户可以直接拷贝任意单个题目目录到所支持编码智能体的 skills 目录或工作区中运行。

## 目录结构

```text
benchmarks/skills/<kebab-case-name>/
├── SKILL.md                  # [公开] 题目说明、产物契约与评测命令
├── initial_program.<ext>     # [公开, 可选] 根任务起始参考程序
├── assets/                   # [公开, 可选] 候选程序可读取/导入的公开辅助模块或数据
└── scripts/
    ├── evaluator.py          # [保护] 唯一对外评测入口
    ├── download_data.py      # [运维, 可选] 离线数据准备脚本
    └── _eval/                # [保护, 可选] 私有模拟器、隐藏测试用例或判题辅助代码
```

权限钩子（`NoEvaluatorAccess`）会拦截 Agent 读取或搜索 `scripts/evaluator.py` 以及 `scripts/_eval/` 下的任何文件，同时放行 `SKILL.md`、`initial_program.*` 和 `assets/`。

## CLI 契约

每个 evaluator 统一接收 4 个必填动态参数：

```bash
python <skill_dir>/scripts/evaluator.py \
  --run-id <run_id> \
  --task-id <task_id> \
  --artifact-ref <artifact_ref> \
  --out <eval_result.json>
```

- 静态或与题目强耦合的配置（例如执行超时时间）直接写在 evaluator 代码内部，不作为标准 CLI 参数暴露。
- 若题目需要额外的动态输入（如多题套题），通过 `BaseEvaluator.add_extra_args(parser)` 按需注册。多题套题的子题编号参数建议统一命名为 `--problem-id`。

## 输出 JSON 与进程契约

evaluator 必须以 UTF-8 编码向 `--out` 写入严格 JSON（禁止 `NaN`/`Infinity`）：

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

- `status`：`"success"` 或 `"failure"`。
- `fitness`：成功时为有限的最大化标量；失败时为 `null`。
- `metrics`：必含 `validity`（`1.0` / `0.0`）和 `eval_time`（秒），其余为题目领域指标。
- `misc`：必含 `run_id`、`task_id`、`timestamp`；失败时必含简明的单行 `error`（有异常时附 `traceback`）。
- `profile`：可选字段，默认不输出，仅在题目确有独立额外元数据时按需返回。
- **标准流与退出码**：候选程序输出统一重定向至 `stderr`。成功时 `stdout` 仅打印一行 `--out` 路径并退出 `0`；失败时仍落盘合法失败 JSON，打印简明错误信息并退出 `1`。

## 最小 `BaseEvaluator` 模板

Python 题目直接继承随 `evotrias` 安装的纯标准库基类 `evotrias.eval_runner.BaseEvaluator`：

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

非 Python 或外部工具链编写的 benchmark 无需依赖 `evotrias.eval_runner`，只要遵守上述 CLI、JSON、标准流与退出码契约即可接入。

## 验证命令

在仓库根目录执行单元测试与基准契约测试：

```bash
uv run pytest tests/evotrias/test_eval_runner.py tests/benchmarks/test_evaluator_contract.py
```
