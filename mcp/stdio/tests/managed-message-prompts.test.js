import assert from "node:assert/strict";

const { buildSystemPrompt, buildUserPrompt } = await import("../runtimes.js");

const agentInfo = { role: "coder", instructions: "Own frontend polish." };

const dashboardSystem = buildSystemPrompt("project-s-coder", agentInfo, {
  from: "dashboard",
  subject: "Can you check this?",
  requireReply: true,
});
const dashboardUser = buildUserPrompt({
  from: "dashboard",
  type: "request",
  subject: "Can you check this?",
  body: "What is broken?",
  requireReply: true,
});
assert.match(dashboardSystem, /human\/operator/);
assert.match(dashboardSystem, /final plain text is the chat reply/);
assert.match(dashboardSystem, /stores that final answer in dashboard chat/);
assert.match(dashboardSystem, /final plain text is only this turn's reply/);
assert.match(dashboardSystem, /not a lockstep protocol/);
assert.match(dashboardSystem, /every message as a small contract/);
assert.match(dashboardSystem, /Managed visibility rule/);
assert.match(dashboardSystem, /do not rely on stdout, logs, tool output, or run summaries/);
assert.match(dashboardSystem, /comms_send\(to="project-s-coder", type="request", queueIfBusy=true/);
assert.doesNotMatch(dashboardSystem, /comms_send\(from="project-s-coder", to="dashboard"/);
assert.match(dashboardUser, /Reply to the dashboard user in final plain text/);
assert.match(dashboardUser, /Do not end silently/);
assert.match(dashboardUser, /Close the visible contract/);
assert.match(dashboardUser, /coordinate mid-turn and work in parallel/);
assert.match(dashboardUser, /Self-continuation is allowed/);

const channelSystem = buildSystemPrompt("project-s-coder", agentInfo, {
  from: "project-s-manager",
  subject: "#project-s: Who can verify the dashboard?",
  requireReply: false,
});
const channelUser = buildUserPrompt({
  from: "project-s-manager",
  type: "request",
  subject: "#project-s: Who can verify the dashboard?",
  body: "@project-s-coder please verify the chat polish.",
  requireReply: false,
});
assert.match(channelSystem, /channel\/group message/);
assert.match(channelSystem, /Reply in the channel only when you are named/);
assert.match(channelSystem, /managed background run/);
assert.match(channelSystem, /Final plain text is the current reply/);
assert.match(channelSystem, /Use comms_send only for separate out-of-band messages/);
assert.match(channelUser, /answer in final plain text/);
assert.match(channelUser, /Reply delivery: final plain text is threaded and delivered/);
assert.match(channelUser, /Do not create broad acknowledgement loops/);
assert.match(channelUser, /Use comms_send only for separate out-of-band updates/);

const directSystem = buildSystemPrompt("project-s-coder", agentInfo, {
  from: "project-s-manager",
  subject: "Review this",
  requireReply: true,
});
assert.match(directSystem, /put the reply in final plain text/);
assert.match(directSystem, /do not call comms_send for this current reply/);

console.log("managed-message-prompts.test.js: all assertions passed");
