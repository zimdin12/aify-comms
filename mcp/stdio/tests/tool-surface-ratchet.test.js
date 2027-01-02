// The `tools/list` payload may only get smaller.
//
// WHY A RATCHET AND NOT A CAP. This surface is always-loaded context: 37 tools, 17,222 characters of
// description and field text, re-read by every agent on every turn for the life of the fleet. It is
// the same argument `skill-size-ratchet.test.js` already makes for `SKILL.md`, on a surface nobody
// was measuring -- and nothing here had a ceiling until 2026-09-03, so the only pressure on it was
// whoever last remembered that agents pay for it.
//
// RAISING A CEILING IS A DECISION, NOT A REPAIR. If a tool genuinely needs more, say in the commit
// what the agent gains and pay for it elsewhere. Nudging a number to clear a red test is exactly the
// move this gate exists to catch, and it is cheap to make and invisible afterwards.
//
// A NEW TOOL WITH NO CEILING FAILS. Otherwise the gate governs only what somebody remembered to add,
// which is the shape that let this surface grow unmeasured in the first place.
//
// THE NUMBERS COME FROM THE MEASUREMENT, not from a reading of the source. `tool-surface-size.mjs`
// parses the registrations (descriptions AND every `.describe()` on the schema, because on several
// tools the schema half is the larger one) and this file only compares. A gate whose number is typed
// by hand is a gate that disagrees with the thing it measures.

import { test } from "node:test";
import assert from "node:assert/strict";

import { countToolRegistrations, measureToolSurface } from "./tool-surface-size.mjs";

/** Measured 2026-09-03, and RE-measured TWICE the same day, both times because the parser was
 *  blind and both times finding tools that had never had a ceiling while the "every tool HAS a
 *  ceiling" test below passed. First a code comment holding a quote hid four
 *  (`comms_channel_send`, the dashboard tool, `comms_register`, `comms_search`). Then a regex whose
 *  pattern was backticks hid three more (`comms_channel_read`, `comms_channel_list`,
 *  `comms_channel_delete`) -- and correcting THAT changed which misreadings cancelled in the
 *  dashboard tool's HTML builder, briefly losing it again, which is what nested template
 *  literals cost. An unguarded population reports green exactly like a guarded one, which is why
 *  the count control below now exists rather than a third round of this.
 *  Characters of description + schema text, per tool. May only go DOWN. */
const CEILINGS = {
  // 0.7.5 skills pass: every description and field was cut to what changes a call, and each ceiling
  // below that fell was lowered to its measurement in the same commit (comms_send 2529 -> 1650).
  comms_agent_info: 119,
  // 67 -> 240 in 0.7.1 (H-A7): says the id is the address and which statuses refuse or cold-start a
  // send, so a caller picks a target from the listing without a failed send first. Paid in part by
  // comms_channel_send (-47) and comms_register (-17).
  comms_agents: 115,
  comms_channel_create: 105,
  comms_channel_delete: 257,
  comms_channel_join: 60,
  comms_channel_leave: 76,
  comms_channel_list: 18,
  // A channel's wake policy can change after it is made; the six tools around it paid for the text.
  comms_channel_policy: 156,
  comms_channel_read: 61,
  // #50: steer left comms_send and comms_channel_send, and requireReply=false now reads as left out.
  comms_channel_send: 319,
  // 697 -> 692 in 0.7.5: the whole-hub `all` target is gone; the sentence naming it now says what
  // the three remaining targets reach without an agentId.
  comms_clear: 506,  // #47: both transports publish the same hub-wide warning
  // 1006 -> 881 in 0.7.5: the native mode added and each handoff-only field marked, in fewer
  // characters than the one-working-mode text it replaced.
  comms_compact: 871,
  comms_console_input: 641,
  comms_console_tail: 353,
  comms_contracts: 351,
  comms_delete_session: 176,
  comms_describe: 160,
  comms_envs: 191,
  comms_files: 190,
  comms_inbox: 433,
  comms_interrupt: 182,
  comms_read: 52,
  comms_register: 708,
  comms_remove_agent: 321,
  comms_restart: 375,
  comms_run_interrupt: 133,
  comms_run_status: 104,
  comms_search: 420,
  comms_send: 1424,
  comms_share: 255,
  comms_spawn: 644,
  comms_status: 283,
  comms_unsend: 97,
  comms_unshare: 101,
  comms_usage: 170,
};

test("THE PARSER MEASURES EVERY REGISTRATION THAT IS WRITTEN", () => {
  // THE CONTROL, and the one this file was missing through two rounds of the same defect. Every
  // other assertion here is scoped to the tools the parser RETURNED, so a parser that loses a
  // registration makes them all pass: no ceiling is exceeded, none is stale, and "every tool has a
  // ceiling" is satisfied by a population with the ungoverned ones removed from it. Twice that was
  // the actual state -- four tools hidden by a comment, then three by a regex -- and both times the
  // gate was green.
  //
  // COUNTING TEXT IS A WEAKER INSTRUMENT THAN PARSING, which is the entire point: `server.tool(`
  // occurrences and a paren-matching walk fail in different ways, so a disagreement between them is
  // evidence. Agreement is not proof the parser is right, but disagreement is proof it is wrong.
  const written = countToolRegistrations();
  const measured = measureToolSurface();
  assert.equal(measured.length, written,
    `${written} registrations are written in the tree and ${measured.length} were measured. A tool `
    + "the parser cannot see is a tool with no ceiling, and every other test in this file will pass "
    + "while it grows. Fix the parser in tool-surface-size.mjs -- do not adjust this number.");
});

test("THE MEASUREMENT FINDS THE TOOLS AT ALL", () => {
  // POSITIVE CONTROL. Every assertion below is satisfied by an empty measurement -- no tool is over
  // its ceiling when there are no tools -- so the gate would pass loudest exactly when its parser
  // had broken.
  const tools = measureToolSurface();
  assert.ok(tools.length >= 30, `only ${tools.length} tools found; the parser is not reaching them`);
  const send = tools.find((t) => t.name === "comms_send");
  assert.ok(send && send.description > 0,
    "comms_send's description measured as zero -- it is declared as a CONSTANT, and a parser that "
    + "only understands inline literals reports the biggest description in the tree as free");
  assert.ok(tools.some((t) => t.schema > 0), "no schema text was measured on any tool");
});

test("NO TOOL IS OVER ITS CEILING", () => {
  const over = measureToolSurface()
    .filter((t) => CEILINGS[t.name] !== undefined && t.total > CEILINGS[t.name])
    .map((t) => `${t.name}: ${t.total} > ${CEILINGS[t.name]}`);
  assert.deepEqual(over, [],
    "a tool description grew. Every agent re-reads this on every turn, so the question is not "
    + "whether the new sentence is true but whether it changes what the CALLER does. If it earns "
    + "its place, take the room from somewhere else in the same tool.");
});

test("every tool HAS a ceiling", () => {
  // A new tool arriving ungoverned is how the surface grew unmeasured before this file existed.
  const ungoverned = measureToolSurface()
    .filter((t) => CEILINGS[t.name] === undefined)
    .map((t) => `${t.name} (${t.total} chars, in ${t.file})`);
  assert.deepEqual(ungoverned, [],
    "a tool has no ceiling. Measure it, add it to CEILINGS, and say in the commit what an agent "
    + "gains for the context every one of them now pays.");
});

test("a ceiling left slack above the real size is reported", () => {
  // The ratchet only ratchets if the ceilings follow the size DOWN. A ceiling 200 characters above
  // its tool is room to regrow into without any test noticing, which is how a ratchet quietly
  // becomes a cap. Generous enough not to fire on a one-word edit.
  const slack = measureToolSurface()
    .filter((t) => CEILINGS[t.name] !== undefined && CEILINGS[t.name] - t.total > 120)
    .map((t) => `${t.name}: ceiling ${CEILINGS[t.name]}, actual ${t.total}`);
  assert.deepEqual(slack, [],
    "a tool shrank well below its ceiling and the ceiling was not lowered with it. Lower it, so the "
    + "saving is kept rather than left as room to regrow into.");
});

test("a ceiling naming a tool that no longer exists is reported", () => {
  // The list shrinks honestly instead of rotting into names nothing checks.
  const tools = new Set(measureToolSurface().map((t) => t.name));
  const stale = Object.keys(CEILINGS).filter((name) => !tools.has(name));
  assert.deepEqual(stale, [], "a ceiling outlived its tool");
});
