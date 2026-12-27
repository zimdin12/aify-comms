"""A resident's resume command follows its registered bridge, not the last process to exit."""

import sqlite3
from contextlib import closing

from service.tests._base import FastApiTestCase


class ResidentClaudeResumeTests(FastApiTestCase):
    def setUp(self):
        super().setUp()
        self.client.post('/api/v1/environments/heartbeat', json={
            'id': 'local:test', 'machineId': 'linux:test', 'label': 'Test', 'os': 'linux',
            'kind': 'local', 'bridgeId': 'host', 'runtimes': [{'runtime': 'claude-code'}],
        }).raise_for_status()
        self.register('prior')

    def register(self, handle):
        self.client.post('/api/v1/agents', json={
            'agentId': 'reader', 'role': 'tester', 'runtime': 'claude-code', 'sessionMode': 'resident',
            'sessionHandle': handle, 'machineId': 'linux:test', 'bridgeId': 'owner', 'autoRegister': True,
        }).raise_for_status()

    def beat(self, handle, bridge='owner'):
        response = self.client.patch('/api/v1/agents/reader/session-handle', json={
            'requestedBy': 'bridge-heartbeat', 'bridgeId': bridge, 'sessionHandle': handle,
        })
        response.raise_for_status()
        return response.json()

    def pins(self):
        with closing(sqlite3.connect(self._db_path)) as db:
            return dict(db.execute("""
                SELECT 'agent', session_handle FROM agents WHERE id='reader'
                UNION ALL SELECT 'bridge', session_handle FROM bridge_instances WHERE id='owner'
                UNION ALL SELECT CASE WHEN id='history' THEN id ELSE 'live' END, session_handle
                          FROM agent_sessions WHERE agent_id='reader'
            """))

    def test_empty_start_preserves_the_last_conversation(self):
        before = dict(agent='prior', bridge='prior', live='prior')
        assert self.pins() == before
        self.register('')
        assert self.pins() == before
        self.beat('')
        assert self.pins() == before

    def test_next_prompt_repairs_a_bad_pin_without_rewriting_history(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute("UPDATE agent_sessions SET id='history', status='stopped', ended_at=last_seen")
        self.register('bad-pin')
        before = dict(agent='bad-pin', bridge='bad-pin', live='bad-pin', history='prior')
        assert self.pins() == before
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute("UPDATE agent_sessions SET last_seen='2099-01-01T00:00:00Z' WHERE id='history'")
        assert self.beat('wrong', 'refused')['ignored']
        assert self.pins() == before
        self.beat('recovered')
        assert self.pins() == dict(agent='recovered', bridge='recovered', live='recovered', history='prior')

    def test_resume_updates_the_owning_bridge(self):
        self.beat('resumed')
        assert self.pins() == dict(agent='resumed', bridge='resumed', live='resumed')

    def test_a_registered_sidecar_does_not_own_the_resident_conversation(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute("""INSERT INTO bridge_instances (id, agent_id, runtime, session_mode, machine_id,
                          bridge_kind, registered_at, last_seen, session_handle)
                          SELECT 'sidecar', agent_id, runtime, session_mode, machine_id,
                                 'channel-sidecar', registered_at, last_seen, ''
                          FROM bridge_instances WHERE id='owner'""")
        before = self.pins()
        assert self.beat('wrong', 'sidecar').get('ignored')
        assert self.pins() == before
