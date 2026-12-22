// Copies a folder, file by file. Not fs.cpSync: on Windows its recursive copy crashes the process, or writes to a
// garbled folder, when a path has a letter outside ASCII (tests/a-copy-works-under-any-user-name.test.js).
//
// A linked file or folder is copied as what it links to. A link whose target is gone is left out, and the paths left
// out are returned for the caller to name. Anything else that cannot be copied throws.

import fs from "node:fs";
import path from "node:path";

export function copyTree(from, to) {
  const names = fs.readdirSync(from);
  const deadLinks = [];
  fs.mkdirSync(to, { recursive: true });
  for (const name of names) {
    const [source, target] = [path.join(from, name), path.join(to, name)];
    const found = fs.statSync(source, { throwIfNoEntry: false });
    if (!found && fs.lstatSync(source).isSymbolicLink()) deadLinks.push(source);
    else if (found?.isDirectory()) deadLinks.push(...copyTree(source, target));
    else fs.copyFileSync(source, target);
  }
  return deadLinks;
}
