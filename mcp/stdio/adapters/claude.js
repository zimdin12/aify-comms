import { RuntimeAdapter } from "./base.js";
import { ClaudeController } from "../controllers/claude-controller.js";
import { readClaudeSessionId, watchClaudeSessionId } from "../claude-session-store.js";
import { ClaudeTranscripts } from "aify-wrapper/lib/claude-sessions.mjs";
import os from "os";
import { promises as fs } from "fs";

function promptText(value) {
  return typeof value === "string" && value.trim() !== "" &&
    !/^<(?:command-name|local-command-(?:caveat|stdout|stderr))>/.test(value.trimStart());
}

function hasTurn(record) {
  if (!record || record.isSidechain) return false;
  // Claude marks a prompt from a channel isMeta, like the context a hook adds, yet it starts a turn.
  if (record.isMeta && record.origin?.kind !== "channel") return false;
  const message = record.message;
  if (record.type === "assistant" && message?.role === "assistant") return true;
  if (record.type !== "user" || message?.role !== "user") return false;
  const content = message.content;
  return Array.isArray(content)
    ? content.some(part => part?.type === "text" && promptText(part.text))
    : promptText(content);
}

export class ClaudeAdapter extends RuntimeAdapter {
  get name() { return "claude-code"; }
  get displayName() { return "Claude Code"; }
  get sessionEnvVars() { return ["CLAUDE_SESSION_ID"]; }

  // Plan 2 capability matrix — see
  // docs/superpowers/specs/2026-05-25-runtime-adapter-plan2-capabilities-design.md
  get supportsResident() { return true; }
  get supportsManaged() { return true; }
  get supportsSteering() { return true; }
  get supportsInterrupt() { return true; }
  get supportsMultiClient() { return true; }
  get preferredDeliveryMode() { return "managed-via-wrapper"; }

  // Symmetric adapter contract (Phase 2: every adapter advertises these).
  // ASYMMETRY(claude): claude mints its own session id (captured via the
  // SessionStart hook → claude-session-store, keyed by AIFY_AGENT_ID), not
  // assignable by aify. aify resumes by feeding the captured id back through
  // the claude-aify wrapper.
  get sessionIdSource() { return "captured"; }

  resumeCommand(sessionId) {
    return `claude-aify --resume ${sessionId}`;
  }

  // The session of a `claude` started from another Claude Code's shell, or "" for any other claude.
  // Such a claude (an agent running `claude -p` or `claude mcp list` from its Bash tool) inherits the
  // agent's AIFY_AGENT_ID and CLAUDE_SESSION_ID, so its bridge resolved the PARENT's session handle and
  // took the agent over by the same-session relaunch rule (manager, 2026-09-26). Claude Code sets
  // CLAUDE_PID in every shell it runs and CLAUDE_CODE_SESSION_ID, its own session, in every stdio MCP
  // server it spawns, and it does not set CLAUDE_PID for an MCP server: CLAUDE_PID reaches a bridge only
  // through a claude that was itself started from a Claude Code shell (read from the claude.exe build of
  // 2026-09-26: the shell environment builder and the stdio MCP spawn). Registering with that session
  // meets the live owner's different handle, which the service refuses (409) instead of taking over.
  sessionWhenStartedFromAClaudeShell(env = process.env) {
    if (!String(env.CLAUDE_PID || "").trim()) return "";
    return String(env.CLAUDE_CODE_SESSION_ID || "").trim();
  }

  controllerFor(opts) {
    return new ClaudeController(opts);
  }

  // ASYMMETRY(claude): a start or /clear mints an id before there is a conversation to resume.
  async reportableSessionId(id, env = process.env) {
    if (!id) return id;
    const transcripts = new ClaudeTranscripts({ env, home: os.homedir() });
    const file = transcripts.find(id);
    if (!file) return "";
    try {
      const handle = await fs.open(file, "r");
      try {
        for await (const line of handle.readLines()) {
          let record;
          try { record = JSON.parse(line); } catch { continue; }
          if (hasTurn(record)) return id;
        }
      } finally {
        await handle.close();
      }
    } catch { /* Missing or unreadable: offer nothing until the next beat. */ }
    return "";
  }

  /** Call `onCapture` each time the hook captures a session for this agent: at its start and at every prompt. */
  watchSessionId({ agentId, dir }, onCapture) {
    return watchClaudeSessionId({ agentId, dir }, onCapture);
  }

  async discoverSessionId(opts = {}) {
    // A session never guesses which conversation is its own (#138, #139). In order:
    //   (a) the id its own launch captured (claude-session-hook.js);
    //   (b) the id it was launched with, CLAUDE_SESSION_ID;
    //   (c) null, until the hook has fired.
    // Not the newest transcript in its folder: after a Reset that is the conversation it left, and in a
    // shared folder it can be another agent's.
    const { env = process.env, agentId, dir } = opts;

    // (a) captured store id, keyed by agent id
    const resolvedAgentId = agentId || env.AIFY_AGENT_ID || env.AIFY_COMMS_AGENT_ID;
    const captured = readClaudeSessionId({ agentId: resolvedAgentId, lease: env.AIFY_AGENT_LEASE, dir });
    if (captured) return captured;

    // (b) explicit env
    return String(env.CLAUDE_SESSION_ID || "").trim() || null;
  }
}
