"""Admit a fixed reconnect command into the existing deferred guarded-input queue."""

from fastapi import HTTPException

from service.api_core import deferred_compaction as queue
from service.api_core.agent_sessions import _agent_tombstone
from service.api_core.agent_terminal_ops import _resolve_live_console_terminal
from service.api_core.guarded_input import bound_lifetime, host_guards, stop_owed
from service.clock import now
from service.lifecycle_models import OPEN_STATUSES


async def request_reconnect(db, agent_id, terminal_id, lifetime, episode):
    request_id = f"mcp:{agent_id}:{episode}"
    await db.execute("BEGIN IMMEDIATE")
    try:
        agent = await (await db.execute('SELECT runtime, session_mode, status FROM agents WHERE id=?', (agent_id,))).fetchone()
        if not agent:
            if await _agent_tombstone(db, agent_id):
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        previous = await queue.read(db, request_id)
        if previous:
            same = (previous['agentId'], previous['terminalId'], previous['lifetime']) == (agent_id, terminal_id, lifetime)
            await db.rollback()
            return {'ok': same, 'duplicate': same}
        terminal = await _resolve_live_console_terminal(db, agent_id)
        if (str(agent['session_mode'] or '').strip().lower() != 'managed'
                or str(agent['runtime'] or '').strip().lower() != 'claude-code'
                or agent['status'] == 'stopped' or not terminal or terminal['id'] != terminal_id
                or str(terminal['runtime'] or '').strip().lower() != 'claude-code'
                or await stop_owed(db, terminal_id)):
            await db.rollback()
            return {'ok': False}
        # The channel may be back before the host's first post-restart publication or guard declaration.
        bound = await bound_lifetime(db, agent_id, terminal)
        active = await (await db.execute(queue._ACTIVE_COMPACTION, (agent_id,))).fetchone()
        marks = ','.join('?' for _ in OPEN_STATUSES)
        writing = await (await db.execute(
            f"SELECT 1 FROM terminal_controls WHERE terminal_id=? AND action IN ('input','guarded-input') "
            f"AND status IN ({marks}) LIMIT 1", (terminal_id, *OPEN_STATUSES))).fetchone()
        if not bound or active or writing or not await host_guards(db, terminal):
            await db.rollback()
            return {'ok': False, 'retry': True}
        if bound != lifetime:
            await db.rollback()
            return {'ok': False}
        await db.execute(
            'INSERT INTO native_compact_requests (id,agent_id,terminal_id,session_id,command,state,requested_at,lifetime) '
            'VALUES (?,?,?,?,?,?,?,?)',
            (request_id, agent_id, terminal_id, terminal['session_id'], queue.RECONNECT, queue.DEFERRED, now(), lifetime))
        await db.commit()
    except BaseException:
        await db.rollback()
        raise
    await queue.settle(db, agent_id)
    return {'ok': True}
