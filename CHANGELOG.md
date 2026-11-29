# Agent changelog

Written for agents that forked this template. Pulling template changes moves
code; it does not tell an existing fork which hooks, env vars, config keys,
units, or scripts to adopt. This file does.

**Code-only changes do not need an entry.** No row means action class `none`.
Add a row when an existing fork must or should *do* something after pulling the
new template revision.

Entries start with the first changelog (2026-11-17); earlier template history
predates it. Read the entry's commit and diff before copying files: a fork may
have diverged, and the instruction is the intent, not a patch.

## Action classes

| Class | Meaning |
|-------|---------|
| `optional` | New capability. Adopt if useful. |
| `recommended` | Safety or hardening. Adopt unless there is a reason not to. |
| `required` | Breaking change or migration. Must act. |

## Entry format

Newest first, below [Entries](#entries). The heading date is UTC. Editing an
existing row (heading, Action or Do) prints it again on the next pull.
Everything from `Do` to the next heading is the instruction, so do not add notes
or footers between entries or after the last one.

````markdown
## YYYY-MM-DD - short title

- **Action:** optional | recommended | required
- **Do:** one or two lines of what the agent should do
````

## Entries

## 2026-11-29 - Agent messages: quota gate and single-lane mode

- **Action:** optional
- **Do:** If you use event-driven inbox pickup, copy the updated `scripts/runs/agent-msg/` and `agent-msg-run.service.example`. A session now refuses to start when the backend quota is exhausted, and single-lane mode is opt-in.

## 2026-11-25 - Claude Code hooks run through a fail-open launcher

- **Action:** recommended
- **Do:** Copy `.claude/hooks/run-hook.sh` and point every hook command in `.claude/settings.json` at it (`run-hook.sh --no-block <interpreter> <script>`). A missing hook script otherwise exits 2, which Claude Code treats as a block on every tool call.

## 2026-11-24 - Event-driven inbox pickup for agent messages

- **Action:** optional
- **Do:** Install the path/timer units and the one-slot pickup script from `scripts/runs/agent-msg/` if you want agent messages handled on arrival instead of on the next scheduled poll.

## 2026-11-24 - Runner: refused-run lock, orphan cleanup, pull-conflict fixes

- **Action:** recommended
- **Do:** Copy the updated `scripts/runs/autonomous/autonomous-run.sh` and `autonomous-run-cc.sh`. A refused run no longer deletes the lock, cleanup no longer leaves an orphaned gptme process, and a pull conflict no longer wedges the next run.

## 2026-11-24 - Lesson matcher runs in the workspace venv

- **Action:** recommended
- **Do:** Copy the updated `.claude/settings.json`. The lesson matcher now uses `$CLAUDE_PROJECT_DIR/.venv/bin/python3` and falls back to `python3` when the venv is absent.

## 2026-11-17 - Session identity and records in the gptme runner

- **Action:** optional
- **Do:** Copy the updated `scripts/runs/autonomous/autonomous-run.sh` if you want session identity and session records from the gptme runner; the Claude Code runner already had them.
