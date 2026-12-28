// Compaction: replacing an agent's live working memory with a summary of it.
//
// One MCP tool, `comms_compact`. v0.5.4 layer 2 of the server.js decomposition moved it here; 0.7.5 gave it
// the two modes the operator specified (2026-09-26) and moved what they decide into the service.
//
// IT IS THE MOST DESTRUCTIVE NON-DELETING TOOL IN THE BRIDGE. Compaction does not remove an agent or a
// message; it removes what the agent KNEW. Anything it never wrote down is gone, so the description leads
// with that and tells a caller to have the target record open decisions somewhere durable FIRST. It stays
// out of the lifecycle group for that reason: losing working memory is not losing an identity.
//
// TWO MODES, BOTH DECIDED BY THE SERVICE (`service/api_core/compaction.py`), so this tool and the
// dashboard's Compact form cannot disagree:
//   native   the default. `POST /agents/{id}/compact/native` types the runtime's own command (`/compact`, hermes
//            `/compress`) into a managed agent's live console, then Enter; the session is kept. For an agent in a
//            turn the service waits for the turn to end. It refuses a resident, a runtime with no verified command,
//            a console with no TUI, and one with a dialog on it, which typed text would ANSWER.
//   handoff  only when named (#152: a caller that named no mode lost its agent's memory). A fresh session,
//            posted as a spawn request: a new successor id is defined on its host first, and
//            the same id, defined, is its host's fresh-context restart (0.9.1). Its first message is the service's brief
//            (`GET /agents/{id}/compact/handoff-brief`): the previous session and native session id, where
//            the transcript is when the runtime's layout says, and "read your last N messages" with
//            comms_inbox. It used to paste ~24 message bodies; the inbox already holds them.
//
// DEPLOYMENT: host code. Inert until `install.sh` is re-run (sequentially) AND every wrapper relaunches.

import { httpCall } from "./aify-service-endpoint.mjs";
import { AIFY_AGENT_ID } from "./launch-identity.mjs";
import { lifecycleAnswer } from "./lifecycle-answer.mjs";
import { normalizeRuntime } from "./runtimes.js";
import { validateName } from "./safe-name.mjs";

const DEFAULT_COUNT = 10;

function pickCompactSession(sessions = []) {
  const scores = {
    running: 100,
    starting: 90,
    recovering: 85,
    restarting: 80,
    "cli-takeover": 60,
    stopped: 40,
    lost: 25,
    failed: 20,
    ended: 5,
  };
  return [...sessions].sort((a, b) => {
    const aScore = scores[String(a.status || "").toLowerCase()] || 0;
    const bScore = scores[String(b.status || "").toLowerCase()] || 0;
    if (aScore !== bScore) return bScore - aScore;
    return (Date.parse(b.lastSeen || b.startedAt || "") || 0) - (Date.parse(a.lastSeen || a.startedAt || "") || 0);
  })[0] || null;
}

const errorText = (text) => ({ content: [{ type: "text", text }], isError: true });

async function compactNatively({ from, targetAgentId, handoff }, { call = httpCall } = {}) {
  const misplaced = Object.keys(handoff).filter((name) =>
    handoff[name] !== undefined && name !== "priority" &&
    !(name === "recentMessages" && handoff[name] === DEFAULT_COUNT)
  );
  if (misplaced.length) {
    return errorText(`${misplaced.join(", ")} appl${misplaced.length === 1 ? "ies" : "y"} to mode "handoff" only, which starts a fresh session; native, the default, types the runtime's own command and takes none of them.`);
  }
  // The launch identity when there is one, as comms_console_input does: this writes into another agent's
  // terminal, and the audit should name who actually asked.
  const caller = AIFY_AGENT_ID || from;
  const r = await call("POST", `/agents/${encodeURIComponent(targetAgentId)}/compact/native`, { from: caller });
  if (!r.ok) return errorText(r.message || `Native compaction of "${targetAgentId}" was refused.`);
  return { content: [{ type: "text", text: nativeReply(targetAgentId, r, targetAgentId === caller) }] };
}

// DEFERRED is the service recording a request for an agent in a turn: nothing is typed until that ends at the prompt.
// Such a request, and an agent's own, is guarded input, QUEUED only behind its host's idle check. Neither says it compacted.
// A settled one (written, unknown) is the service's own note: written is not compacted, and unknown is never retried.
function nativeReply(targetAgentId, r, itself) {
  const state = r.request ? r.request.state : "";
  const again = r.duplicate ? " (already requested)" : "";
  if (state === "deferred") {
    return `DEFERRED ${r.command} for ${targetAgentId}${again}: typed once into its ` +
      "console when its turn ends at the idle prompt, and dropped if that console is stopped or replaced first. " +
      `Nothing is queued yet; ${itself ? "finish the reply." : "you get a message if it is dropped."}`;
  }
  if (state === "queued") {
    return `QUEUED ${r.command} for ${targetAgentId}${again} as guarded input ` +
      `(control ${r.controlId}): its host types it only while this process is idle at its prompt. Written is not ` +
      `compacted; ${itself ? "finish the reply." : "whether it compacted shows on its console (comms_console_tail)."}`;
  }
  if (state) return r.note;
  return `QUEUED ${r.command} to ${targetAgentId}'s console (terminal ${r.terminalId}, control ${r.controlId}). ` +
    "Not confirmation: the bytes reach the PTY, and whether it compacted shows on its console (comms_console_tail). It keeps its session.";
}

async function compactByHandoff({ from, targetAgentId, newAgentId, role, environmentId, runtime, workspace, instructions, recentMessages, priority }, { call = httpCall } = {}) {
  const agents = (await call("GET", "/agents")).agents || {};
  const targetInfo = agents[targetAgentId] || {};
  const successorId = newAgentId || targetAgentId;
  try { validateName(successorId, "handoff agent ID"); } catch (e) { return errorText(e.message); }

  const sessionsRes = await call("GET", `/sessions?agentId=${encodeURIComponent(targetAgentId)}&limit=100`);
  const sourceSession = pickCompactSession(sessionsRes.sessions || []);
  if (!sourceSession) {
    return errorText(`No managed session record found for "${targetAgentId}". Compact needs a dashboard-managed backing session. Use comms_spawn first or adopt the identity into an environment from the dashboard.`);
  }

  const query = new URLSearchParams({ sessionId: sourceSession.id || "" });
  if (recentMessages !== undefined) query.set("recentMessages", String(recentMessages));
  const brief = await call("GET", `/agents/${encodeURIComponent(targetAgentId)}/compact/handoff-brief?${query}`);
  const packet = instructions ? `${brief.text}\n\nInstructions:\n${instructions}` : brief.text;

  const resolvedRuntime = normalizeRuntime(runtime || sourceSession.runtime || targetInfo.runtime || "generic");
  const r = await call("POST", "/spawn-requests", {
    createdBy: from,
    environmentId: environmentId || sourceSession.environmentId,
    agentId: successorId,
    role: role || targetInfo.role || "coder",
    name: successorId,
    runtime: resolvedRuntime,
    workspace: workspace || sourceSession.workspace || targetInfo.cwd || "",
    initialMessage: packet,
    subject: `Handoff compact from ${targetAgentId}`,
    priority: priority || "normal",
    mode: "managed-warm",
    resumePolicy: "fresh_context",
    metadata: {
      compactMode: "handoff",
      compactedFromAgentId: targetAgentId,
      compactedFromSessionId: sourceSession.id || "",
      compactedBy: from,
      recentMessagesToRead: brief.recentMessages,
      sameAgentId: successorId === targetAgentId,
    },
  });
  // A new successor id is defined by its host first (D8): the answer is that definition request. The same id,
  // defined, is its host's fresh-context restart (0.9.1): the answer is that lifecycle request.
  const req = r.spawnRequest || r.definitionRequest || r.lifecycleRequest || {};
  const identityText = successorId === targetAgentId ? `same agent ID "${successorId}"` : `successor "${successorId}"`;
  const queuedAs = r.lifecycleRequest ? "Its host restarts it into a fresh conversation. Restart request" : "Spawn request";
  const receipt = `Queued handoff compaction for ${identityText} from "${targetAgentId}". ${queuedAs}: ${req.id || "unknown"} [${req.status || "queued"}].`;
  const { result } = r.lifecycleRequest?.id
    ? await lifecycleAnswer(r.lifecycleRequest.id, { asker: AIFY_AGENT_ID || from, receipt })
    : { result: { content: [{ type: "text", text: receipt }] } };
  if (result.isError) return result; // No fresh session: the restart did not happen.
  return { content: [{
    type: "text",
    text: `${result.content[0].text} The fresh session is told its previous session and to read its last ` +
      `${brief.recentMessages} message(s); the old native session is not reused.`,
  }] };
}

/** The tool's handler: every parameter named here, then handed to the mode that reads it. */
async function commsCompactHandler(args) {
  const { from, targetAgentId, mode, newAgentId, role, environmentId, runtime, workspace, instructions, recentMessages, priority } = args;
  try {
    validateName(from, "from agent ID");
    validateName(targetAgentId, "target agent ID");
  } catch (e) {
    return errorText(e.message);
  }
  const handoff = { newAgentId, role, environmentId, runtime, workspace, instructions, recentMessages, priority };
  try {
    return mode === "handoff"
      ? await compactByHandoff({ from, targetAgentId, ...handoff })
      : await compactNatively({ from, targetAgentId, handoff });
  } catch (error) {
    return errorText(error.message);
  }
}

// Registers the compaction tool. A function rather than a module-scope side effect, so a fake server can
// capture the registration and a test can call the handler without an MCP transport. `z` is the caller's zod
// -- see the other tool groups for why it is not imported here.
export function registerCompactTool(server, z) {
  server.tool(
    "comms_compact",
    // Every agent re-reads this on every turn. What stays is what changes the CALLER's action, and what
    // the contracts pin: `/DESTRUCTIVE TO CONTEXT/` and `/record open decisions somewhere durable FIRST/`.
    // Which fields belong to which mode is said once, by the `mode` field and a "handoff:" prefix.
    "DESTRUCTIVE TO CONTEXT — the target continues from a summary: whatever it knew but never wrote down is gone. " +
      "Use when a managed agent is degraded by a long noisy session, not as routine hygiene. " +
      "Have it record open decisions somewhere durable FIRST.",
    {
      from: z.string().describe("Manager/coordinator agent requesting the compact"),
      targetAgentId: z.string().describe("Existing managed agent to compact"),
      mode: z.enum(["native", "handoff"]).optional().describe(
        "native (default): keeps the session; types its runtime's /compact (hermes /compress) into its managed console, " +
        "in a turn once that ends. handoff: a fresh session, told the old one and to read messages.",
      ),
      newAgentId: z.string().optional().describe("handoff: a successor id. Default: the target's own."),
      role: z.string().optional().describe("handoff: default the target's role, else coder."),
      environmentId: z.string().optional().describe("handoff: default the source session's."),
      runtime: z.string().optional().describe("handoff: default the source session's."),
      workspace: z.string().optional().describe("handoff: default the source session's."),
      instructions: z.string().optional().describe("handoff: a phase brief for the fresh session."),
      recentMessages: z.number().int().min(0).optional().describe(`handoff: read last N (default ${DEFAULT_COUNT}).`),
      priority: z.enum(["normal", "high", "urgent"]).optional().describe("handoff: priority of its brief."),
    },
    (args) => commsCompactHandler(args)
  );
}
