"""The request a dashboard spawn queues, applied by the pinned host in a temporary directory."""
import json
import subprocess
from pathlib import Path

from service.tests._base import FastApiTestCase

STORE = Path(__file__).resolve().parents[2] / 'mcp/stdio/node_modules/aify-env/lib/agent-definitions.mjs'
HOST = '''
import fs from 'node:fs';
const { DefinitionStore } = await import(process.argv[1]);
const { requests, defaults } = JSON.parse(fs.readFileSync(0, 'utf8'));
const installed = new Set(['codex']);
const store = new DefinitionStore({dir: process.argv[2], defaultsText: () => JSON.stringify({agents: {defaults}})});
for (const request of requests) {
  const result = await store.applyRequest(request, {installed});
  if (result.status !== 'done') throw Error(JSON.stringify(result));
}
console.log(JSON.stringify(await store.snapshot({installed})));
'''


class HostDefaults(FastApiTestCase):
    def host(self, requests, **defaults):
        result = subprocess.run(['node', '--input-type=module', '-e', HOST, STORE.as_uri(),
                                 str(self._db_path.parent / 'definitions')], cwd=self._db_path.parent,
                                input=json.dumps({'requests': requests, 'defaults': {'codex': defaults}}),
                                text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_only_the_host_fills_a_new_agents_blank_fields(self):
        env = 'linux:test-host:default'
        owner = {'machineId': 'linux:test-host', 'bridgeId': 'bridge-current'}
        beat = self.client.post('/api/v1/environments/heartbeat', json={
            **owner, 'id': env, 'os': 'linux', 'kind': 'linux', 'cwdRoots': ['/workspace'],
            'runtimes': [{'runtime': 'codex', 'modes': ['managed-warm'], 'capabilities': {}}]})
        self.assertEqual(beat.status_code, 200, beat.text)
        snapshot = self.host([])
        pushed = self.client.put(f'/api/v1/environments/{env}/agent-definitions', json={**owner, **snapshot})
        self.assertEqual(pushed.status_code, 200, pushed.text)
        requests = []
        for agent, options in [('plain', {}), ('own', {'model': 'own-model'}),
                               ('partial', {'runtimeConfig': {'effort': 'medium'}})]:
            created = self.client.post('/api/v1/spawn-requests', json={
                'createdBy': 'dashboard', 'environmentId': env, 'agentId': agent, 'role': 'coder',
                'runtime': 'codex', 'workspace': '/workspace', 'mode': 'managed-warm', **options})
            self.assertEqual(created.status_code, 200, created.text)
            requests.append(created.json()['definitionRequest'])
        self.host(requests, model='host-model', effort='low')
        # Reopen the store with different defaults. No existing agent should change.
        saved = self.host([], model='later', effort='high')['entries']
        pairs = {e['id']: (e['definition']['model'], e['definition']['effort']) for e in saved}
        self.assertEqual(pairs, {'plain': ('host-model', 'low'), 'own': ('own-model', 'low'),
                                 'partial': ('host-model', 'medium')})
        self.assertEqual([(r['patch']['model'], r['patch']['effort']) for r in requests],
                         [('', ''), ('own-model', ''), ('', 'medium')])
