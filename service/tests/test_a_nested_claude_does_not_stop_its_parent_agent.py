"""A `claude` an agent runs from its own shell does not leave that agent stopped (project-s-manager, 2026-09-26).

project-s-manager ran `claude mcp list` and `claude -p` from its Bash tool. Each child inherited the agent's
identity (`AIFY_AGENT_ID`, `CLAUDE_SESSION_ID`), so its aify-comms bridge registered as project-s-manager with
the same session handle and took over by the same-session relaunch rule. Seconds later the child exited,
its bridge reported resident-lost as the current owner, and the service set the agent `stopped` with
`launch_mode='none'`. The real bridge kept beating, was ignored as superseded, and 37 messages over
2.5 hours created no run until the operator had the agent re-register.

Now the loss of a bridge that took over a same-handle session writes `offline`, not a stop, and a beat
from the session's own bridge takes ownership back without touching status. A predecessor killed by a
real relaunch never beats, so nothing is handed back. Every explicit stop stands, whatever route wrote
it, because the reclaim never writes status and heartbeats leave a stopped agent stopped. Driven
through the real endpoints.
"""

from __future__ import annotations

import json
import sqlite3

from service.routers.api_v2 import router  # noqa: F401 — the base builds the app from it
from service.tests._base import FastApiTestCase

AGENT = "nested-parent"
HANDLE = "502989ba-6e2f-4358-95e0-1a4b340c2579"
DASHBOARD_STOP_NOTE = "Resident session stop requested from dashboard; live bridge should terminate the CLI host."


class ANestedClaudeDoesNotStopItsParentAgentTests(FastApiTestCase):
    DB_NAME = "aify-nested-claude.db"

    def _register(self, bridge_id: str, *, handle: str = HANDLE, force: bool = False):
        body = {
            "agentId": AGENT, "role": "manager", "runtime": "claude-code", "sessionMode": "resident",
            "launchMode": "detached", "sessionHandle": handle, "machineId": "win32:test-host",
            "bridgeId": bridge_id, "capabilities": ["resident-run", "resume", "interrupt"],
        }
        if force:
            body["force"] = True
        response = self.client.post("/api/v1/agents", json=body)
        self.assertEqual(response.status_code, 200, response.text)

    def _beat(self, bridge_id: str) -> dict:
        response = self.client.post(f"/api/v1/agents/{AGENT}/heartbeat", json={"bridgeId": bridge_id})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _lost(self, bridge_id: str, reason: str = "Resident *-aify session closed cleanly") -> dict:
        response = self.client.post(
            f"/api/v1/agents/{AGENT}/resident-lost",
            json={"bridgeId": bridge_id, "machineId": "win32:test-host", "reason": reason},
        )
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _fetchone(self, sql: str, params=()):
        db = sqlite3.connect(self._db_path)
        try:
            db.row_factory = sqlite3.Row
            return db.execute(sql, params).fetchone()
        finally:
            db.close()

    def _execute(self, sql: str, params=()) -> None:
        db = sqlite3.connect(self._db_path)
        try:
            db.execute(sql, params)
            db.commit()
        finally:
            db.close()

    def _agent(self):
        return self._fetchone("SELECT status, launch_mode, status_note, runtime_state FROM agents WHERE id = ?", (AGENT,))

    def _owner(self) -> str:
        return json.loads(self._agent()["runtime_state"] or "{}").get("bridgeInstanceId", "")

    def _superseded_by(self, bridge_id: str) -> str:
        return self._fetchone("SELECT superseded_by FROM bridge_instances WHERE id = ?", (bridge_id,))["superseded_by"]

    def _nested_takes_over(self):
        self._register("real-bridge")
        self._register("nested-bridge")
        self.assertEqual(self._superseded_by("real-bridge"), "nested-bridge", "precondition: the same-session takeover ran")

    def _operator_stop(self):
        stopped = self.client.post(f"/api/v1/agents/{AGENT}/control", json={"action": "stop", "from_agent": "dashboard"})
        self.assertEqual(stopped.status_code, 200, stopped.text)

    def _assert_stays_stopped(self):
        """The explicit stop stands after the real bridge beats, whoever owns the session now."""
        self._beat("real-bridge")
        self.assertEqual(self._agent()["status"], "stopped")

    # -- the incident ---------------------------------------------------------------------------------

    def test_the_loss_writes_no_stop_and_the_real_bridges_beat_takes_the_session_back(self):
        self._nested_takes_over()
        self.assertEqual(self._lost("nested-bridge")["transition"], "resident_lost_reclaimable")
        agent = self._agent()
        self.assertNotEqual(agent["status"], "stopped", "the nested bridge's exit must not stop the agent")
        self.assertNotEqual(agent["launch_mode"], "none")
        # A heartbeat with no bridge rewrites `status` to its current value, as every live beat does.
        self.assertEqual(self.client.post(f"/api/v1/agents/{AGENT}/heartbeat", json={}).status_code, 200)
        self.assertNotIn("ignored", self._beat("real-bridge"), "the reclaiming beat is a beat like any other")
        self.assertEqual(self._owner(), "real-bridge")
        self.assertEqual(self._superseded_by("real-bridge"), "")
        self.assertNotIn(self._agent()["status"], ("stopped", "offline"))

    def test_a_long_nested_run_is_reclaimed_after_it_ends_not_during_it(self):
        self._nested_takes_over()
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded", "the nested bridge still owns it")
        self.assertEqual(self._owner(), "nested-bridge")
        self._lost("nested-bridge")
        self._beat("real-bridge")
        self.assertEqual(self._owner(), "real-bridge")

    def test_a_nested_bridge_that_registers_its_own_session_is_refused(self):
        """The bridge of a claude started from an agent's shell registers the session Claude Code gave
        it (`sessionWhenStartedFromAClaudeShell` in the bridge's claude adapter), not the parent's; a
        different handle against a live owner is refused, so it takes nothing over."""
        self._register("real-bridge")
        response = self.client.post("/api/v1/agents", json={
            "agentId": AGENT, "role": "manager", "runtime": "claude-code", "sessionMode": "resident",
            "launchMode": "detached", "sessionHandle": "nested-own-session", "machineId": "win32:test-host",
            "bridgeId": "nested-bridge", "capabilities": ["resident-run", "resume", "interrupt"],
        })
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self._owner(), "real-bridge")
        self.assertEqual(self._superseded_by("real-bridge"), "")

    # -- a refused bridge reports nothing (review of 7f638a65) -------------------------------------------

    def _handle_beat(self, bridge_id, handle: str) -> dict:
        body = {"sessionHandle": handle, "requestedBy": "bridge-heartbeat"}
        if bridge_id is not None:
            body["bridgeId"] = bridge_id
        response = self.client.patch(f"/api/v1/agents/{AGENT}/session-handle", json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _parent_after_refused_nested(self):
        """The parent registered and live; a nested bridge with its own session refused (409)."""
        self._register("real-bridge")
        refused = self.client.post("/api/v1/agents", json={
            "agentId": AGENT, "role": "manager", "runtime": "claude-code", "sessionMode": "resident",
            "launchMode": "detached", "sessionHandle": "nested-own-session", "machineId": "win32:test-host",
            "bridgeId": "nested-bridge", "capabilities": ["resident-run", "resume", "interrupt"],
        })
        self.assertEqual(refused.status_code, 409, refused.text)
        return self._fetchone("SELECT session_handle, last_seen, status_note FROM agents WHERE id = ?", (AGENT,))

    def test_a_refused_bridges_heartbeat_cannot_rebind_the_parents_handle(self):
        """The reviewer's stale-capture case: the refused bridge's heartbeat reports another id."""
        before = self._parent_after_refused_nested()
        self.assertEqual(self._handle_beat("nested-bridge", "stale-captured-id").get("state"), "bridge-not-registered")
        after = self._fetchone("SELECT session_handle, last_seen, status_note FROM agents WHERE id = ?", (AGENT,))
        self.assertEqual(tuple(after), tuple(before), "the parent's handle, last_seen and note are untouched")
        self.assertEqual(after["session_handle"], HANDLE)

    def test_a_refused_bridges_heartbeat_with_the_parents_own_handle_writes_nothing(self):
        before = self._parent_after_refused_nested()
        self._handle_beat("nested-bridge", HANDLE)
        after = self._fetchone("SELECT session_handle, last_seen, status_note FROM agents WHERE id = ?", (AGENT,))
        self.assertEqual(tuple(after), tuple(before))

    def test_a_heartbeat_naming_no_bridge_writes_nothing(self):
        before = self._parent_after_refused_nested()
        self.assertEqual(self._handle_beat(None, "stale-captured-id").get("state"), "bridge-not-registered")
        self.assertEqual(self._fetchone("SELECT session_handle FROM agents WHERE id = ?", (AGENT,))["session_handle"],
                         before["session_handle"])

    def test_a_superseded_bridges_heartbeat_writes_nothing(self):
        self._nested_takes_over()
        self.assertEqual(self._handle_beat("real-bridge", "stale-captured-id").get("state"), "bridge-not-registered")
        self.assertEqual(self._fetchone("SELECT session_handle FROM agents WHERE id = ?", (AGENT,))["session_handle"], HANDLE)

    def test_CONTROL_the_owning_bridges_heartbeat_still_moves_the_handle(self):
        """Without this, a route that ignores every heartbeat would pass the four cases above."""
        self._parent_after_refused_nested()
        answer = self._handle_beat("real-bridge", "after-clear-session")
        self.assertNotEqual(answer.get("state"), "bridge-not-registered", answer)
        stored = self._fetchone("SELECT session_handle, pending_session_id FROM agents WHERE id = ?", (AGENT,))
        self.assertIn("after-clear-session", (stored["session_handle"], stored["pending_session_id"]),
                      "the owner's report is applied or parked for Confirm, never ignored")

    # -- nothing is handed back ----------------------------------------------------------------------

    def test_CONTROL_a_quick_relaunch_whose_session_closes_at_once_hands_nothing_back(self):
        """The predecessor was killed by the relaunch: its last beat is seconds old but it never beats
        again, so ownership stays with the closed session (review of d51472e3)."""
        self._nested_takes_over()
        self._lost("nested-bridge")
        self.assertEqual(self._superseded_by("real-bridge"), "nested-bridge")
        self.assertEqual(self._owner(), "nested-bridge")
        self.assertEqual(self._agent()["status"], "offline")

    def test_CONTROL_a_managed_workers_loss_stays_cold_startable(self):
        """Only a loss that would STOP the agent is replaced. A managed worker's loss rests it `active`
        so the next message cold-starts a session; an offer here would park it `offline`, which
        refuses sends."""
        self._nested_takes_over()
        self._execute("UPDATE agents SET session_mode = 'managed' WHERE id = ?", (AGENT,))
        self.assertEqual(self._lost("nested-bridge")["transition"], "managed_worker_lost_available")
        agent = self._agent()
        self.assertEqual((agent["status"], agent["launch_mode"]), ("active", "detached"))
        self.assertIsNone(self._fetchone("SELECT handback_offer FROM bridge_instances WHERE id = 'real-bridge'")["handback_offer"])

    def test_CONTROL_a_takeover_by_a_different_session_is_not_reclaimed(self):
        self._register("real-bridge")
        self._register("other-session-bridge", handle="another-session", force=True)
        self.assertEqual(self._superseded_by("real-bridge"), "other-session-bridge", "precondition: the forced takeover ran")
        # A resident's loss rests it offline (B2); what this control holds is that nothing hands it back.
        self.assertEqual(self._lost("other-session-bridge")["transition"], "resident_to_offline")
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded")
        self.assertEqual(self._agent()["status"], "offline")

    def test_CONTROL_a_registration_after_the_offer_keeps_the_session(self):
        self._nested_takes_over()
        self._lost("nested-bridge")
        self._register("relaunched-bridge")
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded")
        self.assertEqual(self._owner(), "relaunched-bridge")

    def test_CONTROL_ownership_moved_without_a_registration_keeps_the_new_owner(self):
        self._nested_takes_over()
        self._lost("nested-bridge")
        state = json.loads(self._agent()["runtime_state"])
        self._execute("UPDATE agents SET runtime_state = ? WHERE id = ?", (json.dumps(dict(state, bridgeInstanceId="elsewhere")), AGENT))
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded")
        self.assertEqual(self._owner(), "elsewhere")

    # -- every explicit stop stands, whatever its route ----------------------------------------------

    def test_CONTROL_a_stop_before_the_loss_stays(self):
        """The operator stopped the agent while the nested bridge owned it (review of 17fd7b85)."""
        self._nested_takes_over()
        self._operator_stop()
        self.assertEqual(self._lost("nested-bridge")["transition"], "resident_to_stopped")
        self.assertIsNone(self._fetchone("SELECT handback_offer FROM bridge_instances WHERE id = 'real-bridge'")["handback_offer"])
        self._assert_stays_stopped()
        self.assertEqual(self._agent()["launch_mode"], "none")

    def test_CONTROL_an_agent_stop_after_the_loss_stays(self):
        self._nested_takes_over()
        self._lost("nested-bridge")
        self._operator_stop()
        self._assert_stays_stopped()
        self.assertEqual(self._agent()["launch_mode"], "none")

    def test_CONTROL_a_session_stop_after_the_loss_stays(self):
        """The dashboard's Session Stop is a second stop route (review of 486c8262)."""
        self._execute(
            "INSERT INTO environments(id, machine_id, bridge_id, registered_at, last_seen) VALUES (?,?,?,?,?)",
            ("env-test", "win32:test-host", "env-bridge", "2026-09-26T00:00:00Z", "2099-01-01T00:00:00Z"),
        )
        self._nested_takes_over()
        session = self._fetchone("SELECT id FROM agent_sessions WHERE agent_id = ?", (AGENT,))
        self.assertIsNotNone(session, "precondition: registration created a resident session")
        self._lost("nested-bridge")
        stopped = self.client.post(f"/api/v1/sessions/{session['id']}/control", json={"action": "stop", "from_agent": "dashboard"})
        self.assertEqual(stopped.status_code, 200, stopped.text)
        self._assert_stays_stopped()
        self.assertIn("from dashboard", self._agent()["status_note"])

    def test_CONTROL_a_loss_reason_equal_to_the_dashboard_note_then_a_real_stop_stays(self):
        """The loss's reason is the caller's and can equal the dashboard's note (review of 17fd7b85)."""
        self._nested_takes_over()
        self._lost("nested-bridge", reason=DASHBOARD_STOP_NOTE)
        self._operator_stop()
        self._assert_stays_stopped()

    def test_CONTROL_a_status_patch_after_the_loss_stays(self):
        """A status PATCH writes status and note (review of 5dc23997). Since D12 it cannot write `stopped`, so the
        manual stop is set where the operator's stop sets it."""
        self._nested_takes_over()
        self._lost("nested-bridge")
        self._execute("UPDATE agents SET status = 'stopped', status_note = 'held by the operator' WHERE id = ?", (AGENT,))
        self._assert_stays_stopped()

    def test_CONTROL_a_run_patch_cannot_stop_the_agent_after_the_loss(self):
        """A run PATCH wrote `status` alone (review of 47e71270). Since B2 it cannot write `stopped` at all: the PATCH
        is refused and the row is as the loss left it."""
        self._nested_takes_over()
        self._execute(
            "INSERT INTO dispatch_runs(id, from_agent, target_agent, requested_at, status) VALUES (?,?,?,?,?)",
            ("run-before-loss", "operator", AGENT, "2026-09-26T00:00:00Z", "running"),
        )
        self._lost("nested-bridge")
        before = tuple(self._agent())
        patched = self.client.patch("/api/v1/dispatch/runs/run-before-loss", json={"agentStatus": "stopped"})
        self.assertEqual(patched.status_code, 422, patched.text)
        self.assertEqual(tuple(self._agent()), before)
        self.assertNotEqual(self._agent()["status"], "stopped")

    # -- overlapping nested runs, and a nested bridge that dies without a word (external review, 2026-09-29) --

    def _two_nested_take_over(self):
        """real <- nested-1 <- nested-2: each same-session registration supersedes only the current owner."""
        self._register("real-bridge")
        self._register("nested-1")
        self._register("nested-2")
        self.assertEqual(
            (self._superseded_by("real-bridge"), self._superseded_by("nested-1")), ("nested-1", "nested-2"),
            "precondition: two stacked takeovers",
        )

    def test_overlapping_nested_runs_whose_older_exits_first_hand_the_session_back(self):
        """The older child's loss is ignored (it is not the owner), so the newer one's loss used to offer
        the session only to the older, dead one, and the real bridge was refused for good."""
        self._two_nested_take_over()
        self.assertEqual(self._lost("nested-1").get("reason"), "bridge_not_current")
        self._lost("nested-2")
        self.assertNotIn("ignored", self._beat("real-bridge"), "the session's own bridge takes it back")
        self.assertEqual(self._owner(), "real-bridge")
        self.assertNotIn(self._agent()["status"], ("stopped", "offline"))

    def test_CONTROL_overlapping_nested_runs_whose_newer_exits_first_still_unwind_in_order(self):
        self._two_nested_take_over()
        self._lost("nested-2")
        self._beat("nested-1")
        self.assertEqual(self._owner(), "nested-1", "the still-running older child beat first and holds it")
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded", "a live owner keeps it")
        self._lost("nested-1")
        self.assertNotIn("ignored", self._beat("real-bridge"))
        self.assertEqual(self._owner(), "real-bridge")

    def _age(self, bridge_id: str) -> None:
        self._execute("UPDATE bridge_instances SET last_seen = '2026-01-01T00:00:00Z' WHERE id = ?", (bridge_id,))

    def test_a_nested_bridge_that_crashed_gives_the_session_back_once_its_beats_lapse(self):
        """No resident-lost ever arrives; the owner's silence past the resident lease is the release."""
        self._nested_takes_over()
        self._age("nested-bridge")
        self.assertNotIn("ignored", self._beat("real-bridge"))
        self.assertEqual(self._owner(), "real-bridge")
        self.assertNotIn(self._agent()["status"], ("stopped", "offline"))
        self.assertEqual(self._superseded_by("nested-bridge"), "real-bridge", "the silent owner is superseded")
        self.assertEqual(self._beat("nested-bridge").get("reason"), "bridge_superseded", "a revived child owns nothing")

    def test_CONTROL_a_silent_owner_of_a_different_session_is_not_reclaimed(self):
        """A forced takeover by another session is deliberate; its silence hands nothing to the old one."""
        self._register("real-bridge")
        self._register("other-session-bridge", handle="another-session", force=True)
        self._age("other-session-bridge")
        self.assertEqual(self._beat("real-bridge").get("reason"), "bridge_superseded")
        self.assertEqual(self._owner(), "other-session-bridge")
