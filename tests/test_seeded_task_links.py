"""The setup task fork.sh seeds into tasks/ must reach the agent with working links.

tasks/templates/initial-agent-setup.md links ../../docs/first-task-walkthrough.md,
which is right for the template location but points outside the workspace once
fork.sh copies the file one level up to tasks/.
"""

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
LINK = re.compile(r"\]\((?!https?://|#|mailto:)([^)#\s]+)")
CONTRIB_URL = "https://github.com/gptme/gptme-contrib.git"


def _local_contrib(path: Path, env: dict[str, str]) -> Path:
    """A one-commit stand-in for gptme-contrib, so the test needs no network."""
    subprocess.run(["git", "init", "-q", str(path)], check=True, env=env)
    (path / "README.md").write_text("stand-in\n")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, env=env)
    subprocess.run(
        ["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True, env=env
    )
    return path


def test_seeded_setup_task_is_injected_and_links_resolve(tmp_path: Path) -> None:
    target = tmp_path / "agent"
    home = tmp_path / "home"
    home.mkdir()
    # fork.sh runs prek (preferred over pre-commit) when present, which downloads
    # hooks on a cold cache. A no-op stub keeps the test offline.
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "prek").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "prek").chmod(0o755)
    env = {
        **os.environ,
        "HOME": str(home),
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    contrib = _local_contrib(tmp_path / "gptme-contrib", env)
    # fork.sh clones gptme-contrib from GitHub; point that URL at the stand-in.
    env.update(
        {
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": f"url.{contrib.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": CONTRIB_URL,
            "GIT_CONFIG_KEY_1": "protocol.file.allow",
            "GIT_CONFIG_VALUE_1": "always",
        }
    )
    result = subprocess.run(
        [
            str(REPO / "scripts" / "fork.sh"),
            "--minimal",
            "--no-dotfiles",
            str(target),
            "Testy",
        ],
        cwd=REPO,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, (
        f"fork.sh failed (exit {result.returncode})\n"
        f"{result.stdout[-2000:]}\n{result.stderr[-2000:]}"
    )
    seeded = target / "tasks" / "initial-agent-setup.md"
    assert seeded.is_file(), "fork.sh did not seed tasks/initial-agent-setup.md"

    links = LINK.findall(seeded.read_text())
    assert any("first-task-walkthrough.md" in link for link in links)
    broken = [link for link in links if not (seeded.parent / link).resolve().exists()]
    assert broken == [], f"broken links in seeded setup task: {broken}"

    # A host that skips context_cmd still has to learn about the setup interview.
    config = (target / "gptme.toml").read_text()
    assert re.search(
        r'^\[prompt\]\nfiles = \[\n  "tasks/initial-agent-setup\.md",', config, re.M
    ), config[:400]
    assert config.count("initial-agent-setup.md") == 1
    committed = subprocess.run(
        ["git", "-C", str(target), "show", "HEAD:gptme.toml"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert committed == config
