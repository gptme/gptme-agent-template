"""Hermetic tests for gate control flow in autonomous-run-cc.sh.

Each test stubs out quota-gate.sh and/or session-gate.py to exercise one
outcome branch — skip/run/error — without spawning a real Claude session or
git fetch. git and claude are also stubbed so the script can run to completion
in a temporary workspace.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

RUNNER = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "runs"
    / "autonomous"
    / "autonomous-run-cc.sh"
)

LIB = Path(__file__).resolve().parents[1] / "scripts" / "lib"


def _setup_workspace(tmp_path: Path) -> None:
    """Scaffold a minimal workspace so the runner resolves correctly.

    The runner computes WORKSPACE as three directories above its own location
    ($0 → dirname → ../../..). Copy the runner into the expected place inside
    tmp_path, customizing its agent name so each test has a private lock.
    """
    # Place runner at the depth the script expects
    scripts_dir = tmp_path / "scripts" / "runs" / "autonomous"
    scripts_dir.mkdir(parents=True)
    agent_name = "TestAgent" + hashlib.sha256(str(tmp_path).encode()).hexdigest()[:16]
    source = RUNNER.read_text()
    rewritten = source.replace(
        'AGENT_NAME="YourAgent"', f'AGENT_NAME="{agent_name}"'
    ).replace(
        'LOCKFILE="/tmp/${NAME_LC}-autonomous.lock"',
        f'LOCKFILE="{_lockfile(tmp_path)}"',
    )
    if _lockfile(tmp_path).name not in rewritten:
        raise AssertionError("failed to rewrite LOCKFILE in runner")
    (scripts_dir / "autonomous-run-cc.sh").write_text(rewritten)
    shutil.copytree(LIB, tmp_path / "scripts" / "lib")

    # Stub executables: git and claude must exit 0 for non-gate tests
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("git", "claude"):
        p = bin_dir / name
        p.write_text("#!/bin/bash\nexit 0\n")
        p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    # Stub build-system-prompt.sh (called after gates when session runs)
    bsp = tmp_path / "scripts" / "build-system-prompt.sh"
    bsp.write_text("#!/bin/bash\necho 'stub system prompt'\n")
    bsp.chmod(bsp.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    # Contrib gate-scripts directory (empty by default → degrade-gracefully path)
    (tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous").mkdir(parents=True)


def _lockfile(tmp_path: Path) -> Path:
    """Each test's private lock, inside tmp_path rather than shared /tmp."""
    return tmp_path / "autonomous.lock"


def _run(tmp_path: Path, env_extra: dict[str, str] | None = None) -> int:
    return _run_result(tmp_path, env_extra).returncode


def _run_result(
    tmp_path: Path, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run-cc.sh"
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        # Stop the script from sourcing the real ~/.profile
        "BASH_ENV": "",
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", str(script)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


def _capture_session(tmp_path: Path, env_extra: dict[str, str]) -> dict:
    """Capture only the runner's identity contract at the Claude boundary."""
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        "#!/usr/bin/python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "keys = ('AGENT_SESSION_ID', 'GIT_COMMITTER_SESSION_ID', "
        "'AGENT_JOURNAL_PATH', 'AGENT_SESSION_LABEL', 'AGENT_DISPATCH_KIND', "
        "'AGENT_DISPATCH_CAUSE', 'AGENT_SESSION_TRAILER')\n"
        "capture = {key: os.environ.get(key) for key in keys}\n"
        "capture['args'] = sys.argv[1:]\n"
        "Path(os.environ['HOME'], 'session.json').write_text(json.dumps(capture))\n"
    )
    assert _run(tmp_path, env_extra) == 0
    return json.loads((tmp_path / "session.json").read_text())


@pytest.mark.parametrize("dispatch_kind", [None, "worker"])
@pytest.mark.parametrize("invocation_id", [None, "scheduled-invocation"])
def test_dispatch_kind_is_separate_from_trigger(
    tmp_path: Path, dispatch_kind: str | None, invocation_id: str | None
) -> None:
    env = {}
    if dispatch_kind is not None:
        env["AGENT_DISPATCH_KIND"] = dispatch_kind
    if invocation_id is not None:
        env["INVOCATION_ID"] = invocation_id
    captured = _capture_session(tmp_path, env)
    assert captured["AGENT_DISPATCH_KIND"] == dispatch_kind
    cause = json.loads(captured["AGENT_DISPATCH_CAUSE"])
    assert cause["kind"] == ("systemd" if invocation_id else "manual")
    if invocation_id is not None:
        assert cause["id"] == invocation_id


def test_identity_opt_out_clears_inherited_commit_trailer(tmp_path: Path) -> None:
    captured = _capture_session(
        tmp_path,
        {
            "AGENT_SESSION_IDENTITY": "0",
            "GIT_COMMITTER_SESSION_ID": "11111111-1111-4111-8111-111111111111",
            "AGENT_SESSION_ID": "11111111-1111-4111-8111-111111111111",
            "AGENT_SESSION_LABEL": "1111",
        },
    )
    assert "--session-id" not in captured["args"]
    assert captured["GIT_COMMITTER_SESSION_ID"] is None
    assert captured["AGENT_SESSION_ID"] is None
    assert captured["AGENT_SESSION_LABEL"] is None
    assert captured["AGENT_SESSION_TRAILER"] == "0"


def test_journal_path_is_reserved_and_in_prompt(tmp_path: Path) -> None:
    captured = _capture_session(tmp_path, {})
    journal = Path(captured["AGENT_JOURNAL_PATH"] or "")
    assert journal.is_absolute()
    assert journal.is_file()
    assert journal.parent.parent == tmp_path / "journal"
    assert str(journal) in captured["args"][-1]
    session_id = captured["AGENT_SESSION_ID"]
    args = captured["args"]
    assert args[args.index("--session-id") + 1] == session_id
    assert captured["GIT_COMMITTER_SESSION_ID"] == session_id
    assert json.loads(captured["AGENT_DISPATCH_CAUSE"])["kind"] == "manual"


def test_journal_reservation_is_unique_per_run(tmp_path: Path) -> None:
    first = _capture_session(tmp_path, {})
    journal = Path(first["AGENT_JOURNAL_PATH"] or "")
    assert journal.is_file()
    journal.write_text("previous session\n")
    assert _run(tmp_path) == 0
    second = json.loads((tmp_path / "session.json").read_text())
    assert second["AGENT_JOURNAL_PATH"] != str(journal)
    assert journal.read_text() == "previous session\n"


def test_explicit_journal_path_is_preserved_without_truncation(tmp_path: Path) -> None:
    journal = tmp_path / "journal" / "reserved entry.md"
    journal.parent.mkdir()
    journal.write_text("existing entry\n")
    captured = _capture_session(tmp_path, {"AGENT_JOURNAL_PATH": str(journal)})
    assert captured["AGENT_JOURNAL_PATH"] == str(journal)
    assert str(journal) in captured["args"][-1]
    assert journal.read_text() == "existing entry\n"


def test_journal_is_available_with_identity_opt_out(tmp_path: Path) -> None:
    captured = _capture_session(tmp_path, {"AGENT_SESSION_IDENTITY": "0"})
    journal = Path(captured["AGENT_JOURNAL_PATH"] or "")
    assert journal.is_file()
    assert str(journal) in captured["args"][-1]
    assert "--session-id" not in captured["args"]


@pytest.mark.parametrize("force_session", ["0", "1"])
def test_unavailable_lock_refuses_run_even_when_budget_gates_are_bypassed(
    tmp_path: Path, force_session: str
) -> None:
    _setup_workspace(tmp_path)
    # A service PATH without python3, which takes the lock.
    # These are all the external commands used before lock acquisition.
    bindir = tmp_path / "bin"
    for name in ("bash", "dirname", "date", "cat", "tr"):
        executable = shutil.which(name)
        assert executable
        (bindir / name).symlink_to(executable)
    result = _run_result(
        tmp_path, {"PATH": str(bindir), "FORCE_SESSION": force_session}
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "failed (exit 127), not a held lock" in result.stdout
    assert "autonomous run starting" not in result.stdout
    assert "Another autonomous run is active" not in result.stdout


def test_finds_programs_in_local_bin(tmp_path: Path) -> None:
    """systemd services start without ~/.local/bin, where pipx installs gptme."""
    _setup_workspace(tmp_path)
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    tool = local_bin / "gptme-util"
    tool.write_text("#!/bin/bash\nexit 0\n")
    tool.chmod(0o755)
    (tmp_path / "scripts" / "build-system-prompt.sh").write_text(
        "#!/bin/bash\ngptme-util\n"
    )
    result = _run_result(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


def test_force_session_bypasses_gates(tmp_path: Path) -> None:
    """FORCE_SESSION=1 skips both gate scripts entirely."""
    _setup_workspace(tmp_path)
    rc = _run(tmp_path, {"FORCE_SESSION": "1"})
    assert rc == 0


def test_gate_scripts_absent_degrades_gracefully(tmp_path: Path) -> None:
    """No contrib gate scripts → runner logs 'not found' and runs anyway."""
    _setup_workspace(tmp_path)
    rc = _run(tmp_path)
    assert rc == 0


def test_quota_gate_blocks_run(tmp_path: Path) -> None:
    """quota_gate_check returning non-zero → runner exits 0 (skip, don't run)."""
    _setup_workspace(tmp_path)
    quota_stub = tmp_path / "gptme-contrib" / "scripts" / "quota-gate.sh"
    quota_stub.write_text("quota_gate_check() { return 1; }\n")
    rc = _run(tmp_path)
    assert rc == 0


def test_quota_gate_sees_the_runner_log_prefix(tmp_path: Path) -> None:
    """The prefix set before `source` must still be set when the gate runs."""
    _setup_workspace(tmp_path)
    quota_stub = tmp_path / "gptme-contrib" / "scripts" / "quota-gate.sh"
    seen = tmp_path / "gate.prefix"
    quota_stub.write_text(
        f'quota_gate_check() {{ echo "$QUOTA_GATE_LOG_PREFIX" > "{seen}"; return 1; }}\n'
    )
    assert _run(tmp_path) == 0
    assert seen.read_text().strip().endswith("-autonomous]")
    assert seen.read_text().strip().startswith("[testagent")


def test_session_gate_skip_exits_zero(tmp_path: Path) -> None:
    """session-gate.py exits 0 (no trigger) → runner exits 0 (skip)."""
    _setup_workspace(tmp_path)
    gate = (
        tmp_path
        / "gptme-contrib"
        / "scripts"
        / "runs"
        / "autonomous"
        / "session-gate.py"
    )
    gate.write_text("import sys; sys.exit(0)\n")
    rc = _run(tmp_path)
    assert rc == 0


def test_session_gate_error_fails_open(tmp_path: Path) -> None:
    """session-gate.py exits 2 (error) → runner logs and runs anyway (fail open)."""
    _setup_workspace(tmp_path)
    gate = (
        tmp_path
        / "gptme-contrib"
        / "scripts"
        / "runs"
        / "autonomous"
        / "session-gate.py"
    )
    gate.write_text("import sys; sys.exit(2)\n")
    rc = _run(tmp_path)
    assert rc == 0


def test_refused_run_keeps_live_runs_lock(tmp_path: Path) -> None:
    """A run refused by a live lock must not delete that lock on its way out,
    or the next run starts alongside the live one."""
    _setup_workspace(tmp_path)
    lock = _lockfile(tmp_path)
    holder = subprocess.Popen(["sleep", "30"])
    try:
        lock.write_text(f"{holder.pid}\n")
        rc = _run(tmp_path, {"FORCE_SESSION": "1"})
        assert rc == 1
        assert lock.exists(), "refused run removed the live run's lock"
        assert lock.read_text().strip() == str(holder.pid)
    finally:
        holder.kill()
        holder.wait()
        lock.unlink(missing_ok=True)


def test_run_refused_while_another_process_holds_the_flock(tmp_path: Path) -> None:
    """Simultaneous start: a holder that has the flock but no PID in the file
    yet (another runner, or the agent-msg single-lane pickup) still wins."""
    _setup_workspace(tmp_path)
    lock = _lockfile(tmp_path)
    ready = tmp_path / "flock.ready"
    holder = subprocess.Popen(
        ["bash", "-c", f'exec 8>>"{lock}"; flock -n 8 && touch "{ready}"; sleep 30']
    )
    try:
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        assert ready.exists(), "holder never acquired the flock"
        rc = _run(tmp_path, {"FORCE_SESSION": "1"})
        assert rc == 1
    finally:
        holder.kill()
        holder.wait()


_GIT_ENV = {
    "PATH": "/usr/bin:/bin",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "T",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "T",
    "GIT_COMMITTER_EMAIL": "t@example.com",
}


def _git(tmp_path: Path, *args: str, cwd: Path | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=cwd or tmp_path,
        env={**_GIT_ENV, "HOME": str(tmp_path)},
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _diverged_repo(tmp_path: Path, *, local_commit: bool) -> str:
    """Make tmp_path a clone whose origin changed state.md upstream.

    With local_commit, a conflicting local commit exists; otherwise the local
    edit is left uncommitted. Returns the upstream commit sha.
    """
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()  # these tests need real git
    _git(tmp_path, "init", "-q", "-b", "master")
    (tmp_path / "state.md").write_text("base\n")
    _git(tmp_path, "add", "state.md")
    _git(tmp_path, "commit", "-qm", "init")
    origin = tmp_path.parent / f"{tmp_path.name}-origin.git"
    _git(tmp_path, "clone", "-q", "--bare", str(tmp_path), str(origin))
    _git(tmp_path, "remote", "add", "origin", str(origin))
    _git(tmp_path, "fetch", "-q", "origin")
    _git(tmp_path, "branch", "-q", "--set-upstream-to=origin/master")
    other = tmp_path.parent / f"{tmp_path.name}-other"
    _git(tmp_path, "clone", "-q", str(origin), str(other), cwd=tmp_path.parent)
    (other / "state.md").write_text("upstream edit\n")
    _git(tmp_path, "commit", "-qam", "upstream", cwd=other)
    _git(tmp_path, "push", "-q", "origin", "master", cwd=other)
    (tmp_path / "state.md").write_text("local edit\n")
    if local_commit:
        _git(tmp_path, "commit", "-qam", "local")
    return _git(tmp_path, "rev-parse", "HEAD", cwd=other).strip()


def test_no_pull_without_an_upstream(tmp_path: Path) -> None:
    """A workspace fresh from `gptme-agent create` has no remote."""
    _diverged_repo(tmp_path, local_commit=True)
    _git(tmp_path, "remote", "remove", "origin")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "no upstream, nothing to pull" in result.stdout
    assert "tracking information" not in result.stdout + result.stderr
    assert "WARN: git pull failed" not in result.stdout


def test_remote_without_an_upstream_warns(tmp_path: Path) -> None:
    """`git push origin master` without -u leaves a remote but no upstream."""
    _diverged_repo(tmp_path, local_commit=True)
    _git(tmp_path, "branch", "--unset-upstream")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARN: this branch has no upstream" in result.stdout
    assert "git branch -u origin/master" in result.stdout


def test_detached_head_is_named_and_not_pulled(tmp_path: Path) -> None:
    _diverged_repo(tmp_path, local_commit=True)
    _git(tmp_path, "checkout", "-q", "--detach")
    head = _git(tmp_path, "rev-parse", "HEAD")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARN: the workspace is not on a branch" in result.stdout
    assert "git branch NAME" in result.stdout
    assert "git branch -u" not in result.stdout
    assert "invalid key" not in result.stdout + result.stderr
    assert _git(tmp_path, "rev-parse", "HEAD") == head


def test_upstream_that_was_never_fetched_is_pulled(tmp_path: Path) -> None:
    upstream = _diverged_repo(tmp_path, local_commit=True)
    _git(tmp_path, "reset", "-q", "--hard", "HEAD~1")
    _git(tmp_path, "update-ref", "-d", "refs/remotes/origin/master")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert _git(tmp_path, "rev-parse", "HEAD").strip() == upstream


def test_pull_conflict_does_not_leave_repo_mid_rebase(tmp_path: Path) -> None:
    """A conflicting `git pull --rebase` must not wedge the workspace: every
    later run's pull and the session's commits would fail on unmerged files."""
    upstream = _diverged_repo(tmp_path, local_commit=True)

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "CONFLICT" in result.stdout, "the pull never hit the conflict"
    assert "git pull failed" in result.stdout
    assert _git(tmp_path, "rev-parse", "origin/master").strip() == upstream
    gitdir = tmp_path / ".git"
    assert not (gitdir / "rebase-merge").exists(), "left mid-rebase"
    assert not (gitdir / "rebase-apply").exists(), "left mid-rebase"
    assert (tmp_path / "state.md").read_text() == "local edit\n"


@pytest.mark.parametrize("operation", ["rebase", "merge"])
def test_pull_leaves_existing_rebase_untouched(tmp_path: Path, operation: str) -> None:
    """A staged resolution survives, and no agent starts during the operation."""
    _diverged_repo(tmp_path, local_commit=True)
    marker = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{marker}'\n")
    _git(tmp_path, "fetch", "-q", "origin")
    rebase = subprocess.run(
        ["git", operation, "origin/master"],
        cwd=tmp_path,
        env={**_GIT_ENV, "HOME": str(tmp_path)},
        capture_output=True,
    )
    assert rebase.returncode != 0, "setup: rebase should conflict"
    (tmp_path / "state.md").write_text("resolved\n")
    _git(tmp_path, "add", "state.md")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 1, result.stdout + result.stderr
    assert "already in progress" in result.stdout, result.stdout
    op_path = "rebase-merge" if operation == "rebase" else "MERGE_HEAD"
    assert (tmp_path / ".git" / op_path).exists(), "operation was aborted"
    assert _git(tmp_path, "show", ":state.md") == "resolved\n"
    assert not marker.exists(), "agent started during an unfinished git operation"


def test_pull_with_autostash_conflict_stops_run(tmp_path: Path) -> None:
    """`git pull --autostash` exits 0 when re-applying the stash conflicts; the
    run must stop rather than start a session that cannot commit."""
    _diverged_repo(tmp_path, local_commit=False)

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert _git(
        tmp_path, "diff", "--name-only", "--diff-filter=U"
    ).strip(), "setup: the autostash should conflict"
    assert result.returncode == 1, result.stdout + result.stderr
    assert "unmerged files" in result.stdout


FAKE_GATE = """
import json, os, sys
from pathlib import Path
state = Path(os.environ["HOME"], "state", "session-gate.json")
if state.exists() and "today" in state.read_text():
    sys.exit(0)
state.parent.mkdir(exist_ok=True)
state.write_text(json.dumps({"last_allowed_at": "today"}))
sys.exit(1)
"""


@pytest.mark.parametrize("before", [None, '{"last_allowed_at": "yesterday"}'])
def test_failed_run_is_tried_again(tmp_path: Path, before: str | None) -> None:
    """A failed session must not count as the gate's run: the next scheduled
    run would skip with exit 0, and the owner would see a healthy service."""
    _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    state = tmp_path / "state" / "session-gate.json"
    if before:
        state.parent.mkdir()
        state.write_text(before)
    agent = tmp_path / "bin" / "claude"
    works = agent.read_text()
    agent.write_text("#!/bin/bash\nexit 1\n")
    assert _run(tmp_path) == 1
    assert _run(tmp_path) == 1, "the run after a failure was skipped"
    assert not list((tmp_path / "journal").rglob("*.md")), "empty journal left"
    agent.write_text(works)
    assert _run(tmp_path) == 0
    assert "today" in state.read_text()


@pytest.mark.parametrize("failure", ["unfinished merge", "system prompt"])
def test_failure_before_the_session_is_tried_again(
    tmp_path: Path, failure: str
) -> None:
    """The gate has already noted the run when these stop the launcher."""
    _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    if failure == "unfinished merge":
        broken = tmp_path / "bin" / "git"
        broken.write_text('#!/bin/bash\n[[ "$*" != *MERGE_HEAD ]] || echo "$0"\n')
    else:
        broken = tmp_path / "scripts" / "build-system-prompt.sh"
        broken.write_text("#!/bin/bash\nexit 1\n")
    assert _run(tmp_path) == 1
    assert _run(tmp_path) == 1, "the run after a failure was skipped"


def test_timed_out_run_counts(tmp_path: Path) -> None:
    _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    (tmp_path / "bin" / "claude").write_text("#!/bin/bash\nexit 124\n")
    assert _run(tmp_path) == 124
    assert _run(tmp_path) == 0, "a run that used up its time was repeated"


def test_failed_run_keeps_a_journal_the_caller_reserved(tmp_path: Path) -> None:
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "claude").write_text("#!/bin/bash\nexit 1\n")
    journal = tmp_path / "reserved.md"
    journal.touch()
    assert _run(tmp_path, {"AGENT_JOURNAL_PATH": str(journal)}) == 1
    assert journal.exists()


@pytest.mark.parametrize("operation", ["cherry-pick", "revert"])
def test_no_session_during_unfinished_pick_or_revert(
    tmp_path: Path, operation: str
) -> None:
    """Git refuses path-scoped commits until the operation is finished, so a
    session started now could not commit anything."""
    _diverged_repo(tmp_path, local_commit=True)
    marker = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{marker}'\n")
    _git(tmp_path, "fetch", "-q", "origin")
    if operation == "cherry-pick":
        args = ["cherry-pick", "origin/master"]
    else:
        (tmp_path / "state.md").write_text("later edit\n")
        _git(tmp_path, "commit", "-qam", "later")
        args = ["revert", "--no-edit", "HEAD~1"]
    conflict = subprocess.run(
        ["git", *args],
        cwd=tmp_path,
        env={**_GIT_ENV, "HOME": str(tmp_path)},
        capture_output=True,
    )
    assert conflict.returncode != 0, "setup: the operation should conflict"
    (tmp_path / "state.md").write_text("resolved\n")
    _git(tmp_path, "add", "state.md")

    result = _run_result(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 1, result.stdout + result.stderr
    assert "already in progress" in result.stdout
    assert _git(tmp_path, "show", ":state.md") == "resolved\n"
    assert not marker.exists()


@pytest.mark.parametrize(
    "profile",
    [
        'export LD_LIBRARY_PATH="/opt/foo/lib:$LD_LIBRARY_PATH"\n',
        "set +e +u\nfalse\n",
    ],
)
def test_profile_that_works_in_a_login_shell_does_not_end_the_run(
    tmp_path: Path, profile: str
) -> None:
    _setup_workspace(tmp_path)
    marker = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{marker}'\n")
    (tmp_path / ".profile").write_text(profile)
    result = _run_result(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.exists()


def test_profile_errors_are_shown_and_strict_mode_is_restored(tmp_path: Path) -> None:
    _setup_workspace(tmp_path)
    (tmp_path / ".profile").write_text("set +e +u\necho broken-tool >&2\n")
    (tmp_path / "scripts" / "build-system-prompt.sh").write_text(
        "#!/bin/bash\nexit 1\n"
    )
    result = _run_result(tmp_path)
    assert "broken-tool" in result.stderr
    assert result.returncode == 1, "the run went on after a failed step"


def _stop_run_when(
    tmp_path: Path, ready: Path, sig: signal.Signals, close_output: bool = False
) -> tuple[int, str]:
    """Start the runner, signal its process group once `ready` exists (what
    systemctl stop and Ctrl-C do), and return its exit status and output.
    `close_output` closes the reader of its output just before the signal."""
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run-cc.sh"
    run = subprocess.Popen(
        ["bash", str(script)],
        env={"PATH": f"{tmp_path}/bin:/usr/bin:/bin", "HOME": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        assert ready.exists(), "the runner never got to the step under test"
        if close_output:
            assert run.stdout is not None
            run.stdout.close()
            run.stdout = None
        os.killpg(run.pid, sig)
        output, _ = run.communicate(timeout=15)
    finally:
        if run.poll() is None:
            os.killpg(run.pid, signal.SIGKILL)
            run.wait()
    return run.returncode, output


@pytest.mark.parametrize(
    "sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=lambda s: s.name
)
@pytest.mark.parametrize("step", ["quota gate", "session gate", "pull", "prompt"])
def test_stop_before_the_session_ends_the_run(
    tmp_path: Path, step: str, sig: signal.Signals
) -> None:
    """The steps before the session tolerate failures, so an interrupted one
    must not be mistaken for a failed one and go on to start the agent."""
    _setup_workspace(tmp_path)
    marker = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{marker}'\n")
    contrib = tmp_path / "gptme-contrib" / "scripts"
    state = tmp_path / "state" / "session-gate.json"
    ready = tmp_path / "ready"
    wait = f"touch '{ready}'; sleep 5"
    (contrib / "runs" / "autonomous" / "session-gate.py").write_text(FAKE_GATE)
    if step == "quota gate":
        (contrib / "quota-gate.sh").write_text(f"quota_gate_check() {{ {wait}; }}\n")
    elif step == "session gate":
        (contrib / "runs" / "autonomous" / "session-gate.py").write_text(
            f"import time\nopen({str(ready)!r}, 'w').close()\ntime.sleep(5)\n"
        )
    elif step == "pull":
        (tmp_path / "bin" / "git").write_text(
            f'#!/bin/bash\n[ "$1" != pull ] || {{ {wait}; }}\n'
        )
    else:
        (tmp_path / "scripts" / "build-system-prompt.sh").write_text(
            f"#!/bin/bash\n{wait}\n"
        )

    code, output = _stop_run_when(tmp_path, ready, sig)

    assert not marker.exists(), output
    # Killed by the signal, not an exit with 143, which systemd reports as a failure.
    assert code == -sig, output
    assert not state.exists(), "a stopped run was counted as the day's run"
    assert _lockfile(tmp_path).read_text() == "", "lock still names the stopped run"


@pytest.mark.parametrize(
    "sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=lambda s: s.name
)
def test_stop_before_the_session_keeps_its_signal_when_nothing_reads(
    tmp_path: Path, sig: signal.Signals
) -> None:
    """With `tee` gone, the stop message must not turn the exit into SIGPIPE."""
    _setup_workspace(tmp_path)
    ready = tmp_path / "ready"
    (tmp_path / "scripts" / "build-system-prompt.sh").write_text(
        f"#!/bin/bash\ntouch '{ready}'; sleep 5\n"
    )

    code, _ = _stop_run_when(tmp_path, ready, sig, close_output=True)

    assert code == -sig


def test_stop_as_the_gate_finishes_is_not_counted(tmp_path: Path) -> None:
    """`kill <runner>` reaches only the runner: the gate completes and notes the
    run before the runner acts on the signal."""
    _setup_workspace(tmp_path)
    ready = tmp_path / "ready"
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(
        "import signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        f"open({str(ready)!r}, 'w').close()\ntime.sleep(1)\n" + FAKE_GATE
    )
    code, output = _stop_run_when(tmp_path, ready, signal.SIGTERM)
    assert code == -signal.SIGTERM, output
    assert not (tmp_path / "state" / "session-gate.json").exists(), output


def test_stop_during_the_pull_leaves_no_unfinished_rebase(tmp_path: Path) -> None:
    """Every later run refuses to start while a rebase is in progress."""
    _diverged_repo(tmp_path, local_commit=True)
    ready = tmp_path / "ready"
    # Real git, except that the pull is still running after its rebase stopped
    # at the conflict: the moment at which a stop would strand the rebase.
    git = tmp_path / "bin" / "git"
    git.write_text(
        "#!/bin/bash\n"
        '/usr/bin/git "$@"; rc=$?\n'
        f"[ \"$1\" != pull ] || {{ touch '{ready}'; sleep 5; }}\n"
        '[ "$1" != remote ] || echo origin\n'
        "exit $rc\n"
    )
    git.chmod(0o755)

    code, output = _stop_run_when(tmp_path, ready, signal.SIGTERM)

    assert "CONFLICT" in output, "setup: the pull never hit the conflict"
    assert code == -signal.SIGTERM, output
    assert not (tmp_path / ".git" / "rebase-merge").exists(), "left mid-rebase"
    assert (tmp_path / "state.md").read_text() == "local edit\n"


def test_stop_during_the_session_still_pushes(tmp_path: Path) -> None:
    """Commits the session made before the stop must still reach the remote."""
    _setup_workspace(tmp_path)
    ready = tmp_path / "ready"
    pushed = tmp_path / "pushed"
    (tmp_path / "bin" / "claude").write_text(
        f"#!/bin/bash\ntouch '{ready}'\nexec sleep 5\n"
    )
    (tmp_path / "bin" / "git").write_text(
        f"#!/bin/bash\n[ \"$1\" != push ] || touch '{pushed}'\n"
        '[ "$1" != remote ] || echo origin\n'
    )
    script = tmp_path / "scripts" / "lib" / "portable.sh"
    # `timeout` moves itself to its own process group; systemd signals it too.
    script.write_text(
        script.read_text().replace(' timeout "$@"', ' timeout --foreground "$@"')
    )

    code, output = _stop_run_when(tmp_path, ready, signal.SIGTERM)

    assert pushed.exists(), output
    # Killed by the signal, not an exit with 143, which systemd reports as a failure.
    assert code == -signal.SIGTERM, output


@pytest.mark.parametrize(
    "sig", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=lambda s: s.name
)
def test_stop_during_the_session_pushes_when_nothing_reads_the_output(
    tmp_path: Path, sig: signal.Signals
) -> None:
    """Ctrl-C on `... | tee` also kills `tee`: the log lines before the push
    then write to a closed pipe, which must not end the script."""
    _setup_workspace(tmp_path)
    ready = tmp_path / "ready"
    pushed = tmp_path / "pushed"
    (tmp_path / "bin" / "claude").write_text(
        f"#!/bin/bash\ntouch '{ready}'\nexec sleep 5\n"
    )
    (tmp_path / "bin" / "git").write_text(
        f"#!/bin/bash\n[ \"$1\" != push ] || touch '{pushed}'\n"
        '[ "$1" != remote ] || echo origin\n'
    )
    script = tmp_path / "scripts" / "lib" / "portable.sh"
    script.write_text(
        script.read_text().replace(' timeout "$@"', ' timeout --foreground "$@"')
    )

    code, _ = _stop_run_when(tmp_path, ready, sig, close_output=True)

    assert pushed.exists()
    assert code == -sig


@pytest.mark.parametrize(
    ("inherited", "claude_exit", "counted"), [("0", 3, False), ("1", 0, True)]
)
def test_inherited_stop_status_does_not_hide_the_exit_status(
    tmp_path: Path, inherited: str, claude_exit: int, counted: bool
) -> None:
    """The EXIT traps prefer STOP_STATUS to the real status, so a value from the
    environment would roll back (or keep) the wrong run."""
    _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\nexit {claude_exit}\n")
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run-cc.sh"
    result = subprocess.run(
        ["bash", str(script)],
        env={
            "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "STOP_STATUS": inherited,
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == claude_exit, result.stderr
    assert (tmp_path / "state" / "session-gate.json").exists() is counted


def test_noclobber_profile_does_not_block_the_lock(tmp_path: Path) -> None:
    """`set -C` in ~/.profile would make `echo $$ > "$LOCKFILE"` fail every run."""
    _setup_workspace(tmp_path)
    marker = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{marker}'\n")
    (tmp_path / ".profile").write_text("set -C\n")
    _lockfile(tmp_path).parent.mkdir(parents=True, exist_ok=True)
    _lockfile(tmp_path).write_text("")
    result = _run_result(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.exists()


def test_stop_during_the_push_keeps_a_finished_session_counted(tmp_path: Path) -> None:
    """A stop after the session finished (shutdown during the push) must not
    hand the gate 128+N and undo the day's note for a run that completed."""
    _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    ready = tmp_path / "ready"
    (tmp_path / "bin" / "claude").write_text("#!/bin/bash\nexit 0\n")
    (tmp_path / "bin" / "git").write_text(
        f"#!/bin/bash\n[ \"$1\" != push ] || {{ touch '{ready}'; sleep 5; }}\n"
        '[ "$1" != remote ] || echo origin\n'
    )
    code, output = _stop_run_when(tmp_path, ready, signal.SIGTERM)
    assert code == -signal.SIGTERM, output
    state = tmp_path / "state" / "session-gate.json"
    assert state.exists() and "today" in state.read_text(), output


@pytest.mark.parametrize(
    ("gate", "says_no"),
    [
        ("quota-gate.sh", "quota_gate_check() { return 1; }\n"),
        ("runs/autonomous/session-gate.py", "import sys; sys.exit(0)\n"),
    ],
)
def test_requested_run_skips_the_gates_once(
    tmp_path: Path, gate: str, says_no: str
) -> None:
    """`gptme-agent run` leaves state/run-requested: that run starts although a
    gate says no, and the scheduled one after it is held back again."""
    _setup_workspace(tmp_path)
    (tmp_path / "gptme-contrib" / "scripts" / gate).write_text(says_no)
    ran = tmp_path / "claude-ran"
    (tmp_path / "bin" / "claude").write_text(f"#!/bin/bash\ntouch '{ran}'\n")
    request = tmp_path / "state" / "run-requested"
    request.parent.mkdir(exist_ok=True)
    request.touch()
    assert _run(tmp_path) == 0
    assert ran.exists(), "the requested run did not start"
    assert not request.exists()
    ran.unlink()
    assert _run(tmp_path) == 0
    assert not ran.exists(), "a later scheduled run skipped the gate too"


@pytest.mark.parametrize(
    "step", ["quota-gate", "session-gate", "pull", "prompt", "push", "rebase-abort"]
)
def test_background_process_of_a_step_does_not_keep_the_lock(
    tmp_path: Path, step: str
) -> None:
    """A tmux server from the quota check would block every later run."""
    _setup_workspace(tmp_path)
    pid_file = tmp_path / "background.pid"
    leave = f'sleep 60 >/dev/null 2>&1 &\necho $! > "{pid_file}"\n'
    contrib = tmp_path / "gptme-contrib" / "scripts"
    if step == "quota-gate":
        (contrib / "quota-gate.sh").write_text(f"quota_gate_check() {{\n{leave}}}\n")
    elif step == "session-gate":
        (contrib / "runs" / "autonomous" / "session-gate.py").write_text(
            "import os, sys\n" f"os.system({leave!r})\n" "sys.exit(1)\n"
        )
    elif step in ("pull", "push", "rebase-abort"):
        command = {
            "pull": "pull --rebase --autostash",
            "push": "push -u origin HEAD:refs/heads/main",
            "rebase-abort": "rebase --abort",
        }[step]
        on_main = (
            '[ "$1" != remote ] || echo origin\n'
            '[ "$1" != symbolic-ref ] || echo main\n'
            '[ "$1" != config ] || exit 1\n'
        )
        (tmp_path / "bin" / "git").write_text(
            "#!/bin/bash\n"
            + ('[ "$1" != pull ] || exit 1\n' if step == "rebase-abort" else "")
            + (on_main if step == "push" else "")
            + f'if [ "$*" = "{command}" ]; then\n{leave}fi\nexit 0\n'
        )
    else:
        prompt = tmp_path / "scripts" / "build-system-prompt.sh"
        prompt.write_text(prompt.read_text() + leave)
    try:
        assert _run(tmp_path) == 0
        os.kill(int(pid_file.read_text()), 0)  # still running
        lock = str(_lockfile(tmp_path))
        assert subprocess.run(["flock", "-n", lock, "true"]).returncode == 0
    finally:
        # Must not hide the real failure when the step never got this far.
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)


def test_background_process_of_stop_cleanup_does_not_keep_the_lock(
    tmp_path: Path,
) -> None:
    """The signal handler's rebase abort can run hooks that outlive the runner."""
    _setup_workspace(tmp_path)
    ready = tmp_path / "ready"
    pid_file = tmp_path / "background.pid"
    (tmp_path / "bin" / "git").write_text(
        "#!/bin/bash\n"
        f'[ "$1" != pull ] || {{ touch "{ready}"; sleep 5; }}\n'
        'if [ "$*" = "rebase --abort" ]; then\n'
        f'sleep 60 >/dev/null 2>&1 &\necho $! > "{pid_file}"\n'
        "fi\nexit 0\n"
    )
    try:
        code, output = _stop_run_when(tmp_path, ready, signal.SIGTERM)
        assert code == -signal.SIGTERM, output
        os.kill(int(pid_file.read_text()), 0)
        lock = str(_lockfile(tmp_path))
        assert subprocess.run(["flock", "-n", lock, "true"]).returncode == 0
    finally:
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
