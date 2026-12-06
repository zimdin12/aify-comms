"""Compare what the HTTP and stdio servers actually publish in tools/list."""

import json
from copy import deepcopy
from pathlib import Path

from service.tests.tool_schemas import published_tools

CASES = Path(__file__).resolve().parents[2] / "mcp" / "stdio" / "tests" / "tool-replies" / "cases"

# Stdio has the local host's facts and filesystem. HTTP edits only the header caller's profile.
STDIO_ONLY = {
    ("comms_share", "filePath"),
    *(("comms_register", name) for name in (
        "appServerUrl", "cwd", "instructions", "launchMode", "machineId", "managedBy", "model", "runtime",
        "sessionHandle", "sessionMode",
    )),
}
DESCRIPTION_DIFFERENCES = {
    "comms_register": "stdio registers the host runtime; HTTP edits the caller's profile",
    "comms_share": "stdio can read a path on the local machine; HTTP cannot",
}


def caller_arguments():
    # The replay fixtures already identify which stdio fields carry the author, not a target.
    return {("comms_register", "agentId")} | {
        (case["tool"], name)
        for path in CASES.glob("*.json")
        for case in json.loads(path.read_text(encoding="utf-8"))
        for name in case.get("callerArgs", ())
    }


def enum_values(schema):
    if isinstance(schema, dict):
        return set(schema.get("enum", ())) | set().union(*(enum_values(v) for v in schema.values()))
    if isinstance(schema, list):
        return set().union(*(enum_values(v) for v in schema))
    return set()


def differences(http, stdio):
    http_only, stdio_only, shared = set(), set(), set()
    for name in http.keys() & stdio.keys():
        h = http[name]["inputSchema"]
        s = stdio[name]["inputSchema"]
        hp, sp = h.get("properties", {}), s.get("properties", {})
        http_only.update((name, key) for key in hp.keys() - sp.keys())
        stdio_only.update((name, key) for key in sp.keys() - hp.keys())
        h_required, s_required = set(h.get("required", ())), set(s.get("required", ()))
        for key in hp.keys() & sp.keys():
            if (key in h_required) != (key in s_required):
                shared.add((name, key, "required"))
            if enum_values(hp[key]) != enum_values(sp[key]):
                shared.add((name, key, "allowed values"))
    return http_only, stdio_only, shared


def test_tools_publish_the_same_contract_except_for_caller_and_host_inputs():
    http, stdio = published_tools("http"), published_tools("stdio")
    assert len(http) >= 30 and http.keys() == stdio.keys()
    assert ("comms_send", "from") in caller_arguments()
    http_only, stdio_only, shared = differences(http, stdio)
    assert not http_only, sorted(http_only)
    assert stdio_only == STDIO_ONLY | caller_arguments()
    assert not shared, sorted(shared)


def test_shared_descriptions_only_differ_for_a_transport_capability():
    http, stdio = published_tools("http"), published_tools("stdio")
    observed = {name for name in http.keys() & stdio.keys() if
                http[name]["description"].split() != stdio[name]["description"].split()}
    assert observed == DESCRIPTION_DIFFERENCES.keys()


def test_a_shared_parameter_drift_is_detected_in_the_published_inventory():
    http, stdio = published_tools("http"), published_tools("stdio")
    altered = deepcopy(http)
    altered["comms_send"]["inputSchema"]["required"].remove("body")
    assert differences(http, stdio)[2] == set()
    assert differences(altered, stdio)[2] == {("comms_send", "body", "required")}
