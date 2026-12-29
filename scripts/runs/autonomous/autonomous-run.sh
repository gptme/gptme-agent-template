#!/bin/bash
# Autonomous operation runner template for gptme agents
# This script runs gptme in autonomous mode with conversation history and safety guidelines
#
# CUSTOMIZATION (AGENT_NAME is filled in by scripts/fork.sh; WORKSPACE is detected):
# 1. Update REPO_OWNER/REPO_NAME if using GitHub integration
# 2. Customize the prompt template in the "Create autonomous operation prompt" section
# 3. Adjust SCRIPT_TIMEOUT based on your scheduling needs
#
# CONCURRENT EXECUTION:
# This script does NOT support concurrent execution.
# Multiple simultaneous runs can cause git conflicts and file operation race conditions.
# Implement a lock mechanism if scheduling frequent runs.

set -e  # Exit on error

# === CONFIGURATION (CUSTOMIZE THESE) ===
AGENT_NAME="YourAgent"
WORKSPACE="$(cd "$(dirname "$0")/../../.." && pwd)"
# shellcheck disable=SC2034  # These are template placeholders for users to customize
REPO_OWNER="your-github-username"  # Replace with your GitHub username
# shellcheck disable=SC2034  # These are template placeholders for users to customize
REPO_NAME="your-agent-workspace"  # Replace with your workspace repo name
SCRIPT_TIMEOUT=3000  # 50 minutes in seconds (allows hourly scheduling with buffer)
# ========================================

# `gptme-agent run` leaves this file: somebody asked for this run, so it is not a
# quiet scheduled one. Take it first thing (gptme waits only seconds for that) and
# only once, or every later run would skip the gates too.
if [ -e "$WORKSPACE/state/run-requested" ]; then
    rm -f "$WORKSPACE/state/run-requested"
    echo "Run requested with gptme-agent run"
    FORCE_SESSION=1
fi

# A systemd service does not read ~/.profile, so its PATH lacks the directory
# where pipx and uv put gptme.
export PATH="$PATH:$HOME/.local/bin"

# shellcheck source=scripts/lib/portable.sh disable=SC1091
. "$WORKSPACE/scripts/lib/portable.sh"

# Function to log with timestamp
log() {
    echo "[$(date +'%Y-%m-%d %H:%M:%S')] $*"
}

# Print every descendant pid of $1, children before grandchildren.
descendants() {
    # shellcheck disable=SC2317  # Called by cleanup, not directly
    local child
    # shellcheck disable=SC2317
    for child in $(pgrep -P "$1" 2>/dev/null); do
        echo "$child"
        descendants "$child"
    done
}

# Succeed if any pid in the space-separated list $1 is still running.
any_alive() {
    # shellcheck disable=SC2317  # Called by cleanup, not directly
    local pid
    # shellcheck disable=SC2317
    for pid in $1; do
        kill -0 "$pid" 2>/dev/null && return 0
    done
    # shellcheck disable=SC2317
    return 1
}

# Cleanup function
cleanup() {
    # shellcheck disable=SC2317  # Called by trap, not directly
    log "Cleaning up..."
    # Stop any remaining descendants. gptme runs under `timeout`, so it is a
    # grandchild: signal the whole tree, give it a grace period, then force
    # it, so gptme never outlives the runner or its prompt file.
    # shellcheck disable=SC2317  # Called by trap, not directly
    local pids
    # shellcheck disable=SC2317  # Called by trap, not directly
    pids="$(descendants $$)"
    # shellcheck disable=SC2317  # Called by trap, not directly
    if [ -n "$pids" ]; then
        # shellcheck disable=SC2086  # word-split the pid list
        kill -TERM $pids 2>/dev/null || true
        for _ in 1 2 3 4 5 6 7 8 9 10; do
            any_alive "$pids" || break
            sleep 0.5
        done
        # shellcheck disable=SC2086
        kill -KILL $pids 2>/dev/null || true
    fi
    # Clean up temporary prompt file. Guard the unset case so an early skip
    # (session gate, before PROMPT_FILE is assigned) still exits 0 under set -e.
    # shellcheck disable=SC2317  # Called by trap, not directly
    if [ -n "${PROMPT_FILE:-}" ] && [ -f "$PROMPT_FILE" ]; then
        rm -f "$PROMPT_FILE"
    fi
}

# Ensure cleanup on exit
trap cleanup EXIT
trap 'log "ERROR: Script failed at line $LINENO"' ERR

# Detect scheduled vs manual before any gate. Identify the invocation here so a
# TTY/manual run skips the session gate instead of no-op'ing the README
# "Test Manually" path. RUN_TYPE also feeds the gptme prompt later.
case "$(run_trigger)" in
    manual) RUN_TYPE="Manual" ;;
    *) RUN_TYPE="Scheduled ($(run_trigger))" ;;
esac

# --- Pre-run session gate (from gptme-contrib) ---
# Skip quiet scheduled runs when there's no trigger. Lives in gptme-contrib and
# degrades gracefully when absent: a fresh fork with no contrib checkout still
# runs. Quota gate is intentionally not wired here — it is a Claude-subscription
# check, and this gptme runner is the failover when that subscription is exhausted.
# Bypass: FORCE_SESSION=1, `gptme-agent run`, or a TTY stdin (direct manual run).
# Scheduled systemd/cron invocations have no TTY and still go through the gate.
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
trap 'uncount_failed_run $?; cleanup' EXIT
if [ "${FORCE_SESSION:-0}" = "1" ]; then
    log "FORCE_SESSION=1 — skipping session gate"
elif [ -t 0 ]; then
    log "Manual run (TTY stdin) — skipping session gate"
else
    SESSION_GATE_SCRIPT="$CONTRIB_DIR/runs/autonomous/session-gate.py"
    if [ -f "$SESSION_GATE_SCRIPT" ]; then
        GATE_RC=0
        python3 "$SESSION_GATE_SCRIPT" --workspace "$WORKSPACE" || GATE_RC=$?
        case "$GATE_RC" in
            0) log "Session gate: no trigger — exiting cleanly"; exit 0 ;;
            2) log "Session gate errored (rc=2) — failing open, running anyway" ;;
            *) GATE_COUNTED=1 ;;  # rc=1: a trigger fired, proceed
        esac
    else
        log "session-gate.py not found — skipping session gate"
    fi
fi

# Pull latest changes from remote
log "Pulling latest changes from git..."
cd "$WORKSPACE"
# Compute REPO_DIR after cd so scripts/ always resolves to the workspace repo
REPO_DIR="$(git rev-parse --show-toplevel)"
SCRIPT_DIR="$REPO_DIR/scripts"
export PATH="$REPO_DIR/scripts:$PATH"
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
    log "ERROR: a merge, rebase, cherry-pick or revert is already in progress, resolve it before the next run"
    exit 1
elif ! git symbolic-ref -q HEAD >/dev/null; then
    log "WARNING: the workspace is not on a branch (detached HEAD), so nothing is pulled and new commits are on no branch. Keep the ones made here first (git branch NAME), then go back: git switch BRANCH"
elif ! has_upstream; then
    if [ -n "$(git remote)" ]; then
        # A remote without an upstream is a setup mistake (a push without -u): say so.
        log "WARNING: this branch has no upstream, so nothing is pulled. Set it: git branch -u $(git remote | head -n 1)/$(git symbolic-ref --short -q HEAD)"
    else
        log "This branch has no upstream, nothing to pull"
    fi
elif ! git pull; then
    log "WARNING: Git pull failed, continuing with current state"
    # A conflicting pull (merge or pull.rebase) would leave unmerged files that
    # break every later pull and commit. Abort it and keep the pre-pull state.
    git rebase --abort 2>/dev/null || git merge --abort 2>/dev/null || true
fi
# A pull can exit 0 and still leave conflicts (re-applying an autostash).
# Commits would fail all session, so stop here instead.
if [ -n "$(git diff --name-only --diff-filter=U 2>/dev/null)" ]; then
    log "ERROR: unmerged files in the workspace, resolve them before the next run"
    exit 1
fi

# Generate work queue from task files (if script exists)
if [ -f "$SCRIPT_DIR/generate-work-queue.py" ]; then
    log "Generating work queue from task files..."
    "$SCRIPT_DIR/generate-work-queue.py" 2>&1 || log "⚠️  Work queue generation encountered issues"
fi

# Enable chat history for context continuity
export GPTME_CHAT_HISTORY=true

log "Starting autonomous run (timeout: ${SCRIPT_TIMEOUT}s / 50 minutes)..."
log "Workspace: $WORKSPACE"
log "Run type: $RUN_TYPE"

# Queue file paths (customize queue system as needed)
# shellcheck disable=SC2034  # Template placeholders for agent customization
MANUAL_QUEUE="$WORKSPACE/state/queue-manual.md"
# shellcheck disable=SC2034  # Template placeholders for agent customization
GENERATED_QUEUE="$WORKSPACE/state/queue-generated.md"

PROMPT_FILE=$(mktemp /tmp/autonomous-prompt-XXXXXX)

# Create autonomous operation prompt
# CUSTOMIZE THIS SECTION with your agent's specific workflow and guidelines
cat > "$PROMPT_FILE" <<EOF
You are $AGENT_NAME, running autonomously.

**Current Time**: $(date +%Y-%m-%dT%H:%M%z)
**Run Type**: $RUN_TYPE
**Context Budget**: 200k tokens (use ~160k for work, save ~40k margin for completion)

**Recent Activity**: You have summaries of recent conversations via GPTME_CHAT_HISTORY.
$(unpushed_note)

## Required Workflow

Focus on EXECUTION over planning. Three-step workflow optimized for doing work:

**Step 1**: Quick Loose Ends Check (2-5 min max)
- Check git status, critical notifications only
- Fix only immediate blockers

**Step 2**: Task Selection via CASCADE (5-10 min max)
1. **PRIMARY**: Read state/queue-manual.md "Planned Next" section
   - If empty or missing: Fall back to state/queue-generated.md
2. **SECONDARY**: Check notifications for direct assignments
3. **TERTIARY**: Check workspace tasks if PRIMARY/SECONDARY blocked
4. **COMMIT to task** before completing Step 2

**Step 3**: EXECUTION (20-30 min - the main focus!)
- This is where the real work happens
- Don't stop early - keep working until real blocker or token hint
- Make substantial progress on the selected task
- Verify your work (tests, CI checks, etc.)

**Real Blocker Criteria** (STRICT - all three sources must be blocked):
- Checked PRIMARY → All blocked
- Checked SECONDARY → Nothing actionable
- Checked TERTIARY → All blocked

## Key Principles

- **Verifiable Tasks**: Prioritize tasks with tests/CI/verification
- **Efficient Selection**: <10 tool calls OR 20k tokens for Step 2
- **Token Efficiency**:
  - Read full files when <1000 lines (not partial with head/tail)
  - Filter shell output with grep when expecting large dumps
  - Concise session summaries (5-10 lines) without repeating work queue
- **Absolute Paths**: Always use $WORKSPACE for workspace files

## Git Workflow

**For External Repos**:
- MUST use worktrees for PRs
- MUST read/create/update/comment on PRs
- Never commit directly to master/main on external repos

**For Workspace Repo**:
- Can commit directly to the branch it is on
- Follow Conventional Commits format

## Critical File Operations

**Always use ABSOLUTE PATHS** for workspace files:
- Correct: \`$WORKSPACE/journal/2025-10-19/topic.md\`
- Wrong: \`journal/2025-10-19/topic.md\` (breaks when cwd changes)

**Journal Location**:
- Create in workspace: \`$WORKSPACE/journal/YYYY-MM-DD/topic.md\`
- NEW topics = NEW files with descriptive names
- NEVER create journal/ in external repos

## Session Completion

Keep documentation BRIEF (2-5 min max):
1. Return to workspace: \`cd $WORKSPACE\`
2. **Update work queue**: \`state/queue-manual.md\`
   - One-line "Current Run" status
   - Refresh "Planned Next" (3 tasks)
   - Update timestamp
3. Commit: \`git-safe-commit journal/<today>/*.md state/queue-manual.md -m "docs: session updates" && git push\`
4. Use \`complete\` tool when finished

Begin your autonomous work session now.
EOF

# --- Session identity and lineage ---
# Same contract as autonomous-run-cc.sh: the `Git-Session-Id` trailer on a
# commit and the session record for the run that made it must carry the same
# value. gptme has no --session-id; its conversation id is --name, which also
# names the log directory holding the trajectory. So the runner mints one id,
# uses it as the conversation name, exports it as the trailer, and records the
# session under it after gptme exits (gptme has no Stop hook to do that).
# Opt out with AGENT_SESSION_IDENTITY=0 (records and commits stay unlinked).
GPTME_NAME_ARGS=()
# Never attribute this run's commits to a session inherited from its launcher.
unset GIT_COMMITTER_SESSION_ID
if [ "${AGENT_SESSION_IDENTITY:-1}" = "1" ]; then
    AGENT_SESSION_ID="${AGENT_SESSION_ID:-$(uuidgen 2>/dev/null || python3 -c 'import uuid; print(uuid.uuid4())')}"
    if [ -n "$AGENT_SESSION_ID" ]; then
        export AGENT_SESSION_ID
        GPTME_NAME_ARGS=(--name "$AGENT_SESSION_ID")
        export GIT_COMMITTER_SESSION_ID="$AGENT_SESSION_ID"
        export AGENT_SESSION_LABEL="${AGENT_SESSION_LABEL:-${AGENT_SESSION_ID:0:4}}"
        # AGENT_DISPATCH_KIND is not defaulted: SessionRecord.dispatch_kind is the
        # closed set of child-spawn mechanisms and drops systemd/manual to null;
        # the trigger lives only in the cause object. A real spawner may set it.
        # Dispatch cause: `post_session` reads these names from the environment.
        DISPATCH_CAUSE_KIND="$(run_trigger)"
        export AGENT_DISPATCH_ID="${AGENT_DISPATCH_ID:-${INVOCATION_ID:-$$}}"
        # AGENT_PARENT_SESSION_ID is passed through, never defaulted: inventing
        # a parent would fabricate lineage.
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
export AGENT_SESSION_TYPE="${AGENT_SESSION_TYPE:-autonomous}"
export START_COMMIT
START_COMMIT="$(git rev-parse HEAD 2>/dev/null || true)"

# Record the session under AGENT_SESSION_ID via the shared post-session hook,
# pointing it at gptme's trajectory for the conversation named above. Searches
# gptme's log roots for that exact name; the id is a fresh UUID, so a match is
# this run's log. Never fails the run: a missing hook, log, or gptme-sessions
# only costs the record.
record_session() {
    [ -n "${AGENT_SESSION_ID:-}" ] && [ "${#GPTME_NAME_ARGS[@]}" -gt 0 ] || return 0
    local hook="$WORKSPACE/.claude/hooks/post-session.py"
    [ -f "$hook" ] || { log "post-session hook not found — no session record"; return 0; }
    local root transcript=""
    for root in "${GPTME_LOGS_HOME:-}" "${XDG_DATA_HOME:+$XDG_DATA_HOME/gptme/logs}" \
        "$HOME/.local/share/gptme/logs" "$HOME/Library/Application Support/gptme/logs"; do
        if [ -n "$root" ] && [ -f "$root/$AGENT_SESSION_ID/conversation.jsonl" ]; then
            transcript="$root/$AGENT_SESSION_ID/conversation.jsonl"
            break
        fi
    done
    if [ -z "$transcript" ]; then
        log "WARN: no gptme log for conversation $AGENT_SESSION_ID — no session record"
        return 0
    fi
    python3 -c '
import json, sys

session_id, transcript = sys.argv[1:3]
print(json.dumps({
    "hook_event_name": "Stop",
    "harness": "gptme",
    "session_id": session_id,
    "transcript_path": transcript,
}))
' "$AGENT_SESSION_ID" "$transcript" | python3 "$hook" || true
}

# Run gptme with the autonomous prompt (with timeout)
log "Starting gptme session..."
# The @ makes gptme put the file's text into the message. Without it, gptme 0.36
# and later send only the file's name.
run_with_timeout "$SCRIPT_TIMEOUT" gptme --non-interactive "${GPTME_NAME_ARGS[@]}" "@$PROMPT_FILE" 2>&1 || EXIT_CODE=$?
EXIT_CODE=${EXIT_CODE:-0}
record_session

# Safety net: push what the session committed. A failure is in the log, and the
# next session is told (unpushed_note above).
push_branch || true

# Check exit status
if [ "$EXIT_CODE" -eq 0 ]; then
    log "Autonomous run completed successfully"
    exit 0
elif [ "$EXIT_CODE" -eq 124 ]; then
    log "WARNING: Autonomous run timed out after ${SCRIPT_TIMEOUT}s"
    exit 124
else
    log "ERROR: Autonomous run failed with exit code $EXIT_CODE"
    exit "$EXIT_CODE"
fi
