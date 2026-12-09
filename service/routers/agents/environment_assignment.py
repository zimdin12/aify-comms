"""Placing an agent in an environment: workspace, capabilities, and the spawn spec that follows.

Extracted from `service/routers/agents/config.py` in v0.5.4. Closure measured before the move:
`api_core` and `service` leaves only, nothing local, nothing borrowed from `agents/shared.py`.

THIS IS NOT A CONFIG PATCH, which is why it is no longer filed with them. The three handlers left
behind set one field on an agent. This one decides WHERE the agent runs, and everything downstream
follows from that answer: the workspace path, the capabilities it is credited with, the runtime
handle it keeps or loses, and the spawn spec that will be used the next time it is started. At 186
lines it was also the reason `config.py` was 444.

A REASSIGNMENT IS A RETARGET, NOT A CREATE. An agent already holding a runtime handle keeps it if
the new environment can host that runtime, and loses it if not — which is the difference between
moving an agent and orphaning one. `_upsert_spawn_spec_for_assignment` carries the other half: a
saved managed config has to follow the agent, or the next start goes to the old environment.

Body and route decorator are byte-identical to what stood in `config.py`. The router is built through
`domain_router()`, which rejects a hand-passed `route_class`, so a new surface cannot opt out of the
bounded SQLite write-lock retry.
"""

from __future__ import annotations

import json
import time
import uuid

from fastapi import HTTPException, Request

from service.api_core.capabilities import _default_capabilities_for
from service.api_core.operator_authz import prove_operator, recorded_operator_actor
from service.api_core.records import _environment_record_to_dict
from service.api_core.routing import domain_router
from service.api_core.runtime import _normalize_runtime, _normalize_session_mode, _runtime_capability_for_environment
from service.api_core.runtime_state import _runtime_handle_from_state, _runtime_state_with_handle
from service.api_core.serialization import _json_loads_or, _normalize_machine_id
from service.api_core.harness_defaults import with_defaults
from service.api_core.settings import _load_settings
from service.api_core.spawn_spec_assignment import _upsert_spawn_spec_for_assignment
from service.api_core.validation import validate_name
from service.api_core.workspace import _workspace_for_environment
from service.api_core.definition_requests import assignment_for_its_host
from service.api_core.ws import _get_ws
from service.clock import now as _now
from service.db import get_db
from service.reconcilers.status_cache import invalidate_agent_live_state

# Imported for ANNOTATIONS as well as calls: under postponed evaluation a missing model does not fail
# import, it silently demotes the request body to a query parameter and the endpoint 422s.
from service.models import AgentEnvironmentAssignRequest

router = domain_router()



@router.post("/agents/{agent_id}/environment")
async def assign_agent_environment(agent_id: str, req: AgentEnvironmentAssignRequest, request: Request):
    # spawn_spec_assignment.py records an omitted name as `dashboard`.
    requested_by = recorded_operator_actor(req.requestedBy, request, action="assigning an agent's environment as the operator")
    # THE OPERATOR'S, for every agent (external review of 0.8.4): this rewrites an undefined agent's model,
    # effort, workspace and mode, and the owner's 2026-10-02 ruling makes those operator-protected, as PATCH
    # /effort already is. Only the dashboard calls it.
    operator = prove_operator(requested_by, request, action="assign an agent's environment")
    validate_name(agent_id, "agent ID")
    environment_id = str(req.environmentId or "").strip()
    if not environment_id:
        raise HTTPException(400, "environmentId is required")

    db = await get_db()
    try:
        agent_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        agent = await agent_cursor.fetchone()
        if not agent:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
        env_row = await env_cursor.fetchone()
        if not env_row:
            raise HTTPException(404, f'Environment "{environment_id}" not found')
        environment = _environment_record_to_dict(env_row)
        if str(environment.get("status") or "").lower() != "online":
            raise HTTPException(409, f'Environment "{environment_id}" is {environment.get("status") or "unknown"}, not online')
        # A DEFINED AGENT RUNS WHERE IT IS DEFINED (P0 C5): its workspace, model, harness and effort are
        # its definition's, so the assignment becomes a request for its host, and no session is
        # rewritten. An agent defined after this check is assigned as before; that writes only effective
        # columns and sessions, and its definition governs its next start (C7).
        assigned = await assignment_for_its_host(
            db, agent_id, str(env_row["machine_id"] or ""),
            operator,
            _now(), workspace=req.workspace,
            runtime=_normalize_runtime(req.runtime) if req.runtime else "", model=req.model,
            runtime_config=req.runtimeConfig)
        if assigned is not None:
            return assigned

        runtime = _normalize_runtime(req.runtime or agent["runtime"] or "generic")
        if not _runtime_capability_for_environment(environment, runtime):
            raise HTTPException(400, f'Environment "{environment_id}" does not advertise runtime "{runtime}"')
        workspace, workspace_root = _workspace_for_environment(environment, req.workspace, agent["cwd"] or "")
        settings = await _load_settings(db)
        model, runtime_config = with_defaults(
            settings, runtime, str(req.model if req.model is not None else (agent["model"] or "")).strip(),
            {**_json_loads_or(agent["runtime_config"], {}), **(req.runtimeConfig or {})})
        now = _now()
        previous_runtime = _normalize_runtime(agent["runtime"] or runtime)
        latest_session = await (await db.execute(
            """
            SELECT *
            FROM agent_sessions
            WHERE agent_id = ?
            ORDER BY
                CASE WHEN COALESCE(NULLIF(session_handle, ''), '') != '' THEN 0 ELSE 1 END,
                last_seen DESC
            LIMIT 1
            """,
            (agent_id,),
        )).fetchone()
        latest_session_handle = str((latest_session["session_handle"] if latest_session else "") or "").strip()
        agent_runtime_state = _json_loads_or(agent["runtime_state"], {})
        state_handle = _runtime_handle_from_state(previous_runtime, agent_runtime_state)
        # AN UNCHANGED ASSIGNMENT CHANGES NOTHING. The dashboard's edit form re-posted the current
        # environment on every Save, and the rewrite below marked running sessions lost and the agent
        # offline even when only its description had changed (2026-10-14 audit, D3). Compared on the
        # whole resolved assignment, so a same-environment change of workspace, model or config applies.
        # WHERE IT RUNS NOW is the most recent session, not `latest_session`, which prefers any row with a
        # resume handle: an ended session on A kept its handle and answered for an agent running on B
        # (review of 0.9.5).
        current_session = await (await db.execute(
            "SELECT * FROM agent_sessions WHERE agent_id = ? ORDER BY last_seen DESC LIMIT 1", (agent_id,)
        )).fetchone()
        if (
            _normalize_session_mode(agent["session_mode"] or "") == "managed"
            and current_session is not None
            and str(current_session["environment_id"] or "") == environment_id
            and previous_runtime == runtime
            and str(agent["cwd"] or "") == workspace
            and str(agent["model"] or "") == model
            and _json_loads_or(agent["runtime_config"], {}) == runtime_config
            and _normalize_machine_id(agent["machine_id"] or "") == _normalize_machine_id(environment.get("machineId"))
        ):
            return {
                "ok": True,
                "agentId": agent_id,
                "environmentId": environment_id,
                "runtime": runtime,
                "workspace": workspace,
                "spawnSpecId": str(current_session["spawn_spec_id"] or ""),
                "changed": False,
            }
        preserve_handle = ""
        if previous_runtime == runtime:
            preserve_handle = str(agent["session_handle"] or latest_session_handle or state_handle or "").strip()
        preserved_runtime_state = _runtime_state_with_handle(runtime, {}, preserve_handle)

        spec_id = await _upsert_spawn_spec_for_assignment(
            db, agent, agent_id, req, environment_id, runtime, workspace, model, runtime_config, now
        )

        await db.execute(
            """
            UPDATE agent_sessions
            SET environment_id = ?,
                runtime = ?,
                workspace = ?,
                session_handle = ?,
                spawn_spec_id = COALESCE(NULLIF(spawn_spec_id, ''), ?),
                status = CASE WHEN status IN ('starting','running','recovering','restarting') THEN 'lost' ELSE status END,
                ended_at = CASE WHEN status IN ('starting','running','recovering','restarting') THEN COALESCE(ended_at, ?) ELSE ended_at END,
                last_seen = ?
            WHERE agent_id = ?
            """,
            (environment_id, runtime, workspace, preserve_handle, spec_id, now, now, agent_id),
        )
        session_cursor = await db.execute(
            "SELECT id FROM agent_sessions WHERE agent_id = ? ORDER BY last_seen DESC LIMIT 1",
            (agent_id,),
        )
        existing_session = await session_cursor.fetchone()
        if not existing_session:
            session_id = f"sess_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            await db.execute(
                """
                INSERT INTO agent_sessions (
                    id, agent_id, environment_id, runtime, workspace, mode,
                    owner_mode, owner_bridge_id, terminal_id, terminal_status, terminal_command, terminal_workspace,
                    process_id, session_handle,
                    app_server_url, spawn_spec_id, spawn_request_id, capabilities, telemetry, status,
                    started_at, last_seen, ended_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session_id,
                    agent_id,
                    environment_id,
                    runtime,
                    workspace,
                    "managed-warm",
                    "managed",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    preserve_handle,
                    "",
                    spec_id,
                    None,
                    json.dumps({"persistent": True, "nativeResume": bool(preserve_handle), "bridgeResume": True, "adopted": True}),
                    "{}",
                    "stopped",
                    now,
                    now,
                    now,
                ),
            )
        await db.execute(
            """
            UPDATE spawn_requests
            SET environment_id = ?,
                runtime = ?,
                workspace = ?,
                workspace_root = ?,
                updated_at = ?
            WHERE agent_id = ?
              AND status IN ('queued','claimed','starting')
            """,
            (environment_id, runtime, workspace, workspace_root, now, agent_id),
        )
        capabilities = _default_capabilities_for(runtime, "managed", preserve_handle, runtime_config)
        await db.execute(
            """
            UPDATE agents
            SET cwd = ?,
                model = ?,
                runtime = ?,
                machine_id = ?,
                launch_mode = 'none',
                session_mode = 'managed',
                session_handle = ?,
                capabilities = ?,
                runtime_config = ?,
                runtime_state = ?,
                status = CASE WHEN status = 'stopped' THEN status ELSE 'offline' END,
                last_seen = ?
            WHERE id = ?
            """,
            (
                workspace,
                model,
                runtime,
                _normalize_machine_id(environment.get("machineId")),
                preserve_handle,
                json.dumps(capabilities),
                json.dumps(runtime_config),
                json.dumps(preserved_runtime_state),
                now,
                agent_id,
            ),
        )
        await invalidate_agent_live_state(db, agent_id)
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_environment_assigned", {"agentId": agent_id, "environmentId": environment_id})
        return {
            "ok": True,
            "agentId": agent_id,
            "environmentId": environment_id,
            "runtime": runtime,
            "workspace": workspace,
            "spawnSpecId": spec_id,
        }
    finally:
        await db.close()
