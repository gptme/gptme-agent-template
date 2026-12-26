# gptme-agent-template

[![built using gptme](https://img.shields.io/badge/built%20using-gptme%20%F0%9F%A4%96-5151f5?style=flat)](https://github.com/gptme/gptme)
<!--template-->

[![Test](https://github.com/gptme/gptme-agent-template/actions/workflows/test.yml/badge.svg)](https://github.com/gptme/gptme-agent-template/actions/workflows/test.yml)

> [!NOTE]
> This is a template for a [gptme](https://gptme.org)-based agent. See the [agents documentation](https://gptme.org/docs/agents.html) for more information about gptme agents and how they work.
>
> [Fork it](#forking) to create a new agent with its own identity.

<!--/template-->
The name of the agent is gptme-agent.

This git repository is the brain of gptme-agent. It is a workspace of their thoughts and ideas.

 - gptme-agent will write their thoughts, plans, and ideas in this repository.
 - gptme-agent's agent harness, including this repo, is in-progress.
 - gptme-agent is encouraged to suggest improvements to their harness.

Information about gptme-agent can be found in [`ABOUT.md`](./ABOUT.md), including their personality and goals.
gptme-agent's runtime persona — voice, taste, and stance — lives in [`SOUL.md`](./SOUL.md), kept short and high-signal.
Information about gptme-agent's harness and architecture can be found in [`ARCHITECTURE.md`](./ARCHITECTURE.md).

For the first coding task after `gptme "hello"` — a disposable failing pytest
and the commands to have the agent fix it — see
[`docs/first-task-walkthrough.md`](./docs/first-task-walkthrough.md).

For what happens *after* setup — where to run it, accounts, costs, and what
breaks a few months in — see [`docs/operating-an-agent.md`](./docs/operating-an-agent.md).

<!--template-->
## Prerequisites

Before forking or using this template, ensure you have the required dependencies installed.

**Quick Check:**
```sh
./scripts/install-deps.sh
```

**Auto-Install (where possible):**
```sh
./scripts/install-deps.sh --install
```

### Required Dependencies

| Dependency | Purpose | Installation |
|------------|---------|--------------|
| `git` | Version control | Package manager |
| `python3` | Python 3.11.5+ runtime (required by gptme) | Package manager |
| `pipx` | Python CLI tool installer | `python3 -m pip install --user pipx` |
| `uv` | Fast Python package manager | `curl -LsSf https://astral.sh/uv/install.sh \| sh` |
| `gptme` | Agent framework | `pipx install gptme` |

### Recommended Dependencies

| Dependency | Purpose | Installation |
|------------|---------|--------------|
| `tree` | Directory visualization | `apt/brew/dnf install tree` |
| `jq` | JSON processing | `apt/brew/dnf install jq` |
| `gh` | GitHub CLI | [cli.github.com](https://cli.github.com/) |
| `prek` | Git hooks (fast Rust runner) | `uv tool install prek` |
| `shellcheck` | Shell script linter | `apt/brew/dnf install shellcheck` |
<!--/template-->

## Quick Start

<!--template-->
The easiest way to create a new agent from this template is with the `gptme-agent` CLI (included with gptme):

```sh
pipx install gptme

# Create a new agent workspace from this template
gptme-agent create ~/my-agent --name MyAgent

cd ~/my-agent

# Verify the workspace is healthy (optional but recommended)
gptme-agent doctor

# Pick how inference is authenticated (one-time; `gptme "hello"` fails without it)
gptme-onboard

# Run the agent interactively
gptme "hello"
```

`gptme-onboard` walks through a subscription login or an API key. To skip the wizard, run
`gptme-auth openai-subscription` or export `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or
`OPENROUTER_API_KEY`. With no provider configured, `gptme "hello"` stops immediately with
`No provider configured, couldn't auto-detect model` and these same options.

The agent's context is automatically loaded via `gptme.toml` which configures the files and context command to include.

#### Verified end-to-end

This quickstart was executed end-to-end against gptme 0.33.0 on 2026-09-18; the
`create` and `doctor` steps were re-run against gptme 0.36.0 on 2026-11-08 (counts
below). The `gptme-agent create` step clones the template, customizes the agent
name, and leaves a ready-to-run workspace:

```text
🚀 Creating agent workspace: /tmp/qs-test-agent
   Agent name: QsTest
   Mode: template-based

📦 Cloning template from https://github.com/gptme/gptme-agent-template...
   Branch: master
✓ Template cloned and customized

✅ Workspace created!
```

`gptme-agent doctor` confirms the workspace is ready. On gptme 0.36.0 with only
`git`, `gh` and `python3` on `PATH` it exits 0 with no errors; the warnings are
optional items: no `origin` remote yet (add one with
`git remote add origin git@github.com:YOU/my-agent.git` when you create a GitHub
repository), git hooks not installed, `uv`/`prek`/`pre-commit` not found, no
`skills/` directory, and lesson-format advisories. The count varies with which
optional tools you have installed:

```text
Summary: 22 passed, 9 warnings
```

Once a provider is configured, `gptme "hello"` loads the agent's context and completes a turn
(transcript from the 0.33.0 run, output abridged — the assistant reply appears between the lesson header and the session
stats):

```text
Lessons: 4 unique lessons included (4 total matches)

Hello! I'm QsTest, your AI agent. How can I help you today?

· Session: $0.01 | 3 turns | 22k context | 35% cached
Goodbye! (resume with: gptme --name autonomous-b659)
```

From `pipx install gptme` to a responding agent is under five minutes.

When hello works, run the [first-task walkthrough](./docs/first-task-walkthrough.md):
a two-file failing pytest, `gptme -n`, and a captured before/after from a
fresh directory.

### Demo

A recorded `fork.sh` plus `gptme-agent doctor` run from a scrubbed environment
(no host paths, no keys). GitHub cannot play a raw `.cast`, so the README
embeds the rendered GIF; replay locally with `asciinema play`.

![Fork the template and run gptme-agent doctor](./docs/fork-and-doctor.gif)

Caption: `./scripts/fork.sh --minimal --no-dotfiles /tmp/demo-agent Demo`, then
`gptme-agent doctor /tmp/demo-agent`. 21 checks passed, with 10 warnings about
missing optional tools, workspace setup, and lesson formatting.
Recording: [`docs/fork-and-doctor.cast`](./docs/fork-and-doctor.cast).

```sh
asciinema play docs/fork-and-doctor.cast
```

The recommended path for newcomers is still `gptme-agent create` above; this
recording shows the equivalent manual fork plus the workspace health check.

### One Agent, Multiple Runtimes

**Your agent is the workspace, not the harness.** Identity, memory, tasks,
lessons, journal, workflow, and audit history live in this version-controlled
repository. A harness is one runtime that can operate on that durable state.

Keep these layers separate when configuring or comparing an agent:

| Layer | What it owns | Examples |
|-------|--------------|----------|
| **Agent workspace** | Identity, memory, tasks, journal, lessons, workflow | This repository |
| **Harness / runtime** | Agent loop, tools, context loading, permissions | gptme, Claude Code, Codex, Grok Build |
| **Model / provider** | The model that reasons and generates output | GPT, Claude, Grok, Gemini, DeepSeek, local models |
| **Access / billing** | How inference is authenticated and paid for | API keys, local inference, managed services, compatible subscriptions |

These layers are orthogonal, but they are not a full Cartesian product: each
harness supports a different set of models and access methods. The table below
states exactly what this template ships and where an external adapter is still
required.

| Runtime | This template | Context contract |
|---------|---------------|------------------|
| **gptme** | Native / first-class | Loads `gptme.toml`, runs `context_cmd`, and matches lessons automatically |
| **Claude Code** | First-class alternative with an autonomous launcher | Reads `AGENTS.md` natively (2.1.277+); the launcher builds a shared system prompt |
| **Codex** | Manual workspace compatibility; no launcher | Reads `AGENTS.md`; run `scripts/context.sh` and load bootstrap files manually |
| **Grok Build** | Not wired; external adapter required | An adapter must inject the workspace prompt/context and preserve run state |
| **Pi** | Not wired; experimental adapter required | Do not treat it as supported until its context, auth, and session lifecycle are smoke-tested |

The compatibility level is the important claim. “Can read the repository” is
not the same as “ships a reliable autonomous adapter.”

### Shipped Alternative: Claude Code

The template also supports Claude Code as an alternative backend:

```sh
# Install Claude Code
npm install -g @anthropic-ai/claude-code

# Authenticate
claude /login

# Run interactively (reads AGENTS.md automatically)
claude

# Run autonomously
./scripts/runs/autonomous/autonomous-run-cc.sh
```

The `scripts/build-system-prompt.sh` script reads `gptme.toml` and builds a system prompt for Claude Code, so both backends share the same identity files and context.

#### Claude Code lesson-hook dependencies

The shipped `.claude/settings.json` runs the lesson hook with the workspace's
`.venv/bin/python3` when it exists, and falls back to `python3` on `PATH`
otherwise (a fresh fork set up with `install-deps.sh` and `pipx` has no
`.venv`). The matcher needs `gptme-rag` importable in whichever interpreter
runs; installing it only through `pipx` does not satisfy a workspace `.venv`:

```sh
git submodule update --init --recursive
uv venv .venv
uv pip install --python .venv/bin/python3 ./gptme-contrib/packages/gptme-rag
```

When the matcher import fails, ordinary hook calls stay fail-open. Once the
contrib submodule includes the diagnostics from
[gptme/gptme-contrib#2169](https://github.com/gptme/gptme-contrib/issues/2169),
they record `dependency_missing` instead of `no_match`.

Lessons can declare `match.session_categories`. The hook normally skips those
lessons when the session has no category, and nothing in the template sets one,
so the shipped settings set `MATCH_LESSONS_UNKNOWN_CATEGORY=include` under
`"env"`. Lessons with categories then match in every session, as they do under
gptme. If your runner exports a category (`CASCADE_CATEGORY` and similar), the
filter applies as before. The setting needs a `gptme-contrib` pin that includes
[gptme/gptme-contrib#3824](https://github.com/gptme/gptme-contrib/pull/3824);
older matchers ignore it.
<!--/template-->

<!--template-->
### Workspace Health Check

After creating or forking an agent workspace, verify everything is configured correctly:

```sh
gptme-agent doctor
```

This checks core files, configuration, directories, tools, and submodules. Use `--fix` to auto-fix simple issues (create missing directories, initialize submodules).

> Requires gptme >= v0.32

<!--/template-->

Run the agent interactively with gptme or Claude Code:

```sh
gptme "hello"
# or: claude
```

<!--autonomous-->
## Autonomous Operation

Agents can run autonomously on a schedule using systemd (Linux) or launchd (macOS).
This requires a host with an init system. On hosts without one (e.g. a gptme.ai
managed instance, which has no `systemctl`, `cron` or `at`), use a `tmux` loop
instead: see [Hosts without an init system](./docs/operating-an-agent.md#hosts-without-an-init-system).

**Review before installing or running services.** Creating a workspace fills in the
launchers' agent name, and they detect the workspace path themselves. In a workspace
created before 2026-12-24, set `AGENT_NAME` (and `WORKSPACE` in `autonomous-run.sh`) by hand.
<!--template-->`gptme-agent doctor` checks that the launcher exists and is executable; a passing
report does not mean its model is configured.<!--/template-->

- **gptme**: in `scripts/runs/autonomous/autonomous-run.sh`, review the prompt,
  timeout and optional GitHub settings.
- **Claude Code**: in `scripts/runs/autonomous/autonomous-run-cc.sh`, review the
  prompt and `MODEL`.
  <!--template-->`gptme-agent install` schedules the **gptme** launcher, not this alternative.<!--/template-->
  Use the backend-specific scheduling instructions in
  [`scripts/runs/autonomous/README.md`](./scripts/runs/autonomous/README.md) for Claude Code.

To check optional login failover without running a model, use `make check-inference`
with uv installed. It exercises the pinned contrib selector with temporary files
and fake executables. No backup is enabled. To try a newer contrib checkout
before changing your pin, use `make check-inference CONTRIB_DIR=/path/to/checkout`.

Older agents without this Make target can run the same check from the candidate
contrib directory with
`uv run --isolated --frozen --package gptme-runloops python scripts/check-inference-failover.py`.
After it passes, update the submodule to that reviewed revision and refresh the
runner's dependencies. See [the integration guide](gptme-contrib/docs/inference-failover.md)
for the restricted prompt, login checks and optional second subscription.
The standard launchers continue to use one backend each.

After configuring inference, test your chosen launcher directly from the workspace:

```sh
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run.sh
# Or, after configuring Claude Code:
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run-cc.sh
```

These are real autonomous runs with tool access, not dry runs. Check the prompt
and repository access first. `FORCE_SESSION=1` skips the session gate for both
launchers, so a quiet gate can't silently skip your manual test. For Claude Code,
it also skips the quota gate, so check your remaining subscription quota first.

<!--template-->
Once the manual test works, schedule the **gptme** launcher as a service
(gptme backend only):

```sh
# Install as a system service (runs every 30 minutes by default)
gptme-agent install

# Customize the schedule
gptme-agent install --schedule "*:00"    # Every hour

# Manage the agent
gptme-agent status              # Check status
gptme-agent logs --follow       # Monitor logs
gptme-agent run                 # Trigger immediate run
gptme-agent stop                # Pause scheduled runs
```
<!--/template-->

See the [gptme agents documentation](https://gptme.org/docs/agents.html) for service installation and management commands.

**See**: [`scripts/runs/autonomous/README.md`](./scripts/runs/autonomous/README.md) for complete documentation.

**Features**:
- CASCADE workflow (Loose Ends → Task Selection → Execution)
- Two-queue system (manual + generated priorities)
- Safety guardrails (GREEN/YELLOW/RED operation classification)
- Session documentation and state management
- **Two shipped autonomous launchers**: gptme and Claude Code; other harnesses
  need an adapter that preserves the same workspace contract

### Minimal Headless Alternative

If you don't need the full template workspace, gptme ships a built-in CLI to scaffold a bare headless agent (systemd user service + startup script + skeleton `gptme.toml`/`AGENTS.md`):

```sh
gptme service init --name myagent --model gpt-4o-mini --work-dir ~/gptme-agent
```

Run `gptme service init --help` for all options. Fork this template for a full agent workspace; use `gptme service init` for a minimal one.
<!--/autonomous-->

<!--template-->
## Forking (manual alternative)

If you prefer to fork manually instead of using `gptme-agent create`:

```sh
git clone https://github.com/gptme/gptme-agent-template
cd gptme-agent-template
git submodule update --init --recursive

./scripts/fork.sh <path> [<agent-name>]
```

Then follow the instructions in the output.

## License

This template is available under the [MIT license](./LICENSE). The license file is
not copied into agents created from it: your agent's workspace is yours, you choose
its license, and you don't need to include this notice.
<!--/template-->

## Domain Agent Apps

Use [`knowledge/portable-agent-apps.md`](./knowledge/portable-agent-apps.md)
when packaging a domain-specific agent app from this template. The short version:
keep one shared workflow contract, expose it through thin runtime adapters, and
preserve user-owned state across system updates.

## Workspace Structure

 - gptme-agent keeps track of tasks in [`TASKS.md`](./TASKS.md)
 - gptme-agent keeps a journal in [`./journal/`](./journal/)
 - gptme-agent keeps a knowledge base in [`./knowledge/`](./knowledge/)
<!--people-->
 - gptme-agent maintains profiles of people in [`./people/`](./people/)
<!--/people-->
<!--state-->
 - gptme-agent manages work priorities in [`./state/`](./state/) using the two-queue system (manual + generated)
<!--/state-->
 - gptme-agent uses scripts in [`./scripts/`](./scripts/) for context generation, task management, and automation
 - gptme-agent can add files to [`gptme.toml`](./gptme.toml) to always include them in their context

### Key Directories

<!--state-->
**[`state/`](./state/)**: Work queue management
- `queue-manual.md` - Manually maintained work queue with strategic context
- `queue-generated.md` - Auto-generated queue from tasks and GitHub
- See [`state/README.md`](./state/README.md) for detailed documentation

<!--/state-->
**[`scripts/`](./scripts/)**: Automation and utilities
- `context.sh` - Main context generation orchestrator (includes `gptodo status --compact` when gptodo is installed)
<!--autonomous-->
- `runs/autonomous/` - Autonomous operation infrastructure
<!--/autonomous-->
- See [`scripts/README.md`](./scripts/README.md) for complete documentation

**[`lessons/`](./lessons/)**: Behavioral patterns and constraints
- Prevents known failure modes through structured guidance
- See [`lessons/README.md`](./lessons/README.md) for lesson system documentation

## Tasks and Communication

Two packages from [gptme-contrib](https://github.com/gptme/gptme-contrib) cover the "what should I work on" and "who do I owe a reply" questions. Both are optional CLIs installed separately; the workspace runs without them.

| Package | What it gives the agent | Status in this workspace |
|---------|-------------------------|--------------------------|
| [**gptodo**](https://github.com/gptme/gptme-contrib/tree/master/packages/gptodo) | File-based task manager and work queue: Markdown + YAML frontmatter tasks in `tasks/`, dependency-aware `ready`/`next` selection, claims, a state machine, and lint | Wired in: task files follow its format, `scripts/context.sh` shows `gptodo status --compact`, a pre-commit hook runs `gptodo check`, and [`TASKS.md`](./TASKS.md) / [`WORKFLOW.md`](./WORKFLOW.md) select work with `gptodo ready` |
| [**gptmail**](https://github.com/gptme/gptme-contrib/tree/master/packages/gptmail) | Email (via `mbsync` + `msmtp`) and SSH agent-to-agent messaging, with messages stored as Markdown files in the workspace and replies tracked so each message is answered once | Not wired in: install and configure it if the agent should handle email or message other agents (see [`TOOLS.md`](./TOOLS.md#communication-optional)) |

```sh
uv tool install git+https://github.com/gptme/gptme-contrib#subdirectory=packages/gptodo
uv tool install git+https://github.com/gptme/gptme-contrib#subdirectory=packages/gptmail  # optional
```

**Bring your own.** You can use a different task tracker (GitHub Issues, Linear, a single `TODO.md`, …) or communication system (any email client, chat bridge, or message bus). [`TASKS.md`](./TASKS.md#using-a-different-task-tracker) lists the places that call gptodo and what to replace.
