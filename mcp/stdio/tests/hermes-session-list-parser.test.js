#!/usr/bin/env node
// THE ONE PARSER of the gateway's session lists, activeListRowsOrNull in hermes-gateway-protocol.js: every envelope hermes
// has sent is read, and an answer in none of them is null, never an empty list. A caller that counts sessions (the
// delivery loop's no-TUI teardown, the doctor's gateway-orphans) must tell the two apart (review of 53ba3622).

import assert from "node:assert/strict";
import { activeListRowsOrNull, pickSessionRowById } from "../hermes-gateway-protocol.js";

const ROW = { session_key: "k1", id: "sid-1", status: "working" };

const ACCEPTED = {
  "a bare array of rows": [ROW],
  "result.sessions": { result: { sessions: [ROW] } },
  "sessions at the top level": { sessions: [ROW] },
  "result as the array itself": { result: [ROW] },
};
const REJECTED = {
  "an empty object": {},
  "null": null,
  "result.sessions holding a non-array": { result: { sessions: "nope" } },
};

for (const [label, payload] of Object.entries(ACCEPTED)) {
  assert.deepEqual(activeListRowsOrNull(payload), [ROW], `${label}: the row was not read`);
  assert.equal(pickSessionRowById(payload, "k1"), ROW, `${label}: the row was not found by its key`);
}

// ── unrecognised is not empty ────────────────────────────────────────────────────────────────
// A caller counting sessions (the delivery loop's no-TUI teardown, the doctor's gateway-orphans) must tell
// an answer it did not recognise from a genuine empty list (review of 53ba3622).
assert.deepEqual(activeListRowsOrNull({ result: { sessions: [] } }), [], "a genuine empty list must read as empty");
assert.deepEqual(activeListRowsOrNull([]), [], "a bare empty array must read as empty");
for (const [label, payload] of Object.entries({ ...REJECTED, "a success in no known shape": { result: { unexpected: "not sessions" } } })) {
  assert.equal(activeListRowsOrNull(payload), null, `${label}: an unrecognised answer read as a list`);
}

console.log("hermes-session-list-parser.test.js: all assertions passed");
