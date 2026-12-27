// The suite runner leaves nothing in the system's temporary folder, also when it runs one named file.
//
// Two bugs this catches: a run whose folder survives, and one that says nothing when it could not remove it.

import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

import { sealedChildEnv } from "./_child-env.mjs";
import { removeOrName } from "./left-behind.mjs";

const BRIDGE = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
//: Makes a folder in the temporary folder and never removes it: run directly, it leaves one there.
const LEAVES_A_FOLDER = "tests/a-model-filled-empty-optional-is-left-out.test.js";

function scratch(t) {
  const dir = mkdtempSync(path.join(os.tmpdir(), "aify-suite-run-"));
  t.after(() => rmSync(dir, { recursive: true, force: true }));
  return dir;
}

const run = (temp, ...args) => spawnSync(process.execPath, args, {
  cwd: BRIDGE, encoding: "utf8", env: sealedChildEnv({ TMPDIR: temp, TEMP: temp, TMP: temp }),
});
const ours = (dir) => readdirSync(dir).filter((name) => name.startsWith("aify-"));

test("a named file runs in the run's own folder, and that folder is gone afterwards", (t) => {
  const direct = scratch(t);
  assert.equal(run(direct, LEAVES_A_FOLDER).status, 0);
  assert.notDeepEqual(ours(direct), [], "the control: without the runner this file leaves a folder");

  const temp = scratch(t);
  const result = run(temp, "tests/run-all.mjs", LEAVES_A_FOLDER);
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stderr, /all 1 suite\(s\) passed/);
  assert.deepEqual(ours(temp), []);
});

test("a name that is no test file of the suite is refused, not run as an empty suite", (t) => {
  const result = run(scratch(t), "tests/run-all.mjs", "tests/no-such-file.test.js");
  assert.equal(result.status, 2);
  assert.match(result.stderr, /not a test file of this suite.*no-such-file/);
});

test("what could not be removed is named", (t) => {
  const dir = path.join(scratch(t), "run");
  mkdirSync(path.join(dir, "aify-held"), { recursive: true });
  writeFileSync(path.join(dir, "aify-open.log"), "");
  assert.deepEqual(removeOrName(dir, { remove: () => { throw new Error("EBUSY"); } }), ["aify-held", "aify-open.log"]);
  assert.deepEqual(removeOrName(dir), []);
  assert.equal(existsSync(dir), false);
});
