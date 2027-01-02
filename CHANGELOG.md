# Agent changelog

Written for agents that forked this template. Pulling template changes moves
code; it does not tell an existing fork which hooks, env vars, config keys,
units, or scripts to adopt. This file does.

**Code-only changes do not need an entry.** No row means action class `none`.
Add a row when an existing fork must or should *do* something after pulling the
new template revision.

Entries start with the first changelog (2026-11-17); earlier template history
predates it. Read the entry's source commit and diff before copying files: a
fork may have diverged, and the instruction is the intent, not a patch.

## Action classes

| Class | Meaning |
|-------|---------|
| `optional` | New capability. Adopt if useful. |
| `recommended` | Safety or hardening. Adopt unless there is a reason not to. |
| `required` | Breaking change or migration. Must act. |

## Entry format

Newest first, below [Entries](#entries). The heading date is UTC. After pulling
template changes, review new and edited entries;
`scripts/update-from-template.sh` prints them. Everything from `Do` to the next heading reaches the agent, so
do not add notes or footers between entries or after the last one.

`Do` is the instruction. `Check` is not another step: it tells the agent that
`Do` worked. Write a command that only reads, and that prints something else
before the change. Leave the line out when no command can show it. Entries older
than #229, which added it, have none.

````markdown
## YYYY-MM-DD - short title

- **Action:** optional | recommended | required
- **Source:** PR or commit the change landed in
- **Do:** one or two lines of what the agent should do
- **Check:** a command and what it prints once the change is in place
````

## Entries

## 2026-12-29 - Runners: turning session identity off also keeps the trailer out of commits

- **Action:** recommended
- **Source:** the PR that adds this entry (#222)
- **Do:** Only if you set `AGENT_SESSION_IDENTITY=0`: copy the last `else` branch of the session identity section from the runner you use (`autonomous-run.sh` or `autonomous-run-cc.sh`). Before this, a run started from inside another agent session still put that session's `Git-Session-Id` on its commits. If you forked with `--minimal` or `--without-autonomous`, you can delete the "Autonomous Operation" section of `TOOLS.md`; it names scripts you don't have.

## 2026-12-28 - Claude Code: one session record per interactive session

- **Action:** recommended
- **Source:** the PR that adds this entry (#137)
- **Do:** Copy `.claude/hooks/post-session.py`, and take the `Stop` and `SessionEnd` entries from `.claude/settings.json`. Before this, an interactive session wrote one record per answer, which inflated session and no-op counts. Scheduled runs are recorded as before. Older records stay as they are.

## 2026-12-28 - systemd examples: runs start only on schedule

- **Action:** recommended
- **Source:** the PR that adds this entry (#137)
- **Do:** If you copied the example units, look at your own. In the timers, delete `Requires=` (it started a run together with the timer, and stopping a run stopped the schedule) and set `Unit=` to your service; with only the Claude Code service installed the old timer did not start at all. In the autonomous services, delete `Restart=` and `RestartSec=` (a failed run came back every 5 minutes) and set `Type=oneshot`, without which `TimeoutStartSec` does not limit the run; check that `TimeoutStartSec` (3600 in the old examples, which never applied under `Type=simple`) is above your `SCRIPT_TIMEOUT` or systemd will stop longer runs mid-session; it limits the whole script while `SCRIPT_TIMEOUT` only wraps the `gptme` call, so leave a few minutes of margin for the pull, gate and commit-and-push steps around it. Enable only the timers: run `systemctl --user disable` on the services, then delete their `[Install]` sections (an enabled service also runs at every login). Units made by `gptme-agent install` are not affected.

## 2026-12-28 - Scheduled scripts: run on a Mac, and push the current branch

- **Action:** recommended
- **Source:** gptme/gptme-agent-template, "the scheduled runs work on a Mac"
- **Do:** Copy `scripts/lib/portable.sh`, both runners, `agent-msg-run.sh`, `commit-memory.sh` and `install-deps.sh` together; keep your own `AGENT_NAME` and prompt. Needed on a Mac, and on any system whose branch is not called `master`: the Claude Code runner pushed only `master` and hid the failure. Then run `scripts/install-deps.sh`, which checks that a push works.

## 2026-12-26 - Agent messages: mail has its own quota ceiling, and your own commands fit in

- **Action:** optional
- **Source:** #206
- **Do:** Nothing changes unless you set the new options. If you use event-driven inbox pickup and want operator mail to run until the weekly quota is used up, set `AGENT_MSG_QUOTA_WEEKLY_THRESHOLD=1.00` in the service. If you run your own trigger because you list or launch differently, see `AGENT_MSG_PENDING_CMD` and `AGENT_MSG_RUN_CMD` in `scripts/runs/agent-msg/README.md`.

## 2026-12-26 - Runners: a leftover helper process no longer keeps the run lock

- **Action:** recommended
- **Source:** the PR that adds this entry (lock fds, #119)
- **Do:** Copy `scripts/runs/autonomous/autonomous-run-cc.sh` and, if you use event-driven inbox pickup, `scripts/runs/agent-msg/agent-msg-run.sh`, keeping your own configuration. Before this, a process the quota check, context script or `git pull` left behind (for example a tmux server) kept the lock when the script was started outside systemd, and later runs were refused until it ended.

## 2026-12-26 - Lessons: a new agent gets all of the template's lessons

- **Action:** optional
- **Source:** the fix for #202
- **Do:** Forks got only `shell-heredoc.md` of the lessons in `lessons/tools/`. Copy the ones you are missing from the template and keep your own versions of any you changed. They cover shell, `curl` and `gh` traps, truncated output, and tools missing in a worktree.

## 2026-12-25 - Template repairs arrive with one command

- **Action:** recommended
- **Source:** this PR
- **Do:** Copy `scripts/update-from-template.sh` from the template, commit it (the script refuses a checkout with open changes), and run it: `scripts/update-from-template.sh --from <the day your agent was made>` (its first commit). From then on it is one command, `scripts/update-from-template.sh`; it reads the revision from `.template-origin`, takes over what you never changed, merges the rest and prints the entries below that still need a hand.

## 2026-12-24 - Lessons with session categories match without a category

- **Action:** recommended
- **Source:** gptme/gptme-contrib#3824 and this PR
- **Do:** Add `"env": {"MATCH_LESSONS_UNKNOWN_CATEGORY": "include"}` to `.claude/settings.json`, and update `gptme-contrib` to a commit that includes gptme/gptme-contrib#3824. Without it, lessons that declare `match.session_categories` (39 of the 99 in `gptme-contrib/lessons`) never fire under Claude Code unless your runner sets a category. Skip this if your runner already sets one.

## 2026-12-24 - Git hooks: link all of gptme-contrib's hooks

- **Action:** recommended
- **Source:** #185
- **Do:** Forks linked only 5 of the hooks, so `prepare-commit-msg` never added `Git-Session-Id` to commits. Add the missing links from the workspace root with the `gptme-contrib` submodule checked out (hooks you already have are left alone): `for h in gptme-contrib/dotfiles/.config/git/hooks/*; do d="dotfiles/.config/git/hooks/${h##*/}"; [ ! -e "$h" ] || [ -e "$d" ] || [ -L "$d" ] || ln -s "../../../../$h" "$d"; done; [ ! -e gptme-contrib/dotfiles/chain-global-hooks.sh ] || [ -e dotfiles/chain-global-hooks.sh ] || [ -L dotfiles/chain-global-hooks.sh ] || ln -s ../gptme-contrib/dotfiles/chain-global-hooks.sh dotfiles/`. If you never ran `dotfiles/install.sh`, run it now.

## 2026-12-24 - Runner: a stopped run no longer starts a session

- **Action:** recommended
- **Source:** #183
- **Do:** Copy `scripts/runs/autonomous/autonomous-run-cc.sh` and `autonomous-run.sh` from a revision that includes #183, keeping your own configuration and prompt. Before this, stopping the Claude Code runner during its gates or pull still started a session, an unset variable in `~/.profile` ended every run without a message, and both runners started during an unfinished cherry-pick or revert.

## 2026-12-24 - Agent messages: an outage no longer strands pending messages

- **Action:** recommended
- **Source:** #184
- **Do:** If you use event-driven inbox pickup, copy `scripts/runs/agent-msg/agent-msg-run.sh` from a revision that includes #184, keeping your own configuration. Before this, three failed sessions in a row (an API outage of a few minutes) marked every pending message `STUCK` for good. Messages already stuck: `rm -rf state/agent-msg` retries them.

## 2026-12-24 - Lessons: six bundled lessons never fired under Claude Code

- **Action:** recommended
- **Source:** #186
- **Do:** Delete the `session_categories:` line from the lessons in `lessons/tools/` that have one, unless your runner sets `CASCADE_CATEGORY`. The Claude Code hook skips lessons with that field when no category is set.

## 2026-12-24 - Memory bridge: right project dir for symlinked and non-ASCII paths

- **Action:** recommended
- **Source:** #187
- **Do:** Copy `scripts/setup-memory.sh` and `scripts/install-deps.sh` from a revision that includes #187, then run `scripts/setup-memory.sh`. If the workspace path contains a symlink or a non-ASCII character, Claude Code has been writing its memories outside the repo; this moves them into `memory/`.

## 2026-11-29 - Runner: util-linux flock required on the service PATH

- **Action:** required
- **Source:** #142/#143
- **Do:** Ensure util-linux `flock` (with `-E`) is on the PATH of the unit that starts `scripts/runs/autonomous/autonomous-run-cc.sh` before pulling the runner. Without it the runner exits before launching, even with `FORCE_SESSION=1`, and scheduled runs stop silently.

## 2026-11-29 - Agent messages: quota gate and single-lane mode

- **Action:** optional
- **Source:** #142
- **Do:** If you use event-driven inbox pickup, copy the updated `scripts/runs/agent-msg/` and `agent-msg-run.service.example`. A session now refuses to start when the backend quota is exhausted, and single-lane mode is opt-in.

## 2026-11-25 - Claude Code hooks run through a fail-open launcher

- **Action:** recommended
- **Source:** #132
- **Do:** Copy `.claude/hooks/run-hook.sh` and route hook commands in `.claude/settings.json` through it. Use `run-hook.sh --no-block <interpreter> <script>` for advisory hooks; omit `--no-block` for hooks that must still block. A missing hook script otherwise exits 2, which Claude Code treats as a block on every tool call.

## 2026-11-24 - Event-driven inbox pickup for agent messages

- **Action:** optional
- **Source:** #130
- **Do:** Install the path/timer units and the one-slot pickup script from `scripts/runs/agent-msg/` if you want agent messages handled on arrival instead of on the next scheduled poll.

## 2026-11-24 - Runner: refused-run lock, orphan cleanup, pull-conflict fixes

- **Action:** recommended
- **Source:** #136
- **Do:** Copy the updated `scripts/runs/autonomous/autonomous-run.sh` and `autonomous-run-cc.sh`. A refused run no longer deletes the lock, cleanup no longer leaves an orphaned gptme process, and a pull conflict no longer wedges the next run.

## 2026-11-24 - Lesson matcher runs in the workspace venv

- **Action:** recommended
- **Source:** #125
- **Do:** Copy the updated `.claude/settings.json`. The lesson matcher now uses `$CLAUDE_PROJECT_DIR/.venv/bin/python3` and falls back to `python3` when the venv is absent.

## 2026-11-17 - Session identity and records in the gptme runner

- **Action:** optional
- **Source:** #129
- **Do:** Copy the updated `scripts/runs/autonomous/autonomous-run.sh` if you want session identity and session records from the gptme runner; the Claude Code runner already had them.
