"""A channel's wake policy governs dispatch, never storage."""
import asyncio
from contextlib import closing
import sqlite3

from service.db import init_db
from service.tests._base import FastApiTestCase


class ChannelWakePolicy(FastApiTestCase):
    def post(self, path, **body):
        response = self.client.post('/api/v1/' + path, json=body)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def channel(self):
        self.post('channels', name='review', createdBy='owner')
        for member in ('named', 'quiet', 'always'):
            self.post('agents', agentId=member, role='coder', runtime='claude-code',
                      bridgeId='bridge-' + member, sessionMode='resident', runtimeConfig={'channelEnabled': True})
            self.post('channels/review/join', agentId=member)
        self.policy('all', 'owner', 'always')

    def policy(self, wake, by, member=None, status=200):
        response = self.client.patch('/api/v1/channels/review', json=dict(wakePolicy=wake, requestedBy=by, agentId=member))
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def send(self, body='Review this change', sender='owner', **options):
        return self.post('channels/review/send', channel='review', from_agent=sender, body=body, **options)

    def asked(self, **options):
        """Who a post asks to wake. These agents are not running, so the service lists some as not started."""
        post = self.send(**options)
        return sorted({run['targetAgentId'] for run in post['dispatchRuns'] + post['notStarted']})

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

    def test_a_new_channel_starts_with_mentions_and_tells_a_writer_who_named_nobody(self):
        self.channel()
        self.policy('channel', 'owner', 'always')
        stored = self.client.get('/api/v1/channels/review').json()
        self.assertEqual((stored['wakePolicy'], stored['memberWakePolicies']), ('mentions', {}))
        unheard = self.send(type='request')
        self.assertEqual((unheard['dispatchRuns'], unheard['notStarted']), ([], []))
        self.assertEqual(unheard['warnings'], ['No member was woken; the post waits in their inboxes. '
                                               'If someone has to act on it, name them in mention (ids or "all").'])
        heard = self.send(body='Named now', mention=['named'])
        self.assertEqual([run['targetAgentId'] for run in heard['dispatchRuns']], ['named'])
        self.assertNotIn('warnings', heard)
        shown = {post['id']: post['dispatchRequested'] for post in self.client.get('/api/v1/channels/review').json()['messages']}
        self.assertEqual((shown[unheard['messageId']], shown[heard['messageId']]), (False, True))
        self.assertNotIn('warnings', self.send(silent=True))

    def test_an_answer_wakes_the_one_who_asked_without_a_mention(self):
        self.channel()
        self.policy('channel', 'owner', 'always')
        request = self.send(sender='quiet', type='request', mention=['named'])['messageId']
        for post in (request, f'{request}-named'):
            answer = self.send(body=f'Answer to {post}', sender='named', type='response', inReplyTo=post)
            self.assertEqual([run['targetAgentId'] for run in answer['dispatchRuns']], ['quiet'])
            self.assertNotIn('warnings', answer)
        self.assertEqual(self.asked(body='With a mention', sender='named', inReplyTo=request, mention=['always']), ['always', 'quiet'])
        self.assertEqual(self.asked(body='Silent', sender='named', inReplyTo=request, silent=True), [])
        self.assertEqual(self.asked(body='To myself', sender='quiet', inReplyTo=request), [])
        self.post('channels/review/leave', agentId='quiet')
        unheard = self.send(body='The asker left', sender='named', inReplyTo=request)
        self.assertEqual((unheard['dispatchRuns'], len(unheard['warnings'])), ([], 1))

    def test_an_answer_to_the_operator_is_not_reported_as_unheard(self):
        self.channel()
        self.policy('channel', 'owner', 'always')
        self.post('channels/review/join', agentId='dashboard')
        request = self.send(sender='dashboard', type='request', mention='all')['messageId']
        answer = self.send(body='Done', sender='named', type='response', inReplyTo=request)
        self.assertEqual(answer['dispatchRuns'], [])
        self.assertNotIn('warnings', answer)

    def test_a_post_with_no_agent_to_wake_has_no_warning(self):
        self.post('channels', name='review', createdBy='owner')
        self.post('channels/review/join', agentId='dashboard')
        self.assertNotIn('warnings', self.send())

    def test_the_channels_policy_reaches_every_member_without_its_own_at_once(self):
        self.channel()
        self.assertEqual(self.asked(), ['always'])
        self.policy('mentions', 'quiet', 'quiet')
        self.policy('all', 'owner')
        self.assertEqual(self.asked(body='To all'), ['always', 'named'])
        listed = self.client.get('/api/v1/channels').json()['channels'][0]
        self.assertEqual((listed['wakePolicy'], listed['memberWakePolicies']), ('all', {'always': 'all', 'quiet': 'mentions'}))
        self.policy('channel', 'quiet', 'quiet')
        self.assertEqual(self.asked(body='Given back'), ['always', 'named', 'quiet'])
        self.policy('mentions', 'dashboard')
        self.assertEqual(self.asked(body='The operator quietened it'), ['always'])

    def test_only_the_creator_the_operator_or_the_member_itself_sets_a_policy(self):
        self.channel()
        before = self.client.get('/api/v1/channels/review').json()
        denied = self.policy('all', 'quiet', status=403)
        self.assertEqual(denied['detail'],
                         "Only its creator 'owner' or the operator can set #review's wake policy. A member can set its own: pass its id as agentId")
        self.policy('all', 'quiet', 'named', status=403)
        self.assertEqual(self.policy('channel', 'owner', status=422)['detail'],
                         "wakePolicy 'channel' needs agentId: it makes that member follow the channel again")
        self.policy('all', 'owner', 'outsider', status=404)
        self.policy('all', '', status=422)
        self.assertEqual(self.client.get('/api/v1/channels/review').json(), before)
        self.policy('all', 'dashboard', 'named')
        self.assertEqual(self.asked(), ['always', 'named'])

    def test_the_retired_level_fields_are_refused_rather_than_ignored(self):
        self.channel()
        for path, body in (('channels', dict(name='other', createdBy='owner', defaultNotify='all')),
                           ('channels/review/join', dict(agentId='named', requestedBy='named', notify='all'))):
            self.assertEqual(self.client.post('/api/v1/' + path, json=body).status_code, 422)
        self.assertEqual([c['name'] for c in self.client.get('/api/v1/channels').json()['channels']], ['review'])

    def test_unknown_mention_is_refused_before_any_copy_or_run_is_written(self):
        self.channel()
        response = self.client.post('/api/v1/channels/review/send', json=dict(
            channel='review', from_agent='owner', body='Not posted', mention=['named', 'outsider']))
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()['detail'], 'Only channel members can be mentioned')
        with closing(sqlite3.connect(self._db_path)) as db:
            self.assertEqual(db.execute("SELECT id FROM messages WHERE body='Not posted'").fetchall(), [])
            self.assertEqual(db.execute('SELECT id FROM dispatch_runs').fetchall(), [])

    def test_a_channel_from_before_levels_wakes_everyone_after_reopening(self):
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
        self.assertEqual(self.asked(), ['new', 'old'])

    def test_stored_levels_wake_the_same_members_after_the_migration_and_follow_the_channel(self):
        with closing(sqlite3.connect(self._db_path)) as db:
            db.executescript('''DROP TABLE channel_members; DROP TABLE channels;
                CREATE TABLE channels(name TEXT PRIMARY KEY, default_notify TEXT NOT NULL DEFAULT 'all',
                                      description TEXT, created_by TEXT, created_at TEXT);
                CREATE TABLE channel_members(channel_name TEXT, agent_id TEXT, joined_at TEXT,
                                             notify TEXT NOT NULL DEFAULT 'all', PRIMARY KEY(channel_name, agent_id));
                INSERT INTO channels VALUES ('review', 'all', '', 'owner', 'then'), ('quiet', 'mentions', '', 'owner', 'then');
                INSERT INTO channel_members VALUES ('review', 'owner', 'then', 'all'), ('review', 'old', 'then', 'all'),
                    ('review', 'chose', 'then', 'mentions'), ('quiet', 'loud', 'then', 'all'), ('quiet', 'old', 'then', 'mentions');''')
        for _ in range(2):
            asyncio.run(init_db(self._db_path))
            channels = {c['name']: (c['wakePolicy'], c['memberWakePolicies'])
                        for c in self.client.get('/api/v1/channels').json()['channels']}
            self.assertEqual(channels, {'review': ('all', {'chose': 'mentions'}), 'quiet': ('mentions', {'loud': 'all'})})
        self.assertEqual(self.asked(), ['old'])
        self.policy('mentions', 'owner')
        self.assertEqual(self.asked(body='Now quiet'), [])
