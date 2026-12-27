import assert from "node:assert/strict";
import test from "node:test";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { ClaudeAdapter } from "../adapters/claude.js";
import { writeClaudeSessionId } from "../claude-session-store.js";
import { tmpDir } from "./_tmpdir.js";

const UUID_A = "aaaaaaaa-1111-2222-3333-444444444444";
const UUID_B = "bbbbbbbb-1111-2222-3333-444444444444";
const UUID_OTHER = "cccccccc-1111-2222-3333-444444444444";

function encodeCwd(cwd) {
  return String(cwd || "").replace(/[^a-zA-Z0-9]/g, "-");
}

function makeHome() {
  return tmpDir("aify-claude-home-");
}

function makeStoreDir() {
  return tmpDir("aify-claude-discdir-");
}

// Write a transcript .jsonl into the cwd-scoped project dir with a controlled mtime.
function writeTranscript(homeDir, cwd, uuid, mtimeMs) {
  const projDir = path.join(homeDir, ".claude", "projects", encodeCwd(cwd));
  fs.mkdirSync(projDir, { recursive: true });
  const file = path.join(projDir, `${uuid}.jsonl`);
  fs.writeFileSync(file, "{}\n");
  if (mtimeMs) fs.utimesSync(file, mtimeMs / 1000, mtimeMs / 1000);
  return file;
}

test("captured store id wins over env and cwd-scoped", async () => {
  const homeDir = makeHome();
  const dir = makeStoreDir();
  const cwd = "C:/Users/dev/project_s";
  try {
    writeTranscript(homeDir, cwd, UUID_B, Date.now());
    writeClaudeSessionId({ sessionId: UUID_A, agentId: "coder-1", dir });
    const a = new ClaudeAdapter();
    const got = await a.discoverSessionId({
      env: { CLAUDE_SESSION_ID: "env-id-should-lose" },
      homeDir, cwd, agentId: "coder-1", dir,
    });
    assert.strictEqual(got, UUID_A);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("captured store id is resolved via env.AIFY_AGENT_ID when no agentId opt", async () => {
  const homeDir = makeHome();
  const dir = makeStoreDir();
  const cwd = "C:/Users/dev/project_s";
  try {
    writeTranscript(homeDir, cwd, UUID_B, Date.now());
    writeClaudeSessionId({ sessionId: UUID_A, agentId: "env-agent", dir });
    const a = new ClaudeAdapter();
    const got = await a.discoverSessionId({
      env: { AIFY_AGENT_ID: "env-agent", CLAUDE_SESSION_ID: "env-id-should-lose" },
      homeDir, cwd, dir,
    });
    assert.strictEqual(got, UUID_A);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("env CLAUDE_SESSION_ID wins over cwd-scoped when no captured id", async () => {
  const homeDir = makeHome();
  const dir = makeStoreDir();
  const cwd = "C:/Users/dev/project_s";
  try {
    writeTranscript(homeDir, cwd, UUID_B, Date.now());
    const a = new ClaudeAdapter();
    const got = await a.discoverSessionId({
      env: { CLAUDE_SESSION_ID: "  env-wins-id  " },
      homeDir, cwd, agentId: "no-captured-agent", dir,
    });
    assert.strictEqual(got, "env-wins-id");
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("a managed agent without a captured or launch id gets none, however new its folder's transcripts are", async () => {
  const homeDir = makeHome();
  const dir = makeStoreDir();
  const cwd = "C:/Users/dev/project_s";
  try {
    writeTranscript(homeDir, cwd, UUID_B, Date.now());
    writeTranscript(homeDir, "C:/Users/dev/other_repo", UUID_OTHER, Date.now());
    const a = new ClaudeAdapter();
    const env = { AIFY_SESSION_MODE: "managed", AIFY_AGENT_CWD: cwd };
    assert.strictEqual(await a.discoverSessionId({ env, homeDir, cwd, agentId: "no-captured-agent", dir }), null);
    env.CLAUDE_SESSION_ID = UUID_A;
    assert.strictEqual(await a.discoverSessionId({ env, homeDir, cwd, agentId: "no-captured-agent", dir }), UUID_A);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});

test("nothing available -> null", async () => {
  const homeDir = makeHome();
  const dir = makeStoreDir();
  try {
    const a = new ClaudeAdapter();
    const got = await a.discoverSessionId({
      env: {}, homeDir, cwd: "C:/nope/empty", agentId: "no-captured-agent", dir,
    });
    assert.strictEqual(got, null);
  } finally {
    fs.rmSync(homeDir, { recursive: true, force: true });
    fs.rmSync(dir, { recursive: true, force: true });
  }
});
