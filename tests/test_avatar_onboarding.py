"""The documented avatar must be stageable in a freshly forked workspace."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from test_fork_relative_target import _fork, _fork_env, _git

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = (
    ROOT / "gptme-contrib/scripts/precommit/validators/validate_root_structure_yaml.py"
)


@pytest.mark.parametrize("extension", ["jpg", "png"])
def test_fork_allows_avatar_but_rejects_unknown_roots(
    tmp_path: Path, extension: str
) -> None:
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work/rover"
    assets = target / "assets"
    assets.mkdir()
    avatar = f"assets/avatar.{extension}"
    (target / avatar).write_bytes(b"avatar fixture\n")
    # No force-add: the documented assets exception must override image ignores.
    _git("add", avatar, cwd=target, env=env)
    assert avatar in _git("ls-files", cwd=target, env=env).splitlines()
    command = [
        sys.executable,
        str(VALIDATOR),
        "--config",
        ".github/root-structure-allowlist.yaml",
    ]
    result = subprocess.run(
        command, cwd=target, env=env, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stdout + result.stderr

    unknown = target / "unexpected-root"
    unknown.mkdir()
    (unknown / "probe.txt").write_text("not allowed\n")
    _git("add", "unexpected-root/probe.txt", cwd=target, env=env)
    result = subprocess.run(
        command, cwd=target, env=env, capture_output=True, text=True
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "unexpected-root" in result.stdout
