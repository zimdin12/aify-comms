// Reporting a managed run's state back to aify, and the bridge identity those reports are filed under.
//
// Six functions, 49 lines, extracted from `hermes-managed-host.js` in v0.5.4 BEFORE the delivery loop that
// calls them. That order is deliberate and the reviewer's: the loop is the live dispatch path, and giving the
// surface it reports through an owner first means the loop's own slice has less to prove.
//
// EVERY ONE TAKES `httpCall` AS A PARAMETER. That is why this cluster is 49 lines and not 300 — the HTTP
// mechanism is injected by the caller, so none of these functions owns a client, a base URL, or a retry
// policy. It is also why the closure came out at exactly the six seeds with nothing dragged in, and why the
// tests below can assert what gets sent without a server: pass a recorder and read the calls.
//
// WHAT THE DISTINCTIONS MEAN, because they are the reason these are six functions and not one `report()`:
//   markRunDelivered   routine delivery, summary deliberately EMPTY so the Runs audit view stays clean
//   markRunFailed      carries a real summary — failures are where a summary earns its place
//   markRunRequeued    the run goes back on the queue; nothing was attempted, so it is not a failure
//   reportTurnBusy     the agent is mid-turn; this is what stops a second dispatch landing on it
//   clearTurn          the turn ended; without this the busy flag is what strands the next dispatch
// A run reported failed when it should have been requeued loses work that was never tried, which is the
// distinction the whole requeue-versus-fail rule on the Python side exists to protect.
//
// `CHANNEL_BRIDGE_PREFIX` follows `channelBridgeId`, its only reader. Note the value embeds the old module's
// name — `hermes-managed-host-${MACHINE_ID}` is the identity this bridge registers and heartbeats under, so
// it is a WIRE VALUE and not a label: renaming it to match this file would orphan every live bridge row.
//
// DEPLOYMENT: host code. Inert until `install.sh` is re-run and the wrappers relaunch.

import { MACHINE_ID, RUNTIME } from "./hermes-env.mjs";

// LOOKS LIKE A DUPLICATE OF `hermes-channel.js` AND MUST NOT BE MERGED WITH IT. That module declares
// the same five names with byte-identical bodies — `channelBridgeId`, `reportTurnBusy`, `clearTurn`,
// `markRunDelivered`, `markRunFailed` — and a v0.5.4 fork scan flagged them for exactly that reason.
//
// The bodies are the same because the SHAPE of a delivery report is the same. What differs is what
// they report ABOUT: this module speaks for the managed-hermes visible TUI and that one for the
// hermes channel sidecar. Two different bridges, two different `bridge_instances` rows, two
// different prefixes — and `bridge_instances.id` is the PRIMARY KEY, so merging them would put two
// live bridges on one row and starve one of its liveness heartbeats. That is the collision the
// agent-scoping comment in `hermes-channel.js` records already happening once.
//
// The event text differs for the same reason: "Delivered to managed-hermes visible TUI" and
// "Delivered to hermes channel sidecar" are what an operator reads to tell the two paths apart.
export const CHANNEL_BRIDGE_PREFIX = `hermes-managed-host-${MACHINE_ID}`;


export function channelBridgeId(agentId) {
  const id = String(agentId || "").trim();
  return id ? `${CHANNEL_BRIDGE_PREFIX}-${id}` : CHANNEL_BRIDGE_PREFIX;
}


export async function reportTurnBusy(httpCall, agentId, { busy, runId = "" } = {}) {
  await httpCall("POST", `/agents/${encodeURIComponent(agentId)}/heartbeat`, {
    bridgeId: channelBridgeId(agentId),
    turnBusy: !!busy,
    turnRunId: runId,
    turnRuntime: RUNTIME,
  });
}


// `runId` names the run whose turn ended, so a late clear for it cannot end the NEXT run's turn: the
// service clears only when that run's turn is the open one (0.7.6 review, O2). Left empty, the clear
// ends whatever turn is open, as before; the gateway detector's sustained-idle clear has no run.
export async function clearTurn(httpCall, agentId, { runId = "" } = {}) {
  const ending = String(runId || "").trim();
  await httpCall("POST", `/agents/${encodeURIComponent(agentId)}/turn-end`, {
    bridgeId: channelBridgeId(agentId),
    turnRuntime: RUNTIME,
    ...(ending ? { runId: ending } : {}),
  });
}


export async function markRunDelivered(httpCall, run) {
  const runId = String(run?.id || "");
  await httpCall("PATCH", `/dispatch/runs/${encodeURIComponent(runId)}`, {
    status: "delivered",
    // D2 (#162): routine delivery is normal-path — no summary so the Runs audit
    // view stays clean. The 'delivered' event below carries the audit signal;
    // meaningful summaries are reserved for failures (see markRunFailed).
    summary: "",
    runtime: RUNTIME,    appendEvent: "Delivered to managed-hermes visible TUI (agent self-replies)",
    eventType: "delivered",
  });
}


/**
 * Hermes 1.x refuses `prompt.submit` on a connection that has not resumed the session itself. Its bare
 * `permission_denied` reads as if the sender lacked a right, so the sender is told what it means and what to do.
 */
const NOT_SUBSCRIBED = "Hermes refused the message, so the agent did not get it. Agents on this version of Hermes "
  + "can't take messages yet; use a Claude or Codex agent.";
const isNotSubscribed = (error) => error?.message === "permission_denied" && error?.data?.detail === "resume required";

export async function markRunFailed(httpCall, run, error) {
  const runId = String(run?.id || "");
  const said = error?.message || String(error);
  const refused = isNotSubscribed(error);
  const cause = refused ? `${said} (${error.data.detail})` : said;
  await httpCall("PATCH", `/dispatch/runs/${encodeURIComponent(runId)}`, {
    status: "failed",
    error: refused ? NOT_SUBSCRIBED : cause,
    summary: `managed hermes delivery failed: ${cause}`,
    runtime: RUNTIME,    appendEvent: `managed hermes delivery failed: ${cause}`,
    eventType: "failed",
  });
}


export async function markRunRequeued(httpCall, run, reason) {
  const runId = String(run?.id || "");
  await httpCall("PATCH", `/dispatch/runs/${encodeURIComponent(runId)}`, {
    status: "queued",
    runtime: RUNTIME,    appendEvent: `managed hermes delivery deferred (requeued): ${reason}`,
    eventType: "requeued",
  });
}
