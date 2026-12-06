"""Keep an unclaimed channel self-wake on an exact managed restart."""
from service.api_core.channel_delivery import _CHANNEL_CLAIM_RUNTIMES, _CHANNEL_SIDECAR_DELIVERY_RUNTIMES
from service.api_core.events import _append_dispatch_event
from service.api_core.terminal_status import _TERMINAL_ACTIVE_STATUSES
from service.reconcilers.status_cache import invalidate_agent_live_state


RESERVATION = 'restart_continuation_reserved'
INTERRUPTED_CLAIM = 'restart_claim_interrupted'
SERVICE_RESTART_EVENTS = frozenset({RESERVATION, INTERRUPTED_CLAIM})

# Env also reports a refused launch after a successful stop. That refusal,
# a failure, and a mismatched success do not release the old task for replay.
CLAIM_REQUEUE_ALLOWED = """
    NOT EXISTS (SELECT 1 FROM agent_lifecycle_requests held
        WHERE held.id = dispatch_runs.restart_claim_request_id
          AND (held.status != 'refused' OR held.outcome LIKE 'stopped; not restarted:%'))
"""
_ACTIVE = ', '.join(repr(s) for s in sorted(_TERMINAL_ACTIVE_STATUSES))
_SIDECAR_RUNTIMES = ', '.join(repr(s) for s in sorted(_CHANNEL_CLAIM_RUNTIMES & _CHANNEL_SIDECAR_DELIVERY_RUNTIMES))

REPLACEMENT_JOIN = """
    LEFT JOIN lifecycle_launches replacement ON replacement.request_id = restart.id
    LEFT JOIN terminal_sessions replacement_terminal ON replacement_terminal.id = replacement.terminal_id
        AND replacement_terminal.agent_id = r.target_agent
        AND replacement_terminal.session_id = replacement.session_id
        AND replacement_terminal.environment_id = replacement.environment_id
"""

RESERVATION_JOIN = f"""
    LEFT JOIN dispatch_events reserved ON reserved.id = (
        SELECT MAX(e.id) FROM dispatch_events e
        WHERE e.run_id = r.id AND e.event_type = '{RESERVATION}'
    )
    LEFT JOIN lifecycle_launches original ON original.terminal_id = json_extract(reserved.body, '$.oldTerminalId')
    LEFT JOIN agent_lifecycle_requests restart
        ON restart.id = json_extract(reserved.body, '$.requestId') AND restart.agent_id = r.target_agent
    {REPLACEMENT_JOIN}
"""

REPLACEMENT_READY = f"""
    restart.status = 'done' AND restart.outcome = 'restart'
    AND restart.id = json_extract(replacement.attachment_json, '$.requestId')
    AND replacement_terminal.id = json_extract(replacement.attachment_json, '$.terminalId')
    AND restart.result_lifetime = json_extract(replacement.attachment_json, '$.lifetime')
    AND restart.result_lifetime != restart.expected_lifetime
    AND replacement_terminal.runtime IN ({_SIDECAR_RUNTIMES})
    AND replacement_terminal.runtime = json_extract(original.launch_json, '$.runtime')
    AND replacement_terminal.status IN ({_ACTIVE})
"""

CLAIM_FENCE = f"""
    (reserved.id IS NULL OR (r.claimed_at IS NULL AND replacement_terminal.id = ?
      AND replacement_terminal.runtime = ? AND {REPLACEMENT_READY}))
"""
BACKSTOP_FENCE = f"""
    NOT EXISTS (SELECT 1 FROM dispatch_events e
        WHERE e.run_id = r.id AND e.event_type = '{RESERVATION}' AND r.claimed_at IS NULL)
"""


def sidecar_claim_terminal(req, is_sidecar, session_mode):
    if (is_sidecar and req.bridgeId and session_mode == 'managed'
            and 'channel' in (req.executionModes or [])):
        return req.terminalId or ''
    return ''


async def record_sidecar_claim_terminal(db, req, terminal_id):
    """Record adoption from a real claim before the independent busy gate."""
    if not terminal_id:
        return
    await db.execute(f"""
        UPDATE bridge_instances SET terminal_id = ?
        WHERE id = ? AND agent_id = ? AND COALESCE(terminal_id, '') != ?
          AND runtime IN ({_SIDECAR_RUNTIMES})
          AND NOT EXISTS (SELECT 1 FROM terminal_sessions old
              WHERE old.id = bridge_instances.terminal_id AND old.status IN ({_ACTIVE}))
          AND EXISTS (SELECT 1 FROM terminal_sessions t JOIN lifecycle_launches born
              ON (born.terminal_id, born.session_id, born.environment_id) = (t.id, t.session_id, t.environment_id)
              WHERE t.id = ? AND t.agent_id = bridge_instances.agent_id AND t.status IN ({_ACTIVE})
                AND t.runtime = bridge_instances.runtime
                AND json_extract(born.attachment_json, '$.terminalId') = t.id)
    """, (terminal_id, req.bridgeId, req.agentId, terminal_id, terminal_id))


async def reserve_at_old_exit(db, terminal_id, reason, now):
    """An old client or unproved attachment follows ordinary terminal failure."""
    await _reserve(db, reason, now, 'terminal.id = ?', (terminal_id,))


async def reserve_before_replacement(db, request_id, environment_id, launch_runtime, now):
    # Env prepares the replacement after stopping the old lifetime. The independently
    # drained terminal output can report that exit after the replacement starts polling.
    await _reserve(db, 'Terminal ended before the channel bridge claimed the run.', now,
                   'l.id = ? AND terminal.environment_id = ? AND terminal.runtime = ?',
                   (request_id, environment_id, launch_runtime))


_OLD_RESTART_JOIN = f"""
    FROM lifecycle_launches old
    JOIN terminal_sessions terminal ON (terminal.id, terminal.environment_id, terminal.session_id) =
        (old.terminal_id, old.environment_id, old.session_id)
        AND terminal.status IN ({_ACTIVE}) AND terminal.runtime IN ({_SIDECAR_RUNTIMES})
    JOIN agent_lifecycle_requests birth ON birth.id = old.request_id
    JOIN agent_lifecycle_requests l ON l.agent_id = birth.agent_id
      AND l.machine_id = birth.machine_id AND l.store_id = birth.store_id
      AND l.expected_incarnation = birth.expected_incarnation
      AND l.expected_lifetime = json_extract(old.attachment_json, '$.lifetime')
    JOIN dispatch_runs r ON r.target_agent = l.agent_id
    WHERE terminal.agent_id = birth.agent_id
      AND birth.status = 'done' AND birth.result_lifetime = l.expected_lifetime
      AND json_extract(old.attachment_json, '$.terminalId') = old.terminal_id
      AND l.action = 'restart' AND l.status = 'claimed' AND l.fresh_context = 0
"""


def _old_sidecar(claim_match=''):
    return f"""EXISTS (SELECT 1 FROM bridge_instances b WHERE b.agent_id = l.agent_id
        AND b.bridge_kind = 'channel-sidecar' AND b.runtime = terminal.runtime
        AND b.session_mode = 'managed' AND b.terminal_id = old.terminal_id AND b.superseded_by = ''
        {claim_match})"""


async def _reserve(db, reason, now, scope, params):
    await db.execute(f"""
        INSERT INTO dispatch_events(run_id, event_type, body, created_at)
        SELECT r.id, ?, json_object('requestId', l.id, 'oldTerminalId', old.terminal_id, 'reason', ?), ?
        {_OLD_RESTART_JOIN} AND ({scope}) AND {_old_sidecar()}
          AND r.from_agent = r.target_agent AND r.queue_if_busy = 1 AND r.execution_mode = 'channel'
          AND r.status = 'queued' AND r.dispatch_mode != 'message_only'
          AND COALESCE(r.result_message_id, '') = ''
          AND r.claimed_at IS NULL AND r.started_at IS NULL
          AND COALESCE(r.claim_bridge_id, '') = '' AND COALESCE(r.claim_machine_id, '') = ''
          AND NOT EXISTS (SELECT 1 FROM dispatch_events e WHERE e.run_id = r.id AND e.event_type = ?)
    """, (RESERVATION, reason, now, *params, RESERVATION))


# A receipt or a reply wins over notice creation, including a delivered run
# which was later closed by ordinary terminal cleanup.
UNCONFIRMED_CLAIM = """
    COALESCE(r.result_message_id, '') = '' AND COALESCE(r.started_at, '') = ''
    AND NOT EXISTS (SELECT 1 FROM dispatch_events e WHERE e.run_id = r.id AND e.event_type = 'delivered')
"""


async def capture_interrupted_claim(db, request_id, environment_id):
    await db.execute(f"""
        UPDATE dispatch_runs SET restart_claim_request_id = ?
        WHERE id = (
            SELECT CASE WHEN COUNT(*) = 1 THEN MAX(r.id) END
            {_OLD_RESTART_JOIN} AND l.id = ? AND old.environment_id = ?
              AND {_old_sidecar('AND b.id = r.claim_bridge_id')}
              AND r.status = 'claimed' AND r.execution_mode = 'channel'
              AND r.claim_terminal_id = terminal.id AND r.runtime = terminal.runtime
              AND r.claim_machine_id = l.machine_id AND COALESCE(r.claimed_at, '') != ''
              AND {UNCONFIRMED_CLAIM}
        ) AND {CLAIM_REQUEUE_ALLOWED}
    """, (request_id, request_id, environment_id))


async def reserve_replacement_notice(db, run_id, request_id, old_terminal, now):
    await db.execute("""
        INSERT INTO dispatch_events(run_id, event_type, body, created_at)
        VALUES (?, ?, json_object('requestId', ?, 'oldTerminalId', ?), ?)
    """, (run_id, RESERVATION, request_id, old_terminal, now))


async def finish_queued_run(db, run_id, terminal_id, reason, now):
    changed = await db.execute("""
        UPDATE dispatch_runs SET status = 'failed',
            summary = COALESCE(NULLIF(summary, ''), ?), error_text = COALESCE(NULLIF(error_text, ''), ?),
            finished_at = COALESCE(finished_at, ?)
        WHERE id = ? AND status = 'queued'
    """, (reason, reason, now, run_id))
    if changed.rowcount:
        await _append_dispatch_event(db, run_id, 'terminal_closed', f'{reason} terminalId={terminal_id}')
    return bool(changed.rowcount)


async def fail_released_runs_at_replacement_exit(db, terminal_id, agent_id, reason, now):
    rows = await (await db.execute(f"""
        SELECT r.id FROM dispatch_runs r {RESERVATION_JOIN}
        WHERE r.target_agent = ? AND r.status = 'queued'
          AND restart.status = 'done' AND replacement_terminal.id = ?
    """, (agent_id, terminal_id))).fetchall()
    failed = 0
    for row in rows:
        failed += await finish_queued_run(db, row['id'], terminal_id, reason, now)
    return failed


async def fail_lost_replacements(db, now):
    """A reconciled terminal loss is proof too. No result means no settlement."""
    rows = await (await db.execute(f"""
        SELECT r.id, r.target_agent, replacement.terminal_id
        FROM dispatch_runs r {RESERVATION_JOIN}
        WHERE r.status = 'queued' AND restart.status = 'done'
          AND NOT COALESCE(({REPLACEMENT_READY}), 0)
    """)).fetchall()
    for row in rows:
        if await finish_queued_run(db, row['id'], row['terminal_id'],
                                   'Restart replacement ended before the channel bridge claimed the run.', now):
            await invalidate_agent_live_state(db, row['target_agent'])


async def settle_restart_result(db, request_id, now):
    """The exact receipt releases its reservation, or applies the old terminal's failure."""
    rows = await (await db.execute(f"""
        SELECT r.id, r.target_agent, json_extract(reserved.body, '$.oldTerminalId') AS old_terminal,
               json_extract(reserved.body, '$.reason') AS reason, ({REPLACEMENT_READY}) AS ready
        FROM dispatch_runs r {RESERVATION_JOIN}
        WHERE r.status = 'queued' AND restart.id = ?
    """, (request_id,))).fetchall()
    for row in rows:
        if row['ready']:
            # Eligibility moved, not status. The existing commit scope wakes dispatch claims.
            await db.execute("UPDATE dispatch_runs SET status = status WHERE id = ? AND status = 'queued'", (row['id'],))
        elif await finish_queued_run(db, row['id'], row['old_terminal'], row['reason'], now):
            await invalidate_agent_live_state(db, row['target_agent'])
