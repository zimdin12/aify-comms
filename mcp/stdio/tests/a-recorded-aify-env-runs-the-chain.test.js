// With a stack record (aify-env's docs/STACK-INSTALL-v1.md), a plain install runs the recorded aify-env's install step
// with the recorded Node, and npm's global folder is never asked or written (aify-wrapper#39). Every host here is a
// throwaway home with its own PATH and a folder for the version manager; the scripts, the reader and both Nodes are real.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";

import { parseStackRecord } from "../../../scripts/stack-record.mjs";
import { sealedChildEnv } from "./_child-env.mjs";
import { MINIMUM_AIFY_ENV_VERSION } from "../tier-version-check.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO = path.join(HERE, "..", "..", "..");
const WINDOWS = process.platform === "win32";
const slashes = (p) => p.replace(/\\/g, "/");
const BASH = spawnSync("bash", ["-c", 'p="$(command -v bash)"; cygpath -w "$p" 2>/dev/null || echo "$p"'], { encoding: "utf8" }).stdout.trim();
const posix = (p) => (WINDOWS ? slashes(p).replace(/^([A-Za-z]):/, (_, drive) => `/${drive.toLowerCase()}`) : p);
const sha256 = (file) => createHash("sha256").update(fs.readFileSync(file)).digest("hex");
const homes = [];
after(() => { for (const home of homes) fs.rmSync(home, { recursive: true, force: true }); });

const COMMAND = "#!/bin/sh\necho 'the aify-env command itself was run' >&2\nexit 99\n";
//: The recorded install step: it logs which Node runs it, its arguments, its key variables and its stdin.
const STEP = `import fs from "node:fs";
const args = process.argv.slice(2);
const probe = args.length === 1 && args[0].startsWith("--supports-");
fs.appendFileSync(process.env.STEP_LOG, JSON.stringify({ node: process.execPath, args, stdin: probe ? "" : fs.readFileSync(0, "utf8"),
  keys: [process.env.AIFY_API_KEY, process.env.CLAUDE_MCP_API_KEY].filter(Boolean) }) + "\\n");
if (!probe && process.env.STEP_EXIT) console.error("another install is running");
process.exitCode = probe ? Number(process.env.PROBE_EXIT || 0) : Number(process.env.STEP_EXIT || 0);
`;

/** A host whose stack was installed: `edit` changes the record before it is written. */
function host({ edit = (record) => record, version = MINIMUM_AIFY_ENV_VERSION, linked = false, usualFolder = false } = {}) {
  const home = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), "recorded stack ")));
  homes.push(home);
  const data = usualFolder ? path.join(home, ...(WINDOWS ? ["AppData", "Local"] : [".local", "share"])) : path.join(home, "data");
  const root = path.join(data, "aify");
  const commandsDir = path.join(home, ".local", "bin");
  const nvm = path.join(home, "nvm", "v99");
  const nodeCopy = path.join(root, "node", "22.20.0", WINDOWS ? "node.exe" : "node");
  const pkg = linked ? path.join(home, "checkout") : path.join(root, "packages", "20261222T043000Z", "node_modules", "aify-env");
  const script = path.join(pkg, "bin", "aify-env.mjs");
  for (const dir of [commandsDir, nvm, path.dirname(nodeCopy), path.dirname(script), path.join(home, "repo", "scripts"), path.join(home, "repo", "mcp", "stdio")]) fs.mkdirSync(dir, { recursive: true });
  // A second Node, so which one ran is visible. A link where the disk allows it: the file is large.
  try { fs.linkSync(process.execPath, nodeCopy); } catch { fs.copyFileSync(process.execPath, nodeCopy); }
  fs.writeFileSync(script, "throw new Error('aify-env itself was run');\n");
  fs.writeFileSync(path.join(path.dirname(script), "aify-env-install.mjs"), STEP);
  fs.writeFileSync(path.join(pkg, "package.json"), JSON.stringify({ name: "aify-env", version }));
  const names = WINDOWS ? ["aify-env", "aify-env.cmd"] : ["aify-env"];
  for (const name of names) fs.writeFileSync(path.join(commandsDir, name), COMMAND, { mode: 0o755 });
  // The version manager's folder: the active Node, and an npm that records every call.
  const npmLog = path.join(home, "npm.log");
  fs.writeFileSync(path.join(nvm, "node"), `#!/bin/sh\nexec "${posix(process.execPath)}" "$@"\n`, { mode: 0o755 });
  fs.writeFileSync(path.join(nvm, "npm"), `#!/bin/sh\necho "npm $*" >> "${posix(npmLog)}"\n[ "$1" = root ] && echo "${slashes(nvm)}/node_modules"\n[ "$1" = prefix ] && echo "${slashes(nvm)}"\nexit 0\n`, { mode: 0o755 });
  for (const name of ["chain-handoff.sh", "stack-record.sh", "stack-record.mjs", "components.sh"]) fs.copyFileSync(path.join(REPO, "scripts", name), path.join(home, "repo", "scripts", name));
  fs.copyFileSync(path.join(HERE, "..", "tier-version-check.mjs"), path.join(home, "repo", "mcp", "stdio", "tier-version-check.mjs"));
  const keyLog = path.join(home, "key.log");
  fs.writeFileSync(path.join(home, "repo", "scripts", "api-key-for-install.sh"), `echo resolved >> "${posix(keyLog)}"; printf %s the-key\n`);
  const record = edit({
    version: 1,
    node: { version: "22.20.0", path: nodeCopy, sha256: "a".repeat(64) },
    npmPrefix: linked ? null : path.join(root, "packages", "20261222T043000Z"),
    commandsDir,
    paths: { sha256: "b".repeat(64) }, // Never compared here: an install that stopped halfway leaves it out of date.
    commands: { "aify-env": { package: "aify-env", type: "node", script, files: Object.fromEntries(names.map((name) => [name, sha256(path.join(commandsDir, name))])) } },
  });
  fs.writeFileSync(path.join(root, "stack.json"), typeof record === "string" ? record : JSON.stringify(record));
  return { home, data, root, commandsDir, nvm, nodeCopy, pkg, script, npmLog, keyLog, stepLog: path.join(home, "step.log") };
}

const lines = (file) => (fs.existsSync(file) ? fs.readFileSync(file, "utf8").trim().split("\n").filter(Boolean) : []);
function run(on, scriptName, args, { folders = [on.commandsDir, on.nvm], env = {} } = {}) {
  const out = spawnSync(BASH, [slashes(path.join(on.home, "repo", "scripts", scriptName)), ...args], {
    encoding: "utf8", input: "", timeout: 120_000, cwd: on.home,
    env: sealedChildEnv({
      PATH: [...folders.map(posix), "/usr/bin", "/bin"].join(":"), HOME: posix(on.home), USERPROFILE: on.home, LOCALAPPDATA: on.data, XDG_DATA_HOME: posix(on.data),
      AIFY_API_KEY: "inherited", CLAUDE_MCP_API_KEY: "inherited", STEP_LOG: on.stepLog,
      WITH_API_KEY: undefined, WITH_HOOK: undefined, ENV_ENDPOINT_GIVEN: undefined, TAKE_OVER: undefined, AIFY_INSTALL_APPROVE: undefined, ...env,
    }),
  });
  return { status: out.status, stdout: out.stdout, stderr: out.stderr, steps: lines(on.stepLog).map((line) => JSON.parse(line)), npm: lines(on.npmLog), keys: lines(on.keyLog) };
}
// A real path: Git Bash rewrites an invented one when it starts a native program.
const installerOf = (on) => slashes(path.join(on.home, "repo", "install.sh"));
const handoff = (on, options) => run(on, "chain-handoff.sh", ["claude", "http://comms.test:8800", installerOf(on)], options);

function refusedEarly(out, says) {
  assert.equal(out.status, 78, out.stderr);
  assert.match(out.stderr, says);
  assert.deepEqual([out.steps, out.npm, out.keys], [[], [], []], "a refusal ran the install step, npm or the key resolver");
}

test("the recorded install step runs with the recorded Node, the key on stdin, and npm is never asked", () => {
  const on = host();
  const out = handoff(on);
  assert.equal(out.status, 0, out.stderr);
  const [probe, step] = out.steps;
  assert.equal(out.steps.length, 2, JSON.stringify(out.steps));
  assert.deepEqual(probe.args, ["--supports-skills-handoff-v1"]);
  assert.deepEqual(step.args, ["--connect", "aify-comms=http://comms.test:8800", "--client", "claude", "--installer", `aify-comms=${installerOf(on)}`,
    "--no-prompt", "--secret-stdin", "aify-comms.credentialRef"]);
  for (const ran of out.steps) assert.equal(fs.realpathSync.native(ran.node).toLowerCase(), on.nodeCopy.toLowerCase(), "the Node on PATH ran it, not the recorded one");
  assert.deepEqual([step.stdin, step.keys, probe.keys], ["the-key", [], []]);
  assert.deepEqual(out.npm, [], "npm's global folder was asked or written");
});

test("a LOCALAPPDATA or XDG_DATA_HOME that is not an absolute path, or is not set, means the usual folder in the home", () => {
  for (const value of ["decoy", undefined, ""]) {
    const on = host({ usualFolder: true });
    // Beside the folder the script starts in: a relative value taken as it is would find this and refuse.
    fs.mkdirSync(path.join(on.home, "decoy", "aify"), { recursive: true });
    fs.writeFileSync(path.join(on.home, "decoy", "aify", "stack.json"), "{");
    const out = handoff(on, { env: { LOCALAPPDATA: value, XDG_DATA_HOME: value } });
    assert.equal(out.status, 0, `${value}: ${out.stderr}`);
    assert.deepEqual([out.steps.length, out.npm], [2, []], `${value}: the record in the usual folder was not used`);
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

test("--take-over-commands is passed on with a record and refused without one", () => {
  const on = host();
  const out = handoff(on, { env: { TAKE_OVER: "true" } });
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.steps[1].args.includes("--take-over-commands"));
  const changed = host();
  fs.appendFileSync(path.join(changed.commandsDir, "aify-env"), "# edited\n");
  const past = handoff(changed, { env: { TAKE_OVER: "true" } });
  assert.equal(past.steps.length, 2, `a changed command stopped it although the flag was given: ${past.stderr}`);
  assert.equal(past.status, 78, "the stub install left the changed file, so the check after it must still say so");
  assert.match(past.stderr, /one check failed: .* is not the aify-env command the install wrote/);
  const bare = host();
  fs.rmSync(path.join(bare.root, "stack.json"));
  const refused = handoff(bare, { env: { TAKE_OVER: "true" } });
  assert.equal(refused.status, 64, refused.stderr);
  assert.deepEqual([refused.steps, refused.npm, refused.keys], [[], [], []]);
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
  assert.equal(missing.steps.length, 2, "the install itself must have run");
  assert.match(missing.stderr, /Everything is installed and connected\.[\s\S]*aify-env is not on PATH[\s\S]*Add .*\.local.bin to PATH/);

  const other = host();
  const folder = path.join(other.home, "elsewhere");
  fs.mkdirSync(folder);
  fs.writeFileSync(path.join(folder, "aify-env"), COMMAND, { mode: 0o755 });
  const first = handoff(other, { folders: [folder, other.commandsDir, other.nvm] });
  assert.equal(first.status, 79);
  assert.equal(first.steps.length, 2);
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

test("a changed command, a missing file, and an aify-env that is too old are each refused before anything runs", () => {
  const changed = host();
  fs.appendFileSync(path.join(changed.commandsDir, "aify-env"), "# edited\n");
  refusedEarly(handoff(changed), /is not the aify-env command the install wrote[\s\S]*--take-over-commands/);
  for (const [missing, says] of [["nodeCopy", /recorded Node is missing/], ["script", /recorded aify-env is missing/]]) {
    const on = host();
    fs.rmSync(on[missing]);
    refusedEarly(handoff(on), says);
  }
  const stepless = host();
  fs.rmSync(path.join(path.dirname(stepless.script), "aify-env-install.mjs"));
  refusedEarly(handoff(stepless), /install step is missing/);
  refusedEarly(handoff(host({ version: "0.9.4" })), /is 0\.9\.4, and aify-comms needs [\s\S]*\.\/install\.sh/);
  refusedEarly(handoff(host({ version: "" })), /of an unknown version/);
  refusedEarly(handoff(host({ version: "0.9.4", linked: true })), /linked checkout: update .*checkout \(git pull\)/);
  assert.equal(handoff(host({ linked: true })).status, 0, "CONTROL: a linked checkout that is new enough is used");
  const unable = handoff(host(), { env: { PROBE_EXIT: "78" } });
  assert.equal(unable.status, 78);
  assert.match(unable.stderr, /does not support skills handoff v1/);
  assert.deepEqual([unable.steps.length, unable.npm, unable.keys], [1, [], []]);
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
