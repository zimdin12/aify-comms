// A model with nothing for an optional field often sends it anyway, empty. Each case below is one way that changed
// what reached the service before the empty values were left out at the edge (register-tools.mjs). Every call goes
// through the real McpServer and the tool-replies loopback recorder, so the assertion is on the request the service
// would have received.

import test from "node:test";
import assert from "node:assert/strict";

import { CASES_DIR, jsToolClient, loadCases, startService } from "./tool-replies/replay.mjs";
import { isEmptyValue, leaveOutEmptyOptionals, optionalFieldsOfZod, withoutEmptyOptionals } from "../empty-optionals.mjs";

const service = await startService();
const client = await jsToolClient(service.url);
const cases = loadCases();
test.after(() => service.close());

/** The recorded case named `name`, called with `args` laid over its own: what reached the service, and the answer. */
async function call(name, args) {
  const base = cases.find((c) => c.name === name);
  assert.ok(base, `no tool-replies case named "${name}" in ${CASES_DIR}`);
  service.serve(base.routes);
  const result = await client.callTool({ name: base.tool, arguments: { ...base.args, ...args } });
  return {
    requests: service.requests,
    text: (result.content || []).map((part) => part.text ?? "").join("\n"),
    isError: Boolean(result.isError),
  };
}

const SPAWN = "spawn on the first host that can claim it";
const SEND = "a request queued for one, another not started; defaults in the body; the reply note";

test('comms_spawn forkFrom:"" spawns ordinarily instead of taking the fork path the service refuses', async () => {
  const { requests } = await call(SPAWN, { forkFrom: "" });
  assert.equal(`${requests[0].method} ${requests[0].path}`, "GET /environments", "an ordinary spawn first reads the hosts");
  assert.ok(requests.every((r) => !r.body || !("forkFrom" in r.body)), "no request names a fork source");
});

test('comms_register description:"" keeps the stored description instead of clearing it', async () => {
  service.serve({ "POST /agents": { body: { ok: true, agentId: "agent-a" } }, "GET /agents/agent-a": { body: { agent: {} } } });
  await client.callTool({ name: "comms_register", arguments: { agentId: "agent-a", role: "coder", description: "" } });
  const posted = service.requests.find((r) => r.method === "POST" && r.path === "/agents");
  assert.equal(posted.body.description, null, "null is the service's keep-what-is-stored");
});

test('an empty enum is the default, not a refusal: comms_send priority:""', async () => {
  const { requests, isError, text } = await call(SEND, { priority: "" });
  assert.equal(isError, false, text);
  assert.equal(requests[0].body.priority, "normal");
});

test("a 0 under a minimum of 1 is the default, not a refusal: comms_console_tail lines:0", async () => {
  const { requests, text } = await call("a live console, rebuilt after a restart", { lines: 0 });
  assert.equal(requests[0]?.path, "/agents/agent-b/console?lines=40", text);
});

test("comms_compact recentMessages:0 asks for the default brief, not one with no messages", async () => {
  const { requests } = await call("handoff to the same id, from the liveliest session", { recentMessages: 0 });
  const brief = requests.find((r) => r.path.includes("/compact/handoff-brief"));
  assert.ok(brief && !brief.path.includes("recentMessages"), brief?.path);
});

test("comms_files limit:0 lists the default page, not one artifact", async () => {
  const { text } = await call("files: all", { limit: 0 });
  assert.doesNotMatch(text, /showing 1 of/);
});

test("a retired steer:false no longer leaves a busy recipient without a run", async () => {
  const { requests } = await call(SEND, { steer: false });
  assert.equal(requests[0].body.steer, true);
  const channel = await call("explicitly mention everyone", { steer: false });
  assert.equal(channel.requests[0].body.steer, true);
});

test("requireReply:false is the same as leaving it out", async () => {
  const { requests } = await call(SEND, { requireReply: false });
  assert.equal("requireReply" in requests[0].body, false);
});

test("comms_console_input submits unless typeOnly is true; a retired enter:false is ignored", async () => {
  const submit = await call("type an answer and Enter", { enter: false });
  assert.equal(submit.requests[0].body.enter, true);
  const typed = await call("type an answer and Enter", { typeOnly: true });
  assert.equal(typed.requests[0].body.enter, false);
});

test("CONTROL: a required field sent empty reaches the service as sent", async () => {
  const { requests } = await call(SEND, { subject: "" });
  assert.equal(requests[0].body.subject, "");
});

test("only the empty values of optional fields are dropped; false is a value", () => {
  for (const value of ["", 0, [], {}]) assert.equal(isEmptyValue(value), true, JSON.stringify(value));
  for (const value of [false, null, " ", 1, ["x"], { a: 1 }, new Date(0)]) assert.equal(isEmptyValue(value), false, String(value));
  const optional = new Set(["a", "b", "c"]);
  assert.deepEqual(withoutEmptyOptionals({ a: "", b: false, c: 0, required: "" }, optional), { b: false, required: "" });
});

test("optional fields are read from the schema itself", async () => {
  const { z } = await import("zod");
  const schema = z.object({ need: z.string(), maybe: z.string().optional(), fallback: z.number().default(3) });
  assert.deepEqual([...optionalFieldsOfZod(schema)].sort(), ["fallback", "maybe"]);
});

test("a server with no validation step to wrap fails at start, not at the first call", () => {
  assert.throws(() => leaveOutEmptyOptionals({}), /no validateToolInput step/);
});

test("the published tool schemas are the ones the tools declare: the step changes calls, not tools/list", async () => {
  const { McpServer } = await import("@modelcontextprotocol/sdk/server/mcp.js");
  const { Client } = await import("@modelcontextprotocol/sdk/client/index.js");
  const { InMemoryTransport } = await import("@modelcontextprotocol/sdk/inMemory.js");
  const { z } = await import("zod");
  const { registerEveryTool } = await import("../register-tools.mjs");
  const bare = new McpServer({ name: "bare", version: "0" });
  registerEveryTool(bare, z, { ensureDispatchLoop: () => {} });
  const [clientSide, serverSide] = InMemoryTransport.createLinkedPair();
  const bareClient = new Client({ name: "bare", version: "0" });
  await Promise.all([bare.connect(serverSide), bareClient.connect(clientSide)]);
  assert.deepEqual((await client.listTools()).tools, (await bareClient.listTools()).tools);
});
