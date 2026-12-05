// Standalone creates only absent skills and never replaces an existing tree.
// A verified install records ~/.aify-comms/standalone-skill-placements/<client>.json, separate from Env.
import { randomUUID } from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { StandaloneSkillReceipts } from "../mcp/stdio/standalone-skill-receipts.mjs";

function stat(entry) {
  try { return fs.lstatSync(entry); }
  catch (error) { if (error.code === "ENOENT") return null; throw error; }
}

class UnownedSkillPath extends Error {}

function directory(dir, create = false) {
  const parent = path.dirname(dir);
  if (parent !== dir) directory(parent, create);
  const existing = stat(dir);
  if (!existing && create) {
    try { fs.mkdirSync(dir); }
    catch (error) { if (error.code !== "EEXIST") throw error; }
  }
  const actual = existing ?? stat(dir);
  if (actual?.isSymbolicLink()) throw new UnownedSkillPath(`linked directory: ${dir}`);
  if (!actual?.isDirectory()) throw new Error(`not a real directory: ${dir}`);
}

function snapshot(dir, prefix = "", tree = new Map()) {
  for (const name of fs.readdirSync(dir).sort()) {
    const entry = path.join(dir, name);
    const relative = path.join(prefix, name);
    const info = fs.lstatSync(entry);
    if (info.isDirectory()) {
      tree.set(relative, null);
      snapshot(entry, relative, tree);
    } else if (info.isFile() && info.nlink === 1) {
      tree.set(relative, fs.readFileSync(entry));
    } else {
      throw new UnownedSkillPath(`not a regular, unlinked skill entry: ${entry}`);
    }
  }
  return tree;
}

function sameTree(left, right) {
  return left.size === right.size && [...left].every(([name, bytes]) => {
    const other = right.get(name);
    return bytes === null ? other === null : Buffer.isBuffer(other) && bytes.equals(other);
  });
}

function installAbsent(target, tree) {
  directory(path.dirname(target));
  fs.mkdirSync(target); // exclusive: a skill appearing since the check is not ours to edit
  for (const [relative, bytes] of tree) {
    const entry = path.join(target, relative);
    directory(path.dirname(entry));
    if (bytes === null) fs.mkdirSync(entry);
    else fs.writeFileSync(entry, bytes, { flag: "wx" });
  }
}

function matchesExisting(target, existing, tree) {
  if (!existing.isDirectory()) return false;
  try { return sameTree(tree, snapshot(target)); }
  catch (error) {
    if (error instanceof UnownedSkillPath) return false;
    throw error;
  }
}

function placeSkill(source, target) {
  directory(source);
  const tree = snapshot(source);
  if (!Buffer.isBuffer(tree.get("SKILL.md"))) throw new Error("source has no regular SKILL.md");
  const existing = stat(target);
  if (existing) return matchesExisting(target, existing, tree);
  installAbsent(target, tree);
  if (!stat(target)?.isDirectory() || !sameTree(tree, snapshot(target))) throw new Error(`could not verify newly installed skill: ${target}`);
  console.log(`  Installed skill: ${target}`);
  return true;
}

function installTree(source, destination, linkedDestination) {
  directory(source);
  const names = fs.readdirSync(source).sort();
  if (!names.length) throw new Error("source has no skill trees");
  if (linkedDestination) return names.map(name => `${linkedDestination}/${name}`);
  try { directory(destination, true); }
  catch (error) {
    if (error instanceof UnownedSkillPath) return names.map(name => path.join(destination, name));
    throw error;
  }
  const unverified = [];
  for (const name of names) {
    const target = path.join(destination, name);
    if (!placeSkill(path.join(source, name), target)) unverified.push(target);
  }
  return unverified;
}

const validRevision = value => typeof value === "string" && /^[0-9a-f]{40}$/.test(value);

function publishPlacement(receipts, row, prior) {
  const file = receipts.file(row.client);
  const bytes = Buffer.from(`${JSON.stringify(row, null, 2)}\n`);
  const existing = receipts.read(row.client)?.bytes ?? null;
  if (existing ? !prior?.equals(existing) : prior !== null) throw new Error("placement record changed during installation; rerun");
  if (existing?.equals(bytes)) return;
  const temp = path.join(path.dirname(file), `.${row.client}-${randomUUID()}.tmp`);
  const fd = fs.openSync(temp, "wx", 0o600);
  let published = false;
  try {
    try {
      fs.writeFileSync(fd, bytes);
      fs.fsyncSync(fd);
    } finally { fs.closeSync(fd); }
    fs.renameSync(temp, file);
    published = true;
  } finally {
    if (!published) fs.unlinkSync(temp);
  }
}

function installStandaloneSkills([source, destination, home, client, revision, linkedDestination = ""]) {
  if (![source, home].every(value => value && path.isAbsolute(value)) || !destination
    || typeof client !== "string" || !/^[a-z][a-z0-9-]*$/.test(client) || (revision !== "" && !validRevision(revision))) {
    throw new Error("expected absolute source and home paths, a destination, a client, and a Git source revision or empty argument");
  }
  const row = { version: 1, client, destination: path.resolve(destination), revision };
  const receipts = revision ? new StandaloneSkillReceipts(home) : null;
  const prior = receipts?.read(client)?.bytes ?? null;
  const unverified = installTree(path.resolve(source), row.destination, linkedDestination);
  if (unverified.length) {
    console.warn(`  Left different or linked skills unchanged: ${unverified.map(file => JSON.stringify(file)).join("; ")}; placement record not updated; doctor will report standalone skills as unverified.`);
  } else if (!receipts) {
    console.warn("  Standalone skills are unverified: no Git source revision; no placement record written.");
  } else {
    directory(receipts.directory, true);
    publishPlacement(receipts, row, prior);
  }
}

try { installStandaloneSkills(process.argv.slice(2)); }
catch (error) {
  console.error(`  Standalone skills install incomplete: ${error.message}`);
  process.exitCode = 78;
}
