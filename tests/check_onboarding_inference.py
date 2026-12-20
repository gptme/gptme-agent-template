"""Run a generated workspace's Claude launcher in the foreground with a local stub."""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def check(workspace: Path, root: Path) -> None:
    util = shutil.which("gptme-util")
    if not util:
        raise SystemExit("Install gptme for the real prompt builder")
    # Use the generated files but no Git configuration, remotes or operator HOME.
    agent = root / "agent"
    shutil.copytree(
        workspace,
        agent,
        symlinks=True,
        ignore=shutil.ignore_patterns(".git", ".venv", "gptme-contrib"),
    )
    contrib = workspace / "gptme-contrib"
    (agent / "gptme-contrib").symlink_to(contrib)
    (root / "gptme-util").symlink_to(util)
    (root / "python3").symlink_to(sys.executable)
    env = {
        "HOME": str(root),
        "PATH": f"{root}:/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "FORCE_SESSION": "1",
        "INVOCATION_ID": "onboarding",
    }
    subprocess.run(
        ["git", "init", "-q", "-b", "master"], env=env, cwd=agent, check=True
    )
    with (agent / "ABOUT.md").open("a") as about:
        about.write("\nONBOARDING_IDENTITY_FIXTURE\n")
    # The launcher prepends workspace/scripts to PATH. Put the stub there so
    # even a developer machine with a real Claude installation stays offline.
    stub = agent / "scripts/claude"
    if stub.is_symlink() or stub.exists():
        raise SystemExit("unexpected workspace Claude executable")
    stub.write_text(
        """#!/bin/bash
set -eu
test "$AGENT_SESSION_TYPE" = autonomous
test "$AGENT_SESSION_ID" = "$GIT_COMMITTER_SESSION_ID"
while [ "$1" != --append-system-prompt-file ]; do shift; done
grep -q ONBOARDING_IDENTITY_FIXTURE "$2"
grep -q '^# Context Summary' "$2"
grep -q '^# Git' "$2"
echo attempt >> "$HOME/attempts"
echo 'Failed to authenticate: this login reached its time limit and cannot be renewed.' >&2
exit 1
"""
    )
    stub.chmod(0o700)
    run = subprocess.run(
        ["bash", "scripts/runs/autonomous/autonomous-run-cc.sh", "--timeout", "15"],
        env=env,
        cwd=agent,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=60,
    )
    if run.returncode != 1 or not (root / "attempts").exists():
        raise SystemExit(
            f"Launcher failed to propagate a login error after context injection (exit {run.returncode})\n"
            f"stdout\n{run.stdout}\nstderr\n{run.stderr}"
        )
    if (root / "attempts").read_text() != "attempt\n":
        raise SystemExit("expected exactly one primary launch")
    if "this login reached its time limit" not in run.stderr:
        raise SystemExit("login expiry lost at launcher boundary")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(sys.argv[1]).resolve(), Path(directory))
    print("Generated agent passed prompt, session identity and expired-login checks")
