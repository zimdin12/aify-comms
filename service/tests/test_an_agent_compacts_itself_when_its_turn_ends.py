"""#74: a managed agent asks to compact itself mid-turn, and the command is typed once its turn ends.

Driven through the real routes. The agent's status is what aify-env publishes through `/api/v1/agent-state`
(`env_records.report`), so each transition is the event production sends, not a patched word. The cases:

  deferred, then queued once at the idle prompt; duplicate idle and busy publications add nothing
  a newer turn or a prompt on screen keeps it waiting
  a stop, a replacement or a removal drops it, reports it in the agent's inbox, and types nothing
  another caller mid-turn, a resident, and an unknown or missing caller are refused as before
  a read settles nothing; a publication landing while the request is recorded is not missed
  an immediate compaction at the prompt supersedes the waiting one
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import threading
from unittest.mock import patch

import aiosqlite

from service.api_core import deferred_compaction
from service.routers.agents import compaction as compaction_route
from service.tests import env_records
from service.tests import test_compaction_routes_type_the_command_and_serve_the_brief as routes
from service.tests._base import FastApiTestCase


class AgentCompactsItselfWhenItsTurnEnds(FastApiTestCase):
    _q = routes.CompactionRouteTests._q
    _register = routes.CompactionRouteTests._register
    _seed = routes.CompactionRouteTests._seed
    _controls = routes.CompactionRouteTests._controls

    def setUp(self):
        super().setUp()
        env_records.reset_mirror()
        self._seed("worker")
        env_records.report(self, "worker", busy=True)
        self.assertEqual(self._status(), "working", "precondition: the agent is mid-turn")

    def _status(self, agent_id="worker"):
        return self.client.get(f"/api/v1/agents/{agent_id}").json()["agent"]["status"]

    def _ask(self, caller="worker", agent_id="worker"):
        body = {} if caller is None else {"from": caller}
        return self.client.post(f"/api/v1/agents/{agent_id}/compact/native", json=body)

    def _request(self, agent_id="worker"):
        return self.client.get(f"/api/v1/agents/{agent_id}/compact/native").json()["request"]

    def _rows(self):
        return [tuple(r) for r in self._q("SELECT state, reason FROM native_compact_requests ORDER BY requested_at")]

    def _notices(self):
        return [tuple(r) for r in self._q(
            "SELECT subject, dispatch_requested FROM messages WHERE to_agent = 'worker' AND from_agent != 'worker'")]

    def _runs(self):
        return self._q("SELECT id FROM dispatch_runs WHERE target_agent = 'worker'")

    def test_deferred_mid_turn_then_typed_once_at_the_idle_prompt(self):
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["duplicate"]), (True, True, False), data)
        self.assertEqual(self._controls(), [], "nothing may be typed while the turn is open")
        self.assertEqual(self._request()["state"], "deferred")
        again = self._ask().json()
        self.assertEqual((again["deferred"], again["duplicate"]), (True, True), again)
        self.assertEqual(self._rows(), [("deferred", "")], "a repeated request is the same request")

        env_records.report(self, "worker", busy=True)  # the same turn, published again
        self.assertEqual(self._controls(), [])
        env_records.report(self, "worker")  # the turn ends at the prompt
        self.assertEqual([tuple(r) for r in self._controls()], [("input", "/compact\r", "worker")])
        request = self._request()
        self.assertEqual(request["state"], "queued", request)
        env_records.report(self, "worker")  # the same idle, published again
        env_records.report(self, "worker", busy=True)
        env_records.report(self, "worker")
        self.assertEqual(len(self._controls()), 1, "a settled request is typed once")

        self._q("UPDATE terminal_controls SET status = 'completed' WHERE id = ?", (request["controlId"],), write=True)
        self.assertEqual(self._request()["state"], "confirmed")

    def test_a_prompt_on_screen_or_a_newer_turn_keeps_it_waiting(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker", state="blocked")
        self.assertEqual(self._status(), "blocked")
        self.assertEqual((self._controls(), self._request()["state"]), ([], "deferred"))
        env_records.report(self, "worker", busy=True)  # a new turn started before any idle
        self.assertEqual((self._controls(), self._request()["state"]), ([], "deferred"))
        env_records.report(self, "worker")
        self.assertEqual(len(self._controls()), 1)

    def test_a_stop_drops_it_and_reports_it_without_waking_the_agent(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._q("UPDATE terminal_sessions SET status = 'stopped' WHERE id = 'term_1'", write=True)
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._controls(), [])
        self.assertEqual(self._notices(), [("Compaction request dropped", 0)])
        self.assertEqual(self._runs(), [], "the notice is stored, never dispatched")

    def test_a_stop_reported_before_the_console_row_ends_drops_it(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._q("SELECT status FROM terminal_sessions WHERE id = 'term_1'", one=True)[0], "attached",
                         "precondition: the console row still reads live")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._controls(), [])

    def test_a_replacement_drops_it_and_its_new_console_is_not_typed_into(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._replace_console()
        self._report_second_life()
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED)])
        self.assertEqual((self._controls("term_1"), self._controls("term_2")), ([], []))
        self.assertEqual(self._notices(), [("Compaction request dropped", 0)])

    def test_CONTROL_the_replacement_can_ask_for_itself(self):
        self._replace_console()
        self._report_second_life(busy=True)
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual(self._request()["terminalId"], "term_2")
        self._report_second_life()
        self.assertEqual([r["body"] for r in self._controls("term_2")], ["/compact\r"])

    def test_a_removal_drops_it(self):
        self.assertTrue(self._ask().json()["deferred"])
        response = self.client.delete("/api/v1/agents/worker")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REMOVED)])
        self.assertEqual(self._controls(), [])

    def test_other_callers_residents_and_missing_callers_are_refused_as_before(self):
        self._register("manager")
        other = self._ask(caller="manager").json()
        self.assertEqual((other["ok"], other["refused"]), (False, "mid-turn"), other)
        dashboard = self._ask(caller="dashboard").json()
        self.assertEqual(dashboard["refused"], "mid-turn", dashboard)
        self.assertEqual(self._ask(caller=None).status_code, 400)
        self.assertEqual(self._ask(caller="ghost").status_code, 403)
        self._q("UPDATE agents SET session_mode = 'resident' WHERE id = 'worker'", write=True)
        resident = self._ask().json()
        self.assertEqual((resident["ok"], resident["refused"]), (False, "resident"), resident)
        self.assertEqual((self._rows(), self._controls()), ([], []))

    def test_reads_settle_nothing(self):
        self.assertTrue(self._ask().json()["deferred"])
        with patch.object(deferred_compaction, "settle", side_effect=AssertionError("a read settled a request")):
            for path in ("/api/v1/agents", "/api/v1/agents/worker", "/api/v1/agents/worker/compact/native"):
                self.assertEqual(self.client.get(path).status_code, 200, path)
        self.assertEqual(self._request()["state"], "deferred")

    def test_an_idle_publication_landing_while_it_is_recorded_is_not_missed(self):
        """The route read `working`; aify-env's idle landed before the request was stored. Its settle after the record
        reads the idle and types once, rather than waiting for a publication that already came."""
        env_records.report(self, "worker")

        async def stale(*_a, **_k):
            return "working"

        with patch.object(compaction_route, "_compute_agent_status", stale):
            data = self._ask().json()
        self.assertEqual((data["deferred"], data["request"]["state"]), (False, "queued"), data)
        self.assertEqual(len(self._controls()), 1)

    def test_an_immediate_compaction_supersedes_the_waiting_one(self):
        self.assertTrue(self._ask().json()["deferred"])

        async def idle(*_a, **_k):
            return "online"

        with patch.object(compaction_route, "_compute_agent_status", idle):
            self.assertTrue(self._ask(caller="dashboard").json()["ok"])
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.SUPERSEDED)])
        self.assertEqual(self._notices(), [], "superseded is not a failure to report")
        env_records.report(self, "worker")
        self.assertEqual(len(self._controls()), 1, "the agent is compacted once")

    def _claim(self):
        response = self.client.post("/api/v1/terminals/controls/claim",
                                    json={"environmentId": routes.ENV, "bridgeId": "bridge-current", "waitMs": 0})
        self.assertEqual(response.status_code, 200, response.text)
        return [c.get("body") for c in response.json()["controls"]]

    def test_a_turn_or_dialog_before_the_host_claims_withholds_the_command(self):
        for state in ("working", "blocked"):
            with self.subTest(state=state):
                if state == "blocked":
                    env_records.report(self, "worker", busy=True)
                self.assertTrue(self._ask().json()["deferred"])
                env_records.report(self, "worker")
                self.assertEqual(self._request()["state"], "queued", "precondition: queued at the idle prompt")
                env_records.report(self, "worker", busy=state == "working", state=state)
                self.assertEqual(self._claim(), [], "a command for a prompt that is gone was handed out")
                request = self._request()
                self.assertEqual((request["state"], request["controlId"]), ("deferred", ""), request)
                self.assertEqual(self._q("SELECT COUNT(*) FROM terminal_controls WHERE status = 'pending'", one=True)[0],
                                 0, "the withheld control would be judged again on every claim")
                self.assertEqual(self._claim(), [], "nothing is re-offered without a state change")
                env_records.report(self, "worker")
                self.assertEqual(self._claim(), ["/compact\r"], "the next idle prompt types it once")

    def test_CONTROL_at_the_idle_prompt_the_host_gets_it_with_ordinary_controls(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        self._register("manager")
        self.assertEqual(self.client.post("/api/v1/agents/worker/console/input",
                                          json={"text": "x", "from": "manager"}).status_code, 200)
        self.assertEqual(sorted(self._claim()), sorted(["/compact\r", "x\r"]))
        self.assertEqual(self._request()["state"], "queued")

    def test_an_ordinary_control_is_still_handed_out_while_a_compaction_is_withheld(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        env_records.report(self, "worker", busy=True)
        self._register("manager")
        self.assertEqual(self.client.post("/api/v1/agents/worker/console/input",
                                          json={"text": "x", "from": "manager"}).status_code, 200)
        self.assertEqual(self._claim(), ["x\r"])
        audit = self._q("SELECT event_type FROM terminal_events WHERE terminal_id = 'term_1'"
                        " AND event_type = 'agent_console_input_withdrawn'")
        self.assertEqual(len(audit), 1, "the withdrawal is audited on the terminal")

    def test_asking_again_while_its_control_waits_is_the_same_request(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        env_records.report(self, "worker", busy=True)
        again = self._ask().json()
        self.assertEqual((again["ok"], again["duplicate"], again["request"]["state"]), (True, True, "queued"), again)
        env_records.report(self, "worker")
        self.assertEqual(self._claim(), ["/compact\r"], "one request, one command")
        self.assertEqual(self._rows(), [("queued", "")])

    def test_a_stale_claim_does_not_withdraw_what_another_claim_handed_out(self):
        """Claim A reads the pending compaction, then pauses before its lock. Claim B hands it out at the idle prompt.
        A new turn starts, and A resumes: the control is the host's now, so A must neither re-defer nor drop it."""
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        reached, resume, armed = threading.Event(), threading.Event(), [True]
        real_execute = aiosqlite.Connection.execute

        async def execute(db, sql, *args):
            if sql == "BEGIN IMMEDIATE" and armed[0]:
                armed[0] = False
                reached.set()
                await asyncio.to_thread(resume.wait, 10)
            return await real_execute(db, sql, *args)

        with patch.object(aiosqlite.Connection, "execute", execute), \
                concurrent.futures.ThreadPoolExecutor(1) as pool:
            stale = pool.submit(self._claim)
            self.assertTrue(reached.wait(10), "claim A never reached its lock")
            self.assertEqual(self._claim(), ["/compact\r"], "claim B hands it out at the idle prompt")
            env_records.report(self, "worker", busy=True)
            resume.set()
            self.assertEqual(stale.result(10), [], "claim A has nothing left to hand out")
        request = self._request()
        self.assertEqual(request["state"], "queued", request)
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (request["controlId"],),
                                 one=True)[0], "claimed")
        env_records.report(self, "worker")
        self.assertEqual(self._claim(), [], "one request, one command")

    def test_a_stop_claimed_beside_it_is_handed_out_and_the_compaction_dropped(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        self._q("INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, status,"
                " requested_by, requested_at) VALUES ('stop-1', 'term_1', ?, 'bridge-current', 'stop', 'pending',"
                " 'dashboard', '2999-01-01T00:00:00Z')", (routes.ENV,), write=True)
        env_records.report(self, "worker", state="stopped")
        response = self.client.post("/api/v1/terminals/controls/claim",
                                    json={"environmentId": routes.ENV, "bridgeId": "bridge-current", "waitMs": 0})
        self.assertEqual([c["action"] for c in response.json()["controls"]], ["stop"])
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._notices(), [("Compaction request dropped", 0)])

    def test_a_delayed_ask_from_a_replaced_session_retires_nothing(self):
        """The successor asked first. The predecessor's ask, resolved against its old console before the restart,
        arrives late: it is refused, and the successor's request stands."""
        self._replace_console()
        self.assertTrue(self._ask().json()["deferred"])
        old_console = self._q("SELECT * FROM terminal_sessions WHERE id = 'term_1'", one=True)

        async def stale_console(*_a, **_k):
            return old_console

        with patch.object(compaction_route, "_resolve_live_console_terminal", stale_console):
            late = self._ask().json()
        self.assertEqual((late["ok"], late["refused"]), (False, "not-the-live-session"), late)
        self.assertEqual(self._rows(), [("deferred", "")])
        self.assertEqual(self._request()["terminalId"], "term_2")

    def test_two_asks_at_once_admit_one_request(self):
        """Each ask stops after reading that nothing is waiting, until the other has read it too or a second passed.
        Admission holds the write lock across read and insert, so the second reads the first's request."""
        barrier = threading.Barrier(2, timeout=1)
        original = deferred_compaction._ACTIVE
        real_execute = aiosqlite.Connection.execute

        class Paused:
            def __init__(self, cursor):
                self.cursor = cursor

            async def fetchone(self):
                row = await self.cursor.fetchone()
                try:
                    await asyncio.to_thread(barrier.wait)
                except threading.BrokenBarrierError:
                    pass
                return row

        async def execute(db, sql, *args):
            cursor = await real_execute(db, sql, *args)
            return Paused(cursor) if sql == original else cursor

        with patch.object(aiosqlite.Connection, "execute", execute), \
                concurrent.futures.ThreadPoolExecutor(2) as pool:
            responses = [future.result() for future in [pool.submit(self._ask), pool.submit(self._ask)]]
        self.assertEqual([r.status_code for r in responses], [200, 200], [r.text for r in responses])
        self.assertEqual(sorted(r.json()["duplicate"] for r in responses), [False, True])
        self.assertEqual(self._rows(), [("deferred", "")])

    def test_a_successor_asking_before_any_publication_gets_its_own_request(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._replace_console()
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["duplicate"]), (True, True, False), data)
        self.assertEqual(data["request"]["terminalId"], "term_2")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED), ("deferred", "")])
        self.assertEqual(self._notices(), [("Compaction request dropped", 0)], "the predecessor's drop is reported")
        self._report_second_life()
        self.assertEqual((self._controls("term_1"), [r["body"] for r in self._controls("term_2")]), ([], ["/compact\r"]))

    def _report_second_life(self, busy=False):
        env_records.report(self, "worker", records={"worker": env_records.record("worker", busy=busy, lifetime="life-2")})

    def _replace_console(self):
        """The agent restarted: its old console ended and a new one, in a new session, is live."""
        self._q("UPDATE terminal_sessions SET status = 'stopped' WHERE id = 'term_1'", write=True)
        self._q("INSERT INTO agent_sessions (id, agent_id, environment_id, runtime, workspace, mode, owner_mode,"
                " terminal_id, terminal_status, spawn_spec_id, spawn_request_id, status, session_handle, started_at,"
                " last_seen) SELECT 'sess_worker_2', agent_id, environment_id, runtime, workspace, mode, owner_mode,"
                " 'term_2', terminal_status, NULL, NULL, 'running', 'native-handle-2', started_at, last_seen"
                " FROM agent_sessions WHERE id = 'sess_worker'", write=True)
        self._q("INSERT INTO terminal_sessions (id, session_id, agent_id, environment_id, bridge_id, runtime, workspace,"
                " command, output, status, requested_by, created_at, updated_at, stopped_at, error)"
                " SELECT 'term_2', 'sess_worker_2', agent_id, environment_id, bridge_id, runtime, workspace, command, '',"
                " 'attached', requested_by, created_at, updated_at, NULL, '' FROM terminal_sessions WHERE id = 'term_1'",
                write=True)
        self._q("UPDATE agents SET runtime_state = json_set(runtime_state, '$.consoleTerminal.terminalId', 'term_2')"
                " WHERE id = 'worker'", write=True)
