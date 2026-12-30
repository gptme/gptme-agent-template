#!/bin/bash
set -euo pipefail

# Get ISO 8601 datetime with seconds with support for BSD date (MacOS)
iso_datetime() {
  date -Iseconds 2>/dev/null || date +"%Y-%m-%dT%H:%M:%S%z"
}

# Default options: everything included
# Dotfiles (global git hooks) default ON so a fork has git safety by default
# rather than as an opt-in; use --no-dotfiles to skip.
WITH_DOTFILES=true
WITH_AUTONOMOUS=true
WITH_PEOPLE=true
WITH_PROJECTS=true
WITH_STATE=true

# Two-pass parsing: process --minimal first so --with-* flags override it
# regardless of argument order (e.g. --with-autonomous --minimal works)
for arg in "$@"; do
    if [[ "$arg" == "--minimal" ]]; then
        WITH_AUTONOMOUS=false
        WITH_PEOPLE=false
        WITH_PROJECTS=false
        WITH_STATE=false
        break
    fi
done

# Parse options (second pass: --with-* and --without-* override --minimal)
while [[ $# -gt 0 ]]; do
    case $1 in
        --with-dotfiles)
            WITH_DOTFILES=true
            shift
            ;;
        --no-dotfiles|--without-dotfiles)
            WITH_DOTFILES=false
            shift
            ;;
        --with-autonomous)
            WITH_AUTONOMOUS=true
            shift
            ;;
        --without-autonomous)
            WITH_AUTONOMOUS=false
            shift
            ;;
        --with-people)
            WITH_PEOPLE=true
            shift
            ;;
        --without-people)
            WITH_PEOPLE=false
            shift
            ;;
        --with-projects)
            WITH_PROJECTS=true
            shift
            ;;
        --without-projects)
            WITH_PROJECTS=false
            shift
            ;;
        --with-state)
            WITH_STATE=true
            shift
            ;;
        --without-state)
            WITH_STATE=false
            shift
            ;;
        --minimal)
            # Already handled in first pass
            shift
            ;;
        --help|-h)
            echo "Usage: $0 [OPTIONS] <new_agent_workspace> [<new_agent_name>]"
            echo ""
            echo "Create a new agent workspace from the template."
            echo ""
            echo "Arguments:"
            echo "  <new_agent_workspace>  Path for the new agent workspace"
            echo "  [<new_agent_name>]     Optional: Agent name (defaults to directory name)"
            echo ""
            echo "Options:"
            echo "  --minimal              Minimal agent (journal, tasks, knowledge, lessons only)"
            echo "  --without-autonomous   Exclude autonomous run scripts"
            echo "  --without-people       Exclude people directory and templates"
            echo "  --without-projects     Exclude projects directory"
            echo "  --without-state        Exclude state/queue system"
            echo "  --with-autonomous      Include autonomous run scripts (use with --minimal, any order)"
            echo "  --with-people          Include people directory (use with --minimal, any order)"
            echo "  --with-projects        Include projects directory (use with --minimal, any order)"
            echo "  --with-state           Include state/queue system (use with --minimal, any order)"
            echo "  --with-dotfiles        Include dotfiles (global git hooks) [default]"
            echo "  --no-dotfiles          Exclude dotfiles (global git hooks)"
            echo "  --help, -h             Show this help message"
            echo ""
            echo "Examples:"
            echo "  $0 alice-agent Alice                             # Full-featured agent"
            echo "  $0 --minimal simple-bot SimpleBot                # Minimal agent"
            echo "  $0 --minimal --with-state ./bob Bob             # Minimal + state/queues"
            echo "  $0 --minimal --with-autonomous ./bob Bob        # Minimal + autonomous runs"
            echo "  $0 --without-autonomous ./bob Bob               # No autonomous runs"
            echo "  $0 --no-dotfiles ./bob Bob                      # Skip git hooks (dotfiles on by default)"
            exit 0
            ;;
        -*)
            echo "Error: Unknown option: $1"
            echo "Use --help for usage information."
            exit 1
            ;;
        *)
            break
            ;;
    esac
done

# Check arguments
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
    echo "Usage: $0 [OPTIONS] <new_agent_workspace> [<new_agent_name>]"
    echo "Example: $0 alice-agent Alice"
    echo "Use --help for more options."
    exit 1
fi



# Get the directory containing this script
SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Finds the Python that gptme brought along, on a machine without python3.
# shellcheck source=scripts/lib/portable.sh disable=SC1091
. "$SOURCE_DIR/scripts/lib/portable.sh"
TARGET_DIR="$1"

# If target starts with ~, expand it
if [[ "$TARGET_DIR" == ~* ]]; then
    TARGET_DIR="${TARGET_DIR/#~/$HOME}"
fi

# If target is not an absolute path and doesn't start with ./ or ../
if [[ "$TARGET_DIR" != /* ]] && [[ "$TARGET_DIR" != ./* ]] && [[ "$TARGET_DIR" != ../* ]]; then
    TARGET_DIR="$(realpath .)/${TARGET_DIR}"
fi

# If a name is provided, use it
# Else, extract agent name from the last directory component, whether it has -agent suffix or not
NEW_AGENT="${2:-$(basename "$TARGET_DIR" | sed 's/-agent$//')}"
# The name lands verbatim inside a quoted TOML string (gptme.toml `name = "..."`)
# and in Markdown, so no escaping is right for both: reject the characters TOML
# would treat as an escape, a string end, or an invalid control character.
if [[ -z "$NEW_AGENT" ]] || [[ "$NEW_AGENT" == *[\\\"[:cntrl:]]* ]]; then
    echo "Error: invalid agent name '$NEW_AGENT': must be non-empty and must not contain a backslash, a double quote, or control characters" >&2
    exit 1
fi
# Options are only read before the target, so one after it ends up here.
# Without a second argument the name came from the directory, not an option.
if [[ "$NEW_AGENT" == -* ]]; then
    if [ "$#" -eq 2 ]; then
        hint="options go before the target directory"
    else
        hint="pass a name as the second argument"
    fi
    echo "Error: invalid agent name '$NEW_AGENT': must not start with '-' ($hint)" >&2
    exit 1
fi
# Whether git tracks the template, see drop_untracked. Empty for an unpacked
# archive, also after "git init" in it. When git refuses to read the checkout
# (e.g. another user owns it), stop before anything is created: drafts could not
# be told from template files.
# Let Git discover the checkout: it follows physical parents, mount boundaries
# and GIT_CEILING_DIRECTORIES. Only its explicit "no repository" result means an
# archive; ownership/permission errors and broken gitfiles must still stop us.
# Pin the diagnostic language for this check only, not for the rest of the fork.
if ! SOURCE_TRACKED=$(LC_ALL=C git -C "$SOURCE_DIR" ls-files -- scripts/fork.sh 2>&1); then
    case "$SOURCE_TRACKED" in
        *'fatal: not a git repository (or any of the parent directories): .git'*|\
        *'fatal: not a git repository (or any parent up to mount point '*)
            SOURCE_TRACKED=""
            ;;
        *)
            printf '%s\n' "$SOURCE_TRACKED" >&2
            echo "Error: git cannot read the template in $SOURCE_DIR (see its message above)" >&2
            exit 1
            ;;
    esac
fi
# The output can also hold warnings or GIT_TRACE lines: only the path itself on a
# line means tracked, or every file of an archive would be dropped as a draft.
case $'\n'"$SOURCE_TRACKED"$'\n' in
    *$'\nscripts/fork.sh\n'*) ;;
    *) SOURCE_TRACKED="" ;;
esac

# Create parent directories if needed
mkdir -p "$(dirname "$TARGET_DIR")"

# Name of agent in template, to be replaced
NAME_TEMPLATE="gptme-agent"

# Check if directory exists
if [ -d "$TARGET_DIR" ]; then
    # Check if directory is empty
    if [ -n "$(ls -A "$TARGET_DIR" 2>/dev/null)" ]; then
        echo "Error: Target directory exists and is not empty: $TARGET_DIR"
        exit 1
    fi
    echo "Warning: Target directory exists but is empty, continuing..."
fi

echo -e "\nCreating new agent '$NEW_AGENT' in directory '$TARGET_DIR'..."

# Create core directory structure
echo "Creating directory structure..."
mkdir -p "${TARGET_DIR}"/{journal,tasks/templates,knowledge,lessons,scripts,memory}
[ "$WITH_PROJECTS" = true ] && mkdir -p "${TARGET_DIR}/projects"
[ "$WITH_PEOPLE" = true ] && mkdir -p "${TARGET_DIR}/people/templates"
[ "$WITH_STATE" = true ] && mkdir -p "${TARGET_DIR}/state"

# Copy core files and directories
echo "Copying core files..."

# A directory is copied from disk, so it can hold files that are not part of the
# template: drafts, editor backups, local settings. The new agent would commit them.
# In an unpacked archive git tracks nothing (not even this script), so keep all.
function drop_untracked() {
    [ -n "$SOURCE_TRACKED" ] || return 0
    git -C "$SOURCE_DIR" ls-files -z --others -- "$1" | while IFS= read -r -d '' file; do
        rm -rf "${TARGET_DIR:?}/$file"
    done
    # Name the drafts, not the ignored files (caches, local settings).
    git -C "$SOURCE_DIR" -c core.quotePath=false ls-files --others --exclude-standard -- "$1" |
        sed 's/^/  Not copied, git does not track it: /'
}

function copy_file() {
    local src="${SOURCE_DIR}/$1"
    local dst="${TARGET_DIR}/$1"

    # Create target directory if copying a directory
    if [ -d "$src" ]; then
        mkdir -p "$dst"
        cp -r "$src/"* "$dst/"
        drop_untracked "$1"
    else
        # Ensure parent directory exists for files
        mkdir -p "$(dirname "$dst")"
        cp -r "$src" "$dst"
    fi

    # Process all files, whether dst is a file or directory
    find "$dst" -type f -print0 | while IFS= read -r -d '' file; do
        # Binary media is copied as-is; perl -i would corrupt it.
        case "$file" in
            *.gif|*.cast|*.png|*.jpg|*.jpeg|*.webp|*.pdf) continue ;;
        esac
        # Strip template sections FIRST (before name replacement)
        # This prevents replacing "gptme-agent" in template-only content
        # (e.g. CLI tool references like "gptme-agent create" that should not be renamed)
        perl -i -pe 'BEGIN{undef $/;} s/<!--template-->.*?<!--\/template-->\n?//gs' "$file"
        # Replace template strings in remaining content
        # Keep the gptme-agent command ("gptme-agent install") and the names of the
        # units it installs ("gptme-agent-$..."): those are not the agent's name.
        # Names go through the environment, not the perl source: spliced in,
        # "/" ended the s/// early and "@x"/"$x" interpolated as variables.
        # gptme/<template> and <template>#123 mean the upstream repository: keep them.
        NAME_TEMPLATE="$NAME_TEMPLATE" NEW_AGENT="$NEW_AGENT" \
            perl -i -pe 's/(?<!gptme\/)\Q$ENV{NAME_TEMPLATE}\E-template(?!#\d)/$ENV{NEW_AGENT}/g; s/\Q$ENV{NAME_TEMPLATE}\E(?!-\$|-template| (?:create|install|uninstall|start|stop|restart|run|status|logs|list|scan|doctor)\b)/$ENV{NEW_AGENT}/g' "$file"
        # Collapse 3+ consecutive blank lines to 2 (cleanup after template stripping)
        perl -i -pe 'BEGIN{undef $/;} s/\n{4,}/\n\n\n/gs' "$file"
    done

    # Make shell scripts executable
    find "$dst" -type f -name "*.sh" -exec chmod +x {} \;
}

function copy_files() {
    for file in "$@"; do
        copy_file "$file"
    done
}

# Core documentation and configuration (always included)
copy_file README.md
# Systemd unit examples referenced by AGENTS.md and scripts/runs/agent-msg/README.md
copy_file dotfiles/.config/systemd/user
# The README links to docs/operating-an-agent.md; copy the docs directory too
# so the link resolves in forked workspaces.
copy_file docs
# Template-only README demo (GIF + .cast) — the Demo heading is inside
# <!--template--> so it is stripped from the forked README; drop the media too.
rm -f "${TARGET_DIR}/docs/fork-and-doctor.gif" "${TARGET_DIR}/docs/fork-and-doctor.cast"
cp "${SOURCE_DIR}/Makefile" "${TARGET_DIR}/Makefile"  # copy without replacing NAME_TEMPLATE
copy_file ABOUT.md
copy_file SOUL.md
copy_file ARCHITECTURE.md
copy_file TOOLS.md
copy_file TASKS.md
copy_file WORKFLOW.md
# Instruction file for Claude Code / AGENTS.md-aware harnesses. Without it a
# fork boots with no auto-loaded instruction file under Claude Code (gptme reads
# gptme.toml, but Claude Code only auto-loads AGENTS.md). Claude Code reads
# AGENTS.md natively as of 2.1.277; no CLAUDE.md symlink is needed.
copy_file AGENTS.md
# Claude Code hook config: registers the lesson-matcher (UserPromptSubmit/PreToolUse)
# and the post-session record writer (Stop, SessionEnd) so a fork is observable and lesson-aware
# by default. .claude/hooks/match-lessons.py is a symlink into gptme-contrib; cp -r
# preserves it. .claude/hooks/run-hook.sh is a real file that every hook command goes
# through, so a missing hook script is skipped instead of blocking the session;
# copy_file keeps its exec bit (chmod +x on *.sh).
copy_file .claude
copy_file gptme.toml
copy_file .pre-commit-config.yaml
copy_file .github/root-structure-allowlist.yaml
copy_file .gitignore
copy_file .gitmodules

# Core scripts (context generation is always needed)
# Copy scripts directory, then optionally remove autonomous runs
# scripts/git-safe-commit (a symlink into gptme-contrib) is copied along with the
# rest of scripts/; cp -r preserves it as a symlink.
copy_file scripts

# Remove template-specific scripts that belong in the template but not in instantiated agents:
#   check-symlinks.py — template maintenance tool (checks for drift in the template itself)
#   fork.sh / fork.py — template instantiation tools (agents don't fork other agents, YAGNI)
#   test-commit-memory.sh — regression runner for the template's commit-memory.sh script
rm -f "${TARGET_DIR}/scripts/check-symlinks.py"
rm -f "${TARGET_DIR}/scripts/fork.sh"
rm -f "${TARGET_DIR}/scripts/fork.py"
rm -f "${TARGET_DIR}/scripts/test-commit-memory.sh"

if [ "$WITH_AUTONOMOUS" = false ]; then
    echo "  Skipping: autonomous run scripts"
    rm -rf "${TARGET_DIR}/scripts/runs"
    # Create stub so doc links resolve
    mkdir -p "${TARGET_DIR}/scripts/runs/autonomous"
    {
        echo "# Autonomous Runs (not included)"
        echo ""
        echo "This agent was created without autonomous run infrastructure."
        echo "To add it, re-fork without \`--without-autonomous\`, or copy from the template."
    } > "${TARGET_DIR}/scripts/runs/autonomous/README.md"
    # Strip docs for run scripts that are not included in this fork.
    perl -i -0pe 's/<!--autonomous-->.*?<!--\/autonomous-->\n?//gs' "${TARGET_DIR}/README.md" "${TARGET_DIR}/TOOLS.md" "${TARGET_DIR}/TASKS.md"
else
    # Fill in the launchers' agent name, so they work without editing. It lands
    # in a double-quoted bash string ($ and ` need escaping) and in lock file
    # names (no slash).
    find "${TARGET_DIR}/scripts/runs" -type f -name "*.sh" -print0 | while IFS= read -r -d '' file; do
        NEW_AGENT="$NEW_AGENT" perl -i -pe \
            'BEGIN { $n = $ENV{NEW_AGENT}; $n =~ s{/}{-}g; $n =~ s/([\$`])/\\$1/g } s/^AGENT_NAME="YourAgent"/AGENT_NAME="$n"/' "$file"
    done
fi

# Copy base knowledge
copy_file knowledge/agent-forking.md
copy_file knowledge/forking-workspace.md
# The README links to it
copy_file knowledge/portable-agent-apps.md

# Ship the memory index stub so the directory exists in a fresh fork and
# scripts/setup-memory.sh has a real bridge target (durability, not gptme
# visibility). See AGENTS.md "## Memory".
copy_file memory/MEMORY.md

# Copy lessons (always included — core learning system)
copy_file lessons/README.md
copy_file lessons/TEMPLATE.md
copy_file lessons/tools

# Optional: state/queue system
if [ "$WITH_STATE" = true ]; then
    copy_file state
else
    echo "  Skipping: state/queue system"
    # Create stub so doc links resolve
    mkdir -p "${TARGET_DIR}/state"
    {
        echo "# State (not included)"
        echo ""
        echo "This agent was created without the state/queue system."
        echo "To add it, re-fork without the \`--without-state\` flag, or copy from the template."
    } > "${TARGET_DIR}/state/README.md"
    # Strip state sections from README
    perl -i -0pe 's/<!--state-->.*?<!--\/state-->\n?//gs' "${TARGET_DIR}/README.md"
fi

# Optional: projects directory
if [ "$WITH_PROJECTS" = true ]; then
    copy_file projects/README.md
else
    echo "  Skipping: projects directory"
    # Create stub so gptme.toml reference to projects/README.md doesn't fail
    mkdir -p "${TARGET_DIR}/projects"
    {
        echo "# Projects (not included)"
        echo ""
        echo "This agent was created without the projects directory."
        echo "To add it, re-fork without the \`--without-projects\` flag, or copy from the template."
    } > "${TARGET_DIR}/projects/README.md"
fi

# Optional: people directory
if [ "$WITH_PEOPLE" = true ]; then
    copy_file people/templates/person.md
else
    echo "  Skipping: people directory"
    # Create stub so doc links resolve
    mkdir -p "${TARGET_DIR}/people"
    {
        echo "# People (not included)"
        echo ""
        echo "This agent was created without the people directory."
        echo "To add it, re-fork without the \`--without-people\` flag, or copy from the template."
    } > "${TARGET_DIR}/people/README.md"
    # Strip people sections from README
    perl -i -0pe 's/<!--people-->.*?<!--\/people-->\n?//gs' "${TARGET_DIR}/README.md"
fi

# Clean up remaining conditional comment tags (keep content, remove markers)
perl -i -pe 's/<!--(?:autonomous|people|state|projects)-->//g; s/<!--\/(?:autonomous|people|state|projects)-->//g' "${TARGET_DIR}/README.md" "${TARGET_DIR}/TOOLS.md" "${TARGET_DIR}/TASKS.md"

# Copy templates (always included)
copy_file journal/templates/daily.md
copy_file tasks/templates/initial-agent-setup.md

# Record what the agent was made from, so scripts/update-from-template.sh can
# replay this fork at a newer revision and merge only what changed.
FORK_OPTIONS=()
[ "$WITH_AUTONOMOUS" = false ] && FORK_OPTIONS+=(--without-autonomous)
[ "$WITH_PEOPLE" = false ] && FORK_OPTIONS+=(--without-people)
[ "$WITH_PROJECTS" = false ] && FORK_OPTIONS+=(--without-projects)
[ "$WITH_STATE" = false ] && FORK_OPTIONS+=(--without-state)
[ "$WITH_DOTFILES" = false ] && FORK_OPTIONS+=(--no-dotfiles)
# No url= line: the template's name in a fork trips the check-names hook, and
# the update script knows the address. Add one for a template of your own.
{
    # An unpacked archive inside another repository would record that one's HEAD
    if [ -z "$(git -C "${SOURCE_DIR}" rev-parse --show-prefix 2>/dev/null)" ] \
        && FORK_REVISION=$(git -C "${SOURCE_DIR}" rev-parse HEAD 2>/dev/null); then
        echo "revision=${FORK_REVISION}"
    fi
    echo "name=${NEW_AGENT}"
    echo "options=${FORK_OPTIONS[*]:-}"  # :- for bash 3.2 (macOS) under set -u
} > "${TARGET_DIR}/.template-origin"

# Initialize git
(cd "${TARGET_DIR}" && git init)

# Clone and initialize the gptme-contrib submodule
(cd "${TARGET_DIR}" && git submodule add https://github.com/gptme/gptme-contrib.git gptme-contrib)
(cd "${TARGET_DIR}" && git submodule update --init --recursive)
# If the template pins gptme-contrib to a specific commit (e.g. ahead of master),
# fetch and checkout that exact commit in the forked workspace
# (a template downloaded as a ZIP is not a git checkout and has no pin)
CONTRIB_COMMIT=$( (git -C "${SOURCE_DIR}" ls-files -s gptme-contrib 2>/dev/null || true) | awk '{print $2}')
if [ -n "${CONTRIB_COMMIT}" ]; then
    CURRENT_COMMIT=$(cd "${TARGET_DIR}/gptme-contrib" && git rev-parse HEAD)
    if [ "${CURRENT_COMMIT}" != "${CONTRIB_COMMIT}" ]; then
        # Fetch the specific branch that contains the pinned commit, then checkout
        (cd "${TARGET_DIR}/gptme-contrib" && git fetch --all && git checkout "${CONTRIB_COMMIT}" 2>/dev/null) || true
        (cd "${TARGET_DIR}" && git add gptme-contrib)
    fi
fi

# Setup dotfiles if requested
if [ "$WITH_DOTFILES" = true ]; then
    echo "Setting up dotfiles with symlinks to gptme-contrib..."

    # Create dotfiles directory structure
    mkdir -p "${TARGET_DIR}/dotfiles/.config/git/hooks"

    # Create symlinks to individual files (allows selective ejection)
    ln -sf ../gptme-contrib/dotfiles/install.sh "${TARGET_DIR}/dotfiles/install.sh"
    ln -sf ../gptme-contrib/dotfiles/README.md "${TARGET_DIR}/dotfiles/README.md"
    # install.sh points people here; it looks for the script next to itself
    ln -sf ../gptme-contrib/dotfiles/chain-global-hooks.sh "${TARGET_DIR}/dotfiles/chain-global-hooks.sh"
    # Every hook contrib ships: a list here goes stale, and a missing hook is silent
    for hook in "${TARGET_DIR}/gptme-contrib/dotfiles/.config/git/hooks"/*; do
        [ -f "$hook" ] || continue
        hook="$(basename "$hook")"
        ln -sf "../../../../gptme-contrib/dotfiles/.config/git/hooks/${hook}" "${TARGET_DIR}/dotfiles/.config/git/hooks/${hook}"
    done

    echo "✓ Dotfiles symlinks created (use dotfiles/install.sh to activate)"
fi

# Wire the version-controlled memory bridge. Guarded + idempotent: a graceful
# no-op on a pure-gptme host (no ~/.claude), it creates the Claude Code bridge
# symlink into memory/ otherwise, so a fresh fork's memory is version-controlled
# from the start instead of silently landing outside the repo.
# WORKSPACE and MEMORY_DIR are set so that the caller's own values are not used:
# this may run inside a session of another agent, which keeps its memory elsewhere.
(cd "${TARGET_DIR}" && WORKSPACE="$(pwd -P)" MEMORY_DIR=memory scripts/setup-memory.sh) || true

# Create initial setup task from template. The copy sits one level above the
# template, so rewrite its ../../docs/ links to ../docs/ (portable sed, no -i).
sed 's|](\.\./\.\./docs/|](../docs/|g' \
    "${TARGET_DIR}/tasks/templates/initial-agent-setup.md" \
    > "${TARGET_DIR}/tasks/initial-agent-setup.md"
# Put the seeded task in the always-included prompt files. Otherwise only
# context_cmd mentions it, and hosts that do not run context_cmd (an unapproved
# project config, no gptodo) start the first conversation unaware of the setup
# interview. The task tells the agent to drop this entry when setup is done.
awk '{ print } /^files = \[$/ && !done { print "  \"tasks/initial-agent-setup.md\",  # remove when setup is done"; done = 1 }' \
    "${TARGET_DIR}/gptme.toml" > "${TARGET_DIR}/gptme.toml.tmp"
mv "${TARGET_DIR}/gptme.toml.tmp" "${TARGET_DIR}/gptme.toml"
# Set creation timestamp if gptodo is available (optional tool)
if command -v gptodo > /dev/null 2>&1; then
    # Pin the tasks dir: a caller running inside another agent's workspace may
    # export GPTODO_TASKS_DIR, and gptodo would then look in the wrong tasks/.
    (cd "${TARGET_DIR}" && GPTODO_TASKS_DIR="$(pwd)/tasks" gptodo edit initial-agent-setup --set created "$(iso_datetime)")
else
    echo "Note: gptodo not installed - skipping timestamp update"
    echo "Install with: uv tool install git+https://github.com/gptme/gptme-contrib#subdirectory=packages/gptodo"
fi

# Prefer prek (faster Rust-based runner), fall back to pre-commit
PRE_COMMIT_BIN=$(command -v prek 2>/dev/null || command -v pre-commit 2>/dev/null || true)

# Install pre-commit hooks if a hook runner is available
# (may fail if core.hooksPath is set — that's fine, hooks still run via global config)
# shellcheck disable=SC2015  # A && B || C is intentional: ignore install failure
[ -n "$PRE_COMMIT_BIN" ] && (cd "${TARGET_DIR}" && "$PRE_COMMIT_BIN" install) || true

# Stage files first, then run hook runner to format them
(cd "${TARGET_DIR}" && git add .)

# Run hook runner to format staged files, then restage any changes
if [ -n "$PRE_COMMIT_BIN" ]; then
    # shellcheck disable=SC2015  # hook runner failures are intentionally swallowed
    (cd "${TARGET_DIR}" && "$PRE_COMMIT_BIN" run || true)
    (cd "${TARGET_DIR}" && git add .)
fi

# Commit initial files (--no-verify: hooks may require tools like uv not yet available;
# the explicit pre-commit run above already handled formatting)
(cd "${TARGET_DIR}" && git commit --no-verify -m "feat: initialize ${NEW_AGENT} agent workspace")

# Make the target directory relative to the current directory (prettier output).
# The workspace is finished here: without python3, print the path as it was given.
if command -v python3 >/dev/null 2>&1; then
    TARGET_DIR_RELATIVE=$(python3 -c 'import os, shlex, sys; print(shlex.quote(os.path.relpath(sys.argv[1], sys.argv[2])))' "${TARGET_DIR}" "$(pwd)")
else
    TARGET_DIR_RELATIVE=$(printf '%q' "${TARGET_DIR}")
fi

# Build success message
EXTRAS_MSG=""
if [ "$WITH_DOTFILES" = true ]; then
    EXTRAS_MSG="${EXTRAS_MSG}
Dotfiles included! To activate git hooks:
  cd ${TARGET_DIR_RELATIVE}/dotfiles && ./install.sh
"
fi

# Show what systems were included
SYSTEMS_INCLUDED="journal, tasks, knowledge, lessons"
[ "$WITH_STATE" = true ] && SYSTEMS_INCLUDED="${SYSTEMS_INCLUDED}, state/queues"
[ "$WITH_AUTONOMOUS" = true ] && SYSTEMS_INCLUDED="${SYSTEMS_INCLUDED}, autonomous runs"
[ "$WITH_PEOPLE" = true ] && SYSTEMS_INCLUDED="${SYSTEMS_INCLUDED}, people"
[ "$WITH_PROJECTS" = true ] && SYSTEMS_INCLUDED="${SYSTEMS_INCLUDED}, projects"
[ "$WITH_DOTFILES" = true ] && SYSTEMS_INCLUDED="${SYSTEMS_INCLUDED}, dotfiles"

echo "
Agent workspace created successfully!

Systems included: ${SYSTEMS_INCLUDED}

Next steps:
1. cd ${TARGET_DIR_RELATIVE}
2. Start the agent with: gptme \"hello\"
3. The agent will guide you through the setup interview
4. Follow the agent's instructions to establish its identity
${EXTRAS_MSG}
The new agent workspace is ready in: ${TARGET_DIR}"
