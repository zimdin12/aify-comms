"""A model with nothing for an optional field often sends it anyway, empty. Each case is one way that changed what
the service's `/mcp/http` tools sent before the empty values were left out at the edge (`service/sse/empty_optionals.py`,
installed by `mcp/sse_server.py`). Every call goes through the real mount, as the case's caller by header, against the
tool-replies loopback recorder, so the assertion is on the request the service would have received.
"""

import asyncio
import importlib.util
import json

import pytest

from service.sse import api_client
from service.sse.empty_optionals import is_empty_value, leave_out_empty_optionals, without_empty_optionals
from service.tests.test_tool_replies_match_the_js import CALLER, SSE_SERVER, FakeService, _call, load_cases

CASES = {param.values[0]["name"]: param.values[0] for param in load_cases()}
SPAWN = "spawn on the first host that can claim it"
SEND = "a request queued for one, another not started; defaults in the body; the reply note"


def _transport():
    spec = importlib.util.spec_from_file_location("sse_server_empty_optionals", SSE_SERVER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def service():
    fake = FakeService()
    previous = api_client._BASE_URL
    api_client._BASE_URL = f"{fake.url}/api/v1"
    yield fake
    api_client._BASE_URL = previous
    fake.server.shutdown()


def call(service, case_name, **overrides):
    """The recorded case `case_name` with `overrides` laid over its arguments, its caller arguments left to the header."""
    case = CASES[case_name]
    args = {k: v for k, v in (case.get("args") or {}).items() if k not in (case.get("callerArgs") or [])}
    service.routes, service.requests = case.get("routes") or {}, []
    result = asyncio.run(_call(_transport(), case["tool"], {**args, **overrides}))
    return service.requests, "\n".join(p.get("text", "") for p in result.get("content", [])), bool(result.get("isError"))


def test_an_empty_fork_source_spawns_ordinarily_instead_of_taking_the_fork_path(service):
    requests, _, _ = call(service, SPAWN, forkFrom="")
    assert f"{requests[0]['method']} {requests[0]['path']}" == "GET /environments", "an ordinary spawn first reads the hosts"
    assert all("forkFrom" not in (r["body"] or {}) for r in requests), "no request names a fork source"


def test_an_empty_description_keeps_the_stored_one(service):
    service.routes, service.requests = {"PATCH /agents/agent-a/profile": {"body": {"ok": True}}}, []
    asyncio.run(_call(_transport(), "comms_register", {"role": "coder", "description": ""}))
    assert "description" not in service.requests[0]["body"], "a description sent empty would clear the stored one"


def test_an_empty_enum_is_the_default_not_a_refusal(service):
    requests, text, is_error = call(service, SEND, priority="")
    assert not is_error, text
    assert requests[0]["body"]["priority"] == "normal"


def test_a_zero_under_a_minimum_of_one_is_the_default_not_a_refusal(service):
    requests, text, _ = call(service, "a live console, rebuilt after a restart", lines=0)
    assert requests and requests[0]["path"] == "/agents/agent-b/console?lines=40", text


def test_zero_recent_messages_asks_for_the_default_brief(service):
    requests, _, _ = call(service, "handoff to the same id, from the liveliest session", recentMessages=0)
    brief = next(r for r in requests if "/compact/handoff-brief" in r["path"])
    assert "recentMessages" not in brief["path"], brief["path"]


def test_a_zero_files_limit_lists_the_default_page(service):
    _, text, _ = call(service, "files: all", limit=0)
    assert "showing 1 of" not in text, text


def test_CONTROL_a_required_field_sent_empty_reaches_the_service_as_sent(service):
    requests, _, _ = call(service, SEND, subject="")
    assert requests[0]["body"]["subject"] == ""


def test_only_the_empty_values_of_optional_fields_are_dropped_and_false_is_a_value():
    for value in ("", 0, 0.0, [], {}):
        assert is_empty_value(value), repr(value)
    for value in (False, None, " ", 1, ["x"], {"a": 1}):
        assert not is_empty_value(value), repr(value)
    schema = {"properties": {"a": {}, "b": {}, "c": {}, "need": {}}, "required": ["need"]}
    assert without_empty_optionals({"a": "", "b": False, "c": 0, "need": ""}, schema) == {"b": False, "need": ""}


def test_a_server_with_no_tool_manager_step_fails_at_start():
    with pytest.raises(RuntimeError, match="no tool manager call step"):
        leave_out_empty_optionals(object())


def test_the_published_schemas_are_the_ones_the_tools_declare():
    """The step changes calls, not tools/list: the same tools registered without it publish the same list."""
    from mcp.server.fastmcp import FastMCP

    served = _transport()
    bare = FastMCP("bare")
    for module in served.TOOL_MODULES:
        module.register(bare)
    def listing(server):
        return [json.loads(tool.model_dump_json()) for tool in asyncio.run(server.list_tools())]
    assert listing(served.mcp_server) == listing(bare)


assert CALLER == "agent-a", "the register case above names the caller's profile path"
