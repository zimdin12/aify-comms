"""A service-requested restart may carry an unclaimed run, not a run bound to an ordinary exit."""
import asyncio
from unittest.mock import patch

from service import longpoll
from service.db import CONNECTION_POOL, get_db
from service.reconcilers.terminal_history import _prune_terminal_history
from service.reconcilers.undeliverable_queued_runs import _reap_undeliverable_queued_runs
from service.tests._base import FastApiTestCase
from service.tests import env_records, test_lifecycle_launch as launch_fixture


HOST = launch_fixture.A
HOST_ROUTE = f"/api/v1/environments/{HOST['env']}/lifecycle-requests"
PROOF = {'bridgeId': HOST['bridge'], 'machineId': HOST['machine']}
FINISHED = '2026-11-28T18:00:00Z'


class RestartContinuationFixture(FastApiTestCase):
    sql = launch_fixture.LifecycleLaunch.sql
    push = launch_fixture.LifecycleLaunch.push
    runtime = 'claude-code'
    harness = 'claude'

    def setUp(self):
        super().setUp()
        self.client.post('/api/v1/environments/heartbeat', json={
            'id': HOST['env'], **PROOF, 'os': 'win32', 'kind': 'win32',
            'cwdRoots': ['/work'], 'runtimes': [],
            'metadata': {'terminal': True, 'pty': True, 'terminalRuntimes': [self.runtime]},
        }).raise_for_status()
        self.push(harness=self.harness)
        self.queue('first-start', 'start', None)
        self.old_terminal = self.attach('first-start', 'old-lifetime', 4321)
        self.result('first-start', 'done', 'start', 'old-lifetime')

    def claim(self, terminal=None):
        payload = {'agentId': 'coder', 'machineId': HOST['machine'],
                   'bridgeId': f"channel-{HOST['machine']}-coder", 'bridgeKind': 'channel-sidecar',
                   'executionModes': ['channel', 'resident'], 'waitMs': 0}
        if terminal is not None:
            payload['terminalId'] = terminal
        response = self.client.post('/api/v1/dispatch/claim', json=payload)
        response.raise_for_status()
        return response.json()['run']

    def seed_run(self, *, claim_stamp=None):
        self.sql('''INSERT INTO dispatch_runs
            (id, from_agent, target_agent, dispatch_mode, execution_mode, message_type, subject,
             body, status, queue_if_busy, requested_at, claimed_at)
            VALUES ('continuation', 'coder', 'coder', 'start_if_possible', 'channel', 'info',
             'Continue', 'Resume the task', 'queued', 1, ?, ?)''', (FINISHED, claim_stamp))

    def queue(self, request_id, action, lifetime):
        self.client.post('/api/v1/agents/coder/lifecycle-requests', json={
            'requestId': request_id, 'action': action, 'requestedBy': 'coder', 'expectedLifetime': lifetime,
        }).raise_for_status()
        response = self.client.post(f'{HOST_ROUTE}/claim', json=PROOF)
        response.raise_for_status()
        self.assertIn(request_id, [r['id'] for r in response.json()['requests']])

    def attach(self, request_id, lifetime, pid):
        response = self.client.post(f'{HOST_ROUTE}/{request_id}/launch', json=PROOF)
        response.raise_for_status()
        terminal = response.json()['launch']['terminalId']
        self.client.post(f'{HOST_ROUTE}/{request_id}/attachment', json={
            **PROOF, 'terminalId': terminal, 'handle': 'native-thread', 'processId': pid, 'lifetime': lifetime,
        }).raise_for_status()
        return terminal

    def result(self, request_id, status, outcome, lifetime):
        self.client.post(f'{HOST_ROUTE}/{request_id}/result', json={
            **PROOF, 'status': status, 'outcome': outcome, 'resultLifetime': lifetime, 'finishedAt': FINISHED,
        }).raise_for_status()

    def exit_terminal(self, terminal):
        self.client.post(f'/api/v1/terminals/{terminal}/output', json={
            'bridgeId': HOST['bridge'], 'status': 'stopped', 'output': '[terminal exited]', 'exitCode': 1,
        }).raise_for_status()
        self.assertEqual(self.sql('SELECT exit_code FROM terminal_sessions WHERE id=?', (terminal,)),
                         [{'exit_code': 1}])

    def exit_old_terminal(self):
        self.exit_terminal(self.old_terminal)

    def run_status(self):
        rows = self.sql("SELECT status FROM dispatch_runs WHERE id='continuation'")
        self.assertEqual(len(rows), 1)
        return rows[0]['status']

    def begin_restart(self, *, lifetime='old-lifetime', adopt=True, claim_stamp=None):
        self.assertIsNone(self.claim(self.old_terminal if adopt else None))
        self.seed_run(claim_stamp=claim_stamp)
        self.queue('restart', 'restart', lifetime)
        self.exit_old_terminal()

    def publish_idle(self, lifetime):
        env_records.report(self, 'coder', records={'coder': env_records.record('coder', lifetime=lifetime)})


class RestartContinuation(RestartContinuationFixture):
    def test_the_same_unclaimed_run_survives_a_bound_restart(self):
        self.begin_restart()
        self.assertEqual(self.run_status(), 'queued')
        replacement = self.attach('restart', 'replacement', 4322)
        self.publish_idle('replacement')
        self.assertIsNone(self.claim(replacement), 'the attached replacement must wait for its result')
        CONNECTION_POOL.enable()  # The service's lifespan enables commit notifications.
        try:
            with patch.object(longpoll, 'notify', wraps=longpoll.notify) as notification:
                self.result('restart', 'done', 'restart', 'replacement')
            notification.assert_any_call('dispatch')
        finally:
            asyncio.run(CONNECTION_POOL.aclose())
        self.assertIsNone(self.claim(), 'a claim without terminal proof cannot take a reserved run')
        self.assertIsNone(self.claim(self.old_terminal), 'a stale claimant has the same bridge ID')
        self.assertEqual((self.claim(replacement) or {}).get('id'), 'continuation')
        self.result('restart', 'done', 'restart', 'replacement')
        self.assertIsNone(self.claim(replacement))
        self.assertEqual(self.run_status(), 'claimed')
        self.assertEqual(self.sql("SELECT event_type FROM dispatch_events WHERE run_id='continuation' AND event_type='claimed'"),
                         [{'event_type': 'claimed'}])

    def sweep(self):
        async def sweep():
            db = await get_db()
            try:
                await _prune_terminal_history(db)
                reaped = await _reap_undeliverable_queued_runs(db)
                await db.commit()
                return reaped
            finally:
                await db.close()

        return asyncio.run(sweep())

    def test_the_pending_restart_survives_prune_and_backstop_without_a_live_claimer(self):
        self.begin_restart()
        self.assertEqual(self.run_status(), 'queued')
        self.sql("UPDATE dispatch_events SET created_at = '2000-01-01' WHERE run_id='continuation'")
        self.sql("UPDATE dispatch_runs SET requested_at='2000-01-01' WHERE id='continuation'")
        self.sql("UPDATE bridge_instances SET last_seen='2000-01-01' WHERE agent_id='coder'")
        self.sql("INSERT INTO dispatch_events(run_id,event_type,body,created_at) VALUES "
                 "('continuation','info','expired audit entry','2000-01-01')")
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.sql("SELECT body FROM dispatch_events WHERE body='expired audit entry'"), [])
        self.assertEqual(self.run_status(), 'queued')
        replacement = self.attach('restart', 'replacement', 4322)
        self.publish_idle('replacement')
        self.assertIsNone(self.claim(replacement))
        self.result('restart', 'done', 'restart', 'replacement')
        self.assertEqual((self.claim(replacement) or {}).get('id'), 'continuation')

    def test_preparing_the_replacement_holds_the_run_even_if_old_output_arrives_last(self):
        self.assertIsNone(self.claim(self.old_terminal))
        self.seed_run()
        self.queue('restart', 'restart', 'old-lifetime')
        replacement = self.attach('restart', 'replacement', 4322)
        self.publish_idle('replacement')
        self.assertIsNone(self.claim(replacement), 'old terminal output may be delayed independently')
        self.result('restart', 'done', 'restart', 'replacement')
        self.exit_old_terminal()
        self.assertEqual((self.claim(replacement) or {}).get('id'), 'continuation')

    def test_a_replacement_that_exits_after_result_cannot_send_the_run_to_a_later_restart(self):
        self.begin_restart()
        replacement = self.attach('restart', 'replacement', 4322)
        self.result('restart', 'done', 'restart', 'replacement')
        self.queue('later', 'restart', 'replacement')
        self.exit_terminal(replacement)
        self.assertEqual(self.run_status(), 'failed')
        later = self.attach('later', 'later-lifetime', 4323)
        self.result('later', 'done', 'restart', 'later-lifetime')
        self.publish_idle('later-lifetime')
        self.assertIsNone(self.claim(later))

    def test_reconciled_replacement_loss_does_not_leave_the_released_run_queued(self):
        self.begin_restart()
        replacement = self.attach('restart', 'replacement', 4322)
        self.result('restart', 'done', 'restart', 'replacement')
        self.publish_idle('replacement')
        self.assertEqual(self.sweep(), [])
        self.assertEqual(self.run_status(), 'queued', 'a live exact replacement still owns its wake')
        # Some existing terminal reconcilers write the ended status without an output receipt.
        self.sql("UPDATE terminal_sessions SET status='lost' WHERE id=?", (replacement,))
        self.sweep()
        self.assertEqual(self.run_status(), 'failed')
        self.assertIsNone(self.claim(replacement))

    def test_an_exit_without_a_restart_still_fails_the_run(self):
        self.assertIsNone(self.claim(self.old_terminal))
        self.seed_run()
        self.exit_old_terminal()
        self.assertEqual(self.run_status(), 'failed')

    def test_an_overlapping_restart_for_another_lifetime_does_not_spare_the_run(self):
        self.begin_restart(lifetime='other-lifetime')
        self.assertEqual(self.run_status(), 'failed')

    def test_legacy_claimant_does_not_install_a_hold(self):
        self.begin_restart(adopt=False)
        self.assertEqual(self.run_status(), 'failed')

    def test_already_claimed_and_requeued_is_not_a_continuation(self):
        self.begin_restart(claim_stamp='')
        self.assertEqual(self.run_status(), 'failed')

    def test_refused_or_mismatched_result_fails_the_reserved_run(self):
        self.begin_restart()
        self.assertEqual(self.run_status(), 'queued')
        self.attach('restart', 'replacement', 4322)
        self.result('restart', 'done', 'restart', 'not-the-attached-lifetime')
        self.assertEqual(self.run_status(), 'failed')

    def test_dispatch_run_updates_cannot_write_service_reserved_events(self):
        self.seed_run()
        endpoint = '/api/v1/dispatch/runs/continuation'
        refused = self.client.patch(endpoint, json={
            'eventType': 'restart_continuation_reserved', 'appendEvent': 'test-only event',
        })
        self.assertEqual(refused.status_code, 422, refused.text)
        self.assertEqual(refused.json()['detail'], 'Restart continuation events are recorded by the service')
        self.assertEqual(self.sql("SELECT body FROM dispatch_events WHERE run_id='continuation'"), [])
        self.client.patch(endpoint, json={'eventType': 'info', 'appendEvent': 'ordinary event'}).raise_for_status()
        self.assertEqual(self.sql("SELECT body FROM dispatch_events WHERE run_id='continuation'"),
                         [{'body': 'ordinary event'}])

    def test_refusal_uses_ordinary_failure(self):
        self.begin_restart()
        self.assertEqual(self.run_status(), 'queued')
        self.result('restart', 'refused', 'not-restarted', None)
        self.assertEqual(self.run_status(), 'failed')


class HermesRestartContinuation(RestartContinuationFixture):
    runtime = harness = 'hermes'

    def test_only_the_exact_hermes_replacement_claims_the_queued_run(self):
        self.begin_restart()
        self.assertEqual(self.run_status(), 'queued', 'old Hermes exit must not drop the reserved run')
        replacement = self.attach('restart', 'replacement', 4322)
        self.publish_idle('replacement')
        self.assertIsNone(self.claim(replacement), 'attachment alone does not release the reservation')
        self.result('restart', 'done', 'restart', 'replacement')
        self.assertIsNone(self.claim(), 'missing terminal ID must not take the reservation')
        self.assertIsNone(self.claim(self.old_terminal), 'same bridge ID on an old terminal must not take it')
        self.assertEqual((self.claim(replacement) or {}).get('id'), 'continuation')
        self.assertIsNone(self.claim(replacement))
        self.assertEqual(self.sql("SELECT event_type FROM dispatch_events WHERE run_id='continuation' AND event_type='claimed'"),
                         [{'event_type': 'claimed'}])


class CodexRestartContinuation(RestartContinuationFixture):
    runtime = harness = 'codex'

    def test_codex_claim_cannot_adopt_a_terminal_or_reserve_the_run(self):
        self.begin_restart()
        bindings = self.sql("SELECT COALESCE(terminal_id, '') AS terminal FROM bridge_instances WHERE bridge_kind='channel-sidecar'")
        self.assertEqual(bindings, [{'terminal': ''}], 'Codex cannot adopt the claimed terminal as a sidecar')
        self.assertEqual(self.run_status(), 'failed')
        self.assertEqual(self.sql("SELECT id FROM dispatch_events WHERE event_type='restart_continuation_reserved'"), [])
