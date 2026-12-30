#!/usr/bin/env bash
# Shell functions that the scheduled scripts share. Source it, don't run it.
#
# These scripts must run on a stock Mac: /bin/bash is 3.2 there (no `${x,,}`,
# `mapfile` or `declare -A`, and under `set -u` an empty "${a[@]}" is an error),
# `timeout` and `flock` are missing, and `date -d`, `date --iso` and a `mktemp`
# template that doesn't end in Xs don't work. tests/mac/run-tests.sh checks it.

# The scripts need python3, but a machine where uv installed gptme may have none.
# gptme then runs on a Python of its own, named in the first line of its command:
# put that directory last on the PATH, so that anything installed here still wins.
if ! command -v python3 >/dev/null 2>&1 && command -v gptme >/dev/null 2>&1; then
    gptme_python=""
    IFS= read -r gptme_python <"$(command -v gptme)" || true
    gptme_python="${gptme_python#\#!}"
    if [ -x "${gptme_python%/*}/python3" ]; then
        export PATH="$PATH:${gptme_python%/*}"
    fi
    unset gptme_python
fi

lowercase() {
    printf '%s' "$1" | tr '[:upper:]' '[:lower:]'
}

# What started this script. systemd gives every service process an INVOCATION_ID;
# launchd names the job, and `gptme-agent install` calls its jobs org.gptme.agent.*.
run_trigger() {
    if [ -n "${INVOCATION_ID:-}" ]; then
        echo systemd
    elif [[ "${XPC_SERVICE_NAME:-}" == org.gptme.agent.* ]]; then
        echo launchd
    else
        echo manual
    fi
}

# lock_fd FD: take flock(2) on an open file descriptor without waiting.
# Returns 0 when taken, 75 when somebody else holds it, anything else on error.
# The lock belongs to the open file, so it outlives this python3, and it excludes
# holders that used flock(1).
lock_fd() {
    python3 -c '
import fcntl, sys
try:
    fcntl.flock(int(sys.argv[1]), fcntl.LOCK_EX | fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(75)
' "$1"
}

# run_with_timeout SECONDS COMMAND...: timeout(1), or the same behaviour where it
# is missing: own process group, signals passed on, and exit status 124 on a
# timeout, 125 for bad arguments, 126/127 when the command can't be started.
run_with_timeout() {
    if command -v timeout >/dev/null 2>&1; then
        timeout "$@"
        return
    fi
    python3 -c '
import os, signal, subprocess, sys

try:
    text = sys.argv[1]
    unit = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(text[-1:])
    limit = float(text[:-1]) * unit if unit else float(text)
    if not 0 <= limit < float("inf"):
        raise ValueError
except ValueError:
    print(f"timeout: invalid time interval {sys.argv[1]!r}", file=sys.stderr)
    sys.exit(125)
try:
    os.setpgid(0, 0)
except OSError:
    pass  # already leads a session
own_group = os.getpgrp() == os.getpid()
child = None

def stop(signum, frame=None):
    signal.signal(signum, signal.SIG_IGN)
    if own_group:
        os.killpg(0, signum)
    elif child:
        child.send_signal(signum)

for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, stop)
try:
    # close_fds=False: the caller hands its lock down to the session.
    child = subprocess.Popen(sys.argv[2:], close_fds=False)
except OSError as error:
    print(f"timeout: {sys.argv[2]}: {error.strerror}", file=sys.stderr)
    sys.exit(127 if isinstance(error, FileNotFoundError) else 126)
try:
    status = child.wait(limit or None)
except subprocess.TimeoutExpired:
    stop(signal.SIGTERM)
    child.wait()
    sys.exit(124)
sys.exit(status if status >= 0 else 128 - status)
' "$@"
}

# The remote that the current branch pushes to: its pushRemote, remote.pushDefault,
# its fetch remote, else origin, else the first one. Prints nothing when the workspace has none.
branch_remote() {
    local branch="" remote=""
    branch="$(git symbolic-ref --short -q HEAD || true)"
    if [ -n "$branch" ]; then
        remote="$(git config --get "branch.$branch.pushRemote" || true)"
        [ -n "$remote" ] || remote="$(git config --get remote.pushDefault || true)"
        [ -n "$remote" ] || remote="$(git config --get "branch.$branch.remote" || true)"
    fi
    if [ -z "$remote" ] || [ "$remote" = . ]; then
        remote="$(git remote | grep -x origin || git remote | sed -n 1p)"
    fi
    printf '%s' "$remote"
}

# Push the current branch to the branch of the same name, whatever it is called.
# (Not to its upstream: a feature branch started from origin/main has that as its
# upstream.) A failure is logged with git's reason and returned. Needs log().
# With --dry-run it only finds out whether a push would work.
push_branch() {
    local branch remote output
    remote="$(branch_remote)"
    [ -n "$remote" ] || return 0
    if ! branch="$(git symbolic-ref --short -q HEAD)"; then
        log "WARNING: could not push: no branch is checked out"
        return 1
    fi
    set -- "$@" "$remote" "HEAD:refs/heads/$branch"
    # Without an upstream the next run would pull nothing.
    git config --get "branch.$branch.merge" >/dev/null || set -- -u "$@"
    # Nobody is there to type a password: fail instead of waiting for one.
    # Also prevent ssh from opening /dev/tty unless the caller configured SSH
    # via GIT_SSH_COMMAND, GIT_SSH, or git's core.sshCommand.
    local -a push_env=(GIT_TERMINAL_PROMPT=0)
    if [ -z "${GIT_SSH_COMMAND:-}" ] && [ -z "${GIT_SSH:-}" ] \
        && ! git config --get core.sshCommand >/dev/null 2>&1; then
        push_env+=(GIT_SSH_COMMAND="ssh -o BatchMode=yes")
    fi
    if ! output="$(env "${push_env[@]}" git push "$@" 2>&1)"; then
        log "WARNING: could not push $branch to $remote: $output"
        return 1
    fi
}

# One paragraph for the session's prompt when earlier commits are still only on
# this machine; nothing otherwise.
unpushed_note() {
    local branch remote count since
    remote="$(branch_remote)"
    branch="$(git symbolic-ref --short -q HEAD || true)"
    [ -n "$remote" ] && [ -n "$branch" ] || return 0
    count="$(git rev-list --count HEAD --not "--remotes=$remote" 2>/dev/null || echo 0)"
    [ "${count:-0}" -gt 0 ] || return 0
    since="$(git log --format=%cd --date=short HEAD --not "--remotes=$remote" | tail -n 1)"
    echo "**Not pushed**: $count commit(s) on $branch have not reached the remote \"$remote\" since $since, so nobody else can see them. Run \`git push $remote $branch\` first and fix what it reports. If you can't, say so in the journal and tell your human."
}
