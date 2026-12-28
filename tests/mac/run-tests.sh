#!/usr/bin/env bash
# The scheduled scripts on a Mac: a fresh agent on a branch called "main", with a
# scripted model and a local repository in place of GitHub.
#
# Runs in the container of tests/mac/Dockerfile and on a real Mac. On purpose it
# uses /bin/bash (3.2 there) and needs nothing from Homebrew.
set -uo pipefail

TEMPLATE="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(cd "$(mktemp -d "${TMPDIR:-/tmp}/mac-tests.XXXXXX")" && pwd -P)"
AGENT="$TMP/mac-agent"
REMOTE="$TMP/github.git"
export HOME="$TMP/home"
export GIT_AUTHOR_NAME=Test GIT_AUTHOR_EMAIL=test@example.com
export GIT_COMMITTER_NAME=Test GIT_COMMITTER_EMAIL=test@example.com
export GIT_CONFIG_NOSYSTEM=1
unset INVOCATION_ID AGENT_SESSION_ID AGENT_JOURNAL_PATH AGENT_DISPATCH_CAUSE
mkdir -p "$HOME" "$TMP/bin"
cd "$TMP" || exit 1
git config --global init.defaultBranch main
export PATH="$TMP/bin:$PATH"
FAILED=0
PASSED=0
LOG="$TMP/log"
if [ "$(uname -s)" = Darwin ]; then
    # Hide Homebrew, where a build machine has bash 5 and coreutils. Only python3
    # is kept: the one that comes with the command line tools is too old for gptme.
    ln -s "$(command -v python3)" "$TMP/bin/python3"
    export PATH="$TMP/bin:/usr/bin:/bin:/usr/sbin:/sbin"
fi
trap 'rm -rf "$TMP" /tmp/macagent-autonomous.lock /tmp/macagent-agent-msg.lock' EXIT

echo "bash $BASH_VERSION, $(uname -s); timeout: $(command -v timeout || echo no), flock: $(command -v flock || echo no)"

# --- a scripted model ------------------------------------------------------
# Like a session: write the journal and commit it. It never pushes.
cat >"$TMP/bin/model" <<'STUB'
#!/bin/bash
[ -z "${MODEL_SLEEP:-}" ] || sleep "$MODEL_SLEEP"
for last in "$@"; do :; done
[[ "$last" != @* ]] || last="${last#@}" # gptme reads the file named after an @
if [ -f "$last" ]; then cat "$last"; else printf '%s\n' "$last"; fi >"$HOME/prompt.txt"
[ "${MODEL_JOURNAL:-1}" = 1 ] || exit 0
file="${AGENT_JOURNAL_PATH:-journal/$(date +%Y-%m-%d)/session-$$.md}"
mkdir -p "$(dirname "$file")"
echo "${MODEL_TEXT:-worked}" >>"$file"
git add "$file" && git commit -q --no-verify -m "docs: ${MODEL_TEXT:-worked}"
STUB
cat >"$TMP/bin/gptmail" <<'STUB'
#!/bin/bash
cd "$HOME/../mac-agent/messages/inbox" 2>/dev/null || { echo "No messages awaiting reply"; exit 0; }
set -- *.md
[ -f "$1" ] || { echo "No messages awaiting reply"; exit 0; }
echo "$# message(s) awaiting reply:"
for f in "$@"; do echo "  $f  from sender: hello"; done
STUB
printf '#!/bin/bash\necho "identity files"\n' >"$TMP/bin/gptme-util"
chmod +x "$TMP/bin/"*
ln -s model "$TMP/bin/gptme"
ln -s model "$TMP/bin/claude"

# --- helpers ---------------------------------------------------------------
check() { # check NAME COMMAND...: run a test function, print its log on failure
    local name="$1" rc=0
    shift
    : >"$LOG"
    rm -rf "$AGENT/state/agent-msg" "$AGENT/messages" "$HOME/prompt.txt"
    ("$@") >>"$LOG" 2>&1 || rc=$?
    if [ "$rc" -eq 0 ]; then
        echo "PASS  $name"
        PASSED=$((PASSED + 1))
    else
        echo "FAIL  $name"
        tail -n 15 "$LOG" | sed 's/^/      /'
        FAILED=$((FAILED + 1))
    fi
}
# No `git log | grep -q`: grep stops reading at the match, and with pipefail the
# broken pipe would count as a failure.
on_github() { [ -n "$(git -C "$REMOTE" log --format=%s -F --grep="docs: $1" main)" ]; }
gptme_run() { FORCE_SESSION=1 "$AGENT/scripts/runs/autonomous/autonomous-run.sh" </dev/null; }
cc_run() { FORCE_SESSION=1 "$AGENT/scripts/runs/autonomous/autonomous-run-cc.sh" "$@" </dev/null; }
msg_run() { "$AGENT/scripts/runs/agent-msg/agent-msg-run.sh" </dev/null; }
message() {
    mkdir -p "$AGENT/messages/inbox"
    echo hello >"$AGENT/messages/inbox/$1.md"
}
# Hold the lock file $1 the way a running script does, until $HOLDER is killed.
hold() {
    python3 -c '
import fcntl, sys, time
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
open(sys.argv[2], "w").close()
time.sleep(60)' "$1" "$TMP/held" &
    HOLDER=$!
    while [ ! -e "$TMP/held" ]; do sleep 0.1; done
    rm -f "$TMP/held"
}

# --- tests -----------------------------------------------------------------
make_agent() {
    "$TEMPLATE/scripts/fork.sh" "$AGENT" MacAgent || return 1
    git init -q --bare "$REMOTE"
    cd "$AGENT" || return 1
    [ "$(git symbolic-ref --short HEAD)" = main ] || return 1
    git remote add origin "$REMOTE" && git push -q -u origin main
}
gptme_session() { MODEL_TEXT=gptme-1 gptme_run && on_github gptme-1; }
cc_session() { MODEL_TEXT=cc-1 cc_run && on_github cc-1; }
cc_second_session_same_day() { MODEL_TEXT=cc-2 cc_run && on_github cc-2; }
cc_timeout() {
    local rc=0 start=$SECONDS
    MODEL_SLEEP=47 cc_run --timeout 2 || rc=$?
    echo "exit $rc after $((SECONDS - start))s"
    [ "$rc" -eq 124 ] && [ $((SECONDS - start)) -lt 30 ] && ! pgrep -f "sleep 47"
}
cc_stop_ends_the_session() {
    # launchd signals the script only, not the session it started.
    local runner rc=0 start=$SECONDS _
    rm -f "$HOME/prompt.txt"
    MODEL_SLEEP=48 FORCE_SESSION=1 "$AGENT/scripts/runs/autonomous/autonomous-run-cc.sh" </dev/null &
    runner=$!
    for _ in $(seq 1 100); do pgrep -f "sleep 48" >/dev/null && break; sleep 0.2; done
    kill -TERM "$runner"
    wait "$runner" || rc=$?
    echo "exit $rc after $((SECONDS - start))s"
    [ "$rc" -eq 143 ] && [ $((SECONDS - start)) -lt 30 ] && ! pgrep -f "sleep 48"
}
cc_refuses_second_run() {
    local rc=0
    hold /tmp/macagent-autonomous.lock
    cc_run || rc=$?
    kill "$HOLDER"
    [ "$rc" -eq 1 ] && grep -q "Another autonomous run is active" "$LOG"
}
failed_push_is_told() { # $1: gptme_run or cc_run
    git -C "$AGENT" remote set-url origin "$TMP/gone.git"
    MODEL_TEXT="$1-unpushed" "$1" || return 1
    grep -q "could not push" "$LOG" || { echo "nothing in the log"; return 1; }
    MODEL_JOURNAL=0 "$1" || return 1
    grep "not reached" "$HOME/prompt.txt" || { echo "nothing in the next prompt"; return 1; }
    git -C "$AGENT" remote set-url origin "$REMOTE"
    MODEL_JOURNAL=0 "$1" && on_github "$1-unpushed" || return 1
    MODEL_JOURNAL=0 "$1" && ! grep "not reached" "$HOME/prompt.txt"
}
no_message() { msg_run && grep -q "nothing pending" "$LOG"; }
one_message() {
    message 20261225-010203-000001-sender-hello
    MODEL_JOURNAL=0 msg_run || return 1
    grep -q "pickup_s=[0-9]" "$LOG" || { echo "no pickup time"; return 1; }
    [ "$(cat "$AGENT"/state/agent-msg/attempts/*sender-hello.md)" = 1 ]
}
message_names() {
    message 20261225-010203-000001-sender-Grüße
    message "20261225-010204-000001-sender-$(printf 'a\342\200\256b')" # U+202E, invisible
    MODEL_JOURNAL=0 msg_run || return 1
    grep -q "dispatch: msg=.*Gr" "$LOG" && [ "$(grep -c "dispatch: msg=" "$LOG")" -eq 1 ]
}
messages_one_at_a_time() {
    message 20261225-010203-000001-sender-one
    message 20261225-010204-000001-sender-two
    AGENT_MSG_TIMEOUT=2 MODEL_SLEEP=47 msg_run && return 1
    [ -f "$AGENT/state/agent-msg/one-at-a-time" ] || return 1
    MODEL_JOURNAL=0 msg_run && MODEL_JOURNAL=0 msg_run || return 1
    [ "$(grep -c "dispatch: msg=" "$LOG")" -eq 4 ]
}
# shellcheck disable=SC2016  # $1 is for the command that the runner starts
custom_commands() {
    message 20261225-010203-000001-sender-one
    AGENT_MSG_PENDING_CMD='ls messages/inbox' AGENT_MSG_RUN_CMD='echo "ran $1" | cat' msg_run || return 1
    grep -q "ran 20261225-010203-000001-sender-one.md" "$LOG" || { echo "not started"; return 1; }
    rm "$AGENT"/messages/inbox/*
    AGENT_MSG_PENDING_CMD='ls messages/inbox' AGENT_MSG_RUN_CMD='echo "ran $1"' msg_run
}
message_slot_occupied() {
    message 20261225-010203-000001-sender-hello
    hold /tmp/macagent-agent-msg.lock
    msg_run
    kill "$HOLDER"
    grep -q "slot occupied" "$LOG"
}
memory_is_committed() {
    echo fact >"$AGENT/memory/fact.md"
    "$AGENT/scripts/commit-memory.sh" || return 1
    git -C "$AGENT" show --stat --format= HEAD | grep -q memory/fact.md
}
memory_waits_for_other_sweep() {
    echo fact2 >"$AGENT/memory/fact2.md"
    hold "$AGENT/.git/commit-memory.lock"
    "$AGENT/scripts/commit-memory.sh"
    kill "$HOLDER"
    grep -q "another sweep is running" "$LOG" || return 1
    "$AGENT/scripts/commit-memory.sh" && [ -z "$(git -C "$AGENT" status --porcelain memory)" ]
}

echo "Creating an agent..."
check "an agent is created on the branch main" make_agent
[ "$FAILED" -eq 0 ] || exit 1
check "gptme runner: a session runs and its journal reaches GitHub" gptme_session
check "Claude Code runner: a session runs and its journal reaches GitHub" cc_session
check "Claude Code runner: a second session on the same day" cc_second_session_same_day
check "Claude Code runner: the time limit ends the session" cc_timeout
check "Claude Code runner: a stop ends the session too" cc_stop_ends_the_session
check "Claude Code runner: refuses to run beside another run" cc_refuses_second_run
check "gptme runner: a failed push is in the log and the next prompt" failed_push_is_told gptme_run
check "Claude Code runner: a failed push is in the log and the next prompt" failed_push_is_told cc_run
check "message runner: nothing pending" no_message
check "message runner: one message starts one session" one_message
check "message runner: takes Unicode letters, refuses invisible characters" message_names
check "message runner: after a timeout, one message at a time" messages_one_at_a_time
check "message runner: your own pending and run commands" custom_commands
check "message runner: waits while another session runs" message_slot_occupied
check "commit-memory: a new memory is committed" memory_is_committed
check "commit-memory: skips while another sweep runs, then commits" memory_waits_for_other_sweep

echo "$PASSED passed, $FAILED failed"
[ "$FAILED" -eq 0 ]
