// The `refusals` doctor row, CALLED (importing doctor.js runs the doctor).

import assert from "node:assert/strict";
import { test } from "node:test";

import { checkRefusals, refusalsVerdict } from "../refusals-check.mjs";

const path = (name, total = 0, reasons = {}) => ({ path: name, says: name, total, reasons, lastAt: null });
const answer = (...paths) => ({ since: "2026-12-22T09:12:00Z", paths });

test("a path that refused nothing shows 0 beside one that did, and since when", () => {
  const row = refusalsVerdict(answer(path("send"), path("wake", 3, { offline: 2, stopped: 1 })));
  assert.deepEqual(row, { ok: true, code: "counted", detail: "since 2026-12-22T09:12:00Z: send 0; wake 3 (offline 2, stopped 1)" });
  assert.equal(refusalsVerdict(answer(path("send"))).code, "none");
});

test("the row reads the service's counts, and is red when it gives none", async () => {
  const rows = [], asked = [];
  const read = (reply) => checkRefusals({ get: async (url) => { asked.push(url); return reply; }, add: (...row) => rows.push(row) });
  await read(answer(path("send")));
  await read(null);
  assert.deepEqual(asked, ["/api/v1/refusals", "/api/v1/refusals"]);
  assert.deepEqual(rows.map(([id, ok, code]) => [id, ok, code]), [["refusals", true, "none"], ["refusals", false, "unknown"]]);
});
