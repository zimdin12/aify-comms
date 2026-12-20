# Empty optional fields over /mcp/http

The service's copy of the check in `../empty-values-2026-12-20/`. Run `python docs/evidence/empty-values-2026-12-21/check_http.py`
from the repository root, with the agent variables (`AIFY_*`, `CLAUDE_*`, `HERDR*`) unset. It calls every service tool
over the real `/mcp/http` mount, as the case's caller by header, against the tool-replies loopback service
(`service/tests/test_tool_replies_match_the_js.py`), which records each request. For each optional field it starts from
every recorded case of that tool that succeeds and calls twice: once with the field left out, once filled the way a model
fills it (`""` for a string or an enum, `0` for a number, `false` for a boolean, `[]` for a list, `{}` for an object).
Both calls must send the same requests and get the same answer.

| Tree | Filled fields | Different |
| --- | --- | --- |
| fae1133e, the bridge change before this one (`before.txt`) | 65 | 32 |
| this change (`after.txt`) | 65 | 0 |

The service copy has 65 optional fields where the bridge has 78. Its `comms_register` only edits the caller's profile,
and the caller comes from the header, not an argument. On fae1133e the same three kinds of difference appear as on the
bridge before its change:
- 6 change what happens: `comms_spawn forkFrom: ""`, `comms_register description: ""`, `comms_compact recentMessages: 0`,
  `comms_files limit: 0`, `comms_contracts limit: 0` and `comms_console_tail lines: 0`.
- 19 are refusals of `""` on an enum, on `mention`, or on a native-mode compaction field.
- 7 send `""` or `0` where a left-out field sends nothing.

`steer`, `enter` and a false `requireReply` already match there, because fae1133e changed both copies.

The service now drops `""`, `0`, `[]` and `{}` from optional fields before FastMCP validates a call
(`service/sse/empty_optionals.py`, installed in `mcp/sse_server.py`). Optional means a property the tool's published
schema does not require. `False` is a value and is kept. The step wraps the FastMCP tool manager's `call_tool`, which
FastMCP looks up on every call; a FastMCP without it fails at import.

`service/tests/test_a_model_filled_empty_optional_is_left_out.py` holds 10 cases. With the step removed from
`mcp/sse_server.py`, the six behaviour cases fail: `forkFrom`, `description`, an empty enum, `lines: 0`,
`recentMessages: 0` and `limit: 0`. The four that do not depend on the step pass. One case checks that `tools/list` is
the same as the same tools registered without the step.

Not covered: values nested inside an object are passed through as sent.
