// The lifecycle actions, tested by CALLING them.
//
// These are the buttons that change what an agent IS or stop what it is doing. Two of them end running
// work (`stopAgentWorker`, `requestSessionControl('stop')`) and two are irreversible (`removeAgent`,
// `deleteSessionById`). None of it was reachable by a test while it lived in app.js.
//
// So the assertions are about REQUESTS, not rendering: a control either reached the server or it did
// not. The confirmations are behaviour — an operator who answers No must have nothing sent — and every
// destructive action is checked in both directions, because a confirmation that is asked and then
// ignored is worse than no confirmation at all.

import assert from "node:assert/strict";
import test from "node:test";

import { setApiBase } from "./api-client.mjs";
import { state } from "./state.mjs";
import {
  deleteSessionById,
  initAgentSessionActions,
  openAgentChat,
  removeAgent,
  requestBulkSessionControl,
  requestSessionControl,
  resolveAgentSession,
  stopAgentWorker,
  submitContinue,
  switchAgentSessionMode,
} from "./agent-session-actions.mjs";

function makeEl(extra = {}) {
  return {
    innerHTML: "", textContent: "", className: "", value: "", hidden: false, disabled: false,
    checked: false, offsetParent: {}, dataset: {}, style: {}, children: [], firstElementChild: null,
    classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {}, appendChild() {}, setAttribute() {},
    remove() {}, focus() {}, scrollTo() {},
    ...extra,
  };
}

/** A dialog overlay that answers on a microtask — see run-inspector.test.mjs for why the timing matters. */
function makeDialog(answer, typed) {
  const listeners = new Map();
  const button = (key) => makeEl({ addEventListener: (ev, fn) => { if (ev === "click") listeners.set(key, fn); } });
  const confirmBtn = button("confirm");
  const cancelBtn = button("cancel");
  const input = makeEl({ value: typed ?? "" });
  const overlay = makeEl({
    querySelector: (sel) => ({ ".dialog-confirm": confirmBtn, ".dialog-cancel": cancelBtn, ".dialog-input": input }[sel] ?? null),
    querySelectorAll: () => [cancelBtn, confirmBtn],
  });
  overlay.__answer = () => {
    input.value = typed ?? "";
    const fn = listeners.get(answer ? "confirm" : "cancel");
    if (fn) fn();
  };
  return overlay;
}

function withActions({ confirm = true, prompt = "typed", fields = {}, deps = {}, payload = { ok: true, agents: [], sessions: [] } } = {}) {
  const els = new Map();
  const sent = [];
  const created = [];
  const saved = { document: globalThis.document, fetch: globalThis.fetch, requestAnimationFrame: globalThis.requestAnimationFrame };
  globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
  globalThis.document = {
    getElementById: (id) => {
      if (!els.has(id)) els.set(id, makeEl(id in fields ? { value: fields[id], checked: fields[id] === true } : {}));
      return els.get(id);
    },
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: () => { const el = makeDialog(confirm, prompt); created.push(el); return el; },
    addEventListener() {},
    removeEventListener() {},
    body: {
      appendChild: (el) => { if (el && el.className === "dialog-overlay") queueMicrotask(() => el.__answer()); },
      classList: { add() {}, remove() {} },
      style: { setProperty() {} },
    },
    activeElement: null,
  };
  globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    if (method !== "GET") sent.push({ url: String(url), method, body: options.body });
    return { ok: true, status: 200, statusText: "OK", json: async () => payload, text: async () => JSON.stringify(payload) };
  };
  setApiBase("");
  const calls = { refresh: 0, refreshSoon: 0, closeInspector: 0, renderSessionWorkspace: 0, setPage: [], chatClosed: 0, read: [] };
  initAgentSessionActions({
    chatController: { close: () => { calls.chatClosed += 1; }, open: (sel) => { state.chat.selected = sel; }, render() {}, renderRail() {}, renderConversation() {} },
    closeInspector: () => { calls.closeInspector += 1; },
    markConversationRead: async (id) => { calls.read.push(id); },
    refresh: async () => { calls.refresh += 1; },
    refreshSoon: () => { calls.refreshSoon += 1; },
    renderSessionWorkspace: () => { calls.renderSessionWorkspace += 1; },
    setPage: (page) => { calls.setPage.push(page); },
    ...deps,
  });
  Object.assign(state, {
    agents: [{ id: "coder", sessionMode: "resident" }],
    sessions: [{ id: "s1", agentId: "coder" }, { id: "s2", agentId: "tester" }],
    selectedSessionIds: new Set(),
    chat: { ...(state.chat || {}), selected: null, identity: "dashboard" },
  });
  const said = (fragment) => created.some((el) => String(el.textContent || "").includes(fragment) || String(el.innerHTML || "").includes(fragment));
  return { els, sent, calls, said, restore: () => Object.assign(globalThis, saved) };
}

const mutating = (h) => h.sent.map((r) => `${r.method} ${r.url}`);

// --- the destructive four, both directions ------------------------------------------------------

test("STOPPING A WORKER IS CONFIRMED, AND No SENDS NOTHING", async () => {
  const no = withActions({ confirm: false });
  try {
    await stopAgentWorker("coder");
    assert.deepEqual(mutating(no), [], "answering No must not end the agent's turn");
  } finally { no.restore(); }

  const yes = withActions({ confirm: true });
  try {
    await stopAgentWorker("coder");
    assert.deepEqual(mutating(yes), ["POST /agents/coder/stop-worker"]);
  } finally { yes.restore(); }
});

test("stop-worker AWAITS the refresh before re-rendering the drawer", async () => {
  // Rendering straight after the POST painted the drawer from the PRE-stop roster, so it showed the
  // old status and a live "Stop worker" button for a worker that was already gone.
  const order = [];
  const h = withActions({ deps: { refresh: async () => { order.push("refresh"); } } });
  try {
    globalThis.fetch = async (url, options = {}) => {
      if ((options.method || "GET") !== "GET") order.push("post");
      return { ok: true, status: 200, statusText: "OK", text: async () => "{}" };
    };
    await stopAgentWorker("coder");
    assert.deepEqual(order, ["post", "refresh"], "the fresh state must be pulled before the redraw");
  } finally { h.restore(); }
});

test("a FAILING refresh still leaves the drawer usable", async () => {
  // The poll is best-effort here; losing it must not swallow the stop that already succeeded.
  const h = withActions({ deps: { refresh: async () => { throw new Error("poll down"); } } });
  try {
    await assert.doesNotReject(() => stopAgentWorker("coder"));
    assert.deepEqual(mutating(h), ["POST /agents/coder/stop-worker"], "the stop itself must still have gone out");
  } finally { h.restore(); }
});

test("REMOVING AN AGENT IS CONFIRMED — it tombstones the identity", async () => {
  const no = withActions({ confirm: false });
  try {
    await removeAgent("coder");
    assert.deepEqual(mutating(no), []);
    assert.equal(no.calls.closeInspector, 0, "nothing may be torn down when the operator said No");
  } finally { no.restore(); }

  const yes = withActions({ confirm: true });
  try {
    await removeAgent("coder");
    assert.deepEqual(mutating(yes), ["DELETE /agents/coder"]);
    assert.equal(yes.calls.closeInspector, 1, "the drawer for a removed agent must close");
    assert.equal(yes.calls.refreshSoon, 1);
  } finally { yes.restore(); }
});

test("a removal that deleted nothing is not reported as Removed (0.9.8 audit)", async () => {
  const gone = withActions({ confirm: true, payload: { ok: false, agentId: "coder" } });
  try {
    await removeAgent("coder");
    assert.equal(gone.said("Nothing removed: coder was not found"), true, "ok:false must say nothing was removed");
    assert.equal(gone.said("Removed coder"), false, "and must not claim it was");
  } finally { gone.restore(); }
  const done = withActions({ confirm: true });
  try {
    await removeAgent("coder");
    assert.equal(done.said("Removed coder"), true, "positive control: a real removal still says Removed");
  } finally { done.restore(); }
});

test("DELETING A SESSION IS CONFIRMED", async () => {
  const no = withActions({ confirm: false });
  try {
    await deleteSessionById("s1");
    assert.deepEqual(mutating(no), []);
  } finally { no.restore(); }

  const yes = withActions({ confirm: true });
  try {
    await deleteSessionById("s1");
    assert.deepEqual(mutating(yes), ["DELETE /sessions/s1"]);
  } finally { yes.restore(); }
});

test("a session control is confirmed by default and NAMES what it will do", async () => {
  // `recreate` discards the native session. The three labels exist so the confirmation says which of
  // the three it is; a generic "Are you sure?" on a reset is how an operator loses a context window.
  for (const [action, path] of [["stop", "s1"], ["restart", "s1"], ["recreate", "s1"]]) {
    const no = withActions({ confirm: false });
    try {
      await requestSessionControl(path, action);
      assert.deepEqual(mutating(no), [], `${action} must not be sent when declined`);
    } finally { no.restore(); }
  }
  const yes = withActions({ confirm: true });
  try {
    await requestSessionControl("s1", "recreate");
    assert.deepEqual(mutating(yes), ["POST /sessions/s1/control"]);
    assert.equal(JSON.parse(yes.sent[0].body).action, "recreate");
    assert.equal(yes.calls.refresh, 1);
  } finally { yes.restore(); }
});

test("confirmAction=false skips the prompt — the flag the BULK path relies on", async () => {
  // Bulk asks once for the whole selection. If the per-session call still prompted, the operator would
  // answer the same question N times, and answering No to the fifth would leave four already done.
  const h = withActions({ confirm: false });
  try {
    await requestSessionControl("s1", "stop", false, false);
    assert.deepEqual(mutating(h), ["POST /sessions/s1/control"], "an unconfirmed call must go straight out");
    assert.equal(h.calls.refresh, 0, "…and refreshAfter=false must not poll per session");
  } finally { h.restore(); }
});

test("BULK CONTROL ASKS ONCE AND ACTS ON EVERY SELECTED SESSION", async () => {
  const h = withActions({ confirm: true });
  try {
    state.selectedSessionIds = new Set(["s1", "s2"]);
    await requestBulkSessionControl("stop");
    assert.deepEqual(mutating(h).sort(), ["POST /sessions/s1/control", "POST /sessions/s2/control"]);
  } finally { h.restore(); }
});

test("bulk control with NOTHING selected sends nothing", async () => {
  const h = withActions({ confirm: true });
  try {
    state.selectedSessionIds = new Set();
    await requestBulkSessionControl("stop");
    assert.deepEqual(mutating(h), [], "an empty selection must be a no-op, not an all-sessions action");
  } finally { h.restore(); }
});

test("declining the bulk confirmation stops ALL of them, not just the first", async () => {
  const h = withActions({ confirm: false });
  try {
    state.selectedSessionIds = new Set(["s1", "s2"]);
    await requestBulkSessionControl("stop");
    assert.deepEqual(mutating(h), []);
  } finally { h.restore(); }
});

// --- guards -------------------------------------------------------------------------------------

test("every action is a no-op on a missing id, rather than hitting an undefined path", async () => {
  // `/agents/undefined/stop-worker` is a real request that a server may answer surprisingly.
  const h = withActions({ confirm: true });
  try {
    await stopAgentWorker("");
    await removeAgent(null);
    await deleteSessionById(undefined);
    await requestSessionControl("", "stop");
    await requestSessionControl("s1", "");
    assert.deepEqual(mutating(h), []);
  } finally { h.restore(); }
});

test("a failed request TELLS THE OPERATOR instead of rejecting into nothing", async () => {
  for (const run of [
    () => stopAgentWorker("coder"),
    () => removeAgent("coder"),
    () => deleteSessionById("s1"),
    () => requestSessionControl("s1", "stop"),
  ]) {
    const h = withActions({ confirm: true });
    try {
      globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
      await assert.doesNotReject(run, "a network failure must be caught");
    } finally { h.restore(); }
  }
});

// --- the rest -----------------------------------------------------------------------------------

test("resolveAgentSession posts confirm and keep to different endpoints", async () => {
  // Sticky identity: an agent in `session-changed` is resolved by confirming the NEW id or keeping the
  // pinned handle. Sending one where the other was meant silently pins the wrong session.
  for (const mode of ["confirm", "keep"]) {
    const h = withActions({ confirm: true });
    try {
      await resolveAgentSession("coder", mode);
      assert.equal(h.sent.length, 1, `${mode} must send exactly one request`);
      assert.match(h.sent[0].url, new RegExp(mode), `${mode} must not reach the other endpoint`);
    } finally { h.restore(); }
  }
});

test("openAgentChat selects the conversation and navigates to Chat", async () => {
  const h = withActions();
  try {
    openAgentChat("coder");
    assert.equal(state.chat.selected, "dm:coder");
    assert.deepEqual(h.calls.setPage, ["chat"]);
  } finally { h.restore(); }
});

test("openAgentChat with no id (or 'dashboard') navigates but opens NO conversation", async () => {
  // Not a no-op, and my first version of this asserted it was. Landing on Chat is right — the operator
  // clicked something that means "go to Chat" — but selecting `dm:` or `dm:dashboard` would open a
  // conversation with nobody, or with the dashboard itself.
  for (const id of ["", null, "dashboard"]) {
    const h = withActions();
    try {
      state.chat.selected = "dm:previous";
      openAgentChat(id);
      assert.deepEqual(h.calls.setPage, ["chat"], `${JSON.stringify(id)} must still navigate to Chat`);
      assert.equal(state.chat.selected, "dm:previous", "…without switching the open conversation");
    } finally { h.restore(); }
  }
});

test("switchAgentSessionMode PATCHes the requested mode", async () => {
  const h = withActions({ confirm: true });
  try {
    await switchAgentSessionMode("coder", "managed", { force: true });
    const patch = h.sent.find((r) => r.method === "PATCH");
    assert.ok(patch, "a mode switch must reach the server");
    assert.match(patch.url, /\/agents\/coder\/session-mode$/);
    assert.equal(JSON.parse(patch.body).mode, "managed");
  } finally { h.restore(); }
});

test("A SUCCESSFUL SWITCH APPLIES THE SERVER'S ANSWER IMMEDIATELY, not on the next poll", async () => {
  // The poll is ~15s away. Without this the chip the operator just clicked keeps showing the OLD mode
  // for the rest of that window, which reads as the click not having worked — and the usual response to
  // that is to click it again.
  const h = withActions({ confirm: true });
  try {
    // The mode switch reads the authenticated Response with `res.json()`, while `api()` reads
    // `.text()`. Supply both interfaces so this fake models the browser Response.
    const answer = { mode: "managed", agent: { id: "coder", sessionMode: "managed", status: "available" } };
    globalThis.fetch = async () => ({
      ok: true, status: 200, statusText: "OK",
      json: async () => answer, text: async () => JSON.stringify(answer),
    });
    state.sessions = [{ id: "s1", agentId: "coder", mode: "managed-warm" }];
    await switchAgentSessionMode("coder", "managed");
    assert.equal(state.agents[0].sessionMode, "managed", "the roster row must carry the new mode");
    assert.equal(state.agents[0].status, "available", "…and the rest of the returned agent, not just the mode");
    // THE AGENT ROW IS THE OPTIMISTIC PAINT. This used to assert `state.sessions[0].sessionMode`,
    // and a loop wrote that key so the assertion could find it -- but nothing reads it: the drawer
    // and the directory read `agent.sessionMode || session.mode`, the console reads
    // `agent?.sessionMode || session?.ownerMode`, and /sessions emits no `sessionMode` at all. The
    // write was inert and the test proved the write rather than the effect.
    assert.equal(state.sessions[0].sessionMode, undefined,
      "a key no reader consults must not be invented on the session row");
    assert.equal(h.calls.renderSessionWorkspace, 1, "…and the surface must repaint without waiting");
  } finally { h.restore(); }
});

test("the server's mode WINS over the requested one", async () => {
  // The API is allowed to answer with something other than what was asked. Trusting the request would
  // paint a mode the agent is not in.
  const h = withActions({ confirm: true });
  try {
    globalThis.fetch = async () => ({
      ok: true, status: 200, statusText: "OK",
      json: async () => ({ mode: "resident" }), text: async () => JSON.stringify({ mode: "resident" }),
    });
    state.agents = [{ id: "coder", sessionMode: "managed" }];
    await switchAgentSessionMode("coder", "managed");
    assert.equal(state.agents[0].sessionMode, "resident", "the answer, not the request, is what is painted");
  } finally { h.restore(); }
});

test("submitContinue sends nothing for a session id that does not exist", async () => {
  // WHAT THIS USED TO CLAIM, and why it proved nothing. It was written as "an empty continue sends
  // nothing", passed `"coder"` -- an AGENT id, where the function takes a SESSION id -- and set a
  // field named `continue-body`, which `submitContinue` does not read (it reads `cont-packet`). So it
  // returned at `Session not found` on its first line and never reached the behaviour in its name.
  // Kept, renamed to what it actually exercises, with a real case added beside it below.
  const missing = withActions();
  try {
    await submitContinue("coder", false);
    assert.deepEqual(mutating(missing), [], "an unknown session must not reach the server");
  } finally { missing.restore(); }
});

test("submitContinue posts the session's OWN environment and runtime", async () => {
  const h = withActions();
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    await submitContinue("s1", false);
    assert.deepEqual(mutating(h), ["POST /spawn-requests"]);
    const body = JSON.parse(h.sent[0].body);
    assert.equal(body.environmentId, "env-real");
    assert.equal(body.runtime, "claude-code");
  } finally { h.restore(); }
});

test("Native fork sends the selected session once, without fetching a handoff or accepting edited scope", async () => {
  const h = withActions({ fields: { 'cont-mode': 'fork', 'cont-agent-id': 'child', 'cont-env': 'wrong-env',
    'cont-runtime': 'hermes', 'cont-workspace': '/wrong', 'cont-fork-brief': 'Child only' } });
  try {
    state.sessions = [{ id: 's1', agentId: 'parent', environmentId: 'env-real', runtime: 'claude-code', workspace: '/actual', supportsNativeFork: true }];
    const requests = answer(h, { '/spawn-requests': { definitionRequest: { id: 'queued' } } });
    await submitContinue('s1', true);
    assert.deepEqual(requests, ['POST /spawn-requests']);
    const body = JSON.parse(h.sent[0].body);
    assert.deepEqual([body.mode, body.forkFrom, body.forkFromSessionId], ['managed-fork', 'parent', 's1']);
    assert.deepEqual([body.environmentId, body.runtime, body.workspace, body.initialMessage], ['env-real', 'claude-code', '/actual', 'Child only']);
    assert.equal(Object.hasOwn(body, 'resumePolicy'), false);
  } finally { h.restore(); }
});

test("A SESSION WITH NO BINDING SENDS NOTHING, rather than posting the word on the screen", async () => {
  // THE DEFECT. `sessionEnvironmentId` used to answer the display sentinel 'unassigned' and
  // `sessionRuntime` answered 'runtime', so this exact call posted
  // `{environmentId: "unassigned", runtime: "runtime"}` to /spawn-requests -- which replies
  // `Environment "unassigned" not found`, naming an environment that has never existed on any host
  // and sending the operator to look for it. The two fields the form could not fill are now refused
  // by the form, which is the only place that knows they were never typed.
  const h = withActions();
  try {
    state.sessions = [{ id: "s1", agentId: "coder" }];
    await submitContinue("s1", false);
    assert.deepEqual(mutating(h), [], "a fabricated environment id must not reach /spawn-requests");
  } finally { h.restore(); }
});

test("EACH GUARD IS TESTED ALONE, so neither can be deleted quietly", async () => {
  // Both fields empty proves only that SOMETHING refused. Removing the environment guard left the
  // runtime guard blocking the same case, so the suite stayed green with half the fix gone. One
  // field at a time is what makes each guard's absence visible.
  for (const [label, session] of [
    ["no environment", { id: "s1", agentId: "coder", runtime: "claude-code" }],
    ["no runtime", { id: "s1", agentId: "coder", environmentId: "env-real" }],
  ]) {
    const h = withActions();
    try {
      state.sessions = [session];
      await submitContinue("s1", false);
      assert.deepEqual(mutating(h), [], `${label}: the request must not go out`);
    } finally { h.restore(); }
  }
});

test("a typed environment and runtime are enough on their own", async () => {
  // The other direction: the guard refuses a MISSING value, never a session that simply carries none
  // while the operator supplies it. A guard that cannot be satisfied is a broken button.
  const h = withActions({ fields: { "cont-env": "env-typed", "cont-runtime": "codex" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder" }];
    await submitContinue("s1", false);
    assert.deepEqual(mutating(h), ["POST /spawn-requests"]);
    const body = JSON.parse(h.sent[0].body);
    assert.equal(body.environmentId, "env-typed");
    assert.equal(body.runtime, "codex");
  } finally { h.restore(); }
});

// --- compaction: native, and the handoff's first message ---------------------------------------------

/** Replace the harness fetch with one that answers per path and records every request. */
function answer(h, byPath) {
  const all = [];
  globalThis.fetch = async (url, options = {}) => {
    const method = (options.method || "GET").toUpperCase();
    const path = String(url).split("?")[0];
    all.push(`${method} ${url}`);
    if (method !== "GET") h.sent.push({ url: String(url), method, body: options.body });
    const payload = byPath[path] ?? { ok: true };
    return { ok: true, status: 200, statusText: "OK", json: async () => payload, text: async () => JSON.stringify(payload) };
  };
  return all;
}

test("NATIVE COMPACT asks the service and sends no spawn, and a refusal leaves the form open", async () => {
  const ok = withActions({ fields: { "cont-mode": "native" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    answer(ok, { "/agents/coder/compact/native": { ok: true, command: "/compact" } });
    await submitContinue("s1", false);
    assert.deepEqual(mutating(ok), ["POST /agents/coder/compact/native"], "native must not also queue a handoff");
    assert.deepEqual(JSON.parse(ok.sent[0].body), { from: "dashboard", sessionId: "s1" },
      "the service picks the command; the form sends who asks and WHICH session was picked, so a stale row is refused");
    assert.equal(ok.calls.closeInspector, 1);
  } finally { ok.restore(); }

  const refused = withActions({ fields: { "cont-mode": "native" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    answer(refused, { "/agents/coder/compact/native": { ok: false, refused: "mid-turn", message: "coder is mid-turn" } });
    await submitContinue("s1", false);
    assert.deepEqual(mutating(refused), ["POST /agents/coder/compact/native"], "a refusal must not fall back to a handoff");
    assert.equal(refused.calls.closeInspector, 0, "the form stays open so the operator can choose handoff instead");
  } finally { refused.restore(); }
});

test("NATIVE COMPACT of a busy agent says it waits, not that it was queued", async () => {
  const h = withActions({ fields: { "cont-mode": "native" } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    answer(h, { "/agents/coder/compact/native": { ok: true, deferred: true, command: "/compact" } });
    await submitContinue("s1", false);
    const said = created.map((el) => el.textContent).filter(Boolean).join("\n");
    assert.match(said, /coder is busy: \/compact is typed when its turn ends/);
    assert.doesNotMatch(said, /Queued/);
  } finally { h.restore(); }
});

test("continue-as never goes native, even with the native box left checked", async () => {
  const h = withActions({ fields: { "cont-mode": "native", "cont-agent-id": "coder-2", "cont-packet": "typed" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    answer(h, {});
    await submitContinue("s1", true);
    assert.deepEqual(mutating(h), ["POST /spawn-requests"]);
  } finally { h.restore(); }
});

test("A HANDOFF WITH AN EMPTY PACKET SENDS THE SERVICE'S BRIEF, never an empty first message", async () => {
  const h = withActions({ fields: { "cont-recent": "4" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    const all = answer(h, { "/agents/coder/compact/handoff-brief": { ok: true, recentMessages: 4, text: "THE BRIEF" } });
    await submitContinue("s1", false);
    assert.ok(all.includes("GET /agents/coder/compact/handoff-brief?sessionId=s1&recentMessages=4"), all.join("\n"));
    assert.equal(JSON.parse(h.sent.at(-1).body).initialMessage, "THE BRIEF");
  } finally { h.restore(); }

  const typed = withActions({ fields: { "cont-packet": "operator's own packet" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    const all = answer(typed, {});
    await submitContinue("s1", false);
    assert.ok(!all.some((r) => r.includes("handoff-brief")), "a packet the operator wrote is sent as written");
    assert.equal(JSON.parse(typed.sent.at(-1).body).initialMessage, "operator's own packet");
  } finally { typed.restore(); }
});

test("A BRIEF FILLED FOR ANOTHER COUNT IS FETCHED AGAIN; text the operator edited is sent as written", async () => {
  // Review of 7f638a65: the brief was filled for 10, the operator changed the count to 3, and the old
  // "read your last 10" text was spawned.
  const filledFor10 = (value) => ({ value, dataset: { briefText: "READ 10", briefFor: "10" } });
  const stale = withActions({ fields: { "cont-recent": "3" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    Object.assign(document.getElementById("cont-packet"), filledFor10("READ 10"));
    const all = answer(stale, { "/agents/coder/compact/handoff-brief": { ok: true, recentMessages: 3, text: "READ 3" } });
    await submitContinue("s1", false);
    assert.ok(all.includes("GET /agents/coder/compact/handoff-brief?sessionId=s1&recentMessages=3"), all.join("\n"));
    assert.equal(JSON.parse(stale.sent.at(-1).body).initialMessage, "READ 3");
  } finally { stale.restore(); }

  const edited = withActions({ fields: { "cont-recent": "3" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    Object.assign(document.getElementById("cont-packet"), filledFor10("READ 10, and my note"));
    const all = answer(edited, {});
    await submitContinue("s1", false);
    assert.ok(!all.some((r) => r.includes("handoff-brief")), "the operator's edit is theirs, whatever the count");
    assert.equal(JSON.parse(edited.sent.at(-1).body).initialMessage, "READ 10, and my note");
  } finally { edited.restore(); }

  const same = withActions({ fields: { "cont-recent": "10" } });
  try {
    state.sessions = [{ id: "s1", agentId: "coder", environmentId: "env-real", runtime: "claude-code" }];
    Object.assign(document.getElementById("cont-packet"), filledFor10("READ 10"));
    const all = answer(same, {});
    await submitContinue("s1", false);
    assert.ok(!all.some((r) => r.includes("handoff-brief")), "CONTROL: an unchanged count sends the brief already there");
    assert.equal(JSON.parse(same.sent.at(-1).body).initialMessage, "READ 10");
  } finally { same.restore(); }
});

test("INIT REFUSES A PARTIAL BAG", () => {
  const full = {
    chatController: { close() {}, open() {} }, closeInspector() {}, markConversationRead: async () => {},
    refresh: async () => {}, refreshSoon() {}, renderSessionWorkspace() {}, setPage() {},
  };
  for (const missing of Object.keys(full)) {
    const partial = { ...full };
    delete partial[missing];
    assert.throws(() => initAgentSessionActions(partial), new RegExp(missing), `omitting ${missing} must throw`);
  }
  assert.doesNotThrow(() => initAgentSessionActions(full));
});

// --- submitAgentEdit ---------------------------------------------------------------------------
import { submitAgentEdit } from "./agent-session-actions.mjs";

test("submitAgentEdit sends only the fields that changed, and a declined rename sends nothing", async () => {
  const edited = withActions({ confirm: true, fields: { "edit-agent-id": "coder", "edit-agent-desc": "new words", "edit-agent-handle": "" } });
  try {
    await submitAgentEdit("coder");
    assert.deepEqual(mutating(edited), ["PATCH /agents/coder/description"],
      "an unchanged handle, no environment and no rename must not be written");
  } finally { edited.restore(); }

  const declined = withActions({ confirm: false, fields: { "edit-agent-id": "coder-2", "edit-agent-desc": "new words", "edit-agent-handle": "" } });
  try {
    await submitAgentEdit("coder");
    assert.deepEqual(mutating(declined), [], "cancelling the rename prompt must leave every field alone");
  } finally { declined.restore(); }
});

test("SAVE DOES NOT RE-ASSIGN THE ENVIRONMENT THE FORM PRESELECTED (2026-10-14, D3)", async () => {
  // The service marks a running session lost and the agent offline on an assignment, so re-posting the
  // current environment on every Save knocked a working agent over when only its description changed.
  const kept = { "edit-agent-id": "coder", "edit-agent-desc": "new words", "edit-agent-handle": "",
    "edit-agent-env": "env-1", "edit-agent-runtime": "codex", "edit-agent-workspace": "/w" };
  const managed = [{ id: "coder", runtime: "codex", cwd: "/w", runtimeState: { environmentId: "env-1" } }];
  const same = withActions({ confirm: true, fields: kept });
  state.agents = managed;
  try {
    await submitAgentEdit("coder");
    assert.deepEqual(mutating(same), ["PATCH /agents/coder/description"]);
  } finally { same.restore(); }

  // CONTROL: another environment is a real request.
  const moved = withActions({ confirm: true, fields: { ...kept, "edit-agent-env": "env-2" } });
  state.agents = managed;
  try {
    await submitAgentEdit("coder");
    assert.deepEqual(mutating(moved), ["PATCH /agents/coder/description", "POST /agents/coder/environment"]);
  } finally { moved.restore(); }
});

// --- a failed mode switch is a toast, not a JSON drawer (v0.7 C16) ------------------------------------

test("A MODE SWITCH THAT CANNOT REACH THE SERVICE SAYS SO IN A TOAST, not a JSON drawer", async () => {
  const h = withActions();
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  try {
    globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
    await switchAgentSessionMode("coder", "managed");
    globalThis.fetch = async () => ({ ok: false, status: 500, statusText: "err", json: async () => ({ detail: "boom" }), text: async () => "{}" });
    await switchAgentSessionMode("coder", "managed");
    const said = created.map((el) => el.textContent).filter(Boolean);
    assert.ok(said.some((t) => /Mode switch failed: Failed to fetch/.test(t)), `no toast for the network error: ${said}`);
    assert.ok(said.some((t) => /Mode switch failed: boom/.test(t)), "the refusal still names its reason");
  } finally { h.restore(); }
});

// --- session confirmations wear the red button and use the button's words (v0.7 C21) ------------------

/** Run `act` and return every confirmation dialog's markup it raised. */
async function dialogsRaisedBy(act, { selected = [] } = {}) {
  const h = withActions({ confirm: false });
  const dialogs = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); dialogs.push(el); return el; };
  try {
    state.selectedSessionIds = new Set(selected);
    await act();
    return dialogs.map((d) => d.innerHTML).filter(Boolean);
  } finally { h.restore(); }
}

test("STOPPING OR RESETTING A SESSION ASKS WITH THE DANGER TONE", async () => {
  // Both end live work, and they asked in the same neutral dialog as a harmless action.
  for (const action of ["stop", "recreate"]) {
    const [dialog] = await dialogsRaisedBy(() => requestSessionControl("s1", action));
    assert.match(dialog, /dialog-danger/, `${action} is not marked destructive`);
  }
  const [restart] = await dialogsRaisedBy(() => requestSessionControl("s1", "restart"));
  assert.doesNotMatch(restart, /dialog-danger/, "CONTROL: a restart keeps the saved backing and is not red");
});

test("THE BULK RESET ASKS ABOUT A RESET, the word on the button, and in the danger tone", async () => {
  const [dialog] = await dialogsRaisedBy(() => requestBulkSessionControl("recreate"), { selected: ["s1", "s2"] });
  assert.match(dialog, /Reset 2 selected sessions/, "the button says Reset; the question said recreate");
  assert.match(dialog, /dialog-danger/);
});

test("DELETING A SESSION RECORD NAMES WHICH ONE", async () => {
  const [dialog] = await dialogsRaisedBy(() => deleteSessionById("s1"));
  assert.match(dialog, /s1/, "the confirmation named no session");
  assert.match(dialog, /coder/, "…nor its agent");
});

// --- what the service answered is what the operator is told (2026-10-14 audit, D8, D9) ------------

import { modeSwitchMessage, renameNote, sessionHandleNote } from "./agent-session-actions.mjs";

test("a session handle the service did not adopt is said, not reported as updated (D8)", () => {
  assert.match(sessionHandleNote({ state: "session-collision", pendingSessionId: "h2", collisionWith: "other", sessionHandle: "h1" }),
    /not changed: h2 belongs to other; still h1/);
  assert.match(sessionHandleNote({ state: "session-changed", pendingSessionId: "h2", sessionHandle: "h1" }), /waiting for confirmation/);
  assert.equal(sessionHandleNote({ ok: true, sessionHandle: "h2" }), "", "CONTROL: an adopted handle needs no note");
});

test("a mode switch that changed nothing says so, and a warning and takeover command are shown (D9)", () => {
  assert.deepEqual(modeSwitchMessage("a1", { changed: false }, "managed"), { text: "a1 is already managed; nothing changed", tone: "info" });
  const switched = modeSwitchMessage("a1", { changed: true, warning: "worker stopped", resumeCommand: "codex resume t1" }, "resident");
  assert.equal(switched.text, "Switched a1 to resident. worker stopped. Take over with: codex resume t1");
  assert.equal(switched.tone, "warn");
  assert.deepEqual(modeSwitchMessage("a1", { changed: true }, "resident"), { text: "Switched a1 to resident", tone: "ok" }, "CONTROL: a plain switch");
});

test("a switch whose side effect failed says so (action audit #11): the switch landed, the worker release did not", () => {
  const said = modeSwitchMessage("a1", { changed: true, sideEffects: { error: "stop not queued: no live terminal" } }, "resident");
  assert.equal(said.text, "Switched a1 to resident. But: stop not queued: no live terminal");
  assert.equal(said.tone, "warn");
});

test("a rename that orphaned a live session says so (action audit #11); one that did not adds nothing", () => {
  assert.match(renameNote({ hadLiveBridge: true, note: "A live resident session is still running as 'a1' and is now orphaned" }),
    /still running as 'a1'/);
  assert.equal(renameNote({ hadLiveBridge: false, note: "History preserved. Notify teammates." }), "");
  assert.equal(renameNote(null), "");
});

test("THE HANDLERS USE THOSE MESSAGES: a refused handle and an unchanged mode are what the toast says", async () => {
  const h = withActions({ confirm: true, fields: { "edit-agent-id": "coder", "edit-agent-desc": "", "edit-agent-handle": "h2" } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  const answer = (body) => ({ ok: true, status: 200, statusText: "OK", json: async () => body, text: async () => JSON.stringify(body) });
  try {
    state.agents = [{ id: "coder", sessionHandle: "h1", description: "" }];
    globalThis.fetch = async () => answer({ ok: true, state: "session-collision", pendingSessionId: "h2", collisionWith: "other", sessionHandle: "h1" });
    await submitAgentEdit("coder");
    globalThis.fetch = async () => answer({ ok: true, changed: false, mode: "managed" });
    await switchAgentSessionMode("coder", "managed");
    const said = created.map((el) => el.textContent).filter(Boolean);
    assert.ok(said.some((t) => /Session handle not changed: h2 belongs to other/.test(t)), `the refused handle read as updated: ${said}`);
    assert.ok(said.some((t) => /coder is already managed; nothing changed/.test(t)), `an unchanged mode read as switched: ${said}`);
  } finally { h.restore(); }
});

// Action audit #11, through the handler: submitAgentEdit dropped the rename answer, so the service's note that a
// live session still runs under the old id never reached the operator. The note helper alone cannot show that.
// One test per arm (review of a1cea2fb): in a shared loop, a red first arm never ran the control.
for (const [hadLiveBridge, expectNote, name] of [
  [true, true, "A RENAME THAT ORPHANED A LIVE SESSION IS WHAT THE EDIT TOAST SAYS, in warn"],
  [false, false, "CONTROL: a rename with no live session adds no note to the edit toast, which stays ok"],
]) test(name, async () => {
  {
    const h = withActions({ confirm: true, fields: { "edit-agent-id": "coder2", "edit-agent-desc": "", "edit-agent-handle": "h1" } });
    const toasts = [];
    const make = globalThis.document.createElement;
    globalThis.document.createElement = (...a) => {
      const el = make(...a);
      let text = "";
      Object.defineProperty(el, "textContent", { get: () => text, set: (v) => { text = String(v); if (text) toasts.push({ text, el }); }, configurable: true });
      return el;
    };
    const answer = (body) => ({ ok: true, status: 200, statusText: "OK", json: async () => body, text: async () => JSON.stringify(body) });
    try {
      state.agents = [{ id: "coder", sessionHandle: "h1", description: "" }];
      globalThis.fetch = async (url) => String(url).includes("/rename")
        ? answer({ ok: true, changed: true, hadLiveBridge, note: hadLiveBridge
          ? "A live resident session is still running as 'coder' and is now orphaned" : "History preserved. Notify teammates." })
        : answer({ ok: true, agents: [], sessions: [] });
      await submitAgentEdit("coder");
      const edit = toasts.find((t) => /Agent updated/.test(t.text));
      assert.ok(edit, `no edit toast: ${toasts.map((t) => t.text)}`);
      if (expectNote) {
        assert.match(edit.text, /still running as 'coder'/, "the orphan note never reached the toast");
        assert.match(edit.el.className, /toast-warn/);
      } else {
        assert.doesNotMatch(edit.text, /Notify teammates|orphaned/, "a rename with no live session added a note");
        assert.match(edit.el.className, /toast-ok/);
      }
    } finally { h.restore(); }
  }
});

test("A STEP THAT FAILS AFTER OTHERS LANDED SAYS WHAT LANDED, and the screen refreshes", async () => {
  // Review of 0.9.5, D8: the description committed, the handle collided (200), the rename was refused
  // (409), and the operator saw only "Edit failed" with no refresh. Nothing is rolled back; it is said.
  const h = withActions({ confirm: true, fields: { "edit-agent-id": "coder2", "edit-agent-desc": "new words", "edit-agent-handle": "h2" } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  const answer = (status, body) => ({ ok: status < 400, status, statusText: String(status), json: async () => body, text: async () => JSON.stringify(body) });
  try {
    state.agents = [{ id: "coder", sessionHandle: "h1", description: "" }];
    globalThis.fetch = async (url) => {
      if (String(url).includes("/description")) return answer(200, { ok: true });
      if (String(url).includes("/session-handle")) return answer(200, { ok: true, state: "session-collision", pendingSessionId: "h2", collisionWith: "other" });
      if (String(url).includes("/rename")) return answer(409, { detail: "coder is defined on its host; rename it there" });
      return answer(200, { ok: true });
    };
    await submitAgentEdit("coder");
    const said = created.map((el) => el.textContent).filter(Boolean).join(" | ");
    assert.match(said, /Edit stopped at the rename/);
    assert.match(said, /Already saved: description/);
    assert.match(said, /Session handle not changed: h2 belongs to other/, `the handle refusal was dropped: ${said}`);
    assert.equal(h.calls.refresh, 1, "the screen was not refreshed to show what landed");
  } finally { h.restore(); }
});

test("A QUEUED host change is not listed as saved when a later step fails", async () => {
  // Review of 0.9.5, D8 residual: a defined agent's workspace change comes back queued for its host
  // ({ok, agentId, request:{machineId, patch}}); a later rename 409 then read "Already saved: environment"
  // and dropped the note that the change applies only when the host syncs.
  const h = withActions({ confirm: true, fields: {
    "edit-agent-id": "coder2", "edit-agent-desc": "", "edit-agent-handle": "",
    "edit-agent-env": "win32:box:default", "edit-agent-runtime": "claude-code", "edit-agent-workspace": "C:/new",
  } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  const answer = (status, body) => ({ ok: status < 400, status, statusText: String(status), json: async () => body, text: async () => JSON.stringify(body) });
  try {
    state.agents = [{ id: "coder", description: "", sessionHandle: "", runtime: "claude-code", cwd: "C:/old",
      runtimeState: { environmentId: "win32:box:default" } }];
    globalThis.fetch = async (url) => {
      if (String(url).includes("/environment")) return answer(200, { ok: true, agentId: "coder", request: { machineId: "win32:box", patch: { workspace: "C:/new" } } });
      if (String(url).includes("/rename")) return answer(409, { detail: "coder is defined on its host; rename it there" });
      return answer(200, { ok: true });
    };
    await submitAgentEdit("coder");
    const said = created.map((el) => el.textContent).filter(Boolean).join(" | ");
    assert.match(said, /Edit stopped at the rename/);
    assert.doesNotMatch(said, /Already saved: environment/, `a queued change read as saved: ${said}`);
    assert.match(said, /Change of coder requested in aify-env on win32:box; it applies when that host syncs/, said);
    assert.equal(h.calls.refresh, 1);
  } finally { h.restore(); }
});

test("CONTROL: an environment change the service applied IS listed as saved", async () => {
  const h = withActions({ confirm: true, fields: {
    "edit-agent-id": "coder2", "edit-agent-desc": "", "edit-agent-handle": "",
    "edit-agent-env": "win32:box:default", "edit-agent-runtime": "claude-code", "edit-agent-workspace": "C:/new",
  } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  const answer = (status, body) => ({ ok: status < 400, status, statusText: String(status), json: async () => body, text: async () => JSON.stringify(body) });
  try {
    state.agents = [{ id: "coder", description: "", sessionHandle: "", runtime: "claude-code", cwd: "C:/old",
      runtimeState: { environmentId: "win32:box:default" } }];
    globalThis.fetch = async (url) => (String(url).includes("/rename")
      ? answer(409, { detail: "taken" })
      : answer(200, { ok: true, agentId: "coder", environmentId: "win32:box:default" }));
    await submitAgentEdit("coder");
    const said = created.map((el) => el.textContent).filter(Boolean).join(" | ");
    assert.match(said, /Already saved: environment/, said);
    assert.doesNotMatch(said, /requested in aify-env/);
  } finally { h.restore(); }
});

test("A DEFINED agent's Edit is ONE definition request of what changed, asked first, with no rename", async () => {
  // Operator, 2026-10-28: Edit completes, with no half-saved edit. The host refusing (another change waiting)
  // must leave the description unsaved, and a changed id field never renames an agent its host defines: no rename is
  // even offered, so a declined rename prompt (confirm: false) cannot stop the save.
  const h = withActions({ confirm: false, fields: {
    "edit-agent-id": "coder2", "edit-agent-desc": "new words", "edit-agent-handle": "",
    "edit-def-model": "opus", "edit-def-name": "Coder", "edit-def-runtime": "claude-code",
  } });
  const created = [];
  const make = globalThis.document.createElement;
  globalThis.document.createElement = (...a) => { const el = make(...a); created.push(el); return el; };
  const answer = (status, body) => ({ ok: status < 400, status, statusText: String(status), json: async () => body, text: async () => JSON.stringify(body) });
  const asked = [];
  try {
    state.agents = [{ id: "coder", description: "", sessionHandle: "", runtime: "claude-code",
      definition: { state: "defined", ownerMachineId: "win32:box", harnessOfRuntime: { "claude-code": "claude" },
        fields: { name: "Coder", harness: "claude", model: "" } } }];
    globalThis.fetch = async (url, init) => {
      asked.push([String(url), init?.body || ""]);
      if (String(url).includes("/agent-definitions/coder/requests")) return answer(409, { detail: "coder already has a change waiting" });
      return answer(200, { ok: true });
    };
    await submitAgentEdit("coder");
    let said = created.map((el) => el.textContent).filter(Boolean).join(" | ");
    assert.match(said, /Edit stopped at the definition: .*already has a change waiting/, said);
    assert.deepEqual(asked.map(([url]) => url.replace(/^.*\/api\/v1/, "")), ["/agent-definitions/coder/requests"],
      "nothing else may be saved once the definition request is refused");
    assert.deepEqual(JSON.parse(asked[0][1]).patch, { model: "opus" });

    asked.length = 0; created.length = 0;
    globalThis.fetch = async (url, init) => {
      asked.push([String(url), init?.body || ""]);
      if (String(url).includes("/agent-definitions/")) return answer(200, { ok: true, request: { machineId: "win32:box", patch: { model: "opus" } } });
      return answer(200, { ok: true });
    };
    await submitAgentEdit("coder");
    said = created.map((el) => el.textContent).filter(Boolean).join(" | ");
    assert.match(said, /Change of coder requested in aify-env on win32:box/, said);
    assert.ok(!asked.some(([url]) => /\/rename|\/environment/.test(url)), `a defined agent was renamed or re-assigned: ${asked}`);
  } finally { h.restore(); }
});
