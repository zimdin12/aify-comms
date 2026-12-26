"""An outage is not evidence that the workers on the other side have exited."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

from service.api_core.terminal_ownership import _active_terminal_for_agent
from service.reconcilers.sweep import _run_dispatch_reconcile_once
from service.tests._base import FastApiTestCase
from service.tests.e2e.harness import E2EStack

ENV = "linux:outage-host:default"
BRIDGE = "bridge-outage"
PEER = "bridge-peer"

#: Longer than every limit that reads silence: the sidecar's 180 s, the ghost rule's 90 s, a peer's
#: 90 s and the environment's own.
GAP = timedelta(minutes=40)

GHOST = "reconciled_managed_ghost_console_dead_worker"


def _iso(ago: timedelta = timedelta()) -> str:
    return (datetime.now(timezone.utc) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")


class LivingAgentsSurviveAnOutage(FastApiTestCase):
    DB_NAME = E2EStack.DB_FILENAME

    def _sql(self, sql, params=()):
        with closing(sqlite3.connect(self._db_path)) as conn, conn:
            conn.row_factory = sqlite3.Row
            return [dict(row) for row in conn.execute(sql, params)]

    def _beat(self, *held, bridge=BRIDGE, started=None, stack=None):
        """One heartbeat of the environment, naming the terminals it holds a process for."""
        body = {
            "id": ENV, "machineId": "linux:outage-host", "os": "linux", "kind": "linux", "bridgeId": bridge,
            "metadata": {"bridgeStartedAt": started or _iso(timedelta(days=1)), "heldTerminals": list(held)},
        }
        if stack:
            return stack.api("POST", "/api/v1/environments/heartbeat", body)
        response = self._client.post("/api/v1/environments/heartbeat", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _agent(self, name, *, terminal=None, bridge=BRIDGE):
        """A managed agent at work: a console the environment holds and a sidecar that reports."""
        terminal, now = terminal or f"term-{name}", _iso()
        if not self._sql("SELECT 1 FROM agents WHERE id=?", (name,)):
            self._sql("INSERT INTO agents (id, role, name, runtime, session_mode, status, registered_at, last_seen) "
                      "VALUES (?,'coder',?,'claude-code','managed','available',?,?)", (name, name, now, now))
            self._sql("INSERT INTO bridge_instances (id, agent_id, machine_id, runtime, session_mode, registered_at, "
                      "last_seen, superseded_by, bridge_kind) VALUES (?,?,?,'claude-code','managed',?,?,'',"
                      "'channel-sidecar')", (f"side-{name}", name, "linux:outage-host", now, now))
        self._sql("INSERT INTO agent_sessions (id, agent_id, environment_id, runtime, mode, status, owner_mode, "
                  "terminal_id, terminal_status, started_at, last_seen) "
                  "VALUES (?,?,?,'claude-code','managed-warm','running','managed',?,'attached',?,?)",
                  (f"sess-{terminal}", name, ENV, terminal, now, now))
        self._sql("INSERT INTO terminal_sessions (id, agent_id, session_id, environment_id, runtime, bridge_id, "
                  "command, argv, workspace, status, output, error, created_at, updated_at) "
                  "VALUES (?,?,?,?,'claude-code',?,'claude-aify','[]','/work','attached','','',?,?)",
                  (terminal, name, f"sess-{terminal}", ENV, bridge, now, now))
        return terminal

    def _time_passes(self, gap=GAP):
        """Everything heard so far was heard `gap` earlier."""
        shift = f"-{int(gap.total_seconds())} seconds"
        for table, columns in {
            "environments": ("last_seen", "registered_at"),
            "bridge_instances": ("last_seen", "registered_at"),
            "agents": ("last_seen", "registered_at"),
            "agent_sessions": ("last_seen", "started_at"),
            "terminal_sessions": ("updated_at", "created_at"),
        }.items():
            sets = ", ".join(f"{c}=strftime('%Y-%m-%dT%H:%M:%SZ', {c}, '{shift}')" for c in columns)
            self._sql(f"UPDATE {table} SET {sets}")

    def _sweep(self):
        result = asyncio.run(_run_dispatch_reconcile_once())
        self.assertIn("managed_ghost_rows_reaped", result)

    def _terminal(self, terminal):
        row = self._sql("SELECT t.status, t.error, t.stopped_at, s.terminal_id AS bound, s.status AS session, "
                        "s.terminal_status AS session_terminal, s.ended_at FROM terminal_sessions t "
                        "JOIN agent_sessions s ON s.id=t.session_id WHERE t.id=?", (terminal,))[0]
        return row

    def _assert_live(self, terminal):
        self.assertEqual(self._terminal(terminal), {
            "status": "attached", "error": "", "stopped_at": None, "bound": terminal, "session": "running",
            "session_terminal": "attached", "ended_at": None}, terminal)

    def _ended_by_guess(self, terminal, *, reason=GHOST, status="stopped"):
        """The row as a guess leaves it, whichever guess it was."""
        now = _iso()
        self._sql("UPDATE terminal_sessions SET status=?, error=?, stopped_at=?, updated_at=? WHERE id=?",
                  (status, reason, now, now, terminal))
        self._sql("UPDATE agent_sessions SET terminal_id='', terminal_status='', status='stopped', ended_at=? "
                  "WHERE id=?", (now, f"sess-{terminal}"))

    def test_only_the_process_that_ended_during_the_outage_is_stopped(self):
        with E2EStack(self._db_path.parent) as stack:
            held = [self._agent(name) for name in ("one", "two", "three")]
            gone = self._agent("gone")
            before = held + [gone]
            first = self._beat(*before, stack=stack)
            self.assertEqual(first["terminalEvidence"], {t: {"state": "renewed"} for t in before})
        self._time_passes()
        with E2EStack(self._db_path.parent) as restarted:
            for _ in range(2):
                self._sweep()
            for terminal in before:
                self._assert_live(terminal)
            reply = self._beat(*held, stack=restarted)
            self.assertEqual(reply["terminalEvidence"], {t: {"state": "renewed"} for t in held})
            self._sweep()
            for terminal in held:
                self._assert_live(terminal)
            self.assertEqual(self._terminal(gone)["status"], "stopped")
            self.assertEqual(self._terminal(gone)["session"], "stopped")
            self.assertFalse(self._sql("SELECT 1 FROM terminal_controls WHERE action='stop'"))

    def test_only_an_empty_frame_from_the_owner_can_correct_a_guess_before_the_beat(self):
        terminal = self._agent("quiet")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        for bridge, expected in [(PEER, "stopped"), ("", "stopped"), (BRIDGE, "attached")]:
            response = self._client.post(f"/api/v1/terminals/{terminal}/output",
                                         json={"bridgeId": bridge, "output": ""})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["terminal"]["status"], expected)
            self.assertEqual(self._terminal(terminal)["status"], expected)
        self._assert_live(terminal)

    def test_a_host_end_report_after_a_guess_is_final_even_without_an_exit_code(self):
        for route, fields in [("output", {"status": "stopped"}), ("report-dead", {})]:
            terminal = self._agent(route)
            self._beat(terminal)
            self._ended_by_guess(terminal)
            response = self._client.post(f"/api/v1/terminals/{terminal}/{route}", json={"bridgeId": BRIDGE, **fields})
            self.assertEqual(response.status_code, 200, response.text)
            self._assert_stays_ended(terminal)

    def test_a_silent_agent_of_an_environment_that_reports_is_still_a_ghost(self):
        """The rule keeps its job. An older environment sends no list, so its beat ends nothing itself."""
        terminal = self._agent("ghost")
        self._beat(terminal)
        self._time_passes()
        response = self._client.post("/api/v1/environments/heartbeat", json={
            "id": ENV, "machineId": "linux:outage-host", "bridgeId": BRIDGE,
            "metadata": {"bridgeStartedAt": _iso(timedelta(days=1))}})
        self.assertEqual(response.status_code, 200, response.text)
        self._sweep()
        self.assertEqual((self._terminal(terminal)["status"], self._terminal(terminal)["error"]), ("stopped", GHOST))

    def test_a_terminal_ended_by_the_ghost_rule_is_live_on_the_beat_that_names_it(self):
        terminal = self._agent("guessed")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        reply = self._beat(terminal)
        self.assertEqual(reply["terminalEvidence"], {terminal: {"state": "renewed"}})
        self._assert_live(terminal)
        events = self._sql("SELECT event_type FROM terminal_events WHERE terminal_id=?", (terminal,))
        self.assertEqual([event["event_type"] for event in events], ["reconciled_managed_console_resurrected"])

    def test_a_terminal_released_by_the_dispatch_owner_check_is_live_again(self):
        terminal = self._agent("asked")
        self._beat(terminal)
        self._time_passes()

        async def ask():
            from service.db import get_db
            db = await get_db()
            try:
                self.assertIsNone(await _active_terminal_for_agent(db, "asked"))
                await db.commit()
            finally:
                await db.close()

        asyncio.run(ask())
        self.assertEqual(self._terminal(terminal)["status"], "failed", "control: dispatch owner check released it")
        self._sweep()
        self.assertEqual(self._beat(terminal)["terminalEvidence"], {terminal: {"state": "renewed"}})
        self._assert_live(terminal)

    def test_a_peers_terminal_ended_by_the_first_beat_of_the_other_is_live_on_its_own(self):
        """Two daemons run one environment. The first to be heard again cannot name the other's terminals."""
        mine, theirs = self._agent("mine"), self._agent("theirs", bridge=PEER)
        self._beat(theirs, bridge=PEER, started=_iso(timedelta(days=2)))
        self._beat(mine)
        self._time_passes()
        self._beat(mine)
        self.assertEqual(self._terminal(theirs)["status"], "stopped", "control: the other's beat ended it")
        self._sweep()
        reply = self._beat(theirs, bridge=PEER, started=_iso(timedelta(days=2)))
        self.assertIs(reply["claimer"]["accepted"], False, "control: the peer does not hold the row")
        self.assertEqual(reply["terminalEvidence"], {theirs: {"state": "renewed"}})
        self._assert_live(theirs)
        self._assert_live(mine)

    def _assert_stays_ended(self, terminal, status="stopped"):
        self.assertEqual(self._beat(terminal)["terminalEvidence"], {terminal: {"state": "ended", "status": status}})
        self.assertEqual(self._terminal(terminal)["status"], status)

    def test_a_reported_exit_stays_final(self):
        terminal = self._agent("exited")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        self._sql("UPDATE terminal_sessions SET exit_code=0 WHERE id=?", (terminal,))
        self._assert_stays_ended(terminal)

    def test_an_end_that_was_no_guess_stays_final(self):
        terminal = self._agent("ended")
        self._beat(terminal)
        self._ended_by_guess(terminal, reason="Console PTY process is no longer alive (host-reported).")
        self._assert_stays_ended(terminal)

    def test_a_stopped_agent_stays_stopped(self):
        terminal = self._agent("held")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        self._sql("UPDATE agents SET status='stopped' WHERE id='held'")
        self._assert_stays_ended(terminal)

    def test_releasing_an_agent_hold_does_not_restore_the_stopped_worker(self):
        terminal = self._agent("released")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        for action in ("stop", "resume"):
            response = self._client.post("/api/v1/agents/released/control",
                                         json={"action": action, "from_agent": "dashboard"})
            self.assertEqual(response.status_code, 200, response.text)
        self._assert_stays_ended(terminal)

    def test_a_session_stop_overrides_an_earlier_guess_without_a_terminal_control(self):
        terminal = self._agent("paused")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        response = self._client.post(f"/api/v1/sessions/sess-{terminal}/control",
                                     json={"action": "stop", "from_agent": "dashboard"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(self._sql("SELECT 1 FROM terminal_controls WHERE action='stop'"))
        self._assert_stays_ended(terminal)

    def test_a_console_stopped_after_the_guess_stays_stopped(self):
        """A completed stop outlasts the control queue history."""
        terminal = self._agent("closed")
        self._beat(terminal)
        self._ended_by_guess(terminal)
        response = self._client.post(f"/api/v1/terminals/{terminal}/stop", json={"requestedBy": "dashboard"})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(self._sql("SELECT 1 FROM terminal_controls WHERE action='stop' AND handled_at IS NOT NULL"))
        self._sql("UPDATE terminal_controls SET handled_at=?", (_iso(timedelta(days=3)),))
        self._sweep()
        self.assertFalse(self._sql("SELECT 1 FROM terminal_controls WHERE action='stop'"))
        self._assert_stays_ended(terminal)

    def test_an_older_console_does_not_come_back_beside_a_newer_one(self):
        old = self._agent("moved", terminal="term-old")
        self._beat(old)
        self._ended_by_guess(old)
        new = self._agent("moved", terminal="term-new")
        reply = self._beat(old, new)
        self.assertEqual(reply["terminalEvidence"],
                         {old: {"state": "ended", "status": "stopped"}, new: {"state": "renewed"}})
        self.assertEqual(self._terminal(old)["status"], "stopped")

    def test_of_two_guessed_consoles_only_the_newer_comes_back(self):
        old, new = self._agent("twice", terminal="term-a-old"), self._agent("twice", terminal="term-b-new")
        self._sql("UPDATE terminal_sessions SET created_at=? WHERE id=?", (_iso(timedelta(hours=1)), old))
        self._beat(new, old)
        self._ended_by_guess(old)
        self._ended_by_guess(new)
        reply = self._beat(old, new)
        self.assertEqual(reply["terminalEvidence"],
                         {old: {"state": "ended", "status": "stopped"}, new: {"state": "renewed"}})
