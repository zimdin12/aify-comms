"""The `terminals` route domain: PTY output, input, resize, stop, death reports and controls.

v0.5.2j. Eight handlers, four domain-local helpers, and only TWO borrows — the cleanest domain since
usage, which is worth noting for a subsystem this operationally central. The terminal surface turns
out to be genuinely self-contained once the console/session handlers moved.

`_clear_console_terminal_binding` moved here, and `service/reconcilers/terminal_consistency.py` was
borrowing it from the router — that shim is repointed at this module in the same tag, per the
completion rule. Leaving it would have made the call path reconciler -> api_v2 -> terminals, with the
router as a pointless middleman for code it no longer owns.

BORROW TABLE:

    _terminal_session_to_dict          retires with: agents

`_terminal_control_to_dict` left this table in v0.5.3: it is owned here now, because every caller
was already in this module.

Built with `domain_router()`, and declares NO tags: the parent applies `tags=["api"]` on include.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Optional

from fastapi import HTTPException, Request


from service.api_core import deferred_compaction
from service.api_core.guarded_input import ready_edge
from service.api_core.operator_authz import recorded_operator_actor
from service.api_core.tuning import TERMINAL_EVENTS_KEPT_PER_TERMINAL
from service.api_core.events import _append_terminal_control, _append_terminal_event
from service.api_core.terminal_output import _record_host_reported_alive
from service.api_core.terminal_snapshot_view import _attach_terminal_snapshot
from service.api_core.routing import domain_router
from service.api_core.console_prompts import forget_terminal as _forget_answered_prompts
from service.api_core.launch_env import NEVER_INHERITED, launches_via_wrapper, managed_launch_env
from service.api_core.lifecycle_launch import recorded_binding
from service.api_core.model_effort import as_its_spec_declares
from service.api_core.records import _terminal_session_to_dict, herdr_space_of
from service.api_core.serialization import _json_loads_or
from service.api_core.settings import _load_settings
from service.api_core.virtual_rpc import VIRTUAL_RPC_COMMAND_SET
from service.api_core.ws import _get_ws
from service.db import get_db
from service.terminal_snapshot import TERMINAL_MAX_COLS, TERMINAL_MAX_ROWS
# Imported for ANNOTATIONS as well as calls: under postponed evaluation a missing model does not
# fail import, it silently demotes the request body to a query parameter.
from service.models import TerminalControlRequest, TerminalOutputRequest
from service.terminal_write_queue import TERMINAL_OUTPUT_WRITES
from service.api_core.terminal_status import _TERMINAL_ACTIVE_STATUSES, _TERMINAL_END_STATUSES
from service.api_core.terminal_output_settlement import (
    _close_out_terminal_on_end_status,
    _settle_bridge_takeover_for_output,
)
from service.api_core.terminal_controls_io import _terminal_control_to_dict

logger = logging.getLogger("aify_comms.routers.terminals")

router = domain_router()

# THE TERMINAL DOMAIN IS THREE FILES, COMPOSED HERE rather than in `api_v2.py`. Controls and the two
# ways a terminal ends left in v0.5.4; this module keeps the read and the output/input surface and
# includes the other two, so `api_v2.py` still sees ONE terminal router.
#
# Not converted to a package, deliberately. Provenance comments across `api_core/` and the split
# fixtures say a helper "moved out of service/routers/terminals.py"
# — statements about what HAPPENED. Turning this module into a package of that name would make every
# one of them false, and rewriting history in comments to satisfy a path gate is the wrong trade.
from service.routers.terminal_controls import router as _terminal_controls_router
from service.routers.terminal_lifecycle import router as _terminal_lifecycle_router

router.include_router(_terminal_controls_router)
router.include_router(_terminal_lifecycle_router)


def _terminal_event_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "terminalId": row["terminal_id"],
        "eventType": row["event_type"],
        "body": row["body"] or "",
        "createdAt": row["created_at"] or "",
    }


#: The statuses that mean a terminal is supposed to have a process behind it right now.
#:
#: IMPORTED, NOT DECLARED. The first version spelled the five out under a new name, and two gates
#: caught it in the same run: `test_status_set_literal_twins_are_frozen` and
#: `test_no_unruled_constant_coincidences`, which reported it as one concept with two owners. It is
#: -- `_TERMINAL_ACTIVE_STATUSES` in `api_core/terminal_status.py` already had exactly this set and
#: four consumers, this module among them.
#:
#: Sorted for a stable placeholder order; the set itself is unordered.
LIVE_TERMINAL_STATUSES = tuple(sorted(_TERMINAL_ACTIVE_STATUSES))

#: Hard ceiling on one listing, whatever the caller asks. A reply nobody bounded is a reply that
#: works until the day it does not.
MAX_TERMINAL_LIST = 500


@router.get("/terminals")
async def list_terminals(
    status: str = "live",
    agentId: str = "",
    environmentId: str = "",
    limit: int = 200,
):
    """Which terminals exist, and which are supposed to be running.

    THIS DID NOT EXIST, and its absence is why an orphaned PTY is invisible. Measured 2026-08-28:
    the API could fetch ONE terminal by id and claim controls for them, and could not enumerate them
    at all -- so nothing, not the dashboard and not `aify-comms doctor`, could ask "which terminals
    are live?" and compare that against what is actually running on a host.

    The operator hit the consequence the same day: aify-env owned a live PTY for `manager`
    (pid 155844) while all 80 most recent sessions read `stopped` and the dashboard showed nothing.
    They asked for exactly this -- "aify-env side running process visibility, to catch orphans like
    that" -- and the join needs both sides listable. `process_id` on these rows is the OS pid,
    measured: 99 of 103 rows hold a numeric pid, which is the key aify-env's own listing shares.

    OUTPUT IS EXCLUDED, deliberately. `terminal_sessions.output` is a replay buffer; including it
    would make a 200-row listing tens of megabytes and turn a cheap reconciliation read into the
    most expensive call in the API.
    """
    normalized = str(status or "live").strip().lower()
    # RANGE ONLY. FastAPI's own typing refuses a non-integer before this runs (422), which is the
    # right layer for it -- so the try/except that used to sit here was unreachable, and a branch that
    # cannot execute is a branch nobody can test.
    capped = min(MAX_TERMINAL_LIST, max(1, int(limit)))

    where = []
    params: list[Any] = []
    if normalized == "live":
        where.append(f"status IN ({', '.join('?' for _ in LIVE_TERMINAL_STATUSES)})")
        params.extend(LIVE_TERMINAL_STATUSES)
    elif normalized not in ("", "all", "any"):
        # An unrecognised status filters to nothing rather than being ignored. Ignoring it would
        # answer a question the caller did not ask, with a list that looks complete.
        where.append("status = ?")
        params.append(normalized)
    if str(agentId or "").strip():
        where.append("agent_id = ?")
        params.append(str(agentId).strip())
    if str(environmentId or "").strip():
        where.append("environment_id = ?")
        params.append(str(environmentId).strip())

    clause = (" WHERE " + " AND ".join(where)) if where else ""
    db = await get_db()
    try:
        # ORDER BY is not decoration on a LIMIT: without it SQLite may return any N rows, so a
        # truncated listing would be an arbitrary sample presented as the most recent.
        # EXPLICIT COLUMNS, and `output` is not one of them. Popping it from the answer was not enough:
        # `SELECT *` still read every replay buffer out of SQLite first, on the single worker.
        rows = await (await db.execute(
            f"SELECT {_LISTING_COLUMNS} FROM terminal_sessions{clause} ORDER BY updated_at DESC, rowid DESC LIMIT ?",
            (*params, capped + 1),
        )).fetchall()
    finally:
        await db.close()

    truncated = len(rows) > capped
    terminals = []
    for row in rows[:capped]:
        terminal = _terminal_session_to_dict(row)
        # The replay buffer is the whole reason this is not just the row.
        terminal.pop("output", None)
        terminals.append(terminal)
    # SAYS WHEN IT IS CLIPPED. A truncated list that does not admit it reads as "that is everything",
    # which is the failure mode a reconciliation check cannot survive: it would report the missing
    # rows as orphans.
    return {"ok": True, "terminals": terminals, "count": len(terminals), "truncated": truncated}


#: Every column a listing row needs, which is every column but the replay buffer (`output`, and
#: `output_at`, which only describes it). `_terminal_session_to_dict` guards each optional column.
_LISTING_COLUMNS = (
    "id, session_id, agent_id, environment_id, bridge_id, runtime, workspace, command, argv, "
    "output_seq, cols, rows, status, requested_by, process_id, created_at, updated_at, stopped_at, "
    "error, exit_code, exit_signal"
)


@router.get("/terminals/{terminal_id}/launch")
async def get_terminal_launch(terminal_id: str):
    """EVERYTHING A PROCESS HOST NEEDS TO RUN THIS TERMINAL, AND NOTHING ELSE.

    THE SEAM aify-env BECOMES THE PROCESS HOST THROUGH. Until now the only tier that could start a
    managed worker was the aify-comms environment bridge, because starting one meant composing the
    launch -- and that composition lived on the host. The bridge is being removed; the operator's
    reasoning is exact: aify-comms is a container service, so it cannot hold the agents or they
    would be in the container's environment rather than the host's.

    So the split is stated here. The service says WHAT to run: the program and its arguments (which
    it already composed -- `command` and `argv` have been on the terminal row since Phase 8) and the
    aify-owned variables the worker must be launched with. The host adds only what the service
    cannot know: its own base environment, and CODEX_HOME, which names a directory that has to be
    CREATED on the machine that will run the process.

    NO BASE ENVIRONMENT TRAVELS. A process environment on the wire carries whatever the sender
    happened to hold, including its secrets. `env` here is an OVERLAY, small by construction, and a
    test asserts it stays that way -- a large one means a base environment leaked in.

    404 rather than an empty launch for an unknown terminal: a host given a blank command would
    start nothing and report success, which is the silence this whole tier keeps being bitten by.
    """
    db = await get_db()
    try:
        row = await (await db.execute(
            "SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,),
        )).fetchone()
        if not row:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        terminal = _terminal_session_to_dict(row)

        agent: dict[str, Any] = {}
        agent_id = str(terminal.get("agentId") or "").strip()
        if agent_id:
            agent_row = await (await db.execute(
                "SELECT * FROM agents WHERE id = ?", (agent_id,),
            )).fetchone()
            if agent_row:
                # THE FIVE FIELDS THE LAUNCH NEEDS, projected explicitly rather than through
                # `_agent_record_to_dict`. That serialiser needs a computed status, an unread count
                # and a dispatch state -- none of which a launch depends on, and asking for them
                # here would make starting a process depend on the status engine agreeing.
                keys = set(agent_row.keys())
                agent = {
                    "id": agent_row["id"],
                    "role": (agent_row["role"] if "role" in keys else "") or "",
                    "runtime": (agent_row["runtime"] if "runtime" in keys else "") or "",
                    "model": (agent_row["model"] if "model" in keys else "") or "",
                    "sessionHandle": (agent_row["session_handle"] if "session_handle" in keys else "") or "",
                    "runtimeConfig": _json_loads_or(
                        agent_row["runtime_config"] if "runtime_config" in keys else "", {},
                    ),
                    "runtimeState": _json_loads_or(
                        agent_row["runtime_state"] if "runtime_state" in keys else "", {},
                    ),
                    "herdrSpace": herdr_space_of(agent_row),
                }

        # THE SPAWN'S OWN envVars, reached the way the restart path reaches a spec: terminal ->
        # session -> spawn spec. A session with no spec (a resident, or a row predating specs)
        # contributes none. Until 2026-09-14 this route never looked, so they were stored and dropped.
        spec_row = await (await db.execute(
            "SELECT s.env_vars, s.model, s.metadata FROM agent_sessions a JOIN spawn_specs s ON s.id = a.spawn_spec_id "
            "WHERE a.id = ?",
            (row["session_id"],),
        )).fetchone()
        # THE DEFINITION THIS START WAS BUILT FROM (P0 C7), reached the same way through the session's
        # spawn request, so the host refuses to start a worker from any other. A BOUND launch takes its spec
        # from that request too: the request's spec link is NOT NULL, the session's is nullable, and a bound
        # launch that found no spec there ran the agent record's model, which any key holder can rewrite
        # (review of 272df43f). A bound spec that cannot be read is refused, never filled from the record.
        bound = await (await db.execute(
            "SELECT r.definition_store_id, r.definition_incarnation, r.definition_revision, s.id AS spec_id, "
            "s.env_vars, s.model, s.metadata FROM agent_sessions a JOIN spawn_requests r ON r.id = a.spawn_request_id "
            "LEFT JOIN spawn_specs s ON s.id = r.spawn_spec_id WHERE a.id = ?", (row["session_id"],),
        )).fetchone()
        if not (bound and bound["definition_store_id"]):
            bound = await recorded_binding(db, row["session_id"]) or bound
        if bound and bound["definition_store_id"]:
            if bound["spec_id"] is None:
                raise HTTPException(409, f"terminal {terminal_id}'s start was built from a definition, and its spawn "
                                         "spec cannot be read; start the agent again")
            spec_row = bound
            if agent:
                agent = as_its_spec_declares(agent, spec_row["model"],
                                             _json_loads_or(spec_row["metadata"], {}).get("runtimeConfig"))
        settings = await _load_settings(db)
        runtime = str(terminal.get("runtime") or agent.get("runtime") or "")
        return {
            "ok": True,
            "launch": {
                "terminalId": terminal_id,
                "agentId": agent_id,
                "runtime": runtime,
                "command": terminal.get("command") or "",
                # THE STRUCTURAL FORM, which is what a host can actually execute. An operator-supplied
                # command has none, and splitting a human's shell string is the quoting bug this
                # design exists to avoid -- so an empty argv is a real answer meaning "not ours to run".
                "argv": terminal.get("argv") or [],
                "cwd": terminal.get("workspace") or "",
                "cols": terminal.get("cols") or 0,
                "rows": terminal.get("rows") or 0,
                "sessionHandle": str(terminal.get("sessionHandle") or agent.get("sessionHandle") or ""),
                "env": managed_launch_env(
                    terminal=terminal,
                    agent=agent,
                    workspace=terminal.get("workspace") or "",
                    terminal_id=terminal_id,
                    managed_via_wrapper=launches_via_wrapper(settings, runtime),
                    spawn_env=_json_loads_or(spec_row["env_vars"] if spec_row else "", {}),
                    start_intent=row["start_intent"] if "start_intent" in row.keys() else "",
                ),
                # REMOVED from the host's own environment before `env` goes on top: an overlay can
                # set a name but never unset one (`launch_env.NEVER_INHERITED` says why that matters).
                "unsetEnv": list(NEVER_INHERITED),
                # The operator's per-agent choice; false starts the worker without a herdr space.
                "herdrSpace": agent.get("herdrSpace", True),
                # null for an undefined agent's start, whose host does no check.
                "definition": {"storeId": bound["definition_store_id"],
                               "incarnation": bound["definition_incarnation"],
                               "revision": bound["definition_revision"]}
                if bound and bound["definition_store_id"] else None,
            },
        }
    finally:
        await db.close()


@router.get("/terminals/{terminal_id}/size")
async def get_terminal_size(terminal_id: str):
    """The two integers a resize wait is actually waiting for, and nothing else.

    WHY THIS EXISTS, measured against the live fleet on 2026-09-08. `waitForTerminalSize` polls up to
    THIRTY times at 100ms, and `forceTerminalRepaint` calls it TWICE, so one console Refresh can
    issue up to sixty polls. Each one was a full `GET /terminals/{id}`: 147,250 bytes and a 21.1ms
    p50 on this host, of which the raw output tail is 93,430 bytes and the event page 46,516 --
    decomposed with the server's own encoder from ONE response and checked by re-encoding it against
    that wire size -- to compare `cols` and `rows`. The whole nine-row terminal LISTING costs 5.6ms
    and 6,297 bytes in the same run, and `/health` 1.4ms -- so the poll was fifteen times the control
    and four times the cost of listing every terminal on the host, on a service that must stay
    single-worker.

    (This docstring said 110KB and 48KB until the figures were rebuilt: those came from a different
    terminal and a different encoder, and summed to more than the whole response. The neighbouring
    comment was corrected first and this one was missed -- a sweep is only done when it is grepped.)

    IT DOES NOT FLUSH THE WRITE QUEUE, and that is a fact about who writes these columns rather than
    an optimisation. `cols` and `rows` are set by the CONTROL COMPLETION path in
    `routers/terminal_controls.py` -- the host reporting the size its pty actually took -- which
    commits them directly. Nothing about them travels the output queue's lazy tail, so there is
    nothing pending for a flush to reveal. The heavy endpoint flushes because its OUTPUT would
    otherwise be stale; this one carries no output.

    It answers the question and refuses to answer any other: no output, no snapshot, no events. A
    caller that needs those is asking a different question and should call the endpoint that owns it.
    """
    db = await get_db()
    try:
        row = await (await db.execute(
            "SELECT id, cols, rows FROM terminal_sessions WHERE id = ?", (terminal_id,)
        )).fetchone()
        if not row:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        return {"terminal": {"id": row["id"], "cols": int(row["cols"] or 0), "rows": int(row["rows"] or 0)}}
    finally:
        await db.close()


@router.get("/terminals/{terminal_id}")
async def get_terminal(
    terminal_id: str,
    cols: Optional[int] = None,
    rows: Optional[int] = None,
    view: Optional[str] = None,
):
    await TERMINAL_OUTPUT_WRITES.flush_terminal(terminal_id)
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        # THE LAST 200, not the first. `ORDER BY id ASC LIMIT 200` returned a terminal's OLDEST
        # events, so for any console busier than 200 rows everything recent -- including whatever
        # it was doing when it died -- was unreachable through the one endpoint that exists to
        # explain a terminal. Measured on a live console: the cap was hit exactly, which is what
        # being truncated looks like from outside.
        #
        # Selected DESC and reversed so the response stays in chronological order: the shape does
        # not change, only which 200 rows it carries.
        # ONE ROW WIDER THAN THE PAGE, so the response can say whether this is the whole history --
        # the same shape as /sessions, /dispatch/runs, /contracts and /messages/recent. The number
        # comes from `TERMINAL_EVENTS_KEPT_PER_TERMINAL` rather than being written here a second
        # time: the pruner keeps exactly that many, and two hardcoded 200s in different modules
        # agreed by coincidence.
        event_rows = await (await db.execute(
            "SELECT * FROM terminal_events WHERE terminal_id = ? ORDER BY id DESC LIMIT ?",
            (terminal_id, TERMINAL_EVENTS_KEPT_PER_TERMINAL + 1),
        )).fetchall()
        events_truncated = len(event_rows) > TERMINAL_EVENTS_KEPT_PER_TERMINAL
        events = list(reversed(event_rows[:TERMINAL_EVENTS_KEPT_PER_TERMINAL]))
        term_dict = _terminal_session_to_dict(terminal)
        # The agent's ROLE travels with the terminal, so a launch never depends on a second call.
        #
        # Found reviewing my own AIFY_AGENT_ROLE fix: the bridge reads the role from
        # `GET /agents/{id}` and falls back to `{}` on ANY failure (server.js, the terminal-start
        # control). A transient 503 or lock there silently reinstates the exact bug the fix closed —
        # the child defaults to "coder" and its self-register overwrites the spawn's role. The
        # fallback I wrote in terminal-env.js (`terminal.role`) was DEAD CODE, because this payload
        # never carried one.
        #
        # One indexed lookup on a control path that already does several, and it makes the fallback
        # real: the role now arrives with the terminal the bridge is already fetching.
        try:
            if terminal["agent_id"]:
                agent_row = await (await db.execute(
                    "SELECT role FROM agents WHERE id = ?", (terminal["agent_id"],)
                )).fetchone()
                term_dict["role"] = str((agent_row["role"] if agent_row else "") or "")
            else:
                term_dict["role"] = ""
        except Exception:
            # Never fail a terminal fetch over an advisory field.
            term_dict["role"] = ""
        # Clean replay (2026-06-30): when the viewer passes its grid size, render the raw
        # byte log through a headless VT emulator sized to that grid and return a clean
        # current-screen snapshot. Replaying THIS (instead of the raw log) into a fresh
        # xterm fixes the full-screen-TUI scramble in BOTH dashboards. One-shot per attach,
        # offloaded to a thread so the parse never blocks the event loop; falls back to the
        # raw output on any error / when pyte is absent. See service/terminal_snapshot.py.
        # LIVE SCREEN FIRST (2026-07-14). If we have been feeding this terminal's screen, IT is
        # the truth — render it directly. Replaying the stored log (below) cannot reconstruct a
        # differential painter's screen from a 64KB tail, which is the scrambled/half-missing
        # console. The live screen is rendered at the PTY's OWN geometry; the client already
        # widens its xterm to `renderedCols` (applyRenderedWidth), so a wide mirror still fits.
        await _attach_terminal_snapshot(term_dict, cols, rows)
        if view == "console":
            # THE PROJECTION A CONSOLE ACTUALLY REPAINTS FROM, and nothing else. One response
            # measured on the live fleet 2026-09-08, decomposed with the server's own encoder and
            # checked by re-encoding it against its wire size: 147,250 bytes, of which the raw
            # output tail is 93,430 and the event page 46,516, while the console writes the
            # 6,442-byte snapshot and reads a handful of size fields. Every sequence gap costs one
            # of these -- that is the standing suspect for the operator's intermittent lag -- and so
            # does every console mount.
            #
            # THE TAIL IS DROPPED ONLY WHEN THERE IS A SNAPSHOT TO REPLACE IT. Both console callers
            # write `snapshot || output`: the fallback is real and is taken whenever pyte could not
            # render (it is optional, and a dead terminal has its buffer forgotten). Dropping the
            # tail unconditionally would blank exactly the screen an operator opens a dead console to
            # read. So the server answers the question the caller is actually asking -- give me what
            # I will paint -- rather than being handed a list of fields to omit.
            #
            # A NAMED PROJECTION RATHER THAN A BAG OF TOGGLES, and the default is untouched: a caller
            # that does not ask for it gets exactly today's response, so nothing else on this
            # endpoint had to be proven uninterested in the event page first.
            if term_dict.get("snapshot"):
                term_dict.pop("output", None)
            return {"ok": True, "terminal": term_dict, "view": "console"}
        return {
            "ok": True,
            "terminal": term_dict,
            "events": [_terminal_event_to_dict(row) for row in events],
            # WHAT THE CALLER IS LOOKING AT. Measured 2026-08-29: 21 of 26 terminals held 200 or
            # more events, so for most of them this list was already a page and said nothing.
            "eventsShowing": len(events),
            "eventsTruncated": events_truncated,
        }
    finally:
        await db.close()


async def _record_terminal_exit(db, terminal_id: str, exit_code, exit_signal) -> None:
    """Persist how a terminal's process ended.

    NOTHING RECORDED THIS UNTIL 2026-08-26. node-pty gives the bridge `{exitCode, signal}`,
    `terminal-runtime.js` spreads both into the exit detail, and `terminal-manager.mjs` then posted
    only an output marker and a status -- so both numbers were dropped at the last hop. When two
    managed workers died mid-turn the operator asked why, and every row said `status='stopped'`, an
    empty `error`, and nothing else. A terminal that dies takes its reason with it.

    Written with COALESCE so a later streaming chunk cannot blank a recorded exit, and so a second
    exit report (a retry, a duplicate flush) cannot turn a known code back into unknown.
    """
    updates = []
    params: list = []
    if exit_code is not None:
        updates.append("exit_code = COALESCE(exit_code, ?)")
        params.append(int(exit_code))
    signal = str(exit_signal or "").strip()
    if signal:
        updates.append("exit_signal = COALESCE(NULLIF(exit_signal, ''), ?)")
        params.append(signal)
    if not updates:
        return
    params.append(terminal_id)
    await db.execute(f"UPDATE terminal_sessions SET {', '.join(updates)} WHERE id = ?", tuple(params))
    await db.commit()


def _output_ack(terminal) -> dict:
    """The terminal as an output POST answers it: every field but the console itself.

    The serialiser fills `output` from the live in-memory tail even when the SELECT left the column
    out, so the narrow SELECT above did not keep the buffer off the answer. MEASURED 2026-09-17: each
    ack was 121,591 bytes, gzipped per request, and one POST cost 4.4 ms of CPU on a path three idle
    hermes consoles hit 456 times a minute. The callers read `status` and `outputSeq`.
    """
    payload = _terminal_session_to_dict(terminal)
    payload["output"] = ""
    return payload


@router.post("/terminals/{terminal_id}/output")
async def append_terminal_output(terminal_id: str, req: TerminalOutputRequest, request: Request):
    db = await get_db()
    try:
        # Deliberately omit the (up to 64KB) `output` blob: this is the
        # high-frequency ingest path and never needs the existing buffer. The
        # queue flush re-reads only what it concatenates.
        terminal = await (await db.execute(
            """
            SELECT id, session_id, agent_id, environment_id, bridge_id, runtime,
                   workspace, command, output_seq, status, requested_by,
                   created_at, updated_at, stopped_at, error
            FROM terminal_sessions WHERE id = ?
            """,
            (terminal_id,),
        )).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        # Bridge-ownership check: for REAL PTY terminals (a node-pty process
        # spawned by one bridge), a mismatched bridge_id MUST 409 — only the
        # owning bridge can write to its PTY. But synthesized virtual rpc
        # terminals (pi/hermes/codex/opencode) are just frame buffers with no
        # underlying owned process; sequential bridges that take over an
        # agent (e.g., aify-comms restarted between dispatches) need to
        # write to the SAME terminal_session row so the operator's Console
        # view stays continuous. Operator-reported 2026-05-22:
        # tester's synth terminal stopped updating at the
        # timestamp of the bridge that originally created it — every later
        # dispatch was rejected with 409.
        new_bridge_id = str(req.bridgeId or "").strip()
        existing_bridge_id = str(terminal["bridge_id"] or "").strip()
        terminal_command = str(terminal["command"] or "")
        is_virtual_rpc = terminal_command in VIRTUAL_RPC_COMMAND_SET
        # A LIVENESS FRAME SETTLES NOTHING, and this guard is the whole of the 2026-09-04 change
        # (external review, Round 8 M6).
        #
        # `_settle_bridge_takeover_for_output` adopts a virtual-rpc terminal from another bridge and
        # REVIVES a stopped row, and the reasoning it gives is exact: an arriving POST is HARD PROOF
        # the new bridge is actively driving this terminal. It rescued a real incident --
        # supersession racing an in-flight dispatch on 2026-05-22, the row reading stopped while
        # frames arrived and the dashboard saying "terminal is not running" while the agent replied.
        #
        # A FRAME WITH NO BYTES AND NO STATUS IS NOT THAT PROOF. It is the host saying "this process
        # is still mine" -- a claim, not evidence -- so `{output: ""}` was enough to adopt a terminal
        # and resurrect a stopped row. Every case the rescue was built for carries real output, so
        # none of them is affected.
        #
        # SKIPPED, NOT REFUSED. A 409 here would reintroduce the race the rescue exists for, on a
        # path where being wrong shows as a console reading dead while an agent works. The row is
        # left exactly as it was and the next real frame settles it.
        #
        # NOT AN AUTHORISATION FIX, and it does not pretend to be: the operator ruled on 2026-09-04
        # that there are no per-agent tokens, so a key holder can still drive terminals. What is
        # removed is a CONTENTLESS message being treated as work.
        #
        # `req.status` IS READ DIRECTLY rather than through the `status` local below, which is
        # deliberate: moving that line above this guard broke an unrelated declared edit in
        # `test_append_terminal_output_split_is_inert.py` (retired in v0.6.13), whose own text begins with it. A split
        # proof that has to be re-declared for a change that did not need to move anything is a cost
        # with nothing bought.
        if req.output or str(req.status or "").strip():
            await _settle_bridge_takeover_for_output(
                db, terminal, terminal_id, new_bridge_id, existing_bridge_id, is_virtual_rpc,
            )
        status = str(req.status or "").strip()
        # HOW IT ENDED, written straight to the row rather than through the output queue.
        #
        # The queue exists to COALESCE a high-frequency stream: many chunks collapse into one write.
        # An exit is reported once and its two values have nothing to do with that batching, so
        # threading them through the pending state would complicate the hot path to carry a field it
        # would forward unchanged. Writing here also means the exit survives a later output chunk --
        # bytes can still arrive after the exit POST on a busy terminal, and the queue's UPDATE names
        # only output, seq and status, so it cannot clobber these columns.
        #
        # `is not None` rather than truthiness: 0 is a clean exit and the most common value, and
        # `if req.exitCode:` would drop exactly the case this exists to record.
        if req.exitCode is not None or str(req.exitSignal or "").strip():
            await _record_terminal_exit(db, terminal_id, req.exitCode, req.exitSignal)
        chunk_text = req.output or ""
        # A LIVENESS FRAME CARRIES NEITHER, and it is the only thing the host sends that says "this
        # process is still mine". It is answered here rather than passed on, because both guards
        # downstream drop it -- the queue returns 0 for a frame with no output and no status, and
        # `_append_terminal_output` returns before its UPDATE. See `_record_host_reported_alive`
        # for what that silence cost.
        if not chunk_text and not status:
            # AND THE REPORTING HOST IS RECORDED AS THE OWNER, because the service already RULES that
            # it is one and only the row disagreed.
            #
            # `_active_terminal_for_agent` says it in as many words: "A HOST THAT IS STILL REPORTING
            # THIS TERMINAL OWNS IT, WHATEVER ITS ID SAYS", and rejects `bridge_id` as a proxy
            # because aify-env mints a fresh one every start, so after a restart EVERY terminal
            # mismatches. That rule kept the terminal alive — and left the row naming a bridge that
            # no longer exists.
            #
            # WHAT THE STALE ID COSTS is one layer along, where nothing re-derives the rule:
            # `terminal_controls` are queued with the ROW's `bridge_id` and claimed by an EXACT match
            # (`terminal_controls_io`), so console input and resize for that terminal are addressed to
            # a bridge nobody presents, and sit pending until they fail. The terminal is alive, the
            # dashboard shows it, and typing into it does nothing.
            #
            # SO THE ROW LEARNS WHAT THE SERVICE ALREADY BELIEVES — one owner of the ownership
            # question, recorded once, instead of every reader re-deriving it and one of them getting
            # it wrong. This is strictly narrower than the takeover guarded above: it moves an id on a
            # terminal a host says it is RUNNING, and never revives a stopped row or changes a status.
            # ONLY FOR A TERMINAL THAT IS ACTIVE, and the boundary is the point rather than a
            # concession. Ownership has consequences only while something is running: it decides who
            # may claim the controls. On a STOPPED row it decides nothing, and moving it there would
            # edge into exactly the revive semantics the guard above exists to refuse — which is why
            # `a liveness frame cannot take a terminal` seeds a stopped row and asserts the owner
            # stays put. That assertion is untouched by this.
            terminal_active = (
                str(terminal["status"] or "").strip().lower() in _TERMINAL_ACTIVE_STATUSES
            )
            # AND ONLY A VIRTUAL-RPC TERMINAL, which is R9-M5 (external review 2026-09-06).
            #
            # This block had no `is_virtual_rpc` check, so an EMPTY frame could take ownership of a
            # real PTY that a byte-carrying frame from the same host would have been 409'd on --
            # `_settle_bridge_takeover_for_output` refuses that case in as many words: "A real PTY
            # has one owner, and silently accepting output from a second bridge would interleave two
            # processes into one screen." Input and resize then routed to the new id and the real
            # owner's next byte frame 409'd. A contentless frame ending up with MORE authority than
            # one carrying bytes is the wrong way round, and it was my own guard that did it.
            #
            # ONE RULE FOR OWNERSHIP, not two that disagree. The settlement path decides who owns a
            # real PTY; this decides only the synth terminals it already governs, where a fresh
            # bridge id after an aify-env restart is the ordinary case and no process is at stake.
            if (
                terminal_active
                and is_virtual_rpc
                and new_bridge_id
                and existing_bridge_id
                and new_bridge_id != existing_bridge_id
            ):
                await db.execute(
                    "UPDATE terminal_sessions SET bridge_id = ? WHERE id = ?",
                    (new_bridge_id, terminal_id),
                )
                # AUDITED, like the virtual-rpc takeover beside it: an ownership move an operator
                # cannot see is one nobody can explain afterwards.
                await _append_terminal_event(
                    db,
                    terminal_id,
                    "terminal_owner_reported",
                    json.dumps({"from": existing_bridge_id, "to": new_bridge_id}),
                )
            await _record_host_reported_alive(db, terminal)
            await db.commit()
            edge = ready_edge(req.activity)
            if edge:
                await deferred_compaction.observe_ready(db, terminal_id, *edge)
            reported = _output_ack(terminal)
            # NO OVERRIDE HERE ANY MORE. This used to re-read `terminal["output_seq"]` so a client
            # never took the 0 the queue would have answered for a real seq. The serialiser now
            # answers with the LIVE seq and falls back to that same row value when this process holds
            # nothing, so the original guarantee stands and re-reading the row would only put the
            # stale half back -- which is the pairing bug this whole change exists to close.
            return {"ok": True, "terminal": reported}
        next_seq = await TERMINAL_OUTPUT_WRITES.enqueue(
            terminal_id,
            chunk_text,
            status=status,
            base_seq=int(terminal["output_seq"] or 0),
            autoschedule=not bool(getattr(request.app.state, "testing", False)),
        )
        await _close_out_terminal_on_end_status(
            db, terminal, terminal_id, status, _TERMINAL_END_STATUSES,
            ending_output=chunk_text,
        )
        if status in _TERMINAL_END_STATUSES:
            _forget_answered_prompts(terminal_id)
        # Do NOT broadcast per-POST here: concurrent POSTs reorder vs seq and
        # the dashboard's seq-dedupe then drops frames (scrambled console).
        # Hand the ws manager to the write queue, which emits one ordered,
        # coalesced, post-commit broadcast per flush instead.
        ws = await _get_ws(request)
        if ws is not None:
            TERMINAL_OUTPUT_WRITES.ws_manager = ws
        # Ingest ack only — the response intentionally carries no output buffer
        # (clients read full output via GET /terminals/{id}). The sole caller
        # is the bridge, which uses outputSeq/status and ignores the rest.
        terminal_payload = _output_ack(terminal)
        terminal_payload["outputSeq"] = next_seq
        if status:
            terminal_payload["status"] = status
        return {"ok": True, "terminal": terminal_payload}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/input")
async def send_terminal_input(terminal_id: str, req: TerminalControlRequest, request: Request):
    requested_by = recorded_operator_actor(req.requestedBy, request, action="typing into a terminal as the operator")
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="input",
            requested_by=requested_by,
            body=req.body or "",
        )
        await _append_terminal_event(db, terminal_id, "terminal_input_requested", json.dumps({"requestedBy": requested_by, "controlId": control_id}))
        await db.commit()
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal_id, "action": "input"})
        return {"ok": True, "control": _terminal_control_to_dict(control)}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/resize")
async def resize_terminal(terminal_id: str, req: TerminalControlRequest, request: Request):
    requested_by = recorded_operator_actor(req.requestedBy, request, action="resizing a terminal as the operator")
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        # Clamp the resize to sane maxima before it is ever recorded or forwarded to the bridge
        # (Hermes parity). An absurd winsize crashes node-pty's TIOCSWINSZ ioctl (their WSL2
        # `columns=131072` incident); clamping at the service means a bad value can never reach any
        # bridge, even one running older code. 0 stays 0 (the bridge substitutes its own default).
        _cols = int(req.cols or 0)
        _rows = int(req.rows or 0)
        # Clamp to what the RENDERER can represent (C1). These used to be 2000x1000 while the live
        # screen clamped to 500x200, so a wider console got a snapshot at the wrong width — the
        # garbling the snapshot exists to prevent. One max, owned by terminal_snapshot.
        _cols = 0 if _cols <= 0 else min(_cols, TERMINAL_MAX_COLS)
        _rows = 0 if _rows <= 0 else min(_rows, TERMINAL_MAX_ROWS)
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="resize",
            requested_by=requested_by,
            cols=_cols,
            rows=_rows,
        )
        await _append_terminal_event(db, terminal_id, "terminal_resize_requested", json.dumps({"requestedBy": requested_by, "cols": _cols, "rows": _rows}))
        await db.commit()
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal_id, "action": "resize"})
        return {"ok": True, "control": _terminal_control_to_dict(control)}
    finally:
        await db.close()
