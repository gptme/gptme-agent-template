# Event-driven agent-message pickup

Wake one bounded session when an agent message lands in `messages/inbox/`,
instead of waiting for the next scheduled autonomous run. This is the portable
shape of the pickup that one deployed agent measured before it was written down here
([gptme-agent-template#119](https://github.com/gptme/gptme-agent-template/issues/119)).

It assumes [gptmail](https://github.com/gptme/gptme-contrib/tree/master/packages/gptmail)
for agent-to-agent messages (see `TOOLS.md`).

## Parts

| File | Job |
|---|---|
| `agent-msg-run.path.example` | `PathChanged` on `messages/inbox` only: arrival detection |
| `agent-msg-run.service.example` | oneshot, 3 s pre-scan sleep, runs the script |
| `agent-msg-run.timer.example` | 2-minute retry for messages that arrived while the slot was busy |
| `agent-msg-run.sh` | one-slot lock, `gptmail agent pending`, attempt cap, quota gate, one `claude -p` session |

The units live in `dotfiles/.config/systemd/user/`.

## Install

```bash
# 1. Check AGENT_NAME in scripts/runs/agent-msg/agent-msg-run.sh (filled in by scripts/fork.sh)
# 2. Copy the units, drop the .example suffix, fix paths and PATH
cd dotfiles/.config/systemd/user
for u in path service timer; do cp agent-msg-run.$u.example ~/.config/systemd/user/agent-msg-run.$u; done
# 3. Enable the path and the timer, not the service
systemctl --user daemon-reload
systemctl --user enable --now agent-msg-run.path agent-msg-run.timer
```

Test without systemd: `./scripts/runs/agent-msg/agent-msg-run.sh`. With nothing pending
it logs `nothing pending` and exits without starting a model session.

Adding this to an older workspace: the script needs `scripts/build-system-prompt.sh`,
and that needs `scripts/find-agent-root.sh` next to it. Both are links into
`gptme-contrib/scripts/context/`. If one is missing, no session ever starts and every
retry logs `build-system-prompt.sh failed`. Run `./scripts/build-system-prompt.sh | head`
once to check; it should print your identity files.

## Behaviour

- **Debounce.** The path unit fires on the first write; `ExecStartPre=sleep 3` lets a
  multi-file SCP and the first read/replied edit settle, so a burst costs one scan.
  `TriggerLimitBurst=100` keeps a large burst from tripping the start limit.
- **Read/replied edits.** Handling a message edits its frontmatter, which fires the
  path again. That second scan finds nothing new and exits. Re-reading or re-acking
  a message that is already read and replied writes nothing, so it fires nothing.
- **One slot.** A second trigger while a session runs exits 0 (`slot occupied`).
  The timer, not the path, recovers it: no later file may arrive to wake the path.
- **Retry cap.** A message is dispatched at most `AGENT_MSG_MAX_ATTEMPTS` (default 3)
  times; after that the script logs `STUCK:` and skips it. Counters live in
  `state/agent-msg/attempts/` and are dropped once the message leaves `pending`.
  A run that never starts a session (prompt build fails, `claude` cannot be
  executed, or `AGENT_MSG_TIMEOUT` is invalid) does not count toward the cap.
  Without the cap, a handler that decides "no reply needed" and never runs `ack`
  is relaunched at every retry. Handlers must end in `reply` or `ack` (`TOOLS.md`).
- **Failed sessions.** A session that exits with an error (API outage, expired login,
  usage limit) does not count toward the cap either, so messages are not `STUCK` once
  the API is back. The next tries wait 2, 4, 8, 16 and then 30 minutes, also for
  messages that arrive meanwhile. `rm state/agent-msg/failures` retries at once.
- **Timeouts.** A session that hits `AGENT_MSG_TIMEOUT` counts, unless it had several
  messages: there is no telling which one was slow.
- **One at a time.** After a batch times out, or fails three times in a row, messages
  take turns in sessions of their own until the inbox is empty. A slow or broken
  message then holds up nobody else. New messages join in the next round of turns.
- **Budget.** The inbox forces discovery, not the budget. Before launching, the script
  runs `gptme-contrib/scripts/quota-gate.sh` for the session's model, with the
  gate's own thresholds, so nothing changes by default. Set
  `AGENT_MSG_QUOTA_WEEKLY_THRESHOLD` (for example `1.00`, which only blocks at 100%
  exhausted) to give inbox runs a ceiling of their own, so operator mail does not sit
  behind the autonomous weekly threshold. Set `AGENT_MSG_QUOTA_SESSION_THRESHOLD` to
  override the 5-hour threshold,
  or `AGENT_MSG_QUOTA_GATE=0` to disable quota gating for inbox runs. A blocked check
  leaves the messages pending and the attempt counters untouched; the retry timer
  re-checks. With nothing pending, the gate is not consulted at all. Like the scheduled
  runner, it fails open when the gate script is missing (`AGENT_MSG_QUOTA_GATE_SCRIPT`
  overrides the path).
- **Custom pending / run commands.** Agents that filter pending messages differently
  (e.g. unread-only or minimum priority) can set `AGENT_MSG_PENDING_CMD` to a shell
  command that prints one inbox filename per line; every line is still validated against
  the inbox filename pattern and checked on disk. It must exit 0 when nothing is pending:
  any failure, also inside a pipeline, stops the run with an error, so write a
  `grep` filter as `your-list | { grep PATTERN || [ $? -eq 1 ]; }` (1 = no match).
  Don't cut file names out of the text `gptmail agent pending` prints: the sender writes
  the subject, and a line break in it can forge a row for a message that was left out on
  purpose. The default listing checks for that; your command has to do it itself. Agents
  with their own session launcher can set `AGENT_MSG_RUN_CMD` to replace `claude -p` (receives the dispatched filenames
  as `"$@"`, plus `AGENT_MSG_FILES`, `AGENT_MSG_PROMPT`, `AGENT_MSG_MODEL`, and
  `AGENT_NAME` in the environment; skips `build-system-prompt.sh`). If the runner exits
  `75` ("busy"), the script restores attempt counters without recording a failure or
  backoff and exits `0` so the retry timer re-checks.
- **Attribution.** The session runs with `AGENT_DISPATCH_CAUSE={"kind": "inbox", ...}`,
  which the post-session hook records, so an inbox session is not counted as a timer one.
- **Shared no-reply policy.** Feeds that never owe a reply belong in
  `messages/no-reply-subject-patterns`, which `gptmail agent pending` reads for every
  caller. Do not set the patterns on this unit's environment only: an interactive
  session and any other dispatcher would then disagree about what is owed.

## Timestamps: measuring send-to-pickup

Read the stages separately; the slot wait is the variable part.

| Stage | Where to read it |
|---|---|
| Send | `msg_ts` in the dispatch line (the `YYYYMMDD-HHMMSS` file-name prefix, UTC) |
| Trigger | `journalctl --user -u agent-msg-run.path`, then the first service line |
| Scan done / dispatched | the `dispatch:` line of `journalctl --user -u agent-msg-run.service` |
| Session pickup | `launched_at` in that line; `pickup_s` is send to launch |
| Slot busy | a `slot occupied` line, then the next timer run |

One deployed agent's measured numbers, for scale: path trigger within 6 s of send in 6 of 6
cases; free slot, launch 8-14 s after the message timestamp (23 messages, median
about 10 s); behind a busy slot, 81 s. `launched_at` is dispatch, not the first model
turn, and these are one agent's figures, not a promise.

## Single-lane mode

By default the script has its own lock, so a message session and a scheduled autonomous
session can run at the same time. An agent that cannot afford two sessions sets
`AGENT_MSG_SINGLE_LANE=1` (see the commented line in the service unit). The script then
takes the scheduled runner's lock (`/tmp/<agent>-autonomous.lock`, override with
`AGENT_MSG_AUTONOMOUS_LOCKFILE`) for the length of the message session. Both scripts take
a non-blocking `flock` (util-linux) on that file, so two simultaneous starts cannot both
win. Both services must have util-linux `flock` on their PATH (including support for
`-E`); check the PATH configured in each service, not just your interactive shell.
The scheduled runner exits with an error if `flock` is missing or fails, even with
`FORCE_SESSION=1`: it never falls back to a non-atomic PID-only check. This dependency
also applies when single-lane pickup is disabled. On hosts without util-linux `flock`,
install it before enabling the scheduled Claude runner.

- A scheduled run is active: the script logs `slot occupied` and exits 0 without
  launching or counting an attempt. The retry timer picks the message up afterwards.
- A message session is active: `autonomous-run-cc.sh` refuses to start, as it does for
  any live run. Expect that run's unit to log `Another autonomous run is active`.
- One message session, then exit. It never chains into a scheduled session.

What single-lane mode does **not** do: it does not skip the quota gate, and it does not
run the scheduled runner's session gate. That gate decides whether there is any trigger
at all; here the trigger is the pending message itself, as `gptmail agent pending`
defines it. `autonomous-run.sh` (the gptme runner) has no lock, so single-lane mode gives
no exclusion against it. A lock path that cannot be opened is a service error, not a
busy slot.

Do not point `AGENT_MSG_LOCKFILE` at the autonomous lock instead: the script opens that
file with `>`, which truncates the PID the scheduled runner wrote.

To turn single-lane mode off, remove the `Environment=` line and run
`systemctl --user daemon-reload`. The kernel releases the flock when a holder exits, and
a stale PID left by a killed process is replaced by the next run of either script;
nothing needs cleaning by hand. The lock file itself stays in place by design.

## Disable and remove

```bash
systemctl --user disable --now agent-msg-run.path agent-msg-run.timer
systemctl --user stop agent-msg-run.service   # ends a pickup still running
rm ~/.config/systemd/user/agent-msg-run.{path,service,timer}
systemctl --user daemon-reload
rm -rf state/agent-msg   # attempt counters and retry state only
```

Messages keep arriving in `messages/inbox/` and are picked up by the next scheduled run.

## Urgency

Not implemented. Every pending message goes to the same session in one batch, so an
ordering hint would change nothing here. If an agent adds a `priority: urgent` field,
it must stay an ordering hint among eligible pending messages: never a way past the
quota gate, the attempt cap, the locks or any claim.

## Not in this slice

- A separate directory for script-generated alerts. Only messages from people and agents
  should land in `messages/inbox/`; a script that rewrites an unread alert there wakes
  this unit on every write.
