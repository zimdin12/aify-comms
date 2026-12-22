// HOW A QUEUED RESTART OR REMOVAL ENDED, in the service's words (`service/api_core/lifecycle_answers.py`): it waits
// up to 10 s for the host, and an agent acting on itself is answered at once. Read by every tool that queues one:
// comms_restart, comms_remove_agent, and comms_compact when it restarts an agent under its own id.
//
// `receipt` is what the tool says when the service cannot answer (one from before the route): still true.
//
// DEPLOYMENT: host code. Inert until `install.sh` is re-run AND every wrapper relaunches.

import { httpCall } from "./aify-service-endpoint.mjs";

export async function lifecycleAnswer(requestId, { asker, receipt }) {
  let ended = null;
  try {
    ended = await httpCall("POST", `/agent-lifecycle-requests/${encodeURIComponent(requestId)}/answer`, { asker: asker || "" });
  } catch { /* The receipt below. */ }
  const status = ended?.request?.status;
  const content = [{ type: "text", text: ended?.text || receipt }];
  return { done: status === "done", result: status === "refused" || status === "failed" ? { content, isError: true } : { content } };
}
