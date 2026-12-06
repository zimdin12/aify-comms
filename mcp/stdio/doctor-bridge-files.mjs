import { execFileSync } from "node:child_process";
import path from "node:path";
import { compareDoctorFileTrees, readDoctorFiles } from "./doctor-file-tree.mjs";
import { BRIDGE_RUNTIME_EXCLUDE_PATHS } from "./doctor-predicates.js";

const bridge = "mcp/stdio";
const prefix = `${bridge}/`;
const excluded = [...BRIDGE_RUNTIME_EXCLUDE_PATHS, `${bridge}/node_modules`];
const fix = "Re-run `bash install.sh --client <runtime>` from the intended checkout to repair the installed bridge.";

function trackedRuntimeFiles(repo) {
  const listing = execFileSync("git", ["ls-files", "--cached", "-z", "--", bridge], {
    cwd: repo, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"],
  });
  const files = listing.split("\0").filter(Boolean).filter(file =>
    file.startsWith(prefix) && !excluded.some(dir => file === dir || file.startsWith(`${dir}/`)));
  return [...new Set(files.map(file => file.slice(prefix.length)))];
}

/** Compare tracked runtime files with their working-tree bytes, not the marker or runtime-generated data. */
export function installedBridgeFilesVerdict({ repo, installed }) {
  try {
    const names = trackedRuntimeFiles(repo);
    if (!names.length) throw new Error("checkout has no tracked bridge runtime files");
    const expected = readDoctorFiles(path.join(repo, bridge), names);
    const missingSource = names.filter(file => !expected.has(file));
    if (missingSource.length) throw new Error(`tracked checkout files missing: ${missingSource.map(file => JSON.stringify(file)).join(", ")}`);
    const actual = readDoctorFiles(installed, names);
    const { missing, changed } = compareDoctorFileTrees(expected, actual);
    const detail = Object.entries({ missing, changed }).filter(([, files]) => files.length)
      .map(([kind, files]) => `${kind}: ${files.map(file => JSON.stringify(file)).join(", ")}`).join("; ");
    if (detail) return { ok: false, code: "stale", detail: `Installed bridge differs from checkout (${detail}).`, fix };
    return { ok: true, code: "ok", detail: `${expected.size} tracked bridge files match the checkout byte for byte.`, fix: "" };
  } catch (error) {
    return { ok: false, code: "unverified", detail: `Could not compare installed bridge files: ${error.message}`, fix };
  }
}
