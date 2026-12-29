#!/usr/bin/env bash
# scripts/test-commit-memory.sh — regression tests for commit-memory.sh
#
# Covers:
#   1. Helper-unavailable route (fallback plain commit, no git-safe-commit)
#   2. Helper-present route (git-safe-commit stub present)
#   3. Staged rename where source tail matches a memory file (was exit 128 / silent corruption)
#   4. Added-then-deleted (AD) path must not block later memory commits
#   5. A session committing or removing a file between the listing and the commit
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMMIT_MEMORY="$SCRIPT_DIR/commit-memory.sh"
PASS=0
FAIL=0

# commit-memory.sh uses git-safe-commit only where flock and bash >= 4.4 exist. The
# stubs below need neither, so stand-ins keep those tests on that route on every
# machine. The bash one only answers the version question; the rest it passes on.
SHIMS="$(mktemp -d)"
trap 'rm -rf "$SHIMS"' EXIT
if ! command -v flock >/dev/null 2>&1; then
    printf '#!/bin/sh\nexit 0\n' >"$SHIMS/flock"
fi
REAL_BASH="$(command -v bash)"
if ! "$REAL_BASH" -c '((BASH_VERSINFO[0] * 100 + BASH_VERSINFO[1] >= 404))'; then
    cat >"$SHIMS/bash" <<SHIM
#!/bin/sh
case "\$2" in *BASH_VERSINFO*) exit 0 ;; esac
exec "$REAL_BASH" "\$@"
SHIM
fi
for shim in "$SHIMS"/*; do
    [ ! -e "$shim" ] || chmod +x "$shim"
done
PATH="$SHIMS:$PATH"

run_test() {
    local name="$1"
    local fn="$2"
    # Capture exit code explicitly — don't call fn as an `if` condition (that disables set -e
    # inside the function, causing || return 1 assertions to silently pass).
    local rc=0
    { "$fn" 2>&1; rc=$?; } || true
    if [[ $rc -eq 0 ]]; then
        echo "PASS: $name"
        PASS=$((PASS + 1))
    else
        echo "FAIL: $name (exit $rc)"
        FAIL=$((FAIL + 1))
    fi
}

setup_repo() {
    local dir="$1"
    # Use a non-master branch so the "no direct commits to master" hook doesn't block.
    git init -q -b work "$dir"
    git -C "$dir" config user.email "agent@example.com"
    git -C "$dir" config user.name "Agent"
    mkdir -p "$dir/memory" "$dir/scripts"
    touch "$dir/memory/.keep"
    # Copy the script under test into the repo so BASH_SOURCE[0] resolves to the right root.
    cp "$COMMIT_MEMORY" "$dir/scripts/commit-memory.sh"
    mkdir -p "$dir/scripts/lib"
    cp "$SCRIPT_DIR/lib/portable.sh" "$dir/scripts/lib/portable.sh"
    chmod +x "$dir/scripts/commit-memory.sh"
    git -C "$dir" add .
    ALLOW_GIT_IDENTITY=1 git -C "$dir" commit -q -m "init"
}

# Test 1: helper-unavailable — new memory file committed via plain fallback
test_no_helper() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    echo "data" >"$repo/memory/new.md"
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    git -C "$repo" show HEAD -- memory/new.md | grep -q "data" || { echo "  new.md not in HEAD"; return 1; }
    rm -rf "$repo"
}

# Test 2: helper-present — delegates to git-safe-commit stub
test_with_helper() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    mkdir -p "$repo/scripts"
    # Minimal git-safe-commit stub: same CLI contract as the real one
    cat >"$repo/scripts/git-safe-commit" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
files=(); msg=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -m) msg="$2"; shift 2 ;;
        --) shift; files+=("$@"); break ;;
        *) files+=("$1"); shift ;;
    esac
done
git add -- "${files[@]}"
ALLOW_GIT_IDENTITY=1 git commit -m "$msg" -- "${files[@]}"
touch "$(git rev-parse --git-dir)/helper-ran"
STUB
    chmod +x "$repo/scripts/git-safe-commit"
    echo "helper-data" >"$repo/memory/via-helper.md"
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    [ -e "$repo/.git/helper-ran" ] || { echo "  git-safe-commit did not run"; return 1; }
    git -C "$repo" show HEAD -- memory/via-helper.md | grep -q "helper-data" || { echo "  via-helper.md not in HEAD"; return 1; }
    rm -rf "$repo"
}

# Test 3: staged rename with outside-memory source whose tail matches a memory file.
# Before the fix: git status parsing mangled the old-path → exit 128 or silent corruption.
test_staged_rename_outside_source() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    mkdir -p "$repo/docs"
    echo "outside" >"$repo/docs/notes.md"
    echo "inside" >"$repo/memory/notes.md"
    git -C "$repo" add .
    ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "add files"
    # Stage a rename outside memory/ (docs/notes.md → docs/renamed.md)
    git -C "$repo" mv docs/notes.md docs/renamed.md
    # Add an uncommitted file in memory/
    echo "new" >"$repo/memory/new.md"
    # commit-memory.sh must commit only memory/new.md and not crash on the staged rename
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    git -C "$repo" show HEAD -- memory/new.md | grep -q "new" || { echo "  memory/new.md not in HEAD"; return 1; }
    # Staged rename must still be staged — commit-memory must not have touched it
    git -C "$repo" diff --cached --name-only | grep -q "docs/renamed.md" || { echo "  staged rename was lost"; return 1; }
    rm -rf "$repo"
}

# Test 4: in-memory rename — both sides committed in one sweep, second sweep is no-op.
# Before the fix: first sweep committed only the destination; the staged deletion remained,
# causing exit 128 on the second sweep.
test_in_memory_rename() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    echo "base data" >"$repo/memory/baseline.md"
    git -C "$repo" add .
    ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "add baseline"
    # Stage an in-memory rename
    git -C "$repo" mv memory/baseline.md memory/renamed.md
    # First sweep: must commit both destination and source deletion
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    git -C "$repo" show HEAD -- memory/renamed.md | grep -q "base data" || { echo "  renamed.md not in HEAD"; return 1; }
    # Source deletion must be in HEAD (not still staged)
    if git -C "$repo" diff --cached --name-only | grep -q "memory/baseline.md"; then
        echo "  baseline.md deletion still staged after first sweep"; return 1
    fi
    if git -C "$repo" ls-files memory/baseline.md | grep -q .; then
        echo "  baseline.md still tracked in HEAD"; return 1
    fi
    # Second sweep must be a clean no-op (exit 0, no new commit)
    local before_count after_count
    before_count=$(git -C "$repo" rev-list --count HEAD)
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    after_count=$(git -C "$repo" rev-list --count HEAD)
    [ "$before_count" -eq "$after_count" ] || { echo "  second sweep created an extra commit (exit-128 regression)"; return 1; }
    rm -rf "$repo"
}

# Test 5: standalone staged deletion — git rm'd file is committed by sweep, second sweep no-op.
# Before the fix: D records entered add_files, causing "pathspec did not match any files" on sweep.
test_staged_deletion() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    echo "ephemeral" >"$repo/memory/baseline.md"
    git -C "$repo" add .
    ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "add baseline"
    # Stage a deletion
    git -C "$repo" rm -q memory/baseline.md
    # First sweep: must commit the staged deletion
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    if git -C "$repo" ls-files memory/baseline.md | grep -q .; then
        echo "  baseline.md still tracked after sweep"; return 1
    fi
    # Second sweep must be a clean no-op
    local before_count after_count
    before_count=$(git -C "$repo" rev-list --count HEAD)
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    after_count=$(git -C "$repo" rev-list --count HEAD)
    [ "$before_count" -eq "$after_count" ] || { echo "  second sweep created extra commit"; return 1; }
    # Bonus: staged deletion + new file committed together in one sweep
    echo "ephemeral2" >"$repo/memory/old.md"
    git -C "$repo" add .
    ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "add old"
    echo "new" >"$repo/memory/new.md"
    git -C "$repo" rm -q memory/old.md
    before_count=$(git -C "$repo" rev-list --count HEAD)
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    after_count=$(git -C "$repo" rev-list --count HEAD)
    [ "$after_count" -eq $(( before_count + 1 )) ] || { echo "  expected exactly one new commit"; return 1; }
    git -C "$repo" show HEAD -- memory/new.md | grep -q "new" || { echo "  new.md not in HEAD"; return 1; }
    if git -C "$repo" ls-files memory/old.md | grep -q .; then
        echo "  old.md still tracked after sweep"; return 1
    fi
    rm -rf "$repo"
}

# Test 6: custom MEMORY_DIR with space — rename source path must not collide with
# an unrelated file whose path suffix matches after naive character-3 stripping.
# Before the fix: "R  ab memory/renamed.md" source "ab memory/baseline.md" was
# parsed as "memory/baseline.md" (stripped "ab "), silently committing an unrelated edit.
test_custom_dir_space_collision() {
    local repo
    repo="$(mktemp -d)"
    git init -q -b work "$repo"
    git -C "$repo" config user.email "agent@example.com"
    git -C "$repo" config user.name "Agent"
    mkdir -p "$repo/ab memory" "$repo/memory" "$repo/scripts"
    echo "inside" >"$repo/ab memory/baseline.md"
    echo "unrelated" >"$repo/memory/baseline.md"
    cp "$COMMIT_MEMORY" "$repo/scripts/commit-memory.sh"
    mkdir -p "$repo/scripts/lib"
    cp "$SCRIPT_DIR/lib/portable.sh" "$repo/scripts/lib/portable.sh"
    chmod +x "$repo/scripts/commit-memory.sh"
    git -C "$repo" add .
    ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "init"
    # Stage a rename inside 'ab memory/'
    git -C "$repo" mv "ab memory/baseline.md" "ab memory/renamed.md"
    # Make an unstaged edit to unrelated memory/baseline.md — must NOT be swept
    echo "unrelated-edit" >>"$repo/memory/baseline.md"
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR='ab memory' bash scripts/commit-memory.sh) || return 1
    git -C "$repo" log --oneline --grep="periodic sweep" | grep -q . || { echo "  no sweep commit found"; return 1; }
    # unrelated memory/baseline.md must remain dirty (not committed)
    if ! git -C "$repo" diff --name-only | grep -q "memory/baseline.md"; then
        echo "  unrelated memory/baseline.md was committed (collision regression)"; return 1
    fi
    # 'ab memory/renamed.md' must be in HEAD
    git -C "$repo" show HEAD -- "ab memory/renamed.md" | grep -q "inside" || { echo "  renamed.md not in HEAD"; return 1; }
    rm -rf "$repo"
}

# Test 7: AD (added to the index, then deleted from disk) plus a real new file.
# Before the fix: the sweep git-adds the missing path, the commit pathspec fails,
# and a git-safe-commit that restores the index repeats the failure forever.
# The stub restores the index on failure so a passing test cannot be the
# fallback's "fail once, then recover" path. The sweep must commit real.md,
# leave a.md as AD, and make the next sweep a no-op.
test_added_then_deleted_does_not_block() {
    local repo before_count after_count
    repo="$(mktemp -d)"
    setup_repo "$repo"
    cat >"$repo/scripts/git-safe-commit" <<'STUB'
#!/usr/bin/env bash
set -euo pipefail
files=(); msg=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -m) msg="$2"; shift 2 ;;
        --) shift; files+=("$@"); break ;;
        *) files+=("$1"); shift ;;
    esac
done
index_backup="$(mktemp)"
cp "$(git rev-parse --git-path index)" "$index_backup"
set +e
git add -- "${files[@]}"
add_rc=$?
commit_rc=$add_rc
if [[ $add_rc -eq 0 ]]; then
    ALLOW_GIT_IDENTITY=1 git commit -m "$msg" -- "${files[@]}"
    commit_rc=$?
fi
set -e
if [[ $commit_rc -ne 0 ]]; then
    cp "$index_backup" "$(git rev-parse --git-path index)"
    rm -f "$index_backup"
    exit "$commit_rc"
fi
rm -f "$index_backup"
touch "$(git rev-parse --git-dir)/helper-ran"
STUB
    chmod +x "$repo/scripts/git-safe-commit"
    echo "x" >"$repo/memory/a.md"
    git -C "$repo" add memory/a.md
    rm "$repo/memory/a.md"
    echo "keep" >"$repo/memory/real.md"
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    [ -e "$repo/.git/helper-ran" ] || { echo "  git-safe-commit did not run"; return 1; }
    git -C "$repo" show HEAD -- memory/real.md | grep -q "keep" || { echo "  real.md not in HEAD"; return 1; }
    status=$(git -C "$repo" status --porcelain -- memory/a.md)
    [[ "$status" == "AD memory/a.md" ]] || { echo "  memory/a.md is '$status', want AD"; return 1; }
    before_count=$(git -C "$repo" rev-list --count HEAD)
    (cd "$repo" && ALLOW_GIT_IDENTITY=1 MEMORY_DIR=memory bash scripts/commit-memory.sh) || return 1
    after_count=$(git -C "$repo" rev-list --count HEAD)
    [ "$before_count" -eq "$after_count" ] || { echo "  second sweep created an extra commit"; return 1; }
    rm -rf "$repo"
}

# Tests 8-10: a session commits (or removes) a memory file right after the sweep has
# listed it. $2 is what the "session" runs, once, after the first `git status`.
race_after_first_status() {
    local shim="$1" action="$2"
    mkdir -p "$shim"
    cat >"$shim/git" <<SHIM
#!/usr/bin/env bash
export PATH="\${PATH#"$shim":}"
if [ "\$1" = status ] && mkdir "$shim/raced" 2>/dev/null; then
    git "\$@"; rc=\$?
    { $action; } >/dev/null 2>&1
    exit "\$rc"
fi
exec git "\$@"
SHIM
    chmod +x "$shim/git"
}

add_plain_safe_commit_stub() {
    cat >"$1/scripts/git-safe-commit" <<'STUB'
#!/usr/bin/env bash
files=(); msg=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        -m) msg="$2"; shift 2 ;;
        *) files+=("$1"); shift ;;
    esac
done
git add -- "${files[@]}" && git commit -q -m "$msg" -- "${files[@]}"
STUB
    chmod +x "$1/scripts/git-safe-commit"
}

sweep_with_race() {
    (cd "$1" && PATH="$1/shim:$PATH" ALLOW_GIT_IDENTITY=1 bash scripts/commit-memory.sh)
}

# Test 8: the session committed the only dirty file. Nothing is left: exit 0.
test_race_everything_committed() {
    local repo helper
    for helper in no yes; do
        repo="$(mktemp -d)"
        setup_repo "$repo"
        [ "$helper" = no ] || add_plain_safe_commit_stub "$repo"
        echo "b" >"$repo/memory/b.md"
        race_after_first_status "$repo/shim" \
            "git add memory/b.md; ALLOW_GIT_IDENTITY=1 git commit -q -m session"
        sweep_with_race "$repo" || { echo "  sweep failed (helper: $helper)"; return 1; }
        [ -d "$repo/shim/raced" ] || { echo "  the race did not happen"; return 1; }
        [ "$(git -C "$repo" log -1 --format=%s)" = session ] || { echo "  extra commit"; return 1; }
        rm -rf "$repo"
    done
}

# Test 9: one listed file is gone, another is still dirty. The rest is committed.
test_race_one_file_gone() {
    local repo helper
    for helper in no yes; do
        repo="$(mktemp -d)"
        setup_repo "$repo"
        [ "$helper" = no ] || add_plain_safe_commit_stub "$repo"
        echo "a" >"$repo/memory/a.md"
        echo "b" >"$repo/memory/b.md"
        race_after_first_status "$repo/shim" "rm memory/b.md"
        sweep_with_race "$repo" || { echo "  sweep failed (helper: $helper)"; return 1; }
        [ -d "$repo/shim/raced" ] || { echo "  the race did not happen"; return 1; }
        git -C "$repo" cat-file -e HEAD:memory/a.md || { echo "  a.md not committed"; return 1; }
        [ -z "$(git -C "$repo" status --porcelain -- memory)" ] || { echo "  memory/ still dirty"; return 1; }
        rm -rf "$repo"
    done
}

# Test 10: a listed file was edited, then a session staged its deletion or rename.
test_race_deletion_or_rename_staged() {
    local repo helper action
    for helper in no yes; do
        for action in "git rm -q -f memory/b.md" "git mv memory/b.md memory/c.md"; do
            repo="$(mktemp -d)"
            setup_repo "$repo"
            [ "$helper" = no ] || add_plain_safe_commit_stub "$repo"
            seq 20 >"$repo/memory/b.md"
            git -C "$repo" add memory/b.md
            ALLOW_GIT_IDENTITY=1 git -C "$repo" commit -q -m "add b"
            echo "edit" >>"$repo/memory/b.md"
            race_after_first_status "$repo/shim" "$action"
            sweep_with_race "$repo" || { echo "  sweep failed (helper: $helper, $action)"; return 1; }
            [ -d "$repo/shim/raced" ] || { echo "  the race did not happen"; return 1; }
            [ -z "$(git -C "$repo" status --porcelain -- memory)" ] || { echo "  memory/ still dirty"; return 1; }
            rm -rf "$repo"
        done
    done
}

# Test 11: a commit that fails for a real reason must still fail the sweep.
test_real_failure_is_reported() {
    local repo helper
    for helper in no yes; do
        repo="$(mktemp -d)"
        setup_repo "$repo"
        [ "$helper" = no ] || add_plain_safe_commit_stub "$repo"
        printf '#!/bin/sh\nexit 1\n' >"$repo/.git/hooks/pre-commit"
        chmod +x "$repo/.git/hooks/pre-commit"
        git -C "$repo" config core.hooksPath "$repo/.git/hooks"
        echo "b" >"$repo/memory/b.md"
        if (cd "$repo" && ALLOW_GIT_IDENTITY=1 bash scripts/commit-memory.sh); then
            echo "  a failing hook was reported as success (helper: $helper)"; return 1
        fi
        rm -rf "$repo"
    done
}

# Test 12: git-safe-commit refuses while a session writes another memory file. The
# changed list must not lead to a commit without git-safe-commit.
test_refusal_is_not_bypassed() {
    local repo
    repo="$(mktemp -d)"
    setup_repo "$repo"
    printf '#!/bin/sh\necho refused\nexit 3\n' >"$repo/scripts/git-safe-commit"
    chmod +x "$repo/scripts/git-safe-commit"
    echo "a" >"$repo/memory/a.md"
    race_after_first_status "$repo/shim" "echo b >memory/b.md"
    if sweep_with_race "$repo"; then
        echo "  a refusal was reported as success"; return 1
    fi
    [ -d "$repo/shim/raced" ] || { echo "  the race did not happen"; return 1; }
    [ "$(git -C "$repo" rev-list --count HEAD)" -eq 1 ] || { echo "  committed despite the refusal"; return 1; }
    rm -rf "$repo"
}

run_test "helper-unavailable fallback" test_no_helper
run_test "helper-present route" test_with_helper
run_test "staged rename with outside-memory source-tail collision" test_staged_rename_outside_source
run_test "in-memory rename: both sides committed, second sweep is no-op" test_in_memory_rename
run_test "standalone staged deletion: committed by sweep, second sweep is no-op" test_staged_deletion
run_test "custom MEMORY_DIR with space: rename source must not collide with unrelated file" test_custom_dir_space_collision
run_test "added-then-deleted (AD) does not block later memory commits" test_added_then_deleted_does_not_block
run_test "race: a session committed everything first" test_race_everything_committed
run_test "race: a listed file is gone, the rest is committed" test_race_one_file_gone
run_test "race: a listed file is staged as deleted or renamed" test_race_deletion_or_rename_staged
run_test "race: a git-safe-commit refusal is not bypassed" test_refusal_is_not_bypassed
run_test "a real commit failure still fails the sweep" test_real_failure_is_reported

echo ""
echo "Results: $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
