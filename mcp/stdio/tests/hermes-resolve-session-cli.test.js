// `resolve-session`: which hermes conversation a launch resumes. It prints one id, or an empty line for a fresh start.
//
// THE RULES, each from an incident:
//   * An agent only ever gets its OWN conversation back. Since hermes 1.0.7 the gateway lists every agent's, and "the
//     newest live one" gave one agent another's (#114).
//   * Not being listed is no proof that a conversation is gone: hermes lists one from before its 1.0.7 gateway only once
//     it was opened. So it is opened, and only hermes saying that it does not exist starts a fresh one.
//   * A fresh start never loses the old id: it is kept in a file, and the line on stderr names it.
//   * A dead `--resume` id is not launched: `hermes --resume <dead>` errors and strands the console.
//   * The DURABLE key is what is resumed and saved, even when the saved id was a live one.
//
// Every seam is injected, so this needs no gateway.

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { leaveOwnSession, runResolveSessionCli } from "../hermes-active-session.mjs";
import { keepLeftSession } from "../hermes-own-session.mjs";
import { tmpDir } from "./_tmpdir.js";

const AGENT = "sc-hermes";
const SAVED = "20260605_054210_abc123";
const DIR = tmpDir("aify-hermes-resolve-test-");

// A row as hermes 1.0.6 and earlier report one: a live `id` and a durable `session_key`. Since 1.0.7 both are the same.
const row = (id, sessionKey) => ({ id, session_key: sessionKey, last_active: "2026-08-17T09:00:00Z" });
// Newer than anything of this agent's, and in every list.
const ANOTHER = { ...row("eph-other", "another-agents"), last_active: "2099-01-01T00:00:00Z" };
const NOT_FOUND = { code: 4001, message: "not_found", data: { reason: "not_found" } };

/** hermes with these conversations; `opens` answers session.resume, by default with a refusal. */
function harness({ active = [], stored = [], opens = () => { throw NOT_FOUND; }, connect, ...deps } = {}) {
  const seen = { methods: [], saved: [], files: [], left: [], cleared: 0, out: [], err: [], closed: 0 };
  const answers = {
    "session.active_list": () => ({ sessions: [...active, ANOTHER] }),
    "session.list": () => ({ sessions: [...stored, ANOTHER] }),
    "session.resume": (params) => opens(params.session_id),
  };
  return { seen, run: () => runResolveSessionCli(AGENT, {
    out: (s) => seen.out.push(s), err: (s) => seen.err.push(s), gatewayUrl: "ws://127.0.0.2:9/api/ws",
    readMarker: () => "", writeMarker: (_id, value) => seen.saved.push(value), clearMarker: () => { seen.cleared += 1; },
    keepLeft: (_id, session, reason) => { seen.left.push([session, reason]); return "/kept/sc-hermes.log"; },
    writeActiveSessionFile: (_file, sid) => seen.files.push(sid), activeSessionFile: path.join(DIR, "none.json"), tempDir: DIR,
    explicitId: "", freshContext: false,
    openClient: connect ?? (async () => ({
      request: async (frame) => { seen.methods.push(frame.method); return answers[frame.method](frame.params); },
      close: () => { seen.closed += 1; },
    })),
    ...deps,
  }) };
}

const saved = (id) => ({ readMarker: () => id });

for (const [name, world, resumes, how] of [
  ["listed as stored", { ...saved(SAVED), stored: [row("eph-1", SAVED)] }, SAVED, "listed"],
  ["listed as live only", { ...saved(SAVED), active: [row("eph-1", SAVED)] }, SAVED, "live"],
  ["saved by its live id", { ...saved("eph-1"), stored: [row("eph-1", SAVED)] }, SAVED, "listed"],
  ["not listed, and hermes opens it", { ...saved(SAVED), opens: () => ({ stored_session_id: SAVED }) }, SAVED, "opened"],
  ["compressed since: hermes opens its latest part", { ...saved(SAVED), opens: () => ({ stored_session_id: "part-2" }) }, "part-2", "opened"],
  ["not listed, and hermes fails for another reason", { ...saved(SAVED), opens: () => { throw { code: 5000, message: "storage_unavailable" }; } }, SAVED, "not checked"],
  ["the gateway cannot be reached", { ...saved(SAVED), connect: async () => { throw new Error("connect refused"); } }, SAVED, "not checked"],
  ["there is no gateway", { ...saved(SAVED), gatewayUrl: "" }, SAVED, "not checked"],
  ["named by --resume, which goes before the saved one", { ...saved("20260101_old"), explicitId: SAVED, stored: [row("e", SAVED), row("f", "20260101_old")] }, SAVED, "listed"],
  ["an unexpanded ${HERMES_SESSION_ID} is not an id", { ...saved(SAVED), explicitId: "${HERMES_SESSION_ID}", stored: [row("e", SAVED)] }, SAVED, "listed"],
]) {
  test(`${name}: resumes the agent's own`, async () => {
    const { seen, run } = harness(world);
    assert.deepEqual(await run(), { agentId: AGENT, resolved: resumes, source: how });
    assert.deepEqual(seen.out, [`${resumes}\n`], "stdout is the id alone: the launcher resumes whatever it holds");
    assert.deepEqual([seen.saved, seen.files], [[resumes], [resumes]], "the loop and the in-session bridge read the same id");
    assert.deepEqual([seen.left, seen.cleared], [[], 0]);
    const whose = world.explicitId === SAVED ? "the one named at launch" : "its own last one";
    assert.match(seen.err.join(""), new RegExp(`resumes ${resumes}, ${whose} \\(${how}`));
  });
}

for (const [name, world] of [["the saved conversation", saved(SAVED)], ["a --resume id", { explicitId: SAVED }]]) {
  for (const refusal of [NOT_FOUND, { code: 4007, message: "session not found" }]) {
    test(`${name} is gone (${refusal.code}): starts fresh, takes no other agent's, and keeps the old id`, async () => {
      const { seen, run } = harness({ ...world, opens: () => { throw refusal; } });
      assert.deepEqual(await run(), { agentId: AGENT, resolved: "", source: "gone" });
      assert.deepEqual(seen.out, ["\n"], "an empty line is a fresh start");
      assert.deepEqual([seen.saved, seen.files, seen.cleared], [[], [], 0], "nothing saved is changed or removed");
      assert.deepEqual(seen.left, [[SAVED, `hermes no longer has it: ${refusal.message}`]]);
      assert.match(seen.err.join(""), new RegExp(`starts a new conversation: hermes no longer has ${SAVED}.*kept in /kept/sc-hermes.log`));
      assert.equal(seen.closed, 1, "the connection is closed");
    });
  }
}

for (const [name, refusal] of [["asks to try again", { code: 4007, message: "session no longer live; retry resume" }],
  ["misses its profile", { code: 4064, message: "profile 'work' not found" }]]) {
  test(`hermes ${name}: that is no answer about the conversation, so it is resumed`, async () => {
    const { seen, run } = harness({ ...saved(SAVED), opens: () => { throw refusal; } });
    assert.deepEqual(await run(), { agentId: AGENT, resolved: SAVED, source: "not checked" });
    assert.deepEqual(seen.left, []);
  });
}

test("the id the service names is gone, the agent's own saved one is not: it gets its own back", async () => {
  const { seen, run } = harness({ ...saved(SAVED), explicitId: "20200101_outdated", stored: [row("e", SAVED)] });
  assert.deepEqual(await run(), { agentId: AGENT, resolved: SAVED, source: "listed" });
  assert.deepEqual(seen.left, [["20200101_outdated", "hermes no longer has it: not_found"]]);
  assert.match(seen.err.join(""), /resumes its own saved conversation: hermes no longer has 20200101_outdated/);
  assert.match(seen.err.join(""), new RegExp(`resumes ${SAVED}, its own last one`));
});

test("the conversation the TUI's file names is gone, the saved one is not: it gets that one back", async () => {
  const activeSessionFile = path.join(DIR, "outdated.json");
  fs.writeFileSync(activeSessionFile, JSON.stringify({ session_id: "20200101_outdated" }));
  const { seen, run } = harness({ ...saved(SAVED), activeSessionFile, stored: [row("e", SAVED)] });
  assert.deepEqual(await run(), { agentId: AGENT, resolved: SAVED, source: "listed" });
  assert.deepEqual(seen.left.map(([id]) => id), ["20200101_outdated"]);
});

test("both are gone: it starts fresh, and both ids are kept", async () => {
  const { seen, run } = harness({ ...saved(SAVED), explicitId: "20200101_outdated" });
  assert.deepEqual(await run(), { agentId: AGENT, resolved: "", source: "gone" });
  assert.deepEqual(seen.left.map(([id]) => id), ["20200101_outdated", SAVED]);
});

test("a new agent starts its first conversation, whatever else is listed, and asks the gateway nothing", async () => {
  const { seen, run } = harness();
  assert.deepEqual(await run(), { agentId: AGENT, resolved: "", source: "none" });
  assert.deepEqual([seen.methods, seen.saved, seen.files, seen.left], [[], [], [], []]);
});

test("a fresh context asked for keeps the old id, and removes it from the saved id and the TUI's file", async () => {
  const activeSessionFile = path.join(DIR, "active.json");
  fs.writeFileSync(activeSessionFile, JSON.stringify({ session_id: SAVED }));
  const { seen, run } = harness({ freshContext: true, activeSessionFile, stored: [row("e", SAVED)], explicitId: "20990101_000000_minted" });
  assert.deepEqual(await run(), { agentId: AGENT, resolved: "", source: "fresh-context" });
  assert.deepEqual(seen.left, [[SAVED, "a fresh conversation was asked for"]]);
  assert.equal(seen.cleared, 1);
  assert.equal(fs.existsSync(activeSessionFile), false, "the delivery loop would still deliver into the old conversation");
  assert.deepEqual(seen.methods, [], "nothing may name a conversation after that decision");
  assert.equal(leaveOwnSession(AGENT, { activeSessionFile, tempDir: DIR, readMarker: () => "", keepLeft: () => assert.fail("nothing to keep") }), "");
});

test("the kept ids are one line each, oldest first", () => {
  const file = path.join(DIR, "left", `${AGENT}.log`);
  const now = () => new Date("2026-12-23T00:00:00Z");
  assert.equal(keepLeftSession(AGENT, "one", "why", { file, now }), file);
  keepLeftSession(AGENT, "two", "why", { file, now });
  assert.equal(fs.readFileSync(file, "utf8"), "2026-12-23T00:00:00.000Z one why\n2026-12-23T00:00:00.000Z two why\n");
});

test("a write that fails does not stop a launch", async () => {
  const fail = () => { throw new Error("disk full"); };
  const { seen, run } = harness({ ...saved(SAVED), stored: [row("e", SAVED)], writeMarker: fail, writeActiveSessionFile: fail });
  await run();
  assert.deepEqual(seen.out, [`${SAVED}\n`]);
});

test("the file the TUI and the bridge share is JSON with session_id", async () => {
  const activeSessionFile = path.join(DIR, "nested", "active.json");
  const { run } = harness({ ...saved(SAVED), stored: [row("e", SAVED)], activeSessionFile, writeActiveSessionFile: undefined });
  await run();
  assert.deepEqual(JSON.parse(fs.readFileSync(activeSessionFile, "utf8")), { session_id: SAVED });
});

test("an agent id is required: the saved id and the file are kept per agent", async () => {
  for (const bad of ["", "   ", null, undefined]) await assert.rejects(() => runResolveSessionCli(bad, {}), /requires an agentId/);
});
