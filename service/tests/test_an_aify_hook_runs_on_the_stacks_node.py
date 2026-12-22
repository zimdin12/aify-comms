"""aify's own hook and file tools run on the Node a launcher names in AIFY_NODE, and on PATH's `node` without one.

A launcher exports the full path of the Node aify-env's install keeps for itself. The `node` on PATH is the user's: it
may be too old, or gone after a version switch. Codex's hook keeps the plain `node` (issue #47: it runs in the thread's
shell, which can be PowerShell).
"""

import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from unittest import mock

import pytest

from service.tests._launchers import bash

REPO = Path(__file__).resolve().parents[2]
INSTALL = (REPO / "install.sh").read_text(encoding="utf-8")


def _function(name: str) -> str:
    return re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALL, re.M | re.S).group()


@pytest.fixture
def hook_commands(tmp_path):
    """The hook text each client's config really gets, written by install.sh's own functions into a private home."""
    home = tmp_path / "home"
    home.mkdir()
    lifted = "".join(_function(name) for name in (
        "is_git_bash_windows", "path_for_node", "shell_quote", "hook_command_for_node_script",
        "install_claude_hook", "install_codex_hook"))
    (tmp_path / "run.sh").write_text(
        f"set -e\nenable_codex_hooks_feature() {{ :; }}\nAIFY_BRIDGE_DIR='{(tmp_path / 'bridge').as_posix()}'\n{lifted}"
        "install_claude_hook\ninstall_codex_hook\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in os.environ.items() if key not in ("CODEX_HOME", "AIFY_NODE")}
    done = subprocess.run([bash(), (tmp_path / "run.sh").as_posix()], env={**env, "HOME": home.as_posix()},
                          capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr

    def command(file):
        found = re.findall(r'"command": ("(?:[^"\\]|\\.)*notify-check(?:[^"\\]|\\.)*")', (home / file).read_text(encoding="utf-8"))
        assert len(set(found)) == 1, found
        return json.loads(found[0])
    return {"claude": command(".claude/settings.json"), "codex": command(".codex/hooks.json")}


def test_claudes_hook_runs_on_aify_node_and_without_it_on_the_node_on_path(hook_commands, tmp_path):
    names = {}
    for name in ("stack node", "path"):
        (tmp_path / name).mkdir()
        program = tmp_path / name / "node"
        program.write_text(f"#!/bin/sh\necho 'ran by {name}'\n", encoding="utf-8", newline="\n")
        program.chmod(0o755)
        names[name] = program.as_posix()

    def run(env):
        script = f'PATH="{Path(names["path"]).parent.as_posix()}:$PATH"\n' if os.name != "nt" else \
            f'PATH="$(cygpath -u "{Path(names["path"]).parent.as_posix()}"):$PATH"\n'
        clean = {key: value for key, value in os.environ.items() if key != "AIFY_NODE"}
        return subprocess.run([bash(), "-c", script + hook_commands["claude"]], env={**clean, **env}, capture_output=True,
                              text=True).stdout.strip()
    assert run({"AIFY_NODE": names["stack node"]}) == "ran by stack node"
    assert run({}) == "ran by path"


def test_codexs_hook_text_keeps_the_plain_node(hook_commands):
    assert "AIFY_NODE" not in hook_commands["codex"]
    assert re.search(r"(^| )node ", hook_commands["codex"])


def test_the_hermes_file_tools_prefer_aify_node():
    spec = importlib.util.spec_from_file_location(
        "aify_file_tools", REPO / "integrations/hermes-aify-plugin/aify_hermes_plugin/file_tools.py")
    tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tools)
    env = {key: value for key, value in os.environ.items() if key != "AIFY_NODE"}
    for extra, on_path, expected in (({"AIFY_NODE": "/stack/node"}, "/user/node", "/stack/node"),
                                     ({"AIFY_NODE": "/stack/node"}, None, "/stack/node"),
                                     ({}, "/user/node", "/user/node"), ({"AIFY_NODE": ""}, "/user/node", "/user/node")):
        with mock.patch.dict(os.environ, {**env, **extra}, clear=True), \
                mock.patch.object(shutil, "which", return_value=on_path), \
                mock.patch.object(tools.subprocess, "run") as run:
            tools._run(["--list"])
        assert run.call_args.args[0][0] == expected
