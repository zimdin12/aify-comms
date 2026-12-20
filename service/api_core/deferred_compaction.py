"""A managed agent's request to compact itself, kept until its turn ends (#74).

The agent is always mid-turn when it asks, so the route admits the request against the console and session live then.
It is settled on the state changes aify-env publishes (`agent_state_ingest`) and checked once more as aify-env claims
the console control (`terminal_controls_io`). Nothing here runs on a timer or on a read.

  deferred   admitted, waiting for the agent's idle prompt
  queued     the command and Enter are queued on the admitted console (`controlId`), not yet handed to the host
  confirmed  aify-env reported that control completed: the bytes reached the PTY, not that the runtime compacted
  dropped    never typed; `reason` and `message` say why, and the agent's inbox holds the same notice

AN ACTIVE REQUEST is a deferred one, or a queued one whose control the host has not claimed. An agent has at most one:
asking again for the same console is the same request, and asking from a console that replaced it retires it first.
A queued control is released to the host only while its agent is still at the same console's idle prompt. A newer
turn or a dialog withdraws it and the request waits again; a stopped or replaced console drops it.
"""

from __future__ import annotations

import json
import time
import uuid

from service.api_core.agent_terminal_ops import _resolve_live_console_terminal
from service.api_core.compaction import (  # noqa: F401 - REPLACED and STOPPED are the drop reasons it records
    DROP,
    QUEUE,
    REPLACED,
    STOPPED,
    WAIT,
    DeferredCompactState,
    NativeCompactTarget,
    decide_native_compact,
    settle_deferred_compact,
)
from service.api_core.console_write import queue_console_input
from service.api_core.events import _append_terminal_event
from service.api_core.message_view import SERVICE_SENDER
from service.api_core.status_refresh import _compute_agent_status
from service.clock import now as _now

DEFERRED, QUEUED, CONFIRMED, DROPPED = "deferred", "queued", "confirmed", "dropped"
#: Settled without a state change: the agent was removed, or an immediate compaction made this one redundant.
REMOVED = "removed"
SUPERSEDED = "superseded"

_ACTIVE = f"""
    SELECT r.* FROM native_compact_requests r
    WHERE r.agent_id = ? AND (r.state = '{DEFERRED}' OR (r.state = '{QUEUED}' AND EXISTS (
        SELECT 1 FROM terminal_controls c WHERE c.id = r.control_id AND c.status = 'pending')))
    ORDER BY r.requested_at DESC LIMIT 1
"""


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


async def admit(db, *, agent_id: str, terminal, command: str) -> tuple[str, bool]:
    """Admit the request for `terminal` in one write transaction: (request id, created), or ("", False) when
    `terminal` is no longer the agent's live console, so a delayed ask from a replaced session admits and retires
    nothing. The same console's active request is returned as it is; one for a console that replaced it is retired
    first, with its notice."""
    await db.execute("BEGIN IMMEDIATE")
    try:
        target = (str(terminal["id"]), str(terminal["session_id"] or ""))
        live = await _resolve_live_console_terminal(db, agent_id)
        if not live or (str(live["id"]), str(live["session_id"] or "")) != target:
            await db.rollback()
            return "", False
        active = await (await db.execute(_ACTIVE, (agent_id,))).fetchone()
        if active and (active["terminal_id"], active["session_id"]) == target:
            await db.commit()
            return active["id"], False
        if active:
            await _retire(db, active, REPLACED, "another console or session replaced the one that asked")
        request_id = f"ncr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        await db.execute(
            "INSERT INTO native_compact_requests (id, agent_id, terminal_id, session_id, command, state, requested_at)"
            " VALUES (?,?,?,?,?,?,?)", (request_id, agent_id, *target, command, DEFERRED, _now()))
        await db.commit()
        return request_id, True
    except BaseException:
        await db.rollback()
        raise


async def read(db, request_id: str):
    """One request by id with its control's status, or None. A read: it settles nothing."""
    row = await (await db.execute("SELECT * FROM native_compact_requests WHERE id = ?", (request_id,))).fetchone()
    return await _with_control(db, row) if row else None


async def latest(db, agent_id: str):
    """The agent's newest request with its control's status, or None. A read: it settles nothing."""
    row = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? ORDER BY requested_at DESC, rowid DESC LIMIT 1",
        (agent_id,))).fetchone()
    return await _with_control(db, row) if row else None


async def settle(db, agent_id: str):
    """Settle the agent's deferred request on a state change, in one write transaction. Returns what happened, or None
    when nothing was deferred. Repeated and concurrent calls queue at most once: the transition is from `deferred`."""
    await db.execute("BEGIN IMMEDIATE")
    try:
        request = await (await db.execute(
            "SELECT * FROM native_compact_requests WHERE agent_id = ? AND state = ?", (agent_id, DEFERRED))).fetchone()
        if not request:
            await db.rollback()
            return None
        outcome, reason, message, decision, terminal = await _judge(db, request)
        if outcome == QUEUE:
            control_id = await queue_console_input(
                db, terminal, caller=agent_id, body=decision.command + "\r", purpose="native-compact-deferred")
            await db.execute(
                "UPDATE native_compact_requests SET state = ?, settled_at = ?, control_id = ? WHERE id = ? AND state = ?",
                (QUEUED, _now(), control_id, request["id"], DEFERRED))
        elif outcome == DROP:
            await _drop(db, request, reason, message)
        else:
            await db.rollback()
            return {**_request_dict(request), "waiting": reason}
        await db.commit()
        return await read(db, request["id"])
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


async def withhold_unready(db, control_ids) -> set:
    """Under the claim's write lock, before any control is handed out: the deferred compactions among `control_ids`
    whose agent is no longer at the same console's idle prompt. Each is withdrawn, so the next claim does not see it
    again; a newer turn or a dialog puts its request back to waiting, a stopped or replaced console drops it. Returns
    the ids to leave out. Ordinary controls are not looked at."""
    ids = [str(i) for i in control_ids or () if i]
    if not ids:
        return set()
    marks = ", ".join("?" for _ in ids)
    # Read under the lock, and only controls still pending: the ids came from a read before it, and another claim may
    # have handed one out since.
    requests = await (await db.execute(
        f"SELECT r.* FROM native_compact_requests r JOIN terminal_controls c ON c.id = r.control_id"
        f" WHERE r.state = ? AND c.status = 'pending' AND r.control_id IN ({marks})", (QUEUED, *ids))).fetchall()
    withheld = set()
    for request in requests:
        outcome, reason, message, _decision, _terminal = await _judge(db, request)
        if outcome == QUEUE or not await _withdraw_control(db, request, message):
            continue
        withheld.add(request["control_id"])
        if outcome == WAIT:
            await db.execute(
                "UPDATE native_compact_requests SET state = ?, settled_at = NULL, control_id = '' WHERE id = ? AND state = ?",
                (DEFERRED, request["id"], QUEUED))
        else:
            await _drop(db, request, reason, message)
    return withheld


async def drop_for_agent(db, agent_id: str, reason: str, message: str) -> int:
    """Retire the agent's active request outside a state change (removal, an immediate compaction). The caller commits."""
    request = await (await db.execute(_ACTIVE, (agent_id,))).fetchone()
    if not request:
        return 0
    return int(await _retire(db, request, reason, message, notify=reason != SUPERSEDED))


async def _judge(db, request):
    """Today's native-compaction check on the live facts, against the console the request was admitted for."""
    agent_id = request["agent_id"]
    agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if not agent_row:
        return DROP, REMOVED, "the agent was removed before it went idle", None, None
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
    return outcome, reason, message, decision, terminal


async def _with_control(db, row) -> dict:
    control = None
    if row["control_id"]:
        control = await (await db.execute(
            "SELECT status FROM terminal_controls WHERE id = ?", (row["control_id"],))).fetchone()
    return _request_dict(row, str(control["status"] or "") if control else "")


async def _withdraw_control(db, request, message: str) -> bool:
    """Remove the request's control if it is still pending, and say whether it was. A control never handed out is
    removed rather than marked; the terminal's audit says so. One already claimed is the host's, and stays."""
    deleted = await db.execute(
        "DELETE FROM terminal_controls WHERE id = ? AND status = 'pending'", (request["control_id"],))
    if not deleted.rowcount:
        return False
    await _append_terminal_event(db, request["terminal_id"], "agent_console_input_withdrawn", json.dumps(
        {"controlId": request["control_id"], "requestId": request["id"], "reason": message}))
    return True


async def _retire(db, request, reason: str, message: str, *, notify: bool = True) -> bool:
    """Drop an active request. A queued one is dropped only if its control was still pending and is now withdrawn."""
    if request["state"] == QUEUED and not await _withdraw_control(db, request, message):
        return False
    await _drop(db, request, reason, message, notify=notify)
    return True


async def _drop(db, request, reason: str, message: str, *, notify: bool = True) -> None:
    await db.execute(
        "UPDATE native_compact_requests SET state = ?, settled_at = ?, reason = ?, message = ?"
        " WHERE id = ? AND state IN (?, ?)",
        (DROPPED, _now(), reason, message, request["id"], DEFERRED, QUEUED))
    if notify:
        await _notify_dropped(db, request, message)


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
