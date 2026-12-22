"""An agent that asks for a restart or removal learns how it ended, and nothing polls for it.

A restart asked soon after a model pick was refused on its host while the asker read "queued" (2026-12-22). The answer
route waits for the commit that settles the request. Each witness drives the real routes on one loop with the pool
that reports commits, as the service runs them. What each would catch:

* WOKEN: an answer that came only when its wait ran out, or that re-read on a timer.
* MANY AT ONCE: waiting calls that held a connection or the worker, so other requests stood behind them.
* ITSELF: an agent that waited for the restart that ends it.
* LATER: a refusal nobody hears of, one told twice, or a success announced.
* THE REPORT: a host's result lost because the message about it could not be written.
"""
from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

from service.api_core.lifecycle_answers import REASONS, answer_text, explanation
from service.routers import agent_lifecycle_requests as routes
from service.tests.test_a_held_lifecycle_or_definition_claim_wakes_for_its_hosts_work import API, WOKEN, _HeldClaims
from service.tests.test_agent_definition_push import A, snapshot_digest, valid

MOVED = "definition changed a moment ago"


class AnAskerLearnsHowItsRequestEnded(_HeldClaims):
    DB_NAME = "aify-test-lifecycle-answers.db"

    def setUp(self):
        super().setUp()
        for agent in ("asker", "second", "coder"):
            self.client.post(f"{API}/agents", json={"agentId": agent, "role": "coder", "runtime": "claude-code",
                                                    "sessionMode": "managed"}).raise_for_status()

    def define(self, *ids, revision=5, push=2):
        entries = [valid(agent, incarnation=2, revision=revision) for agent in ids]
        self.client.put(f"{API}/environments/{A['env']}/agent-definitions", json={
            "bridgeId": A["bridge"], "machineId": A["machine"], "storeId": "s1", "revision": push,
            "snapshotDigest": snapshot_digest(entries), "entries": entries}).raise_for_status()

    def notices(self):
        import sqlite3
        conn = sqlite3.connect(str(self._db_path))
        try:
            return conn.execute("SELECT to_agent, subject, body FROM messages WHERE from_agent = 'aify-comms' "
                                "ORDER BY to_agent").fetchall()
        finally:
            conn.close()

    @staticmethod
    async def ask(client, agent="coder", action="restart", request_id="life-1"):
        response = await client.post(f"{API}/agents/{agent}/lifecycle-requests", json={
            "requestId": request_id, "action": action, "requestedBy": "asker", "expectedLifetime": "worker-1"})
        assert response.status_code == 200, response.text

    @staticmethod
    async def answer(client, asker="asker", request_id="life-1"):
        started = time.monotonic()
        response = await client.post(f"{API}/agent-lifecycle-requests/{request_id}/answer", json={"asker": asker})
        assert response.status_code == 200, response.text
        return response.json(), time.monotonic() - started

    async def settle(self, client, request_id="life-1", status="refused", outcome="revision-moved"):
        await self.claim(client, "lifecycle-requests/claim")
        response = await client.post(f"{API}/environments/{A['env']}/lifecycle-requests/{request_id}/result", json={
            "bridgeId": A["bridge"], "machineId": A["machine"], "status": status, "outcome": outcome,
            "resultLifetime": None, "finishedAt": "2026-12-22T01:00:00Z"})
        assert response.status_code == 200, response.text

    def test_a_refusal_wakes_the_asker_and_reads_once_per_commit(self):
        reads = []
        read = routes.core.lifecycle_request_by_id

        async def counted(db, request_id):
            reads.append(time.monotonic())
            return await read(db, request_id)

        async def scenario(client):
            await self.ask(client)
            with patch.object(routes.core, "lifecycle_request_by_id", counted):
                waiting = asyncio.create_task(self.answer(client))
                await asyncio.sleep(1.0)
                idle, held = len(reads), not waiting.done()
            settled_at = time.monotonic()
            await self.settle(client)
            said, _ = await waiting
            return said, idle, held, time.monotonic() - settled_at

        said, idle, held, woke_in = self.against_the_service(scenario)
        self.assertTrue(held, "the answer did not wait for the host")
        self.assertLessEqual(idle, 2, "it re-read the request while nothing was committed")
        self.assertLess(woke_in, WOKEN)
        self.assertEqual(said["request"]["status"], "refused")
        self.assertEqual(said["text"], f'Restart of "coder" was refused. {REASONS["revision-moved"]} (code: revision-moved)')
        self.assertIn(MOVED, said["text"])
        self.assertEqual(self.notices(), [], "told in the answer, and told again by message")

    def test_many_waiting_at_once_hold_up_nothing_and_each_hears_its_own(self):
        names = [f"worker-{n}" for n in range(40)]
        self.define(*names)

        async def scenario(client):
            for name in names:
                await self.ask(client, name, request_id=f"life-{name}")
            waiting = {name: asyncio.create_task(self.answer(client, request_id=f"life-{name}")) for name in names}
            await asyncio.sleep(1.0)
            held = sum(not task.done() for task in waiting.values())
            slowest = 0.0
            for _ in range(5):
                started = time.monotonic()
                read = await client.get(f"{API}/agents/asker")
                wrote = await client.post(f"{API}/messages/send", json={
                    "from_agent": "asker", "to": "second", "type": "info", "subject": "s", "body": "b", "trigger": False})
                assert (read.status_code, wrote.status_code) == (200, 200), (read.text, wrote.text)
                slowest = max(slowest, time.monotonic() - started)
            first = names[7]
            await self.settle(client, f"life-{first}")
            said, _ = await waiting[first]
            await asyncio.sleep(0.3)
            others = sum(not task.done() for task in waiting.values())
            for name in names:
                if name != first:
                    await self.settle(client, f"life-{name}", "done", "restart")
            answers = await asyncio.gather(*(task for name, task in waiting.items() if name != first))
            return held, slowest, said, others, answers

        held, slowest, said, others, answers = self.against_the_service(scenario)
        self.assertEqual((held, others), (40, 39))
        self.assertLess(slowest, 1.0, "another request stood behind the waiting ones")
        self.assertIn('"worker-7" was refused', said["text"])
        self.assertEqual({body["request"]["status"] for body, _ in answers}, {"done"})
        self.assertEqual(self.notices(), [])

    def test_an_agent_acting_on_itself_is_answered_at_once_and_told_only_of_a_refusal(self):
        async def scenario(client):
            await self.ask(client)
            said, took = await self.answer(client, asker="coder")
            await self.settle(client)
            return said, took

        said, took = self.against_the_service(scenario)
        self.assertLess(took, 0.5)
        self.assertEqual((said["willTell"], said["request"]["status"]), (True, "pending"))
        self.assertIn("ends this session", said["text"])
        self.assertEqual([(to, subject) for to, subject, _ in self.notices()], [("coder", 'Restart of "coder" was refused')])

    def test_still_open_then_refused_sends_each_asker_one_message(self):
        async def scenario(client):
            await self.ask(client)
            with patch.object(routes, "ANSWER_WAIT_MS", 200):
                first, _ = await self.answer(client)
                await self.answer(client)
                await self.answer(client, asker="second")
                nobody, _ = await self.answer(client, asker="not-registered")
            await self.settle(client)
            await self.settle(client)  # The host reports again when it did not hear the first answer.
            late, _ = await self.answer(client)
            return first, nobody, late

        first, nobody, late = self.against_the_service(scenario)
        self.assertTrue(first["willTell"])
        self.assertIn("still open as request life-1", first["text"])
        self.assertFalse(nobody["willTell"])
        self.assertIn("read GET /api/v1/agent-lifecycle-requests/life-1", nobody["text"])
        self.assertIn("was refused", late["text"])
        told = self.notices()
        self.assertEqual([to for to, _, _ in told], ["asker", "second"])
        self.assertIn(MOVED, told[0][2])
        self.assertIn("(code: revision-moved)", told[0][2])

    def test_a_success_after_still_open_sends_nothing(self):
        async def scenario(client):
            await self.ask(client)
            with patch.object(routes, "ANSWER_WAIT_MS", 200):
                await self.answer(client)
            await self.settle(client, status="done", outcome="restart")

        self.against_the_service(scenario)
        self.assertEqual(self.notices(), [])

    def test_a_request_this_service_refuses_at_the_claim_is_told_too(self):
        async def scenario(client):
            await self.ask(client)
            with patch.object(routes, "ANSWER_WAIT_MS", 200):
                await self.answer(client)

        self.against_the_service(scenario)
        self.define("coder", revision=6)
        self.against_the_service(lambda client: self.claim(client, "lifecycle-requests/claim"))
        self.assertEqual([to for to, _, _ in self.notices()], ["asker"])
        self.assertIn(MOVED, self.notices()[0][2])

    def test_a_message_that_cannot_be_written_does_not_lose_the_report(self):
        async def broken(db, *_):
            await db.execute("INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, "
                             "timestamp) VALUES ('half', 'aify-comms', 'asker', 'direct', 'info', 's', 'b', 'normal', 1)")
            raise RuntimeError("fixture")

        async def scenario(client):
            await self.ask(client)
            with patch.object(routes, "ANSWER_WAIT_MS", 200):
                await self.answer(client)
            with patch("service.api_core.lifecycle_answers.send_service_notice", broken):
                await self.settle(client)
            return (await client.get(f"{API}/agent-lifecycle-requests/life-1")).json()["request"]

        settled = self.against_the_service(scenario)
        self.assertEqual((settled["status"], settled["outcome"]), ("refused", "revision-moved"))
        self.assertEqual(self.notices(), [], "half of a failed message was kept")

    def test_an_unknown_request_is_404(self):
        response = self.client.post(f"{API}/agent-lifecycle-requests/none/answer", json={"asker": "asker"})
        self.assertEqual(response.status_code, 404)


def test_every_ending_is_worded_with_its_code_and_a_reason_nobody_listed_is_still_shown():
    assert explanation("done", "restart") == explanation("pending", "") == ""
    for code, said in REASONS.items():
        assert explanation("refused", code) == f"{said} (code: {code})"
    assert explanation("refused", "stopped; not restarted: revision-moved") == (
        f"The agent was stopped but not started again. {REASONS['revision-moved']} (code: revision-moved)")
    assert explanation("refused", "stopped; the definition was not removed: changed on the host since you asked (x)"
                       ).startswith("The agent was stopped but not removed. The agent's definition changed")
    assert explanation("refused", "stopped; not restarted: launcher missing") == (
        "The agent was stopped but not started again. Its host gave this reason: launcher missing")
    launch = {"id": "life-1", "agentId": "coder", "action": "restart", "status": "failed", "outcome": "launcher exited"}
    assert explanation("failed", "launcher exited") == "", "its own words already say it"
    assert answer_text(launch, will_tell=False, itself=False) == (
        'Restart of "coder" was not completed. Its host gave this reason: launcher exited')
