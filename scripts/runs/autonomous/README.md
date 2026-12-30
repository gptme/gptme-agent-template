# Autonomous Run System

This directory contains infrastructure for running your agent autonomously on a schedule.

## Overview

Autonomous runs enable your agent to work independently without human intervention:
- Scheduled execution (e.g., every 2-4 hours)
- Systematic workflow (Loose Ends → Task Selection → Execution)
- Safety guardrails and operational guidelines
- Session documentation and state management

## Shipped Autonomous Backends

This template ships two autonomous launchers:

| Backend | Script | Best For |
|---------|--------|----------|
| **gptme** | `autonomous-run.sh` | gptme-native agents, local models |
| **Claude Code** | `autonomous-run-cc.sh` | Claude Max subscription, Claude-native tooling |

Both launchers use the same identity files (from `gptme.toml`) and follow the
same CASCADE workflow. The workspace itself can be opened by other runtimes,
but manual compatibility is not the same as a supported autonomous launcher.
See the root README's [runtime compatibility
matrix](../../../README.md#one-agent-multiple-runtimes) for Codex, Grok Build,
and Pi status.

## Quick Start

### 1. Choose Your Backend

`AGENT_NAME` is filled in when the workspace is created, and `WORKSPACE` is
detected from the script's location. Review the rest of the configuration section.

**gptme backend** (`autonomous-run.sh`):

```bash
REPO_OWNER="your-github-username"
REPO_NAME="your-agent-workspace"
SCRIPT_TIMEOUT=3000
```

**Claude Code backend** (`autonomous-run-cc.sh`):

```bash
MODEL="sonnet"  # or "opus"
```

### 2. Customize the Prompt

Edit the prompt template in your chosen script to:
- Add your agent's specific goals and values
- Adjust safety guidelines for your use case
- Modify the workflow to match your needs
- Add domain-specific instructions

### 3. Test Manually

The Claude Code backend takes a lock with `python3`, so that must be on the `PATH`
of whatever starts it. Where there is no `python3`, the scripts use the one that `uv`
or `pipx` installed gptme with. For a systemd service, check the `PATH` set in the unit,
not just your interactive shell. If the lock can't be taken, `autonomous-run-cc.sh`
exits with an error before launching, even with `FORCE_SESSION=1`.

Run the script directly to verify it works:

```bash
cd /path/to/your/workspace

# gptme backend — a terminal run (TTY stdin) skips the session gate
./scripts/runs/autonomous/autonomous-run.sh

# Claude Code backend — set FORCE_SESSION=1 so a quiet interval cannot no-op
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run-cc.sh
```

The gptme runner identifies the invocation as manual *before* the session gate:
a TTY stdin (this command) starts gptme even when the gate would skip. Scheduled
systemd/cron runs have no TTY and still go through the gate. From a non-TTY
context (scripts, CI), set `FORCE_SESSION=1`.

### Pre-run gates (optional, from gptme-contrib)

Both runners check a **session gate** before starting a scheduled session. The
Claude Code runner also checks a **quota gate**. Missing gate scripts are skipped,
but that does **not** make the rest of `gptme-contrib` optional: context and the
Claude Code system-prompt builder are symlinks into the submodule. In a manual
clone, initialize it before testing either backend:

```sh
git submodule update --init --recursive
```

<!--template-->
`gptme-agent create` initializes the submodule for template-based workspaces.
<!--/template-->

- **Session gate** (`gptme-contrib/scripts/runs/autonomous/session-gate.py`): used
  by both `autonomous-run.sh` and `autonomous-run-cc.sh`. Skips when there's no
  trigger (no inbox / GitHub / stale-work activity) and you're inside the minimum
  interval since the last run. Exit contract: `0`=skip, `1`=run, `2`=error
  (fails open — an error never silences a run). Without a trigger it lets one run
  through every 24 hours, however often the timer fires; set
  `SESSION_GATE_MAX_INTERVAL_HOURS` for more. A failed run does not count: the
  next scheduled run tries again.
- **Quota gate** (`gptme-contrib/scripts/quota-gate.sh`): Claude Code runner only.
  Skips when your Claude subscription quota is near-exhausted. Not wired into the
  gptme runner — that runner is the failover when the Claude subscription is
  exhausted. Thresholds are env-tunable (`QUOTA_GATE_WEEKLY_THRESHOLD`).

With a gptme newer than 0.40.2, `gptme-agent run` starts a session whatever the
gates say. It leaves the file `state/run-requested`, which the launcher deletes
when it starts.

Bypass with `FORCE_SESSION=1` for other non-TTY manual or debug runs (the gptme
runner also skips the gate on TTY stdin — see Test Manually above):

```bash
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run.sh
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run-cc.sh
```

### Session identity and lineage

Both runners link commits and session records by default:

- Mint a session UUID, pass it to the harness (`--name` for gptme, `--session-id`
  for Claude Code), and export it as `GIT_COMMITTER_SESSION_ID` so the
  `prepare-commit-msg` hook adds a matching `Git-Session-Id` trailer to commits.
- Export `AGENT_DISPATCH_CAUSE` (and pass through `AGENT_PARENT_SESSION_ID` when
  launched by another session) so `post_session` records `dispatch_cause.kind`
  and `start_time`.

The Claude Code runner also reserves a unique journal path (unless one is already
supplied), exports it as `AGENT_JOURNAL_PATH`, and includes it in the prompt so
`post_session` can record `journal_path`. The gptme runner asks the agent to choose
a journal filename; it does not reserve or export a journal path itself.

To opt out and leave commits and session records unlinked, set
`AGENT_SESSION_IDENTITY=0`:

```bash
AGENT_SESSION_IDENTITY=0 ./scripts/runs/autonomous/autonomous-run-cc.sh
```

Opting out also clears the session id inherited from the launching environment and
sets `AGENT_SESSION_TRAILER=0`, so the commit hook adds no trailer and commits are
never attributed to a parent session. The
Claude Code runner still reserves a journal path when identity linking is disabled.

### 4. Schedule with systemd (Linux)

This step requires a host with an init system (systemd, or launchd on macOS).
On a host without one, such as a gptme.ai managed instance (no `systemctl`,
`cron` or `at`), run the launcher in a `tmux` loop instead: see [Hosts without
an init system](../../../docs/operating-an-agent.md#hosts-without-an-init-system).

**gptme:** from your workspace, run

```bash
gptme-agent install                       # every 30 minutes
gptme-agent install --schedule "*:00"     # or: every hour
```

**Claude Code:** first tell the service to start the other launcher, then
install. In this order, because `install` can start the first run right away:

```bash
# from your workspace; if you install with --name, use that name
unit="gptme-agent-$(basename "$(pwd -P)").service"
mkdir -p ~/.config/systemd/user/"$unit.d"
cat > ~/.config/systemd/user/"$unit.d"/claude-code.conf <<EOF
[Service]
ExecStart=
ExecStart="$(pwd -P)/scripts/runs/autonomous/autonomous-run-cc.sh"
TimeoutStartSec=3600
EOF
gptme-agent install
```

If `claude` or `node` lives outside `~/.local/bin` and `/usr/bin` (nvm, for
example), add its directory to the same file before you install:
`Environment="PATH=/path/to/node/bin:%h/.local/bin:/usr/local/bin:/usr/bin:/bin"`.
Replace `/path/to/node/bin` with the directory containing `node`. This replaces
PATH rather than extending it: keep `%h/.local/bin` for user-installed tools and
include any other directories your runner needs. systemd expands `%h` to your home
directory; it does not expand `~` or `$PATH` in `Environment=`.

Then start one run now and look at it:

```bash
gptme-agent run my-agent      # the name of your workspace directory
gptme-agent logs my-agent
gptme-agent stop my-agent     # pause the schedule
```

On a server you only visit over SSH, the timer stops when you log out;
`loginctl enable-linger` keeps it running.

**A unit file of your own:** the template repository has examples under
`dotfiles/.config/systemd/user/`. Workspaces made from it don't contain them.
Replace the paths, and set `Unit=` in the timer to the name of your service.

### Schedule with launchd (macOS)

`gptme-agent install`, `run`, `logs`, `status` and `stop` work the same way and
use launchd. The launchers run with what a Mac has (bash 3.2, no `timeout` or
`flock`). `scripts/git-safe-commit`, which the prompt tells the agent to commit
with, needs two more: `brew install bash flock`. `./scripts/install-deps.sh`
checks this. The drop-in file above for the Claude Code launcher is for systemd
only.

### Pushing

After every session the launcher pushes the branch the workspace is on, whatever
its name, to the branch of the same name. If that fails, the reason is in the log
(`could not push`), and the next session is told how many commits have not reached
the remote and since when. `./scripts/install-deps.sh` tries a push without
sending anything, so you can find out before the first night.

## CASCADE Workflow

The autonomous run follows a three-step workflow:

### Step 1: Quick Loose Ends Check (2-5 min)
- Check git status for uncommitted work
- Scan for critical notifications
- Fix only immediate blockers
- Don't spend excessive time here

### Step 2: Task Selection via CASCADE (5-10 min)
1. **PRIMARY**: Read `state/queue-manual.md` "Planned Next" section
   - Manual queue contains session context and strategic notes
   - Fall back to `state/queue-generated.md` if manual queue empty
2. **SECONDARY**: Check notifications for direct assignments
3. **TERTIARY**: Check workspace tasks if PRIMARY/SECONDARY blocked
4. **COMMIT** to a specific task before completing Step 2

**Important**: All three sources must be blocked before declaring a real blocker.

### Step 3: Execution (20-30 min - THE MAIN FOCUS)
- Execute the selected task
- Make concrete, verifiable progress
- Commit work incrementally
- Document progress in journal

## Work Queue System

The template supports a two-queue system:

### Manual Queue (`state/queue-manual.md`)
- **PRIMARY source** for task selection
- Manually maintained with rich context
- Contains session reasoning, dependencies, strategic notes
- Format:
  ```markdown
  ## Current Run
  Session XXX: Brief status

  ## Planned Next
  1. Task name (priority, status, next action)
  2. Task name (priority, status, next action)
  3. Task name (priority, status, next action)
  ```

### Generated Queue (`state/queue-generated.md`)
- **FALLBACK source** when manual queue empty
- Auto-generated from task files and GitHub issues
- Refreshed before each autonomous run
- Provides objective, fresh priorities

## Safety Guidelines

The script includes safety classifications for operations:
- **GREEN**: Code, tests, docs, refactoring → Execute autonomously
- **YELLOW**: Social media, email → Follow established patterns
- **RED**: Financial, major decisions → Escalate to human

Customize these classifications for your use case.

## Session Completion

Each autonomous run should:
1. Return to workspace directory
2. Update work queue with session status
3. Commit journal entry and queue updates
4. Use `complete` tool to signal completion

Keep documentation brief (2-5 minutes max).

## Monitoring

Use the name of your workspace directory (for a `tmux` loop, read its log file
and heartbeat instead; see [Hosts without an init system](../../../docs/operating-an-agent.md#hosts-without-an-init-system)):
```bash
gptme-agent status my-agent     # is it scheduled, and how did the last run end
gptme-agent logs my-agent       # recent output
gptme-agent logs my-agent -f    # follow a run
```

## Customization Tips

### Adjust Schedule
If `gptme-agent install` made your timer, run it again from your workspace with
another `--schedule` (it rewrites the timer, so changes made there by hand are
lost). If you copied the units yourself, edit `OnCalendar` in your timer, then
run `systemctl --user daemon-reload` and restart the timer. Examples:
- `*:0/15` = Every 15 minutes
- `*-*-* 06,10,14:00:00` = 6am, 10am, 2pm daily
- `Mon-Fri *-*-* 08:00:00` = 8am on weekdays

### Modify Timeout
Adjust `SCRIPT_TIMEOUT` in the script based on your schedule:
- Hourly runs: 3000 seconds (50 minutes)
- Every 2 hours: 6000 seconds (100 minutes)

A service made by `gptme-agent install` or copied from the examples has a limit
of its own, `TimeoutStartSec` (3600 in the examples). Keep it above `SCRIPT_TIMEOUT`, or systemd stops the run in
the middle. (It covers the whole run because the service is `Type=oneshot`. In a
`Type=simple` service, like examples copied before 2026-12-28, it does not limit
the run.)
Set it with `systemctl --user edit` and the name of your service; a change made
that way survives the next install:

```ini
[Service]
TimeoutStartSec=6600
```

### Add Pre-Run Checks
Add validation scripts before `gptme` execution:
```bash
# Run checks
if "$SCRIPT_DIR/validate-workspace.sh"; then
    log "✅ Workspace validation passed"
else
    log "❌ Workspace validation failed"
    exit 1
fi
```

## Troubleshooting

### Script Exits Immediately
- A quiet scheduled run can skip via the session gate (log: `no trigger`). That's intentional. To run anyway: `gptme-agent run` (gptme newer than 0.40.2), a terminal (gptme runner), or `FORCE_SESSION=1`.
- Check that `WORKSPACE` path exists
- Verify `gptme` is installed and in PATH
- Review logs for error messages

### Git Pull Fails
- Ensure SSH keys are configured
- Check network connectivity
- Verify remote repository access

### Timeout Issues
- Increase `SCRIPT_TIMEOUT` if runs consistently timeout
- Review task complexity (may need simpler tasks)
- Check for infinite loops or hanging operations

### Multiple Runs Conflicting
- The CC script includes built-in lock management
- For the gptme script, implement a lock mechanism or use systemd's `After=` directive

### Claude Code Binary Not Found (CC backend)
- Ensure node/npm is installed (Claude Code is a Node binary)
- The systemd service needs the node PATH explicitly set
- Find your path: `dirname $(which node)`
- Add `Environment="PATH=/path/to/node/bin:%h/.local/bin:/usr/local/bin:/usr/bin:/bin"` to the
  `claude-code.conf` file from [Schedule with systemd](#4-schedule-with-systemd-linux),
  then run `systemctl --user daemon-reload`. Don't edit the service file itself:
  `gptme-agent install` rewrites it

### Profile Sourcing Fails (CC backend)
- Version managers (nvm, pyenv) may return non-zero in non-interactive shells
- The CC script carries on after such errors and prints them in the run's log
- If authentication fails, run `claude /login` interactively first

### Process Gets SIGSTOP in tmux/systemd
- Claude Code requires `</dev/null` stdin redirect in non-interactive contexts
- The CC script handles this automatically

## Examples

See production autonomous agent implementations on GitHub for advanced patterns:
- Lock management and coordination
- Monitoring and failure recovery
- Complex prompt templates
