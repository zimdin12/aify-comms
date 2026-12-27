import { RuntimeAdapter } from "./base.js";
import { ClaudeController } from "../controllers/claude-controller.js";
import { readClaudeSessionId } from "../claude-session-store.js";
import { ClaudeTranscripts } from "aify-wrapper/lib/claude-sessions.mjs";
import path from "path";
import os from "os";
import { promises as fs } from "fs";

// claude project-dir encoding: cwd.replace(/[^a-zA-Z0-9]/g,'-')
function encodeClaudeCwd(cwd) {
  return String(cwd || "").replace(/[^a-zA-Z0-9]/g, "-");
}

function promptText(value) {
  return typeof value === "string" && value.trim() !== "" &&
    !/^<(?:command-name|local-command-(?:caveat|stdout|stderr))>/.test(value.trimStart());
}

function hasTurn(record) {
  if (!record || record.isMeta || record.isSidechain) return false;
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

  // ASYMMETRY(claude): /clear creates a resumable file before there is a conversation.
  async reportableSessionId(id, env = process.env, mode = env.AIFY_SESSION_MODE) {
    if (!id || String(mode || "").trim().toLowerCase() === "managed") return id;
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

  async discoverSessionId(opts = {}) {
    // Session-id truth (2026-05-30, #138): managed claude agents must report
    // their OWN session id, not a machine-global filesystem guess. Precedence:
    //   (a) captured store id (written by claude-session-hook.js, keyed by
    //       AIFY_AGENT_ID — robust on Windows where the hook runs via a shell
    //       so pid/ppid keying is fragile) — the authoritative, per-session
    //       signal that defeats team-in-one-dir contamination.
    //   (b) explicit CLAUDE_SESSION_ID env.
    //   (c) cwd-SCOPED freshest .jsonl in THIS agent's own project dir only.
    //   (d) null. NEVER scan all projects / machine-global freshest.
    const {
      env = process.env,
      homeDir = os.homedir(),
      cwd,
      agentId,
      dir,
    } = opts;

    // (a) captured store id, keyed by agent id
    const resolvedAgentId = agentId || env.AIFY_AGENT_ID || env.AIFY_COMMS_AGENT_ID;
    const captured = readClaudeSessionId({ agentId: resolvedAgentId, dir });
    if (captured) return captured;

    // (b) explicit env
    const envId = String(env.CLAUDE_SESSION_ID || "").trim();
    if (envId) return envId;

    // A resident can share a project with other sessions. Only a capture or launch id names its own.
    if (String(opts.sessionMode || env.AIFY_SESSION_MODE || "").trim().toLowerCase() !== "managed") return null;
    // (c) managed launch fallback
    const scopedCwd = cwd || env.AIFY_AGENT_CWD || process.cwd();
    const projDir = path.join(homeDir, ".claude", "projects", encodeClaudeCwd(scopedCwd));
    let files;
    try { files = await fs.readdir(projDir); }
    catch { return null; }

    let newest = null;
    for (const f of files) {
      if (!f.endsWith(".jsonl")) continue;
      const full = path.join(projDir, f);
      try {
        const stat = await fs.stat(full);
        if (!stat.isFile()) continue;
        if (!newest || stat.mtimeMs > newest.mtime) {
          newest = { name: f, mtime: stat.mtimeMs };
        }
      } catch { /* skip */ }
    }
    if (!newest) return null;

    const uuidMatch = newest.name.match(/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/i);
    if (uuidMatch) return uuidMatch[0];
    // Fallback: strip extension
    const base = newest.name.replace(/\.jsonl$/, "");
    if (base.length > 0 && base.length < 128) return base;
    return null;
  }
}
