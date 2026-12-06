"""Published MCP tool contracts from the real HTTP mount and registered JS SDK server."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
from functools import cache
from pathlib import Path

from service.tests.test_mcp_http_names_its_caller_by_header import _load_transport, _call

ROOT = Path(__file__).resolve().parents[2]
JS_LIST = ROOT / "mcp" / "stdio" / "tests" / "tool-replies" / "list-tools.mjs"


def _index(tools):
    published = {tool["name"]: tool for tool in tools}
    assert len(published) == len(tools), "duplicate tool name in tools/list"
    assert "body" in published["comms_send"]["inputSchema"]["properties"], "incomplete tools/list"
    return published


@cache
def published_tools(transport: str):
    if transport == "http":
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        response = asyncio.run(_call(_load_transport(), request, {}))
        assert response.status_code == 200, response.text
        return _index(response.json()["result"]["tools"])
    if transport == "stdio":
        env = {name: value for name, value in os.environ.items()
               if not name.upper().startswith(("AIFY_", "HARNESS_", "HERDR_"))}
        run = subprocess.run(["node", str(JS_LIST)], cwd=ROOT, env=env,
                             capture_output=True, encoding="utf-8", timeout=60)
        assert run.returncode == 0, f"stdio tools/list failed: {run.stderr}"
        return _index(json.loads(run.stdout))
    raise ValueError(f"unknown transport: {transport}")


def tool_parameters(transport: str = "stdio") -> dict[str, set[str]]:
    return {name: set(tool["inputSchema"].get("properties", {}))
            for name, tool in published_tools(transport).items()}
