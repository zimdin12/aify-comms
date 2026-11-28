"""The fleet projection retains both action candidates, but no exits, stops or obsolete definitions."""
from service.tests._base import FastApiTestCase
from service.tests import test_agent_lifecycle_requests as fixtures

A = fixtures.A


class LatestLaunchHistory(FastApiTestCase):
    sql = fixtures.LifecycleRequests.sql

    def test_the_existing_history_route_can_return_one_candidate_per_start_action(self):
        path = '/api/v1/agent-lifecycle-requests/history/spawns'
        view = f'{path}?view=latest-launches'
        self.assertEqual(self.client.get(view).json(), {'ok': True, 'requests': []})
        self.sql('''INSERT INTO agent_definitions
            (agent_id, machine_id, store_id, incarnation, revision, definition_digest, body, available, updated_at)
            VALUES ('coder', ?, 's1', 2, 5, '', '{}', 1, ''), ('other', ?, 's1', 2, 5, '', '{}', 1, '')''',
            (A['machine'], A['machine']))
        for key, agent, action, status, incarnation, day in (
            ('old-start', 'coder', 'start', 'failed', 2, 1),
            ('start', 'coder', 'start', 'done', 2, 2),
            ('restart', 'coder', 'restart', 'failed', 2, 3),
            ('stop', 'coder', 'stop', 'failed', 2, 4),
            ('superseded', 'coder', 'restart', 'failed', 1, 4),
            ('spawn', 'coder', 'spawn', 'done', 2, 5),
            ('another', 'other', 'start', 'pending', 2, 6),
        ):
            self.sql('''INSERT INTO agent_lifecycle_requests
                (id, agent_id, machine_id, store_id, expected_incarnation, expected_revision,
                 action, requested_by, intent, brief, status, outcome, created_at, finished_at)
                VALUES (?, ?, ?, 's1', ?, 5, ?, 'peer', '{}', 'private brief', ?, ?, ?, '')''',
                (key, agent, A['machine'], incarnation, action, status, 'exit 78' if status == 'failed' else '',
                 f'2026-11-0{day}T12:00:00Z'))
        response = self.client.get(view)
        self.assertEqual(response.status_code, 200, response.text)
        rows = response.json()['requests']
        self.assertEqual([r['id'] for r in rows], ['another', 'restart', 'start'])
        self.assertEqual(rows[1], dict(id='restart', agentId='coder', machineId=A['machine'],
            action='restart', status='failed', outcome='exit 78', createdAt='2026-11-03T12:00:00Z', finishedAt=''))
        self.assertEqual([r['id'] for r in self.client.get(path).json()['requests']], ['spawn'])
        self.assertEqual(self.client.get(f'{path}?view=unknown').status_code, 422)
