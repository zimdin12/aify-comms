#!/usr/bin/env node
// Reads the stack record, `stack.json`: which Node, aify-env and commands aify-env's install put on this host.
// The format is aify-env's docs/STACK-INSTALL-v1.md; aify-env writes it, this only reads.
//
//   stack-record.mjs <verb> <stack.json> <command> <the file PATH finds for it, or ""> [take-over]
//     runnable   what runs the install? 0: prints, a line each, `run`, the recorded Node and the recorded install step;
//                or `replace`, the Node and the npm to bring a fresh aify-env with (empty when the recorded Node does
//                not work), and why. `take-over`: also when the command file changed, because the install moves it away.
//     other      after `run`: is that aify-env the one aify-comms is pinned to, by the hash of its files? Nothing when it
//                is. Else a line each: the installed one's name, the pinned source, the pinned hash, the Node and the npm to
//                bring it with (as for `replace`), and the checkout when it is a linked one, which is never replaced.
//     on-path    after an install: is the file on PATH the recorded command? 0: yes.
//     package    prints the recorded package's package.json when the file on PATH is the recorded command, else nothing.
//   stack-record.mjs fresh <node> <npm prefix> <source>
//     prints the install step of the aify-env that was brought there, when it can run this install.
//   78 is no, with the reason and the step that fixes it on stderr. on-path answers 79 when only PATH is wrong.
//
// IT RUNS BEFORE ANY DEPENDENCY IS INSTALLED (chain-handoff.sh, components.sh), so it imports nothing from
// node_modules. aify-wrapper has its own reader; the examples aify-env ships, docs/stack-install-v1-examples.json, hold
// both to the same verdicts. It never runs a bare `aify-env`, which starts the host tier. It runs the recorded Node and
// aify-env with `--version`, and an install step with one `--supports-...` question at a time.

import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { MINIMUM_AIFY_ENV_VERSION, compareVersions } from "../mcp/stdio/tier-version-check.mjs";

const HASH = /^[0-9a-f]{64}$/;
const COMMAND = /^[a-z0-9][a-z0-9-]*$/;
const text = (value) => typeof value === "string" && value !== "";
const hash = (value) => text(value) && HASH.test(value);

/** PURE. `{ record }`, or `{ problem }` naming the first thing that is not version 1 of the format. */
export function parseStackRecord(source, platform = process.platform) {
  const windows = platform === "win32";
  const absolute = (value) => text(value) && (windows ? path.win32 : path.posix).isAbsolute(value);
  let problem = "";
  const need = (ok, what) => { if (!ok && !problem) problem = what; return ok; };
  // Every key is required and no other is allowed: an unknown one means a newer format, which this cannot judge.
  const keys = (value, expected, where) => {
    if (!need(value && typeof value === "object" && !Array.isArray(value), `${where} is not an object`)) return false;
    const missing = expected.filter((key) => !Object.hasOwn(value, key));
    const unknown = Object.keys(value).filter((key) => !expected.includes(key));
    return need(!missing.length, `${where} has no ${missing[0]}`) && need(!unknown.length, `${where} has an unknown key, ${unknown[0]}`);
  };
  let record;
  try { record = JSON.parse(source); } catch { return { problem: "it is not JSON" }; }
  if (record && typeof record === "object" && Object.hasOwn(record, "version") && record.version !== 1) {
    return { problem: `its version is ${JSON.stringify(record.version)}, and this installer reads version 1` };
  }
  if (keys(record, ["version", "node", "npmPrefix", "commandsDir", "paths", "commands"], "the record")
    && keys(record.node, ["version", "path", "sha256"], "node") && keys(record.paths, ["sha256"], "paths")
    && need(record.commands && typeof record.commands === "object" && !Array.isArray(record.commands), "commands is not an object")) {
    need(text(record.node.version), "node.version is not text");
    need(absolute(record.node.path), "node.path is not an absolute path");
    need(hash(record.node.sha256), "node.sha256 is not a SHA-256");
    need(record.npmPrefix === null || absolute(record.npmPrefix), "npmPrefix is not an absolute path or null");
    need(absolute(record.commandsDir), "commandsDir is not an absolute path");
    need(hash(record.paths.sha256), "paths.sha256 is not a SHA-256");
    need(Object.keys(record.commands).length > 0, "it names no command");
    for (const [name, command] of Object.entries(record.commands)) {
      if (!need(COMMAND.test(name), `${JSON.stringify(name)} is not a command name`)
        || !keys(command, ["package", "type", "script", "files"], name)) break;
      need(text(command.package), `${name}.package is not text`);
      need(["node", "bash"].includes(command.type), `${name}.type is not node or bash`);
      need(absolute(command.script), `${name}.script is not an absolute path`);
      if (!keys(command.files, windows ? [name, `${name}.cmd`] : [name], `${name}.files`)) break;
      need(Object.values(command.files).every(hash), `${name}.files has a value that is not a SHA-256`);
    }
  }
  return problem ? { problem } : { record };
}

const PINS = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "mcp", "stdio", "package.json");
const UPDATE = "Run `./install.sh` in a current clone of aify-env, then rerun this.";
const TAKE_OVER = "Rerun this with --take-over-commands, which moves that file to a backup folder and writes the command again.";
const REPAIR = `aify-env's own install writes and repairs it. ${UPDATE}`;

class Refusal extends Error {
  exitCode = 78;
}
const refuse = (...lines) => { throw new Refusal(lines.join("\n  ")); };
/** Everything is installed and only PATH is left to the user: 79, as aify-env's install says it, and never a failure. */
const onlyPathIsLeft = (...lines) => {
  throw Object.assign(new Refusal(["Everything is installed and connected. One step is left to you:", ...lines].join("\n  ")), { exitCode: 79 });
};

function readRecord(file) {
  let source;
  try { source = fs.readFileSync(file, "utf8"); } catch (error) { return refuse(`The stack record ${file} could not be read: ${error.message}. Nothing was installed.`, REPAIR); }
  const { record, problem } = parseStackRecord(source);
  return record ?? refuse(`The stack record ${file} cannot be used: ${problem}. Nothing was installed.`,
    REPAIR);
}

function sameFolder(a, b) {
  const real = (folder) => { try { return fs.realpathSync.native(folder); } catch { return path.resolve(folder); } };
  const [left, right] = [real(a), real(b)];
  return process.platform === "win32" ? left.toLowerCase() === right.toLowerCase() : left === right;
}

/** "ours", "changed" (the recorded place, other bytes), "elsewhere" or "absent", for the file PATH finds for a command. */
function placeOf(record, name, onPath) {
  if (!onPath) return "absent";
  const command = record.commands[name];
  if (!command || !sameFolder(path.dirname(onPath), record.commandsDir)) return "elsewhere";
  // On Windows a shell may name either file. Another extension, such as .ps1, is not one the install wrote.
  const recorded = Object.entries(command.files).find(([file]) => file.toLowerCase() === path.basename(onPath).toLowerCase());
  if (!recorded) return "changed";
  return createHash("sha256").update(fs.readFileSync(onPath)).digest("hex") === recorded[1] ? "ours" : "changed";
}

const packageFile = (script) => path.join(path.dirname(path.dirname(script)), "package.json");
const stepBeside = (script) => path.join(path.dirname(script), "aify-env-install.mjs");
const isFile = (file) => fs.statSync(file, { throwIfNoEntry: false })?.isFile() === true;

/** A script outside the stack's folder belongs to a linked checkout, a developer's own. No installer replaces it. */
function linkedCheckout(file, script) {
  const inside = path.relative(path.dirname(file), script);
  return inside.startsWith("..") || path.isAbsolute(inside) ? path.dirname(packageFile(script)) : "";
}

/** What `node` prints for these arguments, or null when it fails. It never sees a service key. */
function answer(node, args) {
  const { AIFY_API_KEY, CLAUDE_MCP_API_KEY, ...env } = process.env;
  const { status, stdout } = spawnSync(node, args, { env, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"], timeout: 60_000, windowsHide: true });
  return status === 0 ? stdout.trim() : null;
}

//: What an aify-env must be able to do for this installer, asked of its install step.
export const ABILITIES = {
  "--supports-stack-install-v1": "it cannot install the stack's own commands (stack install v1)",
  "--supports-skills-handoff-v1": "it does not support skills handoff v1",
};

/** Why the aify-env with this script cannot run the install, or "". */
function whyUnable(node, script) {
  const missing = [script, stepBeside(script)].find((file) => !isFile(file));
  if (missing) return `${missing} is missing`;
  let version = "";
  try { version = String(JSON.parse(fs.readFileSync(packageFile(script), "utf8")).version || ""); } catch { /* Unknown, below. */ }
  const order = compareVersions(version, MINIMUM_AIFY_ENV_VERSION);
  if (order === null || order < 0) return `it is ${version || "of an unknown version"}, and aify-comms needs ${MINIMUM_AIFY_ENV_VERSION} or newer`;
  return ABILITIES[Object.keys(ABILITIES).find((question) => answer(node, [stepBeside(script), question]) === null)] ?? "";
}

/** A package's files as one hash, without what npm installs into it: aify-env's own recipe (its lib/stack-packages.mjs). */
export function payloadDigest(root) {
  const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
  const walk = (dir, prefix = "") => fs.readdirSync(dir, { withFileTypes: true }).sort((a, b) => (a.name < b.name ? -1 : 1)).flatMap((entry) => {
    if ((!prefix && entry.name === "node_modules") || entry.name === "__pycache__" || entry.name.endsWith(".pyc")) return [];
    const file = path.join(dir, entry.name), relative = prefix + entry.name;
    return entry.isDirectory() ? walk(file, `${relative}/`) : [[relative, sha256(fs.readFileSync(file))]];
  });
  return sha256(JSON.stringify(walk(root)));
}

const npmBeside = (node) => path.join(path.dirname(node), ...(process.platform === "win32" ? [] : ["..", "lib"]), "node_modules", "npm", "bin", "npm-cli.js");

/** The recorded Node and its npm, or two empty words when it has none: then the ones on PATH. */
const bringWith = (node) => (isFile(npmBeside(node)) ? [node, npmBeside(node)] : ["", ""]);

/** The recorded aify-env and its Node; or, when it cannot run this install, what a fresh copy is brought with. */
function runnable(file, name, onPath, takeOver) {
  const record = readRecord(file);
  const command = record.commands[name];
  if (!command) refuse(`The stack record ${file} names no ${name}. Nothing was installed.`, UPDATE);
  if (command.type !== "node") refuse(`The stack record ${file} says ${name} is run by ${command.type}, not node. Nothing was installed.`, UPDATE);
  if (placeOf(record, name, onPath) === "changed" && takeOver !== "take-over") {
    refuse(`${onPath} is not the ${name} command the install wrote. Nothing was installed.`, TAKE_OVER);
  }
  const node = record.node.path;
  const works = isFile(node) && answer(node, ["--version"]) === `v${record.node.version}`;
  const why = works ? whyUnable(node, command.script) : `its Node does not run: ${node}`;
  if (!why) return ["run", node, stepBeside(command.script)];
  const checkout = linkedCheckout(file, command.script);
  if (checkout) {
    refuse(`The recorded aify-env cannot run this install: ${why}. Nothing was installed.`,
      `It is a linked checkout: update ${checkout} (git pull) and run its ./install.sh, then rerun this.`);
  }
  return ["replace", ...(works ? bringWith(node) : ["", ""]), why];
}

/** A recorded aify-env that can run the install, and is not the pinned one. A hash cannot say which of two is newer. */
function other(file, name) {
  const { node: { path: node }, commands: { [name]: { script } } } = readRecord(file);
  const { dependencies: { [name]: source }, aifyEnvPayload: pinned } = JSON.parse(fs.readFileSync(PINS, "utf8"));
  if (!hash(pinned)) refuse(`${PINS} records no hash for the aify-env it is pinned to. Nothing was installed.`);
  // A checkout holds more than its package, so its hash would always differ and say nothing.
  const checkout = linkedCheckout(file, script);
  if (!checkout && payloadDigest(path.dirname(packageFile(script))) === pinned) return [];
  return [answer(node, [script, "--version"]) || "aify-env of an unknown version", source, pinned, ...bringWith(node), checkout];
}

/** The install step of an aify-env that npm just put under `prefix`. */
function fresh(node, prefix, source) {
  const packages = [path.join(prefix, "node_modules"), path.join(prefix, "lib", "node_modules")].map((root) => path.join(root, "aify-env"));
  const script = path.join(packages.find((root) => fs.existsSync(root)) ?? packages[0], "bin", "aify-env.mjs");
  const why = whyUnable(node, script);
  if (why) refuse(`The aify-env from ${source} cannot run this install: ${why}. Nothing was installed.`);
  return [stepBeside(script)];
}

/** The step that puts the recorded commands first. npm's own global install of the two packages has to go. */
function pathStep(record, onPath) {
  const folder = path.dirname(onPath);
  const npmPut = [path.join(folder, "node_modules"), path.join(folder, "..", "lib", "node_modules")]
    .some((root) => fs.existsSync(path.join(root, "aify-env")));
  return npmPut ? "Run `npm uninstall -g aify-env aify-wrapper` with that Node version active, then open a new shell."
    : `Put ${record.commandsDir} before ${folder} on PATH, then open a new shell.`;
}

function checkOnPath(file, name, onPath) {
  const record = readRecord(file);
  const expected = path.join(record.commandsDir, name);
  const place = placeOf(record, name, onPath);
  if (place === "ours") return [];
  if (place === "absent") {
    return onlyPathIsLeft(`${name} is not on PATH. It is at ${expected}.`,
      `Add ${record.commandsDir} to PATH, then open a new shell.`);
  }
  return place === "changed"
    ? refuse(`The install finished, but one check failed: ${onPath} is not the ${name} command the install wrote.`, TAKE_OVER)
    : onlyPathIsLeft(`PATH finds ${onPath} before ${expected}, so the old one still runs.`, pathStep(record, onPath));
}

function recordedPackage(file, name, onPath) {
  const record = readRecord(file);
  return placeOf(record, name, onPath) === "ours" ? [packageFile(record.commands[name].script)] : [];
}

const VERBS = { runnable, other, fresh, "on-path": checkOnPath, package: recordedPackage };

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [verb, ...args] = process.argv.slice(2);
  try {
    if (!VERBS[verb]) refuse("usage: stack-record.mjs runnable|other|on-path|package <stack.json> <command> <file on PATH>, or fresh <node> <npm prefix> <source>");
    for (const line of VERBS[verb](...args)) console.log(line);
  } catch (error) {
    // Anything unforeseen refuses too: a record that could not be judged is never read as "no record".
    console.error(error instanceof Refusal ? error.message : `The stack record could not be judged: ${error.message}\n  ${REPAIR}`);
    process.exitCode = error.exitCode ?? 78;
  }
}
