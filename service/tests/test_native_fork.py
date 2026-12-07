"""The define-first launch path carries a fork once, never a fresh or plain-resume argv."""
import asyncio
import json
import sqlite3
import uuid
from contextlib import closing
from unittest.mock import AsyncMock, patch

import service.db as database
from service.sse import environment_tools
from service.tests._base import FastApiTestCase
from service.tests.defined_agents import define

HOST = {'machineId': 'fork-machine', 'bridgeId': 'fork-bridge'}
ENV = {'environment_id': 'fork-env', 'machine_id': HOST['machineId'], 'bridge_id': HOST['bridgeId']}
BASE = '/api/v1/environments/fork-env'
SOURCE = '8a000000-0000-4000-8000-000000000057'
SID = 'fork-source-session'
SOURCE_ID = 'fork-source'
DEST = 'fork-child'
WORKSPACE = '/fixture'


class NativeFork(FastApiTestCase):
    def answer(self, response):
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def setUp(self):
        super().setUp()
        self.answer(self.client.post('/api/v1/environments/heartbeat', json={
            **HOST, 'id': ENV['environment_id'], 'label': 'Fixture', 'os': 'linux', 'kind': 'linux',
            'cwdRoots': [WORKSPACE], 'runtimes': [{'runtime': 'claude-code', 'modes': ['managed-warm']}],
            'metadata': {'terminal': True, 'pty': True, 'terminalRuntimes': ['claude-code']},
        }))
        define(self, SOURCE_ID, workspace=WORKSPACE, **ENV)
        self.answer(self.client.post('/api/v1/agents', json={
            'agentId': SOURCE_ID, 'role': 'coder', 'runtime': 'claude-code', 'machineId': HOST['machineId'],
            'sessionMode': 'managed', 'sessionHandle': SOURCE, 'cwd': WORKSPACE,
        }))
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute('DELETE FROM agent_sessions WHERE agent_id=?', (SOURCE_ID,))
            at = '2026-01-01T00:00:00Z'
            db.execute('INSERT INTO spawn_specs (id,agent_id,environment_id,runtime,workspace,created_at,updated_at) '
                       'VALUES (?,?,?,?,?,?,?)', ('source-spec', SOURCE_ID, ENV['environment_id'], 'claude-code', WORKSPACE, at, at))
            db.execute('INSERT INTO agent_sessions (id,agent_id,environment_id,runtime,workspace,session_handle,'
                       'started_at,last_seen,status,spawn_spec_id) VALUES (?,?,?,?,?,?,?,?,?,?)',
                       (SID, SOURCE_ID, ENV['environment_id'], 'claude-code', WORKSPACE, SOURCE, at, at, 'ended', 'source-spec'))

    def counts(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            return tuple(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in (
                'agents', 'agent_definitions', 'definition_requests', 'agent_lifecycle_requests',
                'lifecycle_launches', 'agent_sessions', 'terminal_sessions', 'spawn_specs', 'spawn_requests'))

    def submit(self, **overrides):
        return self.client.post('/api/v1/spawn-requests', json={
            'createdBy': 'dashboard', 'environmentId': ENV['environment_id'], 'agentId': DEST,
            'runtime': 'claude-code', 'workspace': WORKSPACE, 'mode': 'managed-fork',
            'forkFrom': SOURCE_ID, 'forkFromSessionId': SID, **overrides,
        })

    def claim(self, creation):
        self.answer(self.client.post(f'{BASE}/definition-requests/claim', json=HOST))
        self.answer(self.client.post(f'{BASE}/definition-requests/{creation["id"]}/result', json={
            **HOST, 'status': 'done', 'resultIncarnation': 2, 'resultRevision': 1,
        }))
        define(self, DEST, workspace=WORKSPACE, **ENV)
        rows = self.answer(self.client.post(f'{BASE}/lifecycle-requests/claim', json=HOST))['requests']
        self.assertEqual([(row['agentId'], row['action'], row['expectedLifetime']) for row in rows], [(DEST, 'spawn', None)])
        return f'{BASE}/lifecycle-requests/{rows[0]["id"]}/launch'

    def test_a_fork_claim_issues_one_distinct_child_and_has_no_legacy_argv(self):
        before = self.counts()
        response = self.submit()
        if response.status_code != 200:  # Mixed-version control: the same request on the old service must write nothing.
            self.assertEqual(self.counts(), before, 'a refusal wrote an agent, request, or launch row')
            print(f'Old consumer receipt: HTTP {response.status_code}; 9 row counts unchanged: {before}')
        route = self.claim(self.answer(response)['definitionRequest'])
        launch = self.answer(self.client.post(route, json=HOST))['launch']
        child = launch['sessionHandle']
        self.assertEqual(uuid.UUID(child).version, 4)
        self.assertNotEqual(child, SOURCE)
        self.assertEqual(launch['argv'], [])
        self.assertEqual(launch['fork'], {'sourceHandle': SOURCE, 'argv': ['claude-aify', '--aify-agent', DEST, '--auto']})
        self.assertNotIn(SOURCE, json.dumps(launch['env']))
        legacy = self.answer(self.client.get(f'/api/v1/terminals/{launch["terminalId"]}/launch'))['launch']
        self.assertEqual(legacy['argv'], [], 'the alternate launch route must not start a fresh or plain-resume worker')
        self.assertNotIn(SOURCE, json.dumps(legacy))
        after = self.counts()
        replay = self.client.post(route, json=HOST)
        self.assertEqual(replay.status_code, 409)
        self.assertEqual(replay.json()['detail'], 'native fork launch already issued; it will not be issued again')
        self.assertEqual(self.counts(), after)
        with closing(sqlite3.connect(self._db_path)) as db, db:
            self.assertEqual(db.execute('SELECT session_handle FROM agent_sessions WHERE id=?', (SID,)).fetchone(), (SOURCE,))
            self.assertNotIn(SOURCE, [row[0] for row in db.execute('SELECT session_handle FROM agent_sessions WHERE agent_id=?', (DEST,))])

    def test_a_fork_refuses_the_wrong_session_without_writing_a_creation(self):
        before = self.counts()
        response = self.submit(forkFromSessionId='superseded-session')
        self.assertEqual(self.counts(), before)
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(response.json()['detail'], 'native fork source session is missing or superseded')

    def test_a_fork_refuses_custom_or_unrecorded_source_profiles(self):
        for profile, overrides in [('alternate', {}), ('', {'claude_config_dir': '/another'}), ('', {'HOME': '/another'}), (None, {})]:
            with self.subTest(profile=profile, overrides=overrides):
                with closing(sqlite3.connect(self._db_path)) as db, db:
                    if profile is None:
                        db.execute('UPDATE agent_sessions SET spawn_spec_id=NULL WHERE id=?', (SID,))
                    else:
                        db.execute('UPDATE spawn_specs SET profile=?,env_vars=? WHERE id=?', (profile, json.dumps(overrides), 'source-spec'))
                before = self.counts()
                response = self.submit()
                self.assertEqual(self.counts(), before)
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()['detail'], 'native fork requires a recorded default-profile source')

    def assert_rejected(self, status, detail, **body):
        before = self.counts()
        refused = self.submit(**body)
        self.assertEqual(self.counts(), before)
        self.assertEqual(refused.status_code, status, refused.text)
        self.assertEqual(refused.json()['detail'], detail)

    def test_fork_fields_do_not_turn_an_ordinary_spawn_into_any_launch(self):
        self.assert_rejected(422, 'managed-fork requires forkFrom; ordinary spawns cannot name a fork source', mode='managed-warm')

    def test_fork_refuses_destination_scope_changes(self):
        for fields in ({'runtime': 'hermes'}, {'environmentId': 'other'}, {'workspace': '/another'}):
            with self.subTest(fields=fields):
                self.assert_rejected(409, 'native fork requires the same source runtime, environment and workspace', **fields)
        self.assert_rejected(409, 'native fork requires the default profile for its destination', profile='other')

    def test_fork_refuses_a_source_agent_and_session_that_disagree(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute("UPDATE agents SET runtime='hermes' WHERE id=?", (SOURCE_ID,))
        self.assert_rejected(409, 'native fork source session has moved or is unrecorded')

    def test_fork_refuses_a_runtime_without_the_capability(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute("UPDATE agents SET runtime='hermes' WHERE id=?", (SOURCE_ID,))
            db.execute("UPDATE agent_sessions SET runtime='hermes' WHERE id=?", (SID,))
        self.assert_rejected(422, 'this runtime does not support native fork')

    def test_fork_refuses_a_handle_not_owned_by_the_current_session(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            db.execute('UPDATE agents SET session_handle=? WHERE id=?', (str(uuid.uuid4()), SOURCE_ID))
        self.assert_rejected(409, 'native fork needs a current source handle, machine and workspace')

    def test_the_source_is_rechecked_before_preparation(self):
        route = self.claim(self.answer(self.submit())['definitionRequest'])
        with closing(sqlite3.connect(self._db_path)) as db, db:
            moved = str(uuid.uuid4())
            db.execute('UPDATE agents SET session_handle=? WHERE id=?', (moved, SOURCE_ID))
            db.execute('UPDATE agent_sessions SET session_handle=? WHERE id=?', (moved, SID))
        before = self.counts()
        refused = self.client.post(route, json=HOST)
        self.assertEqual(self.counts(), before)
        self.assertEqual(refused.status_code, 409, refused.text)
        self.assertEqual(refused.json()['detail'], 'native fork source or destination scope moved')

    def test_migration_adds_one_column_and_preserves_every_old_row(self):
        with closing(sqlite3.connect(self._db_path)) as db, db:
            fields = [r[1] for r in db.execute('PRAGMA table_info(definition_requests)')]
            if 'native_fork' in fields:
                db.execute('ALTER TABLE definition_requests DROP COLUMN native_fork')
            db.execute('INSERT INTO definition_requests (id,agent_id,machine_id,store_id,expected_incarnation,'
                       'expected_revision,patch,requested_by,created_at,expires_at,brief) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                       ('old-request', DEST, HOST['machineId'], 'old-store', 0, 0, '{}', 'dashboard',
                        '2026-01-01', '2026-01-02', '{"subject":"existing brief"}'))
            rows = db.execute('SELECT * FROM definition_requests').fetchall()
        initialize = getattr(database, '_real_init_db', database.init_db)
        asyncio.run(initialize(self._db_path))
        asyncio.run(initialize(self._db_path))
        with closing(sqlite3.connect(self._db_path)) as db:
            self.assertEqual(db.execute('SELECT * FROM definition_requests').fetchall(), [r + ('',) for r in rows])


def test_http_mcp_submits_only_the_source_agent_id_and_does_not_choose_a_host():
    api = AsyncMock(return_value={'definitionRequest': {'id': 'queued'}})
    with patch.object(environment_tools, 'call', api), patch.object(environment_tools, 'caller_id', return_value='fixture'):
        result = asyncio.run(environment_tools.comms_spawn(None, agentId=DEST, role='coder', runtime='claude-code',
            forkFrom=SOURCE_ID, environmentId=None, workspace=None, name=None, model=None, instructions=None,
            initialMessage=None, subject=None, priority=None, envVars=None))
    (method, path, body), _ = api.call_args
    assert api.await_count == 1 and (method, path) == ('POST', '/spawn-requests')
    assert (body['mode'], body['forkFrom'], body['environmentId']) == ('managed-fork', SOURCE_ID, '')
    assert 'forkFromSessionId' not in body and 'sourceHandle' not in body
    assert 'queued, not yet started' in result
