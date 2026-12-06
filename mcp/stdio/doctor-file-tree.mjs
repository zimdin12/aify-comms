import fs from "node:fs";
import path from "node:path";

function checkDirectory(dir) {
  const parent = path.dirname(dir);
  if (parent !== dir && !checkDirectory(parent)) return false;
  const info = fs.lstatSync(dir, { throwIfNoEntry: false });
  if (info && !info.isDirectory()) throw new Error(`not a real directory: ${dir}`);
  return Boolean(info);
}

/** Read exact file bytes without following linked roots or entries. */
export function readDoctorFileTree(dir) {
  if (!checkDirectory(dir)) return null;
  const files = new Map();
  function visit(base, prefix = "") {
    for (const entry of fs.readdirSync(base).sort()) {
      const key = `${prefix}${entry}`;
      const file = path.join(base, entry), info = fs.lstatSync(file);
      if (info.isDirectory()) visit(file, `${key}/`);
      else if (info.isFile() && info.nlink === 1) files.set(key, fs.readFileSync(file));
      else throw new Error(`not a regular unlinked entry: ${file}`);
    }
  }
  visit(dir);
  return files;
}

/** Read only named files, without visiting unrelated directory entries. */
export function readDoctorFiles(root, names) {
  const files = new Map();
  for (const name of names) {
    const parts = name.split("/");
    if (parts.some(part => !part || part === "." || part === ".." || /[\\:]/.test(part))) {
      throw new Error(`invalid relative file path: ${JSON.stringify(name)}`);
    }
    const file = path.join(root, ...parts);
    if (!checkDirectory(path.dirname(file))) continue;
    const info = fs.lstatSync(file, { throwIfNoEntry: false });
    if (!info) continue;
    if (!info.isFile() || info.nlink !== 1) throw new Error(`not a regular unlinked entry: ${file}`);
    files.set(name, fs.readFileSync(file));
  }
  return files;
}

/** Compare snapshots; a missing destination has none of the expected files. */
export function compareDoctorFileTrees(expected, actual) {
  const missing = [], changed = [], extra = [];
  for (const [file, bytes] of expected) {
    if (!actual?.has(file)) missing.push(file);
    else if (!actual.get(file).equals(bytes)) changed.push(file);
  }
  for (const file of actual?.keys() ?? []) if (!expected.has(file)) extra.push(file);
  return { missing, changed, extra };
}
