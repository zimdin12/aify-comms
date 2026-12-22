"""One message from the service itself to one agent, sent the way any message is.

It takes the ordinary dispatch path, so every harness receives it as it receives any message: it steers a busy
agent, starts one that may be started, and is stored unwoken for one that may not. `db` is passed in and the caller
owns the commit.
"""
from __future__ import annotations

import time
import uuid

from service.api_core.channel_delivery import _apply_channel_routing_to_claude_runs
from service.api_core.dispatch_run_state import _finalize_dispatch_runs
from service.api_core.dispatch_runs import _create_dispatch_runs
from service.api_core.message_view import SERVICE_SENDER
from service.api_core.send_preflight import _preflight_live_send_recipients
from service.api_core.settings import _load_settings


async def send_service_notice(db, agent_id: str, subject: str, body: str) -> str:
    """Store and dispatch one `info` message to `agent_id`; the message id."""
    launchable, not_started = await _preflight_live_send_recipients(
        db, [agent_id], allow_steer=True, allow_queue_busy=True,
    )
    ts = int(time.time() * 1000)
    message_id = f"{ts}-{uuid.uuid4().hex[:8]}"
    await db.execute(
        "INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority,"
        " dispatch_requested, in_reply_to, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (message_id, SERVICE_SENDER, agent_id, "direct", "info", subject, body,
         "normal", 1 if launchable else 0, None, ts),
    )
    if launchable:
        runs = await _create_dispatch_runs(
            db, [recipient for recipient, _ in launchable],
            from_agent=SERVICE_SENDER, message_type="info", subject=subject, body=body,
            priority="normal", in_reply_to=None, dispatch_mode="start_if_possible",
            execution_mode="managed", requested_runtime=None, message_id=message_id,
            steer=False, require_reply=False,
        )
        await _apply_channel_routing_to_claude_runs(db, runs, await _load_settings(db))
        await _finalize_dispatch_runs(db, runs, launchable, not_started)
    return message_id
