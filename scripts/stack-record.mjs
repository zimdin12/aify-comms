#!/usr/bin/env node
// Reads the stack record, `stack.json`: which Node, aify-env and commands aify-env's install put on this host.
// The format is aify-env's docs/STACK-INSTALL-v1.md; aify-env writes it, this only reads.
//
//   stack-record.mjs <verb> <stack.json> <command> <the file PATH finds for it, or ""> [take-over]
//     runnable   may the recorded aify-env run the install? 0: prints its Node and its install step, a line each.
//                `take-over`: also when the command file changed, because that install moves it to a backup folder.
//     on-path    after an install: is the file on PATH the recorded command? 0: yes.
//     package    prints the recorded package's package.json when the file on PATH is the recorded command, else nothing.
//   78 is no, with the reason and the step that fixes it on stderr. on-path answers 79 when only PATH is wrong.
//
// IT RUNS BEFORE ANY DEPENDENCY IS INSTALLED (chain-handoff.sh, components.sh), so it imports nothing from
// node_modules. aify-wrapper has its own reader; the examples aify-env ships, docs/stack-install-v1-examples.json, hold
// both to the same verdicts. It never runs a command to learn what it is: a bare `aify-env` starts the host tier.

import { createHash } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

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

const UPDATE = "Run `./install.sh` in a current clone of aify-env, then rerun this.";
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

const packageFile = (command) => path.join(path.dirname(path.dirname(command.script)), "package.json");
/** How to update a recorded package. One outside the stack's folder is a linked checkout, a developer's own. */
function updateOf(file, command) {
  const inside = path.relative(path.dirname(file), command.script);
  return inside.startsWith("..") || path.isAbsolute(inside)
    ? `It is a linked checkout: update ${path.dirname(packageFile(command))} (git pull), then rerun this.` : UPDATE;
}

/** The recorded aify-env, checked as far as reading can: its files are there and its version is new enough. */
function runnable(file, name, onPath, takeOver) {
  const record = readRecord(file);
  const command = record.commands[name];
  if (!command) refuse(`The stack record ${file} names no ${name}. Nothing was installed.`, UPDATE);
  if (command.type !== "node") refuse(`The stack record ${file} says ${name} is run by ${command.type}, not node. Nothing was installed.`, UPDATE);
  if (placeOf(record, name, onPath) === "changed" && takeOver !== "take-over") {
    refuse(`${onPath} is not the ${name} command the install wrote. Nothing was installed.`,
      "Rerun this with --take-over-commands, which moves that file to a backup folder and writes the command again.");
  }
  const step = path.join(path.dirname(command.script), "aify-env-install.mjs");
  for (const [what, place] of [["Node", record.node.path], [name, command.script], [`${name} install step`, step]]) {
    if (!fs.statSync(place, { throwIfNoEntry: false })?.isFile()) {
      refuse(`The recorded ${what} is missing: ${place}. Nothing was installed.`, what === "Node" ? UPDATE : updateOf(file, command));
    }
  }
  let version = "";
  try { version = String(JSON.parse(fs.readFileSync(packageFile(command), "utf8")).version || ""); } catch { /* Refused below. */ }
  const order = compareVersions(version, MINIMUM_AIFY_ENV_VERSION);
  if (order === null || order < 0) {
    refuse(`The recorded aify-env is ${version || "of an unknown version"}, and aify-comms needs ${MINIMUM_AIFY_ENV_VERSION} or newer: ${path.dirname(packageFile(command))}. Nothing was installed.`, updateOf(file, command));
  }
  return [record.node.path, step];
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
    ? refuse(`The install finished, but one check failed: ${onPath} is not the ${name} command the install wrote.`, "Move that file away and rerun this.")
    : onlyPathIsLeft(`PATH finds ${onPath} before ${expected}, so the old one still runs.`, pathStep(record, onPath));
}

function recordedPackage(file, name, onPath) {
  const record = readRecord(file);
  return placeOf(record, name, onPath) === "ours" ? [packageFile(record.commands[name])] : [];
}

const VERBS = { runnable, "on-path": checkOnPath, package: recordedPackage };

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  const [verb, ...args] = process.argv.slice(2);
  try {
    if (!VERBS[verb]) refuse("usage: stack-record.mjs runnable|on-path|package <stack.json> <command> <file on PATH>");
    for (const line of VERBS[verb](...args)) console.log(line);
  } catch (error) {
    // Anything unforeseen refuses too: a record that could not be judged is never read as "no record".
    console.error(error instanceof Refusal ? error.message : `The stack record could not be judged: ${error.message}\n  ${REPAIR}`);
    process.exitCode = error.exitCode ?? 78;
  }
}
