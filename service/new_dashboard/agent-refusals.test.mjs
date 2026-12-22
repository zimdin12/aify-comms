// The drawer's "Turned away" section (#75): every path with its count, and since when.

import assert from "node:assert/strict";
import { test } from "node:test";

import { AGENT_REFUSALS_ID, loadAgentRefusals, renderAgentRefusals } from "./agent-refusals.mjs";
import { state } from "./state.mjs";

const answer = {
  since: "2026-12-22T09:12:00Z",
  paths: [
    { path: "wake", says: "messages stored without waking the agent", total: 3, reasons: { offline: 2, stopped: 1 }, lastAt: "2026-12-22T10:00:00Z" },
    { path: "definition", says: "starts refused", total: 0, reasons: {}, lastAt: null },
  ],
};

test("every path shows its count and reasons, 0 included, beside the time the counting began", () => {
  const html = renderAgentRefusals(answer);
  assert.match(html, /messages stored without waking the agent: 3 <span class="subtle">\(offline 2, stopped 1\)<\/span>/);
  assert.match(html, /<li>starts refused: 0<\/li>/);
  assert.match(html, /Since the service started, .+ ago\./);
});

test("a read that failed or gave no counts says so, and never shows a 0", () => {
  for (const html of [renderAgentRefusals(null, "HTTP 500 <b>"), renderAgentRefusals({})]) {
    assert.match(html, /Could not read what was turned away/);
    assert.doesNotMatch(html, /<li>|<b>/);
  }
});

test("the section asks for the open agent's counts, and a late answer never lands in another agent's drawer", async () => {
  const panel = { innerHTML: "", firstElementChild: null }, asked = [];
  const read = (moveTo) => loadAgentRefusals("coder one", {
    byId: (id) => (id === AGENT_REFUSALS_ID ? panel : null),
    api: async (path) => { asked.push(path); if (moveTo) state.inspector = { agentId: moveTo }; return answer; },
  });
  state.inspector = { agentId: "coder one" };
  await read("another");
  assert.equal(panel.innerHTML, "");
  state.inspector = { agentId: "coder one" };
  await read();
  assert.match(panel.innerHTML, /stored without waking the agent: 3/);
  assert.deepEqual(asked, ["/refusals?agentId=coder%20one", "/refusals?agentId=coder%20one"]);
});
