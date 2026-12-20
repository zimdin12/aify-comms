"""A managed agent's request to compact itself, kept until its turn ends (#74).

The agent is always mid-turn when it asks, so the route records the request against the console and session live then,
and this module settles it on the state changes aify-env publishes (`agent_state_ingest`): queued once, at the first
idle prompt of that same console, through today's checks; dropped, with the reason, when that console ends or another
replaces it first. A newer turn keeps it waiting. Nothing here runs on a timer or on a read.

  deferred   recorded, waiting for the agent's idle prompt
  queued     the command and Enter are queued on the recorded console, once (`controlId`)
  confirmed  aify-env reported that control completed: the bytes reached the PTY, not that the runtime compacted
  dropped    never typed; `reason` and `message` say why, and the agent's inbox holds the same notice
"""

from __future__ import annotations

import time
import uuid

from service.api_core.agent_terminal_ops import _resolve_live_console_terminal
from service.api_core.compaction import (  # noqa: F401 - REPLACED and STOPPED are the drop reasons it records
    DROP,
    QUEUE,
    REPLACED,
    STOPPED,
    DeferredCompactState,
    NativeCompactTarget,
    decide_native_compact,
    settle_deferred_compact,
)
from service.api_core.console_write import queue_console_input
from service.api_core.message_view import SERVICE_SENDER
from service.api_core.status_refresh import _compute_agent_status
from service.clock import now as _now

DEFERRED, QUEUED, CONFIRMED, DROPPED = "deferred", "queued", "confirmed", "dropped"
#: Settled without a state change: the agent was removed, or an immediate compaction made this one redundant.
REMOVED = "removed"
SUPERSEDED = "superseded"


def _request_dict(row, control_status: str = "") -> dict:
    state = row["state"]
    if state == QUEUED and control_status == "completed":
        state = CONFIRMED
    return {
        "requestId": row["id"], "agentId": row["agent_id"], "state": state, "command": row["command"],
        "terminalId": row["terminal_id"], "sessionId": row["session_id"], "requestedAt": row["requested_at"],
        "settledAt": row["settled_at"], "controlId": row["control_id"], "controlStatus": control_status,
        "reason": row["reason"], "message": row["message"],
    }


async def record_request(db, *, agent_id: str, terminal, command: str) -> tuple[dict, bool]:
    """Record the request against `terminal`, or return the one already waiting. (request, created). The caller commits."""
    waiting = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? AND state = ?", (agent_id, DEFERRED))).fetchone()
    if waiting:
        return _request_dict(waiting), False
    request_id = f"ncr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    await db.execute(
        "INSERT INTO native_compact_requests (id, agent_id, terminal_id, session_id, command, state, requested_at)"
        " VALUES (?,?,?,?,?,?,?)",
        (request_id, agent_id, str(terminal["id"]), str(terminal["session_id"] or ""), command, DEFERRED, _now()),
    )
    row = await (await db.execute("SELECT * FROM native_compact_requests WHERE id = ?", (request_id,))).fetchone()
    return _request_dict(row), True


async def latest(db, agent_id: str):
    """The agent's newest request with its control's status, or None. A read: it settles nothing."""
    row = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? ORDER BY requested_at DESC, rowid DESC LIMIT 1",
        (agent_id,))).fetchone()
    if not row:
        return None
    control = None
    if row["control_id"]:
        control = await (await db.execute(
            "SELECT status FROM terminal_controls WHERE id = ?", (row["control_id"],))).fetchone()
    return _request_dict(row, str(control["status"] or "") if control else "")


async def settle(db, agent_id: str):
    """Settle the agent's deferred request on a state change, in one write transaction. Returns what happened, or None
    when nothing was waiting. Concurrent and repeated calls queue at most once: the transition is from `deferred`."""
    await db.execute("BEGIN IMMEDIATE")
    try:
        request = await (await db.execute(
            "SELECT * FROM native_compact_requests WHERE agent_id = ? AND state = ?", (agent_id, DEFERRED))).fetchone()
        if not request:
            await db.rollback()
            return None
        agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            result = await _drop(db, request, REMOVED, "the agent was removed before it went idle")
            await db.commit()
            return result
        terminal = await _resolve_live_console_terminal(db, agent_id)
        status = str(await _compute_agent_status(agent_row, db) or "")
        live_terminal = str(terminal["id"] or "") if terminal else ""
        live_session = str(terminal["session_id"] or "") if terminal else ""
        decision = decide_native_compact(NativeCompactTarget(
            agent_id=agent_id, session_mode=str(agent_row["session_mode"] or ""),
            runtime=str(agent_row["runtime"] or ""), status=status, terminal_id=live_terminal,
            terminal_command=str(terminal["command"] or "") if terminal else "",
            requested_session_id=request["session_id"], terminal_session_id=live_session,
        ))
        outcome, reason, message = settle_deferred_compact(DeferredCompactState(
            recorded_terminal_id=request["terminal_id"], recorded_session_id=request["session_id"],
            live_terminal_id=live_terminal, live_session_id=live_session, status=status,
        ), decision)
        if outcome == QUEUE:
            control_id = await queue_console_input(
                db, terminal, caller=agent_id, body=decision.command + "\r", purpose="native-compact-deferred")
            await db.execute(
                "UPDATE native_compact_requests SET state = ?, settled_at = ?, control_id = ? WHERE id = ? AND state = ?",
                (QUEUED, _now(), control_id, request["id"], DEFERRED))
            result = _request_dict(await _reread(db, request["id"]))
        elif outcome == DROP:
            result = await _drop(db, request, reason, message)
        else:
            await db.rollback()
            return {**_request_dict(request), "waiting": reason, "status": status}
        await db.commit()
        return result
    except BaseException:
        await db.rollback()
        raise


async def settle_agents(db, agent_ids) -> list:
    """Settle each of these agents' deferred requests: the agents a publication re-derived."""
    wanted = {str(a or "").strip() for a in agent_ids or () if str(a or "").strip()}
    if not wanted:
        return []
    rows = await (await db.execute(
        "SELECT agent_id FROM native_compact_requests WHERE state = ?", (DEFERRED,))).fetchall()
    results = []
    for agent_id in sorted({row["agent_id"] for row in rows} & wanted):
        result = await settle(db, agent_id)
        if result:
            results.append(result)
    return results


async def drop_for_agent(db, agent_id: str, reason: str, message: str) -> int:
    """Drop the agent's deferred request outside a state change (removal, an immediate compaction). The caller commits."""
    request = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? AND state = ?", (agent_id, DEFERRED))).fetchone()
    if not request:
        return 0
    await _drop(db, request, reason, message, notify=reason != SUPERSEDED)
    return 1


async def _reread(db, request_id: str):
    return await (await db.execute("SELECT * FROM native_compact_requests WHERE id = ?", (request_id,))).fetchone()


async def _drop(db, request, reason: str, message: str, *, notify: bool = True) -> dict:
    await db.execute(
        "UPDATE native_compact_requests SET state = ?, settled_at = ?, reason = ?, message = ? WHERE id = ? AND state = ?",
        (DROPPED, _now(), reason, message, request["id"], DEFERRED))
    if notify:
        await _notify_dropped(db, request, message)
    return _request_dict(await _reread(db, request["id"]))


async def _notify_dropped(db, request, message: str) -> None:
    """Stored in the agent's inbox and never dispatched: the session that asked may be gone, and its successor did not
    ask, so nothing is woken."""
    ts = int(time.time() * 1000)
    body = (f"Your request at {request['requested_at']} to compact this session ({request['command']}) was dropped: "
            f"{message}. Nothing was typed. Ask again from the current session if you still want it.")
    await db.execute(
        "INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested,"
        " timestamp) VALUES (?, ?, ?, 'direct', 'info', ?, ?, 'normal', 0, ?)",
        (f"{ts}-{uuid.uuid4().hex[:8]}", SERVICE_SENDER, request["agent_id"], "Compaction request dropped", body, ts),
    )
