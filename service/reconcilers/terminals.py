"""Close idle workers and clear stale managed terminals after a switch to resident."""

from __future__ import annotations

import json
import logging

from service.api_core.terminal_status import TERMINAL_LIVE_FILTER_SQL
from service.api_core.idle_worker_query import _select_idle_virtual_rpc_workers
from service.api_core.serialization import _json_loads_or  # v0.5.1c: the leaf owner, not via the router
from service.api_core.events import (
    _append_terminal_control,
    _append_terminal_event,
)
from service.api_core.virtual_rpc import VIRTUAL_RPC_COMMAND_SET
from service.clock import now as _now
from service.reconcilers.status_cache import invalidate_agent_live_state as _invalidate_agent_live_state

logger = logging.getLogger(__name__)


async def _close_idle_virtual_rpc_workers(db, *, idle_close_minutes: int, limit: int = 200) -> list[dict[str, str]]:
    """Auto-close managed worker terminals idle longer than configured."""
    # One setting since 2026-09-19: `worker_idle_close_minutes`, 0 = off. It was a toggle plus a
    # window, which is two keys for one knob.
    minutes = int(idle_close_minutes or 0)
    if minutes <= 0:
        return []
    rows = await _select_idle_virtual_rpc_workers(db, minutes, limit)
    now = _now()
    closed: list[dict[str, str]] = []
    for row in rows:
        terminal_id = str(row["id"] or "").strip()
        owner_agent = str(row["agent_id"] or "").strip()
        command = str(row["command"] or "").strip()
        if not terminal_id:
            continue
        is_virtual_rpc = command in VIRTUAL_RPC_COMMAND_SET
        has_bridge_owner = bool(str(row["environment_id"] or "").strip() and str(row["bridge_id"] or "").strip())
        next_status = "stopped" if is_virtual_rpc or not has_bridge_owner else "stopping"
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = ?,
                stopped_at = CASE WHEN ? = 'stopped' THEN COALESCE(stopped_at, ?) ELSE stopped_at END,
                updated_at = ?,
                error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
            WHERE id = ?
            """,
            (
                next_status,
                next_status,
                now,
                now,
                f"Auto-closed: idle longer than worker_idle_close_minutes={minutes}.",
                terminal_id,
            ),
        )
        if not is_virtual_rpc and has_bridge_owner:
            await _append_terminal_control(
                db,
                terminal_id=terminal_id,
                environment_id=str(row["environment_id"] or "").strip(),
                bridge_id=str(row["bridge_id"] or "").strip(),
                action="stop",
                requested_by="auto-close-idle-worker",
            )
        await _append_terminal_event(
            db,
            terminal_id,
            "managed_worker_auto_closed_idle",
            json.dumps({"agentId": owner_agent, "idleMinutes": minutes, "status": next_status}),
        )
        session_id = str(row["agent_session_id"] or "").strip()
        if session_id:
            await db.execute(
                """
                UPDATE agent_sessions
                SET terminal_status = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (next_status, now, session_id),
            )
        if owner_agent:
            agent_row = await (await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (owner_agent,))).fetchone()
            if agent_row:
                rs = _json_loads_or(agent_row["runtime_state"], {}) or {}
                changed = False
                if str(rs.get("virtualTerminalId") or "").strip() == terminal_id:
                    rs.pop("virtualTerminal", None)
                    rs.pop("virtualTerminalId", None)
                    changed = True
                if str(rs.get("terminalId") or "").strip() == terminal_id:
                    rs.pop("terminalId", None)
                    changed = True
                if changed:
                    await db.execute(
                        "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
                        (json.dumps(rs), now, owner_agent),
                    )
            await _invalidate_agent_live_state(db, owner_agent)
        closed.append({"terminalId": terminal_id, "agentId": owner_agent})
    return closed


async def _reconcile_stale_managed_terminals_for_resident_agents(db) -> int:
    """Service-start event-driven cleanup.

    When the service container restarts, any in-flight managed wrapper
    PTYs are dead (their bridge process died with the previous service).
    For agents that are currently registered as resident (operator's
    *-aify wrapper owns the terminal), the existing managed PTY rows
    must NOT be displayed as live consoles — the dashboard would show
    ghosts and users get confused.

    This sweep fires once at service startup (an event, not a timer).
    For each resident agent, mark any terminal_sessions in active
    states as stopped and clear the agent_sessions.terminal_id binding
    so the dashboard renders the resident-owned state cleanly.

    Returns the number of terminal_sessions that were reconciled.
    """
    cursor = await db.execute(
        f"""
        SELECT t.id AS terminal_id, t.agent_id
        FROM terminal_sessions t
        JOIN agents a ON a.id = t.agent_id
        WHERE a.session_mode = 'resident'
          AND t.status IN {TERMINAL_LIVE_FILTER_SQL}
        """
    )
    rows = await cursor.fetchall()
    if not rows:
        return 0
    now = _now()
    for row in rows:
        terminal_id = row["terminal_id"]
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = 'stopped',
                stopped_at = ?,
                updated_at = ?,
                error = COALESCE(NULLIF(error, ''), 'reconciled_at_service_startup_resident_owns_agent')
            WHERE id = ?
            """,
            (now, now, terminal_id),
        )
        await _append_terminal_event(
            db,
            terminal_id,
            "reconciled_at_service_startup",
            json.dumps({
                "agentId": row["agent_id"],
                "reason": "agent is registered as resident; bridge-spawned managed PTY rows from before service-restart are dead",
            }),
        )
        await db.execute(
            """
            UPDATE agent_sessions
            SET terminal_id = '',
                terminal_status = ''
            WHERE terminal_id = ?
            """,
            (terminal_id,),
        )
    return len(rows)
