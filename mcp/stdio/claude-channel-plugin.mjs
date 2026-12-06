#!/usr/bin/env node
// The channel, as aify-wrapper's `aify-channel` plugin starts it: `node <bridge>/claude-channel-plugin.mjs`.
//
// The same channel as claude-channel.js, in the same process, so its parent is Claude itself and the orphan guard,
// the liveness gate and the runtime marker see what they always saw. It is a separate file so the plugin's command
// differs from the user-scope server's (Claude starts both then, and channel-producer.mjs picks one), and so a bridge
// that predates the gate has no plugin entry at all: the plugin's server then fails to start instead of producing
// ungated. It runs claude-channel.js's runChannel(), so the producer-gate declaration there speaks for this entry
// too, and a claude-channel.js without runChannel() fails this import rather than starting anything.

import path from "node:path";
import { fileURLToPath } from "node:url";

import { PLUGIN_ROUTE } from "./channel-producer.mjs";
import { ENDPOINT_ENV_NAMES } from "./service-env-names.mjs";
import { SERVICE_NAME } from "./service-name.mjs";

if (Boolean(process.argv[1]) && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const { AIFY_CHANNEL_ROUTE: route, AIFY_CHANNEL_SERVICE: service, AIFY_CHANNEL_ENDPOINT: endpoint } = process.env;
  if (route === PLUGIN_ROUTE && service === SERVICE_NAME && endpoint) {
    // Bind before the channel loads: its claims and shared resident duties both snapshot the endpoint on import.
    for (const name of ENDPOINT_ENV_NAMES) process.env[name] = endpoint;
  }
  const { runChannel } = await import("./claude-channel.js");
  await runChannel({ fromPlugin: true });
}
