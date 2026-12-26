"""An explicit stop or exit supersedes an inference, even after control history expires."""

import json

from service.api_core.terminal_status import INFERRED_ENDS


async def confirm_reported_end(db, terminal_id, reason="Host reported the process ended."):
    await db.execute(
        "UPDATE terminal_sessions SET error=? "
        "WHERE id=? AND error IN (SELECT value FROM json_each(?))",
        (reason, terminal_id, json.dumps(sorted(INFERRED_ENDS))),
    )


async def confirm_agent_stop(db, agent_id):
    # Already closed terminals get no stop control. Resume permits a new start,
    # not a late heartbeat reviving one of those old workers.
    await db.execute(
        "UPDATE terminal_sessions SET error='Agent stop requested.' "
        "WHERE agent_id=? AND error IN (SELECT value FROM json_each(?))",
        (agent_id, json.dumps(sorted(INFERRED_ENDS))),
    )
