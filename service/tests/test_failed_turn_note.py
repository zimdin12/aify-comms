"""A failure belongs only to the current blocked word, not the next turn or a stale publisher."""
from service.tests import env_records
from service.tests._base import FastApiTestCase


class FailedTurnNote(FastApiTestCase):
    def test_only_the_current_failure_supplies_a_note(self):
        name = 'failed-turn'
        self.client.post('/api/v1/agents', json={'agentId': name, 'role': 'coder', 'runtime': 'claude-code'}).raise_for_status()

        def show(state, cause, busy=False):
            record = env_records.record(name, busy=busy, state=state)
            record['stateCause'] = cause
            env_records.report(self, name, records={name: record})
            agent = self.client.get(f'/api/v1/agents/{name}').json()['agent']
            return agent['status'], agent['statusNote']

        self.assertEqual(show('blocked', 'folder-trust'), ('blocked', ''))
        failure = 'turn-failed: API error: no capacity'
        self.assertEqual(show('blocked', failure), ('blocked', 'API error: no capacity'))
        self.assertEqual(show('blocked', 'turn-failed: another error'), ('blocked', 'another error'))
        self.assertEqual(show('working', 'turn-open', True), ('working', ''))
        self.assertEqual(show('idle', failure), ('online', ''))
        self.assertEqual(show('blocked', 'turn-open', True), ('blocked', ''))
        show('blocked', failure)
        env_records.publish_state(self, env_records.TEST_HOST, env_records.INSTANCE, 'unavailable', 'lost')
        stale = self.client.get(f'/api/v1/agents/{name}').json()['agent']
        self.assertEqual(stale['status'], 'unknown')
        self.assertNotIn('no capacity', stale['statusNote'])
