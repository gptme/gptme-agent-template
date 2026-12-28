"""The systemd examples, search.sh and check-symlinks.py."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[1]
UNITS = TEMPLATE / "dotfiles/.config/systemd/user"
RUNS = ("agent-autonomous", "agent-autonomous-cc", "agent-commit-memory")


def _settings(name: str) -> list[str]:
    lines = (UNITS / f"{name}.example").read_text().splitlines()
    return [line for line in lines if line and not line.startswith("#")]


@pytest.mark.parametrize("timer", sorted(UNITS.glob("*.timer.example")))
def test_timer_names_its_service_and_does_not_start_it(timer: Path) -> None:
    settings = _settings(timer.name.removesuffix(".example"))
    service = timer.name.replace(".timer.example", ".service")
    assert f"Unit={service}" in settings
    # Requires= starts a run together with the timer, and stopping the run
    # would stop the timer.
    assert not [s for s in settings if s.startswith(("Requires=", "BindsTo="))]


@pytest.mark.parametrize("name", RUNS)
def test_runs_are_limited_and_only_start_on_schedule(name: str) -> None:
    settings = _settings(f"{name}.service")
    # TimeoutStartSec only covers the whole run of a oneshot service.
    assert "Type=oneshot" in settings
    assert not [s for s in settings if s.startswith("Restart=")]
    # Enabled, it would run at login and hold up default.target until it ends.
    assert "[Install]" not in settings


@pytest.mark.skipif(not shutil.which("systemd-analyze"), reason="needs systemd")
def test_timer_works_with_only_the_claude_code_service(tmp_path: Path) -> None:
    service = (UNITS / "agent-autonomous-cc.service.example").read_text()
    service = service.replace(
        "/path/to/your/workspace/scripts/runs/autonomous/autonomous-run-cc.sh",
        "/bin/true",
    ).replace("/path/to/your/workspace", "/tmp")
    (tmp_path / "agent-autonomous-cc.service").write_text(service)
    timer = tmp_path / "agent-autonomous.timer"
    timer.write_text(
        (UNITS / "agent-autonomous.timer.example")
        .read_text()
        .replace("Unit=agent-autonomous.service", "Unit=agent-autonomous-cc.service")
    )
    result = subprocess.run(
        ["systemd-analyze", "--user", "verify", str(timer)],
        capture_output=True,
        text=True,
    )
    if "Failed to initialize manager" in result.stderr:
        pytest.skip("no systemd user directories here")
    assert "agent-autonomous" not in result.stderr
    assert result.returncode == 0, result.stderr


def test_search_accepts_a_query_that_starts_with_a_dash(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "notes.md").write_text("first\nuse --mode=forked here\n")
    subprocess.run(["git", "add", "notes.md"], cwd=tmp_path, check=True)
    result = subprocess.run(
        ["bash", str(TEMPLATE / "scripts/search.sh"), "--mode=forked"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert result.stderr == ""
    assert "```notes.md:2\nuse --mode=forked here\n```" in result.stdout


def test_check_symlinks_reports_an_empty_submodule(tmp_path: Path) -> None:
    (tmp_path / "gptme-contrib").mkdir()
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/tool.sh").write_text("echo hi\n")
    result = subprocess.run(
        [sys.executable, str(TEMPLATE / "scripts/check-symlinks.py"), str(tmp_path)],
        capture_output=True,
        text=True,
    )
    assert "git submodule update --init gptme-contrib" in result.stderr
    assert "No contrib overlap" not in result.stdout
