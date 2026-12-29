"""Each session gets one record: the hook is registered for two events."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

CLAUDE = Path(__file__).resolve().parents[1] / ".claude"
# Stands in for gptme_sessions: like the real store, it only appends.
STUB = """
class SessionStore:
    def __init__(self, path):
        self.path = path


# The hook only passes arguments that are named here.
def post_session(store, run_type):
    store.path.mkdir(parents=True, exist_ok=True)
    with open(store.path / "records", "a") as f:
        f.write(run_type + "\\n")
"""


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "agent"
    (root / ".claude/hooks").mkdir(parents=True)
    for name in ("post-session.py", "run-hook.sh"):
        shutil.copy2(CLAUDE / "hooks" / name, root / ".claude/hooks" / name)
    package = root / "gptme-contrib/packages/gptme-sessions/src/gptme_sessions"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text(STUB)
    (root / "transcript.jsonl").write_text("{}\n")
    return root


def _run(workspace: Path, command: str, event: str, session_type: str | None) -> None:
    env = {
        **os.environ,
        "CLAUDE_PROJECT_DIR": str(workspace),
        "GPTME_SESSIONS_DIR": str(workspace / "sessions"),
        # The stub must win over an installed gptme_sessions.
        "PYTHONPATH": str(workspace / "gptme-contrib/packages/gptme-sessions/src"),
    }
    env.pop("AGENT_SESSION_TYPE", None)
    if session_type:
        env["AGENT_SESSION_TYPE"] = session_type
    payload = {
        "hook_event_name": event,
        "session_id": "s1",
        "transcript_path": str(workspace / "transcript.jsonl"),
    }
    subprocess.run(
        command, shell=True, input=json.dumps(payload), text=True, env=env, check=True
    )


@pytest.mark.parametrize("session_type", [None, "autonomous"])
def test_one_record_per_session(workspace: Path, session_type: str | None) -> None:
    hooks = json.loads((CLAUDE / "settings.json").read_text())["hooks"]
    # What Claude Code sends: Stop after each answer, SessionEnd at the end.
    turns = 1 if session_type else 3
    for event in ["Stop"] * turns + ["SessionEnd"]:
        for group in hooks.get(event, []):
            for hook in group["hooks"]:
                _run(workspace, hook["command"], event, session_type)
    records = (workspace / "sessions/records").read_text().split()
    assert records == [session_type or "interactive"]


def test_old_settings_and_the_gptme_runner_still_record(workspace: Path) -> None:
    """Both call the hook without a flag."""
    hook = f"python3 '{workspace}/.claude/hooks/post-session.py'"
    _run(workspace, hook, "Stop", None)
    _run(workspace, hook, "Stop", "autonomous")
    records = (workspace / "sessions/records").read_text().split()
    assert records == ["interactive", "autonomous"]
