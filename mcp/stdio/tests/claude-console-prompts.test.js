#!/usr/bin/env node
// NOTE: the prompt fixtures here are REPRESENTATIVE of the claude TUI. When the claude
// TUI version changes, re-capture the real frames into fixtures/claude-console/ and
// re-tune the rule regexes in claude-console-prompts.js (one place).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import { matchConsolePrompt, CONSOLE_PROMPT_RULES } from "../claude-console-prompts.js";

const here = dirname(fileURLToPath(import.meta.url));
const fx = (n) => readFileSync(join(here, "fixtures/claude-console", n), "utf8");

// Resume prompt -> Resume full session = down THEN enter (a spaced sequence so the menu
// move re-renders before the confirm; in the default layout the cursor is on summary and
// full session is one row down).
const resume = matchConsolePrompt(fx("resume-prompt.txt"));
assert.equal(resume?.name, "resume-full-session");
assert.deepEqual(resume?.answer, ["\x1b[B", "\r"]);

// CURSOR-AWARE (2026-06-05): the answer is computed from the cursor's real position, not a
// blind down. If claude reorders so full-session is ALREADY the cursor row, we press Enter
// only (the old blind down+enter would have wrongly moved to summary).
const resumeReordered = matchConsolePrompt(
  "Resume session?\n\n❯ 1. Resume full session as-is\n  2. Resume from summary (recommended)\n",
);
assert.equal(resumeReordered?.name, "resume-full-session");
assert.deepEqual(resumeReordered?.answer, ["\r"], "cursor already on full session → Enter only");

// If full-session is ABOVE the cursor, move UP the exact number of rows then Enter.
const resumeFullAbove = matchConsolePrompt(
  "Resume session?\n\n  1. Resume full session as-is\n❯ 2. Resume from summary (recommended)\n",
);
assert.deepEqual(resumeFullAbove?.answer, ["\x1b[A", "\r"], "full session one row above cursor → Up+Enter");

// Compaction question + perms accept + channel enter all match (Enter to confirm).
assert.equal(matchConsolePrompt(fx("compaction-prompt.txt"))?.name, "compaction-question");
assert.equal(matchConsolePrompt(fx("perms-accept.txt"))?.name, "bypass-permissions-accept");
assert.equal(matchConsolePrompt(fx("channel-enter.txt"))?.name, "channel-enter");

// Dev-channels acknowledgment ("I am using this for local development") auto-confirms with
// Enter — without it the worker sat at the menu forever, never claimed runs (up-but-deaf,
// project-m-vulkan-manager incident 2026-07-03). A bare boot-log mention of the flag does NOT fire.
{
  const devChannels = matchConsolePrompt(fx("dev-channels-accept.txt"));
  assert.equal(devChannels?.name, "dev-channels-accept");
  assert.deepEqual(devChannels?.answer, "\r");
  assert.equal(
    matchConsolePrompt(
      "  --dangerously-load-development-channels server:aify-comms-channel\n  Loading plugin...\n  ❯ > \n",
    ),
    null,
    "a boot-log line mentioning the flag (no acknowledgment question) must not fire",
  );
}

// An idle screen / spinner matches no prompt rule.
assert.equal(matchConsolePrompt("│ > │\n  ? for shortcuts"), null);
assert.equal(matchConsolePrompt("✻ Crunched for 3m 12s (esc to interrupt)"), null);
assert.equal(matchConsolePrompt(""), null);

// The resume rule needs BOTH options present (mustAlsoMatch) — a stray "Resume full
// session" mention without the menu does not fire.
assert.equal(matchConsolePrompt("note: you can Resume full session later"), null);

// B1 (keystroke-injection guard): claude's OWN prose that mentions the prompt phrases
// but has NO interactive menu cursor (❯) must NEVER match — otherwise a generating
// claude writing about these topics gets stray keystrokes typed into its PTY.
assert.equal(matchConsolePrompt("The menu offers Resume from summary and Resume full session as-is."), null);
assert.equal(matchConsolePrompt("I'll continue without compacting the context for now."), null);
assert.equal(matchConsolePrompt("Claude is running in bypass permissions mode; yes, I accept the risk."), null);
assert.equal(matchConsolePrompt("Loaded the development-channels server earlier this turn."), null);

// Every blind Enter must belong to the LIVE cursor row, not merely to prompt text still in
// scrollback. Otherwise typing while a later screen is focused can confirm the stale dialog.
assert.equal(
  matchConsolePrompt(fx("compaction-prompt.txt") + "\n❯ No, compact first"),
  null,
  "compaction auto-confirm must not override the operator's current selection",
);
assert.equal(
  matchConsolePrompt(fx("perms-accept.txt") + "\n❯ No, exit"),
  null,
  "permissions auto-confirm must not override the operator's current selection",
);
assert.equal(
  matchConsolePrompt(fx("dev-channels-accept.txt") + "\n❯ 2. Exit"),
  null,
  "development-channel auto-confirm must not override the operator's current selection",
);
assert.equal(
  matchConsolePrompt(fx("channel-enter.txt") + "\n…continued…\n❯ idle input"),
  null,
  "a stale channel prompt above the live input cursor must not be re-detected",
);

// Only the live tail region matches: a resume menu far up in scrollback under a current
// idle prompt does NOT match (avoid answering a scrolled-away prompt).
assert.equal(
  matchConsolePrompt(fx("resume-prompt.txt") + "\n" + "x\n".repeat(2000) + "│ > │\n  ? for shortcuts"),
  null,
);

// Every rule has the required shape: a static `answer` (string OR array of keystroke strings)
// OR a `computeAnswer` function that derives the keystrokes from the live frame.
for (const r of CONSOLE_PROMPT_RULES) {
  const okAnswer = typeof r.answer === "string"
    || (Array.isArray(r.answer) && r.answer.every((k) => typeof k === "string"))
    || typeof r.computeAnswer === "function";
  assert.ok(r.name && r.match instanceof RegExp && okAnswer);
}

// ── Agents-manager incident regressions (2026-06-10) ────────────────────────
// The background-agents manager footer + a ❯ row cursor + a subagent task title containing
// "continue" must fire NOTHING — the old bypass rule matched the always-present footer chrome
// and typed Enter ("Enter to view") into a live console.
const AGENTS_MANAGER_FRAME = [
  "❯ main  4m 51s · ↓ 48.7k tokens",
  "⏵⏵ bypass permissions on (shift+tab to cycle) · ← for agents · ↓ to manage",
  "● main ↑/↓ to select · Enter to view",
  "◯ general-purpose Full integration re-validation continue docs pass 4m 51s",
].join("\n");
assert.equal(matchConsolePrompt(AGENTS_MANAGER_FRAME), null,
  "agents-manager chrome must never fire an auto-answer");

// The REAL bypass dialog (fixture shape) still fires.
assert.equal(
  matchConsolePrompt("WARNING: Claude Code running in Bypass Permissions mode\nBy continuing you bypass permissions for all tool calls.\n❯ Yes, I accept\n  No, exit")?.name,
  "bypass-permissions-accept",
  "the real bypass dialog still auto-accepts",
);

// Prose with "compact … continue" / "join channel" near a cursor must NOT fire (loose-rule class).
assert.equal(matchConsolePrompt("❯ next: compact the list and continue with the merge"), null,
  "prose 'compact…continue' must not fire the compaction rule");
assert.equal(matchConsolePrompt("❯ then join channel #dev and report"), null,
  "prose 'join channel' must not fire the channel rule");

// The real compaction + channel dialogs still fire.
assert.equal(
  matchConsolePrompt("This conversation is large.\nContinue without compacting the context?\n❯ Yes, continue\n  No, compact first")?.name,
  "compaction-question",
);
assert.equal(
  matchConsolePrompt("Loading development-channels: server:aify-comms-channel\nEnter channel to receive dispatched messages?\n❯ Yes")?.name,
  "channel-enter",
);

// ── Auto-compact-on-resume incident regressions (2026-06-12) ─────────────────
// The worker's own boot output contains "--dangerously-load-development-channels
// server:aify-comms-channel" — the old channel rule matched that SUBSTRING and typed a
// blind Enter into the freshly-rendered resume menu, selecting the highlighted "Resume
// from summary (recommended)" → the session got summarized (≈compacted) on EVERY cold
// start (operator: "it should not auto compact each time").
const BOOT_ECHO = "claude --dangerously-load-development-channels server:aify-comms-channel --settings C:/tmp/x";

// (1) Boot echo + PARTIALLY rendered resume menu (only the highlighted summary row painted
// yet) → NOTHING fires. The old rule fired channel-enter here and compacted the session.
assert.equal(
  matchConsolePrompt(`${BOOT_ECHO}\nResume session?\n❯ 1. Resume from summary (recommended)`),
  null,
  "partial resume menu + boot echo must fire nothing (the auto-compact incident)",
);

// (2) Boot echo + FULL resume menu → the cursor-aware resume rule picks full session.
{
  const m = matchConsolePrompt(
    `${BOOT_ECHO}\nResume session?\n❯ 1. Resume from summary (recommended)\n  2. Resume full session as-is`,
  );
  assert.equal(m?.name, "resume-full-session");
  assert.deepEqual(m?.answer, ["\x1b[B", "\r"], "one Down + Enter selects full session");
}

// (3) Resume menu answered and scrolled ABOVE; the channels dialog renders BELOW (live)
// → channel-enter still fires (the interlock is order-aware, not a blanket suppress).
assert.equal(
  matchConsolePrompt(
    "❯ 1. Resume from summary (recommended)\n  2. Resume full session as-is\n…resumed…\n" +
    "Enter channel to receive dispatched messages?\n❯ Yes",
  )?.name,
  "channel-enter",
  "a channels dialog rendered after the menu still auto-answers",
);

// (4) The plugin-load log line alone (no dialog question) must never fire — even with an
// idle ❯ input box satisfying the cursor gate.
assert.equal(
  matchConsolePrompt("Loading development-channels: server:aify-comms-channel\n❯ "),
  null,
  "the boot log line is not the channels dialog",
);

// (5) A live resume menu rendered AFTER older perms-dialog text must suppress that blind
// Enter too (the interlock covers every blind rule, not just channel-enter).
assert.equal(
  matchConsolePrompt(
    "WARNING: Claude Code running in Bypass Permissions mode\nBy continuing you bypass permissions for all tool calls.\n❯ Yes, I accept\n" +
    "…\nResume session?\n❯ 1. Resume from summary (recommended)",
  ),
  null,
  "a live resume menu suppresses earlier blind-dialog text",
);

console.log("claude-console-prompts.test.js: all assertions passed");

// COMPACTION-RECOMMENDATION dialog: starting agents keep their full context by selecting
// option 2 instead of accepting the highlighted summary option.
const COMPACT_DIALOG =
  "✻ Compacting conversation…\n" +
  "This session is 1h 58m old and 329.6k tokens.\n" +
  "Resuming the full session will consume a substantial portion of your usage limits. " +
  "We recommend resuming from a summary.\n\n" +
  "❯ 1. Resume from summary (recommended)\n" +
  "  2. Resume full session as-is\n" +
  "  3. Don't ask me again\n" +
  "Enter to confirm · Esc to cancel\n";
const compactConfirm = matchConsolePrompt(COMPACT_DIALOG);
assert.equal(compactConfirm?.name, "compaction-resume-full-session");
assert.deepEqual(compactConfirm?.answer, ["\x1b[B", "\r"], "select option 2 and keep full context");

// Opt-out: autoConfirmCompaction:false disables the rule (server setting / env off-switch).
assert.equal(matchConsolePrompt(COMPACT_DIALOG, { autoConfirmCompaction: false }), null);

// Cursor NOT on the summary row → wait, never guess-press.
assert.equal(
  matchConsolePrompt(
    "Resuming the full session will consume a substantial portion of your usage limits.\n" +
    "  1. Resume from summary (recommended)\n❯ 2. Something else entirely\n",
  ),
  null,
);

// A live TWO-OPTION cold-start menu (options adjacent) still routes to the cursor-aware
// full-session rule even when compaction prose is in the tail — full-context preservation
// governs two-option menus.
const twoOptionWithProse = matchConsolePrompt(
  "We recommend resuming from a summary.\n\n" +
  "❯ 1. Resume from summary (recommended)\n  2. Resume full session as-is\n",
);
assert.equal(twoOptionWithProse?.name, "resume-full-session");

// A one-option summary dialog cannot satisfy the keep-full-context policy, so it must wait.
const staleFullAbove = matchConsolePrompt(
  "earlier: chose Resume full session as-is\n" + "y\n".repeat(400) +
  "Resuming the full session will consume a substantial portion of your usage limits.\n" +
  "❯ 1. Resume from summary (recommended)\nEnter to confirm · Esc to cancel\n",
);
assert.equal(staleFullAbove, null);

// DATA-LOSS REGRESSION (bughunt 2026-07-03): a large-session cold-start `--resume`
// menu renders progressively — "Resume from summary" paints before "Resume full
// session". Its summary blurb ("We recommend resuming from a summary") matches the
// compaction phrase, but NOT the unambiguous in-session markers. Mid-render (summary
// painted, full not yet, cursor on summary) it must NOT auto-press Enter and compact
// the session away — the ambiguous phrase alone no longer auto-confirms.
const halfPaintedColdStart = matchConsolePrompt(
  "Resuming from your previous session.\n" +
  "We recommend resuming from a summary.\n\n" +
  "❯ 1. Resume from summary (recommended)\n" +
  "Enter to confirm · Esc to cancel\n",
);
assert.equal(
  halfPaintedColdStart?.name ?? null,
  null,
  "half-painted cold-start resume menu (ambiguous phrase, no unambiguous compaction marker) must NOT auto-confirm summary",
);

console.log("claude-console-prompts compaction-confirm tests passed");

// A1 STALL (2026-07-26, operator: context-preserving stays the DEFAULT). Policy is "Resume full
// session as-is" and is unchanged when the dialog offers it. When the dialog does NOT offer it,
// insisting meant this branch returned null while OWNING the screen — no other rule may answer it —
// so the agent sat on the menu forever. That is the 2026-07-02 incident verbatim ("managed agents
// stalled at /compact while managers waited"); a hang is worse than an unchosen compaction. The
// fallback is STRUCTURAL, not a timeout: it fires only when "Resume full session" appears nowhere.
const COMPACT_ONLY_SUMMARY =
  "✻ Compacting conversation…\n" +
  "Resuming the full session will consume a substantial portion of your usage limits.\n" +
  "❯ 1. Resume from summary (recommended)\n" +
  "Enter to confirm · Esc to cancel\n";
const onlySummary = matchConsolePrompt(COMPACT_ONLY_SUMMARY);
assert.equal(onlySummary?.name, "compaction-no-full-session-option",
  "a dialog with no full-session option must be answered, not stalled on");
assert.deepEqual(onlySummary?.answer, ["\r"], "confirm the highlighted option — it is the only one");

// The DEFAULT is untouched: when full-session IS offered, navigate to it.
const bothOptions = matchConsolePrompt(
  "✻ Compacting conversation…\n" +
  "Resuming the full session will consume a substantial portion of your usage limits.\n" +
  "❯ 1. Resume from summary (recommended)\n" +
  "  2. Resume full session as-is\n" +
  "  3. Don't ask me again\n",
);
assert.equal(bothOptions?.name, "compaction-resume-full-session",
  "context-preserving remains the default whenever the option exists");
assert.deepEqual(bothOptions?.answer, ["\x1b[B", "\r"]);

// The opt-out outranks the fallback — a disabled auto-confirm must still touch NOTHING.
assert.equal(matchConsolePrompt(COMPACT_ONLY_SUMMARY, { autoConfirmCompaction: false }), null,
  "autoConfirmCompaction:false must not be overridden by the no-option fallback");

// UNREADABLE is not ABSENT: full-session present but no cursor to navigate from must still wait
// (recoverable on the next frame), never guess.
assert.equal(
  matchConsolePrompt(
    "✻ Compacting conversation…\n" +
    "Resuming the full session will consume a substantial portion of your usage limits.\n" +
    "  1. Resume from summary (recommended)\n  2. Resume full session as-is\n",
  ),
  null,
  "no cursor = unreadable menu; the option exists so wait for a clean frame",
);

console.log("compaction no-full-session fallback: all assertions passed");
