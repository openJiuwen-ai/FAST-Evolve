# DeepSeek Harness Desktop 使用指南

本指南面向首次使用 **EvoTrias + DeepSeek Harness Desktop** 的用户，完整介绍从环境准备、安装配置到发起并观测一次自进化任务的操作步骤。

> **架构提示**：DeepSeek Harness Desktop 为单实例桌面应用，EvoTrias 以 **Cordis 插件包（Bundle）** 的形式一次性安装到全局宿主目录 `$DSH_HOME`（默认 `~/.dsh`），对你在 Desktop 中打开的所有项目工作区生效；不同项目的进化产出分别写入各自项目目录下的 `runs/<run_id>/`，互不干扰。

---

## 1. 环境准备

开始前请确认已满足以下条件：

- **Python ≥ 3.11**（建议使用独立的虚拟环境或 Conda 环境）
- **DeepSeek Harness Desktop** 已安装并配置好可用的模型服务

### 1.1 安装 EvoTrias

克隆仓库并安装 `evotrias`（以下以内置的 `circle-packing` 数学基准任务为例，一并安装其任务依赖）：

```bash
git clone https://github.com/openJiuwen-ai/FAST-Evolve.git
pip install ./FAST-Evolve/evo_trias
pip install -r FAST-Evolve/benchmarks/requirements/math.txt
```

验证安装是否成功：

```bash
evotrias --version
```

### 1.2 首次初始化 DeepSeek Harness Desktop（必做前置步骤）

如果刚安装完 **DeepSeek Harness Desktop** 且**从未打开过**，请先完成一次初始化：

1. 启动 **DeepSeek Harness Desktop** 并等待主界面加载完成（可同时完成模型/API 配置）；
2. 此时宿主会自动生成默认桌面 Profile 文件：`~/.dsh/profiles/desktop/package.json`（若自定义了环境变量 `DSH_HOME`，则位于 `$DSH_HOME/profiles/desktop/package.json`）；
3. **建议完全退出 DeepSeek Harness Desktop**，再进行下一步插件安装。

---

## 2. 安装 EvoTrias 适配插件

在已安装 `evotrias` 的 Python 环境中，任意目录执行交互式安装命令：

```bash
evotrias setup
```

在交互式列表中选中 **`deepseek`** 并确认安装（也可在命令行直接执行 `evotrias setup deepseek`）。

安装器会自动向 `$DSH_HOME`（默认 `~/.dsh`）写入以下内容：

- **框架技能**：`$DSH_HOME/skills/`（`evolve`、`evotrias-init-explore`、`evotrias-task-exec`）
- **子 Agent 角色定义**：`$DSH_HOME/evotrias/agents/`
- **Cordis 插件包**：`$DSH_HOME/evotrias/plugin/` 及 `$DSH_HOME/profiles/desktop/node_modules/@local/evotrias-dsh-plugin/`（包含 `evotrias-mcp` 控制面与 `evotrias-plugin` 宿主插件）
- **Profile 注册**：向 `$DSH_HOME/profiles/desktop/package.json` 增量合并插件依赖与 Bundle 声明

安装完成后，**重新启动 DeepSeek Harness Desktop** 使插件生效。你可以在 Desktop 的 **Plugins** 页面看到 EvoTrias 插件及其运行状态，平时不使用进化功能时也可在此一键停用。

> **关于 Python 虚拟环境**：执行 `evotrias setup` 时，安装器会自动将当前运行 setup 的 Python 解释器绝对路径写入插件配置（用于拉起 `evotrias-mcp` 与调度 Hooks），后续若删除或切换了虚拟环境，只需在新环境中重新执行一次 `evotrias setup` 即可更新绑定。
>
> 注意：题目技能自身的评估脚本（例如 `circle-packing` 的 `python evaluator.py`）由子 Agent 在 Desktop 终端环境中执行，请确保该题目所需的科学计算依赖（如 `numpy`、`scipy`）在 Desktop 终端可用的 Python 环境中已安装。

---

## 3. 准备项目工作区与题目技能

EvoTrias 以 **Skill** 的形式接入具体优化题目（定义优化目标、候选代码路径与评估方式）。

创建一个项目工作区（或直接使用已有项目目录），并将题目技能复制到项目目录或全局技能目录中：

```bash
mkdir -p my-evolve-project/.dsh/skills
cp -r FAST-Evolve/benchmarks/skills/circle-packing my-evolve-project/.dsh/skills/
```

题目技能支持放在以下任一位置：

- **项目级（推荐，仅对当前项目生效）**：`<项目目录>/.dsh/skills/<题目名>/` 或 `<项目目录>/.agents/skills/<题目名>/`
- **全局级（所有项目共享）**：`$DSH_HOME/skills/<题目名>/`

> 如需优化自定义问题，可参考仓库中 [`benchmarks/skills/`](../../../../benchmarks/skills/) 下的示例编写你自己的 `SKILL.md` 并放入上述技能目录。

---

## 4. 启动并运行一次进化任务

1. 打开 **DeepSeek Harness Desktop**；
2. 在侧边栏选择你的目标项目工作区（例如上一步创建的 `my-evolve-project`），新建一个对话会话；
3. **选择会话权限模式**：进化过程中后台子 Agent 无法弹出交互式审批窗口，请按任务安全边界，在该会话的界面中选择合适的自动执行/权限模式；
4. 在输入框中通过 `/evolve` 发起进化任务，例如：

```text
/evolve evolve circle-packing, 2 initial directions, 2 in parallel, 10 tasks
```

5. 主 Agent 会先向你展示提取到的三个运行参数并请求确认：
   - `LINEAGE_ROOT_NUMBER`：初始探索方向数（上例为 `2`）
   - `MAX_CONCURRENT_TASKS`：最大并发执行子 Agent 数（上例为 `2`）
   - `MAX_TOTAL_TASKS`：总任务预算上限（上例为 `10`）
6. 你回复确认后，进化正式启动：
   - 编排器会创建运行记录并在对话中打印嵌入式 **EvoTrias Dashboard** 链接；
   - 先同步生成初始探索方向，随后按预算与并发度在后台派发多个任务执行子 Agent，并在搜索停滞时自动触发 Meta-guidance；
   - 你可以在 Desktop 侧边栏的 **Subagents** 面板实时查看各个子 Agent 的执行状态与 Token 消耗。

---

## 5. 观测进度与查看产物

### 5.1 实时 Dashboard

任务启动后，对话界面会打印如下格式的嵌入式仪表盘地址：

```text
┌─ 🦖 EvoTrias UI
└─ 🖥️  http://127.0.0.1:4000/?run=<run_id>
```

在浏览器中打开该链接即可实时查看适应度曲线、谱系演进、在途任务、Notes 与 Meta-guidance。

### 5.2 离线重开历史 Dashboard

进化会话结束后，如需再次打开 Dashboard 浏览历史运行记录，请在 **`$DSH_HOME` 目录**（默认 `~/.dsh`）下执行：

```bash
cd ~/.dsh
evotrias dashboard
```

> 由于 DeepSeek Harness 下 EvoTrias 的运行状态库集中存放在 `$DSH_HOME/.evotrias/`，直接在某个项目目录执行 `evotrias dashboard` 会提示找不到工作区状态，请务必在 `$DSH_HOME` 目录下执行。

### 5.3 本地产物目录

每次运行的所有候选代码、评估记录与最终总结报告都会写入对应项目工作区下的 `runs/<run_id>/` 目录，例如：

- `my-evolve-project/runs/<run_id>/run_summary.md`（可读性总结报告）
- `my-evolve-project/runs/<run_id>/run_summary.json`（结构化汇总数据）

不同项目工作区的运行产物彼此独立，不会互相覆盖。

---

## 6. 常见问题排查

| 现象 | 原因 | 解决方法 |
| --- | --- | --- |
| `evotrias setup` 界面中 `deepseek` 选项呈**灰色不可选** | 未安装 DeepSeek Harness Desktop，或安装后**从未打开过**（`~/.dsh/profiles/desktop/package.json` 尚未生成或内容损坏） | 打开一次 DeepSeek Harness Desktop 等待初始化完成，退出后重新运行 `evotrias setup` |
| Desktop 启动后在 **Plugins** 中未看到 EvoTrias，或 `/evolve` 报错 `mcp-client(evotrias): server is disconnected` | 未重启 Desktop，或当初执行 `evotrias setup` 的 Python 虚拟环境已被删除/移动 | 重启 Desktop；确认已激活装有 `evotrias` 的环境后重新运行 `evotrias setup` 更新绑定的 Python 路径，再重启 Desktop |
| 在项目目录执行 `evotrias dashboard` 报错找不到状态库 | DeepSeek Harness 的 `.evotrias/` 状态库位于 `$DSH_HOME` 而非单个项目目录 | 运行期直接使用对话中打印的嵌入式 URL；事后查看请先 `cd ~/.dsh`（或 `$DSH_HOME`）再运行 `evotrias dashboard` |
| 日常非进化项目不想加载 EvoTrias 插件 | 插件为全局实例级生效 | 在 Desktop 的 **Plugins** 页面临时停用 EvoTrias 插件，需要进化时再一键重新启用 |
