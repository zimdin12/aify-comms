// Claude Code does not wait for the notify hook (`async`, install.sh; #110). So checks overlap as a rule, and a check
// can end after the Claude Code that started it. Real hook processes against a stand-in inbox.
import assert from "node:assert/strict";
import test from "node:test";
import http from "node:http";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";

const SCRIPT = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "notify-check.js");
const message = (id) => ({ id, from: "peer", priority: "normal", subject: id, body: `body of ${id}` });

/** One inbox and one scratch home. `check` runs a hook; `held` keeps the inbox from answering until it is resolved. */
async function withInbox(messages, fn) {
  const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "aify-notify-background-"));
  const inbox = { messages, held: null, asked: () => {}, reads: 0 };
  const server = http.createServer(async (req, res) => {
    const answer = JSON.stringify(req.url.startsWith("/api/v1/messages/inbox/")
      ? { total: inbox.messages.length, messages: inbox.messages } : {});
    if (req.method === "GET") { inbox.reads += 1; inbox.asked(); await inbox.held; }
    res.end(answer);
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const rateFile = path.join(scratch, "aify-notify-fixturechief.ts");
  inbox.check = ({ claude = "11", session = "s-1", soon = false, payload = {} } = {}) => new Promise((resolve, reject) => {
    if (!soon) fs.rmSync(rateFile, { force: true }); // ten seconds have passed
    const child = spawn(process.execPath, [SCRIPT], { cwd: scratch, env: {
      PATH: process.env.PATH, SystemRoot: process.env.SystemRoot || "", HOME: scratch, USERPROFILE: scratch, TEMP: scratch, TMP: scratch,
      AIFY_COMMS_URL: `http://127.0.0.1:${server.address().port}`, AIFY_AGENT_ID: "fixturechief",
      AIFY_SERVICE_REGISTRY: path.join(scratch, "no-registry.json"), CLAUDE_PID: claude } });
    let out = "", err = "";
    child.stdout.on("data", (d) => { out += d; });
    child.stderr.on("data", (d) => { err += d; });
    child.on("error", reject);
    child.on("close", () => resolve({ shown: [...out.matchAll(/body of (m-\d+)/g)].map((m) => m[1]), err }));
    child.stdin.end(JSON.stringify({ hook_event_name: "PostToolUse", tool_name: "Read", session_id: session, ...payload }));
  });
  inbox.lock = path.join(scratch, "aify-notify-fixturechief.lock");
  try { await fn(inbox); } finally { server.close(); fs.rmSync(scratch, { recursive: true, force: true }); }
}

test("only a check that asks the service looks up the key", () => withInbox([message("m-1")], async (inbox) => {
  // The lookup says on stderr that this home has no registry. On Windows a stored key costs two icacls runs.
  const lookedUp = /credential unavailable/;
  assert.match((await inbox.check()).err, lookedUp, "control: a full check looks the key up");
  assert.doesNotMatch((await inbox.check({ soon: true })).err, lookedUp, "a check within ten seconds of another did");
  assert.doesNotMatch((await inbox.check({ payload: { agent_id: "child" } })).err, lookedUp, "a subagent's check did");
  assert.equal(inbox.reads, 1);
}));

test("a message that arrives while a slow check is under way is shown once, whichever check ends last", () => withInbox([message("m-1")], async (inbox) => {
  let answer;
  inbox.held = new Promise((resolve) => { answer = resolve; });
  const asked = new Promise((resolve) => { inbox.asked = resolve; });
  const slow = inbox.check();
  await asked; // its answer is already decided: m-1 alone
  inbox.messages = [message("m-2"), message("m-1")];
  const overlapping = await inbox.check(); // ends before the older check does
  answer();
  const all = [(await slow).shown, overlapping.shown, (await inbox.check()).shown, (await inbox.check()).shown];
  assert.deepEqual(all, [["m-1"], [], ["m-2"], []]);
}));

test("a check that outlives Claude Code frees the agent, and the resumed session is shown what nobody read", () => withInbox([message("m-1")], async (inbox) => {
  assert.deepEqual((await inbox.check()).shown, ["m-1"]);
  inbox.messages = [message("m-2"), message("m-1")];
  assert.deepEqual((await inbox.check()).shown, ["m-2"], "control: printed, but this Claude Code has quit");
  assert.ok(!fs.existsSync(inbox.lock), "its lock stayed");

  const resumed = { claude: "12" };
  assert.deepEqual((await inbox.check(resumed)).shown, ["m-2"], "only the last notice comes again");
  assert.deepEqual((await inbox.check(resumed)).shown, [], "and it comes again once");
}));
