"""Terminal CONTROLS: claim the pending ones, report what happened to one.

Extracted from `service/routers/terminals.py` in v0.5.4, with a closure measured before the move —
`api_core` and `service` leaves only, nothing local to that router. The same subject boundary as the
dispatch controls split earlier in this series, for the same reason: a control is a request made
ABOUT a terminal while it keeps running, with its own row and its own lifecycle.

`update_terminal_control` IS NOT A STATUS WRITE WITH EXTRA STEPS. Completing a control can change
the terminal's own status, resize the live screen buffer, and append output describing what
happened — three effects on the terminal, driven by the outcome of a request about it. That is why
this module imports the screen and output helpers a controls file would not obviously need.

Bodies and route decorators were byte-identical to what stood in `terminals.py` when they moved. The router is built
through `domain_router()`, which rejects a hand-passed `route_class`, so a new surface cannot opt out
of the bounded SQLite write-lock retry.
"""

from __future__ import annotations

import json

from fastapi import HTTPException, Request

from service import longpoll
from service.api_core.claim_emptiness import terminal_controls_is_empty
from service.api_core import deferred_compaction
from service.api_core.events import _append_terminal_event
from service.api_core.compaction import NOT_IDLE
from service.api_core.guarded_input import GUARDED_INPUT, is_edge
from service.api_core.host_proof import judge_host_proof, presented_proof
from service.api_core.records import _terminal_session_to_dict
from service.api_core.routing import domain_router
from service.api_core.terminal_control_status import (
    CONTROL_OUTCOMES,
    TERMINAL_NEUTRAL_OUTCOMES,
    _apply_terminal_status_from_control,
    neutral_report_problem,
)
from service.api_core.terminal_controls_io import (
    _claim_terminal_controls_once,
    _terminal_control_to_dict,
)
from service.terminal_write_queue import TERMINAL_OUTPUT_WRITES
from service.api_core.typed_message_runs import settle_typed_runs
from service.api_core.ws import _get_ws
from service.clock import now as _now
from service.db import get_db
# ALIASED, and copying it without the alias is an import error rather than a silent one — the sweep
# caught exactly that here. The leaf calls it `resize_live_screen`; every caller in the router layer
# has always spelled it `_resize_live_terminal_screen`, and keeping that spelling is what makes the
# moved body byte-identical.
from service.terminal_snapshot import resize_live_screen as _resize_live_terminal_screen

# Imported for ANNOTATIONS as well as calls: under postponed evaluation a missing model does not fail
# import, it silently demotes the request body to a query parameter and the endpoint 422s.
from service.models import TerminalControlClaim, TerminalControlUpdate

router = domain_router()



@router.post("/terminals/controls/claim")
async def claim_terminal_controls(req: TerminalControlClaim, request: Request):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Fallback 1s matches
    # the legacy 800ms console-control poll so interactivity latency never regresses.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_terminal_controls_once(req, request),
        terminal_controls_is_empty,
        scope="terminal-control",
        fallback_s=1.0,
        request=request,
        lock_result={"ok": True, "controls": []},
    )



@router.patch("/terminals/controls/{control_id}")
async def update_terminal_control(control_id: str, req: TerminalControlUpdate, request: Request):
    status = str(req.status or "").strip().lower()
    if status not in CONTROL_OUTCOMES:
        raise HTTPException(400, f'Unsupported terminal control status "{req.status}"')
    problem = neutral_report_problem(req, status)
    if problem:
        raise HTTPException(400, problem)
    if req.refusal is not None and status != "refused":
        raise HTTPException(400, f'A "{status}" terminal control report cannot carry a refusal')
    neutral = status in TERMINAL_NEUTRAL_OUTCOMES
    db = await get_db()
    try:
        # THE MACHINE THE CONTROL WAS QUEUED FOR SAYS WHAT HAPPENED TO IT, beyond the API key (independent review of
        # the 0.8.5 claim fix): a forged report could mark an operator's stop handled while the worker ran. The owner
        # is the persisted control's environment, never a request field, and the write lock is taken before the
        # first read and held through the commit, so an enrollment cannot land between the judge and the writes.
        # A machine with no proof yet, or none recorded, is let through, as the claim route does: trust on first use.
        await db.execute("BEGIN IMMEDIATE")
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        if not control:
            raise HTTPException(404, f'Terminal control "{control_id}" not found')
        owner = await (await db.execute(
            "SELECT machine_id FROM environments WHERE id = ?", (control["environment_id"],))).fetchone()
        if not owner:
            # Not the empty-machine branch below: a control whose environment row is gone has no owner to judge.
            raise HTTPException(404, f'Environment "{control["environment_id"]}" of terminal control "{control_id}" not found')
        proof = await judge_host_proof(db, [owner["machine_id"] or ""], presented_proof(request))
        if proof.refusal:
            raise HTTPException(403, proof.refusal)
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (control["terminal_id"],))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{control["terminal_id"]}" not found')
        # #74: a guarded write is reported once, by the claim that took it. A second or stale report writes nothing.
        guarded = control["action"] == GUARDED_INPUT
        if guarded and control["status"] != "claimed":
            raise HTTPException(409, f'Terminal control "{control_id}" is {control["status"]}, not claimed; its report '
                                     'is already recorded or it was never handed out')
        if guarded and status == "refused" and req.refusal is not None and req.refusal.code == NOT_IDLE and not (
                req.refusal.lifetime and is_edge(req.refusal.readyEdge, 0)):
            raise HTTPException(422, "A not-idle refusal names its lifetime and the readyEdge it judged at, a whole "
                                     "number from 0")
        now = _now()
        await db.execute(
            """
            UPDATE terminal_controls
            SET status = ?, handled_at = ?, error = ?
            WHERE id = ?
            """,
            (status, now, req.error or "", control_id),
        )
        # Before the terminal's own status below, so a message that was not typed fails for that reason.
        typed = await settle_typed_runs(db) if control["action"] == "input" else 0
        # Persist the PTY root pid reported by the owning bridge (start-control
        # attach). Stored so Dashboard Stop/Restart can kill-by-pid even if the
        # owning bridge later dies and the PTY is orphaned. Only set on a real
        # positive value — never blank out an existing pid.
        report_pid = str(req.processId or "").strip()
        if report_pid:
            await db.execute(
                "UPDATE terminal_sessions SET process_id = ? WHERE id = ?",
                (report_pid, terminal["id"]),
            )
        settle_again = await deferred_compaction.settle_report(db, control_id, status, req.refusal) if guarded else ""
        # A neutral report writes the control row above and the event below, and nothing about the terminal.
        terminal_status = "" if neutral else await _apply_terminal_status_from_control(
            db, req, control, terminal, status, now)
        # A3 real-cols (2026-07-02): a COMPLETED resize control means the bridge actually
        # applied these dims to the PTY — record them as the terminal's authoritative size.
        # GET /terminals prefers this over the infer_source_width heuristic, so the console
        # snapshot renders at the PTY's true width (kills the live-redraw garble caused by
        # inferred≠actual width).
        if (
            status == "completed"
            and str(control["action"] or "").strip().lower() == "resize"
            and int(control["cols"] or 0) > 0
            and int(control["rows"] or 0) > 0
        ):
            await db.execute(
                "UPDATE terminal_sessions SET cols = ?, rows = ? WHERE id = ?",
                (int(control["cols"]), int(control["rows"]), terminal["id"]),
            )
            _resize_live_terminal_screen(terminal["id"], control["cols"], control["rows"])
        # AND THE SIZE THE HOST SAYS IT ACTUALLY HAS, which is a different fact from the one above.
        # That branch records what the service ASKED for on a resize; this records what the host
        # REPORTS, so it also covers the start control -- where the request is always 0 and the pty
        # is nonetheless opened at some real width.
        #
        # PLACED AFTER the resize branch deliberately: when a control both requests and reports a
        # size, the report wins. The host is the only party that knows what its pty actually took;
        # the request is a wish, and a clamped or refused resize would otherwise be recorded as
        # though it had applied.
        reported_cols = int(req.cols or 0)
        reported_rows = int(req.rows or 0)
        if status == "completed" and reported_cols > 0 and reported_rows > 0:
            await db.execute(
                "UPDATE terminal_sessions SET cols = ?, rows = ? WHERE id = ?",
                (reported_cols, reported_rows, terminal["id"]),
            )
            _resize_live_terminal_screen(terminal["id"], reported_cols, reported_rows)
        if req.output:
            latest_terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal["id"],))).fetchone()
            # UNDER THE WRITE QUEUE'S LOCK, AND RE-READ INSIDE IT, because this is the SECOND writer
            # of one column. The append is a read-modify-write and every streamed frame does the
            # same thing behind `_write_lock`, so a control reporting output during a flush used to
            # lose one side's bytes entirely. The re-read on the line above narrows that window and
            # cannot close it -- the row it returns is already stale by the time the lock is free,
            # which is why the id goes in and the row is fetched again inside.
            await TERMINAL_OUTPUT_WRITES.append_outside_the_queue(
                db, terminal["id"], req.output, status=terminal_status,
                fallback=latest_terminal or terminal,
            )
        await _append_terminal_event(
            db,
            terminal["id"],
            f"terminal_control_{status}",
            json.dumps({"controlId": control_id, "action": control["action"], "error": req.error or ""}),
        )
        await db.commit()
        if typed:
            longpoll.notify("dispatch")  # a run waiting behind this one
        if settle_again:
            # Its host reported the agent ready again before this refusal arrived: that readiness is not lost.
            await deferred_compaction.settle(db, settle_again)
        updated = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        updated_terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal["id"],))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_updated", {"terminalId": terminal["id"], "controlId": control_id, "status": status})
        return {"ok": True, "control": _terminal_control_to_dict(updated), "terminal": _terminal_session_to_dict(updated_terminal)}
    finally:
        await db.close()
