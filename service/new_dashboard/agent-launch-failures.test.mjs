import assert from 'node:assert/strict';
import test from 'node:test';
import { latestLaunchFailures, loadLaunchFailures } from './agent-launch-failures.mjs';
import { state } from './state.mjs';
import { chatRailItems } from './chat-select.mjs';
import { railItemHtml } from './chat-render.mjs';

const outcome = 'launcher exited during start (code 78): <check config>';
const failure = { agentId: 'coder', action: 'start', status: 'failed', outcome };
const agent = { id: 'coder', status: 'available' };

function row(requests, extra = {}) {
  const launchFailures = latestLaunchFailures(requests);
  const { items } = chatRailItems({ agents: [agent], launchFailures, ...extra });
  return railItemHtml(items[0], '');
}

test('the agent row shows the existing escaped outcome without changing the status', () => {
  for (const action of ['start', 'restart']) {
    const html = row([{ ...failure, action }]);
    assert.match(html, /launcher exited during start \(code 78\): &lt;check config&gt;/);
    assert.match(html, /aria-label="available"/i);
    assert.doesNotMatch(html, /<check config>/);
  }
});

test('a newer successful restart removes the prior failed start from the same agent row', () => {
  const success = { agentId: 'coder', action: 'restart', status: 'done', outcome: 'restart' };
  assert.doesNotMatch(row([success, failure]), /launcher exited/);
  assert.match(row([{ ...success, agentId: 'other' }, failure]), /launcher exited/);
});

test('a stop, an unrelated exit and an older failure do not add a launch label', () => {
  assert.doesNotMatch(row([{ ...failure, action: 'stop' }]), /launcher exited/);
  assert.doesNotMatch(row([], { agents: [{ ...agent, statusNote: outcome }] }), /launcher exited/);
  assert.doesNotMatch(row([{ ...failure, action: 'restart', status: 'pending' }, failure]), /launcher exited/);
  assert.doesNotMatch(row([{ ...failure, status: 'refused' }]), /launcher exited/);
});

test('a refused restart shows its plain sentence, until a newer restart works', () => {
  const refused = { agentId: 'coder', action: 'restart', status: 'refused', outcome: 'revision-moved',
    explanation: 'Its definition changed. Send it again. (code: revision-moved)' };
  assert.match(row([refused]), /Restart refused\. Its definition changed\. Send it again\. \(code: revision-moved\)/);
  assert.match(row([{ ...refused, explanation: undefined }]), /Restart refused\. revision-moved/, 'an older service');
  assert.doesNotMatch(row([{ ...refused, status: 'done' }, refused]), /Restart refused/);
});

// `api()` reads `response.text()`, so the stub offers that and nothing else.
const answering = (body) => async () => ({ ok: true, status: 200, text: async () => JSON.stringify(body) });

test('the loader asks for the latest launch per agent and keeps only the failed ones', async () => {
  const calls = [];
  const answer = answering({ requests: [failure, { agentId: 'other', action: 'start', status: 'done', outcome: 'start' }] });
  globalThis.fetch = async (url) => { calls.push(String(url)); return answer(); };
  try {
    await loadLaunchFailures();
  } finally {
    delete globalThis.fetch;
  }
  assert.equal(calls.length, 1);
  assert.match(calls[0], /\/agent-lifecycle-requests\/history\/spawns\?view=latest-launches$/);
  assert.deepEqual([...state.launchFailures], [['coder', outcome]]);
});

test('an answer without a list clears a failure shown earlier, and the loader says it failed', async () => {
  state.launchFailures = new Map([['coder', outcome]]);
  globalThis.fetch = answering({ ok: true });
  try {
    await assert.rejects(loadLaunchFailures(), /returned no list/);
  } finally {
    delete globalThis.fetch;
  }
  assert.equal(state.launchFailures.size, 0, 'a failure nobody could confirm stayed on the row');
});
