"""Channel notice levels govern dispatch, never storage."""
import asyncio
from contextlib import closing
import sqlite3

from service.db import init_db
from service.tests._base import FastApiTestCase


class ChannelNoticeLevels(FastApiTestCase):
    def post(self, path, **body):
        response = self.client.post('/api/v1/' + path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def channel(self):
        self.post('channels', name='review', createdBy='owner', defaultNotify='mentions')
        for member in ('named', 'quiet', 'always'):
            self.post('agents', agentId=member, role='coder', runtime='claude-code',
                      bridgeId='bridge-' + member, sessionMode='resident', runtimeConfig={'channelEnabled': True})
            self.post('channels/review/join', agentId=member)
        self.post('channels/review/join', agentId='always', requestedBy='owner', notify='all')

    def send(self, **options):
        return self.post('channels/review/send', channel='review', from_agent='owner',
                         body='Review this change', **options)

    def test_only_selected_members_get_a_run_a_replay_request_and_a_contract(self):
        self.channel()
        result = self.send(type='request', mention=['named', 'named'])
        self.assertCountEqual(result['recipients'], ['named', 'quiet', 'always'])
        self.assertCountEqual([run['targetAgentId'] for run in result['dispatchRuns']], ['named', 'always'])
        with closing(sqlite3.connect(self._db_path)) as db:
            copies = dict(db.execute('SELECT to_agent, dispatch_requested FROM messages '
                                     'WHERE channel = ? AND from_agent = ? AND to_agent IS NOT NULL',
                                     ('review', 'owner')))
        self.assertEqual(copies, {'named': 1, 'quiet': 0, 'always': 1})
        inbox = self.client.get('/api/v1/messages/inbox/quiet?peek=true').json()
        self.assertIn(result['messageId'] + '-quiet', [msg['id'] for msg in inbox['messages']])
        contracts = self.client.get('/api/v1/contracts?category=channel').json()['contracts']
        self.assertCountEqual([c['targetAgentId'] for c in contracts if c['requireReply']], ['named', 'always'])

    def test_completion_and_later_mention_all_leave_the_earlier_quiet_copy_unread(self):
        self.channel()

        expected_receipts = set()

        def complete(post, targets):
            self.assertCountEqual([run['targetAgentId'] for run in post['dispatchRuns']], targets)
            # Bypass claim, which normally writes its own receipts, to isolate completion.
            receipts = 'SELECT message_id, agent_id FROM read_receipts'
            with closing(sqlite3.connect(self._db_path)) as db, db:
                self.assertEqual(set(db.execute(receipts)), expected_receipts)
                for run in post['dispatchRuns']:
                    updated = db.execute("UPDATE dispatch_runs SET status='completed' WHERE id=? AND status='queued'",
                                         (run['runId'],))
                    self.assertEqual(updated.rowcount, 1)
                expected_receipts.update((post['messageId'] + '-' + member, member) for member in targets)
                self.assertEqual(set(db.execute(receipts)), expected_receipts)

        first = self.send(type='request', mention=['named'])
        complete(first, ['named', 'always'])
        asyncio.run(init_db(self._db_path))
        complete(self.send(type='review', mention='all'), ['named', 'always', 'quiet'])
        for member in ('named', 'always', 'quiet'):
            inbox = self.client.get(f'/api/v1/messages/inbox/{member}?peek=true').json()
            expected = [first['messageId'] + '-quiet'] if member == 'quiet' else []
            self.assertEqual([msg['id'] for msg in inbox['messages']], expected)
            self.assertEqual((inbox['unreadTotal'], inbox['failedTotal']), (len(expected), 0))

    def test_all_selects_everyone_but_never_overrides_silent(self):
        self.channel()
        self.assertEqual(self.send(mention='all', silent=True)['dispatchRuns'], [])
        runs = self.send(mention='all', type='review')['dispatchRuns']
        self.assertCountEqual([r['targetAgentId'] for r in runs if r['requireReply']], ['always', 'quiet', 'named'])

    def test_owner_and_self_can_change_level_but_an_unrelated_member_cannot(self):
        self.channel()
        path = 'channels/review/join'
        self.post(path, agentId='named', requestedBy='named', notify='all')
        self.post(path, agentId='always', requestedBy='owner', notify='mentions')
        self.post(path, agentId='named')
        denied = self.client.post('/api/v1/' + path, json=dict(agentId='named', requestedBy='quiet', notify='mentions'))
        self.assertEqual(denied.status_code, 403, denied.text)
        self.assertEqual(denied.json()['detail'], 'Only the member or channel owner can set the notice level')
        self.assertEqual([r['targetAgentId'] for r in self.send()['dispatchRuns']], ['named'])

    def test_unknown_mention_is_refused_before_any_copy_or_run_is_written(self):
        self.channel()
        response = self.client.post('/api/v1/channels/review/send', json=dict(
            channel='review', from_agent='owner', body='Not posted', mention=['named', 'outsider']))
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()['detail'], 'Only channel members can be mentioned')
        with closing(sqlite3.connect(self._db_path)) as db:
            self.assertEqual(db.execute("SELECT id FROM messages WHERE body='Not posted'").fetchall(), [])
            self.assertEqual(db.execute('SELECT id FROM dispatch_runs').fetchall(), [])

    def test_old_channel_and_new_joiners_default_to_all_after_reopening(self):
        with closing(sqlite3.connect(self._db_path)) as db:
            db.executescript('''DROP TABLE channel_members; DROP TABLE channels;
                CREATE TABLE channels(name TEXT PRIMARY KEY, description TEXT, created_by TEXT, created_at TEXT);
                CREATE TABLE channel_members(channel_name TEXT, agent_id TEXT, joined_at TEXT,
                                             PRIMARY KEY(channel_name, agent_id));
                INSERT INTO channels VALUES ('review', '', 'owner', 'then');
                INSERT INTO channel_members VALUES ('review', 'owner', 'then'), ('review', 'old', 'then');''')
        asyncio.run(init_db(self._db_path))
        self.post('channels/review/join', agentId='new')
        asyncio.run(init_db(self._db_path))
        result = self.send()
        self.assertCountEqual([r['targetAgentId'] for r in result['notStarted']], ['old', 'new'])
        with closing(sqlite3.connect(self._db_path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM channel_members WHERE notify='all'").fetchone()[0], 3)
