"""`comms_share_file` and `comms_save_file` in hermes (0.9.11).

On an HTTP-tools launch (`AIFY_COMMS_MCP=http`, exported by hermes-aify) hermes takes its comms tools from the
service, which cannot read or write a file on the agent's disk, and no comms process runs inside hermes. These two
run on the agent's machine through the bridge's `shared-file-cli.mjs`: the code the Claude channel serves the same
two tools with, its endpoint and its key. Hermes agents shared 49 zip files by path in the 14 days before the switch.

A stdio launch has `comms_share` with a file path from its own bridge, so these are not registered there.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from functools import cache
from pathlib import Path

#: The bridge copy beside this package: <root>/integrations/hermes-aify-plugin/aify_hermes_plugin -> <root>/mcp/stdio.
CLI = Path(__file__).resolve().parents[3] / "mcp" / "stdio" / "shared-file-cli.mjs"
TOOLSET = "aify-comms-files"
#: An upload of a large file over loopback; the service bounds the size.
TIMEOUT_S = 300

_schemas: list[dict] | None = None
_LAUNCH_NAMES = ("AIFY_LAUNCH_SERVICE", "AIFY_LAUNCH_ENDPOINT", "AIFY_LAUNCH_MCP_TRANSPORT")


def _run(args: list[str], *, env=None) -> subprocess.CompletedProcess:
    # The launcher names the Node aify-env's install keeps for itself; the one on PATH is the user's.
    node = os.environ.get("AIFY_NODE") or shutil.which("node")
    if not node:
        raise RuntimeError("no Node: AIFY_NODE is not set and node is not on PATH")
    return subprocess.run([node, str(CLI), *args], capture_output=True, text=True, encoding="utf-8",
                          timeout=TIMEOUT_S, env=env)


@cache
def _query_launch(facts: tuple[str, ...]) -> tuple[str | None, list[dict] | None]:
    # Schema loading already runs Node. Ask the same command for the decision and cache both per launch.
    try:
        env = {**os.environ, **dict(zip(_LAUNCH_NAMES, facts, strict=True))}
        result = _run(["--list", "--launch-transport"], env=env)
        if result.returncode == 0:
            answer = json.loads(result.stdout)
            if (isinstance(answer, dict) and "transport" in answer and answer["transport"] in (None, "http", "stdio")
                    and isinstance(answer.get("tools"), list)):
                return answer["transport"], answer["tools"]
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        pass
    return None, None


def _launch_info(env) -> tuple[str | None, list[dict] | None]:
    facts = tuple(env.get(name, "") for name in _LAUNCH_NAMES)
    return _query_launch(facts) if all(facts) else (None, None)


def holds_file_tools(env=os.environ) -> bool:
    transport, _ = _launch_info(env)
    return (transport or env.get("AIFY_COMMS_MCP", "").strip().lower()) == "http"


def _handler(name: str):
    def handle(args: dict, **_kw) -> str:
        try:
            result = _run([name, json.dumps(args or {})])
        except Exception as exc:  # a tool reply, never a crash of the agent's turn
            return f"{name} could not run: {exc}"
        return (result.stdout or result.stderr).strip()
    return handle


def register(ctx) -> None:  # noqa: ANN001 - hermes PluginContext
    """Register both tools on `ctx`, on every context as hermes keeps tools per plugin manager."""
    global _schemas
    if ctx is None or not holds_file_tools():
        return
    if _schemas is None:
        _, tools = _launch_info(os.environ)
        _schemas = tools if tools is not None else json.loads(_run(["--list"]).stdout)
    for schema in _schemas:
        ctx.register_tool(name=schema["name"], toolset=TOOLSET, schema=schema, handler=_handler(schema["name"]),
                          description=schema["description"])
