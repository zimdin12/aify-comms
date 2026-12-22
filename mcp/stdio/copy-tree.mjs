// Copies a folder, file by file. Not fs.cpSync: on Windows its recursive copy ends the process, or writes to a garbled
// folder, when a path has a letter outside ASCII (tests/a-copy-works-under-any-user-name.test.js). A linked file or
// folder is copied as what it links to. Throws on the first thing it cannot copy.

import fs from "node:fs";
import path from "node:path";

export function copyTree(from, to) {
  const names = fs.readdirSync(from);
  fs.mkdirSync(to, { recursive: true });
  for (const name of names) {
    const [source, target] = [path.join(from, name), path.join(to, name)];
    if (fs.statSync(source).isDirectory()) copyTree(source, target);
    else fs.copyFileSync(source, target);
  }
}
