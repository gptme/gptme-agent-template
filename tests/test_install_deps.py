"""Tests for the python3 version gate in scripts/install-deps.sh.

A fake `python3` earlier on PATH reports a chosen version, so the script's real
version check runs without needing an old interpreter installed.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "install-deps.sh"


def _run_with_python(
    tmp_path: Path, version: tuple[int, int, int]
) -> subprocess.CompletedProcess[str]:
    """Run install-deps.sh with a stub python3 that reports `version`."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "python3"
    # `--version` prints the version; `-c CODE` runs CODE under the real
    # interpreter with sys.version_info patched to the stub's version.
    fake.write_text(
        "#!/usr/bin/env bash\n"
        f'if [[ "$1" == "--version" ]]; then echo "Python {version[0]}.{version[1]}.{version[2]}"; exit 0; fi\n'
        f'exec "{sys.executable}" -I -c "import sys; sys.version_info = {version!r}; exec(sys.argv[1])" "${{@:2}}"\n'
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    # Isolate HOME/CLAUDE_HOME/WORKSPACE: the script ends by running
    # setup-memory.sh, which must never see (or relocate) the developer's real
    # Claude Code memory directory.
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "NO_COLOR": "1",
        "HOME": str(home),
        "CLAUDE_HOME": str(home / ".claude"),
        "WORKSPACE": str(tmp_path / "workspace"),
    }
    return subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )


@pytest.mark.parametrize("version", [(3, 10, 12), (3, 11, 4)])
def test_too_old_python_is_flagged(
    tmp_path: Path, version: tuple[int, int, int]
) -> None:
    result = _run_with_python(tmp_path, version)
    assert "too old" in result.stdout
    assert "python3>=3.11.5" in result.stdout
    assert result.returncode != 0


@pytest.mark.parametrize("version", [(3, 11, 5), (3, 12, 0)])
def test_new_enough_python_not_flagged(
    tmp_path: Path, version: tuple[int, int, int]
) -> None:
    result = _run_with_python(tmp_path, version)
    assert "too old" not in result.stdout
    assert "python3>=3.11.5" not in result.stdout


def _path_without(tmp_path: Path, missing: set[str]) -> str:
    """A PATH dir shadowing every executable on PATH except the `missing` names."""
    shadow = tmp_path / "shadow-bin"
    shadow.mkdir()
    for entry in os.environ["PATH"].split(os.pathsep):
        d = Path(entry)
        if not d.is_dir():
            continue
        for exe in d.iterdir():
            if exe.name in missing or (shadow / exe.name).exists():
                continue
            if exe.is_file() and os.access(exe, os.X_OK):
                (shadow / exe.name).symlink_to(exe)
    return str(shadow)


def test_missing_recommended_tool_does_not_abort(tmp_path: Path) -> None:
    """A missing *recommended* tool is reported, not fatal: the run still
    reaches the later checks and the summary (set -e used to exit at it)."""
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "PATH": _path_without(tmp_path, {"tree"}),
        "NO_COLOR": "1",
        "HOME": str(home),
        "CLAUDE_HOME": str(home / ".claude"),
        "WORKSPACE": str(tmp_path / "workspace"),
    }
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert "tree: not found" in result.stdout
    assert "Memory bridge:" in result.stdout, result.stdout
    assert "Missing" in result.stdout and "tree" in result.stdout.split("Missing")[-1]


def _run_in_repository(tmp_path: Path, remote: str | None) -> str:
    """Run install-deps.sh in an agent on the branch "main" and return its output."""
    scripts = tmp_path / "agent" / "scripts"
    shutil.copytree(SCRIPT.parent / "lib", scripts / "lib")
    for name in ("install-deps.sh", "setup-memory.sh"):
        shutil.copy2(SCRIPT.parent / name, scripts / name)
    script = scripts / "install-deps.sh"
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "CLAUDE_HOME": str(home / ".claude")}
    env.pop("MEMORY_DIR", None)
    env["WORKSPACE"] = str(scripts.parent)
    env.update(GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1")
    identity = ["-c", "user.name=T", "-c", "user.email=t@example.com"]
    commands = [["init", "-q", "-b", "main"], ["add", "."]]
    commands.append([*identity, "commit", "-q", "-m", "init"])
    if remote:
        commands.append(["remote", "add", "origin", remote])
    for command in commands:
        subprocess.run(["git", *command], cwd=script.parents[1], env=env, check=True)
    result = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, timeout=120
    )
    return result.stdout + result.stderr


def test_push_that_works_is_reported_and_sends_nothing(tmp_path: Path) -> None:
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    output = _run_in_repository(tmp_path, str(remote))
    assert "scheduled runs can push" in output
    assert "ready to fork" not in output
    assert not list((remote / "refs" / "heads").iterdir())


def test_push_that_fails_is_reported_as_missing(tmp_path: Path) -> None:
    output = _run_in_repository(tmp_path, str(tmp_path / "gone.git"))
    assert "could not push main to origin" in output
    assert re.search(r"Missing \d+ dependencies:.*a working git push", output)


def test_no_remote_is_said_and_is_not_a_missing_dependency(tmp_path: Path) -> None:
    output = _run_in_repository(tmp_path, None)
    assert "no remote: what the agent writes stays on this machine" in output
    assert "a working git push" not in output
