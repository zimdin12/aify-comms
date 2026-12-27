"""The service's copy of the bridge's empty-value rule (`mcp/stdio/empty-optionals.mjs`).

A model with nothing for an optional field often sends it anyway, empty: "" for a string or an enum, 0 for a
number, [] for a list, {} for an object. Every comms tool means "left out" by those, so they are dropped before
the SDK validates the call. Which fields are optional is read from each tool's published schema (a property not in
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
