"""A request to compact a managed agent, kept until that agent's turn ends (#74, and for another caller #152).

The agent is mid-turn when it is asked for, so the route admits the request against the console and session live then.
It is settled on the state changes aify-env publishes (`agent_state_ingest`) and checked once more as aify-env claims
the console control (`terminal_controls_io`). Nothing here runs on a timer or on a read.

  deferred   admitted, waiting for the agent's idle prompt
  queued     the command and Enter are queued on the admitted console (`controlId`) as guarded input
  written    the host wrote it while it saw that lifetime idle: the bytes reached the PTY, not that the runtime compacted
  dropped    proven never typed; `reason` and `message` say why, and so does a message to each asker
  unknown    the host could not say whether it was typed (a lost, failed or unrecognised report); never typed again

AN ACTIVE REQUEST is a deferred or a queued one, its control pending or held by the host. Asking again for the same
console is the same request, so a command already handed out is never typed twice; asking from a console that replaced
it retires it first, when its control can still be withdrawn. `askers` holds everyone who asked for the one request.
A queued control is released to the host only while its agent is still at the same console's idle prompt. A newer
turn or a dialog withdraws it and the request waits again; a stopped or replaced console, or a stop asked for it,
drops it. The host checks idle once more as it writes (`guarded_input`); a refusal it proves re-defers or drops it.
"""

from __future__ import annotations

import json
import logging
import time
import uuid

from fastapi import HTTPException

from service.api_core.agent_terminal_ops import _resolve_live_console_terminal
from service.api_core.compaction import (  # noqa: F401 - REPLACED and STOPPED are the drop reasons it records
    DROP,
    HOST_CANNOT_GUARD,
    NO_LIFETIME,
    NOT_IDLE,
    NOT_THE_LIVE_SESSION,
    QUEUE,
    REPLACED,
    STOPPED,
    UNKNOWN,
    WAIT,
    WRITTEN,
    DeferredCompactState,
    NativeCompactTarget,
    decide_native_compact,
    settle_deferred_compact,
    settle_guard_report,
)
from service.api_core.console_write import DASHBOARD_CALLER
from service.api_core.events import _append_terminal_event
from service.api_core.guarded_input import (
    GUARDED_INPUT,
    bound_lifetime,
    host_guards,
    published_lifetime_of,
    queue_guarded_input,
    stop_owed,
)
from service.api_core.message_view import SERVICE_SENDER
from service.api_core.switched_view import view_for
from service.clock import now as _now

RECONNECT = "/mcp reconnect all"
DEFERRED, QUEUED, DROPPED = "deferred", "queued", "dropped"
#: Settled without a state change: the agent was removed, or an immediate compaction made this one redundant.
REMOVED = "removed"
SUPERSEDED = "superseded"

_ACTIVE_COMPACTION = f"""
    SELECT r.* FROM native_compact_requests r
    WHERE r.agent_id = ? AND r.state IN ('{DEFERRED}', '{QUEUED}')
    ORDER BY r.requested_at DESC, r.rowid DESC LIMIT 1
"""


def _request_dict(row, control_status: str = "") -> dict:
    return {
        "requestId": row["id"], "agentId": row["agent_id"], "state": row["state"], "command": row["command"],
        "terminalId": row["terminal_id"], "sessionId": row["session_id"], "lifetime": row["lifetime"],
        "requestedAt": row["requested_at"],
        "settledAt": row["settled_at"], "controlId": row["control_id"], "controlStatus": control_status,
        "reason": row["reason"], "message": row["message"], "askers": _askers(row),
    }


def _askers(row) -> list:
    """Everyone who asked for this request, first asker first. A row from before they were kept is the agent's own."""
    return json.loads(row["askers"]) or [row["agent_id"]]


async def active_for_compaction(db, agent_id, terminal):
    active = await (await db.execute(_ACTIVE_COMPACTION, (agent_id,))).fetchone()
    if active and active["command"] == RECONNECT and active["terminal_id"] == terminal["id"]:
        raise HTTPException(409, "A guarded MCP reconnect is pending. Retry compaction after it finishes.")
    return active


async def admit_compaction(db, *, agent_id: str, caller: str, terminal, command: str) -> tuple[str, bool, str]:
    """Admit `caller`'s request for `terminal` in one write transaction: (request id, created, ""), or ("", False, refusal)
    with nothing recorded. Refused when `terminal` is no longer the agent's live console (a delayed ask from a replaced
    session retires nothing), when its host cannot guard the write, or when no single lifetime is published beside it:
    the lifetime read here is the one the guard names, never a later one. The same console's active request is
    returned, with this caller among its askers; one for a console that replaced it is retired first, with its notice."""
    await db.execute("BEGIN IMMEDIATE")
    try:
        target = (str(terminal["id"]), str(terminal["session_id"] or ""))
        live = await _resolve_live_console_terminal(db, agent_id)
        lifetime = await bound_lifetime(db, agent_id, live) if live else ""
        refusal = (NOT_THE_LIVE_SESSION if not live or (str(live["id"]), str(live["session_id"] or "")) != target
                   else HOST_CANNOT_GUARD if not await host_guards(db, live)
                   else NO_LIFETIME if not lifetime else "")
        if refusal:
            await db.rollback()
            return "", False, refusal
        active = await active_for_compaction(db, agent_id, terminal)
        if active and (active["terminal_id"], active["session_id"]) == target:
            await join(db, active, caller)
            await db.commit()
            return active["id"], False, ""
        if active:
            await _retire_compaction(db, active, REPLACED, "another console or session replaced the one it was asked for")
        request_id = f"ncr_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        await db.execute(
            "INSERT INTO native_compact_requests (id, agent_id, terminal_id, session_id, command, state, requested_at,"
            " lifetime, askers) VALUES (?,?,?,?,?,?,?,?,?)",
            (request_id, agent_id, *target, command, DEFERRED, _now(), lifetime, json.dumps([caller])))
        await db.commit()
        return request_id, True, ""
    except BaseException:
        await db.rollback()
        raise


async def join(db, request, caller: str) -> None:
    """Make `caller` one of the askers of a request that is still active. The caller holds the lock and commits."""
    if caller not in _askers(request):
        await db.execute("UPDATE native_compact_requests SET askers = ? WHERE id = ?",
                         (json.dumps([*_askers(request), caller]), request["id"]))


async def read(db, request_id: str):
    """One request by id with its control's status, or None. A read: it settles nothing."""
    row = await (await db.execute("SELECT * FROM native_compact_requests WHERE id = ?", (request_id,))).fetchone()
    return await _with_control(db, row) if row else None


async def latest(db, agent_id: str):
    """The agent's newest request with its control's status, or None. A read: it settles nothing."""
    row = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? AND command != ? "
        "ORDER BY requested_at DESC, rowid DESC LIMIT 1", (agent_id, RECONNECT))).fetchone()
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
            reconnect = request["command"] == RECONNECT
            command = RECONNECT if reconnect else decision.command
            control_id = await queue_guarded_input(
                db, terminal, agent_id=agent_id, caller=_askers(request)[0], text=command + "\r",
                lifetime=request["lifetime"],
                purpose="mcp-reconnect" if reconnect else "native-compact-deferred")
            await db.execute(
                "UPDATE native_compact_requests SET state = ?, settled_at = ?, control_id = ?, refused_edge = NULL"
                " WHERE id = ? AND state = ?", (QUEUED, _now(), control_id, request["id"], DEFERRED))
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


async def observe_ready(db, terminal_id: str, lifetime: str, edge: int):
    """aify-env reports `terminal_id`'s agent ready for a guarded write for the `edge`-th time in `lifetime`. The request
    on that console and lifetime, deferred or with its control queued or claimed, keeps the highest edge it has seen, so
    the report and a not-idle refusal pair in either order. Only an edge that raised it settles a deferred request: a
    late or repeated frame changes nothing and so re-arms nothing. A failure is logged; the frame is answered anyway."""
    try:
        await db.execute("BEGIN IMMEDIATE")
        raised = await db.execute(
            "UPDATE native_compact_requests SET ready_edge = ? WHERE terminal_id = ? AND lifetime = ? AND ready_edge < ?"
            " AND state IN (?, ?)", (edge, terminal_id, lifetime, edge, DEFERRED, QUEUED))
        row = await (await db.execute(
            "SELECT agent_id FROM native_compact_requests WHERE terminal_id = ? AND lifetime = ? AND state = ?",
            (terminal_id, lifetime, DEFERRED))).fetchone() if raised.rowcount else None
        await db.commit()
        return await settle(db, row["agent_id"]) if row else None
    except Exception:
        if db.in_transaction:
            await db.rollback()
        logging.getLogger(__name__).exception("deferred native compaction failed to settle for %s", terminal_id)
        return None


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
    # The ids came from a read before the lock, and another claim may have handed one out since: only the withdrawal,
    # which deletes a control still pending, decides that this claim may move the request.
    requests = await (await db.execute(
        f"SELECT * FROM native_compact_requests WHERE state = ? AND control_id IN ({marks})", (QUEUED, *ids))).fetchall()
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


#: Requests waiting on one environment and bridge's host for a console whose runtime that host did not declare: still
#: deferred, or queued with their control still pending.
_WAITING_ON_HOST = f"""
    SELECT r.* FROM native_compact_requests r JOIN terminal_sessions t ON t.id = r.terminal_id
    LEFT JOIN terminal_controls c ON c.id = r.control_id
    WHERE t.environment_id = ? AND COALESCE(t.bridge_id, '') = ?
      AND COALESCE(t.runtime, '') NOT IN (SELECT value FROM json_each(?))
      AND (r.state = '{DEFERRED}' OR (r.state = '{QUEUED}' AND c.action = '{GUARDED_INPUT}' AND c.status = 'pending'))
"""


async def unguarded_waiting(db, environment_id: str, bridge_id: str, runtimes: list) -> bool:
    """Whether a request waits on this host for a runtime it did not declare; read before the claim takes its lock, and
    resolved under it."""
    row = await (await db.execute(_WAITING_ON_HOST + " LIMIT 1",
                                  (environment_id, bridge_id or "", json.dumps(runtimes)))).fetchone()
    return row is not None


async def resolve_unguarded(db, environment_id: str, bridge_id: str, runtimes: list) -> int:
    """A claim from this environment and bridge that does not declare the guard for a console's runtime: no request
    waiting there can be typed, so each one still deferred, or queued with its control still pending, is dropped now. A
    control already claimed is the host's, and its report settles it. Returns how many were dropped; the caller holds
    the lock."""
    requests = await (await db.execute(_WAITING_ON_HOST,
                                       (environment_id, bridge_id or "", json.dumps(runtimes)))).fetchall()
    dropped = 0
    for request in requests:
        dropped += await _retire_compaction(db, request, HOST_CANNOT_GUARD,
                                 "its host no longer declares guarded input, so nothing can check it is idle")
    return dropped


async def settle_report(db, control_id: str, status: str, refusal) -> str:
    """The host's report on a request's guarded control, applied once: only to the request still queued on exactly
    that control. A second or stale report finds none. Returns the agent to settle once more after the caller commits:
    a not-idle refusal that arrives after a later readiness of the same lifetime. The caller holds the write lock."""
    request = await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE control_id = ? AND state = ?", (control_id, QUEUED))).fetchone()
    if not request:
        return ""
    code = refusal.code if refusal is not None else ""
    if status == "refused" and code == NOT_IDLE and refusal.lifetime != request["lifetime"]:
        raise HTTPException(422, f'A not-idle refusal of "{control_id}" must name the lifetime it guarded, '
                                 f'"{request["lifetime"]}"')
    outcome, reason, message = settle_guard_report(status, code)
    if outcome == WRITTEN:
        await db.execute("UPDATE native_compact_requests SET state = ?, settled_at = ? WHERE id = ? AND state = ?",
                         (WRITTEN, _now(), request["id"], QUEUED))
    elif outcome == WAIT and (newer := await _deferred_beside(db, request)):
        # Asked again after this control was handed out; that newer request is the one that waits, for its own askers.
        await _drop(db, request, SUPERSEDED, "a newer request for the same agent is waiting", told=_askers(newer))
    elif outcome == WAIT:
        await db.execute(
            "UPDATE native_compact_requests SET state = ?, settled_at = NULL, control_id = '', refused_edge = ?"
            " WHERE id = ? AND state = ?", (DEFERRED, refusal.readyEdge, request["id"], QUEUED))
        return request["agent_id"] if request["ready_edge"] > refusal.readyEdge else ""
    elif outcome == DROP:
        await _drop(db, request, reason, message)
    else:
        await _unknown(db, request, message)
    return ""


async def _unknown(db, request, message: str) -> None:
    """A queued request whose control may have been written: never typed again, and never reported as untyped."""
    await db.execute(
        "UPDATE native_compact_requests SET state = ?, settled_at = ?, reason = ?, message = ? WHERE id = ? AND state = ?",
        (UNKNOWN, _now(), UNKNOWN, message, request["id"], QUEUED))
    await _notify(db, request, f"its outcome is unknown: {message}. It is not typed again; check its console to see "
                               "whether it ran.")


async def console_ended(db, terminal_id: str, control_ids) -> None:
    """The service is failing `terminal_id`'s outstanding controls because the console is gone. A request whose
    control is among them is settled now, or it would stay queued on a control nobody reports: one the host never took
    was never typed, one it had claimed may have been. The caller holds the lock and commits."""
    ids = [str(i) for i in control_ids or () if i]
    if not ids:
        return
    marks = ", ".join("?" for _ in ids)
    requests = await (await db.execute(
        f"SELECT r.*, c.status AS control_status FROM native_compact_requests r JOIN terminal_controls c"
        f" ON c.id = r.control_id WHERE r.terminal_id = ? AND r.state = ? AND r.control_id IN ({marks})",
        (terminal_id, QUEUED, *ids))).fetchall()
    for request in requests:
        if request["control_status"] == "pending":
            await _drop(db, request, STOPPED, "its console ended before its host took the command")
        else:
            await _unknown(db, request, "its console ended while its host held the command")


async def drop_for_agent(db, agent_id: str, reason: str, message: str) -> int:
    """Retire the agent's active request outside a state change (removal, an immediate compaction). The caller commits."""
    request = await (await db.execute(_ACTIVE_COMPACTION, (agent_id,))).fetchone()
    if not request:
        return 0
    told = _askers(request) if reason == SUPERSEDED else ()  # it was typed after all, so nobody is owed a message
    return int(await _retire_compaction(db, request, reason, message, told=told))


async def _judge(db, request):
    """Today's native-compaction check on the live facts, against the console the request was admitted for."""
    agent_id = request["agent_id"]
    agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if not agent_row:
        return DROP, REMOVED, "the agent was removed before it went idle", None, None
    if request["command"] == RECONNECT and str(agent_row["runtime"] or "").strip().lower() != "claude-code":
        return DROP, REPLACED, "the runtime changed", None, None
    terminal = await _resolve_live_console_terminal(db, agent_id)
    view = await view_for(db, agent_row)
    status = view.status
    live_terminal = str(terminal["id"] or "") if terminal else ""
    live_session = str(terminal["session_id"] or "") if terminal else ""
    lifetime_known, live_lifetime = await published_lifetime_of(db, agent_id)
    decision = decide_native_compact(NativeCompactTarget(
        agent_id=agent_id, session_mode=str(agent_row["session_mode"] or ""),
        runtime=str(agent_row["runtime"] or ""), status=status, terminal_id=live_terminal,
        failed_at_rest=view.failed_at_rest,
        terminal_command=str(terminal["command"] or "") if terminal else "",
        requested_session_id=request["session_id"], terminal_session_id=live_session,
    ))
    outcome, reason, message = settle_deferred_compact(DeferredCompactState(
        recorded_terminal_id=request["terminal_id"], recorded_session_id=request["session_id"],
        live_terminal_id=live_terminal, live_session_id=live_session, status=status,
        stop_owed=await stop_owed(db, request["terminal_id"]),
        host_guards=bool(terminal) and await host_guards(db, terminal),
        recorded_lifetime=request["lifetime"], live_lifetime=live_lifetime, lifetime_known=lifetime_known,
        awaiting_ready=request["refused_edge"] is not None and request["ready_edge"] <= request["refused_edge"],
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


async def _retire_compaction(db, request, reason: str, message: str, *, told=()) -> bool:
    """Drop an active request. A queued one is dropped only if its control was still pending and is now withdrawn."""
    if request["state"] == QUEUED and not await _withdraw_control(db, request, message):
        return False
    await _drop(db, request, reason, message, told=told)
    return True


async def _drop(db, request, reason: str, message: str, *, told=()) -> None:
    """Only for a request proven never typed: deferred, or queued with its control withdrawn or refused. Its askers get
    a message, except those in `told`, who have an answer already."""
    await db.execute(
        "UPDATE native_compact_requests SET state = ?, settled_at = ?, reason = ?, message = ?"
        " WHERE id = ? AND state IN (?, ?)",
        (DROPPED, _now(), reason, message, request["id"], DEFERRED, QUEUED))
    await _notify(db, request, f"it was dropped: {message}. Nothing was typed. Ask again if you still want it.", told)


async def _deferred_beside(db, request):
    return await (await db.execute(
        "SELECT * FROM native_compact_requests WHERE agent_id = ? AND state = ? AND id != ?",
        (request["agent_id"], DEFERRED, request["id"]))).fetchone()


async def _notify(db, request, outcome: str, told=()) -> None:
    """One message to everyone who asked, not to the agent it was for unless it asked. Stored and never dispatched:
    nothing was typed or lost, which is not worth a turn, and the session that asked may be gone. An asker that is no
    longer registered gets none, or a later agent of that id would read it."""
    if request["command"] == RECONNECT:
        return  # Automatic recovery: nobody asked for it.
    ts = int(time.time() * 1000)
    for asker in _askers(request):
        if asker in told or (asker != DASHBOARD_CALLER and not await (await db.execute(
                "SELECT 1 FROM agents WHERE id = ?", (asker,))).fetchone()):
            continue
        what = "this session" if asker == request["agent_id"] else f'"{request["agent_id"]}"'
        await db.execute(
            "INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested,"
            " timestamp) VALUES (?, ?, ?, 'direct', 'info', ?, ?, 'normal', 0, ?)",
            (f"{ts}-{uuid.uuid4().hex[:8]}", SERVICE_SENDER, asker, "Compaction request settled",
             f"Your request at {request['requested_at']} to compact {what} ({request['command']}): {outcome}", ts),
        )
