"""Compacting an agent: typing its runtime's own command, or briefing a fresh session.

HTTP only. What is allowed, which command, and what a handoff brief says are decided in
`service/api_core/compaction.py`; this module gathers the facts those functions take.

  POST /agents/{id}/compact/native        type the runtime's compaction command into the live console; for an
                                          agent in a turn, record it and type it at its next idle prompt
  GET  /agents/{id}/compact/native        that request's state: deferred, queued, written, dropped or unknown
  GET  /agents/{id}/compact/handoff-brief the first message for a handoff's fresh session

The handoff itself is still a spawn request its caller posts (`comms_compact`, the dashboard's
Compact form), so the spawn path stays the one path; what moved here is the TEXT, which both callers
built separately and differently until 0.7.5.
"""

from __future__ import annotations

from fastapi import HTTPException, Query, Request
from pydantic import BaseModel, Field

from service.api_core import deferred_compaction
from service.api_core.agent_terminal_ops import _resolve_live_console_terminal
from service.api_core.compaction import (
    HOST_CANNOT_GUARD,
    MAX_RECENT_MESSAGES,
    NO_LIFETIME,
    NOT_THE_LIVE_SESSION,
    NativeCompactTarget,
    decide_native_compact,
    goes_through_guard,
    handoff_brief,
    native_compact_command,
    recent_messages_count,
    transcript_location,
)
from service.api_core.console_write import queue_console_input, require_console_caller
from service.api_core.operator_authz import refuse_an_unproven_operator_claim
from service.api_core.refusal_counts import Path, refusals
from service.api_core.routing import domain_router
from service.api_core.switched_view import view_for
from service.api_core.ws import _get_ws
from service.db import get_db

# Imported for the ANNOTATION: under postponed evaluation a missing one demotes the body to a query
# parameter and the endpoint 422s at request time.
from service.models import AgentNativeCompactRequest

router = domain_router()


class ReconnectRequest(BaseModel):
    terminalId: str = Field(min_length=1)
    lifetime: str = Field(min_length=1)
    requestId: str = Field(min_length=1, max_length=64)


@router.post("/agents/{agent_id}/mcp/reconnect")
async def reconnect_tools(agent_id: str, req: ReconnectRequest):
    """The HTTP channel reports one recovery. Only the current guarded console is eligible."""
    from service.api_core.mcp_recovery import request_reconnect

    db = await get_db()
    try:
        return await request_reconnect(db, agent_id, req.terminalId, req.lifetime, req.requestId)
    finally:
        await db.close()


@router.post("/agents/{agent_id}/compact/native")
async def post_agent_native_compact(agent_id: str, req: AgentNativeCompactRequest, request: Request):
    """Type the runtime's compaction command into a managed agent's live console, then Enter.

    Refused, and nothing queued, unless the agent is managed, its runtime has a verified command and
    it has a live TUI console without a prompt on it. In a turn it waits for the turn to end, when its
    host can check that. `ok` means QUEUED or DEFERRED: whether the runtime compacted is read on its
    console, as with any console input.
    """
    # `dashboard` is let through unregistered below, so it must be the operator.
    refuse_an_unproven_operator_claim(req.from_, request, action="compacting an agent as the operator")
    db = await get_db()
    try:
        agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        caller = await require_console_caller(db, req.from_, allow_dashboard=True)
        terminal = await _resolve_live_console_terminal(db, agent_id)
        view = await view_for(db, agent_row)
        status = view.status
        decision = decide_native_compact(NativeCompactTarget(
            failed_at_rest=view.failed_at_rest,
            agent_id=agent_id,
            session_mode=str(agent_row["session_mode"] or ""),
            runtime=str(agent_row["runtime"] or ""),
            status=str(status or ""),
            terminal_id=str(terminal["id"] or "") if terminal else "",
            terminal_command=str(terminal["command"] or "") if terminal else "",
            requested_session_id=str(req.sessionId or ""),
            terminal_session_id=str(terminal["session_id"] or "") if terminal else "",
        ))
        if goes_through_guard(decision, caller=caller, agent_id=agent_id):
            return await _defer(db, agent_id, caller, terminal, native_compact_command(agent_row["runtime"]))
        if not decision.allowed:
            refusals.count(Path.NATIVE_COMPACT, decision.refused, agent_id)
            return {"ok": False, "refused": decision.refused, "status": status, "message": decision.message}
        if not db.in_transaction:
            await db.execute("BEGIN IMMEDIATE")
        waiting = await deferred_compaction.active_for_compaction(db, agent_id, terminal)
        # Typed now, so a request that was waiting to type it is done with.
        superseded = await deferred_compaction.drop_for_agent(
            db, agent_id, deferred_compaction.SUPERSEDED, f"{caller} compacted the agent at its prompt first")
        if waiting and not superseded and waiting["terminal_id"] == terminal["id"]:
            # Its host already holds that request's command: typing another would compact twice.
            await deferred_compaction.join(db, waiting, caller)
            await db.commit()
            return await _answer(db, agent_id, waiting["id"], decision.command, duplicate=True)
        control_id = await queue_console_input(
            db, terminal, caller=caller, body=decision.command + "\r", purpose="native-compact",
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal["id"], "action": "input"})
        return {
            "ok": True,
            "queued": True,
            "command": decision.command,
            "terminalId": terminal["id"],
            "controlId": control_id,
            "note": (
                f"QUEUED {decision.command}, not confirmed: the bytes reach the PTY, and whether the "
                "runtime compacted shows on its console (comms_console_tail)."
            ),
        }
    finally:
        await db.close()


_DEFER_REFUSALS = {
    NOT_THE_LIVE_SESSION: "the console was replaced while this request was on its way; ask again",
    HOST_CANNOT_GUARD: ("its host's aify-env does not check that this runtime is idle as it types, so the command could "
                        "land in a newer turn; {retry}"),
    NO_LIFETIME: ("no attach receipt from its host binds this console to the agent's one running process, so the write "
                  "cannot name it; {retry}"),
}


async def _defer(db, agent_id: str, caller: str, terminal, command: str) -> dict:
    """Admit `caller`'s request to compact the agent at its next idle prompt, then settle it once: a publication that
    landed between the status read and the admission would otherwise leave it waiting for the next one. The answer is
    the request read back by its id afterwards, so a publication settling it concurrently is reported as it is."""
    request_id, created, refusal = await deferred_compaction.admit_compaction(
        db, agent_id=agent_id, caller=caller, terminal=terminal, command=command)
    if refusal:
        refusals.count(Path.NATIVE_COMPACT, refusal, agent_id)
        retry = "compact it from another agent once it is idle" if caller == agent_id else "ask again once it is idle"
        return {"ok": False, "refused": refusal,
                "message": f"{_DEFER_REFUSALS[refusal].format(retry=retry)}; nothing was recorded."}
    await deferred_compaction.settle(db, agent_id)
    return await _answer(db, agent_id, request_id, command, duplicate=not created)


async def _answer(db, agent_id: str, request_id: str, command: str, *, duplicate: bool) -> dict:
    """What the request is now, read back by its id."""
    request = await deferred_compaction.read(db, request_id)
    return {
        "ok": request["state"] != deferred_compaction.DROPPED,
        "deferred": request["state"] == deferred_compaction.DEFERRED,
        "duplicate": duplicate,
        "command": command,
        "terminalId": request["terminalId"],
        "controlId": request["controlId"],
        "message": request["message"],
        "request": request,
        "note": (
            f"DEFERRED {command}, not queued: it is typed into this console once its turn ends at the idle prompt, "
            f"and dropped if the console is stopped or replaced first. Read it with GET /agents/{agent_id}/compact/native."
            if request["state"] == deferred_compaction.DEFERRED else
            f"QUEUED {command} as guarded input (control {request['controlId']}): its host types it only while this "
            "process is idle at its prompt. Written is not compacted."
            if request["state"] == deferred_compaction.QUEUED else
            f"WRITTEN {command}: its host typed it while this process was idle at its prompt. Written is not compacted; "
            "whether it compacted shows on its console (comms_console_tail)."
            if request["state"] == deferred_compaction.WRITTEN else
            f"UNKNOWN {command}: {request['message']}. It is not typed again; check its console (comms_console_tail) "
            "to see whether it ran."
            if request["state"] == deferred_compaction.UNKNOWN else
            f"{request['state'].upper()}: {request['message'] or request['controlId']}"
        ),
    }


@router.get("/agents/{agent_id}/compact/native")
async def get_agent_native_compact(agent_id: str):
    """The agent's newest native compaction request: deferred, queued, written, dropped or unknown. A read: it settles
    nothing, so a request is only ever typed on a state change."""
    db = await get_db()
    try:
        if not await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone():
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        return {"ok": True, "agentId": agent_id, "request": await deferred_compaction.latest(db, agent_id)}
    finally:
        await db.close()


@router.get("/agents/{agent_id}/compact/handoff-brief")
async def get_agent_handoff_brief(
    agent_id: str,
    recentMessages: int | None = Query(None, ge=0, le=MAX_RECENT_MESSAGES),
    sessionId: str = "",
):
    """The first message for a handoff's fresh session, and the facts it was built from.

    `sessionId` names the session being replaced and must be this agent's; without it the agent's
    most recently seen session is used.
    """
    db = await get_db()
    try:
        agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        wanted = str(sessionId or "").strip()
        if wanted:
            session = await (await db.execute(
                "SELECT * FROM agent_sessions WHERE id = ? AND agent_id = ?", (wanted, agent_id),
            )).fetchone()
            if not session:
                raise HTTPException(404, f"Session '{wanted}' is not a session of agent '{agent_id}'")
        else:
            session = await (await db.execute(
                "SELECT * FROM agent_sessions WHERE agent_id = ? ORDER BY last_seen DESC LIMIT 1", (agent_id,),
            )).fetchone()
        handle = str((session["session_handle"] if session else "") or agent_row["session_handle"] or "")
        runtime = str((session["runtime"] if session else "") or agent_row["runtime"] or "")
        workspace = str((session["workspace"] if session else "") or agent_row["cwd"] or "")
        transcript = transcript_location(runtime, handle, workspace)
        count = recent_messages_count(recentMessages)
        source_session_id = str(session["id"]) if session else ""
        return {
            "ok": True,
            "agentId": agent_id,
            "sourceSessionId": source_session_id,
            "sessionHandle": handle,
            "runtime": runtime,
            "transcript": transcript,
            "recentMessages": count,
            "text": handoff_brief(
                agent_id=agent_id,
                source_session_id=source_session_id,
                session_handle=handle,
                runtime=runtime,
                transcript=transcript,
                recent_messages=count,
            ),
        }
    finally:
        await db.close()
