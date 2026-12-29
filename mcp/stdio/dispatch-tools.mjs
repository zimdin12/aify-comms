// Dispatch: sending work to another agent and following what happens to it.
//
// Four MCP tools — `comms_run_status`, `comms_contracts`, `comms_run_interrupt`, `comms_interrupt` —
// plus the helper only they use. v0.5.4 layer 2 of the server.js decomposition, and the first tool
// group to move. Handing work to an agent is `comms_send`'s job (DECISIONS.md, 0.7.5).
//
// WHY THIS GROUP WENT FIRST. It was measurable. Its closure is exactly two helpers, both
// group-exclusive; it needs no module state; and neither `comms_register` nor `runDispatchLoop` is
// reachable from it — those two carry a 53-function closure between them and were excluded on that
// basis before this slice began.
//
// THE DEPENDENCY LIST WAS WRONG THE FIRST TIME, WHICH IS THE USEFUL PART. This group was measured as
// depending on `IS_REMOTE` and `AIFY_AGENT_ID`, and an attempt to move it under that assumption was
// reverted: `commsInterruptHandler` must be a module-level export to be testable, and a module-level
// export cannot see a wrapper function's parameter. The premise was the error. Both names have 50+
// readers across the bridge and are properties of the PROCESS, not of this group — they now have
// owners (`aify-service-endpoint.mjs`, `launch-identity.mjs`) and are imported below like anything
// else. A name a group reads is not thereby a name the group owns; count the readers outside it.
//
// WHY `z` IS A PARAMETER AND NOT AN IMPORT, which looks like an inconsistency and is not. server.js
// loads zod through `await import("zod")` placed deliberately BELOW its `AIFY_BRIDGE_DISABLED`
// early-exit: in RPC-child mode the bridge exits before the MCP SDK or zod is ever loaded. A static
// `import { z } from "zod"` here would be hoisted above that guard by every importer and quietly undo
// it. `rpc-child-bridge-disabled.test.js` is what protects that, and it should keep passing for the
// reason it was written rather than by luck.
//
// DEPLOYMENT: host code. Inert until `install.sh` is re-run (sequentially, never in parallel) AND every
// wrapper relaunches. Running bridges keep executing the copy they loaded at boot.

import { httpCall } from "./aify-service-endpoint.mjs";
import { AIFY_AGENT_ID } from "./launch-identity.mjs";
import { quoteUntrustedSubject } from "./quote-subject.mjs";
import { replyExpectationSummary } from "./tool-response-format.mjs";

// PRIVATE, and byte-identical to the server.js original including its lack of an export.
//
// It briefly carried an `export` here, on the standard that an extracted module should export what it
// extracts. The reviewer overruled that for group-private helpers: the module exports its OWNER SURFACE
// — `registerDispatchTools` — and a helper with no consumer outside the group stays inside it. A test
// is not a consumer that justifies widening a module's API; the wording this produces is asserted
// through `comms_contracts`, which is the only thing that calls it.
const fence = (text) => "```\n" + String(text || "").replace(/```/g, "'''") + "\n```";

function oneLine(text, limit) {
  const flat = String(text || "").split(/\s+/).filter(Boolean).join(" ");
  return flat.length <= limit ? flat : `${flat.slice(0, Math.max(limit - 1, 0)).trimEnd()}…`;
}

function summarizeContract(contract = {}) {
  const route = `${contract.from || "?"} -> ${contract.targetAgentId || "?"}`;
  const state = String(contract.state || "sent").replace(/_/g, " ");
  const subject = contract.subject || contract.id || "(no subject)";
  const age = Number(contract.ageMinutes || 0);
  const ageText = Number.isFinite(age) ? (age >= 60 ? `${Math.round(age / 6) / 10}h` : `${Math.round(age)}m`) : "?";
  const reminders = contract.reminderCount ? `, reminders=${contract.reminderCount}` : "";
  const reply = contract.resultPreview ? `\n  answer: ${String(contract.resultPreview).slice(0, 180)}` : "";
  return `- ${state.toUpperCase()} ${route} (${ageText}${reminders}) ${subject}${reply}`;
}

export async function commsInterruptHandler({ agentId, from }, { httpCall: call = httpCall } = {}) {
  try {
    const r = await call("POST", `/agents/${encodeURIComponent(agentId)}/console/input`, {
      text: "\u0003",
      enter: false,
      from: from || AIFY_AGENT_ID || "",
    });
    if (!r.ok) {
      return { content: [{ type: "text", text: r.message || `Could not interrupt ${agentId}.` }], isError: true };
    }
    return {
      content: [{ type: "text", text: `Interrupted ${agentId} through its live console (terminal ${r.terminalId}, control ${r.controlId}).` }],
    };
  } catch (error) {
    return { content: [{ type: "text", text: error.message }], isError: true };
  }
}

// Registers the four dispatch tools on an MCP server.
//
// A FUNCTION AND NOT MODULE-SCOPE SIDE EFFECT, deliberately. Registration at import time would fire on
// any import, including a test's — which is precisely how the tools become testable: a fake server
// object records what was registered, and the handlers can then be called directly without an MCP
// transport, a child process, or a live service.
//
// `z` is the caller's zod; see the note at the top of this file for why it is not imported here.
//
// The four bodies below are the original server.js text, indented one level to sit inside this
// function. Nothing else about them changed.
export function registerDispatchTools(server, z) {
  server.tool(
    "comms_run_status",
    "Inspect a dispatched run: its status, recent events, and any control requests against it.",
    {
      runId: z.string().describe("Dispatch run ID"),
    },
    async ({ runId }) => {

      const r = await httpCall("GET", `/dispatch/runs/${encodeURIComponent(runId)}`);
      const run = r.run;
      const handed = run.status === "completed" && run.runtime === "claude-code" && !run.requireReply &&
        (run.events || []).some((event) => event.type === "delivered" &&
          ["Delivered to Claude channel bridge", "Delivered and completed by channel bridge"].includes(event.body));
      const status = handed ? "handed to the session; delivery alone does not confirm action" : run.status;
      const reply = handed
        ? (run.resultMessageId ? `linked reply (${run.resultMessageId})` : "no linked reply (none required)")
        : replyExpectationSummary(run);
      // A run's summary, error and event bodies are written by the TARGET's runtime: another agent's text.
      // Summary and error are fenced as an inbox body is; an event body is folded onto one clipped line so
      // it keeps the list intact (the service's copy did this first, reviewer report 2026-08-18).
      const events = (run.events || []).slice(-10).map((event) => `- ${event.createdAt} [${event.type}] ${oneLine(event.body, 200)}`);
      const controls = (run.controls || []).slice(-10).map((control) =>
        `- ${control.requestedAt} [${control.action}/${control.status}] ${control.from || "unknown"}${control.response ? ` -> ${control.response}` : ""}`
      );
      return {
        content: [{
          type: "text",
          text:
            `${run.id} -> ${run.targetAgentId}\n` +
            `Status: ${status}\n` +
            `Reply: ${reply}\n` +
            `Runtime: ${run.runtime || "unknown"}\n` +
            `Subject: ${quoteUntrustedSubject(run.subject, 240)}\n` +
            `Requested: ${run.requestedAt}\n` +
            (run.startedAt ? `Started: ${run.startedAt}\n` : "") +
            (run.finishedAt ? `${handed ? "Handed over" : "Finished"}: ${run.finishedAt}\n` : "") +
            (run.blockedByActiveRun?.runId ? `Blocked by active run: ${run.blockedByActiveRun.runId}${run.blockedByActiveRun.subject ? ` (${quoteUntrustedSubject(run.blockedByActiveRun.subject, 120)})` : ""}\n` : "") +
            // Why a queued run's start waits, sent by the service only while it does. It names a host's machine id,
            // which that host reported, so it is folded onto one clipped line.
            (typeof run.waitingReason === "string" && run.waitingReason.trim() ? `Waiting: ${oneLine(run.waitingReason, 240)}\n` : "") +
            (run.externalThreadId ? `Thread: ${run.externalThreadId}\n` : "") +
            (run.externalTurnId ? `Turn: ${run.externalTurnId}\n` : "") +
            (run.summary ? `\nSummary:\n${fence(run.summary)}\n` : "") +
            (run.error ? `\nError:\n${fence(run.error)}\n` : "") +
            (events.length ? `\nRecent events:\n${events.join("\n")}` : "") +
            (controls.length ? `\nRecent controls:\n${controls.join("\n")}` : ""),
        }],
      };
    }
  );

  server.tool(
    "comms_contracts",
    "Who owes whom a reply or work, derived from messages and runs: what is open, what is overdue, and whether unread counts are real work.",
    {
      agentId: z.string().optional().describe("Contracts this agent owes"),
      fromAgent: z.string().optional().describe("Contracts owed to this sender"),
      state: z.enum(["open", "overdue", "working", "queued", "seen", "sent", "missing_reply", "failed", "answered", "closed"]).optional().describe("Filter by computed contract state. Defaults to open."),
      category: z.enum(["direct", "channel", "self_wake"]).optional().describe("Defaults to direct."),
      includeClosed: z.boolean().optional().describe("Include answered/closed recent contracts. Default false."),
      limit: z.number().int().min(1).max(200).optional().describe("Max contracts to return. Default 25."),
    },
    async ({ agentId, fromAgent, state, category, includeClosed, limit }) => {
      const params = new URLSearchParams();
      if (agentId) params.set("agentId", agentId);
      if (fromAgent) params.set("fromAgent", fromAgent);
      params.set("state", state || "open");
      params.set("category", category || "direct");
      if (includeClosed) params.set("includeClosed", "true");
      params.set("limit", String(limit || 25));
      const r = await httpCall("GET", `/contracts?${params.toString()}`);
      const contracts = r.contracts || [];
      const summary = r.summary || {};
      const header =
        `Contracts: ${summary.total || contracts.length}; open=${summary.open || 0}; overdue=${summary.overdue || 0}; ` +
        `working=${summary.working || 0}; queued=${summary.queued || 0}; missingReply=${summary.missingReply || 0}; answered=${summary.answered || 0}`;
      const body = contracts.length ? contracts.map(summarizeContract).join("\n") : "No matching contracts.";
      return { content: [{ type: "text", text: `${header}\n${body}` }] };
    }
  );

  server.tool(
    "comms_run_interrupt",
    "Interrupt an active dispatched RUN, or cancel one still queued. No dispatched run? Use comms_interrupt.",
    {
      runId: z.string().describe("Dispatch run ID"),
      from: z.string().optional().describe("Your agent ID"),
    },
    async ({ runId, from }) => {
      try {
        const r = await httpCall("POST", `/dispatch/runs/${encodeURIComponent(runId)}/control`, {
          from_agent: from || "",
          action: "interrupt",
        });
        if (r.status === "cancelled") {
          return { content: [{ type: "text", text: `${runId} was still queued, so it was cancelled before delivery.` }] };
        }
        return {
          content: [{ type: "text", text: `Interrupt requested for ${runId}. Control ID: ${r.controlId}` }],
        };
      } catch (error) {
        return { content: [{ type: "text", text: error.message }], isError: true };
      }
    }
  );

  server.tool(
    "comms_interrupt",
    "Send Ctrl+C to a managed agent's console. It also stops turns typed directly into the TUI. For a dispatched run use comms_run_interrupt, which is tracked.",
    {
      agentId: z.string().describe("Target agent ID"),
      from: z.string().optional().describe("Your agent ID"),
    },
    (args) => commsInterruptHandler(args),
  );
}
