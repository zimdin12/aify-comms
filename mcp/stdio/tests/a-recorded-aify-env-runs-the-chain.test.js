// With a stack record (aify-env's docs/STACK-INSTALL-v1.md), a plain install runs the recorded aify-env's install step
// with the recorded Node, and no package is brought (aify-wrapper#39). Without a record, or with an aify-env that cannot
// run the install: the-installer-brings-its-own-aify-env.test.js.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";

import { parseStackRecord } from "../../../scripts/stack-record.mjs";
import { sealedChildEnv } from "./_child-env.mjs";
import { BASH, COMMAND, REPO, handoff, host, installerOf, removeHosts, run, slashes } from "./_stack-host.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
after(removeHosts);

function refusedEarly(out, says) {
  assert.equal(out.status, 78, out.stderr);
  assert.match(out.stderr, says);
  assert.deepEqual([out.steps, out.npm, out.keys], [[], [], []], "a refusal ran the install step, npm or the key resolver");
}

test("the recorded install step runs with the recorded Node, the key on stdin, and nothing is brought", () => {
  const on = host();
  const out = handoff(on);
  assert.equal(out.status, 0, out.stderr);
  const [step] = out.installs;
  assert.equal(out.installs.length, 1, "the chain is entered once");
  assert.deepEqual(out.questions.map((question) => question.args[0]), ["--supports-stack-install-v1", "--supports-skills-handoff-v1"]);
  assert.deepEqual(step.args, ["--connect", "aify-comms=http://comms.test:8800", "--client", "claude", "--installer", `aify-comms=${installerOf(on)}`,
    "--no-prompt", "--secret-stdin", "aify-comms.credentialRef"]);
  for (const ran of out.steps) assert.equal(fs.realpathSync.native(ran.node).toLowerCase(), on.nodeCopy.toLowerCase(), "the Node on PATH ran it, not the recorded one");
  assert.deepEqual([step.stdin, ...out.steps.map((ran) => ran.keys)], ["the-key", [], [], []]);
  assert.deepEqual([out.npm, out.temp], [[], []], "an aify-env was brought although the recorded one can do it");
});

test("a LOCALAPPDATA or XDG_DATA_HOME that is not an absolute path, or is not set, means the usual folder in the home", () => {
  for (const value of ["decoy", undefined, ""]) {
    const on = host({ usualFolder: true });
    // Beside the folder the script starts in: a relative value taken as it is would find this and refuse.
    fs.mkdirSync(path.join(on.home, "decoy", "aify"), { recursive: true });
    fs.writeFileSync(path.join(on.home, "decoy", "aify", "stack.json"), "{");
    const out = handoff(on, { env: { LOCALAPPDATA: value, XDG_DATA_HOME: value } });
    assert.equal(out.status, 0, `${value}: ${out.stderr}`);
    assert.deepEqual([out.installs.length, out.npm], [1, []], `${value}: the record in the usual folder was not used`);
  }
});

test("the install step's own failure is the answer", () => {
  // PATH is wrong here too, so a check that ran anyway would answer 78 and hide the real failure.
  const on = host();
  const out = handoff(on, { folders: [on.nvm], env: { STEP_EXIT: "70" } });
  assert.equal(out.status, 70, out.stderr);
  assert.match(out.stderr, /another install is running/, "its own words must reach the user");
  assert.doesNotMatch(out.stderr, /one check failed|One step is left/);
  // The step already said that only PATH is left: its 79 is passed on, and nothing is said twice.
  const same = host();
  const onlyPath = handoff(same, { folders: [same.nvm], env: { STEP_EXIT: "79" } });
  assert.equal(onlyPath.status, 79, onlyPath.stderr);
  assert.doesNotMatch(onlyPath.stderr, /One step is left/);
});

test("--take-over-commands gets past a command file that was changed, and is passed on", () => {
  const on = host();
  fs.appendFileSync(path.join(on.commandsDir, "aify-env"), "# edited\n");
  const out = handoff(on, { env: { TAKE_OVER: "true" } });
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.installs[0].args.includes("--take-over-commands"));
  const left = host();
  fs.appendFileSync(path.join(left.commandsDir, "aify-env"), "# edited\n");
  const still = handoff(left, { env: { TAKE_OVER: "true", STEP_WRITES: "" } });
  assert.equal(still.status, 78, "an install that left the changed file must not end well");
  assert.match(still.stderr, /one check failed: .* is not the aify-env command the install wrote[\s\S]*Rerun this with --take-over-commands/);
});

test("the installer passes --take-over-commands to the handoff, and only for a plain install", () => {
  const install = fs.readFileSync(path.join(REPO, "install.sh"), "utf8");
  assert.match(install, /TAKE_OVER="\$TAKE_OVER" bash "\$SCRIPT_DIR\/scripts\/chain-handoff\.sh"/);
  const out = spawnSync(BASH, [slashes(path.join(REPO, "install.sh")), "--client", "claude", "--standalone", "--take-over-commands"], { encoding: "utf8", input: "", env: sealedChildEnv() });
  assert.equal(out.status, 64, out.stderr);
  assert.match(out.stderr, /--take-over-commands is only for a plain install/);
});

test("an install that ends while PATH finds no recorded aify-env, or another one first, ends with 79 and names the step", () => {
  const nowhere = host();
  const missing = handoff(nowhere, { folders: [nowhere.nvm] });
  assert.equal(missing.status, 79);
  assert.equal(missing.installs.length, 1, "the install itself must have run");
  assert.match(missing.stderr, /Everything is installed and connected\.[\s\S]*aify-env is not on PATH[\s\S]*Add .*\.local.bin to PATH/);

  const other = host();
  const folder = path.join(other.home, "elsewhere");
  fs.mkdirSync(folder);
  fs.writeFileSync(path.join(folder, "aify-env"), COMMAND, { mode: 0o755 });
  const first = handoff(other, { folders: [folder, other.commandsDir, other.nvm] });
  assert.equal(first.status, 79);
  assert.equal(first.installs.length, 1);
  assert.ok(first.stderr.includes(path.join(folder, "aify-env")) && first.stderr.includes(path.join(other.commandsDir, "aify-env")), first.stderr);
  assert.match(first.stderr, /Put .*\.local.bin before .*elsewhere on PATH/);

  const npms = host();
  fs.writeFileSync(path.join(npms.nvm, "aify-env"), COMMAND, { mode: 0o755 });
  fs.mkdirSync(path.join(npms.nvm, "node_modules", "aify-env"), { recursive: true });
  const old = handoff(npms, { folders: [npms.nvm, npms.commandsDir] });
  assert.equal(old.status, 79);
  for (const out of [missing, first, old]) assert.doesNotMatch(out.stderr, /fail/i, "a finished install must not be called failed");
  assert.match(old.stderr, /npm uninstall -g aify-env aify-wrapper/);
  assert.deepEqual(old.npm, [], "the step is printed, never run");
});

test("a record that cannot be used is refused by name before anything runs, never read as no record", () => {
  refusedEarly(handoff(host({ edit: () => "{" })), /cannot be used: it is not JSON[\s\S]*Run `\.\/install\.sh` in a current clone of aify-env/);
  refusedEarly(handoff(host({ edit: (record) => ({ ...record, version: 2 }) })), /its version is 2/);
  refusedEarly(handoff(host({ edit: (record) => ({ ...record, extra: 1 }) })), /unknown key, extra/);
  refusedEarly(handoff(host({ edit: (record) => ({ ...record, commands: { other: { ...record.commands["aify-env"], files: Object.fromEntries(Object.entries(record.commands["aify-env"].files).map(([name, hash]) => [name.replace("aify-env", "other"), hash])) } } }) })), /names no aify-env/);
  const folder = host();
  fs.rmSync(path.join(folder.root, "stack.json"));
  fs.mkdirSync(path.join(folder.root, "stack.json"));
  refusedEarly(handoff(folder), /could not be read[\s\S]*Run `\.\/install\.sh` in a current clone of aify-env/);
});

test("a changed command file is refused before anything runs, and so is a linked checkout that cannot run the install", () => {
  const changed = host();
  fs.appendFileSync(path.join(changed.commandsDir, "aify-env"), "# edited\n");
  refusedEarly(handoff(changed), /is not the aify-env command the install wrote[\s\S]*Rerun this with --take-over-commands/);
  refusedEarly(handoff(host({ version: "0.9.4", linked: true })), /is 0\.9\.4, and aify-comms needs [\s\S]*linked checkout: update .*checkout \(git pull\) and run its \.\/install\.sh/);
  const nodeless = host({ linked: true });
  fs.rmSync(nodeless.nodeCopy);
  refusedEarly(handoff(nodeless), /its Node does not run[\s\S]*linked checkout: update .*checkout/);
  const unable = handoff(host({ linked: true }), { env: { CANNOT: "--supports-skills-handoff-v1" } });
  assert.equal(unable.status, 78);
  assert.match(unable.stderr, /does not support skills handoff v1[\s\S]*linked checkout: update/);
  assert.deepEqual([unable.installs, unable.npm, unable.keys], [[], [], []]);
  assert.equal(handoff(host({ linked: true })).status, 0, "CONTROL: a linked checkout that can do it is used");
});

test("the component report reads the version of the aify-env that runs", () => {
  const row = (out) => out.stdout.split("\n").find((line) => line.startsWith("aify-env\t"))?.split("\t").slice(1, 3);
  const on = host({ version: "7.7.7" });
  const global = path.join(on.nvm, "node_modules", "aify-env");
  fs.mkdirSync(global, { recursive: true });
  fs.writeFileSync(path.join(global, "package.json"), '{\n  "version": "1.1.1"\n}\n');
  assert.deepEqual(row(run(on, "components.sh", [])), ["installed", "7.7.7"]);
  fs.writeFileSync(path.join(on.nvm, "aify-env"), COMMAND, { mode: 0o755 });
  assert.deepEqual(row(run(on, "components.sh", [], { folders: [on.nvm, on.commandsDir] })), ["installed", "1.1.1"], "npm's own runs first here");
});

test("a command name outside lowercase letters, digits and hyphens is refused, and so is a hash that is not text", () => {
  const command = { package: "p", type: "node", script: "/s/bin/x.mjs" };
  const verdict = (name, hash = "a".repeat(64)) => parseStackRecord(JSON.stringify({ version: 1, node: { version: "22.20.0", path: "/n", sha256: hash },
    npmPrefix: null, commandsDir: "/c", paths: { sha256: "b".repeat(64) }, commands: { [name]: { ...command, files: { [name]: "c".repeat(64) } } } }), "linux").problem ?? "read";
  for (const name of ["aify-env", "x2"]) assert.equal(verdict(name), "read", `CONTROL: ${name}`);
  for (const name of ["Aify-Env", "aify.env", "aify_env", "-env", "aify env"]) assert.match(verdict(name), /is not a command name/);
  assert.match(verdict("aify-env", ["a".repeat(64)]), /node\.sha256 is not a SHA-256/);
});

test("every example record the pinned aify-env ships gets its verdict", () => {
  const examples = JSON.parse(fs.readFileSync(path.join(HERE, "..", "node_modules", "aify-env", "docs", "stack-install-v1-examples.json"), "utf8"));
  const verdicts = new Set();
  for (const { name, platform, verdict, text } of examples) {
    const { record, problem } = parseStackRecord(text, platform === "win32" ? "win32" : "linux");
    assert.equal(record ? "read" : "refused", verdict, `${name}: ${problem || "was read"}`);
    assert.ok(record || problem, `${name}: refused without a reason`);
    verdicts.add(verdict);
  }
  assert.deepEqual([...verdicts].sort(), ["read", "refused"], "CONTROL: the examples hold both verdicts");
});
