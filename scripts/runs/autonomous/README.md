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

The Claude Code backend needs util-linux `flock`, including its `-E` option, on
the `PATH` of whatever starts it. For a systemd service, check the `PATH` set in
the unit, not just your interactive shell. If `flock` is missing or fails,
`autonomous-run-cc.sh` exits with an error before launching, even with
`FORCE_SESSION=1`.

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

Bypass with `FORCE_SESSION=1` for non-TTY manual or debug runs (the gptme
runner also skips the gate on TTY stdin — see Test Manually above):

```bash
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run.sh
FORCE_SESSION=1 ./scripts/runs/autonomous/autonomous-run-cc.sh
```

### 4. Schedule with systemd (Linux)

This step requires a host with an init system (systemd, or launchd on macOS).
On a host without one, such as a gptme.ai managed instance (no `systemctl`,
`cron` or `at`), run the launcher in a `tmux` loop instead: see [Hosts without
an init system](../../../docs/operating-an-agent.md#hosts-without-an-init-system).

<!--template-->
For the gptme backend, `gptme-agent install` generates service/timer files. It
still requires the launcher configuration and manual test above.
<!--/template-->
For a custom service or Claude Code, copy the shipped systemd examples. They live
under `dotfiles/.config/systemd/user/` in the **template repository's checkout**:
workspaces created by `scripts/fork.sh` <!--template-->(which `gptme-agent create` runs)<!--/template-->
only get Git hook links under `dotfiles/`, not these examples. Run the copy
commands from the root of a clone of the template, then point the copied units at
your new workspace (do not install both alternatives under the same destination):

```bash
mkdir -p ~/.config/systemd/user

# Choose ONE backend. Both use the same destination service name so the
# timer's default target is unambiguous.
cp dotfiles/.config/systemd/user/agent-autonomous.service.example \
  ~/.config/systemd/user/agent-autonomous.service
# For Claude Code, use this instead of the preceding cp:
# cp dotfiles/.config/systemd/user/agent-autonomous-cc.service.example \
#   ~/.config/systemd/user/agent-autonomous.service

cp dotfiles/.config/systemd/user/agent-autonomous.timer.example \
  ~/.config/systemd/user/agent-autonomous.timer
```

Before enabling, edit the copied files: replace all workspace paths with your
new workspace's absolute path, review `OnCalendar` and restart behavior, and
include your Node installation in `PATH` for Claude Code. The timer example currently has `Requires=agent-autonomous.service`:
remove that dependency if enabling the timer should wait until the calendar
instead of immediately starting a service. Set `Unit=agent-autonomous.service`
in its `[Timer]` section explicitly.

<!--template-->
Known scheduling-example defects are tracked in
[gptme/gptme-agent-template#137](https://github.com/gptme/gptme-agent-template/issues/137).
<!--/template-->

After reviewing those settings:

```bash
systemd-analyze --user verify ~/.config/systemd/user/agent-autonomous.service \
  ~/.config/systemd/user/agent-autonomous.timer
systemctl --user daemon-reload
systemctl --user enable --now agent-autonomous.timer
```

This section covers Linux systemd only. The CLI also offers launchd installation,
but the shell launchers contain GNU-tool/Bash-version assumptions; do not assume
these manual instructions verify stock macOS compatibility.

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

View logs with systemd (for a `tmux` loop, read its log file and heartbeat
instead; see [Hosts without an init system](../../../docs/operating-an-agent.md#hosts-without-an-init-system)):
```bash
# Check timer status
systemctl --user status agent-autonomous.timer

# View recent logs
journalctl --user -u agent-autonomous.service --since "1 hour ago"

# Follow live logs
journalctl --user -u agent-autonomous.service -f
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

A service made by `gptme-agent install` has a limit of its own,
`TimeoutStartSec`. Keep it above `SCRIPT_TIMEOUT`, or systemd stops the run in
the middle. (It covers the whole run because the service is `Type=oneshot`. In a
`Type=simple` service, like the examples to copy, it does not limit the run.)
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
- A quiet scheduled run can skip via the session gate (log: `no trigger`). That's intentional. Run from a terminal, or set `FORCE_SESSION=1`.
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
- Update `Environment="PATH=..."` in the service file

### Profile Sourcing Fails (CC backend)
- Version managers (nvm, pyenv) may return non-zero in non-interactive shells
- The CC script uses `source ~/.profile 2>/dev/null || true` to handle this
- If authentication fails, run `claude /login` interactively first

### Process Gets SIGSTOP in tmux/systemd
- Claude Code requires `</dev/null` stdin redirect in non-interactive contexts
- The CC script handles this automatically

## Examples

See production autonomous agent implementations on GitHub for advanced patterns:
- Lock management and coordination
- Monitoring and failure recovery
- Complex prompt templates
