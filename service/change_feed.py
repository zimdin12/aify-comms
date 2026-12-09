"""Telling the dashboard WHICH data changed, so it refetches that and nothing else.

WHY THIS EXISTS. Measured 2026-09-16 on an idle host: the dashboard refetched ten endpoints every 15
seconds whether or not anything had changed, and almost every pushed event triggered the same full
refetch. The pushes were already on change and nearly free (2 events, 208 bytes in an idle minute);
the cost was the timer and the bundle. A dashboard that knows which TABLES a commit touched can
refetch the parts that read them and drop the timer while its socket is connected.

FED FROM ONE PLACE. Every connection `get_db()` hands out passes its statements through the pool's
checkout (service/db_pool.py). The checkout notes the table each INSERT, UPDATE, DELETE or REPLACE
names, and hands them here only when the transaction COMMITS; a rollback, or a connection returned
without a commit, publishes nothing. No write site has to remember to announce anything, which is
the failure the hand-placed broadcasts have: 46 event names, sent from wherever someone remembered.

IN MEMORY, AND BOUNDED BY CONSTRUCTION. Nothing is written to the database -- a change log there was
rejected (docs/superpowers/plans/2026-09-16-idle-cost-and-change-driven-updates.md): it would add a
write to the hottest paths and a table that needs pruning. There is no ring or replay either: an
event carries a monotonic `seq` and this process's `instance`, and a client that sees a gap or a new
instance refetches everything once. So the only state is the set of tables waiting for the next flush.

LIVENESS IS SAID, NOT SUPPRESSED. Heartbeats, turn markers and streamed terminal output commit many
times a minute and change nothing a list shows except an age. They are declared below, beside the
columns that make them liveness, and reported in a separate field with a longer coalescing window,
so a client can throttle them without losing the fact that something moved. A write whose columns
cannot be read (a SET built at runtime that this parser does not understand) is NOT liveness: an
unrecognised write costs one extra refetch, while a real change mistaken for liveness would sit
unseen.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from functools import lru_cache
from typing import Mapping, Optional

from service import clock, longpoll
from service.status_deadlines import StatusDeadlines

logger = logging.getLogger(__name__)

#: Every column of these tables is liveness. `None` means the whole table.
#: Anything else is judged per UPDATE by the columns it sets, against the sets below.
LIVENESS_WRITES: Mapping[str, Optional[frozenset]] = {
    # Heartbeats and the in-flight turn marker. A derived status that MOVES because of them is
    # published separately, as a change to `agents` (service/reconcilers/status_cache.py).
    "bridge_instances": None,
    "claimer_leases": None,
    # One row per flushed output chunk, read only by a console that already streams the output.
    "terminal_events": None,
    # The heartbeat: `last_seen`, and `status` through a CASE that keeps it unless it was stopped. And the
    # presence stamp every turn boundary writes, which only the away briefing reads.
    "agents": frozenset({"last_seen", "status", "last_present_at"}),
    "agent_sessions": frozenset({"last_seen", "telemetry"}),
    "environments": frozenset({"last_seen", "metadata", "cwd_roots"}),
    # The streamed tail. A status change on a terminal is NOT here.
    "terminal_sessions": frozenset({"output", "output_at", "output_seq", "updated_at"}),
    # A replayed definition push stamps only this, every minute per host: a heartbeat, not a change.
    "definition_stores": frozenset({"pushed_at"}),
}

#: Claim long-polls to wake when a table they claim from COMMITS a change, keyed by table.
#: MEASURED 2026-09-17: a keystroke typed into a dashboard console waited 512 ms and 954 ms for
#: aify-env's terminal-control claim to find it, because only the dispatch route woke that claim and
#: terminal controls are written in fifteen places. Waking from the commit covers every writer.
CLAIM_SCOPES: Mapping[str, str] = {
    "dispatch_runs": "dispatch",
    "dispatch_controls": "control",
    "terminal_controls": "terminal-control",
    "environment_controls": "env-control",
    "spawn_requests": "spawn",
    # A host's held lifecycle and definition claims. Every writer of these queues commits through here
    # (dispatch's automatic starts, spawns owed by creations, operator requests and edits), so none is missed.
    "agent_lifecycle_requests": "lifecycle-request",
    "definition_requests": "definition-request",
}

#: How long changes gather before one event is sent. A burst of writes from one request, or from a
#: sweep, becomes one event.
COALESCE_S = 0.25
#: The window when ONLY liveness is waiting. A heartbeat lands every few seconds per agent, and the
#: dashboard throttles these far longer than this anyway.
LIVENESS_COALESCE_S = 10.0

_WRITE = re.compile(
    r"""^\s*(?:
        (?P<insert>INSERT(?:\s+OR\s+\w+)?\s+INTO|REPLACE\s+INTO)
      | (?P<update>UPDATE(?:\s+OR\s+\w+)?)
      | (?P<delete>DELETE\s+FROM)
    )\s+["`\[]?(?P<table>[A-Za-z_]\w*)["`\]]?(?P<rest>.*)\Z""",
    re.IGNORECASE | re.DOTALL | re.VERBOSE,
)
_LINE_COMMENT = re.compile(r"--[^\n]*")
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_STRING = re.compile(r"'(?:[^']|'')*'")
_PARENS = re.compile(r"\([^()]*\)")
_CTE = re.compile(r"^\s*WITH\b", re.IGNORECASE)
_WRITE_KEYWORD = re.compile(r"\b(?:INSERT|REPLACE|UPDATE|DELETE)\b", re.IGNORECASE)
_SET_END = re.compile(r"\b(?:WHERE|RETURNING|FROM)\b", re.IGNORECASE)
_ASSIGNED = re.compile(r"(?:^|,)\s*[\"`\[]?([A-Za-z_]\w*)[\"`\]]?\s*=", re.DOTALL)


class Write:
    """One statement's effect: the table, and for an UPDATE the columns it sets (None if unknown)."""

    __slots__ = ("table", "columns")

    def __init__(self, table: str, columns: Optional[frozenset]) -> None:
        self.table = table
        self.columns = columns

    @property
    def liveness(self) -> bool:
        if self.table not in LIVENESS_WRITES:
            return False
        declared = LIVENESS_WRITES[self.table]
        if declared is None:
            return True
        # Only an UPDATE whose every column is declared. An INSERT or DELETE adds or removes a row.
        return self.columns is not None and bool(self.columns) and self.columns <= declared

    def __eq__(self, other) -> bool:
        return isinstance(other, Write) and (self.table, self.columns) == (other.table, other.columns)

    def __repr__(self) -> str:
        return f"Write({self.table!r}, {sorted(self.columns) if self.columns is not None else None})"


def _peel(text: str) -> str:
    previous = None
    while previous != text:
        previous, text = text, _PARENS.sub("", text)
    return text


def _update_columns(rest: str) -> Optional[frozenset]:
    # An alias may sit between the table and SET: `UPDATE terminal_controls AS stale SET ...`.
    body = re.match(r"\s+(?:(?:AS\s+)?(?!SET\b)\w+\s+)?SET\s+(?P<set>.*)\Z", rest, re.IGNORECASE | re.DOTALL)
    if not body:
        return None
    # Nested calls hold commas that are not separators, `COALESCE(a, ?)`, and a subquery holds a
    # WHERE that is not this statement's. Peel them from the inside before looking for the end.
    assignments = _peel(body.group("set"))
    end = _SET_END.search(assignments)
    if end:
        assignments = assignments[: end.start()]
    columns = frozenset(match.group(1).lower() for match in _ASSIGNED.finditer(assignments))
    return columns or None


@lru_cache(maxsize=1024)
def written_table(sql: str) -> Optional[Write]:
    """The write one statement makes, or None for a read, a PRAGMA, or a transaction statement.

    Cached by the SQL text: the service issues a few hundred distinct statements, most of them
    thousands of times, and a read must cost one dictionary lookup here.
    """
    text = _BLOCK_COMMENT.sub(" ", _LINE_COMMENT.sub(" ", str(sql or "")))
    text = _STRING.sub("''", text)
    if _CTE.match(text):
        # `WITH x AS (...) UPDATE ...`: the write follows the peeled common table expressions.
        text = _peel(text)
        keyword = _WRITE_KEYWORD.search(text)
        if not keyword:
            return None
        text = text[keyword.start():]
    match = _WRITE.match(text)
    if not match:
        return None
    table = match.group("table").lower()
    columns = _update_columns(match.group("rest")) if match.group("update") else frozenset()
    return Write(table, columns)


def written_tables_of_script(script: str) -> list[Write]:
    """Every write in a script, statement by statement. Only used by `executescript`, which is rare."""
    return [write for write in (written_table(part) for part in str(script or "").split(";")) if write]


class ChangeFeed:
    """Committed table changes, coalesced into `data_changed` events for every dashboard socket."""

    def __init__(self) -> None:
        self.instance = uuid.uuid4().hex
        self.seq = 0
        self._manager = None
        self._changed: set[str] = set()
        self._liveness: set[str] = set()
        self._flush_handle: Optional[asyncio.TimerHandle] = None
        self._flush_at: float = 0.0
        self._batch_at: Optional[float] = None
        self._flush_task: Optional[asyncio.Task] = None
        self._refresh_statuses = None
        self._status_ids: set[str] = set()
        self._status_deadlines = StatusDeadlines()
        self._status_changes: Optional[set[str]] = None

    # ── lifecycle ────────────────────────────────────────────────────────────────────────────────
    def attach(self, manager, *, refresh_statuses=None) -> None:
        """Start publishing to `manager`. Status work does not depend on its subscribers."""
        self._manager = manager
        self._refresh_statuses = refresh_statuses

    def detach(self) -> None:
        self._manager = None
        self._refresh_statuses = None
        self._cancel_timer()
        self._batch_at = None
        self._changed.clear()
        self._liveness.clear()
        self._status_ids.clear()
        self._status_deadlines = StatusDeadlines()

    async def stop(self) -> None:
        self.detach()
        if self._flush_task is not None:
            await self._flush_task  # let the in-flight read return its checkout before pool shutdown

    # ── input ────────────────────────────────────────────────────────────────────────────────────
    def committed(self, writes) -> None:
        """A transaction committed these writes."""
        # Claims first and immediately: a waiting claimer should not wait for a dashboard's coalescing
        # window, and it has to be woken whether or not any dashboard is attached.
        for scope in {CLAIM_SCOPES[w.table] for w in writes if w.table in CLAIM_SCOPES}:
            longpoll.notify(scope)
        if any(write.table == "agents" and not write.liveness for write in writes):
            # The Pi checker opens its own DB connection; importing it while db imports this feed
            # would close an import-time cycle. Like claim wakes, this must precede the UI gate.
            from service.pi_resident_flip import request_pi_flip_check
            request_pi_flip_check()
        if self._manager is None:
            return
        for write in writes:
            if write.liveness:
                self._liveness.add(write.table)
            else:
                self._changed.add(write.table)
        self._schedule()

    def status_invalidated(self, agent_ids: set[str]) -> None:
        if self._refresh_statuses is None or not agent_ids:
            return
        self._status_ids.update(agent_ids)
        self._schedule()

    def set_status_deadline(self, agent_id: str, deadline: Optional[float]) -> None:
        if self._refresh_statuses is not None and self._status_deadlines.replace(agent_id, deadline):
            self._arm_timer()

    def agent_status_moved(self, agent_id: str) -> None:
        """An agent's derived word changed. Include it in the batch doing the recompute, if any."""
        if self._manager is None:
            return
        if self._status_changes is not None:
            self._status_changes.add("agents")
        else:
            self._changed.add("agents")
            self._schedule()

    def derived_moved(self, table: str) -> None:
        """Something derived from `table` changed with no write: the clock moved it. Reported as a change
        to that table, so the slices reading it refetch (reconcilers/definition_staleness.py)."""
        if self._manager is None:
            return
        self._changed.add(table)
        self._schedule()

    # ── output ───────────────────────────────────────────────────────────────────────────────────
    def pending(self) -> tuple[frozenset, frozenset]:
        return frozenset(self._changed), frozenset(self._liveness - self._changed)

    def _schedule(self) -> None:
        if not (self._changed or self._liveness or self._status_ids):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        delay = COALESCE_S if self._changed or self._status_ids else LIVENESS_COALESCE_S
        due = loop.time() + delay
        if self._batch_at is None or due < self._batch_at:
            self._batch_at = due
            self._arm_timer()

    def _cancel_timer(self) -> None:
        if self._flush_handle is not None:
            self._flush_handle.cancel()
            self._flush_handle = None

    def _arm_timer(self) -> None:
        if self._flush_task is not None:
            return  # the active flush arms its successor after the read and send
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        due = self._batch_at
        if (at := self._status_deadlines.next_at) is not None:
            deadline = loop.time() + max(0, at - clock.wall_epoch())
            due = deadline if due is None else min(due, deadline)
        if self._flush_handle is not None and due == self._flush_at:
            return
        self._cancel_timer()
        if due is not None:
            self._flush_at = due
            self._flush_handle = loop.call_at(due, self._start_flush)

    def _start_flush(self) -> None:
        self._flush_handle = None
        self._flush_task = asyncio.create_task(self._run_flush())

    async def _run_flush(self) -> None:
        try:
            await self.flush(due_only=True)
        finally:
            self._flush_task = None
            self._arm_timer()

    async def flush(self, *, due_only: bool = False) -> Optional[dict]:
        """Recompute due statuses, then send the ready batch as one event."""
        loop = asyncio.get_running_loop()
        manager = self._manager
        if manager is None:
            return None
        changed, liveness, ids = set(), set(), set()
        if not due_only or (self._batch_at is not None and self._batch_at <= loop.time()):
            self._batch_at = None
            changed, self._changed = self._changed, set()
            liveness, self._liveness = self._liveness, set()
            ids, self._status_ids = self._status_ids, set()
        if self._status_deadlines.next_at is not None:
            ids.update(self._status_deadlines.take_due(clock.wall_epoch()))
        if ids and self._refresh_statuses is not None:
            self._status_changes = changed
            try:
                await self._refresh_statuses(ids)
            except Exception:
                logger.exception("status refresh failed for %d agents", len(ids))
            finally:
                self._status_changes = None
        if manager is not self._manager or (not changed and not liveness):
            return None
        liveness.difference_update(changed)
        self.seq += 1
        payload = {
            "seq": self.seq,
            "instance": self.instance,
            "tables": sorted(changed),
            "liveness": sorted(liveness),
        }
        try:
            # Only to the sockets that asked for it: see ConnectionManager.change_subscribers.
            await manager.broadcast("data_changed", payload, to=manager.change_subscribers())
        except Exception:  # noqa: BLE001 -- a failed push must never fail anything else
            logger.exception("data_changed push failed")
        return payload


#: The one feed. Single-process by the same rule as the live-status cache (CLAUDE.md).
CHANGE_FEED = ChangeFeed()
