"""A completed dispatch reaches its own recipient; an attempted dispatch is not a read."""
import asyncio
from contextlib import closing
import sqlite3

from service.db import init_db
from service.tests._base import FastApiTestCase


class InboxDeliveryOutcomes(FastApiTestCase):
    def setUp(self):
        super().setUp()
        for agent in ('reader', 'peer'):
            self.client.post('/api/v1/agents', json={
                'agentId': agent, 'role': 'coder', 'runtime': 'hermes', 'sessionMode': 'managed',
            }).raise_for_status()

    def sql(self, query, *params):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            return db.execute(query, params).fetchall()

    def message(self, mid, to='reader'):
        self.sql("INSERT INTO messages(id, from_agent, to_agent, type, subject, body, timestamp) "
                 "VALUES (?, 'sender', ?, 'info', ?, 'body', 1700000000000)", mid, to, mid)

    def attempt(self, rid, mid, status):
        self.sql("INSERT INTO dispatch_runs(id, message_id, from_agent, target_agent, status, requested_at) "
                 "VALUES (?, ?, 'sender', 'reader', ?, '2026-01-01T00:00:00Z')", rid, mid, status)

    def inbox(self, category):
        response = self.client.get('/api/v1/messages/inbox/reader', params={'filter': category, 'peek': 'true'})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_upgrade_fills_only_missing_completed_receipts_once(self):
        # Reproduce pre-upgrade storage, before the completion triggers existed.
        for name in ('receipt_on_completed_insert', 'receipt_on_completed_update'):
            self.sql(f'DROP TRIGGER IF EXISTS {name}')
        for mid in ('first', 'second', 'earned', 'failed'):
            self.message(mid)
        self.attempt('one', 'first', 'completed')
        self.sql("INSERT INTO dispatch_run_items VALUES ('second', 'one')")
        self.attempt('two', 'earned', 'completed')
        self.sql("INSERT INTO read_receipts VALUES ('earned', 'reader', 'before')")
        self.attempt('three', 'failed', 'failed')
        with self.assertLogs('service.db', level='INFO') as logs:
            asyncio.run(init_db(self._db_path))
        self.assertIn('backfilled 2', ' '.join(logs.output))
        self.assertCountEqual(self.sql('SELECT message_id FROM read_receipts'), [('first',), ('second',), ('earned',)])
        self.assertEqual(self.sql("SELECT read_at FROM read_receipts WHERE message_id='earned'"), [('before',)])
        self.client.post('/api/v1/messages/first/read', json={'agentId': 'reader', 'read': False}).raise_for_status()
        before = self.sql('SELECT * FROM read_receipts ORDER BY message_id')
        self.assertEqual(len(before), 2)
        with self.assertLogs('service.db', level='INFO') as logs:
            asyncio.run(init_db(self._db_path))
        self.assertIn('backfilled 0', ' '.join(logs.output))
        self.assertEqual(self.sql('SELECT * FROM read_receipts ORDER BY message_id'), before)

    def test_completed_failed_and_never_dispatched_are_separate(self):
        for mid in ('done', 'failed', 'waiting'):
            self.message(mid)
        self.attempt('one', 'done', 'running')
        self.attempt('two', 'failed', 'failed')
        self.sql("UPDATE dispatch_runs SET status='completed' WHERE id='one'")
        for entry in (self.client.get('/api/v1/agents').json()['agents']['reader'],
                      self.client.get('/api/v1/agents/reader').json()['agent']):
            self.assertEqual(entry['unread'], 1)
            self.assertEqual(entry['failedDeliveries'], 1)
        for category, expected in [('read', 'done'), ('unread', 'waiting'), ('failed', 'failed')]:
            result = self.inbox(category)
            self.assertEqual([m['id'] for m in result['messages']], [expected])
            self.assertEqual((result['unreadTotal'], result['failedTotal']), (1, 1))

    def test_merged_sources_are_scoped_to_the_target_and_success_wins_over_retry(self):
        self.message('first')
        self.message('merged')
        self.message('foreign', 'peer')
        self.attempt('run', 'first', 'running')
        for mid in ('merged', 'foreign'):
            self.sql("INSERT INTO dispatch_run_items(message_id, run_id) VALUES (?, 'run')", mid)
        self.sql("UPDATE dispatch_runs SET status='completed' WHERE id='run'")
        self.attempt('retry', 'merged', 'failed')
        self.assertCountEqual(self.sql('SELECT message_id, agent_id FROM read_receipts'),
                              [('first', 'reader'), ('merged', 'reader')])
        self.assertEqual(self.inbox('failed')['total'], 0)
        self.assertEqual(self.client.get('/api/v1/agents/peer').json()['agent']['unread'], 1)

    def test_failure_after_claim_is_visible_and_a_later_success_clears_it(self):
        self.message('item')
        self.attempt('claim', 'item', 'failed')
        self.sql("UPDATE dispatch_runs SET claimed_at='2026-01-01T00:00:01Z' WHERE id='claim'")
        self.sql("INSERT INTO read_receipts VALUES ('item','reader','2026-01-01T00:00:01Z')")
        self.assertEqual(self.inbox('failed')['total'], 1)
        self.attempt('retry', 'item', 'completed')
        self.assertEqual(self.inbox('failed')['total'], 0)
        self.assertEqual(self.sql('SELECT read_at FROM read_receipts'), [('2026-01-01T00:00:01Z',)])

    def test_a_retry_awaiting_its_reply_hides_the_failure_until_it_fails_too(self):
        self.message('item')
        self.attempt('first', 'item', 'failed')
        self.attempt('cancelled', 'item', 'cancelled')
        self.assertEqual(self.inbox('failed')['failedTotal'], 1)
        # A channel session keeps a run delivered while the reply is owed: in flight, not failed.
        self.attempt('retry', 'item', 'delivered')
        self.sql("UPDATE dispatch_runs SET execution_mode='channel', require_reply=1 WHERE id='retry'")
        result = self.inbox('failed')
        self.assertEqual((result['messages'], result['failedTotal']), ([], 0))
        self.assertEqual(self.sql('SELECT * FROM read_receipts'), [], 'delivery is not a read')
        self.sql("UPDATE dispatch_runs SET status='failed' WHERE id='retry'")
        result = self.inbox('failed')
        self.assertEqual(([m['id'] for m in result['messages']], result['failedTotal']), (['item'], 1))
