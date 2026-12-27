"""The two things a session-handle update does that are not the update itself.

Extracted from `update_agent_session_handle` in `service/routers/agents/session_mode.py` in v0.5.4;
`test_update_agent_session_handle_split_is_inert.py` (retired in v0.6.13) inlined both back and AST-compared against the
pre-split fixture. Bodies are at their original 8-space column.

ONE DECIDES WHETHER TO TRUST A REPORTED ID; THE OTHER MIRRORS AN ACCEPTED ONE. They sit a hundred
lines apart in the handler and share only their subject, which is what the module is named for.

THE FRESH-START GUARD (2026-06-12, the manager lost-context incident) is the subtle one.
Auto-adopting a self-reported session id is SAFE when the new id carries the old context -- a
compaction or a resume. It is destructive when the live terminal started FRESH, because then the
reported id names an EMPTY session, adopting it overwrites the pinned handle of the real
context-bearing one, and every later Restart "correctly" resumes the empty session. The tell is the
terminal's own command: no `--resume` means a fresh start, so the id is parked for manual Confirm
even when auto-confirm is on.

IT FAILS TOWARD False on any exception, which is NOT automatically the safe direction -- False means
"no evidence of a fresh start", so the caller proceeds on its other guards. That is worth knowing
before changing either side.

THE MIRROR keeps `agent_sessions` agreeing with `agents`. A handle set on the agent but not on its
live session row means the next resume reads the old id from the session while the dashboard shows
the new one from the agent -- two answers to "which session is this", which is the class of bug the
handle guards exist to prevent in the first place.
"""
from __future__ import annotations

import json

from service.runtimes import adapter_for
from service.api_core.agent_sessions import ENDED_AGENT_SESSION_STATUS_SQL
from service.api_core.terminal_status import TERMINAL_ACTIVE_STATUS_SQL
from service.api_core.dispatch_state import _get_dispatch_state_for_agent
from service.api_core.records import _agent_record_to_dict
from service.api_core.serialization import _json_loads_or
from service.api_core.settings import _load_settings
from service.api_core.status_refresh import _compute_agent_status
from service.api_core.ws import _get_ws
from service.api_core.session_capabilities import _session_capabilities_replacing_handle


def pin_requires_transcript(runtime: str) -> bool:
    try:
        return adapter_for(runtime).pin_requires_transcript
    except ValueError:
        return False  # Generic registrations have no native adapter.


def resident_pin_requires_transcript(runtime: str, mode: str) -> bool:
    return mode == "resident" and pin_requires_transcript(runtime)


async def _detect_fresh_start_terminal(
    db, agent_id, _auto_confirm_sid, requested_by, session_handle, persisted_handle
):
        """Did the agent's live terminal start FRESH rather than resume? Parking depends on it.

        Every argument is passed under the caller's own name: the extract-method gate splices this
        body back over its call without substituting arguments, so it refuses a call whose argument
        name differs from the parameter it fills.
        """
        # FRESH-START GUARD (2026-06-12, the manager lost-context incident): auto-adopt
        # exists for SAFE self-changes (a compaction/resume issues a new id that CARRIES the
        # context). But when the live terminal started FRESH (its command has no --resume —
        # e.g. the wrapper dropped an unresumable handle after days offline), the reported id
        # is an EMPTY session: adopting it overwrites the pinned handle of the real
        # context-bearing session, and every later Restart then "correctly" resumes the empty
        # one. Park such ids for manual Confirm instead, even when auto-confirm is ON.
        _fresh_start_terminal = False
        if (
            _auto_confirm_sid
            and requested_by == "bridge-heartbeat"
            and session_handle
            and persisted_handle
            and session_handle != persisted_handle
        ):
            try:
                _lt = await (await db.execute(
                    "SELECT command FROM terminal_sessions WHERE agent_id = ? "
                    f"AND status IN {TERMINAL_ACTIVE_STATUS_SQL} "
                    "AND id NOT LIKE 'vterm_%' ORDER BY datetime(COALESCE(updated_at, created_at)) DESC LIMIT 1",
                    (agent_id,),
                )).fetchone()
                if _lt is not None:
                    _fresh_start_terminal = "--resume" not in str(_lt["command"] or "")
            except Exception:
                _fresh_start_terminal = False
        return _fresh_start_terminal


async def _mirror_handle_onto_live_session(
    db, agent_id, runtime, session_handle, registered_handle, now, *, resident_bridge=None
) -> None:
        """Copy the accepted handle, its capabilities and its telemetry onto the live session row."""
        owner_filter = ""
        params = (agent_id, runtime)
        if resident_bridge is not None:
            await db.execute(
                "UPDATE bridge_instances SET session_handle=? WHERE id=? AND agent_id=?",
                (session_handle, resident_bridge, agent_id),
            )
            owner_filter = ("AND owner_bridge_id = ? AND mode = 'resident' AND ended_at IS NULL "
                            f"AND status NOT IN {ENDED_AGENT_SESSION_STATUS_SQL}")
            params += (resident_bridge,)
        latest_session = await (await db.execute(
            f"""
            SELECT id, capabilities, telemetry
            FROM agent_sessions
            WHERE agent_id = ?
              AND runtime = ?
              {owner_filter}
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            params,
        )).fetchone()
        if latest_session:
            session_telemetry = _json_loads_or(latest_session["telemetry"], {})
            if resident_bridge is not None:
                session_telemetry["nativeResume"] = bool(session_handle)
            if registered_handle:
                session_telemetry["registeredHandle"] = registered_handle
            else:
                session_telemetry.pop("registeredHandle", None)
            session_capabilities = _session_capabilities_replacing_handle(latest_session["capabilities"], session_handle)
            await db.execute(
                """
                UPDATE agent_sessions
                SET session_handle = ?,
                    capabilities = ?,
                    telemetry = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    session_handle,
                    json.dumps(session_capabilities),
                    json.dumps(session_telemetry),
                    now,
                    latest_session["id"],
                ),
            )


async def _park_pending_session_handle_change(
    db, request, agent_id, session_handle,
    persisted_handle, now,
):
            """Park a handle change as PENDING and answer `session-changed`, without adopting it.

            Extracted from `update_agent_session_handle` in v0.5.4. Reached when the change is not
            auto-confirmable: delivery keeps targeting the OLD persisted handle, and the new id waits in
            `pending_session_id` for a confirm.

            An early exit ending in the handler's response, so it needed this release's call-site-shape
            rule. Body at its ORIGINAL COLUMN: it contains triple-quoted SQL and dedenting would rewrite
            the string contents.
            """
            await db.execute(
                """
                UPDATE agents
                SET pending_session_id = ?,
                    status_note = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    session_handle,
                    (
                        f"session-changed: reported id '{session_handle}' differs from "
                        f"pinned '{persisted_handle}'. Confirm new or keep current."
                    ),
                    now,
                    agent_id,
                ),
            )
            await db.commit()
            updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
            status = await _compute_agent_status(updated, db)
            dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("agent_session_changed", {
                    "agentId": agent_id,
                    "sessionHandle": persisted_handle,
                    "pendingSessionId": session_handle,
                })
            return {
                "ok": True,
                "agentId": agent_id,
                "state": "session-changed",
                # Delivery still targets the OLD (persisted) handle — unchanged.
                "sessionHandle": persisted_handle,
                "pendingSessionId": session_handle,
                "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
            }


async def _refuse_colliding_session_handle(
    db, request, agent_id, session_handle,
    persisted_handle, now, _owner,
):
                """Refuse a handle already owned by a DIFFERENT live agent, keeping this agent's own.

                Extracted from `update_agent_session_handle` in v0.5.4. Two live agents sharing one session id
                is the collision this guard exists for; the colliding id is parked as `pending_session_id` and
                NOT adopted, so delivery keeps targeting this agent's own handle.

                `_owner` is passed in rather than re-derived: it is the live-owner row the caller already read
                to decide this branch at all, and looking it up again would let the refusal depend on a second
                read that could disagree with the one that chose this path.
                """
                _note = (
                    f"session-collision: reported id '{session_handle}' is already owned by live "
                    f"agent '{_owner['agentId']}' ({_owner['sessionMode']}); kept own handle. "
                    "Two live agents must not share one session id."
                )
                await db.execute(
                    "UPDATE agents SET pending_session_id = ?, status_note = ?, last_seen = ? WHERE id = ?",
                    (session_handle, _note, now, agent_id),
                )
                await db.commit()
                updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
                status = await _compute_agent_status(updated, db)
                dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
                ws = await _get_ws(request)
                if ws:
                    await ws.broadcast("agent_session_changed", {
                        "agentId": agent_id,
                        "sessionHandle": persisted_handle,
                        "pendingSessionId": session_handle,
                        "collisionWith": _owner["agentId"],
                    })
                return {
                    "ok": True,
                    "agentId": agent_id,
                    "state": "session-collision",
                    "collisionWith": _owner["agentId"],
                    # Delivery keeps targeting THIS agent's own handle; the
                    # colliding id is NOT adopted.
                    "sessionHandle": persisted_handle,
                    "pendingSessionId": session_handle,
                    "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
                }
