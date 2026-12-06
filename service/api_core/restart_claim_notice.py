"""Settle a captured claim and tell only its exact replacement what is uncertain."""
import json
import time
import uuid

from service.api_core.dispatch_runs import _create_dispatch_runs
from service.api_core.events import _append_dispatch_event
from service.api_core.message_view import SERVICE_SENDER
from service.api_core.restart_continuations import (
    INTERRUPTED_CLAIM, REPLACEMENT_JOIN, REPLACEMENT_READY, UNCONFIRMED_CLAIM,
    reserve_replacement_notice,
)
from service.reconcilers.status_cache import invalidate_agent_live_state


_REASON = 'Interrupted by restart; delivery to the previous session is unconfirmed.'
_WARNING = ('Delivery to the previous session is unconfirmed. '
            'Check its transcript or the inbox before redoing the task.')


async def settle_interrupted_claim(db, request_id, environment_id, now):
    row = await (await db.execute(f"""
        SELECT r.id, r.from_agent, r.target_agent, r.subject, r.message_id, r.claim_terminal_id
        FROM dispatch_runs r
        JOIN agent_lifecycle_requests restart ON restart.id = r.restart_claim_request_id
            AND restart.agent_id = r.target_agent
        JOIN lifecycle_launches original ON original.terminal_id = r.claim_terminal_id
        {REPLACEMENT_JOIN}
        WHERE restart.id = ? AND original.environment_id = ?
          AND replacement.environment_id = original.environment_id
          AND r.status IN ('claimed', 'failed', 'cancelled') AND {UNCONFIRMED_CLAIM}
          AND {REPLACEMENT_READY}
    """, (request_id, environment_id))).fetchone()
    if row is None:
        return
    await db.execute("""
        UPDATE dispatch_runs SET status = CASE WHEN status = 'claimed' THEN 'failed' ELSE status END,
            summary = ?, error_text = ?, finished_at = COALESCE(finished_at, ?)
        WHERE id = ?
    """, (_REASON, _REASON, now, row['id']))
    await _append_dispatch_event(db, row['id'], INTERRUPTED_CLAIM,
                                 json.dumps({'requestId': request_id, 'reason': _REASON}))
    await _write_notice(db, row, request_id, now)
    await invalidate_agent_live_state(db, row['target_agent'])


async def _write_notice(db, run, request_id, now):
    subject = 'Interrupted claim after restart'
    fields = [('Run ID', run['id']), ('Sender', run['from_agent']),
              ('Subject', run['subject']), ('Message ID', run['message_id'] or None)]
    body = '\n'.join(f'{label}: {json.dumps(value)}' for label, value in fields) + '\n\n' + _WARNING
    ts = int(time.time() * 1000)
    message_id = f'{ts}-{uuid.uuid4().hex[:8]}'
    recipient = run['target_agent']
    await db.execute("""
        INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority,
                              dispatch_requested, timestamp)
        VALUES (?, ?, ?, 'direct', 'info', ?, ?, 'normal', 1, ?)
    """, (message_id, SERVICE_SENDER, recipient, subject, body, ts))
    [notice] = await _create_dispatch_runs(
        db, [recipient], from_agent=SERVICE_SENDER, message_type='info', subject=subject, body=body,
        priority='normal', in_reply_to=None, dispatch_mode='start_if_possible', execution_mode='channel',
        requested_runtime=None, message_id=message_id, require_reply=False, allow_merge=False,
    )
    await reserve_replacement_notice(db, notice['runId'], request_id, run['claim_terminal_id'], now)
