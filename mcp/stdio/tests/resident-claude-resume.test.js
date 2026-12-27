import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { setImmediate as flush } from 'node:timers/promises';
import { ClaudeAdapter } from '../adapters/claude.js';
import { computeInitialSessionHandle } from '../auto-registration.mjs';
import { handleClaudeSessionHook } from '../claude-session-hook.js';
import { startSessionHandleHeartbeat } from '../session-handle-heartbeat.js';
import { tmpDir } from './_tmpdir.js';

function profile(t) {
  const root = tmpDir('resume-');
  const env = { TEMP: root, TMP: root, HOME: root, USERPROFILE: root, AIFY_SESSION_MODE: 'resident',
    AIFY_AGENT_ID: 'reader', AIFY_AGENT_CWD: root, CLAUDE_CONFIG_DIR: path.join(root, 'profile') };
  const saved = { ...process.env };
  Object.assign(process.env, env);
  delete process.env.CLAUDE_SESSION_ID;
  delete process.env.CLAUDE_PID;
  t.after(() => {
    for (const key of [...Object.keys(env), 'CLAUDE_SESSION_ID', 'CLAUDE_PID']) {
      if (key in saved) process.env[key] = saved[key];
      else delete process.env[key];
    }
  });
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const adapter = new ClaudeAdapter();
  const project = root.replace(/[^a-zA-Z0-9]/g, '-');
  const prompt = { type: 'user', message: { role: 'user', content: 'first question' } };
  function transcript(id, config = env.CLAUDE_CONFIG_DIR, records = [prompt]) {
    const dir = path.join(config, 'projects', project);
    fs.mkdirSync(dir, { recursive: true });
    fs.appendFileSync(path.join(dir, `${id}.jsonl`), records.map(r => JSON.stringify(r)).join('\n') + '\n');
  }
  const capture = id => handleClaudeSessionHook({ stdin: JSON.stringify({ session_id: id }) });
  const initial = () => computeInitialSessionHandle({ adapter, envHandle: process.env.CLAUDE_SESSION_ID });
  return { adapter, transcript, capture, initial, root };
}

test('a newer conversation in the same folder is not proof of ownership', async t => {
  const p = profile(t);
  process.env.CLAUDE_CONFIG_DIR = path.join(p.root, '.claude');
  p.transcript('sibling', path.join(p.root, '.claude'));
  assert.equal(await p.initial(), '');
});

test('registration checks the selected profile before reporting either captured or inherited ids', async t => {
  const p = profile(t);
  process.env.CLAUDE_SESSION_ID = 'missing';
  assert.equal(await p.initial(), '');
  p.transcript('missing');
  assert.equal(await p.initial(), 'missing');
  p.capture('fresh');
  p.transcript('fresh', path.join(p.root, '.claude'));
  assert.equal(await p.initial(), '');
  p.transcript('fresh');
  assert.equal(await p.initial(), 'fresh');
});

test('heartbeat waits through startup and clear, then reports the first saved turn and resume', async t => {
  const p = profile(t), posted = [];
  let tick;
  t.mock.method(globalThis, 'setInterval', fn => { tick = fn; return {}; });
  process.env.CLAUDE_SESSION_ID = 'missing';
  p.capture('first');
  const stop = startSessionHandleHeartbeat({ adapter: p.adapter, agentId: 'reader', intervalMs: 1000,
    postFn: async (_, id) => { posted.push(id); } });
  t.after(stop);
  await flush();
  assert.deepEqual(posted, []);
  p.transcript('first');
  await tick();
  p.capture('next');
  p.transcript('next', undefined, [{ type: 'system', subtype: 'local_command' }]);
  await tick();
  assert.deepEqual(posted, ['first']);
  p.transcript('next');
  await tick();
  p.capture('first');
  await tick();
  assert.deepEqual(posted, ['first', 'next', 'first']);
});

test('a file with only bookkeeping, command echoes and sidechain records is not a conversation', async t => {
  const p = profile(t);
  p.capture('cleared');
  const user = content => ({ type: 'user', message: { role: 'user', content } });
  p.transcript('cleared', undefined, [
    { type: 'system', subtype: 'local_command' },
    { ...user('hook context'), isMeta: true },
    { ...user('other turn'), isSidechain: true },
    user('<command-name>/clear</command-name>'),
    user('<local-command-stdout>cleared</local-command-stdout>'),
    user([{ type: 'tool_result', content: 'not a prompt' }]),
  ]);
  assert.equal(await p.initial(), '');
  p.transcript('cleared', undefined, [user([{ type: 'text', text: 'a real turn' }])]);
  assert.equal(await p.initial(), 'cleared');
});
