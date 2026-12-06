// The spec declares exactly the names the runtime reads, in precedence order.
// This data is also needed when stamping a checkout with no npm dependencies.
const SERVER_URL_ENV = "AIFY_SERVER_URL";
const COMMS_URL_ENV = "AIFY_COMMS_URL";
export const ENDPOINT_ENV_NAMES = Object.freeze(["CLAUDE_MCP_SERVER_URL", SERVER_URL_ENV]);
// Launcher's override aliases, not the variables the bridge reads for the result.
export const ENDPOINT_OVERRIDE_ENV = Object.freeze({
  default: Object.freeze([COMMS_URL_ENV]),
  hermes: Object.freeze([SERVER_URL_ENV, COMMS_URL_ENV]),
});
export const API_KEY_ENV_NAMES = Object.freeze(["CLAUDE_MCP_API_KEY", "AIFY_API_KEY"]);
