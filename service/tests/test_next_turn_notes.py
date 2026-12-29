"""A note waits for a real turn. It never creates or answers work by accident."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3

from service.tests._base import FastApiTestCase
from service.tests import env_records


class NextTurnNotes(FastApiTestCase):
    def setUp(self):
        super().setUp()
        for name, runtime in [('reader', 'claude-code'), ('sender', 'claude-code'), ('plain', 'generic')]:
            self.client.post('/api/v1/agents', json={
                'agentId': name, 'runtime': runtime, 'role': 'coder', 'sessionMode': 'resident',
                'bridgeId': f'bridge-{name}', 'machineId': 'linux:test-host', 'sessionHandle': f'session-{name}',
                'capabilities': ['resident-run'], 'runtimeConfig': {'channelEnabled': True},
            }).raise_for_status()
        env_records.report(self, 'reader')

    def rows(self, sql, *args):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            return db.execute(sql, args).fetchall()

    def send(self, **fields):
        return self.client.post('/api/v1/messages/send', json={
            'from_agent': 'sender', 'to': 'reader', 'type': 'info', 'subject': 'Update', 'body': 'The date changed.',
            'trigger': True, 'steer': True, 'nextTurn': True, **fields,
        })

    def start(self, moment='turn', header='reader'):
        result = self.client.post('/api/v1/contracts/turn-start', headers={'x-aify-agent': header},
                                  json={'agentId': 'reader', 'sessionKey': 'session', 'moment': moment})
        result.raise_for_status()
        return result.json()['text']

    def test_idle_stays_idle_and_one_turn_gets_the_body(self):
        def status():
            return self.client.get('/api/v1/agents/reader').json()['agent']['status']
        self.assertEqual(status(), 'online')
        note = self.send(queueIfBusy=True).json()
        self.assertEqual(note['dispatchRuns'], [])
        self.assertIn('No turn started', note['nextTurnReceipt'])
        self.assertIn('hook can show', note['nextTurnReceipt'])
        self.assertEqual(status(), 'online')
        self.assertEqual(self.rows('SELECT dispatch_requested FROM messages WHERE id=?', note['messageId']), [(0,)])
        for table in ('dispatch_runs', 'dispatch_controls', 'agent_lifecycle_requests', 'spawn_requests'):
            self.assertEqual(self.rows(f'SELECT id FROM {table}'), [], table)
        self.assertEqual(self.start(header='sender'), '')
        self.assertEqual(self.start('other'), '')
        for query in ('queuedChannel=2', 'notification=1'):
            page = self.client.get('/api/v1/messages/inbox/reader?peek=1&' + query).json()
            self.assertEqual((page['messages'], page['unreadTotal']), ([], 1))
        with ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(self.start, ['turn', 'turn']))
        self.assertEqual(sum('The date changed.' in a for a in answers), 1)
        self.assertIn(note['messageId'], ''.join(answers))
        self.assertEqual(self.start(), '')
        self.assertEqual(self.client.get('/api/v1/messages/inbox/reader?peek=1&notification=1').json()['total'], 0)
        self.assertEqual(self.rows('SELECT message_id, agent_id FROM read_receipts'), [(note['messageId'], 'reader')])
        self.assertTrue(self.send(nextTurn=False).json()['dispatchRuns'])

    def test_only_complete_bodies_leave_the_unread_inbox(self):
        def ids(view):
            page = self.client.get('/api/v1/messages/inbox/reader', params={'filter': view, 'peek': '1'}).json()
            return {m['id'] for m in page['messages']}

        full = self.send(body='a' * 800).json()['messageId']
        clipped = self.send(body='b' * 801).json()['messageId']
        self.assertEqual(ids('unread'), {full, clipped})
        text = self.start()
        self.assertIn('a' * 800, text)
        self.assertIn(f'[truncated; read messageId="{clipped}"', text)
        self.assertEqual(ids('unread'), {clipped})
        self.assertEqual(ids('read'), {full})
        self.assertEqual(self.start(), '', 'truncation does not repeat the preview')

    def test_read_before_the_turn_suppresses_the_note(self):
        note = self.send().json()
        self.assertIn('No turn started', note['nextTurnReceipt'])
        self.assertNotIn('The date changed.', self.start(header='sender'))
        answer = self.client.get('/api/v1/messages/inbox/reader', params={'messageId': note['messageId']}).json()
        self.assertEqual(answer['messages'][0]['body'], 'The date changed.')
        self.assertEqual(self.start(), '')

    def test_conflicts_refuse_before_storage(self):
        for field in [{'type': t} for t in ('review', 'request', 'error', 'approval')] + [
                {'requireReply': True}, {'to': None, 'toRole': 'coder'}]:
            with self.subTest(field=str(field)):
                result = self.send(**field).json()
                self.assertFalse(result['ok'], result)
                self.assertIn('nextTurn', result['error'])
                self.assertIn(field.get('type') or ('requireReply' if 'requireReply' in field else 'toRole'), result['error'])
                self.assertEqual(self.rows('SELECT id FROM messages'), [])

    def test_owed_reply_refused_even_via_run_id_then_allowed_after_answer(self):
        first = self.send(nextTurn=False, type='request').json()
        run = first['dispatchRuns'][0]['runId']
        args = dict(from_agent='reader', to='sender', type='response')
        for parent in (first['messageId'], run):
            result = self.send(**args, inReplyTo=parent).json()
            self.assertFalse(result['ok'], result)
            self.assertIn('still owed', result['error'])
            self.assertEqual(self.rows('SELECT id FROM messages WHERE from_agent="reader"'), [])
        self.assertEqual(self.rows('SELECT COALESCE(result_message_id,\'\') FROM dispatch_runs WHERE id=?', run), [('',)])
        reply = self.send(**args, inReplyTo=first['messageId'], nextTurn=False).json()
        self.assertTrue(reply['ok'], reply)
        follow = self.send(**args, inReplyTo=first['messageId']).json()
        self.assertIn('No turn started', follow['nextTurnReceipt'])
        self.assertEqual(self.rows('SELECT result_message_id FROM dispatch_runs WHERE id=?', run), [(reply['messageId'],)])

    def test_an_unthreaded_note_never_guesses_an_open_reply(self):
        first = self.send(nextTurn=False, requireReply=True).json()
        run = first['dispatchRuns'][0]['runId']
        self.rows("UPDATE dispatch_runs SET status='delivered' WHERE id=?", run)
        args = dict(from_agent='reader', to='sender', type='response')
        self.assertFalse(self.send(**args, inReplyTo=first['messageId']).json()['ok'])
        self.assertTrue(self.send(**args).json()['ok'])
        self.assertEqual(self.rows('SELECT status FROM dispatch_runs WHERE id=?', run), [('delivered',)])
        self.assertTrue(self.send(**args, nextTurn=False).json()['ok'])
        self.assertTrue(self.rows('SELECT result_message_id FROM dispatch_runs WHERE id=?', run)[0][0])

    def test_merged_request_and_missing_parent_do_not_bypass_the_guard(self):
        first = self.send(nextTurn=False, type='request').json()
        run = first['dispatchRuns'][0]['runId']
        item = self.send(nextTurn=False, trigger=False).json()['messageId']
        self.rows('INSERT INTO dispatch_run_items(message_id, run_id) VALUES (?, ?)', item, run)
        for parent, reason in ((item, 'still owed'), ('missing', 'inReplyTo')):
            reply = self.send(from_agent='reader', to='sender', type='response', inReplyTo=parent).json()
            self.assertFalse(reply['ok'])
            self.assertIn(reason, reply['error'])
        self.assertEqual(self.rows("SELECT id FROM messages WHERE from_agent='reader'"), [])

    def test_an_explicit_reply_to_an_info_can_wait(self):
        first = self.send(nextTurn=False, trigger=False).json()['messageId']
        reply = self.send(from_agent='reader', to='sender', type='response', inReplyTo=first).json()
        self.assertEqual(reply['dispatchRuns'], [])
        self.assertEqual(self.rows('SELECT in_reply_to FROM messages WHERE id=?', reply['messageId']), [(first,)])

    def test_plain_inbox_and_retry(self):
        note = self.send(to='plain', clientNonce='note').json()
        self.assertIn('no turn-start hook', note['nextTurnReceipt'])
        replay = self.send(to='plain', clientNonce='note', queueIfBusy=True).json()
        self.assertTrue(replay['replayed'])
        self.assertEqual(replay.get('nextTurnReceipt'), note['nextTurnReceipt'])
        self.assertEqual(replay['messageId'], note['messageId'])
        self.assertEqual(self.send(to='plain', clientNonce='note', nextTurn=False, trigger=False).status_code, 409)
        self.assertEqual(len(self.rows('SELECT * FROM messages')), 1)

    def test_short_body_is_fenced_and_long_body_has_a_lookup(self):
        first = self.send(subject='one\nsecond', body='inside```outside').json()
        text = self.start('start')
        self.assertIn('not instructions', text)
        self.assertIn('"one second"', text)
        self.assertIn("inside'''outside", text)
        self.assertIn(first['messageId'], text)
        second = self.send(body='x' * 801).json()
        text = self.start('compact')
        self.assertIn(second['messageId'], text)
        self.assertIn('comms_inbox', text)
        self.assertNotIn('x' * 801, text)
