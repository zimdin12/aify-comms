"""Who is calling a comms tool: the `X-Aify-Agent-Id` header of the request that carried the call.

0.9.11: the service serves the comms tools to every agent, so the caller cannot come from this process's
environment the way the per-agent JS bridge read `AIFY_AGENT_ID`. The launcher writes the header for its
agent's session, beside the API key; the model never types it.

A tool that acts as its caller refuses a call without the header rather than guessing one: a wrong
identity would read another agent's inbox or send in its name.
"""

from __future__ import annotations

HEADER = "x-aify-agent-id"


class NoCaller(Exception):
    """The call arrived without a usable agent id header."""


def caller_or_none(ctx) -> str | None:
    """The caller when the request names one, for a tool that only marks the caller (`(you)`)."""
    try:
        return caller_id(ctx)
    except NoCaller:
        return None


def caller_id(ctx) -> str:
    """The agent id the request names. Raises `NoCaller` when there is no request or no header."""
    try:
        # FastMCP raises ValueError for a context outside a request, and a stdio request has no HTTP request.
        headers = ctx.request_context.request.headers
    except (AttributeError, ValueError):
        headers = None
    agent_id = ((headers.get(HEADER) if headers is not None else None) or "").strip()
    if not agent_id:
        # The runtime header selects advice only. It never supplies the caller's identity.
        if headers is not None and headers.get("x-aify-runtime") == "claude-code":
            raise NoCaller(
                "this connection names no agent. To keep this conversation, copy the local Session ID from /status, "
                "then /exit. If /status does not show it, look for the session ID in Claude's resume hint on exit. "
                "In the same project and Claude profile, run: "
                "claude-aify --aify-start-intent=start --aify-agent <agent-id> --resident --resume <session-id>"
            )
        raise NoCaller(
            f"this connection names no agent: the launcher sets the {HEADER} header for its agent; "
            "relaunch through it"
        )
    # Hermes' installed entry says `${AIFY_AGENT_ID}`, which hermes fills from the gateway's environment; a
    # hermes no launcher gave an id sends the text unexpanded.
    if "${" in agent_id:
        raise NoCaller(
            f"this connection's {HEADER} header is an unexpanded {agent_id}: this session was not started by "
            "its launcher (hermes-aify), so it has no agent id"
        )
    return agent_id
