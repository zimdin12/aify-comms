"""The `messages` route surface: send, inbox, read, search, unsend and compaction.

v0.5.2l, the other half of the dispatch+messages package.

`send_message` is the hottest user-facing path in the product. In v0.5.2l it moved here WHOLE and
byte-identical, and this docstring said it was "not method-split here" — true when written, and no longer
true: v0.5.4 split the 278-line recipient-launch loop out to `api_core/dispatch_start.py`, which is what
brought this file under 1000 lines.

That sentence is corrected rather than deleted because the reasoning behind it still holds and constrains
what may happen next: the route is not to be reshaped, only to have verbatim blocks lifted out under the
inline-back proof in `test_send_message_split_is_inert.py` (retired in v0.6.13). Its line count is deliberately
not restated here — measure the file.

Local helpers are used by message handlers and nothing else; anything shared with dispatch lives in
`shared.py`.
"""

from __future__ import annotations

import json
import logging
import time
import uuid

from fastapi import HTTPException, Request

from service.api_core.send_preflight import _preflight_live_send_recipients
from service.api_core.reply_expectation import (
    _dispatch_requires_reply,
    _message_type_expects_reply,
)
from service.api_core.reply_threading import _thread_reply_onto_dispatch_runs
from service.api_core.send_refusal import _refuse_send_to_unstartable_recipients
from service.api_core.dispatch_hint import unresolved_new_destinations
from service.api_core.wake_notice import REPLAY_NOTICE, held_notice, wake_failed_notice
from service.api_core import switched_view
from service.api_core.console_input_queue import _queue_console_dispatch_inputs
from service.api_core.routing import domain_router
from service.api_core.runtime import _normalize_runtime
from service.api_core.settings import _load_settings
from service.api_core.ws import _get_ws
from service.db import get_db
from service.ntfy import notify_operator

# Imported for ANNOTATIONS as well as calls -- see the note in dispatch.py.
from service.models import MessageSend
from service.api_core.dispatch_launch import _launch_recipients_for_dispatch
from service.api_core.dispatch_run_state import _finalize_dispatch_runs
from service.api_core.validation import _reject_sender_truncated_body, validate_sender
from service.api_core.message_targets import select_message_targets
from service.api_core.agent_sessions import _touch_agent
from service.api_core.external_keys import EXTERNAL_ROUTE, refuse_external_impersonation
from service.api_core.operator_authz import operator_is_acting, refuse_an_unproven_operator_sender
from service.api_core.dispatch_runs import _create_dispatch_runs
from service.api_core.send_nonce import prior_send_for_nonce, send_fingerprint
from service.api_core.status_refresh import _get_recipient_info
from service.reconcilers.dispatch_queue import _close_reconcilable_delivered_runs
from service.routers.dispatch_messages.shared import (
    _primary_result_message_id,
    _resolve_recipient_ids,
    _resolve_reply_parent_message_id,
)
from service.api_core.channel_delivery import (
    _apply_channel_routing_to_claude_runs,
)

logger = logging.getLogger("aify_comms.routers.dispatch_messages.messages")

router = domain_router()







@router.post("/messages/send", openapi_extra=EXTERNAL_ROUTE)
async def send_message(req: MessageSend, request: Request):
    validate_sender(req.from_agent)
    refuse_an_unproven_operator_sender(req.from_agent, request)
    targets = select_message_targets(req.to, req.toRole)
    if targets.error:
        raise HTTPException(400, targets.error)
    req.to, req.toRole = targets.to, targets.to_role
    _reject_sender_truncated_body(req.body)
    # WHICH OTHER MACHINE, when the request carried an external key: set by the key middleware, so it
    # is a fact about the request and not something the sender wrote (service/api_core/external_keys.py).
    external_machine = str(getattr(request.state, "external_machine", "") or "")
    req._external_machine = external_machine
    db = await get_db()
    try:
        if external_machine:
            await refuse_external_impersonation(db, req.from_agent, external_machine)
        await _touch_agent(db, req.from_agent, present=not operator_is_acting(request))
        # NOTE: do NOT clear turn_busy here based on the agent sending a
        # message. The agent might send a reply and then keep working
        # (more tool calls, more analysis, more messages) — clearing on
        # response would flip status to "active" while real work is
        # still happening. Turn-end is a harness-level signal: each
        # runtime delivers its own (codex turn/completed, pi agent_end,
        # hermes process exit, opencode SDK turn-complete). Resident
        # claude under claude-channel.js needs its Stop hook to call
        # the bridge — see install.sh's claude wrapper installation.
        # Idempotency (#240): a bridge send that hit a transient socket error may have
        # actually landed server-side. /messages/send is otherwise non-idempotent (a fresh
        # msg_id per call), so a retry would DOUBLE-send — which is why the bridge excluded
        # it from its retry list and instead DROPPED the send, stranding owed replies. With
        # an optional clientNonce, a retry of the same logical send collapses to the original
        # message: look it up by (from_agent, client_nonce) and short-circuit with the SAME
        # messageId so the bridge can retry safely. Scoped per sender; absent nonce = today's
        # behavior (old bridges omit it, so no dedup — fully backward compatible).
        client_nonce = str(req.clientNonce or "").strip()
        # A retry is the same send when the caller asked for the same thing (`send_nonce.py`); the
        # resolution happens here because the legacy fallback compares the parent it resolved to.
        resolved_in_reply_to, reply_parent_found = await _resolve_reply_parent_message_id(db, req.inReplyTo)
        recipients = await _resolve_recipient_ids(db, to=req.to, to_role=req.toRole, from_agent=req.from_agent)
        fingerprint = send_fingerprint(req) if client_nonce else ""
        if client_nonce:
            prior_id = await prior_send_for_nonce(
                db, req, client_nonce, fingerprint=fingerprint, in_reply_to=resolved_in_reply_to,
            )
            if prior_id is not None:
                return {
                    "ok": True,
                    "messageId": prior_id,
                    "replayed": True,
                    "stored": True,
                    "wakeOutcome": "unknown",
                    "notice": REPLAY_NOTICE,
                    "recipients": [],
                    "recipientStatus": {},
                    "dispatchRuns": [],
                    "notStarted": [],
                    "consoleDeliveries": [],
                    "warnings": [],
                }
        msg_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        ts = int(time.time() * 1000)
        warnings = []
        if req.inReplyTo and not reply_parent_found:
            warnings.append(
                f'inReplyTo "{req.inReplyTo}" did not match an existing message; message was sent unthreaded.'
            )

        # ASYMMETRY: replies bypass the live-wake hard-gate by design.
        # A reply must ALWAYS be persisted + threaded (and close its
        # require_reply run) even when the recipient can't be live-woken —
        # the recipient simply sees it in their inbox. Hard-rejecting a
        # reply because the recipient's bridge is stale dropped legitimate
        # replies (broke managed-hermes self-reply when the original
        # sender's resident bridge was stale) and left the require_reply
        # run open forever. The live-wake hard-gate below stays in force
        # only for NEW dispatches (requests/etc.), never for replies.
        # A reply is identified by a resolved inReplyTo OR type=="response".
        is_reply = bool(resolved_in_reply_to) or str(req.type or "").strip().lower() == "response"

        if not recipients:
            return {"ok": False, "error": "No recipients found", "recipients": []}
        # Nobody's inbox is refused FIRST, woken or not, before the preflight or the launch can change
        # anything. Replies keep their persist-and-thread path (see is_reply above).
        if not is_reply:
            unresolved = await unresolved_new_destinations(db, recipients)
            if unresolved:
                return await _refuse_send_to_unstartable_recipients(db, recipients, unresolved, warnings)

        launchable_recipients = []
        not_started = []
        console_recipients = {}
        dispatch_recipients = [r for r in recipients if r != "dashboard"]
        if req.trigger:
            prefer_steer = (req.steer is not False) and not bool(req.queueIfBusy)
            allow_queue_busy = bool(req.queueIfBusy) or prefer_steer or str(req.type or "").strip().lower() == "response"
            launchable_recipients, not_started = await _preflight_live_send_recipients(
                db,
                dispatch_recipients,
                allow_steer=prefer_steer,
                allow_queue_busy=allow_queue_busy,
            )
            # A recipient that cannot be woken is STORED without a run, and the answer says the wake failed
            # (the owner, 2026-10-16). Nobody's inbox was refused above, before this.
            settings = await _load_settings(db)
            channel_backing_failed = set()
            await _launch_recipients_for_dispatch(channel_backing_failed, console_recipients, db, launchable_recipients, not_started, req, settings)
            launchable_recipients = [
                (recipient_id, execution_mode)
                for recipient_id, execution_mode in launchable_recipients
                if recipient_id not in console_recipients and recipient_id not in channel_backing_failed
            ]
            # A late launch failure is stored without a run like any other unwakeable recipient: whatever
            # landed in not_started gets no run, so a stored-only recipient is never also dispatched.
            stored_only = {str(hint.get("targetAgentId") or "") for hint in not_started}
            launchable_recipients = [(r, mode) for r, mode in launchable_recipients if r not in stored_only]

        linked_result_message_id = _primary_result_message_id(msg_id, recipients)

        inserted_rows = 0
        for index, r in enumerate(recipients):
            recipient_message_id = f"{msg_id}-{r}" if len(recipients) > 1 else msg_id
            dispatch_requested = 1 if req.trigger and r != "dashboard" else 0
            # INSERT OR IGNORE is the ATOMIC half of idempotency (#240): the upfront SELECT
            # is only a fast path and races under concurrent retries; the partial UNIQUE
            # index on (from_agent, client_nonce, to_agent) rejects a duplicate here, and
            # rowcount tells us whether THIS request actually wrote the row. (Empty nonce =
            # not in the index, so nonce-less sends always insert, exactly as before.)
            # The FIRST row reserves the nonce for the whole send (`nonce_primary`, its own partial
            # unique index). A send that loses it has written nothing, and stops here: without the
            # reservation, a concurrent send under the same nonce to OTHER recipients inserted too.
            reserves = 1 if client_nonce and index == 0 else 0
            cursor = await db.execute(
                "INSERT OR IGNORE INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested, in_reply_to, client_nonce, send_fingerprint, nonce_primary, origin, external_machine, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (recipient_message_id,
                 req.from_agent, r, "direct", req.type, req.subject, req.body, req.priority, dispatch_requested, resolved_in_reply_to, client_nonce, fingerprint, reserves,
                 req.origin, external_machine, ts)
            )
            inserted_rows += cursor.rowcount or 0
            if reserves and not cursor.rowcount:
                break

        # Lost the concurrent race (#240): a nonce was supplied but every row was ignored as
        # a duplicate → another (racing) request already committed this exact send. Return
        # its ORIGINAL messageId with ok:true and create NO dispatch runs (the winner made
        # them), so a retry that overlapped the first in-flight request never double-sends.
        if client_nonce and inserted_rows == 0:
            prior_id = await prior_send_for_nonce(
                db, req, client_nonce, fingerprint=fingerprint, in_reply_to=resolved_in_reply_to,
            )
            # Only an identified earlier send is "stored": an id this request minted for rows it never wrote
            # would claim an acceptance nobody can find. Unidentified, the storage is UNKNOWN, not refused:
            # another request under this nonce did write, so 503 lets every caller treat it as an unknown
            # outcome, and a retry under the same nonce reaches the replay above (review of d7173725, R3).
            if not prior_id:
                raise HTTPException(503, "A concurrent send under this nonce won and could not be identified yet; "
                                         "whether this message is stored is unknown. Retry with the same nonce.")
            return {
                "ok": True,
                "messageId": prior_id,
                "replayed": True,
                "stored": True,
                "wakeOutcome": "unknown",
                "notice": REPLAY_NOTICE,
                "recipients": [],
                "recipientStatus": {},
                "dispatchRuns": [],
                "notStarted": [],
                "held": [],
                "consoleDeliveries": [],
                "warnings": [],
            }

        await _thread_reply_onto_dispatch_runs(
            db, req, recipients, msg_id, ts, resolved_in_reply_to, linked_result_message_id,
        )

        dispatch_runs = []
        held = []
        if req.trigger:
            require_reply = _dispatch_requires_reply(req.requireReply, default=_message_type_expects_reply(req.type))
            source_message_ids = {
                recipient_id: (f"{msg_id}-{recipient_id}" if len(recipients) > 1 else msg_id)
                for recipient_id in recipients
            }
            dispatch_runs = await _create_dispatch_runs(
                db,
                [recipient_id for recipient_id, _ in launchable_recipients],
                from_agent=req.from_agent,
                message_type=req.type,
                subject=req.subject,
                body=req.body,
                priority=req.priority,
                in_reply_to=resolved_in_reply_to,
                dispatch_mode="start_if_possible",
                execution_mode="managed",
                requested_runtime=None,
                message_id=msg_id if len(recipients) == 1 else None,
                source_message_ids=source_message_ids,
                steer=prefer_steer,
                queue_if_busy=bool(req.queueIfBusy),
                require_reply=require_reply,
            )
            dispatch_runs = await _finalize_dispatch_runs(db, dispatch_runs, launchable_recipients, not_started)
            await _apply_channel_routing_to_claude_runs(db, dispatch_runs, settings)
            from service.api_core.lifecycle_claim_capabilities import mark_waiting_runs
            warnings.extend(await mark_waiting_runs(db, dispatch_runs))
            # A run queued with nothing that will start it is kept, and the answer says it is held and why (SW5
            # review R3): it is not in notStarted, which would mean no run.
            reasons = await switched_view.held_reasons(db, [r for r, _ in launchable_recipients])
            held = [{"targetAgentId": run.get("targetAgentId"), "runId": run.get("runId"),
                     "reason": reasons[run.get("targetAgentId")]}
                    for run in dispatch_runs if run.get("targetAgentId") in reasons]

        console_deliveries = []
        await _queue_console_dispatch_inputs(
            db, req, msg_id, recipients, console_recipients, console_deliveries, resolved_in_reply_to,
        )

        # Gather recipient status info for sender context
        recipient_info = {}
        for r in recipients:
            info = await _get_recipient_info(db, r)
            if info:
                recipient_info[r] = {
                    "status": info["status"],
                    "unread": info["unread"],
                    "runtime": info["runtime"],
                    "machineId": info["machineId"],
                }

        await db.commit()
        # v0.4 C1 — AFTER commit, so a phone can never buzz for a message that rolled back, and the
        # enqueue can never roll one back. Deliberately OUTSIDE the `if ws:` below: the entire point
        # of the mobile alert is to reach the operator when no dashboard is connected, so gating it
        # on a live websocket would silence it exactly when it is the only channel left.
        # Sync, non-raising, network-free — see service/ntfy.py.
        notify_operator(
            "message_sent",
            {"id": msg_id, "from": req.from_agent, "to": recipients, "subject": req.subject},
        )
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("message_sent", {"id": msg_id, "from": req.from_agent, "to": recipients, "subject": req.subject})
            for r in recipients:
                await ws.notify_agent(r, "new_message", {"from": req.from_agent, "subject": req.subject})
            for run in dispatch_runs:
                if run.get("steered"):
                    continue
                await ws.broadcast("dispatch_queued", {"runId": run["runId"], "targetAgentId": run["targetAgentId"]})
            for delivery in console_deliveries:
                await ws.broadcast("terminal_control_requested", {"terminalId": delivery["terminalId"], "action": "input"})
        return {
            "ok": True,
            "messageId": msg_id,
            "stored": inserted_rows > 0,
            "notice": "" if is_reply else " ".join(t for t in (wake_failed_notice(not_started), held_notice(held)) if t),
            "recipients": recipients,
            "recipientStatus": recipient_info,
            "dispatchRuns": dispatch_runs,
            "notStarted": not_started,
            "held": held,
            "consoleDeliveries": console_deliveries,
            "warnings": warnings,
        }
    finally:
        await db.close()
