// A throwaway host for the plain install's hand-off (scripts/chain-handoff.sh): its own home, PATH and version manager.
// The scripts, the record reader and both Nodes are real. npm is a stand-in that puts a stand-in aify-env where it was
// told to, and that aify-env's install step logs what it got and answers the installer's questions.
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

import pty from "node-pty";

import { sealedChildEnv } from "./_child-env.mjs";
import { payloadDigest } from "../node_modules/aify-env/lib/stack-packages.mjs";
import { MINIMUM_AIFY_ENV_VERSION } from "../tier-version-check.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO = path.join(HERE, "..", "..", "..");
export const WINDOWS = process.platform === "win32";
export const slashes = (p) => p.replace(/\\/g, "/");
// The bash this suite already runs under, by its own path: the PATH below is all the child may search.
export const BASH = spawnSync("bash", ["-c", 'p="$(command -v bash)"; cygpath -w "$p" 2>/dev/null || echo "$p"'], { encoding: "utf8" }).stdout.trim();
export const posix = (p) => (WINDOWS ? slashes(p).replace(/^([A-Za-z]):/, (_, drive) => `/${drive.toLowerCase()}`) : p);
export const COMMAND = "#!/bin/sh\necho 'the aify-env command itself was run' >&2\nexit 99\n";
const sha256 = (text) => createHash("sha256").update(text).digest("hex");
const homes = [];
export const removeHosts = () => { for (const home of homes) fs.rmSync(home, { recursive: true, force: true }); };

//: An install step. A question is one `--supports-...` alone; anything else is the install, which writes STEP_WRITES.
const STEP = `import fs from "node:fs";
import path from "node:path";
const args = process.argv.slice(2);
const question = args.length === 1 && args[0].startsWith("--supports-");
fs.appendFileSync(process.env.STEP_LOG, JSON.stringify({ node: process.execPath, from: import.meta.dirname, args, question, stdin: question ? "" : fs.readFileSync(0, "utf8"),
  keys: [process.env.AIFY_API_KEY, process.env.CLAUDE_MCP_API_KEY].filter(Boolean) }) + "\\n");
if (question) process.exitCode = (process.env.CANNOT || "").split(" ").includes(args[0]) ? 78 : 0;
else {
  if (process.env.STEP_EXIT) console.error("another install is running");
  else if (process.env.STEP_WRITES) for (const [file, text] of Object.entries(JSON.parse(fs.readFileSync(process.env.STEP_WRITES, "utf8")))) {
    fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, text, { mode: 0o755 });
  }
  process.exitCode = Number(process.env.STEP_EXIT || 0);
}
`;
//: npm: logs which Node runs it and its arguments, and installs the stand-in under --prefix as npm lays a prefix out.
const NPM = `const fs = require("node:fs"), path = require("node:path");
const args = process.argv.slice(2), prefix = args[args.indexOf("--prefix") + 1];
fs.appendFileSync(process.env.NPM_LOG, JSON.stringify({ node: process.execPath, args, first: process.env.PATH.split(path.delimiter)[0],
  keys: [process.env.AIFY_API_KEY, process.env.CLAUDE_MCP_API_KEY].filter(Boolean) }) + "\\n");
if (process.env.NPM_EXIT) { console.error("npm error code E404"); process.exit(Number(process.env.NPM_EXIT)); }
const root = path.join(prefix, ...(process.platform === "win32" ? [] : ["lib"]), "node_modules", "aify-env");
fs.mkdirSync(path.join(root, "bin"), { recursive: true });
fs.writeFileSync(path.join(root, "package.json"), JSON.stringify({ name: "aify-env", version: process.env.BRINGS || ${JSON.stringify(MINIMUM_AIFY_ENV_VERSION)} }));
fs.writeFileSync(path.join(root, "bin", "aify-env.mjs"), "throw new Error('aify-env itself was run');\\n");
fs.copyFileSync(process.env.STEP_FILE, path.join(root, "bin", "aify-env-install.mjs"));
`;

/**
 * `recorded`: this host's stack was installed before; `edit` changes that record before it is written. Without it the
 * host is new. `npm` is false when the recorded Node has no npm beside it. `pinned` is the hash the checkout records for
 * the aify-env it is pinned to; without it the installed one is the pinned one.
 */
export function host({ recorded = true, edit = (record) => record, version = MINIMUM_AIFY_ENV_VERSION, linked = false, usualFolder = false, npm = true, pinned } = {}) {
  const home = fs.realpathSync.native(fs.mkdtempSync(path.join(os.tmpdir(), "stack host ")));
  homes.push(home);
  const data = usualFolder ? path.join(home, ...(WINDOWS ? ["AppData", "Local"] : [".local", "share"])) : path.join(home, "data");
  const root = path.join(data, "aify"), record = path.join(root, "stack.json");
  const commandsDir = path.join(home, ".local", "bin"), nvm = path.join(home, "nvm", "v99", ...(WINDOWS ? [] : ["bin"]));
  const nodeFolder = path.join(root, "node", process.versions.node);
  const nodeCopy = path.join(nodeFolder, ...(WINDOWS ? ["node.exe"] : ["bin", "node"]));
  const npmCli = path.join(nodeFolder, ...(WINDOWS ? [] : ["lib"]), "node_modules", "npm", "bin", "npm-cli.js");
  const pkg = linked ? path.join(home, "checkout") : path.join(root, "packages", "20261222T043000Z", "node_modules", "aify-env");
  const script = path.join(pkg, "bin", "aify-env.mjs");
  const write = (file, text) => { fs.mkdirSync(path.dirname(file), { recursive: true }); fs.writeFileSync(file, text, { mode: 0o755 }); };

  // The version manager's folder: the active Node and its npm.
  write(path.join(home, "npm.cjs"), NPM);
  write(path.join(home, "step.mjs"), STEP);
  write(path.join(nvm, "node"), `#!/bin/sh\nexec "${posix(process.execPath)}" "$@"\n`);
  write(path.join(nvm, "npm"), `#!/bin/sh\n[ "$1" = root ] && { echo "${slashes(nvm)}/node_modules"; exit 0; }\nexec node "${slashes(path.join(home, "npm.cjs"))}" "$@"\n`);
  for (const name of ["chain-handoff.sh", "stack-record.sh", "stack-record.mjs", "components.sh"]) write(path.join(home, "repo", "scripts", name), fs.readFileSync(path.join(REPO, "scripts", name)));
  for (const name of ["tier-version-check.mjs", "package.json"]) write(path.join(home, "repo", "mcp", "stdio", name), fs.readFileSync(path.join(HERE, "..", name)));
  const keyLog = path.join(home, "key.log");
  write(path.join(home, "repo", "scripts", "api-key-for-install.sh"), `echo "resolved $*" >> "${posix(keyLog)}"; printf %s "\${FAKE_KEY-the-key}"; exit \${RESOLVE_EXIT:-0}\n`);

  const names = WINDOWS ? ["aify-env", "aify-env.cmd"] : ["aify-env"];
  const good = {
    version: 1,
    node: { version: process.versions.node, path: nodeCopy, sha256: "a".repeat(64) },
    npmPrefix: linked ? null : path.join(root, "packages", "20261222T043000Z"),
    commandsDir,
    paths: { sha256: "b".repeat(64) }, // Never compared here: an install that stopped halfway leaves it out of date.
    commands: { "aify-env": { package: "aify-env", type: "node", script, files: Object.fromEntries(names.map((name) => [name, sha256(COMMAND)])) } },
  };
  const commands = Object.fromEntries(names.map((name) => [path.join(commandsDir, name), COMMAND]));
  // What a finished install leaves behind.
  write(path.join(home, "writes.json"), JSON.stringify({ ...commands, [record]: JSON.stringify(good) }));
  if (recorded) {
    for (const [file, text] of Object.entries(commands)) write(file, text);
    // A second Node, so which one ran is visible. A link where the disk allows it: the file is large.
    fs.mkdirSync(path.dirname(nodeCopy), { recursive: true });
    try { fs.linkSync(process.execPath, nodeCopy); } catch { fs.copyFileSync(process.execPath, nodeCopy); }
    if (npm) write(npmCli, NPM);
    write(script, `if (process.argv[2] !== "--version") throw new Error("aify-env itself was run");\nconsole.log("aify-env ${version} (build 01dbu11d)");\n`);
    write(path.join(pkg, "bin", "aify-env-install.mjs"), STEP);
    write(path.join(pkg, "package.json"), JSON.stringify({ name: "aify-env", version, aifyWrapper: "github:zimdin12/aify-wrapper#0000000" }));
    const ours = path.join(home, "repo", "mcp", "stdio", "package.json");
    write(ours, JSON.stringify({ ...JSON.parse(fs.readFileSync(ours, "utf8")), aifyEnvPayload: pinned ?? payloadDigest(pkg) }));
    const text = edit(structuredClone(good));
    write(record, typeof text === "string" ? text : JSON.stringify(text));
  }
  const temp = path.join(home, "temp");
  fs.mkdirSync(temp);
  return { home, data, root, record, commandsDir, nvm, nodeCopy, npmCli, pkg, script, temp, keyLog, stepLog: path.join(home, "step.log"), npmLog: path.join(home, "npm.log") };
}

const lines = (file) => (fs.existsSync(file) ? fs.readFileSync(file, "utf8").trim().split("\n").filter(Boolean) : []);

const commandOf = (on, scriptName, args) => [slashes(path.join(on.home, "repo", "scripts", scriptName)), ...args];
const childEnv = (on, { folders = [on.commandsDir, on.nvm], env = {} } = {}) => sealedChildEnv({
  PATH: [...folders.map(posix), "/usr/bin", "/bin"].join(":"), HOME: posix(on.home), USERPROFILE: on.home, LOCALAPPDATA: on.data, XDG_DATA_HOME: posix(on.data),
  TMPDIR: posix(on.temp), AIFY_API_KEY: "inherited", CLAUDE_MCP_API_KEY: "inherited",
  STEP_LOG: on.stepLog, NPM_LOG: on.npmLog, STEP_FILE: path.join(on.home, "step.mjs"), STEP_WRITES: path.join(on.home, "writes.json"),
  WITH_API_KEY: undefined, WITH_HOOK: undefined, ENV_ENDPOINT_GIVEN: undefined, TAKE_OVER: undefined, AIFY_INSTALL_APPROVE: undefined, AIFY_INSTALL_ENV_SOURCE: undefined, ...env,
});

export function run(on, scriptName, args, options) {
  const out = spawnSync(BASH, commandOf(on, scriptName, args), { encoding: "utf8", input: "", timeout: 180_000, cwd: on.home, env: childEnv(on, options) });
  return { status: out.status, stdout: out.stdout, stderr: out.stderr, ...logged(on) };
}

/** The plain install's hand-off at a real terminal. `reply` is typed when a [y/N] question is on the screen. */
export function handoffAtTerminal(on, reply, options) {
  return new Promise((resolve) => {
    let screen = "", asked = 0;
    const child = pty.spawn(BASH, commandOf(on, "chain-handoff.sh", plainInstall(on)), { cols: 500, rows: 50, cwd: on.home, env: childEnv(on, options) });
    child.onData((data) => {
      screen += data;
      if (screen.split("[y/N]").length - 1 > asked) { asked += 1; child.write(`${reply}\r`); }
    });
    child.onExit(({ exitCode }) => {
      child.kill(); // On Windows node-pty keeps its own handles open until this, and the test file would never end.
      resolve({ status: exitCode, screen, asked, ...logged(on) });
    });
  });
}

function logged(on) {
  const parsed = (file) => lines(file).map((line) => JSON.parse(line));
  const steps = parsed(on.stepLog);
  return { steps, questions: steps.filter((step) => step.question),
    installs: steps.filter((step) => !step.question), npm: parsed(on.npmLog), keys: lines(on.keyLog), temp: fs.readdirSync(on.temp) };
}

// A real path: Git Bash rewrites an invented one when it starts a native program.
export const installerOf = (on) => slashes(path.join(on.home, "repo", "install.sh"));
const plainInstall = (on) => ["claude", "http://comms.test:8800", installerOf(on)];
export const handoff = (on, options) => run(on, "chain-handoff.sh", plainInstall(on), options);
