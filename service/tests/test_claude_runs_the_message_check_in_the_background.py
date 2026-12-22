"""Claude Code must not wait for the message check, and an update must not leave the waited-for entry beside the new one.

A blocking check held every tool call up, and on a busy Windows PC it was cancelled after 3 s with its notice (#110).
Both entries together would check twice and bring the wait back. Codex keeps its blocking entry.
"""

import json
import os
from pathlib import Path
import re
import subprocess

from service.tests._launchers import bash

INSTALL = (Path(__file__).resolve().parents[2] / "install.sh").read_text(encoding="utf-8")
FUNCTIONS = ("is_git_bash_windows", "path_for_node", "shell_quote", "hook_command_for_node_script", "install_claude_hook",
             "install_codex_hook")


def _checks(file: Path) -> list[dict]:
    groups = json.loads(file.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
    return [hook for group in groups for hook in group["hooks"] if "notify-check" in hook["command"]]


def test_an_update_replaces_the_blocking_entry_and_keeps_the_users_own_hook(tmp_path):
    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    old = {"type": "command", "command": "node /old/notify-check.js", "timeout": 3}
    own = {"matcher": "Bash", "hooks": [{"type": "command", "command": "my-own-hook"}]}
    settings.write_text(json.dumps({"hooks": {"PostToolUse": [{"matcher": ".*", "hooks": [old]}, own]}}), encoding="utf-8")
    lifted = "".join(re.search(rf"^{name}\(\) \{{\n.*?^\}}\n", INSTALL, re.M | re.S).group() for name in FUNCTIONS)
    script = tmp_path / "run.sh"
    script.write_text(f"set -e\nenable_codex_hooks_feature() {{ :; }}\nAIFY_BRIDGE_DIR=/new/bridge\n{lifted}"
                      "install_claude_hook\ninstall_claude_hook\ninstall_codex_hook\n", encoding="utf-8", newline="\n")
    env = {key: value for key, value in os.environ.items() if key != "CODEX_HOME"}
    done = subprocess.run([bash(), script.as_posix()], env={**env, "HOME": tmp_path.as_posix()}, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr

    [check] = _checks(settings)
    assert "/new/bridge/notify-check.js" in check["command"].replace("\\", "/")
    assert check["async"] is True
    assert own in json.loads(settings.read_text(encoding="utf-8"))["hooks"]["PostToolUse"]
    [codex] = _checks(tmp_path / ".codex/hooks.json")
    assert "async" not in codex
