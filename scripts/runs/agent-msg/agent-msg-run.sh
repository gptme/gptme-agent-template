#!/usr/bin/env bash
# Event-driven inbox pickup: one bounded session for pending agent messages.
#
# Triggered by agent-msg-run.path (a message landed in messages/inbox/) and by
# agent-msg-run.timer (retry while a session held the slot). Both start the
# oneshot service that runs this script, so there is one code path.
#
# Contract:
#   - One agent-message session at a time (non-blocking flock). A second
#     trigger exits 0 immediately; the retry timer picks the message up later.
#   - Nothing pending -> exit 0 without starting a model session.
#   - A message is dispatched at most AGENT_MSG_MAX_ATTEMPTS times. A handler
#     that ends without `reply` or `ack` (see TOOLS.md) would otherwise be
#     relaunched on every retry forever.
#   - A session that failed (API outage, expired login, usage limit) handled
#     nothing, so it uses up no attempt. Retries after it wait longer each time.
#   - Every dispatch logs msg_ts (from the file name) and launched_at so the
#     send->pickup latency can be read from the journal. See README.md.
#
# SETUP: check AGENT_NAME (filled in by scripts/fork.sh), then install the three
# agent-msg-run.*.example units
# (see README.md in this directory).

set -euo pipefail

# === CONFIGURATION (CUSTOMIZE THESE) ===
AGENT_NAME="YourAgent"
WORKSPACE="$(cd "$(dirname "$0")/../../.." && pwd)"
MODEL="${AGENT_MSG_MODEL:-sonnet}"
SCRIPT_TIMEOUT="${AGENT_MSG_TIMEOUT:-1200}" # 20 minutes
MAX_ATTEMPTS="${AGENT_MSG_MAX_ATTEMPTS:-3}"
GPTMAIL_BIN="${GPTMAIL_BIN:-gptmail}"
CLAUDE_BIN="${CLAUDE_BIN:-claude}"
# Optional overrides for agents with custom pending filters or session launchers.
PENDING_CMD="${AGENT_MSG_PENDING_CMD:-}"
RUN_CMD="${AGENT_MSG_RUN_CMD:-}"
# Optional separate quota ceiling for inbox runs. Unset = the gate's own default
# (or QUOTA_GATE_WEEKLY_THRESHOLD from the service), the same as the autonomous
# runner. Set AGENT_MSG_QUOTA_WEEKLY_THRESHOLD=1.00 to let operator mail run until
# the weekly quota is used up. Set AGENT_MSG_QUOTA_GATE=0 to disable quota gating
# for inbox runs.
QUOTA_GATE_ENABLED="${AGENT_MSG_QUOTA_GATE:-1}"
QUOTA_WEEKLY_THRESHOLD="${AGENT_MSG_QUOTA_WEEKLY_THRESHOLD:-}"
# =======================================

# shellcheck source=scripts/lib/portable.sh disable=SC1091
. "$WORKSPACE/scripts/lib/portable.sh"
NAME_LC="$(lowercase "$AGENT_NAME")"
STATE_DIR="${AGENT_MSG_STATE_DIR:-$WORKSPACE/state/agent-msg}"
LOCKFILE="${AGENT_MSG_LOCKFILE:-/tmp/${NAME_LC}-agent-msg.lock}"
# Single-lane mode (opt-in): share the scheduled autonomous run's lock, so a
# message session and a scheduled session never overlap. See README.md.
SINGLE_LANE="${AGENT_MSG_SINGLE_LANE:-0}"
AUTONOMOUS_LOCKFILE="${AGENT_MSG_AUTONOMOUS_LOCKFILE:-/tmp/${NAME_LC}-autonomous.lock}"
QUOTA_GATE_SCRIPT="${AGENT_MSG_QUOTA_GATE_SCRIPT:-$WORKSPACE/gptme-contrib/scripts/quota-gate.sh}"

log() { echo "[$(date -u +'%Y-%m-%dT%H:%M:%SZ')] $*"; }

cd "$WORKSPACE"
mkdir -p "$STATE_DIR/attempts"

# --- Single slot -----------------------------------------------------------
# Helpers that may leave a background process behind (a tmux server, a fetch) are
# started with the lock fds closed: such a process would hold the slot as long as
# it lives. systemd ends it with the unit; a run by hand does not.
exec 9>"$LOCKFILE"
SLOT_RC=0
lock_fd 9 || SLOT_RC=$?
if [ "$SLOT_RC" -eq 75 ]; then
    log "slot occupied: another agent-message session is running; the retry timer will re-check"
    exit 0
elif [ "$SLOT_RC" -ne 0 ]; then
    log "ERROR: flock on $LOCKFILE failed (exit $SLOT_RC); not launching"
    exit 1
fi

# --- Discovery -------------------------------------------------------------
PENDING_RAW=()
if [ -n "$PENDING_CMD" ]; then
    # Custom pending command: must print one inbox filename per line. A name printed
    # twice would be counted twice, so keep the first; a failed step in a pipeline
    # must not read as an empty inbox.
    PENDING_OUT="$(AGENT_NAME="$AGENT_NAME" bash -o pipefail -c "$PENDING_CMD" 2>&1 9>&-)" || {
        log "ERROR: AGENT_MSG_PENDING_CMD failed (exit $?; it must exit 0 when nothing is pending): $PENDING_OUT"
        exit 1
    }
    while IFS= read -r p; do PENDING_RAW+=("$p"); done < <(printf '%s\n' "$PENDING_OUT" | sed '/^[[:space:]]*$/d' | awk '!seen[$0]++')
else
    # `pending` applies messages/no-reply-subject-patterns and the reply window, so
    # this script and an interactive session agree on what is owed.
    PENDING_OUT="$(AGENT_NAME="$AGENT_NAME" "$GPTMAIL_BIN" agent pending 2>&1 9>&-)" || {
        log "ERROR: '$GPTMAIL_BIN agent pending' failed: $PENDING_OUT"
        exit 1
    }
    # Rows look like: "  <file>.md  from <sender>: <subject>"
    while IFS= read -r p; do PENDING_RAW+=("$p"); done < <(printf '%s\n' "$PENDING_OUT" | sed -nE 's/^[[:space:]]+([^[:space:]]+\.md)[[:space:]]+from .*/\1/p')
    # A peer controls the subject, and a newline in it can forge a row. The header
    # counts the real rows, so a surplus row means the listing is forged: refuse it,
    # because a forged row can name any real inbox file, including one `pending`
    # suppressed on purpose (no-reply patterns, reply window, already acked).
    EXPECTED="$(printf '%s\n' "$PENDING_OUT" | sed -nE '1s/^([0-9]+) message\(s\) awaiting reply:.*/\1/p')"
    if { [ -n "$EXPECTED" ] || [ "${#PENDING_RAW[@]}" -gt 0 ]; } && [ "${#PENDING_RAW[@]}" != "${EXPECTED:-}" ]; then
        # Fail closed on purpose: one stuck run is cheaper than a paid, permission-skipping
        # session launched on a forged name. Name the rows so an operator can find the
        # message whose subject carries the newline and ack it by hand.
        log "ERROR: pending lists ${#PENDING_RAW[@]} rows but its header says '${EXPECTED:-none}'; a subject may have forged rows. Not launching. Rows seen: $(printf '%q ' ${PENDING_RAW[@]+"${PENDING_RAW[@]}"}). Find the message whose subject spans lines and ack it by hand"
        exit 1
    fi
fi
# Rows that pass are also name-checked: the generated shape, and a file in the
# inbox. Anything else would reach path joins, counters and the prompt unchecked.
# gptmail keeps Unicode letters in the sender and subject, so allow letters, marks
# and digits of any script, - and _. In python3, because what [[:punct:]] matches
# depends on the locale, and a Mac has no C.UTF-8: invisible characters would pass.
is_message_name() {
    python3 -X utf8 -c '
import re, sys, unicodedata
match = re.fullmatch(r"[0-9]{8}-[0-9]{6}-[0-9]{6}-(.+)\.md", sys.argv[1])
ok = match and all(c in "-_" or unicodedata.category(c)[0] in "LMN" for c in match[1])
sys.exit(not ok)
' "$1"
}
PENDING=()
for p in ${PENDING_RAW[@]+"${PENDING_RAW[@]}"}; do
    if is_message_name "$p" && [ -f "$WORKSPACE/messages/inbox/$p" ]; then
        PENDING+=("$p")
    else
        log "ignoring pending row with an invalid or missing message file name: $(printf '%q' "$p")"
    fi
done

# --- Attempt cap -----------------------------------------------------------
# Forget attempt counters for messages that are no longer pending. This runs
# before the empty-list return so the last handled message's counter goes too.
for f in "$STATE_DIR"/attempts/*; do
    [ -e "$f" ] || continue
    keep=0
    for p in ${PENDING[@]+"${PENDING[@]}"}; do [ "$(basename "$f")" = "$p" ] && keep=1; done
    [ "$keep" -eq 1 ] || rm -f "$f"
done

if [ "${#PENDING[@]}" -eq 0 ]; then
    rm -f "$STATE_DIR/one-at-a-time"
    log "nothing pending"
    exit 0
fi

# Read-only here: counters are only written after the prompt is built, so a
# failing build cannot burn attempts for messages that never reached a session.
DISPATCH=()
for p in "${PENDING[@]}"; do
    n=0
    [ -f "$STATE_DIR/attempts/$p" ] && n="$(cat "$STATE_DIR/attempts/$p")"
    [[ "$n" =~ ^[0-9]+$ ]] || n=0
    if [ "$n" -ge "$MAX_ATTEMPTS" ]; then
        log "STUCK: $p was dispatched $n times and is still pending; reply or ack it by hand"
        continue
    fi
    DISPATCH+=("$p")
done

if [ "${#DISPATCH[@]}" -eq 0 ]; then
    rm -f "$STATE_DIR/one-at-a-time"
    log "all pending messages hit the attempt cap; not launching"
    exit 0
fi

# A batch timed out or kept failing, maybe because of one message. Take turns in
# rounds, oldest first, so that message cannot hold up the others. The file lists
# who still has a turn in this round; messages that arrive meanwhile wait for the
# next one, so a steady stream of them cannot hold up an older message either.
ROUND=()
if [ -f "$STATE_DIR/one-at-a-time" ]; then
    while IFS= read -r name; do
        for p in "${DISPATCH[@]}"; do
            if [ "$p" = "$name" ]; then ROUND+=("$p"); fi
        done
    done <"$STATE_DIR/one-at-a-time"
    if [ "${#ROUND[@]}" -eq 0 ]; then
        while IFS= read -r p; do ROUND+=("$p"); done < <(printf '%s\n' "${DISPATCH[@]}" | LC_ALL=C sort)
    fi
    DISPATCH=("${ROUND[0]}")
fi

# --- Backoff after failed sessions -----------------------------------------
# Failed sessions do not count toward the attempt cap, so this is what bounds
# them: wait 2, 4, 8, 16, then 30 minutes. The file holds "<failures> <epoch>".
FAILURES=0
if [ -f "$STATE_DIR/failures" ]; then
    FAILED_AT=0
    read -r FAILURES FAILED_AT <"$STATE_DIR/failures" || true
    if ! [[ "$FAILURES" =~ ^[1-9][0-9]{0,5}$ && "$FAILED_AT" =~ ^[1-9][0-9]{0,11}$ ]]; then
        FAILURES=0
        FAILED_AT=0
    fi
    WAIT_S=1800
    [ "$FAILURES" -gt 4 ] || WAIT_S=$((60 * 2 ** FAILURES))
    SINCE_S=$(($(date -u +%s) - FAILED_AT))
    # A negative value means the clock was set back; do not wait on it.
    if [ "$FAILURES" -gt 0 ] && [ "$SINCE_S" -ge 0 ] && [ "$SINCE_S" -lt "$WAIT_S" ]; then
        log "last $FAILURES session(s) failed; ${#DISPATCH[@]} message(s) stay pending, next try in $((WAIT_S - SINCE_S))s"
        exit 0
    fi
fi

# --- Budget gate -----------------------------------------------------------
# The inbox forces discovery, not the budget: a message session is a paid
# session like any other, so it passes the same quota gate as the scheduled run
# (fails open when gptme-contrib is absent, as that runner does). A blocked run
# leaves the attempt counters alone; the retry timer re-checks.
if [ "$QUOTA_GATE_ENABLED" = "0" ]; then
    log "quota gate disabled (AGENT_MSG_QUOTA_GATE=0); skipping"
elif [ -f "$QUOTA_GATE_SCRIPT" ]; then
    # Its own statement: a `VAR=x source ...` prefix lasts only for the
    # `source` in bash, so quota_gate_check would not see it.
    export QUOTA_GATE_LOG_PREFIX="[${NAME_LC}-agent-msg]"
    if [ -n "$QUOTA_WEEKLY_THRESHOLD" ]; then
        export QUOTA_GATE_WEEKLY_THRESHOLD="$QUOTA_WEEKLY_THRESHOLD"
    fi
    if [ -n "${AGENT_MSG_QUOTA_SESSION_THRESHOLD:-}" ]; then
        export QUOTA_GATE_SESSION_THRESHOLD="$AGENT_MSG_QUOTA_SESSION_THRESHOLD"
    fi
    # shellcheck source=/dev/null
    source "$QUOTA_GATE_SCRIPT"
    if ! quota_gate_check --model "$MODEL" 9>&-; then
        log "quota gate blocked: ${#DISPATCH[@]} message(s) stay pending; the retry timer will re-check"
        exit 0
    fi
else
    log "quota-gate.sh not found at $QUOTA_GATE_SCRIPT; skipping quota gate"
fi

SYSPROMPT_FILE=""
OWN_AUTONOMOUS_LOCK=0
SESSION_RUNNING=0
ROUND_WRITTEN=0
# PREV[i] is the pre-launch count of DISPATCH[i], so a session that handled
# nothing can put the counters back.
PREV=()
restore_attempts() {
    local i
    for ((i = 0; i < ${#PREV[@]}; i++)); do
        if [ "${PREV[$i]}" -eq 0 ]; then
            rm -f "$STATE_DIR/attempts/${DISPATCH[$i]}"
        else
            echo "${PREV[$i]}" >"$STATE_DIR/attempts/${DISPATCH[$i]}"
        fi
    done
}
# When no session ran, the message whose turn it was keeps it.
restore_round() {
    [ "$ROUND_WRITTEN" -eq 1 ] && printf '%s\n' "${ROUND[@]}" >"$STATE_DIR/one-at-a-time"
    return 0
}
# shellcheck disable=SC2317  # called by the EXIT trap
cleanup() {
    [ -n "$SYSPROMPT_FILE" ] && rm -f "$SYSPROMPT_FILE"
    # Stopped mid-session (systemctl stop, shutdown).
    if [ "$SESSION_RUNNING" -eq 1 ]; then
        restore_attempts
        restore_round
    fi
    # Clear only a PID this run wrote, and truncate rather than delete, as
    # autonomous-run-cc.sh does. Exiting closes fd 8 and releases the flock.
    if [ "$OWN_AUTONOMOUS_LOCK" -eq 1 ] && [ "$(cat "$AUTONOMOUS_LOCKFILE" 2>/dev/null)" = "$$" ]; then
        : >"$AUTONOMOUS_LOCKFILE"
    fi
}
trap cleanup EXIT

# --- Single lane (opt-in) --------------------------------------------------
# Take the same flock as autonomous-run-cc.sh (fd 8, opened with >> so the
# runner's PID is never truncated). While this session holds it, a scheduled
# run refuses to start; while a scheduled run holds it, this exits and the
# retry timer re-checks. One session, no chaining.
if [ "$SINGLE_LANE" = "1" ]; then
    if ! { exec 8>>"$AUTONOMOUS_LOCKFILE"; } 2>/dev/null; then
        log "ERROR: cannot open the autonomous lock $AUTONOMOUS_LOCKFILE; check AGENT_MSG_AUTONOMOUS_LOCKFILE"
        exit 1
    fi
    LANE_RC=0
    lock_fd 8 || LANE_RC=$?
    if [ "$LANE_RC" -eq 75 ]; then
        log "slot occupied: a scheduled autonomous run holds the single lane; the retry timer will re-check"
        exit 0
    elif [ "$LANE_RC" -ne 0 ]; then
        log "ERROR: flock on $AUTONOMOUS_LOCKFILE failed (exit $LANE_RC); not launching"
        exit 1
    fi
    # A live PID without the flock is a runner from before the flock change.
    holder="$(cat "$AUTONOMOUS_LOCKFILE" 2>/dev/null || true)"
    if [ -n "$holder" ] && kill -0 "$holder" 2>/dev/null; then
        log "slot occupied: scheduled autonomous run (PID $holder) holds the single lane; the retry timer will re-check"
        exit 0
    fi
    echo $$ >"$AUTONOMOUS_LOCKFILE"
    OWN_AUTONOMOUS_LOCK=1
fi

if [ -z "$RUN_CMD" ]; then
    SYSPROMPT_FILE="$(mktemp "/tmp/${NAME_LC}-agent-msg-sysprompt-XXXXXX")"
    if ! "$WORKSPACE/scripts/build-system-prompt.sh" >"$SYSPROMPT_FILE" 8>&- 9>&-; then
        log "ERROR: build-system-prompt.sh failed; no session launched and attempt counters unchanged"
        exit 1
    fi
fi

SESSION_RUNNING=1
for p in "${DISPATCH[@]}"; do
    n=0
    [ -f "$STATE_DIR/attempts/$p" ] && n="$(cat "$STATE_DIR/attempts/$p")"
    [[ "$n" =~ ^[0-9]+$ ]] || n=0
    PREV+=("$n")
    echo $((n + 1)) >"$STATE_DIR/attempts/$p"
done

if [ -f "$STATE_DIR/one-at-a-time" ]; then
    printf '%s\n' ${ROUND[@]+"${ROUND[@]:1}"} >"$STATE_DIR/one-at-a-time"
    ROUND_WRITTEN=1
fi

# --- Launch ----------------------------------------------------------------
read -r LAUNCHED_AT LAUNCHED_TS <<<"$(date -u '+%s %Y%m%dT%H%M%SZ')"
for p in "${DISPATCH[@]}"; do
    # Message files start with YYYYMMDD-HHMMSS (UTC), the send time.
    ts="${p:0:15}"
    # GNU date, then the BSD one.
    send_epoch="$(date -u -d "${ts:0:8} ${ts:9:2}:${ts:11:2}:${ts:13:2}" +%s 2>/dev/null ||
        date -u -j -f %Y%m%d-%H%M%S "$ts" +%s 2>/dev/null || echo "")"
    if [ -n "$send_epoch" ]; then
        log "dispatch: msg=$p msg_ts=$ts launched_at=$LAUNCHED_TS pickup_s=$((LAUNCHED_AT - send_epoch))"
    else
        log "dispatch: msg=$p msg_ts=unknown launched_at=$LAUNCHED_TS"
    fi
done

FILE_LIST="$(printf -- '- %s\n' "${DISPATCH[@]}")"
PROMPT="You are $AGENT_NAME. Your identity files are injected as system context.

New agent messages are waiting in messages/inbox/:
$FILE_LIST
For each one: read it (gptmail agent read <file>), do what it asks if it is within
your remit, then end it in exactly one of two ways:
- reply:  gptmail agent reply <file> \"<answer>\"
- ack:    gptmail agent ack <file>   (no answer is owed)
A message that ends in neither stays pending and is relaunched. Do not start other
work; this session exists only to handle these messages."

# Attribute the session to its trigger. The post-session hook reads this
# variable; without it the record cannot tell an inbox session from a timer one.
if [ -z "${AGENT_DISPATCH_CAUSE:-}" ]; then
    export AGENT_DISPATCH_CAUSE="{\"kind\": \"inbox\", \"id\": \"${INVOCATION_ID:-$$}\"}"
fi

unset CLAUDECODE CLAUDE_CODE_ENTRYPOINT 2>/dev/null || true

# `timeout` keeps the lock fds, so killing this script does not free the slot
# while the session runs; the shim closes them just before exec'ing claude, so
# a background process the session leaves behind cannot hold a lock forever.

EXIT_CODE=0
if [ -n "$RUN_CMD" ]; then
    export AGENT_NAME
    export AGENT_MSG_MODEL="$MODEL"
    export AGENT_MSG_PROMPT="$PROMPT"
    AGENT_MSG_FILES="$(printf '%s\n' "${DISPATCH[@]}")"
    export AGENT_MSG_FILES
    # shellcheck disable=SC2016  # $1 and $@ are expanded by the inner bash -c
    run_with_timeout "$SCRIPT_TIMEOUT" bash -c 'exec 8>&- 9>&- bash -o pipefail -c "$1" _ "${@:2}"' _ "$RUN_CMD" "${DISPATCH[@]}" </dev/null || EXIT_CODE=$?
else
    run_with_timeout "$SCRIPT_TIMEOUT" bash -c 'exec 8>&- 9>&- "$@"' _ "$CLAUDE_BIN" -p \
        --dangerously-skip-permissions \
        --model "$MODEL" \
        --append-system-prompt-file "$SYSPROMPT_FILE" \
        "$PROMPT" </dev/null || EXIT_CODE=$?
fi
SESSION_RUNNING=0

case "$EXIT_CODE" in
    0)
        rm -f "$STATE_DIR/failures"
        ;;
    75)
        # Runner reported busy (EX_TEMPFAIL): not a failure, no attempt used,
        # no backoff. The retry timer will re-check.
        restore_attempts
        restore_round
        log "runner reported busy (exit 75); attempt counters restored, the retry timer will re-check"
        exit 0
        ;;
    124)
        # The session did run, so the timeout counts. In a batch there is no
        # telling which message was slow: retry them one by one instead.
        rm -f "$STATE_DIR/failures"
        log "session timed out after ${SCRIPT_TIMEOUT}s"
        if [ "${#DISPATCH[@]}" -gt 1 ]; then
            restore_attempts
            : >"$STATE_DIR/one-at-a-time"
            log "retrying these ${#DISPATCH[@]} messages one at a time; attempt counters restored"
        fi
        ;;
    125 | 126 | 127)
        # 125: `timeout` itself failed (e.g. an invalid AGENT_MSG_TIMEOUT).
        # 126/127: the shim cannot run $CLAUDE_BIN (not executable / not found).
        # Free to retry, so no backoff: a repaired install works at once.
        restore_attempts
        restore_round
        log "ERROR: could not start '$CLAUDE_BIN' (exit: $EXIT_CODE); no session ran and attempt counters restored"
        exit "$EXIT_CODE"
        ;;
    *)
        restore_attempts
        echo "$((FAILURES + 1)) $(date -u +%s)" >"$STATE_DIR/failures"
        log "ERROR: session failed (exit: $EXIT_CODE); attempt counters restored, the next tries wait longer"
        # Three in a row may be an outage, or one message that breaks the session.
        if [ "$FAILURES" -ge 2 ] && [ "${#DISPATCH[@]}" -gt 1 ]; then
            : >"$STATE_DIR/one-at-a-time"
            log "retrying these ${#DISPATCH[@]} messages one at a time"
        fi
        ;;
esac
log "agent-message session finished (exit: $EXIT_CODE)"
exit "$EXIT_CODE"
