"""#74: a managed agent asks to compact itself mid-turn, and the command is typed once its turn ends.

Driven through the real routes. The agent's status is what aify-env publishes through `/api/v1/agent-state`
(`env_records.report`), so each transition is the event production sends, not a patched word. The cases:

  deferred, then queued once at the idle prompt; duplicate idle and busy publications add nothing
  a newer turn or a prompt on screen keeps it waiting
  a stop, a replacement or a removal drops it, reports it in the agent's inbox, and types nothing
  another caller mid-turn, a resident, and an unknown or missing caller are refused as before
  a read settles nothing; a publication landing while the request is recorded is not missed
  an immediate compaction at the prompt supersedes the waiting one
  the command goes out as guarded input naming the lifetime that asked, only to a host that declared the guard, and
  the host's report settles it once
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
from unittest.mock import patch

import aiosqlite

from service.api_core import deferred_compaction
from service.routers.agents import compaction as compaction_route
from service.tests import env_records
from service.tests import test_compaction_routes_type_the_command_and_serve_the_brief as routes
from service.tests._base import FastApiTestCase


#: When the consoles started: before every report a test makes, so the lifetime those reports carry is bound to them.
STARTED, STARTED_2 = "2020-01-01T00:00:00Z", "2020-01-02T00:00:00Z"
GUARD = {"version": 1, "agentId": "worker", "lifetime": "worker-life", "require": "idle"}


class AgentCompactsItselfWhenItsTurnEnds(FastApiTestCase):
    _q = routes.CompactionRouteTests._q
    _register = routes.CompactionRouteTests._register
    _seed = routes.CompactionRouteTests._seed
    _controls = routes.CompactionRouteTests._controls

    def setUp(self):
        super().setUp()
        env_records.reset_mirror()
        self._seed("worker")
        self._q("UPDATE terminal_sessions SET created_at = ? WHERE id = 'term_1'", (STARTED,), write=True)
        self.assertEqual(self._claim(), [], "the host declares the guard; nothing waits yet")
        env_records.report(self, "worker", busy=True)
        self.assertEqual(self._status(), "working", "precondition: the agent is mid-turn")

    def _claimed(self, guards=(1,), bridge="bridge-current"):
        body = {"environmentId": routes.ENV, "bridgeId": bridge, "waitMs": 0}
        if guards is not None:
            body["inputGuards"] = list(guards)
        response = self.client.post("/api/v1/terminals/controls/claim", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["controls"]

    def _claim(self, guards=(1,)):
        """What the host is handed, as the text it would write."""
        controls = self._claimed(guards)
        for control in controls:
            if control["action"] == "guarded-input":
                self.assertIsInstance(control["body"], dict, "the host reads the guarded body as an object")
        return [c["body"]["text"] if c["action"] == "guarded-input" else c.get("body") for c in controls]

    def _guarded(self, terminal_id="term_1"):
        rows = self._q("SELECT body, requested_by FROM terminal_controls WHERE terminal_id = ? AND action = ?",
                       (terminal_id, "guarded-input"))
        return [(json.loads(body)["text"], json.loads(body)["guard"], by) for body, by in rows]

    def _report(self, control_id, status, code=None):
        body = {"status": status}
        if status == "refused":
            body["error"] = "the host did not write it"
        if code is not None:
            body["refusal"] = {"code": code}
        return self.client.patch(f"/api/v1/terminals/controls/{control_id}", json=body)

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
        self.assertEqual(self._guarded(), [("/compact\r", GUARD, "worker")])
        self.assertEqual(len(self._controls()), 1, "and nothing as plain input")
        request = self._request()
        self.assertEqual(request["state"], "queued", request)
        env_records.report(self, "worker")  # the same idle, published again
        env_records.report(self, "worker", busy=True)
        env_records.report(self, "worker")
        self.assertEqual(len(self._controls()), 1, "a settled request is typed once")

        self.assertEqual(self._claim(), ["/compact\r"])
        self.assertEqual(self._report(request["controlId"], "completed").status_code, 200)
        self.assertEqual(self._request()["state"], "written", "written, which is not compacted")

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
        self.assertEqual(self._notices(), [("Compaction request settled", 0)])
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
        self.assertEqual(self._notices(), [("Compaction request settled", 0)])

    def test_CONTROL_the_replacement_can_ask_for_itself(self):
        self._replace_console()
        self._report_second_life(busy=True)
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual((self._request()["terminalId"], self._request()["lifetime"]), ("term_2", "life-2"))
        self._report_second_life()
        self.assertEqual([(text, guard["lifetime"]) for text, guard, _ in self._guarded("term_2")],
                         [("/compact\r", "life-2")])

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

    def _stop(self, control_id, terminal_id="term_1", status="pending"):
        self._q("INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, status,"
                " requested_by, requested_at) VALUES (?, ?, ?, 'bridge-current', 'stop', ?, 'dashboard',"
                " '2999-01-01T00:00:00Z')", (control_id, terminal_id, routes.ENV, status), write=True)

    def test_a_stop_for_its_console_wins_before_the_status_changes(self):
        """The agent still reads online. A stop asked for the same console, pending in this claim's page or already
        claimed outside it, drops the compaction; only the pending stop is handed out."""
        for stop_status, handed in (("pending", ["stop"]), ("claimed", [])):
            with self.subTest(stop=stop_status):
                self._q("DELETE FROM terminal_controls", write=True)
                self._q("DELETE FROM native_compact_requests", write=True)
                env_records.report(self, "worker", busy=True)
                self.assertTrue(self._ask().json()["deferred"])
                env_records.report(self, "worker")
                self.assertEqual(self._request()["state"], "queued", "precondition: queued at the idle prompt")
                self._stop(f"stop-{stop_status}", status=stop_status)
                self.assertEqual(self._status(), "online", "precondition: the word has not changed")
                self.assertEqual([c["action"] for c in self._claimed()], handed)
                self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
                self.assertEqual(self._guarded(), [], "the withdrawn command is gone")

    def test_a_stop_asked_while_it_waits_drops_it_at_the_next_publication(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._stop("stop-1")
        env_records.report(self, "worker")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._guarded(), [])

    def test_CONTROL_a_stop_for_another_console_drops_nothing(self):
        self._seed("other", terminal_id="term_9")
        self._stop("stop-9", terminal_id="term_9")
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        self.assertEqual(sorted(c["action"] for c in self._claimed()), ["guarded-input", "stop"])
        self.assertEqual(self._rows(), [("queued", "")])

    def test_a_delayed_ask_from_a_replaced_session_retires_nothing(self):
        """The successor asked first. The predecessor's ask, resolved against its old console before the restart,
        arrives late: it is refused, and the successor's request stands."""
        self._replace_console()
        self._report_second_life(busy=True)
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

    def test_a_successor_retires_a_predecessor_still_queued_on_the_old_console(self):
        """The predecessor's command was queued and never handed out when the console was replaced; a queued request is
        not settled by a publication, so the successor's ask is what retires it."""
        self._queued()
        self._replace_console()
        self._report_second_life(busy=True)
        data = self._ask().json()
        self.assertEqual((data["ok"], data["duplicate"], data["request"]["terminalId"]), (True, False, "term_2"), data)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED), ("deferred", "")])
        self.assertEqual(self._guarded("term_1"), [], "its pending control is withdrawn")

    def test_a_successor_asking_before_its_lifetime_is_published_is_refused_until_it_is(self):
        """Every report so far was applied before the new console started, so the lifetime they carry may be the
        replaced process's: the successor's ask names none, and is refused rather than bound to it."""
        self.assertTrue(self._ask().json()["deferred"])
        self._replace_console(created_at="2999-01-01T00:00:00Z")
        early = self._ask().json()
        self.assertEqual((early["ok"], early["refused"]), (False, "no-lifetime"), early)
        self.assertEqual(self._rows(), [("deferred", "")], "a refused ask retires nothing")
        self._q("UPDATE terminal_sessions SET created_at = ? WHERE id = 'term_2'", (STARTED_2,), write=True)
        self._report_second_life(busy=True)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED)])
        self.assertEqual(self._notices(), [("Compaction request settled", 0)], "the predecessor's drop is reported")
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["request"]["lifetime"]), (True, True, "life-2"), data)
        self._report_second_life()
        self.assertEqual((self._controls("term_1"), [t for t, _g, _b in self._guarded("term_2")]), ([], ["/compact\r"]))

    # ── guarded input: which hosts get it, and what their reports settle ─────────────────────────────────────

    def _queued(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        request = self._request()
        self.assertEqual(request["state"], "queued", request)
        return request["controlId"]

    def test_a_host_that_never_declared_the_guard_gets_nothing_and_its_agents_are_refused(self):
        """Mixed versions: an aify-env from before the guard claims without `inputGuards`. It is never handed the
        compaction, as guarded or as plain input, and the waiting request is dropped rather than left to strand."""
        control_id = self._queued()
        self._register("manager")
        self.client.post("/api/v1/agents/worker/console/input", json={"text": "x", "from": "manager"})
        self.assertEqual(self._claim(guards=None), ["x\r"], "ordinary controls still reach an old host")
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        self.assertIsNone(self._q("SELECT id FROM terminal_controls WHERE id = ?", (control_id,), one=True),
                          "the pending guarded control is withdrawn, not left for the next claim")
        env_records.report(self, "worker", busy=True)
        refused = self._ask().json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "host-cannot-guard"), refused)
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")], "a refused ask records nothing")
        for guards in ((), (2,)):
            with self.subTest(declared=guards):
                self._claim(guards=guards)
                self.assertEqual(self._ask().json()["refused"], "host-cannot-guard")
        self._claim()
        self.assertTrue(self._ask().json()["deferred"], "once its host declares the guard, the agent can ask")

    def test_a_host_that_stops_declaring_it_drops_a_deferred_request_too(self):
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual(self._claim(guards=None), [])
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        env_records.report(self, "worker")
        self.assertEqual(self._guarded(), [])

    def test_only_the_exact_integer_version_declares_the_guard(self):
        control_id = self._queued()
        for shape in ([True], ["1"], [1.0], [1.5], "1", 1):
            with self.subTest(declared=shape):
                response = self.client.post("/api/v1/terminals/controls/claim", json={
                    "environmentId": routes.ENV, "bridgeId": "bridge-current", "waitMs": 0, "inputGuards": shape})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "pending", "a malformed declaration is handed nothing")
        self.assertEqual(self._rows(), [("queued", "")])
        self.assertEqual(self._claim(), ["/compact\r"])

    def test_CONTROL_another_bridges_declaration_is_not_this_hosts(self):
        self._claimed(guards=None, bridge="bridge-other")
        self.assertTrue(self._ask().json()["deferred"], "another bridge's silence does not undo this one's")
        self._claimed(guards=None)
        self._claimed(bridge="bridge-other")
        self.assertEqual(self._ask().json()["refused"], "host-cannot-guard")

    def test_a_guarded_control_is_never_handed_to_a_claim_that_did_not_declare_it(self):
        """Whoever queued it: one no request owns is still not ordinary input to an old host."""
        self._q("INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, body, status,"
                " requested_by, requested_at) VALUES ('g-1', 'term_1', ?, 'bridge-current', 'guarded-input', '{}',"
                " 'pending', 'worker', '2020-01-01T00:00:00Z')", (routes.ENV,), write=True)
        self.assertEqual(self._claimed(guards=None), [])
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = 'g-1'", one=True)[0], "pending")
        self.assertEqual([c["id"] for c in self._claimed()], ["g-1"])

    def test_a_declaration_from_the_machines_previous_owner_does_not_count(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._q("UPDATE environments SET machine_id = 'linux:other-host' WHERE id = ?", (routes.ENV,), write=True)
        env_records.report(self, "worker")
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        self.assertEqual(self._guarded(), [])

    def test_a_completed_report_says_written_once(self):
        control_id = self._queued()
        self.assertEqual(self._claim(), ["/compact\r"])
        self.assertEqual(self._report(control_id, "completed").status_code, 200)
        self.assertEqual(self._rows(), [("written", "")])
        for status, code in (("completed", None), ("refused", "not-idle"), ("failed", None)):
            with self.subTest(again=status):
                self.assertEqual(self._report(control_id, status, code).status_code, 409)
        self.assertEqual(self._rows(), [("written", "")], "a second report changes nothing")
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "completed")

    def test_CONTROL_a_report_for_a_control_never_handed_out_writes_nothing(self):
        control_id = self._queued()
        self.assertEqual(self._report(control_id, "completed").status_code, 409)
        self.assertEqual(self._rows(), [("queued", "")])

    def test_not_idle_waits_for_a_change_and_does_not_spin_on_the_same_state(self):
        control_id = self._queued()
        self._claim()
        self.assertEqual(self._report(control_id, "refused", "not-idle").status_code, 200)
        request = self._request()
        self.assertEqual((request["state"], request["controlId"]), ("deferred", ""), request)
        env_records.report(self, "worker")  # the same idle state, published again
        self.assertEqual(self._claim(), [], "the state the host refused is not tried again")
        self.assertEqual(len(self._guarded()), 1)
        env_records.report(self, "worker", busy=True)
        env_records.report(self, "worker")
        second = self._request()["controlId"]
        self.assertNotEqual(second, control_id)
        self.assertEqual(self._claim(), ["/compact\r"], "a new idle prompt is tried once more")
        stale = self._report(control_id, "refused", "not-idle")
        self.assertEqual(stale.status_code, 409, "the first control's report came already")
        self.assertEqual(self._request()["state"], "queued", "a stale report does not move the newer control")

    def _frame(self, terminal_id="term_1", **activity):
        response = self.client.post(f"/api/v1/terminals/{terminal_id}/output",
                                    json={"bridgeId": "bridge-current", "output": "", "activity": activity})
        self.assertEqual(response.status_code, 200, response.text)

    def test_the_hosts_ready_flip_re_offers_a_refused_write_once_and_moves_no_status(self):
        """The word can stay idle while the host's prompt evidence goes away and comes back (a transcript viewer). Its
        one `inputReady: true` frame is the change a not-idle refusal waits for."""
        control_id = self._queued()
        self._claim()
        self._report(control_id, "refused", "not-idle")
        env_records.report(self, "worker")
        self.assertEqual(self._claim(), [], "precondition: the same idle state is not tried again")
        self._seed("other", terminal_id="term_9")
        self._frame(state="idle", inputReady=False)
        self._frame("term_9", inputReady=True)
        self.assertEqual((self._request()["state"], self._claim()), ("deferred", []), "not ready, or another console")
        self._frame(state="idle", inputReady=True)
        self.assertEqual(self._claim(), ["/compact\r"], "the flip re-offers it")
        self._frame(state="idle", inputReady=True)
        self.assertEqual((len(self._guarded()), self._status()), (2, "online"), "once, and the word does not move")

    def test_a_not_idle_report_after_the_agent_asked_again_leaves_the_newer_request(self):
        control_id = self._queued()
        self._claim()
        env_records.report(self, "worker", busy=True)
        self.assertTrue(self._ask().json()["deferred"], "the handed-out control is not waiting, so this is new")
        self.assertEqual(self._report(control_id, "refused", "not-idle").status_code, 200)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.SUPERSEDED), ("deferred", "")])
        env_records.report(self, "worker")
        self.assertEqual(self._claim(), ["/compact\r"], "the newer request is typed once")

    def test_proven_refusals_drop_it_and_say_nothing_was_typed(self):
        for code, reason in (("lifetime-ended", "stopped"), ("guard-invalid", "guard-invalid"),
                             ("write-refused", "write-refused")):
            with self.subTest(code=code):
                self._q("DELETE FROM native_compact_requests", write=True)
                self._q("DELETE FROM messages WHERE to_agent = 'worker'", write=True)
                env_records.report(self, "worker", busy=True)
                control_id = self._queued()
                self._claim()
                self.assertEqual(self._report(control_id, "refused", code).status_code, 200)
                self.assertEqual(self._rows(), [("dropped", reason)])
                body = self._q("SELECT body FROM messages WHERE to_agent = 'worker'", one=True)[0]
                self.assertIn("Nothing was typed", body)
                env_records.report(self, "worker", busy=True)
                env_records.report(self, "worker")
                self.assertEqual(self._claim(), [], "a dropped request is not typed later")

    def test_an_unproven_outcome_is_unknown_and_never_typed_again(self):
        """A thrown write, a refusal with no code the guard defines, or one with none at all: the host cannot say it
        was not written, so it is neither re-deferred nor reported as untyped."""
        for status, code in (("failed", None), ("refused", None), ("refused", "busy-ish")):
            with self.subTest(status=status, code=code):
                self._q("DELETE FROM native_compact_requests", write=True)
                self._q("DELETE FROM messages WHERE to_agent = 'worker'", write=True)
                self._q("UPDATE terminal_sessions SET status = 'attached' WHERE id = 'term_1'", write=True)
                env_records.report(self, "worker", busy=True)
                control_id = self._queued()
                self._claim()
                self.assertEqual(self._report(control_id, status, code).status_code, 200)
                self.assertEqual(self._rows(), [("unknown", "unknown")])
                body = self._q("SELECT body FROM messages WHERE to_agent = 'worker'", one=True)[0]
                self.assertIn("unknown", body)
                self.assertNotIn("Nothing was typed", body)
                env_records.report(self, "worker", busy=True)
                env_records.report(self, "worker")
                self.assertEqual(self._claim(), [], "an unknown write is never replayed")

    def test_the_lifetime_is_the_one_that_asked_never_a_later_one(self):
        """The process behind the same console was replaced (a new lifetime, published idle). The request names the
        lifetime that asked, so it is dropped, not typed into the new process."""
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual(self._request()["lifetime"], "worker-life")
        env_records.report(self, "worker", records={"worker": env_records.record("worker", lifetime="life-2")})
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._guarded(), [])

    def test_no_published_lifetime_refuses_the_ask(self):
        unnamed = {**env_records.record("worker", busy=True), "lifetime": None}
        env_records.report(self, "worker", records={"worker": unnamed})
        self.assertEqual(self._status(), "working", "precondition: still mid-turn")
        refused = self._ask().json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "no-lifetime"), refused)
        self.assertEqual(self._rows(), [])

    def _report_second_life(self, busy=False):
        env_records.report(self, "worker", records={"worker": env_records.record("worker", busy=busy, lifetime="life-2")})

    def _replace_console(self, created_at=STARTED_2):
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
                " 'attached', requested_by, ?, updated_at, NULL, '' FROM terminal_sessions WHERE id = 'term_1'",
                (created_at,), write=True)
        self._q("UPDATE agents SET runtime_state = json_set(runtime_state, '$.consoleTerminal.terminalId', 'term_2')"
                " WHERE id = 'worker'", write=True)
