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

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"

# A caller's MEMORY_DIR would move the memory these tests look for, and the others
# the directory that uv and pipx install to.
_UNSET = {"MEMORY_DIR", "UV_INSTALL_DIR", "UV_TOOL_BIN_DIR", "XDG_BIN_HOME"}
_UNSET |= {"XDG_DATA_HOME", "PIPX_BIN_DIR"}
_ENV = {k: v for k, v in os.environ.items() if k not in _UNSET}


def _agent(tmp_path: Path) -> Path:
    """An agent workspace with copies of the scripts: install-deps.sh sets up
    memory/ in the workspace it belongs to, which must not be this checkout."""
    scripts = tmp_path / "agent" / "scripts"
    scripts.mkdir(parents=True)
    for name in ("install-deps.sh", "setup-memory.sh"):
        shutil.copy2(SCRIPTS / name, scripts / name)
    return scripts / "install-deps.sh"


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
    # Isolate HOME/CLAUDE_HOME: the script ends by running setup-memory.sh, which
    # must never see (or relocate) the developer's real Claude Code memory directory.
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **_ENV,
        "PATH": f"{bindir}:{os.environ['PATH']}",
        "NO_COLOR": "1",
        "HOME": str(home),
        "CLAUDE_HOME": str(home / ".claude"),
    }
    return subprocess.run(
        ["bash", str(_agent(tmp_path))],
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
        **_ENV,
        "PATH": _path_without(tmp_path, {"tree"}),
        "NO_COLOR": "1",
        "HOME": str(home),
        "CLAUDE_HOME": str(home / ".claude"),
    }
    result = subprocess.run(
        ["bash", str(_agent(tmp_path))],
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
    shutil.copytree(SCRIPTS / "lib", scripts / "lib")
    for name in ("install-deps.sh", "setup-memory.sh"):
        shutil.copy2(SCRIPTS / name, scripts / name)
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


@pytest.mark.parametrize(
    ("bin_vars", "uv_dir", "tool_dir"),
    [
        ({}, ".local/bin", ".local/bin"),
        ({"XDG_BIN_HOME": "bin"}, "bin", "bin"),
        ({"XDG_DATA_HOME": "xdg/share"}, "xdg/share/../bin", "xdg/share/../bin"),
        ({"UV_INSTALL_DIR": "a", "UV_TOOL_BIN_DIR": "b"}, "a", "b"),
    ],
)
def test_failing_install_step_does_not_stop_the_others(
    tmp_path: Path, bin_vars: dict[str, str], uv_dir: str, tool_dir: str
) -> None:
    """pip refuses to install pipx (PEP 668, stock Debian/Ubuntu). The run must go
    on, and use the uv it just installed, which is not on the caller's PATH, also
    where the environment sends uv to another directory."""
    home = tmp_path / "home"
    home.mkdir()
    for name in {*bin_vars.values(), uv_dir, tool_dir}:
        (home / name).mkdir(parents=True, exist_ok=True)
    path = _path_without(
        tmp_path,
        {"pipx", "uv", "gptme", "gptme-sessions", "prek", "pre-commit"}
        | {"python3", "curl"},
    )
    uv = f"""#!/bin/sh
[ "$1 $2" = "tool install" ] || exit 0
echo "$3" >> "$HOME/uv-installed"
printf '#!/bin/sh\\n' > "$HOME/{tool_dir}/${{3%%[*}}"
chmod +x "$HOME/{tool_dir}/${{3%%[*}}"
"""
    stubs = {
        "python3": f"""#!/bin/sh
[ "$1 $2" = "-m pip" ] && {{ echo "error: externally-managed-environment" >&2; exit 1; }}
exec "{sys.executable}" "$@"
""",
        # What `curl ... | sh` runs: an installer that puts uv in uv_dir.
        "curl": f"""#!/bin/sh
cat <<'INSTALLER'
cat > "$HOME/{uv_dir}/uv" <<'UV'
{uv}UV
chmod +x "$HOME/{uv_dir}/uv"
INSTALLER
""",
    }
    for name, body in stubs.items():
        stub = Path(path) / name
        stub.write_text(body)
        stub.chmod(0o755)
    result = subprocess.run(
        ["bash", str(_agent(tmp_path)), "--install"],
        capture_output=True,
        text=True,
        env={
            **_ENV,
            "PATH": path,
            "HOME": str(home),
            "CLAUDE_HOME": str(home / ".claude"),
            **{var: str(home / name) for var, name in bin_vars.items()},
        },
        timeout=120,
        check=False,
    )
    assert "could not install pipx" in result.stdout, result.stdout + result.stderr
    assert "could not install uv" not in result.stdout
    assert (home / "uv-installed").read_text().splitlines() == [
        "gptme[server,browser,telemetry]",
        "prek",
    ]
    assert "Some dependencies were auto-installed" in result.stdout


def test_pipx_in_pips_own_user_directory_is_used(tmp_path: Path) -> None:
    """On macOS pip installs to ~/Library/Python/3.X/bin, not ~/.local/bin."""
    home = tmp_path / "home"
    home.mkdir()
    base = tmp_path / "pip-user-base"
    path = _path_without(
        tmp_path, {"pipx", "uv", "gptme", "gptme-sessions", "prek", "python3", "curl"}
    )
    python = Path(path) / "python3"
    python.write_text(f"""#!/bin/sh
case "$1 $2" in
    "-m site") echo "{base}" ;;
    "-m pip")
        mkdir -p "{base}/bin"
        printf '#!/bin/sh\\necho "$@" >> "%s/pipx-calls"\\n' "$HOME" > "{base}/bin/pipx"
        chmod +x "{base}/bin/pipx" ;;
    *) exec "{sys.executable}" "$@" ;;
esac
""")
    python.chmod(0o755)
    result = subprocess.run(
        ["bash", str(_agent(tmp_path)), "--install"],
        capture_output=True,
        text=True,
        env={**_ENV, "PATH": path, "HOME": str(home), "CLAUDE_HOME": str(home / "c")},
        timeout=120,
        check=False,
    )
    assert "could not install pipx" not in result.stdout, result.stdout + result.stderr
    calls = (home / "pipx-calls").read_text().splitlines()
    assert "ensurepath" in calls
    assert "install gptme[server,browser,telemetry]" in calls


@pytest.mark.parametrize("pre_commit_on_path", [False, True])
def test_installed_tool_the_shell_does_not_find_is_told(
    tmp_path: Path, pre_commit_on_path: bool
) -> None:
    """--install also looks in ~/.local/bin. A gptme there is not installed again,
    but the summary must not say that all is well: `gptme` would not start."""
    home = tmp_path / "home"
    bindir = home / ".local" / "bin"
    bindir.mkdir(parents=True)
    tools = ["pipx", "uv", "gptme", "gptme-sessions", "prek"]
    recommended = {"tree", "jq", "gh", "shellcheck", "pre-commit"}
    path = _path_without(tmp_path, {*tools, *recommended})
    for name in recommended - (set() if pre_commit_on_path else {"pre-commit"}):
        (Path(path) / name).write_text("#!/bin/sh\n")
        (Path(path) / name).chmod(0o755)
    for name in tools:
        tool = bindir / name
        tool.write_text(f'#!/bin/sh\necho "$0 $*" >> "{home}/calls"\n')
        tool.chmod(0o755)
    result = subprocess.run(
        ["bash", str(_agent(tmp_path)), "--install"],
        capture_output=True,
        text=True,
        env={**_ENV, "PATH": path, "HOME": str(home), "CLAUDE_HOME": str(home / "c")},
        timeout=120,
        check=False,
    )
    # A pre-commit that the shell finds is enough: no word about prek then.
    told = tools[:-1] if pre_commit_on_path else tools
    assert result.stdout.count(f"add {bindir} to your PATH") == len(told)
    summary = result.stdout.split("Installed, but not on your PATH:")[1]
    assert summary.splitlines()[0].split()[1:] == told, summary
    assert result.returncode == 1
    # Nothing was installed, and a new shell would have the same PATH.
    assert "auto-installed" not in summary
    assert "All dependencies installed" not in summary
    calls = (home / "calls").read_text().splitlines()
    assert not [call for call in calls if " install " in call]


def test_memory_of_the_callers_project_is_left_alone(tmp_path: Path) -> None:
    """Started from another project, the memory bridge is still the agent's own."""
    home = tmp_path / "home"
    projects = home / ".claude" / "projects"
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    note = projects / re.sub(r"[^A-Za-z0-9]", "-", str(other)) / "memory" / "note.md"
    note.parent.mkdir(parents=True)
    note.write_text("note\n")
    script = _agent(tmp_path)
    env = {
        **_ENV,
        "HOME": str(home),
        "CLAUDE_HOME": str(home / ".claude"),
        "WORKSPACE": str(other),
    }
    result = subprocess.run(
        ["bash", str(script)],
        cwd=other,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
        check=False,
    )
    assert not (other / "memory").exists(), result.stdout
    assert note.is_file() and not note.parent.is_symlink()
    agent = script.parents[1]
    bridge = projects / re.sub(r"[^A-Za-z0-9]", "-", str(agent)) / "memory"
    assert bridge.resolve() == (agent / "memory").resolve()
