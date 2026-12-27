"""A managed Claude keeps its saved conversation until the next one has a turn, and a Reset ends it at once (#139)."""
import sqlite3
from contextlib import closing

from service.tests._base import FastApiTestCase
from service.tests.published_state import publish
from service.tests.test_agent_definition_push import A, snapshot_digest, valid

HOST = {'bridgeId': A['bridge'], 'machineId': A['machine']}
LIFECYCLE = f"/api/v1/environments/{A['env']}/lifecycle-requests"


class ManagedClaudeResumeTests(FastApiTestCase):
    def setUp(self):
        super().setUp()
        self.client.post('/api/v1/environments/heartbeat', json={
            'id': A['env'], 'machineId': A['machine'], 'os': 'win32', 'kind': 'win32', 'bridgeId': A['bridge'],
            'cwdRoots': ['/work'], 'runtimes': [{'runtime': 'claude-code', 'available': True}],
            'metadata': {'terminal': True, 'pty': True, 'terminalRuntimes': ['claude-code']}}).raise_for_status()
        entries = [valid('coder')]
        self.client.put(f"/api/v1/environments/{A['env']}/agent-definitions", json={
            **HOST, 'storeId': 's1', 'revision': 1, 'snapshotDigest': snapshot_digest(entries),
            'entries': entries}).raise_for_status()
        self.starts = 0

    def sql(self, query, params=()):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(query, params)]

    def pin(self):
        [row] = self.sql("SELECT session_handle, pending_session_id, json_extract(runtime_state, '$.sessionId') AS state "
                         "FROM agents WHERE id='coder'")
        return row['session_handle'], row['pending_session_id'], row['state'] or ''

    def queue(self, action='start', **over):
        """An operator's request, claimed by its host."""
        self.starts += 1
        publish(self, A['machine'], {'coder': ('L', 'idle')} if action == 'restart' else {})
        request_id = f'request-{self.starts}'
        self.client.post('/api/v1/agents/coder/lifecycle-requests', json={
            'requestId': request_id, 'action': action, 'requestedBy': 'peer',
            'expectedLifetime': 'L' if action == 'restart' else None, **over}).raise_for_status()
        self.client.post(f'{LIFECYCLE}/claim', json=HOST).raise_for_status()
        return request_id

    def prepare(self, request_id):
        answer = self.client.post(f'{LIFECYCLE}/{request_id}/launch', json=HOST)
        self.assertEqual(answer.status_code, 200, answer.text)
        return answer.json()['launch']

    def attach(self, request_id, terminal_id):
        self.client.post(f'{LIFECYCLE}/{request_id}/attachment', json={
            **HOST, 'terminalId': terminal_id, 'handle': 'pty', 'processId': 7, 'lifetime': 'L'}).raise_for_status()
        self.client.post(f'{LIFECYCLE}/{request_id}/result', json={
            **HOST, 'status': 'done', 'outcome': 'started', 'resultLifetime': 'L',
            'finishedAt': '2026-12-27T00:00:00Z'}).raise_for_status()

    def register(self, handle='', *, bridge='worker', terminal=''):
        self.client.post('/api/v1/agents', json={
            'agentId': 'coder', 'role': 'coder', 'runtime': 'claude-code', 'sessionMode': 'managed',
            'launchMode': 'managed', 'managedWrapperChild': True, 'sessionHandle': handle, 'terminalId': terminal,
            'machineId': A['machine'], 'bridgeId': bridge, 'autoRegister': True, 'cwd': '/work'}).raise_for_status()

    def beat(self, handle, bridge='worker'):
        answer = self.client.patch('/api/v1/agents/coder/session-handle', json={
            'requestedBy': 'bridge-heartbeat', 'bridgeId': bridge, 'sessionHandle': handle})
        answer.raise_for_status()
        return answer.json()

    def launch(self, action='start', *, bridge='worker', **over):
        """One managed launch as its host runs it, up to the registration of a session without a turn."""
        request_id = self.queue(action, **over)
        launch = self.prepare(request_id)
        self.attach(request_id, launch['terminalId'])
        self.register(bridge=bridge, terminal=launch['terminalId'])
        return launch

    def converse(self, handle, **over):
        launch = self.launch(**over)
        self.beat(handle, over.get('bridge', 'worker'))
        self.assertEqual(self.pin(), (handle, '', handle))
        return launch

    def end(self, launch):
        """The host's report that the terminal's process ended."""
        self.client.post(f"/api/v1/terminals/{launch['terminalId']}/output", json={
            'bridgeId': A['bridge'], 'status': 'stopped', 'exitCode': 0}).raise_for_status()

    def test_a_first_start_has_no_conversation_until_its_first_turn(self):
        launch = self.launch()
        self.assertNotIn('--resume', launch['argv'])
        self.assertEqual(self.pin(), ('', '', ''))
        self.beat('first')
        self.assertEqual(self.pin(), ('first', '', 'first'))

    def local_start(self):
        """aify-env started it while the service was away: no request, no terminal, a new empty conversation."""
        self.register(bridge='local')
        self.assertEqual(self.pin(), ('saved', '', 'saved'))
        self.assertEqual(self.sql('SELECT session_handle FROM agent_sessions ORDER BY rowid DESC LIMIT 1'),
                         [{'session_handle': 'saved'}])
        return self.beat('next', 'local')

    def test_a_local_start_keeps_the_saved_conversation_until_the_new_one_has_a_turn(self):
        self.end(self.converse('saved'))
        self.local_start()
        self.assertEqual(self.pin(), ('next', '', 'next'))

    def test_a_local_start_beside_a_resumed_terminal_nobody_reported_ended_moves_the_pin_too(self):
        self.end(self.converse('saved'))
        self.launch(bridge='second')
        self.local_start()
        self.assertEqual(self.pin(), ('next', '', 'next'))

    def test_a_local_start_beside_a_fresh_terminal_nobody_reported_ended_waits_for_a_confirm(self):
        """The fresh-start guard reads that old terminal as this session's. Nothing is lost: both ids are kept."""
        self.converse('saved')
        self.assertEqual(self.local_start()['state'], 'session-changed')
        self.assertEqual(self.pin(), ('saved', 'next', 'saved'))

    def test_a_restart_resumes_the_saved_conversation(self):
        self.converse('saved')
        launch = self.launch('restart', bridge='second')
        self.assertEqual(launch['argv'][-2:], ['--resume', 'saved'])
        self.assertEqual(self.pin(), ('saved', '', 'saved'))

    def test_a_reset_forgets_the_conversation_before_the_new_one_has_a_turn(self):
        self.converse('left')
        self.sql("UPDATE agents SET pending_session_id='parked'")
        launch = self.launch('restart', bridge='second', freshContext=True)
        self.assertNotIn('left', launch['argv'])
        self.assertEqual(self.pin(), ('', '', ''))
        again = self.launch('restart', bridge='third')
        self.assertNotIn('--resume', again['argv'], 'a restart before the first turn starts new again')
        self.beat('new', 'third')
        self.assertEqual(self.pin(), ('new', '', 'new'))

    def test_the_conversation_a_reset_left_stays_in_the_history(self):
        self.converse('left')
        self.launch('restart', bridge='second', freshContext=True)
        self.assertEqual([row['session_handle'] for row in self.sql('SELECT session_handle FROM agent_sessions ORDER BY rowid')],
                         ['left', ''])

    def test_a_message_after_a_reset_does_not_start_the_conversation_it_left(self):
        left = self.converse('left')
        reset = self.launch('restart', bridge='second', freshContext=True)
        self.end(left)
        self.end(reset)
        self.sql("UPDATE agent_sessions SET status='ended'")  # As the reconcilers leave a session whose worker is gone.
        publish(self, A['machine'], {'coder': (None, 'available')})
        self.sql("UPDATE bridge_instances SET last_seen='2026-12-01T00:00:00Z'")
        self.client.post('/api/v1/messages/send', json={
            'from_agent': 'dashboard', 'to': 'coder', 'type': 'request', 'subject': 's', 'body': 'b',
            'trigger': True}).raise_for_status()
        [request] = self.sql("SELECT id FROM agent_lifecycle_requests WHERE start_intent='automatic'")
        self.client.post(f'{LIFECYCLE}/claim', json={**HOST, 'capabilities': ['automatic-start-v1']}).raise_for_status()
        self.assertNotIn('left', self.prepare(request['id'])['argv'])

    def test_a_reset_refused_before_it_prepared_a_launch_keeps_the_conversation(self):
        self.converse('saved')
        request_id = self.queue('restart', freshContext=True)
        self.client.post(f'{LIFECYCLE}/{request_id}/result', json={
            **HOST, 'status': 'refused', 'outcome': 'lifetime-moved', 'resultLifetime': None,
            'finishedAt': '2026-12-27T00:00:00Z'}).raise_for_status()
        self.assertEqual(self.pin(), ('saved', '', 'saved'))

    def test_a_repeated_prepare_does_not_forget_the_new_conversation(self):
        self.converse('left')
        request_id = self.queue('restart', freshContext=True)
        launch = self.prepare(request_id)
        self.register(bridge='second', terminal=launch['terminalId'])
        self.beat('new', 'second')
        self.assertEqual(self.prepare(request_id), launch)
        self.assertEqual(self.pin(), ('new', '', 'new'))

    def test_another_runtimes_empty_registration_still_clears_its_handle(self):
        self.client.post('/api/v1/agents', json={
            'agentId': 'other', 'role': 'coder', 'runtime': 'codex', 'sessionMode': 'managed', 'launchMode': 'managed',
            'sessionHandle': 'thread', 'machineId': A['machine'], 'bridgeId': 'b1', 'cwd': '/work'}).raise_for_status()
        self.client.post('/api/v1/agents', json={
            'agentId': 'other', 'role': 'coder', 'runtime': 'codex', 'sessionMode': 'managed', 'launchMode': 'managed',
            'machineId': A['machine'], 'bridgeId': 'b1', 'cwd': '/work'}).raise_for_status()
        self.assertEqual(self.sql("SELECT session_handle FROM agents WHERE id='other'"), [{'session_handle': ''}])
