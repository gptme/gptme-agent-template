#!/usr/bin/env python3
"""Post-session hook: record session metrics to gptme-sessions.

Claude Code hook with two registrations, so that each session gets one record:
`SessionEnd --only-interactive` and `Stop --unless-interactive`. `Stop` fires after
every answer, which gave an interactive session one record per turn. A scheduled
run has one turn and keeps `Stop`. Without a flag every event is recorded.
The gptme runner (autonomous-run.sh) also pipes it a synthesized Stop payload
with `"harness": "gptme"`, since gptme has no equivalent hook.
Reads `transcript_path` from the hook input, runs `post_session()` to extract
productivity metrics, and appends a session record to `state/sessions/`.

Without records there is no noop rate, no outcome tracking, no bandit input,
and no way to answer "is this agent still alive?". This hook is what makes an
agent forked from the template observable by default.

Portability (shared-core tiers):
  Tier 0 — always safe. Any failure (no gptme-sessions, no transcript, import
  error) logs to `logs/post-session.log` and exits 0. A recording failure must
  never break the session itself.
  Tier 1 — records when possible. It finds `gptme_sessions` in three ways, in
  order: (1) the invoking Python already has it; (2) the vendored copy under
  `gptme-contrib/packages/gptme-sessions/src`; (3) a `uv tool install`ed
  gptme-sessions, by re-exec'ing into that tool's interpreter.

Environment (all optional):
  GPTME_SESSIONS_DIR        Where records are written. Defaults to
                            `<workspace>/state/sessions`. The autonomous
                            runners export this so bare `gptme-sessions` CLI
                            calls resolve to the same store.
  AGENT_SESSION_TYPE        Tag records by source: "interactive" (default),
                            "autonomous", "monitoring", "email".
  AGENT_RECOMMENDED_CATEGORY  Category the session was launched for (bandit input).
  START_COMMIT              HEAD before the session (set by the run script);
                            end_commit is resolved from HEAD when the session stops.
  AGENT_JOURNAL_PATH        Journal file this session owns, so the record points at
                            the write-up instead of leaving it to be guessed later.
  AGENT_SESSION_LABEL       Short human-facing label for the session (e.g. "4f21").
  AGENT_PARENT_SESSION_ID / AGENT_DISPATCH_KIND / AGENT_DISPATCH_ID /
  AGENT_DISPATCH_CAUSE      Lineage, read by `post_session` itself — the runners
                            export them; this hook does not need to forward them.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[2]  # .claude/hooks/ → workspace root
SESSIONS_DIR = Path(
    os.environ.get("GPTME_SESSIONS_DIR") or (WORKSPACE / "state" / "sessions")
)
LOG_FILE = WORKSPACE / "logs" / "post-session.log"
CONTRIB_SRC = WORKSPACE / "gptme-contrib" / "packages" / "gptme-sessions" / "src"

# Guard against an infinite re-exec loop when hunting for a usable interpreter.
_REEXEC_GUARD = "_POST_SESSION_REEXEC"


def log(msg: str) -> None:
    """Append to the post-session log (non-fatal)."""
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        import datetime

        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        with open(LOG_FILE, "a") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _find_uv_tool_python() -> Path | None:
    """Locate a `uv tool install`ed gptme-sessions interpreter, if present.

    uv installs tool venvs under $XDG_DATA_HOME/uv/tools (or ~/.local/share/uv/tools).
    Returns the tool's python, or None.
    """
    xdg = os.environ.get("XDG_DATA_HOME")
    roots = [Path(xdg) / "uv" / "tools"] if xdg else []
    roots.append(Path.home() / ".local" / "share" / "uv" / "tools")
    for root in roots:
        py = root / "gptme-sessions" / "bin" / "python3"
        if py.is_file():
            return py
    return None


def _import_sessions():
    """Return (SessionStore, post_session), or (None, None) if unavailable.

    Tries the invoking interpreter, then the vendored contrib src. If neither
    works and a `uv tool` install exists, re-exec into it (once).
    """
    try:
        from gptme_sessions import SessionStore, post_session

        return SessionStore, post_session
    except ImportError:
        pass

    if CONTRIB_SRC.is_dir():
        sys.path.insert(0, str(CONTRIB_SRC))
        try:
            from gptme_sessions import SessionStore, post_session

            return SessionStore, post_session
        except ImportError:
            sys.path.pop(0)

    # Last resort: re-exec into a uv-tool-installed gptme-sessions interpreter.
    if not os.environ.get(_REEXEC_GUARD):
        tool_py = _find_uv_tool_python()
        if tool_py:
            os.environ[_REEXEC_GUARD] = "1"
            log(f"re-exec into uv tool python: {tool_py}")
            os.execv(
                str(tool_py), [str(tool_py), __file__, *sys.argv[1:]]
            )  # never returns

    return None, None


def main() -> None:
    try:
        # Check env var first so a re-exec (uv-tool fallback) can recover the
        # payload after stdin is exhausted by the original process.
        raw = os.environ.get("_POST_SESSION_HOOK_INPUT") or sys.stdin.read()
        hook_input = json.loads(raw)
        # Persist for any re-exec that follows.
        os.environ["_POST_SESSION_HOOK_INPUT"] = raw
    except Exception:
        sys.exit(0)

    event = hook_input.get("hook_event_name", "")
    if event not in ("Stop", "StopSession", "SessionEnd"):
        sys.exit(0)

    session_type = os.environ.get("AGENT_SESSION_TYPE") or "interactive"
    skip = (
        "--unless-interactive"
        if session_type == "interactive"
        else "--only-interactive"
    )
    if skip in sys.argv[1:]:
        sys.exit(0)

    transcript_path = hook_input.get("transcript_path", "")
    session_id = hook_input.get("session_id", "unknown")
    model = hook_input.get("model", "unknown")
    # Claude Code's Stop payload has no harness field. The gptme runner, which
    # has no Stop hook, feeds this script a synthesized payload naming its own.
    harness = hook_input.get("harness") or "claude-code"

    if not transcript_path or not Path(transcript_path).is_file():
        log(f"no transcript at {transcript_path!r}, skipping")
        sys.exit(0)

    recommended_category = os.environ.get("AGENT_RECOMMENDED_CATEGORY") or None
    journal_path = os.environ.get("AGENT_JOURNAL_PATH") or None
    session_label = os.environ.get("AGENT_SESSION_LABEL") or None

    # Commit tracking: START_COMMIT is set by the run script before the session;
    # end_commit is the current HEAD when the session stops.
    start_commit = os.environ.get("START_COMMIT") or None
    try:
        import subprocess

        end_commit = (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=str(WORKSPACE),
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
            or None
        )
    except Exception:
        end_commit = None

    SessionStore, post_session = _import_sessions()
    if post_session is None or SessionStore is None:
        log(
            "gptme_sessions unavailable — no session record written. "
            "Install with: uv tool install ./gptme-contrib/packages/gptme-sessions"
        )
        sys.exit(0)

    try:
        store = SessionStore(SESSIONS_DIR)

        # The store only appends: a second event for a session is a second record.
        kwargs = dict(
            store=store,
            harness=harness,
            model=model,
            run_type=session_type,
            trajectory_path=Path(transcript_path),
            recommended_category=recommended_category,
            session_id=session_id,
            start_commit=start_commit,
            end_commit=end_commit,
            journal_path=journal_path,
            session_label=session_label,
        )
        # The pinned gptme-sessions may predate a kwarg (the submodule pin and the
        # uv-tool install can both lag). Drop what this build cannot accept rather
        # than losing the whole record to a TypeError.
        import inspect

        accepted = inspect.signature(post_session).parameters
        dropped = sorted(k for k in kwargs if k not in accepted)
        if dropped:
            log(f"gptme_sessions too old for: {', '.join(dropped)} — omitting")
            kwargs = {k: v for k, v in kwargs.items() if k in accepted}

        result = post_session(**kwargs)
        log(
            f"appended session {session_id[:8]}: "
            f"outcome={result.record.outcome} "
            f"duration={result.record.duration_seconds}s "
            f"deliverables={len(result.record.deliverables or [])} "
            f"run_type={session_type!r}"
        )
    except Exception as e:
        log(f"post_session exception: {e}")
        import traceback

        log(traceback.format_exc())

    sys.exit(0)


if __name__ == "__main__":
    main()
