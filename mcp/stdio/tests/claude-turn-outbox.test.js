import assert from "node:assert/strict";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { ClaudeTurnOutbox, validTurnAddress, validTurnIdentity, validTurnInstance } from "../claude-turn-outbox.mjs";
import { claudeTurnEndPoster } from "../agent-state-event.mjs";

const END = { agentId: "route-witness", instance: "old-instance", lifetime: "781eaebd-ef37-4634-9f4b-efc2e20937f1",
  kind: "turn-end", firedAtUs: 1790451762694110 };
const NEXT = { ...END, lifetime: "dadabebd-ef37-4634-9f4b-efc2e20937f1", firedAtUs: END.firedAtUs + 1 };
const ack = (applied, reason, agentId = END.agentId) => ({ agentId, applied, reason });

async function fixture(t) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "aify-outbox-"));
  const env = { HOME: home, USERPROFILE: home };
  fs.mkdirSync(path.join(home, ".aify", "env"), { recursive: true });
  const fixture = { env, requests: [], answer: [200, ack(true, "current:later")] };
  const server = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    fixture.requests.push({ url: req.url, body: JSON.parse(Buffer.concat(chunks)) });
    const [status, body] = fixture.answer;
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  fs.writeFileSync(path.join(home, ".aify", "env", `${END.instance}.json`), JSON.stringify({
    url: `http://127.0.0.1:${server.address().port}`, instance: END.instance, pid: process.pid,
    startedAt: "2026-09-27T00:00:00.000Z",
  }));
  t.after(() => new Promise(resolve => { server.close(() => { fs.rmSync(home, { recursive: true }); resolve(); }); }));
  return { ...fixture, set answer(value) { fixture.answer = value; }, outbox: new ClaudeTurnOutbox(env),
    post: claudeTurnEndPoster(END.instance, env) };
}

for (const reason of ["out-of-order", "not-current", "wrong-instance"]) {
  test(`a matching ${reason} receipt retires the old original only`, async t => {
    const f = await fixture(t);
    const { firedAtUs, ...address } = END;
    assert.ok(validTurnInstance(address.instance));
    assert.equal(validTurnInstance("../test"), false);
    assert.ok(validTurnAddress(address), "the launch address does not require a clock");
    assert.equal(validTurnAddress({ ...address, lifetime: "invalid" }), false);
    assert.equal(validTurnIdentity(address), false, "an event does require an original stamp");
    assert.ok(validTurnIdentity({ ...address, firedAtUs }));
    const file = f.outbox.remember(END);
    const other = f.outbox.remember({ ...NEXT, agentId: "another-agent" });
    assert.ok(file && other, "control: both records were stored");
    f.answer = [409, ack(false, reason)];
    const log = [];
    await f.outbox.drain(END.agentId, f.post, message => log.push(message));
    assert.equal(fs.existsSync(file), false, "old refusal must retire the record");
    assert.ok(fs.existsSync(other), "no cross-agent retirement");
    const { agentId, ...body } = END;
    assert.deepEqual(f.requests, [{ url: `/agents/${agentId}/turn-event`, body }], "never sends the successor lifetime or restamps/constructs another end");
    assert.match(log[0], new RegExp(`obsolete:${reason}`));
    await f.outbox.drain(END.agentId, f.post);
    assert.equal(f.requests.length, 1, "an empty queue cannot invent an end, even with an arbitrarily old stamp");
  });
}

test("pending end logs only the first refusal and a change of outcome", async t => {
  const f = await fixture(t);
  const file = f.outbox.remember(END);
  assert.ok(file);
  const log = [];
  const tick = () => f.outbox.drain(END.agentId, f.post, message => log.push(message));
  for (const [status, body] of [
    [409, ack(false, "not-owner")], [409, ack(false, "not-owner")], [409, ack(false, "not-owner")],
    [503, ack(false, "persistence-failed")], [200, ack(true, "current:later", "other-agent")],
    [409, ack(false, "conflict")],
  ]) {
    f.answer = [status, body];
    await tick();
    assert.ok(fs.existsSync(file), `no matching terminal receipt: ${status} ${body.reason}`);
  }
  assert.equal(f.requests.length, 6, "several actual replay ticks occurred");
  assert.deepEqual(log.map(line => line.split(" ")[3]), ["pending:not-owner", "pending:persistence-failed", "pending:no-receipt-200", "pending:conflict"]);
  for (const line of log) assert.deepEqual(JSON.parse(line.slice(line.indexOf("{"))),
    { agentId: END.agentId, lifetime: END.lifetime, kind: END.kind });
  f.answer = [200, ack(true, "current:later")];
  await tick();
  assert.equal(fs.existsSync(file), false);
  assert.match(log.at(-1), /applied:current:later/);
});

test("an absent outbox is quiet, but a drain error is reported once per message", async t => {
  const f = await fixture(t);
  const log = [];
  const report = line => log.push(line);
  const tick = () => f.outbox.drain(END.agentId, f.post, report);
  await tick();
  assert.deepEqual(log, [], "ENOENT is an empty queue, not a drain error");
  const root = path.join(f.env.HOME, ".aify-comms");
  fs.writeFileSync(root, "file where the directory belongs");
  await tick();
  await tick();
  assert.equal(log.length, 1, "a repeated directory error is visible once");
  assert.match(log[0], /not an outbox directory/);
  assert.deepEqual(f.requests, []);
  fs.unlinkSync(root);
  const file = f.outbox.remember(END);
  assert.ok(file);
  await f.outbox.drain(END.agentId, () => { throw new Error("fixture post failure"); }, report);
  assert.match(log[1], /fixture post failure/);
  assert.ok(fs.existsSync(file), "an unexpected error cannot retire a record");
  await tick();
  assert.equal(fs.existsSync(file), false, "the next pass can recover and settle the record");
});

test('a failed end retains its original timestamp and masked cause on replay', async t => {
  const f = await fixture(t);
  const failed = { ...END, failure: 'api_error: invalid [redacted]' };
  assert.ok(f.outbox.remember(failed));
  assert.equal(f.outbox.remember({ ...failed, failure: {} }), null);
  await f.outbox.drain(END.agentId, f.post, () => {});
  const { agentId, ...body } = failed;
  assert.deepEqual(f.requests, [{ url: `/agents/${agentId}/turn-event`, body }]);
});

test("only an intact published native end under the exact lifetime directory is sendable", async t => {
  const f = await fixture(t);
  const good = f.outbox.remember(END);
  assert.ok(good);
  assert.equal(f.outbox.remember({ ...END, kind: "turn-start" }), null);
  fs.writeFileSync(good.replace(/\.json$/, ".tmp"), JSON.stringify(END));
  const swapped = f.outbox.remember(END);
  fs.writeFileSync(swapped, JSON.stringify(NEXT));
  const torn = f.outbox.remember(END);
  fs.writeFileSync(torn, "{");
  await f.outbox.drain(END.agentId, f.post, () => {});
  assert.equal(f.requests.length, 1, "only the valid published record may cross the wire");
  assert.equal(fs.existsSync(good), false);
  assert.ok(fs.existsSync(swapped) && fs.existsSync(torn));
});
