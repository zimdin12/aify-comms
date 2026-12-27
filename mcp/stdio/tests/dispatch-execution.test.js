#!/usr/bin/env node
import assert from "node:assert/strict";
import { isWrapperBacked, supportedExecutionModes } from "../dispatch-execution.js";

assert.deepEqual(
  supportedExecutionModes({ sessionMode: "managed", runtime: "claude-code", capabilities: ["managed-run"] }),
  [],
  "managed Claude should not be claimed by the bridge for active dispatch",
);

// A wrapper backs these, and its own bridge claims their runs. If the main bridge claimed them too, both would race for
// the same run.
for (const runtime of ["codex", "hermes", "claude-code"]) {
  assert.equal(isWrapperBacked(runtime), true, runtime);
  assert.deepEqual(
    supportedExecutionModes({ sessionMode: "managed", runtime, capabilities: ["native-managed-run", "managed-run"] }),
    [],
    `the main bridge must leave managed ${runtime} to its wrapper`,
  );
}
for (const runtime of ["opencode", "pi", "generic", ""]) assert.equal(isWrapperBacked(runtime), false, runtime);

assert.deepEqual(
  supportedExecutionModes({ sessionMode: "managed", runtime: "pi", capabilities: [] }),
  ["managed"],
  "managed Pi should claim by runtime adapter support even if persisted capabilities are stale/missing",
);

assert.deepEqual(
  supportedExecutionModes({ sessionMode: "resident", runtime: "pi", capabilities: ["resident-run"] }),
  [],
  "resident Pi must not be claimable; OMP is single-client and uses managed RPC",
);

assert.deepEqual(
  supportedExecutionModes({ sessionMode: "resident", runtime: "opencode", capabilities: ["resident-run"] }),
  [],
  "resident OpenCode must not be claimable until a real multi-client resident surface exists",
);

// 2026-06-03 fabricated-reply fix: resident CODEX is claimed by its main bridge
// (its in-process bridge is the delivery surface), but resident HERMES must NOT
// be — its channel-sidecar delivery loop (hermes-managed-host.js) is the sole
// claimer. A resident hermes main bridge claiming the run would route it through
// ChannelDelegatedController and auto-mirror the "channel/resident dispatch
// delegated…" summary as a fabricated reply (no real turn, nothing in the TUI).
assert.deepEqual(
  supportedExecutionModes({ sessionMode: "resident", runtime: "codex", capabilities: ["resident-run"] }),
  ["resident"],
  "resident Codex IS claimable by its main bridge (in-process delivery surface)",
);

assert.deepEqual(
  supportedExecutionModes({ sessionMode: "resident", runtime: "hermes", capabilities: ["resident-run"] }),
  [],
  "resident Hermes must NOT be claimed by the main bridge — its channel-sidecar loop owns delivery (prevents the ChannelDelegatedController fabricated reply)",
);

console.log("dispatch-execution.test.js: all assertions passed");
