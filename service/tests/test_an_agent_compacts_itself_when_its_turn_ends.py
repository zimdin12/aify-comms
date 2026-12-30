"""#74, #152: a managed agent is asked to compact mid-turn, by itself or by another, and it is typed once its turn ends.

Driven through the real routes, from a real lifecycle launch: the host defines the agent, claims its start, launches it
and posts the attach receipt that binds the console to its lifetime. The agent's status is what aify-env publishes
through `/api/v1/agent-state` (`env_records.report`), and the host's half is its terminal-control claim (declaring the
guard and the runtimes it covers), its report on the guarded control, and its ready frames. The cases:

  deferred, then queued once at the idle prompt; duplicate idle and busy publications add nothing
  a newer turn or a prompt on screen keeps it waiting
  a stop, a replacement or a removal drops it, reports it in the agent's inbox, and types nothing
  another caller's request waits the same way, and whoever asked is told when it is dropped
  a prompt on screen for another caller, a resident, and an unknown or missing caller are refused as before
  a read settles nothing; a publication landing while the request is recorded is not missed
  an immediate compaction at the prompt supersedes the waiting one
  the command goes out as guarded input naming the lifetime its receipt bound, only to a host that declared the guard
  for its runtime; the host's report settles it once, and a not-idle refusal waits for a later ready edge
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import threading
from types import SimpleNamespace
from unittest.mock import patch

import aiosqlite

from service.api_core import agent_state_mirror as state_mirror
from service.api_core import deferred_compaction
from service.routers.agents import compaction as compaction_route
from service.tests import env_records
from service.tests import test_compaction_routes_type_the_command_and_serve_the_brief as routes
from service.tests._base import FastApiTestCase
from service.tests.test_agent_definition_push import A, snapshot_digest, valid

ENV, BRIDGE = A["env"], A["bridge"]
HOST = {"bridgeId": BRIDGE, "machineId": A["machine"]}
LIFECYCLE = f"/api/v1/environments/{ENV}/lifecycle-requests"
GUARD = {"version": 1, "agentId": "worker", "lifetime": "worker-life", "require": "idle"}
#: Every agent the host defines; a push is its whole snapshot.
DEFINED = {"worker": "claude", "other": "claude", "cx": "codex"}


class AgentCompactsItselfWhenItsTurnEnds(FastApiTestCase):
    _q = routes.CompactionRouteTests._q
    _register = routes.CompactionRouteTests._register

    def setUp(self):
        super().setUp()
        env_records.reset_mirror()
        self.client.post("/api/v1/environments/heartbeat", json={
            "id": ENV, "machineId": A["machine"], "os": "linux", "kind": "linux", "bridgeId": BRIDGE,
            "cwdRoots": ["/work"], "metadata": {"terminal": True, "pty": True},
            "runtimes": [{"runtime": r, "available": True, "modes": ["managed-warm"]} for r in ("claude-code", "codex")],
        }).raise_for_status()
        self._push(DEFINED)
        self.assertEqual(self._claim(), [], "the host declares the guard; nothing waits yet")
        self.term, self.life = self._launch("worker", "worker-life"), "worker-life"
        env_records.report(self, "worker", busy=True)
        self.assertEqual(self._status(), "working", "precondition: the agent is mid-turn")

    # ── the host ─────────────────────────────────────────────────────────────────────────────────────────

    def _push(self, defined, revision=1):
        entries = [valid(agent_id, harness=harness, workspace="/work") for agent_id, harness in defined.items()]
        self.client.put(f"/api/v1/environments/{ENV}/agent-definitions", json={
            **HOST, "storeId": "s1", "revision": revision, "snapshotDigest": snapshot_digest(entries),
            "entries": entries}).raise_for_status()

    def _launch(self, agent_id, lifetime, *, action="start", expected=None, before_attach=None):
        """The host starts `agent_id` through the lifecycle queue and attaches it, receipt and result included. Returns
        the console it launched."""
        request_id = f"{agent_id}-{lifetime}"
        queued = self.client.post(f"/api/v1/agents/{agent_id}/lifecycle-requests", json={
            "requestId": request_id, "action": action, "requestedBy": "dashboard", "expectedLifetime": expected})
        self.assertEqual(queued.status_code, 200, queued.text)
        claimed = self.client.post(f"{LIFECYCLE}/claim", json=HOST)
        self.assertIn(request_id, [r["id"] for r in claimed.json()["requests"]], claimed.text)
        launch = self.client.post(f"{LIFECYCLE}/{request_id}/launch", json=HOST)
        self.assertEqual(launch.status_code, 200, launch.text)
        terminal_id = launch.json()["launch"]["terminalId"]
        if before_attach:
            before_attach()
        attached = self.client.post(f"{LIFECYCLE}/{request_id}/attachment", json={
            **HOST, "terminalId": terminal_id, "handle": f"h-{lifetime}", "processId": 4242, "lifetime": lifetime})
        self.assertEqual(attached.status_code, 200, attached.text)
        done = self.client.post(f"{LIFECYCLE}/{request_id}/result", json={
            **HOST, "status": "done", "outcome": "", "resultLifetime": lifetime, "finishedAt": "2026-12-20T00:00:00Z"})
        self.assertEqual(done.status_code, 200, done.text)
        return terminal_id

    def _restart(self, lifetime="life-2", busy=False, publish=True):
        """The host restarts the agent: a new console with its own receipt, the old one reported stopped."""
        old = self.term
        self.term = self._launch("worker", lifetime, action="restart", expected=self.life,
                                 before_attach=lambda: self._end_console(old))
        self.life = lifetime
        if publish:
            self._report_life(lifetime, busy=busy)
        return old

    def _end_console(self, terminal_id):
        response = self.client.post(f"/api/v1/terminals/{terminal_id}/output", json={"bridgeId": BRIDGE,
                                                                                    "status": "stopped"})
        self.assertEqual(response.status_code, 200, response.text)

    def _report_life(self, lifetime, busy=False, agent_id="worker"):
        env_records.report(self, agent_id, records={agent_id: env_records.record(agent_id, busy=busy, lifetime=lifetime)})

    def _claimed(self, guards=(1,), runtimes=("claude-code",), bridge=BRIDGE):
        body = {"environmentId": ENV, "bridgeId": bridge, "waitMs": 0}
        if guards is not None:
            body["inputGuards"] = list(guards)
        if runtimes is not None:
            body["guardedRuntimes"] = list(runtimes)
        response = self.client.post("/api/v1/terminals/controls/claim", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["controls"]

    def _claim(self, guards=(1,), runtimes=("claude-code",)):
        """What the host is handed, as the text it would write."""
        controls = self._claimed(guards, runtimes)
        for control in controls:
            if control["action"] == "guarded-input":
                self.assertIsInstance(control["body"], dict, "the host reads the guarded body as an object")
        return [c["body"]["text"] if c["action"] == "guarded-input" else c.get("body") for c in controls]

    def _report(self, control_id, status, code=None, *, lifetime="worker-life", edge=0):
        body = {"status": status}
        if status == "refused":
            body["error"] = "the host did not write it"
        if code is not None:
            body["refusal"] = {"code": code, **({"lifetime": lifetime, "readyEdge": edge} if code == "not-idle" else {})}
        if status == "completed":
            body["terminalStatus"] = "attached"
        return self.client.patch(f"/api/v1/terminals/controls/{control_id}", json=body)

    def _frame(self, edge, lifetime="worker-life", terminal_id=None, **activity):
        activity = {"state": "idle", "inputReady": True, "lifetime": lifetime, "readyEdge": edge, **activity}
        response = self.client.post(f"/api/v1/terminals/{terminal_id or self.term}/output",
                                    json={"bridgeId": BRIDGE, "output": "", "activity": activity})
        self.assertEqual(response.status_code, 200, response.text)

    # ── reads ────────────────────────────────────────────────────────────────────────────────────────────

    def _status(self, agent_id="worker"):
        return self.client.get(f"/api/v1/agents/{agent_id}").json()["agent"]["status"]

    def _ask(self, caller="worker", agent_id="worker"):
        body = {} if caller is None else {"from": caller}
        return self.client.post(f"/api/v1/agents/{agent_id}/compact/native", json=body)

    def _request(self, agent_id="worker"):
        return self.client.get(f"/api/v1/agents/{agent_id}/compact/native").json()["request"]

    def _rows(self):
        return [tuple(r) for r in self._q("SELECT state, reason FROM native_compact_requests ORDER BY requested_at, rowid")]

    def _controls(self, terminal_id=None):
        return self._q("SELECT action, body, requested_by FROM terminal_controls WHERE terminal_id = ?",
                       (terminal_id or self.term,))

    def _guarded(self, terminal_id=None):
        rows = self._q("SELECT body, requested_by FROM terminal_controls WHERE terminal_id = ? AND action = ?",
                       (terminal_id or self.term, "guarded-input"))
        return [(json.loads(body)["text"], json.loads(body)["guard"], by) for body, by in rows]

    def _notices(self):
        return [tuple(r) for r in self._q(
            "SELECT subject, dispatch_requested FROM messages WHERE to_agent = 'worker' AND from_agent != 'worker'")]

    def _runs(self):
        return self._q("SELECT id FROM dispatch_runs WHERE target_agent = 'worker'")

    def _queued(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._report_life(self.life)
        request = self._request()
        self.assertEqual(request["state"], "queued", request)
        return request["controlId"]

    # ── deferral ─────────────────────────────────────────────────────────────────────────────────────────

    def test_deferred_mid_turn_then_typed_once_at_the_idle_prompt(self):
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["duplicate"]), (True, True, False), data)
        self.assertEqual(self._controls(), [], "nothing may be typed while the turn is open")
        self.assertEqual((self._request()["state"], self._request()["lifetime"]), ("deferred", "worker-life"))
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

    def _plain_input(self):
        return self._q("SELECT id FROM terminal_controls WHERE action = 'input'")

    def test_an_agent_asking_at_rest_still_goes_through_the_guard(self):
        """Its published idle may lag its real turn, so an agent's own ask at rest is never typed as plain input: a host
        that declared the guard gets it guarded, once, with no further state change; one that did not gets nothing."""
        for guards, runtimes in (((1,), ("claude-code",)), (None, None)):
            with self.subTest(declared=guards is not None):
                self._q("DELETE FROM terminal_controls", write=True)
                self._q("DELETE FROM native_compact_requests", write=True)
                self._report_life(self.life)
                self.assertEqual(self._status(), "online", "precondition: published at rest")
                self.assertEqual(self._claimed(guards, runtimes), [], "precondition: nothing waits")
                data = self._ask().json()
                handed = self._claimed(guards, runtimes)
                if guards:
                    self.assertEqual((data["ok"], data["deferred"], data["request"]["state"]), (True, False, "queued"),
                                     data)
                    self.assertEqual([(c["action"], c["body"]["guard"]) for c in handed], [("guarded-input", GUARD)])
                    self.assertEqual(self._rows(), [("queued", "")])
                else:
                    self.assertEqual((data["ok"], data["refused"]), (False, "host-cannot-guard"), data)
                    self.assertEqual((handed, self._rows()), ([], []))
                self.assertEqual(self._plain_input(), [], "never as plain input")

    def test_an_agent_asking_at_rest_without_a_receipt_is_refused(self):
        self._report_life(self.life)
        self._q("UPDATE lifecycle_launches SET attachment_json = NULL", write=True)
        data = self._ask().json()
        self.assertEqual((data["ok"], data["refused"]), (False, "no-lifetime"), data)
        self.assertEqual((self._controls(), self._rows()), ([], []))

    def test_an_agent_asking_again_while_its_command_is_pending_or_claimed_is_the_same_request(self):
        self._report_life(self.life)
        first = self._ask().json()
        self.assertEqual(first["request"]["state"], "queued", first)
        again = self._ask().json()
        self.assertEqual((again["duplicate"], again["request"]["requestId"]), (True, first["request"]["requestId"]))
        self.assertEqual(len(self._claimed()), 1)
        claimed = self._ask().json()
        self.assertEqual((claimed["duplicate"], claimed["request"]["requestId"]), (True, first["request"]["requestId"]),
                         "a command its host holds is not typed a second time")
        self.assertEqual((len(self._guarded()), self._rows()), (1, [("queued", "")]))

    def test_a_repeat_read_back_after_the_hosts_report_says_its_settled_state(self):
        """The host reports between the repeat's admission and its read-back. The answer, and both clients' replies,
        say what the request is now: written is not compacted, and unknown is never advised as a retry."""
        from service.sse import compact_tools

        for status, state, says in (("completed", "WRITTEN", "Written is not compacted"),
                                    ("failed", "UNKNOWN", "It is not typed again"), (None, "QUEUED", "as guarded input")):
            with self.subTest(host=status):
                self._q("DELETE FROM native_compact_requests", write=True)
                self._q("DELETE FROM terminal_controls", write=True)
                self._q("UPDATE terminal_sessions SET status = 'attached' WHERE id = ?", (self.term,), write=True)
                env_records.report(self, "worker", busy=True)
                control_id = self._queued()
                self.assertEqual(len(self._claimed()), 1)
                real = deferred_compaction.settle

                async def report_meanwhile(db, agent_id):
                    value = await real(db, agent_id)
                    if status:
                        answer = await asyncio.to_thread(self._report, control_id, status)
                        self.assertEqual(answer.status_code, 200, answer.text)
                    return value

                with patch.object(deferred_compaction, "settle", report_meanwhile):
                    body = self._ask().json()
                self.assertEqual((body["ok"], body["duplicate"], body["request"]["state"].upper()), (True, True, state))

                async def answered(*_a, **_k):
                    return body

                with patch.object(compact_tools, "call", answered):
                    reply = str(asyncio.run(compact_tools._native("worker", "worker", {})))
                self.assertTrue(reply.startswith(state), reply)
                self.assertIn(says, reply)
                self.assertNotIn("ask again", reply.lower())

    def test_CONTROL_another_caller_at_rest_still_types_it_at_once(self):
        self._report_life(self.life)
        self._register("manager")
        data = self._ask(caller="manager").json()
        self.assertEqual((data["ok"], data.get("queued")), (True, True), data)
        self.assertEqual([c[0] for c in self._controls()], ["input"])
        self.assertEqual(self._rows(), [])

    def test_a_receipt_in_the_same_second_as_the_report_binds(self):
        """Time is not identity: a console that started in the second its lifetime was last published is bound by its
        receipt, not refused for the coincidence."""
        applied = max(p.data_applied_at for p in state_mirror.mirror.view().values())
        self._q("UPDATE terminal_sessions SET created_at = ? WHERE id = ?", (applied, self.term), write=True)
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["request"]["lifetime"]), (True, True, "worker-life"), data)

    def test_a_deferred_compaction_can_run_when_the_busy_turn_fails(self):
        self.assertTrue(self._ask().json()['deferred'])
        record = env_records.record('worker', state='blocked', lifetime=self.life)
        record['stateCause'] = 'turn-failed: API error'
        env_records.report(self, 'worker', records={'worker': record})
        self.assertEqual(self._request()['state'], 'queued')
        self.assertEqual(len(self._controls()), 1)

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
        self.client.post(f"/api/v1/terminals/{self.term}/output", json={"bridgeId": BRIDGE, "status": "stopped"})
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._controls(), [])
        self.assertEqual(self._notices(), [("Compaction request settled", 0)])
        self.assertEqual(self._runs(), [], "the notice is stored, never dispatched")

    def test_a_stop_reported_before_the_console_row_ends_drops_it(self):
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._q("SELECT status FROM terminal_sessions WHERE id = ?", (self.term,), one=True)[0],
                         "attached", "precondition: the console row still reads live")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._controls(), [])

    def test_a_replacement_drops_it_and_its_new_console_is_not_typed_into(self):
        self.assertTrue(self._ask().json()["deferred"])
        old = self._restart()
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED)])
        self.assertEqual((self._controls(old), self._controls()), ([], []))
        self.assertEqual(self._notices(), [("Compaction request settled", 0)])

    def test_CONTROL_the_replacement_can_ask_for_itself(self):
        self._restart(busy=True)
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual((self._request()["terminalId"], self._request()["lifetime"]), (self.term, "life-2"))
        self._report_life("life-2")
        self.assertEqual([(text, guard["lifetime"]) for text, guard, _ in self._guarded()], [("/compact\r", "life-2")])

    def test_a_removal_drops_it(self):
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual(self.client.delete("/api/v1/agents/worker").status_code, 200)
        [delete] = [r for r in self.client.get("/api/v1/agents/worker/lifecycle-requests").json()["requests"]
                    if r["action"] == "delete"]
        self.client.post(f"{LIFECYCLE}/claim", json=HOST).raise_for_status()
        self._push({k: v for k, v in DEFINED.items() if k != "worker"}, revision=2)
        removed = self.client.post(f"{LIFECYCLE}/{delete['id']}/result", json={
            **HOST, "status": "done", "outcome": "", "resultLifetime": None, "finishedAt": "2026-12-20T00:00:00Z",
            "resultIncarnation": 1, "resultRevision": 1})
        self.assertEqual(removed.status_code, 200, removed.text)
        self.assertIsNone(self._q("SELECT id FROM agents WHERE id = 'worker'", one=True), "precondition: removed")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REMOVED)])
        self.assertEqual(self._controls(), [])

    def test_other_callers_residents_and_missing_callers_are_refused_as_before(self):
        self._register("manager")
        env_records.report(self, "worker", state="blocked")
        for caller in ("manager", "dashboard"):
            other = self._ask(caller=caller).json()
            self.assertEqual((other["ok"], other["refused"]), (False, "prompt-on-screen"), other)
        env_records.report(self, "worker", busy=True)
        self.assertEqual(self._ask(caller=None).status_code, 400)
        self.assertEqual(self._ask(caller="ghost").status_code, 403)
        self._q("UPDATE agents SET session_mode = 'resident' WHERE id = 'worker'", write=True)
        resident = self._ask().json()
        self.assertEqual((resident["ok"], resident["refused"]), (False, "resident"), resident)
        self.assertEqual((self._rows(), self._controls()), ([], []))

    # ── another caller (#152) ────────────────────────────────────────────────────────────────────────────

    def _told(self, agent_id):
        return [r[0] for r in self._q("SELECT body FROM messages WHERE to_agent = ? AND from_agent = 'aify-comms'"
                                      " ORDER BY rowid", (agent_id,))]

    def test_another_callers_request_waits_for_the_turn_and_is_typed_once(self):
        """The guard names the agent whose prompt the host checks; the audit names who asked. Were the asker in the
        guard, the host would look for the asker at that console and refuse, or check the wrong agent's idleness."""
        self._register("manager")
        for caller in ("manager", "dashboard"):
            with self.subTest(caller=caller):
                self._q("DELETE FROM terminal_controls", write=True)
                self._q("DELETE FROM native_compact_requests", write=True)
                env_records.report(self, "worker", busy=True)
                data = self._ask(caller=caller).json()
                self.assertEqual((data["ok"], data.get("deferred")), (True, True), data)
                self.assertEqual(self._controls(), [], "nothing may be typed while the turn is open")
                again = self._ask(caller=caller).json()
                self.assertEqual((again["deferred"], again["duplicate"]), (True, True), again)
                env_records.report(self, "worker")
                self.assertEqual(self._guarded(), [("/compact\r", GUARD, caller)])
                self.assertEqual(self._claim(), ["/compact\r"])
                self._report(self._request()["controlId"], "completed")
                env_records.report(self, "worker", busy=True)
                env_records.report(self, "worker")
                self.assertEqual((len(self._controls()), self._rows()), (1, [("written", "")]))
        self.assertEqual((self._told("manager"), self._told("worker")), ([], []), "success sends nothing")

    def test_whoever_asked_is_told_of_a_drop_and_the_agent_is_not(self):
        self._register("manager")
        self.assertTrue(self._ask(caller="manager").json()["ok"])
        old = self._restart()
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED)])
        self.assertEqual((self._controls(old), self._controls()), ([], []), "not typed into the new console either")
        [body] = self._told("manager")
        self.assertIn('to compact "worker"', body)
        self.assertIn("Nothing was typed", body)
        self.assertEqual(self._told("worker"), [], "the new session did not ask and has nothing to do")
        self.assertEqual(self._q("SELECT id FROM dispatch_runs WHERE target_agent = 'manager'"), [], "stored, not woken")

    def test_everyone_who_asked_for_one_waiting_compaction_is_told_once(self):
        self._register("manager")
        first = self._ask().json()
        joined = self._ask(caller="manager").json()
        self.assertEqual((joined["duplicate"], joined["request"]["requestId"]), (True, first["request"]["requestId"]))
        self._ask(caller="manager")
        self._end_console(self.term)
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        [mine], [theirs] = self._told("worker"), self._told("manager")
        self.assertIn("to compact this session", mine)
        self.assertIn('to compact "worker"', theirs)

    def test_a_request_recorded_before_askers_were_kept_tells_its_agent(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._q("UPDATE native_compact_requests SET askers = '[]'", write=True)
        self._end_console(self.term)
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(len(self._told("worker")), 1)

    def test_an_asker_that_is_gone_is_not_written_to(self):
        """Its id may be given to a new agent, which would read a notice about something it never asked."""
        self._register("manager")
        self.assertTrue(self._ask(caller="manager").json()["ok"])
        self._q("DELETE FROM agents WHERE id = 'manager'", write=True)
        self._end_console(self.term)
        env_records.report(self, "worker", state="stopped")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual((self._told("manager"), self._told("worker")), ([], []))

    def test_an_asker_whose_request_gives_way_to_a_newer_one_it_did_not_ask_for_is_told(self):
        self._register("manager")
        self.assertTrue(self._ask(caller="manager").json()["ok"])
        self._report_life(self.life)
        control_id = self._request()["controlId"]
        self._claim()
        self._q("INSERT INTO native_compact_requests (id, agent_id, terminal_id, session_id, command, state,"
                " requested_at, lifetime, askers) SELECT 'ncr_newer', agent_id, terminal_id, session_id, command,"
                " 'deferred', '2999-01-01T00:00:00Z', lifetime, '[\"worker\"]' FROM native_compact_requests"
                " WHERE control_id = ?", (control_id,), write=True)
        self.assertEqual(self._report(control_id, "refused", "not-idle", edge=0).status_code, 200)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.SUPERSEDED), ("deferred", "")])
        self.assertEqual((len(self._told("manager")), self._told("worker")), (1, []))

    def test_a_command_its_host_already_holds_is_not_typed_again_for_another_caller(self):
        """The turn ended and the host took the command, but the agent still reads at rest. A second caller, or the
        same one asking again, must join that request: plain input now would compact the agent twice."""
        self._register("manager")
        self._queued()
        self.assertEqual(self._claim(), ["/compact\r"])
        self.assertEqual(self._status(), "online", "precondition: read as at rest")
        data = self._ask(caller="manager").json()
        self.assertEqual((data["ok"], data.get("duplicate"), data.get("request", {}).get("state")),
                         (True, True, "queued"), data)
        self.assertEqual((self._plain_input(), len(self._controls())), ([], 1))

    def test_a_busy_agent_whose_host_cannot_wait_is_refused_with_what_to_do(self):
        """aify-env guards only the runtimes whose prompt it can see. The refusal says to ask again once it is idle,
        and does not send the caller to a mode that ends the session."""
        self._register("manager")
        self.assertEqual(self._claimed(None, None), [], "the host stops declaring its guard")
        data = self._ask(caller="manager").json()
        self.assertEqual((data["ok"], data["refused"]), (False, "host-cannot-guard"), data)
        self.assertIn("ask again once it is idle", data["message"])
        self.assertNotIn("handoff", data["message"])
        self.assertEqual((self._controls(), self._rows()), ([], []))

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
            return SimpleNamespace(status='working', failed_at_rest=False)

        with patch.object(compaction_route, 'view_for', stale):
            data = self._ask().json()
        self.assertEqual((data["deferred"], data["request"]["state"]), (False, "queued"), data)
        self.assertEqual(len(self._controls()), 1)

    def test_an_immediate_compaction_supersedes_the_waiting_one(self):
        self.assertTrue(self._ask().json()["deferred"])

        async def idle(*_a, **_k):
            return SimpleNamespace(status='online', failed_at_rest=False)

        with patch.object(compaction_route, 'view_for', idle):
            self.assertTrue(self._ask(caller="dashboard").json()["ok"])
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.SUPERSEDED)])
        self.assertEqual(self._notices(), [], "superseded is not a failure to report")
        env_records.report(self, "worker")
        self.assertEqual(len(self._controls()), 1, "the agent is compacted once")

    # ── the claim ────────────────────────────────────────────────────────────────────────────────────────

    def test_a_turn_or_dialog_before_the_host_claims_withholds_the_command(self):
        for state in ("working", "blocked"):
            with self.subTest(state=state):
                if state == "blocked":
                    # The first case's command is with the host; the next ask is new only once that one is settled.
                    self._report(self._request()["controlId"], "completed")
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
        audit = self._q("SELECT event_type FROM terminal_events WHERE terminal_id = ?"
                        " AND event_type = 'agent_console_input_withdrawn'", (self.term,))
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

    def _stop(self, control_id, terminal_id=None, status="pending"):
        self._q("INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, status,"
                " requested_by, requested_at) VALUES (?, ?, ?, ?, 'stop', ?, 'dashboard', '2999-01-01T00:00:00Z')",
                (control_id, terminal_id or self.term, ENV, BRIDGE, status), write=True)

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
        other = self._launch("other", "other-life")
        self._stop("stop-9", terminal_id=other)
        self.assertTrue(self._ask().json()["deferred"])
        env_records.report(self, "worker")
        self.assertEqual(sorted(c["action"] for c in self._claimed()), ["guarded-input", "stop"])
        self.assertEqual(self._rows(), [("queued", "")])

    # ── admission ────────────────────────────────────────────────────────────────────────────────────────

    def test_a_delayed_ask_from_a_replaced_session_retires_nothing(self):
        """The successor asked first. The predecessor's ask, resolved against its old console before the restart,
        arrives late: it is refused, and the successor's request stands."""
        old = self._restart(busy=True)
        self.assertTrue(self._ask().json()["deferred"])
        old_console = self._q("SELECT * FROM terminal_sessions WHERE id = ?", (old,), one=True)

        async def stale_console(*_a, **_k):
            return old_console

        with patch.object(compaction_route, "_resolve_live_console_terminal", stale_console):
            late = self._ask().json()
        self.assertEqual((late["ok"], late["refused"]), (False, "not-the-live-session"), late)
        self.assertEqual(self._rows(), [("deferred", "")])
        self.assertEqual(self._request()["terminalId"], self.term)

    def test_two_asks_at_once_admit_one_request(self):
        """Each ask stops after reading that nothing is waiting, until the other has read it too or a second passed.
        Admission holds the write lock across read and insert, so the second reads the first's request."""
        barrier = threading.Barrier(2, timeout=1)
        original = deferred_compaction._ACTIVE_COMPACTION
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

    def test_a_successor_retires_a_predecessor_a_failed_settle_left_waiting(self):
        """The publication that would have dropped the predecessor failed to settle it (logged, left waiting), so the
        successor's ask is what retires it, and it gets its own request."""
        self.assertTrue(self._ask().json()["deferred"])

        async def failing(*_a, **_k):
            raise RuntimeError("settle failed")

        with patch.object(deferred_compaction, "settle_agents", failing):
            old = self._restart(busy=True)
        self.assertEqual(self._rows(), [("deferred", "")], "precondition: the predecessor still waits")
        data = self._ask().json()
        self.assertEqual((data["ok"], data["duplicate"], data["request"]["terminalId"]), (True, False, self.term), data)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED), ("deferred", "")])
        self.assertEqual(self._guarded(old), [])

    def test_a_console_that_ends_settles_its_queued_request(self):
        """Ending a console fails its outstanding controls. A command its host never took was never typed and is
        dropped; one it had claimed may have been, and is unknown. Neither is left queued."""
        for claimed, row in ((False, ("dropped", deferred_compaction.STOPPED)), (True, ("unknown", "unknown"))):
            with self.subTest(claimed=claimed):
                if claimed:
                    self._restart(busy=True)
                    self._q("DELETE FROM native_compact_requests", write=True)
                    self._q("DELETE FROM messages WHERE to_agent = 'worker'", write=True)
                control_id = self._queued()
                if claimed:
                    self.assertEqual([c["id"] for c in self._claimed()], [control_id])
                self._end_console(self.term)
                self.assertEqual(self._rows(), [row])
                body = self._q("SELECT body FROM messages WHERE to_agent = 'worker'", one=True)[0]
                self.assertEqual("Nothing was typed" in body, not claimed, body)

    def test_a_receipt_that_is_not_the_published_lifetime_is_refused(self):
        """The successor's receipt names life-2, but its host still publishes the predecessor's lifetime: the console
        and the running process are not shown to be the same, so nothing is bound or retired."""
        self.assertTrue(self._ask().json()["deferred"])
        self._restart(publish=False)
        early = self._ask().json()
        self.assertEqual((early["ok"], early["refused"]), (False, "no-lifetime"), early)
        self.assertEqual(self._rows(), [("deferred", "")], "a refused ask retires nothing")
        self._report_life("life-2", busy=True)
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.REPLACED)])
        data = self._ask().json()
        self.assertEqual((data["ok"], data["deferred"], data["request"]["lifetime"]), (True, True, "life-2"), data)

    def test_a_console_with_no_attach_receipt_is_refused(self):
        """A console the lifecycle queue did not start (a terminal-control start or an adoption) has no receipt."""
        self._q("UPDATE lifecycle_launches SET attachment_json = NULL", write=True)
        refused = self._ask().json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "no-lifetime"), refused)
        self.assertEqual(self._rows(), [])

    def test_a_receipt_for_another_console_session_or_bridge_does_not_bind(self):
        receipt = json.loads(self._q("SELECT attachment_json FROM lifecycle_launches", one=True)[0])
        for column, value in (("session_id", "another-session"), ("bridge_id", "another-bridge"),
                              ("environment_id", "another-env")):
            with self.subTest(column=column):
                original = self._q(f"SELECT {column} FROM lifecycle_launches", one=True)[0]
                self._q(f"UPDATE lifecycle_launches SET {column} = ?", (value,), write=True)
                self.assertEqual(self._ask().json()["refused"], "no-lifetime")
                self._q(f"UPDATE lifecycle_launches SET {column} = ?", (original,), write=True)
        with self.subTest(receipt="another terminal"):
            self._q("UPDATE lifecycle_launches SET attachment_json = ?",
                    (json.dumps({**receipt, "terminalId": "another-terminal"}),), write=True)
            self.assertEqual(self._ask().json()["refused"], "no-lifetime")
        self.assertEqual(self._rows(), [])

    def test_no_published_lifetime_refuses_the_ask(self):
        unnamed = {**env_records.record("worker", busy=True), "lifetime": None}
        env_records.report(self, "worker", records={"worker": unnamed})
        self.assertEqual(self._status(), "working", "precondition: still mid-turn")
        refused = self._ask().json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "no-lifetime"), refused)
        self.assertEqual(self._rows(), [])

    def test_the_lifetime_is_the_one_that_asked_never_a_later_one(self):
        """The process behind the same console was replaced (a new lifetime, published idle). The request names the
        lifetime its receipt bound, so it is dropped, not typed into the new process."""
        self.assertTrue(self._ask().json()["deferred"])
        self._report_life("life-2")
        self.assertEqual(self._rows(), [("dropped", deferred_compaction.STOPPED)])
        self.assertEqual(self._guarded(), [])

    # ── which hosts get it ───────────────────────────────────────────────────────────────────────────────

    def test_a_host_that_never_declared_the_guard_gets_nothing_and_its_agents_are_refused(self):
        """Mixed versions: an aify-env from before the guard claims without `inputGuards`. It is never handed the
        compaction, as guarded or as plain input, and the waiting request is dropped rather than left to strand."""
        control_id = self._queued()
        self._register("manager")
        self.client.post("/api/v1/agents/worker/console/input", json={"text": "x", "from": "manager"})
        self.assertEqual(self._claim(guards=None, runtimes=None), ["x\r"], "ordinary controls still reach an old host")
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        self.assertIsNone(self._q("SELECT id FROM terminal_controls WHERE id = ?", (control_id,), one=True),
                          "the pending guarded control is withdrawn, not left for the next claim")
        env_records.report(self, "worker", busy=True)
        refused = self._ask().json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "host-cannot-guard"), refused)
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")], "a refused ask records nothing")
        self._claim()
        self.assertTrue(self._ask().json()["deferred"], "once its host declares the guard, the agent can ask")

    def test_a_declaration_must_cover_the_consoles_runtime(self):
        for guards, runtimes in (((1,), None), ((1,), ()), ((1,), ("codex",)), (None, ("claude-code",)),
                                 ((), ("claude-code",))):
            with self.subTest(guards=guards, runtimes=runtimes):
                self._claim(guards=guards, runtimes=runtimes)
                self.assertEqual(self._ask().json()["refused"], "host-cannot-guard")
        self._claim()
        self.assertTrue(self._ask().json()["deferred"])

    def test_a_runtime_its_host_cannot_see_is_refused_and_a_dropped_runtime_drops_its_request(self):
        coder = self._launch("cx", "cx-life")
        self._report_life("cx-life", busy=True, agent_id="cx")
        refused = self._ask(caller="cx", agent_id="cx").json()
        self.assertEqual((refused["ok"], refused["refused"]), (False, "host-cannot-guard"), refused)
        self._claim(runtimes=("claude-code", "codex"))
        self.assertTrue(self._ask(caller="cx", agent_id="cx").json()["deferred"])
        self.assertTrue(self._ask().json()["deferred"])
        self._claim(runtimes=("claude-code",))
        self.assertEqual(tuple(self._q("SELECT state, reason FROM native_compact_requests WHERE terminal_id = ?",
                                       (coder,), one=True)), ("dropped", "host-cannot-guard"))
        self.assertEqual(self._request()["state"], "deferred", "the runtime it still covers keeps waiting")

    def test_only_the_exact_integer_version_declares_the_guard(self):
        control_id = self._queued()
        for shape in ([True], ["1"], [1.0], [1.5], "1", 1):
            with self.subTest(declared=shape):
                response = self.client.post("/api/v1/terminals/controls/claim", json={
                    "environmentId": ENV, "bridgeId": BRIDGE, "waitMs": 0, "inputGuards": shape,
                    "guardedRuntimes": ["claude-code"]})
                self.assertEqual(response.status_code, 422, response.text)
        for runtimes in ([1], "claude-code", [True]):
            with self.subTest(runtimes=runtimes):
                response = self.client.post("/api/v1/terminals/controls/claim", json={
                    "environmentId": ENV, "bridgeId": BRIDGE, "waitMs": 0, "inputGuards": [1],
                    "guardedRuntimes": runtimes})
                self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "pending", "a malformed declaration is handed nothing")
        self.assertEqual(self._rows(), [("queued", "")])
        self.assertEqual(self._claim(), ["/compact\r"])

    def test_a_host_that_stops_declaring_it_drops_a_deferred_request_too(self):
        self.assertTrue(self._ask().json()["deferred"])
        self.assertEqual(self._claim(guards=None, runtimes=None), [])
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        env_records.report(self, "worker")
        self.assertEqual(self._guarded(), [])

    def test_CONTROL_another_bridges_declaration_is_not_this_hosts(self):
        self._claimed(guards=None, runtimes=None, bridge="bridge-other")
        self.assertTrue(self._ask().json()["deferred"], "another bridge's silence does not undo this one's")
        self._claimed(guards=None, runtimes=None)
        self._claimed(bridge="bridge-other")
        self.assertEqual(self._ask().json()["refused"], "host-cannot-guard")

    def test_a_guarded_control_is_never_handed_to_a_claim_that_did_not_declare_it(self):
        """Whoever queued it: one no request owns is still not ordinary input to an old host."""
        self._q("INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, body, status,"
                " requested_by, requested_at) VALUES ('g-1', ?, ?, ?, 'guarded-input', '{}', 'pending', 'worker',"
                " '2020-01-01T00:00:00Z')", (self.term, ENV, BRIDGE), write=True)
        self.assertEqual(self._claimed(guards=None, runtimes=None), [])
        self.assertEqual(self._claimed(runtimes=("codex",)), [])
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = 'g-1'", one=True)[0], "pending")
        self.assertEqual([c["id"] for c in self._claimed()], ["g-1"])

    def test_a_declaration_from_the_machines_previous_owner_does_not_count(self):
        self.assertTrue(self._ask().json()["deferred"])
        self._q("UPDATE environments SET machine_id = 'linux:other-host' WHERE id = ?", (ENV,), write=True)
        env_records.report(self, "worker")
        self.assertEqual(self._rows(), [("dropped", "host-cannot-guard")])
        self.assertEqual(self._guarded(), [])

    # ── the host's report ────────────────────────────────────────────────────────────────────────────────

    def test_a_completed_report_says_written_once(self):
        control_id = self._queued()
        self.assertEqual(self._claim(), ["/compact\r"])
        self.assertEqual(self._report(control_id, "completed").status_code, 200)
        self.assertEqual(self._rows(), [("written", "")])
        for status, code in (("completed", None), ("refused", "not-idle"), ("failed", None)):
            with self.subTest(again=status):
                response = self._report(control_id, status, code)
                self.assertEqual((response.status_code, response.json()["detail"]), (409, self._not_claimed(
                    control_id, "completed")))
        self.assertEqual(self._rows(), [("written", "")], "a second report changes nothing")
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "completed")

    @staticmethod
    def _not_claimed(control_id, status):
        return (f'Terminal control "{control_id}" is {status}'
                ', not claimed; its report is already recorded or it was never handed out')

    def test_CONTROL_a_report_for_a_control_never_handed_out_writes_nothing(self):
        control_id = self._queued()
        response = self._report(control_id, "completed")
        self.assertEqual((response.status_code, response.json()["detail"]),
                         (409, self._not_claimed(control_id, "pending")))
        self.assertEqual(self._rows(), [("queued", "")])
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "pending")

    def test_only_a_refused_report_carries_a_refusal(self):
        """A refusal on a completed or failed report is refused before anything is read or written: the request stays
        queued and the control claimed. The check is on the report's status, whatever the control's action."""
        control_id = self._queued()
        self._claim()
        for status in ("completed", "failed"):
            with self.subTest(status=status):
                response = self._report(control_id, status, "not-idle")
                self.assertEqual((response.status_code, response.json()["detail"]),
                                 (400, f'A "{status}" terminal control report cannot carry a refusal'))
        self.assertEqual(self._rows(), [("queued", "")])
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "claimed")
        self.assertEqual(self._report(control_id, "refused", "write-refused").status_code, 200,
                         "the same refusal on a refused report is accepted")
        self.assertEqual(self._rows(), [("dropped", "write-refused")])

    def test_not_idle_waits_for_a_later_ready_edge_and_a_repeat_re_arms_nothing(self):
        control_id = self._queued()
        self._claim()
        self.assertEqual(self._report(control_id, "refused", "not-idle", edge=1).status_code, 200)
        request = self._request()
        self.assertEqual((request["state"], request["controlId"]), ("deferred", ""), request)
        env_records.report(self, "worker", busy=True)
        env_records.report(self, "worker")
        self.assertEqual(self._claim(), [], "a publication is not the host's readiness")
        self._frame(1)
        self._frame(1, lifetime="another-life")
        self._frame(5, lifetime="another-life")
        self.assertEqual(self._claim(), [], "an edge the refusal already saw, or another lifetime's, re-arms nothing")
        self._frame(2)
        self.assertEqual(self._claim(), ["/compact\r"], "a later edge re-offers it once")
        for repeat in (2, 1):
            self._frame(repeat)
        self.assertEqual((len(self._guarded()), self._status()), (2, "online"), "no repeat, and the word does not move")

    def test_a_ready_edge_and_a_not_idle_refusal_pair_in_either_order(self):
        """The lead's history: the host saw the agent ready (edge 1) after it refused the write (at edge 0), and the
        two reached Comms in either order. Each order offers it once more."""
        for order in ("frame first", "report first"):
            with self.subTest(order=order):
                self._q("DELETE FROM native_compact_requests", write=True)
                self._q("DELETE FROM terminal_controls", write=True)
                env_records.report(self, "worker", busy=True)
                control_id = self._queued()
                self.assertEqual([c["id"] for c in self._claimed()], [control_id])
                if order == "frame first":
                    self._frame(1)
                    self.assertEqual(self._report(control_id, "refused", "not-idle", edge=0).status_code, 200)
                else:
                    self.assertEqual(self._report(control_id, "refused", "not-idle", edge=0).status_code, 200)
                    env_records.report(self, "worker")
                    self.assertEqual(self._claim(), [], "precondition: waiting on the host")
                    self._frame(1)
                self.assertEqual(self._claim(), ["/compact\r"])
                self.assertEqual(len(self._guarded()), 2)

    def test_an_older_frame_arriving_late_does_not_lower_the_edge_seen(self):
        """Edge 2 arrives, then edge 1 late, then a refusal judged at edge 1: the host was ready after it refused (edge 2
        is later), so that readiness is not lost to the reordered older frame."""
        control_id = self._queued()
        self._claim()
        self._frame(2)
        self._frame(1)
        self.assertEqual(self._report(control_id, "refused", "not-idle", edge=1).status_code, 200)
        self.assertEqual(self._claim(), ["/compact\r"])

    def test_CONTROL_a_ready_edge_the_refusal_already_judged_does_not_re_arm(self):
        control_id = self._queued()
        self._claim()
        self._frame(1)
        self.assertEqual(self._report(control_id, "refused", "not-idle", edge=1).status_code, 200)
        self._frame(1)
        self.assertEqual((self._claim(), self._request()["state"]), ([], "deferred"))

    def test_a_malformed_not_idle_refusal_writes_nothing(self):
        control_id = self._queued()
        self._claim()
        malformed = "A not-idle refusal names its lifetime and the readyEdge it judged at, a whole number from 0"
        for refusal, detail in (
                # The model's own 422: a value that is not an integer at all, a list naming readyEdge.
                ({"lifetime": "worker-life", "readyEdge": True}, "readyEdge"),
                ({"lifetime": "worker-life", "readyEdge": "1"}, "readyEdge"),
                ({"lifetime": "worker-life", "readyEdge": 1.5}, "readyEdge"),
                # The route's 422: well typed, but no edge it can judge by.
                ({"lifetime": "worker-life", "readyEdge": -1}, malformed),
                ({"lifetime": "worker-life"}, malformed),
                ({"lifetime": "worker-life", "readyEdge": 2 ** 53}, malformed),
                ({"readyEdge": 0}, malformed),
                ({"lifetime": "", "readyEdge": 0}, malformed)):
            with self.subTest(refusal=refusal):
                body = {"status": "refused", "error": "x", "refusal": {"code": "not-idle", **refusal}}
                response = self.client.patch(f"/api/v1/terminals/controls/{control_id}", json=body)
                self.assertEqual(response.status_code, 422, response.text)
                if detail == malformed:
                    self.assertEqual(response.json()["detail"], malformed)
                else:
                    self.assertEqual([e["loc"][-1] for e in response.json()["detail"]], [detail], response.text)
        response = self._report(control_id, "refused", "not-idle", lifetime="life-2")
        other_lifetime = f'A not-idle refusal of "{control_id}" must name the lifetime it guarded, "worker-life"'
        self.assertEqual((response.status_code, response.json()["detail"]), (422, other_lifetime),
                         "a refusal of another lifetime is not this control's")
        self.assertEqual(self._rows(), [("queued", "")])
        self.assertEqual(self._q("SELECT status FROM terminal_controls WHERE id = ?", (control_id,), one=True)[0],
                         "claimed")

    def test_a_malformed_ready_frame_is_answered_and_re_arms_nothing(self):
        control_id = self._queued()
        self._claim()
        self._report(control_id, "refused", "not-idle", edge=0)
        for edge, extra in ((0, {}), (True, {}), ("1", {}), (1.5, {}), (2 ** 53, {}), (1, {"lifetime": ""}),
                            (1, {"inputReady": "true"})):
            with self.subTest(edge=edge, extra=extra):
                self._frame(edge, **extra)
        self.assertEqual((self._claim(), self._request()["state"]), ([], "deferred"))

    def test_a_not_idle_report_beside_a_newer_waiting_request_leaves_the_newer_one(self):
        """One request per agent waits. A handed-out command refused as not idle while a newer request for the agent
        already waits (one admitted for a console its old control could not be withdrawn from) is superseded by it."""
        control_id = self._queued()
        self._claim()
        self._q("INSERT INTO native_compact_requests (id, agent_id, terminal_id, session_id, command, state,"
                " requested_at, lifetime) SELECT 'ncr_newer', agent_id, terminal_id, session_id, command, 'deferred',"
                " '2999-01-01T00:00:00Z', lifetime FROM native_compact_requests WHERE control_id = ?", (control_id,),
                write=True)
        self.assertEqual(self._report(control_id, "refused", "not-idle", edge=0).status_code, 200)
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
                self._frame(9)
                self.assertEqual(self._claim(), [], "a dropped request is not typed later")

    def test_an_unproven_outcome_is_unknown_and_never_typed_again(self):
        """A thrown write, a refusal with no code the guard defines, or one with none at all: the host cannot say it
        was not written, so it is neither re-deferred nor reported as untyped."""
        for status, code in (("failed", None), ("refused", None), ("refused", "busy-ish")):
            with self.subTest(status=status, code=code):
                self._q("DELETE FROM native_compact_requests", write=True)
                self._q("DELETE FROM messages WHERE to_agent = 'worker'", write=True)
                self._q("UPDATE terminal_sessions SET status = 'attached' WHERE id = ?", (self.term,), write=True)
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
                self._frame(9)
                self.assertEqual(self._claim(), [], "an unknown write is never replayed")
