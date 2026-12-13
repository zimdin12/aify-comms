"""Read committed status inputs for the existing change feed; no roster poll."""

import logging

from service.api_core.settings import _load_settings
from service.api_core.status_refresh import _refresh_agent_live_state
from service.db import get_db

logger = logging.getLogger(__name__)


async def refresh_committed_statuses(agent_ids: set[str]) -> None:
    """Use a separate checkout and refresh every dirty ID, even if a read filled its cache first."""
    async with await get_db() as db:
        settings = await _load_settings(db)
        for agent_id in sorted(agent_ids):
            try:
                await _refresh_agent_live_state(db, agent_id, settings=settings)
            except Exception:
                # Leave recovery to the next publication or sweep, not another immediate flush.
                logger.exception("status refresh failed for agent=%s", agent_id)
