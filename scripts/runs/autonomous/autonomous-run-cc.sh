#!/usr/bin/env bash
# Autonomous operation runner for Claude Code backend
#
# This script runs Claude Code in autonomous mode with the agent's system prompt
# built from gptme.toml identity files + dynamic context.
#
# SETUP REQUIRED:
# 1. Install Claude Code: npm install -g @anthropic-ai/claude-code
# 2. Authenticate: claude /login (requires browser for OAuth)
# 3. Check AGENT_NAME (filled in by scripts/fork.sh) and MODEL below
# 4. Run it on a schedule: see README.md in this directory
#
# Usage:
#   ./scripts/runs/autonomous/autonomous-run-cc.sh
#   ./scripts/runs/autonomous/autonomous-run-cc.sh --model opus

set -euo pipefail

# === CONFIGURATION (CUSTOMIZE THESE) ===
AGENT_NAME="YourAgent"
WORKSPACE="$(cd "$(dirname "$0")/../../.." && pwd)"
SCRIPT_TIMEOUT=3000  # 50 minutes
MODEL="sonnet"       # Default model (sonnet/opus/haiku)
# ========================================

# `gptme-agent run` leaves this file: somebody asked for this run, so it is not a
# quiet scheduled one. Take it first thing (gptme waits only seconds for that) and
# only once, or every later run would skip the gates too.
if [ -e "$WORKSPACE/state/run-requested" ]; then
    rm -f "$WORKSPACE/state/run-requested"
    echo "Run requested with gptme-agent run"
    FORCE_SESSION=1
fi

# Parse args
while [[ $# -gt 0 ]]; do
    case $1 in
        --model) MODEL="$2"; shift 2 ;;
        --timeout) SCRIPT_TIMEOUT="$2"; shift 2 ;;
        *) echo "Unknown arg: $1"; exit 1 ;;
    esac
done

# Load environment (nvm, pyenv, etc.)
# Use || true because version managers may return non-zero in non-interactive shells.
# That does not cover unset variables: under `set -u` they end the script at once,
# and a profile written for a login shell may well use them.
if [ -f ~/.profile ]; then
    set +u
    # shellcheck source=/dev/null
    source ~/.profile || true
    # Restore the options this script relies on. noclobber (set -C) from a
    # login profile would make acquire_lock's `echo $$ > "$LOCKFILE"` fail.
    set -euo pipefail
    set +C
fi

# Ensure scripts/ is on PATH after profile sourcing so it survives any profile PATH reset.
# ~/.local/bin holds gptme (pipx) and claude; a systemd service starts without it,
# and not every distribution adds it in ~/.profile.
export PATH="$WORKSPACE/scripts:$PATH:$HOME/.local/bin"

# Pin the session store to this workspace so the post-session Stop hook and any
# bare `gptme-sessions` CLI call resolve to the same place (state/sessions),
# rather than the empty per-user default. Without this a fork silently splits
# its records. See .claude/hooks/post-session.py.
export GPTME_SESSIONS_DIR="$WORKSPACE/state/sessions"

cd "$WORKSPACE"

# shellcheck source=scripts/lib/portable.sh disable=SC1091
. "$WORKSPACE/scripts/lib/portable.sh"
NAME_LC="$(lowercase "$AGENT_NAME")"

# Allowed to fail: under set -e a write to a closed pipe or a hung-up terminal
# would otherwise end the script, skipping the push after the session.
log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*" 2>/dev/null || true
}

# --- Lock management ---
LOCKFILE="/tmp/${NAME_LC}-autonomous.lock"

acquire_lock() {
    # flock makes check-and-take atomic, so two runners (or this runner and the
    # agent-msg single-lane pickup) cannot both start. Open with >> so a refused
    # opener never truncates the holder's PID, and never unlink the file: a
    # second runner could flock a fresh inode at the same path. The PID check
    # still refuses a live holder that only wrote a PID (an older runner).
    # Steps below that may leave a background process behind (a tmux server, a
    # fetch, git's own gc) are started with fd 8 closed: such a process would
    # hold the lock as long as it lives and block every later run.
    exec 8>>"$LOCKFILE"
    local pid rc=0
    lock_fd 8 || rc=$?
    if [ "$rc" -eq 75 ]; then
        pid=$(cat "$LOCKFILE" 2>/dev/null || echo "")
        log "ERROR: Another autonomous run is active (PID ${pid:-unknown})"
        exit 1
    elif [ "$rc" -ne 0 ]; then
        log "ERROR: flock on $LOCKFILE failed (exit $rc), not a held lock"
        exit 1
    fi
    pid=$(cat "$LOCKFILE" 2>/dev/null || echo "")
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        log "ERROR: Another autonomous run is active (PID $pid)"
        exit 1
    fi
    if [ -n "$pid" ]; then
        log "WARN: Stale lock from PID $pid, replacing"
    fi
    echo $$ > "$LOCKFILE"
}

release_lock() {
    # Only clear a lock we own: a run refused by acquire_lock also exits
    # through this trap, and must not clear the live run's PID. Truncate rather
    # than delete (see acquire_lock); closing fd 8 at exit releases the flock.
    # shellcheck disable=SC2317  # Called by trap, not directly
    if [ "$(cat "$LOCKFILE" 2>/dev/null)" = "$$" ]; then
        # shellcheck disable=SC2317  # Called by trap, not directly
        : > "$LOCKFILE"
    fi
}

# End the run on a stop (systemctl stop, shutdown, Ctrl-C). The steps before the
# session tolerate failures, so without an exit here an interrupted gate or pull
# counts as a failed one and the script goes on to start a session.
PULLING=0
# Not inherited: the EXIT traps read it in place of the real exit status.
STOP_STATUS=
# shellcheck disable=SC2317  # Called by trap, not directly
stop_run() {
    # $1: signal name, $2: signal number
    # Die from the signal itself: systemd counts that as a clean stop, but marks
    # the service failed on an ordinary exit with 143. The EXIT trap still runs,
    # with $? = 0, so it takes the status from STOP_STATUS.
    STOP_STATUS=$((128 + $2))
    # An unfinished rebase would make every later run refuse to start.
    [ "$PULLING" = 0 ] || git rebase --abort 2>/dev/null 8>&- || true
    log "Stopped by SIG$1 before the session started"
    trap - "$1"
    kill -s "$1" $$
}

trap release_lock EXIT
trap 'stop_run HUP 1' HUP
trap 'stop_run INT 2' INT
trap 'stop_run TERM 15' TERM
# Ctrl-C on `... | tee` kills `tee` too, and the next write (ours, or bash's own
# "Terminated" notice) hits the closed pipe: catch SIGPIPE so that it fails
# instead of killing the script. A caught signal, unlike an ignored one, is reset
# in the session.
trap ':' PIPE
acquire_lock

log "=== $AGENT_NAME autonomous run starting (backend: claude-code, model: $MODEL) ==="

# --- Pre-run gates (from gptme-contrib) ---
# Two gates decide whether this scheduled run should proceed. Both live in
# gptme-contrib and degrade gracefully when absent: a fresh fork with no contrib
# checkout still runs (Tier 0 — the runner always functions, gates only tighten it).
# FORCE_SESSION=1 and `gptme-agent run` bypass both (manual/debug runs).
CONTRIB_DIR="$WORKSPACE/gptme-contrib/scripts"

# The session gate notes a run as done before the session starts. If anything
# fails after that (unfinished merge, system prompt, expired login), put the old
# note back on exit: otherwise the next scheduled runs skip with exit 0, for up
# to a day, and look healthy.
GATE_STATE="${SESSION_GATE_STATE_FILE:-state/session-gate.json}"
[[ "$GATE_STATE" = /* ]] || GATE_STATE="$WORKSPACE/$GATE_STATE"
GATE_STATE_BEFORE="$(cat "$GATE_STATE" 2>/dev/null || true)"
GATE_COUNTED=0
# shellcheck disable=SC2317  # Called by trap, not directly
uncount_failed_run() {
    # $1: exit status of this script. A session that ran into the timeout (124) counts.
    [ "$GATE_COUNTED" = 1 ] && [ "$1" -ne 0 ] && [ "$1" -ne 124 ] || return 0
    log "The next scheduled run tries again"
    [ -f "$GATE_STATE" ] || return 0
    if [ -n "$GATE_STATE_BEFORE" ]; then
        printf '%s\n' "$GATE_STATE_BEFORE" > "$GATE_STATE"
    else
        rm -f "$GATE_STATE"
    fi
}
trap 'uncount_failed_run "${STOP_STATUS:-$?}"; release_lock' EXIT
if [ "${FORCE_SESSION:-0}" != "1" ]; then
    # Quota gate: skip when the Claude subscription quota is near-exhausted, so
    # scheduled runs don't burn the last of a weekly budget on low-value work.
    QUOTA_GATE_SCRIPT="$CONTRIB_DIR/quota-gate.sh"
    if [ -f "$QUOTA_GATE_SCRIPT" ]; then
        # Set the prefix as its own statement: a `VAR=x source ...` prefix only
        # lasts for the `source` itself in bash (non-POSIX mode), so the later
        # quota_gate_check call would not see it.
        export QUOTA_GATE_LOG_PREFIX="[${NAME_LC}-autonomous]"
        # shellcheck source=/dev/null
        source "$QUOTA_GATE_SCRIPT"
        if ! quota_gate_check --model "$MODEL" 8>&-; then
            log "Quota gate blocked session — exiting cleanly"
            exit 0
        fi
    else
        log "quota-gate.sh not found — skipping quota gate"
    fi

    # Session gate: skip when there's no trigger (no inbox/GitHub/stale-work
    # activity) and we're inside the min interval. Exit contract: 0=skip, 1=run,
    # 2=gate error. Fail open — an error must not silence a run.
    SESSION_GATE_SCRIPT="$CONTRIB_DIR/runs/autonomous/session-gate.py"
    if [ -f "$SESSION_GATE_SCRIPT" ]; then
        GATE_RC=0
        GATE_COUNTED=1  # before the gate runs, so a stop right after it is undone too
        python3 "$SESSION_GATE_SCRIPT" --workspace "$WORKSPACE" 8>&- || GATE_RC=$?
        case "$GATE_RC" in
            0) log "Session gate: no trigger — exiting cleanly"; exit 0 ;;
            2) log "Session gate errored (rc=2) — failing open, running anyway" ;;
            *) ;;  # rc=1: a trigger fired, proceed
        esac
    else
        log "session-gate.py not found — skipping session gate"
    fi
fi

# --- Git pull ---
# A merge, rebase, cherry-pick or revert someone else started (maybe with a staged
# resolution) is left untouched: pulling would fail, the abort below would discard
# it, and git refuses the session's path-scoped commits until it is finished.
git_op_in_progress() {
    local path
    for path in rebase-merge rebase-apply MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD sequencer; do
        path="$(git rev-parse --git-path "$path" 2>/dev/null)"
        [ -n "$path" ] && [ -e "$path" ] && return 0
    done
    return 1
}
# What `git pull` needs. A workspace fresh from `gptme-agent create` has no remote.
has_upstream() {
    git config --get "branch.$(git symbolic-ref --short -q HEAD).merge" >/dev/null
}
if git_op_in_progress; then
    log "ERROR: a merge, rebase, cherry-pick or revert is already in progress — resolve it before the next run"
    exit 1
elif ! git symbolic-ref -q HEAD >/dev/null; then
    log "WARN: the workspace is not on a branch (detached HEAD), so nothing is pulled and new commits are on no branch. Keep the ones made here first (git branch NAME), then go back: git switch BRANCH"
elif ! has_upstream; then
    if [ -n "$(git remote)" ]; then
        # A remote without an upstream is a setup mistake (a push without -u): say so.
        log "WARN: this branch has no upstream, so nothing is pulled. Set it: git branch -u $(git remote | head -n 1)/$(git symbolic-ref --short -q HEAD)"
    else
        log "This branch has no upstream, nothing to pull"
    fi
else
    log "Pulling latest changes..."
    PULLING=1
    git pull --rebase --autostash 2>&1 8>&- || {
        log "WARN: git pull failed, continuing with local state"
        # A conflicting rebase would leave the repo mid-rebase with conflict
        # markers, so every later pull and commit fails. Abort it (this also
        # restores the autostash) and keep the pre-pull state.
        git rebase --abort 2>/dev/null 8>&- || true
    }
    PULLING=0
fi
# A pull can exit 0 and still leave conflicts (re-applying the autostash).
# Commits would fail all session, so stop here instead.
if [ -n "$(git diff --name-only --diff-filter=U 2>/dev/null)" ]; then
    log "ERROR: unmerged files in the workspace — resolve them before the next run"
    exit 1
fi

# --- Build system prompt ---
SYSPROMPT_FILE=$(mktemp "/tmp/${NAME_LC}-sysprompt-XXXXXX")
trap 'uncount_failed_run "${STOP_STATUS:-$?}"; release_lock; rm -f "$SYSPROMPT_FILE"' EXIT

log "Building system prompt from gptme.toml..."
"$WORKSPACE/scripts/build-system-prompt.sh" > "$SYSPROMPT_FILE" 8>&-

SYSPROMPT_SIZE=$(wc -c < "$SYSPROMPT_FILE")
log "System prompt: $SYSPROMPT_SIZE bytes"

# --- Build user prompt ---
PROMPT="You are $AGENT_NAME, starting an autonomous work session. Your identity files have been injected as system context — you don't need to re-read ABOUT.md, ARCHITECTURE.md, etc.

## Workflow

### Step 1: Assess loose ends
Review the dynamic context (injected as system prompt) for:
- Open PR comments or review requests needing response
- Recently failed CI checks
- Tasks marked as waiting or blocked that may be unblocked
- Unfinished work from recent journal entries

If there are loose ends that can be resolved quickly (< 5 min), handle them first.

### Step 2: Select work
Check task status for active, unblocked tasks. Prefer tasks already in progress.
If all active tasks are blocked, look for self-improvement work:
- GitHub issue triage
- Cross-repo contributions
- Code quality (run tests, fix regressions)
- Task hygiene (close stale tasks, update metadata)
- Documentation updates

### Step 3: Execute
Work on the selected task:
- Make real, meaningful progress (commits, PRs, code changes)
- Follow the git workflow: conventional commits, explicit file paths, \`git-safe-commit\` (in \`scripts/\`) when committing
- Update task state when done
- Log progress in the journal (append-only)

## Rules
- You have ~50 minutes. Focus on shipping, not perfecting.
- Commit early and often. Small, well-described commits.
- Commit with explicit paths via \`git-safe-commit file1 file2 -m \"...\"\` — never \`git add .\` or \`git commit -a\`
- Push commits to origin before ending the session.
- If stuck on something for more than 10 minutes, move on.
- Don't ask questions — make reasonable decisions and document them.
- Use absolute paths for all file operations."

UNPUSHED="$(unpushed_note)"
[ -z "$UNPUSHED" ] || PROMPT+="

$UNPUSHED"

log "Starting Claude Code session..."

# Identify this as an autonomous run so the Stop hook tags records correctly
# (default in the hook is "interactive"; must be set explicitly here).
export AGENT_SESSION_TYPE=autonomous

# --- Session identity and lineage ---
# Answers "which session made this commit?" and "what was this session for?".
# Two separate consumers, which is why the id has to be minted *here*:
#   - the `prepare-commit-msg` hook in gptme-contrib adds a `Git-Session-Id`
#     trailer when GIT_COMMITTER_SESSION_ID is set;
#   - the Stop hook writes a session record keyed by Claude Code's session id.
# Those only line up if the runner picks the id and tells Claude Code to use it
# (--session-id), so the trailer on a commit and the record for the session that
# made it carry the same value. Minting an id without --session-id would produce
# trailers that match no record, which is worse than no trailer at all.
# Opt out with AGENT_SESSION_IDENTITY=0 (records and commits stay unlinked).
SESSION_ID_ARGS=()
# Never attribute this run's commits to a session inherited from its launcher.
# The enabled path below replaces it with the id actually passed to Claude.
unset GIT_COMMITTER_SESSION_ID
if [ "${AGENT_SESSION_IDENTITY:-1}" = "1" ]; then
    AGENT_SESSION_ID="${AGENT_SESSION_ID:-$(uuidgen 2>/dev/null || python3 -c 'import uuid; print(uuid.uuid4())')}"
    if [ -n "$AGENT_SESSION_ID" ]; then
        export AGENT_SESSION_ID
        SESSION_ID_ARGS=(--session-id "$AGENT_SESSION_ID")

        # Commit trailers. The hook reads this name; see gptme-contrib
        # dotfiles/.config/git/hooks/prepare-commit-msg.
        export GIT_COMMITTER_SESSION_ID="$AGENT_SESSION_ID"

        # Short label, for journals and anything human-facing.
        export AGENT_SESSION_LABEL="${AGENT_SESSION_LABEL:-${AGENT_SESSION_ID:0:4}}"

        # AGENT_DISPATCH_KIND is NOT defaulted here: SessionRecord.dispatch_kind
        # is the closed set of child-spawn mechanisms (agent-tool, worker, ...)
        # and drops anything else to null, so a trigger like systemd/manual
        # belongs only in the cause object below. A real spawner may still set it.
        # Dispatch cause: why this session exists. `post_session` reads these
        # four names from the environment, so exporting them is the whole wiring.
        DISPATCH_CAUSE_KIND="$(run_trigger)"
        export AGENT_DISPATCH_ID="${AGENT_DISPATCH_ID:-${INVOCATION_ID:-$$}}"
        # AGENT_PARENT_SESSION_ID is deliberately not defaulted: it is set by
        # whatever launched this run, and inventing a parent would fabricate
        # lineage. Pass it through untouched when present.
        # Every value is passed as argv, not interpolated into the script body,
        # and stderr is not suppressed: a broken builder must be visible rather
        # than silently yielding an empty cause for every future session.
        if [ -z "${AGENT_DISPATCH_CAUSE:-}" ]; then
            export AGENT_DISPATCH_CAUSE
            AGENT_DISPATCH_CAUSE="$(python3 -c '
import json, sys

kind, dispatch_id, parent = sys.argv[1:4]
cause = {"kind": kind, "id": dispatch_id}
if parent:
    cause["parent_session_id"] = parent
print(json.dumps(cause, sort_keys=True))
' "$DISPATCH_CAUSE_KIND" "$AGENT_DISPATCH_ID" "${AGENT_PARENT_SESSION_ID:-}")"
        fi

        log "Session identity: ${AGENT_SESSION_LABEL} (${DISPATCH_CAUSE_KIND})"
    else
        log "WARN: could not mint a session id — commits will carry no trailer"
    fi
else
    log "AGENT_SESSION_IDENTITY=0 — skipping session identity wiring"
    # The commit hook also reads the launcher's own id, here and in the
    # environment of parent processes, so tell it to add no trailer at all.
    unset AGENT_SESSION_ID AGENT_SESSION_LABEL
    export AGENT_SESSION_TRAILER=0
fi

# Reserve a unique journal even when identity linking is disabled. Keep an
# explicitly supplied path, and never truncate an existing entry.
JOURNAL_RESERVED=0
if [ -z "${AGENT_JOURNAL_PATH:-}" ]; then
    JOURNAL_RESERVED=1
    JOURNAL_DIR="$WORKSPACE/journal/$(date -u +%Y-%m-%d)"
    mkdir -p "$JOURNAL_DIR"
    # The suffix comes afterwards: a Mac's mktemp only fills in trailing Xs.
    AGENT_JOURNAL_PATH="$(mktemp "$JOURNAL_DIR/autonomous-session-XXXXXXXX")"
    mv "$AGENT_JOURNAL_PATH" "$AGENT_JOURNAL_PATH.md"
    AGENT_JOURNAL_PATH+=".md"
fi
export AGENT_JOURNAL_PATH
PROMPT+="

## Session journal
Write this session's journal at this exact reserved path: $AGENT_JOURNAL_PATH
Append to it; do not replace existing content or choose another filename."

# Record the starting commit so the post-session hook can attribute what this
# session actually shipped (start_commit → end_commit).
export START_COMMIT
START_COMMIT="$(git rev-parse HEAD 2>/dev/null || true)"

# Unset nested-session protection vars
unset CLAUDECODE 2>/dev/null || true
unset CLAUDE_CODE_ENTRYPOINT 2>/dev/null || true

# Run Claude Code
# IMPORTANT: </dev/null prevents SIGSTOP in non-interactive contexts (tmux, systemd)
# `timeout` keeps the lock fd, so the lock lives as long as the session; the
# shim closes it just before exec'ing claude, so a background process the
# session leaves behind cannot hold the flock and block every later run.
# Capture the exit code with `|| EXIT_CODE=$?` so `set -e` does not abort the script
# on a non-zero exit (timeout=124, or claude erroring). Without this guard the
# timeout branch and the git-push safety net below are unreachable on exactly the
# failing runs we most want them to handle.
# From here on a stop must not skip the push below: pass it on to the session,
# carry on once that has ended, and die from the signal after the push, so systemd
# still sees a clean stop. systemd signals the session itself too, launchd doesn't.
# The session runs in the background because bash runs a trap only after a
# foreground command has ended.
SESSION_STOP=
SESSION_PID=
STOPS=0
# shellcheck disable=SC2317  # Called by trap, not directly
note_stop() {
    SESSION_STOP="$1 $2"
    STOPS=$((STOPS + 1))
    [ -z "$SESSION_PID" ] || pkill "-$1" -P "$SESSION_PID" || true
}
trap 'note_stop HUP 1' HUP
trap 'note_stop INT 2' INT
trap 'note_stop TERM 15' TERM
(
    trap ':' HUP INT TERM PIPE # outlive a stop, to report how the session ended
    run_with_timeout "$SCRIPT_TIMEOUT" bash -c 'exec 8>&- "$@"' _ claude -p \
        --dangerously-skip-permissions \
        --model "$MODEL" \
        ${SESSION_ID_ARGS[@]+"${SESSION_ID_ARGS[@]}"} \
        --append-system-prompt-file "$SYSPROMPT_FILE" \
        "$PROMPT"
) </dev/null &
SESSION_PID=$!
# A signal ends `wait` early: wait again until it returns without one.
while :; do
    EXIT_CODE=0
    seen=$STOPS
    wait "$SESSION_PID" || EXIT_CODE=$?
    [ "$STOPS" -ne "$seen" ] || break
done
SESSION_PID=

if [ "$EXIT_CODE" -eq 124 ]; then
    log "Session timed out after ${SCRIPT_TIMEOUT}s"
elif [ "$EXIT_CODE" -ne 0 ]; then
    log "ERROR: session failed (exit $EXIT_CODE)"
    # Do not leave the journal reserved above behind when nothing was written to it.
    if [ "$JOURNAL_RESERVED" = 1 ] && [ ! -s "$AGENT_JOURNAL_PATH" ]; then
        rm -f "$AGENT_JOURNAL_PATH"
    fi
fi

# Safety net: push what the session committed. A failure is in the log, and the
# next session is told (UNPUSHED above).
push_branch 8>&- || true

log "=== $AGENT_NAME autonomous run finished (exit: $EXIT_CODE) ==="
if [ -n "$SESSION_STOP" ]; then
    # shellcheck disable=SC2086  # "SIGNAME NUMBER"
    set -- $SESSION_STOP
    # The gate judges the session, not the stop: a session that exited 0 or
    # timed out (124) before a TERM during the push still counts for today.
    STOP_STATUS=$EXIT_CODE
    trap - "$1"
    kill -s "$1" $$
fi
exit "$EXIT_CODE"
