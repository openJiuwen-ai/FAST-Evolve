<div align="center">

<img src="https://raw.githubusercontent.com/openJiuwen-ai/FAST-Evolve/main/assets/evotrias-banner.png" alt="EvoTrias" width="500">

[![arXiv](https://img.shields.io/badge/arXiv-2611.15309-B31B1B)](https://arxiv.org/abs/2611.15309)
[![Paper PDF](https://img.shields.io/badge/Paper-PDF-B31B1B)](https://arxiv.org/pdf/2611.15309)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB)](pyproject.toml)
[![License](https://img.shields.io/badge/License-Apache--2.0-7057C2)](../LICENSE)
<a href="https://atomgit.com/openJiuwen/FAST-Evolve"><img src="https://docs.gitcode.com/img/logo-AtomGit-light.png" alt="AtomGit" height="24"></a>

**为编码智能体赋予程序进化能力**

**[🌐 前往官网 →](https://evotrias.github.io/)**

[English](https://github.com/openJiuwen-ai/FAST-Evolve/tree/main/evo_trias) | **中文**

</div>

## 项目定位

**EvoTrias** 是一个面向编码智能体的程序进化插件。只需提供优化任务与评估器，即可驱动现有编码智能体持续生成、评测和筛选候选程序，并在当前最优解的基础上迭代优化。

## 🔥 News

- 2026.11 📄 我们的论文 [《Where Autonomy Belongs: A Separation of Powers for Agentic Program Evolution》](https://arxiv.org/abs/2611.15309) 已在 arXiv 上线。
- 2026.10 🌐 [EvoTrias 官网](https://evotrias.github.io/)正式上线！

## 核心特性

- ⚖️ **三权分治架构**：将程序进化中的治理（govern）、提案（propose）、裁决（judge）三类决策分别交由 Structured Governance、Open Proposal、Protected Judgment 三个平面独立负责。平面之间仅通过类型化契约交互，运行时 hooks 确保权责互不越界。
- 🔌 **插件化接入**：以 skill、MCP 服务和 hooks 的形式部署到工作区，无需改造编码智能体本身，即可为其赋予多方向、跨轮次的进化能力，同时完整保留其在大型代码仓中的自主开发能力。
- 🧭 **证据驱动的策略搜索**：控制器将评测结果提炼为多层级证据，据此自适应地选择父代与 inspiration，搜索随预算推进由广及深。检测到停滞时生成 Meta-guidance 以跳出平台期，有效的单次经验沉淀为 Notes 供后续任务复用。搜索状态由控制器持久化，不占用 agent 上下文。
- 🛡️ **评测隔离**：任务契约公开，评估器私有。权限 hooks 在工具调用层拦截对评估器源码及其他任务结果的访问，候选仅获得归一化的有效性、适应度与指标，确保分数如实反映解的质量。
- 📊 **实时可观测**：每次运行自动启动只读仪表盘，集中展示适应度变化、谱系、活跃任务、Notes 与 Meta-guidance；运行结束后生成结构化结果与 Markdown 总结。

### 支持的编码智能体

| 编码智能体 | 支持状态 | 说明 |
| --- | :---: | --- |
| [Claude Code](https://docs.anthropic.com/en/docs/claude-code) | ✅ 完整支持 | 调度与权限 hooks 完整生效，适用于长时间无人值守运行 |
| [OpenCode](https://opencode.ai) | ✅ 已支持 | 进化主流程完整可用，权限 hooks 适配中 |
| [Codex](https://github.com/openai/codex) | 🗓️ 规划中 | — |
| [JiuwenSwarm](https://gitcode.com/openJiuwen/jiuwenswarm) | ✅ 已支持 | 进化主流程完整可用，需自行启动宿主；权限 hooks 适配中 |

## 相关文档

<!-- 待补充：指向仓内 docs、examples 与 Release 的链接 -->

## 环境要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Linux、macOS 或 Windows |
| Python | ≥ 3.11 |
| 编码智能体 | 支持范围见[支持的编码智能体](#支持的编码智能体) |

## 安装指南

```bash
git clone https://gitcode.com/openJiuwen/FAST-Evolve.git
pip install ./FAST-Evolve/evo_trias
```

执行以下命令检查安装结果，正常情况下将输出 evotrias 版本：

```bash
evotrias --version
```

## Quick Start

本节使用仓库内置的 Circle Packing 基准演示完整的进化流程。该任务要求在单位正方形内放置 26 个互不重叠的圆，使其半径之和最大。

**1. 安装任务依赖**

```bash
pip install -r FAST-Evolve/benchmarks/requirements/math.txt
```

**2. 初始化工作区**

```bash
mkdir my-workspace && cd my-workspace
evotrias setup
```

按照提示选择编码智能体（Claude Code、OpenCode 或 JiuwenSwarm）并完成安装，subagent、skill、MCP 配置与 hooks 将一并安装。

**3. 导入待进化任务**

根据上一步所选的编码智能体，执行下方对应的一条命令：

```bash
# Claude Code
cp -r ../FAST-Evolve/benchmarks/skills/circle-packing .claude/skills/
# OpenCode
cp -r ../FAST-Evolve/benchmarks/skills/circle-packing .opencode/skills/
# JiuwenSwarm（宿主数据目录，默认 ~/.jiuwenswarm）
cp -r ../FAST-Evolve/benchmarks/skills/circle-packing "${JIUWENSWARM_DATA_DIR:-${JIUWENSWARM_HOME:-$HOME}/.jiuwenswarm}/agent/workspace/skills/"
```

任务以 skill 形式提供，需放入上一步所选编码智能体的 skill 目录。

**4. 启动进化**

```bash
evotrias
```

Claude Code 和 OpenCode 由该命令启动。JiuwenSwarm 需自行启动：打开 work 模式会话，并在 Extensions > Connectors 中启用 evotrias。

在启动的会话中，通过 `evolve` skill 提交进化请求：

```text
/evolve evolve circle-packing, 2 initial directions, 2 in parallel, 10 tasks
```

确认运行参数后，EvoTrias 在 `runs/` 下创建运行目录并输出仪表盘地址，随后从多个初始方向并行探索，再围绕当前最优解持续进化，直至任务预算耗尽。运行总结位于 `runs/<run_id>/run_summary.md`。会话结束后如需回看历史运行，可在工作区目录执行 `evotrias dashboard` 独立启动仪表盘。

![EvoTrias 仪表盘展示 Signal Processing 任务的运行情况](https://raw.githubusercontent.com/openJiuwen-ai/FAST-Evolve/main/assets/evotrias-dashboard.png)

*仪表盘示例：Signal Processing 任务的一次运行。*

> [!TIP]
> 如需优化自定义问题，可将其编写为 skill：在 `SKILL.md` 中说明优化目标、候选程序的产出路径及评估器的调用方式，并放入工作区 skill 目录。[`benchmarks/skills/`](../benchmarks/skills/) 下的各基准任务可作为编写参考。

## 📊 实验结果与搜索经验

在[论文](https://arxiv.org/abs/2611.15309)报告的 Math 和 ADRS 基准上，采用 GLM-5.2 的 EvoTrias 在 12 个任务中的 9 个取得了最优平均结果。下图展示了与 OpenEvolve、EvoX、AdaEvolve 以及单智能体和四智能体 CORAL 的对比。

<p align="center">
  <img src="https://raw.githubusercontent.com/openJiuwen-ai/FAST-Evolve/main/assets/evotrias-results.png" alt="GLM-5.2 下 Math 和 ADRS 基准的平均结果" width="70%">
</p>

### Notes：从单次尝试中积累经验

Notes 记录一次尝试中哪些策略有效、哪些无效，以及相应的适用条件。治理层在适应度显著变化或发生失败时请求生成 Notes，并将相关经验提供给后续任务；下图展示了相对父代的变化如何触发正向与负向 Notes。

<p align="center">
  <img src="https://raw.githubusercontent.com/openJiuwen-ai/FAST-Evolve/main/assets/evotrias-notes.png" alt="进化过程中正向与负向 Notes 的触发示例" width="70%">
</p>

### Meta-guidance：在停滞时探索新方向

当搜索停滞时，Meta-guidance 根据搜索历史提出新的探索方向。每个方向具有有限的使用次数，并从当前最优候选出发开展尝试；下图展示了三轮策略引导及其带来的改进。

<p align="center">
  <img src="https://raw.githubusercontent.com/openJiuwen-ai/FAST-Evolve/main/assets/evotrias-meta-guidance.png" alt="搜索停滞时三轮 Meta-guidance 的探索过程" width="70%">
</p>

## ✨ Reference

如果 EvoTrias 对你的研究或工作有所帮助，欢迎引用我们的论文：

```bibtex
@misc{ai2026evotrias,
  title         = {Where Autonomy Belongs: A Separation of Powers for Agentic Program Evolution},
  author        = {Zhengyang Ai and Tong Liu and Jingxian Tang and Xiaobing Du and Tao Xiao and Fengshi Zhang and Zishuo Li and Xiaodong Ai and Pinyan Lu},
  year          = {2026},
  journal       = {arXiv preprint arXiv:2611.15309},
  url           = {https://arxiv.org/abs/2611.15309},
}
```

## License

本项目基于 [Apache License 2.0](../LICENSE) 开源。

本产品仅作为流程编排工具，不包含 AI 模型能力；用户在连接 AI 模型用于特定业务场景时，需自行承担欧盟 AI 法案等相关合规义务。

---

由华为泰勒实验室开发。
