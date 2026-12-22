// On Windows, Node's fs.cpSync with `recursive` breaks when a path has a letter outside ASCII (seen on 22.20.0 and
// 22.23.4): a copy into such a folder returns normally and writes to a garbled name, and a copy out of one crashes the
// process with no message, so no catch runs. A managed Codex home is copied between two folders under the
// user's home, so for a user with such a name the agent's bridge itself would end. copy-tree.mjs copies instead.
import assert from "node:assert/strict";
import { execFileSync, spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, test } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

import { copyTree } from "../copy-tree.mjs";
import { sealedChildEnv } from "./_child-env.mjs";

const STDIO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..");
const REPO = path.join(STDIO, "..", "..");
const root = fs.mkdtempSync(path.join(os.tmpdir(), "copy-names-"));
after(() => fs.rmSync(root, { recursive: true, force: true }));

// In a child: the failure is the process ending, which no assertion in it could report.
const prepare = (home, times = 1) => spawnSync(process.execPath, ["--input-type=module", "-e",
  `const { prepareManagedCodexHome } = await import(${JSON.stringify(pathToFileURL(path.join(STDIO, "runtimes.js")).href)});
   let made; for (let i = 0; i < ${times}; i += 1) made = prepareManagedCodexHome({ workspace: "/w" });
   console.log(JSON.stringify(made));`],
  { encoding: "utf8", timeout: 60_000, env: sealedChildEnv({ HOME: home, USERPROFILE: home, CODEX_HOME: undefined }) });

for (const name of ["user", "õlu stäck", "проба ящик"]) {
  test(`a managed Codex home gets the user's skills under a home named ${name}`, () => {
    const home = path.join(root, name);
    const skill = path.join(home, ".codex", "skills", "aify-comms");
    fs.mkdirSync(path.join(skill, "references"), { recursive: true });
    fs.writeFileSync(path.join(skill, "SKILL.md"), "the user's own copy");
    fs.writeFileSync(path.join(skill, "references", "deep.md"), "deep");
    const run = prepare(home);
    assert.equal(run.status, 0, `the process ended with ${run.status}: ${run.stderr}`);
    const managed = JSON.parse(run.stdout);
    assert.ok(managed.startsWith(home), managed);
    assert.equal(fs.readFileSync(path.join(managed, "skills", "aify-comms", "SKILL.md"), "utf8"), "the user's own copy");
    assert.equal(fs.readFileSync(path.join(managed, "skills", "aify-comms", "references", "deep.md"), "utf8"), "deep");
    assert.ok(fs.existsSync(path.join(managed, "skills", "aify-comms-debug", "SKILL.md")), "the bundled skill fills the gap");
  });
}

test("nothing was written beside the homes under a garbled name", () => {
  assert.deepEqual(fs.readdirSync(root).sort(), ["user", "õlu stäck", "проба ящик"].sort());
});

test("a dead link costs only itself, is named once, and does not cost the user their own copy of the skill", () => {
  const home = path.join(root, "links");
  const skill = path.join(home, ".codex", "skills", "aify-comms");
  const elsewhere = path.join(home, "elsewhere");
  for (const folder of [skill, elsewhere]) fs.mkdirSync(folder, { recursive: true });
  fs.writeFileSync(path.join(skill, "SKILL.md"), "the user's own copy");
  fs.writeFileSync(path.join(elsewhere, "live.md"), "live");
  // Junctions, which Windows allows without a privilege; elsewhere the type is ignored. The dead one sorts first.
  fs.symlinkSync(path.join(home, "moved-away"), path.join(skill, "a-dead"), "junction");
  fs.symlinkSync(elsewhere, path.join(skill, "b-live"), "junction");
  const run = prepare(home, 2);
  assert.equal(run.status, 0, run.stderr);
  const copied = path.join(home, ".local", "state", "aify-comms", "managed-codex-home", "skills", "aify-comms");
  assert.deepEqual(fs.readdirSync(copied).sort(), ["SKILL.md", "b-live"]);
  assert.equal(fs.readFileSync(path.join(copied, "SKILL.md"), "utf8"), "the user's own copy");
  assert.equal(fs.readFileSync(path.join(copied, "b-live", "live.md"), "utf8"), "live");
  assert.equal(run.stderr.split(path.join(skill, "a-dead")).length - 1, 1, `named once in two runs: ${run.stderr}`);
});

test("copyTree throws when it cannot copy, so its caller can say so", () => {
  assert.throws(() => copyTree(path.join(root, "absent"), path.join(root, "user", "x")), { code: "ENOENT" });
});

test("no product file or tool copies a folder with cpSync", () => {
  const files = execFileSync("git", ["ls-files", "mcp/stdio", "scripts"], { cwd: REPO, encoding: "utf8" }).split("\n")
    .filter((file) => /\.(?:c|m)?js$/.test(file));
  const uses = files.filter((file) => /\bcpSync\s*\(/.test(fs.readFileSync(path.join(REPO, file), "utf8")));
  assert.ok(uses.some((file) => file.includes("/tests/")), "CONTROL: the search must find the uses the tests have");
  assert.deepEqual(uses.filter((file) => !file.includes("/tests/")), []);
});
