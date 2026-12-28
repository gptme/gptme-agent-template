"""Hermetic tests for scripts/runs/agent-msg/agent-msg-run.sh.

gptmail, claude and build-system-prompt.sh are stubs, so no model session starts.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import stat
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "scripts"
    / "runs"
    / "agent-msg"
    / "agent-msg-run.sh"
)

LIB = Path(__file__).resolve().parents[1] / "scripts" / "lib"
MSG = "20261117-120000-000001-erik-Hello.md"


def _exe(path: Path, body: str) -> Path:
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _workspace(tmp_path: Path, pending: list[str]) -> dict:
    ws = tmp_path / "ws"
    d = ws / "scripts" / "runs" / "agent-msg"
    d.mkdir(parents=True)
    shutil.copy(SCRIPT, d / "agent-msg-run.sh")
    shutil.copytree(LIB, ws / "scripts" / "lib")
    _exe(ws / "scripts" / "build-system-prompt.sh", "echo 'system prompt'\n")
    inbox = ws / "messages" / "inbox"
    inbox.mkdir(parents=True)
    for f in pending:
        (inbox / f).write_text("body\n")
    rows = "".join(f"  {f}  from erik: Hello\\n" for f in pending)
    out = (
        f"{len(pending)} message(s) awaiting reply:\\n{rows}"
        if pending
        else "No messages awaiting reply.\\n"
    )
    gptmail = _exe(tmp_path / "gptmail", f"printf '{out}'\n")
    launches = tmp_path / "launches.log"
    autonomous_lock = tmp_path / "autonomous.lock"
    claude = _exe(
        tmp_path / "claude",
        f'echo LAUNCH >> "{launches}"\necho "$@" >> "{launches}.args"\n'
        f'echo "$AGENT_DISPATCH_CAUSE" >> "{launches}.cause"\n'
        f'cat "{autonomous_lock}" >> "{launches}.lane" 2>/dev/null || true\n',
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("AGENT_DISPATCH_CAUSE", "INVOCATION_ID")
        and not k.startswith(("AGENT_MSG_", "QUOTA_GATE_"))
    }
    env.update(
        {
            "GPTMAIL_BIN": str(gptmail),
            "CLAUDE_BIN": str(claude),
            "AGENT_MSG_LOCKFILE": str(tmp_path / "slot.lock"),
            "AGENT_MSG_STATE_DIR": str(tmp_path / "state"),
            "AGENT_MSG_AUTONOMOUS_LOCKFILE": str(autonomous_lock),
        }
    )
    return {
        "script": d / "agent-msg-run.sh",
        "env": env,
        "launches": launches,
        "autonomous_lock": autonomous_lock,
    }


def _run(w: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(w["script"])],
        env=w["env"],
        capture_output=True,
        text=True,
        timeout=30,
    )


def _launch_count(w: dict) -> int:
    p: Path = w["launches"]
    return p.read_text().splitlines().count("LAUNCH") if p.exists() else 0


def test_nothing_pending_starts_no_session(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [])
    r = _run(w)
    assert r.returncode == 0
    assert "nothing pending" in r.stdout
    assert _launch_count(w) == 0


@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
@pytest.mark.parametrize(
    "name",
    [
        "20261117-120000-000001-erik-Återkoppling-på-PR.md",
        "20261117-120000-000001-erik-会议时间.md",
        "20261117-120000-000001-Jürgen-Grüße.md",
    ],
)
def test_non_ascii_message_name_is_dispatched(
    tmp_path: Path, name: str, locale: str
) -> None:
    # gptmail builds names with str.isalnum(), which keeps Unicode letters.
    w = _workspace(tmp_path, [name])
    w["env"]["LC_ALL"] = locale
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 1, r.stdout


def test_pending_message_launches_one_session_with_timestamps(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    before = int(time.time())
    r = _run(w)
    after = int(time.time())
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 1
    assert f"dispatch: msg={MSG} msg_ts=20261117-120000" in r.stdout
    # pickup_s is launch time minus the send time in the file name, so an
    # inverted subtraction or a mis-parsed timestamp fails here.
    m = re.search(r"pickup_s=(-?\d+)", r.stdout)
    assert m, r.stdout
    sent = int(datetime(2026, 11, 17, 12, 0, 0, tzinfo=timezone.utc).timestamp())
    assert before - sent <= int(m.group(1)) <= after - sent
    assert MSG in Path(f"{w['launches']}.args").read_text()


def test_unavailable_lock_is_an_error_not_a_busy_slot(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("bash", "dirname", "date", "mkdir", "tr"):
        executable = shutil.which(name)
        assert executable
        (bindir / name).symlink_to(executable)
    w["env"]["PATH"] = str(bindir)
    r = _run(w)
    assert r.returncode == 1, r.stdout + r.stderr
    assert "failed (exit 127); not launching" in r.stdout
    assert "slot occupied" not in r.stdout
    assert _launch_count(w) == 0
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_busy_slot_exits_zero_without_launch(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    ready = tmp_path / "holder.ready"
    holder = subprocess.Popen(
        [
            "bash",
            "-c",
            f'exec 9>"{tmp_path / "slot.lock"}"; flock -n 9 && touch "{ready}"; sleep 20',
        ],
    )
    try:
        # The marker is written only after flock succeeds, so the lock is held.
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        assert ready.exists(), "holder never acquired the slot lock"
        r = _run(w)
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode == 0
    assert "slot occupied" in r.stdout
    assert _launch_count(w) == 0


def test_attempt_cap_stops_relaunching_a_message_that_stays_pending(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    for _ in range(3):
        assert _run(w).returncode == 0
    assert _launch_count(w) == 3
    r = _run(w)
    assert r.returncode == 0
    assert f"STUCK: {MSG}" in r.stdout
    assert _launch_count(w) == 3


def test_attempt_counter_dropped_when_message_leaves_pending(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    _run(w)
    counter = tmp_path / "state" / "attempts" / MSG
    assert counter.exists()
    # Message handled: a second pending message appears, the first is gone.
    other = "20261117-120100-000002-erik-Other.md"
    (tmp_path / "ws" / "messages" / "inbox" / other).write_text("body\n")
    _exe(
        tmp_path / "gptmail",
        f"printf '1 message(s) awaiting reply:\\n  {other}  from erik: Other\\n'\n",
    )
    _run(w)
    assert not counter.exists()
    assert (tmp_path / "state" / "attempts" / other).exists()


def test_failed_prompt_build_leaves_attempts_unchanged(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    _exe(w["script"].parents[2] / "build-system-prompt.sh", "exit 1\n")
    for _ in range(4):
        r = _run(w)
        assert r.returncode == 1
        assert "attempt counters unchanged" in r.stdout
    assert _launch_count(w) == 0
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_attempt_counter_dropped_when_pending_list_is_empty(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    _run(w)
    counter = tmp_path / "state" / "attempts" / MSG
    assert counter.exists()
    _exe(tmp_path / "gptmail", "printf 'No messages awaiting reply.\\n'\n")
    r = _run(w)
    assert "nothing pending" in r.stdout
    assert not counter.exists()


def test_claude_that_cannot_start_leaves_attempts_unchanged(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["CLAUDE_BIN"] = str(tmp_path / "no-such-claude")
    for _ in range(4):
        r = _run(w)
        assert r.returncode == 127
        assert "attempt counters restored" in r.stdout
        assert "STUCK" not in r.stdout
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_claude_that_cannot_start_restores_an_existing_count(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    _run(w)  # one real dispatch
    counter = tmp_path / "state" / "attempts" / MSG
    assert counter.read_text().strip() == "1"
    w["env"]["CLAUDE_BIN"] = str(tmp_path / "no-such-claude")
    assert _run(w).returncode == 127
    assert counter.read_text().strip() == "1"


def test_invalid_timeout_leaves_attempts_unchanged(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_TIMEOUT"] = "20 min"
    for _ in range(4):
        r = _run(w)
        assert r.returncode == 125, r.stdout + r.stderr
        assert "no session ran" in r.stdout
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def _wait_is_over(tmp_path: Path) -> int:
    """Move the last failure far enough back to retry; return the failure count."""
    path = tmp_path / "state" / "failures"
    count = int(path.read_text().split()[0])
    path.write_text(f"{count} {int(time.time()) - 1801}\n")
    return count


def test_outage_does_not_use_up_attempts(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    working = (tmp_path / "claude").read_text()
    counter = tmp_path / "state" / "attempts" / MSG
    assert _run(w).returncode == 0  # one session that did not reply
    _exe(tmp_path / "claude", "echo 'API Error: 529 overloaded' >&2; exit 1\n")
    for expected in range(1, 6):
        assert _run(w).returncode == 1
        assert counter.read_text().strip() == "1"
        assert _wait_is_over(tmp_path) == expected
    (tmp_path / "claude").write_text(working)
    r = _run(w)
    assert r.returncode == 0, r.stdout
    assert _launch_count(w) == 2
    assert not (tmp_path / "state" / "failures").exists()


@pytest.mark.parametrize(
    ("failures", "wait"), [(1, 120), (2, 240), (4, 960), (5, 1800), (99, 1800)]
)
def test_failed_sessions_are_retried_ever_more_slowly(
    tmp_path: Path, failures: int, wait: int
) -> None:
    w = _workspace(tmp_path, [MSG])
    state = tmp_path / "state" / "failures"
    state.parent.mkdir()
    state.write_text(f"{failures} {int(time.time()) - wait + 60}\n")
    r = _run(w)
    assert r.returncode == 0
    assert f"last {failures} session(s) failed" in r.stdout
    assert _launch_count(w) == 0
    state.write_text(f"{failures} {int(time.time()) - wait - 1}\n")
    assert _run(w).returncode == 0
    assert _launch_count(w) == 1


@pytest.mark.parametrize(
    "content", ["", "x", "3", "a[$(touch pwned)0] 1", "2 9999999999"]
)
def test_unusable_failure_record_does_not_block_pickup(
    tmp_path: Path, content: str
) -> None:
    """Truncated, foreign, or written before the clock was set back."""
    w = _workspace(tmp_path, [MSG])
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "failures").write_text(content)
    r = _run(w)
    assert r.returncode == 0, r.stdout + r.stderr
    assert _launch_count(w) == 1
    assert not (tmp_path / "ws" / "pwned").exists()


def test_slow_message_does_not_use_up_the_attempts_of_others(tmp_path: Path) -> None:
    slow = MSG
    quick = "20261117-120100-000002-erik-Quick.md"
    w = _workspace(tmp_path, [slow, quick])
    w["env"]["AGENT_MSG_TIMEOUT"] = "1"
    launches = w["launches"]
    # Only a session without the slow message gets to the quick one.
    _exe(
        tmp_path / "claude",
        f'echo LAUNCH >> "{launches}"\n'
        f'[[ "$*" != *{slow}* ]] || exec sleep 5\n'
        f'echo handled >> "{tmp_path}/quick"\n',
    )
    attempts = tmp_path / "state" / "attempts"

    r = _run(w)
    assert r.returncode == 124
    assert "one at a time" in r.stdout
    assert not list(attempts.iterdir()), "a batch timeout was charged to a message"

    assert [_run(w).returncode for _ in range(2)] == [124, 0]
    assert (tmp_path / "quick").exists()
    assert {p.name: p.read_text().strip() for p in attempts.iterdir()} == {
        slow: "1",
        quick: "1",
    }


@pytest.mark.parametrize("start", ["batch", "one at a time"])
def test_message_that_breaks_its_session_does_not_starve_others(
    tmp_path: Path, start: str
) -> None:
    """Failures are not counted, so the broken message never becomes STUCK."""
    broken = MSG
    others = [f"20261117-12010{i}-000002-erik-Fine.md" for i in range(2)]
    w = _workspace(tmp_path, [broken, *others])
    _exe(
        tmp_path / "claude",
        f'[[ "$*" != *{broken}* ]] || exit 1\necho "$*" >> "{tmp_path}/fine"\n',
    )
    if start == "one at a time":
        (tmp_path / "state").mkdir()
        (tmp_path / "state" / "one-at-a-time").touch()
    for _ in range(6):
        _run(w)
        if (tmp_path / "state" / "failures").exists():
            _wait_is_over(tmp_path)
    fine = (tmp_path / "fine").read_text()
    assert all(name in fine for name in others), fine


def test_new_messages_do_not_keep_an_older_one_waiting(tmp_path: Path) -> None:
    old, slow = [f"20261117-12000{i}-000001-erik-Hello.md" for i in (0, 1)]
    w = _workspace(tmp_path, [old, slow])
    _exe(tmp_path / "claude", f'echo "$@" >> "{w["launches"]}.args"\nexit 1\n')
    state = tmp_path / "state"
    state.mkdir()
    (state / "one-at-a-time").write_text("")
    turns = []
    pending = [old, slow]
    for i in range(6):
        (tmp_path / "launches.log.args").unlink(missing_ok=True)
        (state / "failures").unlink(missing_ok=True)
        assert _run(w).returncode == 1
        args = (tmp_path / "launches.log.args").read_text()
        turns += [m for m in pending if m in args]
        # One more message arrives before every run.
        pending.append(f"20261117-1201{i:02}-000001-erik-Hello.md")
        (tmp_path / "ws" / "messages" / "inbox" / pending[-1]).write_text("body\n")
        rows = "".join(f"  {f}  from erik: Hello\\n" for f in pending)
        _exe(
            tmp_path / "gptmail",
            f"printf '{len(pending)} message(s) awaiting reply:\\n{rows}'\n",
        )
    assert len(turns) == 6
    assert turns[:4] == [old, slow, old, slow]


def test_one_at_a_time_ends_when_the_inbox_is_empty(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [])
    marker = tmp_path / "state" / "one-at-a-time"
    marker.parent.mkdir()
    marker.touch()
    assert "nothing pending" in _run(w).stdout
    assert not marker.exists()


def test_stopped_session_leaves_attempts_unchanged(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    ready = tmp_path / "ready"
    _exe(tmp_path / "claude", f"touch '{ready}'; exec sleep 5\n")
    run = subprocess.Popen(
        ["bash", str(w["script"])],
        env=w["env"],
        stdout=subprocess.DEVNULL,
        start_new_session=True,
    )
    for _ in range(100):
        if ready.exists():
            break
        time.sleep(0.1)
    assert (tmp_path / "state" / "attempts" / MSG).read_text().strip() == "1"
    run.terminate()
    assert run.wait(timeout=15) != 0
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


@pytest.mark.parametrize("how", ["claude missing", "stopped"])
def test_turn_is_kept_when_no_session_ran(tmp_path: Path, how: str) -> None:
    first, *rest = [f"20261117-12000{i}-000001-erik-Hello.md" for i in range(3)]
    w = _workspace(tmp_path, [first, *rest])
    marker = tmp_path / "state" / "one-at-a-time"
    marker.parent.mkdir()
    marker.write_text("")
    if how == "claude missing":
        w["env"]["CLAUDE_BIN"] = str(tmp_path / "no-such-claude")
        assert _run(w).returncode == 127
    else:
        ready = tmp_path / "ready"
        _exe(tmp_path / "claude", f"touch '{ready}'; exec sleep 5\n")
        run = subprocess.Popen(
            ["bash", str(w["script"])],
            env=w["env"],
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        run.terminate()
        assert run.wait(timeout=15) != 0
    assert marker.read_text().split() == [first, *rest]


def _quota_gate(tmp_path: Path, allow: bool) -> Path:
    gate = tmp_path / "quota-gate.sh"
    gate.write_text(
        f'quota_gate_check() {{ echo "$@" > "{tmp_path / "gate.args"}"; '
        f'echo "$QUOTA_GATE_LOG_PREFIX" > "{tmp_path / "gate.prefix"}"; '
        f"return {0 if allow else 1}; }}\n"
    )
    return gate


def test_quota_gate_blocks_launch_and_leaves_attempts_unchanged(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(_quota_gate(tmp_path, False))
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert "quota gate blocked" in r.stdout
    assert _launch_count(w) == 0
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_quota_gate_checks_the_session_model_and_allows_launch(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(_quota_gate(tmp_path, True))
    w["env"]["AGENT_MSG_MODEL"] = "haiku"
    assert _run(w).returncode == 0
    assert (tmp_path / "gate.args").read_text().split() == ["--model", "haiku"]
    # The log prefix must reach the call, not just the `source`.
    assert (tmp_path / "gate.prefix").read_text().strip() == "[youragent-agent-msg]"
    assert _launch_count(w) == 1


def test_quota_gate_not_consulted_when_nothing_pending(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [])
    w["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(_quota_gate(tmp_path, True))
    assert _run(w).returncode == 0
    assert not (tmp_path / "gate.args").exists()


def test_missing_quota_gate_script_fails_open(tmp_path: Path) -> None:
    # The fixture workspace has no gptme-contrib, so the default gate path is absent.
    w = _workspace(tmp_path, [MSG])
    r = _run(w)
    assert r.returncode == 0, r.stderr
    gate = w["script"].parents[3] / "gptme-contrib" / "scripts" / "quota-gate.sh"
    assert f"quota-gate.sh not found at {gate}; skipping quota gate" in r.stdout
    assert _launch_count(w) == 1


def test_session_is_attributed_to_the_inbox_trigger(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["INVOCATION_ID"] = "abc123"
    assert _run(w).returncode == 0
    cause = json.loads(Path(f"{w['launches']}.cause").read_text())
    assert cause == {"kind": "inbox", "id": "abc123"}


def _live_holder(lock: Path) -> subprocess.Popen[bytes]:
    holder = subprocess.Popen(["sleep", "20"])
    lock.write_text(f"{holder.pid}\n")
    return holder


def test_default_mode_ignores_the_autonomous_lock(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    holder = _live_holder(w["autonomous_lock"])
    try:
        assert _run(w).returncode == 0
    finally:
        holder.kill()
        holder.wait()
    assert _launch_count(w) == 1
    # The scheduled run's lock is untouched.
    assert w["autonomous_lock"].read_text().strip() == str(holder.pid)


def test_single_lane_waits_for_a_running_scheduled_session(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    holder = _live_holder(w["autonomous_lock"])
    try:
        r = _run(w)
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode == 0
    assert "holds the single lane" in r.stdout
    assert _launch_count(w) == 0
    assert w["autonomous_lock"].read_text().strip() == str(holder.pid)
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_single_lane_holds_the_autonomous_lock_during_the_session(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 1
    # The session ran under a PID lock a scheduled run would refuse, and the
    # lock was released afterwards.
    lane_pid = Path(f"{w['launches']}.lane").read_text().strip()
    assert lane_pid.isdigit()
    assert w["autonomous_lock"].read_text() == ""  # released: emptied, kept


def test_single_lane_replaces_a_stale_autonomous_lock(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    dead = subprocess.Popen(["true"])
    dead.wait()
    w["autonomous_lock"].write_text(f"{dead.pid}\n")
    assert _run(w).returncode == 0
    assert _launch_count(w) == 1
    assert w["autonomous_lock"].read_text() == ""  # released: emptied, kept


def test_single_lane_lock_refuses_a_real_scheduled_run(tmp_path: Path) -> None:
    """Controlled test: the real autonomous-run-cc.sh, started mid-session, is refused."""
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    runner_src = SCRIPT.parents[1] / "autonomous" / "autonomous-run-cc.sh"
    text = runner_src.read_text()
    marker = 'LOCKFILE="/tmp/${NAME_LC}-autonomous.lock"'
    assert marker in text, "runner lock path changed; update the single-lane adapter"
    # Own workspace, so a runner that got past the lock would find no git repo,
    # no prompt builder and only a stub `claude` (scripts/ is first on its PATH).
    runner_ws = tmp_path / "runner-ws"
    (runner_ws / "scripts" / "runs" / "autonomous").mkdir(parents=True)
    shutil.copytree(LIB, runner_ws / "scripts" / "lib")
    runner = runner_ws / "scripts" / "runs" / "autonomous" / "autonomous-run-cc.sh"
    runner.write_text(text.replace(marker, f'LOCKFILE="{w["autonomous_lock"]}"'))
    _exe(
        runner_ws / "scripts" / "claude",
        f'echo RUNNER-LAUNCHED >> "{tmp_path / "runner.out"}"\n',
    )
    home = tmp_path / "home"
    home.mkdir()
    out = tmp_path / "runner.out"
    # The stub "session" starts a scheduled run while the message session is live.
    _exe(
        Path(w["env"]["CLAUDE_BIN"]),
        f'echo LAUNCH >> "{w["launches"]}"\n'
        f'HOME="{home}" bash "{runner}" > "{out}" 2>&1; echo "rc=$?" >> "{out}"\n',
    )
    assert _run(w).returncode == 0
    assert _launch_count(w) == 1
    result = out.read_text()
    assert "Another autonomous run is active" in result, result
    assert "rc=1" in result
    assert w["autonomous_lock"].read_text() == ""  # released: emptied, kept


def test_single_lane_refuses_while_another_process_holds_the_flock(
    tmp_path: Path,
) -> None:
    """Simultaneous start: a runner that has the flock but has not written its
    PID yet must still win; the PID file alone would look free."""
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    ready = tmp_path / "flock.ready"
    lock = w["autonomous_lock"]
    holder = subprocess.Popen(
        ["bash", "-c", f'exec 8>>"{lock}"; flock -n 8 && touch "{ready}"; sleep 20']
    )
    try:
        for _ in range(100):
            if ready.exists():
                break
            time.sleep(0.1)
        assert ready.exists(), "holder never acquired the flock"
        r = _run(w)
    finally:
        holder.kill()
        holder.wait()
    assert r.returncode == 0
    assert "slot occupied" in r.stdout
    assert _launch_count(w) == 0
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_single_lane_unopenable_lock_is_an_error_not_a_busy_slot(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    w["env"]["AGENT_MSG_AUTONOMOUS_LOCKFILE"] = str(tmp_path / "missing" / "x.lock")
    r = _run(w)
    assert r.returncode == 1
    assert "cannot open the autonomous lock" in r.stdout
    assert "slot occupied" not in r.stdout
    assert _launch_count(w) == 0


def test_session_does_not_inherit_the_lock_fds(tmp_path: Path) -> None:
    """A background process left by the session must not hold the slot."""
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    fds = tmp_path / "fds"
    _exe(
        Path(w["env"]["CLAUDE_BIN"]),
        f'echo LAUNCH >> "{w["launches"]}"\nls /proc/$$/fd > "{fds}"\n',
    )
    assert _run(w).returncode == 0
    assert _launch_count(w) == 1
    open_fds = fds.read_text().split()
    assert "8" not in open_fds and "9" not in open_fds, open_fds


def test_single_lane_flock_error_is_not_a_busy_slot(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    bindir = tmp_path / "bin"
    bindir.mkdir()
    real_python = shutil.which("python3")
    assert real_python
    # The slot lock (fd 9) works; the one for the lane (fd 8) fails.
    _exe(
        bindir / "python3",
        f'[ "${{@: -1}}" != 8 ] || exit 66\nexec "{real_python}" "$@"\n',
    )
    w["env"]["PATH"] = f"{bindir}:{w['env']['PATH']}"
    r = _run(w)
    assert r.returncode == 1
    assert "flock on" in r.stdout and "failed (exit 66)" in r.stdout
    assert "slot occupied" not in r.stdout
    assert _launch_count(w) == 0


def test_forged_pending_row_from_a_newline_subject_is_not_dispatched(
    tmp_path: Path,
) -> None:
    # gptmail prints the subject raw, so a newline in it forges a second row.
    # The header still says 1, so the listing is refused outright.
    w = _workspace(tmp_path, [MSG])
    forged = "../../PLANTED.md"
    _exe(
        tmp_path / "gptmail",
        f"printf '1 message(s) awaiting reply:\\n  {MSG}  from erik: Hi\\n  {forged}  from x: y\\n'\n",
    )
    r = _run(w)
    assert r.returncode == 1, r.stderr
    assert "header says '1'" in r.stdout
    # The log names every row seen, so an operator can find the message to clear.
    assert MSG in r.stdout and "PLANTED.md" in r.stdout
    assert "ack it by hand" in r.stdout
    assert _launch_count(w) == 0
    assert not (tmp_path / "PLANTED.md").exists()


def test_header_count_with_no_parsable_rows_is_refused_and_keeps_counters(
    tmp_path: Path,
) -> None:
    # A header that promises a row the listing does not carry is inconsistent,
    # not "nothing pending": it must not reset the attempt counters.
    w = _workspace(tmp_path, [MSG])
    counter = tmp_path / "state" / "attempts" / MSG
    counter.parent.mkdir(parents=True, exist_ok=True)
    counter.write_text("2\n")
    _exe(tmp_path / "gptmail", "printf '1 message(s) awaiting reply:\\n'\n")
    r = _run(w)
    assert r.returncode == 1, r.stderr
    assert "header says '1'" in r.stdout
    assert counter.read_text() == "2\n"
    assert _launch_count(w) == 0


def test_forged_row_with_a_matching_header_is_still_name_checked(
    tmp_path: Path,
) -> None:
    # Defence in depth: even a listing whose count agrees cannot plant a file.
    # STATE_DIR is tmp_path/state, so attempts/../../PLANTED.md is tmp_path/PLANTED.md.
    w = _workspace(tmp_path, [MSG])
    forged = "../../PLANTED.md"
    _exe(
        tmp_path / "gptmail",
        f"printf '2 message(s) awaiting reply:\\n  {MSG}  from erik: Hi\\n  {forged}  from x: y\\n'\n",
    )
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert f"msg={forged}" not in r.stdout
    assert forged not in Path(f"{w['launches']}.args").read_text()
    assert not (tmp_path / "PLANTED.md").exists()
    assert f"msg={MSG}" in r.stdout


def test_forged_row_naming_a_real_inbox_file_is_refused(tmp_path: Path) -> None:
    # A valid name that `pending` suppressed (here: not in its listing at all)
    # must not be dispatched because a subject forged a row for it.
    suppressed = "20261117-120000-000007-erik-AutoReply.md"
    w = _workspace(tmp_path, [MSG])
    (tmp_path / "ws" / "messages" / "inbox" / suppressed).write_text("body\n")
    _exe(
        tmp_path / "gptmail",
        f"printf '1 message(s) awaiting reply:\\n  {MSG}  from erik: Hi\\n  {suppressed}  from x: y\\n'\n",
    )
    r = _run(w)
    assert r.returncode == 1, r.stderr
    assert _launch_count(w) == 0
    assert not (tmp_path / "state" / "attempts" / suppressed).exists()


@pytest.mark.parametrize("locale", ["C", "C.UTF-8"])
@pytest.mark.parametrize(
    "name",
    [
        "20261117-120000-000007-erik-$(id).md",
        "20261117-120000-000007-erik-a;b.md",
        "20261117-120000-000007-erik-a\u202eb.md",
    ],
)
def test_real_inbox_file_with_unsafe_characters_is_refused(
    tmp_path: Path, name: str, locale: str
) -> None:
    w = _workspace(tmp_path, [name])
    w["env"]["LC_ALL"] = locale
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 0, r.stdout


def test_pending_name_without_an_inbox_file_is_not_dispatched(tmp_path: Path) -> None:
    ghost = "20261117-120000-000009-erik-Ghost.md"
    w = _workspace(tmp_path, [MSG])
    _exe(
        tmp_path / "gptmail",
        f"printf '1 message(s) awaiting reply:\\n  {ghost}  from erik: Hi\\n'\n",
    )
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 0


def test_non_numeric_attempt_counter_is_not_evaluated(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    attempts = tmp_path / "state" / "attempts"
    attempts.mkdir(parents=True)
    marker = tmp_path / "pwned"
    (attempts / MSG).write_text(f"a[$(touch {marker})0]\n")
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert not marker.exists()
    assert _launch_count(w) == 1


def test_custom_pending_cmd_lists_and_validates_filenames(tmp_path: Path) -> None:
    msg2 = "20261117-120100-000002-erik-Second.md"
    w = _workspace(tmp_path, [MSG, msg2])
    # Default gptmail stub would return both; custom command filters to msg2 only
    # and includes a bad filename that must be ignored.
    w["env"]["AGENT_MSG_PENDING_CMD"] = f"printf '{msg2}\\n../escape.md\\n\\n'"
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 1
    assert f"msg={msg2}" in r.stdout
    assert f"msg={MSG}" not in r.stdout
    assert "ignoring pending row" in r.stdout


def test_custom_pending_cmd_failure_exits_nonzero(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_PENDING_CMD"] = "echo 'boom' >&2; exit 2"
    r = _run(w)
    assert r.returncode == 1
    assert "AGENT_MSG_PENDING_CMD failed" in r.stdout
    assert _launch_count(w) == 0


def test_custom_pending_cmd_that_fails_inside_a_pipeline_is_an_error(
    tmp_path: Path,
) -> None:
    """An empty list would also drop the attempt counters."""
    w = _workspace(tmp_path, [MSG])
    attempts = tmp_path / "state" / "attempts" / MSG
    attempts.parent.mkdir(parents=True)
    attempts.write_text("2\n")
    w["env"]["AGENT_MSG_PENDING_CMD"] = "false | sed p"
    r = _run(w)
    assert r.returncode == 1
    assert "AGENT_MSG_PENDING_CMD failed" in r.stdout
    assert attempts.read_text() == "2\n"


def test_custom_pending_cmd_with_a_grep_that_matches_nothing(tmp_path: Path) -> None:
    """The README's form reads no match as an empty inbox, but a failed listing as an error."""
    w = _workspace(tmp_path, [])
    w["env"]["AGENT_MSG_PENDING_CMD"] = "printf '' | grep prio"
    r = _run(w)
    assert r.returncode == 1
    assert "failed (exit 1; it must exit 0 when nothing is pending)" in r.stdout

    w["env"]["AGENT_MSG_PENDING_CMD"] = "true | { grep prio || [ $? -eq 1 ]; }"
    r = _run(w)
    assert r.returncode == 0, r.stdout
    assert "nothing pending" in r.stdout

    w["env"]["AGENT_MSG_PENDING_CMD"] = "false | { grep prio || [ $? -eq 1 ]; }"
    assert _run(w).returncode == 1


def test_name_listed_twice_uses_up_no_attempt_when_busy(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_PENDING_CMD"] = f"echo {MSG}; echo {MSG}"
    w["env"]["AGENT_MSG_RUN_CMD"] = "exit 75"
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert r.stdout.count("dispatch: msg=") == 1
    assert not (tmp_path / "state" / "attempts" / MSG).exists()


def test_custom_run_cmd_receives_files_and_skips_sysprompt(tmp_path: Path) -> None:
    w = _workspace(tmp_path, [MSG])
    # Break build-system-prompt.sh to prove custom runner does not require it.
    _exe(tmp_path / "ws" / "scripts" / "build-system-prompt.sh", "exit 1\n")
    out_file = tmp_path / "custom-run.out"
    w["env"]["AGENT_MSG_RUN_CMD"] = (
        f'printf "args=%s\\nfiles=%s\\nmodel=%s\\n" "$*" "$AGENT_MSG_FILES" "$AGENT_MSG_MODEL" > "{out_file}"'
    )
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert _launch_count(w) == 0  # default claude stub was not invoked
    text = out_file.read_text()
    assert f"args={MSG}" in text
    assert f"files={MSG}" in text
    assert "model=sonnet" in text
    assert (tmp_path / "state" / "attempts" / MSG).read_text().strip() == "1"


def test_run_cmd_exit_75_busy_restores_attempts_without_backoff(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_RUN_CMD"] = "exit 75"
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert "runner reported busy (exit 75)" in r.stdout
    assert not (tmp_path / "state" / "attempts" / MSG).exists()
    assert not (tmp_path / "state" / "failures").exists()


def test_run_cmd_pipeline_failure_is_not_hidden_by_a_working_tee(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    # `launcher | tee log` as users write it: the launcher is busy (75), tee succeeds.
    log = tmp_path / "session.log"
    w["env"]["AGENT_MSG_RUN_CMD"] = f'(echo launching; exit 75) | tee "{log}"'
    r = _run(w)
    assert r.returncode == 0, r.stderr
    assert "runner reported busy (exit 75)" in r.stdout
    assert not (tmp_path / "state" / "attempts" / MSG).exists()
    assert not (tmp_path / "state" / "failures").exists()


@pytest.mark.parametrize(("launcher_exit", "script_exit"), [(3, 3), (75, 0)])
def test_run_cmd_piped_into_a_log_keeps_the_launchers_exit_code(
    tmp_path: Path, launcher_exit: int, script_exit: int
) -> None:
    """`launcher | tee log` must not read as a session that ran."""
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_RUN_CMD"] = f"(exit {launcher_exit}) | cat"
    r = _run(w)
    assert r.returncode == script_exit, r.stdout
    assert not (tmp_path / "state" / "attempts" / MSG).exists()
    assert (tmp_path / "state" / "failures").exists() == (launcher_exit == 3)


def test_quota_gate_uses_inbox_weekly_threshold_and_can_be_disabled(
    tmp_path: Path,
) -> None:
    w = _workspace(tmp_path, [MSG])
    seen = tmp_path / "seen-threshold.txt"
    gate = tmp_path / "quota-gate.sh"
    gate.write_text(
        f'quota_gate_check() {{ echo "${{QUOTA_GATE_WEEKLY_THRESHOLD:-}}:${{QUOTA_GATE_SESSION_THRESHOLD:-}}" > "{seen}"; return 0; }}\n'
    )
    w["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(gate)
    w["env"]["AGENT_MSG_QUOTA_SESSION_THRESHOLD"] = "0.95"
    r = _run(w)
    assert r.returncode == 0, r.stderr
    # No inbox ceiling and none for the gate: the gate keeps its own default.
    assert seen.read_text().strip() == ":0.95"
    assert _launch_count(w) == 1

    # A ceiling set for the gate itself is kept; the inbox's own one wins over it.
    w["env"]["QUOTA_GATE_WEEKLY_THRESHOLD"] = "0.80"
    assert _run(w).returncode == 0
    assert seen.read_text().strip() == "0.80:0.95"
    w["env"]["AGENT_MSG_QUOTA_WEEKLY_THRESHOLD"] = "0.97"
    assert _run(w).returncode == 0
    assert seen.read_text().strip() == "0.97:0.95"

    # Disabling the quota gate skips sourcing it even when it would block.
    w2 = _workspace(tmp_path / "disabled", [MSG])
    w2["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(
        _quota_gate(tmp_path / "disabled", False)
    )
    w2["env"]["AGENT_MSG_QUOTA_GATE"] = "0"
    r2 = _run(w2)
    assert r2.returncode == 0, r2.stderr
    assert "quota gate disabled" in r2.stdout
    assert _launch_count(w2) == 1


def _lock_is_free(lock: Path) -> bool:
    return subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0


@pytest.mark.parametrize("helper", ["gptmail", "quota-gate", "build-system-prompt"])
def test_background_process_of_a_helper_does_not_keep_the_locks(
    tmp_path: Path, helper: str
) -> None:
    """The quota check can start a tmux server and the context script a fetch."""
    w = _workspace(tmp_path, [MSG])
    w["env"]["AGENT_MSG_SINGLE_LANE"] = "1"
    pid_file = tmp_path / "background.pid"
    leave = f'sleep 60 >/dev/null 2>&1 &\necho $! > "{pid_file}"\n'
    gate = _quota_gate(tmp_path, True)
    w["env"]["AGENT_MSG_QUOTA_GATE_SCRIPT"] = str(gate)
    if helper == "quota-gate":
        gate.write_text(f"quota_gate_check() {{\n{leave}}}\n")
    else:
        path = (
            Path(w["env"]["GPTMAIL_BIN"])
            if helper == "gptmail"
            else w["script"].parents[2] / "build-system-prompt.sh"
        )
        path.write_text(path.read_text() + leave)
    try:
        assert _run(w).returncode == 0
        assert _launch_count(w) == 1
        os.kill(int(pid_file.read_text()), 0)  # still running
        assert _lock_is_free(tmp_path / "slot.lock")
        assert _lock_is_free(w["autonomous_lock"])
    finally:
        # Must not hide the real failure when the step never got this far.
        with contextlib.suppress(FileNotFoundError, ProcessLookupError):
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
