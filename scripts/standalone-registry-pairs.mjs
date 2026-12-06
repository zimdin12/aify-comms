// Read Wrapper's declared launch data before the standalone installer stages a launcher.
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const [module, template, registry, service] = process.argv.slice(2);
const { registryPairs } = await import(pathToFileURL(module).href);
let text = "";
try { text = readFileSync(registry, "utf8"); } catch (error) { if (error.code !== "ENOENT") throw error; }
const { pairs, problem } = registryPairs(text, template, process.env, service, "http");
if (!pairs) throw new Error(`registry ${registry} is not usable: ${problem}`);
const valueOf = (name) => {
  const pair = pairs.find(value => value.startsWith(`${name}=`));
  if (!pair) throw new Error(`Missing Wrapper registry pair ${name}`);
  return pair.slice(name.length + 1);
};
const channel = valueOf("CLAUDE_CHANNEL_PLAN_B64");
if (channel) {
  const plan = JSON.parse(Buffer.from(channel, "base64").toString("utf8"));
  if (plan.state !== "declared") throw new Error(plan.problem ?? "Invalid Wrapper channel plan");
}
const tools = channel ? ["STRICT_EXTRA_MCP_B64", "SESSION_MCP_B64", "SESSION_MCP_CODEX_B64", "SESSION_HTTP_B64"].map(valueOf).join("|") : "-";
// Three lines: plan, endpoint frame, and the four pipe-separated fragments. The last line is never empty.
console.log([channel, valueOf("ENDPOINT_OVERRIDE_FRAME"), tools].join("\n"));
