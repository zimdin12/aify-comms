"""Read the shared agent-status contract for the service and its Env projection."""
from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType

AGENT_STATUS_CONTRACT_PATH = Path(__file__).with_name("contracts") / "agent-status.json"
_AGENT_STATUS_CONTRACT = json.loads(AGENT_STATUS_CONTRACT_PATH.read_bytes())
_ROWS = _AGENT_STATUS_CONTRACT["statuses"]
VALID_STATUSES = tuple(_ROWS)
AGENT_STATUS_MEANINGS = MappingProxyType({word: row["meaning"] for word, row in _ROWS.items()})
NON_LIVE_AGENT_STATUSES = tuple(word for word, row in _ROWS.items() if not row["live"])
WORKER_AT_REST_STATUSES = tuple(word for word, row in _ROWS.items() if row["atRest"])
ENV_TO_AGENT_STATUS = MappingProxyType(_AGENT_STATUS_CONTRACT["envToComms"])
# Legacy view words can still be projected, but are not Env wire states.
AGENT_STATUS_PROJECTION = MappingProxyType({**_AGENT_STATUS_CONTRACT["legacyProjection"], **ENV_TO_AGENT_STATUS})


def is_live_agent_status(status) -> bool:
    """Whether an agent with this status counts toward the live fleet.

    Prefix-tolerant, because the analytics board matched with `startswith` -- a derived status
    can carry a suffix (`offline (no wake path)`), and an exact-equality port would have
    silently started counting those as live.
    """
    value = str(status or "").strip().lower()
    if not value:
        # Guards fail closed: an agent whose status could not be derived is not evidence of a
        # live worker, and counting it would inflate the utilization denominator.
        return False
    return not any(value.startswith(dead) for dead in NON_LIVE_AGENT_STATUSES)
