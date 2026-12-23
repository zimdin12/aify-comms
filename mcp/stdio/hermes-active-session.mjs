// Following an agent's own hermes conversation: which one a launch resumes, waiting until the gateway lists it before
// work is delivered, and keeping the saved id true while the agent runs. WHICH conversation is the agent's own is
// decided in hermes-own-session.mjs, and only there.
//
// ATTACH TIMING LIVES HERE, and that is an ownership decision rather than a mechanical one.
// `ATTACH_WAIT_MS` and `ATTACH_POLL_MS` have readers on both sides — `deliverRun` and `runPollCycle` still
// read them — but how long to wait for a session to become attachable IS a session concept, so this module
// owns them and the host imports them back. `TMP_DIR` had the identical two-sided shape and went the other
// way, to the neutral `hermes-env.mjs`, because a temp directory is environment identity and nothing to do
// with sessions. Two-sided readership means a constant needs a deliberate owner; it does not say which one.
//
// DEPLOYMENT: host code. Inert until `install.sh` is re-run and the wrappers relaunch.

import fs from "fs";
import path from "path";

import { clearSessionMarker, isUsableSessionId, readSessionIdMarker, writeSessionIdMarker } from "./hermes-endpoint.js";
import { TMP_DIR } from "./hermes-env.mjs";
import { AIFY_SERVER_URL, makeAifyHttpCall } from "./aify-http.mjs";
import { setTimeout as sleep } from "node:timers/promises";
import { openGatewayWsClient } from "./hermes-gateway.mjs";
import {
  buildSessionActiveListFrame,
  buildSessionListFrame,
  buildSessionResumeFrame,
  isSessionGoneError,
  pickSessionRowById,
  rowRealId,
  rowResumeKey,
} from "./hermes-gateway-protocol.js";
import { keepLeftSession, ownSessionId, ownSessionIds, ownSessionRow } from "./hermes-own-session.mjs";

export const ATTACH_WAIT_MS = Math.max(2000, Number(process.env.AIFY_HERMES_ATTACH_WAIT_MS || 25000));
export const ATTACH_POLL_MS = Math.max(100, Number(process.env.AIFY_HERMES_ATTACH_POLL_MS || 750));

/**
 * The live id to deliver to: the agent's own conversation, once the gateway lists it. Null when it does not within
 * `deadlineMs`: the TUI is still starting, or it is not a client of this gateway. The caller asks again.
 */
export async function waitForActiveSession({
  wsClient,
  agentId,
  nextId,
  tempDir = TMP_DIR,
  activeSessionFile = process.env.AIFY_HERMES_ACTIVE_SESSION_FILE,
  deadlineMs = ATTACH_WAIT_MS,
  intervalMs = ATTACH_POLL_MS,
  sleepImpl = sleep,
  now = Date.now,
  readMarker = readSessionIdMarker,
  log = (msg) => console.error(msg),
} = {}) {
  const deadline = now() + deadlineMs;
  for (let attempts = 1; ; attempts += 1) {
    let listed = null;
    try {
      listed = await wsClient.request(buildSessionActiveListFrame({ id: nextId(), currentSessionId: "" }));
    } catch (err) {
      // A gateway hiccup is "not ready yet", within the deadline.
      if (attempts === 1) log(`[hermes-managed-host] session.active_list error while awaiting attach: ${err?.message || String(err)}`);
    }
    // Read per attempt: the TUI writes the id of a new conversation while this waits.
    const row = ownSessionRow(listed, agentId, { activeSessionFile, tempDir, readMarker });
    if (row) {
      if (attempts > 1) log(`[hermes-managed-host] '${agentId}': its conversation is listed after ${attempts} poll(s); delivering.`);
      return rowRealId(row);
    }
    if (now() >= deadline) return null;
    if (attempts === 1) {
      const own = ownSessionId(agentId, { activeSessionFile, tempDir, readMarker });
      log(`[hermes-managed-host] '${agentId}': ${own ? `its conversation ${own} is not listed yet` : "it has no conversation yet"}; waiting up to ${deadlineMs}ms.`);
    }
    await sleepImpl(intervalMs);
  }
}


function defaultWriteActiveSessionFile(filePath, sessionId) {
  const p = String(filePath || "").trim();
  const sid = String(sessionId || "").trim();
  if (!p || !sid) return;
  fs.mkdirSync(path.dirname(p), { recursive: true });
  fs.writeFileSync(p, JSON.stringify({ session_id: sid }), { mode: 0o600 });
}

/**
 * Leave the agent's conversation behind: keep its id, then remove it from both places that name it. After a Reset nothing
 * is delivered into the old conversation before the TUI has opened the new one; after a removal a new agent with the same
 * id doesn't get it.
 * @returns {string} the file the id is kept in, or "" when there was no conversation
 */
export function leaveOwnSession(agentId, {
  activeSessionFile = process.env.AIFY_HERMES_ACTIVE_SESSION_FILE, tempDir = TMP_DIR, readMarker = readSessionIdMarker,
  clearMarker = clearSessionMarker, keepLeft = keepLeftSession, reason = "a fresh conversation was asked for",
} = {}) {
  let kept = "";
  for (const left of ownSessionIds(agentId, { activeSessionFile, tempDir, readMarker })) kept = keepLeft(agentId, left, reason);
  clearMarker(agentId, tempDir);
  if (activeSessionFile) fs.rmSync(activeSessionFile, { force: true });
  return kept;
}

/**
 * Whether hermes still has a conversation, and the id to resume it by. `gone` only when hermes itself says that it does
 * not exist: not being listed is no proof (hermes lists a conversation from before its 1.0.7 gateway only once it was
 * opened, and opening it is what `session.resume` does), and neither is an answer that never came.
 * @returns {Promise<{resumeId: string, how: string, gone?: string}>}
 */
async function lookUpSession(client, saved) {
  let id = 1;
  for (const [frame, how] of [[buildSessionListFrame, "listed"], [buildSessionActiveListFrame, "live"]]) {
    const row = pickSessionRowById(await client.request(frame({ id: id++ })).catch(() => null), saved);
    if (row) return { resumeId: rowResumeKey(row), how };
  }
  try {
    const opened = await client.request(buildSessionResumeFrame({ id: id++, sessionId: saved }));
    // hermes answers with the conversation's latest part when it was compressed.
    return { resumeId: String(opened?.stored_session_id || opened?.session_key || opened?.resumed || saved), how: "opened" };
  } catch (error) {
    if (isSessionGoneError(error)) return { resumeId: "", how: "gone", gone: error?.message || "session not found" };
    return { resumeId: saved, how: `not checked: ${error?.message || error}` };
  }
}

/**
 * `resolve-session <agent> [--explicit <id>]`: the conversation a launch resumes, as one line on stdout, or an empty line
 * for a fresh start. Everything else goes to stderr. The launcher runs it once, before the TUI.
 */
export async function runResolveSessionCli(agentId, deps = {}) {
  const {
    out = (s) => process.stdout.write(s),
    err = (s) => process.stderr.write(s),
    openClient = openGatewayWsClient,
    readMarker = readSessionIdMarker,
    writeMarker = writeSessionIdMarker,
    clearMarker = clearSessionMarker,
    keepLeft = keepLeftSession,
    writeActiveSessionFile = defaultWriteActiveSessionFile,
    tempDir = TMP_DIR,
    activeSessionFile = String(process.env.AIFY_HERMES_ACTIVE_SESSION_FILE || "").trim(),
    // `hermes-aify --resume <id>`, or the id the service named for a managed start: it goes before the saved one.
    explicitId = "",
    // A Reset. Until 2026-08-31 only codex honoured it: hermes resumed regardless, and an agent stayed on one
    // conversation until it was too large to answer. So it is decided before anything can name a conversation.
    freshContext = String(process.env.AIFY_HERMES_FRESH_CONTEXT || "").trim() === "1",
    gatewayUrl = process.env.AIFY_HERMES_GATEWAY_URL || process.env.HERMES_TUI_GATEWAY_URL || "",
  } = deps;
  const id = String(agentId || "").trim();
  if (!id) throw new Error("resolve-session requires an agentId");
  const say = (text) => err(`[hermes-managed-host] resolve-session: agent '${id}' ${text}\n`);
  const answer = (resolved, source) => { out(`${resolved}\n`); return { agentId: id, resolved, source }; };

  if (freshContext) {
    const kept = leaveOwnSession(id, { activeSessionFile, tempDir, readMarker, clearMarker, keepLeft });
    say(`starts a new conversation: a fresh one was asked for.${kept ? ` The old id is kept in ${kept}.` : ""}`);
    return answer("", "fresh-context");
  }

  // An unexpanded `${HERMES_SESSION_ID}` is no id (2026-06-04).
  const explicit = String(explicitId || "").trim();
  // The agent's own two are asked for too: the id the service names, or the one in the TUI's file, can be out of date.
  const candidates = [...new Set([isUsableSessionId(explicit) ? explicit : "",
    ...ownSessionIds(id, { activeSessionFile, tempDir, readMarker })])].filter(Boolean);
  if (!candidates.length) {
    say("starts its first conversation.");
    return answer("", "none");
  }

  let asked = candidates[0];
  let found = { resumeId: asked, how: "not checked: no gateway" };
  const gone = [];
  const wsUrl = String(gatewayUrl).trim();
  if (wsUrl) {
    let client = null;
    try {
      client = await openClient(wsUrl);
      for (asked of candidates) {
        found = await lookUpSession(client, asked);
        if (!found.gone) break;
        gone.push([asked, found.gone]);
      }
    } catch (error) {
      found.how = `not checked: ${error?.message || error}`;
    } finally {
      try { client?.close?.(); } catch { /* ignore */ }
    }
  }

  for (const [left, why] of gone) {
    const kept = keepLeft(id, left, `hermes no longer has it: ${why}`);
    say(`${found.gone ? "starts a new conversation" : "resumes its own saved conversation"}: hermes no longer has ${left} (${why}). The old id is kept in ${kept}.`);
  }
  // The saved id stays where it is: the TUI's new conversation replaces it.
  if (found.gone) return answer("", "gone");
  // One id for the launch, the delivery loop and the in-session bridge. A failed write must not stop a launch.
  try { writeMarker(id, found.resumeId, { tempDir }); } catch { /* the TUI writes its own */ }
  if (activeSessionFile) {
    try { writeActiveSessionFile(activeSessionFile, found.resumeId); } catch { /* the TUI writes its own */ }
  }
  // Where the id came from is the first question when an agent resumes the wrong conversation.
  say(`resumes ${found.resumeId}, ${asked === explicit ? "the one named at launch" : "its own last one"} (${found.how}).`);
  return answer(found.resumeId, found.how.split(":")[0]);
}


// The TUI can start or switch conversations after launch. This keeps the saved id, and the one the service has, on the
// conversation the agent has open, so that a restart resumes that one. It only ever writes the agent's own id.
export function startResumeMarkerSync(opts = {}) {
  const {
    agentId,
    intervalMs = 20_000,
    tempDir = TMP_DIR,
    openWs = openGatewayWsClient,
    // `() => ({gatewayUrl})` for the agent's live gateway: the delivery loop's own (0.9.10; a marker file until then).
    readGatewayUrl,
    activeSessionFile = process.env.AIFY_HERMES_ACTIVE_SESSION_FILE,
    readMarker = readSessionIdMarker,
    writeMarker = writeSessionIdMarker,
    httpCall = makeAifyHttpCall(AIFY_SERVER_URL),
    nextId = (() => { let n = 1; return () => n++; })(),
  } = opts;
  const id = String(agentId || "").trim();
  if (!id || typeof readGatewayUrl !== "function" || !Number.isFinite(intervalMs) || intervalMs <= 0) return () => {};
  let stopped = false;

  const tick = async () => {
    if (stopped) return;
    const gw = readGatewayUrl(id);
    const wsUrl = gw && gw.gatewayUrl;
    if (!wsUrl) return;
    let cli = null;
    try {
      cli = await openWs(wsUrl);
      const listResp = await cli.request(
        buildSessionActiveListFrame({ id: nextId(), currentSessionId: "" }),
      );
      const row = ownSessionRow(listResp, id, { activeSessionFile, tempDir, readMarker });
      const durable = row ? rowResumeKey(row) : "";
      if (!durable) return; // not listed (yet): the saved id stays
      let current = "";
      try { current = String(readMarker(id, { tempDir }) || "").trim(); } catch { current = ""; }
      if (durable === current) return;
      try { writeMarker(id, durable, { tempDir }); } catch { /* best-effort */ }
      try {
        await httpCall("PATCH", `/agents/${encodeURIComponent(id)}/session-handle`, { sessionHandle: durable });
      } catch { /* best-effort */ }
    } catch {
      /* best-effort: a gateway hiccup never disturbs delivery */
    } finally {
      try { cli?.close?.(); } catch { /* ignore */ }
    }
  };

  const timer = setInterval(() => { tick().catch(() => {}); }, intervalMs);
  if (typeof timer.unref === "function") timer.unref();
  tick().catch(() => {}); // fire once promptly so a first launch captures fast
  return () => { stopped = true; clearInterval(timer); };
}
