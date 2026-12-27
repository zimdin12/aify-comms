import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { test } from 'node:test';
import { setImmediate as flush } from 'node:timers/promises';
import { ClaudeAdapter } from '../adapters/claude.js';
import { computeInitialSessionHandle } from '../auto-registration.mjs';
import { handleClaudeSessionHook } from '../claude-session-hook.js';
import { claimCapturedClaudeSession } from '../registration-inputs.mjs';
import { claudeSessionStorePath, readClaudeSessionId, watchClaudeSessionId, writeCapturedClaudeSessionIdForPid } from '../claude-session-store.js';
import { startSessionHandleHeartbeat } from '../session-handle-heartbeat.js';
import { tmpDir } from './_tmpdir.js';

const MODES = ['resident', 'managed'];

function profile(t, mode = 'resident') {
  const root = tmpDir('resume-');
  const env = { TEMP: root, TMP: root, HOME: root, USERPROFILE: root, AIFY_SESSION_MODE: mode, AIFY_AGENT_LEASE: '101',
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

for (const mode of MODES) test(`${mode}: a newer conversation in the same folder is not proof of ownership`, async t => {
  const p = profile(t, mode);
  process.env.CLAUDE_CONFIG_DIR = path.join(p.root, '.claude');
  p.transcript('sibling', path.join(p.root, '.claude'));
  assert.equal(await p.initial(), '');
});

for (const mode of MODES) test(`${mode}: registration checks the selected profile before reporting either captured or inherited ids`, async t => {
  const p = profile(t, mode);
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

for (const mode of MODES) test(`${mode}: heartbeat waits through startup and clear, then reports the first saved turn and resume`, async t => {
  const p = profile(t, mode), posted = [];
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

for (const mode of MODES) test(`${mode}: a file with only bookkeeping, command echoes and sidechain records is not a conversation`, async t => {
  const p = profile(t, mode);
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

for (const mode of MODES) test(`${mode}: a capture from an earlier launch is not this conversation`, async t => {
  const p = profile(t, mode);
  p.transcript('before-reset');
  p.capture('before-reset');
  assert.equal(await p.initial(), 'before-reset', 'CONTROL: the launch that wrote it reads it');
  process.env.AIFY_AGENT_LEASE = '202';
  assert.equal(await p.initial(), '');
  p.transcript('after-reset');
  p.capture('after-reset');
  assert.equal(await p.initial(), 'after-reset');
});

test('a capture with no launch on it is not read by a launch that has one', async t => {
  const p = profile(t, 'managed');
  p.transcript('old-hook');
  fs.writeFileSync(claudeSessionStorePath('reader'), JSON.stringify({ sessionId: 'old-hook', agentId: 'reader' }));
  assert.equal(await p.initial(), '');
  delete process.env.AIFY_AGENT_LEASE;
  assert.equal(await p.initial(), 'old-hook', 'a bridge that knows no launch reads any capture, as before');
});

test('a session that registers late claims its own capture over the one an earlier launch left', async t => {
  const p = profile(t);
  p.capture('earlier');
  process.env.AIFY_AGENT_LEASE = '202';
  writeCapturedClaudeSessionIdForPid({ sessionId: 'mine', pid: process.ppid });
  assert.equal(claimCapturedClaudeSession('reader'), true);
  p.transcript('mine');
  assert.equal(await p.initial(), 'mine');
  assert.equal(claimCapturedClaudeSession('reader'), false, 'already keyed to this launch');
});

test('the capture keeps the fields aify-env reads', t => {
  const p = profile(t);
  p.capture('first');
  const { sessionId, agentId } = JSON.parse(fs.readFileSync(claudeSessionStorePath('reader'), 'utf8'));
  assert.deepEqual({ sessionId, agentId }, { sessionId: 'first', agentId: 'reader' });
});

function mockedHeartbeat(t, p) {
  const posted = [];
  let looks = 0;
  const discover = p.adapter.discoverSessionId.bind(p.adapter);
  p.adapter.discoverSessionId = opts => { looks++; return discover(opts); };
  t.mock.timers.enable({ apis: ['setTimeout', 'setInterval'] });
  const stop = startSessionHandleHeartbeat({ adapter: p.adapter, agentId: 'reader', intervalMs: 60_000,
    postFn: async (_, id) => { posted.push(id); } });
  t.after(stop);
  // The file's change notice arrives in real time; only the timers are mocked.
  const settle = async () => { for (const end = Date.now() + 250; Date.now() < end;) await flush(); };
  return { posted, stop, settle, looks: () => looks,
    pass: async ms => { await settle(); t.mock.timers.tick(ms); await settle(); } };
}

for (const mode of MODES) test(`${mode}: the first turn is reported 5 s after its prompt, not at the next heartbeat`, async t => {
  const p = profile(t, mode), beat = mockedHeartbeat(t, p);
  await beat.pass(5_000);
  p.capture('first');
  await beat.pass(5_000);
  assert.deepEqual(beat.posted, [], 'started, no turn yet');
  p.capture('first');
  p.transcript('first');
  await beat.pass(5_000);
  assert.deepEqual(beat.posted, ['first']);
});

test('a first prompt from the channel, captured while a look is pending, is reported before the model answers', async t => {
  const p = profile(t, 'managed'), beat = mockedHeartbeat(t, p);
  await beat.pass(3_000);
  p.capture('first');
  await beat.pass(2_000);
  p.transcript('first', undefined, [{ type: 'user', isMeta: true, origin: { kind: 'channel', server: 'plugin:a:b' },
    message: { role: 'user', content: '<channel source="plugin:a:b">\nhello\n</channel>' } }]);
  await beat.pass(3_000);
  assert.deepEqual(beat.posted, ['first']);
});

test('an agent nobody speaks to is not looked at between heartbeats, nor one whose conversation is reported', async t => {
  const p = profile(t, 'managed'), beat = mockedHeartbeat(t, p);
  p.capture('first');
  await beat.pass(5_000);
  const idle = beat.looks();
  await beat.pass(50_000);
  assert.equal(beat.looks(), idle);
  p.transcript('first');
  await beat.pass(5_000);
  assert.deepEqual(beat.posted, ['first'], 'CONTROL: the heartbeat itself still reports');
  const reported = beat.looks();
  p.capture('first');
  await beat.pass(5_000);
  assert.equal(beat.looks(), reported);
});

test('a stopped heartbeat neither looks nor holds the capture', async t => {
  const p = profile(t, 'managed'), beat = mockedHeartbeat(t, p);
  await beat.settle();
  beat.stop();
  p.capture('first');
  p.transcript('first');
  await beat.pass(120_000);
  assert.deepEqual([beat.posted, beat.looks()], [[], 1]);
});

test('watching an agent with no capture yet leaves one that names no conversation, and keeps a written one', t => {
  const p = profile(t), file = claudeSessionStorePath('reader');
  watchClaudeSessionId({ agentId: 'reader' }, () => {})();
  assert.deepEqual(JSON.parse(fs.readFileSync(file, 'utf8')), { sessionId: '', agentId: 'reader' });
  assert.equal(readClaudeSessionId({ agentId: 'reader' }), null);
  p.capture('first');
  watchClaudeSessionId({ agentId: 'reader' }, () => {})();
  assert.equal(readClaudeSessionId({ agentId: 'reader' }), 'first');
});
