// Every comms tool, called through the real McpServer, once with an optional field left out and once with it filled
// the way a model fills it: "" for a string (an enum included), 0 for a number, false for a boolean, [] for a list,
// {} for an object. The service is the tool-replies loopback recorder, so each call records the requests that reach
// the service as well as the answer the agent reads. A filled field must make the same requests and get the same
// answer as the field left out.
//
// Each tool starts from every recorded tool-replies case of it that succeeds (comms_register, which has none, from
// REGISTER below), so a field is tried in each mode a case covers. A field the case already sets is compared as the
// case without it against the case with it emptied. A difference prints the field, the case, and the request keys or
// answer that changed, never a whole request: comms_register's carries this machine's identity.
//
// Usage, from the repository root: node docs/evidence/empty-values-2026-12-20/check.mjs [tool]
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const REPO = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const replay = await import(pathToFileURL(path.join(REPO, "mcp", "stdio", "tests", "tool-replies", "replay.mjs")).href);

const REGISTER = {
  name: "register a resident",
  tool: "comms_register",
  args: { agentId: "agent-a", role: "coder" },
  routes: {
    "POST /agents": { body: { ok: true, agentId: "agent-a" } },
    "GET /agents/agent-a": { body: { agent: { id: "agent-a", status: "online" } } },
    "GET /agents": { body: { agents: [] } },
  },
};

/** The empty value a model sends for an optional field it has nothing for. */
function filler(schema) {
  const types = new Set([schema.type, ...(schema.anyOf || []).map((option) => option.type)].flat().filter(Boolean));
  if (types.has("string")) return "";
  if (types.has("integer") || types.has("number")) return 0;
  if (types.has("boolean")) return false;
  if (types.has("array")) return [];
  if (types.has("object")) return {};
  return undefined;
}

const service = await replay.startService();
const client = await replay.jsToolClient(service.url);
const { tools } = await client.listTools();
const cases = replay.loadCases();

async function once(testCase, args) {
  service.serve(testCase.routes);
  const result = await client.callTool({ name: testCase.tool, arguments: args });
  return {
    requests: service.requests.map(({ method, path: at, body }) => ({ method, path: at, body })),
    text: (result.content || []).map((part) => part.text ?? "").join("\n"),
    isError: Boolean(result.isError),
  };
}

/** What changed between the two calls: the first request that differs, by its changed body keys, or else the answer. */
function change(left, filled) {
  for (let i = 0; i < Math.max(left.requests.length, filled.requests.length); i++) {
    const a = left.requests[i];
    const b = filled.requests[i];
    if (JSON.stringify(a) === JSON.stringify(b)) continue;
    if (!a || !b || a.method !== b.method || a.path !== b.path) return `asked ${b ? `${b.method} ${b.path}` : "nothing"} instead of ${a ? `${a.method} ${a.path}` : "nothing"}`;
    const keys = [...new Set([...Object.keys(a.body || {}), ...Object.keys(b.body || {})])]
      .filter((key) => JSON.stringify(a.body?.[key]) !== JSON.stringify(b.body?.[key]));
    return `${b.method} ${b.path} body ${keys.map((key) => `${key}: ${JSON.stringify(a.body?.[key])} -> ${JSON.stringify(b.body?.[key])}`).join(", ")}`;
  }
  const answer = filled.text.split("\n")[0].slice(0, 140);
  return filled.isError && !left.isError ? `refused: ${answer}` : `answered: ${answer}`;
}

const only = process.argv[2];
const found = [];
let fields = 0;
let calls = 0;
for (const tool of tools) {
  if (only !== undefined && tool.name !== only) continue;
  const bases = tool.name === "comms_register" ? [REGISTER] : cases.filter((c) => c.tool === tool.name && !c.isError);
  if (!bases.length) {
    found.push(`FAIL ${tool.name}: no successful case to start from`);
    continue;
  }
  const required = new Set(tool.inputSchema.required || []);
  for (const [name, schema] of Object.entries(tool.inputSchema.properties || {})) {
    const value = filler(schema);
    if (required.has(name) || value === undefined) continue;
    fields++;
    for (const base of bases) {
      const { [name]: _, ...without } = base.args || {};
      const left = await once(base, without);
      const filled = await once(base, { ...without, [name]: value });
      calls += 2;
      if (JSON.stringify(left) === JSON.stringify(filled)) continue;
      const kind = filled.isError && !left.isError ? "REFUSED" : "DIFFERS";
      found.push(`${kind} ${tool.name}.${name}=${JSON.stringify(value)} (case "${base.name}"): ${change(left, filled)}`);
      break;
    }
  }
}
for (const line of found) console.log(line);
console.log(`${fields} filled fields over ${only ?? `${tools.length} tools`} (${calls} calls); ${found.length} answered or asked differently from the field left out`);
await service.close();
process.exit(found.length === 0 ? 0 : 1);
