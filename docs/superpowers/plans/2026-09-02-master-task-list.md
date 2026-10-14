# The one list, 2026-09-02

Everything outstanding: what the operator asked for, what I found, and what is done. One file so a
task cannot be lost between a compaction and a work order.

**Reviews are LAST on purpose.** A review round ADDS to this list, so running one before the list is
worked expands it faster than it shrinks. The operator's rule.

**Rules for this file.** An item leaves only when it is DONE, DROPPED with proven reasoning, or
CHANGED with the reason recorded. "Probably fine" is not a state. Every claim of done names the
evidence.

---

## WAITING ON THE OPERATOR, as of 2026-09-04 00:20 UTC

Consolidated because it was scattered across seven places in this file, and none of it is mine to
do. Ordered by whether it has a clock on it.

**1. A CLOCK: the claude login.** `refreshTokenExpiresAt` is **2026-09-04 11:57:46 UTC** and **it is
FIRM** -- measured, not assumed; the working below. Past it no automatic renewal is possible and a
human must run `claude` and log in; 21 claude-code agents share the grant. **There is nothing to wait
for**: a refresh renews the access token and leaves this deadline exactly where it is, so no amount
of fleet activity moves it.

  **THE WORKING, measured 2026-09-03 23:57 UTC.** The open question all night was whether the lazy
  refresh, when it fired, would push the 11:57 deadline out. It fired between 21:47 and 23:57 and it
  did not:

  | | before | after |
  |---|---|---|
  | `expiresAt` (access) | 2026-09-03T23:09:47.**365**Z | 2026-09-04T07:04:49.**396**Z -- renewed, +7.9h |
  | `refreshTokenExpiresAt` | 2026-09-04T11:57:46.**365**Z | 2026-09-04T11:57:46.**396**Z -- **unmoved** |

  **THE MILLISECONDS ARE THE EVIDENCE.** The refresh field was REWRITTEN -- .365 to .396 -- while its
  value stayed put. That is what separates "no refresh has happened yet" from "a refresh happened and
  did not extend it", and it is the second. Every reading before this one showed both stamps
  identical, so the pair is a genuine before/after rather than two guesses.

  **SO THE DEADLINE IS FIRM.** No amount of agent activity moves 2026-09-04 11:57:46 UTC. A human
  must run `claude` and log in before then, or every claude-code agent on this host stops at once.
  The `claude-login` row would have said so continuously -- it is still not installed.

  **THE CHECK ITSELF IS PROVEN ON THE REAL CREDENTIAL FILE, not merely green in tests.** Running the
  CHECKOUT's doctor (`node mcp/stdio/doctor.js`, which installs nothing) between 20:00 and 20:25 UTC printed
  `claude-login  the claude login lapses in 15.7h ... The access token has 2.9h left and renews
  itself` -- the right verdict, the right hours, read from the operator's own
  `~/.claude/.credentials.json`. So re-running the installer definitely yields a working row; the
  only thing missing is the install.

  **AND THE ROW BUILT TO TRACK IT IS NOT RUNNING YET.** `claude-login` is in the checkout; the
  INSTALLED doctor at `~/.aify-comms` predates it -- `claude-auth-check.mjs` is not there, and a live
  `aify-comms doctor` between 20:00 and 20:25 UTC printed 15 rows with no `claude-login` among them. So the one
  instrument built for this deadline warns nobody until `install.sh` is re-run, which is the same
  silent-deploy shape this repo opens with: the code is written, the check is green in the suite, and
  the thing it watches is unwatched. Re-running the installer is already on the deploy list below
  for other reasons; this is the item with a clock on it.

  **A CORRECTION TO THIS ENTRY'S OWN TIMESTAMPS, 2026-09-03 20:25 UTC.** Several times written above
  and in tonight's commits -- "21:10", "21:45", "21:00-22:20" -- were NOT READ. I had been piping the
  clock probe through `tail -4`, which cut off the line carrying the time, and then wrote times
  inferred from the scheduler's confirmations, which print in LOCAL time (UTC+3). The readings that
  WERE printed in full are the true ones: 18:40, 19:38, 19:59 and 20:24 UTC, each unchanged. The
  probe now prints the time in a banner it cannot lose, and the affected figures above are given as
  the window they actually fall in rather than replaced with another guess. Nothing about the
  DEADLINE changes -- both stamps come from the file, not from me -- but "state a mutable fact only
  if you read it for that purpose, in that message" is exactly the rule this broke. **Read again at 18:40 UTC: both stamps UNCHANGED** -- access still
expires 23:09:47, refresh still 11:57:46, 17.3h left. So no refresh has happened yet and the
question is still open, which is what a lazy refresh looks like rather than a stalled one.

**2. THREE DEPLOYS, none of which I should run.** The doctor names the size of each:
| step | what is waiting |
|---|---|
| `docker compose up -d --build` | **8** commits changed service code (doctor, ~20:10 UTC) -- incl. VERSION 0.6.2, recording a terminal's real size, and D13's lost-update fix on terminal output |
| re-run `install.sh` | **14** commits changed `mcp/stdio/` (doctor, ~20:10 UTC) -- incl. the doctor's D10/D11 fixes, **the `claude-login` check that is not yet installed**, and 1,301 characters off `tools/list` |
| restart aify-env | ~13-15 commits inert until then, incl. the pty-size fix, `aify-env run`, and D16's TUI fix |

**3. DECISIONS, each blocking something specific.**
- **Per-agent consumption collector -- ANSWERED 2026-09-04, and the deletion it blocked is DONE
  (`779099d7`).** Parked, not deleted, waiting for a caller in aify-env or aify-dashboard. Move
  it to aify-env, retire the analytics panel, or leave it reading zeros.
- **C7 -- CLOSED 2026-09-04 as decided against.** The operator's answer was to go with the
  recommendation, and the recommendation was to leave `e8856126` standing: the installed copy is what
  the fleet actually runs, and sourcing hooks from the repo would make a checkout's state reach
  processes that never opted into it. The reversal is not done and will not be. The rationale gap
  that made this a question is now the answer.
- **C5 -- ANSWERED 2026-09-04: lazy, and KEEP the tail.** The operator's first instinct was that
  no database write is needed at all; I pushed back with eleven readers of the stored tail and they
  accepted keep-tail-plus-lazy -- *"just as rolling memory of what was on screen. but we depend on it
  less thx to lazy right. sure keep tail and lazy stuff also."* So: render only what is visible,
  fetch the tail when asked, keep writing it. NOT YET BUILT -- see C5 below.
- **D7 -- CLOSED 2026-09-04 by operator decision: NO per-agent tokens.** *"it is just to connect
  components together... i do not want per agent tokens. they have id for identification. we trust
  everybody with a key."* The shared secret proves fleet membership and that is all it is asked to
  prove. This UNBLOCKS SSE-M1, CRED-L1, Row 4 F4 and dashboard terminal input, each now carrying the
  accepted risk rather than waiting on a decision. The threat model is explicit and personal-scale:
  the key exists so that someone else downloading this stack cannot reach agents with whole-PC
  access, not to separate one agent's authority from another's.
- **The API key is 6 characters** against this project's own floor of 32. Rotating 401s every
  installed bridge until each is reinstalled, so it wants to ride along with a reinstall.
- **`hasTrustDialogAccepted` -- CLOSED 2026-09-04 as NOT NEEDED**, on the operator's *"check and
  decide yourself"*. MEASURED before deciding: 21 of the 22 projects in `~/.claude.json` already have
  the flag set, and the one that does not is the HOME DIRECTORY, where no agent runs. So the write
  this item proposed would change nothing for any agent, while taking on a concurrent-write risk that
  has corrupted that file before on a host running a dozen claude processes. v0.6.1 (c) is complete
  at two thirds because the third was unnecessary, not because it was skipped.
- **`bridge-current` -- ANSWERED 2026-09-04: re-point it at aify-env's build.** The operator went
  with the recommendation. The check's question is still the right one -- "is the tier that owns
  processes running the code on disk" -- and it is aify-env that answers it now; a permanent
  `unknown-all` is a row nobody reads, which is worse than no row. NOT YET BUILT.

**4. YOUR PROCESSES AND DATA.** 18 hermes gateway hosts with no worker behind them; 18 agent
identities silent for over 30 days (three for 126); 3 sessions each claimed by more than one agent,
now visible per-agent in the dashboard drawer.

**5. THE `--shared` HEADLINE IS UNPROVEN LIVE.** Complete in code for all four wrappers and
mutation-tested, but proving it starts a resident on your fleet, which is yours to decide.


## THE v0.6.2 TAG WAS CUT EARLY AND RETRACTED, 2026-09-04

**I tagged v0.6.2 before it met the operator's own bar, and they caught it.** Their scoping on
2026-09-02 reads: *"every other improvement, all review fixes, and what the EXTERNAL review of v0.6.1
finds -- the improved and reviewed one."* The review half was answered in full, and I read
*"finalize it, if it makes sense"* as authorisation to cut. The B/C/D items ARE "every other
improvement", so the bar was not met and the tag was premature.

**RETRACTED RATHER THAN MOVED, and the evidence says that costs nothing.** Measured before touching
anything: `bridge-installed` read `b7d77fd`, the service was serving `b7d77fdf`, and the running
aify-env reported 0.6.0 -- all v0.6.1 or older. **Nothing had ever run v0.6.2.** The tags were two
hours old on private repos, so the practice against moving a published tag protects nobody here.

The three shas are written down (`fe42ea9d`, `dd6908f`, `e2e7e4f`) so the retraction is reversible,
which is what makes it a safe action rather than a destructive one.

**VERSION IS 0.6.2 AGAIN in all three repos, and stays there until the list is done.** The bump to
0.6.3 was not a decision to ship a 0.6.3 -- it was
`test_version_is_not_an_already_released_tag` correctly refusing a tree that had moved past its own
tag. With no tag, that gate is quiet and the number names what is being worked on, which is what it
is for.

**THE LESSON, and it is mine: a tag is the LAST step, not a checkpoint.** Cutting one mid-list means
either re-moving it on every slice or stranding real fixes after it -- and C5's 1490x write
amplification and B3's encoding defect are exactly the improvements the operator meant. Tag once,
when the list is done.

---

## EXTERNAL REVIEW ROUND 8 — every HIGH and MEDIUM answered, 2026-09-04

Reviewed against aify-comms `7625737a`, aify-env `e7974fb`, aify-wrapper `c25a4b3`. Their
checkpoint is an ancestor of this branch, so every finding was verified at the cited lines
before anything was changed. **Eight HIGHs and sixteen MEDIUMs: all fixed, except the two that
are decisions rather than defects, which are recorded as such below.**

**The two that would have cost the operator a fleet:**

- **H3** — a 404 on the liveness frame killed a live worker with NO quiet veto. The end-status
  route carries the veto the file calls "the most important line in this function"; the 404
  route had none, and its own comment lists "a database restored from backup" as an intended
  route — exactly when a 404 is not evidence the work is over. A restored or reset database, or
  any proxy answering 404, killed every live session on the host in one pass. aify-env `b1075ee`.
- **H2** — one failed report ended claiming for the life of the process, INVISIBLY. Both
  `api.report` calls were bare awaits, `claimForever` had no catch, and the caller was a one-shot
  `.catch`. The heartbeat is a SEPARATE loop, so `bridgeLastSeen` stayed fresh, `claimer.accepted`
  kept passing, `/spawn` kept accepting, and the queue never drained. Trigger is ordinary: a 409
  when the operator cancels between claim and report. aify-env `b1075ee`.

**The rest, by number.** H1 the seal gate (a duplicate retired, plus a second registry resolver
in the daemon); H4 the host tier outranks a retired bridge, both ends; H5 `--shared` carries the
caller's environment; H6 hermes `--shared` reaches the host; H7 `aify-env tui` stays on screen;
H8 the installer decides instead of carrying on. M1 a future start time is bounded; M2 launchers
are 755; M3 terminal output arrives in order; M4 a refused claimer stands down; M5 the end-status
vocabulary is the service's; M6 an empty liveness frame settles nothing; M8 the page says when it
cannot tell; M9 the doctor sees taken-and-undone work; M10 the host reads the service's verdict;
M11 the doctor stops failing on a correct host; M12 the real invariant is gated; M13 codex reaps
its app-server; M14 the pin gate reads what is installed; M15 a refused takeover describes
nothing; M16 a test cannot block a terminal. Plus the ENV-H2 residue and four LOWs with teeth.

**M7 IS A BOUNDARY, NOT A BUG, and it is recorded rather than fixed.** The composed launch is
trusted verbatim for argv, cwd and env values; only the launcher FILE is allowlisted. Key names
are fixed so PATH/LD_PRELOAD injection is not possible, but argv is the service's word across a
network with one shared key. **D7 settled this on 2026-09-04**: no per-agent tokens, everybody
with the key is trusted. So this is an accepted risk with a decision behind it, and changing it
means reopening D7 rather than patching the seam.

**CRED-L1's shared-key half is the same decision.** Any shared-key caller sending a non-empty
`bridgeId` keeps its `bridgeBuild` and gets `bridgeLastSeen=now`. That is what a shared secret
means, and D7 chose it. The half that was NOT a decision — an unbounded future `bridgeStartedAt`
— is fixed as M1.

**What the review got right that I would not have found.** Three of these were invisible from
inside: H2's dead claim loop (every instrument green because each asked a different question),
M14's vacuous pin gate (green by construction on the exact failure this repo documents), and
M12's non-protective pin (parity holds for the unbounded pair too). The pattern in all three is
a check that cannot fail, which is this project's own recurring defect arriving from outside.

**What I found while fixing, that the review did not have in view.** H1's gate was a DUPLICATE —
a sibling already enforced it per-spawn, so the repair was a deletion rather than a second
correct implementation. H4 needed a change in aify-env too: the service had no signal to ignore,
because both identities carried the same three fields. And the `environment_controls` stop queue
the review notes as unread has no reader BY CONSTRUCTION — its consumer was the environment-
control loop deleted in v0.6.2 — so M4 stands down on heartbeat STATE instead.

**LOW items not taken, and why.** The remaining LOW list is largely reporting polish and
pre-existing conditions the operator has already ruled on (the 6-character API key, the
dashboard's localStorage trade, `--dangerously-skip-permissions` on managed codex). Four were
taken because they had teeth: the ENV-H2 sibling-agent reap, `--port` crashing on a typo,
claude leaking a file holding the decoded key, and hermes' trap. The rest are left NAMED in the
review record rather than silently dropped.

**Nothing here has reached the running fleet.** All of it is inert until `install.sh` is re-run,
the wrappers relaunch, aify-env restarts and the container is rebuilt — the operator's actions.
The operator's spawn claim was checked after every full aify-env suite run and stayed intact.

## v0.6.1 CLOSE-OUT, RE-VERIFIED 2026-09-04 — four of five were already done

The standing work order still lists these as remaining, so each was checked against the code rather
than against another document. That is the same order's own warning: a document saying a thing is
done, or not done, is how eight days were lost.

| item | state | evidence |
|---|---|---|
| (a) `comms_remove_agent` must stop its worker, not orphan it | **DONE, and tested** | `routers/agents/identity.py` `DELETE /agents/{id}`: for a MANAGED agent it sets `status='stopped'`, calls `_request_stop_agent_terminals(..., reap_triad=True)` and **commits that in its own transaction** before `_remove_agent_record` — because deleting the agent cascades to `terminal_controls` and would wipe a control emitted in the same one. Residents are skipped on purpose. Three tests in `test_hermes_remove_triad_reap.py`, all passing. |
| (b) remove the `aify-comms` environment-bridge command | **COMMAND HALF DONE** | `install.sh:1524` renders a launcher that prints "this command starts nothing. The host tier is aify-env." and `exit 2`. |
| (b) …and the dead code behind it | **DELIBERATELY NOT DONE** | `server.js` still carries 4 references to `spawn-loop` / `terminal-control-loop`. That is the ~1,800-line cluster, blocked on the consumption-collector decision in the operator list above — not an oversight. |
| (c) console-prompt rules into the service; write `hasTrustDialogAccepted` | **DONE 2026-09-04** | The rules moved. The write is closed as NOT NEEDED, measured rather than assumed: 21 of 22 projects in `~/.claude.json` already carry the flag and the one that does not is the home directory, where no agent runs -- so the write would change nothing while taking on a concurrent-write risk that has corrupted that file before. |
| (d) full docs + skills pass | **DONE** | `10a202f2` — CLAUDE.md, README, ARCHITECTURE, TARGET_ARCHITECTURE, PHASE8_STATUS, AIFY_ENV_BOUNDARY, BRIDGE_SETUP, all five install guides, both skill mirrors. |
| (e) cut and push the v0.6.1 tag | **DONE** | `v0.6.1` → `b7d77fdf`, 2026-09-03. |

**So v0.6.1 is closed except (c)'s last third, and both remainders are operator decisions rather than
work.** What is left in the standing order is v0.6.2, which is code-complete and untagged.

---

## 0. FIRST, by operator instruction 2026-09-02

**THE TAGS, as the operator scoped them 2026-09-02:**

| tag | contents | bar |
|---|---|---|
| **v0.6.1** | T1 (tests) + T2 (all 3 SoC steps) + T3 (skills/docs review) + T4 (install overhaul) | a WORKING version: manually tested, proven working, and the INSTALL proven correct |
| **v0.6.2** | every other improvement, all review fixes, and what the EXTERNAL review of v0.6.1 finds | the improved and reviewed one |

*"t1 - optimizing our tests and fixing separation of concerns should be in 0.6.1 (it had to be in
0.6.0 actually)... 0.6.1 needs to be working version of this (manually tested and prooven working and
prooven install to be correct)."*

**v0.6.1 IS CUT AND PUSHED at `b7d77fdf`, 2026-09-03**, force-moved from `a9c963f0` exactly as this
paragraph said it would be: the tag ACCUMULATES and is re-cut when T1-T4 land and are manually
proven -- the operator's *"make tag now, but all fixes... should all be added to this tag later
on."*

Manual proof was a release gate here, not a nicety, and it earned its place twice over: the night of
2026-09-02/03 produced SEVEN separate cases where every automated check was green and the thing did
not work -- the prompt answerer that never fired, the liveness frame that wrote nothing, the guard
whose input nothing wrote, the `claimed` spawn nothing aged out, the orphan rule that would have
killed a working agent, the leaked carrier a permissive fake hid, and a deploy-delta tool that
reported "no change" for every update because its input was CRLF.

What was proven by hand before the tag moved: six managed lanes with no bridge running; a bare
`aify-comms` exiting 2 on the operator's PATH; `redeploy.sh` end to end across three clients with
the delta reporting honestly; the deployed build reading `b7d77fdf == repo HEAD`; and the operator's
four agents still running through all of it.

- **T1. Optimize the test stack. TAG: v0.6.1** (the operator moved it back on 2026-09-02: *"t1 -
  optimizing our tests and fixing separation of concerns should be in 0.6.1"*). **PREMISE TESTED
  2026-09-02, and it did not hold; PARALLELISM DELIVERED 2026-09-03.**
  **RESULT: 22 minutes -> 2m50, 5,281 passing, nothing deleted.** `pytest-xdist` is installed and
  `-n 8 --dist loadfile` is the invocation; 16 workers buys a further 14s and is not worth the
  contention. One real blocker was found and fixed: a `subTest(status=<enum>)` label cannot cross
  execnet's process boundary, so it passed alone and failed in parallel with a traceback naming
  the serializer rather than the file (`79b878c4`).
  **STILL OPEN under T1:** make the parallel invocation the DOCUMENTED default -- CLAUDE.md still
  prescribes the serial command, so the win is available and not yet taken by anyone but me.
  The census the method called for now exists: 487 python files, 4,656 test functions. The dominant
  file, `test_api_v2_regressions.py`, holds 386 of them in 15,822 lines with NO docstring -- and
  breaks into **248 distinct two-word subjects, 180 of which have exactly one test**. The largest
  cluster is nine. That is not redundancy; it is 248 unrelated subjects in the default destination.
  Deleting there removes tests that each prove something different.
  **The cost is wall time, not count.** ~18 minutes for python, on ONE of this machine's 32 cores.
  `pytest-xdist` is not installed. Parallelising removes no coverage at all, which is a better answer
  than deleting tests that catch things. Two obstacles to establish first: the installer tests race
  each other (two false reds on 2026-09-02) and the live-status cache is a process global.
  **First cut done**, and it is the model: `test_install_carries_the_key_to_the_environment_tier`
  ran the real installer TWICE to ask two questions about one recorded behaviour. Now once per
  class -- 58s to 29.4s, same three assertions, sandbox seal re-verified.

  **PARALLEL SAFETY, measured 2026-09-02** -- the question that decides whether the 32-core win is
  real. Of 487 python test files: 20 touch the process-global live-status cache (4%), 87 spawn a
  process or bind a socket (18%), 7 read the operator's home directory (1.4%). So roughly 82% are
  safe as they stand, and the unsafe minority is IDENTIFIABLE rather than diffuse -- which is what
  makes this tractable.
  **The shape:** `--dist loadfile`, so a file's tests stay on one worker and class-level state is
  preserved; the process-global cache is then no worse than today, because it is already one process
  per run. The genuine hazard is two files on DIFFERENT workers touching one external resource --
  the real `~/.claude.json`, the service registry, a fixed port -- which is the 7 plus part of the
  87, and is handled by pinning those to a single worker group.
  **NO LONGER BLOCKED.** `pytest-xdist` is installed and the payoff is measured rather than
  estimated: 22 minutes to 2m50 at `-n 8 --dist loadfile`, with no coverage removed.

- **T1 (original framing).** *"5272 tests !?!?!?!?!? add optimize tests as your first work item
  ... I am sure that there are many duplicates and pointless tests. you have created all of them so be
  sure to unify into end to end tests and make that tests stack more optimal."*
  Counts today: python 5272 (+10367 subtests), bridge 412 suites, dashboard 1515, aify-wrapper 177,
  aify-env 830. A full sweep costs ~20 minutes for python alone, which is why suites get skipped and
  why three runs were lost today to editing mid-run.
  **How to do it without deleting coverage**, in this order:
  1. MEASURE before cutting. Group by what a test PROVES, not by name: the repo's own rule is that a
     second test of the same property is cost without coverage. A census of assertions per property
     is the input, and it does not exist yet.
  2. Kill duplicates by MUTATION, not by reading. Two tests are redundant when the same mutation
     fails both; that is checkable and a name similarity is not.
  3. Prefer ONE end-to-end test over N unit tests only where the units have no independent failure
     mode. Where a unit can fail alone -- every predicate this repo extracted precisely so it could
     fail in a test rather than in production -- collapsing it loses the thing that made it safe.
  4. The suites that ROT are the ones nobody runs: aify-wrapper and aify-env are in nobody's ritual
     and drifted 158->177 and 496->830 unnoticed. Faster suites are worth most there.
  **The trap to avoid**, and it is the repo's own history: several tests here exist because a green
  suite hid a live defect. Any cut has to name which mutation still fails after it.

- **T2. `aify-comms` the COMMAND should not exist** (operator, 2026-09-02): *"we moved to aify-env and
  that old command should be totally removed."* `docs/TARGET_ARCHITECTURE.md:51` agrees --
  "Nothing else. No `aify-comms` command" -- and its table says that command "goes when Phase 8
  flips (open item 2)". Item 2 reads "DONE 2026-08-25: delegation is ON". **The condition was met
  eight days ago and the removal never happened.**
  **What blocks it, precisely:** Phase 8 moved spawn EXECUTION to aify-env and left spawn CLAIMING
  with the bridge. `/spawn` requires `metadata.bridgeLastSeen`, which `routers/environments.py:349`
  writes only for a request carrying a `bridgeId` -- and only a bridge sends one. aify-env's
  advertisement deliberately preserves that field rather than refreshing it, and the comment says
  why: "without the split, a host with no bridge reads `online` off aify-env's beat and accepts
  spawns nothing can claim." That split is CORRECT given a bridge must claim. Nobody took over
  claiming.
  **So the decision is: does aify-env become the claimer?** The operator's stated model says yes --
  *"I only run aify-env in directory, so it can spawn managed in that directory... it uses global api
  key to connect with aify-comms container... and aify-env spawns aify-wrappers."*

  **DONE 2026-09-03, aify-comms `10a202f2`.** aify-env's `aify-comms` plugin took over claiming and
  was PROVEN ON REAL HARDWARE first -- six managed lanes up with no bridge running at all -- which is
  the condition `TARGET_ARCHITECTURE.md` had already set. The command now starts nothing: `doctor`,
  `--check`, `--version`, `--help`, and anything else exits 2 naming aify-env. Gone with the exec:
  the root parser, the workspace-root resolver, the env exports, the start-up banner, and the baked
  API key (which existed only because the BRIDGE could not reach its own service). Two `export` lines
  survive as the labelled install record `scripts/installed-delegation.sh` reads back.

  **Proven on the host, not just in tests:** a bare `aify-comms` exits 2, the delegation record still
  round-trips through the real reader, and all three clients are reinstalled with `skills-installed`
  and `bridge-installed` green. Mutation: restoring the exec reddens three of nine new tests.

  **THE CLUSTER IS DELETED. DONE 2026-09-04, aify-comms `779099d7`.** Sixteen modules, twenty-nine
  test files and 289 lines of `server.js` (990 -> 701, off the watch list it had sat near the top of
  since 2026-08-25). The nine mapped below plus `console-pulse`, `terminal-control`,
  `terminal-exit-report`, `terminal-attach-notice`, `terminals-are-possible`,
  `managed-teardown-ownership` and `managed-ownership` -- the map was a floor, not a ceiling, because
  it traced imports FROM `server.js` and several members were reached only from each other.

  Measured before deciding, and it held: nothing live was lost -- `managed-orphans` reports no
  delivery loops, `bridge-current` reads `unknown-all`, `usage/consumption` is empty, and the OpenAI
  pool is collected by the SERVICE. Deleting them touched `server.js`, which every running wrapper
  loads as its MCP server, so the change is INERT until `install.sh` is re-run and each wrapper
  relaunches -- the operator's action, not the agent's.

  Five suites green on the commit: python 5409 (+10585 subtests), bridge 389 suites, dashboard 1586,
  aify-wrapper 202, aify-env 1095.

  **WHAT THE GATES CAUGHT is the part worth carrying forward.** Five separate gates went red, and
  each one had the same shape: a population that was hand-typed or pointed at a real file, holding a
  number or a name the deletion invalidated. `every-loop-consults-the-shutdown-gate` and `loop-gate`
  held five loops where one survives; `test_terminal_status_vocabulary` lost two of six senders AND
  the only live instances of two of the three producer shapes its controls exercised;
  `moved-names-resolve` found eleven breadcrumbs pointing at deleted files;
  `server-import-does-not-boot-a-bridge` counted two `if (__isEntrypoint)` blocks where one now
  exists; `test_bridge_write_bodies_are_declared` and `test_prose_paths_resolve` each held one stale
  name. Every floor was RE-MEASURED to the real number rather than dropped, because each of those
  files is satisfied by an EMPTY population -- a scan that stopped matching would pass loudest
  exactly when it had broken. The status-vocabulary controls were re-based onto a fixture, since
  controls that name a live file per shape are disarmed the day that file is deleted.

  **THE REACHABILITY MAP, measured 2026-09-03 and pinned by
  `mcp/stdio/tests/the-bridge-cluster-has-one-way-in.test.js`.** NINE modules, not the eight this
  entry listed until now -- `single-agent-teardown` was missing, and it is reached from
  `terminal-control-loop.mjs` alone, so it is as deletable as the rest and was simply not looked for:

  | module | imported by |
  |---|---|
  | `spawn-loop`, `terminal-control-loop`, `environment-control-loop`, `managed-environment-sync`, `managed-teardown-sweeps`, `boot-marker-sweep` | `server.js` |
  | `terminal-manager` | `server.js`, `terminal-control-loop` |
  | `single-agent-teardown` | `terminal-control-loop` |
  | `reap-managed-survivors` | `managed-ownership`, `managed-teardown-sweeps`, `single-agent-teardown`, `terminal-control-loop` |

  Every path ends at `server.js`, at call sites gated on `IS_ENVIRONMENT_BRIDGE` (lines 773, 803, 845,
  859, 875, 889, 899). **So the deletion is one operation, not nine**: make that flag permanently
  false, cut its call sites, and the whole set falls away together. `managed-ownership` is the only
  member `server.js` imports for its own sake and is the one to settle first. 1,802 lines measured,
  which is the "~1,800" this entry always claimed -- note `reap-managed-survivors` is `.js`, not
  `.mjs`, and a scan assuming the extension silently drops its 480 lines, the largest of the nine.

  **BUT THE FLAG IS NOT ONLY THE CLUSTER'S, and that is the correction that matters.** Fourteen
  product files name it; three READ it from outside the cluster, and all three read it NEGATED:

  - `auto-registration.mjs:84` -- `if (IS_ENVIRONMENT_BRIDGE) return;`
  - `bridge-main.mjs:41` -- `if (!IS_ENVIRONMENT_BRIDGE && ORIGINAL_PARENT_PID > 1)`
  - `resident-runtime-lost.mjs:41` -- `if (!IS_ENVIRONMENT_BRIDGE && REMOTE_AGENT_STATE.size === 0)`

  (`loop-gate.mjs` names it in a comment only.) So retiring the flag is not purely a deletion: it
  SIMPLIFIES THE RESIDENT PATH, which is the path every running wrapper takes. The simplification is
  inert in practice -- no bridge starts today, so all three already evaluate the resident way -- but
  it is a live edit to live code and belongs in the deletion's verification, not in its footnotes.

  **Two counts, not one, and they were being conflated.** 37 test files name one of the nine MODULES;
  7 name the FLAG. The flag's 7 are the ones that redden on the day it goes.

  **AND ONE MODULE THE DELETION MUST NOT TAKE.** `server.js` calls `usage-collector.js` from a
  bridge-gated block, so a sweep of "what only the environment bridge uses" reaches for it -- and it
  is LIVE: `doctor.js` and `usage-preflight.js` both import `checkOpenAiUsageAccess` from it for the
  `usage-openai` check. Only the two CALL SITES go; the module stays. It nearly went unnoticed
  because `server.js` imports it ALIASED (`{ collectOnce as collectUsageOnce }`), so asking who
  exports `collectUsageOnce` finds nobody -- the name exists on that one line and nowhere else. Any
  scan keyed on an exported NAME is blind to every aliased import in the tree; `server.js` has two.
  The gate is keyed on the PATH and asserts both facts.

  **The capability really is safe to drop, measured live rather than remembered.** `GET /usage`
  returns exactly ONE pool, `openai-chatgpt-codex`, updated 2026-09-03T10:30:07Z -- and the SERVICE
  produced it: `service/routers/usage.py` calls `collect_openai_pool` on read, falling back to a
  bridge-posted pool only when that fails. There are no usage tables in the database at all
  (`usage_cache` is in-memory), and no bridge has posted one. So the bridge collector contributes
  nothing to what the endpoint serves today. **The first search for this returned a false ABSENCE**:
  grepping the service for `collect_usage` / `usage_collector` / `poll_usage` found zero and read as
  "the service collects nothing", when the function is called `collect_openai_pool`.

  **OPERATOR DECISION, and it is why the deletion stopped here rather than proceeding.** Per-agent
  CONSUMPTION is a different story from the quota pools, and it is the one thing the bridge's removal
  actually retires. `service/new_dashboard/analytics-page.mjs` reads `/usage/consumption`; the ONLY
  writer of that data is `collectConsumptionOnce`, called from the bridge-gated block in `server.js`
  and from nowhere else. Live right now: `{"by_agent":{},"by_model":{},"by_source":{},"totals":{...
  0}}` -- all zeros, because no bridge runs. So the analytics panel is ALREADY empty and deleting the
  bridge does not break it; it makes it permanent.

  Three ways forward, and the choice is a product one rather than a cleanup:
  1. **Move the collector to aify-env.** It is the tier with host credentials that reads the rollouts,
     which is what this collection needs, and the plugin seam is where a service-specific collector
     belongs. Restores the panel.
  2. **Retire the panel with the bridge.** Honest, and stops a dashboard page promising data nothing
     produces.
  3. **Leave it.** The panel keeps reading zeros, as it has been.

  **ANSWERED 2026-09-04: option 1, with the destination left open.** The operator's first call was
  "leave it in aify-comms, I will maybe move it to aify-dashboard later"; their own follow-up
  sharpened it -- *"if harness is in env then it should come from env also"* -- which points at an
  aify-env plugin rather than at aify-dashboard. Either way the collector KEEPS its implementation
  and waits for a caller in another tier, so it was PARKED rather than deleted: `usage-collector.js`
  carries a header saying both functions are deliberately caller-less, why, and that a dead-code
  sweep must not take them. Their tests still run and still prove the behaviour, which is what makes
  parking cheap.

  That is the one case where "a tested, working, uncallable implementation" is the right answer
  rather than the defect this project found four times in two days -- and the difference is written
  down where the code is, not remembered. `usage-collector.js` STAYS regardless: the doctor imports
  `checkOpenAiUsageAccess` from it.

  **The first measurement of this was WRONG, which is why the gate matches both quote styles.** A grep
  for `from "./boot-marker-sweep` reported ZERO importers and nearly justified deleting a module
  `server.js` imports on line 116 with single quotes. A reachability claim is the kind that gets acted
  on destructively; the instrument has to be right before the conclusion is.

  **The gate existed because the risk was re-entanglement, not decay.** Code imported by exactly one
  caller is an afternoon's deletion; the same code with a second caller is a refactor nobody
  schedules, and that is how dead code becomes permanent. It held the cluster deletable for the day
  it took to answer the collector question, and it was deleted WITH the cluster on 2026-09-04 -- a
  gate whose whole population is gone measures nothing, and keeping it would have been a green test
  over an empty set.

- **T3. Review and update ALL skills and docs** (operator, 2026-09-02). After the SoC move, most of
  what the docs and skills say about component boundaries is wrong -- CLAUDE.md, ARCHITECTURE.md,
  TARGET_ARCHITECTURE.md, PHASE8_STATUS.md, both skill mirrors, and every install guide. The
  TARGET_ARCHITECTURE error that hid T2 for eight days is the reason this is a v0.6.1 item rather
  than housekeeping: a document that says a thing is done is how the thing stops being checked.

  **DONE 2026-09-03, aify-comms `10a202f2`.** CLAUDE.md, README, ARCHITECTURE, TARGET_ARCHITECTURE,
  PHASE8_STATUS, AIFY_ENV_BOUNDARY, BRIDGE_SETUP, all five install guides and both skill mirrors.
  Every one of them told a reader to run `aify-comms` to connect an environment, in shell-command
  form. Both ratchets were PAID DOWN rather than raised -- `install.sh` 3019 -> 2977 and
  `dispatch-bridges.md` 27131 -> 26968 -- because the removal took prose with it: the fleet-death
  entry no longer has to teach that a bare `aify-comms` is dangerous, since it refuses.

  One gate caught a false pass while this landed: `install.opencode.md` satisfied "names aify-env's
  installer" only because it contained `install.sh` for aify-comms. Every guide now names aify-env's
  own installer explicitly.

- **T4. The installer, rebuilt for three components** (operator, 2026-09-02): *"install stuff has to
  be good also, it should have changed almost totally, because installing is now including 3
  components and each repo has its own install instructions, also install should ask stuff if not set
  before, install should be also used for updating."*
  Three requirements, each with a defect behind it:
  1. **THREE COMPONENTS, each repo owning its own instructions.** aify-comms, aify-env and
     aify-wrapper install separately today and only aify-comms has a real installer.
  2. **ASK when a value is not already set.** This is C4, and today proved why: a key that existed in
     `.env` never reached aify-env, and the operator was never prompted for one. An installer that
     silently proceeds with a missing value is how that happened.
  3. **THE SAME PATH UPDATES.** Re-running the installer is already the documented remedy for a stale
     bridge, and today it was ALSO the remedy that changed nothing. Update must be a supported verb,
     not a reinstall that happens to work.
  The bar is the operator's: *"proven install to be correct"*, manually, not by a green suite.

  **PROGRESS 2026-09-03.**
  1. **Three components: DONE for reporting.** `scripts/components.sh` reports all three with their
     versions and names each repo's own installer for the ones that are absent; `install.sh` prints
     it. It NEVER RUNS WHAT IT MEASURES -- presence is `command -v`, the version is read out of the
     installed package's `package.json` -- because a bare `aify-env` starts the host tier and reaps
     the predecessor's workers. PAID FOR: `install.sh` is on a ratchet that may only go DOWN, so the
     rendering moved into the reader and a duplicated "Verifier installed" block was folded away;
     the file sits at exactly 2977.
  2. **Ask when unset: LARGELY ALREADY TRUE, and this needed measuring rather than building.**
     `SERVER_URL` is prompted when unset and interactive. The notification hook is MAINTAINED once
     opted into -- `--with-hook` decides whether to install one that is absent, never whether to
     keep one that exists -- via `scripts/hook-installed.sh`. `scripts/api-key.sh` distinguishes
     ABSENT (a valid deployment) from ERROR and CONFLICT, and `install.sh` aborts on the latter two
     rather than writing a keyless config that looks like a host which never set one. aify-env's
     own installer prompts for credentials. What remains is a WSL/second-host pass: none of this has
     been exercised on a machine that does not already have all three components.
  3. **Update as a verb: DONE, and it now proves itself.** `redeploy.sh` ended by printing
     "wrappers refreshed", which is a claim about what it ATTEMPTED -- and this repo's opening line
     is that every deploy path fails silently. It now captures the verifier's verdicts BEFORE the
     refresh and again after, and reports what the update broke, what it fixed, and what was already
     failing. `scripts/deploy-delta.sh` names no individual check: a hand-kept list of "checks that
     answer whether a deploy took" would miss every check added later, which is exactly how four
     scanners hardcoded the doctor's filename. Nine tests, three mutations.

     **It nearly shipped with the bug it exists to catch.** On Windows the verifier's output is CRLF,
     so the parsed state was `ok` with a trailing carriage return and matched neither branch: every
     comparison printed NOTHING and exited 0. A tool whose whole job is to say what changed,
     reporting "no change" for every update, silently. It looked right in a hand-check because
     `sed -i` had normalised the fixture between one case and the next. `test_CRLF_AND_LF_AGREE`
     pins it.

---

## A. aify-env TUI

Asked 2026-08-24, re-reported unmet 2026-08-25, still unmet 2026-09-02. This is the oldest unmet ask
in the file and the one the operator has raised most often.

- **A1. Show the managed agents that are running.** *"i wanted to have some tui for aify-env. so i can
  see all managed agents that are running etc."* (08-24 20:19), then *"i still do not see anything
  under agent, i should se project-s-manager and stuff like that correct?"* (08-25 04:46).
  **Why it never worked:** the TUI lists aify-env's OWN process record. Since Phase 8 the managed
  hermes agents were spawned by the aify-comms BRIDGE, not by aify-env -- which is why they survived
  aify-env going down -- so they were not in that record. The TUI has never asked aify-comms
  anything. This was an unbuilt join, not a display bug.

  **DONE 2026-09-03** (aify-env `d78696b`), and it needed NO CODE. The blocker was the premise: this
  tier is now the process host for every managed agent, so they are in its own record. Rendered from
  the operator's live `/health` the same day:

      PROCESSES 4 owned
        ID       PID     AGENT      SERVICE     IO   UP     TITLE
        cf63-p1  215208  project-s-lead    aify-comms  pty  2h40m  Claude Code
        cf63-p2  252812  project-s-tester  aify-comms  pty  2h39m  Claude Code
        cf63-p3  195104  project-s-critic  aify-comms  pty  2h39m  Claude Code
        cf63-p6  161124  project-s-coder   aify-comms  pty  1h5m   Claude Code

  **It came right by consequence, not by construction, so the JOIN is now pinned.** `tui.test.js`
  proved the view renders an agent column from a snapshot the test supplies; `health.test.js` did not
  mention `processes` at all. A payload that stopped carrying `label` would blank the AGENT column for
  every agent with both files still green. Seven tests now drive the real `GET /health` and DERIVE the
  required fields from the renderer's own accessors, so a new column fails on the day it lands rather
  than rendering a dash for ever -- which has already happened here once, with `uptimeMs`.

  One false alarm worth recording: the first render read `up -` for every row and looked like a
  defect. It was my probe -- I built the snapshot from `/processes`, which carries `startedAtMs`, and
  the dashboard reads `/health`, which derives `uptimeMs`. Checked before reporting.
- **A2. Control a managed agent's TUI directly from aify-env** (09-02). The operator names
  [herdr](https://github.com/herdrdev/herdr) ([herdr.dev](https://herdr.dev/)) as the model: a persistent headless server plus a
  TUI client that attaches to REAL terminals, not redraws.
  ~~**Open design question, settle before building:** whose PTY is it?~~ **SETTLED BY EVENTS
  2026-09-03: aify-env owns every managed PTY, because it starts them.** The bridge owned none by
  then; there was nothing left to reconcile.

  **DONE, and it was already built** (aify-env `5dc1ebd`). `ConsoleSession` owns the selection and
  the follower, `OutputFollower` streams `/processes/:id/output`, `composeConsole` renders the pane,
  and `aify-env tui` POSTs keystrokes back to `/processes/:id/input` -- attach, not redraw, which is
  the herdr property the operator asked for.

  **PROVEN LIVE:** following `project-s-lead` on the operator's host returns its real claude TUI, 170 frames
  in eight seconds.

  **What was missing was the proof, exactly as with A1.** Every console test used hand-written
  frames, so nothing exercised what a real claude sends. Six tests now drive a 933-byte live capture
  and pin two facts only a real one shows: the wire is JSON (backslash-u-0-0-1-b as six characters,
  no raw ESC byte anywhere in 110KB -- a missing `JSON.parse` puts literal escape text on screen),
  and claude MOVES THE CURSOR instead of printing spaces. Three mutations.
- **A3. The TUI shows what the doctor shows** (08-24 16:15, and item 3 of the TARGET_ARCHITECTURE
  work order). **DONE 2026-09-03** (aify-env `b81ca5c`, pushed; INERT until a restart).

  **The blocker was structural, not visual.** `aify-env doctor` worked, but its collection lived
  INSIDE the script, so the only consumer it could ever have was a terminal -- the view had nothing
  to call. Shelling out to the binary and parsing its text was the other option and the worse one: a
  display parsing another display's output is a contract nobody declared, and it breaks the first
  time a column moves. So the collection moved to `lib/environment-report.mjs` with every input
  injected, which is the same move this project already made on aify-comms' `doctor.js`.

  `lib/dashboard.mjs` now collects the checks from the answers it already has in hand -- no second
  round of HTTP for the same questions -- and `renderDashboard` draws a HEALTH section from them.

  **RENDERED, NOT RE-JUDGED.** The state and the words are the doctor's. A view that decided for
  itself whether a check counted would give the operator two tools that can disagree about one host.
  Only the FAILING rows are drawn, with an `n/m passing` count beside the heading: a full pass list
  is eight rows of noise on a glance-panel, and `aify-env doctor` is there for the reader who wants
  every row. An empty list renders "not collected", never silence -- **no evidence is not a pass**,
  and a blank health panel reads as a healthy one. Collection is best-effort inside a `try`, because
  a view that cannot draw at all because one check threw is worse than a view without the panel.

  13 tests in `tests/the-view-shows-what-the-doctor-shows.test.js`, which drive the REAL collector
  rather than a hand-written check list -- the A1/A2 lesson, where both features worked and neither
  join was pinned.
- **A4. Bare `aify-env` opens the TUI** (08-24 20:19). Today a bare `aify-env` STARTS the environment
  and supersedes the incumbent. That collides with the standing safety rule and with the operator's
  own 08-24 23:23 ruling that starting means taking over. **Decide, do not assume:** either bare
  `aify-env` attaches when one is already running, or it keeps starting and the ask is retired.

### What herdr does that we should copy

Read from source (`src/detect/`), not from articles.

- **Per-agent manifests as versioned TOML data** (21 of them), carrying `version`,
  `min_engine_version`, `updated_at`, `aliases`. Patterns update without shipping code.
- **`region`** names WHERE on the screen to look: `osc_title`,
  `bottom_non_empty_lines(12)`, `last_non_empty_above_prompt_box`.
- **`priority` per rule**, so arbitration is declared rather than emergent from match order.
- **`not = [{ contains = [...] }]`** negative guards, so a "working" rule cannot fire on a
  confirmation prompt.
- **PTY activity is the working authority**; screen patterns corroborate. `skip_state_update`
  suppresses state entirely when the screen is a transcript viewer rather than live chrome.

**Why this matters to us specifically.** `_terminal_prompt_hint_from_raw` matches prompt markers
anywhere in a 64 KB tail, which is why it is restricted to `claude-code`: an agent's own prose about
"which option" reads as a prompt. herdr solved that generally with regions and negative guards; we
solved it by narrowing to one runtime. See D9.

---

## B. Dashboard

- **B1. The browser pseudo-terminal, fast and good** (08-30 17:33). *"we can use hermes dashboard as
  exmaple, they have worked on theirs for a long time."*

  **MEASURED FIRST, 2026-09-04, and most of it was already built** -- the fifth item this session
  filed as open that was not. xterm.js is vendored and pinned with fit, unicode11, web-links AND the
  WebGL renderer (activated after `open()` with an `onContextLoss` fallback to DOM, which is the
  "fast" half). `xterm-mount.mjs` already records a deliberate hermes parity study: `allowProposedApi`
  for unicode11, `minimumContrastRatio: 4.5` because xterm's default of 1 paints unreadable
  dark-blue-on-black, `convertEol: false` because this is a real PTY byte stream, and gnome-terminal
  selection ergonomics. That is not an unbuilt feature.

  **THE GAP WAS SEARCH: `scrollback: 5000` and no way to look through it.** An operator watching an
  agent work could scroll, and that was all. DONE 2026-09-04:

  - **No new dependency.** `@xterm/addon-search` exists, but everything under `/assets/vendor` was
    vendored so the console works air-gapped, and each addition is a pinned blob somebody maintains.
    xterm's buffer is public API and the matching is string work, so this reads the buffer directly.
  - **Ctrl+Shift+F, never Ctrl+F.** Ctrl+F is forward-char to readline and page-forward to vim, so
    claiming it would break those inside the consoles this exists to make usable, and the breakage
    would look like the PTY dropping input. The console already binds Ctrl+Shift+C for copy for
    exactly this reason, so the convention was there to follow.
  - **WRAPPED LINES ARE JOINED BEFORE MATCHING.** xterm stores a long line as several rows. Searching
    rows independently finds short queries and misses long ones -- and long is what people search
    for: a path, a stack frame, a command they typed. The miss looks exactly like "that text is not
    in the buffer". The hit is then mapped BACK to a physical row and column, or the highlight lands
    one row up and off the right edge, for precisely the matches the join exists to find.
  - **A COUNT, not just a highlight.** "no results" and "1 of 40" are acted on differently and are
    indistinguishable from a highlight alone when the hit is off-screen.
  - **The buffer is re-read on every search**, because the console is live and a cached line list
    would scroll to rows that have moved.

  **AND IT CLOSED A HAZARD THE DISPATCH HAD WARNED ABOUT SINCE IT WAS EXTRACTED.**
  `console-click-handlers.mjs` opens by saying an unrecognised action "falls through every branch and
  does NOTHING, with no error anywhere" -- and nothing enforced it. Adding four branches into that is
  how it stays true, so the dispatch now RETURNS the action it handled and
  `console-actions-agree-with-the-template.test.mjs` derives every `data-console-action` the markup
  emits and fails on one nothing handles. Proven by renaming an attribute: it goes red.

  **STILL OPEN under B1:** the remaining "good" is B2's design pass, and nothing here has been seen
  in a browser -- 31 tests drive the logic and the DOM layer through fake elements, which is how this
  repo tests dashboard modules, but the rendered result is unverified until someone opens it.
- **THE TWO OPERATOR DECISIONS WERE DELEGATED TO ME 2026-09-05 AND ARE BOTH TAKEN.**

  **(b) THE ORPHANED MODULES ARE DELETED** -- 18 modules and 44 test files, 9,407 lines, at
  `ac6d6e82`. Not a tidiness call: what remained was aify-comms' own copy of what aify-env owns --
  PTY handling, host advertisement, process ownership, spawn claiming, the delegation client -- and
  a second implementation of another component's question is the shape this repo has unwound three
  times already. v0.6.2's guarantee is that aify-comms starts nothing; its spawn and PTY machinery
  sitting in the tree contradicted that.

  Measured four ways first: a reachability walk from all 26 entry points with controls both
  directions; the same walk against the v0.6.1 tree, which SPLIT the set decisively (18 had a
  production importer the deletion removed, 6 never had one); a check that no survivor imports a
  candidate; and a re-walk afterwards finding no second wave.

  **SIX ARE KEPT AND THAT IS DELIBERATE.** `wrapper-pin-freshness.mjs` is a GATE, not dead code --
  deleting it would remove a check this repo documents as load-bearing. The other five predate
  v0.6.2 entirely: `unowned-process-decision.mjs`, `transcript-activity.js`, `wrapper-pool.js`,
  `controllers/hermes-single-shot-controller.js`, `scripts/dump-capabilities.mjs`. Deleting
  unrelated code inside a release commit makes it harder to review and to revert. **They are the
  next pass's work, and the measurement is done.** DONE 2026-09-17 (v0.6.12) for four of them plus
  `dead-pty-reporter.js`, whose last importer left in v0.6.2; `scripts/dump-capabilities.mjs` stays,
  because a Python test runs it.

  **(a) THE OWNERSHIP 409 IS RESOLVED WITHOUT REVERTING THE M6 GUARD**, at `f3236e5b`. The guard is
  right -- a contentless frame is not proof anything is being driven -- and reverting it brings back
  the 2026-09-03 incident. The real gap was older: the service RULES that a reporting host owns the
  terminal (`_active_terminal_for_agent` says so and rejects `bridge_id` as a proxy), and the row
  never recorded it, so `terminal_controls` queued with the stale id were claimable by nobody. The
  row now records what the service already believes. **The boundary is status** -- ownership matters
  only while something is running -- and both directions are mutation-proven.

- **E2-PARTIAL: A FIVE-WAY INDEPENDENT REVIEW OF THIS SESSION'S OWN WORK, 2026-09-05.** Five
  reviewers on disjoint slices -- the terminal write path, aify-env, the service, the dashboard
  console, the bridge and doctor. Every finding below was VERIFIED against the source before being
  acted on, and three reviewer claims needed correcting rather than applying.

  **NOTHING WAS DEPLOYED**, so all of it was caught before reaching the fleet: the service still
  serves the pre-C5 build and aify-env has not restarted.

  **THE MOST SERIOUS DEFECTS WERE MINE, from the previous two days.**

  | defect | where | fixed |
  |---|---|---|
  | the lazy tail never stored a quiet terminal's last frame, while three readers take that column with no live-screen path | C5 | `6ba04d18` |
  | a PARTIAL source walk produced a confident wrong build id -> false `stale` -> restart -> reaped workers | aify-env | `6936331` |
  | `PackageBuild`'s constructor could stop the daemon starting at all | aify-env | `6936331` |
  | one StringDecoder shared across stdout and stderr, which its own comment forbade | aify-env | `6936331` |
  | the console find bar was permanently visible | dashboard | `6ba04d18` |
  | two doctor rows printed green about a service they never reached | bridge | `e666160d` |
  | the console search drove a new terminal from the old buffer's rows | dashboard | `193a945f` |
  | a wrapped hit mapped to the wrong row when the row was trimmed | dashboard | `06d678df` |
  | `/usage/consumption` could not say it had never measured | service | `193a945f` |

  **AND I HAD BUILT A DUPLICATE GATE.** `icon-buttons-carry-a-label.test.mjs` had derived the same
  button population since 2026-08-26 and DISAGREED with mine about `title`. Two derived gates over
  one population with contradictory rules is worse than either, because the cheap way out is to
  relax the strict one and end up with a silent duplicate. The stricter rule moved into the older
  file beside its incident; mine keeps only the form-control half.

  **THREE REVIEWER CLAIMS WERE WRONG OR TOO STRONG, and the tests caught two of them:**
  ABSENT is not UNREADABLE (a package with no `bin/` is a smaller program, not an unmeasured one);
  a row belonging to another tier is deliberately NOT `tier-version`'s business, so `none-live` is
  the honest verdict rather than `unknown-all`; and my own first flush test passed under its own
  mutation because it delivered every byte and so never exercised the flush.

  **STILL OPEN, AND THEY ARE THE OPERATOR'S:**
  (a) `terminals.py`'s output guard also removed the ownership 409, which can leave a real PTY
  live-but-unaddressable -- console input queued to a bridge id nobody presents. The reviewer's
  point is that the trade is real and nobody consciously made it.
  (b) 21 modules / 3,716 lines were orphaned by the v0.6.2 deletion, including `terminal-runtime.js`
  (981 lines, which this repo's own line-count table tells people to watch), and the two cross-repo
  proofs CLAUDE.md calls "standing evidence" now exercise unreachable code. Delete or keep.

- **B2. CLOSED BY THE OPERATOR 2026-09-05.** Asked whether the remaining visual/UX half was about
  the dashboard and told: *"if so then lets skip it"*. The MEASURABLE half shipped at `5b9dafee`
  (accessible names for nine controls, two derived censuses); the taste half is not being done, and
  that is a decision rather than an omission. Do not reopen it without the operator asking.

  Original entry: A design / UI / UX pass (08-30, and 08-25's *"easy improvement oportunities (also in
  dashboard web ui/ux)"*). Row 2 shipped three dead CSS rules and triage-tile keyboard access, which
  is not this.
- **B3. The console complaints, from May and never closed:** text gets scrambled, encoding issues,
  feels slow. Each needs a repro before a fix; do not guess.

  **ROOT-CAUSED 2026-09-03, and the first write-up of it was WRONG in its attribution -- corrected
  below.** A snapshot rendered at a width the source was not drawn at re-wraps every line, which is
  what garbled text looks like. `terminal_controls.py` already says so: recording the PTY's
  authoritative cols "kills the live-redraw garble caused by inferred != actual width".

  **THE MEASUREMENT THAT SETTLED IT.** Across 13 live terminals with a substantial log,
  `cols > 0` if and only if a completed resize control exists -- 13 of 13, no disagreement. A
  terminal has NO recorded width until a human opens its console and the fit round-trips. Until
  then the snapshot renders at an inferred width. That first paint is what the operator sees.

  **AND THE CAUSE IS UPSTREAM OF THE SERVICE ENTIRELY.** `aify-env`'s `Runner.#spawnChild` passed
  `{ cwd, env }` to the terminal opener and nothing else, so the `cols`/`rows` the aify-comms plugin
  computed for every start control were dropped one frame before the pty. Every pty was born at the
  opener's default of 120 regardless of what was asked for. **FIXED: aify-env `53b694f`** -- and only
  a POSITIVE size is forwarded, because callers send `0` for "unknown" and `?? 120` does not
  substitute for zero, so passing it through would have made a zero-width pty.

  **TWO CORRECTIONS TO THE FIRST WRITE-UP (`2e378282`), both of which would have misdirected the
  next reader.** It said the zero-width rows were the RESIDENT case; they are not -- every one of the
  13 is a managed spawn (`requested_by = spawn-request`, `claude-aify --aify-agent ... --auto`), and
  no resident mirror appeared in the sample at all. And it said "three live terminals inferring
  exactly 120 is the signature of plain scrolling text, not three 120-column terminals" -- backwards.
  They ARE 120-column terminals, because 120 is precisely the default those ptys were born at. The
  inference was right and I called it wrong. The controlled experiment behind that claim was sound;
  what was unsound was attributing it to live rows without first asking what width those ptys
  actually had.

  **STILL OPEN under B3, and the aify-env fix is LATENT for this path -- say so rather than claim a
  win.** Measured on the live control table: every START control carries `cols = 0, rows = 0` (35 of
  them); only RESIZE controls carry real dimensions (156/157 x 32, 43 of them). So the service never
  chooses a spawn size, `53b694f` finds nothing positive to forward for a managed spawn, and the pty
  is still born at 120. That fix is correct and it matters for callers that DO name a size --
  `aify-env run`, `--shared`, and the aify-dashboard callers coming -- but it moves nothing for the
  fleet today.

  **THE REMAINING HALF IS BUILT, 2026-09-03** -- aify-env `e7974fb`, aify-comms below. The service
  cannot record a width it never picked, so the tier that owns the pty reports it: `Runner.start`
  reads the size off the pty itself and hands it back, the aify-comms plugin sends it beside the pid
  on the completed start control, and `update_terminal_control` records a REPORTED size on any
  completed control. A generic dimension on a process report -- no service knowledge, so it sits
  inside the constraint.

  Three design points, each with a test that fails without it. The size is read off the PTY rather
  than echoed from the request, because a caller that asks for nothing gets the opener's default and
  a second copy of that default drifts. Only a POSITIVE size is sent or recorded, because a zero
  recorded as a width denies the renderer its own fallback and is worse than no width. And a
  REPORTED size beats a REQUESTED one, because a request is a wish -- a host may clamp or refuse it,
  and only the host knows what its pty took.

  **The gap a mutation found.** Deleting `cols` from the handle `Runner.start` returns left every
  existing test green: they all assert what reaches the OPENER, never what comes back. A field with
  no reader is the same defect as one with no writer, and only mutating both ends showed it.

  The alternative -- having the service pick a spawn size and send it in the start control -- is
  worse: it makes the service guess a terminal geometry it has no view of, which is the same class
  of mistake as inferring the width from drawn cells.

  Note anything landing in aify-env is inert until a restart, which is the operator's call.

  **"ENCODING ISSUES" IS REPRODUCED AND FIXED, 2026-09-04** -- aify-env `d2e57d1`. `Runner`'s emitter
  turned every chunk into text with `String(chunk)`. On the pty path node-pty hands back a string and
  that was a no-op, but `child.stdout.on("data")` and `child.stderr.on("data")` deliver BUFFERS, and
  a multi-byte character straddling a read boundary is decoded as two partial sequences:

      original      "progress: ✻ done ─ 100%"
      String(chunk) "progress: �� done ─ 100%"

  Agents print box-drawing, spinners and progress glyphs constantly and every one is multi-byte, so
  the only question was where the read boundary fell. Invisible to every existing test, because they
  all feed whole strings. `StringDecoder`, one PER STREAM -- shared, it would splice stdout's partial
  character onto stderr's next chunk and invent one neither sent. Inert until an aify-env restart.

  **"FEELS SLOW" HAS A MEASURED CANDIDATE CAUSE, AND IT IS NOT CLOSED.** C5 found the terminal write
  path costing **640 KB/s per busy agent** against a database with ONE writer -- an upper bound of
  12.5 MB/s across the 20 consoles this host runs, on the same lock every dashboard poll, status read
  and dispatch write queues behind. That is a mechanism which would produce exactly this symptom, and
  it is now roughly 1.2 MB/s.

  **SAID AS A CANDIDATE RATHER THAN A FIX, deliberately.** "Feels slow" was never reproduced, so
  nothing here proves it was the cause -- only that a large contention source existed and is now ten
  times smaller. The operator's own confirmation is the evidence that settles it, and it is available
  free: if the dashboard feels better after the rebuild, this was it; if not, the cause is elsewhere
  and this measurement has narrowed rather than answered the question.
  Width explains re-wrapping; it does not explain a wrong glyph. One diagnosis must not close three
  complaints.

- **B4. The doctor, visible in the dashboard** (09-02). *"i never go to that path... i have container
  that should give me that info. some random path for aify-comms doctor... no. will never use it."*
  Four checks are answerable from the service's own data with no host agent -- `env-bridge`,
  `session-handles`, `context-window`, `bridge-current`. The rest need a host reporter, which is
  aify-env's job under TARGET_ARCHITECTURE.

  **FIRST CHECK LANDED 2026-09-03: `session-handles`, and it needed NO service change at all.** The
  earlier objection to B4 -- that computing these service-side duplicates verdicts the CLI already
  produces -- turned out not to apply here. The dashboard already polls `/agents`, the whole
  population, which is exactly what this check needs. No endpoint, no extra poll, no Python: the data
  was on the page, unread.

  **The per-agent form is the actionable one.** The doctor reports the fleet-wide collision list,
  which is right for a report and useless when you are looking at one agent wondering why its replies
  vanish. The drawer now says "this session is also claimed by comms-lead".

  **Live while it was written, and matching this file's own open list: 3 handles claimed by 8
  agents** -- 33 of 44 agents carry a handle, 11 carry none. One of the three is the very conversation
  that built the feature (`comms-claude` + `comms-lead`).

  **AND IT HAS AN AGREEMENT TEST, which is what makes the second copy honest.**
  `mcp/stdio/session-handle-check.mjs` owns this question for the doctor and cannot be imported into
  a browser bundle, so a copy is unavoidable -- and the alternative to copying is the dashboard not
  answering, which IS the operator's complaint. `agent-session-sharing.agreement.test.mjs` drives
  both over one corpus and derives the drawer's answer from the doctor's collision list, so the two
  cannot drift. All three logic mutations were caught by the agreement test as well as by the unit
  tests, which is the point of having it.

  **`bridge-current` IS NOT SURFACEABLE, and 2026-09-03 root-caused why -- it is on this file's own
  open list as "unknown-all permanently".** Measured on the live service: both environments carry
  `bridgeBuild = None`, so the check has nothing to compare against repo HEAD and correctly reports
  no evidence.

  **The cause is v0.6.1, not a defect.** `mcp/stdio/environment-identity.mjs` sent `bridgeBuild`,
  `bridgeVersion` and `bridgeStartedAt` together. The heartbeat now comes from aify-env, whose
  `mintBridgeIdentity` sends `bridgeVersion` and `bridgeStartedAt` and **not** `bridgeBuild`. The
  tier that reported a build is retired, so the field stopped arriving. The check is not broken --
  its SUBJECT moved out from under it.

  **And `bridgeVersion` now carries AIFY-ENV's version, in a field named for the aify-comms bridge.**
  Live it reads `0.6.0`, which is aify-env's `package.json` version -- not staleness, a different
  product's number. Consequence traced before being claimed: it is stored (`bridge_version`) and
  serialised (`records.py:65`), no doctor verdict reads it, and no dashboard panel shows it. So it
  misleads a PERSON reading `/environments`, not the software.

  **The decision, which is the operator's.** Either retire `bridge-current`, or re-point it at the
  host tier's build -- same shape, different subject, and arguably more useful now: TEN aify-env
  commits are inert until a restart, and "the running aify-env is behind its checkout" is exactly the
  signal that matters. Surfacing the check as it stands would put a permanent "unknown" in the UI,
  which is the false-green shape inverted and no better.

  **`env-bridge` WAS ALREADY DONE, found by looking before building.** The service computes
  `spawnClaim: {state, canClaim, bridgeLastSeen}` on every environment row -- live, the Windows host
  reads `fresh/true` and the WSL one `absent/false` -- and `status.js` reads it rather than deriving
  it ("READ, NOT DERIVED. The service sends `spawnClaim` on every environment row"). It is displayed
  in `environments-panels.mjs` per host, counted in its summary, and noted in the spawn form as
  "-- cannot spawn". One implementation, service-side, already on screen.

  That is also the answer to the objection that stalled B4: computing these checks service-side does
  NOT have to duplicate the CLI, because the service can compute once and the dashboard can read. My
  first measurement here reinvented it by reaching for the bridge's `spawn-claimer.mjs`, which is the
  doctor's caller of the same question.

  **SO B4 IS 3 OF 4 ANSWERED, 1 NOT SURFACEABLE** (was 2 of 4 until 2026-09-04, when the `bridge-current` question was answered by a new row rather than by re-pointing that check):

  | check | state |
  |---|---|
  | `session-handles` | DONE 2026-09-03 -- per-agent, in the drawer, with an agreement test |
  | `env-bridge` | ALREADY DONE -- service-computed `spawnClaim`, displayed in three places |
  | `bridge-current` | ANSWERED 2026-09-04 BY A DIFFERENT ROW -- the check is unchanged; the QUESTION moved to `codeCurrency`, below |
  | `context-window` | REMAINING -- neither computed service-side nor in the dashboard |

  **THE `bridge-current` DECISION WAS TAKEN 2026-09-04, and it is the second option above: re-point
  the QUESTION at the host tier's build, without re-pointing the CHECK.** Folding a second subject
  into one verdict is the gate-granularity defect that cost this project six instances in two days --
  a verdict coarser than the things it judges cannot say which of them is wrong -- so `bridge-current`
  is untouched and still says exactly what it said, and the new question got its own row.

  **What was missing was never the comparison, it was that a HUMAN had to make it.** aify-env already
  computed a content hash of its own source at boot (`lib/build-identity.mjs`), and `aify-env
  --version` computed the same thing off disk, and the module states the rule in its own words:
  *equal means current, different means restart*. Somebody had to run a command and compare eight hex
  characters by eye. Now the daemon reports both and three readers do the comparing:

  | reader | what it shows |
  |---|---|
  | `aify-env doctor` | a `code-current` row, PROVEN on a real daemon in both directions |
  | `/health` | `build` (loaded) beside `codeOnDisk` (on disk) |
  | the environment card | a badge when they differ, from a service-computed `codeCurrency` |

  **BOTH IDENTITIES TRAVEL, never a boolean**, because the remedy is a restart and restarting an
  environment tier REAPS ITS MANAGED WORKERS. Advice with that price attached has to be arguable, and
  an operator who doubts the verdict needs the two numbers to check it with.

  **`unknown` IS THE STATE THAT MATTERS AND IT DRAWS NOTHING.** An advertiser too old to report the
  pair is no evidence either way -- the case every host is in mid-upgrade, which is exactly when this
  is read. A badge then would fire fleet-wide and be ignored; an all-clear would be the false green
  this repo shipped twice. The absence of a badge is deliberately NOT a claim that a host is current.

  **The defect this found, which no test asked for.** `sourceFiles` swallows an unreadable directory
  on purpose, so a broken tree does not throw -- it yields `[]`, and hashing nothing returns the
  sha256 of the empty string: a well-formed build id that differs from every real one. A host whose
  package went briefly unreadable would have advertised `restart me`, and acting on that false alarm
  costs a working fleet. The try/catch guarding it could never have fired. Zero files is now an
  absence, and both halves read it as `cannot tell`.

  **Operator-owned before any of this is visible:** `scripts/stamp.sh` + a container rebuild for the
  service field, and an aify-env restart before a running daemon advertises the pair at all. Until
  then every host reads `unknown`, correctly.

  **`context-window` IS NOT SURFACEABLE EITHER, measured 2026-09-03 -- so B4 is CLOSED as far as it
  can honestly go.** The check reads the runtime's own footer (`820.3k/900k`). Searched every
  terminal in the live database: **0 of 20 with stored output carry that pair.** Three live
  snapshots parsed with the doctor's own `parseContextUsage` returned NOT READABLE. Controls both
  ways -- the same regex finds the pair in the footer the doctor's header documents, and rejects a
  claude-code status line -- so the zero is an answer, not a broken instrument.

  The reason: that footer is a HERMES shape. All five live terminals are `claude-code`, whose footer
  carries no such pair, and the check is not runtime-scoped -- it filters on `consoleAvailable &&
  sessionMode === "managed"` and tries them all. 17 hermes agents are registered; none has a live
  console.

  **AND THE CLI IS EQUALLY BLIND, which is the point.** `aify-comms doctor` on this host right now:

  | check | CLI verdict |
  |---|---|
  | `env-bridge` | `ok` -- 1 online, 1 registered but cannot host a spawn |
  | `session-handles` | `shared` -- 3 sessions, 8 agents |
  | `bridge-current` | `unknown-all` -- no live bridge reports a build |
  | `context-window` | `unknown-all` -- "none of 20 console(s) could be read" |

  Two independent instruments agreeing on all four, including my own 0-of-20. So the two `unknown-all`
  checks are NOT dashboard gaps -- they are blind checks, and surfacing them would put a permanent
  "unknown" on screen. **Nothing is lost by not building them, and something would be lost by
  building them: a panel that looks like an answer.**

  **B4's real shape, against the plan's "four checks are answerable":** two are, and both are now in
  the dashboard. Two are not, for different reasons -- `bridgeBuild` stopped being sent when the
  heartbeat moved to aify-env, and the context footer only exists for a runtime with no live console
  here. Reopen either when its data source comes back, and the pattern to use is `env-bridge`'s:
  compute in the service, read in the dashboard.
- **B5. Browse an agent and its processes** (09-02). *"i cannot still check the processes themself?
  (like browse agent or something)"* **FIRST SLICE DONE 2026-09-03: the PROCESSES panel.**

  Measured before building: a drawer already existed and answered everything ABOUT an agent --
  runtime, mode, environment, workspace, session, machine, last seen -- and nothing about what is
  running for it. A pid was reachable only by reading the database by hand.

  `agent-processes.mjs` fills a panel in that drawer from `/terminals?agentId=<id>&status=all`:
  terminal id, status, PID, size, last update.

  Four decisions, each with a test that fails without it:
  - **`status=all`, not `live`** -- a row reading `stopped` while still holding a pid IS the orphan
    the operator went looking for (aify-env owned a live PTY for `project-e-manager` pid 155844 while every
    recent session read `stopped`). Filtering to live hides the case the panel exists for.
  - **The PID gets a column**, because `/terminals`'s own docstring says it is the field aify-env's
    listing shares -- it is what lets a person match a row here against something alive on the host.
  - **A zero SIZE is flagged with why**: cols is 0 until a resize control completes, so that console
    is rendered at an inferred width and re-wraps every line. This is the one place a person can see
    which terminals are exposed to B3.
  - **Fetched when the drawer opens, never polled.** The refresh is already nine endpoints; a tenth
    paid every tick to fill a panel nobody opened is the trade this avoids.

  A failed read says so rather than rendering "no processes" -- claiming an operator has no terminals
  when the read failed is worse than admitting the panel is broken.

  **A MUTATION FOUND A GAP IN MY OWN GUARD.** The call-site test asserted the container exists;
  deleting `loadAgentProcesses(...)` from the drawer left it and all 36 tests green -- a slot nothing
  fills, which is the disconnected-call-site defect one layer along. Closed by driving the REAL `api`
  with `fetch` stubbed, so the assertion covers container, URL, response and render without a live
  GET against the operator's own service. Five mutations now each redden their own test.

  **SECOND SLICE DONE: RECENT RUNS.** `agent-runs.mjs` filters `state.runs` -- already polled, so no
  fetch at all, unlike terminals which nothing had loaded. Status, subject, requested-age, newest
  first, sorted HERE because `state.runs` is ordered for the runs PAGE and five rows out of a
  differently-ordered page are an arbitrary five.

  Three decisions with tests behind them. **The window is partial and the panel says so**: a limit=80
  page reached back only to 26 August, so an agent whose last run fell off it renders as an agent
  with no runs -- and "no work ever reached this agent" versus "none in the loaded page" are opposite
  answers, the same distinction `run-inspector.mjs` already makes. **It says what it shows out of
  what** ("Showing 3 of 7 loaded"), because a bare count is a count of the panel, not of the agent.
  And **a reply owed on a SETTLED run is flagged** while one on an open run is not: pending on a
  running run means "not yet", pending on a completed one means somebody is waiting, and it is
  invisible in a status column reading `completed`.

  **A mutation found a weak fixture, not a weak guard.** "A blank agent id matches nothing" passed
  with the guard deleted, because my fixture used a run with a real target -- which the filter
  excludes anyway. Measured: without the guard, a blank id paired with a run whose OWN target is
  blank returns a row, since `"" === ""` matches. The guard was load-bearing and the test was not
  reaching it. Five mutations now each redden their own test.

  **THIRD SLICE: WHY A TERMINAL ENDED.** The panel said only "stopped" -- the status a terminal
  reaches whether it was reaped, refused, superseded or simply finished. Measured before building: of
  40 live rows, 36 had ended and **33 of those carried a reason** (an `error` string, an `exitCode`,
  or a signal) that nothing displayed. Now shown against the status it qualifies. The error TEXT wins
  over the numbers when both are present, because it is the half a person can act on; `exit 0` is
  treated as a reason despite being falsy, since a clean exit and an unrecorded one are different
  facts; and an ended row with no reason says so rather than rendering blank.

  **A RATCHET REFUSED THE FIRST DESIGN, AND WAS RIGHT.** The reason was a `colspan` row, which needed
  a CSS rule to stop it reading as a separate terminal with four empty columns --
  `no-unwatched-oversized-file` refused the eight lines, because `styles.css` is already past the
  1000-line limit and its ceiling may only go down. The refusal produced a better answer: the reason
  moved into the status cell, `subtle` is already styled, and it costs no CSS at all.

  **And one test went vacuous in the process, caught rather than shipped.** It asserted a live row
  carried no `agent-process-reason` class -- and when the colspan row went away that class stopped
  existing anywhere, so the assertion passed by describing nothing. It now uses a fixture with a
  stale `error` string, the input that would actually leak a reason onto a live row.

  **FOURTH SLICE: THE CONSOLE, REACHED FROM THE ROW THAT NAMES THE TERMINAL.** Each row with a
  session carries an Open button -- and it REUSES the drawer's existing `data-agent-open-sessions`
  handler rather than adding a second one. That attribute already means "select this session and show
  the Sessions page", the delegated dispatcher already serves it, and `state.selectedSessionTab`
  defaults to `console`. So this cost no new wiring, no click-dispatch edit and no extraction
  declaration: one implementation of the jump with two callers, instead of two that agree until one
  is edited. A terminal with no session gets no button rather than a dead one.

  **B5 IS DONE** for what was asked: terminals, pids, why a dead one died, recent runs, and a way
  into the console. Three mutations on this slice, each reddening its own test.

  **TWO OF MY OWN TEST REGEXES WERE WRONG, and the failures were mine rather than the code's.** One
  asserted a hostile session id was safe by looking for the absence of `onmouseover=` -- but `esc`
  turns `"` into `&quot;`, so the words survive as inert text and the assertion failed against
  CORRECT code; it now checks that the quote was escaped. The other counted `<th[^>]*>`, which also
  matches `<thead>`, and reported "6 cells under 7 headers" for a table that balances. Both were
  checked against the code before changing anything -- the same "measurement tools lie quietly" rule,
  applied to my own assertions.

  **AND A NAMED FLAKE, previously unnamed.** aify-env's `doctor-live.test.js` --
  "against a live environment, owned processes are reported as PASSED rather than unanswered" --
  fails roughly one run in three under the full 1,075-test suite and passes every time alone. It is
  properly isolated (`--port 0`, a sealed `AIFY_ENV_PROCESS_RECORD` in a temp dir, its own registry),
  so it does NOT touch the operator's daemon; that was checked by reading it, because a test that
  starts an aify-env is the shape that reaped five agents once. The candidate cause was its 20s
  daemon-start budget on a loaded host -- NOT diagnosed, just the first thing to look at.

  **THAT CANDIDATE IS DISPROVED, 2026-09-04.** Instrumented and measured across thirteen daemon
  starts: **111-306ms alone, 157-413ms under the full suite, slowest observed anywhere 1002ms.**
  Twenty times inside the budget at its worst, in the condition the hypothesis blamed. The start
  budget is not the constraint and this flake remains undiagnosed -- the next person should start
  somewhere else, and the obvious somewhere-else is the doctor's own 1000ms `AIFY_PROBE_TIMEOUT_MS`,
  which is twenty times tighter than the budget that was suspected.

  **AND THE HUNT FOUND A DIFFERENT FLAKE, with a worse defect under it.** Six full-suite runs to
  reproduce the one above instead reddened `dashboard.test.js` -- "a frame that throws does not kill
  the loop". Two findings, fixed at aify-env `773c13d`:

  - **The budget was below its own cost.** The assertion needs THREE timer firings (the second frame
    is swallowed by design, so frames = ticks - 1) against a 60ms sleep and Windows' ~15ms timer
    floor. Eleven runs: 4-5 ticks idle, 4-5 under load, one at 2. It waits for the CONDITION now.
  - **The test could never have failed for its stated reason.** It threw from the FETCH, and `knock`
    catches a failed fetch BY DESIGN and paints an "unreachable" panel -- so `draw()` always
    resolved and the `.catch` under test never ran. Mutating the loop to die on a rejected frame
    left it GREEN. It throws from `write` now, and that mutation reddens it.
- **B6. A login prompt instead of a URL parameter.** DONE 2026-09-02, deployed and verified.

---

## C. Other operator asks

- **C1. Triage every tool: are they reasonable, do they have good descriptions** (08-30). Partly done
  -- Row 3 fixed several descriptions -- but no pass over the whole surface.

  **THE INSTRUMENT NOW EXISTS**, built for C6: `mcp/stdio/tests/tool-surface-size.mjs` reports every
  registered tool with its description and schema cost. 37 tools, 17,222 characters. That turns "a
  pass over the whole surface" from a reading exercise into a ranked list, and the ratchet beside it
  means anything the pass saves is kept rather than left as room to regrow into.

  **FIRST TRIAGE PASS, 2026-09-03: `comms_compact` 1,332 -> 1,006 characters (-24%).** Same test as
  C6 -- does the sentence change what the CALLER does. Out went a sentence restating the tool's own
  name; both `mode="..."` sentences, which said what the `mode` FIELD already says (a caller filling
  a parameter reads the field, so that was one meaning in two places); and four field descriptions
  each ending "Defaults to the source session X", now stated once. What stayed is exactly what four
  existing contracts pin -- `/DESTRUCTIVE/`, `/DESTRUCTIVE TO CONTEXT/`, `/record open decisions
  somewhere durable FIRST/` and `/durable|write/` -- which is a useful check on the rule: the
  sentences that change a caller's action are the ones reviewers had already insisted on.

  **THE PASS IS DONE, AND THE ANSWER TO C1's QUESTION IS: mostly yes.** The surface went
  16,818 -> 16,687 after `comms_compact`'s 1,332 -> 1,006, plus `comms_register` (a first sentence
  that was the tool's own name, subsumed by the next one) and `comms_dispatch` (a clause restating
  comms_send's OWN delivery behaviour). Together with C6's `comms_send` cut of 844, that is 1,301
  characters off what every agent re-reads every turn -- and the ratchet keeps it. (Those two totals
  are from the blind instrument and were 535 characters low; the SAVINGS are unaffected, since every
  tool they touched was one the parser could see.)

  **The rest is load-bearing, and three separate checks say so rather than one opinion.**
  1. `comms_dispatch`'s biggest candidate -- ~330 characters restating comms_send's reply contract
     after saying "Same reply contract as comms_send" -- is a REVIEWER ITEM (`fa1c5f1e`, "O2:
     comms_dispatch description now carries the same-turn comms_send(inReplyTo) reply contract").
     Deliberate duplication, not accidental, so it stays: reversing it quietly is the C7 mistake.
  2. Everything cut from `comms_compact` was outside what its four text contracts pin, and everything
     those contracts pin was what my own "does it change the caller's action" test kept. Two
     independent judgements agreeing.
  3. **No dead parameters.** `launchMode`, `appServerUrl` and `managedBy` all looked like fields
     nothing reads -- the shape that costs every agent every turn while inviting them to pass it.
     Measured: 12, 20 and 7 product files respectively, against a control of 119 for `sessionMode`.
     The suspicion was wrong, and checking it is the only reason that is known.

  **One finding worth keeping, and one number withheld.** `comms_agents`, `comms_envs` and
  `comms_usage` carry no `.describe()` text because they take NO PARAMETERS -- correct, not a gap,
  and worth writing down so the next reader does not re-open it. A quick scan for tools whose fields
  lack `.describe()` reported seven; a CONTROL on one of them (`comms_send`'s `type`) showed it is
  described, across three lines with commas inside a `z.enum([...])` that the scan's regex stopped
  at. The number is a parser artifact and is not recorded here. A real count needs the span-aware
  parser `tool-surface-size.mjs` already has, pointed at fields rather than at whole registrations.
- **C2. Security work developed AND tested** (08-30). Round 7 closed and today's auth defects fixed.
  Residual: C4 and D7.
- **C3. SoC review of aify-env and aify-wrapper** (08-30), so a project unrelated to aify-comms can
  reuse them. **MEASURED AND ONE DEFECT FIXED, 2026-09-03** (aify-wrapper `c25a4b3`, pin
  `mcp/stdio/package.json`).

  **aify-env is clean.** 8 code mentions of `aify-comms` inside `lib/plugins/`, ZERO outside it. The
  21 product files elsewhere that name it are ALL comments -- a distinction worth making, because the
  raw file count reads like a wholesale violation and is not one. Positive-controlled: the same scan
  finds the 8 inside the seam, so the zero is an answer rather than a broken instrument.

  **aify-wrapper's identity axis is clean too.** The templates carry ZERO non-comment mentions, and
  the channel is DERIVED -- `server:@@SERVICE_NAME@@-channel` -- so it cannot disagree with the
  service it belongs to. The operator's "the wrapper's channel model must be N-service rather than
  aify-comms-only" was already satisfied.

  **The LOCATION axis was not.** `NATIVE_BASE="$HOME/.aify-comms"` was set before the arguments were
  parsed, so `--service my-service` with no `--native-base` rendered a launcher whose every NAME
  followed my-service and whose bridge directory, host repo and codex log root pointed at
  AIFY-COMMS' dotfolder. Silently, and only in the paths. `a-launcher-can-serve-another-service.test.js`
  EXCUSED exactly that, filtering `.aify-comms` paths out of its "no executable line names
  aify-comms" assertion -- the defect written down as a rule. Fixed by deriving
  `$HOME/.$SERVICE_NAME` after the name is validated; `--native-base` still wins outright, and the
  default render is byte-identical because SERVICE_NAME defaults to aify-comms.

  **Still open under C3:** nothing has been measured about aify-env's or aify-wrapper's HTTP contract
  shape for a second consumer -- this pass covered naming and paths only. aify-dashboard and
  aify-project-graph will be the real test of it.
- **C4. The install-time key** (09-01, restated 09-02). *"when installing first time agent should ask
  for it. if installing aify-comms + aify-env + aify-wrapper (full local install) then ofc all these
  can have one ask and use same key."* ~~The installer now CARRIES a key it finds; it does not yet ASK
  for one.~~ **ALREADY DONE -- this entry was stale, corrected 2026-09-03 by reading the code rather
  than the note.**

  `scripts/api-key.sh --ask` exists and `install.sh:2707` calls it on every install that is not
  `--with-api-key`. It resolves shell then `.env`, and only when both are empty does it prompt --
  reading from `/dev/tty` rather than stdin, with echo off, restored on every exit path including an
  interrupt, and persisting to `.env` so the next command does not ask again.

  **BOTH BEHAVIOURS VERIFIED, not just read.** On this host `--ask` with stdin closed returns the
  existing key and never prompts. On a keyless host with no terminal it is silent, writes nothing and
  exits 0 -- "no terminal means no ask", which is what keeps an unattended install honest.

  **And one ask already serves all three components**, which was the other half of the request:
  `install.sh:2711` pipes the resolved key to `scripts/credential-carrier.sh`, which puts it in
  aify-env's credential store and returns the `CREDENTIAL_REF` written into the registry; the wrapper
  reads it through `keyEnv`. Nothing further to build.

  **FOUND WHILE VERIFYING, and it is the operator's call: THE LIVE API KEY IS 6 CHARACTERS.**
  `MIN_KEY_LENGTH` in the same script is 32, and `key_is_weak` warns below it -- "it reads as
  protection while being guessable". Cross-checked two ways: the resolver returns 6 characters, and
  the credential-store file is 7 bytes. Not touched, because rotating it 401s every installed bridge
  until each is reinstalled, and `--with-api-key` deliberately REUSES an existing key rather than
  rotating for exactly that reason. Worth a deliberate rotation the next time the fleet is being
  reinstalled anyway.
- **C5. Terminal write path. THE READERS ARE DONE AND PROVEN; the lazy WRITE is what is left.**
  Measured 2026-09-04 rather than remembered -- I had this filed as "not started" and half of it had
  already shipped.

  **DONE:** both status-path readers take the LIVE SCREEN first and fall back to the stored tail --
  `liveness.py`'s `_terminal_awaiting_input_hint` and `status_inputs.py`'s `terminal_input_hint`.
  Each skips a pyte reconstruction of up to 64 KB per status refresh, not merely a SELECT. The
  fallback stays because the live screen is a process global and is empty for any terminal this
  process has not seen since it started -- which is exactly what the tail is for, and dropping it
  would make status WRONG for a window after each restart rather than merely slower. Proven by
  `test_status_reads_the_live_screen_not_the_stored_tail.py`, 8 tests, whose own controls refuse to
  pass via the tail.

  `claim_block_reason.py` stays on the raw log and is not a third reader to move: it compares marker
  POSITIONS in the stream, and a rendered screen loses that ordering.

  **LEFT: the write.** `_append_terminal_output` is a read-modify-write of the WHOLE tail --
  `current + chunk`, trimmed to 64 KB at a line boundary, UPDATEd. The write queue already coalesces
  (4 ms idle, 24 ms ceiling, 16 KB batches), so the remaining cost is re-writing up to 64 KB per
  flush for a busy agent. Lazy means flushing the DB copy on a slower cadence than the stream, since
  it is a restart fallback and not a live read any more -- which is exactly what the operator meant
  by *"just as rolling memory of what was on screen. but we depend on it less thx to lazy right."*

  **MEASURED 2026-09-04, and the number is large enough to act on.** Wall-clock A/B is unmeasurable
  on this host -- the same code timed 44-47 ms then 22-25 ms minutes apart, with the live fleet as the
  load -- so this counts DB writes and bytes instead, which are deterministic and load-proof.

  | a mid-turn claude agent, spinner repainting 10x/s | per agent |
  |---|---|
  | actual output produced | 440 chars/s |
  | characters WRITTEN to `terminal_sessions.output` | **640 KB/s** |
  | write amplification | **1490x** |
  | the same output flushed once a second instead | 64 KB/s, a 90% reduction |

  The tail sits at its 64 KB cap for any agent that has been running a while, so every flush rewrites
  the whole thing. That is the steady state, not a corner.

  **THE 10-FLUSHES-A-SECOND ASSUMPTION WAS CHECKED RATHER THAN ASSERTED**, because the whole figure
  turns on it: `enqueue` cancels and reschedules a 4 ms idle flush per chunk, so a chunk every 100 ms
  flushes on its own. The queue's coalescing catches BURSTS; it does nothing for a steady drip, which
  is exactly what a spinner is.

  The measurement drives `_append_terminal_output` with a counting db and never the queue, because
  `_write_terminal_output` calls `get_db()` -- the operator's real database -- and driving it would
  write into a live fleet's tables to answer a question about arithmetic.

  **WHAT MAKES IT SAFE TO SLOW DOWN** is the half already done: nothing READS the stored tail on the
  status path any more. It is a restart fallback, so a DB copy that lags the stream by a second costs
  at most a second of scrollback if the service is killed abruptly -- which is what the operator meant
  by *"just as rolling memory of what was on screen. but we depend on it less thx to lazy right."*

  **BUILT 2026-09-04. Measured 1023.5x -> 5.1x on the same fixture**, which is the test's compressed
  timeline; in production the bound is one tail write per second per terminal, so the 640 KB/s figure
  above becomes roughly 64 KB/s. `service/api_core/terminal_tail_buffer.py` holds the tail and the
  append writes it when the interval has elapsed, when the terminal ENDS, or on its first write.

  **THE SEAM, AND MY FIRST NOTE ON IT WAS WRONG.** I wrote "only the `output` column may lag". Reading
  the dashboard proved that dangerous: `xterm-mount.mjs` seeds `lastSeq` from the row's `outputSeq`
  and `realtime-socket.mjs` drops any live frame with `seq <= lastSeq`, so an eagerly-written seq
  beside a lagging output tells the client it already holds content it has never seen and the frames
  filling the gap are dropped -- which IS the scrambled console of B3. `output` and `output_seq` lag
  TOGETHER; `status`, `updated_at` and `stopped_at` never lag.

  **NO CONSOLE GAP, checked rather than assumed.** A quiet terminal's last fragment sits unflushed for
  up to a second, and that would matter if the console seeded from this column -- it does not.
  `GET /terminals/{id}` renders the LIVE SCREEN first and replays the stored log only as a fallback.

  **D13's CONTROL STARTED PASSING, and its docstring pre-registered exactly that**: "if this ever
  starts passing, the read-modify-write has been made safe some other way and the lock above may be
  reconsidered." Re-derived rather than assumed: it passes because the critical section stopped
  yielding -- the old read was `await self._row(db)`, and the tail now comes from the shared buffer
  with NO await between the read and the write, verified by walking the AST. So the interleaving is
  impossible by construction. The lock stays anyway (SQLite has one writer, and atomicity by code
  SHAPE is one edit from gone), and the control is re-targeted at that shape rather than deleted.

  **AND I SHIPPED A FALSE GREEN FOR TEN MINUTES.** The amplification tripwire counted `params[0]` as
  the tail; my UPDATE reorders the columns, so it was counting a 20-character timestamp and passed
  whatever the code did -- a mutation that should have reddened it did not. The accounting now finds
  the `output` column by POSITION in the SET clause, and the mutation reddens.
- **C6. `comms_send` unslop. DONE 2026-09-03**, and the surface it lives on is now gated.

  `COMMS_SEND_TOOL_DESCRIPTION` went 2,638 -> 1,794 characters, a 32% cut, with the reply contract
  intact. The test applied to each sentence was whether it changes what the CALLER does. What went:
  the resident-vs-environment-managed trigger mechanics (true, and the caller does not choose the
  delivery path); the `managed_reply_capture_fallback` safety net, at 294 characters the longest
  sentence in the description, which named a config flag the agent cannot read and then said not to
  rely on the behaviour; deliverability stated THREE times; and the two busy branches and two
  queueIfBusy clauses, each one fact split in half. "Do not send a courtesy acknowledgement" became
  "leave it unanswered" -- a prohibition makes the banned behaviour more available, not less.

  **AND THE WHOLE SURFACE IS MEASURED NOW, which it never was.** `tests/tool-surface-size.mjs` parses
  every `server.tool()` registration -- descriptions AND every `.describe()` on the schema, because on
  several tools the schema half is the larger one -- and reports **37 tools, 17,222 characters, ~4,306
  tokens**, re-read by every agent on every turn.

  **THAT FIGURE IS THE THIRD READING, and the first two were both from a blind instrument.** 30 tools
  / 14,491 chars, then 34 / 16,818, now 37 / 17,222 -- each correction found MORE surface, never
  less, because the failure always hides tools rather than inventing them.

  **THE ARITHMETIC, because two of those numbers are easy to conflate and I did it once.** 16,818 was
  the 34-tool reading BEFORE the C1 triage cut; after it the same 34 tools measured **16,687**. So the
  step to 37 is 16,687 + 535 (the three recovered channel tools: delete 423, read 94, list 18) =
  17,222 exactly. Checked against the ceilings the gate actually holds, before and after:
  **ZERO of the 34 existing tools changed value.** That confirms what `templateEnd`'s comment claims
  -- parsing the interpolation holes preserved every existing measurement rather than quietly moving
  every ceiling -- and it is enforced rather than asserted, because a changed value would have
  reddened the ratchet. The scanner skipped string literals but not COMMENTS, so a comment containing a
  double quote opened a phantom string and swallowed the rest of a registration. Found by adding such
  a comment while tightening `comms_compact`, which made that tool vanish from the measurement
  entirely. Fixing it revealed **four tools the scan had never seen** -- `comms_register` (990),
  `comms_channel_send` (878), `comms_search` (580), `comms_dashboard` (173) -- **2,621 characters that
  were completely ungoverned while the "every tool HAS a ceiling" test passed.** An unguarded
  population reports green exactly like a guarded one, and this time the unguarded population was
  invisible to the guard itself.

  The gate's own positive control is what caught it: "only 29 tools found; the parser is not reaching
  them", plus the stale-ceiling check naming the tool that had disappeared. Mutation: making the
  scanner comment-blind again reddens both. `tool-surface-ratchet.test.js` holds each tool at
  its measured size, may only go DOWN, fails on a tool with NO ceiling, and fails on a ceiling left
  slack above its tool so the ratchet cannot quietly become a cap. Four mutations, each reddening
  exactly its own test; a fifth broke the parser and correctly reddened the positive control.

  **AND IT WAS STILL BLIND, found the same day by the check that should have been there first: does
  the parser return a tool for EVERY `server.tool(` written in the tree.** 37 were written; 34 were
  measured. All three losses were one construct in `channel-tools.mjs` -- a `.replace()` whose regex
  pattern is three backticks. The scanner had no notion of a regex literal, so those backticks read
  as template literals, the third opened one that ran two lines on, and it ate the closing paren of
  the `.replace(`. The enclosing registration never closed, the loop `break`ed, and
  `comms_channel_read`, `comms_channel_list` and `comms_channel_delete` went at once -- 535
  characters ungoverned, with "every tool HAS a ceiling" green, because a ceiling is only ever
  demanded of a tool the parser can see. **This file's own header had PREDICTED the shape** ("a regex
  literal containing a quote would still confuse it") and called it hypothetical; the live one was
  backticks.

  **Fixing that lost a fourth tool, which is the part worth recording.** `dashboard-tool.mjs` builds
  HTML from templates nested in other templates' `${...}` holes, and a backtick-to-backtick scan gets
  that wrong -- but it had been wrong in two places that CANCELLED, so the file balanced by luck.
  Correcting the regex handling changed which misreadings cancelled and `comms_dashboard` vanished.
  Template holes are now parsed as code, so nothing depends on the luck.

  **THE REAL REPAIR IS THE CONTROL, not the three parser fixes.** `THE PARSER MEASURES EVERY
  REGISTRATION THAT IS WRITTEN` compares a text count of `server.tool(` against the parse. The two
  instruments fail differently, so disagreement is evidence; every other test in that file is scoped
  to the tools the parser RETURNED, which is exactly why all of them stayed green through two rounds
  of this. Plus `the-tool-surface-parser-reads-javascript.test.js`, which hands the parser each hard
  case directly rather than waiting for the tree to contain one.

  **That test file was green on its first run and proved nothing**, which the mutations caught: the
  hard constructs sat BETWEEN two registrations, where no span walk ever reaches them. Moved inside a
  handler body -- where the live defect was -- four of five mutations bite. The fifth, forcing every
  slash to open a regex, loses no registration on any body tried: both readings skip the same
  characters, so over-eager detection is harmless and `regexEnd`'s refusal to cross a newline bounds
  it. That test was DELETED rather than kept as a green decoration, and the file says why.

  **A gate caught a cut that went too far**, which is the system working:
  `test_the_reply_flag_text_matches_the_contract` requires every agent-facing mention to NAME the
  types it does not exempt, and shortening "enrols `request`, `review` and `error` by type" to
  "enrols by type" broke it. Restored, at +32 characters.

  **THAT FOLLOW-UP WAS WRONG, corrected 2026-09-03 by reading the test instead of assuming.** I
  recorded that the SSE transport's own `comms_send` docstring was "a second copy of one contract
  with nothing making the two agree". It is a second copy, and it IS gated:
  `test_the_reply_flag_text_matches_the_contract.py` lists four agent-facing places -- both skill
  mirrors, `mcp/stdio/send-tools.mjs` AND `service/sse/send_tools.py` -- and derives the bound type
  set from the SQL in `_contract_list_query` rather than hardcoding it. That is exactly the test that
  caught the cut above. No new test: a second test of the same property is cost without coverage.
- **C7. Hook source: repo rather than the installed copy. CLOSED 2026-09-04 AS DECIDED
  AGAINST** -- `e8856126` STANDS and this reversal will not be made. The item existed because a
  09-01 note recorded the reversal as decided while giving no reason, and the commit it reverses
  argues the opposite case. Asked with a recommendation; the operator took it. The installed copy
  is what the fleet actually runs, so sourcing hooks from the repo would let a checkout's state
  reach processes that never opted into it -- the same silent-deploy shape this repo has been
  bitten by from the other direction. Left below as the record of a decision, not a task.
  **NOT EXECUTED -- the decision is recorded, the REASON is not, and the two point opposite ways.**

  What the launcher does today: `claude-aify` writes a temporary `--settings` file wiring
  `SessionStart` and `UserPromptSubmit` to `node "${AIFY_BRIDGE_DIR_FWD}/claude-session-hook.js"`,
  i.e. the installed native copy. `e8856126` put it there deliberately, and its argument is on the
  record: one launcher had TWO deploy models, with the hook silently opting out of the load-speed and
  "security fixes flow on reinstall" properties the native copy exists to provide.

  **Measured 2026-09-03, and it does not support the reversal.** The installed hook is byte-identical
  to the repo's (3,320 bytes both sides) and `mcp/stdio/claude-session-hook.js` has not changed since
  2026-07-18. So there is no live drift, no stale hook running, and nothing in the current state that
  the reversal would fix.

  That leaves one plausible reason and it is a guess: a hook edited in the checkout takes effect
  without re-running `install.sh`, which is developer iteration speed traded against the reinstall
  property. **Say which it is and this is a ten-minute change.** Reversing a deliberate fix on an
  inferred motive is how a correct thing gets undone quietly, and the counter-argument here is
  already written down in the commit being reversed.

---

## D. Found while working, still open

- **D0. DONE 2026-09-03. `comms_envs` reported `status`, which is not whether a bridge is live.**
  The same defect the doctor had, in the tool AGENTS read: measured 2026-09-02, `comms_envs` said
  `windows:HostA-PC:default [online]` while `/spawn` returned 409 in the same minute, and
  project-s-manager -- correctly trusting the tool -- reported the fleet ready and was refused six times.
  **What was built.** The claim predicates left `doctor-predicates.js` for `spawn-claimer.mjs`, a
  pure leaf, because an MCP tool group importing the doctor to answer a question that is not the
  doctor's would drag its filesystem and home reads into every agent's bridge. Both tools now ask
  it, in the service's own order: advertised first, then claimable. The listing's BRACKET is the
  claim answer (`can spawn` / `CANNOT SPAWN: no bridge since 26h ago` / `spawn UNPROVEN`), and
  `advertised:` moved to the second line, named as what it is. `comms_spawn` auto-selection prefers a
  proven claimer and falls back to an unproven row rather than refusing -- the host cannot read
  `bridge_instances`, so refusing there would refuse environments that work.
  **PROVEN BY MUTATION:** answering from `status` again reddens five tests. And the work found a
  live defect of its own -- `envs.map(summarizeEnvironment)` passes the ARRAY INDEX as the clock, so
  every row aged against `now = 0` and read as a corrupt timestamp. Caught by the first test that
  asserted the rendered bracket, which is the argument for asserting rendered output.
  **The DASHBOARD had the same defect and is fixed in the same change** -- it is the tool the
  OPERATOR spawns from, so leaving it would have fixed the agents' instrument and not theirs. It
  preselected a host by `status`, offered "Spawn here…" on hosts where nothing could claim, and
  counted "Online bridges" as if that answered the question. The service now DERIVES the answer once
  (`spawnClaim` on every environment row, judged by `SPAWN_CLAIMER_FRESH_SECONDS` rather than the
  operator's advertisement window) and the page READS it -- so there is no fourth copy of the rule.
  `spawnClaim` lives in `status.js` beside `resolveStatus`, the canonical resolver, and both the
  environments page and the agent-edit form import it. It FAILS OPEN on an absent stamp, because the
  service settles that against `bridge_instances` and a page cannot. Mutation-proved on both halves:
  answering from `status` again reddens five bridge tests and five dashboard tests.
  **The skill got SMALLER**: it no longer has to warn a reader to distrust the tool, so its ceiling
  came down 17 characters and the debug reference's by 8.
  The service's 409 was rewritten too. It ended "moving the claim into aify-env is open work, not a
  setting" -- true the day it was written and false the next, once aify-env's plugin shipped a claim
  loop. It now names the missing capability and the remedy and says nothing about the roadmap, with
  a test asserting the phrase "open work" is absent.
- **D10. A skipped doctor check reports `ok: true`. FIXED 2026-09-03.**

  The HUMAN report was always honest -- `markFor` answers "–" before it looks at `ok`. The defect
  lived entirely in `--json`, which is the surface an INSTALLING AGENT parses: it keys on `.ok`, saw
  `true`, and could not tell "this passed" from "this never ran".

  **Derived from `code`, because there are TWO producers.** The `skip()` helper is one; predicate
  modules are the other -- `bridgeCurrentVerdict` returns `code: "skipped"` through `add()` and never
  touches `skip()`. A fix applied to the helper alone would have left the predicate path still
  claiming a pass, which is the half nobody would have noticed.

  **`--strict` is deliberately unchanged.** On Windows `bridge-running` and `agent-identity` ALWAYS
  skip, so making a skip fail would turn every ordinary Windows run red -- a worse lie than the one
  being fixed, dressed up as strictness. `ok` still means "nothing FAILED"; `passed`, `failed` and
  `skipped` are counted separately so "nothing failed" cannot be read as "everything was checked".

  Shipped as `doctor-report.mjs` rather than inline, because importing `doctor.js` RUNS the doctor --
  the same split `service-check.mjs` already makes. Live: 15 checks now report 7 passed / 6 failed /
  2 skipped, and the summary says "2 skipped, so NOT verified here" instead of a bare pass count.

  **A mutation found a hole in my own test.** "Skips do not fail the run" stayed green when the
  exclusion was deleted, because the fixture carried `ok: true` and never reached the deleted clause.
  Closed with a fixture in the shape `buildReport` itself emits. Four mutations now each redden their
  own test.

  **This makes D11 more visible rather than less.** Checks that skip because the API key could not be
  resolved now read as NOT VERIFIED instead of passing, which is the honest state and the one that
  should prompt the D11 fix.
- **D11. The doctor finds the API key only from the repo checkout. FIXED 2026-09-03.**

  **Reproduced first, with the INSTALLED doctor from the home directory.** It lives under
  `~/.aify-comms`, whose parent is not a git checkout, so `findRepo()` returns null, there is no
  `.env` to read, and EIGHT checks lost their answer against a service that was up and rejecting
  them: `env-bridge`, `bridge-current`, `context-window`, `session-handles`, `env-processes`,
  `managed-orphans`, `gateway-orphans`, `api-exposure`.

  **The fix is a third source, LAST in precedence so it is purely additive:** shell, then the
  checkout's `.env`, then aify-env's credential store -- `~/.aify/services.json` names this service's
  `credentialRef` and `~/.aify/credentials/<ref>` holds the key. Where a checkout exists the
  resolution is byte-for-byte what it was.

  **Verified on the real host, not only against fakes.** With no repo and no shell key the resolver
  returns the store's key, and it is the SAME VALUE as the one in `.env` -- so the fallback
  authenticates identically rather than merely producing something. That equality is the control:
  without it the test proves a key was found, not that it works.

  **A path-shaped `credentialRef` is refused rather than opened**, reusing `credentialRefProblem` --
  already this repo's cached copy of aify-env's read-time grammar. The registry is a shared file
  other installers write, so a ref carrying `../` is not hypothetical, and this code opens whatever
  it is handed.

  **Second cached decision on that seam, so it gets the same agreement test.** aify-comms cannot
  import `credential-store.mjs`, so the directory name is written once here and proven against
  aify-env's own constant. It matters because a wrong directory fails EXACTLY like an absent key: the
  resolver reads quiet on ENOENT by design, so a rename on their side would silently return the
  doctor to being blind everywhere but the checkout. Mutation-proved by renaming it in aify-env.

  Five mutations in all, each reddening exactly its own test. Two exports with no consumer
  (`REGISTRY_ENV_NAME`, `credentialRefIn`) were caught by `every-export-is-named-by-a-test` and made
  module-private rather than given tests to satisfy the gate.

- **D1. DONE 2026-09-02.** aify-env restarted, read the credential, and advertises: `advertising:
  true`, `acceptedAt` set, `fresh: true`. The 401 is gone. Root cause was `aify-env credential set`
  doing nothing through the dispatcher (fixed, aify-env `a598e7b`) plus `install.sh` gating the carry
  on `--with-api-key` (fixed, `a3ec9ed0`).
- **D2. Duplicate session handles.** 3 sessions claimed by 8 agents, measured 09-02. Report-only; the
  mechanism is still unknown and two traced explanations were disproved against hermes' own source.
- **D3. Orphaned hermes gateways. CLEARED 2026-09-02, and the open question is answered.** 15
  processes across 5 gateways (5 `hermes.exe` + 10 `python`, three per port). **They live at least 45
  HOURS** -- measured at 2736, 2699, 1803, 1801 and 1563 minutes old -- so nothing reaps them, which
  the doctor's own note recorded as never established.
  Killing the five trees produced a brief cascade: the orphaned delivery loops respawned gateways,
  the doctor caught 12 mid-flight, and both they and the loops were gone seconds later. Sustained
  measurement afterwards: ZERO `hermes.exe` over 18 seconds, and `hermes update` is unblocked.
  **What is still unfixed is the LEAK, not this instance.** aify-comms' survivor sweep runs at bridge
  BOOT and on GRACEFUL shutdown, so an abrupt kill is not covered -- which is how five gateways
  reached two days old. A state-based reaper is the shape this repo already prefers for exactly this
  (see `state-based-cleanup-over-event-based`).
- **D4. SPLIT-M1: no gate compares VERSION against the released tag. FIXED 2026-09-03.**

  **The defect was live when the gate was written**, which is the best proof it works: VERSION read
  `0.6.1`, `v0.6.1` sat at `b7d77fdf`, and HEAD was 24 commits past it -- every existing version gate
  green, because they only check the five declarations agree with EACH OTHER. Five files can agree
  perfectly on a number that stopped being true the moment the tag was cut.

  `test_version_is_not_an_already_released_tag.py` refuses exactly one claim: "I am the release `vX`"
  from a tree that is not the commit `vX` names. It stays silent when no such tag exists, because
  developing against an unreleased number is the ordinary state and demanding a tag would demand a
  release per commit.

  **VERSION is now `0.6.2` across all five declarations**, which is the truth the operator's own state
  line already carried: v0.6.1 shipped at `b7d77fdf`, v0.6.2 is in flight. `scripts/stamp.sh` re-run.
  The number reaches `/health`, the root endpoint, `/openapi.json`, Dashboard Next, every MCP
  handshake and `bridgeVersion` on the control plane -- so until now a live bridge reporting `0.6.1`
  could not be told apart from a genuine v0.6.1.

  Mutations: putting VERSION back to `0.6.1` reddens it; blinding the git helper reddens the positive
  control; and removing the commit comparison makes it MISS the real defect, which is what proves the
  comparison is the part doing the work.

  **Needs a container rebuild and an `install.sh` re-run** before anything live reports `0.6.2`.
- **D5. WITHDRAWN 2026-09-02.** The premise was mine and wrong twice over: `dd8b2d2a` is a CONTENT
  HASH, not a git sha -- I read it as one and told the operator the build identity was broken. It is
  not: running-hash against disk-hash is exactly the right instrument and it correctly read CURRENT.
  The missing `/health` fields were a stale process, resolved by the restart (`220b5280`).
- **D6. WRAP-M1: keyEnv secrets baked into world-readable launchers. CLOSED 2026-09-03** (aify-wrapper
  `00aaf55`, aify-comms pin below).

  **Reproduced before guarding.** `mcpEntriesFor` resolves `keyEnv` to the VALUE the installing shell
  carries; `strictMcpFragment` writes it into an `env` block; the installer bakes the fragment into
  every launcher. Rendering with `strictMcp: true` and a key exported produced
  `"env": { "OTHER_URL": ..., "AIFY_API_KEY": "<the key>" }`, decoded from the base64 in one line, in
  a mode-755 file. Base64 is a transport encoding, not a secret.

  **Still latent when it was closed**, which is when it was cheap: the live registry sets `strictMcp`
  nowhere and the fragment is the empty string.

  **The COMBINATION is refused**, never `strictMcp` alone and never a key alone -- verified by real
  exit status rather than by what it was piped through: key+strict exits 78 writing zero launchers,
  while strict-without-a-key and key-without-strict both exit 0 and render three. An ordinary install
  with a key exported is the case a blunter guard would have broken.

  **Refused at the INSTALL boundary**, because by the time a launcher exists the credential has
  already been published to every local user.

  **Why refuse rather than solve.** Keeping the pin AND keeping the secret out of the file means
  resolving per-server env in the launcher at RUN time -- and the fragment is base64 precisely so its
  content is never re-parsed by the shell, so adding a substitution hop back is how the escaping bugs
  that encoding ended would return. That design is worth building when a service actually needs strict
  mode WITH a credential. Inventing it speculatively inside a package aify-dashboard and
  aify-project-graph are about to consume is not. **Open, and now impossible to ship silently.**
- **D7. Per-agent authority. CLOSED 2026-09-04: NO per-agent tokens, by operator decision.** A
  shared secret proves fleet membership, never "may act AS agent X" -- and that is all it is
  being asked to prove. *"it is just to connect components together... i do not want per agent
  tokens. they have id for identification. we trust everybody with a key."* The threat model is
  explicit and personal-scale: the key exists so somebody else downloading this stack cannot
  reach agents that have whole-PC access. UNBLOCKS SSE-M1, CRED-L1, Row 4 F4 and dashboard
  terminal input, each now carrying this as an accepted risk. The analysis below stands as the
  record of what was traded away.
  Blocks SSE-M1 (console input's actor is forgeable by construction), CRED-L1, Row 4 F4, and Row 1
  (dashboard terminal input). The operator's 09-02 answer described the INSTALL-TIME key (C4), which
  does not close this. Recorded as open by decision, not by oversight.
- **D8. RESOLVED with D5.** Absent because the process predated the restart, not because the code
  lacked the field.
- **D9. Prompt detection is claude-code-only.** ~~and unbounded in the tail~~ -- **MEASURED
  2026-09-03: one half is real and demonstrated, the other half is WRONG.**

  **"Unbounded in the tail" does not hold.** `_terminal_awaiting_input_hint` slices `clean[-2000:]`,
  and `_live_prompt` additionally requires at most 120 non-whitespace characters AFTER the match. Fed
  the same prompt with 1,500 trailing characters it returns `""`; with 50 it returns the hint. The
  region is already bounded to the bottom of the screen, by the trailing budget rather than by the
  slice. Nothing to fix here.

  **"Claude-code-only" is real, and here is the demonstration.** The only busy-suppression is
  `_CLAUDE_WORKING_FOOTER_RE`, claude's spinner. Same input shape, two runtimes:

  | input | result |
  |---|---|
  | `which option do you want` + claude spinner footer | `""` -- correctly suppressed |
  | `[codex] working...` + `which option do you want` | `Awaiting console input.` -- **false blocked** |

  So decision-flavoured prose from a hermes, codex or pi agent that is *generating* reads as blocked
  -- ***IF ANYTHING EVER FED IT ONE.*** **CORRECTED 2026-09-03 by a call-site census: nothing does,
  and this consequence clause was wrong.** All THREE callers gate on the runtime BEFORE the text
  function is reached:

  | caller | the gate |
  |---|---|
  | `liveness.py:284` `_agent_awaiting_input` | `if _normalize_runtime(row["runtime"]) != "claude-code": return False` |
  | `status_inputs.py:514` | the whole block is `if _normalize_runtime(...) == "claude-code" and ...` |
  | `terminal_runs.py:214` `_close_idle_claude_terminal_run_without_reply` | `if _normalize_runtime(runtime) != "claude-code": return False` |

  (The third was not in this entry at all until the census. It reaches
  `_terminal_awaiting_input_hint` through `_terminal_idle_prompt_hint`, as a NEGATIVE gate --
  "awaiting input" means this is not an idle prompt -- so a false positive there would suppress a
  run-close rather than blocking an agent. Still claude-only. Repo-wide grep outside the tests finds
  no fourth caller, positive-controlled by the same search naming all three.)

  **So the table above measured the FUNCTION, on a path production never takes** -- the second time
  in one day I measured a code path nothing reaches (the first was B3's stored-vs-inferred width).
  The demonstration is honest about what it fed the function; the sentence drawing a consequence for
  agents was not, and this is what "find the READER before claiming a consequence" is for.

  **WHAT IS ACTUALLY WRONG IS THE TITLE, and it is a MISSING CAPABILITY rather than a wrong status.**
  Three runtimes of four get NO prompt detection at all, so a codex, hermes or pi agent genuinely
  stuck at an interactive prompt never reads `blocked`. Nobody has reported that, which is consistent
  with both "it does not happen" and "it happens and looks like an agent that went quiet" -- and this
  file cannot tell those apart. The guard does not over-suppress: a genuine `(y/n)` after the spinner
  is still reported.

  **THE OBVIOUS FIX DOES NOT WORK, and this is the part worth writing down.** The bridge already
  emits per-runtime busy markers -- `codex-session.js` and `hermes-managed-gateway-session.js` push
  `[<runtime>] working...`, `hermes-session.js` pushes `[hermes] thinking...` -- so the patterns are
  known rather than guessed. But adding them to the footer regex would change nothing, because the
  suppression scans the region AFTER the last footer match, and the two markers have opposite
  positions: claude's spinner is REPAINTED at the bottom of the screen, so it lands after the prose;
  the bridge's marker is written once at TURN START, so the prose lands after IT. The semantics do
  not transfer.

  **What would work is not a text pattern at all.** Whether a runtime is generating is something the
  CALLER already knows -- there is an open dispatch run, or there is not -- while
  `_terminal_awaiting_input_hint` is a pure text function being asked to infer it. The suppression
  belongs at the call site, with the run state, and the text detector should answer only "is there a
  prompt on this screen". Not built: it moves a guard that currently protects the claude path, so it
  wants a deliberate change rather than a footnote to a measurement.

  **AND THE CENSUS ABOVE LOWERS ITS PRIORITY RATHER THAN RAISING IT.** Extending detection to three
  runtimes means REMOVING three runtime gates that are each currently doing real work, and replacing
  the one suppression they rely on with a call-site one built on run state. The benefit is unmeasured
  -- no non-claude agent has been observed stuck at a prompt -- and the cost is a change to the
  input that makes `blocked` reachable, in the module whose last two incidents were a false `blocked`
  and an invisible one. **The measurement that would justify building it** is a read of live
  non-claude terminal screens for prompt shapes: if none of them ever sits at one, this is a
  capability nothing needs. That read is cheap and has not been done.

  (pi was not measured -- `pi-session.js` emits no equivalent marker that a grep for the same shape
  finds, and no pi terminal was live on this host to read.)

- **D12. WITHDRAWN AS STATED, 2026-09-03 19:45 UTC, and the correction is mine.** It claimed a dead
  hermes terminal keeps no output, on this evidence: "21 non-claude terminals streamed >1000 output
  events and only 2 retain any stored tail". **That number attached the wrong noun to the wrong
  population.** `terminal_history.py` clears `output` for ended terminals past
  `ended_output_ttl_hours` (24), and I checked that TTL against `updatedAt` for the TWO terminals I
  sampled by hand rather than for the population I then counted. Split properly:

  | non-claude terminals | n |
  |---|---|
  | UNDER the 24h TTL -- retention has not run | **6** |
  | OVER the 24h TTL -- retention correctly cleared them | **28** |
  | under the TTL AND streamed >1000 events | **2** |
  | ...of those, retaining a tail | **2** |

  So 19 of the 21 were the retention rule working exactly as designed. The instrument was fine; the
  POPULATION was wrong, which is the failure `measure twice before quoting` names and which I had
  already been bitten by twice today on code paths nothing takes.

  **WHAT SURVIVES IS THIN AND MAY BE NOTHING.** Two hermes terminals, alive 04:55:36 to 05:32:22 (so
  not retention-eligible), carry `output_seq` 5758 and 5789 against a 536-character tail. If their
  frames averaged what the newest 200 did (7,615 characters, median 36) that would be ~220 KB
  trimmed to the 64 KB cap, not 536. **But those newest 200 are the TEARDOWN** -- mode-reset escapes
  and `[terminal exited]` -- which is exactly where a burst of tiny frames belongs, so they say
  nothing about the 5,558 frames before them, and `terminal_events` is capped per terminal so the
  early ones cannot be read back. `output_seq` counts ENQUEUES, including status-only ones that
  carry no bytes at all.

  **So there is no established defect here, only an unexplained ratio on two rows.** Reopening it
  needs a LIVE hermes terminal watched while it runs -- zero are attached on this host, all 34
  non-claude terminals are stopped -- so that what its frames actually carry can be measured rather
  than inferred from a teardown. Left recorded rather than deleted because the ratio is still
  unexplained, and because the retraction is the useful part.

  (D13 below is real and fixed. It was found while chasing this, and it does not depend on any of
  the above.)

- **D13. TERMINAL OUTPUT HAS TWO WRITERS AND ONE LOCK, AND THE LOSER'S BYTES ARE GONE. PROVEN AND
  FIXED 2026-09-03** (`e18dda71`), found while investigating D12. **NEEDS A CONTAINER REBUILD.**

  `_append_terminal_output` is a READ-MODIFY-WRITE: it takes `current = terminal["output"]` from the
  row its caller supplies, concatenates the chunk, trims, and UPDATEs. There are two live callers and
  only one of them is serialised:

  | writer | path | lock |
  |---|---|---|
  | streamed PTY output | `routers/terminals.py:466` -> `TERMINAL_OUTPUT_WRITES.enqueue` -> `_write_terminal_output` | `self._write_lock` |
  | control completion carrying output | `routers/terminal_controls.py:135` -> `_append_terminal_output` | **none** |

  **DEMONSTRATED, against the real function on its own database:**

      two writers, interleaved -> stored output 'BBBB'   (AAAA lost)
      CONTROL, the same two serialised -> 'CCCCDDDD'     (both present)

  The control is the half that makes it evidence: the function CAN append twice, so what the first
  result shows is the interleaving, not an inability to accumulate.

  **THE OBVIOUS FIX IS WRONG.** Making the append atomic in SQL --
  `SET output = substr(COALESCE(output,'') || ?, -65536)` -- removes the read-modify-write entirely
  and is the shape this normally wants. It cannot be used: `_trim_terminal_output` does not slice,
  it slices AND drops the first partial line, because a raw char-count tail cuts mid-ANSI-escape and
  the dashboard then seeds a fresh xterm with a broken escape (fixed 2026-06-07, and this would
  bring it back).

  **THE FIX IS THE LOCK PLUS THE RE-READ, and the second half is the part that is easy to miss.**
  `append_outside_the_queue` takes the terminal ID and fetches the row INSIDE the locked region, the
  way `_write_terminal_output` always has. Taking the lock ALONE does not work and my first attempt
  did exactly that: both callers had already read the row before queuing on the lock, so the second
  still appended to a value that was stale by the time it ran. **The test caught it** -- it kept only
  "BBBB" with the lock held -- which is why the caller reads the row and hands over the ID.

  Routing the control path through the queue instead would also close it and is tidier, but it turns
  immediate control output into batched output on the hottest write path; the lock changes nothing
  else. Three tests, and the middle one is what makes the first evidence: the locked path keeps both
  appends, the UNLOCKED helper driven identically loses one, and serialised appends accumulate so
  neither is passing on a function that merely overwrites. Two mutations, each red alone: removing
  the lock, and appending to the caller's row rather than the re-read one. The inert-split gate
  declares the edit rather than being relaxed.

  **TWO CORRECTIONS FROM AN EXTERNAL REVIEW, 2026-09-06, and neither undoes the fix.**

  *What actually closes the lost update is no longer the lock.* Since the lazy tail landed, the
  read-modify-write is `current_tail(...)` then `record(...)` in `api_core/terminal_output.py`, with
  NO `await` between them -- so on a single event loop it cannot interleave, whatever the lock does.
  The lock and the re-read are still correct and still what the tests pin, but an entry that says
  the lock is the reason will send the next reader to the wrong place when they change one of them.
  Removing the lock today would not reproduce the original interleaving; removing the tail buffer's
  synchronous window would.

  *And `_write_lock` is ONE lock for every terminal*, not one per terminal: it is a single
  `asyncio.Lock()` on the queue instance. That is a fair trade for SQLite's single writer and it is
  what the comment beside it argues for -- but it means one terminal's 5-second busy wait stalls
  every other terminal's flush, and the entry above reads as though the serialisation were
  per-terminal. Worth knowing before anyone treats a stall on one console as a problem with that
  console.

  **AND THE CALL SITE IS COVERED, checked because I nearly concluded it was not.** A first grep said
  no test drives `PATCH /terminals/controls/{id}` with an output field; it was reading which FILES
  contain the word rather than which PATCHes carry it. Re-run properly -- 18 control-PATCH sites,
  2 carrying output -- `test_terminal_controls_claim_update_and_output_buffer` asserts the appended
  text reaches `GET /terminals/{id}`. Neutering `append_outside_the_queue` reddens it. So the fix is
  proven at BOTH ends: the new test proves the lock and the re-read, and an existing one proves the
  route still delivers through them.

  **IT STANDS ON ITS OWN, and does not depend on D12 -- which has since been WITHDRAWN as stated.**
  This was found while chasing that, and the temptation at the time was to call it the cause. It is
  not: a control completion carrying output does not fire often enough to explain what D12 described,
  and D12 turned out to be mostly the 24h retention rule working correctly. The lost update here was
  proven directly against the function, with a serialised control beside it, and needed no part of
  that story.

- **D14. TEST HYGIENE: a hand-picked port is an assertion about the whole machine. FIXED 2026-09-03**
  (aify-env `d27d8d9` then `f3758c0`).

  It failed BOTH ways in one day and neither looked like what it was. From OUTSIDE, an unrelated
  program of the operator's held `127.0.0.1:8894`, so a daemon could not bind, printed nothing, and
  the test failed with `no banner:` and an empty string -- during unrelated work in another repo,
  reading exactly like a code regression. From INSIDE, and this is what the old comment actually
  claimed, two files BOTH used 8884 and 8885 while `node --test` runs files in parallel, so "a port
  nothing else in this suite uses" was already false in its own dimension.

  11 hardcoded ports across three files now come from `freePort()`, called ONCE per test where two
  daemons must contend for one port -- supersession and takeover are tested by contending on
  purpose, and giving each daemon its own free port would leave those tests green and empty.
  `no-test-binds-a-hardcoded-port.test.js` keeps it that way; it bans BINDING to a literal, not
  naming a port, and treats `--port 0` as correct because eight files already do that.

  **Its first draft broke the two gates that protect the fleet from test claim-leaks**: a synthetic
  control string reading `spawn(node, [DAEMON, ...])` looked to them like an unsealed daemon spawn.
  They were right and the fixture was renamed. A fixture that resembles what another gate polices is
  a fixture that breaks it -- worth knowing before writing the next scanner in a directory that has
  several.

- **D15. `agents.runtime_state` IS THE SAME SHAPE AS D13, WITH TWENTY-TWO WRITERS AND NO LOCK.
  Re-measured 2026-09-06, NOT fixed, and NOT demonstrated to have lost anything.**

  **THE COUNT BELOW SAID NINE AND WAS WRONG BY MORE THAN HALF.** An external reviewer re-ran it on
  2026-09-06: 22 `UPDATE agents ... runtime_state` sites across 20 files, not 9 across 8. The list
  that follows is the original nine; the thirteen it missed are in `agent_registration_writes.py`,
  `resident_takeover_writes.py`, `session_mode_writes.py`, `session_restart.py`,
  `terminal_controls_io.py`, `dispatch_claim.py`, `pi_resident_flip.py`,
  `routers/agents/environment_assignment.py`, `session_handle.py`, `session_lease.py`,
  `virtual_terminal.py`, `routers/dispatch_messages/dispatch.py` and `routers/environments.py`.

  That matters even though nothing is being fixed: the whole entry is an argument about how much
  latent risk this shape carries, and anyone sizing it against nine writers was sizing it against
  less than half the population.

  **AND THE INVARIANT COVERS ONE KEY.** `test_runtime_state_handles.py` pins the session-handle keys
  (`sessionId` / `threadId` / `sessionKey` / `sessionFile`) and nothing else. `bridgeInstanceId`,
  `environmentId` and `resumePolicy` all have consequential readers -- 14, 33 and 3 product lines
  respectively -- and no invariant says which agent should carry which, so a lost update to any of
  them is unfalsifiable rather than absent. "The invariant is now checkable" below is true only of
  the handle.

  Found by auditing for D13's shape elsewhere. `runtime_state` is a JSON blob, and every writer does
  the same three steps: `SELECT runtime_state`, `_json_loads_or(...)`, mutate the dict,
  `UPDATE agents SET runtime_state = ?`. Nine such UPDATEs:

      api_core/bridge_supersede.py      api_core/console_terminal_rows.py
      api_core/managed_pty_for_dispatch.py   reconcilers/managed_workers.py (x2)
      reconcilers/terminals.py          routers/agents/config.py (x2)
      routers/agents/session_ops.py

  **None of the modules that write it takes any lock** -- measured across all 23 files that touch
  `UPDATE agents`, zero mentions of a lock.

  **THE INTERLEAVING WINDOW IS REAL ON ONE EVENT LOOP, which is worth stating because "single
  worker" reads like protection and is not.** `await db.execute(SELECT)` yields. A second coroutine
  runs and yields on its own SELECT. Both now hold the SAME value. Each computes, then awaits its
  UPDATE -- and the second one writes a dict built from a value that was already stale. The loser's
  KEY disappears, not just its value, because the whole blob is replaced.

  **WHAT IS NOT ESTABLISHED, and this is the honest half.** Whether two of those nine are ever in
  flight for the SAME agent at the same instant. The fleet makes it plausible -- registration,
  heartbeat, console binding, dispatch PTY and a 60s reconciler all write it -- but plausible is not
  measured. Live, 40 of 44 agents carry a non-empty `runtime_state` across 9 keys
  (`bridgeInstanceId` 40, `sessionId` 30, `ownership` 23, `environmentId` 15, `mode` 13,
  `spawnRequestId` 13, `resumePolicy` 10, `terminalId` 4, `threadId` 2). **I did NOT read a lost key
  out of that**, because there is no invariant here saying which agent should carry which -- and
  inferring one, then calling a gap a lost update, is exactly the mistake D12 was withdrawn for.

  **AN INVARIANT WAS FOUND AND TESTED, and the answer lowers the severity rather than raising it.**
  The code declares one: `_runtime_state_with_handle` writes the session handle into runtime_state
  (`threadId` for codex, `sessionId` otherwise) and several writers set the `session_handle` COLUMN
  in the same UPDATE, so for an agent that has a handle the two should agree. Checked against the
  live fleet:

  | | n |
  |---|---|
  | handle in BOTH column and runtime_state | 32 -- **all agreeing, zero disagreements** |
  | column only (state has none) | **1** -- `tech-lead`, codex, offline |
  | state only (column has none) | 0 |
  | neither | 11 |

  **AND THE ONE EXCEPTION HAS NO ESTABLISHED CONSEQUENCE, which is the part worth knowing before
  anyone acts on it.** Resume does NOT read runtime_state: `dispatch_start.py:249-253` selects the
  `session_handle` COLUMN and falls back to the session row's copy. `_runtime_handle_from_state` is
  read in only two places and neither resumes anything -- `agents/config.py:171` compares a REPORTED
  handle, `agents/environment_assignment.py:113` reads it while reassigning. So an agent that lost
  the key from its blob still resumes from the column. `tech-lead` is also consistent with a benign
  path: `_runtime_state_replacing_handle` pops both keys and re-adds nothing when the new handle is
  empty. I did not distinguish the two, and one offline agent is not evidence either way.

  **SO D15 IS A LATENT SHAPE WITH NO DEMONSTRATED HARM.** The lock is missing, the window is real,
  the invariant is now checkable, and the one live violation costs nothing that could be found. That
  is a reason to leave it recorded rather than fixed, and a reason not to quote it as a defect.

  **WHAT WOULD STILL SETTLE IT:** instrumenting the nine writers to record when two overlap on one
  agent, or a key whose loss a reader actually punishes. The handle is not that key.

  **IF IT IS FIXED, the shape is D13's:** the read must be inside whatever serialises the write, not
  merely the write. Nine call sites is a real slice, and doing it on suspicion -- with no
  demonstrated loss, on the module that owns agent identity -- is not a night's work with the
  operator asleep.

- **D16. THE DAEMON'S OWN MESSAGES WENT THROUGH THE VIEW INSTEAD OF INTO IT. Operator-reported
  2026-09-04, FIXED** (aify-env `037db5c`, inert until a restart).

  The operator pasted their own aify-env screen with three lines of
  `[aify-env] terminal term_1788413603585_300f67a3 output not delivered: fetch failed` wedged into
  it -- one above the SERVICES table, one below it, one above the PROCESSES heading -- and the
  layout coming apart around them.

  **TWO WRITERS ON ONE TERMINAL.** `bin/aify-env.mjs` gave the plugin host a log sink writing to
  stderr; `dashboard.mjs` writes frames to stdout. `frameUpdate` is DIFFERENTIAL -- it repaints only
  changed rows, addressed by cursor position -- so a stray line shifts every row below it and the
  writer's model of the screen stops matching the screen. Every later frame then paints in the wrong
  place, which is why the damage is layout-wide rather than three spare lines. Nothing anywhere tied
  logging to whether the view owned the screen; measured across all 23 files touching that sink,
  zero guards.

  **SILENCING THEM WOULD HAVE BEEN THE WRONG FIX.** "output not delivered: fetch failed" is this
  environment reporting it could not hand a running agent's console to the service -- the thing a
  dashboard exists to show. They are kept in a bounded ring (`lib/notices.mjs`), repeats collapsed to
  a count because that message fires every poll, and drawn as a NOTICES section beside RECENT EXITS.
  A quiet environment draws no section. Routing keys on the view HAVING STARTED rather than on the
  intent to start it: `startDashboard` can throw and the daemon carries on serving, and a message
  swallowed into a ring nobody renders is worse than one printed over a frame.

  **MY OWN JOIN TEST WAS WRONG FIRST AND A MUTATION CAUGHT IT.** It called `collectSnapshot` and then
  attached `snapshot.notices` BY HAND, so deleting the line in `dashboard.mjs` that actually attaches
  them left it green -- the identical defect A1 and A2 shipped with, in a file whose header claims to
  avoid it. Rewritten to drive `startDashboard` with `once` and a captured `write`, it reddens on
  that mutation. Third time in two days that a fixture sat where the code never reads it.

  **A SECOND DEFECT CAME OFF THE SAME SCREEN** (aify-env `993646a`). The SERVICES row printed its own
  endpoint column twice: `aify-comms  http://127.0.0.1:8800  http://127.0.0.1:8800 reports healthy
  version 0.6.1 build b7d77fdf`. `probeService` builds that sentence with the address in front and is
  RIGHT to -- `aify-env doctor` prints the same string with no endpoint column -- so the fix belongs
  in the renderer, which is what knows the column is already on screen. **It costs information, not
  decoration:** `table` gives the LAST column the leftover width and clips it, so the version and
  build are cut first while 22 characters of duplicate address survive in front of them, and the
  version is exactly what somebody checking whether a deploy landed reads that row for. Prefix-only,
  because the unanswered wording carries the address mid-sentence and stripping there would leave
  "no answer from : ECONNREFUSED". Two mutations, one per half.

- **D17. `aify-env run` REPORTED SUCCESS WITH NO ENVIRONMENT RUNNING, and nothing noticed. Found and
  covered 2026-09-04** (aify-env `812ac85`).

  Found by mutation while checking the `--shared` headline's failure paths. Changing the
  no-environment branch from `exit 69` to `exit 0` left the whole suite green -- 1091 tests, zero
  failures. The refusal was correct and completely unprotected.

  **IT IS NOT AN EXIT CODE, IT IS THE HEADLINE FEATURE.** `<wrapper> --shared` EXECS `aify-env run`,
  so that status becomes the wrapper's. A regression there means `claude-aify --shared` exits 0
  having started nothing -- a silent no-op on the one feature whose promise is that the session
  outlives the terminal. The operator is told it worked and finds nothing there.

  **AND THE HARDER HALF: it must not START one.** Starting an environment supersedes the incumbent
  and reaps its workers -- five agents killed twice on 2026-09-01. A `run` that helpfully booted a
  daemon on finding none would turn every `--shared` on a quiet host into exactly that. The third
  test asserts nothing is listening afterwards, not merely that the command failed. The fourth goes
  through the DISPATCHER, because `--shared` runs `aify-env run` and not the script directly.

  Both `--shared` failure paths are now covered: aify-env absent from PATH (exit 69, names the fix)
  and present but not running (exit 69, names the endpoint it tried). **The SUCCESS path is still
  unproven and still needs the operator** -- it adds a resident to their fleet.

- **D18. A PRE-EXISTING FLAKE IN THE ORPHAN-REAPING TEST, measured but NOT fixed.**

  `tests/orphans-die-with-the-environment.test.js` fails intermittently IN ISOLATION: 4 pass / 3 fail
  across 7 runs, as `fetch failed` on a DELETE the daemon never answered, or the file hitting its 60s
  timeout. **It predates this session** -- its last commits are `2c5b9ff` and `b777017`, and it fails
  alone, so it is neither a regression from tonight nor parallel interference. Recorded so a red
  there is not read as one.

  **ONE REAL BUG WAS FOUND AND FIXED IN IT** (aify-env `adeae92`): `startDaemon` piped stderr and
  never read it, so a full pipe would block the daemon's next write and stop it answering HTTP while
  still alive. That fit both symptoms and the intermittency exactly. **It was NOT the cause** --
  after the drain, 9 of 11 runs pass against 4 of 7 before, which is inside noise at that size and
  still fails. The fix stays on its own merit and now keeps the daemon's output, so the next failure
  arrives with an explanation instead of a bare `fetch failed`. Cause still unknown.

  **FOUR MORE FLAKES OBSERVED 2026-09-04/05, AND TWO OF THEM SHARE ONE CAUSE.** Found while hunting
  the `doctor-live` flake, which is itself still undiagnosed -- but its recorded cause is now
  disproved (see B5's entry: 111-1002ms across thirteen daemon starts against a 20s budget).

  | flake | verdict |
  |---|---|
  | aify-env `dashboard.test.js`, "a frame that throws does not kill the loop" | FIXED, `773c13d` |
  | bridge `hermes-gateway-turn-detector.test.js`, "refresh does not cause a false turn-end" | FIXED |
  | bridge, a SECOND test in that same file, seen once, not identified | OPEN |
  | python `test_install_carries_the_key_to_the_environment_tier.py` | OPEN, different family |

  **THE SHARED CAUSE IS A BUDGET BELOW ITS OWN COST**, and it is the rule this repo already has a
  memory note for. Both fixed tests waited a FIXED DURATION for timer-driven work: 60ms for three
  ticks at a ~15ms Windows floor, and 350ms for roughly fourteen. Idle they fit; under the full suite
  they sometimes do not. Both now wait for the CONDITION, which is also FASTER on a healthy run.

  **THE FIX HAS TWO HALVES AND THEY ARE NOT THE SAME.** A PRESENCE (`ends >= 1`, `frames > 1`) can be
  polled for, so a slow host takes longer instead of failing. An ABSENCE (`exactly one`) cannot be:
  it needs real elapsed time in which the second event could have happened, so that wait stays fixed.
  Collapsing the two into one poll would silently stop checking the duplicate.

  **AND THE PATTERN IS SYSTEMIC IN ONE FILE, measured: `hermes-gateway-turn-detector.test.js` holds
  16 fixed sleeps, 15 of them the outcome wait followed by `stop()` and an assertion.** One has been
  fixed and one more has been seen to fail; the other ~14 are the same shape and are latent. Worth a
  pass, one test at a time, each with the presence/absence split above.

  **THE PYTHON FLAKES HAVE A CANDIDATE CAUSE NOW, and it is NOT the same one as the JS flakes.**
  Measured 2026-09-05: **27 test files invoke the real `install.sh` in a subprocess**, and under
  `-n 8` several of them run at once against one repo and one home directory. `--dist loadfile` keeps
  a FILE on one worker and does nothing about that -- which is the hazard CLAUDE.md already names
  ("two files on DIFFERENT workers touching one external resource ... needs pinning, not a retry").

  The evidence that fits: `test_install_carries_the_key_to_the_environment_tier.py` has failed twice
  in this session and passes alone every time (68s for four tests, so it is doing real installer
  work); its assertion is about what the installer CALLED, not about timing; and its subprocess
  budget is 900s, so a timeout is not it. The other two python flakes seen
  (`e2e/test_message_to_work.py`, `test_spawn_dead_terminal_finalize.py`) are not installer tests, so
  this explains some of the set and not all of it.

  **NOT PROVEN -- no collision has been demonstrated.** What would settle it is running the 27
  installer files serially (an xdist group, or a lock) and seeing whether the flake stops. If it
  does, pinning them is the fix and it is cheap; if it does not, this hypothesis joins the disproved
  ones above rather than being left standing.

  **A FIFTH FLAKE, seen once:** bridge `tests/pi-runtime.test.js` failed in a full run and passed
  alone. Not characterised.

  **A NOTE ON MUTATION-PROVING THESE.** That file has TEN identical `postTurnEnd: async () => {
  ends++; },` lines. Mutating "the first one" hits a different test and reddens nothing, which reads
  as a test that cannot catch its own bug. Scope the mutation to the target test's block.

- **D19. THREE OF THE FOUR WRAPPERS' `--shared` BLOCKS WERE NEVER TESTED. Found and covered
  2026-09-04** (aify-wrapper `6eac113`, `99e9b14`).

  `shared-hands-the-session-to-the-host.test.js` read `renderAll()["claude-aify"]` in every
  assertion. The block is copied into all four templates and one was checked.

  **PROVEN, not feared:** pointing codex's `exec aify-env run` at `--launcher "/usr/bin/claude"`
  instead of `"$0"` left all 198 tests passing. aify-env would then be asked to start the wrong
  runtime -- or refuse it for carrying no wrapper marker -- and `codex-aify --shared` would be broken
  with nothing to say so.

  **THE BLOCK'S OWN COMMENT PREDICTS IT:** "somebody copies it, forgets the string, and codex-aify
  starts calling itself claude." That was a warning in a comment, which is a rule somebody has to
  remember; it is now enforced. Four tests: every rendered launcher hands over THIS wrapper with its
  service and original arguments and matches the flag exactly rather than as a prefix; the refusal
  exists and takes its name from `$0`; every TEMPLATE carries the block, which is the only way pi is
  covered since `--all` deliberately renders no pi launcher; and the branch sits below everything in
  each template -- the operator's constraint that the default path is untouched, previously checked
  for claude alone.

  **A FIRST DRAFT WAS TRIMMED BEFORE SHIPPING.** It re-checked "no launcher names another launcher's
  runtime", which an existing test already proves. A second test of one property is cost without
  coverage, so only what that test does NOT prove was kept: that the refusal exists at all, and that
  the name comes from `$0` rather than a literal that happens to be right today.

  **THE SAME QUESTION ASKED ELSEWHERE FOUND NOTHING**, which is worth recording so it is not re-asked:
  `render.test.js`, `staleness.test.js` and `rendered-launchers-are-executable-by-aify-env.test.js`
  already cover several launchers each, and `wrapper-check-cli.test.js` uses claude alone but the CLI
  iterates whatever launchers it finds without branching on runtime, so one launcher exercises the
  same path.

- **D20. A GATE THAT NAMED THREE FILES GUARDED THE FLEET-REAPING HAZARD. Derived 2026-09-04**
  (`28ee2cb9`).

  `channel-bridge-identities-are-distinct.test.js` listed `claude-channel.js`, `hermes-channel.js`
  and `hermes-run-reporting.mjs`. Its own assertion says what a missed one costs: "two channel
  drivers now build their bridge id from the SAME prefix. They run side by side, so each registration
  will supersede the other and reap its managed workers."

  **A NEW DRIVER IS THE CASE IT EXISTS FOR, AND THE CASE A TYPED LIST CANNOT COVER** -- whoever adds
  the driver is whoever would have to remember to add it here. Now read from the directory and keyed
  on the DECLARATION (`CHANNEL_BRIDGE_PREFIX`) rather than a filename convention, because a
  `*-channel.js` glob would have missed `hermes-run-reporting.mjs`, one of the three. Positive
  control: the scan must find at least three, since every collision assertion is vacuous over an
  empty set. Verified it returns exactly the three that were listed, then proved it catches what the
  list could not -- a fourth driver reusing hermes' exact template fires the collision assertion by
  name.

  **FOURTH INSTANCE OF ONE DEFECT IN A DAY**, after the rename gate's column set (D-history), the
  wrapper neutrality test's three launchers (`c72bf75`) and `--shared`'s one-of-four (D19). The rule
  is the operator's own: derive allowed values, never list them.

  **AND THE SCAN THAT FOUND IT MOSTLY DID NOT WORK, which is worth recording so it is not repeated.**
  A broad "typed population" heuristic flagged 196 files against 121 healthy and was useless -- most
  typed lists are closed sets of statuses or test cases with no source of truth to derive from.
  Narrowing to lists whose MEMBERS ARE FILE NAMES, in a test that never reads a directory, gave 11.
  The other ten carry no consequence near this one and were deliberately left; converting them on
  spec would be churn. None of the 196 is recorded as a finding.

---

## E. Reviews -- LAST

- **E1. A new external review round.** The operator will request one *"ONLY IF ALL OF THESE ARE DONE,
  OR DROPPED OR CHANGED WITH REASONS THAT ARE PROOVEN AND THOUGH THROUGH"*.
- **E2. Independent dev review of my own commits.** 38 of the Round 7 commits are mine and I cannot
  close them myself.

  **SELF-AUDIT OF 2026-09-03's WORK, 20:00-20:25 UTC. It narrows where a reviewer should look; it
  does NOT substitute for one** -- the claimant is the last person who should certify the claim, and
  two of the things below are corrections to my own earlier claims from the same day.

  | audited | result |
  |---|---|
  | D13's call site (`terminal_controls` -> `append_outside_the_queue`) | COVERED. A first grep said nothing drove it; that grep read FILES, not PATCHes. 18 control-PATCH sites, 2 with output; `test_terminal_controls_claim_update_and_output_buffer` asserts the text reaches `GET /terminals/{id}`, and neutering the method reddens it. |
  | A3's join (snapshot -> `renderDashboard`) | PINNED. The test drives `collectSnapshot`, the real path. Removing `checks` from the snapshot reddens 3 tests. |
  | D10/D11/`claude-auth-check` -- do the extracted modules have callers? | YES, all three entry points are called by `doctor.js`. The remaining exports exist for the agreement test and the unit tests, which `every-export-is-named-by-a-test` already requires. |
  | the cross-repo `CREDENTIAL_DIR_NAME` | PINNED against aify-env's REAL source by `the-credential-ref-we-write-is-one-aify-env-resolves.test.js`, which fails rather than skips when the checkout is absent. Renaming ours to "creds" reddens it. |
  | the dashboard panel race I introduced and fixed | COVERED by 4 tests including the positive control ("the ordinary case still writes"). Making `stillShowing` always true reddens 3. |
  | the tool-surface parser fix -- did it move any existing number? | NO. Ceilings diffed before and after: zero of the 34 existing tools changed value, so parsing interpolation holes preserved every measurement. |
  | `claude-login` against the real credential file | PROVEN, by running the CHECKOUT's doctor. Not installed -- see the operator list. |
  | aify-wrapper's `strictMcpSecretProblem` -- a guard whose failure publishes a credential | PROVEN END TO END. I nearly added a redundant test: nothing in the tests names `registry-cli`, so I read it as untested. `strict-mcp.test.js` already drives `install.sh` itself, which invokes that CLI internally, and asserts the install is refused and NO launcher is written. Neutering the guard reddens 3 tests. |

  **TWICE IN THIS AUDIT I CONCLUDED "NOTHING TESTS THIS" AND WAS WRONG** -- D13's call site and
  aify-wrapper's secret guard -- each from a grep that
  answered a nearby question -- one searched test FILES rather than call sites, one searched for a
  module's NAME when the test reaches it through its caller. Reading the candidate file refuted both
  in minutes, and mutating the code would have answered them faster than either grep. A reviewer
  should treat any "untested" claim of mine here as needing that mutation before it is believed.

  **Two findings of mine were WITHDRAWN or DEFLATED the same day** (D12 entirely; D15's severity,
  once the reader turned out to be the column). A reviewer should weigh that when reading anything
  else here that carries my name.

---

## A note on history, so the record is navigable

`7071aac2` is titled `docs(plan)` and also carries the `/spawn` 409 rewrite and its test -- a
`git add -A` swept them in. The message does not describe the code change, so anyone tracing that
message will not find it there. Not rewritten, because it is pushed and shared; recorded here
instead, which is the cheaper of the two honest options.

## The claim leak is CLOSED, 2026-09-03 (aify-env `dd87e47`)

It was capped as unfindable -- "bisect CANNOT find it -- race -- use a static scan". The scan found
it.

**Two test files, one omission.** `doctor-live.test.js` and `tui-live.test.js` each spawn a real
daemon and seal its PROCESS RECORD, so it cannot reap processes it never started -- then spread
`process.env` for everything else. The registry was everything else, so each daemon resolved the
operator's real `~/.aify/services.json`, found the live aify-comms, loaded its plugin and claimed a
spawn.

**Every recorded symptom follows.** Transient: the daemon is killed seconds later and the service
self-heals in ~2 minutes. Unbisectable: it is a race between the claim pass firing and `stopDaemon`.
Full-suite-only: those two files run nowhere else. It is also the same file as the intermittent
failure seen twice today, which now reads as the same race from the other side.

**The scan's first answer was WRONG, and that is the lesson worth keeping.** It cleared both files
because they set a temp process record -- "supplies some destination" had been treated as "supplies
the one that matters". Narrowing it to the REGISTRY specifically is what exposed them.

**A gate, not a hand-fix, and it paid immediately.** `doctor-live` was sealed by hand; the gate then
named `tui-live` -- an identical block, copied comment and all, carrying the same omission. Three
leaks had already been hand-fixed before today.

**Proven against the live fleet:** the operator's `bridgeId` is byte-identical before and after
running both files. A claiming daemon mints a fresh UUID per process, so an unchanged id is proof
nothing took the claim.

**AND AIFY-COMMS IS CLEAN, checked with the same method.** Exactly ONE bridge test actually runs the
bridge (`claude-channel-content.test.js`), and it is sealed several ways over: `sealedChildEnv()`,
its own server on `127.0.0.2`, explicit endpoint overrides, sealed TMP. The first pass here reported
62 suspicious files and was over-matching on any mention of `server.js`; tightened to real spawn
calls it reports 1. **A count from a loose scan is not a finding** -- both repos' numbers were wrong
in the same direction before the instrument was sharpened.

## Open-list figures re-measured, 2026-09-03 17:00 UTC

Four items from the standing "also open" list, checked rather than carried forward.

- **`--channels` unverified -> VERIFIED CLEAN.** The stale flag is
  `--channels server:aify-comms-channel`; `runtimes-claude.js` refuses a wrapper carrying it and
  says to rerun install.sh. Measured: NO installed launcher on this host carries it, the control
  confirms `claude-aify` does carry the correct `--dangerously-load-development-channels`, and the
  detector has tests in two files. Nothing to do; the item can close.

- **"48 stale identities" -> 18, not 48.** Of 44 registered agents: 11 seen inside a day, 10 within a
  week, 5 within a month, and **18 silent for more than 30 days** -- three of them for 126 days
  (`ef-tech-lead`, `project-e-dev`, `ef-coder-lead`, all `stopped`). That matches `agent-drawer.mjs`'s
  own 2026-08-29 note ("18 of 47 agents had been silent for more than 30 days, three of them for
  120"), so 18 has been the number for a week and 48 counts something else. **Deleting them is the
  operator's** -- it is data removal, and several read `offline` rather than `stopped`.

- **`gateway-orphans` 18/18 -> unchanged, and consistent with the rest.** All 18 hermes gateway hosts
  have no worker behind them, which sits exactly beside B4's finding that no hermes agent has a live
  console. The check REPORTS and never kills, deliberately: three explanations for how long an
  orphaned gateway lives were traced and all three were disproved, so the cause is still unknown.
  They are the operator's processes to end.

- **The claude login, second sample.** 21 minutes after the first: neither stamp moved and the file
  was not rewritten (mtime still 15:09 UTC). That is EXPECTED rather than informative -- the access
  token still had 6.2h and claude refreshes lazily, on use. So the question that matters (does a
  refresh EXTEND the refresh window) is still open and resolves around **23:09 UTC**, when a refresh
  is actually due. Two samples showing no change is not evidence that refreshing does not extend;
  it is evidence that no refresh has happened.

## URGENT, 2026-09-03 16:36 UTC: the claude login is 19 hours from lapsing, not two days

The open list said "claude login expires ~2026-09-05". `~/.claude/.credentials.json` says otherwise:

| token | expires | from 16:36 UTC |
|---|---|---|
| access | 2026-09-03 23:09 UTC | 6.6 hours |
| refresh | **2026-09-04 11:57 UTC** | **19.3 hours** |

The access one is routine -- short-lived, refreshed silently on use. **The REFRESH token is the
deadline**: past it, no automatic renewal is possible and a human must run `claude` and log in. 21
claude-code agents share this one grant, and the recorded date was two days optimistic in the
direction where being wrong means the fleet stops overnight with nobody awake.

**Whether a refresh EXTENDS the refresh token is unknown from one observation, and it decides
everything.** If it does, an active fleet keeps itself alive and this never bites. If it does not,
the hard deadline is 2026-09-04 11:57 UTC. Not guessed either way -- one sample cannot tell.

**A doctor check now watches it** (`claude-login`), because nothing did: `usage-collector.js` had
been reading that very file for the quota pool all along, so the gap was never access to the data.
It keys on the refresh window ONLY -- a check that went red every time the access token lapsed would
be red most hours, get switched off, and take the real deadline with it -- reads two timestamps and
never a token, and SKIPS on a host with no claude login rather than calling a codex-only machine
broken. Live right now it reads `expiring`. (Since 0.9.7 the row is in `aify-env doctor`.)

## v0.6.1 close-out, verified 2026-09-03

The standing task list still carried five open v0.6.1 items. Measured one by one, FOUR are done and
the fifth is two-thirds done -- so the list was the stale thing, not the work.

- **(a) `comms_remove_agent` must stop its worker, not orphan it. DONE.** `DELETE /agents/{id}` in
  `service/routers/agents/identity.py` emits the stop control BEFORE deleting the agent -- while
  `terminal_sessions` still exists -- and stamps `__aify_reap_triad__` so the reap intent survives
  the row's disappearance. The handler's own comment names the trap it avoids: deleting the agent
  cascades agents -> agent_sessions -> terminal_sessions -> terminal_controls, so a control emitted
  in the same request would be wiped by the same delete. Residents are skipped, being the operator's
  own session. `test_hermes_remove_triad_reap.py` covers the server contract and is now the WHOLE
  of it: `hermes-stop-triad-teardown.test.js` proved the bridge-side teardown and was deleted with
  the environment bridge on 2026-09-04, because the triad reap ran there only while the bridge
  owned the processes. aify-env owns them now, so what the server test asserts is a contract with
  aify-env's plugin.

- **(b) Remove the `aify-comms` environment-bridge command. DONE for the COMMAND.** A bare run exits
  2 and names aify-env. **The lines behind it are DELETED as of 2026-09-04 (`779099d7`) -- sixteen
  modules and twenty-nine test files, more than the ~1,800 mapped, because the map traced imports
  FROM `server.js` and several members were reached only from each other.** It was blocked on
  one operator decision (the per-agent consumption collector) -- see T2 above.

- **(c) Console-prompt rules into the service + `hasTrustDialogAccepted`. DONE 2026-09-04 --
  two thirds built, the third measured as unnecessary.** The rules moved. The write did not
  happen and should not: MEASURED before deciding, 21 of the 22 projects in `~/.claude.json`
  already carry the flag, and the one that does not is the HOME DIRECTORY, where no agent runs.
  So the proposed write would change nothing for any agent while taking on a concurrent-write
  risk that has corrupted that file before on a host running a dozen claude processes. Closed on
  the operator's *"check and decide yourself"*.**
  `service/api_core/console_prompts.py` holds the rules and argues the layer in the operator's own
  terms: a host about to run processes for aify-dashboard and aify-project-graph must not carry one
  service's screen model. It records that the rules were briefly in aify-env at 5am on 2026-09-03,
  that this was the wrong layer, and that this is the move. It matches the RENDERED screen, with the
  reason measured: claude sends `I<ESC>[1Cam<ESC>[1Cusing` rather than spaces, so a raw-stream
  matcher looks for a string never transmitted -- it watched its own dialog and did nothing with
  every test green.

  The trust dialog is DELIBERATELY excluded there, correctly: it is `hasTrustDialogAccepted` in
  `~/.claude.json`, state to write once rather than a dialog to answer forever.

  **What is NOT done is the write, and it is not trivial.** Nothing writes that key -- measured, with
  a control. And `~/.claude.json` has corrupted before under concurrent writes (duplicate-tail, two
  or more `claude.exe` racing), which is not recorded anywhere in this repo and is exactly what a
  wrapper writing it at launch would risk on a host running a dozen claude processes. So it needs a
  lock or a single writer, and that is a decision about the operator's own config file rather than a
  tidy-up. **Operator's call.**

- **(d) Full docs + skills pass. DONE** 2026-09-03 `10a202f2`.

- **(e) Cut and push the v0.6.1 tag. DONE** -- `v0.6.1` is at `b7d77fdf`.

## v0.6.1 progress, 2026-09-02

**T2 -- separation of concerns.** Steps 1 and 2 DONE and proven end to end: the plugin seam, the
claim pass, the API client, both loops, the daemon wiring, and an integration test against a real
socket, a real `Runner`, a real launcher and a real process. aify-env now heartbeats with a
`bridgeId` and claims spawn requests. Step 3 was rescoped twice by measurement and is now a small
cleanup -- see the design note; moving 2,098 lines would have put a service's domain model inside the
general host.

**T4 -- the installer. DONE.** All three components ask for what is missing rather than proceeding
silently, and update by the same command. aify-env had no installer at all and now has one; the
README describes three components and the single ordering constraint that exists.

**T3 -- docs and skills. SUBSTANTIALLY DONE.** Every correction traced to one root cause:
"spawning" was doing two jobs. Execution moved to aify-env on 2026-08-25; claiming did not; every
document measured the first and reported the work finished.

- **7 install instructions** across `README.md` and each `install.<runtime>.md` told a reader to get
  aify-env with `npm install -g`, which installs the command and cannot notice a missing credential
  -- the 2026-09-02 failure, replicated seven times.
- **`TARGET_ARCHITECTURE.md`** twice: the table's removal condition, and the Phase 8 entry marked
  DONE (kept struck through -- what a reader believed for eight days is the point).
- **`PHASE8_STATUS.md`, `CLAUDE.md`, `PRODUCT_BRIEF.md`.**
- **The 409 got its first troubleshooting entry.** The most expensive failure of the day was absent
  from the debug reference entirely.
- **The always-loaded skill now warns about the trap**: `comms_envs` `online` does not mean a spawn
  can run. Paid for by compressing four passages, so the file got SMALLER and its ceiling came down.

**A gate so the seven-place duplication cannot rot again**
(`test_the_install_table_agrees_across_every_guide`). It asserts a PROPERTY -- no guide routes a
reader around aify-env's installer -- rather than pinning a string, which would be edited to match
rather than obeyed.

**Superseded note, kept for the record.** Four corrected: `TARGET_ARCHITECTURE.md` (both the removal condition and
the Phase 8 entry that read as done), `PHASE8_STATUS.md`, `CLAUDE.md`, `PRODUCT_BRIEF.md`. Each
carried the same error -- "spawning" doing two jobs, execution and claiming, with only the first
measured.

**THE FIRST REAL SPAWN, 2026-09-03: the gate works, the claim works, the START does not.**
Six spawns were accepted (so `/spawn`'s claimer gate is fixed and proven on real hardware), all six
were claimed by aify-env's plugin within seconds (so the claim loop is proven), and all six failed
with `a start request must name a launcher to run`.

**The cause is a model mismatch, measured rather than guessed.** `mcp/stdio/spawn-loop.mjs` — the
bridge code the plugin replaced — contains ZERO process starts. It claims, reports `running` with
the BRIDGE's own pid, registers the agent warm, and arms the dispatch loop; the worker starts LATER,
when a message arrives. That is what `managed-warm` means, and every spawn uses it. The plugin
instead builds a start spec at claim time from `request.launcher`, a field the wire does not carry.

**This needs an operator decision before it is built** — see the design note's last section. Short
version: (a) aify-env grows the dispatch loop and the per-runtime adapters, which puts aify-comms'
messaging model inside the general host and is the opposite of the goal; or (b) aify-env stays a
process host, the claim reports the agent warm, and the dispatch path asks aify-env to run the
worker when work arrives — which needs NO new capability in aify-env, because `/processes` already
starts an allowlisted launcher and the bridge's delegation path already used it successfully.
**(b) is what the operator's own architecture statement asks for**, and the work it implies is in
aify-comms.

**WHAT v0.6.1 STILL NEEDS**, and the order:
1. Install the new aify-env on the operator's machine (operator's call -- it changes their setup).
2. Operator restarts it. Starting shared infrastructure is never the agent's.
3. **One real spawn with no `aify-comms` bridge running.** That is the proof; everything else is a
   measured claim.
4. T1's parallelism, T3's remaining pass.

## Done on 2026-09-02, for context

Each verified on the artifact that executes, not on the repo.

- The dashboard was unusable with `API_KEY` set, four independent ways: the WebSocket ignored the only
  credential a browser can send; the page never sent the key at all (cross-origin, cookie does not
  ride); CORS preflights were answered 401, which they can never pass; and an https page was told to
  call a plain-http port.
- Two Caddy defects: `HTTPS_SITES` never reached the container, so that knob had never done anything;
  and a browser reaching an address by IP sends no SNI, so Caddy had a certificate and still failed
  the handshake. HTTPS now on 8801.
- The port-collision gate read compose defaults rather than `.env`, and had stopped matching the https
  proxy's line entirely -- it let a real collision through, mine, onto aify-env's own port.
- Temp-directory leak closed in all three repos: 80 test files leaked, zero shipped files did.
- `install.sh` never carried an existing key to aify-env, so every advertisement 401'd with both sides
  reporting healthy.
- `aify-env credential set` through the dispatcher stored nothing, printed nothing, and exited 0.
- v0.6.1 tagged: service, installed bridge and repo HEAD all agree.
