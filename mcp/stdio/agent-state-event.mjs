#!/usr/bin/env node
// agent-state-event.mjs <turn-start|turn-end|blocked|unblocked>
// agent-state-event.mjs turn-end --claude-native-end
// agent-state-event.mjs resident-started claude < native-SessionStart.json
//
// Hooks post turn state to Env's loopback descriptor, without Comms credentials. The native Claude
// end also leaves an immutable record until a receipt; other edges keep the direct post only.
// Native Claude ends and startup read bounded JSON. Even a missing payload closes a native turn.

import path from "node:path";
import fs from "node:fs";
import os from "node:os";
import { fileURLToPath } from "node:url";
import { ClaudeTurnOutbox, validTurnIdentity, validTurnInstance } from "./claude-turn-outbox.mjs";

const EVENTS = new Set(["turn-start", "turn-end", "blocked", "unblocked"]);

const TIMEOUT_MS = 2000;
const HOOK_INPUT_MAX_BYTES = 64 * 1024;
const SESSION_ID_MAX_BYTES = 1024;
// This process's start on the WALL clock, in microseconds: the fallback when the hook command passed no
// shell time, on the same clock as $EPOCHREALTIME.
const STARTED_AT_US = Date.now() * 1000;

/**
 * When the hook fired, in host microseconds. The hooks run in the background, so two events can reach
 * aify-env out of order, and it applies them by this time. The hook command passes the shell's
 * `$EPOCHREALTIME` as AIFY_HOOK_FIRED_AT,
 * seconds with six decimals behind a `.` or a locale `,`, taken before `node` starts. It is parsed as
 * text so no microsecond is lost to a float.
 */
export function hookFiredAtUs(env = process.env, fallback = STARTED_AT_US) {
  // Up to NINE decimals: under dash the hook command falls back to GNU `date +%s.%N`, nanoseconds.
  const match = String(env.AIFY_HOOK_FIRED_AT || "").trim().match(/^(\d+)(?:[.,](\d{1,9}))?$/);
  if (!match) return fallback;
  const us = Number(match[1]) * 1_000_000 + Number((match[2] || "").slice(0, 6).padEnd(6, "0"));
  return us > 0 && Number.isSafeInteger(us) ? us : fallback;
}

/** Descriptor-only routing, reread for every event. No service resolver or credential enters this post. */
export async function postEnvAgentState(kind, { env = process.env, firedAtUs = hookFiredAtUs(env) } = {}) {
  const event = turnEvent(kind, env, firedAtUs);
  if (!event) return false;
  try {
    const response = await sendTurnEvent(event, descriptorEndpoint(env, event.instance));
    await response?.body?.cancel();
    return response?.ok ?? false;
  } catch { return false; }
}

function turnEvent(kind, env, firedAtUs = hookFiredAtUs(env)) {
  const event = { agentId: String(env.AIFY_AGENT_ID || "").trim(), instance: env.AIFY_ENV_INSTANCE,
    lifetime: env.AIFY_LIFETIME, kind, firedAtUs };
  return EVENTS.has(kind) && validTurnIdentity(event) ? event : null;
}

function sendTurnEvent({ agentId, instance, lifetime, kind, firedAtUs, failure }, endpoint) {
  if (!endpoint) return null;
  return fetch(new URL(`/agents/${encodeURIComponent(agentId)}/turn-event`, endpoint), {
    method: "POST", headers: { "content-type": "application/json" },
    body: JSON.stringify({ instance, lifetime, kind, firedAtUs, failure }),
    redirect: "manual", credentials: "omit", signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

const OBSOLETE = new Set(["out-of-order", "not-current", "wrong-instance"]);

// One destination per pass, resolved when the first record is sent and reread on the next pass.
// A replay's receiver is the channel's launch instance, not the instance inside the event.
export function claudeTurnEndPoster(receiverInstance, env = process.env) {
  let endpoint;
  return async event => {
    if (!validTurnIdentity(event) || event.kind !== "turn-end") return { outcome: "pending", reason: "invalid-event" };
    if (endpoint === undefined) {
      try { endpoint = descriptorEndpoint(env, receiverInstance); }
      catch { endpoint = null; }
    }
    if (!endpoint) return { outcome: "pending", reason: "no-descriptor" };
    return postClaudeTurnEnd(event, endpoint);
  };
}

async function postClaudeTurnEnd(event, endpoint) {
  let response;
  try { response = await sendTurnEvent(event, endpoint); }
  catch { return { outcome: "pending", reason: "no-response" }; }
  const body = await response.json().catch(() => null);
  if (body?.agentId !== event.agentId) return { outcome: "pending", reason: `no-receipt-${response.status}` };
  const reason = typeof body.reason === "string" && /^[a-z][a-z:-]{0,63}$/.test(body.reason) ? body.reason : "unrecognised";
  if (response.status === 200 && body.applied === true) return { outcome: "applied", reason };
  if (response.status === 409 && body.applied === false && OBSOLETE.has(reason)) return { outcome: "obsolete", reason };
  return { outcome: "pending", reason };
}

async function postNativeClaudeEnd(event) {
  if (!event) return;
  const outbox = new ClaudeTurnOutbox();
  const file = outbox.remember(event);
  const { outcome } = await claudeTurnEndPoster(event.instance)(event);
  if (file && (outcome === "applied" || outcome === "obsolete")) outbox.retire(file);
}

/** Reread the descriptor, keeping the raw endpoint guard ahead of URL normalization. */
function descriptorEndpoint(env, instance) {
  if (!validTurnInstance(instance)) return null;
  const home = process.platform === "win32" ? env.USERPROFILE : env.HOME;
  const descriptor = JSON.parse(fs.readFileSync(path.join(home || os.homedir(), ".aify", "env", `${instance}.json`), "utf8"));
  if (!descriptor || typeof descriptor !== "object" || Array.isArray(descriptor)
      || descriptor.instance !== instance || !Number.isSafeInteger(descriptor.pid) || descriptor.pid <= 0
      || typeof descriptor.startedAt !== "string" || Number.isNaN(Date.parse(descriptor.startedAt))
      || typeof descriptor.url !== "string") return null;
  if (!/^http:\/\/127\.0\.0\.1:[1-9][0-9]{0,4}$/.test(descriptor.url)) return null;
  return new URL(descriptor.url);
}

/** Native startup provenance is a separate env-only acknowledgment, never a turn event. */
export async function postEnvResidentStarted(harness, payload, { env = process.env } = {}) {
  const instance = env.AIFY_ENV_INSTANCE;
  const lifetime = env.AIFY_LIFETIME;
  const agentId = env.AIFY_AGENT_ID;
  // ASYMMETRY(claude): only its native SessionStart hook is supported in this stage.
  if (harness !== "claude" || instance !== "residents" || typeof agentId !== "string"
      || !agentId || agentId.trim() !== agentId
      || typeof lifetime !== "string"
      || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(lifetime)
      || !payload || typeof payload !== "object" || Array.isArray(payload)
      || payload.hook_event_name !== "SessionStart" || typeof payload.session_id !== "string"
      || !payload.session_id.trim() || Buffer.byteLength(payload.session_id) > SESSION_ID_MAX_BYTES) return false;
  try {
    const endpoint = descriptorEndpoint(env, instance);
    if (!endpoint) return false;
    const response = await fetch(new URL(`/agents/${encodeURIComponent(agentId)}/resident-started`, endpoint), {
      method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ instance, lifetime, harness, producer: "SessionStart", sessionId: payload.session_id }),
      redirect: "manual", credentials: "omit", signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    await response.body?.cancel();
    return response.ok;
  } catch { return false; }
}

/** A turn event goes to aify-env only, which owns turns since the 0.9.8 switch (0.9.9 S2). */
export async function postAgentState(event) {
  return postEnvAgentState(event);
}

const isEntrypoint = (() => {
  try {
    return Boolean(process.argv[1]) && fileURLToPath(import.meta.url) === path.resolve(process.argv[1]);
  } catch {
    return false;
  }
})();

/** Only EOF completes native hook evidence; oversized, broken or stalled input fails closed. */
function readNativeHookPayload() {
  return new Promise(resolve => {
    const chunks = [];
    let bytes = 0;
    const finish = payload => {
      clearTimeout(timer);
      process.stdin.removeListener("data", onData);
      process.stdin.removeListener("end", onEnd);
      process.stdin.removeListener("error", onError);
      process.stdin.pause();
      resolve(payload);
    };
    const onData = chunk => {
      bytes += chunk.length;
      if (bytes > HOOK_INPUT_MAX_BYTES) finish(null);
      else chunks.push(chunk);
    };
    const onEnd = () => {
      try { finish(JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(Buffer.concat(chunks)))); }
      catch { finish(null); }
    };
    const onError = () => finish(null);
    const timer = setTimeout(() => finish(null), TIMEOUT_MS);
    process.stdin.on("data", onData);
    process.stdin.once("end", onEnd);
    process.stdin.once("error", onError);
  });
}

if (isEntrypoint) {
  setTimeout(() => process.exit(0), TIMEOUT_MS + 500).unref();
  if (process.argv[2] === "resident-started") {
    readNativeHookPayload().then(payload => postEnvResidentStarted(process.argv[3], payload))
      .finally(() => process.exit(0));
  } else if (process.argv[2] === "turn-end" && process.argv[3] === "--claude-native-end") {
    // ASYMMETRY(claude): one stamped end, with an optional masked reason older hosts ignore.
    const event = turnEvent("turn-end", process.env);
    readNativeHookPayload().then(async payload => {
      if (!event || payload?.hook_event_name !== 'StopFailure') return postNativeClaudeEnd(event);
      const module = await import('./claude-failure.mjs').catch(() => null);
      if (!module) return postNativeClaudeEnd(event);
      const notice = module.failureRecord(event, payload);
      if (!notice) return; // A child's failure ends neither the parent's turn nor its work.
      await Promise.allSettled([
        postNativeClaudeEnd({ ...event, failure: notice.text }),
        module.failureNotices()?.send(notice),
      ]);
    }).finally(() => process.exit(0));
  } else {
    process.stdin.on("data", () => {});
    process.stdin.on("error", () => {});
    postAgentState(process.argv[2]).finally(() => process.exit(0));
  }
}
