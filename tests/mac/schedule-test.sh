#!/usr/bin/env bash
# On a real Mac: create an agent, install its schedule with `gptme-agent install`,
# wait for launchd to start one run, and find its journal entry on the remote's
# branch "main". The model is scripted and a local repository stands in for GitHub.
#
# It installs a launchd job in your account and removes it again.
set -euo pipefail

TEMPLATE="$(cd "$(dirname "$0")/../.." && pwd)"
TMP="$(cd "$(mktemp -d)" && pwd -P)"
NAME="mac-schedule-test-$$"
AGENT="$TMP/$NAME"
STUB="$HOME/.local/bin/gptme" # where the runner looks when launchd gives it a short PATH
export GIT_CONFIG_GLOBAL="$TMP/gitconfig"
git config --global init.defaultBranch main
git config --global user.name Test
git config --global user.email test@example.com

if [ -e "$STUB" ]; then
    echo "$STUB exists; not replacing it" >&2
    exit 1
fi
# shellcheck disable=SC2317  # called by the EXIT trap
cleanup() {
    gptme-agent uninstall "$NAME" >/dev/null 2>&1 || true
    rm -f "$STUB"
    rm -rf "$TMP"
}
trap cleanup EXIT

"$TEMPLATE/scripts/fork.sh" "$AGENT" "$NAME" >"$TMP/fork.log" 2>&1 || { cat "$TMP/fork.log"; exit 1; }
cd "$AGENT"
git config user.name Test
git config user.email test@example.com
git init -q --bare "$TMP/github.git"
git remote add origin "$TMP/github.git"
git push -q -u origin main

mkdir -p "$(dirname "$STUB")"
cat >"$STUB" <<'EOF'
#!/bin/bash
mkdir -p journal
for last in "$@"; do :; done
grep "Run Type" "${last#@}" >journal/scheduled.md
git add journal/scheduled.md && git commit -q --no-verify -m "docs: a scheduled session"
EOF
chmod +x "$STUB"

# install puts this shell's PATH into the job: the scripted gptme must come first.
PATH="$(dirname "$STUB"):$PATH" gptme-agent install --name "$NAME" --workspace "$AGENT" --schedule "*:00/1" </dev/null ||
    { gptme-agent install --help; exit 1; }
for _ in $(seq 1 100); do
    if git -C "$TMP/github.git" show main:journal/scheduled.md 2>/dev/null; then
        git -C "$TMP/github.git" show main:journal/scheduled.md | grep -q "Scheduled (launchd)"
        echo "PASS  the journal entry of a scheduled run is on the remote's branch main"
        exit 0
    fi
    sleep 1
done
echo "FAIL  no journal entry on the remote after 100 seconds"
gptme-agent status "$NAME" || true
cat ~/Library/LaunchAgents/*"$NAME"* ~/Library/Logs/gptme/*"$NAME"* || true
exit 1
