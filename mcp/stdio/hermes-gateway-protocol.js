// Pure functions for translating between aify-comms dispatch shapes and
// hermes tui_gateway JSON-RPC 2.0 frames over WebSocket. No side effects;
// no I/O. The resident-channel controller in runtimes.js owns the WS
// connection and uses these helpers to build outbound frames + translate
// inbound events into the bridge's existing onEvent / synth-terminal frame
// shape.
//
// Mirrors the protocol module pattern from hermes-acp-protocol.js — keeps
// the controller thin and the wire format tested in isolation.

export function buildPromptSubmitFrame({ id, sessionId, text }) {
  return {
    jsonrpc: "2.0",
    id,
    method: "prompt.submit",
    params: { session_id: String(sessionId || ""), text: String(text || "") },
  };
}

export function buildSessionSteerFrame({ id, sessionId, text }) {
  return {
    jsonrpc: "2.0",
    id,
    method: "session.steer",
    params: { session_id: String(sessionId || ""), text: String(text || "") },
  };
}

// #3 COMPLEMENT (2026-06-03): draw the INBOUND dispatch message as a boxed
// notice into the VISIBLE session's transport BEFORE the turn runs. The
// aify-hermes-plugin registers `aify.session.render_notice` on the gateway
// (integrations/hermes-aify-plugin/aify_hermes_plugin/patches.py): it resolves
// the visible session and writes a review.summary event (the `notice` body) and
// an optional status.update (the `status` chip) to that session's transport —
// so the operator sees "agent X says: ..." in their `hermes --tui` even though
// prompt.submit is fire-and-forget. This is a COMPLEMENT to the prompt.submit
// transport-tee fix (which renders the agent's streamed reply); the box makes
// the incoming message itself visible. A gateway without the plugin returns
// `unknown method` — the loop swallows that so delivery never regresses.
export function buildRenderNoticeFrame({ id, sessionId, notice, status = "" }) {
  return {
    jsonrpc: "2.0",
    id,
    method: "aify.session.render_notice",
    params: {
      session_id: String(sessionId || ""),
      notice: String(notice || ""),
      status: String(status || ""),
    },
  };
}

/** Open a stored conversation. hermes refuses one it does not have, and takes over one from before its 1.0.7 gateway. */
export function buildSessionResumeFrame({ id, sessionId }) {
  return { jsonrpc: "2.0", id, method: "session.resume", params: { session_id: String(sessionId || ""), cols: 80 } };
}

/** Whether hermes refused because this connection has not opened the conversation: since 1.0.7 only one that has may send. */
export function isSessionNotOpenedError(error) {
  return error?.data?.reason === "permission_denied" || error?.message === "permission_denied";
}

/**
 * Whether hermes said that it has no such conversation. An agent loses its conversation on this answer, so it is exactly
 * the two refusals hermes gives for that: 4007 "session not found" before 1.0.7, the reason `not_found` since. 4007 alone
 * also means "session no longer live; retry resume", and "not found" is also said of a profile.
 */
export function isSessionGoneError(error) {
  return error?.data?.reason === "not_found" || (Number(error?.code) === 4007 && error?.message === "session not found");
}

export function buildSessionListFrame({ id }) {
  return {
    jsonrpc: "2.0",
    id,
    method: "session.list",
    params: {},
  };
}

// NOTE (2026-05-30 hermes-apiserver-delivery): the aify.session.bind_transport
// frame builder was removed with the retired tui_gateway WS-bind path (it was
// used ONLY by the deleted HermesResidentController). The aify.session.render_notice
// builder was RE-ADDED above (2026-06-03, #3) — the visible-TUI managed-host loop
// uses it to draw the inbound message box; the prompt.submit transport-tee in the
// hermes-aify-plugin renders the agent's streamed reply. The frames below remain
// because the managed-host loop uses prompt.submit / session.steer over the gateway WS.

// Plan "managed-hermes visible-TUI" (2026-05-31): list the gateway's currently
// active sessions so a thin WS client (the per-agent managed-host) can discover
// the visible TUI's EPHEMERAL runtime sid. The TUI resumes a STABLE title/key
// (`aify-<agentId>`), but its in-memory runtime `id` is forged fresh
// (`uuid4().hex[:8]`) on every attach, so it must be re-discovered after each
// (re)attach and NEVER cached. `current_session_id` is an optional hint the
// gateway may use to bias the listing toward the caller's own connection.
export function buildSessionActiveListFrame({ id, currentSessionId = "" } = {}) {
  return {
    jsonrpc: "2.0",
    id,
    method: "session.active_list",
    params: { current_session_id: String(currentSessionId || "") },
  };
}

// Normalize the many session.active_list envelope shapes into a flat row array.
// Shared by pickSessionRowById and pickSessionStatusById, so both read the same wire shapes.
/**
 * The session rows of a session.active_list answer, in any of the envelopes hermes has sent, or NULL for
 * an answer in none of them. THE one parser. Null is unknown, and a caller deciding that NO session is
 * attached must not read an unrecognised reply as an empty list (review of 53ba3622: the doctor and the
 * delivery loop both did).
 */
export function activeListRowsOrNull(activeListResponse) {
  return Array.isArray(activeListResponse)
    ? activeListResponse
    : Array.isArray(activeListResponse?.result?.sessions)
    ? activeListResponse.result.sessions
    : Array.isArray(activeListResponse?.sessions)
    ? activeListResponse.sessions
    : Array.isArray(activeListResponse?.result)
    ? activeListResponse.result
    : null;
}

function activeListRows(activeListResponse) {
  return activeListRowsOrNull(activeListResponse) ?? [];
}

// The session's EPHEMERAL runtime id off a row (`id` / `session_id` / `sessionId`).
// This is the gateway's in-memory `_sessions` dict key — REGENERATED on every
// gateway (re)attach/restart. Use it for DELIVERY (prompt.submit / session.steer
// target this ephemeral sid), NEVER for resume/marker persistence.
export function rowRealId(r) {
  return String(r?.id || r?.session_id || r?.sessionId || "").trim();
}

// The session's DURABLE resume key off a row (`session_key` / `sessionKey`).
// "session not found" on resume root cause (2026-06-04): hermes has TWO ids per
// session — the durable `session_key` (timestamp form, persisted in hermes
// SessionDB, what `--resume` / `session.resume` REQUIRE) and the ephemeral `sid`
// (the in-memory dict key, regenerated on every attach). active_list rows carry
// BOTH: row `id` = ephemeral sid, `session_key` = durable. Persisting the
// ephemeral as the agent→session binding meant the next launch resumed a dead
// ephemeral id → gateway 4007 "session not found". Use THIS for the
// marker/visible-TUI resume id; falls back to the ephemeral id ONLY when no
// session_key is present (graceful degradation for older gateway shapes).
export function rowResumeKey(r) {
  return String(r?.session_key || r?.sessionKey || rowRealId(r) || "").trim();
}

// The row of one conversation, by its live id or its durable `session_key`: an agent's saved id may be either, since
// older releases saved the live one. Null when it is not in the list.
export function pickSessionRowById(activeListResponse, realId) {
  const wanted = String(realId || "").trim();
  if (!wanted) return null;
  const rows = activeListRows(activeListResponse);
  for (const r of rows) {
    if (rowRealId(r) === wanted) return r;
  }
  // Also accept a marker that holds the durable session_key directly.
  for (const r of rows) {
    if (String(r?.session_key || r?.sessionKey || "").trim() === wanted) return r;
  }
  return null;
}

// Native-session-id model (2026-06-03): read the live `status` for a row matched
// by its REAL session id (the same id the native-id delivery loop submits to).
// Used by the managed-host turn-state detector once the agent is bound to its own
// real session (no longer titled `aify-<agentId>`). Returns the status string, or
// "" when the id is absent (treated as NOT idle by callers — a safe no-op).
export function pickSessionStatusById(activeListResponse, realId) {
  const wanted = String(realId || "").trim();
  if (!wanted) return "";
  const rows = activeListRows(activeListResponse);
  for (const r of rows) {
    if (rowRealId(r) === wanted) return String(r?.status || "").trim();
  }
  return "";
}

// WS5 Task 5.2: is the gateway session status the TERMINAL idle state (the turn
// ended)? Deliberately TRUE for ONLY "idle". "working" is mid-turn; "starting"
// (agent building) and "waiting" (pending approval/notice) are TRANSITIONAL — not
// idle. An unknown/empty status is NOT idle: a gateway hiccup or shape we don't
// recognize must never be read as "turn ended", or a live long turn would
// under-show `working` (the #172 regression). Clearing turn_busy on a real idle
// signal is safe (it only CLEARS, never sets working off the aify server's
// derived status — the anti-feedback-loop invariant).
// Done/at-prompt gateway statuses that mean the turn has ended (back at the prompt awaiting
// input). 2026-06-06: managed hermes got STUCK in `working` because the detector recognized
// ONLY the literal "idle" — but the hermes gateway reports "ready" at the done prompt
// (operator-observed "─ ready │" footer), so the turn-end edge never fired and in_turn latched
// until the 30-min backstop. The detector's 3-tick (~9s) debounce means a momentary mid-turn
// "ready"/"idle" flip still cannot end a turn early, so widening to the done-states is safe.
// ("working"/"running"/"busy" → working; "starting"/"waiting"/"" → transitional no-op.)
const GATEWAY_IDLE_STATUSES = new Set(["idle", "ready", "done", "complete", "completed", "finished"]);

export function isGatewaySessionIdle(status) {
  return GATEWAY_IDLE_STATUSES.has(String(status || "").trim().toLowerCase());
}

// WS5 Task 5.2: is the gateway session actively running a turn? TRUE only for the
// "working" status (session["running"] is True). Used by the managed-host probe to
// arm the submit-race guard — idle is only read as turn-END after `working` has
// been observed at least once, so a momentary post-submit idle (before the turn
// thread flips running=True) cannot end the turn early.
export function isGatewaySessionWorking(status) {
  return String(status || "").trim().toLowerCase() === "working";
}

// Identifies the JSON-RPC error code hermes returns when prompt.submit is
// called against a session that's already running a turn. The controller
// uses this to decide whether to fall back to session.steer (mid-run
// insertion that lands on the next tool result without interrupting).
// Source: tui_gateway/server.py:3148.
export function isSessionBusyError(error) {
  if (!error) return false;
  const code = Number(error.code);
  const message = String(error.message || "");
  return code === 4009 || /session busy/i.test(message);
}
