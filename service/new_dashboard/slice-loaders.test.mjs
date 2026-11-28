// Loading one part of the dashboard, tested by CALLING the loaders against a stubbed `fetch`.

import assert from 'node:assert/strict';
import test from 'node:test';

import { setApiBase } from './api-client.mjs';
import { state } from './state.mjs';
import { loadSlices, sliceIsWanted } from './slice-loaders.mjs';
import { slicesReading } from './slice-tables.mjs';

async function withStubs({ reject = [], pages = {} } = {}, run) {
  const saved = { document: globalThis.document, fetch: globalThis.fetch, state: { ...state } };
  const requested = [];
  globalThis.document = {
    getElementById: (id) => {
      const page = id.startsWith('page-') ? pages[id.slice('page-'.length)] : undefined;
      if (page) return { classList: { contains: (c) => c === 'active' && page === 'open' } };
      return null;
    },
    querySelector: () => null,
    querySelectorAll: () => [],
  };
  globalThis.fetch = async (url) => {
    const path = String(url).replace(/^https?:\/\/[^/]*/, '');
    requested.push(path);
    if (reject.some((p) => path.startsWith(p))) throw new TypeError('Failed to fetch');
    const body = path.startsWith('/agents') ? { agents: [{ id: 'fresh' }] }
      : path.startsWith('/environments') ? { environments: [{ id: 'env-fresh' }] }
      : path === '/agent-lifecycle-requests/history/spawns' ? { requests: [{ id: 'sr-1', action: 'spawn' }] }
      : path === '/agent-lifecycle-requests/history/spawns?view=latest-launches'
        ? { requests: [{ agentId: 'fresh', action: 'start', status: 'failed', outcome: 'exit 78' }] } : {};
    return { ok: true, status: 200, statusText: 'OK', text: async () => JSON.stringify(body) };
  };
  setApiBase('');
  Object.assign(state, { agents: [{ id: 'old' }], environments: [{ id: 'env-old' }], loaded: false });
  const calls = { evaluateFlowGates: 0, renderAll: 0, refreshOpenInspector: 0 };
  const deps = {
    evaluateFlowGates: () => { calls.evaluateFlowGates += 1; },
    renderAll: () => { calls.renderAll += 1; },
    refreshOpenInspector: () => { calls.refreshOpenInspector += 1; },
  };
  try {
    return await run({ requested, calls, deps });
  } finally {
    globalThis.document = saved.document;
    globalThis.fetch = saved.fetch;
    Object.assign(state, saved.state);
  }
}

test('only the named slices are fetched, and the page repaints once', async () => {
  await withStubs({}, async ({ requested, calls, deps }) => {
    const failed = await loadSlices(['agents', 'environments'], deps);
    assert.deepEqual(failed, []);
    assert.deepEqual(requested.sort(), ['/agents', '/environments']);
    assert.deepEqual(state.agents.map((a) => a.id), ['fresh']);
    assert.equal(state.loaded, true);
    assert.deepEqual(calls, { evaluateFlowGates: 1, renderAll: 1, refreshOpenInspector: 1 });
  });
});

test('a failed slice is reported and keeps its last-good value', async () => {
  await withStubs({ reject: ['/agents'] }, async ({ calls, deps }) => {
    const failed = await loadSlices(['agents', 'environments'], deps);
    assert.deepEqual(failed, ['agents']);
    assert.deepEqual(state.agents.map((a) => a.id), ['old'], 'a failed fetch blanked the roster');
    assert.deepEqual(state.environments.map((e) => e.id), ['env-fresh']);
    assert.equal(calls.renderAll, 1, 'what did load was not painted');
  });
});

test('a failed channels or files fetch is reported, though those loaders keep the last list (0.7.1 C4)', async () => {
  await withStubs({ reject: ['/channels', '/shared'], pages: { files: 'open' } }, async ({ deps }) => {
    assert.deepEqual((await loadSlices(['channels', 'files'], deps)).sort(), ['channels', 'files'],
      'a failure the loader swallowed was reported as loaded, so it is never retried');
  });
  await withStubs({ pages: { files: 'open' } }, async ({ deps }) => {
    assert.deepEqual(await loadSlices(['channels', 'files'], deps), [], 'CONTROL: both load cleanly');
  });
});

test('nothing loaded, nothing repainted', async () => {
  await withStubs({ reject: ['/agents'] }, async ({ calls, deps }) => {
    assert.deepEqual(await loadSlices(['agents'], deps), ['agents']);
    assert.equal(calls.renderAll, 0);
  });
});

test('a slice for a closed page is not fetched, as the full cycle decides', async () => {
  await withStubs({ pages: { files: 'closed', environments: 'open' } }, async ({ requested, deps }) => {
    assert.equal(sliceIsWanted('files'), false);
    assert.equal(sliceIsWanted('spawnRequests'), true);
    assert.equal(sliceIsWanted('agents'), true);
    state.chat = { ...(state.chat || {}), selected: 'dm:someone' };
    assert.equal(sliceIsWanted('conversation'), false, 'a DM conversation is not a channel conversation');
    state.chat = { ...state.chat, selected: 'channel:room' };
    assert.equal(sliceIsWanted('conversation'), true);
    await loadSlices(['files'], deps);
    assert.deepEqual(requested, [], 'a closed page was fetched');
  });
});

test('a lifecycle commit refreshes the Environments spawn list', async () => {
  await withStubs({ pages: { environments: 'open' } }, async ({ requested, deps }) => {
    const slices = slicesReading(['agent_lifecycle_requests']);
    assert.deepEqual(await loadSlices(slices, deps), []);
    assert.deepEqual(requested, ['/agent-lifecycle-requests/history/spawns', '/agent-lifecycle-requests/history/spawns?view=latest-launches']);
    assert.deepEqual(state.spawnRequests.map((r) => r.id), ['sr-1']);
    assert.deepEqual([...state.launchFailures], [['fresh', 'exit 78']]);
    assert.equal(state.spawnRequestsStatus, 'ready');
  });
  assert.ok(!slicesReading(['spawn_requests']).includes('spawnRequests'));
});

test('lifecycle invalidation asks once for the fleet without opening Environments', async () => {
  await withStubs({ pages: { environments: 'closed' } }, async ({ requested, calls, deps }) => {
    assert.deepEqual(await loadSlices(slicesReading(['agent_lifecycle_requests']), deps), []);
    assert.deepEqual(requested, ['/agent-lifecycle-requests/history/spawns?view=latest-launches']);
    assert.deepEqual([...state.launchFailures], [['fresh', 'exit 78']]);
    assert.equal(calls.renderAll, 1);
  });
  await withStubs({ reject: ['/agent-lifecycle-requests'] }, async ({ calls, deps }) => {
    state.launchFailures = new Map([['fresh', 'old exit 78']]);
    assert.deepEqual(await loadSlices(['launchFailures'], deps), ['launchFailures']);
    assert.equal(state.launchFailures.size, 0);
    assert.equal(calls.renderAll, 1);
  });
});

test('a failed lifecycle history refresh repaints the unavailable state and is retried', async () => {
  await withStubs({ reject: ['/agent-lifecycle-requests'], pages: { environments: 'open' } }, async ({ calls, deps }) => {
    state.spawnRequests = [{ id: 'last-good', action: 'spawn' }];
    assert.deepEqual(await loadSlices(['spawnRequests'], deps), ['spawnRequests']);
    assert.equal(state.spawnRequestsStatus, 'unavailable');
    assert.equal(state.spawnRequests[0].id, 'last-good');
    assert.equal(calls.renderAll, 1);
  });
});
