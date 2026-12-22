"""The `spawn-requests` route domain: create, list, claim and update a spawn request.

v0.5.2g. FOUR HANDLERS MOVE; FOURTEEN HELPERS DO NOT. This tag is explicitly "handlers move, helpers
borrowed" and NOT "the spawn family is retired" — the reviewer required that distinction be stated
rather than implied, because fourteen undocumented borrows is how carry debt becomes invisible
permanent architecture.

Every borrow below was measured, not assumed: each still has users in domains that have not moved.
None is copied; each is reached through a function-scope import so there is exactly one owner and no
module-level cycle.

BORROW TABLE, and the retirement map that stops this being permanent. TEN OF THE ORIGINAL TWELVE
BORROWS RETIRED IN v0.5.4, not by their owning domains moving as predicted, but by the block that
used them leaving this module. What remains:

    _environment_record_to_dict             retires with: agents, sessions
    _normalize_workspace_for_environment    retires with: sessions
    _workspace_root_for                     retires with: sessions

The user counts that stood beside each name are deliberately gone rather than updated: they were
measured once and never re-measured, so every one of them was a claim about the tree at the moment
the table was typed. Count them when you need them.

`_claim_spawn_request_once` had no users outside this domain and moved with the handlers.

`update_spawn_request` WAS 384 lines and moved WHOLE, byte-identical, in v0.5.2g. In v0.5.4 its
299-line `status == "running"` branch left for `service/api_core/running_spawn.py`, proved by
`test_update_spawn_request_split_is_inert.py` (retired in v0.6.13). The handler is now the request-status bookkeeping
around that one transition.

Built with `domain_router()`, and declares NO tags: the parent applies `tags=["api"]` on include.
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from fastapi import HTTPException, Query, Request

from service import longpoll
from service.api_core.host_proof import judge_host_proof, presented_proof
from service.api_core.claim_emptiness import spawn_request_is_empty
from service.api_core.definition_creation import admit_creation, created_agent
from service.api_core.handoff_restart import continue_as_into_own_id, restart_with_brief, same_id_handoff
from service.api_core.native_fork import FORK_MODE, fork_target
from service.api_core.definition_start import UNDEFINED, StartRefused, count_refused_start, start_binding
from service.api_core.operator_authz import (
    operator_key_from, prove_operator, recorded_operator_actor, refuse_a_reserved_agent_id,
)
from service.api_core.running_spawn import _settle_running_spawn
from service.api_core.routing import domain_router
from service.api_core.runtime import (
    _normalize_runtime,
    _runtime_capability_for_environment,
    _runtime_unlaunchable_reason,
)
from service.api_core.records import _environment_record_to_dict
from service.env_status import environment_has_live_bridge as _environment_has_live_bridge
from service.env_status import (
    BRIDGE_STAMP_INVALID, BRIDGE_STAMP_SKEW_TOLERANCE_SECONDS, SPAWN_CLAIMER_FRESH_SECONDS,
    bridge_stamp_state as _bridge_stamp_state,
)
from service.api_core.harness_defaults import with_defaults
from service.api_core.settings import _load_settings
from service.api_core.spawn_env import spawn_env_problems
from service.api_core.validation import validate_name
from service.api_core.ws import _get_ws
from service.clock import now as _now
from service.db import get_db
from service.models import SpawnRequestClaim, SpawnRequestCreate, SpawnRequestUpdate
from service.api_core.workspace import _normalize_workspace_for_environment, _workspace_root_for
from service.api_core.spawn_requests_io import (
    _claim_spawn_request_once,
    _spawn_request_to_dict,
    _spawn_spec_to_dict,
)

logger = logging.getLogger("aify_comms.routers.spawn_requests")


async def _a_live_bridge_row_exists(db, bridge_id: str) -> bool:
    """Is the bridge that registered this environment still live?

    THE AUTHORITY for "could anything here claim a spawn". `environments.bridge_id` names that
    bridge, which is the same identity `metadata.bridgeLastSeen` tracks -- so this asks the same
    question the stamp answers, of the table that cannot be written by a host advertiser.

    The predicate is the one the turn lease and the dead-bridge sweep already share: the row must
    exist, must NOT be superseded (a replaced bridge keeps heartbeating, because supersession is a
    server-side fact it is never told about), and must have beaten inside
    `SPAWN_CLAIMER_FRESH_SECONDS` -- the SAME window the stamped arm ages against. They used to
    differ (90 against 120), so one bridge at age 100s was live before it gained a stamp and dead
    after, with nothing about the bridge having changed.

    FAILS CLOSED. An empty `bridge_id` or an unreadable table is not evidence that a bridge is
    there, so the caller refuses the spawn with a diagnostic rather than accepting one nothing can
    claim -- which is the strand this whole gate exists to prevent.
    """
    owner = str(bridge_id or "").strip()
    if not owner:
        return False
    try:
        row = await (await db.execute(
            """
            SELECT 1 FROM bridge_instances
            WHERE id = ?
              AND COALESCE(superseded_by, '') = ''
              AND datetime(last_seen) > datetime('now', ?)
              -- ...and not WILDLY ahead of us. `> now - stale` is satisfied for ever by a stamp
              -- hours in the future, so one bad write would make a dead bridge authorize spawns
              -- permanently. The tolerance is not zero: a strict no-future rule is what made
              -- doctor call every environment dead over a 4.1s container clock offset.
              AND datetime(last_seen) <= datetime('now', ?)
            LIMIT 1
            """,
            (
                owner,
                f"-{SPAWN_CLAIMER_FRESH_SECONDS} seconds",
                f"+{BRIDGE_STAMP_SKEW_TOLERANCE_SECONDS} seconds",
            ),
        )).fetchone()
    except Exception:
        return False
    return row is not None



router = domain_router()



#: EVERY STATUS A SPAWN REQUEST CAN HOLD, in the order it moves through them.
#:
#: `queued` is the column default and arrives with the row; the other five are what
#: `PATCH /spawn-requests/{id}` accepts, and it answers 400 for anything else. This set existed as a
#: literal at that validation site with `_SPAWN_TERMINAL_STATUSES` three hundred lines above holding
#: a subset -- two spellings of one vocabulary, neither naming the other, and `queued` in neither.
#:
#: It is named so a test can read it. `service/tests/test_the_spawn_panel_names_real_statuses.py`
#: compares it against the words the dashboard's spawn panel puts in front of an operator, which is
#: how the panel's promise of a "completed" spawn -- a state the service refuses -- was found.
SPAWN_REQUEST_STATUSES = ("queued", "claimed", "starting", "running", "failed", "cancelled")

#: The subset a bridge may PATCH. `queued` is not one: nothing moves a request BACK to unclaimed.
SPAWN_REQUEST_PATCHABLE_STATUSES = frozenset(SPAWN_REQUEST_STATUSES) - {"queued"}

# Domain-local: after the handlers moved, nothing outside this module referenced either.
_SPAWN_TERMINAL_STATUSES = {"running", "failed", "cancelled"}
_SPAWN_MODES = {"managed-warm", FORK_MODE}


@router.get("/spawn-requests")
async def list_spawn_requests(
    request: Request,
    status: Optional[str] = None,
    environmentId: Optional[str] = None,
    agentId: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
):
    db = await get_db()
    try:
        # Read-path-write fix (2026-06-29): these two WRITE repairs used to run on EVERY dashboard
        # poll of this GET endpoint (~every 15s), opening write transactions that contended with all
        # concurrent reads — the #1 SLOW-REQ source and a "database is locked" contributor. They now
        # run in the 60s reconcile loop instead; this endpoint is a pure read.
        where = []
        params: list[Any] = []
        if status:
            where.append("sr.status = ?")
            params.append(status)
        if environmentId:
            where.append("sr.environment_id = ?")
            params.append(environmentId)
        if agentId:
            # ONE AGENT'S HISTORY: the records that produced it and the ones it was continued or
            # compacted INTO, the two lineage vocabularies `spawnRecordLineage` reads in the dashboard.
            # Asked here rather than filtered from a page there: the page is the newest 100, so an
            # agent spawned before them read as having no history at all. `json_valid` first, because
            # json_extract RAISES on malformed JSON and one bad row would fail this listing for everyone.
            lineage = "CASE WHEN json_valid(ss.metadata) THEN json_extract(ss.metadata, '$.{}') END"
            where.append(f"(sr.agent_id = ? OR {lineage.format('continuedFromAgentId')} = ?"
                         f" OR {lineage.format('compactedFromAgentId')} = ?)")
            params.extend([agentId] * 3)
        where_sql = "WHERE " + " AND ".join(where) if where else ""
        cursor = await db.execute(
            f"""
            SELECT sr.*, ss.id AS spec_row_id
            FROM spawn_requests sr
            LEFT JOIN spawn_specs ss ON ss.id = sr.spawn_spec_id
            {where_sql}
            ORDER BY sr.created_at DESC
            LIMIT ?
            """,
            (*params, limit + 1),
        )
        # ONE ROW WIDER THAN THE PAGE, so the response can say whether this is the whole answer. The
        # dashboard asks for 200 and renders exactly what it gets; without this the Environments page
        # cannot tell a complete spawn history from a window onto it. Costs nothing -- the spec batch
        # below already reads only the rows kept.
        rows = await cursor.fetchall()
        truncated = len(rows) > limit
        rows = rows[:limit]
        # ONE query for every spec, not one per row. This loop used to run a separate
        # `SELECT * FROM spawn_specs WHERE id = ?` for each row -- at the dashboard's limit=200 that
        # is 200 extra round trips on EVERY poll, and the dashboard polls about every 15 seconds.
        # Measured 2026-08-25 before the change: 6.1ms at limit=1 against 74.3ms at limit=200, so
        # roughly 0.35ms per row of purely per-row work on a service that is deliberately
        # single-worker and whose recurring failure is write-lock contention.
        #
        # The JOIN above already reaches spawn_specs and keeps only `ss.id AS spec_row_id`. Widening
        # it to `ss.*` would be fewer queries still, but sr and ss share column names (id,
        # created_at), and in a sqlite Row the later duplicate wins silently -- a spec's id landing
        # in the request's id is the kind of corruption that reads as data, not as an error. A
        # second batched read costs one round trip and cannot collide.
        spec_ids = [row["spawn_spec_id"] for row in rows if row["spawn_spec_id"]]
        specs: dict[Any, Any] = {}
        if spec_ids:
            unique = list(dict.fromkeys(spec_ids))  # order-stable, and one bind per distinct id
            placeholders = ",".join("?" * len(unique))
            spec_cursor = await db.execute(
                f"SELECT * FROM spawn_specs WHERE id IN ({placeholders})", unique,
            )
            for spec_row in await spec_cursor.fetchall():
                # WITHOUT THE INSTRUCTIONS BODY. It is 34.2% of this endpoint and 21.2% of the
                # dashboard's whole refresh bundle, and the only spawnSpec field any consumer of
                # this list reads is `metadata`. The claim path still carries it, which is where
                # the bridge gets the prompt from.
                specs[spec_row["id"]] = _spawn_spec_to_dict(spec_row, include_instructions=False)
        result = []
        for row in rows:
            result.append(_spawn_request_to_dict(row, specs.get(row["spawn_spec_id"])))
        return {"ok": True, "spawnRequests": result, "truncated": truncated, "limit": limit}
    finally:
        await db.close()


@router.post("/spawn-requests")
async def create_spawn_request(req: SpawnRequestCreate, request: Request):
    validate_name(req.agentId, "agent ID")
    refuse_a_reserved_agent_id(req.agentId)
    normalized_runtime = _normalize_runtime(req.runtime)
    mode = str(req.mode or "managed-warm").strip()
    if mode not in _SPAWN_MODES:
        raise HTTPException(400, f'Unsupported spawn mode "{mode}"')
    native = mode == FORK_MODE
    if native != bool(req.forkFrom) or (not native and req.forkFromSessionId is not None):
        raise HTTPException(422, 'managed-fork requires forkFrom; ordinary spawns cannot name a fork source')
    # REFUSED BEFORE ANYTHING IS WRITTEN. These now reach the worker's environment, so a value no
    # environment can hold must fail here, loudly, rather than launch a worker without it.
    env_problems = spawn_env_problems(req.envVars)
    if env_problems:
        raise HTTPException(400, "; ".join(env_problems))
    # The creator asks the host to define the agent and is the brief's sender once its worker is up (D8):
    # an unproven operator claim goes no further.
    created_by = recorded_operator_actor(req.createdBy, request, action="spawning as the operator")
    # A SPAWN'S OWN ENVIRONMENT IS THE OPERATOR'S once a key is set (the owner, 2026-10-04): HERMES_COMMAND and
    # PI_COMMAND pick the program a launcher runs, past aify-env's launcher allowlist. With no key the API
    # key is the boundary here, as on every operator route.
    if req.envVars and operator_key_from(request):
        prove_operator(created_by, request, action="set a spawn's environment variables")

    db = await get_db()
    try:
        # A HANDOFF INTO ITS OWN ID restarts the defined agent into a fresh conversation, the brief its first
        # message (0.9.1, handoff_restart.py). One no host defines falls through to the refusals below.
        # Continue as names a new identity, so its own id is refused here rather than restarted.
        if continue_as_into_own_id(req.agentId, req.metadata):
            raise HTTPException(422, f'Continue as needs a new agent id, not "{req.agentId}"; to restart '
                                     f'"{req.agentId}" into a fresh conversation with the brief, use Compact')
        if not native and same_id_handoff(req.agentId, req.metadata):
            brief = ({"subject": req.subject or f"Handoff {req.agentId}", "body": req.initialMessage,
                      "priority": req.priority or "normal"} if str(req.initialMessage or "").strip() else None)
            restarted = await restart_with_brief(db, req.agentId, runtime=normalized_runtime, brief=brief,
                                                 actor=created_by, request=request, workspace=req.workspace or "",
                                                 environment_id=req.environmentId or "")
            if restarted:
                return {"ok": True, "spawnRequest": None, "definitionRequest": None,
                        "lifecycleRequest": restarted["request"]}
        # A DEFINED AGENT IS STARTED FROM ITS DEFINITION (P0 C5, C7). A spawn of its own would run a
        # spec the host never wrote, under an id the host owns. READ INSIDE THE WRITE TRANSACTION: read
        # before it, a push could define the id between this check and the insert below (review of
        # b5ac1de3), so the route holds the write lock from here to its one commit.
        # A WITHDRAWN one is not spawned either (C6): it starts again only once it is defined again.
        await db.execute("BEGIN IMMEDIATE")
        try:
            defined = await start_binding(db, req.agentId)
        except StartRefused as refused:
            raise HTTPException(409, count_refused_start(refused, req.agentId))
        if defined:
            raise HTTPException(409, {'code': 'ALREADY_DEFINED', 'message':
                f'Agent "{req.agentId}" is defined in aify-env on {defined.machine_id}; '
                f'start it, and its spawn is built from that definition'})
        if await (await db.execute("SELECT 1 FROM agents WHERE id = ?", (req.agentId,))).fetchone():
            raise HTTPException(409, count_refused_start(StartRefused(
                UNDEFINED, f'Agent "{req.agentId}" already exists and no host defines it; define it on its '
                           f'host (`aify-env agents import --write`), then start it'), req.agentId))
        fork = await fork_target(db, req, normalized_runtime) if native else None
        environment_id = fork['environmentId'] if fork else req.environmentId
        env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
        env_row = await env_cursor.fetchone()
        if not env_row:
            raise HTTPException(404, f'Environment "{req.environmentId}" not found')
        environment = _environment_record_to_dict(env_row)
        if str(environment.get("status") or "").lower() != "online":
            raise HTTPException(409, f'Environment "{req.environmentId}" is {environment.get("status") or "unknown"}; restart its bridge before spawning.')
        # ONLINE IS NOT THE SAME AS CLAIMABLE since aify-env began heartbeating this row. It describes
        # the host, which keeps `last_seen` fresh and the status `online`, while the thing that CLAIMS
        # a spawn request is the environment bridge. With no bridge the request was accepted and sat
        # `queued` for ever, with no error anywhere -- measured on the deployed system, and it went
        # `running` the instant a bridge started.
        # The same window the status check one line up used: `_environment_record_to_dict` was called
        # with its default, and reading settings here would add a query to a path that already knows
        # the answer it needs.
        #
        # AN ABSENT STAMP IS RESOLVED AGAINST THE AUTHORITY, not assumed. Every row registered
        # before `bridgeLastSeen` existed has none, and the first version of this gate read that as
        # "unknown, and unknown means yes" -- so a legacy row was treated as having a live bridge for
        # ever, which is the queued-for-ever strand this gate exists to prevent, reintroduced through
        # the gate itself. `bridge_instances` is the authority (the same table the turn lease
        # consults), so the question is answered with evidence rather than with a grace period that
        # would need an expiry and a doctor row of its own.
        bridge_rows_say_live = await _a_live_bridge_row_exists(db, environment.get("bridgeId"))
        if not _environment_has_live_bridge(environment, bridge_rows_say_live=bridge_rows_say_live):
            # WHY, not just NO. The three refusals send an operator to three different places, and a
            # single message would send them to the wrong two thirds of the time: a stale stamp means
            # start the bridge, an absent one with no bridge row means the same, and an UNPARSEABLE
            # stamp means the row is corrupt and starting a bridge will not fix it.
            state = _bridge_stamp_state(environment)
            if state == BRIDGE_STAMP_INVALID:
                raise HTTPException(
                    409,
                    f'Environment "{req.environmentId}" has an unreadable bridge timestamp, so this '
                    f'service cannot tell whether a bridge is live. That is corrupt row data rather '
                    f'than a missing bridge -- starting one will not clear it. Re-register the '
                    f'environment, or check `metadata.bridgeLastSeen` on that row.',
                )
            # SAYS WHY AIFY-ENV BEING UP IS NOT ENOUGH, because that is the question this message
            # was actually being asked. Measured 2026-09-02: the operator had aify-env running and
            # healthy, read "described by aify-env" as "so it should work", and lost hours to six
            # refusals -- while the old text sent them to `aify-comms`, a command they had asked to
            # have REMOVED. Naming the missing CAPABILITY rather than a command to type is what
            # separates "start this" from "this cannot happen yet".
            #
            # UPDATED 2026-09-03, and the previous text is why this note exists. It ended "moving the
            # claim into aify-env is open work, not a setting" -- true when written and false a day
            # later, once aify-env's aify-comms plugin shipped a claim loop. A message that names the
            # state of the roadmap dates faster than one that names what is MISSING RIGHT HERE, so
            # this one describes the row and the remedy and says nothing about who is building what.
            raise HTTPException(
                409,
                f'Environment "{req.environmentId}" is described, but nothing is CLAIMING spawns on '
                f'it -- describing a host and offering to run work on it are separate, and only the '
                f'second can start this agent. Accepting would queue the request for ever (last '
                f'claimer seen: {(environment.get("metadata") or {}).get("bridgeLastSeen") or "never"}). '
                f'Start a claimer on that host: an aify-env with the aify-comms plugin configured, '
                f'which is what `install.sh` sets up. `aify-env doctor` reports whether it is.',
            )
        runtime_capability = _runtime_capability_for_environment(environment, normalized_runtime)
        if not runtime_capability:
            raise HTTPException(400, f'Environment "{req.environmentId}" does not advertise runtime "{normalized_runtime}"')
        # SAYING NO EARLY, WITH THE HOST'S OWN REASON. Accepting this spawn meant the launcher was not
        # found minutes later, by the tier that runs it, and reported as "the agent did not start".
        unlaunchable = _runtime_unlaunchable_reason(environment, normalized_runtime)
        if unlaunchable:
            raise HTTPException(
                409,
                f'Environment "{req.environmentId}" cannot launch runtime "{normalized_runtime}". {unlaunchable}',
            )
        workspace = _normalize_workspace_for_environment(environment, fork['workspace'] if fork else req.workspace or "")
        workspace_root = _workspace_root_for(environment, workspace)
        if not workspace and workspace_root:
            workspace = workspace_root
        # A DEFINITION HOLDS MODEL AND EFFORT, so any other runtime option asked for is refused rather than dropped.
        uncarried = sorted(set(req.runtimeConfig or {}) - {"effort"})
        if uncarried:
            raise HTTPException(422, f'runtimeConfig: {", ".join(uncarried)} cannot be carried; an agent definition '
                                     f'holds a model and an effort only')
        settings = await _load_settings(db)
        model, runtime_config = with_defaults(settings, normalized_runtime, str(req.model or "").strip(), req.runtimeConfig or {})
        # D8: THE HOST DEFINES IT, THEN IT IS SPAWNED from that definition (definition_creation.py). What a
        # definition cannot hold is not carried: profile, channels and the budget, context and restart
        # policies, none of which anything read.
        agent = created_agent(
            req.agentId, name=req.name or req.agentId, role=req.role or "coder", runtime=normalized_runtime,
            workspace=workspace, model=model, effort=str(runtime_config.get("effort") or ""),
            instructions="\n\n".join(text for text in (req.systemPrompt, req.instructions) if text),
            env=req.envVars or {})
        brief = ({"subject": req.subject or f"Spawn {req.agentId}", "body": req.initialMessage,
                  "priority": req.priority or "normal"} if str(req.initialMessage or "").strip() else None)
        queued = await admit_creation(db, req.agentId, str(environment.get("machineId") or ""), agent, brief,
                                      created_by, _now(), fork=fork)
        await db.commit()
        return {"ok": True, "spawnRequest": None, "definitionRequest": queued}
    finally:
        await db.close()


@router.post("/spawn-requests/claim")
async def claim_spawn_request(req: SpawnRequestClaim, request: Request):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Wait only when there
    # is nothing to spawn; a claimed request OR a blockedBy directive returns immediately.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_spawn_request_once(req, request),
        spawn_request_is_empty,
        scope="spawn",
        fallback_s=3.0,
        request=request,
        lock_result={"ok": True, "spawnRequest": None},
    )




@router.patch("/spawn-requests/{spawn_request_id}")
async def update_spawn_request(spawn_request_id: str, req: SpawnRequestUpdate, request: Request):
    status_value = str(req.status or "").strip().lower()
    if status_value not in SPAWN_REQUEST_PATCHABLE_STATUSES:
        raise HTTPException(400, f'Unsupported spawn request status "{req.status}"')
    db = await get_db()
    try:
        # THE WRITE LOCK FROM THE PROOF'S READ TO THE WRITE (review of f97f08da): read without it, a heartbeat
        # enrolling the machine in between let a proofless update land after the machine had a proof.
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f'Spawn request "{spawn_request_id}" not found')
        current_status = str(row["status"] or "").strip().lower()
        if current_status in {"failed", "cancelled"} and status_value != current_status:
            raise HTTPException(
                409,
                f'Spawn request "{spawn_request_id}" is already {current_status}; late bridge update "{status_value}" was ignored.',
            )
        # A CLAIMED REQUEST IS ITS CLAIMER'S, named or not: omitting `bridgeId` skipped this check entirely
        # (triage of the external review of 0.8.4). Only aify-env updates a spawn request, and it names itself.
        if row["claimed_by_bridge_id"] and row["claimed_by_bridge_id"] != (req.bridgeId or ""):
            raise HTTPException(409, f'Spawn request "{spawn_request_id}" is claimed by another bridge')
        env_row = await (await db.execute(
            "SELECT machine_id FROM environments WHERE id = ?", (row["environment_id"],))).fetchone()
        if env_row:
            proof = await judge_host_proof(db, [env_row["machine_id"] or ""], presented_proof(request))
            if proof.refusal:
                raise HTTPException(403, proof.refusal)

        now = _now()
        session_id = row["session_id"] or ""
        finished_at = row["finished_at"]
        started_at = row["started_at"]
        if status_value == "starting" and not started_at:
            started_at = now
        if status_value in _SPAWN_TERMINAL_STATUSES:
            finished_at = now if status_value in {"failed", "cancelled"} else finished_at

        spec_row = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (row["spawn_spec_id"],))).fetchone()
        if not spec_row:
            raise HTTPException(500, f'Spawn spec "{row["spawn_spec_id"]}" missing')

        runtime_state = req.runtimeState or {}
        if req.bridgeId:
            runtime_state = {**runtime_state, "bridgeInstanceId": req.bridgeId}

        session_id = await _settle_running_spawn(
            db, req, row, spec_row, now, started_at, status_value, session_id, runtime_state
        )

        # TOCTOU guard (bughunt 2026-07-03): the status check above read `current_status`
        # ONCE; between that read and this write a concurrent operator Stop/CLI-takeover
        # can commit status='cancelled'. Without a WHERE guard this write would clobber it
        # back to 'running' AFTER the PTY was already spawned — silently losing the Stop and
        # leaving a live zombie worker. Make the write CONDITIONAL on the row not already
        # being terminal; a 0-rowcount means a concurrent finalize won, so we return that
        # real state instead of the phantom success (and skip the running/registered casts).
        upd = await db.execute(
            """
            UPDATE spawn_requests
            SET status = ?, process_id = ?, session_handle = ?, session_id = ?, error = ?,
                updated_at = ?, started_at = ?, finished_at = ?
            WHERE id = ? AND status NOT IN ('cancelled', 'failed')
            """,
            (
                status_value,
                req.processId or row["process_id"] or "",
                req.sessionHandle or row["session_handle"] or "",
                session_id,
                req.error or "",
                now,
                started_at,
                finished_at,
                spawn_request_id,
            ),
        )
        await db.commit()
        if (upd.rowcount or 0) == 0 and status_value not in {"cancelled", "failed"}:
            # A concurrent Stop/fail finalized the row first — honor it, don't resurrect.
            concurrent = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))).fetchone()
            concurrent_status = str((concurrent["status"] if concurrent else "") or "").strip().lower()
            if concurrent_status in {"cancelled", "failed"}:
                raise HTTPException(
                    409,
                    f'Spawn request "{spawn_request_id}" was concurrently {concurrent_status}; the "{status_value}" update was dropped to avoid resurrecting a stopped worker.',
                )
        updated = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))).fetchone()
        updated_spec = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (updated["spawn_spec_id"],))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("spawn_request_updated", {"spawnRequestId": spawn_request_id, "status": status_value})
            if status_value == "running":
                await ws.broadcast("agent_registered", {"agentId": row["agent_id"], "runtime": row["runtime"], "sessionMode": "managed"})
                if row["status"] != "running" and str(row["initial_message"] or "").strip():
                    await ws.broadcast("dispatch_queued", {"targetAgentId": row["agent_id"]})
        return {"ok": True, "spawnRequest": _spawn_request_to_dict(updated, _spawn_spec_to_dict(updated_spec) if updated_spec else None)}
    finally:
        await db.close()
