// Offline fixture: synthetic managed child identity and harness/definition observations.
// Real AgentStateHost, readAgentStates and AgentStatePublisher. No child or network.
import assert from 'node:assert/strict';
import { homedir } from 'node:os';
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const [source, home] = process.argv.slice(2);
const leaked = Object.keys(process.env).filter(name => /^(AIFY_|CLAUDE_MCP_|HERDR_|NODE_OPTIONS$)/i.test(name));
assert.deepEqual(leaked, [], 'offline publisher must not inherit live launch variables');
assert.equal(path.resolve(homedir()), path.resolve(home), 'offline publisher must use the disposable home');
const load = name => import(pathToFileURL(path.join(source, 'lib', name)).href);
const { AgentStateHost } = await load('agent-state-host.mjs');
const { AgentStatePublisher } = await load('agent-state-publisher.mjs');
const { readAgentStates } = await load('agent-state-read.mjs');
// Decision 2: the sender's one cadence, which every body but a retirement announces. An aify-env from before it
// exports none, and its bodies announce nothing.
const { REPORT_EVERY_MS: every = null } = await load('agent-state-sender.mjs');
const host = new AgentStateHost({ aifyHome: home, instance: 'fixture', probe: () => new Map(), nowUs: () => 1700000000000000 });
host.boot();
let ids = ['alpha', 'nullable'];
const definitions = { list: async () => ({ definitions: ids.map(id => ({ id, problems: [], agent: { mode: 'managed', harness: 'fixture' } })), unreadable: [], conflict: false, enumerationFailed: false }) };
const read = async () => (await readAgentStates({ stateHost: host, definitions, observedHarnesses: async () => new Set(['fixture']),
  // No operator stops recorded: D9a reads the stop map, and an unreadable one makes the whole read unavailable.
  lifecycle: { stopFacts: () => new Map() } })).body;
const record = lifetime => ({ agentId: 'alpha', instance: 'fixture', lifetime, pid: 4242 });
const old = '11111111-1111-4111-8111-111111111111';
const newer = '22222222-2222-4222-8222-222222222222';
host.startManaged(record(old));
await host.applyEvent({ agentId: 'alpha', lifetime: old, kind: 'turn-start', firedAtUs: 1699999999000000 });
// B6: the build this process loaded, and the clock each body's turn ages are taken on (the host's, in ms).
const publisher = new AgentStatePublisher({ machineId: 'offline-fixture', instance: 'fixture', generation: 1700000000000, incarnationId: 'synthetic-incarnation',
  build: 'fixture-b6', nowMs: () => 1700000000000, reportEveryMs: every });
const snapshot = publisher.snapshot(await read());
host.endManaged(old);
host.startManaged(record(newer));
const changes = publisher.changes(await read(), snapshot.view);
host.endManaged(newer);
ids = [];
const removal = publisher.changes(await read(), changes.view);
definitions.list = async () => { throw new Error('offline incomplete observation'); };
const unavailable = publisher.snapshot(await read());
process.stdout.write(JSON.stringify({ every, bodies: [snapshot, changes, removal, unavailable].map(publication => JSON.stringify(publication.body)) }));
