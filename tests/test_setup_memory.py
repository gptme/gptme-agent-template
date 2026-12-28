"""Tests for scripts/setup-memory.sh bridge migration."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "setup-memory.sh"


def _run(
    workspace: Path, claude_home: Path, memory_dir: str = "memory"
) -> subprocess.CompletedProcess[str]:
    # MEMORY_DIR is pinned so a caller's own MEMORY_DIR cannot leak into the tests.
    env = {
        **os.environ,
        "WORKSPACE": str(workspace),
        "CLAUDE_HOME": str(claude_home),
        "MEMORY_DIR": memory_dir,
    }
    return subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )


def _bridge(workspace: Path, claude_home: Path) -> Path:
    # Claude Code: every non-alphanumeric path character becomes "-"
    mangled = re.sub(r"[^A-Za-z0-9]", "-", str(workspace))
    return claude_home / "projects" / mangled / "memory"


def test_rerun_does_not_overwrite_parked_backup(tmp_path: Path) -> None:
    """A colliding bridge file is parked; a later run that parks another copy
    of the same file must not overwrite the first parked copy."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    claude_home = tmp_path / ".claude"
    bridge = _bridge(workspace, claude_home)
    bridge.mkdir(parents=True)

    (bridge / "MEMORY.md").write_text("FIRST bridge index\n")
    first = _run(workspace, claude_home)
    assert first.returncode == 1  # collision parked, dir left in place

    # Claude Code keeps writing into the still-real dir.
    (bridge / "MEMORY.md").write_text("SECOND bridge index\n")
    second = _run(workspace, claude_home)
    assert second.returncode == 1

    # Both parked copies stay in the bridge dir until the user resolves them;
    # neither is migrated into the repo.
    assert (bridge / "MEMORY.md.bridge-backup").read_text() == "FIRST bridge index\n"
    assert (bridge / "MEMORY.md.bridge-backup.1").read_text() == "SECOND bridge index\n"
    assert sorted(p.name for p in (workspace / "memory").iterdir()) == ["MEMORY.md"]


def test_bridge_dir_matches_claude_code_mangling_for_underscores(
    tmp_path: Path,
) -> None:
    """Claude Code maps every non-alphanumeric path character to "-" (observed:
    cwd /home/agent/.review-__4m33zb -> project -home-agent--review---4m33zb).
    A workspace path with "_" must get its bridge in that same directory."""
    workspace = tmp_path / "my_agent"
    workspace.mkdir()
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    result = _run(workspace, claude_home)
    assert result.returncode == 0, result.stderr
    expected = _bridge(workspace, claude_home)
    assert expected.is_symlink(), sorted(
        p.name for p in (claude_home / "projects").iterdir()
    )


def test_sibling_workspace_link_is_not_stolen(tmp_path: Path) -> None:
    """my-agent and my_agent mangle to the same project dir. Setting up the
    second must keep the first's live link rather than repoint it."""
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    first = tmp_path / "my-agent"
    second = tmp_path / "my_agent"
    first.mkdir()
    second.mkdir()
    assert _bridge(first, claude_home) == _bridge(second, claude_home)
    assert _run(first, claude_home).returncode == 0

    result = _run(second, claude_home)
    assert result.returncode == 1
    assert str(first / "memory") in result.stderr, result.stderr
    bridge = _bridge(first, claude_home)
    assert bridge.resolve() == (first / "memory").resolve()


def test_sibling_link_routed_through_this_workspace_is_not_stolen(
    tmp_path: Path,
) -> None:
    """A sibling's live link may route through a path inside this workspace and
    on to another disk. Only the link's first target decides ownership, so the
    later in-workspace hop must not be mistaken for this workspace's own link."""
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    first = tmp_path / "my-agent"
    second = tmp_path / "my_agent"
    other_disk = tmp_path / "other-disk" / "claude-memory"
    other_disk.mkdir(parents=True)
    (first / "knowledge").mkdir(parents=True)
    (second / "knowledge").mkdir(parents=True)
    (second / "knowledge" / "claude-memory").symlink_to(other_disk)
    (first / "knowledge" / "claude-memory").symlink_to(
        second / "knowledge" / "claude-memory"
    )
    bridge = _bridge(first, claude_home)
    bridge.parent.mkdir(parents=True)
    bridge.symlink_to(first / "knowledge" / "claude-memory")

    result = _run(second, claude_home)

    assert result.returncode == 1, result.stdout
    assert str(other_disk) in result.stderr, result.stderr
    assert bridge.resolve() == other_disk.resolve()


def test_dangling_link_is_repointed(tmp_path: Path) -> None:
    """A link left behind by a moved/deleted workspace is safe to repoint."""
    claude_home = tmp_path / ".claude"
    workspace = tmp_path / "ws"
    workspace.mkdir()
    bridge = _bridge(workspace, claude_home)
    bridge.parent.mkdir(parents=True)
    bridge.symlink_to(tmp_path / "gone" / "memory")

    result = _run(workspace, claude_home)
    assert result.returncode == 0, result.stderr
    assert bridge.resolve() == (workspace / "memory").resolve()


def test_date_stamped_user_file_is_migrated(tmp_path: Path) -> None:
    """Only the script's own NAME.bridge-backup[.N] names stay parked; a user
    file that merely contains ".bridge-backup." is migrated like any other."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    claude_home = tmp_path / ".claude"
    bridge = _bridge(workspace, claude_home)
    bridge.mkdir(parents=True)
    name = "notes.bridge-backup.2026-11-24.md"
    (bridge / name).write_text("user notes\n")

    result = _run(workspace, claude_home)
    assert result.returncode == 0, result.stderr
    assert (workspace / "memory" / name).read_text() == "user notes\n"
    assert bridge.is_symlink()
    assert bridge.resolve() == (workspace / "memory").resolve()


def test_own_memory_link_to_other_disk_is_repointed(tmp_path: Path) -> None:
    """The bridge points at a memory dir inside this workspace that is itself a
    symlink to another disk. It resolves outside the workspace but is still
    this workspace's link, so changing MEMORY_DIR repoints it instead of
    reporting a sibling-workspace collision."""
    claude_home = tmp_path / ".claude"
    workspace = tmp_path / "ws"
    other_disk = tmp_path / "other-disk" / "claude-memory"
    other_disk.mkdir(parents=True)
    (workspace / "knowledge").mkdir(parents=True)
    (workspace / "knowledge" / "claude-memory").symlink_to(other_disk)
    bridge = _bridge(workspace, claude_home)
    bridge.parent.mkdir(parents=True)
    bridge.symlink_to(workspace / "knowledge" / "claude-memory")

    result = _run(workspace, claude_home, memory_dir="memory")
    assert result.returncode == 0, result.stderr
    assert bridge.resolve() == (workspace / "memory").resolve()


@pytest.mark.parametrize("locale", ["C", "C.UTF-8", "en_US.UTF-8"])
def test_bridge_dir_for_non_ascii_path(tmp_path: Path, locale: str) -> None:
    """Claude Code replaces each UTF-16 code unit, whatever the locale (observed:
    "Zoë-🤖_x" -> "Zo-----x", so one dash for "ë" and two for the emoji)."""
    workspace = tmp_path / "Zoë-🤖_x"
    workspace.mkdir()
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        env={
            **os.environ,
            "LC_ALL": locale,
            "WORKSPACE": str(workspace),
            "CLAUDE_HOME": str(claude_home),
            "MEMORY_DIR": "memory",
        },
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    parent = re.sub(r"[^A-Za-z0-9]", "-", str(tmp_path))
    assert [p.name for p in (claude_home / "projects").iterdir()] == [
        f"{parent}-Zo-----x"
    ]


def test_symlinked_workspace_path_uses_the_physical_path(tmp_path: Path) -> None:
    """Claude Code names the project dir after the resolved path."""
    workspace = tmp_path / "real"
    workspace.mkdir()
    link = tmp_path / "link"
    link.symlink_to(workspace)
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    result = _run(link, claude_home)
    assert result.returncode == 0, result.stderr
    assert _bridge(workspace, claude_home).is_symlink()
    assert not _bridge(link, claude_home).exists()


def test_default_workspace_is_the_scripts_own(tmp_path: Path) -> None:
    """Run by path from another project, the script must not touch that project."""
    agent, other = tmp_path / "agent", tmp_path / "other"
    (agent / "scripts").mkdir(parents=True)
    other.mkdir()
    script = shutil.copy2(SCRIPT, agent / "scripts")
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    env = {k: v for k, v in os.environ.items() if k not in ("WORKSPACE", "MEMORY_DIR")}
    result = subprocess.run(
        ["bash", str(script)],
        cwd=other,
        capture_output=True,
        text=True,
        env={**env, "CLAUDE_HOME": str(claude_home)},
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert not (other / "memory").exists()
    assert _bridge(agent, claude_home).resolve() == (agent / "memory").resolve()


@pytest.mark.parametrize("args", [[], ["--check"]])
def test_host_without_claude_code_needs_no_python(
    tmp_path: Path, args: list[str]
) -> None:
    """No ~/.claude: a no-op, even where python3 is missing."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name in ("bash", "dirname", "mkdir", "cat"):
        exe = shutil.which(name)
        assert exe
        (bindir / name).symlink_to(exe)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    result = subprocess.run(
        ["bash", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        env={
            "PATH": str(bindir),
            "HOME": str(tmp_path),
            "WORKSPACE": str(workspace),
        },
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "pure-gptme host" in result.stdout


def test_missing_workspace_is_named_and_not_created(tmp_path: Path) -> None:
    claude_home = tmp_path / ".claude"
    claude_home.mkdir()
    workspace = tmp_path / "typo"
    result = _run(workspace, claude_home)
    assert result.returncode == 1
    assert result.stderr == (
        f"setup-memory: WORKSPACE is not a directory: {workspace}\n"
    )
    assert not workspace.exists()
    shown = subprocess.run(
        ["bash", str(SCRIPT), "--help"],
        capture_output=True,
        text=True,
        env={**os.environ, "WORKSPACE": str(workspace)},
        timeout=60,
        check=False,
    )
    assert shown.returncode == 0, shown.stderr
    assert "--check" in shown.stdout
