#!/usr/bin/env node
// A test-only commit does not demand a reinstall, because its remedy reaps the fleet.
//
// `bridge-installed` counts commits since the installed marker that touched `mcp/stdio`. It counted
// commits that touched ONLY `mcp/stdio/tests`. install.sh copies the whole directory into
// ~/.aify-comms -- 349 test files when this was written -- and nothing ever executes them from there;
// every suite runs from the checkout. So such a commit cannot change one byte the bridge runs.
//
// WHAT MAKES THIS WORTH FIXING RATHER THAN NOTING is the remedy attached to the red. The check's fix
// line is "re-run install.sh AND relaunch the wrappers", and relaunching the environment bridge reaps
// its managed workers. A test-only commit could therefore ask an operator to kill a working fleet for
// a change with no runtime effect -- from a check whose own documentation says it must not cry wolf.
//
// This is the FOURTH instance of the class already documented beside SERVICE_RUNTIME_EXCLUDE_PATHS,
// which excludes `service/tests` for exactly the same reason and was itself "found by the fix flagging
// its OWN commit". The rule was never carried across to the bridge.
//
// Named commits on the current history pin both sides of the exclusion. Missing history in a
// full clone must fail, so a rewrite cannot silently turn these checks off.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { dirname, join } from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";

import { BRIDGE_RUNTIME_EXCLUDE_PATHS } from "../doctor-predicates.js";

const REPO = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

const git = (args) =>
  execFileSync("git", args, { cwd: REPO, encoding: "utf8", stdio: ["ignore", "pipe", "ignore"] }).trim();

/** The pathspec doctor.js builds: the bridge directory, minus the excluded ones. */
function bridgePathspec() {
  return ["mcp/stdio", ...BRIDGE_RUNTIME_EXCLUDE_PATHS.map((p) => `:(exclude)${p}`)];
}

// ── the list itself ────────────────────────────────────────────────────────────────────────────
{
  assert.ok(Array.isArray(BRIDGE_RUNTIME_EXCLUDE_PATHS), "the exclude list is gone");
  assert.ok(
    BRIDGE_RUNTIME_EXCLUDE_PATHS.includes("mcp/stdio/tests"),
    "the bridge test directory is counted as runtime again, so a test-only commit demands a wrapper "
    + "relaunch that reaps managed workers",
  );
  // Opt-OUT, deliberately: a new directory under mcp/stdio should default to runtime and demand a
  // reinstall. An exclude list that grew to cover most of the tree would be a false green.
  assert.ok(BRIDGE_RUNTIME_EXCLUDE_PATHS.length < 5, "the exclusion has widened past a reasoned few");
}

function hasCommit(revision) {
  try {
    git(["rev-parse", "--verify", "--quiet", `${revision}^{commit}`]);
    return true;
  } catch (error) {
    if (error.status !== 1) throw error;
    return false;
  }
}

for (const [name, commit, expected] of [
  ["bridge test-only commit is excluded", "feadc901ae563540afbd70d5aa2ecc628cee08ac", 0],
  ["bridge runtime commit still counts", "97461baee326ec8df459096b728ba0f0008618f5", 1],
]) {
  test(name, t => {
    const missing = [commit, `${commit}^`].find(revision => !hasCommit(revision));
    if (missing) {
      if (git(["rev-parse", "--is-shallow-repository"]) === "true") {
        return t.skip(`shallow repository: ${missing} is not available`);
      }
      assert.fail(`full repository is missing bridge history witness ${missing}`);
    }
    const range = `${commit}^..${commit}`;
    assert.equal(Number(git(["rev-list", "--count", range, "--", "mcp/stdio"])), 1,
      `${commit} must touch mcp/stdio before filtering`);
    assert.equal(Number(git(["rev-list", "--count", range, "--", ...bridgePathspec()])), expected,
      `${commit} must ${expected ? "still count" : "be excluded"} after filtering bridge test paths`);
  });
}
