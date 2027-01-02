// Tests that CALL `chat-render.mjs` — the doctor-predicates.js standard, applied to the dashboard.
//
// `chat.test.mjs` already drove three of these six through `chat.js`, and those tests moved with the
// code rather than being duplicated. What is here is the two that NOTHING exercised: `railItemHtml`,
// which was module-private and so unreachable from a test at all, and `renderAnalyticsPanelHtml`,
// which was exported and simply never called.
//
// EVERY ASSERTION IS ABOUT ESCAPING OR ABOUT A ZERO. Those are the two ways an HTML builder fed by
// other agents' text goes wrong: a name or subject that closes an attribute and continues as markup,
// or a missing number rendered as a blank where the reader will read it as "none".

import assert from "node:assert/strict";
import test from "node:test";

import {
  channelToastFor, deliveryToastFor, wakePolicyToggleHtml,
  messageHtml,
  railItemHtml,
  renderAnalyticsPanelHtml,
  subjectIsEchoOfBody,
} from './chat-render.mjs';

const item = (over = {}) => ({
  key: "dm:coder",
  kind: "dm",
  id: "coder",
  label: "coder",
  status: "online",
  unread: 0,
  ...over,
});

test("railItemHtml marks the selected row and only that row", () => {
  const selected = railItemHtml(item(), "dm:coder");
  const other = railItemHtml(item(), "dm:tester");
  // The class is `active`, not `selected` — asserted from the code rather than from what the name
  // suggested. My first draft guessed and went red, which is the characterization test working.
  assert.match(selected, /class="chat-rail-item active/);
  assert.doesNotMatch(other, /class="chat-rail-item active/);
});

test("railItemHtml escapes an agent id that would otherwise close the attribute", () => {
  // Agent ids come from registration, which is a bridge talking to the API — not a trusted field.
  const html = railItemHtml(item({ id: 'x" onmouseover="steal()', label: "x" }), "none");
  assert.doesNotMatch(html, /onmouseover="steal\(\)/, "the injected handler must not survive as markup");
});

test("railItemHtml renders the agent ID, never the label", () => {
  // Worth pinning because `label` is on the item and looks like the display field. The row shows
  // `id`, so a label carrying markup cannot reach the DOM through this builder at all.
  const html = railItemHtml(item({ id: "coder", label: "<img src=x onerror=boom>" }), "none");
  assert.doesNotMatch(html, /<img /);
  assert.doesNotMatch(html, /onerror/);
  assert.match(html, /chat-rail-name clip">coder</);
});

test("railItemHtml shows an unread count only when there is one", () => {
  assert.doesNotMatch(railItemHtml(item({ unread: 0 }), "none"), /chat-unread/);
  assert.match(railItemHtml(item({ unread: 3 }), "none"), /class="chat-unread">3</);
});

test("railItemHtml renders a channel row without a presence dot", () => {
  // A channel has no status of its own; borrowing the agent dot would assert presence for a thing
  // that cannot be present.
  const html = railItemHtml(item({ kind: "channel", key: "ch:dev", id: "dev", label: "dev" }), "none");
  assert.doesNotMatch(html, /status-dot/);
  assert.match(html, /chat-rail-hash">#</, "it gets a hash instead");
});

test("renderAnalyticsPanelHtml says unavailable rather than rendering zeros", () => {
  // The distinction the panel exists to keep: "we could not measure this agent" and "this agent did
  // nothing" look identical once both render as 0h 0m.
  for (const payload of [null, undefined, { ok: false }]) {
    assert.match(renderAnalyticsPanelHtml("coder", payload), /Analytics unavailable/);
  }
});

test("renderAnalyticsPanelHtml escapes the agent id in the unavailable message", () => {
  const html = renderAnalyticsPanelHtml('<script>alert(1)</script>', { ok: false });
  assert.doesNotMatch(html, /<script>/);
});

test("renderAnalyticsPanelHtml formats working minutes as hours and minutes", () => {
  const html = renderAnalyticsPanelHtml("coder", { workingMinutes: 125 });
  assert.match(html, /2h 5m/);
});

test("renderAnalyticsPanelHtml renders a missing median reply as 0m, not blank", () => {
  const html = renderAnalyticsPanelHtml("coder", { workingMinutes: 0 });
  assert.match(html, /0m/);
});

test("renderAnalyticsPanelHtml switches the median reply to hours past 60 minutes", () => {
  assert.match(renderAnalyticsPanelHtml("c", { medianReplyMinutes7d: 90 }), /1h 30m/);
  assert.match(renderAnalyticsPanelHtml("c", { medianReplyMinutes7d: 45 }), /45m/);
});

test("renderAnalyticsPanelHtml caps the peer list at five", () => {
  // The field is `peer`, not `agentId` — another assumption the code corrected.
  const byPeer = Array.from({ length: 9 }, (_, i) => ({ peer: `peer${i}`, count: 9 - i }));
  const html = renderAnalyticsPanelHtml("coder", { byPeer });
  assert.match(html, /peer0/);
  assert.doesNotMatch(html, /peer5/, "a rail panel showing nine peers is a scrolling list, not a summary");
});

test("renderAnalyticsPanelHtml escapes a peer id", () => {
  const html = renderAnalyticsPanelHtml("coder", { byPeer: [{ peer: '"><b>x</b>', count: 1 }] });
  assert.doesNotMatch(html, /<b>x<\/b>/);
});

test("renderAnalyticsPanelHtml tolerates byPeer arriving as a non-array", () => {
  // The API returns {} for an agent with no history, and `.slice` on that would throw INSIDE a
  // render — which blanks the panel rather than showing an error.
  for (const byPeer of [undefined, null, {}, "nope"]) {
    assert.doesNotThrow(() => renderAnalyticsPanelHtml("coder", { byPeer }));
  }
});

// ── MOVED FROM `chat.test.mjs` in v0.5.4 ─────────────────────────────────────────────────────
// These already covered the three builders below; they moved with the code rather than being
// rewritten. The subject-echo group is long because every one of its cases is a real message shape
// the API produces — an exact echo, an 80-char derived slice, a deliberately short subject.
test("a channel post that woke nobody is not reported as an ordinary post", () => {
  const offline = [{ targetAgentId: "peer", reason: "offline" }];
  assert.deepEqual(channelToastFor({ dispatchRuns: [], notStarted: offline }, "dev"),
    { tone: "warn", text: "Posted to #dev; no member was woken" });
  assert.deepEqual(channelToastFor({ dispatchRuns: [{ status: "queued" }], notStarted: offline }, "dev"),
    { tone: "ok", text: "Posted to #dev" });
});

test("the wake policy toggle shows the channel's policy and is inert for a read-only viewer", () => {
  const pressed = (html) => [...html.matchAll(/class="seg active" data-chat-channel-action="([^"]+)" data-channel="([^"]+)" aria-pressed="true"/g)].map((m) => m.slice(1));
  assert.deepEqual(pressed(wakePolicyToggleHtml("ops", "mentions", false)), [["wake-mentions", "ops"]]);
  assert.deepEqual(pressed(wakePolicyToggleHtml("ops", "all", false)), [["wake-all", "ops"]]);
  assert.equal((wakePolicyToggleHtml("ops", "all", true).match(/ disabled/g) || []).length, 2);
  assert.equal(wakePolicyToggleHtml("ops", undefined, false), "", "a list not loaded yet claims no policy");
});

test("deliveryToastFor maps the send response to the truthful ladder", () => {
  assert.equal(deliveryToastFor({ runs: [{ steered: true }] }, "x").text, "Steered into x's active turn");
  assert.equal(deliveryToastFor({ runs: [{ status: "queued" }] }, "x").tone, "info");
  const waitingReason = 'the start waits for aify-env with automatic-start-v1';
  assert.deepEqual(deliveryToastFor({ dispatchRuns: [{ status: 'queued', waitingReason }] }, 'x'),
    { tone: 'warn', text: waitingReason });
  assert.equal(deliveryToastFor({ runs: [{ status: "running" }] }, "x").text, "Woke x");
  assert.equal(deliveryToastFor({ runs: [], notStarted: [{}] }, "x").tone, "warn");
  assert.equal(deliveryToastFor({ ok: false, error: "offline" }, "x").tone, "error");
});


// ── subject echo (operator report 2026-07-27: "i see messages in duplicate manner") ──────────
//
// A message sent with an empty Subject field gets `subject = body.slice(0, 80)` (app.js
// chatSendMessage). Rendering that heading above the body printed the same words twice, which reads
// as the hub duplicating messages. Nothing is duplicated in storage — it is the derivation echoing.

test("subjectIsEchoOfBody: exact match is an echo (body under 80 chars)", () => {
  const body = "btw this is from another pc. answer me here";
  assert.equal(subjectIsEchoOfBody(body, body), true);
});

test("subjectIsEchoOfBody: the 80-char derived slice is an echo", () => {
  const body = "Hey look at this (I am trying to write and delete stuff in dashboard terminal.. but i cant.. weird)";
  assert.ok(body.length > 80, "fixture must exceed the 80-char derivation to be meaningful");
  assert.equal(subjectIsEchoOfBody(body.slice(0, 80), body), true);
});

test("subjectIsEchoOfBody: a genuinely typed subject is KEPT", () => {
  assert.equal(subjectIsEchoOfBody("Console garbage", "The draft is full of escape fragments"), false);
});

test("subjectIsEchoOfBody: degenerate inputs never hide a real subject", () => {
  // No subject → caller's own `m.subject ?` guard already handles it; report false, not true.
  assert.equal(subjectIsEchoOfBody("", "some body"), false);
  assert.equal(subjectIsEchoOfBody(null, "some body"), false);
  assert.equal(subjectIsEchoOfBody(undefined, "some body"), false);
  // A subject with NO body is the only thing worth rendering — must never be suppressed.
  assert.equal(subjectIsEchoOfBody("Only a subject", ""), false);
  assert.equal(subjectIsEchoOfBody("Only a subject", null), false);
});

test("subjectIsEchoOfBody: whitespace differences still count as an echo", () => {
  assert.equal(subjectIsEchoOfBody("  hello world  ", "hello world"), true);
});

test("subjectIsEchoOfBody: a subject the body merely CONTAINS is not an echo", () => {
  assert.equal(subjectIsEchoOfBody("deploy", "please deploy the hotfix"), false);
});

test("subjectIsEchoOfBody: a deliberately-typed SHORT subject is never hidden (self-review fix)", () => {
  // The first cut tested `body.startsWith(subject)` — any prefix — which hid real subjects the
  // operator had typed. Suppressing an echo is removing noise; suppressing a chosen subject is
  // losing signal, which is strictly worse. Only the two exact derivation shapes count.
  assert.equal(subjectIsEchoOfBody("Deploy", "Deploy the hotfix now"), false);
  assert.equal(subjectIsEchoOfBody("N7", "N7 is fixed"), false);
  assert.equal(subjectIsEchoOfBody("Console garbage", "Console garbage is escape fragments"), false);
});

test("subjectIsEchoOfBody: a subject one char short of the full body is NOT an echo", () => {
  // Boundary: only `=== body` or `=== body.slice(0,80)` are derivations. Anything else renders.
  const body = "abcdefghij";
  assert.equal(subjectIsEchoOfBody(body.slice(0, 9), body), false);
  assert.equal(subjectIsEchoOfBody(body, body), true);
});

test("subjectIsEchoOfBody: the 80-char boundary is exact", () => {
  const body = "x".repeat(200);
  assert.equal(subjectIsEchoOfBody(body.slice(0, 80), body), true, "the derivation itself");
  assert.equal(subjectIsEchoOfBody(body.slice(0, 79), body), false, "79 chars is not the derivation");
  assert.equal(subjectIsEchoOfBody(body.slice(0, 81), body), false, "81 chars is not the derivation");
});

test("messageHtml omits the subject heading when it echoes the body", () => {
  const body = "btw this is from another pc. answer me here";
  const html = messageHtml({ id: "m1", from: "dashboard", subject: body, body });
  assert.doesNotMatch(html, /chat-msg-subject/, "the echoed heading must not render");
  assert.match(html, /chat-msg-body/, "the body still renders");
});

test("messageHtml keeps a distinct subject heading", () => {
  const html = messageHtml({ id: "m2", from: "dashboard", subject: "Deploy done", body: "cb732c4 is live" });
  assert.match(html, /chat-msg-subject/);
  assert.match(html, /Deploy done/);
});

// ── send(): queueing is EXPLICIT, and replying clears the peer's unread badge ──────────────────
//
// Both from operator reports, 2026-07-27:
//   * "what does ordinary pressing enter do? it should steer / ordinary send, not queue. message was
//     queued" — the old `#chat-queue` checkbox was sticky and hidden inside the collapsed Options
//     disclosure, so one tick queued every later message silently. Removed; Queue is now the second
//     half of the split Send button and passes an explicit flag.
//   * "if i write to you then it should disappear" — the unread badge survived a reply.

// `send()` toasts, and toast() reaches for document.createElement. Stub a DOM just deep enough.

test("deliveryToastFor does NOT claim 'queued' when a queueIfBusy send actually went straight through", () => {
  // Operator report 2026-07-31: "these last 2 messages were sent using queue feature. but i already
  // see that my last one was delivered. must be a bug." It is not — queueIfBusy waits only if the
  // target is MID-TURN. Live evidence from the same minute: one queued send was claimed after 1s
  // (target idle), another after 7m24s (target working). The toast must reflect which happened
  // rather than always saying "Queued", or it would be reporting a wait that never occurred.
  const delivered = deliveryToastFor({ dispatchRuns: [{ status: 'claimed' }] }, 'peer');
  assert.doesNotMatch(delivered.text, /queued/i, 'an immediately-claimed run must not report as queued');
  assert.match(delivered.text, /Woke peer/);

  const queued = deliveryToastFor({ dispatchRuns: [{ status: 'queued' }] }, 'peer');
  assert.match(queued.text, /Queued behind peer's active work/);
});
// ── a conversation row names its own action ───────────────────────────────────────────────
// A button with no aria-label is named from its CONTENT, and this row contains another control: the
// favourite star, a `role="button"` span with its own label. Read off the LIVE page's a11y tree on
// 2026-08-26, every row announced as "Unfavorite <agent> available <agent> 1 coder · available ·
// <last message>" -- the star's verb first, for a button whose action is to open the conversation.
//
// `title` was already there and does not fix it: a title is a name of last resort, used only when
// there is no content. With content present it lands as the DESCRIPTION, which is what the tree
// showed.

test("a DM row is named for opening the chat, not for the star inside it", () => {
  const html = railItemHtml(item({ favorited: true }), "none", {}, false);
  assert.match(html, /aria-label="Chat with coder"/);
  // The star keeps its own label; the row simply stops borrowing it.
  assert.match(html, /aria-label="Unfavorite coder"/);
});

test("the unread count is IN the name, because it is why the row matters", () => {
  const html = railItemHtml(item({ unread: 3 }), "none");
  assert.match(html, /aria-label="Chat with coder, 3 unread"/);
});

test("a channel row says channel, since its action is not a DM", () => {
  const html = railItemHtml(item({ kind: "channel", key: "ch:status", id: "status" }), "none");
  assert.match(html, /aria-label="Open channel status"/);
});

test("the name is escaped like every other attribute here", () => {
  // Agent ids come from registration, which is a bridge talking to the API -- not a trusted field.
  // This is the same argument the id-escaping test above makes, applied to the attribute this change
  // ADDS. A new attribute fed by the same untrusted string needs its own assertion, not an
  // assumption that the neighbouring one covers it.
  const html = railItemHtml(item({ id: 'x" onmouseover="steal()' }), "none");
  assert.doesNotMatch(html, /aria-label="[^"]*" onmouseover="steal\(\)/);
});

test("title stays as well -- it is the hover affordance, not the name", () => {
  // Keeping both is deliberate: the tooltip a sighted operator hovers and the name a screen reader
  // announces are different jobs. Removing `title` to "avoid duplication" would cost the first.
  const html = railItemHtml(item(), "none");
  assert.match(html, /title="coder"/);
});

test("railItemHtml keeps the metadata in its own element, not run together with the message", () => {
  // WHY THIS IS AN ESCAPING-FILE CONCERN. The sub-line used to be `[role · status, preview].join(' · ')`
  // rendered in ONE span at ONE colour, so the last message read as a third field ABOUT the agent.
  // Live on 2026-08-27 three rows read `coder · available · Restart ef-fixtureowner` -- a message shaped
  // exactly like a state, on the surface an operator triages from.
  const html = railItemHtml(item({ role: "coder", status: "available", preview: "Restart ef-fixtureowner" }), "none");
  assert.match(html, /<span class="chat-rail-meta">coder · available · <\/span>Restart ef-fixtureowner/);
});

test("railItemHtml still escapes the preview now that the sub-line is HTML", () => {
  // THE REGRESSION THIS FILE EXISTS FOR. Splitting the sub-line meant the call site stopped calling
  // `esc()` on the whole string, because the string now CONTAINS markup. Both halves are escaped
  // individually instead -- and a message body is the least trusted field on the row, since any agent
  // can put anything in it.
  const html = railItemHtml(item({ role: "coder", status: "online", preview: '</span><img src=x onerror="steal()">' }), "none");
  assert.doesNotMatch(html, /<img src=x/, "the injected tag survived as markup");
  assert.doesNotMatch(html, /onerror="steal\(\)"/, "the injected handler survived as markup");
});

test("railItemHtml escapes the ROLE half of the sub-line too", () => {
  // The other half. Role comes from registration, same untrusted path as the id.
  const html = railItemHtml(item({ role: '<img src=x onerror="steal()">', status: "online", preview: "hi" }), "none");
  assert.doesNotMatch(html, /<img src=x/, "a role carrying markup reached the DOM");
});

test("railItemHtml omits the separator when there is no message to introduce", () => {
  // A trailing ' · ' with nothing after it reads as a truncated field.
  const html = railItemHtml(item({ role: "coder", status: "online", preview: "" }), "none");
  assert.match(html, /<span class="chat-rail-meta">coder · online<\/span>/);
});

// ── The empty DM timeline ────────────────────────────────────────────────────────────────────────
//
// OPERATOR-REPORTED 2026-09-12: "No messages loaded for this conversation (but we have history)".
// Both halves were true. The view filters to messages BETWEEN the selected identity and the peer,
// the default identity is `dashboard`, and that pair really had almost nothing while the
// conversation the operator meant had 110 rows. The old wording never said whose conversation it
// was describing.

import { emptyConversationHtml } from './chat-render.mjs';

test('the empty state names the identity being viewed, because that is the likeliest cause', () => {
  const html = emptyConversationHtml({ identity: 'dashboard', peer: 'comms-fixtureguide', canLoadOlder: false });
  assert.match(html, /No messages between dashboard and comms-fixtureguide/);
  // It must point at the setting that fixes it rather than leaving the operator to guess.
  assert.match(html, /Switch identity to <strong>all<\/strong>/);
  assert.match(html, /comms-fixtureguide/);
});

test('viewing as `all` drops the identity advice, which would then be nonsense', () => {
  const html = emptyConversationHtml({ identity: 'all', peer: 'alice', canLoadOlder: false });
  assert.match(html, /No messages with alice in the loaded window/);
  assert.doesNotMatch(html, /Switch identity/);
});

test('an offer to load older messages appears ONLY when paging could add something', () => {
  // The control is the whole point: an empty timeline cannot be scrolled, so the scroll-driven
  // pager can never fire, and without this the operator has no way back through history at all.
  assert.match(emptyConversationHtml({ identity: 'dashboard', peer: 'a', canLoadOlder: true }), /data-load-older/);
  // Offering it when history is complete or exhausted would be a button that does nothing.
  assert.doesNotMatch(emptyConversationHtml({ identity: 'dashboard', peer: 'a', canLoadOlder: false }), /data-load-older/);
});

test('the peer and identity are escaped, since both reach the timeline as HTML', () => {
  const html = emptyConversationHtml({ identity: '<img src=x onerror=alert(1)>', peer: '"><script>bad()</script>', canLoadOlder: false });
  assert.doesNotMatch(html, /<img|<script/);
  assert.match(html, /&lt;img/);
});

test('a missing peer still produces a sentence rather than a dangling one', () => {
  const html = emptyConversationHtml({ identity: 'dashboard', peer: '', canLoadOlder: false });
  assert.match(html, /this agent/);
});

test("a message from a sender this instance never registered says so, and where it is", () => {
  // ASKED BY THE OPERATOR, 2026-09-21/22: an agent on their second PC sends here WITHOUT
  // registering -- which is correct, its env and wrapper belong to its own host. What was missing
  // is any way to see that it came from outside, or who to answer.
  const html = messageHtml({
    id: "m1", from: "agent-from-another-pc", fromRegistered: false,
    origin: "192.168.1.50:8800, manager mp-fixtureowner", body: "hi",
  });
  assert.match(html, /external: 192\.168\.1\.50:8800, manager mp-fixtureowner/);
  assert.match(html, /agent-from-another-pc/, "the id is still shown, not replaced by the badge");
  // DECLARED, NOT MEASURED, and the chip must not imply otherwise.
  assert.match(html, /sender SAID/);
});

test("a message sent with another machine's key names that machine, and keeps the claim apart", () => {
  // The machine is PROVEN (the service wrote it from the external key); the origin is still only
  // what the sender said, and the hover text keeps the two apart.
  const html = messageHtml({
    id: "m5", from: "pc2-fixtureowner", fromRegistered: false, externalMachine: "pc2",
    origin: "10.0.0.9:8800", body: "hi",
  });
  assert.match(html, />from pc2 · by key</);
  assert.match(html, /proven by the key issued to that machine/);
  assert.match(html, /that part is its own claim/);
});

test("CONTROL: a sender CLAIMING to be pc2 cannot draw the proven chip", () => {
  // Found by review: both used to render `external: pc2`, told apart only by hover text.
  const html = messageHtml({ id: "m6", from: "ghost", fromRegistered: false, origin: "pc2", body: "hi" });
  assert.match(html, />external: pc2</);
  assert.ok(!html.includes("by key"), html);
});

test("an external sender that said nothing is still marked, with no return address invented", () => {
  const html = messageHtml({ id: "m4", from: "stranger", fromRegistered: false, body: "hi" });
  assert.match(html, /external sender/);
  assert.ok(!html.includes("external:"), "nothing may be shown as an origin when none was given");
});

test("CONTROL: a registered sender is not accused, and neither is a payload that never said", () => {
  // A badge on everything is decoration, not a warning. And ABSENT is not FALSE: an older service,
  // a cached payload or a channel row carries no such field, and must not be branded on a guess.
  for (const m of [
    { id: "m2", from: "teammate", fromRegistered: true, origin: "somewhere", body: "hi" },
    { id: "m3", from: "teammate", body: "hi" },
  ]) {
    assert.ok(!messageHtml(m).includes("external"), JSON.stringify(m));
  }
});

test("woke/stored reads dispatchRequested, the one wake field a message carries", () => {
  // Measured 2026-10-14 over 341 live inbox and channel rows: dispatchRequested is present and no
  // run id or expects-reply field is, so the Run chip and the awaiting badge that read those are gone.
  const requested = messageHtml({ id: "m1", read: true, dispatchRequested: true }, "dashboard");
  assert.ok(requested.includes("msg-badge woke"));
  // 0.9.8: a message stored with a failed wake carries the same flag, so the badge claims only the request.
  assert.match(requested, />wake requested</);
  assert.doesNotMatch(requested, />woke</, "the flag is not evidence that anything woke");
  assert.ok(messageHtml({ id: "m1", read: true, dispatchRequested: false }, "dashboard").includes("msg-badge stored"));
});

// The note before Send must agree with the service's refusal set, or it warns about sends that go
// through and stays silent on the ones refused (2026-10-14).
import { composerWakeNote } from './chat-render.mjs';
import { NON_LIVE_AGENT_STATUSES, LIVE_AGENT_STATUSES } from './status.js';

test("the composer warns before Send for exactly the statuses the service refuses to wake", () => {
  for (const status of NON_LIVE_AGENT_STATUSES) {
    assert.match(composerWakeNote({ id: "peer", status }), new RegExp(`peer is ${status} and cannot be woken now`));
  }
  for (const status of LIVE_AGENT_STATUSES) {
    assert.equal(composerWakeNote({ id: "peer", status }), "", `${status} is deliverable; no warning`);
  }
  assert.equal(composerWakeNote(undefined), "", "no agent record, no claim");
});
