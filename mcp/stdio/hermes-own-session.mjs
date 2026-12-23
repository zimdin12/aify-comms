// Which hermes conversation is THIS agent's own: the one answer for every place that needs it.
//
// THE GATEWAY'S LIST DOES NOT SAY WHOSE A CONVERSATION IS. Since hermes 1.0.7 `session.active_list` holds the stored
// conversations of every agent on the same hermes profile, so "the newest one" can be another agent's: one agent then
// continued the other's conversation (#114). Two things do say it, and nothing else is asked:
//   1. the agent's active-session file: its own TUI writes there which conversation it has open, on every start,
//      resume and switch (HERMES_TUI_ACTIVE_SESSION_FILE, kept at one path per agent by aify_hermes_plugin);
//   2. the saved id of its last conversation, until the TUI has written.
// Neither there: the agent has no conversation yet, and the caller waits. It never takes the nearest one.

import fs from "node:fs";
import path from "node:path";

import { readActiveSessionFile, readSessionIdMarker, sanitizeAgentId } from "./hermes-endpoint.js";
import { TMP_DIR } from "./hermes-env.mjs";
import { pickSessionRowById } from "./hermes-gateway-protocol.js";
import { stateRoot } from "./runtime-markers.js";

/** The ids that name the agent's own conversation: the one its TUI has open, then the saved one. None when it has none yet. */
export function ownSessionIds(agentId, {
  activeSessionFile = process.env.AIFY_HERMES_ACTIVE_SESSION_FILE,
  tempDir = TMP_DIR,
  readMarker = readSessionIdMarker,
} = {}) {
  let saved = "";
  try { saved = String(readMarker(agentId, { tempDir }) || "").trim(); } catch { /* unreadable: none saved */ }
  return [...new Set([readActiveSessionFile(activeSessionFile), saved])].filter(Boolean);
}

/** The id of the agent's own conversation, or "" when it has none yet. */
export function ownSessionId(agentId, options = {}) {
  return ownSessionIds(agentId, options)[0] ?? "";
}

/** The agent's own row in a session list, matched by its live id or its durable key; null when it is not listed. */
export function ownSessionRow(listResponse, agentId, options = {}) {
  return pickSessionRowById(listResponse, ownSessionId(agentId, options));
}

/** Where the ids of conversations an agent no longer continues are kept: outside the temp folder, which gets emptied. */
export function leftSessionsFile(agentId, root = path.join(stateRoot(), "aify-comms", "hermes-left-conversations")) {
  return path.join(root, `${sanitizeAgentId(agentId)}.log`);
}

/** Keep the id of a conversation the agent starts without, one line each, so that a wrong decision can be undone. */
export function keepLeftSession(agentId, sessionId, reason, { file = leftSessionsFile(agentId), now = () => new Date() } = {}) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.appendFileSync(file, `${now().toISOString()} ${sessionId} ${reason}\n`);
  return file;
}
