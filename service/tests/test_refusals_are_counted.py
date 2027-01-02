"""Every path that turns something away raises its own count by one, and a path that refused nothing shows 0 (#75)."""
import pathlib
import re

import service
from service.api_core.refusal_counts import Path, RefusalCounts
from service.tests._base import FastApiTestCase
from service.tests import env_records


class RefusalsAreCounted(FastApiTestCase):
    def setUp(self):
        super().setUp()
        self.ok(self.client.post('/api/v1/agents', json=dict(
            agentId='sleeper', role='coder', runtime='claude-code', sessionMode='resident', bridgeId='bridge-gone')))
        self.ok(self.client.post('/api/v1/environments/heartbeat', json=dict(
            id='env-a', machineId='win32:a', os='win32', kind='win32', bridgeId='bridge-a', cwdRoots=['/work'],
            runtimes=[dict(runtime='claude-code', available=True)], metadata={}, terminal=True, pty=True)))
        self.before = self.counts()

    def ok(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def counts(self, agent=''):
        report = self.ok(self.client.get('/api/v1/refusals', params={'agentId': agent} if agent else {}))
        self.assertTrue(report['since'])
        return {(p['path'], reason): n for p in report['paths'] for reason, n in [('', p['total']), *p['reasons'].items()]}

    def raised(self):
        """What rose since setUp, per path and reason. The count is the process's, so other tests have added to it."""
        return {key: n - self.before.get(key, 0) for key, n in self.counts().items() if n != self.before.get(key, 0)}

    def send(self, to):
        return self.ok(self.client.post('/api/v1/messages/send', json=dict(
            from_agent='asker', to=to, type='info', subject='s', body='b', trigger=True)))

    def test_every_path_is_listed_before_anything_is_refused(self):
        report = RefusalCounts().report()
        self.assertEqual([(p['path'], p['total'], p['reasons'], p['lastAt']) for p in report['paths']],
                         [(path.value, 0, {}, None) for path in Path])

    def test_a_refused_native_compaction(self):
        answer = self.ok(self.client.post('/api/v1/agents/sleeper/compact/native', json={'from': 'dashboard'}))
        self.assertFalse(answer['ok'])
        self.assertEqual(self.raised(), {('native-compact', ''): 1, ('native-compact', answer['refused']): 1})

    def test_a_send_to_nobody_is_refused_and_its_name_is_not_kept(self):
        self.assertFalse(self.send('no-such-agent')['ok'])
        self.assertEqual(self.raised(), {('send', ''): 1, ('send', 'no-such-agent'): 1})
        self.assertEqual(self.counts('no-such-agent'), {(p, ''): 0 for p in ('native-compact', 'wake', 'definition')})

    def test_a_message_stored_without_waking_counts_as_not_woken_and_for_its_agent(self):
        mine = self.counts('sleeper').get(('wake', 'unknown'), 0)
        answer = self.send('sleeper')
        self.assertTrue(answer['stored'], 'CONTROL: it was not refused')
        why = answer['notStarted'][0]['recipientStatus']
        self.assertEqual(self.raised(), {('wake', ''): 1, ('wake', why): 1})
        self.assertEqual(self.counts('sleeper')[('wake', why)], mine + 1)
        self.assertEqual(self.counts('another')[('wake', '')], 0)

    def test_a_channel_member_that_was_not_woken_counts_too(self):
        self.ok(self.client.post('/api/v1/channels', json=dict(name='room', createdBy='asker', wakePolicy='all')))
        self.ok(self.client.post('/api/v1/channels/room/join', json=dict(agentId='sleeper')))
        answer = self.ok(self.client.post('/api/v1/channels/room/send', json=dict(channel='room', from_agent='asker', body='b')))
        self.assertEqual(self.raised(), {('wake', ''): 1, ('wake', answer['notStarted'][0]['recipientStatus']): 1})

    def test_a_start_refused_over_the_definition(self):
        self.ok(self.client.post('/api/v1/spawn-requests', json=dict(
            createdBy='dashboard', agentId='sleeper', runtime='claude-code', environmentId='env-a', workspace='/work')), 409)
        self.assertEqual(self.raised(), {('definition', ''): 1, ('definition', 'undefined'): 1})
        self.assertGreaterEqual(self.counts('sleeper')[('definition', 'undefined')], 1)

    def test_a_definition_claim_from_a_host_process_that_is_not_the_claimer(self):
        claim = lambda bridge: self.client.post('/api/v1/environments/env-a/definition-requests/claim',
                                                json=dict(bridgeId=bridge, machineId='win32:a'))
        self.ok(claim('bridge-a'))
        self.assertEqual(self.raised(), {}, 'CONTROL: the claimer is let through')
        self.ok(claim('bridge-old'), 409)
        self.assertEqual(self.raised(), {('definition', ''): 1, ('definition', 'not-the-claimer'): 1})

    def test_a_refused_status_report_and_never_a_repeated_one(self):
        first = env_records.report(self, 'sleeper')[0].request
        again = self.ok(self.client.post('/api/v1/agent-state', content=first.content))
        self.assertEqual((again['reason'], self.raised()), ('duplicate', {}))
        self.ok(self.client.post('/api/v1/agent-state', json={}), 422)
        env_records.report(self, 'sleeper')
        self.assertEqual(self.ok(self.client.post('/api/v1/agent-state', content=first.content))['reason'], 'stale')
        self.assertEqual(self.raised(), {('agent-state', ''): 2, ('agent-state', 'invalid'): 1, ('agent-state', 'stale'): 1})
        self.assertNotIn(('agent-state', ''), self.counts('sleeper'), 'a report names no agent, so a 0 would mislead')

    def test_a_mode_switch_refused_over_the_definition(self):
        self.ok(self.client.patch('/api/v1/agents/sleeper/session-mode', json=dict(mode='managed', requestedBy='dashboard')), 422)
        self.assertEqual(self.raised(), {('definition', ''): 1, ('definition', 'undefined'): 1})


def test_every_caller_that_refuses_a_start_counts_it():
    """Read from the source, so a new caller cannot leave its refusals out."""
    root = pathlib.Path(service.__file__).parent
    caught = {}
    for file in [*root.glob('api_core/*.py'), *root.glob('routers/**/*.py')]:
        if file.name != 'definition_start.py':  # it declares both, and only answers whoever asked
            for name, then in re.findall(r'except StartRefused as (\w+):\n(.*)', file.read_text(encoding='utf-8')):
                caught[f'{file.name}: {then.strip()}'] = f'count_refused_start({name},' in then
    assert len(caught) >= 5, 'CONTROL: the scan found the callers'
    assert [where for where, counted in caught.items() if not counted] == []
