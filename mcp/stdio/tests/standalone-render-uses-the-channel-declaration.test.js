import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { test } from "node:test";
import { sealedChildEnv } from "./_child-env.mjs";
import { INSTALL_SH, REPO, runWrapper } from "./wrapper-harness.mjs";

const endpoint = "http://127.0.0.2:1";
const override = "http://127.0.0.2:2";
const bridge = path.join(REPO, "mcp", "stdio").split(path.sep).join("/");
const channelArgs = ["--dangerously-load-development-channels", "server:aify-comms-channel"];

function render(t, change = () => {}) {
  const world = fs.mkdtempSync(path.join(os.tmpdir(), "aify-standalone-channel-"));
  t.after(() => fs.rmSync(world, { recursive: true, force: true }));
  const registry = path.join(world, "services.json");
  const home = path.join(world, "home"), out = path.join(world, "out"), tmp = path.join(world, "tmp");
  for (const dir of [home, out, tmp]) fs.mkdirSync(dir);
  const posix = p => p.split(path.sep).join("/");
  const env = sealedChildEnv({ HOME: posix(home), USERPROFILE: home, TMPDIR: posix(tmp), TEMP: posix(tmp), TMP: posix(tmp),
    AIFY_HOME: REPO, AIFY_SERVICE_REGISTRY: registry, CREDENTIAL_REF: undefined });
  const wrote = spawnSync(process.execPath, [path.join(bridge, "register-service-cli.mjs"), registry, endpoint, bridge], {
    env, encoding: "utf8", timeout: 10000,
  });
  assert.equal(wrote.status, 0, wrote.stderr);
  const raw = JSON.parse(fs.readFileSync(registry, "utf8"));
  const entry = raw.services["aify-comms"];
  assert.equal(entry.channel.server, "aify-comms-channel", "control: the real writer declared its channel");
  if (change(entry)) fs.writeFileSync(registry, JSON.stringify(raw));
  const before = fs.readFileSync(registry);
  const emitted = spawnSync("bash", [INSTALL_SH, "--client", "claude", endpoint, "--emit-wrappers", out], {
    env, encoding: "utf8", timeout: 90000,
  });
  assert.deepEqual(fs.readFileSync(registry), before, "emit modified the registry");
  assert.deepEqual(fs.readdirSync(home), [], "emit installed something into the test home");
  return { emitted, registry, launcher: path.join(out, "claude-aify"), out, world, entry };
}

function start({ launcher, world, registry }, { standaloneChannel = false, args = [], transcript, ...env } = {}) {
  const capture = path.join(world, "session-mcp.json").split(path.sep).join("/");
  const result = runWrapper(launcher, { runtimeName: "claude", args: ["--safe", ...args],
    env: { AIFY_SERVICE_REGISTRY: registry, AIFY_COMMS_URL: override, AIFY_TEST_CAPTURE: capture, ...env },
    prepareHome(home) {
      if (!standaloneChannel) fs.rmSync(path.join(home, ".claude.json"));
      if (transcript) {
        const dir = path.join(home, ".claude", "projects", "fixture-project");
        fs.mkdirSync(dir, { recursive: true });
        fs.writeFileSync(path.join(dir, `${transcript}.jsonl`), "{}");
      }
    },
    stubPrelude: 'for arg in "$@"; do case "$arg" in --mcp-config=*) cp -- "${arg#--mcp-config=}" "$AIFY_TEST_CAPTURE";; esac; done',
  });
  return { result, config: fs.existsSync(capture) ? JSON.parse(fs.readFileSync(capture, "utf8")) : null };
}

test("the actual standalone registry declaration reaches the emitted Claude launcher", t => {
  const rendered = render(t);
  assert.equal(rendered.emitted.status, 0, rendered.emitted.stderr);
  // No user-scope channel exists. Only the baked declaration can supply this development server.
  const { result, config } = start(rendered);
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.launched, true);
  assert.deepEqual(result.argv.slice(0, 2), channelArgs);
  assert.deepEqual(config?.mcpServers[rendered.entry.channel.server], {
    command: "node", args: [`${bridge}/claude-channel.js`],
    env: Object.fromEntries(rendered.entry.endpointEnv.map(name => [name, override])),
  });
  assert.equal(config.mcpServers["aify-comms"].headers["X-Aify-Runtime"], "claude-code");
  assert.equal(config.mcpServers["aify-comms"].headers["X-Aify-Agent-Id"], undefined);
});

test("the recovery command resumes the selected conversation with a named HTTP caller", t => {
  const rendered = render(t);
  assert.equal(rendered.emitted.status, 0, rendered.emitted.stderr);
  const sessionId = "11111111-2222-4333-8444-555555555555";
  const agentId = "fixture-recovered";
  const { result, config } = start(rendered, {
    args: ["--aify-start-intent=start", "--aify-agent", agentId, "--resident", "--resume", sessionId],
    transcript: sessionId,
  });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.launched, true);
  const resume = result.argv.indexOf("--resume");
  assert.ok(resume >= 0, `the runtime got no resume selector: ${result.argv}`);
  assert.equal(result.argv[resume + 1], sessionId);
  assert.equal(config?.mcpServers["aify-comms"]?.headers["X-Aify-Agent-Id"], agentId);
});

test("declared endpoint aliases and channel-filtered fragments travel as one render", t => {
  const selected = "http://127.0.0.2:3";
  const rendered = render(t, entry => {
    entry.endpointOverrideEnv.default = ["AIFY_TEST_DECLARED_URL"];
    entry.keyEnv = [];
    // Opt into stdio rows so the channel must be filtered. Give the tool its own name
    // to avoid a separate name collision with the launcher's own HTTP server.
    delete entry.mcpTransport;
    entry.sessionInject = { mcp: true };
    entry.mcp.find(row => row.name !== entry.channel.server).name = "fixture-tools";
    return true;
  });
  assert.equal(rendered.emitted.status, 0, rendered.emitted.stderr);
  const { result, config } = start(rendered, { AIFY_TEST_DECLARED_URL: selected });
  assert.equal(result.status, 0, result.stderr);
  assert.equal(result.launched, true);
  assert.deepEqual(result.argv.slice(0, 2), channelArgs);
  assert.deepEqual(config?.mcpServers[rendered.entry.channel.server].env,
    Object.fromEntries(rendered.entry.endpointEnv.map(name => [name, selected])));
  assert.deepEqual(config?.mcpServers["fixture-tools"]?.args, [`${bridge}/server.js`]);
});

test("an owned Claude emit refuses an empty registry before publishing", t => {
  const world = fs.mkdtempSync(path.join(os.tmpdir(), "aify-empty-channel-"));
  t.after(() => fs.rmSync(world, { recursive: true, force: true }));
  const registry = path.join(world, "services.json");
  const out = path.join(world, "out");
  const emitted = spawnSync("bash", [INSTALL_SH, "--client", "claude", endpoint, "--emit-wrappers", out], {
    env: sealedChildEnv({ HOME: world, USERPROFILE: world, AIFY_HOME: REPO, AIFY_SERVICE_REGISTRY: registry }),
    encoding: "utf8",
  });
  assert.equal(emitted.status, 78, emitted.stderr);
  assert.match(emitted.stderr, /Service 'aify-comms' has no declared Claude channel/);
  assert.deepEqual(fs.readdirSync(out), []);
  assert.equal(fs.existsSync(registry), false, "emit must not create the registry");
});

test("a declaration that cannot name an absolute development script refuses before publishing", t => {
  const rendered = render(t, entry => {
    entry.mcp.find(row => row.name === entry.channel.server).args = ["claude-channel.js"];
    return true;
  });
  assert.equal(rendered.emitted.status, 78, rendered.emitted.stderr);
  assert.match(rendered.emitted.stderr, /channel.*absolute Node development script/);
  assert.deepEqual(fs.readdirSync(rendered.out), []);
});
