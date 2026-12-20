#!/usr/bin/env node
// Every skill file is held at its measured size, and the number may only go DOWN.
//
// WHY THIS REPLACES A FLAT CAP. `skill-consistency.test.js` capped four files at round numbers
// (16,000 / 20,000 / 3,500). Two problems, and the operator named both:
//
//   1. **It covered 4 of 17 files.** The other thirteen — ~231 KB, including the whole
//      `aify-comms-debug` reference set and `leading-a-team.md` — could grow unnoticed forever. Two
//      edits grew `leading-a-team.md` by 3 KB in one session and nothing said a word.
//   2. **A round number invites bumping.** An agent that hits "exceeds its 16,000-byte budget" can
//      make the test green by typing 17,000, and that reads like fixing the build. A cap with slack
//      in it is a cap you are allowed to grow into.
//
// A RATCHET fixes both, and this repo already trusts the shape: `no-unwatched-oversized-file.test.js`
// holds install.sh and styles.css at measured values that may only go down, and
// `test_leaves_do_not_import_the_carrier.py` does the same for reconciler imports. The numbers below
// are MEASURED, not rounded up, so growing a file by one byte fails — and the fix is to pay for it
// somewhere, or to change the number deliberately in the same commit and say why.
//
// **Raising a ceiling is a decision, not a repair.** If a skill genuinely needs more room, take it
// from another file, split the file, or write down in the commit what the reader gains for the bytes
// every agent now pays on every turn. What you must not do is nudge the number to make a red test
// green; that is the move this file exists to make visible.
//
// WHY BYTES AT ALL. A skill is not read on demand — the always-loaded ones enter every agent's
// context every session, so a byte there is paid by every agent on every turn rather than once by a
// reader. The references are cheaper (they cost a read when a pointer fires) but not free, and a
// 29 KB reference is roughly 7k tokens for whoever follows the pointer.

import assert from "node:assert/strict";
import { readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const SKILLS = path.join(REPO, ".claude", "skills");

// The `.agents/` mirror is byte-identical by `test_skill_mirror_parity.py`, so measuring one side
// measures both. Scanning both would double every number and hide which copy grew.

//: MEASURED 2026-08-19 (re-measured after the debug-reference prune). Not rounded up — see the header. May only go DOWN.
const CEILINGS = {
  // 0.7.5 skills pass (2026-09-27), net -2,047 across the tree and -1,728 on the always-loaded files.
  // The main SKILL.md fell 12_578 -> 10_577 and teamwork.md 15_617 -> 14_364 (the operator's rulings:
  // any API-key agent may run lifecycle tools, unprompted reports only for what went wrong; repeats of
  // the tool text cut). status-symptoms.md merged into status-model.md (10_094 -> 10_062) and the two
  // hermes files into hermes.md (8_931 -> 8_959). Raises, each paid for by those cuts: operations.md
  // +801 for the contract-state and wake-mode glossary a fresh reader could not find anywhere; the
  // debug SKILL.md +201 for the [host]/[operator] labels; install +72 for a guide link that works
  // without a checkout; leading-a-team.md +90 for the pointer to its reordered first section; the
  // dispatch and lifecycle references +63 for labels in place of "tell the operator".
  // 15_053 -> 14_915 on 2026-09-25 (0.7.0): the trust rule and the "the reply wakes you" line were
  // paid for by shorter registration notes and dropping a pointer the file already makes below.
  // 14_915 -> 14_055 on 2026-09-26 (0.7.1): the send gate and requireReply=false are described as the
  // code behaves, and the interruption steps, the registration-warning note and the long-poll line
  // that repeated operations.md, register-identity.js and the tool text were cut to pointers.
  // 14_055 -> 14_132 on 2026-09-26 (0.7.4), a raise the operator asked for: the Responding steps say
  // when a message becomes read (claimed run, comms_inbox, a reply with inReplyTo; a silent send
  // stays unread), because agents treated the notice's unread list as unhandled work. Step 3's tail
  // was shortened to pay for part of it.
  // 14_132 -> 12_720 on 2026-09-26 (0.7.4 skills audit): stale facts corrected against the code, and
  // repeats of the tool descriptions and references cut to pointers; pays for the new line on running
  // a nested `claude` without your identity.
  // 12_720 -> 12_592 -> 12_578 on 2026-09-27 (0.7.5): the tool map lost the three tools the operator
  // removed, and the Compacting section names the native mode in place of the mode="internal" caveat.
  "aify-comms/SKILL.md": 10_321,  // #55: relaunch recovery, paid for by shorter transport guidance; #50 -32
  "aify-comms/references/building-software.md": 3_948,
  // 15_758 -> 15_819 on 2026-09-27 (0.7.5), a raise: the operator asked for native compaction, and
  // the compact bullet now describes two modes and when native is refused instead of one mode and a
  // refusal. Most of the new text is paid for by the dead `mode="internal"` sentence it replaces.
  "aify-comms/references/leading-a-team.md": 15_847,  // consultation recipe, paid for by merging two claim bullets and trims
  // 11_598 -> 10_810 on 2026-09-25 (0.7.0): the bridge-era host section became aify-env's, Pi and
  // OpenCode are marked as they ship, and a duplicate of the main skill's registration rule went.
  // 9_286 -> 9_284 and 10_062 -> 10_059 on 2026-09-28: `shell` now says background WORK (hermes too), paid in-row.
  // 9_284 -> 9_679 on 2026-10-13, a raise the operator approved ("that wording fix is reasonable"): a Delivery
  // claims table (sent / delivered / stored as meant / acted on), proposed by comms-fixturedeveloper, and the queued-run
  // cancel line for comms_run_interrupt. Part paid for by cutting three sentences that restated the Deployment
  // claims table's first line.
  "aify-comms/references/operations.md": 9_453,  // #47: stdio examples paid for by trimming install guidance
  // 14_364 -> 14_348 on 2026-10-22: the channel's source is no longer one literal (the plugin route's is namespaced),
  // so the reply rule names an aify-comms channel event; the server's own instructions give the exact source.
  "aify-comms/references/teamwork.md": 14_099,
  // 4_864 on 2026-08-30, measured. NEW FILE, so this is a first reading rather than a raise:
  // installing meant reading 1,227 lines of per-runtime guides and knowing which half applied
  // to the machine in front of you. Most of that is a question about the HOST, and
  // scripts/install-state.sh answers it -- which is what keeps this file short enough to be
  // read rather than skimmed.
  // LOWERED: the bare-command warning was tightened while keeping the phrase its gate pins.
  "aify-comms-install/SKILL.md": 4_941,
  // The debug skill was cut to what a reader acts on in 0.7.0 (history lives in git), so these
  // ceilings carry no per-file history. Growing one is a decision to argue in the commit.
  // 0.7.4 skills audit, three small raises (debug SKILL.md +71, codex.md +96, hermes-turns.md +9): the
  // first read names what comms_agent_info actually prints and where the session handle is; codex and
  // hermes name comms_restart instead of sending the agent to the dashboard. Paid for by the 8,647 characters cut
  // from the other skill files in the same commit (net -8,471).
  "aify-comms-debug/SKILL.md": 3_206,
  "aify-comms-debug/references/codex.md": 5_230,
  "aify-comms-debug/references/dashboard-console.md": 3_865,
  "aify-comms-debug/references/dispatch-bridges.md": 5_764,
  "aify-comms-debug/references/dispatch-delivery.md": 6_637,  // #50: steer left the tools, -4
  "aify-comms-debug/references/dispatch-launch.md": 4_943,
  "aify-comms-debug/references/hermes.md": 8_822,
  "aify-comms-debug/references/lifecycle.md": 6_448,  // 0.9.15: Stop is the kill, Hold/Release, Delete session; paid by trims, -1; 0.9.17 launch roots -6
  "aify-comms-debug/references/pi.md": 2_152,
  "aify-comms-debug/references/status-model.md": 6_915,  // #64: Claude Stop no longer reads the transcript, -72
};

// An ALWAYS-LOADED file enters context whether or not it is needed, so it carries a hard limit on top
// of its ratchet. A reference is reached through a pointer and pays only when that pointer fires.
const ALWAYS_LOADED_LIMIT = 16_000;
const isAlwaysLoaded = (rel) => rel.endsWith("/SKILL.md");

// These root instructions also enter context automatically. Count with normalized newlines so
// checkout policy cannot change the measured ceiling.
const rootContext = (name) => readFileSync(path.join(REPO, name), "utf8").replace(/\r\n/g, "\n");
const ROOT_CONTEXT_CEILINGS = { "AGENTS.md": 6_823, "CLAUDE.md": 139 };

test("root context stays within its measured ceilings and hard limit", () => {
  for (const [name, ceiling] of Object.entries(ROOT_CONTEXT_CEILINGS)) {
    assert.ok(ceiling <= ALWAYS_LOADED_LIMIT, `${name} exceeds the always-loaded limit`);
    assert.equal(rootContext(name).length, ceiling, `${name}: shrink the file or lower a slack ceiling`);
  }
});

test("Claude imports the shared rules and adds only its bounded harness note", () => {
  assert.match(rootContext("CLAUDE.md"), /^@AGENTS\.md\n\n## Claude Code\n\n[^\n]+\n$/);
});

function skillFiles(dir = SKILLS, acc = []) {
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) skillFiles(full, acc);
    else if (entry.endsWith(".md")) acc.push(path.relative(SKILLS, full).replace(/\\/g, "/"));
  }
  return acc;
}

const sizeOf = (rel) => readFileSync(path.join(SKILLS, rel), "utf8").length;

test("the scan reaches the skill tree at all", () => {
  // Without this, a renamed directory turns every assertion below into a vacuous pass.
  const found = skillFiles();
  assert.ok(found.length >= 10, `expected the skill corpus, found ${found.length} file(s)`);
  assert.ok(found.includes("aify-comms/SKILL.md"), "the main skill must be among them");
});

test("every skill file has a ceiling — a new one cannot arrive ungoverned", () => {
  // The hole the flat cap left: thirteen files nobody was watching. A skill added tomorrow inherits
  // the discipline instead of escaping it.
  const unwatched = skillFiles().filter((f) => !(f in CEILINGS)).sort();
  assert.deepEqual(
    unwatched,
    [],
    `skill files with no recorded ceiling: ${unwatched.join(", ")}. Measure them and add them here.`,
  );
});

test("every ceiling names a file that still exists", () => {
  const present = new Set(skillFiles());
  const missing = Object.keys(CEILINGS).filter((f) => !present.has(f)).sort();
  assert.deepEqual(missing, [], `ceilings for files that are gone: ${missing.join(", ")}`);
});

test("no skill file is above its ceiling", () => {
  const over = [];
  for (const [rel, limit] of Object.entries(CEILINGS)) {
    const actual = sizeOf(rel);
    if (actual > limit) over.push(`${rel}: ${actual} > ${limit} (+${actual - limit})`);
  }
  assert.deepEqual(
    over,
    [],
    `skill files grew past their ceiling:\n  ${over.join("\n  ")}\n`
      + "Pay for it elsewhere, split the file, or change the ceiling DELIBERATELY and say why in the "
      + "commit. Raising the number to clear a red test is the move this gate exists to catch.",
  );
});

test("no ceiling is left slack above the file it governs", () => {
  // The half that makes it a ratchet rather than a cap. Shrink a file and the number comes with it,
  // so the recorded size stays the real one and yesterday's headroom cannot be quietly re-spent.
  const slack = [];
  for (const [rel, limit] of Object.entries(CEILINGS)) {
    const actual = sizeOf(rel);
    if (actual < limit) slack.push(`${rel}: ceiling ${limit}, actual ${actual} (lower it by ${limit - actual})`);
  }
  assert.deepEqual(slack, [], `ceilings above their file:\n  ${slack.join("\n  ")}`);
});

test("always-loaded skills stay under the hard limit as well as their ratchet", () => {
  // The ratchet stops growth; this stops a SKILL.md ever being large in the first place, however it
  // got there. Every agent pays these bytes on every turn.
  const over = skillFiles()
    .filter(isAlwaysLoaded)
    .map((rel) => [rel, sizeOf(rel)])
    .filter(([, n]) => n > ALWAYS_LOADED_LIMIT)
    .map(([rel, n]) => `${rel}: ${n} > ${ALWAYS_LOADED_LIMIT}`);
  assert.deepEqual(over, [], `always-loaded skill over the hard limit:\n  ${over.join("\n  ")}`);
});
