"""A spawn's `envVars` reach the worker it launches.

THE DEFECT, found 2026-09-14. `POST /spawn-requests` stored `envVars` in `spawn_specs.env_vars` and the
listing returned them, but `GET /terminals/{id}/launch` -- the only place a worker's environment is
composed, and whose `env` aify-env merges over its own -- never read them. Every caller that set one got
a 200 and a worker without it.

These drive the REAL spawn route for the write and the REAL launch route for the read, joined the way
the control plane joins them (terminal -> session -> spawn spec), so the stored shape and the read
shape cannot drift apart unnoticed.

SINCE D8 the spawn route asks the host to DEFINE the agent, with its `envVars` as the definition's `env`,
and the worker is started from what the host defined. `_spawned` follows that path: the route's creation,
the host defining exactly what it was asked, and the start built from that definition.
"""

from __future__ import annotations

import asyncio
import json

from service.api_core.spawn_env import (
    MAX_SPAWN_ENV_VALUE_BYTES,
    MAX_SPAWN_ENV_VARS,
    spawn_env_overlay,
    spawn_env_problems,
)
from service.tests._base import FastApiTestCase
from service.tests.defined_agents import publish, spawn_defined


class ASpawnsEnvVarsReachItsWorkerTests(FastApiTestCase):
    DB_NAME = "aify-test-spawn-env-vars.db"

    ENV = "linux:spawn-env-host:default"

    def setUp(self):
        super().setUp()
        heartbeat = self._client.post("/api/v1/environments/heartbeat", json={
            "id": self.ENV, "machineId": "linux:spawn-env-host", "os": "linux", "kind": "linux",
            "bridgeId": "bridge-spawn-env", "cwdRoots": ["/work"],
            "runtimes": [{"runtime": "claude-code", "modes": ["managed-warm"], "capabilities": {}}],
            "metadata": {},
        })
        self.assertEqual(heartbeat.status_code, 200, heartbeat.text)
        publish(self, **self.HOST)

    HOST = {"environment_id": ENV, "machine_id": "linux:spawn-env-host", "bridge_id": "bridge-spawn-env"}

    def _spawned(self, agent_id, env_vars):
        """The spawn spec a worker is launched from, after the route's creation is defined by the host."""
        created = self._spawn(agent_id=agent_id, envVars=env_vars)
        self.assertEqual(created.status_code, 200, created.text)
        asked = created.json()["definitionRequest"]["patch"]
        spawned = spawn_defined(self, agent_id, runtime="claude-code", workspace=asked["workspace"],
                                env=asked["env"], **self.HOST)
        return spawned["spawnSpec"]

    def _spawn(self, agent_id="env-worker", **extra):
        body = {"agentId": agent_id, "environmentId": self.ENV, "runtime": "claude-code",
                "role": "coder", "workspace": "/work", "createdBy": "tester"}
        body.update(extra)
        return self._client.post("/api/v1/spawn-requests", json=body)

    def _terminal_for_spec(self, agent_id, spec_id, terminal_id="term-env"):
        """The agent, session and terminal the control plane would create, pointing at the spec.

        The agent row first: the claim report creates it in production, and `agent_sessions.agent_id`
        is a foreign key, so a session seeded without one fails naming no column."""
        from service.db import get_db

        registered = self._client.post("/api/v1/agents", json={
            "agentId": agent_id, "role": "coder", "runtime": "claude-code", "sessionMode": "managed",
            "machineId": "linux:spawn-env-host", "bridgeId": "bridge-spawn-env",
        })
        self.assertEqual(registered.status_code, 200, registered.text)

        async def go():
            db = await get_db()
            try:
                await db.execute(
                    "INSERT INTO agent_sessions (id, agent_id, environment_id, runtime, status, "
                    "owner_mode, terminal_id, terminal_status, started_at, last_seen, "
                    "spawn_spec_id, spawn_request_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (f"sess-{terminal_id}", agent_id, self.ENV, "claude-code", "running", "console",
                     terminal_id, "attached", "2026-09-14T00:00:00Z", "2026-09-14T00:00:00Z",
                     spec_id, None),
                )
                await db.execute(
                    "INSERT INTO terminal_sessions (id, agent_id, session_id, environment_id, "
                    "runtime, bridge_id, command, argv, workspace, status, output, "
                    "error, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (terminal_id, agent_id, f"sess-{terminal_id}", self.ENV, "claude-code",
                     "bridge-spawn-env", "claude-aify", json.dumps(["claude-aify"]), "/work",
                     "attached", "", "", "2026-09-14T00:00:00Z", "2026-09-14T00:00:00Z"),
                )
                await db.commit()
            finally:
                await db.close()

        asyncio.run(go())
        return terminal_id

    def _launch_env(self, terminal_id):
        response = self._client.get(f"/api/v1/terminals/{terminal_id}/launch")
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["launch"]["env"]

    def _spec_count(self):
        from service.db import get_db

        async def go():
            db = await get_db()
            try:
                # Since D8 what a spawn writes is a creation request; a spec is written only once it starts.
                return (await (await db.execute(
                    "SELECT (SELECT COUNT(*) FROM spawn_specs) + (SELECT COUNT(*) FROM definition_requests)"
                )).fetchone())[0]
            finally:
                await db.close()

        return asyncio.run(go())

    def test_THE_DEFECT_a_spawns_variables_reach_the_worker_launch(self):
        spec = self._spawned("env-worker", {"DASHBOARD_PROJECT": "aify-dashboard", "FEATURE_FLAG": "1"})
        self.assertEqual(spec["envVars"], {"DASHBOARD_PROJECT": "aify-dashboard", "FEATURE_FLAG": "1"})

        env = self._launch_env(self._terminal_for_spec("env-worker", spec["id"]))
        self.assertEqual(env.get("DASHBOARD_PROJECT"), "aify-dashboard")
        self.assertEqual(env.get("FEATURE_FLAG"), "1")
        # The aify variables are still there beside them: added to, not replaced.
        self.assertEqual(env["AIFY_AGENT_ID"], "env-worker")

    def test_a_spawn_cannot_set_an_aify_variable_in_any_case(self):
        """The `AIFY_` namespace is the launch's. Dropping only the names the launch WRITES left the ones
        the bridge reads and the launch does not -- `AIFY_SERVER_URL` would point the worker at another
        service -- so the whole prefix is refused, in every spelling Windows would merge into one."""
        before = self._spec_count()
        for name in ("AIFY_AGENT_ID", "AIFY_SERVER_URL", "AIFY_AGENT_RUNTIME", "aify_agent_id", "Aify_Api_Key"):
            with self.subTest(name):
                response = self._spawn(agent_id="real-agent", envVars={name: "impostor", "STILL_FINE": "yes"})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn(name, response.text)
        self.assertEqual(self._spec_count(), before, "a refused spawn still wrote a spec")
        # CONTROL: a name that merely CONTAINS the prefix is not in the namespace.
        self.assertEqual(self._spawn(agent_id="real-agent", envVars={"MY_AIFY_FLAG": "1"}).status_code, 200)

    def test_a_spawn_cannot_set_a_launcher_variable_in_any_case(self):
        """The `HARNESS_` namespace is the launchers'. HARNESS_EXTRA_ENV's lines are exported by the launcher,
        so a spawn forced HERMES_SESSION_ID into another agent's conversation; HARNESS_ENDPOINT pointed a
        hermes worker at another service and HARNESS_ROLE re-roled it (external review of 0.8.4)."""
        before = self._spec_count()
        for name in ("HARNESS_EXTRA_ENV", "HARNESS_ENDPOINT", "HARNESS_ROLE", "harness_extra_env", "Harness_Role"):
            with self.subTest(name):
                response = self._spawn(agent_id="real-agent", envVars={name: "x", "STILL_FINE": "yes"})
                self.assertEqual(response.status_code, 400, response.text)
                self.assertIn(name, response.text)
        self.assertEqual(self._spec_count(), before, "a refused spawn still wrote a spec")
        self.assertEqual(self._spawn(agent_id="real-agent", envVars={"MY_HARNESS_FLAG": "1"}).status_code, 200,
                         "control: a name that only contains the prefix is not in the namespace")

    def test_a_spawn_cannot_shadow_a_launch_variable_by_changing_its_case(self):
        """Order alone only wins against the EXACT name. `claude_session_id` is a different key to Python
        and to Linux, so it survived beside `CLAUDE_SESSION_ID` -- and ahead of it, because the spawn's
        variables go down first. On Windows those are ONE variable: aify-env keeps the order when it
        merges and node-pty passes the pairs through without de-duplicating, so the first one is the one a
        worker can read. Any name the launch writes is dropped from the spawn in every spelling."""
        spec_id = self._spawned("real-agent", {"claude_session_id": "someone-elses", "still_arrives": "yes"})["id"]
        env = self._launch_env(self._terminal_for_spec("real-agent", spec_id))
        spellings = [key for key in env if key.upper() == "CLAUDE_SESSION_ID"]
        self.assertEqual(spellings, ["CLAUDE_SESSION_ID"], f"the launch carries {spellings} for one Windows variable")
        self.assertNotEqual(env["CLAUDE_SESSION_ID"], "someone-elses")
        self.assertEqual(env["AIFY_AGENT_ID"], "real-agent")
        # A name the launch does NOT write is the spawn's to set, in whatever case it chose.
        self.assertEqual(env["still_arrives"], "yes")

    def test_a_session_with_no_spawn_spec_launches_with_no_extra_variables(self):
        created = self._spawn(agent_id="with-vars", envVars={"ONLY_FOR_THIS_ONE": "x"})
        self.assertEqual(created.status_code, 200, created.text)
        env = self._launch_env(self._terminal_for_spec("with-vars", None, terminal_id="term-nospec"))
        self.assertNotIn("ONLY_FOR_THIS_ONE", env)

    def test_invalid_envVars_are_refused_and_nothing_is_stored(self):
        before = self._spec_count()
        cases = {
            "a bad name": {"1STARTS_WITH_DIGIT": "x"},
            "a dash": {"HAS-DASH": "x"},
            "a number value": {"PORT": 5},
            "a null value": {"EMPTY": None},
            "a NUL byte": {"NUL": "a\x00b"},
            "an oversized value": {"BIG": "x" * (MAX_SPAWN_ENV_VALUE_BYTES + 1)},
            "too many": {f"V{i}": "x" for i in range(MAX_SPAWN_ENV_VARS + 1)},
        }
        for label, env_vars in cases.items():
            with self.subTest(label):
                response = self._spawn(agent_id="refused-agent", envVars=env_vars)
                self.assertEqual(response.status_code, 400, f"{label}: {response.text}")
                self.assertIn("envVars", response.text)
        self.assertEqual(self._spec_count(), before, "a refused spawn still wrote a spec")

    def test_the_limits_themselves_are_accepted(self):
        at_limit = {f"V{i}": "x" for i in range(MAX_SPAWN_ENV_VARS)}
        at_limit["V0"] = "x" * MAX_SPAWN_ENV_VALUE_BYTES
        self.assertEqual(spawn_env_problems(at_limit), [])
        self.assertEqual(self._spawn(agent_id="at-limit", envVars=at_limit).status_code, 200)

    def test_with_an_operator_key_set_only_the_operator_sets_a_spawns_variables(self):
        """the owner, 2026-10-04: HERMES_COMMAND and PI_COMMAND pick the program a launcher runs, past aify-env's
        launcher allowlist, so with OPERATOR_KEY set a spawn's own environment is the operator's."""
        from service.api_core.operator_authz import OPERATOR_KEY_HEADER
        self._client.app.state.config.operator_key = "op-secret"
        self.addCleanup(lambda: setattr(self._client.app.state.config, "operator_key", ""))
        before = self._spec_count()
        refused = self._spawn(agent_id="by-agent", envVars={"HERMES_COMMAND": "/tmp/other"})
        self.assertEqual(refused.status_code, 403, refused.text)
        self.assertIn("only the operator may set a spawn's environment variables", refused.json()["detail"])
        self.assertEqual(self._spec_count(), before, "a refused spawn wrote nothing")
        self.assertEqual(self._spawn(agent_id="by-agent-plain").status_code, 200,
                         "control: an agent's spawn with no variables is unchanged")
        operator = self._client.post("/api/v1/spawn-requests", headers={OPERATOR_KEY_HEADER: "op-secret"}, json={
            "agentId": "by-operator", "environmentId": self.ENV, "runtime": "claude-code", "role": "coder",
            "workspace": "/work", "createdBy": "dashboard", "envVars": {"HERMES_COMMAND": "/tmp/other"}})
        self.assertEqual(operator.status_code, 200, operator.text)

    def test_CONTROL_with_no_operator_key_the_api_key_sets_a_spawns_variables(self):
        self._client.app.state.config.operator_key = ""
        self.assertEqual(self._spawn(agent_id="no-key", envVars={"HERMES_COMMAND": "/tmp/other"}).status_code, 200)


class SpawnEnvOverlayTests(FastApiTestCase):
    DB_NAME = "aify-test-spawn-env-overlay.db"

    def test_absent_is_valid_and_empty(self):
        self.assertEqual(spawn_env_problems(None), [])
        self.assertEqual(spawn_env_overlay(None), {})
        self.assertEqual(spawn_env_overlay({}), {})

    def test_a_stored_value_with_any_problem_contributes_nothing(self):
        """Rows written before validation existed could hold anything. Launching with the valid half
        would start a worker with a configuration nobody asked for."""
        self.assertEqual(spawn_env_overlay({"GOOD": "1", "bad-name": "2"}), {})
        self.assertEqual(spawn_env_overlay(["NOT", "A", "DICT"]), {})
        self.assertEqual(spawn_env_overlay({"GOOD": "1", "AIFY_SERVER_URL": "http://elsewhere"}), {})
        self.assertEqual(spawn_env_overlay({"GOOD": "1"}), {"GOOD": "1"})
