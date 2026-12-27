#!/usr/bin/env node
// A managed run of a wrapper-backed runtime that still reaches this bridge's launcher is not run a second time here:
// the controller only marks it as delegated to the bridge inside the wrapper.

import assert from "node:assert/strict";
import { test } from "node:test";

test("launchRuntimeRun with managedViaWrapper=true returns a delegated no-op controller for codex managed", async () => {
  // Task C3: even if a stray code path reaches launchRuntimeRun for a
  // wrapper-backed managed agent, the controller must NOT contend with
  // the wrapper's child bridge (which is the real delivery actor). The
  // delegated marker resolves immediately so the bridge dispatch loop
  // can finalize the run as a pass-through.
  const { launchRuntimeRun } = await import("../runtimes.js");
  const controller = launchRuntimeRun({
    agentId: "cx-test-1",
    agentInfo: { runtime: "codex", sessionMode: "managed", runtimeConfig: {}, cwd: process.cwd() },
    run: { id: "r1", executionMode: "managed", subject: "delegated", body: "x", from: "y" },
    runtimeState: {},
    callbacks: { onEvent: () => {}, onRefs: () => {} },
    managedViaWrapper: true,
  });
  const result = await controller.promise;
  assert.equal(result.status, "delegated", `wrapper-backed managed must return delegated marker; got ${JSON.stringify(result)}`);
});

test("launchRuntimeRun with managedViaWrapper=true returns a delegated no-op controller for hermes managed", async () => {
  const { launchRuntimeRun } = await import("../runtimes.js");
  const controller = launchRuntimeRun({
    agentId: "h-test-1",
    agentInfo: { runtime: "hermes", sessionMode: "managed", runtimeConfig: {}, cwd: process.cwd() },
    run: { id: "r2", executionMode: "managed", subject: "delegated", body: "x", from: "y" },
    runtimeState: {},
    callbacks: { onEvent: () => {}, onRefs: () => {} },
    managedViaWrapper: true,
  });
  const result = await controller.promise;
  assert.equal(result.status, "delegated", `wrapper-backed hermes must return delegated marker; got ${JSON.stringify(result)}`);
});
