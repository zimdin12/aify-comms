"""A service-requested restart may carry an unclaimed run, not a run bound to an ordinary exit."""
import asyncio
import json
from pathlib import Path
import subprocess
import tempfile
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

    def queue(self, request_id, action, lifetime, *, fresh=False):
        self.client.post('/api/v1/agents/coder/lifecycle-requests', json={
            'requestId': request_id, 'action': action, 'requestedBy': 'coder', 'expectedLifetime': lifetime,
            'freshContext': fresh,
        }).raise_for_status()
        response = self.client.post(f'{HOST_ROUTE}/claim', json=PROOF)
        response.raise_for_status()
        return next(r for r in response.json()['requests'] if r['id'] == request_id)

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


class RestartClaimNotice(RestartContinuationFixture):
    def start_claimed_restart(self, *, fresh=False, bound=True):
        self.publish_idle('old-lifetime')
        self.sql("INSERT INTO messages(id,from_agent,to_agent,type,subject,body,timestamp) "
                 "VALUES ('original-message','reviewer','coder','request','Continue','Resume the task',1)")
        # Prior presence never substitutes for the terminal ID on the actual claim.
        if not bound:
            self.assertIsNone(self.claim(self.old_terminal))
        self.seed_run()
        self.sql("UPDATE dispatch_runs SET from_agent='reviewer', message_id='original-message',"
                 " message_type='request', require_reply=1 WHERE id='continuation'")
        original = self.claim(self.old_terminal if bound else None)
        self.assertEqual((original or {}).get('id'), 'continuation')
        self.assertEqual(original['body'], 'Resume the task')
        return self.queue('restart', 'restart', 'old-lifetime', fresh=fresh)

    def restart_through_env(self, request, *, exit_first):
        # The real lifecycle executor and journal drive stop -> admitted start -> result.
        # The Runner's effects and RPC transport are local stand-ins; no native CLI runs.
        root = Path(__file__).resolve().parents[2]
        env_module = (root / 'mcp/stdio/node_modules/aify-env/lib/agent-lifecycle.mjs').as_uri()
        script = r'''
            import { createInterface } from 'node:readline';
            const { AgentLifecycle, LifecycleJournal } = await import(process.argv[1]);
            const input = createInterface({ input: process.stdin })[Symbol.asyncIterator]();
            const read = async () => JSON.parse((await input.next()).value);
            const call = async (step, body) => {
              console.log(JSON.stringify({ step, body }));
              return read();
            };
            const [r, file] = await read();
            const journal = new LifecycleJournal({ file });
            journal.initialize({ priorBoot: false });
            let current = { lifetime: r.expectedLifetime, handle: 'old-runner' };
            const listing = { storeId: r.storeId, definitions: [{ id: r.agentId, problems: [],
              incarnation: r.expectedIncarnation, revision: r.expectedRevision,
              agent: { mode: 'managed', harness: 'claude' } }] };
            const lifecycle = new AgentLifecycle({
              journal, machineId: r.machineId,
              definitions: { list: async () => listing, withLifecycleDefinition: fn => fn(listing),
                admitStart: async (launch, produce) => ({ produced: await produce() }) },
              identity: async () => ({ conflict: false, unknown: false, current }),
              stop: async witness => { await call('stop', witness); current = null; return true; },
            });
            const result = await lifecycle.execute(r, {
              buildSpec: () => call('prepare'),
              start: (prepared, runLocked) => runLocked(async () => {
                current = { handle: 'new-runner', lifetime: 'replacement' };
                await call('attach', { ...current, terminalId: prepared.terminalId });
                return { id: current.handle, pid: 4322 };
              }),
            });
            console.log(JSON.stringify({ step: 'result', body: result }));
        '''
        endpoint = f'{HOST_ROUTE}/{request["id"]}'
        with tempfile.TemporaryDirectory() as owned, subprocess.Popen(
            ['node', '--input-type=module', '-e', script, env_module],
            cwd=owned, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding='utf-8',
        ) as child:
            def send(payload):
                child.stdin.write(json.dumps(payload) + '\n')
                child.stdin.flush()

            def receive(step):
                line = child.stdout.readline()
                self.assertTrue(line, f'Env fixture stopped before {step}')
                frame = json.loads(line)
                self.assertEqual(frame['step'], step)
                return frame.get('body')

            try:
                send([request, str(Path(owned) / 'lifecycle.json')])
                self.assertEqual(receive('stop')['lifetime'], 'old-lifetime')
                if exit_first:
                    self.exit_old_terminal()
                send(None)
                receive('prepare')
                reply = self.client.post(f'{endpoint}/launch', json=PROOF)
                reply.raise_for_status()
                prepared = reply.json()['launch']
                send(prepared)
                attachment = receive('attach')
                replacement = prepared['terminalId']
                self.assertEqual(attachment['terminalId'], replacement)
                for _ in range(2):
                    self.client.post(f'{endpoint}/attachment', json={
                        **PROOF, **attachment, 'processId': 4322,
                    }).raise_for_status()
                self.publish_idle('replacement')
                self.assertIsNone(self.claim(replacement), 'attachment alone must not release a notice')
                send(None)
                result = receive('result')
                self.assertEqual((result['status'], result['outcome'], result['resultLifetime']),
                                 ('done', 'restart', 'replacement'))
                self.client.post(f'{endpoint}/result', json={**PROOF, **result}).raise_for_status()
                child.stdin.close()
                # Keep the bound so lingering Env fixture handles trigger the child-kill cleanup.
                self.assertEqual(child.wait(timeout=10), 0)
            finally:
                if child.poll() is None:
                    child.kill()
        if not exit_first:
            self.exit_old_terminal()
        return replacement, result

    def assert_notice(self, *, exit_first):
        replacement, receipt = self.restart_through_env(self.start_claimed_restart(), exit_first=exit_first)
        self.assertIsNone(self.claim(), 'no terminal cannot consume the notice')
        self.assertIsNone(self.claim(self.old_terminal), 'the old terminal cannot consume the notice')
        notice = self.claim(replacement)
        self.assertIsNotNone(notice, 'the replacement must receive an interruption notice')
        self.assertNotEqual(notice['id'], 'continuation')
        self.assertNotEqual(notice['messageId'], 'original-message')
        self.assertEqual((notice['from'], notice['type'], notice['requireReply']), ('aify-comms', 'info', False))
        self.assertEqual(notice['body'], 'Run ID: "continuation"\nSender: "reviewer"\nSubject: "Continue"\n'
                         'Message ID: "original-message"\n\nDelivery to the previous session is unconfirmed. '
                         'Check its transcript or the inbox before redoing the task.')
        self.assertEqual(self.sql("SELECT status, error_text FROM dispatch_runs WHERE id='continuation'"), [{
            'status': 'failed', 'error_text': 'Interrupted by restart; delivery to the previous session is unconfirmed.',
        }])
        rendered = subprocess.run(['node', '--input-type=module', '-e', '''
            import { readFileSync } from 'node:fs';
            import { dispatchContent } from './mcp/stdio/claude-channel-content.js';
            console.log(dispatchContent('coder', JSON.parse(readFileSync(0, 'utf8'))));
        '''], input=json.dumps(notice), encoding='utf-8', capture_output=True, check=True,
            cwd=Path(__file__).resolve().parents[2]).stdout
        self.assertIn(f'```\n{notice["body"]}\n```', rendered)
        self.assertNotIn('Resume the task', rendered)
        self.assertNotIn('Reply THIS turn', rendered)
        self.client.post(f'{HOST_ROUTE}/restart/result', json={**PROOF, **receipt}).raise_for_status()
        self.assertIsNone(self.claim(replacement))
        self.assertEqual(self.sql("SELECT COUNT(*) AS n FROM messages WHERE from_agent='aify-comms' AND type='info'"), [{'n': 1}])
        self.assertEqual(self.sql("SELECT event_type FROM dispatch_events WHERE run_id='continuation' "
                                  "AND event_type IN ('claimed', 'restart_claim_interrupted') ORDER BY id"),
                         [{'event_type': 'claimed'}, {'event_type': 'restart_claim_interrupted'}])

    def test_notice_when_exit_arrives_first(self):
        self.assert_notice(exit_first=True)

    def test_notice_when_exit_arrives_last(self):
        self.assert_notice(exit_first=False)

    def assert_no_notice(self, replacement=None):
        self.assertEqual(self.sql("SELECT id FROM messages WHERE from_agent='aify-comms' AND type='info'"), [])
        self.assertEqual(self.sql("SELECT id FROM dispatch_events WHERE event_type='restart_claim_interrupted'"), [])
        if replacement:
            self.publish_idle('replacement')
            self.assertIsNone(self.claim(replacement))

    def finish_restart(self, result_lifetime='replacement'):
        replacement = self.attach('restart', 'replacement', 4322)
        self.result('restart', 'done', 'restart', result_lifetime)
        return replacement

    def test_receipt_wins_after_lifecycle_claim(self):
        self.start_claimed_restart()
        self.client.patch('/api/v1/dispatch/runs/continuation', json={
            'status': 'delivered', 'eventType': 'delivered', 'appendEvent': 'Emitted by old channel',
        }).raise_for_status()
        before = self.sql("SELECT * FROM dispatch_runs WHERE id='continuation'")
        self.assert_no_notice(self.finish_restart())
        self.assertEqual(self.sql("SELECT * FROM dispatch_runs WHERE id='continuation'"), before)

    def test_reply_wins_after_lifecycle_claim(self):
        self.start_claimed_restart()
        response = self.client.post('/api/v1/messages/send', json={
            'from_agent': 'coder', 'to': 'reviewer', 'type': 'response', 'subject': 'Done',
            'body': 'Already answered', 'inReplyTo': 'original-message', 'trigger': False,
        })
        response.raise_for_status()
        before = self.sql("SELECT status, result_message_id FROM dispatch_runs WHERE id='continuation'")
        self.assertEqual(before[0]['result_message_id'], response.json()['messageId'])
        self.assert_no_notice(self.finish_restart())
        self.assertEqual(self.sql("SELECT status, result_message_id FROM dispatch_runs WHERE id='continuation'"), before)

    def test_pre_effect_refusal_restores_ordinary_requeue(self):
        self.start_claimed_restart()
        patch_run = '/api/v1/dispatch/runs/continuation'
        refused = self.client.patch(patch_run, json={'status': 'queued'})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()['detail'], 'The claimed attempt is held by its managed restart')
        self.result('restart', 'refused', 'lifetime-moved', None)
        self.client.patch(patch_run, json={'status': 'queued'}).raise_for_status()
        self.assert_no_notice()
        self.assertEqual(self.sql("SELECT status FROM dispatch_runs WHERE id='continuation'"), [{'status': 'queued'}])

    def test_launch_refusal_after_stop_does_not_restore_requeue(self):
        self.start_claimed_restart()
        self.exit_old_terminal()
        self.result('restart', 'refused', 'stopped; not restarted: identity-moved', None)
        reply = self.client.patch('/api/v1/dispatch/runs/continuation', json={'status': 'queued'})
        self.assertEqual(reply.status_code, 409)
        self.assert_no_notice()

    def test_mismatched_result_gets_no_notice(self):
        self.start_claimed_restart()
        self.assert_no_notice(self.finish_restart(result_lifetime='not-the-attached-lifetime'))

    def test_fresh_restart_gets_no_notice(self):
        self.start_claimed_restart(fresh=True)
        self.assert_no_notice(self.finish_restart())

    def test_same_bridge_without_terminal_on_actual_claim_gets_no_notice(self):
        self.start_claimed_restart(bound=False)
        self.assert_no_notice(self.finish_restart())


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

    def test_a_claimed_codex_run_does_not_get_a_restart_notice(self):
        self.publish_idle('old-lifetime')
        self.seed_run()
        original = self.claim(self.old_terminal)
        self.assertEqual((original or {}).get('id'), 'continuation')
        self.queue('restart', 'restart', 'old-lifetime')
        self.exit_old_terminal()
        replacement = self.attach('restart', 'replacement', 4322)
        self.result('restart', 'done', 'restart', 'replacement')
        self.assertEqual(self.sql("SELECT restart_claim_request_id FROM dispatch_runs WHERE id='continuation'"),
                         [{'restart_claim_request_id': ''}])
        self.assertEqual(self.sql("SELECT id FROM messages WHERE from_agent='aify-comms' AND type='info'"), [])
        self.publish_idle('replacement')
        self.assertIsNone(self.claim(replacement))

    def test_codex_claim_cannot_adopt_a_terminal_or_reserve_the_run(self):
        self.begin_restart()
        bindings = self.sql("SELECT COALESCE(terminal_id, '') AS terminal FROM bridge_instances WHERE bridge_kind='channel-sidecar'")
        self.assertEqual(bindings, [{'terminal': ''}], 'Codex cannot adopt the claimed terminal as a sidecar')
        self.assertEqual(self.run_status(), 'failed')
        self.assertEqual(self.sql("SELECT id FROM dispatch_events WHERE event_type='restart_continuation_reserved'"), [])
