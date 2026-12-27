"""The Windows .cmd beside a launcher is written, kept, refused and removed by the pinned aify-wrapper's helper.

The real installer renders into an owned folder. The helper's own rules (which bytes are ours) are aify-wrapper's tests;
these fail when install.sh stops calling it, writes a second version itself, or ignores its refusal.
"""
import os
import re
import subprocess
import sys

import pytest

from service.tests._launchers import NOWHERE_URL, REPO, bash, render_into

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="launchers get a .cmd only on Windows")
INSTALL = (REPO / "install.sh").read_text(encoding="utf-8")


def function(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALL, re.M | re.S)[0]


@pytest.fixture
def folders(tmp_path):
    out, home = tmp_path / "Järve tools", tmp_path / "home"
    out.mkdir()
    home.mkdir()
    return out, home


def earlier_command(name: str) -> bytes:
    """What this installer wrote until aify-wrapper#74: Git's usr/bin bash, as `command -v bash` names it."""
    path = subprocess.run([bash(), "-c", 'cygpath -w "$(command -v bash)"'], capture_output=True, text=True, check=True).stdout.strip()
    return "\r\n".join(["@echo off", "setlocal", f'for %%I in ("{path}") do set "AIFY_BASH_DIR=%%~dpI"',
                        'set "PATH=%AIFY_BASH_DIR%;%AIFY_BASH_DIR%..\\usr\\bin;%AIFY_BASH_DIR%..\\..\\bin;%PATH%"',
                        f'"{path}" "%~dp0{name}" %*', 'set "AIFY_EXIT=%ERRORLEVEL%"', "endlocal & exit /b %AIFY_EXIT%", ""]).encode()


def test_a_new_launcher_gets_its_command_and_an_earlier_one_stays_as_it_is(folders):
    out, home = folders
    command = out / "codex-aify.cmd"
    render_into("codex", out, home)
    assert b'"%~dp0codex-aify" %*' in command.read_bytes()
    command.write_bytes(earlier_command("codex-aify"))
    os.utime(command, (1, 1))
    render_into("codex", out, home)
    assert command.read_bytes() == earlier_command("codex-aify")
    assert command.stat().st_mtime == 1, "a command that is already right was written again"


def test_an_unrelated_command_stops_the_render_before_the_launcher(folders):
    out, home = folders
    command = out / "codex-aify.cmd"
    command.write_bytes(b"@echo unrelated\r\n")
    with pytest.raises(AssertionError, match="codex-aify.cmd is not ours"):
        render_into("codex", out, home)
    assert command.read_bytes() == b"@echo unrelated\r\n"
    assert not (out / "codex-aify").exists()


@pytest.mark.parametrize("ours", [True, False])
def test_removing_the_claude_launcher_removes_only_our_command(tmp_path, ours):
    bins = tmp_path / ".local" / "bin"
    bins.mkdir(parents=True)
    launcher, command = bins / "claude-aify", bins / "claude-aify.cmd"
    launcher.write_text("#!/bin/bash\n", encoding="utf-8")
    command.write_bytes(earlier_command("claude-aify") if ours else b"@echo unrelated\r\n")
    script = "\n".join([*map(function, ("is_git_bash_windows", "path_for_node", "launcher_cmd", "remove_claude_wrapper")), "remove_claude_wrapper"])
    done = subprocess.run([bash(), "-c", script], capture_output=True, text=True,
                          env={**os.environ, "HOME": tmp_path.as_posix(), "SCRIPT_DIR": REPO.as_posix()})
    assert done.returncode == (0 if ours else 78), done.stderr
    assert (launcher.exists(), command.exists()) == ((False, False) if ours else (True, True))


def test_this_installer_writes_only_its_own_two_commands():
    assert re.findall(r'^\s*install_windows_cmd_shim "([^"]+)"', INSTALL, re.M) == ["aify-comms", "aify-doctor"]
