"""Terminal-control shaping, claiming, and console-binding teardown.

Moved out of `service/routers/terminals.py` in v0.5.4, byte-identical. A router should hold routes;
these three are the only non-route declarations it had.

THE POINT OF THE MOVE IS THE BORROW IT DELETES. `service/reconcilers/terminal_consistency.py`
imported `_clear_console_terminal_binding` FROM THE ROUTER — an upward import from a leaf, recorded
in that module's own docstring as deferred debt: *"If a later slice consolidates the terminal-event
helpers, these three borrows are what it deletes."* This is that slice for one of them. The reconciler
now imports it from here, and nothing in this module imports a router or the control plane.

The three travel together because they are coupled: `_claim_terminal_controls_once` calls
`_terminal_control_to_dict`, and splitting them would only have replaced one import with another.
"""
from __future__ import annotations

from fastapi import HTTPException

import json
from typing import Any, Optional

from service.api_core.guarded_input import GUARDED_INPUT, guard_observation, guarded_runtimes, record_guard_claim
from service.api_core.host_proof import judge_host_proof, presented_proof
from service.api_core.runtime import _normalize_session_mode
from service.api_core.events import _append_terminal_event
from service.api_core.records import _terminal_session_to_dict
from service.api_core.serialization import _json_loads_or
from service.api_core.ws import _get_ws
from service.clock import now as _now
from service.db import SQLITE_CLAIM_BUSY_TIMEOUT_MS, get_db
from service.models import TerminalControlClaim
# ALIASED ON IMPORT, exactly as the router does it. The public name is `invalidate_agent_live_state`;
# the moved body calls the underscored one, so importing it under the name it was written against is
# what keeps the body byte-identical instead of rewriting a call site to suit the move.
from service.reconcilers.status_cache import invalidate_agent_live_state as _invalidate_agent_live_state

def _terminal_control_to_dict(
    row,
    *,
    pid: str = "",
    agent_id: str = "",
    runtime: str = "",
    session_mode: str = "",
) -> dict[str, Any]:
    return {
        "id": row["id"],
        "terminalId": row["terminal_id"],
        "environmentId": row["environment_id"],
        "bridgeId": row["bridge_id"] or "",
        "action": row["action"],
        # A guarded write's body is its text and guard, sent as the object the host checks (#74); every other body
        # is the bytes as stored.
        "body": _json_loads_or(row["body"], {}) if row["action"] == GUARDED_INPUT else (row["body"] or ""),
        "cols": int(row["cols"] or 0),
        "rows": int(row["rows"] or 0),
        "status": row["status"] or "",
        "requestedBy": row["requested_by"] or "",
        "requestedAt": row["requested_at"] or "",
        "claimedAt": row["claimed_at"] or "",
        "handledAt": row["handled_at"] or "",
        "error": row["error"] or "",
        # Stored PTY root pid for the target terminal (terminal_sessions.
        # process_id). Lets a claiming bridge kill an orphaned PTY by-pid on a
        # `stop` control when it never owned the PTY in its in-memory Map
        # (owning bridge restarted/died). Empty when unknown.
        "pid": str(pid or ""),
        # Target terminal's agent + runtime, and the agent's session_mode, so a
        # claiming bridge can detect a MANAGED-HERMES `stop` and run the triad
        # teardown (gateway/loop/daemon), not just the PTY stop (fix/hermes-leak
        # P2). Empty when the terminal/agent is gone (e.g. claimed after REMOVE
        # deleted the agent) — REMOVE therefore stamps the body sentinel below so
        # the triad reap still fires.
        "agentId": str(agent_id or ""),
        "runtime": str(runtime or ""),
        "sessionMode": str(session_mode or ""),
    }

async def _claim_terminal_controls_once(req: TerminalControlClaim, request=None):
    # Lazy: the compaction requests import the console helpers this module's importers also load.
    from service.api_core.deferred_compaction import resolve_unguarded, unguarded_waiting, withhold_unready

    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        # THE MACHINE'S OWN HOST, beyond the bridge id `GET /environments` hands any key holder (triage of
        # the external review of 0.8.4). An unknown environment claims nothing, as before.
        env_row = await (await db.execute(
            "SELECT id, machine_id, input_guard_claim FROM environments WHERE id = ?", (req.environmentId,))).fetchone()
        if env_row:
            proof = await judge_host_proof(db, [env_row["machine_id"] or ""], presented_proof(request))
            if proof.refusal:
                raise HTTPException(403, proof.refusal)
        now = _now()
        # #74: a `guarded-input` control goes only to a claim that declared its guard for its console's runtime; to any
        # other it does not exist.
        runtimes = guarded_runtimes(req.inputGuards, req.guardedRuntimes)
        cursor = await db.execute(
            """
            SELECT *
            FROM terminal_controls
            WHERE environment_id = ?
              AND COALESCE(bridge_id, '') = ?
              AND status = 'pending'
              AND (action != ? OR (SELECT COALESCE(t.runtime, '') FROM terminal_sessions t
                                   WHERE t.id = terminal_controls.terminal_id) IN (SELECT value FROM json_each(?)))
            ORDER BY requested_at ASC, id ASC
            LIMIT 20
            """,
            (req.environmentId, req.bridgeId, GUARDED_INPUT, json.dumps(runtimes)),
        )
        controls = await cursor.fetchall()
        # What it declared is kept, and a host that stopped declaring it strands nothing: both are writes, taken
        # under the lock only when there is one to make, so an unchanged empty poll still writes nothing.
        guard_claim_moved = bool(env_row) and env_row["input_guard_claim"] != guard_observation(
            env_row, req.bridgeId, runtimes)
        stranded = await unguarded_waiting(db, req.environmentId, req.bridgeId, runtimes)
        if controls or guard_claim_moved or stranded:
            # JUDGED AGAIN UNDER THE WRITE LOCK it claims with (review of f97f08da). The check above ran with no
            # lock, so a heartbeat could enroll the machine between it and this write, and a proofless claim
            # landed after the machine had a proof. Taken only when there is something to claim: every host
            # polls this route, and an empty poll writes nothing.
            await db.execute("BEGIN IMMEDIATE")
            # The machine is read again too: a heartbeat fills an empty machine id and enrolls it in one
            # transaction, so the id read before the lock may be stale.
            locked_env = await (await db.execute(
                "SELECT id, machine_id, input_guard_claim FROM environments WHERE id = ?", (req.environmentId,))).fetchone()
            if locked_env:
                proof = await judge_host_proof(db, [locked_env["machine_id"] or ""], presented_proof(request))
                if proof.refusal:
                    raise HTTPException(403, proof.refusal)
                await record_guard_claim(db, locked_env, req.bridgeId, runtimes)
            # #74: a compaction that waited for the turn to end is handed out only while it is still at that console's idle
            # prompt; one that is not is withdrawn here, under this lock, and waits for its next state change.
            await resolve_unguarded(db, req.environmentId, req.bridgeId, runtimes)
            withheld = await withhold_unready(db, [row["id"] for row in controls])
            ids = [row["id"] for row in controls if row["id"] not in withheld]
            # ONE STATEMENT, AND IT RETURNS WHAT IT ACTUALLY CLAIMED. `executemany` + a re-SELECT
            # could not tell a row this call won from one a concurrent claimer had already taken --
            # the re-read returned the row either way, whoever owned it.
            marks = ", ".join("?" for _ in ids)
            claimed = await (await db.execute(
                f"""
                UPDATE terminal_controls SET status = 'claimed', claimed_at = ?
                WHERE id IN ({marks}) AND status = 'pending'
                RETURNING *
                """,
                (now, *ids),
            )).fetchall() if ids else []
            # RETURNING GIVES NO ORDER, so the SELECT's `ORDER BY requested_at ASC, id ASC` is put
            # back here. The host applies this response SEQUENTIALLY, so order is behaviour, not
            # presentation: a real producer sequence of resize(80) -> input -> resize(100) coalesces
            # onto the existing resize row and updates its timestamp, which makes the SELECT order
            # [input, resize] while RETURNING handed back [resize, input] -- the input typed into a
            # terminal of the wrong width. Found by review on eb12fbd8 with that exact reproduction;
            # it was a regression introduced by the fix for the payload loss.
            rank = {control_id: position for position, control_id in enumerate(ids)}
            controls = sorted(claimed, key=lambda row: rank[row["id"]])
        # Attach the target terminal's stored PTY root pid so a claiming bridge
        # can kill-by-pid when its in-memory terminals Map misses (orphaned PTY,
        # owning bridge gone). The claim is already env+bridge scoped, so the pid
        # only ever reaches the bridge for terminals on its own machine.
        out = []
        for row in controls:
            term_row = await (await db.execute(
                "SELECT process_id, agent_id, runtime FROM terminal_sessions WHERE id = ?",
                (row["terminal_id"],),
            )).fetchone()
            pid = str((term_row["process_id"] if term_row else "") or "")
            agent_id = str((term_row["agent_id"] if term_row else "") or "")
            runtime = str((term_row["runtime"] if term_row else "") or "")
            # Surface the target agent's session_mode so a claiming bridge can
            # decide whether a `stop` control needs a MANAGED-HERMES triad teardown
            # (fix/hermes-leak P2). Best-effort; resident/unknown → "".
            session_mode = ""
            if agent_id:
                agent_row = await (await db.execute(
                    "SELECT session_mode FROM agents WHERE id = ?",
                    (agent_id,),
                )).fetchone()
                session_mode = _normalize_session_mode((agent_row["session_mode"] if agent_row else "") or "")
            out.append(_terminal_control_to_dict(
                row, pid=pid, agent_id=agent_id, runtime=runtime, session_mode=session_mode,
            ))
        # COMMIT LAST, once the whole payload is frozen. It used to commit immediately after the
        # UPDATE and then re-read the controls and their terminals -- and publishing the claim is
        # exactly what releases `_await_stop_claims`, so a removal could cascade-delete every row
        # between the commit and those reads. The host got `ok: true, controls: []`: an on-time,
        # SUCCESSFUL claim that delivered nothing, which no budget on the wait could repair.
        # Found by review on 5f286d66 with a deterministic reproduction -- pause the claimant after
        # its commit, let the removal finish, resume the refetch.
        if db.in_transaction:
            await db.commit()
        return {"ok": True, "controls": out}
    finally:
        await db.close()

async def _clear_console_terminal_binding(db, agent_id: str, terminal_id: str, *, now: Optional[str] = None) -> None:
    agent_id = str(agent_id or "").strip()
    terminal_id = str(terminal_id or "").strip()
    if not agent_id or not terminal_id:
        return
    row = await (await db.execute("SELECT runtime_state, status_note FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if not row:
        return
    runtime_state = _json_loads_or(row["runtime_state"], {})
    if not isinstance(runtime_state, dict):
        return
    cleared = False
    console_terminal = runtime_state.get("consoleTerminal")
    if isinstance(console_terminal, dict) and str(console_terminal.get("terminalId") or "").strip() == terminal_id:
        runtime_state.pop("consoleTerminal", None)
        cleared = True
    # The dashboard-start path writes the TOP-LEVEL runtime_state.terminalId (and the synth
    # path virtualTerminalId); leaving either pointing at a dead terminal made the dashboard
    # auto-mount an xterm over a stopped PTY's stale buffer with no Start affordance
    # (lead incident, 2026-07-02).
    for key in ("terminalId", "virtualTerminalId"):
        if str(runtime_state.get(key) or "").strip() == terminal_id:
            runtime_state.pop(key, None)
            cleared = True
    if not cleared:
        return
    status_note = str(row["status_note"] or "").strip()
    if status_note == "Dashboard Console PTY attached.":
        status_note = ""
    await db.execute(
        """
        UPDATE agents
        SET runtime_state = ?,
            status_note = ?,
            last_seen = ?
        WHERE id = ?
        """,
        (json.dumps(runtime_state), status_note, now or _now(), agent_id),
    )
    await _invalidate_agent_live_state(db, agent_id)


async def _reconcile_stop_for_unclaimable_terminal(
    db, request, terminal, terminal_id, terminal_status, terminal_bridge_id,
    current_bridge_id, env_status, control_id, requested_by, now,
):
            """Settle a stop the bridge cannot execute, in the control plane instead.

            Extracted from `stop_terminal` (`service/routers/terminals.py`) in v0.5.4. Reached when the
            terminal is already `stopped`/`failed`, or when no live bridge can claim the control — so
            there is nobody to hand the stop to and the row has to be settled here.

            An early exit ending in the handler's response, which is why it could not be extracted
            before this release's call-site-shape rule. It also encloses
            `_clear_console_terminal_binding` below, so proving it needed the dependency-ordered
            inlining that landed in the same release.

            Body at its ORIGINAL COLUMN: it contains triple-quoted SQL, and dedenting would rewrite
            the string contents and make the round trip unprovable.
            """
            reason = "Terminal bridge is no longer current; stop reconciled in control plane."
            await db.execute(
                """
                UPDATE terminal_controls
                SET status = 'completed',
                    claimed_at = COALESCE(claimed_at, ?),
                    handled_at = ?
                WHERE id = ?
                """,
                (now, now, control_id),
            )
            await db.execute(
                """
                UPDATE terminal_sessions
                SET status = 'stopped',
                    updated_at = ?,
                    stopped_at = COALESCE(stopped_at, ?),
                    error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
                WHERE id = ?
                """,
                (now, now, reason if terminal_status not in {"stopped", "failed"} else "", terminal_id),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET owner_mode = 'managed',
                    terminal_status = 'stopped',
                    last_seen = ?
                WHERE id = ?
                """,
                (now, terminal["session_id"]),
            )
            await _clear_console_terminal_binding(db, terminal["agent_id"], terminal_id, now=now)
            # _clear_console_terminal_binding only invalidates when the agent's
            # consoleTerminal pointer matches (no-ops for virtual/RPC terminals,
            # whose pointer is virtualTerminalId). Invalidate explicitly here —
            # mirroring the sibling bridge-reported completion path — so the
            # reconciled stop drops the agent out of `online`/`working`
            # immediately rather than lying until the 60s sweep.
            await _invalidate_agent_live_state(db, terminal["agent_id"])
            await _append_terminal_event(
                db,
                terminal_id,
                "console_stop_reconciled",
                json.dumps({
                    "requestedBy": requested_by,
                    "reason": reason,
                    "terminalBridge": terminal_bridge_id,
                    "environmentBridge": current_bridge_id,
                    "environmentStatus": env_status,
                }),
            )
            await db.commit()
            updated = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("terminal_stopped", {"terminalId": terminal_id, "sessionId": terminal["session_id"]})
            return {"ok": True, "terminal": _terminal_session_to_dict(updated)}
