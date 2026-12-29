#!/bin/bash
# Bring the template's repairs into this agent with one command.
#
# The agent was made by fork.sh, which renames and trims what it copies, so a
# plain `git merge` of the template has no common history and no common text.
# This script runs fork.sh twice, from the revision the agent was made from and
# from the new one, with the agent's own name and options, and then does a
# three-way merge per file: old render (base), this agent (ours), new render
# (theirs).
#
#   - a file the owner never changed is replaced by the new version
#   - a file both sides changed is merged; overlaps get conflict markers
#   - a file the template added is added, a file it removed is removed only
#     when the owner never changed it
#   - nothing the owner changed is overwritten without being shown
#
# Without conflicts the result is one commit; `git revert HEAD` undoes it.
# The revision, name and options are kept in .template-origin.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/update-from-template.sh [--from REV|YYYY-MM[-DD]] [--to REV] [--template URL|DIR] [--safe-only] [--dry-run]

  --from      revision the agent was made from, only needed when
              .template-origin is missing; a day or month picks the template
              as it was before that day or month began
  --to        template revision to update to (default: its default branch)
  --template  template repository (default: url= in .template-origin, else
              the template on GitHub)
  --safe-only take only additions and untouched-file repairs; leave
              owner-modified files byte-identical and record their merge base
              in .template-origin for a later ordinary update
  --dry-run   show what would change, write nothing
EOF
}

FROM="" TO="HEAD" TEMPLATE="" TEMPLATE_ARG="" SAFE_ONLY=false DRY_RUN=false
while [[ $# -gt 0 ]]; do
    case $1 in
        --from) FROM="$2"; shift 2 ;;
        --to) TO="$2"; shift 2 ;;
        --template) TEMPLATE="$2"; TEMPLATE_ARG="$2"; shift 2 ;;
        --safe-only) SAFE_ONLY=true; shift ;;
        --dry-run) DRY_RUN=true; shift ;;
        -h|--help) usage; exit 0 ;;
        *) echo "Unknown argument: $1" >&2; usage >&2; exit 1 ;;
    esac
done

# A relative directory means relative to where the user stands, not to the
# repository root we move to next.
if [ -n "$TEMPLATE_ARG" ] && [ -d "$TEMPLATE_ARG" ]; then
    TEMPLATE="$(CDPATH='' cd -- "$TEMPLATE_ARG" && pwd)"
    TEMPLATE_ARG="$TEMPLATE"
fi

AGENT_DIR="$(git rev-parse --show-toplevel)"
cd "$AGENT_DIR"
ORIGIN_FILE=".template-origin"

origin_get() {
    if [ -f "$ORIGIN_FILE" ]; then sed -n "s/^$1=//p" "$ORIGIN_FILE" | tail -1; fi
}

if [ -n "$(git status --porcelain --ignore-submodules=dirty)" ]; then
    echo "Error: commit or stash your changes first, so the update is one commit of its own." >&2
    exit 1
fi

# fork.sh renames every occurrence of the template's own name in the files it
# copies, this one included, so the default address is assembled at run time.
DEFAULT_TEMPLATE="https://github.com/gptme/$(printf '%s-%s-%s' gptme agent template).git"
TEMPLATE="${TEMPLATE:-$(origin_get url)}"
if [ -z "$TEMPLATE" ] && [ "$(origin_get own_template)" = true ]; then
    echo "Error: this agent was updated from a template of your own, whose address is not recorded; pass --template (or --template $DEFAULT_TEMPLATE to go back)." >&2
    exit 1
fi
TEMPLATE="${TEMPLATE:-$DEFAULT_TEMPLATE}"

NAME="$(origin_get name)"
if [ -z "$NAME" ]; then
    NAME="$(sed -n 's/^name *= *"\(.*\)"$/\1/p' gptme.toml 2>/dev/null | sed -n 1p)"
fi
if [ -z "$NAME" ]; then
    echo "Error: no agent name in $ORIGIN_FILE or gptme.toml" >&2
    exit 1
fi

# Options: recorded, or read off the stubs fork.sh leaves for what it skipped.
if [ -f "$ORIGIN_FILE" ]; then
    read -r -a OPTIONS <<< "$(origin_get options)"
else
    OPTIONS=()
    grep -qs "not included" scripts/runs/autonomous/README.md && OPTIONS+=(--without-autonomous)
    grep -qs "not included" people/README.md && OPTIONS+=(--without-people)
    grep -qs "not included" projects/README.md && OPTIONS+=(--without-projects)
    grep -qs "not included" state/README.md && OPTIONS+=(--without-state)
    [ -d dotfiles ] || OPTIONS+=(--no-dotfiles)
fi

# An https address can carry a token (https://user:token@host/...): never
# print it or write it into .template-origin, which is committed.
redact_url() { printf '%s' "$1" | sed -E 's#^(https?://)[^/@]*@#\1#'; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
echo "Fetching the template from $(redact_url "$TEMPLATE")..."
git clone --quiet "$TEMPLATE" "$WORK/template"
tgit() { git -C "$WORK/template" "$@"; }

resolve_rev() {
    local rev="$1"
    if [[ "$rev" =~ ^[0-9]{4}-[0-9]{2}(-[0-9]{2})?$ ]]; then
        # Err on the old side: a base older than the agent at worst marks more
        # conflicts, while a newer one quietly undoes the template's changes in
        # between. So a day or a month means the revision before it began.
        # Days begin first at UTC+14; without a zone git would use this machine's.
        local until="$rev 00:00:00 +1400"
        [[ "$rev" =~ ^[0-9]{4}-[0-9]{2}$ ]] && until="$rev-01 00:00:00 +1400"
        # along the history of the target revision, not whatever the clone checked out
        tgit rev-list -1 --first-parent --until="$until" "${NEW_REV:-HEAD}"
    else
        tgit rev-parse --verify --quiet "$rev^{commit}" || tgit rev-parse --verify --quiet "origin/$rev^{commit}"
    fi
}

NEW_REV=""
NEW_REV="$(resolve_rev "$TO")" || true
# A revision the owner gave may be older than the agent; a recorded one is exact.
FROM_GIVEN=true
FIRST="$(git log --max-parents=0 --format=%cs HEAD | tail -1)"  # not head: SIGPIPE under pipefail
if [ -z "$FROM" ]; then
    FROM="$(origin_get revision)"
    if [ -n "$FROM" ]; then FROM_GIVEN=false; fi
fi
if [ -z "$FROM" ]; then
    # Agents made before .template-origin existed: ask from which month.
    GUESS="${FIRST%-*}"
    if [ -t 0 ]; then
        echo "This agent does not say which template revision it was made from."
        echo "Give the day or month it was made; when unsure, an earlier one only gives more conflicts, a later one can quietly undo repairs."
        read -r -p "Made on (YYYY-MM-DD or YYYY-MM)? [$FIRST, its first commit] " FROM
        FROM="${FROM:-$FIRST}"
    else
        echo "Error: no $ORIGIN_FILE; pass --from with the day the agent was made (its first commit: --from $FIRST), or the month (--from $GUESS) when unsure." >&2
        exit 1
    fi
fi
OLD_REV="$(resolve_rev "$FROM")" || true
if [ -z "$OLD_REV" ]; then
    echo "Error: the template has no revision '$FROM'; its history starts $(tgit log --max-parents=0 --format='%cs (%h)' HEAD | tail -1)" >&2
    if ! $FROM_GIVEN; then
        # Forked from a copy with a history of its own ("Use this template").
        echo "$ORIGIN_FILE names it, so the agent was made from a copy of the template. Pass --from with the day it was made (its first commit: --from $FIRST)." >&2
    fi
    exit 1
fi
if [ -z "$NEW_REV" ]; then
    echo "Error: the template has no revision '$TO'" >&2
    exit 1
fi
# Deferred entries from an earlier --safe-only run: each line is
# deferred=<base-rev>:<repo-relative-path> so a later ordinary update
# still merges from the file's original base.
PRIOR_DEFERRED=()
EXTRA_BASES=()
if [ -f "$ORIGIN_FILE" ]; then
    while IFS= read -r entry; do
        [ -n "$entry" ] || continue
        PRIOR_DEFERRED+=("$entry")
    done < <(sed -n 's/^deferred=//p' "$ORIGIN_FILE")
fi
prior_deferred_base() {
    local target="$1" entry
    for entry in ${PRIOR_DEFERRED[@]+"${PRIOR_DEFERRED[@]}"}; do
        if [ "${entry#*:}" = "$target" ]; then
            printf '%s' "${entry%%:*}"
            return 0
        fi
    done
    return 1
}
add_extra_base() {
    local rev="$1" b
    [ "$rev" = "$OLD_REV" ] && return 0
    for b in ${EXTRA_BASES[@]+"${EXTRA_BASES[@]}"}; do
        [ "$b" = "$rev" ] && return 0
    done
    EXTRA_BASES+=("$rev")
}

if [ "$OLD_REV" = "$NEW_REV" ] && [ ${#PRIOR_DEFERRED[@]} -eq 0 ]; then
    echo "Already at template revision ${NEW_REV:0:7}."
    exit 0
fi
for entry in ${PRIOR_DEFERRED[@]+"${PRIOR_DEFERRED[@]}"}; do
    base_rev="${entry%%:*}"
    if ! tgit cat-file -e "$base_rev^{commit}" 2>/dev/null; then
        echo "Error: the template has no deferred base revision '$base_rev' (from $ORIGIN_FILE)" >&2
        exit 1
    fi
    add_extra_base "$base_rev"
done
if [ "$OLD_REV" = "$NEW_REV" ]; then
    echo "Applying deferred repairs for '$NAME' at template ${NEW_REV:0:7} (options: ${OPTIONS[*]:-none})"
else
    echo "Updating '$NAME' from template ${OLD_REV:0:7} to ${NEW_REV:0:7} (options: ${OPTIONS[*]:-none})"
fi

# A linked worktree or a plain clone has no gptme-contrib checked out. Without it
# the pin could not follow below, and later updates would not mention it again.
if ! $DRY_RUN && [ ! -e gptme-contrib/.git ] && [ -n "$(git ls-files -- gptme-contrib)" ]; then
    git submodule update --init --quiet gptme-contrib \
        || echo "Warning: could not check out gptme-contrib." >&2
fi

# The renders clone this agent's gptme-contrib, so it has to hold all needed
# pins already: fork.sh ignores a failed checkout, and a render that kept the
# old pin would drop the shared repairs silently. Fetch them before rendering.
if [ -e gptme-contrib/.git ]; then
    for rev in "$OLD_REV" "$NEW_REV" ${EXTRA_BASES[@]+"${EXTRA_BASES[@]}"}; do
        pin="$(tgit ls-tree "$rev" gptme-contrib | awk '{print $3}')"
        [ -n "$pin" ] || continue
        git -C gptme-contrib cat-file -e "$pin^{commit}" 2>/dev/null && continue
        git -C gptme-contrib fetch --quiet origin "$pin" 2>/dev/null \
            || git -C gptme-contrib fetch --quiet origin 2>/dev/null || true
        git -C gptme-contrib cat-file -e "$pin^{commit}" 2>/dev/null \
            || echo "Warning: gptme-contrib lacks ${pin:0:7}, a pin the template uses." >&2
    done
fi

# Render both revisions the way fork.sh made this agent. HOME is a scratch
# directory so fork.sh's memory bridge and git config never touch the real
# ones; gptme-contrib is cloned from this agent's own copy; hook runners and
# gptodo are stubbed so both renders format and stamp the same way.
mkdir -p "$WORK/home" "$WORK/bin"
for stub in prek pre-commit gptodo; do printf '#!/bin/sh\nexit 0\n' > "$WORK/bin/$stub"; chmod +x "$WORK/bin/$stub"; done
render() {
    local rev="$1" out="$2"
    tgit worktree add --quiet --detach "$WORK/src-$out" "$rev"
    local fork="$WORK/src-$out/scripts/fork.sh"
    [ -f "$fork" ] || fork="$WORK/src-$out/fork.sh"  # before 2026-01 it sat in the root
    local contrib_env=()
    if [ -e gptme-contrib/.git ]; then
        contrib_env=(GIT_CONFIG_COUNT=2
            GIT_CONFIG_KEY_0="url.$AGENT_DIR/gptme-contrib.insteadOf"
            GIT_CONFIG_VALUE_0=https://github.com/gptme/gptme-contrib.git
            GIT_CONFIG_KEY_1=protocol.file.allow GIT_CONFIG_VALUE_1=always)
    fi
    env HOME="$WORK/home" PATH="$WORK/bin:$PATH" ${contrib_env[@]+"${contrib_env[@]}"} \
        GIT_AUTHOR_NAME=template GIT_AUTHOR_EMAIL=template@localhost \
        GIT_COMMITTER_NAME=template GIT_COMMITTER_EMAIL=template@localhost \
        "$fork" ${OPTIONS[@]+"${OPTIONS[@]}"} "$WORK/$out/$(basename "$AGENT_DIR")" "$NAME" \
        > "$WORK/$out.log" 2>&1 || { echo "Error: fork.sh at ${rev:0:7} failed:" >&2; tail -20 "$WORK/$out.log" >&2; exit 1; }
    # fork.sh ignores a failed contrib checkout, so check what the render got.
    local pin got
    pin="$(tgit ls-tree "$rev" gptme-contrib | awk '{print $3}')"
    got="$(git -C "$WORK/$out/$(basename "$AGENT_DIR")/gptme-contrib" rev-parse HEAD 2>/dev/null || true)"
    if [ -n "$pin" ] && [ "$got" != "$pin" ]; then
        echo "Warning: the render at ${rev:0:7} kept gptme-contrib ${got:0:7}, not the template's ${pin:0:7}; the pin is followed after the merge instead." >&2
    fi
}
echo "Rendering template revisions with fork.sh..."
render "$NEW_REV" new
NEW="$WORK/new/$(basename "$AGENT_DIR")"
if [ "$OLD_REV" = "$NEW_REV" ]; then
    OLD="$NEW"
else
    render "$OLD_REV" old
    OLD="$WORK/old/$(basename "$AGENT_DIR")"
fi
for base_rev in ${EXTRA_BASES[@]+"${EXTRA_BASES[@]}"}; do
    render "$base_rev" "base-$base_rev"
done
base_dir_for_rev() {
    if [ "$1" = "$OLD_REV" ]; then printf '%s' "$OLD"
    else printf '%s' "$WORK/base-$1/$(basename "$AGENT_DIR")"; fi
}

list_files() { (cd "$1" && find . \( -path ./.git -o -path ./gptme-contrib \) -prune -o \( -type f -o -type l \) -print | sed 's|^\./||'); }
# Same content, kind (file or link, and the link's target) and executable bit:
# a repair that only makes a script executable is still a repair.
exec_bit() { if [ -x "$1" ]; then echo x; fi; }
same() {
    if [ -L "$1" ] || [ -L "$2" ]; then
        [ -L "$1" ] && [ -L "$2" ] && [ "$(readlink "$1")" = "$(readlink "$2")" ]
    else
        [ -f "$1" ] && [ -f "$2" ] && cmp -s "$1" "$2" \
            && [ "$(exec_bit "$1")" = "$(exec_bit "$2")" ]
    fi
}
take() {  # copy the new version over, keeping links as links
    TOUCHED+=("$1")
    $DRY_RUN && return 0
    mkdir -p "$(dirname "$1")"
    rm -f "$1"
    cp -P "$NEW/$1" "$1"
}
# A parent directory that is a link (say into gptme-contrib) or a file: writing
# there would change something else, so such paths are left alone.
blocked_parent() {
    local d
    d="$(dirname "$1")"
    while [ "$d" != "." ]; do
        # A dry run has not deleted the file that makes way for this directory
        if $DRY_RUN && printf '%s\n' ${REMOVED[@]+"${REMOVED[@]}"} | grep -qxF -- "$d"; then
            d="$(dirname "$d")"
            continue
        fi
        if [ -L "$d" ] || { [ -e "$d" ] && [ ! -d "$d" ]; } \
            || [ -L "$NEW/$d" ] || { [ -e "$NEW/$d" ] && [ ! -d "$NEW/$d" ]; }; then return 0; fi
        d="$(dirname "$d")"
    done
    return 1
}
merge() {  # three-way merge into the agent's copy
    local f="$1" base="${2:-$OLD/$1}" base_rev="${3:-$OLD_REV}" ok=true rc=0
    local label="template ${base_rev:0:7}"
    git merge-file -p -q -L yours -L "$label" -L "template ${NEW_REV:0:7}" \
        "$f" "$base" "$NEW/$f" > "$WORK/merged" || rc=$?
    # merge-file exits with the number of conflicts, at most 127; above that is
    # an error (255 for binary input), and copying its empty result would erase
    # the owner's file.
    if [ "$rc" -gt 127 ]; then
        SKIPPED+=("$f (both changed it and git cannot merge it; keep yours, compare by hand)")
        return 0
    fi
    [ "$rc" -eq 0 ] || ok=false
    if ! $ok && [ "$f" = .gitmodules ]; then
        # git reads it on every command, so conflict markers would break git itself
        SKIPPED+=("$f (your change and the template's overlap; compare by hand)")
        return 0
    fi
    if ! $DRY_RUN; then
        # A new file, not a rewrite in place: this very script may be the one
        # being merged, and bash keeps reading it while it runs.
        # The owner's executable bit, unless the template changed it.
        local exe=false
        [ -x "$f" ] && exe=true
        if [ "$base" != "$WORK/empty-base" ] && [ "$(exec_bit "$base")" != "$(exec_bit "$NEW/$f")" ]; then
            if [ -x "$NEW/$f" ]; then exe=true; else exe=false; fi
        fi
        rm -f "$f"
        cp "$WORK/merged" "$f"
        if $exe; then chmod +x "$f"; fi
    fi
    TOUCHED+=("$f")
    if $ok; then MERGED+=("$f"); else CONFLICTS+=("$f"); fi
}

UPDATED=() ADDED=() REMOVED=() MERGED=() CONFLICTS=() DEFERRED=() DEFERRED_PATHS=() SKIPPED=() TOUCHED=() REPLACED=()
while IFS= read -r f; do
    # The setup task is seeded once; an older agent got through setup without it.
    case "$f" in "$ORIGIN_FILE"|tasks/initial-agent-setup.md) continue ;; esac
    file_base_rev="$OLD_REV"
    is_prior_deferred=false
    if p_rev="$(prior_deferred_base "$f")"; then
        file_base_rev="$p_rev"
        is_prior_deferred=true
    fi
    o="$(base_dir_for_rev "$file_base_rev")/$f" n="$NEW/$f" a="$f"
    if { [ -e "$a" ] || [ -L "$a" ]; } && git check-ignore -q -- "$f"; then
        SKIPPED+=("$f (ignored local content stays untouched)")
        continue
    fi
    if [ -e "$o" ] || [ -L "$o" ]; then
        { [ -e "$n" ] || [ -L "$n" ]; } && same "$o" "$n" && continue  # template did not change it
    elif [ ! -e "$n" ] && [ ! -L "$n" ]; then
        continue  # deferred path absent from both base and new template
    fi
    if blocked_parent "$f"; then
        SKIPPED+=("$f (a directory above it is a link or a file in your agent)")
        continue
    fi
    if [ -e "$o" ] || [ -L "$o" ]; then
        # A directory in its place means the template removed the file
        if [ -f "$n" ] || [ -L "$n" ]; then
            if same "$a" "$n"; then continue                 # owner already has it
            elif same "$a" "$o"; then take "$f"; UPDATED+=("$f")
            elif [ ! -e "$a" ] && [ ! -L "$a" ]; then SKIPPED+=("$f (you deleted it; the template changed it)")
            elif [ -L "$a" ] || [ -L "$o" ] || [ -L "$n" ] || [ ! -f "$a" ]; then
                SKIPPED+=("$f (a link both changed; the template's is $(readlink "$n" 2>/dev/null || echo 'a file'))")
            elif $SAFE_ONLY; then
                DEFERRED+=("$file_base_rev:$f")
                DEFERRED_PATHS+=("$f")
            else merge "$f" "$o" "$file_base_rev"
            fi
        else  # the template removed it
            if same "$a" "$o"; then $DRY_RUN || rm -f "$a"; TOUCHED+=("$f"); REMOVED+=("$f")
                if [ -d "$n" ]; then REPLACED+=("$f"); fi
            elif [ -e "$a" ] || [ -L "$a" ]; then SKIPPED+=("$f (the template removed it; you changed it, so it stays)")
            fi
        fi
    else  # the template added it
        if [ ! -e "$a" ] && [ ! -L "$a" ]; then
            # An early --from also lists files the agent got at its fork. One
            # deleted by a commit other than an update was deleted by its owner.
            # With an exact base the file is new, whatever once had its name.
            deleted_by=""
            if $FROM_GIVEN || $is_prior_deferred; then
                deleted_by="$(git log -1 --diff-filter=D --format=%s HEAD -- ":(top,literal)$f" 2>/dev/null || true)"
            fi
            if [ -n "$deleted_by" ] && [[ "$deleted_by" != "chore: update from template "* ]]; then
                SKIPPED+=("$f (you deleted it; the template has it)")
            else take "$f"; ADDED+=("$f")
            fi
        elif same "$a" "$n"; then continue
        elif [ -L "$a" ] || [ -L "$n" ] || [ ! -f "$a" ] || git check-ignore -q -- "$f"; then
            SKIPPED+=("$f (the template added it; yours is ignored, not a regular file, or one is a link)")
        elif $SAFE_ONLY; then
            DEFERRED+=("$file_base_rev:$f")
            DEFERRED_PATHS+=("$f")
        else
            # An approximate --from may predate this file's introduction.
            # Surface an add/add conflict rather than silently losing a repair
            # when the recorded template revision advances.
            : > "$WORK/empty-base"
            merge "$f" "$WORK/empty-base" "$file_base_rev"
        fi
    fi
done < <({
    list_files "$OLD"
    list_files "$NEW"
    for entry in ${PRIOR_DEFERRED[@]+"${PRIOR_DEFERRED[@]}"}; do
        printf '%s\n' "${entry#*:}"
    done
} | sort -u)

# gptme-contrib: follow the template's pin when the agent still has the old one.
CONTRIB_NOTE=""
# Read from the template, not the renders: they clone this agent's copy, which
# may not have the new pin yet.
OLD_PIN="$(tgit ls-tree "$OLD_REV" gptme-contrib | awk '{print $3}')"
NEW_PIN="$(tgit ls-tree "$NEW_REV" gptme-contrib | awk '{print $3}')"
MY_PIN="$(git ls-files -s gptme-contrib | awk '{print $2}')"
if [ -n "$NEW_PIN" ] && [ "$OLD_PIN" != "$NEW_PIN" ] && [ "$MY_PIN" != "$NEW_PIN" ]; then
    if [ "$MY_PIN" = "$OLD_PIN" ] && $DRY_RUN; then
        CONTRIB_NOTE="gptme-contrib: ${OLD_PIN:0:7} -> ${NEW_PIN:0:7}"
    elif [ "$MY_PIN" = "$OLD_PIN" ] \
        && [ -e gptme-contrib/.git ] \
        && { git -C gptme-contrib cat-file -e "$NEW_PIN^{commit}" || git -C gptme-contrib fetch --quiet origin; } 2>/dev/null \
        && git -C gptme-contrib checkout --quiet "$NEW_PIN" 2>/dev/null; then
        CONTRIB_NOTE="gptme-contrib: ${OLD_PIN:0:7} -> ${NEW_PIN:0:7}"
        TOUCHED+=(gptme-contrib)
    else
        # Listed, so the commit message keeps it: the next run starts from the
        # new revision and has nothing to say about this pin.
        SKIPPED+=("gptme-contrib (the template now pins ${NEW_PIN:0:7}, you have ${MY_PIN:0:7}; not changed)")
    fi
fi

show() { local title="$1"; shift; [ $# -gt 0 ] || return 0; echo "$title ($#):"; printf '  %s\n' "$@"; }
echo
show "Taken over (you never changed them)" ${UPDATED[@]+"${UPDATED[@]}"}
show "Added" ${ADDED[@]+"${ADDED[@]}"}
show "Removed (you never changed them)" ${REMOVED[@]+"${REMOVED[@]}"}
show "Merged with your changes" ${MERGED[@]+"${MERGED[@]}"}
show "CONFLICTS, marked in the file" ${CONFLICTS[@]+"${CONFLICTS[@]}"}
show "Deferred (owner-modified, left untouched; run without --safe-only to merge)" ${DEFERRED_PATHS[@]+"${DEFERRED_PATHS[@]}"}
show "Left alone, look at them yourself" ${SKIPPED[@]+"${SKIPPED[@]}"}
[ -n "$CONTRIB_NOTE" ] && echo "$CONTRIB_NOTE"

# The setup task is seeded once. An agent that finished setup and deleted it
# must not get a prompt entry pointing at a file it does not have.
if [ ! -e tasks/initial-agent-setup.md ] && [ -f gptme.toml ] \
    && grep -q 'tasks/initial-agent-setup.md' gptme.toml \
    && ! printf '%s\n' ${CONFLICTS[@]+"${CONFLICTS[@]}"} ${DEFERRED_PATHS[@]+"${DEFERRED_PATHS[@]}"} | grep -qx gptme.toml \
    && { ! $SAFE_ONLY || same gptme.toml "$NEW/gptme.toml" || same gptme.toml "$OLD/gptme.toml"; }; then
    if ! $DRY_RUN; then
        # Take out the array element, not the line: an owner may have written
        # the array on one line, and a whole-line delete would drop the rest.
        perl -0pi -e '
            s{^[ \t]*"tasks/initial-agent-setup\.md"[ \t]*,?[ \t]*(?:\#[^\n]*)?\n}{}mg;
            s{"tasks/initial-agent-setup\.md"[ \t]*,[ \t]*}{}g;
            s{[ \t]*,[ \t]*"tasks/initial-agent-setup\.md"}{}g;
            s{"tasks/initial-agent-setup\.md"}{}g;
        ' gptme.toml
        TOUCHED+=(gptme.toml)
    fi
    echo "gptme.toml: dropped the prompt entry for the setup task you no longer have"
fi

# What the code cannot do: the change list's entries that are new or edited
# since the old revision, each one whole and under its own heading.
tgit show "$OLD_REV:CHANGELOG.md" > "$WORK/notes-old" 2>/dev/null || true
tgit show "$NEW_REV:CHANGELOG.md" > "$WORK/notes-new" 2>/dev/null || true
NOTES="$(awk '
    function flush() {
        sub(/\n+$/, "", entry)
        if (entry != "") {
            if (kind == "old") seen[entry] = 1
            else if (!(entry in seen)) print entry "\n"
        }
        entry = ""
    }
    FNR == 1 || /^## / { flush(); kind = which; dated = /^## [0-9]/ }
    dated { entry = entry $0 "\n" }
    END { flush() }
' which=old "$WORK/notes-old" which=new "$WORK/notes-new")"
if [ -n "$NOTES" ]; then
    echo
    echo "Change list entries since ${OLD_REV:0:7} (CHANGELOG.md); check the ones that need a hand:"
    while IFS= read -r line; do echo "  $line"; done <<< "$NOTES"
fi

$DRY_RUN && { echo; echo "Dry run: nothing written."; exit 0; }

# The address is kept only when someone wrote one in: the default would trip
# the check-names hook, which refuses the template's name in a fork.
RECORDED_URL="$(origin_get url)"
OWN_TEMPLATE="$(origin_get own_template)"
# An explicit --template is a choice to keep, not a one-off: the next run
# would otherwise fall back to the template on GitHub.
if [ -n "$TEMPLATE_ARG" ]; then
    RECORDED_URL="$(redact_url "$TEMPLATE_ARG")"; OWN_TEMPLATE=""
    if [ "$RECORDED_URL" != "$TEMPLATE_ARG" ]; then
        echo "Recorded the template's address without its credentials; give them to git with a credential helper."
    fi
fi
# Construct the name, as above: fork.sh replaces the literal template name.
OFFICIAL_PATH="gptme/$(printf '%s-%s-%s' gptme agent template)"
case "${RECORDED_URL%.git}" in
    "https://github.com/$OFFICIAL_PATH"|"git@github.com:$OFFICIAL_PATH"|"ssh://git@github.com/$OFFICIAL_PATH")
        RECORDED_URL="$DEFAULT_TEMPLATE" ;;
esac
if [ "$RECORDED_URL" = "$DEFAULT_TEMPLATE" ]; then
    RECORDED_URL=""
elif [[ "$RECORDED_URL" == *"$(printf '%s-%s' gptme agent)"* ]]; then
    echo "Not recorded in $ORIGIN_FILE, because check-names refuses that name in an agent; pass it again next time: --template $RECORDED_URL"
    RECORDED_URL=""
    # Remember that there was one, so a plain run stops instead of using ours.
    OWN_TEMPLATE=true
fi
{
    if [ -n "$RECORDED_URL" ]; then echo "url=$RECORDED_URL"; fi
    if [ -n "$OWN_TEMPLATE" ]; then echo "own_template=$OWN_TEMPLATE"; fi
    echo "revision=$NEW_REV"
    echo "name=$NAME"
    echo "options=${OPTIONS[*]:-}"
    for entry in ${DEFERRED[@]+"${DEFERRED[@]}"}; do
        echo "deferred=$entry"
    done
} > "$ORIGIN_FILE"

if [ "$OLD_REV" = "$NEW_REV" ]; then
    MSG="chore: apply deferred template updates at ${NEW_REV:0:7}"
elif $SAFE_ONLY; then
    MSG="chore: update from template ${OLD_REV:0:7}..${NEW_REV:0:7} (safe only)"
else
    MSG="chore: update from template ${OLD_REV:0:7}..${NEW_REV:0:7}"
fi
# The next run starts from the new revision and will not offer skipped files
# again, so the update's commit keeps the list.
MSG_FILE="$(git rev-parse --absolute-git-dir)/template-update-msg"
{
    echo "$MSG"
    if [ ${#DEFERRED_PATHS[@]} -gt 0 ]; then
        printf '\nDeferred (run without --safe-only to merge):\n'
        printf '  %s\n' "${DEFERRED_PATHS[@]}"
    fi
    if [ ${#SKIPPED[@]} -gt 0 ]; then
        printf '\nLeft alone, look at them yourself:\n'
        printf '  %s\n' "${SKIPPED[@]}"
    fi
} > "$MSG_FILE"
MSG_FILE_Q="$(printf '%q' "$MSG_FILE")"
# Stage only what this update touched: another session may write to the same
# checkout while the renders run, and the commit (and its revert) is the update's.
TOUCHED+=("$ORIGIN_FILE")
OURS=()
for f in "${TOUCHED[@]}"; do
    # git add fails on an ignored path, and on one that is gone and was never tracked
    if git check-ignore -q -- "$f"; then continue; fi
    if [ -e "$f" ] || [ -L "$f" ] || git ls-files --error-unmatch -- "$f" >/dev/null 2>&1; then
        git add -- "$f"
        OURS+=("$f")
    fi
done
# A file that turned into a directory: git commit refuses its name and takes the
# paths below it.
COMMIT=()
for f in "${OURS[@]}"; do
    replaced=false
    for r in ${REPLACED[@]+"${REPLACED[@]}"}; do
        if [ "$f" = "$r" ]; then replaced=true; fi
    done
    if ! { $replaced && [ -d "$f" ]; }; then COMMIT+=("$f"); fi
done
# The commands shown below name the update's paths only, like the commit does.
# Absolute, and paths from the top: they also work from a subdirectory.
PATHS_FILE="$(git rev-parse --absolute-git-dir)/template-update-paths"
printf ':(top,literal)%s\n' "${COMMIT[@]}" > "$PATHS_FILE"
FINISH="git commit -F $MSG_FILE_Q --pathspec-from-file=$(printf '%q' "$PATHS_FILE")"
if [ ${#CONFLICTS[@]} -gt 0 ]; then
    git reset --quiet -- ${CONFLICTS[@]+"${CONFLICTS[@]}"}
    echo
    GIVE_UP="git restore --source=HEAD --staged --worktree --pathspec-from-file=$(printf '%q' "$PATHS_FILE")"
    # Where a directory took a file's place, the file comes back once the paths
    # above emptied it. Restoring it over other files would delete them.
    for r in ${REPLACED[@]+"${REPLACED[@]}"}; do
        [ -d "$r" ] || continue
        back="git restore --source=HEAD --staged --worktree -- $(printf '%q' ":(top,literal)$r")"
        kept="Not restored, it holds other files: $r. Move them away, then: $back"
        GIVE_UP+=" && { test ! -e $(printf '%q' "$AGENT_DIR/$r") || { echo $(printf '%q' "$kept") >&2; false; }; } && $back"
    done
    echo "Resolve the conflicts, then: $FINISH"
    echo "To give up instead: $GIVE_UP && git submodule update"
    exit 2
fi
if git diff --cached --quiet -- "${OURS[@]}"; then
    echo "Nothing to commit."
    exit 0
fi
# Only these paths: the index may hold what another session staged meanwhile.
git commit --quiet -F "$MSG_FILE" -- "${COMMIT[@]}" || { echo "The commit was refused (a hook?); the update is staged: fix it, then: $FINISH" >&2; exit 1; }
echo
echo "Committed $(git rev-parse --short HEAD) \"$MSG\". To undo it: git revert HEAD && git submodule update"
