"""The service's copy of the bridge's empty-value rule (`mcp/stdio/empty-optionals.mjs`).

A model with nothing for an optional field often sends it anyway, empty: "" for a string or an enum, 0 for a
number, [] for a list, {} for an object. Every comms tool means "left out" by those, so they are dropped before
FastMCP validates the call. Which fields are optional is read from each tool's published schema (a property not in
`required`), never from a list of names. `False` is a value and is kept; so is a required field, whatever it holds.
"""

from __future__ import annotations

from typing import Any


def is_empty_value(value: Any) -> bool:
    """True for "", 0, [] and {}. A bool is never empty: False is a value, even though Python counts it as 0."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return value == 0
    return value == "" or value == [] or value == {}


def without_empty_optionals(arguments: dict[str, Any] | None, schema: dict[str, Any]) -> dict[str, Any] | None:
    """`arguments` without the empty values of the properties `schema` does not require."""
    if not isinstance(arguments, dict):
        return arguments
    required = set(schema.get("required") or [])
    optional = set(schema.get("properties") or {}) - required
    return {name: value for name, value in arguments.items() if not (name in optional and is_empty_value(value))}


def leave_out_empty_optionals(server) -> None:
    """Drops empty optional values from every call to `server`'s tools before FastMCP validates it.

    FastMCP hands each call to its tool manager's `call_tool(name, arguments, ...)`, looked up per call, and validates
    there; the published schemas are untouched. A FastMCP without that step fails here, at import, not at the first call.
    """
    manager = getattr(server, "_tool_manager", None)
    call_tool = getattr(manager, "call_tool", None)
    if call_tool is None or not callable(getattr(manager, "get_tool", None)):
        raise RuntimeError("this FastMCP has no tool manager call step to leave out empty values before")

    async def call_without_empty_optionals(name, arguments, *args, **kwargs):
        tool = manager.get_tool(name)
        if tool is not None:
            arguments = without_empty_optionals(arguments, tool.parameters)
        return await call_tool(name, arguments, *args, **kwargs)

    manager.call_tool = call_without_empty_optionals
