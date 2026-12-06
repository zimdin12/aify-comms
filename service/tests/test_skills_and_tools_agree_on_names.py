"""The calls agents are taught must match what their MCP server publishes."""

import re
from pathlib import Path

from service.tests.tool_schemas import published_tools

ROOT = Path(__file__).resolve().parents[2]
SKILL_MENTION = re.compile(r"\bcomms_[a-z0-9_]+\b")
# Complete keyword examples can wrap across lines and have punctuation inside quoted subjects.
_QUOTED = r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*' '''.strip()
SKILL_CALL = re.compile(rf"\b(comms_[a-z0-9_]+)\(((?:{_QUOTED}|[^()\"'])*?)\)")
KWARG = re.compile(r"(?:^|,)\s*([A-Za-z_][A-Za-z0-9_]*)\s*=")
SCOPE = re.compile(r"^<!-- comms-transport: (\w+) -->\s*$", re.MULTILINE)


def skill_files():
    return sorted(path for mirror in (".agents", ".claude") for path in ROOT.glob(f"{mirror}/skills/**/*.md"))


def skill_calls(text):
    transport, start = "http", 0
    for marker in [*SCOPE.finditer(text), None]:
        end = marker.start() if marker else len(text)
        for call in SKILL_CALL.finditer(text, start, end):
            args = re.sub(_QUOTED, '""', call.group(2))
            yield transport, call.group(1), set(KWARG.findall(args)), text.count("\n", 0, call.start()) + 1
        if marker:
            transport, start = marker[1], marker.end()


def violations(call, schemas):
    _, name, args, _ = call
    if name not in schemas:
        return [f"unknown tool {name}"]
    schema = schemas[name]["inputSchema"]
    return ([f"undeclared {k}" for k in sorted(args - schema.get("properties", {}).keys())]
            + [f"missing {k}" for k in sorted(set(schema.get("required", ())) - args)])


def test_examples_use_published_parameters_for_their_transport():
    files = skill_files()
    schemas = {side: published_tools(side) for side in ("http", "stdio")}
    seen, errors = set(), []
    assert len(files) > 10
    for file in files:
        for call in skill_calls(file.read_text(encoding="utf-8")):
            side, name, args, line = call
            assert side in schemas, f"unknown skill transport {side} ({file.relative_to(ROOT)}:{line})"
            if name == "comms_send" and "body" in args:
                seen.add(side)
            for problem in violations(call, schemas[side]):
                errors.append(f"{file.relative_to(ROOT)}:{line}: {side} {name}: {problem}")
    assert not errors, "\n" + "\n".join(errors)
    assert seen == schemas.keys(), "missing a real send example for one transport"


def test_every_tool_mentioned_in_skills_is_published_and_every_tool_is_taught():
    http, stdio = published_tools("http"), published_tools("stdio")
    declared = http.keys() | stdio.keys()
    named = {name for path in skill_files() for name in SKILL_MENTION.findall(path.read_text(encoding="utf-8"))}
    assert len(declared) >= 30 and "comms_send" in named
    assert named == declared, f"unregistered mentions: {named - declared}; not taught: {declared - named}"


def test_the_example_gate_detects_wrong_caller_arguments():
    valid = 'comms_send(to="peer", type="info", subject="A ) and, equals=value",\n body="answer")'
    wrong_http = valid.replace('to=', 'from="me", to=', 1)
    http, stdio = published_tools("http"), published_tools("stdio")
    scope = '<!-- comms-transport: stdio -->\n'
    examples = list(skill_calls(valid + "\n" + wrong_http + "\n" + scope + valid + "\n" + wrong_http))
    assert [side for side, *_ in examples] == ["http", "http", "stdio", "stdio"]
    assert [violations(call, {"http": http, "stdio": stdio}[call[0]]) for call in examples] == [
        [], ["undeclared from"], ["missing from"], [],
    ]
