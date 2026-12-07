// The spec declares exactly the names the runtime reads, in precedence order.
// This data is also needed when stamping a checkout with no npm dependencies.
import { SERVICE_NAME } from "./service-name.mjs";

const SERVER_URL_ENV = "AIFY_SERVER_URL";
const COMMS_URL_ENV = "AIFY_COMMS_URL";
export const ENDPOINT_ENV_NAMES = Object.freeze(["CLAUDE_MCP_SERVER_URL", SERVER_URL_ENV]);
// Launcher's override aliases, not the variables the bridge reads for the result.
export const ENDPOINT_OVERRIDE_ENV = Object.freeze({
  default: Object.freeze([COMMS_URL_ENV]),
  hermes: Object.freeze([SERVER_URL_ENV, COMMS_URL_ENV]),
});
export const API_KEY_ENV_NAMES = Object.freeze(["CLAUDE_MCP_API_KEY", "AIFY_API_KEY"]);

export const LAUNCH_ENV_NAMES = Object.freeze([
  "AIFY_LAUNCH_SERVICE", "AIFY_LAUNCH_ENDPOINT", "AIFY_LAUNCH_MCP_TRANSPORT",
]);

// A launch fact is not a registry setting or a source of credentials.
export function ownedCommsLaunch(env = process.env) {
  const [service, endpoint, transport] = LAUNCH_ENV_NAMES.map(name => env[name]);
  if (service !== SERVICE_NAME || (transport !== "http" && transport !== "stdio")) return null;
  const authority = /^https?:\/\/([^/\\\s?#]+)[^\\\s]*$/i.exec(endpoint || "")?.[1];
  if (!authority || authority.includes("@")) return null;
  try {
    const url = new URL(endpoint);
    if (!url.hostname || url.username || url.password) return null;
    return { endpoint, transport };
  } catch { return null; }
}

// MCP servers may have their own endpoint and key. Do not retarget that pair using inherited launch facts.
export function commsBridgeEndpoint(env = process.env, launch = ownedCommsLaunch(env)) {
  return ENDPOINT_ENV_NAMES.map(name => env[name]).find(Boolean) || launch?.endpoint || "";
}
