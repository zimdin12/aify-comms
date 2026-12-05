"""A host can refuse a control without ending the terminal it was aimed at.

WHY `refused` EXISTS. aify-env holds a terminal whose birth is not yet confirmed ready (env #31) and
refuses input or a resize aimed at it rather than reordering them. The control route had two outcomes,
and neither can say that: `completed` claims the control ran, and a `failed` with no terminalStatus
FAILS THE TERMINAL -- closes its runs, stamps it failed, clears its console -- which kills the very
start the refusal protects.

`refused` records the control's outcome and its reason and leaves every terminal column alone. What
makes that hold is the input check, not the status helper: a refused report that carries a
terminalStatus, output, processId or a size is a contradiction and is refused before anything is
written. The failed path is pinned in the same run, so the legacy meaning cannot drift with this one.
"""

from __future__ import annotations

import asyncio

from service.tests._base import FastApiTestCase

BRIDGE = "bridge-refused-probe"
ENVIRONMENT = "linux:test-host:default"


class RefusedControlTests(FastApiTestCase):
    LEGACY_SETTINGS = {"managed_via_wrapper": ["codex", "hermes"]}

    AGENT = "refused-control-agent"
    TERMINAL = "term_refused_probe"
    SESSION = "sess_refused_probe"
    _seq = 0

    def setUp(self) -> None:
        super().setUp()
        heartbeat = self.client.post("/api/v1/environments/heartbeat", json={
            "id": ENVIRONMENT, "machineId": "linux:test-host", "os": "linux", "kind": "linux",
            "bridgeId": BRIDGE, "cwdRoots": ["/workspace"],
            "runtimes": [{"runtime": "claude-code", "modes": ["managed-warm"], "capabilities": {}}],
            "metadata": {},
        })
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)
        registered = self.client.post("/api/v1/agents", json={
            "agentId": self.AGENT, "role": "coder", "runtime": "claude-code",
            "sessionMode": "managed", "machineId": "linux:test-host", "bridgeId": BRIDGE,
        })
        self.assertEqual(registered.status_code, 200, registered.text)
        self._sql(
            "INSERT INTO agent_sessions (id, agent_id, environment_id, runtime, status, owner_mode, "
            "terminal_id, terminal_status, started_at, last_seen, spawn_spec_id, spawn_request_id) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.SESSION, self.AGENT, ENVIRONMENT, "claude-code", "running", "console", self.TERMINAL,
             "starting", "2026-12-05T02:00:00Z", "2026-12-05T02:00:00Z", None, None),
        )
        # A terminal still STARTING: the pending birth a refusal must not disturb.
        self._sql(
            "INSERT INTO terminal_sessions (id, agent_id, session_id, environment_id, runtime, bridge_id, "
            "command, status, output, error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.TERMINAL, self.AGENT, self.SESSION, ENVIRONMENT, "claude-code", BRIDGE,
             "claude-aify --aify-agent x", "starting", "", "", "2026-12-05T02:00:00Z", "2026-12-05T02:00:00Z"),
        )

    def _sql(self, statement: str, params: tuple = (), *, read: bool = False):
        from service.db import get_db

        async def go():
            db = await get_db()
            try:
                cursor = await db.execute(statement, params)
                if read:
                    row = await cursor.fetchone()
                    return dict(row) if row else None
                await db.commit()
            finally:
                await db.close()

        return asyncio.run(go())

    def _control(self, action: str) -> str:
        type(self)._seq += 1
        control_id = f"ctl-refused-{type(self)._seq:03d}"
        self._sql(
            "INSERT INTO terminal_controls (id, terminal_id, environment_id, bridge_id, action, status, "
            "requested_by, requested_at) VALUES (?,?,?,?,?,?,?,?)",
            (control_id, self.TERMINAL, ENVIRONMENT, BRIDGE, action, "pending", "tester", "2026-12-05T02:01:00Z"),
        )
        return control_id

    def _report(self, control_id: str, body: dict):
        return self.client.patch(f"/api/v1/terminals/controls/{control_id}", json=body)

    def _terminal(self) -> dict:
        return self._sql(
            "SELECT t.status, t.stopped_at, t.error, s.terminal_status AS session_status, s.owner_mode "
            "FROM terminal_sessions t JOIN agent_sessions s ON s.id = t.session_id WHERE t.id = ?",
            (self.TERMINAL,), read=True,
        )

    def _control_row(self, control_id: str) -> dict:
        return self._sql("SELECT status, error, handled_at FROM terminal_controls WHERE id = ?",
                         (control_id,), read=True)

    def _assert_terminal_untouched(self) -> None:
        self.assertEqual(self._terminal(), {"status": "starting", "stopped_at": None, "error": "",
                                            "session_status": "starting", "owner_mode": "console"})

    def test_a_refused_input_records_the_control_and_leaves_the_starting_terminal_alone(self) -> None:
        control = self._control("input")
        response = self._report(control, {"status": "refused", "error": "pending-birth"})
        self.assertEqual(response.status_code, 200, response.text)
        row = self._control_row(control)
        self.assertEqual((row["status"], row["error"]), ("refused", "pending-birth"))
        self.assertTrue(row["handled_at"], "a refused control is handled, so no claim picks it up again")
        self._assert_terminal_untouched()

    def test_a_failed_control_still_fails_the_terminal(self) -> None:
        """The legacy meaning, pinned in the same run: a failed report with no terminalStatus ends the
        terminal. This is exactly why a refusal could not be sent as `failed`."""
        response = self._report(self._control("input"), {"status": "failed", "error": "could not write"})
        self.assertEqual(response.status_code, 200, response.text)
        terminal = self._terminal()
        self.assertEqual((terminal["status"], terminal["session_status"]), ("failed", "failed"))
        self.assertTrue(terminal["stopped_at"])

    def test_a_refusal_that_carries_a_terminal_field_is_refused_and_writes_nothing(self) -> None:
        """The load-bearing check. Without it a `refused` with terminalStatus "failed" would reach the
        status helper and end the terminal while calling itself neutral."""
        cases = {
            "terminalStatus": {"terminalStatus": "failed"},
            "output": {"output": "bytes"},
            "processId": {"processId": "4242"},
            "cols": {"cols": 120, "rows": 40},
        }
        for name, extra in cases.items():
            with self.subTest(field=name):
                control = self._control("resize")
                response = self._report(control, {"status": "refused", "error": "pending-birth", **extra})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn(name, response.json()["detail"])
                self.assertEqual(self._control_row(control)["status"], "pending")
                self._assert_terminal_untouched()
                # One open control of a kind per terminal: clear this one so the next case can queue.
                self._sql("DELETE FROM terminal_controls WHERE id = ?", (control,))

    def test_a_refusal_must_name_its_reason(self) -> None:
        for error in (None, "", "   "):
            with self.subTest(error=error):
                control = self._control("input")
                response = self._report(control, {"status": "refused", "error": error})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn("reason", response.json()["detail"])
                self.assertEqual(self._control_row(control)["status"], "pending")
                self._assert_terminal_untouched()
                self._sql("DELETE FROM terminal_controls WHERE id = ?", (control,))
