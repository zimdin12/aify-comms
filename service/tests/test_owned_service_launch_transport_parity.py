"""One set of launch facts drives the real JS and Hermes transport readers."""

import importlib.util
import json
import os
from pathlib import Path
import subprocess


REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "integrations/hermes-aify-plugin/aify_hermes_plugin/file_tools.py"
OWNED = {"AIFY_LAUNCH_SERVICE": "aify-comms", "AIFY_LAUNCH_ENDPOINT": "https://fixture.invalid:8800/base",
         "AIFY_LAUNCH_MCP_TRANSPORT": "http"}


def test_hermes_and_js_select_transport_from_the_same_launch_facts(tmp_path, subtests, monkeypatch):
    cases = [
        ("owned HTTP", OWNED, True),
        ("owned stdio beats old HTTP", {**OWNED, "AIFY_LAUNCH_MCP_TRANSPORT": "stdio", "AIFY_COMMS_MCP": "HTTP "}, False),
        ("old HTTP", {"AIFY_COMMS_MCP": "HTTP "}, True),
        ("old stdio", {"AIFY_COMMS_MCP": "stdio"}, False),
        ("foreign HTTP", {**OWNED, "AIFY_LAUNCH_SERVICE": "fixture-other"}, False),
        ("foreign stdio leaves old HTTP", {**OWNED, "AIFY_LAUNCH_SERVICE": "fixture-other",
                                           "AIFY_LAUNCH_MCP_TRANSPORT": "stdio", "AIFY_COMMS_MCP": "HTTP "}, True),
    ]
    cases.extend((f"missing {name}", {k: v for k, v in OWNED.items() if k != name}, False) for name in OWNED)
    cases.append(("unknown transport", {**OWNED, "AIFY_LAUNCH_MCP_TRANSPORT": "unknown"}, False))
    for label, endpoint in (
        ("invalid scheme", "file:///fixture"),
        ("missing host", "https:///"),
        ("named userinfo", "https://fixture@fixture.invalid"),
        ("empty userinfo", "https://@fixture.invalid"),
        ("invalid port", "https://fixture.invalid:65536"),
        ("invalid numeric host", "https://256.256.256.256"),
        ("embedded space", "https://fixture.invalid/a b"),
        ("backslash", "https://fixture.invalid\\base"),
    ):
        cases.append((label, {**OWNED, "AIFY_LAUNCH_ENDPOINT": endpoint}, False))
    cases.append(("valid IPv6", {**OWNED, "AIFY_LAUNCH_ENDPOINT": "http://[::1]:8800"}, True))

    spec = importlib.util.spec_from_file_location("fixture_hermes_file_tools", PLUGIN)
    plugin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(plugin)
    system = {name: value for name, value in os.environ.items()
              if name.upper() in {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "SYSTEMDRIVE"}}
    system.update(dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(tmp_path)))
    for name in set(os.environ) - system.keys():
        monkeypatch.delenv(name)
    for name, value in system.items():
        monkeypatch.setenv(name, value)
    child = subprocess.run(
        ["node", "--input-type=module", "-e", """
          import { holdsResidentDuties } from './resident-duties.mjs';
          const inputs = JSON.parse(process.argv[1]);
          console.log(JSON.stringify(inputs.map(env => holdsResidentDuties(env))));
        """, json.dumps([env for _, env, _ in cases])],
        cwd=REPO / "mcp/stdio", capture_output=True, text=True, check=True,
        env={**system, **dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP"), str(tmp_path))},
    )
    for (label, env, expected), js in zip(cases, json.loads(child.stdout), strict=True):
        with subtests.test(case=label):
            assert (js, plugin.holds_file_tools(env)) == (expected, expected), "(JS, Hermes) must both match the contract"
