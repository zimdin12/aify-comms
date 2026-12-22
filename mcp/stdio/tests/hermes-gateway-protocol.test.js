#!/usr/bin/env node
import assert from "node:assert/strict";
import { test } from "node:test";
import {
  buildPromptSubmitFrame,
  buildSessionSteerFrame,
  buildRenderNoticeFrame,
  buildSessionListFrame,
  buildSessionActiveListFrame,
  buildSessionResumeFrame,
  isSessionGoneError,
  isSessionNotOpenedError,
  pickSessionRowById,
  rowRealId,
  rowResumeKey,
  pickSessionStatusById,
  isGatewaySessionIdle,
  isSessionBusyError,
} from "../hermes-gateway-protocol.js";

test("buildPromptSubmitFrame is a JSON-RPC 2.0 prompt.submit", () => {
  const frame = buildPromptSubmitFrame({ id: 7, sessionId: "sess-1", text: "hi" });
  assert.equal(frame.jsonrpc, "2.0");
  assert.equal(frame.id, 7);
  assert.equal(frame.method, "prompt.submit");
  assert.deepEqual(frame.params, { session_id: "sess-1", text: "hi" });
});

test("buildPromptSubmitFrame coerces undefined sessionId/text to empty strings", () => {
  const frame = buildPromptSubmitFrame({ id: 1 });
  assert.deepEqual(frame.params, { session_id: "", text: "" });
});

test("buildSessionSteerFrame is a JSON-RPC 2.0 session.steer", () => {
  const frame = buildSessionSteerFrame({ id: 8, sessionId: "sess-1", text: "mid-run nudge" });
  assert.equal(frame.method, "session.steer");
  assert.deepEqual(frame.params, { session_id: "sess-1", text: "mid-run nudge" });
});

test("buildRenderNoticeFrame is a JSON-RPC 2.0 aify.session.render_notice", () => {
  const frame = buildRenderNoticeFrame({
    id: 9,
    sessionId: "sess-1",
    notice: "Incoming from bob\n\nhello",
    status: "aify-comms · bob",
  });
  assert.equal(frame.jsonrpc, "2.0");
  assert.equal(frame.id, 9);
  assert.equal(frame.method, "aify.session.render_notice");
  assert.deepEqual(frame.params, {
    session_id: "sess-1",
    notice: "Incoming from bob\n\nhello",
    status: "aify-comms · bob",
  });
});

test("buildRenderNoticeFrame coerces missing fields to empty strings", () => {
  const frame = buildRenderNoticeFrame({ id: 1, sessionId: "s" });
  assert.deepEqual(frame.params, { session_id: "s", notice: "", status: "" });
});

test("buildSessionListFrame is parameter-less", () => {
  const frame = buildSessionListFrame({ id: 2 });
  assert.equal(frame.method, "session.list");
  assert.deepEqual(frame.params, {});
});

test("buildSessionActiveListFrame is a JSON-RPC 2.0 session.active_list", () => {
  const frame = buildSessionActiveListFrame({ id: 11, currentSessionId: "sid-9" });
  assert.equal(frame.jsonrpc, "2.0");
  assert.equal(frame.id, 11);
  assert.equal(frame.method, "session.active_list");
  assert.deepEqual(frame.params, { current_session_id: "sid-9" });
});

test("buildSessionActiveListFrame defaults current_session_id to empty string", () => {
  const frame = buildSessionActiveListFrame({ id: 12 });
  assert.deepEqual(frame.params, { current_session_id: "" });
});

// ---------------------------------------------------------------------------
// Native-session-id resolvers (2026-06-03 Task 3): pickSessionById +
// pickMostRecentSession. The native-id delivery loop targets the agent's OWN
// real session id (resumed at launch / captured at register), not aify-<id>.
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// rowResumeKey + row-returning resolvers (2026-06-04 session_key fix). The
// resume/marker path must persist the DURABLE `session_key`, not the ephemeral
// runtime `id`, or the next launch resumes a dead sid → gateway 4007.
// ---------------------------------------------------------------------------

test("rowResumeKey: returns the durable session_key over the ephemeral id", () => {
  assert.equal(
    rowResumeKey({ id: "8b821120", session_key: "20260604_215845_395891" }),
    "20260604_215845_395891",
    "prefers the durable session_key",
  );
  assert.equal(
    rowResumeKey({ id: "8b821120", sessionKey: "20260604_215845_395891" }),
    "20260604_215845_395891",
    "accepts the camelCase sessionKey too",
  );
});

test("rowResumeKey: falls back to the ephemeral id when no session_key is present", () => {
  assert.equal(rowResumeKey({ id: "8b821120" }), "8b821120", "graceful degradation");
  assert.equal(rowResumeKey({ session_id: "abc" }), "abc");
  assert.equal(rowResumeKey({}), "");
  assert.equal(rowResumeKey(null), "");
});

test("pickSessionRowById: matches by ephemeral id OR durable session_key, returns the row", () => {
  const resp = {
    result: {
      sessions: [
        { id: "8b821120", session_key: "20260604_215845_395891", status: "idle" },
        { id: "other", session_key: "20260604_000000_000000", status: "idle" },
      ],
    },
  };
  // marker holds the ephemeral id → resolves the row whose durable key differs
  assert.equal(rowResumeKey(pickSessionRowById(resp, "8b821120")), "20260604_215845_395891");
  // marker holds the durable key directly → still resolves the row
  assert.equal(rowResumeKey(pickSessionRowById(resp, "20260604_215845_395891")), "20260604_215845_395891");
  assert.equal(pickSessionRowById(resp, "not-there"), null);
  assert.equal(pickSessionRowById(null, "x"), null);
});

test("pickSessionStatusById: reads the live status for a row matched by its real id", () => {
  const resp = {
    result: {
      sessions: [
        { id: "real-1", status: "working" },
        { id: "real-2", status: "idle" },
      ],
    },
  };
  assert.equal(pickSessionStatusById(resp, "real-1"), "working");
  assert.equal(pickSessionStatusById(resp, "real-2"), "idle");
  assert.equal(pickSessionStatusById(resp, "absent"), "", "absent id → '' (treated as not-idle)");
  assert.equal(pickSessionStatusById(resp, ""), "");
});

// ---------------------------------------------------------------------------
// pickSessionStatusForKey + isGatewaySessionIdle — WS5 Task 5.2 turn-END signal.
// The gateway tracks session["running"] (True during a turn) and surfaces it as
// each session.active_list row's `status` (_session_live_status: running→"working",
// else "idle"; "starting"/"waiting" transitional). The managed-host turn-END
// signal observes this: status reads "idle" after a turn was submitted → the turn
// ended → POST /turn-end. This is the gateway's OWN process state, NOT the aify
// server's derived status (anti-feedback-loop safe).
// ---------------------------------------------------------------------------

test("isGatewaySessionIdle: true for the done/at-prompt statuses", () => {
  // 2026-06-06: the hermes gateway reports "ready" (the "─ ready │" prompt footer) when a
  // turn is DONE, not the literal "idle" — recognizing only "idle" left managed hermes stuck
  // in `working`. The done/at-prompt states all mean turn-end.
  for (const s of ["idle", "IDLE", "ready", "Ready", "done", "complete", "completed", "finished"]) {
    assert.equal(isGatewaySessionIdle(s), true, `status ${JSON.stringify(s)} must read as idle/done`);
  }
});

test("isGatewaySessionIdle: false for working/transitional/unknown (never end a live turn early)", () => {
  // working = mid-turn; starting/waiting = transitional (agent building / pending approval)
  // — NOT idle. An unknown/empty status must NOT be read as idle, or a gateway hiccup would
  // falsely end a live turn (the #172 under-show-working trap). (The detector's submit-race
  // guard + 3-tick debounce further protect the now-broader done-states above.)
  for (const s of ["working", "starting", "waiting", "", undefined, null]) {
    assert.equal(isGatewaySessionIdle(s), false, `status ${JSON.stringify(s)} must not be idle`);
  }
});

test("isSessionBusyError recognizes hermes 4009 by code", () => {
  assert.equal(isSessionBusyError({ code: 4009, message: "session busy" }), true);
  assert.equal(isSessionBusyError({ code: 4009 }), true);
});

test("isSessionBusyError recognizes by message text when code is absent", () => {
  assert.equal(isSessionBusyError({ message: "Session busy, retry later" }), true);
});

test("isSessionBusyError rejects unrelated errors", () => {
  assert.equal(isSessionBusyError({ code: 5000, message: "policy denied" }), false);
  assert.equal(isSessionBusyError(null), false);
  assert.equal(isSessionBusyError(undefined), false);
});

test("isSessionGoneError: only hermes saying that the conversation does not exist", () => {
  for (const gone of [{ code: 4007, message: "session not found" }, { code: 4001, message: "not_found", data: { reason: "not_found" } }]) assert.equal(isSessionGoneError(gone), true, JSON.stringify(gone));
  // "Try again", another thing that is missing, a hermes without the method, a failure: none says that a conversation is gone.
  for (const other of [{ code: 4007, message: "session no longer live; retry resume" }, { code: 4007, message: "session_key required" },
    { code: 4064, message: "profile 'work' not found" }, { code: -32601, message: "unknown method: session.resume" }, { code: 5000, message: "storage_unavailable" },
    { code: 4003, message: "permission_denied" }, new Error("hermes gateway WS closed"), null]) assert.equal(isSessionGoneError(other), false, JSON.stringify(other));
});

test("buildSessionResumeFrame: opens one conversation by its id", () => {
  assert.deepEqual(buildSessionResumeFrame({ id: 7, sessionId: "own-key" }),
    { jsonrpc: "2.0", id: 7, method: "session.resume", params: { session_id: "own-key", cols: 80 } });
});

test("rowRealId: the live id in any of its spellings, and none without a row", () => {
  for (const row of [{ id: "a", session_key: "k" }, { session_id: "a" }, { sessionId: " a " }]) assert.equal(rowRealId(row), "a");
  for (const row of [null, {}, { session_key: "k" }]) assert.equal(rowRealId(row), "");
});

test("isSessionNotOpenedError: only hermes 1.0.7+ refusing a connection that has not opened the conversation", () => {
  for (const refused of [{ message: "permission_denied" }, { code: 4003, message: "refused", data: { reason: "permission_denied" } }]) assert.equal(isSessionNotOpenedError(refused), true);
  for (const other of [{ code: 4009, message: "session busy" }, { message: "not_found" }, new Error("closed"), null]) assert.equal(isSessionNotOpenedError(other), false);
});
