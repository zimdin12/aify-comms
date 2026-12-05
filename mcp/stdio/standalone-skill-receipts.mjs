// One standalone record per client: ~/.aify-comms/standalone-skill-placements/<client>.json.
import fs from "node:fs";
import path from "node:path";

function directoryExists(dir) {
  const parent = path.dirname(dir);
  if (parent !== dir && !directoryExists(parent)) return false;
  const info = fs.lstatSync(dir, { throwIfNoEntry: false });
  if (info && !info.isDirectory()) throw new Error("not a real directory");
  return Boolean(info);
}

/** Read the same record grammar on reinstall and in doctor. Never follow links or repair evidence. */
export class StandaloneSkillReceipts {
  constructor(home) {
    this.directory = path.join(home, ".aify-comms", "standalone-skill-placements");
  }

  file(client) {
    if (!/^[a-z][a-z0-9-]*$/.test(client)) throw new Error("invalid placement client");
    return path.join(this.directory, `${client}.json`);
  }

  read(client) {
    try {
      const file = this.file(client);
      if (!directoryExists(this.directory)) return null;
      const info = fs.lstatSync(file, { throwIfNoEntry: false });
      if (!info) return null;
      if (!info.isFile() || info.nlink !== 1) throw new Error("not a regular unlinked record");
      const bytes = fs.readFileSync(file);
      const row = JSON.parse(bytes.toString("utf8"));
      if (row?.version !== 1 || row.client !== client || typeof row.destination !== "string"
        || !path.isAbsolute(row.destination) || typeof row.revision !== "string" || !/^[0-9a-f]{40}$/.test(row.revision)
        || Object.keys(row).length !== 4) throw new Error("invalid fields");
      return { row, bytes };
    } catch { throw new Error(`standalone placement record is invalid or unreadable: ${client}`); }
  }

  list() {
    let names;
    try {
      if (!directoryExists(this.directory)) return [];
      names = fs.readdirSync(this.directory).filter(name => name.endsWith(".json")).sort();
    } catch { throw new Error("standalone placement record directory is invalid or unreadable"); }
    return names.map(name => {
      const record = this.read(path.basename(name, ".json"));
      if (!record) throw new Error("standalone placement record changed while reading");
      return record.row;
    });
  }
}
