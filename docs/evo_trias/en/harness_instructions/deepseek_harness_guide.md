# DeepSeek Harness Desktop User Guide

This guide walks first-time users through running **EvoTrias** on **DeepSeek Harness Desktop**, from initial environment setup to launching and monitoring an end-to-end evolution run.

> **Architecture Note**: DeepSeek Harness Desktop runs as a single-instance desktop host. EvoTrias installs once as a native **Cordis Bundle** into the global host directory `$DSH_HOME` (default `~/.dsh`) and becomes available across all workspaces opened in Desktop. Evolution artifacts for each project are written under that project's own `runs/<run_id>/` directory, keeping projects isolated.

---

## 1. Prerequisites

Before you begin, make sure you have:

- **Python ≥ 3.11** (a dedicated virtual environment or Conda environment is recommended)
- **DeepSeek Harness Desktop** installed and configured with a working model provider

### 1.1 Install EvoTrias

Clone the repository and install `evotrias` (the example below also installs the dependencies for the built-in `circle-packing` math benchmark):

```bash
git clone https://github.com/openJiuwen-ai/FAST-Evolve.git
pip install ./FAST-Evolve/evo_trias
pip install -r FAST-Evolve/benchmarks/requirements/math.txt
```

Verify the installation:

```bash
evotrias --version
```

### 1.2 Initialize DeepSeek Harness Desktop Once (Required First Step)

If you have just installed **DeepSeek Harness Desktop** and have **never opened it**, initialize its default profile first:

1. Launch **DeepSeek Harness Desktop** and wait for the main window to finish loading (you can configure your model/API settings here as well).
2. On first launch, Desktop automatically creates its default profile manifest at `~/.dsh/profiles/desktop/package.json` (or `$DSH_HOME/profiles/desktop/package.json` if `DSH_HOME` is set).
3. **Quit DeepSeek Harness Desktop** before installing the EvoTrias plugin.

---

## 2. Install the EvoTrias Adapter

In the Python environment where `evotrias` is installed, run the interactive setup from any directory:

```bash
evotrias setup
```

Select **`deepseek`** from the list and confirm (or run `evotrias setup deepseek` directly from the command line).

The installer writes the following files into `$DSH_HOME` (default `~/.dsh`):

- **Framework skills**: `$DSH_HOME/skills/` (`evolve`, `evotrias-init-explore`, `evotrias-task-exec`)
- **Subagent role definitions**: `$DSH_HOME/evotrias/agents/`
- **Cordis Bundle**: `$DSH_HOME/evotrias/plugin/` and `$DSH_HOME/profiles/desktop/node_modules/@local/evotrias-dsh-plugin/` (providing the `evotrias-mcp` server and `evotrias-plugin`)
- **Profile registration**: merges the plugin dependency and bundle entry into `$DSH_HOME/profiles/desktop/package.json` without overwriting existing plugins

After installation completes, **restart DeepSeek Harness Desktop** so the plugin loads. You can inspect its status—or toggle it on and off at any time—on the Desktop **Plugins** page.

> **Python virtual environments**: During `evotrias setup`, the installer automatically records the absolute path of the current Python interpreter into the plugin configuration (used to launch `evotrias-mcp` and the scheduler hooks). If you later remove or switch virtual environments, re-run `evotrias setup` from the new environment to update the binding.
>
> Note: Task evaluator scripts (such as `python evaluator.py` in `circle-packing`) are executed by subagents via Desktop's shell tool, so make sure any task-specific scientific dependencies (e.g., `numpy`, `scipy`) are installed in the Python environment visible to Desktop's shell.

---

## 3. Prepare a Project Workspace and Task Skill

EvoTrias represents each optimization problem as a **Skill** (specifying the objective, candidate file paths, and how to run the evaluator).

Create a project directory (or use an existing repository) and copy the task skill into its skills directory:

```bash
mkdir -p my-evolve-project/.dsh/skills
cp -r FAST-Evolve/benchmarks/skills/circle-packing my-evolve-project/.dsh/skills/
```

Task skills are discovered from either of these locations:

- **Project-scoped (recommended, applies only to this project)**: `<project>/.dsh/skills/<task-name>/` or `<project>/.agents/skills/<task-name>/`
- **Global (shared across all projects)**: `$DSH_HOME/skills/<task-name>/`

> To optimize your own problem, write a custom `SKILL.md` following the examples under [`benchmarks/skills/`](../../../../benchmarks/skills/) and place it in one of the skill directories above.

---

## 4. Launch an Evolution Run

1. Open **DeepSeek Harness Desktop**.
2. Select your target project workspace (e.g., `my-evolve-project`) in the sidebar and start a new session.
3. **Choose an appropriate session permission mode**: background executor subagents cannot open interactive approval dialogs, so select a permission mode in the session UI that allows unattended execution within your desired safety boundary.
4. Trigger evolution using the `/evolve` skill, for example:

```text
/evolve evolve circle-packing, 2 initial directions, 2 in parallel, 10 tasks
```

5. The main orchestrator agent will present the three run parameters for your confirmation:
   - `LINEAGE_ROOT_NUMBER`: number of initial exploration directions (`2` above)
   - `MAX_CONCURRENT_TASKS`: maximum parallel executor subagents (`2` above)
   - `MAX_TOTAL_TASKS`: total task budget (`10` above)
6. Once you confirm, the run begins:
   - The orchestrator initializes the run and prints the embedded **EvoTrias Dashboard** URL.
   - Initial exploration runs first, followed by concurrent background task executors and automatic Meta-guidance whenever search stagnates.
   - You can monitor active subagents and token usage natively in the Desktop **Subagents** sidebar panel.

---

## 5. Monitor Progress and Inspect Results

### 5.1 Live Dashboard

When a run starts, the session prints a banner containing the embedded dashboard URL:

```text
┌─ 🦖 EvoTrias UI
└─ 🖥️  http://127.0.0.1:4000/?run=<run_id>
```

Open this URL in your browser to track fitness curves, lineage trees, active tasks, Notes, and Meta-guidance in real time.

### 5.2 Reopening the Dashboard After a Run

To inspect historical runs after a session has ended, launch the dashboard from **`$DSH_HOME`** (default `~/.dsh`):

```bash
cd ~/.dsh
evotrias dashboard
```

> Because EvoTrias stores its shared state database in `$DSH_HOME/.evotrias/` for DeepSeek Harness Desktop, running `evotrias dashboard` inside an individual project directory will report no workspace found. Always run it from `$DSH_HOME`.

### 5.3 Run Artifacts

All candidate programs, evaluation logs, and final reports are written under `<project>/runs/<run_id>/`, including:

- `my-evolve-project/runs/<run_id>/run_summary.md` (human-readable summary report)
- `my-evolve-project/runs/<run_id>/run_summary.json` (structured summary data)

Each project workspace keeps its own `runs/` directory independently.

---

## 6. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `deepseek` is **grayed out / disabled** in `evotrias setup` | DeepSeek Harness Desktop is not installed, or has **never been opened** (`~/.dsh/profiles/desktop/package.json` is missing or malformed) | Open DeepSeek Harness Desktop once to initialize its profile, quit it, and re-run `evotrias setup` |
| EvoTrias does not appear in **Plugins**, or `/evolve` reports `mcp-client(evotrias): server is disconnected` | Desktop was not restarted, or the Python virtual environment used during `evotrias setup` was removed/moved | Restart Desktop; activate the environment where `evotrias` is installed, re-run `evotrias setup` to refresh the interpreter path, and restart Desktop |
| `evotrias dashboard` reports no workspace when run inside a project directory | The `.evotrias/` state database lives under `$DSH_HOME`, not inside individual project folders | Use the embedded URL printed during the run, or `cd ~/.dsh` (or `$DSH_HOME`) before running `evotrias dashboard` |
| Want to hide EvoTrias during regular non-evolution sessions | The plugin is installed globally for the Desktop instance | Temporarily disable the EvoTrias bundle on the Desktop **Plugins** page and re-enable it when needed |
