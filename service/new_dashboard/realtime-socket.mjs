// The dashboard's realtime socket, and everything that owns its state.
//
// This cluster left app.js in v0.5.4 as ONE unit rather than function by function, because its four
// mutable names — the socket, the backoff counter, the resume-nudge stamp — have no reader outside
// it. Splitting the functions from the state would have produced a module that reaches back into
// app.js for a variable, which is the shape this series exists to remove.
//
// The five injected names are app.js's render orchestrator and its neighbours. `apiOrigin` is NOT
// among them: api-client.mjs already exports it as a live binding kept current by `setApiBase`, so
// it is imported like any other module value.
//
// INIT IS EXPLICIT AND MUST HAPPEN BEFORE `connectRealtimeSocket`. The alternative — passing the bag
// to each function — cannot work here: `sock.onclose` schedules `setTimeout(connectRealtimeSocket,
// delay)`, a self-call with no bag to pass, so the first reconnect after a deploy would have run
// with undefined dependencies. That path only executes when the service restarts, which is exactly
// when nobody is watching.

import { withApiKey } from './api-key.mjs';

import { apiOrigin } from './api-client.mjs';
import { state } from './state.mjs';
import { dispositionOf } from './realtime-dispositions.mjs';
import { updateAwaitPill } from './console-await.mjs';
import { holdFrame, rememberPainted } from './console-cursor.mjs';

let changeRefresh = { covering: false, opened() {}, closed() {}, changed() {} };
let dashboardNotifier = { handle() {} };
let evaluateFlowGates = () => {};
let refreshSoon = () => {};
let resyncActiveConsole = async () => {};
let scheduleRenderAll = () => {};

/** Supply the app.js-side dependencies. Throws rather than silently accepting a partial bag. */
export function initRealtimeSocket(deps) {
  const REQUIRED = ['changeRefresh', 'dashboardNotifier', 'evaluateFlowGates', 'refreshSoon', 'resyncActiveConsole', 'scheduleRenderAll'];
  const missing = REQUIRED.filter((k) => deps == null || deps[k] == null);
  if (missing.length) throw new TypeError(`initRealtimeSocket requires ${missing.join(', ')}`);
  ({ changeRefresh, dashboardNotifier, evaluateFlowGates, refreshSoon, resyncActiveConsole, scheduleRenderAll } = deps);
  // Re-initialising means starting over, so any socket from a previous init is CLOSED, not abandoned.
  // app.js calls this once, before the first connect, where there is nothing to close. It matters for
  // the suite, which inits per test: without it the CONNECTING guard in `connectRealtimeSocket` sees a
  // socket left behind by an earlier test and silently declines to connect.
  if (dashboardSocket) { try { dashboardSocket.close(); } catch { /* already gone */ } }
  dashboardSocket = null;
  _wsReconnectAttempts = 0;
  _wsResumeNudgeAt = 0;
}

let dashboardSocket = null;

let _wsReconnectAttempts = 0;
const WS_CONNECTING_TIMEOUT_MS = 8000;
export function connectRealtimeSocket() {
  if (dashboardSocket && [WebSocket.OPEN, WebSocket.CONNECTING].includes(dashboardSocket.readyState)) return;
  const wsOrigin = apiOrigin.replace(/^http:/, 'ws:').replace(/^https:/, 'wss:');
  try {
    // THE SOCKET NEEDS THE KEY TOO, and a query parameter is the only carrier it has: the
    // browser WebSocket API takes no headers. Until 2026-09-02 this URL was bare, so with
    // `API_KEY` set every handshake was refused and the client's own backoff below turned a
    // permanent refusal into a dashboard that reported "reconnecting" for ever.
    // `changes=1` asks for `data_changed`; a socket that does not ask is never sent it (service/ws.py).
    dashboardSocket = new WebSocket(withApiKey(`${wsOrigin}/ws?changes=1`));
  } catch {
    state.realtimeConnected = false;
    return;
  }
  const sock = dashboardSocket;
  // Half-open-socket watchdog (Hermes parity, their NS-591). After a laptop sleep or a mobile
  // radio handoff a socket can sit in CONNECTING forever — neither onopen nor onclose ever fires,
  // so the CONNECTING guard above wedges reconnect permanently. If THIS socket is still CONNECTING
  // after the timeout, force-close it so onclose → backoff reconnect can recover. The timer is
  // scoped PER SOCKET (via `sock` + a local id): a shared global id could be cleared by a different
  // socket's onclose during a resume-overlap and leave a half-open successor unwatched.
  const watchdog = setTimeout(() => {
    if (sock.readyState === WebSocket.CONNECTING) { try { sock.close(); } catch {} }
  }, WS_CONNECTING_TIMEOUT_MS);
  sock.onopen = () => {
    clearTimeout(watchdog);
    const wasReconnect = state.realtimeConnected === false && _wsReconnectAttempts > 0;
    state.realtimeConnected = true;
    _wsReconnectAttempts = 0; // healthy connection → reset backoff to fast retry
    // Changes arrive on this socket from here on, and the timed poll stops (change-refresh.mjs).
    changeRefresh.opened({ reconnected: wasReconnect });
    evaluateFlowGates();
    // After a dropped-then-reconnected WS (deploy, network blip, laptop sleep), any live
    // terminal_output frames emitted during the outage were missed — an IDLE agent emits no
    // new frame to trip the sequence-gap resync, so the mounted console shows STALE canvas
    // and typed keystrokes echo into a frame the tab never repaints ("can't write into the
    // terminal"). Re-sync the mounted console on reconnect so it repaints the authoritative
    // buffer immediately. Also pull fresh roster/session data.
    if (wasReconnect) {
      if (state.activeXterm && state.activeXterm.term) resyncActiveConsole().catch(() => {});
      refreshSoon();
    }
  };
  sock.onmessage = (event) => {
    try {
      const payload = JSON.parse(event.data || '{}');
      applyRealtimeEvent(payload.event, payload.data || {});
    } catch {}
  };
  sock.onclose = () => {
    clearTimeout(watchdog);
    state.realtimeConnected = false;
    // Nothing reports changes until the next open, so the timed poll takes over.
    changeRefresh.closed();
    // Exponential backoff (capped) instead of hammering /ws every 2.5s. The single-worker
    // service restarts on every deploy; a flat retry from every open tab piles load on exactly
    // when it's weakest. Reset to fast on a successful open (see onopen below).
    _wsReconnectAttempts = Math.min(_wsReconnectAttempts + 1, 6);
    const delay = Math.min(30000, 1500 * 2 ** _wsReconnectAttempts);
    setTimeout(connectRealtimeSocket, delay);
  };
}

// Reconnect on page-resume (Hermes parity). When a backgrounded/slept tab wakes, its socket is
// often CLOSED with a long backoff timer still pending (up to 30s away) — the operator stares at a
// stale console. On any resume signal, if we're not OPEN, reconnect NOW (short-circuiting the
// backoff). A stuck-CONNECTING socket is force-closed first so the CONNECTING guard can't block the
// fresh connect. Throttled so a burst of resume events (focus+visibilitychange+online together)
// fires one reconnect.
let _wsResumeNudgeAt = 0;
// A REPAINT RESETS THE CONSOLE, scrollback included, so only a real sleep earns one. A tab hidden for
// a few seconds keeps its socket and keeps processing frames; resetting it on every tab switch threw
// away whatever the operator had scrolled back to read. Hidden this long, or frozen, it is stale.
export const REPAINT_AFTER_HIDDEN_MS = 30_000;
let _hiddenAt = 0;
let _sleptSinceRepaint = false;
export function nudgeRealtimeSocketOnResume() {
  const rs = dashboardSocket ? dashboardSocket.readyState : WebSocket.CLOSED;
  // OPEN AFTER A SLEEP IS NOT PROOF THE SCREEN IS CURRENT. A slept or frozen tab keeps its socket, so
  // the reconnect resync never runs, and an idle agent sends no frame to trip the sequence-gap
  // resync either: whatever the canvas held when the tab went to sleep stays up, including cells the
  // agent has since blanked. Repaint once from the server's screen when the page comes back.
  // AHEAD OF THE THROTTLE: a `focus` a moment before the visible `visibilitychange` would otherwise
  // swallow the one nudge that knows the page slept. The flag makes it once; the resync coalesces.
  if (rs === WebSocket.OPEN) {
    if (!_sleptSinceRepaint) return;
    _sleptSinceRepaint = false;
    if (state.activeXterm && state.activeXterm.term) resyncActiveConsole().catch(() => {});
    return;
  }
  const now = Date.now();
  if (now - _wsResumeNudgeAt < 1000) return;
  _wsResumeNudgeAt = now;
  // CONNECTING → leave it: it's either progressing (aborting a healthy slow connect just churns) or
  // genuinely stuck, in which case the per-socket watchdog kills it within 8s. Only a CLOSED/CLOSING
  // socket needs an immediate reconnect (short-circuiting the backoff). Either way its onopen repaints,
  // so the sleep is answered.
  _sleptSinceRepaint = false;
  if (rs === WebSocket.CONNECTING) return;
  connectRealtimeSocket();
}
export function wireRealtimeResumeReconnect() {
  const onResume = (ev) => {
    if (ev && ev.type === 'visibilitychange') {
      if (document.visibilityState !== 'visible') {
        _hiddenAt = Date.now();
        return;
      }
      // Judged when the page becomes VISIBLE, so time spent visible afterwards never counts as asleep.
      if (_hiddenAt && Date.now() - _hiddenAt >= REPAINT_AFTER_HIDDEN_MS) _sleptSinceRepaint = true;
      _hiddenAt = 0;
    }
    nudgeRealtimeSocketOnResume();
  };
  for (const [target, ev] of [[document, 'visibilitychange'], [window, 'pageshow'], [window, 'focus'], [window, 'online'], [document, 'resume']]) {
    try { target.addEventListener(ev, onResume); } catch {}
  }
  // A frozen page (Edge sleeping tabs, Chrome's lifecycle freeze) may never report hidden first, and
  // a freeze is a sleep whatever its length: nothing ran while it lasted.
  try { document.addEventListener('freeze', () => { _sleptSinceRepaint = true; }); } catch {}
}

export function applyRealtimeEvent(event, data = {}) {
  // Fire-and-forget, and deliberately BEFORE the routing below: a notification must never depend
  // on which branch the event takes, and must never be able to break the dashboard's own handling
  // of it. The notifier swallows its own errors and returns a reason string.
  try { dashboardNotifier.handle(event, data); } catch {}
  // WHAT CHANGED, by table, after every commit. It is what refreshes the dashboard's data now, so an
  // event below that only announces a change refetches nothing while this socket is delivering them.
  if (event === 'data_changed') {
    changeRefresh.changed(data);
    return;
  }
  if (event === 'terminal_started' && data.terminalId && data.agentId) {
    state.terminalOwners.set(String(data.terminalId), String(data.agentId));
    if (!changeRefresh.covering) refreshSoon();
    return;
  }
  if (event === 'terminal_output' && data.terminalId) {
    const owner = state.terminalOwners.get(String(data.terminalId));
    if (owner && data.agentId && data.agentId !== owner) return;
    if (data.agentId) state.terminalOwners.set(String(data.terminalId), String(data.agentId));
    // Live PTY rendering: if this terminal is currently mounted in the Session Console pane,
    // write the new bytes straight to the xterm.js instance — no DOM refresh for the stream.
    const entry = state.activeXterm;
    // Skip painting when the console pane is hidden (operator switched pages): the xterm stays
    // mounted but offscreen, so writing to it just burns CPU and grows scrollback invisibly.
    // It re-syncs from the authoritative buffer on next mount/visible render.
    if (entry && entry.container && entry.container.offsetParent === null) return;
    if (entry && String(entry.terminalId) === String(data.terminalId) && data.output) {
      // Seq-based dedup + gap-resync (WS-D): the server tags frames with a monotonic seq.
      // Drop frames we've already painted; on a gap (missed a frame, e.g. WS reconnect blip)
      // re-fetch the authoritative buffer instead of painting out-of-order bytes.
      const seq = Number(data.seq);
      // THE WHOLE OUTSTANDING-FETCH WINDOW IS HELD, not only the frames that arrive gapped.
      //
      // FOUND BY REVIEW, 2026-09-08, after a narrower fix. A recovery ends with `term.reset()` and
      // the snapshot alone, so ANY frame painted while the fetch is in flight is about to be wiped
      // -- and a CONTIGUOUS one took the painting path below, advanced `lastSeq`, and was gone. The
      // sequence fix made its retransmission admissible; nothing causes a retransmission, so on a
      // terminal that then falls quiet those bytes are lost for the life of the console. Review's
      // trace is exactly this: resync at 4, contiguous 5 and 6 arrive and paint, snapshot 4 lands,
      // final `lastSeq` 4, no pending frames, one fetch, and 5 and 6 nowhere.
      //
      // Held here they are replayed by the drain against whatever the snapshot turns out to cover,
      // which is the same machinery a gapped frame already used. Classification is the recovery's
      // job, and it can only be done once the snapshot's own sequence is known.
      if (Number.isFinite(seq) && entry.resyncing) { holdFrame(entry, seq, data.output); return; }
      if (Number.isFinite(seq) && entry.lastSeq >= 0) {
        if (seq <= entry.lastSeq) { return; }
        if (seq > entry.lastSeq + 1) {
          // HELD, NOT DROPPED, and that is the difference between one stall and a loop.
          //
          // `lastSeq` only advances on the painting path below, so for as long as the recovery is in
          // flight -- an HTTP round trip -- every arriving frame still looks like a gap. Dropping
          // them was survivable in itself, because the snapshot carries what the SERVER had. What it
          // is not survivable for is what comes NEXT: the snapshot's sequence is behind the frames
          // that arrived during the fetch, so the very next live frame gaps again, and on a busy
          // agent the console recovers in a circle -- fetch, drop, gap, fetch -- painting only
          // snapshots and showing nothing in between.
          //
          // Reproduced in `the-console-does-not-stall-while-it-resyncs.test.mjs` against the real
          // socket and the real resync. Holding them lets the drain replay whatever the snapshot did
          // not already cover, so the console resumes IN SEQUENCE and the second gap never happens.
          //
          // BOUNDED, because a recovery that never finishes must not grow memory. Past the cap the
          // queue is abandoned and a marker is left: the drain then resumes from the snapshot alone,
          // which is exactly today's behaviour and therefore never worse than it.
          holdFrame(entry, seq, data.output);
          resyncActiveConsole().catch(() => {});
          return;
        }
      }
      if (Number.isFinite(seq)) entry.lastSeq = seq;
      try {
        if (entry.term) entry.term.write(data.output);
        else if (entry.fallbackPre) { entry.fallbackPre.textContent += data.output; entry.fallbackPre.scrollTop = entry.fallbackPre.scrollHeight; }
        rememberPainted(entry, data.output);
        updateAwaitPill();
      } catch {}
    }
    // NOTE: do NOT refreshSoon() here. A full data refetch per frame made the api-status chip flap
    // 'refreshing'<->'live' every second and wasted the 9-endpoint refetch. Live bytes are written to
    // xterm above; agent/roster data changes arrive via the granular agent_status / other WS events
    // below.
    //
    // THIS SAID "every 1-4s" UNTIL 2026-09-08 AND IT WAS WRONG BY AN ORDER OF MAGNITUDE, which made
    // the argument above sound far weaker than it is. Measured on the live fleet, 50 paired samples
    // across two clocks: `outputSeq` advances every ~150-250ms for a busy agent, and at the moment it
    // advances the producer's newest byte is 42-275ms old. So a refetch per frame would be several
    // per second per console, not one every few seconds -- the reason this line exists is stronger
    // than the number it cited, and a wrong number invites somebody to decide the rule is cheap.
    return;
  }
  // Granular consumption (Phase 1.2): a status change patches the agent in place and
  // re-renders (signature-gated) WITHOUT the 9-endpoint full refetch — the dashboard's
  // biggest poll-load reduction. Only fall back to refreshSoon for events that change data
  // the client can't synthesize from the event payload.
  if (event === 'agent_status' && data.agentId) {
    const agent = state.agents.find((a) => a.id === data.agentId);
    if (agent) {
      if (data.status) { agent.status = data.status; agent.statusRaw = data.status; }
      if (data.statusNote !== undefined) agent.statusNote = data.statusNote;
      if (state.activeXterm?.agentId === agent.id) updateAwaitPill();
      scheduleRenderAll();
      return;
    }
    if (!changeRefresh.covering) refreshSoon(); // unknown agent — a registration we haven't loaded yet
    return;
  }
  // EVERY event has a declared disposition, in realtime-dispositions.mjs. This used to be an inline
  // array of eleven names, and anything not in it fell off the end of this function and was dropped
  // -- 35 of the 49 names the service broadcasts, among them channel_message, terminal_stopped,
  // message_deleted, conversation_cleared, file_shared and all three spawn_request_*. The default is
  // now to refresh rather than to discard, and an event that IS discarded has to say why.
  //
  // Safe because refreshSoon debounces 250ms AND app.js coalesces while a bundle is in flight, so a
  // burst of events collapses into one refetch rather than stacking bundles.
  //
  // AND ONLY UNTIL THIS CONNECTION HAS DELIVERED A `data_changed`. Every named event but `agent_status`
  // is sent from a function that commits (69 of 72 broadcast sites, read 2026-09-17), so its data
  // arrives as a change to the tables it wrote -- and refetches only the slices that read them.
  if (dispositionOf(event) === 'refresh' && !changeRefresh.covering) {
    refreshSoon();
  }
}
