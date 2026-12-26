"""Exercise the PATH values users copy from the systemd instructions."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

README = Path(__file__).resolve().parents[1] / "scripts/runs/autonomous/README.md"


@pytest.mark.parametrize(
    "heading",
    [
        "### 4. Schedule with systemd (Linux)",
        "### Claude Code Binary Not Found (CC backend)",
    ],
)
def test_documented_path_finds_node_and_home_binaries(
    tmp_path: Path, heading: str
) -> None:
    section = README.read_text().split(heading, 1)[1].split("\n### ", 1)[0]
    match = re.search(r'Environment="PATH=([^"\n]+)"', section)
    assert match is not None
    home = tmp_path / "home"
    node_bin = home / ".nvm/versions/node/v22/bin"
    local_bin = home / ".local/bin"
    node_bin.mkdir(parents=True)
    local_bin.mkdir(parents=True)
    binaries = {
        "node": node_bin / "node",
        "claude": local_bin / "claude",
        "uv": local_bin / "uv",
        "gptme": local_bin / "gptme",
    }
    for binary in binaries.values():
        binary.write_text("#!/bin/sh\nexit 0\n")
        binary.chmod(0o755)
    # Substitute the user's node directory and systemd's home specifier. Do not
    # expand shell variables or ~: Environment= does not perform that expansion.
    path = match[1].replace("/path/to/node/bin", str(node_bin))
    path = path.replace("%h", str(home))
    for name, binary in binaries.items():
        result = subprocess.run(
            ["/bin/sh", "-c", 'command -v "$1"', "sh", name],
            env={**os.environ, "HOME": str(home), "PATH": path},
            text=True,
            capture_output=True,
        )
        assert result.returncode == 0, (heading, name, path, result.stderr)
        assert result.stdout.strip() == str(binary)
