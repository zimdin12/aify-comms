"""End the terminals a host says it no longer holds a process for.

WHY THIS EXISTS, measured on the operator's host 2026-09-14. After an aify-env restart this service
was never told which terminals had gone: the new daemon starts with an empty handle book and says
nothing about its predecessor's rows, and the old daemon's exit markers were cut off by its own
shutdown. Those rows ended only through the managed ghost reaper -- about 180s of sidecar window and
a 60s sweep -- and a detached hermes gateway's `server.js` child counts as a live wrapper child, which
vetoes that reaper for as long as the gateway runs.

The host is the only tier that knows which processes it runs, so it now says so: every aify-comms
plugin heartbeat carries `metadata.heldTerminals`. On an ACCEPTED beat -- the bridge that owns the
environment row after arbitration; every refusal returns before this is reached -- a confirmed
terminal in that environment which the host does not name is over, and is closed through the same
close-out a terminal-ending output takes.

ABSENT IS NOT EMPTY. An aify-env older than this sends no list, and a beat without one ends nothing.

A HOST ONLY SPEAKS FOR ITS OWN TERMINALS, AND FOR SILENT ONES. Accepted is not the same as alone: a
`herdr-aify env` instance and an ordinary daemon run one environment id from the same host, a refused
daemon keeps its workers and control loop, and its terminals are rows this beat cannot name. Review
2026-09-15 reproduced the damage: the peer's live terminals ended, and ten quiet minutes later its
host killed their idle workers as orphans. So a row carrying THIS beat's `bridge_id` is judged by the
list with the start grace, and a row carrying another bridge's id only once it has had no liveness
frame for `PEER_SILENCE_SECONDS` -- which a live peer refreshes every control pass, and a dead
predecessor (the restart this module was written for) does not.

A LEAF: the router calls it and nothing here reaches back up.
"""

from __future__ import annotations

import json
import time

from service.api_core.events import _append_terminal_event
from service.api_core.terminal_output_settlement import _close_out_terminal_on_end_status
from service.api_core.terminal_status import (
    TERMINAL_LIVE_FILTER_SQL,
    TERMINAL_STOPPABLE_STATUSES,
    _TERMINAL_ACTIVE_STATUSES,
    _TERMINAL_END_STATUSES,
)
from service.api_core.virtual_rpc import VIRTUAL_RPC_COMMAND_SET
from service.clock import iso_to_epoch
from service.reconcilers.status_cache import invalidate_agent_live_state

#: How recently a terminal may have been touched and still be spared by an ONLINE beat that does not
#: name it. The race it covers: aify-env builds the list, a start is confirmed (the control PATCH
#: stamps `updated_at`), and the beat built BEFORE that confirmation arrives after it. The host adds a
#: terminal to the list before it reports the start, so the window is one heartbeat's time in flight,
#: which aify-env's client bounds at 10 seconds (its request timeout in `api.mjs`). Twice that, so a slow service is not
#: what ends a worker that just came up.
#:
#: The cost is bounded too: a held terminal's liveness frame refreshes `updated_at` every control
#: pass, a terminal the host does not hold gets none, so it ends on the first beat after this window.
HELD_TERMINALS_GRACE_SECONDS = 20

#: How long a terminal ANOTHER bridge created must have gone without a liveness frame before this
#: host's list may end it. A live host repeats one every control pass, gated by its claim long-poll
#: (`CLAIM_WAIT_MS`, 25 s in aify-env's `api.mjs`) -- so this is more than three missed passes.
PEER_SILENCE_SECONDS = 90

#: What a terminal the host no longer holds becomes -- the same end status the ghost reaper writes.
ENDED_STATUS = "stopped"

#: Why, on the row and in its event, in words an operator reading a dead console can act on.
ENDED_REASON = "the host no longer holds a process for this terminal (reported by its environment heartbeat)"

#: The statuses a host has CONFIRMED. `starting` is the service's own: the row exists, the host has
#: not reported a process yet, so its absence from the list says nothing.
_CONFIRMED_STATUSES = frozenset(_TERMINAL_ACTIVE_STATUSES - {"starting"})


def terminals_the_host_no_longer_holds(rows, held_terminals, *, now_epoch: float, grace_seconds: float,
                                        bridge_id: str = "", peer_silence_seconds: float = PEER_SILENCE_SECONDS) -> list:
    """The ids among `rows` that the host's list says are over. Pure: no clock, no database.

    Each row needs `id`, `status`, `updated_at`, `command` and `bridge_id`. A virtual-rpc console is a
    frame buffer with no host process behind it, so no host ever names one and none is selected. An
    `updated_at` that cannot be read is not evidence of age. A row whose `bridge_id` is not this beat's
    is only selected once it has been silent for `peer_silence_seconds`, whatever the grace.
    """
    held = {str(terminal_id) for terminal_id in held_terminals}
    selected = []
    for row in rows:
        terminal_id = str(row["id"] or "")
        if not terminal_id or terminal_id in held:
            continue
        if str(row["status"] or "").strip().lower() not in _CONFIRMED_STATUSES:
            continue
        if terminal_id.startswith("vterm_") or str(row["command"] or "") in VIRTUAL_RPC_COMMAND_SET:
            continue
        own = bool(bridge_id) and str(row["bridge_id"] or "").strip() == bridge_id
        wait = grace_seconds if own else peer_silence_seconds
        if wait:
            touched = iso_to_epoch(row["updated_at"])
            if not touched or now_epoch - touched <= wait:
                continue
        selected.append(terminal_id)
    return selected


def _held_terminal_fact(row, environment_id):
    if row is None:
        return {'state': 'missing'}
    if row['environment_id'] != environment_id:
        return {'state': 'owned-elsewhere'}
    status = str(row['status'] or '').strip().lower()
    if status in _TERMINAL_END_STATUSES:
        return {'state': 'ended', 'status': status}
    if (row['id'].startswith('vterm_') or row['command'] in VIRTUAL_RPC_COMMAND_SET
            or status not in TERMINAL_STOPPABLE_STATUSES):
        return {'state': 'unknown'}
    return {'state': 'renewed'}


async def renew_held_terminals(db, environment_id, bridge_id, held_terminals, now):
    """Renew listed PTYs in the proven environment, under the heartbeat's proof lock.

    A Runner can keep reporting its PTY after the bridge id changes. Renew freshness without
    moving ownership. None means no declaration, and missing means the row does not exist.
    """
    if not bridge_id or not isinstance(held_terminals, list) or not all(
            isinstance(terminal_id, str) and terminal_id for terminal_id in held_terminals):
        return None
    ids = tuple(dict.fromkeys(held_terminals))
    if not ids:
        return {}
    rows = await (await db.execute('''
        SELECT id, environment_id, status, command FROM terminal_sessions
        WHERE id IN (SELECT value FROM json_each(?))''', (json.dumps(ids),))).fetchall()
    by_id = {row['id']: row for row in rows}
    evidence = {terminal_id: _held_terminal_fact(by_id.get(terminal_id), environment_id)
                for terminal_id in ids}
    renewed = [terminal_id for terminal_id in ids if evidence[terminal_id]['state'] == 'renewed']
    if renewed:
        await db.execute('''UPDATE terminal_sessions SET updated_at=?
            WHERE id IN (SELECT value FROM json_each(?))''', (now, json.dumps(renewed)))
    return evidence


async def end_terminals_the_host_no_longer_holds(db, environment_id: str, held_terminals, *, offline: bool,
                                                bridge_id: str = "") -> list:
    """Close every terminal in `environment_id` the host's accepted beat does not name.

    CALL ONLY FOR AN ACCEPTED BEAT. `held_terminals` that is not a list ends nothing. An OFFLINE beat
    takes no grace: that host is going and takes its processes with it, so a start it confirmed a
    moment ago is ending anyway.
    """
    if not isinstance(held_terminals, list):
        return []
    rows = await (await db.execute(
        f"""
        SELECT id, session_id, agent_id, status, updated_at, command, bridge_id
        FROM terminal_sessions
        WHERE environment_id = ? AND status IN {TERMINAL_LIVE_FILTER_SQL}
        """,
        (environment_id,),
    )).fetchall()
    ended = terminals_the_host_no_longer_holds(
        rows, held_terminals, now_epoch=time.time(),
        grace_seconds=0 if offline else HELD_TERMINALS_GRACE_SECONDS, bridge_id=str(bridge_id or "").strip(),
    )
    by_id = {str(row["id"]): row for row in rows}
    for terminal_id in ended:
        terminal = by_id[terminal_id]
        # THE REASON FIRST, so the close-out's own commit carries it.
        await db.execute(
            "UPDATE terminal_sessions SET error = COALESCE(NULLIF(error, ''), ?) WHERE id = ?",
            (ENDED_REASON, terminal_id),
        )
        await _close_out_terminal_on_end_status(
            db, terminal, terminal_id, ENDED_STATUS, _TERMINAL_END_STATUSES, inventory_omission=True,
        )
        await _append_terminal_event(db, terminal_id, "host_no_longer_holds_terminal", json.dumps({
            "environmentId": environment_id, "previousStatus": str(terminal["status"] or ""),
            "reason": ENDED_REASON,
        }))
        await invalidate_agent_live_state(db, str(terminal["agent_id"] or ""))
    if ended:
        # The close-out commits its own writes; the event rows after it are this function's to commit.
        await db.commit()
    return ended
