"""A message typed into a console settles by the channel's rule, when its host says whether the keys were written.

The run is `running` while the typing is queued. Written, it is `delivered` if a reply is owed, which the reminders then
ask for, and `completed` if none is. Not written, it is `failed`, and the message stays unread. Until issue #31 the
run stayed `running` until the screen looked idle for 20 seconds.
"""
from __future__ import annotations

from service.api_core.events import _append_dispatch_event
from service.clock import now as _now
from service.lifecycle_models import OPEN_SQL
from service.reconcilers.status_cache import invalidate_agent_live_state


async def settle_typed_runs(db) -> int:
    """Settle every typed message whose input control has an outcome.

    A run without a control was written by an older service, which recorded it as delivered when it queued the keys.
    """
    rows = await (await db.execute(
        f"""
        SELECT r.id, r.message_id, r.target_agent, r.require_reply, r.typed_control_id,
               c.status AS control_status, c.error AS control_error
        FROM dispatch_runs r
        LEFT JOIN terminal_controls c ON c.id = r.typed_control_id
        WHERE r.status = 'running' AND r.dispatch_mode = 'terminal'
          AND COALESCE(c.status, '') NOT IN {OPEN_SQL}
        """
    )).fetchall()
    for row in rows:
        now = _now()
        if row["typed_control_id"] and row["control_status"] != "completed":
            status = "failed"
            note = f"The message was not typed into the console: {row['control_error'] or 'its input control is gone'}"
        else:
            status = "delivered" if row["require_reply"] else "completed"
            note = "The message was typed into the console."
            if row["message_id"]:
                await db.execute(
                    "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                    (row["message_id"], row["target_agent"], now),
                )
        await db.execute(
            """
            UPDATE dispatch_runs
            SET status = ?, finished_at = CASE WHEN ? = 'delivered' THEN finished_at ELSE ? END,
                summary = CASE WHEN ? = 'failed' THEN ? ELSE summary END,
                error_text = CASE WHEN ? = 'failed' THEN ? ELSE error_text END
            WHERE id = ? AND status = 'running'
            """,
            (status, status, now, status, note, status, note, row["id"]),
        )
        await _append_dispatch_event(db, row["id"], status, note)
        await invalidate_agent_live_state(db, row["target_agent"])
    return len(rows)
