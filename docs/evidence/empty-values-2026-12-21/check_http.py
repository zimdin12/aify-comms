"""Every service comms tool over the real `/mcp/http` mount, once with an optional field left out and once with it
filled the way a model fills it: "" for a string (an enum included), 0 for a number, false for a boolean, [] for a
list, {} for an object. The service behind the tools is the tool-replies loopback recorder
(`service/tests/test_tool_replies_match_the_js.py`), so each call records the requests that reach the service as well
as the answer. A filled field must make the same requests and get the same answer as the field left out.

Each tool starts from every recorded tool-replies case of it that succeeds (comms_register, which has none, from
REGISTER below), with the case's caller arguments dropped, since the service names the caller by header. A field the
case already sets is compared as the case without it against the case with it emptied.

Usage, from the repository root: python docs/evidence/empty-values-2026-12-21/check_http.py [tool]
"""

import asyncio
import importlib.util
import json
import logging
import sys
from pathlib import Path

import httpx
from fastapi import FastAPI

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from service.sse import api_client  # noqa: E402
from service.tests import test_tool_replies_match_the_js as replay  # noqa: E402

REGISTER = {
    "name": "register a profile", "tool": "comms_register", "args": {"role": "coder"},
    "routes": {"PATCH /agents/agent-a/profile": {"body": {"ok": True}}},
}


def filler(schema):
    """The empty value a model sends for an optional field it has nothing for."""
    types = {schema.get("type")} | {option.get("type") for option in schema.get("anyOf") or []}
    if "string" in types or schema.get("enum") or any(o.get("enum") for o in schema.get("anyOf") or []):
        return ""
    if types & {"integer", "number"}:
        return 0
    if "boolean" in types:
        return False
    if "array" in types:
        return []
    if "object" in types:
        return {}
    return None


def transport():
    """The service's `/mcp/http` module, loaded as the service loads it (by path)."""
    spec = importlib.util.spec_from_file_location("sse_server_empty_values", replay.SSE_SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def once(client, service, case, args):
    """One tools/call over the mount, as the case's caller by header: what reached the service, and the answer."""
    service.routes, service.requests = case.get("routes") or {}, []
    response = await client.post(
        "/mcp/http", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": case["tool"], "arguments": args}},
        headers={"accept": "application/json, text/event-stream", "x-aify-agent-id": replay.CALLER})
    result = json.loads(response.text)["result"]
    return {"requests": service.requests, "text": "\n".join(p.get("text", "") for p in result.get("content", [])),
            "isError": bool(result.get("isError"))}


def change(left, filled):
    """The first request that differs, by its changed body keys, or else the answer."""
    for a, b in zip(left["requests"] + [None] * 9, filled["requests"] + [None] * 9):
        if a == b:
            continue
        if not a or not b or (a["method"], a["path"]) != (b["method"], b["path"]):
            name = lambda r: f"{r['method']} {r['path']}" if r else "nothing"  # noqa: E731
            return f"asked {name(b)} instead of {name(a)}"
        ab, bb = a.get("body") or {}, b.get("body") or {}
        keys = sorted(k for k in set(ab) | set(bb) if ab.get(k) != bb.get(k))
        return f"{b['method']} {b['path']} body " + ", ".join(f"{k}: {json.dumps(ab.get(k))} -> {json.dumps(bb.get(k))}" for k in keys)
    answer = filled["text"].split("\n")[0][:140]
    return f"refused: {answer}" if filled["isError"] and not left["isError"] else f"answered: {answer}"


async def main(only=None):
    logging.disable(logging.INFO)
    service = replay.FakeService()
    api_client._BASE_URL = f"{service.url}/api/v1"
    server = transport()
    app = FastAPI()
    async with server.setup_mcp_server(app), httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8800") as client:
        return await check(server, client, service, only)


async def check(server, client, service, only):
    tools = await server.mcp_server.list_tools()
    cases = [param.values[0] for param in replay.load_cases()]
    found, fields, calls = [], 0, 0
    for tool in tools:
        if only and tool.name != only:
            continue
        bases = [REGISTER] if tool.name == "comms_register" else [c for c in cases if c["tool"] == tool.name and not c["isError"]]
        if not bases:
            found.append(f"FAIL {tool.name}: no successful case to start from")
            continue
        required = set(tool.inputSchema.get("required") or [])
        for name, schema in (tool.inputSchema.get("properties") or {}).items():
            value = filler(schema)
            if name in required or value is None:
                continue
            fields += 1
            for base in bases:
                args = {k: v for k, v in (base.get("args") or {}).items() if k not in (base.get("callerArgs") or []) and k != name}
                left = await once(client, service, base, args)
                filled = await once(client, service, base, {**args, name: value})
                calls += 2
                if left == filled:
                    continue
                kind = "REFUSED" if filled["isError"] and not left["isError"] else "DIFFERS"
                found.append(f'{kind} {tool.name}.{name}={json.dumps(value)} (case "{base["name"]}"): {change(left, filled)}')
                break
    for line in found:
        print(line)
    print(f"{fields} filled fields over {only or f'{len(tools)} tools'} ({calls} calls); "
          f"{len(found)} answered or asked differently from the field left out")
    service.server.shutdown()
    return 0 if not found else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else None)))
