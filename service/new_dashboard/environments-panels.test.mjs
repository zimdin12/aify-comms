// Real tests for the Environments page panels.
//
// Three behaviours here fail silently and none had a test: the `done` status alias, the online-first
// default in the spawn form, and the guard that stops the 15s poll rebuilding a dropdown the operator is
// using. All three were reachable only by source regex while this lived in app.js.
//
// SEALING. `state` is a shared singleton, so every field read here is rebuilt per test; `document` does not
// exist in Node and is installed per render, then removed.

import assert from "node:assert/strict";
import test from "node:test";

import { state } from "./state.mjs";
import {
  renderEnvironmentSpawnOptions,
  renderRuntime,
  loadLegacySpawnRequests,
  renderLegacySpawnRequests,
  rootsPlaceholder,
  staleDefinitionsBadge,
} from "./environments-panels.mjs";

test("the empty-roots hint shows THIS environment's shape, and claims no install location", () => {
  // It read `C:/work` on every host, including the Linux ones, which is a hint that teaches the wrong
  // shape and names a drive nobody here can know exists.
  assert.match(rootsPlaceholder({ os: "windows" }), /^[A-Za-z]:\/\w+/, "a Windows environment gets a Windows-shaped example");
  assert.match(rootsPlaceholder({ os: "linux" }), /^\/\w+/, "a Linux environment gets a POSIX example");
  assert.match(rootsPlaceholder({ kind: "macos" }), /^\/Users\//, "`kind` is read when `os` is absent");
  assert.match(rootsPlaceholder({}), /^\/\w+/, "an environment naming no OS still gets a hint");
  for (const env of [{ os: "linux" }, { kind: "macos" }, {}]) {
    assert.ok(!/[A-Za-z]:\//.test(rootsPlaceholder(env)), `a drive letter reached ${JSON.stringify(env)}`);
  }
  // Two lines, because the box takes one root per line and one example would read as the only one.
  assert.equal(rootsPlaceholder({ os: "windows" }).split("\n").length, 2);
});

/**
 * The card's text with markup removed.
 *
 * The offline age is emitted by `relTimeHtml` as a `<span data-rel-ts>` so `rel-time-ticker.mjs`
 * can refresh the number in place instead of repainting the environment list. Stripping tags keeps
 * these assertions about WHAT THE CARD SAYS rather than about how it is marked up.
 */
const stripTags = (html) => String(html).replace(/<[^>]*>/g, "");

function el(extra = {}) {
  // classList is here because the roots editor opens the inspector drawer; without it the failure reads
  // as "Cannot read properties of undefined (reading 'add')", which says nothing about the cause.
  const classes = new Set();
  return {
    innerHTML: "", value: "", contains: () => false,
    classList: {
      add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c),
    },
    ...extra,
  };
}

function withDom(els, activeElement = null, run) {
  const had = "document" in globalThis;
  globalThis.document = { getElementById: (id) => els[id] || null, activeElement };
  try {
    return run(els);
  } finally {
    if (!had) delete globalThis.document;
  }
}

// `openEnvironmentRootsEditor` defers a focus call by 30ms. Tearing the document down synchronously left
// that timer to fire against nothing — Node reported "asynchronous activity after the test ended" and
// turned it into an uncaughtException, which fails the whole FILE rather than the test. This variant
// lets the deferred work run first.
async function withDomAsync(els, run) {
  const had = "document" in globalThis;
  globalThis.document = { getElementById: (id) => els[id] || null, activeElement: null };
  try {
    const out = await run(els);
    await new Promise((r) => setTimeout(r, 60));
    return out;
  } finally {
    if (!had) delete globalThis.document;
  }
}

function spawnRows(requests) {
  const els = { "legacy-spawn-requests-list": el() };
  return withDom(els, null, () => {
    renderLegacySpawnRequests(requests);
    return els["legacy-spawn-requests-list"].innerHTML;
  });
}

test("A STATUS THE SERVICE REFUSES IS NOT ALIASED INTO ONE IT ACCEPTS", () => {
  // This used to require `done` be chipped as `completed`, on the reasoning that "every completed
  // spawn on this page goes grey at once" without the alias. Neither value is a spawn status:
  // `PATCH /spawn-requests/{id}` validates against {claimed, starting, running, failed, cancelled}
  // and answers 400 for anything else, and `queued` is the creation default. The alias could not
  // fire, and its target was not a state either -- so a reader of that test learned a vocabulary the
  // system does not have.
  const html = spawnRows([{ agentId: "a", status: "done" }]);
  assert.ok(!html.includes("completed"),
    "an unknown status must render as itself, not be translated into a state that does not exist");
  assert.ok(html.includes("done"), "…and the raw value stays visible, so the anomaly is readable");
});

test("other spawn statuses pass through unaliased, and case does not matter", () => {
  for (const status of ["queued", "claimed", "failed"]) {
    const html = spawnRows([{ agentId: "a", status: status.toUpperCase() }]);
    assert.ok(html.includes(status), `"${status}" must survive lowercasing intact`);
  }
});

test("a spawn with no status reads as queued rather than blank", () => {
  const html = spawnRows([{ agentId: "a" }]);
  assert.ok(html.includes("queued"));
});

test("spawn requests are newest-first", () => {
  // `createdAt` only. It read `createdAt || created_at`, and `_spawn_request_to_dict` emits
  // camelCase for every key -- so the second spelling was a dead branch, and the row that used it
  // here sorted as if it had no timestamp at all.
  const html = spawnRows([
    { agentId: "older", createdAt: "2026-08-14T10:00:00Z" },
    { agentId: "newest", createdAt: "2026-08-14T12:00:00Z" },
    { agentId: "middle", createdAt: "2026-08-14T11:00:00Z" },
  ]);
  const order = ["newest", "middle", "older"].map((n) => html.indexOf(n));
  assert.deepEqual([...order].sort((a, b) => a - b), order,
    "the queue is read top-down when a spawn is stuck — order is the point of it");
});

test("an empty spawn queue explains itself", () => {
  const html = spawnRows([]);
  assert.ok(html.includes("No spawn requests"));
  assert.ok(!html.includes("<table"), "an empty table reads as a broken panel");
});

test("a failed spawn shows its error, and a claimed one its bridge", () => {
  assert.ok(spawnRows([{ agentId: "a", status: "failed", error: "no runtime" }]).includes("no runtime"),
    "the reason a spawn failed is why this panel exists");
  assert.ok(spawnRows([{ agentId: "a", status: "claimed", claimedByBridgeId: "bridge-7" }]).includes("bridge-7"));
});

function spawnOptions({ environments = [], selected = "", formHasFocus = false } = {}) {
  state.environments = environments;
  const els = {
    "env-spawn-environment": el({ value: selected }),
    "env-spawn-runtime": el(),
    "environment-spawn-form": el({ contains: () => formHasFocus }),
  };
  return withDom(els, {}, () => {
    renderEnvironmentSpawnOptions(selected);
    return els;
  });
}

test("the spawn form is NOT rebuilt while the operator is inside it", () => {
  // Same class of bug as the settings panel: the 15s poll re-renders, and rebuilding a <select> the
  // operator has open resets their choice mid-interaction.
  const els = spawnOptions({
    environments: [{ id: "e1", label: "One", status: "online" }],
    formHasFocus: true,
  });
  assert.equal(els["env-spawn-environment"].innerHTML, "", "an in-progress selection must survive the poll");
});

test("the default environment prefers an ONLINE one over merely the first", () => {
  const els = spawnOptions({
    environments: [
      { id: "offline-one", label: "Offline", status: "offline" },
      { id: "live-one", label: "Live", status: "online" },
    ],
  });
  const html = els["env-spawn-environment"].innerHTML;
  assert.match(html, /value="live-one" selected/,
    "defaulting to a dead environment sends the operator's spawn nowhere");
});

test("with nothing online it falls back to the first environment", () => {
  const els = spawnOptions({
    environments: [{ id: "first", label: "First", status: "offline" },
                   { id: "second", label: "Second", status: "offline" }],
  });
  assert.match(els["env-spawn-environment"].innerHTML, /value="first" selected/);
});

test("an explicitly selected environment is respected over the online-first default", () => {
  const els = spawnOptions({
    environments: [{ id: "chosen", label: "Chosen", status: "offline" },
                   { id: "live", label: "Live", status: "online" }],
    selected: "chosen",
  });
  assert.match(els["env-spawn-environment"].innerHTML, /value="chosen" selected/,
    "an operator's explicit choice must not be overridden on the next poll");
});

test("renderRuntime lists environments and says so when there are none", () => {
  state.environments = [];
  const empty = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.ok(empty.includes("empty-state"), "no environments must render an explanation, not a blank list");

  state.environments = [{ id: "e1", label: "Windows box", status: "online" }];
  const listed = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.ok(listed.includes("Windows box"));
  assert.ok(listed.includes('data-kind="environment"'));
});

// ---------------------------------------------------------------------------------------------------
// The environment summary tile and the roots editor, appended to this module in a later v0.5.4 slice.

import { openEnvironmentRootsEditor, renderEnvironmentSummary } from "./environments-panels.mjs";

test("the summary counts online and offline bridges by RESOLVED status", () => {
  state.environments = [
    { id: "a", status: "online" },
    { id: "b", status: "online" },
    { id: "c", status: "offline" },
  ];
  const html = withDom({ "environment-summary": el() }, null, (els) => {
    renderEnvironmentSummary();
    return els["environment-summary"].innerHTML;
  });
  assert.ok(html.includes("<b>3</b><span>Environments</span>"));
  assert.ok(html.includes("<b>2</b><span>Online bridges</span>"));
  assert.ok(html.includes("<b>1</b><span>Offline</span>"));
});

test("offline is toned BAD only when there is something offline", () => {
  // A permanently red "Offline: 0" trains the operator to ignore the tile that matters.
  state.environments = [{ id: "a", status: "online" }];
  const clean = withDom({ "environment-summary": el() }, null, (els) => {
    renderEnvironmentSummary();
    return els["environment-summary"].innerHTML;
  });
  assert.ok(!clean.includes('data-tone="bad"'), "nothing offline must not render an alarm");

  state.environments = [{ id: "a", status: "offline" }];
  const bad = withDom({ "environment-summary": el() }, null, (els) => {
    renderEnvironmentSummary();
    return els["environment-summary"].innerHTML;
  });
  assert.ok(bad.includes('data-tone="bad"'));
});

test("runtime types are counted DISTINCTLY across environments", () => {
  // Two hosts both offering claude and codex is two runtime types, not four — the tile answers "what can
  // this fleet run", not "how many runtime rows exist".
  state.environments = [
    { id: "a", status: "online", runtimes: [{ runtime: "claude" }, { runtime: "codex" }] },
    { id: "b", status: "online", runtimes: [{ runtime: "claude" }] },
  ];
  const html = withDom({ "environment-summary": el() }, null, (els) => {
    renderEnvironmentSummary();
    return els["environment-summary"].innerHTML;
  });
  assert.ok(html.includes("<b>2</b><span>Runtime types</span>"));
});

test("the roots editor flags a dashboard override, under either metadata spelling", async () => {
  // The distinction matters operationally: overridden roots do NOT track what the bridge advertises, so a
  // workspace that later becomes valid on the host stays rejected until someone clears the override.
  for (const metadata of [{ manualRoots: true }, { manual_roots: true }]) {
    state.environments = [{ id: "e1", metadata, roots: ["/srv"] }];
    const html = await withDomAsync({ "inspector-content": el(), inspector: el() }, (els) => {
      openEnvironmentRootsEditor("e1");
      return els["inspector-content"].innerHTML;
    });
    assert.ok(html.includes("dashboard override active"), `metadata=${JSON.stringify(metadata)}`);
  }

  state.environments = [{ id: "e1", roots: ["/srv"] }];
  const plain = await withDomAsync({ "inspector-content": el(), inspector: el() }, (els) => {
    openEnvironmentRootsEditor("e1");
    return els["inspector-content"].innerHTML;
  });
  assert.ok(plain.includes("using the roots the host advertises"));
  assert.match(plain, /Saving here changes the service's workspace roots, not aify-env's launch roots/);
  assert.match(plain, /<code>aify-env roots add &lt;folder&gt;<\/code> on the host/);
  assert.match(plain, /data-env-roots-reset="e1">Reset workspace roots<\/button>/);
});

test("the roots editor opens for an environment that is not in state", async () => {
  // It is reachable from a row the poll has since dropped; throwing here would leave the drawer half-built.
  state.environments = [];
  const html = await withDomAsync({ "inspector-content": el(), inspector: el() }, (els) => {
    openEnvironmentRootsEditor("ghost-env");
    return els["inspector-content"].innerHTML;
  });
  assert.ok(html.includes("ghost-env"));
});

test("an OFFLINE environment says how long it has been silent; an online one does not", () => {
  // A host that dropped a minute ago and one abandoned in June both render as `offline`, and those
  // call for opposite actions — wait, versus Forget. The age is the only thing separating them, and it
  // was already on the wire: /environments carries `lastSeen` for every row and this card dropped it.
  // On the operator's fleet 2026-08-27 the WSL environment had been silent since 2026-06-05 and the
  // card said only `offline`.
  const longAgo = new Date(Date.now() - 83 * 24 * 3600 * 1000).toISOString();

  state.environments = [{ id: "dead", label: "WSL box", status: "offline", lastSeen: longAgo }];
  const offline = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.match(stripTags(offline), /last seen 83d ago/,
               "an offline environment does not say how long it has been silent");

  // ANTI-VACUITY: a card that always printed an age would satisfy the assertion above while making a
  // claim about a host that is answering right now.
  state.environments = [{ id: "live", label: "Windows box", status: "online", lastSeen: longAgo }];
  const online = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.doesNotMatch(online, /last seen/, "an ONLINE environment claimed a last-seen age");
});

test("an offline environment with no lastSeen makes no claim about its age", () => {
  // FAILS CLOSED. `relTime` returns '' for a missing or unparseable value, so the alternative to this
  // is `last seen  ago`, or an age measured from the epoch — a number that looks like evidence.
  state.environments = [{ id: "dead", label: "WSL box", status: "offline" }];
  const html = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.doesNotMatch(html, /last seen/, "a row with no timestamp still claimed an age");
  assert.match(html, /WSL box/, "the card did not render at all");
});

test("a host that stopped pushing its definitions says so on its card, in the service's words (P0 C11)", () => {
  const notice = "definitions from win32:box not refreshed since 2026-10-02T10:00:00Z";
  const card = (definitions) => {
    state.environments = [{ id: "e1", label: "Windows box", status: "online", definitions }];
    return withDom({ "environment-list": el() }, null, (els) => {
      renderRuntime();
      return els["environment-list"].innerHTML;
    });
  };
  assert.ok(stripTags(card({ machineId: "win32:box", notRefreshedSince: "2026-10-02T10:00:00Z", notice })).includes(notice),
    "the card did not carry the notice");
  for (const quiet of [{ machineId: "win32:box", notRefreshedSince: null, notice: "" }, null, undefined]) {
    const html = card(quiet);
    assert.doesNotMatch(html, /not refreshed/, `a pushing host, or none, claimed staleness: ${JSON.stringify(quiet)}`);
    assert.match(html, /Windows box/, "the card did not render at all");
  }
  assert.doesNotMatch(card({ notice: "<img src=x onerror=alert(1)>" }), /<img/, "the notice is escaped");
});

test("staleDefinitionsBadge draws only the service's notice", () => {
  assert.match(staleDefinitionsBadge({ definitions: { notice: "definitions from m not refreshed since t" } }), /mb-warn/);
  for (const env of [{}, { definitions: null }, { definitions: { notice: "  " } }, null]) {
    assert.equal(staleDefinitionsBadge(env), "", JSON.stringify(env));
  }
});

// ---------------------------------------------------------------------------------------------------
// ADVERTISED is not CLAIMABLE. Added 2026-09-03, after the same conflation shipped in three places.
//
// `status` and `lastSeen` are refreshed by aify-env ADVERTISING the host. A spawn needs something
// offering to CLAIM the work, which the service derives into `spawnClaim` on the row. Measured
// 2026-09-02: a row read `online, lastSeen 17:26:41Z` while nothing had claimed for a day; this page
// preselected that host and offered "Spawn here…", and every spawn from the form would have been
// refused with nothing on screen saying why.

const claimable = (extra = {}) => ({
  id: "env-live", label: "Live host", status: "online",
  spawnClaim: { state: "fresh", canClaim: true, bridgeLastSeen: "2026-09-03T00:34:16Z" },
  ...extra,
});
const advertisedOnly = (extra = {}) => ({
  id: "env-advertised", label: "Advertised host", status: "online",
  spawnClaim: { state: "stale", canClaim: false, bridgeLastSeen: "2026-09-02T00:00:00Z" },
  ...extra,
});

test("the spawn form PRESELECTS a host that can claim, not merely one that is online", () => {
  // Both are `online`, and the advertised-only one comes first. Picking by status alone chose it.
  const els = spawnOptions({ environments: [advertisedOnly(), claimable()] });
  assert.match(els["env-spawn-environment"].innerHTML, /value="env-live" selected/,
    "the form preselected a host where a spawn would be refused");
});

test("an environment that cannot claim is LABELLED in the dropdown, and stays selectable", () => {
  // Selectable on purpose: an operator who has just restarted a claimer must be able to try the host
  // they expect, and disabling the option would hide the reason along with the choice.
  const html = spawnOptions({ environments: [advertisedOnly()] })["env-spawn-environment"].innerHTML;
  assert.match(html, /Advertised host \(online\) — cannot spawn/);
  assert.doesNotMatch(html, /disabled/);
});

test("the card's Spawn button SAYS a spawn there would be refused", () => {
  state.environments = [advertisedOnly()];
  const html = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.match(html, /Spawn here…\s*\(no claimer\)/);
  assert.match(html, /would be refused: no claimer has spoken here recently/);
});

test("an UNREADABLE claimer timestamp says corrupt row, not missing bridge", () => {
  // Different remedies: starting a claimer fixes a stale stamp and does nothing for this one.
  state.environments = [advertisedOnly({ spawnClaim: { state: "invalid", canClaim: false } })];
  const html = withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
  assert.match(html, /unreadable claimer timestamp/);
});

test("a row with NO spawnClaim keeps its Spawn button — the page cannot know", () => {
  // FAILS OPEN, deliberately. The service settles an unstamped row against `bridge_instances`, which
  // no listing queries, and every row registered before that field existed is this shape. An older
  // service sending no field at all is the same case. Greying these out would take the feature away
  // from environments that work.
  for (const env of [{ id: "e", label: "Old", status: "online" },
                     { id: "e", label: "Old", status: "online", spawnClaim: { state: "absent", canClaim: false } }]) {
    state.environments = [env];
    const html = withDom({ "environment-list": el() }, null, (els) => {
      renderRuntime();
      return els["environment-list"].innerHTML;
    });
    assert.match(html, /Spawn here…/);
    assert.doesNotMatch(html, /no claimer/, `${JSON.stringify(env.spawnClaim)} was treated as dead`);
  }
});

test("the summary counts CAN SPAWN separately from ONLINE, and they can disagree", () => {
  // CONTROL for the whole change: if the new tile merely restated the old one, every assertion above
  // could hold while the page still answered from the wrong field.
  state.environments = [claimable(), advertisedOnly(), { id: "c", status: "offline" }];
  const html = withDom({ "environment-summary": el() }, null, (els) => {
    renderEnvironmentSummary();
    return els["environment-summary"].innerHTML;
  });
  assert.ok(html.includes("<b>2</b><span>Online bridges</span>"), "two rows are advertised");
  assert.ok(html.includes("<b>1</b><span>Can spawn</span>"), "and only one can take work");
});

// ── an environment the page cannot judge says so ─────────────────────────────────────────────────
//
// EXTERNAL REVIEW, Round 8 M8. `spawnClaim()` returns `unproven: true` for a row with no claim
// stamp, and NOTHING read it -- measured, one hit in the whole dashboard, the line that sets it. So
// a row the page cannot judge showed the same confident button as one it had checked. A field
// nothing reads changes nothing, which is this repo's own rule arriving from the other end.
//
// The fail-open stays: the service resolves an unstamped row against `bridge_instances`, which no
// listing queries, so the page genuinely cannot know and greying the button would take the feature
// from environments that work. The silence is what was wrong.

/** The environment list's HTML for one row, rendered the way the page renders it. */
function runtimeHtmlFor(env) {
  state.environments = [env];
  return withDom({ "environment-list": el() }, null, (els) => {
    renderRuntime();
    return els["environment-list"].innerHTML;
  });
}

test("a row with NO claim stamp keeps its button and says the answer is unknown", () => {
  const html = runtimeHtmlFor({ id: "windows:unstamped:default", label: "Unstamped", status: "online" });
  assert.match(html, /Spawn here/, "the button was taken away from a row that may well work");
  assert.match(html, /cannot be told/,
    "the page offered a confident Spawn button for an environment it cannot judge. `unproven` is "
    + "returned for exactly this row and was read by nobody.");
});

test("a FRESH claim still gets the plain title, so the notice means something", () => {
  // THE CONTROL. A notice on every row is one an operator stops reading, and it would hide the
  // difference this test exists to preserve.
  const html = runtimeHtmlFor({
    id: "windows:stamped:default", label: "Stamped", status: "online",
    spawnClaim: { state: "fresh" },
  });
  assert.match(html, /Open the spawn form prefilled/, "a proven row lost its ordinary title");
  assert.doesNotMatch(html, /cannot be told/, "the unknown-claim notice fired on a PROVEN row");
});

test("a STALE claim still refuses, and says why", () => {
  const html = runtimeHtmlFor({
    id: "windows:stale:default", label: "Stale", status: "online",
    spawnClaim: { state: "stale" },
  });
  assert.match(html, /no claimer/, "a row that would be refused no longer says so");
  assert.doesNotMatch(html, /cannot be told/, "a KNOWN refusal was reported as unknown");
});

test("a spawn's error is readable in full: the cell wraps and carries the whole text on hover", () => {
  // The refusal that started this: the dashboard showed `Workspace "/home/user/projects/proj-lc-admin-front" is`
  // and clipped the half that named the cause.
  const reason = 'Workspace "/home/user/projects/proj-lc-admin-front" is outside this environment\'s advertised roots';
  const html = spawnRows([{ agentId: "lca-fixtureworker", status: "failed", error: reason }]);
  assert.ok(html.includes('class="clip spawn-detail"'), "the error cell is the wrapping kind");
  assert.ok(html.includes(`title="${reason.replace(/"/g, "&quot;").replace(/'/g, "&#39;")}"`), "the whole reason is on the cell's title");
});

// --- loadSpawnRequests ------------------------------------------------------------------------
import { setApiBase } from "./api-client.mjs";
import { loadSpawnRequests, renderSpawnRequests } from "./environments-panels.mjs";

test("navigation reads lifecycle spawns and distinguishes empty from unavailable", async () => {
  const realFetch = globalThis.fetch;
  const saved = { spawnRequests: state.spawnRequests, spawnRequestsStatus: state.spawnRequestsStatus };
  const paths = [];
  let body = { requests: [
    { id: "new", agentId: "new-agent", action: "spawn", status: "pending", createdAt: "2026-11-19T12:00:00Z" },
    { id: "failed", agentId: "failed-agent", action: "spawn", status: "failed", outcome: "<launcher refused>",
      createdAt: "2026-11-19T11:00:00Z", finishedAt: "2026-11-19T11:01:00Z" },
  ] };
  setApiBase("");
  try {
    globalThis.fetch = async (url) => {
      paths.push(String(url));
      const result = String(url).includes("/history/spawns") ? body : { spawnRequests: [{ agentId: "stale-legacy" }] };
      return { ok: true, status: 200, text: async () => JSON.stringify(result) };
    };
    await withDomAsync({ "spawn-requests-list": el() }, async (els) => {
      const table = els["spawn-requests-list"];
      await loadSpawnRequests();
      assert.deepEqual(paths, ["/agent-lifecycle-requests/history/spawns"]);
      assert.match(table.innerHTML, /new-agent[\s\S]*pending[\s\S]*failed-agent[\s\S]*failed/);
      assert.match(table.innerHTML, /&lt;launcher refused&gt;/);
      assert.match(table.innerHTML, /2026-11-19T11:01:00Z/);
      assert.doesNotMatch(table.innerHTML, /stale-legacy/);

      body = {};
      await loadSpawnRequests();
      assert.match(table.innerHTML, /Spawn history unavailable/);
      assert.match(table.innerHTML, /new-agent/);
      assert.doesNotMatch(table.innerHTML, /No lifecycle spawn requests/);

      body = { requests: [] };
      await loadSpawnRequests();
      assert.match(table.innerHTML, /No lifecycle spawn requests/);
      assert.doesNotMatch(table.innerHTML, /unavailable|new-agent/);

      globalThis.fetch = async () => { throw new TypeError("Failed to fetch"); };
      await loadSpawnRequests();
      assert.match(table.innerHTML, /Spawn history unavailable/);
      assert.doesNotMatch(table.innerHTML, /No lifecycle spawn requests/);
    });
  } finally {
    globalThis.fetch = realFetch;
    Object.assign(state, saved);
  }
});

test("renderSpawnRequests uses cached history before any navigation fetch", () => {
  const saved = { spawnRequests: state.spawnRequests, spawnRequestsStatus: state.spawnRequestsStatus };
  try {
    state.spawnRequests = [];
    state.spawnRequestsStatus = "idle";
    withDom({ "spawn-requests-list": el() }, null, (els) => {
      const table = els["spawn-requests-list"];
      renderSpawnRequests();
      assert.match(table.innerHTML, /Loading spawn history/);
      state.spawnRequests = [{ agentId: "fixture-agent", action: "spawn", status: "done" }];
      state.spawnRequestsStatus = "ready";
      renderSpawnRequests();
      assert.match(table.innerHTML, /fixture-agent[\s\S]*data-status-kind="done"/);
      assert.doesNotMatch(table.innerHTML, /Loading spawn history/);
    });
  } finally {
    Object.assign(state, saved);
  }
});

// --- the host tier is aify-env (v0.7 C6) --------------------------------------------------------
// Since v0.6.1 a bare `aify-comms` refuses with exit 2 and starts nothing, and before that the same
// paste superseded the live bridge and reaped the fleet. The page's only recovery instruction was it.

test("THE PAGE TELLS THE OPERATOR TO RUN aify-env, never the retired bare aify-comms", async () => {
  state.environments = [];
  const empty = withDom({ "environment-list": el() }, null, (els) => { renderRuntime(); return els["environment-list"].innerHTML; });
  assert.match(empty, /aify-env/, "the empty state names the host tier");
  assert.doesNotMatch(empty, /aify-comms bridge/);

  state.environments = [{ id: "e1", os: "windows", cwdRoots: ["C:/work"] }];
  const editor = await withDomAsync({ "inspector-content": el(), inspector: el() }, (els) => {
    openEnvironmentRootsEditor("e1");
    return els["inspector-content"].innerHTML;
  });
  const command = /<textarea id="env-check-cmd"[^>]*>([^<]*)<\/textarea>/.exec(editor)?.[1] ?? "";
  assert.match(command, /aify-env doctor/, "the copied command checks the host first");
  assert.ok(!command.split("\n").some((line) => /^\s*aify-comms\b/.test(line)), `still pastes aify-comms: ${command}`);
  assert.doesNotMatch(editor, /Reset to bridge roots/, "the reset names the host, not the retired bridge");
});

test("THE HELP TAB'S QUICK START NAMES aify-env, never the retired bare aify-comms or a bridge (0.7.1 C3)", async () => {
  // The C6 fix above renders the Environments page only, and the same advice sat in Settings -> Help:
  // "run a bridge", then a pasteable `aify-comms`, which exits 2 since v0.6.1 and before that reaped
  // the fleet. The Help card is static markup, so it is read from index.html.
  const { readFileSync } = await import("node:fs");
  const html = readFileSync(new URL("./index.html", import.meta.url), "utf8");
  const quickStart = /<h3>Quick start<\/h3>([\s\S]*?)<\/div>/.exec(html)?.[1] ?? "";
  assert.match(quickStart, /aify-env doctor/, "CONTROL: the Quick start card was found and names the check");
  const pasted = html.split("\n").map((line) => line.replace(/<[^>]+>/g, "").trim());
  assert.deepEqual(pasted.filter((line) => /^aify-comms(\s|$)/.test(line)), [], "the page still offers a bare aify-comms to paste");
  assert.doesNotMatch(html, /run a bridge|run by a bridge|one bridge per host/, "the page still calls the host tier a bridge");
});

test("THE COPIED HOST COMMAND ONLY DIAGNOSES: starting aify-env is said in words, never pasted (0.7.1 T05)", async () => {
  // It copied `aify-env doctor` and then `aify-env`, and a bare `aify-env` STARTS the host tier: on a
  // host with an idle one running, the paste superseded it. Starting it is the operator's decision.
  state.environments = [{ id: "e1", os: "linux", cwdRoots: ["/srv/work"] }];
  const editor = await withDomAsync({ "inspector-content": el(), inspector: el() }, (els) => {
    openEnvironmentRootsEditor("e1");
    return els["inspector-content"].innerHTML;
  });
  const command = /<textarea id="env-check-cmd"[^>]*>([^<]*)<\/textarea>/.exec(editor)?.[1] ?? "";
  const copied = /data-copy-text="([^"]*)"/.exec(editor)?.[1] ?? "";
  for (const [where, text] of [["shown", command], ["copied", copied]]) {
    const lines = text.split("\n").map((line) => line.trim()).filter(Boolean);
    assert.deepEqual(lines, ["aify-env doctor"], `the ${where} command must be the diagnostic alone, got: ${JSON.stringify(text)}`);
  }
  assert.match(editor, /[Ss]tarting aify-env[^<]*is the operator's/, "the page must still say how aify-env gets started, and by whom");
});

test("AN ONLINE ENVIRONMENT OFFERS NO 'Stop bridge': nothing claims that control any more", () => {
  // `/environments/controls/claim` was drained by the aify-comms environment bridge, deleted in
  // v0.6.2; aify-env does not claim it. The button queued a stop nobody would ever act on.
  const online = runtimeHtmlFor({ id: "e1", label: "Box", status: "online" });
  assert.doesNotMatch(online, /data-env-control="stop"/);
  assert.doesNotMatch(online, /Stop bridge/);
  const offline = runtimeHtmlFor({ id: "e2", label: "Gone", status: "offline" });
  assert.match(offline, /data-env-control="forget"/, "CONTROL: an offline environment can still be forgotten");
});

// --- a capped spawn table says it is capped (v0.7 C17) --------------------------------------------

test("the existing legacy history still says when it is a page", async () => {
  const realFetch = globalThis.fetch;
  setApiBase("");
  try {
    globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ spawnRequests: [{ id: "sr-1", agentId: "coder" }], truncated: true }) });
    const capped = await withDomAsync({ "legacy-spawn-requests-list": el() }, async (els) => { await loadLegacySpawnRequests(); return els["legacy-spawn-requests-list"].innerHTML; });
    assert.match(capped, /mb-warn/);
    assert.match(capped, /Showing the newest 1 spawn request/);
    globalThis.fetch = async () => ({ ok: true, status: 200, text: async () => JSON.stringify({ spawnRequests: [{ id: "sr-1", agentId: "coder" }], truncated: false }) });
    const whole = await withDomAsync({ "legacy-spawn-requests-list": el() }, async (els) => { await loadLegacySpawnRequests(); return els["legacy-spawn-requests-list"].innerHTML; });
    assert.doesNotMatch(whole, /Showing the newest/, "CONTROL: a complete list says nothing");
  } finally {
    globalThis.fetch = realFetch;
  }
});

// ---------------------------------------------------------------------------------------------------
// Where aify-env actually launches, beside the service's roots (2026-11-02). the owner's card listed D:/ while every agent
// under D: read misconfigured: "Edit roots…" edits the service's list, which aify-env never launches from.
const launchCard = (env) => withDom({ "environment-list": el() }, null, (els) => {
  state.environments = [{ id: "w", label: "Windows box", status: "online", ...env }];
  renderRuntime();
  return els["environment-list"].innerHTML;
});

test("a service root aify-env will not launch in is marked on the card, with the command that adds it", () => {
  const html = launchCard({ cwdRoots: ["C:/", "D:/"], rootsOutsideLaunch: [{ root: "D:/", add: 'aify-env roots add "D:/"',
                            fix: 'on that host, add it as a launch root: `aify-env roots add "D:/"`' }],
                            metadata: { launchRoots: ["C:\\"] } });
  assert.match(html, /<code class="mb-warn root-outside-launch" title="[^"]*aify-env roots add &quot;D:\/&quot;[^"]*">D:\/ ⚠<\/code>/,
    "the root aify-env will not launch in is not marked, or does not name the command");
  assert.match(html, /<code>C:\/<\/code>/, "CONTROL: a root inside aify-env's launch roots stays plain");
  assert.match(stripTags(html), /aify-env starts work under C:\\ · 1 listed root outside them/,
    "the card does not say where aify-env actually starts work");
  assert.match(html, /data-env-roots="w" title="[^"]*not aify-env launch roots"/);
});

test("CONTROL: with every root inside, nothing is marked; with no report, the card claims nothing", () => {
  const inside = launchCard({ cwdRoots: ["C:/", "D:/"], rootsOutsideLaunch: [], metadata: { launchRoots: ["C:\\", "D:/"] } });
  assert.doesNotMatch(inside, /root-outside-launch|outside them/, "a root was marked although aify-env launches there");
  assert.match(stripTags(inside), /aify-env starts work under C:\\ D:\//);
  const unreported = launchCard({ cwdRoots: ["C:/"], metadata: {} });
  assert.doesNotMatch(unreported, /aify-env starts work under|root-outside-launch/,
    "an aify-env that reported no launch roots was described anyway");
});
