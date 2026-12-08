// Every environment variable a launcher EXPORTS has a reader in this repo.
//
// The templates live in the aify-wrapper package now, pinned to a sha. One source of truth for the
// launcher text is the point -- and it also means a rename over there arrives as a version bump nobody
// reads line by line. An exported name nothing reads is config that silently stopped arriving: the
// reader falls back to its default, the agent starts, and nothing is red. Same one-end-asserted shape
// as the endpoint-reader drift and the two installers baking different meanings into one marker.
//
// READERS ARE NOT ALL IN THE BRIDGE, and a first version of this test asserted they were. It reported
// three defects that were not defects: AIFY_EXPLICIT_SESSION_HANDLE is read in mcp/stdio/adapters/,
// which the scan did not descend into; AIFY_HERMES_GATEWAY_TOKEN is reached through the
// `*_TOKEN_ENV` indirection, which no `process.env.NAME` pattern can see; and AIFY_HERMES_PLUGIN is
// read by the hermes plugin, which is Python. So this looks for the NAME anywhere a reader could live,
// which is weaker per-name and the strongest claim the evidence supports.
//
// Direction matters. EXPORT -> READER only. The reverse is not a defect: ~85 AIFY_* names are read
// that no launcher sets, because the environment bridge supplies them when it spawns a managed worker
// or they are operator tuning knobs with defaults.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const BRIDGE = path.resolve(HERE, "..");
const REPO = path.resolve(BRIDGE, "..", "..");
const TEMPLATES = path.join(BRIDGE, "node_modules", "aify-wrapper", "wrappers");

// Scan assignment words on `export` lines, including a tuple exported on one line. This is
// deliberately a scan of the literal assignment form, not a shell parser.
const EXPORT_LINE = /^[ \t]*export[ \t]+([^\r\n]*)/gm;
const ASSIGNMENT = /(?:^|[ \t])([A-Z_][A-Z0-9_]*)=(?:"(?:\\.|[^"\\])*"|'[^']*'|[^ \t"']*)/g;
const INPUT_BOUNDARY = path.join(TEMPLATES, "..", "bin", "aify-input-boundary.sh");

// Where a reader can live. install.sh and the templates are excluded deliberately: they WRITE these
// names, so counting them would make every assertion below pass by finding the producer.
//
// AND THE WRAPPER PACKAGE'S OWN HELPERS, which are readers and not templates: `bin/aify-herdr-state.sh`
// reads AIFY_HERDR_AGENT and AIFY_HERDR_LAUNCH, which the launchers export for exactly that script.
// Their roots are named below node_modules, so the skip set does not prune them; `.sh` is a reader
// extension because that script is one.
const WRAPPER_PACKAGE = "mcp/stdio/node_modules/aify-wrapper";
const READER_ROOTS = ["mcp/stdio", "integrations", "service", `${WRAPPER_PACKAGE}/bin`, `${WRAPPER_PACKAGE}/lib`];
const READER_EXT = [".js", ".mjs", ".py", ".sh"];
const SKIP_DIRS = new Set(["node_modules", "tests", "fixtures", "__pycache__", ".git", "new_dashboard"]);

export function exportedNames(dir = TEMPLATES) {
  const files = fs.readdirSync(dir).filter(name => name.endsWith(".sh.in")).map(name => path.join(dir, name));
  if (dir === TEMPLATES) files.push(INPUT_BOUNDARY);
  const found = new Set();
  for (const file of files) {
    const text = fs.readFileSync(file, "utf8");
    for (const [, words] of text.matchAll(EXPORT_LINE)) {
      for (const [, name] of words.matchAll(ASSIGNMENT)) {
        if (name.startsWith("AIFY_")) found.add(name);
      }
    }
  }
  return found;
}

function readerText() {
  let all = "";
  const walk = (dir) => {
    let entries;
    try {
      entries = fs.readdirSync(dir, { withFileTypes: true });
    } catch {
      return;
    }
    for (const entry of entries) {
      if (entry.isDirectory()) {
        if (!SKIP_DIRS.has(entry.name)) walk(path.join(dir, entry.name));
      } else if (READER_EXT.some((e) => entry.name.endsWith(e))) {
        const file = path.join(dir, entry.name);
        // The shared boundary writes and clears the tuple. Neither operation is a consumer.
        if (file !== INPUT_BOUNDARY) all += fs.readFileSync(file, "utf8");
      }
    }
  };
  for (const root of READER_ROOTS) walk(path.join(REPO, root));
  return all;
}

test("both scans find what is known to be there, or every result below is vacuous", () => {
  if (!fs.existsSync(TEMPLATES)) {
    // A checkout that has not run `npm install` cannot answer this, and must not report a pass.
    assert.fail("aify-wrapper package not installed — run 'npm install' in mcp/stdio");
  }
  const exports = exportedNames();
  assert.ok(exports.size >= 4, `implausibly few exported names: ${[...exports]}`);
  const tuple = ["AIFY_LAUNCH_SERVICE", "AIFY_LAUNCH_ENDPOINT", "AIFY_LAUNCH_MCP_TRANSPORT"];
  for (const name of tuple) assert.ok(exports.has(name), `${name} is missing from the export scan`);
  assert.equal(exports.has("AIFY_NOT_A_REAL_NAME"), false, "the export scan must be able to say no");

  const text = readerText();
  assert.ok(text.length > 100_000, `implausibly little reader source scanned: ${text.length} bytes`);
  for (const name of tuple) assert.ok(text.includes(name), `the reader scan missed ${name}`);
  assert.ok(text.includes("pane report-agent"), "the wrapper package's own state script is missing from the scan");
  assert.equal(text.includes("AIFY_NOT_A_REAL_NAME"), false, "the reader scan must be able to say no");
});

test("every name a launcher exports has a reader", () => {
  const text = readerText();
  const orphans = [...exportedNames()].filter((name) => !text.includes(name)).sort();
  assert.deepEqual(orphans, [], (
    `these are exported into the runtime's environment and read by nothing: ${orphans}. `
    + "Either a reader stopped reading one, or the template renamed it — both look identical from "
    + "outside, because the reader falls back to its default and the agent starts."
  ));
});

test("the orphan check can actually find one, against input it is given", () => {
  // Watched to fail rather than assumed. A synthetic template dir, so nothing shared is mutated --
  // rendering happens from the real one while suites run, and swapping a file under it is the race
  // this project keeps almost causing.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "aify-exports-"));
  fs.writeFileSync(path.join(dir, "probe-aify.sh.in"), [
    "#!/bin/bash",
    'export AIFY_READ_BY_SOMETHING="value AIFY_NOT_A_NAME=1" AIFY_SECOND_WORD=1',
    "  export AIFY_DEFINITELY_NOBODY_READS_THIS=1",
    "AIFY_A_SHELL_LOCAL=1",
  ].join(String.fromCharCode(10)));

  const names = exportedNames(dir);
  assert.ok(names.has("AIFY_READ_BY_SOMETHING"), "an unindented export must be found");
  assert.ok(names.has("AIFY_SECOND_WORD"), "the second assignment in a tuple must be found");
  assert.equal(names.has("AIFY_NOT_A_NAME"), false, "assignment text inside a quoted value is not a name");
  assert.ok(names.has("AIFY_DEFINITELY_NOBODY_READS_THIS"), "an indented export must be found too");
  assert.equal(names.has("AIFY_A_SHELL_LOCAL"), false,
    "a plain assignment never reaches the runtime's environment, so it is not this test's business");

  const pretendReaders = "const x = process.env.AIFY_READ_BY_SOMETHING ?? process.env.AIFY_SECOND_WORD;";
  const orphans = [...names].filter((n) => !pretendReaders.includes(n)).sort();
  assert.deepEqual(orphans, ["AIFY_DEFINITELY_NOBODY_READS_THIS"],
    "the orphan path must report exactly the name with no reader");
});
