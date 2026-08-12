// In-flight turn_busy re-pulse for the HERMES bridge paths (#172).
//
// PROBLEM (operator-observed 2026-06-01): a MANAGED hermes agent (e.g.
// project-s-coder) shows status `online` while it is actually WORKING. The server
// only reports `working` when agent_turn_state.turn_busy is FRESH (within
// TURN_BUSY_STALE_SECONDS=120) or an active run is claimed/running. Neither
// hermes delivery path keeps turn_busy fresh DURING a long in-flight turn:
//   - hermes-channel.js runs chatStream to completion (could be > 120s) but
//     only pulses turn_busy ONCE at the start, then clears at the end.
//   - hermes-managed-host.js does a FIRE-AND-FORGET prompt.submit and leaves
//     the run `delivered`, relying entirely on the 120s stale window.
// So any hermes turn longer than 120s flips to `online` mid-turn.
//
// FIX: while the bridge KNOWS a turn is in flight, re-pulse turn_busy=true on
// an interval (mirror turn-busy-heartbeat.js / liveness-heartbeat.js). The
// in-flight signal is OWNED BY THE BRIDGE — the pending chatStream promise
// (channel) or the bounded post-submit window (managed-host) — NEVER the
// server's DERIVED status. Re-pulsing off derived status is the 2026-05-23
// feedback-loop trap (a stuck-working-forever bug); this module deliberately
// keys only on real bridge-owned in-flight state, exactly like claude's
// decideRepulse keys on activeRun.status === claimed|running.
//
// File budget per 500-line rule: <= 200 lines.

// Start an in-flight re-pulse beat. While `isInFlight()` returns truthy, call
// `pulse()` every `intervalMs`. Returns a `stop()` that halts the beat. Mirrors
// startTurnBusyHeartbeat but is intentionally a distinct, self-documenting unit
// for the hermes paths (its `isInFlight` is anchored on bridge-owned turn state,
// not on a transcript-mtime probe).
//
// SAFETY: this NEVER beats on its own forever — the caller's `isInFlight`
// (a pending promise, or a bounded deadline) gates every tick. When the turn
// settles, the caller flips `isInFlight` false and/or calls stop(), so the
// server's 120s window closes naturally on the last pulse.
// `scheduler` exists ONLY so this can be tested deterministically. Production passes nothing and
// gets real setInterval/clearInterval, unchanged.
//
// WHY IT EXISTS: the test for this function used real timers with 25-55ms margins and asserted on
// Date.now() deltas, so it failed roughly one run in N under the parallel bridge suite on a loaded
// machine. That is worse than a nuisance — the whole repo gates tags on suite-green, and a test that
// fails intermittently teaches everyone to re-run until green, which is precisely how a REAL failure
// gets waved through. The reviewer ruled it a release-gate blocker and ruled out widening the
// margins (still wall-clock) and quarantining it (removes the gate). Injecting the timer is the
// same treatment that made terminal_diagnostics and the status engine testable: move the
// untestable dependency to the boundary.
const REAL_SCHEDULER = {
  setInterval: (fn, ms) => setInterval(fn, ms),
  clearInterval: (handle) => clearInterval(handle),
};

export function startInFlightRepulse({ intervalMs = 45000, isInFlight, pulse, scheduler = REAL_SCHEDULER } = {}) {
  const noop = () => {};
  if (
    typeof isInFlight !== "function" ||
    typeof pulse !== "function" ||
    !Number.isFinite(intervalMs) ||
    intervalMs <= 0
  ) {
    return noop;
  }
  let stopped = false;

  const tick = async () => {
    if (stopped) return;
    let active = false;
    try {
      active = !!(await isInFlight());
    } catch {
      return; // probe failed → treat as not-in-flight this tick
    }
    if (!active) return;
    try {
      await pulse();
    } catch {
      /* best-effort: never let a failed pulse kill the timer */
    }
  };

  const timer = scheduler.setInterval(tick, intervalMs);
  if (timer && typeof timer.unref === "function") timer.unref();

  return function stop() {
    stopped = true;
    scheduler.clearInterval(timer);
  };
}

// Pure decision for the MANAGED-HOST (fire-and-forget prompt.submit) path:
// given the bridge's own post-submit state, should we still be re-pulsing
// turn_busy right now? The managed-host WS client cannot reliably observe the
// gateway turn-complete event (events route to the TUI transport as owner), so
// the in-flight signal is a BOUNDED window opened at submit time:
//   - submittedAt: epoch ms when prompt.submit was accepted (0 = never).
//   - now: current epoch ms.
//   - maxWindowMs: hard cap so a missed completion CANNOT stick `working`
//     forever — past this the agent falls back to the 120s server window and
//     then to `online`. This is the anti-feedback-loop guard for a path that
//     has no completion event.
//   - completed: set true the moment ANY completion signal is observed (e.g. a
//     best-effort gateway `final` event, or the agent's own reply closing the
//     run); short-circuits the window immediately.
// Returns true only inside an OPEN, uncompleted, un-expired window.
export function shouldManagedHostRepulse({
  submittedAt = 0,
  now = Date.now(),
  maxWindowMs = 15 * 60 * 1000,
  completed = false,
} = {}) {
  const start = Number(submittedAt) || 0;
  if (start <= 0) return false; // no turn submitted → nothing in flight
  if (completed) return false; // observed completion → stop immediately
  const elapsed = Number(now) - start;
  if (!(elapsed >= 0)) return false; // clock skew guard
  return elapsed < (Number(maxWindowMs) || 0);
}

// The TRUE turn-end discriminator for the managed-host re-pulse window (#3).
//
// The managed-host WS client cannot observe the gateway's per-token turn-done
// event (events route to the visible-TUI transport, which OWNS them). The ONE
// real, host-observable "this turn's generation finished" signal is the
// dispatch RUN reaching a TERMINAL status:
//   - `completed`: the agent self-replied (require_reply →
//     _mark_dispatch_run_answered), which ALSO clears server turn_busy. This is
//     the precise turn-end.
//   - `failed` / `cancelled` / `stopped`: the run was terminated; no turn is in
//     flight anymore.
// `delivered` is DELIBERATELY excluded: the managed turn is only just STARTING
// at `delivered` (prompt.submit is fire-and-forget). Treating `delivered` (or
// any mid-turn `claimed`/`running`) as completion would close the window early
// and under-show `working` on a long turn — the exact #172 regression. So this
// matches ONLY post-turn terminal states.
const TERMINAL_RUN_STATUSES = new Set(["completed", "failed", "cancelled", "stopped"]);
export function isTerminalRunStatus(status) {
  return TERMINAL_RUN_STATUSES.has(String(status || "").trim().toLowerCase());
}

// The latch decision for the managed-host re-pulse window: given the in-flight
// run's current status AND its require_reply flag, should we STOP re-pulsing
// turn_busy (latch inFlight.completed=true)?
//
// Returns true (latch / stop) when:
//   - the run reached a TERMINAL status (completed/failed/cancelled/stopped) —
//     the existing turn-end signal; OR
//   - the run is `delivered` AND require_reply is FALSY — a delivery-only
//     message/nudge (info, reminder, "you there?") is DONE the moment it's
//     delivered; the agent is not owed a tracked turn for it. This is the
//     2026-06-02 false-busy fix: such runs linger in `delivered` (the reconcile
//     only closes them after 24h), so the old terminal-only latch re-pulsed
//     forever → agent stuck `working` → dispatcher blocked NEW messages behind
//     the fake turn + contract reminders skipped it as "busy".
//
// Returns false (KEEP re-pulsing) for:
//   - `claimed`/`running` (a real in-flight turn), AND
//   - `delivered` AND require_reply is TRUTHY (a real turn the agent is working
//     before it self-replies; this is the #172-safe behavior — do NOT stop it,
//     or a long managed-hermes turn under-shows `working`).
export function shouldLatchComplete({ status, requireReply } = {}) {
  if (isTerminalRunStatus(status)) return true;
  const normalized = String(status || "").trim().toLowerCase();
  if (normalized === "delivered" && !requireReply) return true;
  return false;
}
