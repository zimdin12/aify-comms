import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createServer } from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { failureNotices, failureRecord } from '../claude-failure.mjs';

const end = { agentId: 'trial', instance: 'test', lifetime: '781eaebd-ef37-4634-9f4b-efc2e20937f1',
  kind: 'turn-end', firedAtUs: 101 };
const failure = { hook_event_name: 'StopFailure', session_id: 'session', prompt_id: 'a',
  error: 'invalid_request', last_assistant_message: 'HTTP 400: no more input' };

test('only root failures produce notices, one identity per prompt, masked before truncation', () => {
  const record = failureRecord(end, failure, {});
  assert.equal(record.compaction, false);
  assert.equal(failureRecord(end, { ...failure, agent_type: 'custom' }, {}).compaction, false);
  for (const hook_event_name of ['Stop', 'Interrupt']) {
    assert.equal(failureRecord(end, { ...failure, hook_event_name }), null);
  }
  assert.equal(failureRecord(end, { ...failure, agent_id: 'child', agent_type: 'Explore' }), null);
  assert.equal(failureRecord({ ...end, firedAtUs: 202 }, failure, {}).nonce, record.nonce);
  assert.notEqual(failureRecord(end, { ...failure, prompt_id: 'b' }, {}).nonce, record.nonce);
  const { text } = failureRecord(end, { ...failure, error: 'Bearer private', last_assistant_message:
    'HTTP 400: opaque-value "x-api-key":"do not share" ?token=hidden&k=v sk-example ' + 'x'.repeat(900) },
    { EXAMPLE_KEY: 'opaque-value' });
  assert.match(text, /HTTP 400/);
  assert.doesNotMatch(text, /opaque|private|do not share|hidden|sk-example/);
  assert.ok(text.length <= 882);
});

test('a compaction uses an internal agent ID without a child agent type', () => {
  const compact = { ...failure, agent_id: 'summary', error: 'unknown' };
  const record = failureRecord(end, compact, {});
  assert.ok(record?.compaction, 'a failed root compaction must reach the operator');
  assert.equal(failureRecord(end, { ...compact, agent_type: 'Explore' }, {}), null);
  assert.equal(failureRecord({ ...end, firedAtUs: 202 }, compact, {}).nonce, record.nonce);
  assert.notEqual(failureRecord(end, { ...compact, agent_id: 'retry' }, {}).nonce, record.nonce);
});

test('a lost Comms receipt retries against the same service with the same nonce, never resending the turn end', async t => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), 'failure-replay-'));
  const posts = [];
  const server = createServer(async (req, res) => {
    let body = '';
    for await (const chunk of req) body += chunk;
    posts.push([req.url, JSON.parse(body)]);
    if (posts.length === 1) return res.destroy();
    if (posts.length === 2) {
      res.writeHead(307, { location: '/other' });
      return res.end(JSON.stringify({ ok: true, messageId: 'not-a-receipt' }));
    }
    res.end(JSON.stringify({ ok: true, messageId: 'stored-id', replayed: true }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => { server.close(); fs.rmSync(home, { recursive: true }); });
  const env = { HOME: home, USERPROFILE: home, AIFY_SERVICE_REGISTRY: path.join(home, 'none'),
    AIFY_COMMS_URL: `http://127.0.0.1:${server.address().port}`, AIFY_API_KEY: 'fixture' };
  const record = failureRecord(end, failure, env);
  await failureNotices(env).send(record);
  await failureNotices({ ...env, AIFY_COMMS_URL: env.AIFY_COMMS_URL + '/elsewhere' }).drain(end.agentId);
  assert.equal(posts.length, 1);
  const successor = failureNotices(env);
  await successor.drain(end.agentId);
  assert.equal(posts.length, 2, 'never follow a redirect with the notice or key');
  await successor.drain(end.agentId);
  await successor.drain(end.agentId);
  assert.equal(posts.length, 3, 'a redirect is not a storage receipt');
  assert.deepEqual(posts[0], posts[2]);
  assert.equal(posts[0][0], '/api/v1/messages/send');
  assert.equal(posts[0][1].clientNonce, `claude-failure-${record.nonce}`);
  assert.deepEqual(posts[0], posts[1]);
});
