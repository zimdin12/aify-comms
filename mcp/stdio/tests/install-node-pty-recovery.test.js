import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../..");
const installer = fs.readFileSync(path.join(root, "install.sh"), "utf8");
const doctor = fs.readFileSync(path.join(root, "mcp/stdio/doctor.js"), "utf8");

test("installer rebuilds node-pty when its native module cannot load", () => {
  assert.match(installer, /require\(["']node-pty["']\)/);
  assert.match(installer, /npm rebuild node-pty/);
});

// npm 12 skips a dependency's install script, and refuses a dependency from Git, unless the install allows it. On Linux
// node-pty is compiled by its script, so a name missing here is a bridge without terminals.
test("npm 12 may run exactly the install scripts the lock names, and fetch from Git", () => {
  const read = (file) => fs.readFileSync(path.join(root, file), "utf8");
  const scripted = Object.entries(JSON.parse(read("mcp/stdio/package-lock.json")).packages)
    .filter(([, entry]) => entry.hasInstallScript)
    .map(([key, entry]) => ({ name: key.split("node_modules/").pop(), optional: entry.optional === true }));
  // The bridge leaves optional packages out (.npmrc); the aify-env that runs the install chain brings them.
  assert.match(read("mcp/stdio/.npmrc"), /^omit=optional$/m);
  assert.match(read("mcp/stdio/.npmrc"), /^allow-git=all$/m);
  assert.deepEqual(JSON.parse(read("mcp/stdio/package.json")).allowScripts,
    Object.fromEntries(scripted.filter((p) => !p.optional).map((p) => [p.name, true])));
  const chain = read("scripts/chain-handoff.sh");
  assert.match(chain, /install -g[^|]*--allow-git=all/);
  assert.deepEqual(chain.match(/--allow-scripts=(\S+)/)[1].split(",").sort(), scripted.map((p) => p.name).sort());
});

// `bridge-terminal` used to be asserted here, as a regex over doctor.js. It moved to
// `aify-env doctor` in v0.6, where lib/environment-checks.mjs answers it and both arms are tested by
// CALLING terminalCheck() -- available, and node-pty failing to load -- rather than by checking that
// a line was written. The installer half below stays: rebuilding node-pty is still aify-comms' job.

test("doctor compares bridge processes to the install marker timestamp", () => {
  assert.match(doctor, /statSync\(join\(AIFY_HOME, ["']\.aify-version["']\)\)\.mtimeMs/);
});
