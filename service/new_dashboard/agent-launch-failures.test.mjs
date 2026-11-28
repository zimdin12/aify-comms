import assert from 'node:assert/strict';
import test from 'node:test';
import { latestLaunchFailures } from './agent-launch-failures.mjs';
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
