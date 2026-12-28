// Real tests for the inspector's form and detail panels.
//
// The continue form's handoff packet is the service's brief now (`handoff-brief.mjs`); what is pinned here
// is that the form asks for it, fills it, and offers native compaction only where it can apply.
//
// SEALING. `state` is a shared singleton, so every field read here is rebuilt per test; `document` does not
// exist in Node and is installed only while rendering.

import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import { setApiBase } from "./api-client.mjs";
import { state } from "./state.mjs";
import {
  openAgentEditForm,
  openCompactionHistory,
  openContinueForm,
  openMessageDetail,
  spawnRecordLineage,
} from "./inspector-forms.mjs";

function el() {
  const classes = new Set();
  return {
    innerHTML: "",
    value: "",
    dataset: {},
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) },
  };
}

function render(run) {
  const els = { "inspector-content": el(), inspector: el() };
  const had = { d: "document" in globalThis, r: "requestAnimationFrame" in globalThis };
  // createElement/body are here because `openMessageDetail` reports a miss through `toast()`, which
  // builds a real node of its own. Without them the failure reads 'document.createElement is not a
  // function', which points at the harness rather than at anything being tested.
  const kids = [];
  globalThis.document = {
    getElementById: (id) => els[id] || null,
    querySelector: () => null,
    createElement: () => ({
      className: "", textContent: "", children: [], firstElementChild: null,
      setAttribute() {}, remove() {}, addEventListener() {},
      classList: { add() {}, remove() {} },
      appendChild: (c) => c,
    }),
    body: { appendChild: (c) => { kids.push(c); return c; } },
  };
  globalThis.requestAnimationFrame = (fn) => fn();
  try {
    run(els);
    return els["inspector-content"].innerHTML;
  } finally {
    if (!had.d) delete globalThis.document;
    if (!had.r) delete globalThis.requestAnimationFrame;
  }
}

test("opening a message that is not loaded warns instead of rendering an empty panel", () => {
  // The detail panel is reachable from a row the poll may have dropped. A blank drawer reads as a bug.
  state.messages = [];
  const html = render(() => openMessageDetail("no-such-id"));
  assert.equal(html, "", "nothing must be rendered for a message that is not there");
});

test("a loaded message renders its from/to and falls back on the target spelling", () => {
  state.messages = [{ id: "m1", from: "manager", target: "coder", type: "task", body: "the body" }];
  const html = render(() => openMessageDetail("m1"));
  assert.ok(html.includes("manager"));
  assert.ok(html.includes("coder"), "the `target` spelling must render as the recipient");
  assert.ok(html.includes("the body"));
});

test("the agent edit form opens for an agent that is no longer in state", () => {
  // Reachable from a drawer the poll has since emptied; throwing here leaves the panel half-written.
  state.agents = [];
  const html = render(() => openAgentEditForm("ghost"));
  assert.ok(html.includes("ghost"));
});

test("the edit form pre-fills from the agent's current record", () => {
  // An edit form that opens blank invites the operator to overwrite fields they meant to leave alone.
  // The form carries description, session handle, environment and runtime — NOT role, which my first
  // version of this test asserted from memory instead of from the markup.
  state.agents = [{ id: "coder", description: "does the work", sessionHandle: "sess-9", runtime: "codex" }];
  state.environments = [];
  const html = render(() => openAgentEditForm("coder"));
  assert.ok(html.includes("does the work"), "the current description must be pre-filled");
  assert.ok(html.includes("sess-9"), "…and the native session handle");
  assert.ok(html.includes('value="codex" selected'), "…and the runtime must come up selected");
});

test("hermes is offered under its canonical backend identifier", () => {
  // Asserted in app.test.mjs as a source regex until v0.5.4. The identifier matters: the dashboard sends
  // this value straight through, so an option labelled anything else would register a runtime the
  // backend does not know.
  state.agents = [{ id: "coder" }];
  state.environments = [];
  const html = render(() => openAgentEditForm("coder"));
  assert.ok(html.includes('value="hermes"'), "hermes must be selectable");
});

test("an unknown runtime is added to the options rather than silently reset", () => {
  // The runtime list is a fixed set plus whatever the agent actually has. Without that union an agent on
  // a runtime the dashboard does not know would open the form showing 'generic' — and saving would
  // change its runtime as a side effect of opening a form.
  state.agents = [{ id: "coder", runtime: "some-future-runtime" }];
  state.environments = [];
  const html = render(() => openAgentEditForm("coder"));
  assert.ok(html.includes('value="some-future-runtime" selected'));
});

test("a defined agent is offered only environments on its own machine", () => {
  // The service refuses another machine's environment for a defined agent (definition_requests.py), so
  // offering one is a choice that always fails. An agent nothing defines keeps every online environment.
  state.environments = [
    { id: "win-env", machineId: "win32:host", status: "online" },
    { id: "wsl-env", machineId: "wsl:host", status: "online" },
  ];
  state.agents = [{ id: "coder", definition: { ownerMachineId: "win32:host" } }];
  const defined = render(() => openAgentEditForm("coder"));
  assert.ok(defined.includes('value="win-env"'), "the agent's own machine stays offered");
  assert.ok(!defined.includes('value="wsl-env"'), "another machine is not offered");
  state.agents = [{ id: "coder", definition: { ownerMachineId: null } }];
  const free = render(() => openAgentEditForm("coder"));
  assert.ok(free.includes('value="win-env"') && free.includes('value="wsl-env"'),
    "the control: an agent nothing defines is offered both");
});

test("a DEFINED agent's form edits its definition: the id is read-only and no environment is re-assigned", () => {
  state.environments = [{ id: "win-env", machineId: "win32:host", status: "online", runtimes: ["codex"] }];
  state.agents = [{ id: "coder", runtime: "claude-code", definition: { state: "defined", ownerMachineId: "win32:host",
    harnessOfRuntime: { "claude-code": "claude", codex: "codex" }, fields: { name: "Coder", model: "opus" } } }];
  const html = render(() => openAgentEditForm("coder"));
  assert.match(html, /id="edit-agent-id" type="text" value="coder" readonly/);
  assert.match(html, /id="edit-def-model" type="text" value="opus"/);
  assert.ok(!html.includes('id="edit-agent-env"'), "a defined agent is not re-assigned by environment");
  assert.match(html, /<option value="codex">codex<\/option>/);
});

// --- the history panel ----------------------------------------------------
//
// Joined this module in v0.5.4. It is the only inspector panel that FETCHES, which is what makes it worth
// its own harness: it renders a placeholder, then either a list or an error, and the error path is the one
// an operator meets when the service is down.
//
// A REAL LOOPBACK SERVER, because `api` is an imported binding. And an ASYNC render helper: the sync
// `render()` above returns the moment the promise is created, so every await would run with the globals
// already torn down — a mistake I made once already in this series and which reads as broken code rather
// than a broken harness.

const HISTORY_SERVER = http.createServer((req, res) => {
  req.on("data", () => {});
  req.on("end", () => HISTORY_HANDLER(req, res));
});
let HISTORY_HANDLER = (_req, res) => { res.writeHead(200); res.end("{}"); };
const HISTORY_PORT = await new Promise((r) => HISTORY_SERVER.listen(0, "127.0.0.2", () => r(HISTORY_SERVER.address().port)));
setApiBase(`http://127.0.0.2:${HISTORY_PORT}/api/v1`);
test.after(() => HISTORY_SERVER.close());

function serveHistory(payload, status = 200) {
  HISTORY_HANDLER = (_req, res) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(payload));
  };
}

async function renderAsync(run) {
  const els = { "inspector-content": el(), inspector: el() };
  const had = { d: "document" in globalThis, r: "requestAnimationFrame" in globalThis };
  globalThis.document = {
    getElementById: (id) => els[id] || null,
    querySelector: () => null,
    createElement: () => ({
      className: "", textContent: "", children: [], firstElementChild: null,
      setAttribute() {}, remove() {}, addEventListener() {},
      classList: { add() {}, remove() {} },
      appendChild: (c) => c,
    }),
    body: { appendChild: (c) => c },
  };
  globalThis.requestAnimationFrame = (fn) => fn();
  try {
    await run(els);
    return { html: els["inspector-content"].innerHTML, els };
  } finally {
    if (!had.d) delete globalThis.document;
    if (!had.r) delete globalThis.requestAnimationFrame;
  }
}

test("the history panel claims the inspector and records what it is showing", async () => {
  // `state.inspector.kind` is what the rest of the app reads to know which panel is open; leaving a stale
  // kind there makes a later refresh redraw the previous panel over this one.
  serveHistory({ spawnRequests: [] });
  state.inspector = { kind: "agent", runId: "run-9", agentId: "other" };
  const { els } = await renderAsync(() => openCompactionHistory("coder-1"));

  assert.equal(state.inspector.kind, "history");
  assert.equal(state.inspector.agentId, "coder-1");
  assert.equal(state.inspector.runId, "", "a stale runId must be cleared, not carried over");
  assert.equal(els.inspector.classList.contains("open"), true);
  assert.equal(els.inspector.classList.contains("run-inspector-sheet"), false,
    "the run-sheet layout belongs to a different panel and must be removed");
});

test("a spawn record for ANOTHER agent is not shown in this agent's history", async () => {
  // Three id shapes are accepted because the records come from different writers. Matching too widely
  // would attribute another agent's spawn to this one.
  serveHistory({
    spawnRequests: [
      { agentId: "coder-1", createdAt: "2026-08-01T00:00:00Z", metadata: {} },
      { agent_id: "coder-1", createdAt: "2026-08-02T00:00:00Z", metadata: {} },
      { agentId: "someone-else", createdAt: "2026-08-03T00:00:00Z", metadata: {} },
      { agentId: "x", createdAt: "2026-08-04T00:00:00Z", metadata: { continuedFromAgentId: "coder-1" } },
    ],
  });
  state.inspector = {};
  const { html } = await renderAsync(() => openCompactionHistory("coder-1"));
  assert.ok(!html.includes("someone-else"), "another agent's record must not appear");
});

test("an unreachable service explains itself instead of rendering an empty history", async () => {
  // THE PATH AN OPERATOR ACTUALLY MEETS. An empty panel here is indistinguishable from "this agent has
  // never been compacted", which is the wrong conclusion to hand someone debugging a restart.
  serveHistory({ detail: "database is locked" }, 500);
  state.inspector = {};
  const { html } = await renderAsync(() => openCompactionHistory("coder-1"));
  assert.match(html, /Could not load spawn records/);
  assert.match(html, /database is locked/, "the reason must reach the operator, not just the failure");
});

test("an agent id containing markup is escaped into the panel", async () => {
  serveHistory({ spawnRequests: [] });
  state.inspector = {};
  const { html } = await renderAsync(() => openCompactionHistory('<img src=x onerror="alert(1)">'));
  assert.ok(!html.includes("<img src=x"), "the raw tag must not survive");
  assert.ok(html.includes("&lt;img"), "it must appear escaped");
});

test("the payload may be {spawnRequests}, {requests} or a bare array", async () => {
  // `res.spawnRequests || res.requests || res || []` — all three have been returned by this endpoint.
  for (const payload of [
    { spawnRequests: [{ agentId: "coder-1", createdAt: "2026-08-01", metadata: {} }] },
    { requests: [{ agentId: "coder-1", createdAt: "2026-08-01", metadata: {} }] },
    [{ agentId: "coder-1", createdAt: "2026-08-01", metadata: {} }],
  ]) {
    serveHistory(payload);
    state.inspector = {};
    const { html } = await renderAsync(() => openCompactionHistory("coder-1"));
    assert.ok(!html.includes("Could not load"), `shape ${JSON.stringify(payload).slice(0, 24)} must be accepted`);
  }
});

// ── a spawn record's lineage is read from where the server puts it ──────────────────────────────
// `_spawn_request_to_dict` emits NO `metadata` key; the spec's metadata arrives as
// `spawnSpec.metadata`. `openCompactionHistory` read `r.metadata`, so its `m` was always `{}` and
// every branch it drove was dead. Measured against the live service on 2026-08-26 across 200 spawn
// records: top-level `metadata` on 0, `spawnSpec.metadata` on 149, `compactMode` on 82, and each of
// the three continue-as keys on 10. A panel subtitled "Compact/continue lineage" could not show
// lineage for any of the 92 records that had it.

test('lineage comes from spawnSpec.metadata, which is where the serialiser puts it', () => {
  const record = { spawnSpec: { metadata: { splitIdentity: true, continuedFromAgentId: 'alpha', continuedFromSessionId: 'sess-1' } } };
  assert.deepEqual(spawnRecordLineage(record), {
    mode: 'Continue-as', requestedBy: '', selfRequested: false, fromAgentId: 'alpha', fromSessionId: 'sess-1',
  });
});

test('a compaction is labelled Compact and keeps its OWN lineage vocabulary', () => {
  // 72 of the 200 live records carry `compactedFrom*`, which nothing read even by the right path.
  // Labelling them correctly while showing no origin would be half a fix.
  const record = { spawnSpec: { metadata: { compactMode: 'handoff', compactedFromAgentId: 'beta', compactedFromSessionId: 'sess-2' } } };
  assert.deepEqual(spawnRecordLineage(record), {
    mode: 'Compact', requestedBy: '', selfRequested: false, fromAgentId: 'beta', fromSessionId: 'sess-2',
  });
});

test('a plain spawn is Spawn, with no origin invented', () => {
  assert.deepEqual(spawnRecordLineage({ spawnSpec: { metadata: { createdBy: 'dashboard' } } }), {
    mode: 'Spawn', requestedBy: '', selfRequested: false, fromAgentId: '', fromSessionId: '',
  });
});

test('reading it at the TOP level -- the old path -- yields nothing, which is the whole defect', () => {
  // The exact shape the live service returns: no top-level metadata at all. If this ever produced a
  // mode other than 'Spawn', the old code was not broken and this change was unnecessary.
  const liveShape = { id: 'sr_1', agentId: 'gamma', status: 'failed', spawnSpec: { metadata: {} } };
  assert.equal(spawnRecordLineage(liveShape).mode, 'Spawn');
  assert.equal(spawnRecordLineage(liveShape).fromAgentId, '');
});

test('a flattened metadata field still works, so a future serialiser needs no change here', () => {
  assert.equal(spawnRecordLineage({ metadata: { splitIdentity: true } }).mode, 'Continue-as');
});

test('spawnSpec.metadata WINS over a top-level one', () => {
  // Both present is not a case the server produces today. If it ever does, the nested one is the
  // spec's own record and the authority; picking the other way would silently prefer a shim.
  const record = { metadata: { compactMode: 'handoff' }, spawnSpec: { metadata: { splitIdentity: true } } };
  assert.equal(spawnRecordLineage(record).mode, 'Continue-as');
});

test('a record with no metadata anywhere does not throw', () => {
  // The list contains rows whose spec row was deleted; `specs.get(...)` then yields undefined and the
  // payload has no `spawnSpec` at all. 51 of the 200 live records had no spec metadata.
  for (const record of [{}, { spawnSpec: null }, { spawnSpec: {} }, undefined]) {
    assert.equal(spawnRecordLineage(record).mode, 'Spawn');
  }
});

// ── the history drawer under a refreshing dashboard (operator report 2026-09-25) ───────────────────
//
// Every dashboard refresh re-runs the open drawer's opener. This one blanked itself to "Loading…" and
// fetched a page of EVERY agent's spawn records, so with agents active it never got to show anything.
// Each test below holds the answer back, so the in-between state is what is asserted.

function holdHistory(payload) {
  const held = { url: "", release: null };
  HISTORY_HANDLER = (req, res) => {
    // Only the spawn records are held: the drawer also asks for its requests to the host, answered at once.
    if (!req.url.includes("/spawn-requests")) {
      res.writeHead(200, { "content-type": "application/json" });
      res.end(JSON.stringify({ requests: [] }));
      return;
    }
    held.url = req.url;
    held.release = () => { res.writeHead(200, { "content-type": "application/json" }); res.end(JSON.stringify(payload)); };
  };
  return held;
}

async function untilAsked(held) {
  for (let i = 0; i < 200 && !held.release; i += 1) await new Promise((r) => setTimeout(r, 5));
  assert.ok(held.release, "the drawer never asked the service");
}

test("the history drawer asks the service for THIS agent's records, not a page of everyone's", async () => {
  // The unfiltered listing is the newest 100 rows; an agent spawned before them read as "No history".
  const held = holdHistory({ spawnRequests: [] });
  state.inspector = {};
  await renderAsync(async () => {
    const opening = openCompactionHistory("coder-1");
    await untilAsked(held);
    held.release();
    await opening;
  });
  const url = new URL(held.url, "http://x");
  assert.equal(url.pathname, "/api/v1/spawn-requests");
  assert.equal(url.searchParams.get("agentId"), "coder-1");
  assert.equal(url.searchParams.get("limit"), "500");
});

test("a refresh of the history already shown keeps it on screen until the answer lands", async () => {
  const held = holdHistory({ spawnRequests: [{ agentId: "coder-1", createdAt: "2026-08-01", metadata: {} }] });
  state.inspector = { kind: "history", agentId: "coder-1", loaded: true };
  await renderAsync(async (els) => {
    els["inspector-content"].innerHTML = "WHAT WAS SHOWING";
    const opening = openCompactionHistory("coder-1");
    await untilAsked(held);
    assert.equal(els["inspector-content"].innerHTML, "WHAT WAS SHOWING", "a refresh must not blank the drawer");
    assert.equal(state.inspector.loading, true, "the refresh guard reads this to skip a second fetch");
    held.release();
    await opening;
    assert.match(els["inspector-content"].innerHTML, /Compact\/continue lineage/);
    assert.equal(state.inspector.loading, false);
  });
});

test("CONTROL: opening history fresh still says it is loading", async () => {
  const held = holdHistory({ spawnRequests: [] });
  state.inspector = { kind: "agent", agentId: "coder-1" };
  await renderAsync(async (els) => {
    const opening = openCompactionHistory("coder-1");
    await untilAsked(held);
    assert.match(els["inspector-content"].innerHTML, /Loading…/);
    held.release();
    await opening;
  });
});

test("an answer that arrives after another drawer was opened does not paint over it", async () => {
  const held = holdHistory({ spawnRequests: [] });
  state.inspector = {};
  await renderAsync(async (els) => {
    const opening = openCompactionHistory("coder-1");
    await untilAsked(held);
    state.inspector = { kind: "agent", agentId: "someone-else" };
    els["inspector-content"].innerHTML = "THE AGENT DRAWER";
    held.release();
    await opening;
    assert.equal(els["inspector-content"].innerHTML, "THE AGENT DRAWER");
  });
});

test("the continue form is prefilled from the session, and a missing session opens nothing", async () => {
  state.sessions = [{ id: "s1", agentId: "coder", role: "tester", environmentId: "env-a", runtime: "codex", workspace: "C:/w" }];
  const asked = [];
  HISTORY_HANDLER = (req, res) => {
    asked.push(req.url);
    res.writeHead(200, { "content-type": "application/json" });
    res.end(JSON.stringify({ ok: true, recentMessages: 10, text: "THE SERVICE BRIEF" }));
  };
  const withFields = (run) => renderAsync(async (els) => {
    els["cont-packet"] = el();
    els["cont-recent"] = el();
    els["cont-handoff"] = el();
    els["cont-mode"] = { ...el(), addEventListener: (type, handler) => { els.choose = (value) => handler({ target: { value } }); } };
    await run(els);
  });
  const closed = {};
  const { html: compact, els } = await withFields(async (fields) => {
    await openContinueForm("s1", false);
    for (const mode of ["handoff", "native"]) {
      fields.choose(mode);
      closed[mode] = fields["cont-handoff"].disabled;
    }
  });
  assert.match(compact, /id="cont-agent-id" type="text" value="coder"/, "compacting keeps the same agent id");
  assert.match(compact, /<select id="cont-mode">\s*<option value="native" selected>/, "compact opens on the mode that keeps the session");
  assert.match(compact, /<option value="handoff">/, "…and a fresh session is there to be chosen");
  assert.match(compact, /<fieldset class="agent-edit-env" id="cont-handoff" disabled>/, "nothing of a handoff can be filled in under Native");
  assert.deepEqual(closed, { handoff: false, native: true }, "choosing Handoff opens its fields, and going back closes them");
  assert.equal(state.inspector.kind, "continue");
  assert.deepEqual(asked, ["/api/v1/agents/coder/compact/handoff-brief?sessionId=s1"],
    "the packet is the service's brief for THIS session, at the service's default count");
  assert.equal(els["cont-packet"].value, "THE SERVICE BRIEF");
  assert.equal(els["cont-recent"].value, "10", "the default the service applied is shown for the operator to change");

  const { html: split } = await withFields(() => openContinueForm("s1", true));
  assert.match(split, /id="cont-agent-id" type="text" value=""/, "continuing as a new agent asks for a new id");
  assert.match(split, /<fieldset class="agent-edit-env" id="cont-handoff">/, "a new agent is always a handoff, so its fields are open");
  assert.doesNotMatch(split, /id="cont-mode"/, "a session without the service capability offers only handoff");
  Object.assign(state.sessions[0], { runtime: 'claude-code', supportsNativeFork: true, sessionHandle: 'recorded-handle' });
  const requested = asked.length;
  let opening;
  const { html: fork, els: forkFields } = await withFields(() => (opening = openContinueForm('s1', true)));
  assert.match(fork, /<option value="handoff">Handoff<\/option>\s*<option value="fork">Native fork/);
  assert.match(fork, /Live parents are not yet qualified/);
  assert.equal(forkFields['cont-packet'].value, 'THE SERVICE BRIEF', 'fork-eligible default Handoff must have an editable packet');
  assert.equal(typeof opening?.then, 'function', 'opening the drawer returns the handoff fill promise');
  assert.deepEqual(asked.slice(requested), ['/api/v1/agents/coder/compact/handoff-brief?sessionId=s1']);
  state.sessions = [];
  assert.equal(render(() => openContinueForm("gone", true)), "", "no session, no form");
});

// --- the message details drawer and the rows the operator paged in (v0.7 C2) ----------------------

import { messageHistory } from "./message-store.mjs";

/** Render while recording the text of every toast raised. */
function renderCountingToasts(run) {
  const toasts = [];
  const els = { "inspector-content": el(), inspector: el() };
  const had = { d: "document" in globalThis, r: "requestAnimationFrame" in globalThis };
  globalThis.document = {
    getElementById: (id) => els[id] || null,
    querySelector: () => null,
    createElement: () => {
      const node = {
        className: "", children: [], firstElementChild: null,
        setAttribute() {}, remove() {}, addEventListener() {},
        classList: { add() {}, remove() {} },
        appendChild: (c) => c,
      };
      Object.defineProperty(node, "textContent", { set: (v) => toasts.push(v), get: () => "" });
      return node;
    },
    body: { appendChild: (c) => c },
  };
  globalThis.requestAnimationFrame = (fn) => fn();
  try {
    run(els);
    return { els, toasts };
  } finally {
    if (!had.d) delete globalThis.document;
    if (!had.r) delete globalThis.requestAnimationFrame;
  }
}

test("a REFRESH of a message drawer whose message left the live window keeps it and raises no alert", () => {
  // `state.messages` is the fleet's newest 80. Every data change re-runs the open drawer's opener, so
  // once 80 newer messages arrived anywhere a drawer the operator was reading raised a role=alert
  // "Message not found" toast on EVERY refresh and was left stale.
  state.messages = [{ id: "m-left", from: "manager", to: "coder", body: "the body" }];
  state.inspector = {};
  const { els, toasts } = renderCountingToasts((e) => {
    openMessageDetail("m-left");
    state.messages = [{ id: "m-newer", from: "x", to: "y", body: "newer" }];
    openMessageDetail("m-left");
    openMessageDetail("m-left");
  });
  assert.deepEqual(toasts, [], "a refresh must not toast");
  assert.match(els["inspector-content"].innerHTML, /the body/, "what the operator was reading stays on screen");
});

test("CONTROL: a CLICK on a message that is not loaded still says so", () => {
  state.messages = [];
  state.inspector = { kind: "agent", agentId: "coder" };
  const { toasts } = renderCountingToasts(() => openMessageDetail("gone"));
  assert.equal(toasts.length, 1);
});

test("the details of a message PAGED IN by scrolling back open like any other", async () => {
  // The "..." button is on every DM row, and most of a busy DM was paged in rather than live.
  state.messages = [{ id: "m-live", from: "manager", to: "dashboard", body: "live", timestamp: 2000 }];
  serveHistory({ messages: [{ id: "m-old", from: "manager", to: "dashboard", body: "paged in", timestamp: 1000 }], truncated: true });
  await messageHistory.loadOlder(state.messages);
  state.inspector = {};
  const { els, toasts } = renderCountingToasts(() => openMessageDetail("m-old"));
  assert.deepEqual(toasts, []);
  assert.match(els["inspector-content"].innerHTML, /paged in/);
});

test("a History drawer whose fetch FAILS keeps the error on screen across refreshes, with no Loading flash", async () => {
  // v0.6.22 fixed the success path only; the error path never set `loaded`, so every refresh
  // repainted "Loading…" and then the same error again.
  serveHistory({ detail: "boom" }, 500);
  state.inspector = {};
  await renderAsync(async (els) => {
    const paints = [];
    let html = "";
    Object.defineProperty(els["inspector-content"], "innerHTML", {
      get: () => html,
      set: (v) => { html = v; paints.push(/Loading…/.test(v) ? "LOADING" : /Could not load spawn records/.test(v) ? "ERROR" : "OTHER"); },
    });
    await openCompactionHistory("coder-1");
    await openCompactionHistory("coder-1");
    assert.deepEqual(paints, ["LOADING", "ERROR", "ERROR"]);
  });
});

test("CONTROL: after a failed History load, a successful refresh replaces the error", async () => {
  serveHistory({ detail: "boom" }, 500);
  state.inspector = {};
  await renderAsync(async (els) => {
    await openCompactionHistory("coder-1");
    serveHistory({ spawnRequests: [] });
    await openCompactionHistory("coder-1");
    assert.match(els["inspector-content"].innerHTML, /Compact\/continue lineage/);
    assert.doesNotMatch(els["inspector-content"].innerHTML, /Could not load/);
  });
});
