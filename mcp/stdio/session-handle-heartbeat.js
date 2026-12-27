// Periodic re-read of the runtime adapter's current session id. When it
// changes, POST the new value to the aify-comms server via the existing
// PATCH /api/v1/agents/{agent_id}/session-handle endpoint. This is the
// canonical "report-back" path that lets the dashboard Console launch with
// --resume even after a fresh runtime spawn.

// A session is captured by the prompt hook, and Claude writes the prompt to its transcript once the hooks are done;
// those have 3 s. So a look this long after a capture finds the turn, and the heartbeat is there if one does not.
const LOOK_AFTER_CAPTURE_MS = 5_000;

export function startSessionHandleHeartbeat({ adapter, agentId, intervalMs, postFn }) {
  const noop = () => {};
  if (!adapter || !agentId || typeof postFn !== "function" || !Number.isFinite(intervalMs) || intervalMs <= 0) {
    return noop;
  }
  let lastHandle = null;
  let stopped = false;
  let look = null;
  let unwatch = null;

  const lookSoon = () => {
    if (stopped) return;
    clearTimeout(look); // The newest capture is the one whose turn is still to be written.
    look = setTimeout(() => { look = null; tick(); }, LOOK_AFTER_CAPTURE_MS);
    if (typeof look.unref === "function") look.unref();
  };
  // Only while a conversation waits for its first turn: a restart before the report would lose it.
  const watchForTurn = () => {
    if (stopped || unwatch) return;
    unwatch = adapter.watchSessionId?.({ agentId }, lookSoon) ?? noop;
    lookSoon(); // A capture just before the watch began.
  };
  const stopWatching = () => { unwatch?.(); unwatch = null; };

  const tick = async () => {
    if (stopped) return;
    // A claude started from another claude's shell reports the session it registered with, never the one
    // its inherited capture store names (the same rule computeInitialSessionHandle applies).
    let current = adapter.sessionWhenStartedFromAClaudeShell?.() || null;
    // Plan 6 A1 (2026-05-26): runtime discovery is authoritative.
    // env-read is fallback — operators leave stale env vars in their
    // shells (HERMES_SESSION_ID etc.), and the prior fallback order
    // (env first, discover only when env was null) pinned those stale
    // values in the server's stored handle indefinitely. Discover-first
    // is self-correcting; env-fallback preserves the legacy behavior
    // when the runtime can't be probed.
    if (!current && typeof adapter.discoverSessionId === "function") {
      try { current = await adapter.discoverSessionId(); } catch { /* swallow; fall through */ }
    }
    if (!current) {
      try { current = adapter.getCurrentSessionId(); } catch { /* swallow */ }
    }
    if (current && current === lastHandle) return;
    if (adapter.reportableSessionId && !(current && await adapter.reportableSessionId(current))) return watchForTurn();
    if (!current) return;
    if (stopped) return;
    try {
      const answer = await postFn(agentId, current);
      // A REFUSAL IS NOT A DELIVERY. The service answers "another live agent holds this id" with HTTP 200
      // and `state: "session-collision"`; recording that as sent meant the id was never offered again, so
      // the agent kept no conversation even after the owner's lease ran out (external review, 2026-09-16).
      // Offered again next tick, it is taken as soon as the owner is gone. `session-changed` is final: that
      // id waits for an operator's Confirm, and sending it again changes nothing.
      // `bridge-not-registered` is the same kind of answer: this bridge holds no registration YET (a retry
      // after a 409 can still win), so the id is offered again rather than recorded as sent.
      if (answer?.state !== "session-collision" && answer?.state !== "bridge-not-registered") {
        lastHandle = current;
        stopWatching();
      }
    } catch {
      // best-effort — next tick will retry
    }
  };

  // Fire once immediately so first launch captures handle without waiting.
  tick();

  const timer = setInterval(tick, intervalMs);
  if (typeof timer.unref === "function") timer.unref();

  return () => {
    stopped = true;
    clearInterval(timer);
    clearTimeout(look);
    stopWatching();
  };
}

// Default poster: PATCH /api/v1/agents/{id}/session-handle. `bridgeId` names this bridge, which the service
// requires of a heartbeat: a report from a bridge that holds no registration for the agent is ignored.
export function makeDefaultHandlePoster(baseUrl, apiKey = "", bridgeId = "") {
  const root = String(baseUrl || "").replace(/\/+$/, "");
  const key = String(apiKey || "").trim();
  return async (agentId, sessionHandle) => {
    const url = `${root}/api/v1/agents/${encodeURIComponent(agentId)}/session-handle`;
    const headers = { "Content-Type": "application/json" };
    if (key) headers["X-API-Key"] = key;
    const res = await fetch(url, {
      method: "PATCH",
      headers,
      redirect: "manual",   // a 302 would hand the key to whatever it points at
      body: JSON.stringify({ sessionHandle, requestedBy: "bridge-heartbeat", bridgeId }),
    });
    const text = await res.text().catch(() => "");
    if (!res.ok) {
      throw new Error(`session-handle PATCH ${res.status}: ${text.slice(0, 200)}`);
    }
    // The service's answer, which is what says whether the id was taken. None readable is not a refusal.
    try {
      return text ? JSON.parse(text) : null;
    } catch {
      return null;
    }
  };
}
