"""Hermetic tests for session-gate control flow in autonomous-run.sh.

Each test stubs session-gate.py to exercise one outcome branch — skip/run/error
— without spawning a real gptme session or git fetch. git and gptme are also
stubbed so the script can run to completion in a temporary workspace.
"""

from __future__ import annotations

import json
import os
import pty
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

RUNNER = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "runs"
    / "autonomous"
    / "autonomous-run.sh"
)
LIB = Path(__file__).resolve().parents[1] / "scripts" / "lib"
HOOK = Path(__file__).resolve().parents[1] / ".claude" / "hooks" / "post-session.py"
COMMIT_HOOK = (
    Path(__file__).resolve().parents[1]
    / "gptme-contrib/dotfiles/.config/git/hooks/prepare-commit-msg"
)


def _setup_workspace(tmp_path: Path) -> Path:
    """Scaffold a workspace with an unedited copy of the runner in it."""
    scripts_dir = tmp_path / "scripts" / "runs" / "autonomous"
    scripts_dir.mkdir(parents=True)
    runner = scripts_dir / "autonomous-run.sh"
    runner.write_text(RUNNER.read_text())
    shutil.copytree(LIB, tmp_path / "scripts" / "lib")
    runner.chmod(runner.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    marker = tmp_path / "gptme-ran"
    gptme = bin_dir / "gptme"
    gptme.write_text(f"#!/bin/bash\ntouch '{marker}'\nexit 0\n")
    gptme.chmod(gptme.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    git = bin_dir / "git"
    git.write_text("#!/bin/bash\nexit 0\n")
    git.chmod(git.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    (tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous").mkdir(parents=True)
    return marker


def _run(
    tmp_path: Path, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run.sh"
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", str(script)],
        env=env,
        stdin=subprocess.DEVNULL,  # non-TTY: scheduled/CI path still hits the gate
        capture_output=True,
        text=True,
        timeout=15,
    )


def _run_tty(
    tmp_path: Path, env_extra: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the runner with a PTY on stdin so `[ -t 0 ]` is true (manual path)."""
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run.sh"
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
    }
    if env_extra:
        env.update(env_extra)
    master_fd, slave_fd = pty.openpty()
    try:
        return subprocess.run(
            ["bash", str(script)],
            env=env,
            stdin=slave_fd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
    finally:
        os.close(master_fd)
        os.close(slave_fd)


def _git_env(tmp_path: Path) -> dict[str, str]:
    """A git environment that cannot reach the developer's repo or config.

    Built from scratch, so an exported GIT_DIR or GIT_WORK_TREE (a git hook, a
    worktree wrapper) cannot point the test's git setup at the outer repo.
    """
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }


def _write_session_gate(tmp_path: Path, exit_code: int) -> None:
    gate = (
        tmp_path
        / "gptme-contrib"
        / "scripts"
        / "runs"
        / "autonomous"
        / "session-gate.py"
    )
    gate.write_text(f"import sys; sys.exit({exit_code})\n")


def test_force_session_bypasses_gate(tmp_path: Path) -> None:
    """FORCE_SESSION=1 skips the session gate entirely and still runs."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 0)
    result = _run(tmp_path, {"FORCE_SESSION": "1"})
    assert result.returncode == 0
    assert "FORCE_SESSION=1" in result.stdout
    assert marker.exists()


def test_finds_gptme_in_local_bin(tmp_path: Path) -> None:
    """systemd services start without ~/.local/bin, where pipx installs gptme."""
    marker = _setup_workspace(tmp_path)
    local_bin = tmp_path / ".local" / "bin"
    local_bin.mkdir(parents=True)
    (tmp_path / "bin" / "gptme").rename(local_bin / "gptme")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.exists()


def test_tty_stdin_bypasses_gate(tmp_path: Path) -> None:
    """Direct manual run (TTY stdin) skips the session gate and still runs."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 0)
    result = _run_tty(tmp_path)
    assert result.returncode == 0
    assert "TTY stdin" in result.stdout
    assert marker.exists()


def test_gate_script_absent_degrades_gracefully(tmp_path: Path) -> None:
    """No contrib session-gate.py → runner logs 'not found' and runs anyway."""
    marker = _setup_workspace(tmp_path)
    result = _run(tmp_path)
    assert result.returncode == 0
    assert "session-gate.py not found" in result.stdout
    assert marker.exists()


def test_session_gate_skip_does_not_run_gptme(tmp_path: Path) -> None:
    """session-gate.py exits 0 (no trigger) → runner exits 0 without gptme."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 0)
    result = _run(tmp_path)
    assert result.returncode == 0
    assert "no trigger" in result.stdout
    assert not marker.exists()


def test_session_gate_run_proceeds(tmp_path: Path) -> None:
    """session-gate.py exits 1 (trigger) → runner proceeds to gptme."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 1)
    result = _run(tmp_path)
    assert result.returncode == 0
    assert marker.exists()


def test_session_gate_error_fails_open(tmp_path: Path) -> None:
    """session-gate.py exits 2 (error) → runner logs and runs anyway."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 2)
    result = _run(tmp_path)
    assert result.returncode == 0
    assert "failing open" in result.stdout
    assert marker.exists()


def _capture_identity(tmp_path: Path, env_extra: dict[str, str]) -> dict:
    """Run with a gptme stub that records its argv/env and writes a log.

    The stub writes conversation.jsonl under the default gptme log root, named
    by --name, as real gptme does; the real post-session hook is installed and
    a fake gptme_sessions captures what it would record.
    """
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "gptme").write_text(
        "#!/usr/bin/python3\n"
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "keys = ('AGENT_SESSION_ID', 'GIT_COMMITTER_SESSION_ID', "
        "'AGENT_SESSION_LABEL', 'AGENT_DISPATCH_KIND', 'AGENT_DISPATCH_CAUSE', "
        "'AGENT_SESSION_TRAILER')\n"
        "capture = {key: os.environ.get(key) for key in keys}\n"
        "capture['args'] = args\n"
        "home = Path(os.environ['HOME'])\n"
        "(home / 'gptme.json').write_text(json.dumps(capture))\n"
        "if '--name' in args:\n"
        "    log = home / '.local/share/gptme/logs' / args[args.index('--name') + 1]\n"
        "    log.mkdir(parents=True)\n"
        "    (log / 'conversation.jsonl').write_text('{}\\n')\n"
    )
    hooks = tmp_path / ".claude" / "hooks"
    hooks.mkdir(parents=True)
    shutil.copy(HOOK, hooks / "post-session.py")
    fake = tmp_path / "fake-sessions" / "gptme_sessions"
    fake.mkdir(parents=True)
    (fake / "__init__.py").write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "class SessionStore:\n"
        "    def __init__(self, *a, **k): pass\n"
        "def post_session(*, store, harness, session_id, trajectory_path, "
        "model=None, **rest):\n"
        "    record = {'harness': harness, 'session_id': session_id, "
        "'trajectory_path': str(trajectory_path)}\n"
        "    Path(os.environ['HOME'], 'record.json').write_text(json.dumps(record))\n"
        "    raise RuntimeError('captured')  # hook logs it and exits 0\n"
    )
    env = {"PYTHONPATH": str(fake.parent), "FORCE_SESSION": "1", **env_extra}
    result = _run(tmp_path, env)
    assert result.returncode == 0, result.stdout + result.stderr
    captured = json.loads((tmp_path / "gptme.json").read_text())
    record = tmp_path / "record.json"
    captured["record"] = json.loads(record.read_text()) if record.exists() else None
    return captured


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
    captured = _capture_identity(tmp_path, env)
    assert captured["AGENT_DISPATCH_KIND"] == dispatch_kind
    cause = json.loads(captured["AGENT_DISPATCH_CAUSE"])
    assert cause["kind"] == ("systemd" if invocation_id else "manual")
    if invocation_id is not None:
        assert cause["id"] == invocation_id


def test_identity_links_conversation_trailer_and_record(tmp_path: Path) -> None:
    """One id names the gptme conversation, the commit trailer and the record."""
    captured = _capture_identity(tmp_path, {})
    args = captured["args"]
    session_id = captured["AGENT_SESSION_ID"]
    assert session_id
    assert args[args.index("--name") + 1] == session_id
    assert captured["GIT_COMMITTER_SESSION_ID"] == session_id
    assert captured["AGENT_SESSION_LABEL"] == session_id[:4]
    assert json.loads(captured["AGENT_DISPATCH_CAUSE"])["kind"] == "manual"

    record = captured["record"]
    assert record is not None
    assert record["harness"] == "gptme"
    assert record["session_id"] == session_id
    assert record["trajectory_path"] == str(
        tmp_path / ".local/share/gptme/logs" / session_id / "conversation.jsonl"
    )


def test_identity_opt_out_clears_inherited_trailer(tmp_path: Path) -> None:
    """AGENT_SESSION_IDENTITY=0: no --name, no inherited trailer, no record."""
    captured = _capture_identity(
        tmp_path,
        {
            "AGENT_SESSION_IDENTITY": "0",
            "GIT_COMMITTER_SESSION_ID": "11111111-1111-4111-8111-111111111111",
            "AGENT_SESSION_ID": "11111111-1111-4111-8111-111111111111",
            "AGENT_SESSION_LABEL": "1111",
        },
    )
    assert "--name" not in captured["args"]
    assert captured["GIT_COMMITTER_SESSION_ID"] is None
    assert captured["AGENT_SESSION_ID"] is None
    assert captured["AGENT_SESSION_LABEL"] is None
    assert captured["AGENT_SESSION_TRAILER"] == "0"
    assert captured["record"] is None


@pytest.mark.parametrize("identity", ["1", "0"])
def test_commit_hook_follows_identity_setting(tmp_path: Path, identity: str) -> None:
    """Run the real commit hook under a runner started inside another session.

    With identity on, the runner passes the id on itself. With it off, the id is
    still in the environment of the runner's own process, where the hook looks.
    """
    if not COMMIT_HOOK.is_file():
        pytest.skip("gptme-contrib is not checked out")
    _setup_workspace(tmp_path)
    message = tmp_path / "COMMIT_EDITMSG"
    message.write_text("feat: something\n")
    (tmp_path / "bin" / "gptme").write_text(
        "#!/bin/bash\n"
        f"PATH=/usr/bin:/bin python3 '{COMMIT_HOOK}' '{message}' message\n"
    )
    result = _run(
        tmp_path,
        {
            "FORCE_SESSION": "1",
            "AGENT_SESSION_IDENTITY": identity,
            "AGENT_SESSION_ID": "parent-session",
        },
    )
    assert result.returncode == 0, result.stdout + result.stderr
    linked = "Git-Session-Id: parent-session" in message.read_text()
    assert linked == (identity == "1")


def test_parent_session_is_passed_through(tmp_path: Path) -> None:
    parent = "22222222-2222-4222-8222-222222222222"
    captured = _capture_identity(tmp_path, {"AGENT_PARENT_SESSION_ID": parent})
    assert json.loads(captured["AGENT_DISPATCH_CAUSE"])["parent_session_id"] == parent


@pytest.mark.parametrize("ignores_term", [False, True])
def test_terminated_runner_stops_gptme(tmp_path: Path, ignores_term: bool) -> None:
    """SIGTERM to the runner (manual or cron run, outside systemd's cgroup kill)
    must stop gptme. gptme's parent is `timeout`, not the runner, so cleanup's
    `pkill -P $$ gptme` used to match nothing and leave gptme orphaned. A gptme
    that ignores SIGTERM is force-stopped after the grace period."""
    import time

    _setup_workspace(tmp_path)
    pidfile = tmp_path / "gptme.pid"
    gptme = tmp_path / "bin" / "gptme"
    trap = "trap '' TERM\n" if ignores_term else ""
    gptme.write_text(f"#!/bin/bash\n{trap}echo $$ > '{pidfile}'\nexec sleep 30\n")
    script = tmp_path / "scripts" / "runs" / "autonomous" / "autonomous-run.sh"
    env = {
        "PATH": f"{tmp_path}/bin:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "FORCE_SESSION": "1",
    }
    runner = subprocess.Popen(
        ["bash", str(script)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    gptme_pid = 0
    try:
        for _ in range(100):
            if pidfile.exists() and pidfile.read_text().strip():
                break
            time.sleep(0.1)
        gptme_pid = int(pidfile.read_text())
        runner.terminate()
        runner.wait(timeout=15)
        for _ in range(50):
            # kill(pid, 0) also succeeds for zombies in containers whose PID 1
            # does not reap promptly. They have exited and cannot keep running.
            status = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(gptme_pid)],
                capture_output=True,
                text=True,
                check=False,
            ).stdout.strip()
            if not status or status.startswith("Z"):
                break
            time.sleep(0.1)
        else:
            raise AssertionError("gptme still running after runner was terminated")
    finally:
        if runner.poll() is None:
            runner.kill()
        if gptme_pid:
            try:
                os.kill(gptme_pid, 9)
            except ProcessLookupError:
                pass


def test_no_pull_without_an_upstream(tmp_path: Path) -> None:
    """A workspace fresh from `gptme-agent create` has no remote."""
    marker = _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()  # this test needs real git
    subprocess.run(
        ["git", "init", "-q", str(tmp_path)], env=_git_env(tmp_path), check=True
    )

    result = _run(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "no upstream, nothing to pull" in result.stdout
    assert "tracking information" not in result.stdout + result.stderr
    assert "Git pull failed" not in result.stdout
    assert marker.exists()


def test_remote_without_an_upstream_warns(tmp_path: Path) -> None:
    """`git push origin master` without -u leaves a remote but no upstream."""
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()  # this test needs real git
    genv = _git_env(tmp_path)
    subprocess.run(
        ["git", "init", "-q", "-b", "master", str(tmp_path)], env=genv, check=True
    )
    subprocess.run(
        [
            "git",
            "-C",
            str(tmp_path),
            "remote",
            "add",
            "origin",
            str(tmp_path / "nowhere.git"),
        ],
        env=genv,
        check=True,
    )

    result = _run(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: this branch has no upstream" in result.stdout
    assert "git branch -u origin/master" in result.stdout


def test_detached_head_is_named_and_not_pulled(tmp_path: Path) -> None:
    marker = _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()  # this test needs real git
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "T",
        "GIT_AUTHOR_EMAIL": "t@example.com",
        "GIT_COMMITTER_NAME": "T",
        "GIT_COMMITTER_EMAIL": "t@example.com",
    }
    for args in (
        ["init", "-q", "-b", "master"],
        ["commit", "-q", "--allow-empty", "-m", "init"],
        ["remote", "add", "origin", str(tmp_path / "nowhere.git")],
        ["checkout", "-q", "--detach"],
    ):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True)

    result = _run(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "WARNING: the workspace is not on a branch" in result.stdout
    assert "git branch NAME" in result.stdout
    assert "git branch -u" not in result.stdout
    assert "invalid key" not in result.stdout + result.stderr
    assert marker.exists()


def test_pull_conflict_does_not_leave_unmerged_files(tmp_path: Path) -> None:
    """With pull configured to merge, a conflicting `git pull` must not leave
    unmerged files behind for every later pull and commit to trip on."""
    _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()  # this test needs real git
    genv = _git_env(tmp_path)

    def git(*args: str, cwd: Path = tmp_path) -> None:
        subprocess.run(
            ["git", *args], cwd=cwd, env=genv, check=True, capture_output=True
        )

    git("init", "-q", "-b", "master")
    git("config", "pull.rebase", "false")
    (tmp_path / "state.md").write_text("base\n")
    git("add", "-A")
    git("commit", "-qm", "init")
    origin = tmp_path.parent / f"{tmp_path.name}-origin.git"
    git("clone", "-q", "--bare", str(tmp_path), str(origin))
    git("remote", "add", "origin", str(origin))
    git("fetch", "-q", "origin")
    git("branch", "-q", "--set-upstream-to=origin/master")
    other = tmp_path.parent / f"{tmp_path.name}-other"
    git("clone", "-q", str(origin), str(other), cwd=tmp_path.parent)
    (other / "state.md").write_text("upstream edit\n")
    git("commit", "-qam", "upstream", cwd=other)
    git("push", "-q", "origin", "master", cwd=other)
    (tmp_path / "state.md").write_text("local edit\n")
    git("commit", "-qam", "local")

    upstream = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=other,
        env=genv,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    result = _run(
        tmp_path,
        {**genv, "PATH": f"{tmp_path}/bin:/usr/bin:/bin", "FORCE_SESSION": "1"},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "CONFLICT" in result.stdout, "the pull never hit the conflict"
    assert "Git pull failed" in result.stdout
    fetched = subprocess.run(
        ["git", "rev-parse", "origin/master"],
        cwd=tmp_path,
        env=genv,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert fetched == upstream
    assert not (tmp_path / ".git" / "MERGE_HEAD").exists(), "left mid-merge"
    assert (tmp_path / "state.md").read_text() == "local edit\n"


@pytest.mark.parametrize("operation", ["rebase", "merge", "cherry-pick", "revert"])
def test_existing_git_operation_stops_before_agent(
    tmp_path: Path, operation: str
) -> None:
    """Even with all conflicts staged, leave the operator's operation alone."""
    marker = _setup_workspace(tmp_path)
    (tmp_path / "bin" / "git").unlink()
    env = _git_env(tmp_path)

    def git(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            env=env,
            check=check,
            capture_output=True,
            text=True,
        )

    git("init", "-q", "-b", "master")
    (tmp_path / "state.md").write_text("base\n")
    git("add", "state.md")
    git("commit", "-qm", "base")
    git("checkout", "-qb", "other")
    (tmp_path / "state.md").write_text("other\n")
    git("commit", "-qam", "other")
    git("checkout", "-q", "master")
    (tmp_path / "state.md").write_text("local\n")
    git("commit", "-qam", "local")
    if operation == "revert":
        (tmp_path / "state.md").write_text("later\n")
        git("commit", "-qam", "later")
        assert git("revert", "--no-edit", "HEAD~1", check=False).returncode != 0
    else:
        assert git(operation, "other", check=False).returncode != 0
    (tmp_path / "state.md").write_text("resolved\n")
    git("add", "state.md")
    assert not git("diff", "--name-only", "--diff-filter=U").stdout

    result = _run(tmp_path, {"FORCE_SESSION": "1"})

    assert result.returncode == 1, result.stdout + result.stderr
    assert "already in progress" in result.stdout
    op_path = {
        "rebase": "rebase-merge",
        "merge": "MERGE_HEAD",
        "cherry-pick": "CHERRY_PICK_HEAD",
        "revert": "REVERT_HEAD",
    }[operation]
    assert (tmp_path / ".git" / op_path).exists(), "operation was aborted"
    assert git("show", ":state.md").stdout == "resolved\n"
    assert not marker.exists(), "agent started during an unfinished git operation"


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
    agent = tmp_path / "bin" / "gptme"
    works = agent.read_text()
    agent.write_text("#!/bin/bash\nexit 1\n")
    assert _run(tmp_path).returncode == 1
    assert _run(tmp_path).returncode == 1, "the run after a failure was skipped"
    agent.write_text(works)
    assert _run(tmp_path).returncode == 0
    assert "today" in state.read_text()


def test_failure_before_the_session_is_tried_again(tmp_path: Path) -> None:
    """The gate has already noted the run when an unfinished merge stops it."""
    marker = _setup_workspace(tmp_path)
    contrib = tmp_path / "gptme-contrib" / "scripts" / "runs" / "autonomous"
    (contrib / "session-gate.py").write_text(FAKE_GATE)
    (tmp_path / "bin" / "git").write_text(
        '#!/bin/bash\n[[ "$*" != *MERGE_HEAD ]] || echo "$0"\n'
    )
    assert _run(tmp_path).returncode == 1
    assert _run(tmp_path).returncode == 1, "the run after a failure was skipped"
    assert not marker.exists()


def test_prompt_names_one_journal_layout(tmp_path: Path) -> None:
    """The journal path the prompt asks for must match the glob it commits."""
    _setup_workspace(tmp_path)
    prompt_copy = tmp_path / "prompt.txt"
    (tmp_path / "bin" / "gptme").write_text(
        # gptme sends a file's text only for @path, a bare path as it stands
        f'#!/bin/bash\nlast="${{@: -1}}"\n'
        f"[[ $last == @* ]] && cp \"${{last#@}}\" '{prompt_copy}'\n"
    )
    result = _run(tmp_path)
    assert result.returncode == 0, "gptme was not given the prompt's text"
    prompt = prompt_copy.read_text()
    assert "git-safe-commit journal/<today>/*.md" in prompt
    assert f"{tmp_path}/journal/YYYY-MM-DD/topic.md" in prompt
    assert not re.search(r"journal/(YYYY-MM-DD|\d{4}-\d\d-\d\d)-", prompt)


def test_requested_run_skips_the_gate_once(tmp_path: Path) -> None:
    """`gptme-agent run` leaves state/run-requested: that run starts although
    nothing is new, and the scheduled one after it is held back again."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 0)
    request = tmp_path / "state" / "run-requested"
    request.parent.mkdir()
    request.touch()
    assert _run(tmp_path).returncode == 0
    assert marker.exists(), "the requested run did not start"
    assert not request.exists()
    marker.unlink()
    assert _run(tmp_path).returncode == 0
    assert not marker.exists(), "a later scheduled run skipped the gate too"


def test_machine_without_python3(tmp_path: Path) -> None:
    """uv installs gptme with a Python of its own. Every scheduled run there ended
    with "python3: command not found" before the session."""
    marker = _setup_workspace(tmp_path)
    _write_session_gate(tmp_path, 1)
    bin_dir = tmp_path / "bin"
    for directory in ("/bin", "/usr/bin"):
        for tool in Path(directory).iterdir():
            link = bin_dir / tool.name
            # Without uuidgen as on a small server: the runner then asks python3.
            if (
                not tool.name.startswith(("python", "uuidgen"))
                and not link.is_symlink()
                and not link.exists()
            ):
                link.symlink_to(tool)
    venv = tmp_path / "gptme-venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").symlink_to("/bin/bash")  # the gptme stub is a bash script
    (venv / "python3").symlink_to(sys.executable)
    gptme = bin_dir / "gptme"
    gptme.write_text(gptme.read_text().replace("#!/bin/bash", f"#!{venv}/python"))

    result = _run(tmp_path, {"PATH": str(bin_dir)})
    assert result.returncode == 0, result.stdout + result.stderr
    assert "python3: command not found" not in result.stderr
    assert marker.exists()
