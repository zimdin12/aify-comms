#!/usr/bin/env node
// Which env names decide "which aify service answers me", and which of them the registry declares.
//
// THE JOIN. `ENDPOINT_ENV_NAMES` is exported from `aify-service-endpoint.mjs` and consumed by
// `register-service-cli.mjs`, which writes it into the shared registry at `~/.aify/services.json` as
// `endpointEnv`. The reader lives in the aify-wrapper package: `mcpEntriesFor()` builds each MCP
// server's env block as `Object.fromEntries(service.endpointEnv.map(k => [k, service.endpoint]))`.
// A runtime's per-server MCP env block is KEY-SCOPED, so a name the registry does not declare is
// INHERITED from whatever launched the runtime rather than set per service.
//
// MEASURED 2026-08-26, by running this repo's declaration through the wrapper's own reader: the
// per-server env block for aify-comms comes back as exactly ["CLAUDE_MCP_SERVER_URL",
// "AIFY_SERVER_URL"]. Neither fallback name appears in any block.
//
// So the two resolver modules read FOUR names that select a service and the registry declares TWO.
// The undeclared pair is `CLAUDE_MCP_FALLBACK_URLS` / `AIFY_SERVER_FALLBACK_URLS`, and this test
// pins that difference rather than hiding it.
//
// WHY THE GAP IS NOT CLOSED, which is the part worth reading. `endpointEnv` binds every declared name
// to the service's ENDPOINT value, so declaring the fallback pair would set the fallback list to the
// primary URL -- inert after `uniqueServerUrls` dedupes it, and it would also silently OVERRIDE the
// operator's documented escape hatch ("Set AIFY_SERVER_FALLBACK_URLS / CLAUDE_MCP_FALLBACK_URLS to
// opt into any non-loopback fallback explicitly", aify-service-endpoint.mjs). Nothing in this repo
// produces those vars -- not install.sh, not a wrapper template -- so their only use today is an
// operator setting them by hand, which is exactly what declaring them would break. Trading a live
// documented feature for a hypothetical is the wrong side of that deal while ONE service exists.
//
// WHAT WOULD CHANGE THE ANSWER: a second registered service. `httpCall` iterates
// [ACTIVE_SERVER_URL, ...SERVER_URLS] and LATCHES `ACTIVE_SERVER_URL` to the first URL that answers,
// so an inherited fallback pointing at another service becomes this process's endpoint for the rest
// of its life. The comment above `defaultFallbackServerUrls` records that exact class already
// happening once: fallbacks "silently failed a local bridge over to a developer's shared server".
//
// This test is therefore a DECISION GATE, not a bug report. It fails when a new service-selecting
// carrier appears in either resolver, and hands whoever added it the trade-off above.

import test from "node:test";
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { fileURLToPath } from "node:url";
import { join } from "node:path";

import { ENDPOINT_ENV_NAMES } from "../aify-service-endpoint.mjs";
import { sealedChildEnv } from "./_child-env.mjs";

const STDIO = fileURLToPath(new URL("..", import.meta.url));

// The two modules that resolve which aify service this process talks to. Scoped deliberately: the
// runtime adapters also read names ending in SERVER_URL (AIFY_CODEX_APP_SERVER_URL), and those
// select a RUNTIME's own server, not this service. A pattern
// wide enough to catch them would need an exclusion list, which is a list someone must remember to
// update -- so the scope is the two files that build the URL set instead.
const RESOLVERS = ["aify-service-endpoint.mjs", "claude-channel.js"];

// Names that answer "which service answers me". Written as two alternatives rather than one loose
// pattern so a name like AIFY_HTTP_TIMEOUT_MS cannot drift in.
const SELECTS_A_SERVICE = /^[A-Z][A-Z0-9_]*(?:SERVER_URL|FALLBACK_URLS)$/;

const READ_LITERAL = /process\.env\.([A-Z][A-Z0-9_]*)/g;

const UNDECLARED_ON_PURPOSE = ["AIFY_SERVER_FALLBACK_URLS", "CLAUDE_MCP_FALLBACK_URLS"];

function carriersReadBy(fileName) {
  const source = readFileSync(join(STDIO, fileName), "utf8");
  const literals = new Set();
  for (const match of source.matchAll(READ_LITERAL)) {
    if (SELECTS_A_SERVICE.test(match[1])) literals.add(match[1]);
  }
  // Follow the called resolver, then check that it actually reads the registry's endpoint list.
  const helper = readFileSync(join(STDIO, "service-env-names.mjs"), "utf8");
  const readsList = /\bcommsBridgeEndpoint\(/.test(source)
    && /return ENDPOINT_ENV_NAMES\.map\(\s*(\w+)\s*=>\s*env\[\1\]\s*\)/.test(helper);
  return { literals, throughList: readsList ? [...ENDPOINT_ENV_NAMES] : [] };
}

function allCarriers() {
  const names = new Set();
  for (const file of RESOLVERS) {
    const { literals, throughList } = carriersReadBy(file);
    for (const name of [...literals, ...throughList]) names.add(name);
  }
  return [...names].sort();
}

test("the scanner finds carriers that are really there", () => {
  // Positive control. Every assertion below is about a DIFFERENCE between two sets, and an empty
  // scan would make that difference look decided when nothing was measured.
  const { literals: found } = carriersReadBy("claude-channel.js");
  for (const name of UNDECLARED_ON_PURPOSE) {
    assert.ok(found.has(name), `the scanner missed ${name}, which claude-channel.js reads literally`);
  }
});

test("the scanner can say absent", () => {
  // Negative control. A pattern that matched everything would satisfy the positive control too.
  const { literals: found } = carriersReadBy("claude-channel.js");
  for (const name of ["AIFY_HTTP_TIMEOUT_MS", "AIFY_AGENT_ID", "CLAUDE_MCP_API_KEY"]) {
    assert.ok(!found.has(name), `${name} does not select a service, but the scanner claimed it does`);
  }
});

for (const file of RESOLVERS) test(`${file} reads its primary pair through the shared list`, () => {
  const { literals, throughList } = carriersReadBy(file);
  assert.deepEqual(throughList, [...ENDPOINT_ENV_NAMES], `${file} no longer reads its primary endpoint through ENDPOINT_ENV_NAMES`);
  for (const name of ENDPOINT_ENV_NAMES) {
    assert.ok(!literals.has(name), `${file} reads ${name} literally; that duplicates the shared list`);
  }
});

test("every service-selecting carrier is either declared to the registry or listed as a known gap", () => {
  const carriers = allCarriers();
  const undeclared = carriers.filter((name) => !ENDPOINT_ENV_NAMES.includes(name));
  assert.deepEqual(
    undeclared.sort(),
    [...UNDECLARED_ON_PURPOSE].sort(),
    "a service-selecting env name is read by a resolver and not declared in ENDPOINT_ENV_NAMES, so " +
      "the wrapper cannot key-scope it and it will be INHERITED from whatever launched the runtime. " +
      "Declaring it binds the name to the service endpoint, which also overrides the operator's " +
      "documented fallback opt-in -- so this is a decision, not a repair. Read the header.",
  );
});

test("the declared pair is what the registry actually receives", () => {
  // The other half of the join, held against the entry the CLI actually writes rather than against a
  // second copy of the list or the spelling of its source. A registry entry built from a different
  // source would make every assertion above true and still point the fleet somewhere else.
  const dir = mkdtempSync(join(tmpdir(), "aify-carriers-"));
  try {
    const registry = join(dir, "services.json");
    const run = spawnSync(process.execPath, [join(STDIO, "register-service-cli.mjs"), registry, "http://127.0.0.2:1", "/b"], {
      encoding: "utf8", timeout: 30_000, env: sealedChildEnv({ HOME: dir, USERPROFILE: dir }),
    });
    assert.equal(run.status, 0, run.stderr);
    assert.deepEqual(
      JSON.parse(readFileSync(registry, "utf8")).services["aify-comms"].endpointEnv,
      [...ENDPOINT_ENV_NAMES],
      "the registry entry does not declare ENDPOINT_ENV_NAMES, so the bridge and the registry can now " +
        "disagree about which names carry the endpoint",
    );
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
});
