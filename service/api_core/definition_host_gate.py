"""Only the environment's current claimer may push, claim or report about agent definitions; anything else is refused and counted."""
from __future__ import annotations

from typing import Optional

from fastapi import HTTPException

from service.api_core.definition_snapshot import fence_refusal
from service.api_core.refusal_counts import Path, refusals


def require_claimer(environment: Optional[dict], bridge_id: str, machine_id: str, doing: str = "") -> None:
    """`doing` names the request in the refusal."""
    if why := fence_refusal(environment, bridge_id, machine_id):
        refusals.count(Path.DEFINITION, "not-the-claimer")
        raise HTTPException(409, f"{doing} refused: {why}" if doing else why)
