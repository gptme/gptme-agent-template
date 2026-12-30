"""fork.sh with a relative ``./name`` target (the form its --help shows).

gptme-contrib is redirected to a local stub repo via ``url.insteadOf`` so the
fork runs offline.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

TEMPLATE = Path(__file__).resolve().parents[1]
FORK = TEMPLATE / "scripts" / "fork.sh"
HOOKS = Path("dotfiles/.config/git/hooks")


def _git(*args: str, cwd: Path, env: dict[str, str]) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=True, capture_output=True, text=True
    ).stdout


def _fork_env(tmp_path: Path) -> dict[str, str]:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    stub = tmp_path / "contrib-stub"
    stub.mkdir()
    gitconfig = tmp_path / "gitconfig"
    gitconfig.write_text(
        "[user]\n  name = T\n  email = t@example.com\n"
        '[protocol "file"]\n  allow = always\n'
        f'[url "{stub}"]\n  insteadOf = https://github.com/gptme/gptme-contrib.git\n'
        "[init]\n  defaultBranch = master\n"
    )
    # fork.sh runs prek/pre-commit when on PATH, and real hooks can fetch
    # repos; shadow both with no-op stubs so the fork stays offline.
    stub_bin = tmp_path / "stub-bin"
    stub_bin.mkdir()
    for tool in ("prek", "pre-commit"):
        (stub_bin / tool).write_text("#!/bin/sh\nexit 0\n")
        (stub_bin / tool).chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{stub_bin}{os.pathsep}{os.environ.get('PATH', '')}",
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": str(gitconfig),
        "GIT_CONFIG_NOSYSTEM": "1",
        # As in a session of another agent that keeps its memory elsewhere: the
        # new agent must still get its own memory/.
        "MEMORY_DIR": "knowledge/claude-memory",
    }
    env.pop("CLAUDE_HOME", None)
    env.pop("WORKSPACE", None)
    _git("init", "-q", cwd=stub, env=env)
    (stub / "README.md").write_text("stub\n")
    hooks = stub / HOOKS
    hooks.mkdir(parents=True)
    for hook in ("pre-commit", "prepare-commit-msg", "a-future-hook"):
        (hooks / hook).write_text("#!/bin/sh\nexit 0\n")
    for script in ("install.sh", "README.md", "chain-global-hooks.sh"):
        (stub / "dotfiles" / script).write_text("stub\n")
    _git("add", ".", cwd=stub, env=env)
    _git("commit", "-qm", "stub", cwd=stub, env=env)
    return env


def _fork(
    tmp_path: Path,
    env: dict[str, str],
    target: str,
    name: str | None = None,
    *options: str,
    fork: Path = FORK,
) -> subprocess.CompletedProcess[str]:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return subprocess.run(
        ["bash", str(fork), *options, target, *([name] if name is not None else [])],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )


def test_relative_target_wires_memory_bridge(tmp_path: Path) -> None:
    env = _fork_env(tmp_path)
    home = Path(env["HOME"])
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    # Inspect the commit, not the index: a failed commit leaves files staged.
    tracked = _git(
        "ls-tree", "-r", "--name-only", "HEAD", cwd=target, env=env
    ).splitlines()
    assert "memory/MEMORY.md" in tracked, result.stdout + result.stderr
    assert "rover/memory/MEMORY.md" not in tracked, result.stdout + result.stderr

    bridge = (
        home
        / ".claude"
        / "projects"
        / re.sub(r"[^A-Za-z0-9]", "-", str(target))
        / "memory"
    )
    assert bridge.is_symlink(), sorted(
        p.name for p in (home / ".claude" / "projects").iterdir()
    )
    assert bridge.resolve() == (target / "memory").resolve()


def test_fork_gets_every_lesson_of_the_template(tmp_path: Path) -> None:
    """Lessons were copied by name, so one added to the template never reached a
    new agent. A lesson that is not for forks needs its name and reason here."""
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    tracked = _git("ls-files", "lessons", cwd=TEMPLATE, env=env).splitlines()
    expected = {path for path in tracked if path.endswith(".md")}
    shipped = _git(
        "ls-tree", "-r", "--name-only", "HEAD", "lessons", cwd=target, env=env
    )
    assert set(shipped.splitlines()) == expected
    # Their relative links must work in the fork too: most of knowledge/ is not
    # copied. A link into gptme-contrib dangles here, so a symlink is enough.
    for path in sorted(expected):
        lesson = target / path
        if lesson.is_symlink():  # into gptme-contrib, which is a stub here
            continue
        for link in re.findall(r"\]\((?![a-z]+:|[#/])([^)#\s]+)", lesson.read_text()):
            linked = lesson.parent / link
            assert linked.is_symlink() or linked.exists(), f"{path} links to {link}"


@pytest.mark.parametrize(
    "layout", ["checkout", "archive", "tracked-subdirectory", "symlinked-subdirectory"]
)
def test_untracked_files_do_not_reach_the_fork(tmp_path: Path, layout: str) -> None:
    """Drafts in the template checkout were copied and committed in new agents."""
    env = _fork_env(tmp_path)
    template = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(template), cwd=tmp_path, env=env)
    shutil.copy(FORK, template / "scripts" / "fork.sh")
    if layout != "checkout":
        # An archive or a vendored template inside an enclosing repository.
        shutil.rmtree(template / ".git")
        _git("init", "-q", cwd=tmp_path, env=env)
        if layout != "archive":
            _git("add", "template", cwd=tmp_path, env=env)
    has_git = layout != "archive"
    drafts = ["lessons/tools/draft.md", "scripts/old/try me.sh", "docs/café.md"]
    for draft in drafts:
        (template / draft).parent.mkdir(exist_ok=True)
        (template / draft).write_text("draft\n")
    if layout == "symlinked-subdirectory":
        parent = tmp_path / "vendor"
        parent.mkdir()
        (tmp_path / ".git").rename(parent / ".git")
        template = template.rename(parent / "template")
        alias = tmp_path / "work" / "template-link"
        alias.parent.mkdir()
        alias.symlink_to(template, target_is_directory=True)
        template = alias
    result = _fork(
        tmp_path, env, "./rover", "Rover", fork=template / "scripts" / "fork.sh"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    assert (target / "lessons/tools/shell-heredoc.md").exists()
    assert (target / "scripts/setup-memory.sh").exists()
    for draft in drafts:
        assert (target / draft).exists() is not has_git
        assert (f"git does not track it: {draft}\n" in result.stdout) is has_git


def test_gptme_agent_command_keeps_its_name(tmp_path: Path) -> None:
    """The agent's name replaces "gptme-agent", but not where that is the CLI or
    the systemd unit it installs: "Rover install" is no command."""
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    readme = (target / "scripts/runs/autonomous/README.md").read_text()
    assert "\ngptme-agent install " in readme
    assert 'unit="gptme-agent-$(basename "$(pwd -P)").service"' in readme
    assert "Rover" not in readme
    assert (target / "ABOUT.md").read_text().startswith("# About Rover\n")


def test_agent_name_with_perl_metacharacters_is_literal(tmp_path: Path) -> None:
    """The agent name was spliced into a perl s/// replacement: "/" aborted the
    fork and "@x" interpolated as an empty array, truncating the name."""
    env = _fork_env(tmp_path)
    name = "R2@D2/x$y"
    result = _fork(tmp_path, env, str(tmp_path / "work" / "droid"), name)
    assert result.returncode == 0, result.stdout + result.stderr
    droid = tmp_path / "work" / "droid"
    # The launchers get the name too, as a literal bash string without the slash
    # (it is part of their lock file names).
    launchers = sorted((droid / "scripts" / "runs").rglob("*.sh"))
    assert len(launchers) == 3, launchers
    for launcher in launchers:
        line = re.search(r"^AGENT_NAME=.*$", launcher.read_text(), re.MULTILINE)
        assert line, launcher
        shown = subprocess.run(
            ["bash", "-c", f'{line[0]}\nprintf %s "$AGENT_NAME"'],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert shown == "R2@D2-x$y", launcher
    toml = (droid / "gptme.toml").read_text()
    assert f'"{name}"' in toml, toml[:400]
    try:
        import tomllib
    except ModuleNotFoundError:  # Python < 3.11
        return
    assert tomllib.loads(toml)["agent"]["name"] == name


@pytest.mark.parametrize("name", ["back\\slash", 'dq"uote', "tab\tname"])
def test_agent_name_that_breaks_toml_is_rejected(tmp_path: Path, name: str) -> None:
    """The name is copied verbatim into a quoted TOML string; a backslash or
    quote would yield a config gptme can't read (or reads as another name)."""
    env = _fork_env(tmp_path)
    target = tmp_path / "work" / "bad"
    result = _fork(tmp_path, env, str(target), name)
    assert result.returncode != 0
    assert "invalid agent name" in result.stderr, result.stdout + result.stderr
    assert not target.exists()


def test_fork_gptodo_ignores_callers_tasks_dir(tmp_path: Path) -> None:
    """A caller's GPTODO_TASKS_DIR (another agent's tasks/) must not leak in."""
    env = _fork_env(tmp_path)
    stub_bin = tmp_path / "stub-bin"
    seen = tmp_path / "gptodo-tasks-dir"
    (stub_bin / "gptodo").write_text(
        f'#!/bin/sh\nprintf %s "$GPTODO_TASKS_DIR" > "{seen}"\n'
        '[ -f "$GPTODO_TASKS_DIR/initial-agent-setup.md" ] || '
        "{ echo 'Task not found: initial-agent-setup'; exit 1; }\n"
    )
    (stub_bin / "gptodo").chmod(0o755)
    env["GPTODO_TASKS_DIR"] = str(tmp_path / "parent-agent" / "tasks")
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    assert Path(seen.read_text()).resolve() == (tmp_path / "work/rover/tasks").resolve()


@pytest.mark.parametrize(
    ("options", "included"),
    [
        ((), True),
        (("--without-autonomous",), False),
        (("--minimal",), False),
        (("--minimal", "--with-autonomous"), True),
    ],
)
def test_docs_name_autonomous_scripts_only_when_included(
    tmp_path: Path, options: tuple[str, ...], included: bool
) -> None:
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover", "--no-dotfiles", *options)
    assert result.returncode == 0, result.stdout + result.stderr

    target = tmp_path / "work" / "rover"
    docs_path = "scripts/runs/agent-msg/README.md"
    assert (target / docs_path).is_file() == included
    tools = (target / "TOOLS.md").read_text()
    assert (f"]({docs_path})" in tools) == included
    for doc in ("README.md", "TOOLS.md", "TASKS.md"):
        text = (target / doc).read_text()
        assert ("autonomous-run.sh" in text) == included, doc
        # The template's block markers are for fork.sh, not for the new agent.
        assert "autonomous-->" not in text, doc


def test_fork_links_every_contrib_hook(tmp_path: Path) -> None:
    """A hook without a link never runs, and nothing says so."""
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    linked = {p.name: p for p in (target / HOOKS).iterdir()}
    assert set(linked) == {"pre-commit", "prepare-commit-msg", "a-future-hook"}
    for name, link in linked.items():
        assert link.is_symlink()
        assert link.resolve() == (target / "gptme-contrib" / HOOKS / name).resolve()
        assert link.exists(), f"dangling link for {name}"
    assert (target / "dotfiles" / "chain-global-hooks.sh").exists()


def test_template_links_every_contrib_hook() -> None:
    """The template's own links are committed, so a submodule bump can miss one."""
    contrib = TEMPLATE / "gptme-contrib" / HOOKS
    if not contrib.is_dir():
        pytest.skip("gptme-contrib is not checked out")
    assert {p.name for p in (TEMPLATE / HOOKS).iterdir()} == {
        p.name for p in contrib.iterdir()
    }


@pytest.mark.parametrize("option", ["--no-dotfiles", "--minimal", "-h"])
def test_option_after_the_target_is_not_the_agent_name(
    tmp_path: Path, option: str
) -> None:
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./agents/rover", option)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "options go before the target" in result.stderr
    assert not list((tmp_path / "work").iterdir()), "left something behind"


def test_dash_name_from_the_directory_does_not_blame_an_option(tmp_path: Path) -> None:
    """`fork.sh ./-bot` passed no option, so the hint must not mention one."""
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./agents/-bot")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "options go before" not in result.stderr
    assert "pass a name as the second argument" in result.stderr
    assert not list((tmp_path / "work").iterdir()), "left something behind"


@pytest.mark.parametrize("with_gptme", [True, False])
def test_machine_without_python3(tmp_path: Path, with_gptme: bool) -> None:
    """uv installs gptme with a Python of its own. fork.sh called python3 to print
    a path after the commit, so `gptme-agent create` failed and removed it all."""
    env = _fork_env(tmp_path)
    tools = tmp_path / "tools"
    tools.mkdir()
    for directory in os.environ["PATH"].split(os.pathsep):
        for tool in Path(directory).iterdir() if os.path.isdir(directory) else ():
            link = tools / tool.name
            if not tool.name.startswith(("python", "gptme")) and not link.is_symlink():
                link.symlink_to(tool.absolute())
    if with_gptme:
        venv = tmp_path / "home of ann" / "gptme" / "bin"  # a space is fine
        venv.mkdir(parents=True)
        (venv / "python3").symlink_to(sys.executable)
        (venv / "gptme").write_text("#!/bin/sh\n")
        (venv / "gptme").chmod(0o755)
        (tools / "gptme").symlink_to(venv / "gptme")
    env["PATH"] = f"{tmp_path / 'stub-bin'}{os.pathsep}{tools}"
    assert shutil.which("python3", path=env["PATH"]) is None

    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    shown = "rover" if with_gptme else "./rover"
    assert f"1. cd {shown}\n" in result.stdout
    # The link for Claude Code's memory needs python3 too.
    links = list((Path(env["HOME"]) / ".claude").glob("projects/*/memory"))
    assert bool(links) == with_gptme


def test_target_path_with_an_apostrophe(tmp_path: Path) -> None:
    """The path was pasted into Python source, so fork.sh died after the commit
    and never printed the next steps."""
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./o'brien-agent", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    step = re.search(r"^1\. (cd .+)$", result.stdout, re.MULTILINE)
    assert step, result.stdout
    # The printed command must work when pasted.
    where = subprocess.run(
        ["bash", "-c", f"{step[1]} && pwd -P"],
        cwd=tmp_path / "work",
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert Path(where) == (tmp_path / "work" / "o'brien-agent").resolve()


@pytest.mark.parametrize("git_init", [False, True], ids=["archive", "git-init"])
def test_fork_from_a_template_that_is_not_a_git_checkout(
    tmp_path: Path, git_init: bool
) -> None:
    """GitHub's "Download ZIP" has no .git: the fork stopped before its first commit."""
    env = _fork_env(tmp_path)
    template = tmp_path / "template-zip"
    for name in _git("ls-files", "-z", cwd=TEMPLATE, env=env).split("\0"):
        source = TEMPLATE / name
        if not name or (source.is_dir() and not source.is_symlink()):
            continue
        (template / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, template / name, follow_symlinks=False)
    (template / "gptme-contrib").mkdir()
    if git_init:
        _git("init", "-q", cwd=template, env=env)
    fork = template / "scripts" / "fork.sh"
    result = _fork(tmp_path, env, "./rover", "Rover", fork=fork)
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    assert _git("rev-list", "--count", "HEAD", cwd=target, env=env).strip() == "1"


def test_fork_archive_below_git_discovery_ceiling(tmp_path: Path) -> None:
    """An unrelated parent checkout beyond Git's ceiling is not the template."""
    env = _fork_env(tmp_path)
    template = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(template), cwd=tmp_path, env=env)
    shutil.copy(FORK, template / "scripts" / "fork.sh")
    shutil.rmtree(template / ".git")
    _git("init", "-q", cwd=tmp_path, env=env)
    env["GIT_CEILING_DIRECTORIES"] = str(tmp_path)
    result = _fork(
        tmp_path, env, "./rover", "Rover", fork=template / "scripts" / "fork.sh"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    assert _git("rev-list", "--count", "HEAD", cwd=target, env=env).strip() == "1"


@pytest.mark.parametrize("layout", ["archive", "git-init", "checkout"])
def test_git_warnings_do_not_change_what_is_copied(tmp_path: Path, layout: str) -> None:
    """A warning on stderr made an archive look tracked: its files were dropped."""
    env = _fork_env(tmp_path)
    template = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(template), cwd=tmp_path, env=env)
    shutil.copy(FORK, template / "scripts" / "fork.sh")
    if layout != "checkout":
        shutil.rmtree(template / ".git")
    if layout == "git-init":
        _git("init", "-q", cwd=template, env=env)
    (template / "docs" / "draft.md").write_text("draft\n")
    real_git = shutil.which("git")
    assert real_git is not None
    noisy_bin = tmp_path / "noisy-bin"
    noisy_bin.mkdir()
    (noisy_bin / "git").write_text(
        f'#!/bin/sh\necho "warning: noise" >&2\nexec "{real_git}" "$@"\n'
    )
    (noisy_bin / "git").chmod(0o755)
    env["PATH"] = f"{noisy_bin}{os.pathsep}{env['PATH']}"
    result = _fork(
        tmp_path, env, "./rover", "Rover", fork=template / "scripts" / "fork.sh"
    )
    assert result.returncode == 0, result.stdout + result.stderr
    docs = tmp_path / "work" / "rover" / "docs"
    assert (docs / "operating-an-agent.md").is_file()
    assert (docs / "draft.md").exists() == (layout != "checkout")


def test_fork_rejects_a_broken_source_gitfile(tmp_path: Path) -> None:
    """A broken checkout marker must not silently enable copying local drafts."""
    env = _fork_env(tmp_path)
    template = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(template), cwd=tmp_path, env=env)
    shutil.copy(FORK, template / "scripts" / "fork.sh")
    shutil.rmtree(template / ".git")
    (template / ".git").write_text("gitdir: ../missing-checkout\n")
    result = _fork(
        tmp_path, env, "./rover", "Rover", fork=template / "scripts" / "fork.sh"
    )
    assert result.returncode != 0
    # git's own reason is passed on. Its wording, and whether it names the target
    # or the gitfile, depends on the git version.
    assert result.stderr.startswith("fatal: "), result.stderr
    assert "git cannot read the template" in result.stderr
    assert not (tmp_path / "work" / "rover").exists()


def test_links_to_the_template_repository_survive_the_rename(tmp_path: Path) -> None:
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    msg_readme = (target / "scripts" / "runs" / "agent-msg" / "README.md").read_text()
    assert "https://github.com/gptme/gptme-agent-template/issues/119" in msg_readme
    renamed = subprocess.run(
        ["git", "grep", "-nE", r"gptme/Rover|Rover#[0-9]|Rover-template"],
        cwd=target,
        env=env,
        capture_output=True,
        text=True,
    )
    assert renamed.stdout == ""


def test_next_steps_work_from_a_symlinked_directory(tmp_path: Path) -> None:
    env = _fork_env(tmp_path)
    real = tmp_path / "data" / "deep" / "work"
    real.mkdir(parents=True)
    (tmp_path / "work").symlink_to(real)
    result = subprocess.run(
        ["bash", "-c", 'cd "$1" && exec bash "$2" "$1/rover" Rover', "_"]
        + [str(tmp_path / "work"), str(FORK)],
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert re.search(r"^1\. cd rover$", result.stdout, re.MULTILINE), result.stdout


def test_fork_copies_systemd_units_and_allows_messages_dir(tmp_path: Path) -> None:
    env = _fork_env(tmp_path)
    result = _fork(tmp_path, env, "./rover", "Rover")
    assert result.returncode == 0, result.stdout + result.stderr
    target = tmp_path / "work" / "rover"
    systemd_dir = target / "dotfiles" / ".config" / "systemd" / "user"
    for unit in (
        "agent-commit-memory.service.example",
        "agent-commit-memory.timer.example",
        "agent-msg-run.path.example",
        "agent-msg-run.service.example",
        "agent-msg-run.timer.example",
    ):
        assert (systemd_dir / unit).is_file(), f"missing {unit}"
    allowlist = (target / ".github" / "root-structure-allowlist.yaml").read_text()
    assert re.search(r"^\s*-\s+messages\b", allowlist, re.MULTILINE)


@pytest.mark.parametrize(
    "layout", ["checkout", "tracked-subdirectory", "symlinked-subdirectory"]
)
def test_fork_fails_when_git_refuses_source_checkout(
    tmp_path: Path, layout: str
) -> None:
    env = _fork_env(tmp_path)
    template = tmp_path / "template"
    _git("clone", "-q", str(TEMPLATE), str(template), cwd=tmp_path, env=env)
    shutil.copy(FORK, template / "scripts" / "fork.sh")
    if layout != "checkout":
        shutil.rmtree(template / ".git")
        parent = tmp_path / "vendor"
        parent.mkdir()
        template = template.rename(parent / "template")
        _git("init", "-q", cwd=parent, env=env)
        _git("add", "template", cwd=parent, env=env)
    if layout == "symlinked-subdirectory":
        alias = tmp_path / "work" / "template-link"
        alias.parent.mkdir()
        alias.symlink_to(template, target_is_directory=True)
        template = alias
    bad_bin = tmp_path / "badbin"
    bad_bin.mkdir()
    real_git = shutil.which("git")
    assert real_git is not None
    shim = bad_bin / "git"
    shim.write_text(
        f"#!/bin/sh\n"
        f'case "$*" in\n'
        f'  *ls-files*) echo "fatal: detected dubious ownership" >&2; exit 128 ;;\n'
        f"esac\n"
        f'exec "{real_git}" "$@"\n'
    )
    shim.chmod(0o755)
    env["PATH"] = f"{bad_bin}:{env['PATH']}"

    result = _fork(
        tmp_path, env, "./rover", "Rover", fork=template / "scripts" / "fork.sh"
    )
    assert result.returncode != 0
    assert "ownership" in result.stderr
    # Nothing half-made is left behind: a second try would refuse the directory
    assert not (tmp_path / "work" / "rover").exists()
