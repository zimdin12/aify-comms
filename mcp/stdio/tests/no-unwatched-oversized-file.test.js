// Source files the size gate CANNOT SEE, held at a ceiling that may only go down.
//
// THE HOLE THIS CLOSES. `test_no_new_oversized_source_file.py` measures `.py`, `.js` and `.mjs` (until
// v0.7 a separate JS gate did the JS half). Between them they covered the twelve files the
// v0.5.4 goal named — and miss `install.sh` at 4,371 lines, which is the LARGEST source file in the repo
// and a first-class product artifact (CLAUDE.md lists it; re-running it is a required release step). A
// file no gate can see can double without any test noticing, and this one nearly did: the whole series ran
// without anybody measuring it.
//
// THIS IS NOT AN EXEMPTION, and the distinction matters. Whether `install.sh` is in scope for the
// 1000-line goal is an operator decision, recorded in docs/OVERSIZED_SCOPE_BLIND_SPOT.md and NOT taken
// here — adding a path to `oversized-allowlist.json` is the reviewer's call, which is the whole point of
// that file. What this does is make the two files VISIBLE and stop them growing while the question is
// open. If the ruling is "in scope", these ceilings become the tracking mechanism; if it is "exempt", they
// become allowlist entries and this file is deleted.
//
// THE PATTERN IS THE REPO'S OWN. `test_leaves_do_not_import_the_carrier.py` holds reconciler borrow-shims
// at a measured ceiling for exactly this reason: "a hard ban here would fail the suite for pre-existing
// debt and teach the next person to weaken the gate instead of paying it". Same shape, same rule about the
// number — it is the MEASURED value, not a comfortable margin above it, so adding a line fails and paying
// one down means lowering this line in the same commit.

import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const REPO = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..");
const LIMIT = 1000;

//: Extensions the size gate does not scan. Kept explicit so adding a new source LANGUAGE to
//: the repo is a deliberate act rather than something this gate silently starts or stops covering.
const UNWATCHED_EXTENSIONS = [".sh", ".css", ".in"];

//: MEASURED 2026-08-14, not rounded up. Every entry is pre-existing debt with a pending scope ruling.
const CEILINGS = {
  // 2934 -> 2950 on 2026-08-20. A DECISION, not a repair, and here is what it buys.
  //
  // v0.6 Phase 6 made an aify-comms install register the service in the shared registry at
  // ~/.aify/services.json. That is the operator's stated requirement: installing a SERVICE tells the
  // launchers it exists, and installing the wrapper package is never the goal. The capability costs 8
  // lines here; all of its logic lives in mcp/stdio/service-registry.mjs, tested and mutation-checked.
  //
  // The obvious payment was extracting install_bridge_launcher's 139-line heredoc, the way v0.6 Phase
  // 2 extracted the four wrapper bodies. Rejected on purpose: that heredoc produces the aify-comms
  // COMMAND, which Phase 8 deletes outright. Extracting it now is churn, and it carries byte-identity
  // risk on the one command whose misbehaviour once superseded a live environment bridge and reaped
  // nine managed agents. The reduction is real and it belongs to the phase that removes the code.
  //
  // So this number goes UP once, with the payoff named: Phase 8 takes roughly 139 lines out of this
  // file, and this ceiling comes down past 2934 then rather than being left slack.
  // 2958 -> 2957 on 2026-08-20. It goes DOWN while gaining three fixes, so record why rather than
  // leaving the ceiling slack: usage() had restated both disabled-client refusal reasons that the
  // refusals themselves print; the hook dispatch derives `install_${CLIENT}_hook` instead of listing
  // three clients; and the registry fingerprint moved to scripts/registry-fingerprint.sh beside the
  // two other readers. Comments that restated what the scripts they call already explain went too.
  // 2957 -> 2978 on 2026-08-24. A DEFECT FIX, and the smallest one that closes it.
  //
  // The templates carry a transport branch and this installer never substituted `@@MCP_TRANSPORT@@`,
  // so every launcher it rendered compared a literal placeholder to "sse", got false, and took the
  // stdio arm by accident -- for a value nobody had chosen. aify-wrapper's installer had substituted
  // it all along, which is the second time one template meant two things depending on which installer
  // wrote it. The 21 lines are a flag with validation that exits 78 rather than defaulting, the
  // substitution itself, and three lines of usage text.
  //
  // NOT paid by the Phase 8 deletion promised above: that reduction is already spent against the
  // 2934 line and spending it twice would make the promise meaningless. Paid instead by cutting the
  // comments on this change to what a reader needs -- the incident lives in the commit, which is
  // where it does not cost a line on every read.
  // 2978 -> 3017 on 2026-08-25. The delegation opt-in, and the gate's own instruction followed:
  // --delegate-spawns with its endpoint default and validation, the two exports baked into the
  // environment-bridge launcher, the line that announces which spawner is in force, and four lines of
  // usage text. 39 lines for the switch that moves spawning to aify-env, which is the point of the
  // whole tier.
  //
  // Still not paid by the Phase 8 deletion promised above: that reduction is spent once, and this file
  // loses roughly 139 lines when the `aify-comms` command goes. This ceiling comes down then.
  // 3017 -> 3043 on 2026-08-29. THE FIX THAT MAKES THE 39 LINES ABOVE SURVIVE AN UPDATE. Those
  // bought `--delegate-spawns`; this stops a plain re-install throwing it away. `redeploy.sh` has
  // read the setting back since the day delegation shipped and install.sh never did -- and
  // install.sh is the command `aify-comms doctor` tells you to run after a bridge edit, so
  // following the tool's own advice moved managed spawns off aify-env, silently. Observed on the
  // operator's host minutes after an install: `spawn-delegation` went `delegated` -> `local`.
  //
  // 26 lines: the read-back, `--no-delegate-spawns` so the carry-forward is not a sticky default
  // with no off switch, and the bridge launcher joining the render-only hook -- it was the ONE
  // launcher no test could render, which is exactly why a regression in it reached a live host.
  //
  // COMMENTS CUT TO WHAT A READER NEEDS, following this file's own precedent from 2026-08-25: the
  // incident lives in the commit (that test and the delegation switch went in 0.7.0), where it does
  // not cost a line on every read. Still unpaid by the Phase 8 deletion: this file loses
  // roughly 139 lines when the `aify-comms` command goes, and this ceiling comes down then.
  // 3043 -> 3046 on 2026-08-29. THE SECOND UNSUBSTITUTED TEMPLATE PARAMETER. aify-wrapper
  // parameterised the service name; a pin bump inherited it; the rendered launcher wrote an MCP
  // config naming a server called `@@SERVICE_NAME@@`, and claude-wrapper-behaviour.test.js went from
  // three tests at ~7s each to the whole file killed at 200 seconds. 3 lines: the substitution and
  // two of comment. Still unpaid by the Phase 8 deletion, same as above.
  // 3046 -> 3049 on 2026-08-29. THE BACKTICKS THAT RAN AT RENDER TIME. This body is an unquoted
  // heredoc, and two prose backtick pairs in it executed 'aify-doctor' and 'aify-comms doctor' on
  // every install, splicing their stdout into the launcher and leaving one sentence without its
  // subject. 3 lines: two straight-quote fixes and a two-line warning INSIDE the heredoc, where the
  // next person to write prose there will read it. PAID, not just recorded: removing those two
  // verifier runs took one render from ~8.5s to ~4.2s, which is the same file getting cheaper as it
  // gets longer. Still unpaid by the Phase 8 deletion, same as above.
  // 3049 -> 3074 on 2026-08-30. A DECISION, and here is what it buys and what already paid most of it.
  //
  // Setting `API_KEY` used to take the fleet down. The service installs its auth middleware only when
  // that value is set, so the default is keyless and everything works; the moment an operator sets it,
  // every installed client holds no key and re-running this installer did NOT fix them -- it looked
  // only in the shell, found nothing, and wrote the same keyless config again. The remedy that
  // obviously should work made no difference, which is the worst shape a failure can have.
  //
  // MOST OF THE COST WAS PAID RATHER THAN ARGUED. The resolver and the generator -- 73 lines -- moved
  // to scripts/api-key.sh, beside scripts/installed-endpoint.sh and scripts/hook-installed.sh, which
  // exist for exactly this: reading what the host already chose before an update overwrites it. The
  // four hand-typed copies of the key precedence collapsed into one call. What is left here is the
  // wiring that cannot live anywhere else: a flag, its usage line, one resolver call, and the
  // generate-and-report block with its error path. Every comment on this change was cut to a pointer
  // at the script that carries the reasoning.
  // 2026-08-30: install.sh NAMED the two skills it installed, at THREE call sites -- the Claude
  // tree, the Codex tree and the Hermes mirror. A third skill was added, the installer ran,
  // reported success, and did not copy it: the list was one shorter than the directory, which is
  // the defect the allowlist header in this repo warns about. All three now call one
  // `install_skill_tree` walker, and the number DID NOT MOVE -- the walker cost five lines and
  // collapsing the third call site paid six. A raise was written here and then reverted, because
  // the third site was found by the gate that followed rather than by the fix.
  // 3074 -> 3006 on 2026-08-30, PAID DOWN rather than granted. The ~90-line JavaScript program that
  // wrote hermes' MCP entry moved to `scripts/hermes-mcp-config.mjs`, which is what made it testable
  // -- and the reason it needed to be is that it had been shipping without the API key, invisible to
  // every hermes install test because they all grep this file. The bridge launcher's key export
  // added a dozen lines back; the net is 68 recovered.
  // 3006 -> 3019 on 2026-08-31, and 11 of the 13 are the comment explaining why. THE TWO CODE LINES
  // repair a defect that made `install.sh --client hermes` FAIL OUTRIGHT: `MSYS_NO_PATHCONV=1` is set
  // for the arguments of the hermes MCP-config call, and it also suppressed conversion of the
  // script's own path, so native node.exe was handed a literal `/c/Docker/...`, resolved it against
  // the drive root, and died with "Cannot find module C:\c\Docker\...". Introduced by 9a2cfdca on
  // 2026-08-30 and caught by a redeploy the next day -- every hermes install in between registered
  // no MCP server, and the installer reported a whole-client failure rather than the one step that
  // broke. The comment is long because the guard is `is_git_bash_windows` while the two call sites
  // directly above it use `hermes_runtime_is_native_windows`, and a reader who "fixes" that
  // inconsistency breaks WSL installs: those convert paths a native hermes reads later, this one is
  // consumed by the installer's own node.
  // 3019 -> 2977 on 2026-09-03, and this one is PAID DOWN rather than raised. The `aify-comms`
  // command stopped being the environment bridge: the root parser, the workspace-root resolver,
  // the env exports, the start-up banner and the exec all went, because aify-env is the host tier
  // and there is no second spawner for that command to be. What is left is a verifier -- doctor,
  // --check, --version, --help -- plus the aify-env endpoint, which `scripts/installed-env-endpoint.sh`
  // reads back. The baked API key went with it: it existed because the BRIDGE could not reach its
  // own service, and every surviving branch reaches it on its own terms.
  // 2977 -> 2975 on 2026-09-04. NOT a change to this file: it measured 2975 and the ceiling had two
  // lines of slack, which is exactly the room a ratchet must not leave. Tightened to the real
  // number as the payment for the styles.css entry below.
  // Shared Hermes command/profile resolution moved to scripts/hermes-config.sh.
  // 2941 -> 2951 on 2026-09-12, and it is a DECISION rather than a repair, so it says what it buys.
  // What it buys is an install that cannot hang for ever: `hermes plugins enable aify-comms` was
  // called with no bound, and on 2026-09-12 it sat at 0% CPU for twelve minutes during a routine
  // reinstall while the config-patching fallback -- the `else` of that very `if` -- could not run,
  // because the condition never finished evaluating. The installer's output for that call is
  // redirected by design, so the run looked slow rather than stuck.
  // The ten lines are a `timeout` helper and its call site. The first draft cost nineteen; the
  // repair was moving the incident narrative into the test that proves the bound
  // (`service/tests/test_install_hermes_plugin_enable_is_bounded.py`), where it belongs, instead of
  // carrying it twice. IT IS NOT PAID FOR ELSEWHERE: the only other watched file, styles.css, sits
  // exactly at its own ceiling with a census on the record saying there is no dead CSS to reclaim.
  // 2951 -> 2950 on 2026-09-15: the resident-hook round needed ~54 lines for codex trust; they went to
  // mcp/stdio/codex-hook-trust.mjs instead, and the tightening takes up the line the move freed.
  // 2950 -> 2948 on 2026-09-15: every launcher is now renamed into place, paid for by the hermes writer's
  // staging comments that the shared render made redundant and an omp alias rendered instead of copied.
  // 2948 -> 2910 on 2026-09-25, PAID DOWN: v0.7 retired the --delegate-spawns switch and its
  // read-back, since aify-env is the only spawner and the switch chose nothing but which endpoint
  // the doctor asked (B4). Paid out of it: the B6 wording (2 lines), a named refusal for a valued
  // flag with no value (B15) and the aify-doctor .cmd shim (B14).
  // 2910 -> 2772 on 2026-09-26, PAID DOWN: the opencode and pi MCP-config writers, the pi install
  // branches and their closing messages were unreachable (`--client pi|opencode` exits before any of
  // them). Paid out of it: a guard that stops the plugin refresh deleting the checkout it copies from.
  // 2772 -> 2768 on 2026-09-26, PAID DOWN (v0.7.1): an unused hermes marker variable and a stale
  // comment went, paying for install.sh reading back the installed aify-env endpoint (B2).
  // 2768 -> 2754 on 2026-09-28: the Windows user-PATH write moved to scripts/add-to-user-path.sh, which
  // writes only for this profile's own ~/.local/bin.
  // Client-specific closing guidance moved into the existing quick-start helper; hold the paid-down size.
  // 2067 -> 2051: standalone registry planning moved to scripts/standalone-registry-pairs.mjs.
  "install.sh": 2031,  // 2051 -> 2031 on 2026-12-27: aify-wrapper writes the .cmd beside each launcher, and the removal of claude-aify that no run reached went. #64 removes the Claude Stop gate. 2136 -> 2101 on 2026-10-27: 0.9.11 has one MCP transport for Claude and hermes, so the flag, the user-scope add and the hermes bridge path went. 2172 -> 2162 on 2026-10-22: the guided-install modes (S2) cost 12 lines, paid by moving the quick-start lines to scripts/install-quickstart.sh. 2187 -> 2172 on 2026-10-14: launchers render through the pinned render.sh (X6), so the substitution lines became one pair list, and the hermes sed for a token no template carries went. 2206 -> 2171 -> 2187 on 2026-10-13: hermes installs no notify hook; removing the old one replaces its installer, and the 16 back keep blank and comment lines inside the entry it removes (a blank line once moved its keys onto the hook before it). 2202 -> 2206 on 2026-10-12: hermes hooks name Git Bash by its path, since a bare `bash` ran WSL's. 2260 -> 2202: G5's Codex MCP env writer now lives in scripts/codex-mcp-env-vars.cjs. 2258 -> 2260 on 2026-10-02: the registry's codex fragment, read beside the other two. 2255 -> 2258 on 2026-10-02: the .cmd shims pass the launcher's exit status through. 2746 -> 2255 on 2026-10-01: the handwritten PowerShell hermes launcher went; the .cmd runs the one bash launcher, as for claude and codex. 2747 -> 2746 on 2026-10-01: the registry fragments cost three lines, three redundant chmods paid them and one more. 2754 -> 2747 on 2026-09-29: the prebuild dry run exits in one line. 2950 -> 2958 on 2026-08-20: resolving templates from the pinned
  // aify-wrapper package instead of a sibling directory. RAISED DELIBERATELY, and the trade is
  // the justification: those 8 lines removed 1,887 lines of duplicated templates and 143 lines
  // of drift gates from the repo. The deletion is in the same commit, so this is not a promise.
  // 1838 -> 1839 on 2026-08-29. ONE LINE, and here is what it buys. The badge palette already
  // coloured `request` and `review`, which are two of the three message types the service treats as
  // owing a reply (`service/api_core/reply_expectation.py`). `error` was the third and rendered in
  // the default grey: 544 of them in the operator's database, 42 in the last seven days, including
  // every auto-mirrored dispatch-failure notice the reconciler mails. The rule is one line and the
  // reasoning is in `a-reply-owing-type-is-marked.test.mjs`, which also DERIVES the set from that
  // Python leaf so a fourth reply-owing type fails on the day it lands rather than growing this file
  // again unnoticed. Paying it down needs a dead-rule census of this stylesheet, which is a real
  // piece of work and not something to do badly in the same commit as a one-line fix.
  // 1839 -> 1843 on 2026-08-29. The chat rail's truncation caveat became a hover hint at the
  // operator's request -- it was a full-width sentence across the top of the list it annotates,
  // on every partial render. Two rules, and the first draft cost eleven lines: a block button
  // that aligns itself with `margin-left: auto` needs no wrapper element and no wrapper rule,
  // which paid back seven of them and removed a div from the markup as well.
  // 1843 -> 1850 on 2026-09-04. THE DEAD-RULE CENSUS THIS ENTRY HAS BEEN ASKING FOR IS DONE, and it
  // yields nothing: 422 classes are defined here and 410 are named directly in the markup. Of the
  // twelve that are not, ELEVEN ARE BUILT AT RUNTIME -- `c-${status}` in work-loop-panels.mjs,
  // `p-${priority}` and `t-${type}` in chat-render.mjs, `toast-${kind}` in ui.js -- and the twelfth,
  // `xterm-viewport`, is created by xterm itself. A census keyed on literal occurrences reports all
  // twelve as dead, and acting on it would have deleted eleven live rules and one library hook. So
  // the note this entry carried -- that paying the ceiling down needs a census -- is answered: there
  // is no dead CSS to reclaim, and the next person should not spend the day re-running it.
  //
  // What the seven lines buy: the console can be SEARCHED (B1). 5,000 lines of scrollback and the
  // only way through them was scrolling. Four rules for a new component, in this file's own
  // single-line idiom -- the first draft was eleven lines across five rules. `install.sh`'s ceiling
  // comes down from 2977 to its measured 2975 in the same change, which is the payment this gate
  // asks for rather than a nudge to clear a red test.
  //
  // 1850 -> 1851 on 2026-09-09, and it is ONE line for one rule. A refused spawn's reason
  // ("Workspace ... is outside this environment's advertised roots") is a long unbreakable path
  // in the one column an operator has to read, and the cell clipped it at one line -- the half
  // naming the cause was simply gone. `overflow-wrap: anywhere` is what breaks that path; default
  // cell wrapping alone does not, so the rule earns its line. The change arrived as FOUR lines and
  // three of them were comment, now a trailing clause: that part is the repair.
  //
  // IT IS NOT PAID FOR ELSEWHERE, and this entry should say so rather than let the number move
  // quietly. The census above already answered where a payment would come from -- there is no dead
  // CSS here -- and the only other ratcheted file, `install.sh`, sits exactly at its own ceiling
  // with nothing to give. So this is a decision, not a repair, and the thing bought is an
  // operator reading why a spawn was refused instead of the first half of the sentence.
  "service/new_dashboard/styles.css": 1851,
};

const SKIP_DIRS = new Set(["node_modules", ".git", "__pycache__", "dist", "build", ".messages", "data"]);

function sourceFiles() {
  const out = [];
  const walk = (dir) => {
    for (const entry of readdirSync(dir)) {
      const full = path.join(dir, entry);
      let stat;
      try {
        stat = statSync(full);
      } catch {
        continue;
      }
      if (stat.isDirectory()) {
        if (!SKIP_DIRS.has(entry)) walk(full);
        continue;
      }
      if (!UNWATCHED_EXTENSIONS.some((ext) => entry.endsWith(ext))) continue;
      if (/\.test\.|(^|[/\\])tests?[/\\]/.test(full)) continue;
      out.push(full);
    }
  };
  walk(REPO);
  return out.sort();
}

const rel = (file) => path.relative(REPO, file).replace(/\\/g, "/");
// `- 1` to match `wc -l` AND both existing size gates, which use exactly this expression. Without it a
// newline-terminated file reads one line longer here than in the gate next door, and two gates reporting
// different numbers for the same file is how a limit stops meaning anything.
const lineCount = (file) => readFileSync(file, "utf-8").split("\n").length - 1;

test("the scan actually reaches these file types — it found install.sh", () => {
  // Anti-vacuity. A walk that skipped the repo root, or an extension list that stopped matching, would make
  // every assertion below pass on an empty set. That is the failure this whole gate exists to prevent, so
  // it must not be the failure the gate itself has.
  const found = sourceFiles().map(rel);
  assert.ok(found.includes("install.sh"), `install.sh must be scanned; found ${found.length} file(s)`);
  assert.ok(found.length >= 2, "at least the two known files must be reachable");
});

test("no UNWATCHED source file exceeds the limit without a recorded ceiling", () => {
  // The real point: a NEW oversized .sh or .css must fail here rather than slip in unseen, which is exactly
  // what happened to install.sh for the whole of v0.5.4.
  const unrecorded = sourceFiles()
    .filter((f) => lineCount(f) > LIMIT)
    .map(rel)
    .filter((r) => !(r in CEILINGS));
  assert.deepEqual(
    unrecorded, [],
    "these are over the 1000-line limit and no gate was watching them:\n  " + unrecorded.join("\n  ")
      + "\nSee docs/OVERSIZED_SCOPE_BLIND_SPOT.md. A ceiling here is a RECORD of pre-existing debt, not "
      + "permission — a genuinely new oversized file should be made smaller instead.",
  );
});

test("each recorded file is at or below its ceiling — the number may only go DOWN", () => {
  for (const [relPath, ceiling] of Object.entries(CEILINGS)) {
    const full = path.join(REPO, relPath);
    assert.ok(existsSync(full), `${relPath} is recorded here but does not exist — remove the entry`);
    const actual = lineCount(full);
    assert.ok(
      actual <= ceiling,
      `${relPath} grew to ${actual}, above its recorded ceiling of ${ceiling}. This file is already over `
        + "the 1000-line limit and outside both size gates; adding to it is not on. If a change legitimately "
        + "needs the lines, say so in the commit and lower another ceiling.",
    );
  }
});

test("a ceiling that has been paid down must be TIGHTENED, not left slack", () => {
  // The other half of a ratchet. A ceiling well above the real count reports success forever — the vacuity
  // failure the reconciler-borrow ceiling names explicitly ("I first wrote 200 against an actual 13").
  for (const [relPath, ceiling] of Object.entries(CEILINGS)) {
    const actual = lineCount(path.join(REPO, relPath));
    assert.ok(
      ceiling - actual <= 20,
      `${relPath} is ${actual} lines against a ceiling of ${ceiling}. Work has been done — lower the `
        + "ceiling to the measured value so the ratchet keeps biting.",
    );
  }
});

test("the pending decision is recorded where someone will find it", () => {
  // These ceilings are a holding position, not an answer. If the packet naming the open question is ever
  // deleted, this gate becomes an unexplained exemption — which is the thing the allowlist's own header
  // warns about.
  const doc = path.join(REPO, "docs", "OVERSIZED_SCOPE_BLIND_SPOT.md");
  assert.ok(existsSync(doc), "the scope ruling packet must exist while these ceilings stand");
  const text = readFileSync(doc, "utf-8");
  for (const relPath of Object.keys(CEILINGS)) {
    assert.ok(text.includes(path.basename(relPath)), `${relPath} must be named in the packet`);
  }
});
