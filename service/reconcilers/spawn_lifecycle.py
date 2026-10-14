"""Spawn-request lifecycle reconcilers: the paths that close a spawn nobody will finish.

v0.5 slice 2, extracted from `service/routers/api_v2.py`. Unlike slice 1 this moved as ONE slice —
nothing here reaches the status-computation core; see `docs/V0.5_SLICE2.md` for the measured
dependency table taken before the move.

MOVE PLUS ONE DECLARED SEAM, not a pure move. `_fail_orphaned_running_spawn_requests` used to load
settings itself for a single key (`environment_offline_seconds`); the caller now passes that scalar
from the settings its sweep pass already loads. Same key, same default, same use — only the moment of
the read changed, per-step to per-pass. Identical treatment to slice 1a, and approved as the shape to
repeat.

ORDER STILL MATTERS AND IS NOT ENCODED HERE. `_finalize_spawns_with_dead_terminals` must run BEFORE
`_fail_running_spawns_superseded_by_current_session`: the superseded reaper only clears a dead spawn
once a NEWER live session exists, which is what left a spawn `running` for 97 minutes on 2026-08-07,
while the dead-terminal path needs no successor. That ordering lives in `main.py`'s sweep and is
asserted by `service/tests/test_reconcile_sweep_ordering.py`.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from service.clock import now as _now
from service.clock import iso_to_epoch as _iso_to_epoch
from service.env_status import live_environment_bridge_ids

logger = logging.getLogger(__name__)

# The orphan grace is shared with `spawn_terminal_settlement.py`, which split off in v0.5.4;
# `api_core/tuning.py` imports nothing, so a constant read by both cannot create a cycle there.
from service.api_core.tuning import SPAWN_ORPHAN_GRACE_SECONDS

# _terminal_end_statuses_ordered moved to service/api_core/dead_terminal_spawn_query.py in
# v0.5.4 - it travelled with the two queries that were its only callers.

async def _repair_spawn_requests_from_initial_dispatch_failures(db) -> int:
    cursor = await db.execute(
        """
        SELECT *
        FROM spawn_requests
        WHERE status = 'running'
          AND COALESCE(initial_message, '') != ''
          AND COALESCE(error, '') = ''
        """
    )
    repaired = 0
    for spawn in await cursor.fetchall():
        started_at = spawn["started_at"] or spawn["updated_at"] or spawn["created_at"]
        # AUDIT FINDING 3. This used to take the FIRST run to the agent at or after started_at,
        # which is time proximity, not identity: a manager's unrelated question landing a second
        # after the spawn started WAS the spawn's brief as far as this query could tell, and if it
        # failed the healthy spawn was killed with "Initial brief failed: are you up?".
        #
        # The identity was available all along — the brief is created from the spawn row itself
        # (see the dispatch at `_create_dispatch_runs` in the spawn-claim path), so from_agent,
        # subject and body reconstruct it exactly. The time bound stays, but as a BOUND now rather
        # than as the thing doing the identifying.
        #
        # The two defaults below must track that call site: `created_by or "dashboard"` and
        # `subject or f"Spawn {agent_id}"`. If either drifts, this silently matches nothing and the
        # reconciler stops repairing rather than repairing wrongly — quieter, still broken.
        run_cursor = await db.execute(
            """
            SELECT *
            FROM dispatch_runs
            WHERE target_agent = ?
              AND requested_at >= ?
              AND from_agent = ?
              AND subject = ?
              AND body = ?
            ORDER BY requested_at ASC
            LIMIT 1
            """,
            (
                spawn["agent_id"],
                started_at,
                spawn["created_by"] or "dashboard",
                spawn["subject"] or f"Spawn {spawn['agent_id']}",
                spawn["initial_message"],
            ),
        )
        run = await run_cursor.fetchone()
        if not run or str(run["status"] or "").lower() not in {"failed", "cancelled"}:
            continue
        error = (run["error_text"] or run["summary"] or f"Initial dispatch {run['status']}").strip()
        now = _now()
        await db.execute(
            """
            UPDATE spawn_requests
            SET status = 'failed',
                error = ?,
                finished_at = COALESCE(finished_at, ?),
                updated_at = ?
            WHERE id = ? AND status = 'running'
            """,
            (f"Initial brief failed: {error}", run["finished_at"] or now, now, spawn["id"]),
        )
        await db.execute(
            """
            UPDATE agent_sessions
            SET status = 'failed',
                ended_at = COALESCE(ended_at, ?),
                last_seen = ?
            WHERE spawn_request_id = ?
              AND status IN ('starting', 'running')
            """,
            (run["finished_at"] or now, now, spawn["id"]),
        )
        repaired += 1
    if repaired:
        await db.commit()
    return repaired


async def _fail_orphaned_running_spawn_requests(db, *, offline_seconds: int, wall_ceiling_minutes: int = 30) -> int:
    """Fail spawn_requests stuck in 'claimed' or 'running' that nothing will ever settle.

    TWO SHAPES, and only one of them was covered until 2026-09-03.

    These orphan when an env bridge restarts / is superseded (e.g. `aify-comms`
    restarted) BEFORE the worker it was spawning finished coming up: the claiming
    bridge is gone, so nothing will ever PATCH the spawn to completed/failed, and
    it lingers 'running' forever (clutters state, masks real spawn activity, and
    accumulates across restarts). Complements
    `_repair_spawn_requests_from_initial_dispatch_failures`, which only covers the
    case where the initial-brief dispatch itself failed.

    THE SECOND SHAPE: a `claimed` row that never starts, which is the one with TEETH. The paragraph
    below argues a stale `running` row is harmless because "the coldstart idempotency gate only
    inspects queued/claimed spawns". That argument inverts for `claimed`: a stuck one is exactly what
    the gate reads, so every send to that agent is refused with "a spawn for this agent is ALREADY IN
    FLIGHT". Measured on the operator's fleet: `project-s-coder` unreachable for fifteen minutes and
    permanently, because this query said `status = 'running'` and the live-bridge carve-out would
    have held the row for thirty minutes even once it did not.

    THE THIRD SHAPE: `starting`, the claimer's report between claim and `running`, under the rules
    `running` has. It was in no query here, so a row whose `running` report never landed stayed
    `starting` for good with a live claimer: apgtest-cc-4 on the operator's host, 2026-10-05, from
    03:51:56Z with no worker, session or error. The dead-terminal settlement covers `starting` only
    when a terminal died, and that spawn had none.

    SAFETY — this ONLY touches the stale DB record, never any process:
    - Targets status IN ('claimed','starting','running') with empty finished_at.
    - A `starting` or `running` spawn whose `claimed_by_bridge_id` is a CURRENTLY-online
      environment bridge is left alone until it is older than the wall ceiling
      (`wall_ceiling_minutes`, from `active_managed_run_wall_ceiling_minutes`, default 30),
      so a worker slowly booting on a live bridge keeps its claim; past that it is
      abandoned, not slow (see the bounded carve-out below). A `claimed` row gets no such
      shelter.
    - Requires a DETERMINABLE claim/create age > SPAWN_ORPHAN_GRACE_SECONDS, so a
      just-claimed spawn whose env heartbeat may briefly lag gets grace; unknown
      age → left alone (conservative).
    - The coldstart idempotency gate only inspects queued/claimed spawns, so
      failing a 'running' orphan never blocks a future autostart — it frees state.
      A live worker (if one exists) keeps delivering via its own sidecar bridge.
    """
    # SEAM NORMALIZATION, v0.5 slice 2 (declared, as in slice 1a). This used to call
    # `_load_settings(db)` for ONE key, `environment_offline_seconds`. `_load_settings` lives in the
    # router; importing it back here would be the cycle this release removes. The caller passes the
    # scalar from the settings its sweep pass already loads — same key, same default, same use.
    environment_rows = await (await db.execute(
        "SELECT * FROM environments WHERE COALESCE(bridge_id, '') != ''"
    )).fetchall()
    # ONE OWNER FOR "WHICH BRIDGES ARE LIVE". This set was derived here and, from 2026-08-29, also by
    # `PATCH /agents/{id}/runtime-state` deciding who may re-own a managed agent. Two copies of the
    # same predicate agree until one is fixed.
    live_bridge_ids = live_environment_bridge_ids(environment_rows, offline_seconds=offline_seconds)

    # The same wall ceiling the managed-run reaper uses for the same shape of question -- "this has
    # been in flight implausibly long" -- rather than a second number meaning the same thing.
    wall_ceiling_seconds = max(1, int(wall_ceiling_minutes or 30)) * 60
    now_epoch = datetime.now(timezone.utc).timestamp()
    now = _now()
    cursor = await db.execute(
        """
        SELECT id, status, claimed_by_bridge_id, claimed_at, created_at
        FROM spawn_requests
        WHERE status IN ('claimed', 'starting', 'running') AND COALESCE(finished_at, '') = ''
        """
    )
    failed = 0
    for row in await cursor.fetchall():
        bid = str(row["claimed_by_bridge_id"] or "").strip()
        age_epoch = _iso_to_epoch(str(row["claimed_at"] or row["created_at"] or ""))
        stuck_status = str(row["status"] or "").strip().lower()
        # `claimed` GETS NO LIVE-BRIDGE CARVE-OUT, and the measurement is why.
        #
        # The carve-out below exists for a worker that is genuinely, slowly BOOTING: still `running`,
        # its claimer still up, and failing the row would be wrong. A `claimed` row is not that
        # state. Measured over 1,068 real spawns on the operator's service 2026-09-03, claim ->
        # `started_at` is 0.0s median, 2s at p99 and SEVEN SECONDS at worst -- so the grace below is
        # already twenty-five times the slowest claim anybody has observed, and a claim past it is
        # abandoned rather than slow.
        #
        # AND `claimed` IS THE ONLY STATUS WHOSE STALENESS HAS TEETH. This function's own safety
        # argument is that a stale `running` row is harmless because "the coldstart idempotency gate
        # only inspects queued/claimed spawns". That INVERTS here: a stuck `claimed` row is precisely
        # what the gate reads, so it refuses every send to that agent as ALREADY IN FLIGHT.
        # `project-s-coder` was unreachable for fifteen minutes on the operator's fleet and would have
        # stayed so -- its row was claimed by the LIVE bridge, so the carve-out would have sheltered
        # it for another thirty even once `claimed` was covered at all.
        if stuck_status != "claimed" and bid and bid in live_bridge_ids:
            # THE CARVE-OUT IS BOUNDED. "A worker actively (even slowly) booting on the live bridge
            # is left alone regardless of how long it has been booting" was written for a worker
            # that is booting; a bridge that simply stays up made it unbounded, and a spawn claimed
            # by it was never reaped however stale.
            #
            # MEASURED on the operator's service 2026-08-28: FOUR spawn_requests sat 'running',
            # every one claimed by the live environment bridge, each updated once within six seconds
            # of creation and never again. The oldest had been "booting" since 2026-08-25 -- three
            # days. `/stats` reported `spawn_requests_by_status.running = 4`, which reads as four
            # spawns in progress.
            #
            # Beyond the wall ceiling the claim is not slow, it is abandoned. Failing it is the same
            # safe act the docstring already describes: it touches the row, never a process, and the
            # coldstart gate only inspects queued/claimed spawns, so a future autostart is never
            # blocked by this.
            if not age_epoch or (now_epoch - age_epoch) < wall_ceiling_seconds:
                continue
        if not age_epoch or (now_epoch - age_epoch) < SPAWN_ORPHAN_GRACE_SECONDS:
            continue  # too fresh, or age undeterminable → leave it (conservative)
        settled = await db.execute(
            """
            UPDATE spawn_requests
            SET status = 'failed',
                error = COALESCE(NULLIF(error, ''), ?),
                finished_at = COALESCE(finished_at, ?),
                updated_at = ?
            WHERE id = ? AND status = ? AND COALESCE(claimed_by_bridge_id, '') = ?
              AND COALESCE(finished_at, '') = ''
              AND NOT (? AND EXISTS (SELECT 1 FROM agent_sessions s WHERE s.id = spawn_requests.session_id
                                         AND s.status IN ('starting', 'running')))
            """,
            (
                # NAME THE RULE THAT FIRED. The old text said the claiming bridge was no longer live,
                # which is FALSE for a row failed by the wall ceiling -- and an error message that
                # misattributes the cause sends the next reader to the wrong place.
                (
                    # NAME THE RULE THAT FIRED, and there are now three. A `claimed` row that never
                    # moved is neither of the other two: its claimer may be perfectly alive, and it
                    # was never "in flight" long enough to be called slow.
                    f"Abandoned: claimed at {row['claimed_at'] or row['created_at']} and never "
                    f"started. Real claims start in under 10 seconds; failed by reconcile so sends "
                    f"to this agent stop being refused as already in flight."
                    if stuck_status == "claimed"
                    else (
                        "Orphaned: claiming environment bridge is no longer live (env bridge "
                        "restart/supersede); failed by reconcile."
                        if not (bid and bid in live_bridge_ids)
                        else (
                            f"Abandoned: claimed by a live bridge but never settled within "
                            f"{wall_ceiling_seconds // 60} minutes; failed by reconcile."
                        )
                    )
                ),
                now,
                now,
                row["id"],
                # THE ROW AS IT WAS JUDGED, compared again at the write: a late `running` report, a settlement
                # or a new claimer landing between the read above and this write leaves it alone, since what
                # was judged abandoned is no longer what is there (review of 0.8.6's reconciler delta).
                str(row["status"] or ""),
                bid,
                # A STARTED SPAWN HAS NO STATUS PAST `running`: the settle route accepts nothing after it and
                # sets no finish for it, so the ceiling failed EVERY successful spawn half an hour after its
                # claim -- 288 rows from 2026-08-25 to 2026-10-13, 245 with a session, three of those still
                # running (2026-10-14 audit, L4). On a live bridge, its live session is the settlement.
                1 if stuck_status == "running" and bid in live_bridge_ids else 0,
            ),
        )
        if not settled.rowcount:
            continue
        failed += 1
    if failed:
        await db.commit()
    return failed
