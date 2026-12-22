// Without a stack record, or with a recorded aify-env that cannot run the install, a plain install brings the aify-env
// aify-comms is pinned to into a temporary folder, runs that copy's install step and deletes the folder
// (aify-wrapper#39). npm's global folder is never written. A linked checkout is never replaced.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { after, test } from "node:test";

import { COMMAND, WINDOWS, handoff, host, installerOf, removeHosts, slashes } from "./_stack-host.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PINNED = JSON.parse(fs.readFileSync(path.join(HERE, "..", "package.json"), "utf8")).dependencies["aify-env"];
const same = (a, b) => assert.equal(fs.realpathSync.native(a).toLowerCase(), fs.realpathSync.native(b).toLowerCase());
const inside = (folder, file) => !path.relative(folder, file).startsWith("..") && !path.isAbsolute(path.relative(folder, file));
after(removeHosts);

/** The one install went to a folder of its own under the temporary folder, which is gone, and ran from there. */
function broughtOnce(on, out, source = PINNED) {
  assert.equal(out.npm.length, 1, JSON.stringify(out.npm));
  const [{ args, keys }] = out.npm;
  assert.deepEqual([args.slice(0, 2), args.at(-1), keys], [["install", "-g"], source, []]);
  const prefix = args[args.indexOf("--prefix") + 1];
  assert.ok(args.includes("--prefix") && inside(on.temp, prefix), `npm was told to write to ${prefix}`);
  assert.equal(out.installs.length, 1, out.stderr);
  assert.ok(out.steps.every((step) => inside(prefix, step.from)), "an install step outside the temporary folder ran");
  assert.deepEqual(out.temp, [], "the temporary folder was left behind");
}

test("a host without a record gets the pinned aify-env through a temporary folder, run by the Node on PATH", () => {
  const on = host({ recorded: false });
  const out = handoff(on);
  assert.equal(out.status, 0, out.stderr);
  broughtOnce(on, out);
  same(out.npm[0].node, process.execPath);
  same(out.installs[0].node, process.execPath);
  assert.ok(out.npm[0].args.includes("--install-links"), "npm links a folder it is given unless it is told to copy it");
  assert.ok(out.npm[0].args.includes("--omit=optional"), "the temporary copy would build what the real folder builds again");
  assert.deepEqual(out.questions.map((step) => step.args[0]), ["--supports-stack-install-v1", "--supports-skills-handoff-v1"]);
  assert.deepEqual(out.installs[0].args, ["--connect", "aify-comms=http://comms.test:8800", "--client", "claude", "--installer", `aify-comms=${installerOf(on)}`,
    "--no-prompt", "--secret-stdin", "aify-comms.credentialRef"]);
  assert.deepEqual([out.installs[0].stdin, ...out.steps.map((step) => step.keys)], ["the-key", [], [], []]);
  const again = handoff(on);
  assert.match(again.stderr, /The recorded aify-env cannot run this install: its Node does not run/, "the record it left is read next time; this stand-in put no Node there");
});

test("AIFY_INSTALL_ENV_SOURCE overrides the pinned source, and the source is named before npm runs", () => {
  const on = host({ recorded: false });
  const source = slashes(path.join(on.home, "env source"));
  const out = handoff(on, { env: { AIFY_INSTALL_ENV_SOURCE: source } });
  assert.equal(out.status, 0, out.stderr);
  broughtOnce(on, out, source);
  assert.ok(out.stderr.includes(`Bringing aify-env (${source}) into a temporary folder`), out.stderr);
});

test("--take-over-commands is passed on to a brought aify-env too", () => {
  const out = handoff(host({ recorded: false }), { env: { TAKE_OVER: "true" } });
  assert.equal(out.status, 0, out.stderr);
  assert.ok(out.installs[0].args.includes("--take-over-commands"));
});

test("a recorded aify-env that is too old, lacks an ability or misses a file is replaced, with the recorded Node and its npm", () => {
  const cases = [
    ["too old", host({ version: "0.9.4" }), /is 0\.9\.4, and aify-comms needs/],
    ["an unknown version", host({ version: "" }), /of an unknown version/],
    ["no script", host(), /aify-env\.mjs is missing/, (on) => fs.rmSync(on.script)],
    ["no install step", host(), /aify-env-install\.mjs is missing/, (on) => fs.rmSync(path.join(path.dirname(on.script), "aify-env-install.mjs"))],
    ["an ability is missing", host(), /does not support skills handoff v1/, (on) => {
      const step = path.join(path.dirname(on.script), "aify-env-install.mjs");
      fs.writeFileSync(step, `if (process.argv[2] === "--supports-skills-handoff-v1") process.exit(78);\n${fs.readFileSync(step, "utf8")}`.replace(/^(.*)\n((?:import .*\n)+)/, "$2$1\n"));
    }],
  ];
  for (const [what, on, says, change] of cases) {
    change?.(on);
    const out = handoff(on);
    assert.equal(out.status, 0, `${what}: ${out.stderr}`);
    assert.match(out.stderr, says, what);
    out.steps = out.steps.filter((step) => !inside(on.root, step.from));
    broughtOnce(on, out);
    for (const ran of [out.npm[0], ...out.installs]) same(ran.node, on.nodeCopy);
    same(out.npm[0].first, path.dirname(on.nodeCopy)); // A package's own install script finds the same Node.
  }
});

test("the Node on PATH brings it only when the recorded copy does not work", () => {
  const gone = host();
  fs.rmSync(gone.nodeCopy);
  const broken = host();
  fs.rmSync(broken.nodeCopy);
  fs.writeFileSync(broken.nodeCopy, "not a program", { mode: 0o755 });
  for (const on of [gone, broken]) {
    const out = handoff(on);
    assert.equal(out.status, 0, out.stderr);
    assert.match(out.stderr, /its Node does not run/);
    broughtOnce(on, out);
    same(out.installs[0].node, process.execPath);
  }
  const noNpm = host({ version: "0.9.4", npm: false });
  const out = handoff(noNpm);
  assert.equal(out.status, 0, out.stderr);
  broughtOnce(noNpm, out);
});

test("a brought aify-env that cannot run this install is not run, and no key is resolved", () => {
  for (const [env, says] of [[{ CANNOT: "--supports-stack-install-v1" }, /stack install v1/], [{ CANNOT: "--supports-skills-handoff-v1" }, /skills handoff v1/], [{ BRINGS: "0.9.4" }, /is 0\.9\.4/]]) {
    const out = handoff(host({ recorded: false }), { env });
    assert.equal(out.status, 78, out.stderr);
    assert.match(out.stderr, says);
    assert.ok(out.stderr.includes(`The aify-env from ${PINNED} cannot run this install`), out.stderr);
    assert.deepEqual([out.installs, out.keys, out.temp], [[], [], []]);
  }
});

test("with no node on PATH it says so, also when the stack has its own", () => {
  for (const on of [host(), host({ recorded: false })]) {
    fs.rmSync(path.join(on.nvm, "node"));
    const out = handoff(on);
    assert.equal(out.status, 78, out.stderr);
    assert.match(out.stderr, /^No node was found on PATH[\s\S]*nothing was installed/);
    assert.deepEqual([out.steps, out.npm, out.keys], [[], [], []]);
  }
});

test("npm's failure stops the install and leaves nothing behind", () => {
  const out = handoff(host({ recorded: false }), { env: { NPM_EXIT: "1" } });
  assert.equal(out.status, 78);
  assert.match(out.stderr, /npm error code E404[\s\S]*could not be brought from .*; nothing was installed/);
  assert.deepEqual([out.steps, out.keys, out.temp], [[], [], []]);
});

test("the install step's failure is the answer, and the temporary folder is still deleted", () => {
  const out = handoff(host({ recorded: false }), { env: { STEP_EXIT: "70" } });
  assert.deepEqual([out.status, out.temp], [70, []], out.stderr);
});

test("an install that ends well but leaves no record is not called finished", () => {
  const out = handoff(host({ recorded: false }), { env: { STEP_WRITES: "" } });
  assert.equal(out.status, 78);
  assert.match(out.stderr, /left no stack record/);
});

test("without a record, an aify-env that npm linked to a checkout stops the install and names the checkout", () => {
  const packages = (on) => path.join(on.nvm, ...(WINDOWS ? [] : ["..", "lib"]), "node_modules");
  const withCommand = (setUp) => {
    const on = host({ recorded: false });
    fs.writeFileSync(path.join(on.nvm, "aify-env"), COMMAND, { mode: 0o755 });
    fs.mkdirSync(packages(on), { recursive: true });
    setUp(on, path.join(packages(on), "aify-env"));
    return on;
  };
  const checkout = (on) => { const folder = path.join(on.home, "my checkout"); fs.mkdirSync(folder); return folder; };
  const linked = withCommand((on, at) => fs.symlinkSync(checkout(on), at, "junction"));
  const out = handoff(linked);
  assert.equal(out.status, 78, out.stderr);
  assert.ok(out.stderr.includes(path.join(linked.home, "my checkout")), `the checkout is not named: ${out.stderr}`);
  assert.match(out.stderr, /linked checkout, and it is never replaced[\s\S]*git pull[\s\S]*its \.\/install\.sh/);
  assert.deepEqual([out.steps, out.npm, out.keys], [[], [], []]);
  const cloned = handoff(withCommand((_, at) => fs.mkdirSync(path.join(at, ".git"), { recursive: true })));
  assert.equal(cloned.status, 78, "a git checkout in npm's folder is a developer's own too");
  const on = withCommand((_, at) => fs.mkdirSync(at));
  const packaged = handoff(on, { folders: [on.nvm, on.commandsDir] });
  assert.equal(packaged.status, 79, `npm's own package does not stop the install, and still runs first after it: ${packaged.stderr}`);
  assert.match(packaged.stderr, /npm uninstall -g aify-env aify-wrapper/);
});
