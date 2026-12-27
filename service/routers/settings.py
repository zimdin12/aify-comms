"""Service settings routes: read the effective settings, and update them.

v0.5.2c. A route domain extracted from `service/routers/api_v2.py`, built with `domain_router()` so
it cannot be missing the `JsonApiRoute` lock-retry.

NO TAGS ON THIS ROUTER. The parent applies `tags=["api"]` when it includes this one and FastAPI
COMBINES them — declaring the tag here too produced `tags=["api","api"]` on the first domain, which
is visible in the OpenAPI spec and invisible to everything except the route metadata gate.
"""

from __future__ import annotations

import json

from fastapi import HTTPException, Request

from service.api_core.request_body import json_object_body
from service.api_core.operator_authz import operator_key_from, recorded_operator_actor
from service.api_core.routing import domain_router
from service.api_core.serialization import _json_loads_or
from service.api_core.settings import _invalidate_settings_cache, _load_settings, read_settings
from service.api_core.settings_spec import GROUPS, MOVED_DEFAULTS, SETTINGS, SettingError, validate_update
from service.api_core.ws import _get_ws
from service.db import get_db
from service.lifecycle_models import IRREVERSIBLE_ACTIONS

router = domain_router()


async def _moved_defaults(db):
    rows = await (await db.execute("SELECT key, value FROM settings")).fetchall()
    offers = {}
    for key, raw in rows:
        if key in MOVED_DEFAULTS:
            value = _json_loads_or(raw, None)
            if isinstance(value, str) and value.strip() and value.isprintable():
                offers[key] = value
    return offers


async def _remove_moved_default(db, item):
    if not isinstance(item, dict) or set(item) != {"key", "value"}:
        raise HTTPException(400, "Name the old default and the value you moved.")
    key, value = item["key"], item["value"]
    if not isinstance(key, str) or key not in MOVED_DEFAULTS or not isinstance(value, str) or not value.strip():
        raise HTTPException(400, "Only a stored model or effort default can be removed here.")
    await db.execute("BEGIN IMMEDIATE")
    if (await _moved_defaults(db)).get(key) != value:
        raise HTTPException(409, "That default changed or was removed. Reload Settings and check it again.")
    await db.execute("DELETE FROM settings WHERE key = ?", (key,))
    await db.commit()
    return {"removedDefault": key}


# Every value is checked against its declaration in settings_spec.py, and a PUT carrying one the
# setting cannot hold is refused with the reason (400). Until 2026-09-19 an invalid value was dropped
# behind a 200, which the dashboard reported as "Saved".
@router.get("/settings")
async def get_settings(request: Request):
    return await read_settings()


@router.get("/settings/schema")
async def get_settings_schema(request: Request):
    """Settings declarations and the effective operator-key policy for known lifecycle actions."""
    db = await get_db()
    try:
        offers = await _moved_defaults(db)
    finally:
        await db.close()
    return {
        "movedDefaults": offers,
        "groups": list(GROUPS),
        "settings": [s.describe() for s in SETTINGS],
        "lifecycleActionsRequiringOperatorKey": list(IRREVERSIBLE_ACTIONS) if operator_key_from(request) else [],
    }


@router.put("/settings")
async def update_settings(request: Request):
    """Saving settings and removing an old default both require operator proof when configured."""
    recorded_operator_actor(None, request, action="changing the service's settings as the operator")
    body = await json_object_body(request)
    db = await get_db()
    try:
        if set(body) == {"removeMovedDefault"}:
            return await _remove_moved_default(db, body["removeMovedDefault"])
        try:
            clean = validate_update(body)
        except SettingError as exc:
            raise HTTPException(400, str(exc)) from exc
        for key, value in clean.items():
            await db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)", (key, json.dumps(value)))
        _invalidate_settings_cache()
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("settings_updated")
        return await _load_settings(db)
    finally:
        await db.close()
