#!/usr/bin/env bash
# install-deps.sh - Check and install dependencies for gptme-agent-template
# Run this BEFORE forking to ensure all prerequisites are installed.
#
# Usage:
#   ./scripts/install-deps.sh          # Check all dependencies
#   ./scripts/install-deps.sh --install # Auto-install where possible

set -e

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

INSTALL_MODE=false
if [[ "$1" == "--install" ]]; then
    INSTALL_MODE=true
fi

echo -e "${BLUE}=== gptme-agent-template Dependency Check ===${NC}"
echo ""

# Track missing deps
MISSING=()

# --install looks in more directories than your shell does (see below). Tools that
# only it can see are installed, but your shell won't find them.
SHELL_PATH="$PATH"
NOT_ON_PATH=()

# Assigned in a subshell: bash 3.2 answers `PATH=... command -v` from its table of
# commands that already ran.
# shellcheck disable=SC2030,SC2031
on_shell_path() { (PATH="$SHELL_PATH"; command -v "$1" &> /dev/null); }

check_on_shell_path() {
    on_shell_path "$1" && return 0
    echo -e "  ${YELLOW}→ your shell doesn't find it: add $(dirname "$(command -v "$1")") to your PATH${NC}"
    NOT_ON_PATH+=("$2")
}

# Function to check if command exists
check_cmd() {
    local cmd=$1
    local name=${2:-$1}
    local install_hint=$3

    if command -v "$cmd" &> /dev/null; then
        local version
        version=$("$cmd" --version 2>/dev/null | head -1 || echo "installed")
        echo -e "${GREEN}✓${NC} $name: $version"
        check_on_shell_path "$cmd" "$name"
        return 0
    else
        echo -e "${RED}✗${NC} $name: not found"
        if [[ -n "$install_hint" ]]; then
            echo -e "  ${YELLOW}→ $install_hint${NC}"
        fi
        MISSING+=("$name")
        return 1
    fi
}

# Detect OS for install hints
detect_os() {
    if [[ "$OSTYPE" == "darwin"* ]]; then
        echo "macos"
    elif [[ -f /etc/debian_version ]]; then
        echo "debian"
    elif [[ -f /etc/fedora-release ]]; then
        echo "fedora"
    elif [[ -f /etc/arch-release ]]; then
        echo "arch"
    else
        echo "unknown"
    fi
}

OS=$(detect_os)

# Debian, Fedora, Arch and Homebrew block `pip install --user` (PEP 668).
case $OS in
    macos) PIPX_HINT="brew install pipx" ;;
    debian) PIPX_HINT="sudo apt install pipx" ;;
    fedora) PIPX_HINT="sudo dnf install pipx" ;;
    arch) PIPX_HINT="sudo pacman -S python-pipx" ;;
    *) PIPX_HINT="python3 -m pip install --user pipx" ;;
esac

# try_install CMD HINT COMMAND...: run an install step. A step that fails, or that
# leaves no CMD behind, is reported and the run goes on to the next one.
try_install() {
    local cmd=$1 hint=$2
    shift 2
    echo -e "${YELLOW}Installing $cmd...${NC}"
    if "$@" && command -v "$cmd" &> /dev/null; then
        return 0
    fi
    echo -e "${RED}✗${NC} could not install $cmd"
    echo -e "  ${YELLOW}→ $hint${NC}"
    return 1
}

if $INSTALL_MODE; then
    # Tools installed below land here; later steps in this run need them. pip's own
    # user directory differs on macOS (~/Library/Python/3.X/bin).
    # shellcheck disable=SC2031  # only the subshell above has another PATH
    PATH="$PATH:$HOME/.local/bin:$(python3 -m site --user-base 2> /dev/null || true)/bin"
    # Where uv and pipx install to instead, when these are set.
    PATH="$PATH${UV_INSTALL_DIR:+:$UV_INSTALL_DIR}${UV_TOOL_BIN_DIR:+:$UV_TOOL_BIN_DIR}"
    PATH="$PATH${XDG_BIN_HOME:+:$XDG_BIN_HOME}${XDG_DATA_HOME:+:$XDG_DATA_HOME/../bin}"
    PATH="$PATH${PIPX_BIN_DIR:+:$PIPX_BIN_DIR}"
fi

echo -e "${BLUE}Detected OS:${NC} $OS"
echo ""
echo -e "${BLUE}Required Dependencies:${NC}"
echo ""

# Core tools
# `|| true`: check_cmd returns 1 when a tool is missing, and under `set -e` a
# bare call would abort before the summary. MISSING already records it.
check_cmd "git" "git" "Install via package manager" || true
# gptme itself requires Python >=3.11.5 (its pyproject.toml); an older python3
# would pass a bare existence check and then fail at `pipx install gptme`.
if check_cmd "python3" "python3" "Install Python 3.11.5+"; then
    if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11, 5) else 1)' &> /dev/null; then
        echo -e "${RED}✗${NC} python3: too old (gptme requires Python 3.11.5+)"
        echo -e "  ${YELLOW}→ Install Python 3.11.5+ (e.g. 'uv python install 3.12' or your package manager)${NC}"
        MISSING+=("python3>=3.11.5")
    fi
fi

# Python package managers
if ! check_cmd "pipx" "pipx" "$PIPX_HINT"; then
    if $INSTALL_MODE && try_install pipx "$PIPX_HINT" python3 -m pip install --user pipx; then
        pipx ensurepath || true
    fi
fi

UV_HINT="curl -LsSf https://astral.sh/uv/install.sh | sh"
if ! check_cmd "uv" "uv" "$UV_HINT"; then
    if $INSTALL_MODE; then
        try_install uv "$UV_HINT" sh -c "$UV_HINT" || true
    fi
fi

# gptme
GPTME_HINT="pipx install 'gptme[server,browser,telemetry]'"
if ! check_cmd "gptme" "gptme" "$GPTME_HINT"; then
    if $INSTALL_MODE; then
        # Without pipx (see above), uv installs the same package.
        installer=(pipx install)
        command -v pipx &> /dev/null || installer=(uv tool install)
        try_install gptme "$GPTME_HINT" "${installer[@]}" 'gptme[server,browser,telemetry]' || true
    fi
fi

# gptme-sessions: session-record writer used by the Claude Code post-session
# Stop hook. Without it a forked agent runs blind — no noop rate, no outcome
# tracking, no bandit input. Installed from the vendored contrib package (not
# published to PyPI). The hook degrades gracefully if it's missing.
if ! check_cmd "gptme-sessions" "gptme-sessions" "uv tool install ./gptme-contrib/packages/gptme-sessions"; then
    if $INSTALL_MODE && command -v uv &> /dev/null; then
        SESSIONS_PKG="$(dirname "$0")/../gptme-contrib/packages/gptme-sessions"
        if [[ -d "$SESSIONS_PKG" ]]; then
            try_install gptme-sessions "uv tool install $SESSIONS_PKG" uv tool install "$SESSIONS_PKG" || true
        else
            echo -e "${YELLOW}  → gptme-contrib submodule not checked out yet; install after forking${NC}"
        fi
    fi
fi

# Optional but recommended
echo ""
echo -e "${BLUE}Recommended Dependencies:${NC}"
echo ""

case $OS in
    macos)
        check_cmd "tree" "tree" "brew install tree" || true
        check_cmd "jq" "jq" "brew install jq" || true
        check_cmd "gh" "GitHub CLI" "brew install gh" || true
        check_cmd "shellcheck" "shellcheck" "brew install shellcheck" || true
        # Only git-safe-commit needs these two; the scheduled scripts do without.
        check_cmd "flock" "flock (for git-safe-commit)" "brew install flock" || true
        bash44=""
        for b in bash /opt/homebrew/bin/bash /usr/local/bin/bash /opt/local/bin/bash; do
            # shellcheck disable=SC2016  # expanded by the bash under test
            if command -v "$b" >/dev/null 2>&1 && "$b" -c '((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 404))' 2>/dev/null; then
                bash44="$b"
                break
            fi
        done
        if [ -n "$bash44" ]; then
            # shellcheck disable=SC2016  # expanded by the bash under test
            echo -e "${GREEN}✓${NC} bash: $("$bash44" -c 'echo "$BASH_VERSION"')"
        else
            echo -e "${RED}✗${NC} bash: 4.4 or newer not found (for git-safe-commit)"
            echo -e "  ${YELLOW}→ brew install bash${NC}"
            MISSING+=("bash>=4.4")
        fi
        ;;
    debian)
        check_cmd "tree" "tree" "sudo apt install tree" || true
        check_cmd "jq" "jq" "sudo apt install jq" || true
        check_cmd "gh" "GitHub CLI" "See https://github.com/cli/cli/blob/trunk/docs/install_linux.md" || true
        check_cmd "shellcheck" "shellcheck" "sudo apt install shellcheck" || true
        ;;
    fedora)
        check_cmd "tree" "tree" "sudo dnf install tree" || true
        check_cmd "jq" "jq" "sudo dnf install jq" || true
        check_cmd "gh" "GitHub CLI" "sudo dnf install gh" || true
        check_cmd "shellcheck" "shellcheck" "sudo dnf install shellcheck" || true
        ;;
    arch)
        check_cmd "tree" "tree" "sudo pacman -S tree" || true
        check_cmd "jq" "jq" "sudo pacman -S jq" || true
        check_cmd "gh" "GitHub CLI" "sudo pacman -S github-cli" || true
        check_cmd "shellcheck" "shellcheck" "sudo pacman -S shellcheck" || true
        ;;
    *)
        check_cmd "tree" "tree" "Install via package manager" || true
        check_cmd "jq" "jq" "Install via package manager" || true
        check_cmd "gh" "GitHub CLI" "See https://cli.github.com/" || true
        check_cmd "shellcheck" "shellcheck" "Install via package manager" || true
        ;;
esac

# prek is a faster Rust-based drop-in for pre-commit (preferred)
# Either prek or pre-commit satisfies this requirement; only flag MISSING if neither is available
if command -v prek &> /dev/null && { on_shell_path prek || ! on_shell_path pre-commit; }; then
    version=$(prek --version 2>/dev/null | head -1 || echo "installed")
    echo -e "${GREEN}✓${NC} prek: $version"
    check_on_shell_path prek prek
elif command -v pre-commit &> /dev/null; then
    version=$(pre-commit --version 2>/dev/null | head -1 || echo "installed")
    echo -e "${GREEN}✓${NC} pre-commit: $version (prek preferred: uv tool install prek)"
    check_on_shell_path pre-commit pre-commit
else
    echo -e "${RED}✗${NC} prek/pre-commit: not found"
    echo -e "  ${YELLOW}→ uv tool install prek${NC}"
    MISSING+=("prek/pre-commit")
    if $INSTALL_MODE; then
        try_install prek "uv tool install prek" uv tool install prek || true
    fi
fi

# Capability tiers (what your agent will actually have at runtime)
#
# `check_cmd` above tells you which *binaries* are installed. The shared core
# (see gptme-contrib/scripts/principal_notify.py and the shared-core convergence
# arc) is written in capability *tiers* and degrades gracefully across them:
#
#   Tier 0  universal    filesystem + python3        — always present
#   Tier 1  notify       out-of-band "notify my principal" (gh/pushover/telegram)
#   Tier 2  service mgr   systemd / launchd           — scheduled autonomous runs
#   Tier 3  multi-agent   ssh to sibling agents       — strictly optional
#
# The probe answers the runtime question a fresh fork needs: "which tiers does
# *my* environment provide, and what do I lose without each?" — most sharply, it
# flags the Tier-1 identity anti-pattern where the authenticated `gh` login *is*
# the principal, so an out-of-band alarm would arrive authored by the person it
# is meant to alert. It is stdlib-only and never fails this check.
echo ""
echo -e "${BLUE}Capability Tiers:${NC}"
echo ""
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROBE="$SCRIPT_DIR/../gptme-contrib/scripts/capability_probe.py"
if [[ -f "$PROBE" ]] && command -v python3 &> /dev/null; then
    # Advisory only: never let the probe's exit code abort the dependency check.
    python3 "$PROBE" || true
else
    echo -e "${YELLOW}→${NC} Capability probe not available yet"
    echo "  (initialize the shared-core submodule to see your tier report:"
    echo "   git submodule update --init gptme-contrib, then re-run this script)"
fi

# Version-controlled memory bridge. Advisory: the Claude Code memory dir lives
# outside the repo, so a fresh clone has no wiring and fails silently. Create/
# repair it idempotently (graceful no-op on a pure-gptme host).
echo ""
echo -e "${BLUE}Memory bridge:${NC}"
echo ""
MEM_SETUP="$SCRIPT_DIR/setup-memory.sh"
if [[ -f "$MEM_SETUP" ]]; then
    # Never let a bridge hiccup abort the dependency check. WORKSPACE is this
    # checkout, whatever directory or environment the script was started from.
    WORKSPACE="$SCRIPT_DIR/.." "$MEM_SETUP" || true
else
    echo -e "${YELLOW}→${NC} scripts/setup-memory.sh not found — skipping memory bridge"
fi

# A finished agent (the template itself has fork.sh): can its scheduled runs push?
# Asked the way a scheduled run does it, without anybody to type a password.
IS_TEMPLATE=true
[[ -f "$SCRIPT_DIR/fork.sh" ]] || IS_TEMPLATE=false
if ! $IS_TEMPLATE && [[ -f "$SCRIPT_DIR/lib/portable.sh" ]]; then
    echo ""
    echo -e "${BLUE}Pushing to your remote:${NC}"
    echo ""
    # shellcheck source=scripts/lib/portable.sh disable=SC1091
    . "$SCRIPT_DIR/lib/portable.sh"
    # shellcheck disable=SC2317  # called by push_branch
    log() { echo -e "${RED}✗${NC} $*"; }
    if [[ -z "$(cd "$SCRIPT_DIR" && branch_remote)" ]]; then
        echo -e "${YELLOW}→${NC} no remote: what the agent writes stays on this machine"
        echo "  (create an empty repository, then: git remote add origin URL && git push -u origin HEAD)"
    elif (cd "$SCRIPT_DIR" && push_branch --dry-run); then
        echo -e "${GREEN}✓${NC} scheduled runs can push"
    else
        MISSING+=("a working git push")
    fi
fi

# Summary
echo ""
echo -e "${BLUE}==============================${NC}"

if [[ ${#NOT_ON_PATH[@]} -gt 0 ]]; then
    echo -e "${YELLOW}Installed, but not on your PATH:${NC} ${NOT_ON_PATH[*]}"
    echo "Add the directories named above to PATH in your shell's startup file."
    [[ ${#MISSING[@]} -gt 0 ]] || exit 1
    echo ""
fi
if [[ ${#MISSING[@]} -eq 0 ]]; then
    echo -e "${GREEN}All dependencies installed!${NC}"
    echo ""
    if $IS_TEMPLATE; then
        echo "You're ready to fork. Run:"
        echo "  ./scripts/fork.sh <path> [<agent-name>]"
    else
        echo "Your agent is ready. Start it with: gptme \"hello\""
    fi
    exit 0
else
    echo -e "${YELLOW}Missing ${#MISSING[@]} dependencies:${NC} ${MISSING[*]}"
    echo ""
    if $INSTALL_MODE; then
        echo "Some dependencies were auto-installed. Please restart your shell and re-run this script."
    else
        echo "Run with --install to auto-install where possible:"
        echo "  ./scripts/install-deps.sh --install"
    fi
    exit 1
fi
