// Whose conversation work goes to while an agent runs: its own, or none. Another agent's newer one is in every list here,
// as hermes 1.0.7 and later report it (#114).

import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";

import { waitForActiveSession } from "../hermes-active-session.mjs";
import { readActiveSessionFile } from "../hermes-endpoint.js";
import { leftSessionsFile, ownSessionId, ownSessionIds, ownSessionRow } from "../hermes-own-session.mjs";
import { stateRoot } from "../runtime-markers.js";
import { tmpDir } from "./_tmpdir.js";

const DIR = tmpDir("aify-hermes-own-test-");
const file = path.join(DIR, "active.json");
const tuiHas = (text) => fs.writeFileSync(file, text);
const OWN = { id: "live-1", session_key: "own-key", status: "idle", started_at: "2026-06-03T10:00:00Z" };
const ANOTHER = { id: "live-2", session_key: "another-agents", status: "working", started_at: "2099-01-01T00:00:00Z" };
const options = (saved) => ({ activeSessionFile: file, tempDir: DIR, readMarker: () => saved });

test("the conversation the agent's TUI has open goes before the saved one", () => {
  for (const [text, saved, own] of [
    ['{"session_id": "open"}', "saved", "open"], ['{"sessionId": "open"}', "saved", "open"], ["open\n", "saved", "open"],
    ["", "saved", "saved"], ['{"unsaved": "x"}', "saved", "saved"], ["", "", ""],
    ['{"session_id": "op', "saved", "saved"], ['{"session_id": "${HERMES_SESSION_ID}"}', "saved", "saved"], ["not an id", "", ""],
  ]) {
    tuiHas(text);
    assert.equal(ownSessionId("a", options(saved)), own, `${JSON.stringify(text)} with ${saved || "nothing"} saved`);
  }
  assert.equal(ownSessionId("a", { ...options("saved"), activeSessionFile: path.join(DIR, "absent.json") }), "saved");
  assert.equal(ownSessionId("a", { ...options(""), readMarker: () => { throw new Error("unreadable"); } }), "");
});

test("both ids that name it are given, the open one first, and one that both name only once", () => {
  tuiHas('{"session_id": "open"}');
  assert.deepEqual([ownSessionIds("a", options("saved")), ownSessionIds("a", options("open"))], [["open", "saved"], ["open"]]);
});

test("its row is found by the live id or the durable key, and is never another agent's", () => {
  tuiHas("");
  const list = { sessions: [OWN, ANOTHER] };
  assert.equal(ownSessionRow(list, "a", options("own-key")), OWN);
  assert.equal(ownSessionRow(list, "a", options("live-1")), OWN);
  for (const saved of ["", "gone"]) assert.equal(ownSessionRow(list, "a", options(saved)), null, `saved: ${saved || "nothing"}`);
});

/** Delivery's wait, on a gateway that answers with `lists` in turn; the last one repeats. */
function deliver(lists, saved, extra = {}) {
  let asked = 0;
  return waitForActiveSession({ agentId: "a", nextId: () => 1, deadlineMs: 20, intervalMs: 5, log: () => {}, ...options(saved),
    wsClient: { request: async () => { const list = lists[Math.min(asked++, lists.length - 1)]; if (list instanceof Error) throw list; return list; } }, ...extra });
}

test("a run is delivered to the live id of the agent's own conversation", async () => {
  tuiHas("");
  assert.equal(await deliver([{ sessions: [OWN, ANOTHER] }], "own-key"), "live-1");
});

test("while its own is not listed, a run waits and is given to nobody else", async () => {
  tuiHas("");
  assert.equal(await deliver([{ sessions: [ANOTHER] }], "own-key"), null);
  assert.equal(await deliver([{ sessions: [ANOTHER] }], ""), null);
  assert.equal(await deliver([new Error("hiccup"), { sessions: [ANOTHER] }, { sessions: [OWN, ANOTHER] }], "own-key"), "live-1");
});

test("a conversation the TUI opens during the wait is the one that is used", async () => {
  tuiHas("");
  const sleepImpl = async () => tuiHas('{"session_id": "own-key"}');
  assert.equal(await deliver([{ sessions: [ANOTHER, OWN] }], "", { sleepImpl }), "live-1");
});

test("no file, or no path, names no conversation", () => {
  for (const none of ["", undefined, path.join(DIR, "absent.json")]) assert.equal(readActiveSessionFile(none), "");
});

test("the ids an agent started without are kept in the bridge's state folder, one file per agent", () => {
  assert.equal(leftSessionsFile("agent/one"), path.join(stateRoot(), "aify-comms", "hermes-left-conversations", "agent-one.log"));
});
