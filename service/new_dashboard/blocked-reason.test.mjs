import test from 'node:test';
import assert from 'node:assert/strict';
import { state } from './state.mjs';
import { blockedBadge } from './status.js';
import { railItemHtml } from './chat-render.mjs';
import { renderSessionRail } from './session-rail.mjs';
import { updateAwaitPill } from './console-await.mjs';

test('only a prompt asks for input in chat, sessions and the console', t => {
  assert.equal(blockedBadge({ status: 'working' }), '');
  const previous = globalThis.document;
  const saved = { ...state };
  t.after(() => { Object.assign(state, saved); globalThis.document = previous; });
  const rail = {}, pill = {};
  const stub = { classList: { contains: () => true, toggle() {} }, setAttribute() {}, querySelectorAll: () => [] };
  globalThis.document = {
    getElementById: id => ({ 'session-rail': rail, 'console-await-pill': pill }[id] || stub),
    querySelector: () => stub, querySelectorAll: () => [],
  };
  Object.assign(state, { sessions: [{ id: 's', agentId: 'example', environmentId: 'env' }],
    environments: [], sessionStatusFilter: new Set(), selectedSessionIds: new Set(), filter: '',
    activeXterm: { agentId: 'example', recentText: 'Proceed?' } });
  for (const statusNote of ['', 'API error <example>', 'its model usage limit is reached']) {
    const agent = { id: 'example', status: 'blocked', statusNote };
    state.agents = [agent];
    renderSessionRail();
    updateAwaitPill();
    for (const html of [railItemHtml({ ...agent, kind: 'dm' }), rail.innerHTML]) {
      assert.match(html, /example/);
      assert.equal(html.includes('⌛ input'), !statusNote, statusNote);
      if (statusNote) assert.ok(html.includes(statusNote.replace('<example>', '&lt;example&gt;')));
    }
    assert.equal(pill.hidden, Boolean(statusNote));
  }
});
