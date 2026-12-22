// Guided install S2: a plain `install.sh --client <runtime>` hands off to aify-env's chain (scripts/chain-handoff.sh),
// carrying its key on the chain's stdin: never a file, argv or the chain's environment. Options the chain does not
// carry are refused before anything is written. Which aify-env runs it: a-recorded-aify-env-runs-the-chain.test.js and
// the-installer-brings-its-own-aify-env.test.js.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, test } from "node:test";

import { sealedChildEnv } from "./_child-env.mjs";
import { BASH, REPO, handoff, host, posix, removeHosts, slashes } from "./_stack-host.mjs";

const QUICKSTART = path.join(REPO, "scripts", "install-quickstart.sh");
const toBash = slashes;
after(removeHosts);

test("the key reaches the chain on stdin and nowhere else", () => {
  const out = handoff(host(), { env: { FAKE_KEY: "s3cret-key", AIFY_API_KEY: "s3cret-key", CLAUDE_MCP_API_KEY: "s3cret-key" } });
  assert.equal(out.status, 0, out.stderr);
  const [step] = out.installs;
  assert.deepEqual([out.installs.length, step.stdin, step.keys], [1, "s3cret-key", []]);
  assert.ok(step.args.includes("--no-prompt"), "a run with no terminal must not ask");
  assert.deepEqual(step.args.slice(-2), ["--secret-stdin", "aify-comms.credentialRef"]);
  assert.ok(!step.args.join(" ").includes("s3cret-key"), "the key was in argv");
});

test("the chain's own status is the answer, and no key means no --secret", () => {
  const out = handoff(host(), { env: { STEP_EXIT: "78", FAKE_KEY: "" } });
  assert.equal(out.status, 78);
  assert.ok(!out.installs[0].args.some((arg) => /^--(secret|approve)/.test(arg)), "CONTROL: nothing is approved unless the operator says so");
});

test("an operator's approvals reach the chain one by one", () => {
  assert.match(handoff(host(), { env: { AIFY_INSTALL_APPROVE: "d1 d2" } }).installs[0].args.join(" "), /--approve d1 --approve d2/);
});

test("the key is resolved once, after the aify-env is known, generating one only when asked", () => {
  assert.deepEqual(handoff(host(), { env: { WITH_API_KEY: "true" } }).keys, ["resolved --generate"]);
  const conflict = handoff(host(), { env: { RESOLVE_EXIT: "1" } });
  assert.deepEqual([conflict.status, conflict.keys, conflict.installs], [1, ["resolved"], []], "a key the resolver refuses stops the handoff");
});

test("options the chain does not carry are refused before anything is brought or run", () => {
  for (const [variable, flag] of [["WITH_HOOK", "--with-hook"], ["ENV_ENDPOINT_GIVEN", "--env-endpoint"]]) {
    const out = handoff(host({ recorded: false }), { env: { [variable]: "true", WITH_API_KEY: "true" } });
    assert.equal(out.status, 64, flag);
    assert.match(out.stderr, new RegExp(`${flag}: not carried by the guided-install chain yet, so nothing was written[\\s\\S]*--standalone`));
    assert.deepEqual([out.steps, out.npm, out.keys], [[], [], []], `${flag}: something ran before the refusal`);
  }
  assert.equal(handoff(host(), { env: { WITH_HOOK: "false", ENV_ENDPOINT_GIVEN: "false" } }).status, 0, "CONTROL: an option left at its default is not a refusal");
});

test("a plain run hands off before the installer resolves, generates or stores any key; the full path does both", () => {
  // The installer's own handoff and key block, executed with their helpers stubbed to record that they ran. Resolving
  // first could write .env (--generate, or an answer to --ask) before the handoff refused an option; storing first
  // replaced the host's credential under the default reference before connect accepted anything.
  const install = fs.readFileSync(path.join(REPO, "install.sh"), "utf8");
  // From the top of the installer's main body, so a key written anywhere before the handoff runs here too.
  const block = /^echo "=== aify-comms installer ==="\n[\s\S]*?^;; esac$/m.exec(install)?.[0];
  assert.ok(block, "the handoff and key block must be found before they can be exercised");
  assert.match(block, /chain-handoff\.sh[\s\S]*api-key-for-install\.sh/, "the key is resolved before the handoff, which can write .env");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "handoff-key-"));
  const log = `"${toBash(root)}/ran"`;
  fs.mkdirSync(path.join(root, "scripts"));
  fs.writeFileSync(path.join(root, "scripts", "api-key-for-install.sh"), `echo asked >> ${log}; printf k\n`);
  fs.writeFileSync(path.join(root, "scripts", "credential-carrier.sh"), `echo carried >> ${log}\n`);
  fs.writeFileSync(path.join(root, "scripts", "chain-handoff.sh"), `echo "handed-off generate=$WITH_API_KEY" >> ${log}; exit \${HANDOFF_EXIT:-0}\n`);
  const ran = (mode, env = {}) => {
    fs.rmSync(path.join(root, "ran"), { force: true });
    spawnSync(BASH, ["-c", block], { env: sealedChildEnv({ MODE: mode, SCRIPT_DIR: toBash(root), WITH_API_KEY: "true", AIFY_INSTALL_CHAIN: undefined, CLIENT: "claude", SERVER_URL: "http://c.test:8800", EMIT_WRAPPERS_DIR: "", PREBUILD_DRY_RUN: "false", ...env }) });
    return fs.existsSync(path.join(root, "ran")) ? fs.readFileSync(path.join(root, "ran"), "utf8").trim().split("\n") : [];
  };
  assert.deepEqual(ran(""), ["handed-off generate=true"], "the installer resolved or stored a key before handing off");
  assert.deepEqual(ran("", { HANDOFF_EXIT: "64" }), ["handed-off generate=true"], "a refused handoff fell back to the key block");
  assert.deepEqual(ran("", { AIFY_INSTALL_CHAIN: "1" }), ["asked", "carried"], "CONTROL: under the chain's mark there is no handoff");
  assert.deepEqual(ran("standalone"), ["asked", "carried"], "CONTROL: --standalone is the old path");
  assert.deepEqual(ran("acquire-only"), []);
  assert.deepEqual(ran("assets-only"), []);
});

test("through the installer itself, early refusals precede real key persistence; --standalone persists", async (t) => {
  // The installer's main body, with the REAL resolver (api-key-for-install.sh, api-key.sh) and the real handoff
  // copied beside it, writing to an owned .env (AIFY_ENV_FILE). Only the credential store and the chain are stubs.
  const install = fs.readFileSync(path.join(REPO, "install.sh"), "utf8");
  const block = /^echo "=== aify-comms installer ==="\n[\s\S]*?^;; esac$/m.exec(install)?.[0];
  assert.ok(block, "the installer's main body must be found before it can be exercised");
  const on = host();
  const scripts = path.join(on.home, "repo", "scripts"), carried = path.join(on.home, "carried.log");
  for (const real of ["api-key-for-install.sh", "api-key.sh"]) fs.copyFileSync(path.join(REPO, "scripts", real), path.join(scripts, real));
  fs.writeFileSync(path.join(scripts, "credential-carrier.sh"), `echo carried >> "${posix(carried)}"\n`);
  const envFile = path.join(on.home, "owned.env");
  const run = (mode, extra = {}) => {
    for (const log of [on.stepLog, on.npmLog, carried]) fs.rmSync(log, { force: true });
    const r = spawnSync(BASH, ["-c", block], {
      encoding: "utf8", input: "",
      env: sealedChildEnv({
        PATH: [on.commandsDir, on.nvm].map(posix).concat("/usr/bin", "/bin").join(":"), MODE: mode, SCRIPT_DIR: toBash(path.join(on.home, "repo")), AIFY_ENV_FILE: toBash(envFile),
        HOME: posix(on.home), USERPROFILE: on.home, LOCALAPPDATA: on.data, XDG_DATA_HOME: posix(on.data), STEP_LOG: on.stepLog, NPM_LOG: on.npmLog,
        WITH_API_KEY: "true", WITH_HOOK: "false", ENV_ENDPOINT_GIVEN: "false",
        API_KEY: undefined, AIFY_API_KEY: undefined, CLAUDE_MCP_API_KEY: undefined, AIFY_INSTALL_CHAIN: undefined,
        CLIENT: "claude", SERVER_URL: "http://c.test:8800", EMIT_WRAPPERS_DIR: "", PREBUILD_DRY_RUN: "false", ...extra,
      }),
    });
    const calls = [on.stepLog, on.npmLog, carried].map((log) => (fs.existsSync(log) ? fs.readFileSync(log, "utf8") : "")).join("");
    return { status: r.status, stderr: r.stderr, calls, env: fs.existsSync(envFile) ? fs.readFileSync(envFile, "utf8") : null };
  };
  for (const [variable, value] of [["WITH_HOOK", "true"], ["ENV_ENDPOINT_GIVEN", "true"]]) {
    fs.rmSync(envFile, { force: true });
    const absent = run("", { [variable]: value });
    assert.equal(absent.status, 64, `${variable}: ${absent.stderr}`);
    assert.equal(absent.env, null, `${variable}: .env was written before the refusal: ${absent.env}`);
    assert.equal(absent.calls, "", `${variable}: the store or the chain ran: ${absent.calls}`);
    fs.writeFileSync(envFile, "OTHER=1\n");
    const seeded = run("", { [variable]: value });
    assert.equal(seeded.status, 64);
    assert.equal(seeded.env, "OTHER=1\n", `${variable}: an existing .env was rewritten before the refusal`);
  }
  fs.rmSync(envFile, { force: true });
  await t.test("a stack folder that cannot be written leaves owned key configuration unchanged", () => {
    const file = path.join(on.home, "not-a-directory");
    fs.writeFileSync(file, "");
    const extra = { LOCALAPPDATA: file, XDG_DATA_HOME: posix(file) };
    const absent = run("", extra);
    assert.deepEqual([absent.status, absent.env, absent.calls], [78, null, ""], absent.stderr);
    assert.match(absent.stderr, /folder is not writable/);
    fs.writeFileSync(envFile, "OTHER=1\n");
    assert.deepEqual([run("", extra).status, fs.readFileSync(envFile, "utf8")], [78, "OTHER=1\n"], "an existing .env was rewritten");
  });
  fs.rmSync(envFile, { force: true });
  const standalone = run("standalone");
  assert.equal(standalone.status, 0, standalone.stderr);
  assert.match(standalone.env ?? "", /^API_KEY=[0-9a-f]{64}$/m, "CONTROL: --standalone generates and persists the key");
  assert.match(standalone.calls, /carried/, "CONTROL: --standalone stores it");
  fs.rmSync(envFile, { force: true });
  const handedOff = run("");
  assert.equal(handedOff.status, 0, handedOff.stderr);
  assert.match(handedOff.env ?? "", /^API_KEY=[0-9a-f]{64}$/m, "CONTROL: with nothing refused, the generated key is persisted");
  assert.match(handedOff.calls, /"--secret-stdin","aify-comms\.credentialRef"/);
  assert.ok(!/carried/.test(handedOff.calls), "the handed-off path stored the key itself");
});

test("the chain's modes resolve no key value, so no registration can put one in argv", () => {
  // The installer's own key lookup, which every registration (claude/codex `--env`, hermes' node argument) calls.
  const install = fs.readFileSync(path.join(REPO, "install.sh"), "utf8");
  const lookup = /^aify_api_key\(\) \{[\s\S]*?^\}$|^aify_api_key\(\) \{.*\}$/m.exec(install)?.[0];
  assert.ok(lookup, "the key lookup must be found before it can be exercised");
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "handoff-lookup-"));
  fs.mkdirSync(path.join(root, "scripts"));
  fs.writeFileSync(path.join(root, "scripts", "api-key.sh"), "printf from-env-or-dotenv\n");
  const key = (mode) => spawnSync(BASH, ["-c", `${lookup}\naify_api_key`], {
    encoding: "utf8", env: sealedChildEnv({ MODE: mode, SCRIPT_DIR: toBash(root), AIFY_API_KEY: "inherited" }),
  }).stdout;
  assert.equal(key(""), "from-env-or-dotenv", "CONTROL: a full install resolves its key");
  assert.equal(key("assets-only"), "");
  assert.equal(key("acquire-only"), "");
});

test("the quick-start lines are the installer's, per client", () => {
  for (const client of ["claude", "codex", "hermes"]) {
    const out = spawnSync("bash", [toBash(QUICKSTART), client], { encoding: "utf8" });
    assert.equal(out.status, 0);
    assert.match(out.stdout, /^Quick start:\n/);
    assert.match(out.stdout, new RegExp(`runtime=\\\\?"${client === "claude" ? "claude-code" : client}`));
  }
  const install = fs.readFileSync(path.join(REPO, "install.sh"), "utf8");
  assert.match(install, /scripts\/install-quickstart\.sh" "\$CLIENT"/);
});
