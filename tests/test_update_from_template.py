"""scripts/update-from-template.sh: an agent made from one template revision
takes a later one in a single commit, keeps its owner's changes, and
`git revert` brings the old state back.

The template is a clone of this checkout's HEAD plus the two scripts as they are
on disk, with one more commit standing in for later repairs; gptme-contrib is the offline stub of the fork tests.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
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
    # A clone has only what is committed; test the scripts as they are on disk.
    for script in ("scripts/fork.sh", "scripts/update-from-template.sh"):
        shutil.copy(TEMPLATE / script, tpl / script)
    _git("commit", "-q", "--allow-empty", "-am", "on disk", cwd=tpl, env=env)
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
    agent: Path, tpl: Path | str, env: dict[str, str]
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
    # A file of the owner's own where the template adds one: an add/add conflict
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
    assert "<<<<<<< yours\nmine\n" in (agent / "scripts/new-helper.sh").read_text()
    assert "scripts/new-helper.sh" in out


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


def test_an_agent_made_from_a_copy_of_the_template_is_told_what_to_pass(
    tmp_path: Path,
) -> None:
    """GitHub's "Use this template" starts a history the template does not have."""
    env, tpl, agent = _setup(tmp_path)
    origin = agent / ".template-origin"
    origin.write_text(re.sub("revision=.*", "revision=" + "1" * 40, origin.read_text()))
    _git("commit", "-qam", "made from a copy", cwd=agent, env=env)
    result = _update(agent, tpl, env)
    assert result.returncode == 1, result.stdout + result.stderr
    first = _git("log", "--max-parents=0", "--format=%cs", cwd=agent, env=env).strip()
    assert f"--from {first}" in result.stderr


def test_binary_overlap_keeps_the_owners_file(tmp_path: Path) -> None:
    """git merge-file gives up on binary files without writing a result; the
    owner's document must not be replaced by that empty result."""
    env, tpl, agent = _setup(tmp_path)
    binary = b"\x00\x01owner\x00\xff\n"
    (agent / "ABOUT.md").write_bytes(binary)
    _git("commit", "-qam", "my binary change", cwd=agent, env=env)
    with (tpl / "ABOUT.md").open("a") as f:
        f.write("\ntemplate's change\n")
    _git("commit", "-qam", "template changes it too", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert (agent / "ABOUT.md").read_bytes() == binary, out
    assert "ABOUT.md (both changed it and git cannot merge it" in out, out


def test_unrelated_writes_are_not_committed(tmp_path: Path) -> None:
    """Another session may write to the shared checkout while the renders run;
    the update commits its own paths only, so a revert cannot undo that work."""
    env, tpl, agent = _setup(tmp_path)
    proc = subprocess.Popen(
        ["bash", "scripts/update-from-template.sh", "--template", str(tpl)],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    lines = []
    for line in proc.stdout:
        lines.append(line)
        if "Rendering template revisions" in line:
            (agent / "local-notes.txt").write_text("another session's work\n")
            (agent / "staged-notes.txt").write_text("staged by it\n")
            _git("add", "staged-notes.txt", cwd=agent, env=env)
    rc = proc.wait(timeout=600)
    out = "".join(lines)
    assert rc == 0, out
    assert (agent / "local-notes.txt").exists(), out
    committed = _git("show", "--name-only", "--format=", "HEAD", cwd=agent, env=env)
    assert "local-notes.txt" not in committed, committed
    assert "staged-notes.txt" not in committed, committed
    status = _git("status", "--porcelain", cwd=agent, env=env)
    assert "A  staged-notes.txt" in status, status


def test_executable_bit_repair_is_applied(tmp_path: Path) -> None:
    """A repair that only makes a file executable is still a repair.

    Any file works: the executable bit is the only difference, and fork.sh
    copies this one into the agent.
    """
    env, tpl, agent = _setup(tmp_path)
    target = "scripts/README.md"
    assert not (agent / target).stat().st_mode & 0o111
    (tpl / target).chmod(0o755)
    _git("add", target, cwd=tpl, env=env)
    _git("commit", "-qm", "make it runnable", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert (agent / target).stat().st_mode & 0o111, out


def test_multiline_change_list_entry_is_printed_whole(tmp_path: Path) -> None:
    """The change list allows a two-line instruction; the notes must not cut it."""
    env, tpl, agent = _setup(tmp_path)
    entry = (
        "## 2099-02-01 - Timer: a repair with two steps\n"
        "\n"
        "- **Action:** recommended\n"
        "- **Do:** Restart the timer.\n"
        "  Then check `systemctl --user status gptme-agent`.\n"
        "\n"
    )
    _replace(tpl / "CHANGELOG.md", "## Entries\n\n", "## Entries\n\n" + entry)
    _git("commit", "-qam", "two-step entry", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "Restart the timer." in out, out
    assert "Then check `systemctl --user status gptme-agent`." in out, out


def test_explicit_template_is_recorded(tmp_path: Path) -> None:
    """--template is a choice to keep; the next run must not fall back to GitHub."""
    env, tpl, agent = _setup(tmp_path)
    result = _update(agent, tpl, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"url={tpl}" in (agent / ".template-origin").read_text()


def test_setup_task_reference_is_dropped_when_the_owner_deleted_it(
    tmp_path: Path,
) -> None:
    """An agent that finished setup and deleted the task must not get a prompt
    entry pointing at a file it does not have."""
    env, tpl, agent = _setup(tmp_path)
    _git("rm", "-q", "tasks/initial-agent-setup.md", cwd=agent, env=env)
    _git("commit", "-qm", "setup done", cwd=agent, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "tasks/initial-agent-setup.md" not in (agent / "gptme.toml").read_text(), out


def test_setup_task_cleanup_keeps_the_rest_of_a_compact_files_array(
    tmp_path: Path,
) -> None:
    """The owner wrote `files = [...]` on one line: only the setup entry goes."""
    env, tpl, agent = _setup(tmp_path)
    toml = agent / "gptme.toml"
    text = toml.read_text()
    start = text.index("files = [")
    end = text.index("\n]", start) + 2
    toml.write_text(
        text[:start]
        + 'files = ["README.md", "tasks/initial-agent-setup.md", "ABOUT.md"]'
        + text[end:]
    )
    _git("rm", "-q", "tasks/initial-agent-setup.md", cwd=agent, env=env)
    _git("commit", "-qam", "setup done, compact files", cwd=agent, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    after = toml.read_text()
    assert 'files = ["README.md", "ABOUT.md"]' in after, out
    assert "initial-agent-setup" not in after, out


def test_two_overlaps_in_one_file_are_both_marked(tmp_path: Path) -> None:
    """git merge-file exits with the number of conflicts, not with 1."""
    env, tpl, agent = _setup(tmp_path)
    _replace(agent / RUNNER, HEADER, "# my own runner")
    _replace(tpl / RUNNER, "SCRIPT_TIMEOUT=3000", "SCRIPT_TIMEOUT=2400")
    _git("commit", "-qam", "my overlapping change", cwd=agent, env=env)
    _git("commit", "-qam", "another timeout", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    assert result.returncode == 2, result.stdout + result.stderr
    assert (agent / RUNNER).read_text().count("<<<<<<< yours\n") == 2


@pytest.mark.parametrize("linked", [False, True], ids=["checkout", "linked-worktree"])
def test_contrib_pin_is_part_of_the_commit(tmp_path: Path, linked: bool) -> None:
    env, tpl, agent = _setup(tmp_path)
    stub = tmp_path / "contrib-stub"
    pin = _git("rev-parse", "HEAD", cwd=stub, env=env).strip()
    (stub / "README.md").write_text("repaired\n")
    _git("commit", "-qam", "repair", cwd=stub, env=env)
    new_pin = _git("rev-parse", "HEAD", cwd=stub, env=env).strip()
    # The template at the agent's pin, then at the repaired one
    for sha in (pin, new_pin):
        _git(
            "update-index",
            "--cacheinfo",
            f"160000,{sha},gptme-contrib",
            cwd=tpl,
            env=env,
        )
        _git("commit", "-qm", f"pin {sha}", cwd=tpl, env=env)
    base = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()
    origin = agent / ".template-origin"
    old = _git("rev-parse", "HEAD~3", cwd=tpl, env=env).strip()
    _replace(origin, old, base)
    _git("commit", "-qam", "made from the pinned revision", cwd=agent, env=env)
    if linked:  # git leaves the submodule empty there
        _git("worktree", "add", "-q", "-b", "update", "../wt", cwd=agent, env=env)
        agent = agent.parent / "wt"
        assert not (agent / "gptme-contrib/.git").exists()

    dry = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--dry-run",
        ],
        cwd=agent,
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
        check=True,
    )
    assert f"gptme-contrib: {pin[:7]} -> {new_pin[:7]}" in dry.stdout
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert new_pin in _git("ls-tree", "HEAD", "gptme-contrib", cwd=agent, env=env), out
    assert _git("status", "--porcelain", cwd=agent, env=env) == "", out


def test_a_file_the_agent_ignores_does_not_stop_the_update(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    with (agent / ".gitignore").open("a") as f:
        f.write("\nscripts/new-helper.sh\n")
    _git("commit", "-qam", "ignore it", cwd=agent, env=env)

    result = _update(agent, tpl, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (agent / "scripts/new-helper.sh").exists()


def test_an_edited_change_list_entry_keeps_its_heading(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    text = (tpl / "CHANGELOG.md").read_text()
    last = text.rindex("\n## 20") + 1
    heading = text[last:].splitlines()[0]
    (tpl / "CHANGELOG.md").write_text(text.rstrip("\n") + "\n  And run it once.\n")
    _git("commit", "-qam", "edit the oldest entry", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    notes = out[out.index("Change list entries since") :]
    assert "And run it once." in notes[notes.index(heading) :], out
    assert notes.count("  ## ") == 2, out  # the new entry and the edited one


def test_executable_bit_repair_reaches_a_file_the_owner_edited(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    target = "scripts/README.md"
    with (agent / target).open("a") as f:
        f.write("\nmine\n")
    _git("commit", "-qam", "my line", cwd=agent, env=env)
    (tpl / target).chmod(0o755)
    _git("commit", "-qam", "make it runnable", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert (agent / target).stat().st_mode & 0o111, out
    assert (agent / target).read_text().endswith("\nmine\n")


def test_a_removed_file_is_part_of_the_commit(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    assert (agent / "scripts/README.md").exists()
    _git("rm", "-q", "scripts/README.md", cwd=tpl, env=env)
    _git("commit", "-qm", "gone", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not (agent / "scripts/README.md").exists()
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""


@pytest.mark.parametrize(
    "conflict", [None, "Resolve the conflicts, then: ", "To give up instead: "]
)
def test_a_file_that_became_a_directory_is_replaced(
    tmp_path: Path, conflict: str | None
) -> None:
    env, tpl, agent = _setup(tmp_path)
    if conflict:
        _replace(agent / RUNNER, HEADER, "# my own runner")
        _git("commit", "-qam", "my overlapping change", cwd=agent, env=env)
    before = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env)
    target = "scripts/README.md"
    _git("rm", "-q", target, cwd=tpl, env=env)
    (tpl / target).mkdir()
    (tpl / target / "index.md").write_text("split up\n")
    _git("add", target, cwd=tpl, env=env)
    _git("commit", "-qm", "split", cwd=tpl, env=env)

    dry = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--dry-run",
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "Left alone" not in dry.stdout, dry.stdout

    result = _update(agent, tpl, env)
    assert result.returncode == (2 if conflict else 0), result.stdout + result.stderr
    assert (agent / target / "index.md").read_text() == "split up\n"
    if conflict:
        command = result.stdout.split(conflict)[1].splitlines()[0]
        subprocess.run(["bash", "-c", command], cwd=agent, env=env, check=True)
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""
    if conflict is None:
        _git("revert", "--no-edit", "HEAD", cwd=agent, env=env)
    after = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env)
    kept = conflict == "Resolve the conflicts, then: "
    assert (after != before) == kept


@pytest.mark.parametrize(
    "choice", ["Resolve the conflicts, then: ", "To give up instead: "]
)
def test_the_commands_shown_for_a_conflict_leave_other_work_alone(
    tmp_path: Path, choice: str
) -> None:
    env, tpl, agent = _setup(tmp_path)
    _replace(agent / RUNNER, HEADER, "# my own runner")
    _git("commit", "-qam", "my overlapping change", cwd=agent, env=env)
    before = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env)
    result = _update(agent, tpl, env)
    assert result.returncode == 2, result.stdout + result.stderr
    (agent / "staged-notes.txt").write_text("another session's\n")
    _git("add", "staged-notes.txt", cwd=agent, env=env)

    command = result.stdout.split(choice)[1].splitlines()[0]
    # From beside the conflicted file, where someone resolving it stands
    subprocess.run(
        ["bash", "-c", command], cwd=(agent / RUNNER).parent, env=env, check=True
    )

    assert _git("status", "--porcelain", cwd=agent, env=env) == "A  staged-notes.txt\n"
    after = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env)
    assert (after == before) == choice.startswith("To give up")


def test_the_command_shown_for_a_refused_commit_leaves_other_work_alone(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    hook = agent / ".git" / "hooks" / "pre-commit"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    result = _update(agent, tpl, env)
    assert result.returncode == 1, result.stdout + result.stderr
    hook.unlink()
    (agent / "staged-notes.txt").write_text("another session's\n")
    _git("add", "staged-notes.txt", cwd=agent, env=env)

    command = "git commit" + result.stderr.split("git commit", 1)[1].splitlines()[0]
    subprocess.run(["bash", "-c", command], cwd=agent, env=env, check=True)

    assert _git("status", "--porcelain", cwd=agent, env=env) == "A  staged-notes.txt\n"
    assert "# repaired" in (agent / RUNNER).read_text()


def test_conflict_commands_quote_linked_worktree_path_with_spaces(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    spaced_root = tmp_path / "my agents"
    spaced_root.mkdir()
    spaced_agent = spaced_root / agent.name
    agent.rename(spaced_agent)
    wt = tmp_path / "wt"
    _git("worktree", "add", "-b", "wt-conflict", str(wt), cwd=spaced_agent, env=env)
    _replace(wt / RUNNER, HEADER, "# my own runner")
    _git("commit", "-qam", "my overlapping change", cwd=wt, env=env)

    result = _update(wt, tpl, env)
    assert result.returncode == 2, result.stdout + result.stderr

    give_up = result.stdout.split("To give up instead: ")[1].splitlines()[0]
    subprocess.run(["bash", "-c", give_up], cwd=wt, env=env, check=True)
    assert _git("status", "--porcelain", cwd=wt, env=env) == ""


def test_an_address_check_names_refuses_is_not_recorded(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    named = tmp_path / "gptme-agent-template"
    tpl.rename(named)
    result = _update(agent, named, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "url=" not in (agent / ".template-origin").read_text()
    assert f"--template {named}" in result.stdout
    # The next plain run must not quietly fall back to the template on GitHub
    plain = subprocess.run(
        ["bash", "scripts/update-from-template.sh"],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert plain.returncode == 1, plain.stdout + plain.stderr
    assert "pass --template" in plain.stderr


def test_a_relative_template_path_is_read_from_where_the_user_stands(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    result = subprocess.run(
        ["bash", "update-from-template.sh", "--template", "../../../template"],
        cwd=agent / "scripts",
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"url={tpl}" in (agent / ".template-origin").read_text()


@pytest.mark.parametrize(
    "address",
    [
        "https://github.com/gptme/gptme-agent-template",
        "git@github.com:gptme/gptme-agent-template.git",
    ],
)
def test_official_address_spellings_do_not_require_template_again(
    tmp_path: Path, address: str
) -> None:
    env, tpl, agent = _setup(tmp_path)
    config = Path(env["GIT_CONFIG_GLOBAL"])
    with config.open("a") as f:
        f.write(
            f'\n[url "{tpl}"]\n  insteadOf = {address}\n'
            "  insteadOf = https://github.com/gptme/gptme-agent-template.git\n"
        )
    result = _update(agent, address, env)
    assert result.returncode == 0, result.stdout + result.stderr
    record = (agent / ".template-origin").read_text()
    assert "own_template=true" not in record, record
    plain = subprocess.run(
        ["bash", "scripts/update-from-template.sh"],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert plain.returncode == 0, plain.stdout + plain.stderr


def test_early_base_reports_existing_addition_as_a_conflict(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    early = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()
    # First update to the revision introducing the helper, then repair it and
    # deliberately give the updater a base older than the recorded revision.
    first = _update(agent, tpl, env)
    assert first.returncode == 0, first.stdout + first.stderr
    helper = agent / "scripts/new-helper.sh"
    original = helper.read_text()
    with (tpl / "scripts/new-helper.sh").open("a") as f:
        f.write("echo repaired\n")
    _git("commit", "-qam", "repair the introduced helper", cwd=tpl, env=env)
    assert early not in (agent / ".template-origin").read_text()
    result = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--from",
            early,
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    out = result.stdout + result.stderr
    assert result.returncode == 2, out
    assert "<<<<<<< yours" in helper.read_text(), out
    assert original in helper.read_text()
    assert "echo repaired" in helper.read_text()
    assert "CONFLICTS" in out


@pytest.mark.parametrize("kind", ["link", "ignored"])
def test_existing_template_addition_keeps_nonmergeable_local_content(
    tmp_path: Path, kind: str
) -> None:
    env, tpl, agent = _setup(tmp_path)
    helper = agent / "scripts/new-helper.sh"
    if kind == "link":
        helper.symlink_to("owned-target.sh")
        (agent / "scripts/owned-target.sh").write_text("owner target\n")
        _git(
            "add",
            "scripts/new-helper.sh",
            "scripts/owned-target.sh",
            cwd=agent,
            env=env,
        )
    else:
        helper.write_text("private local content\n")
        with (agent / ".gitignore").open("a") as f:
            f.write("\nscripts/new-helper.sh\n")
        _git("add", ".gitignore", cwd=agent, env=env)
    _git("commit", "-qm", "owner content", cwd=agent, env=env)
    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    if kind == "link":
        assert helper.is_symlink(), out
        assert helper.readlink() == Path("owned-target.sh")
        assert helper.read_text() == "owner target\n"
    else:
        assert helper.read_text() == "private local content\n", out
    assert "Left alone" in out


def test_ignored_modified_file_is_not_merged(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    target = agent / "ABOUT.md"
    _git("rm", "--cached", "ABOUT.md", cwd=agent, env=env)
    with (agent / ".gitignore").open("a") as f:
        f.write("\nABOUT.md\n")
    target.write_text("private owner content\n")
    _git("add", ".gitignore", cwd=agent, env=env)
    _git("commit", "-qm", "keep local about", cwd=agent, env=env)
    with (tpl / "ABOUT.md").open("a") as f:
        f.write("\ntemplate repair\n")
    _git("commit", "-qam", "change about", cwd=tpl, env=env)
    result = _update(agent, tpl, env)
    assert target.read_text() == "private owner content\n", (
        result.stdout + result.stderr
    )


def test_directory_replaced_by_link_keeps_its_local_children(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    before = (agent / "scripts/runs/autonomous/autonomous-run.sh").read_bytes()
    _git("rm", "-qr", "scripts/runs", cwd=tpl, env=env)
    (tpl / "scripts/runs").symlink_to("../gptme-contrib/scripts")
    _git("add", "scripts/runs", cwd=tpl, env=env)
    _git("commit", "-qm", "link the script library", cwd=tpl, env=env)
    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert (
        agent / "scripts/runs/autonomous/autonomous-run.sh"
    ).read_bytes() == before, out
    assert "Left alone" in out


def test_add_add_keeps_the_owners_executable_bit(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    helper = agent / "scripts/new-helper.sh"
    helper.write_text("my sourced helper\n")
    helper.chmod(0o644)
    _git("add", "scripts/new-helper.sh", cwd=agent, env=env)
    _git("commit", "-qm", "nonexecutable local helper", cwd=agent, env=env)
    result = _update(agent, tpl, env)
    assert result.returncode == 2, result.stdout + result.stderr
    assert helper.stat().st_mode & 0o111 == 0


def test_giving_up_keeps_other_files_in_the_new_directory(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    _replace(agent / RUNNER, HEADER, "# my own runner")
    _git("commit", "-qam", "my overlapping change", cwd=agent, env=env)
    target = "scripts/README.md"
    _git("rm", "-q", target, cwd=tpl, env=env)
    (tpl / target).mkdir()
    (tpl / target / "index.md").write_text("split up\n")
    _git("add", target, cwd=tpl, env=env)
    _git("commit", "-qm", "split", cwd=tpl, env=env)
    result = _update(agent, tpl, env)
    assert result.returncode == 2, result.stdout + result.stderr
    (agent / target / "notes.md").write_text("another session's\n")
    _git("add", f"{target}/notes.md", cwd=agent, env=env)

    give_up = result.stdout.split("To give up instead: ")[1].splitlines()[0]
    stopped = subprocess.run(
        ["bash", "-c", give_up], cwd=agent, env=env, capture_output=True, text=True
    )

    assert stopped.returncode != 0
    assert "it holds other files" in stopped.stderr
    assert (agent / target / "notes.md").read_text() == "another session's\n"


def test_fork_of_an_unpacked_template_records_no_revision(tmp_path: Path) -> None:
    env = _fork_env(tmp_path)
    home = tmp_path / "versioned-home"
    home.mkdir()
    _git("init", "-q", cwd=home, env=env)
    _git("commit", "-q", "--allow-empty", "-m", "unrelated", cwd=home, env=env)
    unpacked = home / "template"
    shutil.copytree(
        TEMPLATE, unpacked, ignore=shutil.ignore_patterns(".git"), symlinks=True
    )
    agent = tmp_path / "rover"

    fork = subprocess.run(
        ["bash", str(unpacked / "scripts/fork.sh"), str(agent), "Rover"],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert fork.returncode == 0, fork.stdout + fork.stderr
    assert "revision=" not in (agent / ".template-origin").read_text()


def test_a_token_in_the_template_address_is_not_printed_or_recorded(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    url = "https://rover:tok3n@example.invalid/tpl.git"
    with Path(env["GIT_CONFIG_GLOBAL"]).open("a") as f:
        f.write(f'[url "{tpl}"]\n  insteadOf = {url}\n')
    result = _update(agent, url, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert "tok3n" not in out
    origin = (agent / ".template-origin").read_text()
    assert "url=https://example.invalid/tpl.git" in origin, origin
    assert "tok3n" not in _git("log", "-p", "-1", cwd=agent, env=env)


def test_files_left_alone_are_listed_in_the_update_commit(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    _git("rm", "-q", "scripts/README.md", cwd=agent, env=env)
    _git("commit", "-qm", "not needed here", cwd=agent, env=env)
    with (tpl / "scripts/README.md").open("a") as f:
        f.write("\nrepaired\n")
    _git("commit", "-qam", "repair the readme", cwd=tpl, env=env)
    result = _update(agent, tpl, env)
    assert result.returncode == 0, result.stdout + result.stderr
    message = _git("log", "-1", "--format=%B", cwd=agent, env=env)
    assert message.startswith("chore: update from template "), message
    assert "scripts/README.md (you deleted it; the template changed it)" in message


def _update_from(
    agent: Path, tpl: Path, env: dict[str, str], base: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "scripts/update-from-template.sh", "--template", str(tpl)]
        + ["--from", base],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )


def test_an_early_base_does_not_bring_back_a_file_the_owner_deleted(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    early = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()
    first = _update(agent, tpl, env)
    assert first.returncode == 0, first.stdout + first.stderr
    _git("rm", "-q", "scripts/new-helper.sh", cwd=agent, env=env)
    _git("commit", "-qm", "I do not want the helper", cwd=agent, env=env)

    result = _update_from(agent, tpl, env, early)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert not (agent / "scripts/new-helper.sh").exists(), out
    assert "scripts/new-helper.sh (you deleted it; the template has it)" in out


def test_a_file_an_update_removed_comes_back_when_the_template_restores_it(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    assert _update(agent, tpl, env).returncode == 0
    _git("rm", "-q", "scripts/new-helper.sh", cwd=tpl, env=env)
    _git("commit", "-qm", "drop the helper", cwd=tpl, env=env)
    assert _update(agent, tpl, env).returncode == 0
    assert not (agent / "scripts/new-helper.sh").exists()
    (tpl / "scripts/new-helper.sh").write_text("#!/bin/sh\necho back\n")
    _git("add", "scripts/new-helper.sh", cwd=tpl, env=env)
    _git("commit", "-qm", "restore the helper", cwd=tpl, env=env)

    result = _update(agent, tpl, env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (agent / "scripts/new-helper.sh").read_text() == "#!/bin/sh\necho back\n"


def test_a_new_file_arrives_although_the_owner_once_deleted_that_name(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    (agent / "scripts/new-helper.sh").write_text("mine\n")
    _git("add", "scripts/new-helper.sh", cwd=agent, env=env)
    _git("commit", "-qm", "my helper", cwd=agent, env=env)
    _git("rm", "-q", "scripts/new-helper.sh", cwd=agent, env=env)
    _git("commit", "-qm", "no longer needed", cwd=agent, env=env)

    result = _update(agent, tpl, env)
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert (agent / "scripts/new-helper.sh").read_text() == "#!/bin/sh\necho Rover\n"


def test_a_day_means_before_it_began_anywhere(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    base = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()
    # The repair, on 1 March in Auckland and still 28 February in UTC
    day = "2030-03-01T08:00:00 +1300"
    _git(
        *("commit", "-q", "--amend", "--no-edit", "--date", day),
        cwd=tpl,
        env={**env, "GIT_COMMITTER_DATE": day},
    )
    result = _update_from(agent, tpl, {**env, "TZ": "UTC"}, "2030-03-01")
    out = result.stdout + result.stderr
    assert result.returncode == 0, out
    assert f"from template {base[:7]} to " in out


def test_safe_only_vs_default_on_same_input(tmp_path: Path) -> None:
    env, tpl, agent = _setup(tmp_path)
    old_rev = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()

    # Add an overlapping owner edit on ABOUT.md (different from _setup's append),
    # an untouched file the template will repair, and an owner-deleted file the
    # template will also modify.
    untouched = "Makefile"
    deleted = "TASKS.md"
    overlap = "ARCHITECTURE.md"
    first_line = (agent / overlap).read_text().splitlines()[0]
    _replace(agent / overlap, first_line, first_line + " (mine)")
    _git("rm", "-q", deleted, cwd=agent, env=env)
    _git("commit", "-qam", "overlap and delete", cwd=agent, env=env)

    # Template modifies untouched, deleted, and the same first line of overlap
    with (tpl / untouched).open("a") as f:
        f.write("\n# template untouched repair\n")
    with (tpl / deleted).open("a") as f:
        f.write("\n# template edit on deleted file\n")
    _replace(tpl / overlap, first_line, first_line + " (template)")
    _git("commit", "-qam", "more repairs", cwd=tpl, env=env)
    new_rev = _git("rev-parse", "HEAD", cwd=tpl, env=env).strip()

    # Clone the exact same agent state for default vs --safe-only comparison
    agent_default = tmp_path / "work" / "rover-default"
    shutil.copytree(agent, agent_default, symlinks=True)

    before_tree = _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env).strip()
    runner_before = (agent / RUNNER).read_bytes()
    overlap_before = (agent / overlap).read_bytes()

    # 1. Default mode on the same input hits the overlap conflict (exit 2)
    default_res = _update(agent_default, tpl, env)
    assert default_res.returncode == 2, default_res.stdout + default_res.stderr
    assert "<<<<<<< yours" in (agent_default / overlap).read_text()

    # 2. --safe-only --dry-run writes nothing and lists what would be deferred
    dry = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--safe-only",
            "--dry-run",
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    dry_out = dry.stdout + dry.stderr
    assert dry.returncode == 0, dry_out
    assert "Dry run: nothing written." in dry_out
    assert "Deferred (" in dry_out and RUNNER in dry_out and overlap in dry_out
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""

    # 3. --safe-only applies additions and untouched repairs, leaves owner-modified
    #    files byte-identical, respects owner deletions, and commits cleanly
    safe = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--safe-only",
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    safe_out = safe.stdout + safe.stderr
    assert safe.returncode == 0, safe_out
    assert "# template untouched repair" in (agent / untouched).read_text()
    assert (agent / "scripts/new-helper.sh").read_text() == "#!/bin/sh\necho Rover\n"
    assert not (agent / deleted).exists()
    assert (agent / RUNNER).read_bytes() == runner_before
    assert (agent / overlap).read_bytes() == overlap_before
    assert "<<<<<<< yours" not in (agent / overlap).read_text()
    origin_after_safe = (agent / ".template-origin").read_text()
    assert f"revision={new_rev}" in origin_after_safe
    assert f"deferred={old_rev}:{RUNNER}" in origin_after_safe
    assert f"deferred={old_rev}:{overlap}" in origin_after_safe
    assert _git("status", "--porcelain", cwd=agent, env=env) == ""

    # 4. Undo with git revert restores the exact prior state
    _git("revert", "--no-edit", "HEAD", cwd=agent, env=env)
    assert _git("rev-parse", "HEAD^{tree}", cwd=agent, env=env).strip() == before_tree
    _git("reset", "-q", "--hard", "HEAD~1", cwd=agent, env=env)

    # 5. A second ordinary update still merges the deferred files from their
    #    original merge base (RUNNER merges cleanly, overlap surfaces conflict)
    second = _update(agent, tpl, env)
    second_out = second.stdout + second.stderr
    assert second.returncode == 2, second_out
    runner_after = (agent / RUNNER).read_text()
    assert "SCRIPT_TIMEOUT=1800" in runner_after
    assert "# repaired" in runner_after
    assert "<<<<<<< yours" in (agent / overlap).read_text()
    assert f"template {new_rev[:7]}" in (agent / overlap).read_text()


def test_safe_only_then_ordinary_update_across_newer_template_revision(
    tmp_path: Path,
) -> None:
    env, tpl, agent = _setup(tmp_path)
    rev1 = _git("rev-parse", "HEAD~1", cwd=tpl, env=env).strip()
    rev2 = _git("rev-parse", "HEAD", cwd=tpl, env=env).strip()

    # Pass 1: --safe-only from rev1 -> rev2 defers owner-modified RUNNER,
    # takes scripts/new-helper.sh
    safe = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--safe-only",
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert safe.returncode == 0, safe.stdout + safe.stderr
    origin_p1 = (agent / ".template-origin").read_text()
    assert f"revision={rev2}" in origin_p1
    assert f"deferred={rev1}:{RUNNER}" in origin_p1

    # Template advances to rev3, modifying the file added in rev2
    (tpl / "scripts/new-helper.sh").write_text("#!/bin/sh\necho gptme-agent v2\n")
    _git("commit", "-qam", "rev3 update helper", cwd=tpl, env=env)
    rev3 = _git("rev-parse", "HEAD", cwd=tpl, env=env).strip()

    # Pass 2: ordinary update from rev2 -> rev3 updates new-helper.sh cleanly
    # (no add/add conflict) AND merges deferred RUNNER from rev1 -> rev3
    second = _update(agent, tpl, env)
    out = second.stdout + second.stderr
    assert second.returncode == 0, out
    assert (agent / "scripts/new-helper.sh").read_text() == "#!/bin/sh\necho Rover v2\n"
    runner_after = (agent / RUNNER).read_text()
    assert "SCRIPT_TIMEOUT=1800" in runner_after
    assert "# repaired" in runner_after
    origin_p2 = (agent / ".template-origin").read_text()
    assert f"revision={rev3}" in origin_p2
    assert "deferred=" not in origin_p2


def test_safe_only_edge_cases_owner_toml_and_deferred_additions(
    tmp_path: Path,
) -> None:
    """Cover three --safe-only edge cases:
    1. Owner-modified gptme.toml (unchanged by template) is not rewritten.
    2. A deferred colliding addition deleted by the owner stays deleted.
    3. A deferred colliding addition also removed by the template is dropped cleanly.
    """
    env, tpl, agent = _setup(tmp_path)

    # 1. Owner customizes gptme.toml and deletes the setup task without removing
    #    its gptme.toml entry; template did not touch gptme.toml.
    toml_path = agent / "gptme.toml"
    toml_path.write_text(toml_path.read_text() + "\n# owner custom comment\n")
    setup_task = agent / "tasks/initial-agent-setup.md"
    if setup_task.exists():
        setup_task.unlink()
    toml_before = toml_path.read_bytes()

    # 2 & 3. Template adds two files that already exist locally with owner content.
    (tpl / "scripts/collide-keep.sh").write_text("#!/bin/sh\necho template keep\n")
    (tpl / "scripts/collide-drop.sh").write_text("#!/bin/sh\necho template drop\n")
    _git("add", "scripts/collide-keep.sh", "scripts/collide-drop.sh", cwd=tpl, env=env)
    _git("commit", "-qm", "add colliding helpers", cwd=tpl, env=env)

    (agent / "scripts/collide-keep.sh").write_text("#!/bin/sh\necho owner keep\n")
    (agent / "scripts/collide-drop.sh").write_text("#!/bin/sh\necho owner drop\n")
    _git("add", "-A", cwd=agent, env=env)
    _git(
        "commit",
        "-qm",
        "owner customizes toml and adds local scripts",
        cwd=agent,
        env=env,
    )

    # Pass 1: --safe-only must leave gptme.toml byte-identical and defer both collisions
    safe = subprocess.run(
        [
            "bash",
            "scripts/update-from-template.sh",
            "--template",
            str(tpl),
            "--safe-only",
        ],
        cwd=agent,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert safe.returncode == 0, safe.stdout + safe.stderr
    assert toml_path.read_bytes() == toml_before
    origin_p1 = (agent / ".template-origin").read_text()
    assert ":scripts/collide-keep.sh" in origin_p1
    assert ":scripts/collide-drop.sh" in origin_p1

    # Owner deletes both colliding files; template removes collide-drop.sh
    (agent / "scripts/collide-keep.sh").unlink()
    (agent / "scripts/collide-drop.sh").unlink()
    _git("add", "-A", cwd=agent, env=env)
    _git("commit", "-qm", "owner deletes both colliding scripts", cwd=agent, env=env)

    (tpl / "scripts/collide-drop.sh").unlink()
    _git("add", "-A", cwd=tpl, env=env)
    _git("commit", "-qm", "template removes collide-drop.sh", cwd=tpl, env=env)

    # Pass 2: ordinary update preserves owner deletion of collide-keep.sh and
    # cleanly drops collide-drop.sh without crashing
    second = _update(agent, tpl, env)
    out = second.stdout + second.stderr
    assert second.returncode == 0, out
    assert not (agent / "scripts/collide-keep.sh").exists()
    assert not (agent / "scripts/collide-drop.sh").exists()
    assert "scripts/collide-keep.sh (you deleted it; the template has it)" in out
    assert "deferred=" not in (agent / ".template-origin").read_text()
