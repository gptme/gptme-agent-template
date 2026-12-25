"""scripts/update-from-template.sh: an agent made from one template revision
takes a later one in a single commit, keeps its owner's changes, and
`git revert` brings the old state back.

The template is a clone of this checkout's HEAD, with one more commit standing
in for later repairs; gptme-contrib is the offline stub of the fork tests.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from test_fork_relative_target import _fork_env, _git

TEMPLATE = Path(__file__).resolve().parents[1]
RUNNER = "scripts/runs/autonomous/autonomous-run.sh"
HEADER = "# Autonomous operation runner template for gptme agents"
CHANGELOG_ENTRY = """## 2099-01-01 - Runner: a repair that needs a hand

- **Action:** recommended
- **Source:** #999
- **Do:** Restart the timer.

"""


def _replace(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1))


def _setup(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """A template clone, an agent forked from it, then a template repair."""
    env = _fork_env(tmp_path)
    tpl = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(tpl), cwd=tmp_path, env=env)
    agent = tmp_path / "work" / "rover"
    agent.parent.mkdir()
    fork = subprocess.run(
        ["bash", str(tpl / "scripts/fork.sh"), str(agent), "Rover"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert fork.returncode == 0, fork.stdout + fork.stderr
    origin = (agent / ".template-origin").read_text()
    assert f"revision={_git('rev-parse', 'HEAD', cwd=tpl, env=env).strip()}" in origin
    assert "name=Rover" in origin
    assert "url=" not in origin  # check-names refuses the template's name in a fork

    # The owner's two changes
    with (agent / "ABOUT.md").open("a") as f:
        f.write("\nRover likes compilers.\n")
    _replace(agent / RUNNER, "SCRIPT_TIMEOUT=3000", "SCRIPT_TIMEOUT=1800")
    _git("commit", "-qam", "my changes", cwd=agent, env=env)

    # The template's repair: other lines of the same runner, a new script and
    # a change list entry
    _replace(tpl / RUNNER, HEADER, HEADER + "\n# repaired")
    (tpl / "scripts/new-helper.sh").write_text("#!/bin/sh\necho gptme-agent\n")
    _replace(tpl / "CHANGELOG.md", "## Entries\n\n", "## Entries\n\n" + CHANGELOG_ENTRY)
    _git("add", "-A", cwd=tpl, env=env)
    _git("commit", "-qm", "repair", cwd=tpl, env=env)
    return env, tpl, agent


def _update(
    agent: Path, tpl: Path, env: dict[str, str]
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/update-from-template.sh", "--template", str(tpl)],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )


def test_update_is_one_commit_that_keeps_owner_changes(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    before = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env).strip()

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out

    runner = (agent / RUNNER).read_text()
    assert "SCRIPT_TIMEOUT=1800" in runner, out  # the owner's line
    assert "# repaired" in runner, out  # the template's line
    assert 'AGENT_NAME="Rover"' in runner
    assert (agent / "ABOUT.md").read_text().endswith("Rover likes compilers.\n")
    # Added, and renamed like everything fork.sh copies
    assert (agent / "scripts/new-helper.sh").read_text() == "#!/bin/sh\necho Rover\n"
    assert "Restart the timer." in out
    new_rev = _git("rev-parse", "HEAD", cwd=tpl, env=env).strip()
    assert f"revision={new_rev}" in (agent / ".template-origin").read_text()
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""
    assert _git("rev-list", "--count", "HEAD", cwd=agent, env=env).strip() == "3"

    _git("revert", "--no-edit", "HEAD", cwd=agent, env=env)
    assert _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env).strip() == before

    # Already current: nothing to do
    _git("reset", "-q", "--hard", "HEAD~1", cwd=agent, env=env)
    again = _update(agent, tpl, env)
    assert again.returncode == 0 and "Already at template revision" in again.stdout


def test_overlapping_change_is_marked_not_overwritten(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    _replace(agent / RUNNER, HEADER, "# my own runner")
    # A file of the owner's own where the template adds one: it stays
    (agent / "scripts/new-helper.sh").write_text("mine\n")
    _git("add", "scripts/new-helper.sh", cwd=agent, env=env)
    _git("commit", "-qam", "my overlapping change", cwd=agent, env=env)
    head = _git("rev-parse", "HEAD", cwd=agent, env=env).strip()

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 2, out
    assert RUNNER in out
    runner = (agent / RUNNER).read_text()
    assert "<<<<<<< yours\n# my own runner\n" in runner, runner
    assert "SCRIPT_TIMEOUT=1800" in runner
    # Nothing committed; everything else is staged for the commit to come
    assert _git("rev-parse", "HEAD", cwd=agent, env=env).strip() == head
    status = _git("status", "--porcelain", cwd=agent, env=env)
    assert "M  .template-origin" in status, status
    assert (agent / "scripts/new-helper.sh").read_text() == "mine\n"
    assert "scripts/new-helper.sh (the template added it; you already have" in out


def test_refuses_a_dirty_checkout_and_asks_older_agents(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    (agent / "ABOUT.md").write_text("wip\n")
    dirty = _update(agent, tpl, env)
    assert dirty.returncode == 1 and "commit or stash" in dirty.stderr
    _git("checkout", "--", "ABOUT.md", cwd=agent, env=env)

    # An agent from before .template-origin, run without a terminal
    _git("rm", "-q", ".template-origin", cwd=agent, env=env)
    _git("commit", "-qm", "no record", cwd=agent, env=env)
    old = _update(agent, tpl, env)
    assert old.returncode == 1, old.stdout + old.stderr
    assert "pass --from" in old.stderr
