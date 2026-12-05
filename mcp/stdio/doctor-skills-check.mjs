import fs from "node:fs";
import path from "node:path";
import { readInstalledSkillPlacements } from "aify-env/client/installed-skills";
import { skillsInstallVerdict } from "./doctor-predicates.js";
import { SERVICE_NAME } from "./service-name.mjs";
import { StandaloneSkillReceipts } from "./standalone-skill-receipts.mjs";

// Standalone installs the runtime mirror root; Env records each skill's destination within it.
const mirrors = new Map([["claude", ".claude"], ["codex", ".agents"], ["hermes", ".agents"]]);
function mirrorRoot(repo, client) {
  const mirror = mirrors.get(client);
  if (!mirror) throw new Error("placement names an unsupported client");
  return path.join(repo, mirror, "skills");
}

function recordedSkills(repo, home) {
  const standalone = new StandaloneSkillReceipts(home).list();
  const guided = readInstalledSkillPlacements({ home }) ?? [];
  const candidates = [];
  for (const { client, destination: root } of standalone) {
    const source = mirrorRoot(repo, client);
    const skills = fs.readdirSync(source).sort();
    if (!skills.length) throw new Error(`checkout has no skills in ${source}`);
    for (const skill of skills) candidates.push({ source: path.join(source, skill), destination: path.join(root, skill) });
  }
  for (const { service, client, destination } of guided) {
    if (service !== SERVICE_NAME) continue;
    candidates.push({ source: path.join(mirrorRoot(repo, client), path.basename(destination)), destination });
  }
  return candidates.filter((row, i) => !candidates.slice(0, i).some(other =>
    path.relative(row.destination, other.destination) === "" && path.relative(row.source, other.source) === ""));
}

function checkDirectory(dir) {
  const parent = path.dirname(dir);
  if (parent !== dir && !checkDirectory(parent)) return false;
  const info = fs.lstatSync(dir, { throwIfNoEntry: false });
  if (info && !info.isDirectory()) throw new Error(`not a real directory: ${dir}`);
  return Boolean(info);
}

function readTree(dir) {
  if (!checkDirectory(dir)) return null;
  const files = new Map();
  function visit(base, prefix = "") {
    for (const entry of fs.readdirSync(base).sort()) {
      const file = path.join(base, entry), key = `${prefix}${entry}`, info = fs.lstatSync(file);
      if (info.isDirectory()) visit(file, `${key}/`);
      else if (info.isFile() && info.nlink === 1) files.set(key, fs.readFileSync(file));
      else throw new Error(`not a regular unlinked skill entry: ${file}`);
    }
  }
  visit(dir);
  return files;
}

function compareSkills(targets) {
  const missing = [], differing = [];
  let total = 0;
  for (const { source, destination } of targets) {
    const expected = readTree(source);
    if (!expected?.has("SKILL.md")) throw new Error(`checkout has no regular SKILL.md at ${source}`);
    total += expected.size;
    let actual;
    try { actual = readTree(destination); }
    catch { differing.push(destination); continue; }
    const root = path.dirname(destination), skill = path.basename(destination);
    const label = file => `${root}:${skill}/${file}`;
    for (const [file, bytes] of expected) {
      if (!actual?.has(file)) missing.push(label(file));
      else if (!actual.get(file).equals(bytes)) differing.push(label(file));
    }
    for (const file of actual?.keys() ?? []) if (!expected.has(file)) differing.push(label(file));
  }
  const dest = [...new Set(targets.map(row => path.dirname(row.destination)))].join(", ");
  return skillsInstallVerdict({ missing, differing, total, dest });
}

/** Judge placement evidence and then present bytes, never runtime home presence or source stamps. */
export function installedSkillsVerdict({ repo, home }) {
  const fix = "Rerun the aify-comms installer for the client that uses these skills.";
  try {
    const targets = recordedSkills(repo, home);
    if (!targets.length) return { ok: false, code: "not-installed", detail: "No record of where aify-comms skills were placed.", fix };
    return compareSkills(targets);
  } catch (error) {
    return { ok: false, code: "unverified", detail: `Could not verify aify-comms skill placements: ${error.message}`, fix };
  }
}
