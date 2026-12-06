#!/usr/bin/env node
// Tests for the canonical status resolver (status.js / F2). Imported DIRECTLY — these are
// real behavior assertions, replacing the old source-grep snapshots in app.test.mjs.
//
// Run: node --test service/new_dashboard/status.test.mjs

import assert from "node:assert/strict";
import { test } from "node:test";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import generatedStatuses from './agent-status-data.mjs';
import {
  ACTIVE_AGENT_STATUSES,
  AGENT_STATUSES,
  LIVE_AGENT_STATUSES,
  NON_LIVE_AGENT_STATUSES,
  STATUS_KINDS,
  renderResolvedStatusChip,
  renderStatusChip,
  resolveStatus,
  runStatusContext,
  sentence,
  statusWhyContext,
} from './status.js';

test("the dashboard agent status lists and presentation come from the contract", () => {
  const { statuses } = JSON.parse(fs.readFileSync(new URL("../contracts/agent-status.json", import.meta.url), "utf8"));
  assert.deepEqual(generatedStatuses, statuses, "the generated module must contain the same status rows");
  const words = Object.keys(statuses);
  assert.ok(words.length >= 6, "the vocabulary came back empty, so this proves nothing");
  assert.deepEqual(AGENT_STATUSES, words, "dashboard agent list differs from the canonical contract");
  assert.deepEqual(LIVE_AGENT_STATUSES, words.filter(s => statuses[s].live));
  assert.deepEqual(NON_LIVE_AGENT_STATUSES, words.filter(s => !statuses[s].live));
  assert.deepEqual(ACTIVE_AGENT_STATUSES, [...words.filter(s => statuses[s].workerPresent), "active"]);
  for (const [word, { label, dotKind, tone, inputEnabled }] of Object.entries(statuses)) {
    assert.deepEqual(STATUS_KINDS[word], { label, dotKind, tone, inputEnabled });
    assert.equal(resolveStatus(word).kind, word, `'${word}' must resolve to its own kind, not unknown`);
  }
  assert.ok(LIVE_AGENT_STATUSES.includes("starting"));
  assert.ok(!ACTIVE_AGENT_STATUSES.includes("starting"));
  assert.ok(!AGENT_STATUSES.includes("unknown"));
});

test("the retired time-decay names still resolve, as aliases rather than as states", () => {
  // `idle` and `stale` left the vocabulary in 2026-06-18 but stayed in STATUS_KINDS on purpose, so an
  // old row or an older client does not render grey. Asserted as ALIASES, which is what they are --
  // the previous version of this checked them as if they were contract statuses.
  assert.equal(resolveStatus("idle").label, "online", "idle must display as online");
  assert.equal(resolveStatus("stale").label, "offline", "stale must display as offline");
  for (const retired of ["idle", "stale"]) {
    assert.ok(!AGENT_STATUSES.includes(retired), `${retired} is retired and must not be back in the vocabulary`);
  }
});
test("ready and active are internal aliases that render as online", () => {
  assert.equal(resolveStatus("ready").label, "online", "ready must display as online");
  assert.equal(resolveStatus("ready").dotKind, "online");
  // `active` is a legacy alias the server may still emit; it must render positively, not unknown.
  assert.equal(resolveStatus("active").kind, "active");
  assert.notEqual(resolveStatus("active").dotKind, "unknown");
});

test("run/contract lifecycle statuses are mapped, not unknown", () => {
  for (const s of ["queued", "claimed", "running", "completed", "failed", "cancelled", "lost", "recovering", "unreachable"]) {
    assert.equal(resolveStatus(s).kind, s, `lifecycle status '${s}' must map to itself`);
  }
});

test("an unrecognized raw status falls back to unknown without throwing", () => {
  assert.equal(resolveStatus("frobnicate").kind, "unknown");
  assert.equal(resolveStatus("").kind, "unknown");
  assert.equal(resolveStatus(null).kind, "unknown");
  assert.equal(resolveStatus(undefined).kind, "unknown");
});

test("context may override the label and attach badges", () => {
  const r = resolveStatus("online", { label: "online · awaiting reply", badges: ["⚒ subagents", ""] });
  assert.equal(r.label, "online · awaiting reply");
  assert.deepEqual(r.badges, ["⚒ subagents"], "falsy badges are filtered");
});

test("renderStatusChip escapes interpolated values (XSS guard)", () => {
  const html = renderStatusChip("online", { why: '"><img src=x onerror=alert(1)>' });
  assert.ok(!html.includes("<img"), "chip must escape attribute-context HTML");
  assert.ok(html.includes("&quot;") || html.includes("&gt;"), "escaped entities present");
  assert.ok(html.includes('data-status-kind="online"'));
});

test("renderResolvedStatusChip keeps the caller's status vocabulary", () => {
  const status = { kind: "receipt", label: "Ready & verified", tone: "ok", dotKind: "ok" };
  const html = renderResolvedStatusChip(status);
  assert.match(html, /data-status-kind="receipt"/);
  assert.match(html, /data-tone="ok"/);
  assert.match(html, /data-status-why="Ready &amp; verified status"/);
  assert.match(html, /status-dot ok"><\/span>Ready &amp; verified/);
});

// ── statusWhyContext / runStatusContext, moved here from app.js in v0.5.4 ────────────────────────
//
// `resolveStatus` decides WHAT a status is; these explain it. They live in the same module because a chip
// whose label and whose tooltip came from different files is exactly how the two end up disagreeing.

test("statusWhyContext names the thing, its state, and the details that identify it", () => {
  const why = statusWhyContext('session', {
    agentId: 'agent-a', environmentId: 'env-1', runtime: 'codex', workspace: '/w',
  }, 'online');
  assert.match(why.why, /agent-a/, "the tooltip must name which session it is about");
  assert.match(why.why, /env-1/, "…its environment");
  assert.match(why.why, /codex/, "…its runtime");
  assert.match(why.why, /\/w/, "…and its workspace");
});

test("THE TWO OPTIONAL LINES ARE ACTUALLY OPTIONAL", () => {
  // `statusWhyContext` writes `if (sessionEnvironmentId(item)) parts.push("Environment: …")` and the
  // same for the runtime. Both readers used to answer a display sentinel for a record that carried
  // neither -- 'unassigned' and 'runtime' -- so both conditions were true for every session that ever
  // reached this function, and an operator hovering a session with no binding read
  // "Environment: unassigned. Runtime: runtime." A guard whose input is never falsy is decoration.
  const bare = statusWhyContext('session', { agentId: 'agent-a' }, 'online').why;
  assert.doesNotMatch(bare, /Environment:/, "a session with no binding must not claim one");
  assert.doesNotMatch(bare, /Runtime:/, "a session naming no runtime must not claim one");
  assert.match(bare, /agent-a/, "…while still identifying the session");

  const bound = statusWhyContext('session', { agentId: 'agent-a', environmentId: 'env-1', runtime: 'codex' }, 'online').why;
  assert.match(bound, /Environment: env-1\./, "and the line still appears when there IS one");
  assert.match(bound, /Runtime: codex\./);
});

test("it reads records through the shared field readers, so every API spelling works", () => {
  // The whole reason the readers are shared: a snake_case record must explain itself the same way a
  // camelCase one does, or the tooltip silently says "unknown" for half the rows.
  const camel = statusWhyContext('session', { agentId: 'a-1', environmentId: 'e', runtime: 'pi' }, 'online');
  assert.match(camel.why, /a-1/);
  // THE snake_case HALF IS GONE, and the sentence above it was the argument for keeping it: "a
  // snake_case record must explain itself the same way a camelCase one does, or the tooltip silently
  // says unknown for half the rows". Measured against the producer, no row is snake_case --
  // `_agent_session_to_dict` emits camelCase and nothing else -- so the half this protected was
  // empty, and reading both spellings meant a rename of the real one fell through to a name the
  // service never sends.
  const snake = statusWhyContext('session', { agent_id: 'a-1', environment_id: 'e', runtime: 'pi' }, 'online');
  assert.doesNotMatch(snake.why, /a-1/, "a spelling /sessions never sends must not resolve");
});

test("an unknown record still explains itself rather than rendering blanks", () => {
  // These strings go into a tooltip an operator reads while something is wrong. "undefined" or an empty
  // body is worse than "unknown" because it looks like the tooltip is broken rather than the agent.
  for (const kind of ['session', 'run', 'message', 'contract', 'environment', 'nonsense']) {
    const why = statusWhyContext(kind, {}, 'unknown');
    assert.equal(typeof why.why, 'string');
    assert.ok(why.why.trim().length > 0, `${kind} produced an empty explanation`);
    assert.doesNotMatch(why.why, /undefined|\[object Object\]|NaN/, `${kind} leaked a placeholder: ${why.why}`);
  }
});

test("runStatusContext surfaces a blocker ONLY when the status is actually blocked", () => {
  // The badge drives what the inspector offers. Showing "blocked" for a run that merely carries a stale
  // error string would offer an unblock action for a run that is running.
  const blocked = runStatusContext({ status: 'blocked', blockedByActiveRun: 'run-7' });
  assert.equal(blocked.blockerReason, 'run-7');
  assert.deepEqual(blocked.badges, ['blocked']);

  const running = runStatusContext({ status: 'running', error: 'an old error' });
  assert.equal(running.blockerReason, 'an old error', "the reason is still reported…");
  assert.deepEqual(running.badges, [], "…but a running run must NOT be badged blocked");
});

test("the blocker the service actually sends, a run record, reads as words, not [object Object] (D5)", () => {
  // records.py serialises blockedByActiveRun as the active run's record (dispatch_text._format_dispatch_state).
  const record = { runId: 'run_9', status: 'running', subject: 'build it', from: 'lead' };
  const ctx = runStatusContext({ status: 'blocked', blockedByActiveRun: record });
  assert.equal(ctx.blockerReason, 'waiting behind run run_9 (running)');
  assert.doesNotMatch(statusWhyContext('run', { id: 'run_1', status: 'queued', blockedByActiveRun: record }).why, /\[object Object\]/);
  assert.match(statusWhyContext('run', { id: 'run_1', status: 'queued', blockedByActiveRun: record }).why, /waiting behind run run_9/);
});

test("a queued run says why its start waits, only when the service sends a reason", () => {
  const waiting = 'the start waits for aify-env with automatic-start-v1 on linux:fixture; restart aify-env on 32c7dc42 or later';
  const run = { id: 'run_1', status: 'queued', waitingReason: waiting };
  assert.equal(runStatusContext(run).blockerReason, waiting);
  assert.deepEqual(runStatusContext(run).badges, [], 'a queued run is waiting, not badged blocked');
  assert.match(statusWhyContext('run', run).why, /Reason: the start waits for aify-env with automatic-start-v1 on linux:fixture/);
  // CONTROL: the same run without the field says nothing about aify-env, and a non-string is ignored.
  for (const quiet of [{ id: 'run_1', status: 'queued' }, { id: 'run_1', status: 'queued', waitingReason: { x: 1 } }]) {
    assert.doesNotMatch(statusWhyContext('run', quiet).why, /Reason|aify-env|\[object Object\]/);
    assert.equal(runStatusContext(quiet).blockerReason, '');
  }
});

test("runStatusContext reads every spelling of a blocker and never returns undefined", () => {
  assert.equal(runStatusContext({ status: 'blocked', blockedBy: 'x' }).blockerReason, 'x');
  assert.equal(runStatusContext({ status: 'blocked', error: 'y' }).blockerReason, 'y');
  for (const run of [undefined, null, {}, { status: 'running' }]) {
    const out = runStatusContext(run);
    assert.equal(typeof out.blockerReason, 'string', `${JSON.stringify(run)} must give a string`);
    assert.equal(out.label, run?.status || 'unknown');
    assert.ok(Array.isArray(out.badges));
  }
});

// ---- the chip escapes its label EXACTLY once, and callers must not help ---------------------------
//
// `renderStatusChip` escapes everything it emits -- tone, kind, why, label, badges -- so a caller that
// escapes a label first gets it escaped twice. Two of the three call sites that pass a `label` did:
// `esc(r.status || 'queued')` and `esc(m.type || ...)`. The third passed it raw, which is correct, so
// the inconsistency was already there to read.
//
// PROVEN, not argued: a label of `a & b` renders as `a &amp;amp; b`, which the operator reads on
// screen as the literal text "a &amp; b".
//
// LATENT, NOT LIVE, and the measurement says so. The live database holds six distinct message types
// (info, response, error, request, review, approval) and three spawn-request statuses (cancelled,
// failed, running); NONE contains a character escaping would change. So this cost nothing today and
// would have cost a garbled chip the first time a vocabulary gained an ampersand.

test("the chip escapes a label exactly once", () => {
  const html = renderStatusChip("queued", { label: "a & b", why: "x" });
  assert.match(html, /a &amp; b/, "the label is not escaped at all, or not the way this asserts");
  assert.doesNotMatch(html, /&amp;amp;/, "the label was escaped twice");
  // Anti-vacuity (a no-op `esc` would pass on a label that happened to contain `&amp;`) is the XSS
  // guard above: a hostile `why` must come out escaped.
});

test("no call site pre-escapes a label into the chip", () => {
  // A SOURCE check, deliberately, because the property is about how the CALL is written: the helper
  // cannot tell an already-escaped label from a legitimate one. The behavioural cases above are the
  // proof that escaping happens; this is the net that stops a caller adding a second layer.
  const dir = path.dirname(fileURLToPath(import.meta.url));
  const offenders = [];
  let callSites = 0;
  for (const name of fs.readdirSync(dir)) {
    if (!name.endsWith(".mjs") && !name.endsWith(".js")) continue;
    if (name.includes(".test.")) continue;
    const source = fs.readFileSync(path.join(dir, name), "utf8");
    for (const m of source.matchAll(/renderStatusChip\(/g)) {
      callSites += 1;
      const tail = source.slice(m.index, m.index + 400);
      const label = /\blabel:\s*([^,}]+)/.exec(tail);
      if (label && label[1].includes("esc(")) offenders.push(`${name}: label: ${label[1].trim()}`);
    }
  }
  assert.ok(callSites >= 10, `only ${callSites} call sites found; the scan has drifted`);
  assert.deepEqual(offenders, [], "a caller escapes a label the chip escapes again");
});

test("an agent no host defines is offered no start, restart or reset (D7)", async () => {
  // The service refuses every start of it (definition_start.undefined_refusal); the buttons answered 409.
  const { undefinedStartRefusal } = await import('./status.js');
  const { relaunchAttrs, startAttrs, startOffer } = await import('./agent-click-handlers.mjs');
  const undefinedAgent = { id: 'loner', sessionMode: 'managed', status: 'available', definitionState: '' };
  assert.match(undefinedStartRefusal(undefinedAgent), /no host defines loner/);
  assert.match(relaunchAttrs(undefinedAgent), /^ disabled title="no host defines loner/);
  assert.match(startAttrs(undefinedAgent), /^ disabled title="no host defines loner/);
  assert.deepEqual(startOffer(undefinedAgent).start, false);
  assert.match(startOffer(undefinedAgent).why, /no host defines/);

  // CONTROLS: a defined agent, and a record from a service that does not send the field, are left alone.
  const defined = { ...undefinedAgent, definitionState: 'defined' };
  assert.equal(relaunchAttrs(defined), '');
  assert.equal(startAttrs(defined), '');
  assert.equal(startOffer(defined).start, true);
  const older = { id: 'old', sessionMode: 'managed', status: 'available' };
  assert.equal(undefinedStartRefusal(older), '');
  assert.equal(relaunchAttrs(older, [], 'hint'), ' title="hint"');
});

test("a service sentence that brings its own full stop does not get a second", () => {
  // Live 2026-10-14: agents.status_note "Session handle set by bridge-heartbeat." read "bridge-heartbeat.."
  const why = statusWhyContext("agent", { id: "a", status: "online", statusNote: "Session handle set by bridge-heartbeat." }).why;
  assert.match(why, /Note: Session handle set by bridge-heartbeat\.(\s|$)/);
  assert.doesNotMatch(why, /\.\./);
  const run = statusWhyContext("run", { id: "r", status: "failed", error: "never settled; failed by reconcile." }).why;
  assert.doesNotMatch(run, /\.\./);
  assert.equal(sentence("no stop"), "no stop.", "control: a bare sentence still gets one");
  assert.equal(sentence("asked?"), "asked?");
});
