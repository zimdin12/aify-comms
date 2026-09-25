# aify-comms: Design Decisions & Current Limits

Short rationale log for non-obvious choices, plus the current runtime limits. If you're wondering *why* the service behaves a certain way, this file beats guessing from the code.

## Settings are declared once, in the service, and saving one changes only that one (2026-09-19)

Every setting is declared in `service/api_core/settings_spec.py`: kind, bounds, label, help, group.
`GET /settings/schema` serves the declarations and the dashboard draws its panel from them. Until
then the dashboard hand-listed every field, and it disagreed with the service about bounds.

A PUT is checked against the declarations. A value the setting cannot hold is refused with a 400 that
names it, where before it was dropped behind a 200 that the dashboard reported as "Saved". The
dashboard now sends only the fields that changed.

Saving a managed model or effort default no longer rewrites existing agents. It used to run on every
save carrying any `managed_` key, and the dashboard sent every field on every save, so changing the
theme reset the model of every managed agent, including those spawned with a model of their own.
Existing agents change only through `POST /settings/apply-managed-defaults`, which is the button
under Workers.

Retired keys (listed in `RETIRED`) are ignored on PUT, and old rows are left out on read. They are
the auto-confirm switches, `manual_session_mode`, `idle_minutes`, `offline_minutes`,
`stale_agent_hours`, `status_engine` and `worker_idle_close_enabled`. The last one is folded into
`worker_idle_close_minutes`, where 0 means off, by a one-time migration in `service/db.py`. Only a
toggle row reading `false` folds the minutes to 0. Minutes with no toggle row are left alone, because
that is what a v0.6.16-18 host looks like after its own migration deleted the row; the first 0.6.19
version zeroed those, and hosts that already booted it keep the zero.

Message rotation runs hourly from the sweep (`service/reconcilers/message_rotation.py`), and
`POST /rotate` runs it on request. Two settings control it: `message_retention_days` and
`message_cap_per_agent`, both 0 (off) by default. Before this, nothing ever called rotation, so its
old keys (`rotation_enabled`, `retention_days`, `max_messages_per_agent`) never took effect. They are
retired rather than reused: any host whose settings page was saved holds 90 and 1000 in the table,
and scheduling rotation under those names would have started deleting messages there without anyone
choosing it.

## Pi is deprecated: support kept, tests disabled by default (2026-09-18)

The operator no longer uses Oh My Pi but may again, so its code stays. Its tests, all but one, are
kept as the proof to revive with rather than deleted: each carries `deprecated-runtime: pi` near its
top, and both runners (`mcp/stdio/tests/run-all.mjs` through `deprecated-runtimes.mjs`, and
`service/tests/conftest.py`) leave such files out unless `AIFY_TEST_DEPRECATED` names the runtime.
The bridge runner lists them by name and pytest reports them skipped, so a disabled file never counts
as a pass. The one pi test that was slow enough to matter (`pi-runtime.test.js`, about 350 of the
bridge suite's 773 summed seconds) is the exception: it was deleted outright in `3b090df0`, so
reviving pi means restoring it from that commit's parent as well as setting the flag. Tests that guard OTHER runtimes against pi
code paths, such as `virtual-terminal-input-is-pi-only.test.js`, stay enabled.

## One live instance per agent per host, replaced only on an explicit start (2026-09-14, built in v0.6.8)

**The operator's rule:** "we should never allow 2 of same agent to run basically (resident or managed,
doesnt matter)." Asked how, the operator chose two parts. Leftovers of a dead instance are always
stopped before a start. A live instance is replaced only on an EXPLICIT start: a dashboard
Start/Restart/spawn, an agent's `comms_restart`, a `comms_compact` handoff of an agent to itself, or a
person running the launcher in a terminal and NAMING the agent with `--aify-agent`. An identity the
launcher took from its environment or recovered from a conversation only starts: on 2026-09-15 a bare
`claude-aify` in a pane that had inherited comms-lead's session environment started as that agent
and replaced it (aify-wrapper `lib/inherited-session.mjs`, README "One live instance per agent"). Even
an explicit start is refused when the live instance HOSTS another agent (a Herdr server or aify-env
started from its shell, running an agent): replacing it would end that agent too, which no start of
this one asked for. An
AUTOMATIC start (a message cold-starting the agent, the queued-run backstop, an agent's `comms_spawn`)
is refused with launcher exit 75. Replacing on every start was built once and reverted: a message woke
an idle lane and the host killed four working sessions in ten minutes on 2026-09-03.

**Every launcher enforces it**, through a lease at `~/.aify/agents/<id>.json` claimed before the runtime
starts. The launchers are the one place every runtime, resident or managed, passes through.

**Why start intent is its own field.** `spawn_requests.created_by` cannot carry it: a cold start
records the SENDER's agent id, so a message waking a lane reads exactly like that agent spawning it on
purpose. So the intent is decided where the start is asked for, stored as `spawn_requests.start_intent`,
stamped on the terminal row, and handed to the launch as `AIFY_START_INTENT`.

**A blank requester counts as START.** Only a requester of exactly `dashboard` replaces
(`service/api_core/start_intent.py`). An agent's `comms_spawn` accepts an empty `from`, and any HTTP
caller can omit it. Reading those as the dashboard would let them end a live instance. A wrong guess
toward START costs a refused start, which can be retried. A wrong guess toward REPLACE costs somebody's
working session.

**Failing open and failing closed.** If the lease helper itself fails (a bad argument, an unwritable
directory), it warns and exits 0: a broken helper costs the guarantee, never the launch. Kill decisions
fail closed. If a recorded process is still running and the process table cannot be read, the start is
refused (75, retryable), because proceeding could make a second instance. A lock another start still
holds after a minute is also a refusal.

**A terminal launch replaces, and a Herdr restore does not.** A person typing the launcher meant to
start that agent now, so a non-managed launch defaults to replace. A Herdr pane restore replays that
command without anyone asking for it just then, so it passes start intent and a live instance refuses
it. A launcher started inside the agent's own live instance is refused whatever its intent.

Design, departures from it, and the residuals deliberately left:
[docs/superpowers/plans/2026-09-14-one-live-instance-per-agent.md](docs/superpowers/plans/2026-09-14-one-live-instance-per-agent.md)
("As built"). The residuals are also listed in KNOWN_ISSUES.md.

## Three repos, and which concern each one owns (2026-08-20)

**Decision.** aify-comms owns messaging, dispatch and sessions.
[aify-wrapper](https://github.com/zimdin12/aify-wrapper) owns the launchers, and this repo consumes it
as an npm dependency pinned to a commit. [aify-env](https://github.com/zimdin12/aify-env) owns
processes and terminals on a host. The full argument is
[docs/AIFY_ENV_BOUNDARY.md](docs/AIFY_ENV_BOUNDARY.md); this entry records what was settled and what it
costs, because the decisions record had no trace of the largest structural change in v0.6.

**Why the environment tier is separate.** Spawning lives inside aify-comms today, so a second service
on the same host cannot start an agent without building its own spawner — and this project's recorded
incidents are almost all one spawner colliding with itself. Two independent spawners on one host is
that class of bug with a repo boundary through the middle of it.

**What it costs, stated rather than discovered later.** A contract with two ends can now drift between
two release lines, and it did: the wrapper version marker meant aify-comms' release in one installer and
aify-wrapper's in the other, invisible while both files read 0.5.7. Each cross-repo contract therefore
carries a test on the PRODUCING side too — the registry fingerprint, the endpoint readers, the launcher
exports, and the service self-report `/health` answers to aify-env.

**Both decisions are now spent.** The Phase 8 flip was taken on 2026-08-25, on an idle fleet, and
aify-env is now the only spawner: it claims spawn requests, runs the launchers and owns the PTYs;
aify-comms spawns no managed worker. The launch travels as structured `argv` beside the command string
(`terminal_sessions.argv`), because aify-env runs a launcher file by path and never a shell string.

**The flip is where the cost of a two-ended contract came due, exactly as this entry predicted.** The
seam had been proven against a real aify-env and still could not spawn: the caller never passed argv,
Windows resolved the launcher to a `.cmd` shim the environment refuses, and the path lost its
backslashes before reaching bash. Three defects, all on the joins rather than in either component, all
found by running a spawn rather than by reading the code that would run it.

**The deploy window was the other one, and it is spent:** the operator gave the go on 2026-08-24 and
v0.6.0 went out end to end. The drift this entry predicted arrived on schedule -- aify-wrapper sat on
0.5.7 while the other two moved to 0.6.0, so every launcher rendered here was stamped with a version
older than the contract it carries. Caught by reading the package rather than by anything failing,
which is the point of the paragraph above: the two counters agreeing is not evidence, and neither is
them disagreeing quietly.

## Worker-death cleanup is keyed on terminal STATE, not on a death EVENT (2026-08-07)

**`_finalize_spawns_with_dead_terminals` asks "is this spawn's terminal in a terminal status?" rather than trusting any death path to notify it.** That is the whole point of the reconciler, and it is a correction of the shape that came before it.

`report_terminal_dead` already finalized the owning `spawn_request`, with a comment explaining exactly why that matters (a `running` spawn with empty `finished_at` reads as "worker mid-boot" for 5 minutes, so the dead worker suppresses the very respawn its death requires). But `report_terminal_dead` is **one of ~26 sites that write `terminal_sessions`**, and on 2026-08-07 it was never called: `term_1786109794427_0f32fd75` reached `stopped` at 13:37:39 carrying no `console_dead_reported` event and an empty `error`, so a different path stopped it. The spawn then sat `running` for **97 minutes** and was cleared only by an unrelated "superseded by a newer live managed session" — i.e. by its eventual replacement, not by any reaper.

`_fail_orphaned_running_spawn_requests` could never have caught it either, and is right not to: it skips any spawn whose claiming bridge is a currently-ONLINE env bridge, and the env bridge stayed online. Only the worker died.

**So: event-based cleanup is only as complete as the last developer's memory, and state-based cleanup cannot be defeated by adding a 27th way for a terminal to die.** When a cleanup must hold for *all* paths into a state, key it on the state.

The cost is that a state-based sweep can race a legitimate transition, so the guards are where the care went: it leaves the spawn alone if ANY terminal on the same session is still live (the rebind race — a respawn creates the new terminal before the session is re-pointed), it requires the death to be older than `SPAWN_DEAD_TERMINAL_GRACE_SECONDS`, and an undeterminable death time is treated as too fresh rather than as old. See `service/tests/test_spawn_dead_terminal_finalize.py`.

## A session rotation may only adopt a terminal younger than the spawn that ordered it (2026-08-03)

**A managed respawn's bridge can create the console/TUI terminal a few seconds BEFORE the `running` transition mints the new session**, leaving the live terminal bound to the about-to-be-ended session and the new session with `terminal_id=''` — dashboard reads "Console not started" over a live TUI, and the terminal row hangs off an ended session where a FK cascade could later drop a running TUI's tracking. The rotation therefore re-points the agent's freshest live, same-bridge terminal onto the new session (2026-05-31). **That adoption is now bounded: the terminal must not be older than the spawn request that ordered it.**

*Why the bound.* "A few seconds before" was the intent but was never expressed as a constraint, so the match also accepted the PREVIOUS generation's terminal — and on a **Restart** the freshest live terminal is precisely the one being killed. Live on `project-e-manager` (2026-08-03): the rotation adopted a terminal 10h16m older than its spawn request; the restart's own stop landed one second later; the run-closing sweep, which keys on the CURRENT session's terminal, then failed the replacement's queued brief; the spawn died on "Initial brief failed" and the reaper killed the surviving sidecar as a headless orphan. **Every dashboard Restart destroyed the brief it existed to deliver**, and it read as intermittent only because a separate cold-start produced a worker minutes later.

*Why this layer.* The sweep is correct about what it sees — it was handed the wrong terminal. Fixing the sweep instead was tried (`0b948d2`) and made the failure faster and more certain; it was reverted (`70e03aa`). The bound is sound because both timestamps come from `_now()` on one clock and a terminal produced by a respawn cannot predate the spawn request that ordered it, and it is safe because it still admits the entire legitimate window (claim → create terminal → PATCH running); a row with no `created_at` still migrates, so the 2026-05-31 rescue is never silently disabled. `_now()` is second-resolution, which the bound tolerates: the worker a restart replaces is by construction older than the restart replacing it.

**Still open, and a different bug:** a restart's brief can instead be *claimed* by the dying sidecar and stranded to a backstop. Tell them apart by `claimed_at` — see KNOWN_ISSUES.md.

## An agent session must never start without an identity — and the command we hand out must carry one (2026-07-14)

**`AIFY_AGENT_ID` is the single point of failure for ALL turn state.** Every path that can set or clear `working` is gated on it: the bridge's turn detector (`server.js` — `if (AIFY_AGENT_ID && …)`), the `Stop` / `UserPromptSubmit` / `PostToolUse` hooks (`if [ -n "$AIFY_AGENT_ID" ]`), and the session-store capture hook (keyed by agent id). The wrapper exports it only when the agent id is passed. So a session launched without one is a session whose status is **structurally unfixable**: the channel sidecar (which carries the id in its own config) still SETS `working` on an inbound wake, and nothing left alive can ever CLEAR it → latched `working`; once the backstop ages that flag out it reads `online` and can never show `working` again. Both halves, one cause.

**Why it hid for weeks.** The degradation is *invisible from every other angle* — the agent registers, messages, appears in `comms_agents`, and heartbeats normally. Nothing errors. `general-manager` ran this way for weeks; the DB cannot reveal it (you must read the bridge's **process env**), and it survives every bridge fix because the detector carrying those fixes never arms.

**The trigger was our own UI.** `resume_command` — surfaced by the dashboard as the operator's resume/takeover command — emitted `claude-aify --resume <id>` with **no `--aify-agent`**. Copying the command the product handed you produced an identity-less session. Meanwhile hermes had recovered its agent from a bare `--resume <handle>` since 2026-06-03, and its comment claimed *"same idea is wired into claude/codex"* — which was **false**, and that false comment is why nobody looked.

**Decisions.**
1. `resume_command` carries `--aify-agent <id>` for every wrapper runtime. A command we hand the operator must never be the command that breaks the agent. (It is a display-only string — no exec path — so this is safe to change.)
2. `claude-aify` mirrors hermes' recovery: on `--resume <handle>` with no agent id, ask the service which agent owns that handle (authoritative, and unlike the `/tmp` session store it survives a reboot), then fall back to the local store.
3. If the id is **still** unknown, the wrapper says so loudly (`NO AGENT ID: aify turn/status detection is DISABLED`). Anonymous sessions stay legal — a plain claude+comms session is a real use case — they just may never be *silent* again.
4. **Not fixable at runtime.** `comms_register` writes DB rows; `AIFY_AGENT_ID` is read once at bridge boot. Claude Code's in-app `/resume` picker swaps the conversation *inside* the same process and keeps its env. Only a relaunch repairs identity — `--resume` preserves the conversation, so the cost is a relaunch, not context.

**Codex has the same recovery.** `codex-aify` (aify-wrapper's `codex-aify.sh.in`) asks the service which codex agent owns a bare `--resume <handle>`, and prints `NO AGENT ID` when none does; it has no local session store to fall back to.

## Turn state is re-asserted from process truth in BOTH directions — KEEP-FRESH and KEEP-CLEARED (2026-07-13)

Edge-triggered turn events are necessary but not sufficient: turn state can also be written by paths the detector never observed (a hook, the channel sidecar), and an event can be lost. So the detector **re-asserts** what the process truth currently proves, on a cadence, in both directions: while the transcript/gateway proves IN-FLIGHT it re-POSTs `/turn-start` every 45s (KEEP-FRESH, so a server-side clear can't make a working agent read `online`); while it proves ENDED and the detector is not mid-turn it re-POSTs `/turn-end` every 45s (KEEP-CLEARED, so a stray `in_turn` the detector never saw start cannot latch `working` until the 30-min ceiling).

**This is not a time-based rule, and the distinction matters.** Nothing here infers a state from elapsed time — the *proof* (transcript tail structure / gateway session status) decides, and elapsed time only governs how often that same proof is restated. The rejected alternative was lowering the in-turn backstop, which would have been a genuine time-assumption (guessing a turn is over because it is old) and would have false-cleared long turns. Consistent with the project-wide rule: status is **PROVEN, not time-assumed**.

Safety: KEEP-CLEARED cannot false-clear a live turn (claude requires `classify(tail) === "ended"` — a live turn is never structurally *ended*; hermes requires a sustained gateway-idle read plus `!inFlight`; unknown/unreadable reads are no-ops), and `/turn-end` is idempotent and can never re-arm `working`. It does **not** rescue an agent-id-less bridge — that detector never arms at all (see the decision above).

## Turn hooks use each runtime's own events, and claude's PostToolUse re-asserts turn-start (2026-06-18)

`install.sh` wires the turn hooks on every install, not behind `--with-hook`. Each is a no-op in a
session without `AIFY_AGENT_ID` and `AIFY_COMMS_URL`.

- **claude** (`install_claude_turn_start_hook`, `install_claude_turn_end_hook`): `UserPromptSubmit`
  and `PostToolUse` post turn-start. `Stop` runs through `claude-stop-gate.js`, which drops a Stop
  fired while the transcript still shows the turn in flight. `SessionStart` with matcher `compact`
  and `StopFailure` post turn-end, and `PermissionRequest` posts blocked.
- **codex** (`install_codex_turn_hooks`): `UserPromptSubmit` starts, `Stop` and `Interrupt` end,
  `PermissionRequest` blocks and `PostToolUse` unblocks.
- **hermes** (`install_hermes_turn_hooks`): `pre_llm_call` starts, `on_session_end` ends, and
  `pre_approval_request` / `post_approval_response` bracket an approval. A turn that ends on an API
  error returns before hermes fires `on_session_end`, so it stays in-turn until the gateway turn
  detector or the 30-minute ceiling clears it.

**claude's `PostToolUse` turn-start is back, reversing the 2026-06-02 removal.** That change left
`UserPromptSubmit` as the only claude turn-start hook, on the premise that `turn_busy` stays set until
`Stop`. Two findings broke the premise: `UserPromptSubmit` does not fire for a channel-woken managed
turn, and `Stop` fires early or more than once within one logical turn (Claude Code issue 54360) and
around API retries, clearing the turn mid-work. `PostToolUse` cannot re-pin an idle agent, because it
fires only on a real tool call: a tool call after a `Stop` means the turn was not over. The bridge's
transcript detector (`claude-turn-end-detector.js`) still backstops both directions, and a missed
turn-end still self-heals at the single long ceiling. The reasoning is also in the comment inside
`install_claude_turn_start_hook`.

## No source decides where something is from a path typed into it

The operator, 2026-09-16: "we should never have C:/ paths. we never know where user installs anything.
everything should be dynamic in that sense. agent who installs should fill the dynamic gaps based on the
system, mb C:/ could be as example."

A location comes from the system that has it: an environment variable the OS sets (`SystemRoot`,
`USERPROFILE`, `SystemDrive`), the root this process is running on, the file's own location, or the
configuration an operator gave. What was found when the rule was written: an environment advertising no
root was handed `cd /d C:\Docker` -- this project's own directory on the machine the dashboard was written
on -- to every host that read it; codex' spawn cwd fell back to `C:\` and its Windows system root to
`C:\Windows`; a measurement script named one checkout; and aify-wrapper built codex' hook trust key from a
literal `C:\`, which is the wrong key on a host whose Windows is elsewhere.

An example a PERSON reads is allowed and says so on its line (`example path`). Two remain, both read
rather than used: the refusal naming the cwd form codex takes, and the hint in an empty roots box.
`service/tests/test_no_source_bakes_in_a_host_path.py` enforces it over Python and JavaScript through the
repo's own comment classifier, so a comment explaining a real Windows path stays legal;
`tests/no-source-bakes-in-a-host-path.test.js` does the same for aify-wrapper.

## Live-status cache is in-memory, not SQLite — and the service MUST stay single-worker (2026-06-18)

The recurring `database is locked` 503s are RESOLVED (commit `97a497a`, verified live: 0 locks, down from ~18/min steady-state and 137/min in the post-restart storm). The non-obvious choices:

**The root cause was that the live-status cache was a SQLite table written on the hot READ path.** `agent_live_state` held *derived* agent status — a pure cache, recomputed from scratch on restart — yet it was refresh-WRITTEN on every dashboard poll. With a connection-per-request, single-writer SQLite, those constant status-refresh writes were the write storm that produced the lock contention; worse, the constant status READS kept the WAL from ever checkpointing, so it bloated to 41–83MB → slow commits → more lock windows. It was a cache masquerading as durable state, on the busiest path in the service.

**The fix: the live-status cache now lives in a process-global in-memory dict (`_LIVE_STATE_CACHE` in `service/reconcilers/status_cache.py`).** Reads serve from memory — ZERO DB writes on the hot read path, so a read can NEVER take SQLite's write lock — and with the read-path writes gone the WAL checkpoints normally and stays small (~5MB). The `agent_live_state` TABLE is RETAINED for schema compatibility but is no longer read or written on any path (vestigial).

**SINGLE-WORKER IS NOW A HARD REQUIREMENT.** The cache is PROCESS-GLOBAL and is only correct because the service runs as exactly ONE uvicorn process / one event loop. (The `aify-comms-dashboard-next` container only PROXIES to it — it never opens the DB.) If the service is EVER scaled to multiple workers, this in-memory cache MUST move to a shared store (Redis) or use sticky routing; otherwise different workers would serve divergent status. Do not add `--workers > 1` / multiple uvicorn processes without first relocating the cache.

**Trade-off: the cache is lost on restart — accepted, because the startup reconcile warms it before serving.** A cold process recomputes the live state on boot, so a restart re-derives rather than reads stale rows.

**Belt-and-suspenders (commit `581341d`): the read endpoints degrade gracefully under a transient lock.** `GET /agents`, `GET /agents/{id}`, and `GET /sessions` catch a transient `database is locked` and serve the cached data instead of returning a 503.

**Reconciliation with the older attempts.** In-process write-serialization was tried TWICE and abandoned both times (it worked in steady state but serialized the read-path's 29-row status writeback into a post-restart timeout → empty dashboard). The two prior entries below — "Coalescing terminal writes + `busy_timeout`" and the original lock-DOS analysis — addressed a *different* load source (a runaway flickering console's ~80–94 output POSTs/sec) and remain valid for terminal output; they were never the steady-state lock cause. The steady-state + post-restart lock storm is what the in-memory cache fixes, and it is the durable fix (no serialization, no timeout tuning).

**Remaining headroom (NOT yet done).** Heartbeat `last_seen` and turn-state still write SQLite at low frequency (they did not lock in testing). Stages 2–3 of `docs/superpowers/plans/2026-06-18-in-memory-hot-state.md` move those to memory too for much-higher agent counts.

## Read GET endpoints must not run repair-WRITES on the poll path (2026-06-29)

A second, distinct source of `database is locked` + idle-CPU churn (separate from the cache write-storm above): several **`GET` list endpoints ran maintenance repairs that WROTE on every dashboard poll**. With a connected fleet (~12 bridges → ~40+ req/s, terminal output ~10/s), each such read opened a write txn (a table scan + commit) that serialized behind the terminal-output writes under WAL — the top `SLOW-REQ` offenders were all these write-on-read GETs. Diagnostic middleware in `service/main.py` (logs `SLOW-REQ`>1s / `DB-LOCK` / 5xx) surfaced this; removing the read-path writes dropped slow-requests ~197→~2 over 3 min.

**The rule: a GET is a pure read unless its repair affects the correctness of THAT response.** Apply it as follows:

- **Made pure reads (repair moved to / already in the 60s reconcile loop):** `GET /spawn-requests` (orphan/failed spawn-request cleanup → reconcile), `GET /dispatch/runs` and `GET /stats` (`_repair_unusable_active_runs` is redundant — it already runs in reconcile AND on every `GET /agents` poll). These tolerate ≤60s repair lag (spawn-failure detection; a diagnostic runs/stats list).
- **KEEP their read-path repairs (do NOT move to reconcile):** `GET /agents` (`_repair_unusable_active_runs` drives the roster run/agent status the operator watches live) and `GET /sessions` (`_repair_superseded_recovering_sessions` / `_repair_current_session_freshness` / `_repair_terminal_session_consistency` fix the console/terminal binding shown in that very response — a 60s lag would surface a just-stopped terminal as still-attached). These repairs no-op when nothing needs fixing, so steady-state polls don't write.

So before adding a repair call to any GET handler, ask whether the caller needs the corrected state *in this response* or merely *eventually*. Eventually → reconcile loop. The residual CPU after this fix is inherent fleet load (request volume scales with live-bridge count + their poll intervals: `AIFY_DISPATCH_POLL_MS` 3s, `AIFY_TERMINAL_CONTROL_POLL_MS` 800ms), NOT a bug — there is no runaway loop and no pathologically slow endpoint (`/usage` + `/usage/consumption` serve from the in-memory `_USAGE_CACHE`; the new dashboard's `loadAnalytics` is throttled to 12s).

## Claim endpoints are long-poll, not short-poll (2026-06-30)

The bridges discover work by polling "is there anything for me yet?" endpoints —
`/dispatch/claim` (3s), `/terminals/controls/claim` (800ms), `/spawn-requests/claim`,
`/environments/controls/claim`. With ~12 live bridges that short-poll is the bulk of the
service's ~40 req/s (each poll opens a SQLite connection; `/dispatch/claim` takes a
`BEGIN IMMEDIATE` write lock every attempt). Heartbeats stay periodic (absence-of-signal
IS the signal); terminal-output POSTs are already event-driven; the claims were the one
class that *should* be on-demand. See KNOWN_ISSUES / the read-path-write entry above for
the related GET fix.

**Design (`service/longpoll.py`).** A lock-free per-scope notification bus + a `longpoll()`
helper. Each claim handler's body is reused verbatim as a `_*_once` per-attempt function;
the route wrapper calls it, and if the result is EMPTY and the client sent `waitMs>0`, it
awaits a `notify()` (fired on the enqueue path) and retries until work, disconnect, or the
budget elapses. **Claim semantics are unchanged** — calling `_*_once` repeatedly server-side
is identical to the bridge calling it repeatedly over HTTP; only an empty response is held.
A per-iteration fallback (= the legacy poll interval) bounds latency even if a `notify()` is
ever missed, so a missed enqueue hook can only degrade to today's behaviour, never lose or
further delay work. That property is what makes it safe to ship incrementally.

**Backward compatible.** `waitMs` defaults to 0 (legacy immediate return), so the server
half deployed before any bridge changed, with zero behaviour change for old bridges.

**Bridge side (`AIFY_CLAIM_WAIT_MS`, default 20000; 0 disables).** Bridges send `waitMs` +
a longer per-call HTTP timeout (must exceed the hold or the bridge aborts mid-hold and trips
its failure counter; server caps the hold at `longpoll.MAX_WAIT_S`=25s — kept BELOW the bridge's
~28s claim HTTP timeout so the server always returns first, see the contention section below). Two correctness
guards: (1) `runDispatchLoop` iterates its agents SEQUENTIALLY, so the dispatch claim
long-polls ONLY on a single-agent bridge (`soloAgentBridge`) — a multi-agent env-bridge
keeps short-poll so one idle agent can't delay the others; (2) only the first claim of each
drain-batch long-polls. `/dispatch/controls/claim` stays short-poll — it runs only DURING an
active run (not idle volume) and governs steer/interrupt responsiveness. Activating the
bridge half needs an `install.sh` re-run + wrapper restart (the native-copy rule). Validate
with a two-session live round-trip (see CLAUDE.md "Testing a change").

## Claim probes fast-fail; writes retry the lock before 503 (2026-07-01)

Two contention behaviours, on two different paths, both keep transient SQLite write-lock
contention from surfacing as an error.

**Claim probes fail FAST (`6eb3263`).** Every connection has `busy_timeout=5000`, so a claim's
`BEGIN IMMEDIATE` could block up to 5s waiting for the write lock. `longpoll()` only checks its
wait deadline at the TOP of the loop, so a final per-iteration attempt started near the ~20s
deadline could camp ~5s on the lock and push the whole request past the bridge's ~28s HTTP timeout
("claim timed out after 28000ms", recovering next poll — observed on a busy host). Fix: claim
probes are idempotent + retry-safe, so they open with a SHORT busy_timeout
(`db.get_db(busy_timeout_ms=...)`, `SQLITE_CLAIM_BUSY_TIMEOUT_MS=1200`) — a contended attempt
raises "locked" in ~1.2s → the existing `lock_result` empty shape (200) → retry next poll. Caps
the long-poll's worst-case overshoot to ~1.2s past the deadline. `MAX_WAIT_S` was also lowered
30→25 (below the 28s client timeout). Applies to all 5 claim `_*_once` fns.

**Other writes RETRY before 503 (`d069f51`).** A non-claim write (notably `comms_send` during a
heavy multi-agent burst) that can't grab the lock within `busy_timeout` raised "database is
locked", which `JsonApiRoute` turned into a 503 (poisoning callers/tests). The route handler now
retries on a lock/busy error (3 retries, 0.1/0.25/0.5s backoff) before surfacing 503. Safe because
a lock error is raised at `BEGIN IMMEDIATE` — before any commit — so re-running the atomic
single-transaction handlers doesn't double-write, and FastAPI caches the request body so the re-run
re-reads it. Reads never take the write lock, so they never reach this path. A burst is absorbed by
a retry; only a sustained overload past all retries still 503s (correct backpressure). NOT a
write-queue — if sustained contention ever becomes real, serialize writes through one task
(deliberate architecture change), don't bolt retries on top. **Both are server-side: a host running
its own service must `git pull && docker compose up -d --build`.**

## Console replay uses a server-rendered screen snapshot, not the raw byte log (2026-06-30)

Managed-agent consoles scrambled (both dashboards, persisted across refresh). The service
stores each PTY's **raw byte log** (trimmed to ~64KB) and the client replayed it into a fresh
xterm. A full-screen TUI's byte stream (claude/codex Ink UIs) is meant to drive a LIVE screen
at a FIXED size via cursor-positioning; replaying the accumulated log — which starts mid-screen
after the trim, sometimes mid-escape — overlaps every historical draw into garbage, worse at a
different width. Refresh re-replayed the same log, so it never recovered. (Hermes never had this:
its TUI renders through the gateway's own correctly-sized renderer/iframe, not a replayed log.)

**Fix (`service/terminal_snapshot.py`).** On attach/refresh the client passes its grid size;
`GET /terminals/{id}?cols=&rows=` replays the raw log through a headless VT emulator (`pyte`)
sized to that grid and returns a clean, self-contained ANSI paint of the CURRENT screen as
`snapshot`. The dashboard writes that (after `term.reset()`) instead of the raw log; **live
deltas still stream raw** to the client xterm. This also fixes the per-viewer size mismatch
(each viewer renders at its own width) and the mid-escape trim corruption.

**Refinement — never render NARROWER than the source (2026-07-01).** A *resident* wrapper mirrors
the operator's real terminal, which is often much wider than the dashboard pane and whose native
width we never store (`terminal_sessions.cols` is 0 for residents). Rendering the wide log at the
narrow pane width wrapped/mangled every full-screen-TUI line (the "gappy / bugged console"). Now
`terminal_snapshot.infer_source_width()` replays the log at a generous probe width and takes the
furthest column any cell reaches (a TUI draws a full-width frame) = the source width; the endpoint
renders at `max(viewer, inferred)` and returns `renderedCols`/`renderedRows`. The dashboard widens
its xterm to `renderedCols` and scrolls the pane horizontally (`.console-wide-mirror`) instead of
re-wrapping. **Managed** terminals are drawn at the size the dashboard set, so inferred≈viewer and
behaviour is unchanged.

**Why it's safe + performance-safe.** It runs ONLY on attach/refresh (a rare, bounded, one-shot
parse over ≤64KB), never on the per-frame streaming path — so no per-frame cost. It is offloaded
to a thread executor so the parse never blocks the single event loop. `pyte` is an OPTIONAL
dependency: `render_snapshot` returns the raw log unchanged if the import fails or the parse
throws, so the console can never break on it. Continuous server-side emulation (feeding every
frame) was rejected — `pyte` is synchronous pure-Python and full-screen TUIs are high-byte-rate,
so it would burn CPU and block the loop; lazy on-attach is both safe and sufficient.

## The service answers one console dialog, and never a resume menu

`service/api_core/console_prompts.py` reads a managed console's rendered screen, reached from
`_answer_console_prompt` in `service/api_core/terminal_output.py` on every output append, and decides
whether the worker is parked at a dialog the service should answer. The service decides and the host
types: the answer goes out as an `input` terminal control with `requested_by="console-prompt"`, and
the rule that fired is logged.

**It answers exactly one dialog**: the development-channels acknowledgement that
`--dangerously-load-development-channels` raises on a claude worker's first launch (rule
`dev-channels-accept`). Unanswered, that dialog leaves a worker that registers `online` and claims
nothing. The rule matches the dialog's own question line, and only while that line holds the cursor;
matching the flag name instead is how the old bridge came to press Enter into a resume menu, because
the flag appears in every worker's boot output.

**A resume menu is refused outright.** While `Resume from summary` or `Resume full session` is on
screen, no rule answers anything: the menu's highlighted default summarises (compacts) the whole
session, and a wrong keystroke there cannot be undone. So compaction and resume dialogs are not
auto-answered, and a managed claude that reaches one waits there (KNOWN_ISSUES.md). Each rule answers
once per terminal (`should_answer`), because a loop pressing keys at a screen it cannot change looks
exactly like one that is working.

There is no setting and no kill-switch. The `console_auto_confirm_claude_*` keys are in `RETIRED`,
and the bridge-era switches `AIFY_NO_AUTO_ANSWER` and `AIFY_AUTO_CONFIRM_COMPACTION` are read by
nothing.

## Dashboard Next is the only dashboard (2026-07-15; supersedes 2026-06-30)

The operator explicitly retired the legacy monolith. `service/new_dashboard/` on `:8801` is the
only dashboard implementation; `service/dashboard.html` and its legacy-only tests are removed.
The API root plus `/api/v1/dashboard{,/dispatches}` remain compatibility redirects so existing
bookmarks and `comms_dashboard` calls converge on Dashboard Next rather than breaking. Shared
behavior still belongs server-side where appropriate, but client changes are made only in
`service/new_dashboard/`.

## Reply reminders preserve the original conversation identity (2026-07-15)

An overdue reminder is delivery machinery, not a new speaker and not a new contract. The
service therefore emits it **from the original requester's agent id**, to the original target,
with `type=info` and `in_reply_to=<original-message-id>`. Its body directs the target to send a
`type=response` message back to that requester with `inReplyTo` set to the original id. That
response records the result and completes the original run even if the original run was still
queued; otherwise the already-answered request could later be delivered again. Historical
reminders stored as `from_agent=dashboard` remain historical evidence and are not rewritten.

## Managed-hermes gateway re-ensure is bounded by a reset-on-recovery crash-loop budget (2026-07-11)

`maybeReEnsureGatewayHost` (blast-radius fix, #237a) respawns a dead gateway host on every delivery poll so a single agent self-heals without a bridge restart. But it had **no ceiling**: a gateway that BINDS-THEN-DIES — a TUI-build failure (`Missing script: "build"` on hermes drift), an operator `hermes update`/`dashboard --stop`, or a hermes/GLM account with no API balance — gets respawned every `POLL_MS` forever, each respawn a `hermes.exe` the reapers must then clean (the proliferation / headless-orphan class). **Decision (surfaced by reading Traycer's `host-health-monitor`, whose `MAX_AUTO_RESPAWNS_WITHOUT_RECOVERY = 3` counter is reset by a successful probe):** cap consecutive no-recovery respawns at `MAX_REENSURE_WITHOUT_RECOVERY = 3`; a **live ws connect** (the strongest reachability proof, not just an index 200) resets the budget for a future episode; exhausting it stops the respawn and falls through to the existing `reportGatewayDeadOnce` resident-lost path (which self-corrects the agent off `available` so the dispatcher stops sending). The arithmetic is a pure `nextReEnsureBudget()` helper (unit-tested); behavior changes ONLY in the pathological binds-then-dies case — a gateway that recovers restores full budget. This is the respawn half of the guard our gateway-liveness *probe* already had on the detect half (`DEFAULT_GATEWAY_PROBE_THRESHOLD`). Bridge change — deploys on `install.sh --client hermes` + wrapper restart.

## Managed-hermes turn-start is scoped to dispatched turns; post-turn background gateway "running" is NOT a turn (2026-07-10)

The managed-hermes gateway turn detector (`hermes-gateway-turn-detector.js`) faithfully reports the gateway's own `session["running"]` truth: `working` → `/turn-start`, sustained idle → `/turn-end`. But hermes (notably on gpt-5.6-sol) runs **post-turn background model work** — self-improvement / memory update — AFTER a dispatched turn completes cleanly. That work also sets `session["running"]=True`, so the detector faithfully fired a second `/turn-start` and the agent flapped to `working` while idle-to-the-user (live-reproduced 2026-07-10). `derive()` correctly trusts `turn_busy=1` as "executing a turn," so neither component was wrong in isolation — the gap was **semantic**: background housekeeping is a real gateway turn but not user-facing dispatched work.

**Decision:** the detector's `/turn-start` (edge AND working-refresh keep-alive) is now GATED by an optional `shouldFireTurnStart` predicate. Managed hermes passes `() => inFlight.dispatchTurnOpen === true` — a credit SET on a successful delivery and REVOKED by the detector's own turn-end. Turn-END is never gated (a clear is always safe). *Why a dedicated credit rather than the existing `submittedAt`/`completed`:* those are maintained by the re-pulse probe, which STOPS at `REPULSE_WINDOW_MS` (~15min), so a >15min turn would leave them frozen and the flap would return for long turns; the detector's turn-end fires regardless of duration, so a credit it revokes tracks turn boundaries far better than the 15-min-capped fields. *Why this doesn't under-report normal real turns:* a dispatched turn shows `working` INSTANTLY via the claim-time `reportTurnBusy` + the `makeInFlightPulse` beat — the detector start was only a redundant backstop, now correctly scoped. *Two accepted residual under-reports* (benign; see KNOWN_ISSUES for detail): an operator TYPING into a managed console (no delivery credit), and the resumed tail of a >15-min turn that had a ≥9s mid-turn gateway-idle gap (credit revoked at the gap, probe already stopped). Both are strictly better than the flap; gating in `derive()` was rejected because it reintroduces the flap for >15-min turns and breaks resident/typed work. *Resident residual (accepted):* the default predicate is always-fire, so a resident hermes (human-typed turns, no delivery signal) keeps the old behavior and could still flap on post-turn background — there is no local delivery signal to gate a resident on, and the managed fleet is where the flap matters. Deploy is a bridge change (`install.sh --client hermes` + env-wrapper restart).

## Status is proof-based: no time-decay, no engine flag (2026-06-18)

The status system was rewritten to be **PROVEN, not time-assumed** — the conclusion of many incremental patches that had accreted into a confusing 8-state model with multiple minute thresholds. The non-obvious choices, superseding the 2026-06-04/06-17 entry below:

**The vocabulary is whatever `VALID_STATUSES` in `service/status_engine.py` declares, and one table says what each state means and what to do about it: "Status Meanings" in [`.claude/skills/aify-comms/references/operations.md`](.claude/skills/aify-comms/references/operations.md).** The 2026-06-18 rewrite set six (`working` / `online` / `available` / `blocked` / `offline` / `stopped`); `shell`, `misconfigured` and `starting` were added since. The two time-decay states were DROPPED. `idle` (an `online` worker gone quiet past a minute threshold) is gone — a long-quiet live agent simply stays `online`, which operators already rely on as "ready for queued work". `stale` (resident-only, bridge lease past ~150s) is gone — a resident whose bridge heartbeat lapsed or that has no usable wake handle (`*-missing-handle`) now reads `offline`. *Why:* both labels ASSUMED a state from elapsed wall-clock time rather than proving it, which is exactly the class of inaccuracy operators kept reporting ("shows idle but it's working", "shows working but it's done").

**The `*-aify` wrapper is the source of truth; aify-comms reflects it and only ADDS what the wrapper can't know.** The wrapper signals turn-start → `working`, turn-end → `online`, awaiting-input → `blocked`, and beats a liveness heartbeat every ~30s. aify-comms reflects those verbatim and adds only: `offline` (heartbeat gone), `available` (managed, env reachable, no live worker — boots one on send), `stopped` (operator hard-disable). `offline` ≠ `stopped` is kept deliberately: offline is "we lost the signal", stopped is "operator disabled it".

**No minute thresholds. Two liveness windows (managed vs resident), honestly.** `idle_minutes` (5) and `offline_minutes` (30) were removed from settings. Liveness uses TWO windows, intentionally split by path: **`agent_liveness_seconds` (default 90 = 3× the uniform 30s heartbeat)** governs the MANAGED offline gate (a missing heartbeat reads `offline`) and the live-state cache refresh horizon; **`resident_lease_seconds` (default 150)** governs RESIDENT bridge freshness (`_resident_bridge_is_fresh`) — a resident counts as live until its bridge lease lapses at 150s. The longer resident window is deliberate: idle residents don't beat as often as a managed worker's continuous loop, so a tighter window would flap them `offline`. `offline` is also instant on a clean wrapper disconnect (`resident-lost`), so both windows are only the fallback for an unclean drop. The `TURN_BUSY_BACKSTOP_SECONDS` in-turn ceiling is KEPT — it is the dropped-turn-end safety net (a gateway-less resident hermes has no end signal), not a time-decay state.

**`derive()` is the sole authority; the `status_engine` flag was removed.** The dual-engine machinery (`status_engine: old|new`) and the legacy per-request `agent_turn_state`/`turn_busy`-window cascade are gone. `service/status_engine.py` `derive()` over `agent_status_state` is the one served derivation. *Why no fallback flag now (the 2026-06-04 entry kept one):* the event-driven engine has been the live default and validated since the 2026-06-17 flip; carrying a dead second engine was cruft that made the system harder to reason about, which was itself part of the problem being fixed.

## Status engine v2 is event-driven, flag-gated, and LIVE; derive() is pure; settings are cached (2026-06-04 / 06-05)

> **SUPERSEDED 2026-06-18** by the "Status is proof-based" decision above. The `status_engine`
> `old`/`new` flag was **removed** — `derive()` is now the unconditional sole authority, there is
> no fallback setting, and the vocabulary dropped to **6 states** (`idle`/`stale` were time-decay
> artifacts and are gone). The flag/dual-engine/8-status details below are kept for history only;
> the pure-`derive()` mechanics and the StatusInputs-byproduct/settings-cache reasoning still hold.

The real-time, event-driven status engine (`docs/superpowers/plans/2026-06-04-status-event-engine.md`) shipped. The non-obvious choices:

**The new engine is the DEFAULT (`status_engine="new"`, Phase I flip 2026-06-17); `old` remains a reversible fallback setting.** `DEFAULT_SETTINGS["status_engine"] = "new"` (`api_v2.py`) — a fresh install now gets the event-driven engine. The flip happened only after the old→new divergences were closed (env-resolution parity, `blocked` from the console hint, booting-console→`online`, resident `*-missing-handle`→`stale`, liveness-gated `working`); `idle` is intentionally NOT produced (`online` is the effective ready state). Under `new`, the served status is `derive(...)` (the pure engine in `service/status_engine.py`) for every non-manual agent; manual statuses (`stopped`/disabled) short-circuit it. Turn transitions push the derived status to both dashboards in real time. *Why a flag, not a hard delete of `old`:* keeping `old` selectable lets a deployment fall back instantly (a one-line setting, no deploy) if a regression appears. See `docs/superpowers/plans/2026-06-17-status-accuracy-remediation.md`.

**The 8-status vocabulary is UNCHANGED (online/available/idle/working/blocked/stale/offline/stopped).** v2 changes how `working` is decided, not the labels. `working` is set by turn EVENTS into `agent_status_state.in_turn` and `derive()` reads that sub-state; `awaiting_input + in_turn` → `blocked`, `in_turn` → `working`.

**`working` now feeds for ALL runtimes via the `/heartbeat` `turnBusy` field, not just hooks (Fix A, 2026-06-05).** The dispatch lifecycle pulses `/heartbeat turnBusy=true/false` for managed runtimes (hermes/codex/pi/opencode) and claude channel-woken turns, but that field only ever wrote `agent_turn_state` (the OLD engine) and never `agent_status_state` — so under `new` those turns showed online/idle MID-turn. The heartbeat handler now also calls `_apply_status_event(turn_start)` when `turnBusy=true`, and `_apply_status_event(turn_end)` when `turnBusy=false` *inside the same bridge-ownership guard* that gates the `turn_busy=0` write (a stale/superseded bridge can never wipe a live turn's `in_turn`). It is flag-agnostic at the write layer (only the `new` read path consumes `agent_status_state`, so it is a no-op under `old`) and idempotent with any resident turn-start hook.

**`in_turn` has a 30-min staleness backstop (Fix B, 2026-06-05).** The OLD engine clamps a stuck `working` via `TURN_BUSY_BACKSTOP_SECONDS`, but the NEW engine had NO ceiling on `in_turn` — so an agent with a turn-START signal but a DROPPED/absent turn-END (e.g. resident hermes, which has a start hook but no end hook) would latch `working` forever. `_gather_status_inputs` now treats `in_turn` as ended once the `agent_status_state.last_event_at` is older than the same `TURN_BUSY_BACKSTOP_SECONDS` ceiling. **The SAME clamp is mirrored in `_compute_live_status_cache`'s `StatusInputs` byproduct (M-B, 2026-06-05)** — that byproduct is the SERVED path under `new` and previously read `in_turn` raw despite promising exact parity, so a dropped turn-end could latch `working` on the served path while the authoritative `_gather_status_inputs` cleared it. Now both paths clamp identically; the worker-gated console lease ORs in only after the clamp (its own short TTL can't resurrect a truly-stale turn).

**CPU regression fix: derive from the StatusInputs BYPRODUCT, never re-gather.** A naive `engine_status()` call would re-run the expensive `_gather_status_inputs` double-gather (an observed ~10x idle-CPU regression on the first flip). Instead `_compute_live_status_cache` assembles a `StatusInputs` once and stashes it as `cache["status_inputs"]`; the flag-branch calls `derive(cache["status_inputs"])` — `derive()` is a PURE function of its inputs, so it yields the same value with no extra gather. Paired with an in-memory `_load_settings` cache (`_SETTINGS_CACHE`, 5s TTL, invalidated on write, bypassed under pytest): `_load_settings` is on ~55 hot call sites (dispatch/claim, heartbeat, status compute) and re-reading + JSON-parsing the settings table each time was a measurable chunk of poll-load CPU.

## Managed `offline` is reserved for disabled/unreachable-env; cross-platform install + PowerShell hermes parity (2026-06-04)

Commits `ed44b60` (status), `0466722` / `b0f89ca` / `b9f80d5` / `fdf1607` (install + PowerShell wrapper), `327931c` / `5203bc1` / `edfda1b` (dashboard). The non-obvious choices:

**A managed agent's `offline` is decided by env reachability and policy, NEVER by losing live-session ownership.** A managed agent is `offline` only when disabled/stopped or its owning environment bridge is unreachable. When its prior worker dies, it leaves an orphaned non-live session row whose owner bridge != the current env bridge — and the generic "env bridge no longer owns the active session" branch in `_compute_live_status_cache` (correct for **resident** agents, whose liveness IS their own bridge) was demoting such a managed agent to `offline` even though its env is online and it is lazy-autostartable. *Fix:* gate that branch to non-managed sessions. *Why this is the right altitude:* managed `offline` is already fully determined by the env-reachability branches above it (including the `3ca464a` owning-env-bridge gate), so a reachable-env managed agent should fall through to the base `available` derivation and start a fresh worker on the next send — the whole point of the persistent-identity / lazy-autostart model. Ownership of a specific dead session is irrelevant to whether a managed identity is reachable.

**The install bridge-copy fallback dereferences symlinks because Windows Git-Bash can't create them.** Linux/WSL/macOS use `rsync -a` (preserves the `node_modules/.bin` shims). The non-rsync fallback now copies with `cp -RL` (write symlink targets as plain files) and prunes dangling symlinks first. *Why:* on Windows Git-Bash/MSYS (`git core.symlinks=false`, no winsymlinks privilege) `cp -R` fails to recreate POSIX symlinks and, under `set -euo pipefail`, aborts the whole install before any wrapper is written; an orphaned npm atomic-install temp `.bin` link triggers the same abort. The only symlinks in the tree are `.bin` shims the bridge runtime never uses, so dereferencing them is functionally identical and makes the install cross-platform-robust.

**The PowerShell hermes wrapper relaxes `ErrorActionPreference` around native calls and re-exports the gateway URL.** PS1 is the wrapper Windows actually runs, and it had drifted from the bash branch: it never re-exported `AIFY_HERMES_GATEWAY_URL` (so the in-session bridge registered with an empty `gatewayUrl` → `hermes-missing-handle`) and still pinned the retired synthetic `aify-<agentId>` session. It also died on startup because under `$ErrorActionPreference='Stop'` PowerShell 5.1 escalates ANY native command's stderr to a terminating `NativeCommandError` (even with `2>$null`), and `resolve-session` logs progress to stderr. *Fix:* port the native-session-id model into PS1 (re-export gateway URL+token, resume the real native id, drop the synthetic pin) and set `ErrorActionPreference='Continue'` (function-scoped) around the best-effort `resolve-session` calls and inside `Invoke-HermesRuntime`, so neither the resolver nor the interactive TUI's own stderr can kill the wrapper. *Why function-scoped, not global:* PowerShell preference variables are function-scoped, so relaxing it locally keeps `Stop` semantics everywhere else in the wrapper while letting the two known-noisy native calls survive.

**The Sessions page is agent-centric and both Chat + Sessions filter by a per-status multiselect.** The Sessions page now renders one row per registered agent (live status + current/most-recent session, or "no active session") instead of raw session rows, so offline/available agents — whose sessions are quiet stopped/ended rows — are visible at all. The old binary "Hide offline" / "Show deleted" / "Show ended/debug sessions" toggles are replaced by a shared Statuses ▾ checklist (per-status buckets, All/None/Live-only presets, separate localStorage keys per page; first run migrates the retired keys). *Why:* the row-per-session model structurally hid the exact agents an operator most needs to find (an idle/stopped agent has no live session row), and two binary toggles couldn't express "show me just blocked + stale". One bucket-per-presence mapping (`statusBucketForPresence`) drives both filters so Chat and Sessions agree.

## Lifecycle verbs are minimal; session status is DERIVED; pi/opencode are managed-only on switch (2026-06-03, comprehensive-cleanup)

Phase 1-3 of `docs/superpowers/plans/2026-06-03-comprehensive-cleanup.md` (commits `13d3821` switch+lifecycle, `9896d5a` state-model). The non-obvious choices:

**The session lifecycle is a minimal, non-duplicate verb set; byte-identical aliases were removed.** `recover` and `resume` on `POST /sessions/{id}/control` were byte-identical to `restart` and had no UI caller, so they were dropped (the `next_status` map collapsed to `restart→restarting`). The canonical verbs and their precise meaning: **Spawn** = fresh managed backing, no resume; **Stop** = halt the running backing, keep spec/handle/identity, reversible via Restart; **Restart** = re-spawn and RESUME native context (`resume_policy=native_first`, carries `session_handle`); **Reset (fresh context)** = re-spawn discarding native handle/state (`resume_policy=fresh_context`; was the confusingly-named "Recreate"); **Resume wake** = re-enable wake/dispatch for a stopped RESIDENT agent with no spawn (`POST /agents/{id}/control` action=`resume`, deliberately kept separate from the session-control endpoint); **Pause for CLI** = hand session ownership to the terminal, return via Restart; **Switch to managed/resident** = ownership flip (see below); **Set handle** = operator repair of the native resume target; **Interrupt/Steer** = run-level; **Remove** = tombstone the identity; **Kill bridge/Forget** = environment-level. *Why:* operators couldn't tell `restart` from `recover`/`recreate`; two of those were dead aliases and one ("Recreate") hid the fact that it destroys native context. Collapsing aliases and renaming to say what each verb does (Reset *fresh context*, danger-tiered amber distinct from red Remove) removes the ambiguity without changing any real behavior.

**resident↔managed switch is safe: pi/opencode are managed-only, and resident→managed carries the native handle.** Full-duplex (both modes) is supported only for the runtimes with a real multi-client resident surface — claude-code, codex, hermes. For **pi and opencode** resident is presence/debug metadata, NOT live-wakeable, so `managed→resident` is now **rejected** (`switch_agent_session_mode` guards on the adapter's `supports_resident`; the dashboard hides their "Switch to resident" button) instead of silently producing an undeliverable presence-only agent. This is the operator-facing surface of the same asymmetry documented in "Current managed/resident runtime shape (2026-05-27)". `resident→managed` now carries the agent's current `session_handle` into the managed-warm coldstart spawn (`_coldstart_spawn_request_for_dispatch`), so the managed worker RESUMES the same codex thread / hermes gateway / claude transcript — the coldstart INSERT previously wrote `session_handle=''` and the worker started a FRESH native session, losing context (the dedicated restart path already carried it). Per-agent chat always carries over (keyed per agent, not per session). An advisory warning fires when binding a native handle a *different* live agent already owns. *Why:* the old silent footguns (a managed→resident flip that bricked delivery; a resident→managed flip that silently dropped native memory) both looked like the switch "worked" until the next dispatch failed.

**resident↔managed is OPERATOR-ONLY: dispatch NEVER auto-cold-starts a managed worker for a `session_mode='resident'` agent (2026-07-06).** The send-path/backstop cold-start (`_coldstart_spawn_request_for_dispatch`) returns early — before any spawn — when the target's canonical mode is `resident`, regardless of whether its resident bridge is fresh or disconnected. Both resident and managed claude deliver via `claude-channel.js`, so a channel dispatch to a resident is claimed by the RESIDENT session's own sidecar; auto-spawning a managed worker instead forks a **duplicate identity beside the live resident** (operator-reported "2 aicm-lc-managers": a reply cold-started a managed twin). Auto-switching a *disconnected* resident is equally wrong — it SPLITS delivery, so replies land on the managed twin while the resident (on reconnect) still sends. The guard sits at the top of the shared coldstart helper, so it protects every caller (send-path `51df58c`, the queued-run backstop, and the env-recovery channel replay `#238`); a genuine `managed` recipient with no live worker still cold-starts normally. A deliberate operator **Switch to managed** flips `session_mode='managed'` BEFORE any cold-start, so it never blocks an intentional transition. *Why:* resident↔managed ownership is a manual, operator-owned decision (see the switch-safety entry above); dispatch must never change an agent's ownership model behind the operator's back.

**`/messages/send` idempotency is enforced by a DB UNIQUE index, NOT the upfront SELECT (2026-07-08, #240).** An optional `clientNonce` makes a send retriable: a retry with the same `(from_agent, client_nonce)` collapses to the original message instead of double-sending, so the bridge can safely retry a send that hit a transient socket error (previously it DROPPED such sends, stranding owed replies). The handler has an upfront SELECT-by-nonce as a fast path, but that alone is **not** sufficient — under a concurrent retry (the client aborts at ~20s and retries while the first request is still mid-handler on the single event loop) both requests SELECT-miss across the wide `await` gap and both insert. The atomicity source is therefore a **partial UNIQUE index `(from_agent, client_nonce, to_agent) WHERE client_nonce != ''`** plus `INSERT OR IGNORE`: a raced duplicate is rejected at the DB, and `rowcount == 0` for a nonce'd send means "lost the race" → return the original `messageId`, create NO dispatch runs. *Two subtleties a future edit must preserve:* the index MUST include `to_agent` (a legit multi-recipient send writes one row per recipient with the SAME nonce — keying only `(from_agent, client_nonce)` would reject all but the first recipient); and the `WHERE client_nonce != ''` clause keeps the empty-nonce default (all legacy + nonce-less sends) out of the index so they insert freely, exactly as before. Do not remove the index thinking the SELECT covers it.

**Channel offline-replay inserts a DEDICATED run and never merges (2026-07-08, #238).** `_replay_undelivered_channel_messages_on_env_recovery` (60s reconcile) re-delivers a channel post that was stored-only because the member's env was offline at send time, keyed on the member's fanout `message_id`; its idempotency watermark is `NOT EXISTS(dispatch_runs WHERE message_id = fanout_id)`. It calls `_create_dispatch_runs(..., allow_merge=False)` — the merge path (`_find_mergeable_queued_run`) folds a dispatch into an existing queued run but deliberately KEEPS that run's original `message_id` ("first item"), so a merged replay would leave its own fanout id on no run, the watermark would stay true, and the sweep would **re-replay it every 60s, appending the body until the buffer cap**. The replay must own a run keyed on its own message_id. *Why `allow_merge` and not a replay-only insert:* the guard lives inside the one shared `_create_dispatch_runs` so the normal send path keeps merging (its intended pile-up avoidance) while only the replay opts out.

**A delivered require_reply run whose worker turn DIED is FAILED by reconcile, not left `delivered` forever (2026-07-10).** A managed hermes turn that dies to a model-429, a mid-turn interrupt, or a stall never sends its reply and never emits a clean turn-end — so the turn-end→auto-mirror close (`managed_reply_capture_fallback`, default on) never fires and the run sits `delivered, require_reply=1, result_message_id=''` indefinitely. Downstream that reads as "the agent is idle / ignoring the contract" (project-s-manager live repro: sc-architect's 3 runs all model-429'd before any work; project-s-tester's turn interrupted mid-work — his comms_sends that COMPLETED did land, confirmed server-side, so it's a dead-turn accounting gap, not a delivery drop). `_fail_stranded_delivered_reply_runs` (60s reconcile, before `_sweep_unmirrored_failed_handoffs`) FAILS such a run past `stranded_reply_fail_minutes` (default 45, well beyond the 10/20/30 reminder cycle) with a clear cause; the existing failed-handoff sweep then mirrors the failure to the sender. *Keyed on STALENESS, not `turn_busy`* — deliberately, because the hermes turn-status flaps, so a turn_busy-gated close would be unreliable; a 45-min-old still-`delivered` run is dead regardless. *Safety invariants a future edit must keep:* skip a run the agent is CURRENTLY working (`turn_busy=1 AND turn_run_id == this run`), re-check `status='delivered'` in the UPDATE so a concurrent reply wins, and treat `stranded_reply_fail_minutes=0` as off. This closes the accounting; it does NOT fix the upstream hermes turn deaths (429/interrupt) — those are model/runtime-side.

**Session display status is DERIVED from live truth, not served from the denormalized snapshot.** `GET /sessions` now derives each session's status (`_compute_session_display_status` / `_agent_session_dict_live`) the same way `GET /agents` derives the dot: managed keys on the live `terminal_sessions` row, resident on a fresh non-superseded bridge. The stored `agent_sessions.status`/`terminal_status` is a CACHE, never the display source — which structurally kills the recurring "Stopped/Stale but running" contradiction (the snapshot drifted and reconcilers only corrected it lazily). Supporting consolidation: one canonical `LIVE_SESSION_STATUSES` defined server-side and embedded into the dashboard bootstrap (replacing 4 divergent sets); one `_agent_liveness` predicate feeding the deriver; session mutators (`_reconcile_dead_session_status`, `_reconcile_duplicate_resident_sessions`) call `_invalidate_agent_live_state` so the dot refreshes same-pass; and `_reconcile_dead_session_status` case (a) now JOINs live `terminal_sessions` instead of the frozen `terminal_status` denorm the hygiene reaper left stale at `attached`. *Why:* every "state contradiction" symptom shared one root — agent status was live-derived but session status was raw-from-snapshot. Deriving both from the same liveness truth removes the disagreement at the source. **Deferred:** consolidating the 6 legacy `*_is_fresh` helpers into the single `_agent_liveness` is a separate migration (TODO; see KNOWN_ISSUES.md).

## Autonomy + prompt liveness: per-tool codex approval overrides the global bypass; available→online invalidates on worker-live; resident self-corrects on clean close (2026-06-03, round 2)

Commit `5070c84`. The non-obvious choices:

**A codex per-tool `approval_mode` gate fires INDEPENDENTLY of codex's global bypass flag — and the no-prompt value is `auto`, not `never`.** Every `*-aify` wrapper launches its harness in a no-prompt mode by default (codex `--dangerously-bypass-approvals-and-sandbox`, claude `--dangerously-skip-permissions`, hermes `--yolo`, pi/opencode `--auto-approve`, managed-codex `approvalPolicy:never`), all behind a uniform `--safe`/`--no-auto` opt-out — so a resident agent runs autonomously. But codex's `[mcp_servers.X.tools.Y] approval_mode = "approve"` per-tool gates in the operator's `~/.codex/config.toml` are evaluated separately from the global bypass and still raise an interactive prompt that strands a resident `codex-aify`. The fix lives in operator config, not repo code: set those to `approval_mode = "auto"` (the docs-correct per-tool "no prompt" value; `never` is a valid GLOBAL `approvalPolicy` but NOT a valid per-tool `approval_mode`). *Why managed is exempt:* managed codex runs under a clean generated CODEX_HOME that never inherits the operator's per-tool overrides, so only resident/operator-config codex hits this.

**`available→online` is invalidated on WORKER-LIVE, because the live-status cache is heartbeat-keyed, not worker-keyed.** `agent_live_state.refresh_after` is keyed on heartbeat freshness; a worker coming alive does not change a heartbeat timestamp, so the `available→online` flip used to surface only when the cache happened to expire — looking "spontaneous"/laggy to the operator. The fix invalidates the live-status cache the moment a channel sidecar's bridge row is FIRST inserted (the positive worker-presence signal), so the transition is prompt on the next read. *Why this is unrelated to auto-close:* auto-close only drives the OPPOSITE edge (online→available) and only when enabled, so it was never the cause of the laggy available→online.

**A cleanly-closed resident self-corrects to `stopped` via `resident-lost`, rather than waiting out the lease.** The resident MCP bridge (`server.js`) POSTs `/agents/{id}/resident-lost` on clean exit — best-effort, resident-only, idempotent, bounded ~1.5s — and the server handler sets `status=stopped` (or auto-returns to managed if a managed backing exists). So a resident an operator closes cleanly drops off `online` within ~1.5s instead of lingering the full ~150s heartbeat lease. *Why only clean closes:* a crashed resident never runs its exit path, so it still self-heals at the lease — accepted, because the lease is the only durable signal for an absent process.

**`resident-lost` splits by `session_mode`: a MANAGED worker that loses its backing rests cold-startable `available`, only a RESIDENT goes `stopped` (2026-07-07).** The same endpoint is reused by the hermes managed-host (`reportGatewayDead`) when a managed agent's gateway port dies. The old fallback stopped ANY agent with no auto-return transition (`status='stopped'`, `launch_mode='none'`) — but `stopped` makes the send-gate reject every message ("agent status is stopped", `dispatchRuns:[]`), so a dead-gateway managed hermes could NEVER wake and the only recovery was a manual `hermes-aify` restart (whole hermes team got stuck stopped, 2026-07-06/07). A managed worker is re-spawnable, so the handler now branches on `session_mode`: `managed` → rested cold-startable (`status='active'` → derives `available`, `launch_mode='detached'`) so the next send auto-cold-starts a fresh managed worker (new gateway); `resident` → the `stopped` fallback above (unchanged). *Why safe:* the bound-env send-preflight still gates delivery, so an offline env yields a clean "env unavailable" wait rather than a permanent stop; and a resident that lost its runtime with no managed backing is still correctly stopped.

**We did NOT force dead presence-only / channel-stripped residents to `stale`.** A crash-closed presence-only (opencode/pi) or channel-stripped resident can still read `online` until its lease ages out. Making that path force `stale`/offline strictly conflicts with the deliberate persistent-worker taxonomy — a live `agent_session` ⇒ `online` — and broke existing tests on probe. So it is left to the lease (clean closes are already covered by `resident-lost` above). *Why accept it:* the symptom window is bounded by the lease and the only cases left are genuine crashes of a presence-only/handle-less resident, which is exactly the taxonomy's "live session" edge; the fix's cost (taxonomy inversion + test churn) outweighs closing a bounded crash-only window. (KNOWN_ISSUES.md residual, 2026-06-03 round 2.)

## STATUS is pure event-driven; channel-capable sends steer past turn_busy; hermes is one-process-set-per-agent (2026-06-02, pure-event + leak)

Two batches after the managed-hermes lifecycle work. The non-obvious choices:

**Delivery gates read raw `turn_busy`, bounded by exactly one ceiling — the same one status uses (2026-07-26, `b6601ac`).** The two delivery gates — the send-time queue decision in `send_message` and the turn-busy gate in `/dispatch/claim` — key on the RAW `agent_turn_state.turn_busy` flag, NOT on derived status and NOT on a short freshness window. That is deliberate: "explicit queue" must mean exactly "after this turn", and re-deriving it through status is what made `queueIfBusy` sends land mid-turn (task #236). The v0.1 series correctly removed the derived-status reinterpretation — but it removed the *bound* along with it, leaving the raw read unbounded, and **nothing guarantees `turn_busy` is ever cleared**: `_clear_turn_busy_for_dead_bridges` deliberately skips `turn_bridge_id IN ('', 'user-prompt-submit')` (every hook-driven resident-claude turn) and skips any turn whose bridge row is still fresh, so a killed harness, a failed `Stop` hook, or a transcript classifier stuck reading in-flight latches the flag permanently. *Why unbounded was not survivable:* past `TURN_BUSY_BACKSTOP_SECONDS` `derive()` already clamps `in_turn` in BOTH the push and poll paths, so such an agent READS idle while delivery keeps holding — a permanent disagreement between what the dashboard shows and what can be delivered. Worse, the claim gate's early return is gated on `"steer" in capabilities`, so a target WITHOUT steer gets no run at all — **deaf to every dispatch**, not just queued ones — and `_row_capabilities` strips `steer` from resident claude without `channelEnabled`, managed hermes without `channelEnabled`, resident hermes without a gateway URL, and resident pi/opencode. *The rule:* one helper (`_turn_busy_holds_delivery`) owns the raw read, and its ceiling MUST remain the same constant as the status `in_turn` clamp — if the two ever diverge, delivery and displayed status can disagree forever (pinned by `test_ceiling_matches_the_status_engine_clamp`). *Why this costs nothing for real turns:* the bridge turn detectors KEEP-FRESH re-stamp `/turn-start` every 45s while process truth still says in-flight, so `turn_updated_at` keeps advancing for as long as work actually runs — only an ABANDONED flag ages out. `TURN_BUSY_STALE_SECONDS` (120s) is no longer a delivery window at all; it now serves only `_turn_busy_state` (`_is_turn_busy_fresh` was deleted in V0.2 C3; corrected 2026-09-18) (the reminder-loop busy definition).

**STATUS is decided by the turn EVENT, not by a staleness window.** A turn-START event sets `turn_busy=1` → `working`; a turn-END event clears `turn_busy=0` → idle, instantly (the `/turn-end` POST invalidates the live-status cache so the transition doesn't wait on a timer). The seconds windows were demoted to backstops, split by role: STATUS uses the long `TURN_BUSY_BACKSTOP_SECONDS` (30-min wall-clock ceiling, restored from a 120s collapse) as a DROPPED-event self-heal on a still-alive agent; the CLAIM-gate keeps the short `TURN_BUSY_STALE_SECONDS` (120s) so a queued send is never stranded behind a possibly-finished turn. **(SUPERSEDED 2026-07-26 — see "Delivery gates read raw `turn_busy`, bounded by exactly one ceiling" below: the claim gate no longer uses the 120s window at all. The *goal* stated here — a queued send is never stranded — still holds and is now enforced by the 30-min ceiling.)** *Why the 30m restore is now safe:* the earlier 15m→120s collapse (commit `0fc84e6`) happened only because the turn-END event was unreliable in live use, so the long window became the effective status window and idle agents showed `working`. That root cause is fixed (see the claude detector + liveness gate below), so the long ceiling is back to being a rare dropped-event backstop, not the decider.

**claude turn-state is read STRUCTURALLY from the transcript tail, BIDIRECTIONALLY, because the hooks are unreliable AND incomplete.** The claude `Stop` hook (`POST /turn-end`) misses on interrupt/ESC, MCP-continuations, a crash, or a failed curl; and the `UserPromptSubmit` hook (`POST /turn-start`) fires ONLY for operator-TYPED prompts — a channel-woken or scheduled-task turn never fires it. So the bridge runs a hook-independent turn-STATE detector (`turn-end-detector.js` + `claude-turn-end-detector.js`, started in `server.js`; runs for resident AND managed claude, gated on `AIFY_AGENT_ID` + the `claude-code` adapter + `transcriptTail`, not session mode) that reads `adapters/claude.js` `transcriptTail` → `{lastRole, lastStopReason, pendingToolUse}` and drives `turn_busy` in BOTH directions, edge-triggered and idempotent: an IN-FLIGHT tail (trailing assistant `stop_reason == 'tool_use'` / pending `tool_use`, a trailing user/tool_result, or no terminal `stop_reason`) → `/turn-start` (SET working); an ENDED tail (terminal `stop_reason` ∈ {`end_turn`, `stop_sequence`, `max_tokens`}, no pending `tool_use`) → `/turn-end` (CLEAR); a null/unreadable tail → no change. *Why bidirectional now:* the pure-event batch removed the `PostToolUse` re-pulse, which had been the only thing setting `turn_busy` for resident non-typed turns — so resident channel/scheduled turns UNDER-REPORTED as idle-while-working. The detector previously only CLEARED; making it also SET fixes that. *Why STRUCTURAL, not the earlier growth signal:* the claude transcript grows per completed MESSAGE, not per token, and Task sub-agents write a separate `subagents/*.jsonl`, so the PARENT transcript is STATIC during a long blocking tool call, a long generation, or any sub-agent dispatch — a "stopped growing" signal false-cleared `turn_busy` mid-turn (idle while actually working), constantly for a team running parallel sub-agents. Reading the tail STRUCTURE keeps the agent `working` through all of those. **Anti-feedback-loop invariant preserved:** the set/clear decision keys ONLY on the transcript tail structure (process truth — the harness's own `.jsonl`), NEVER on the server's computed status, so it can never self-reinforce a derived status into `turn_busy`. The `UserPromptSubmit`/`Stop` hooks stay the instant fast path; the detector is the hook-independent backstop now covering BOTH directions (≤ ~30s latency on the detector path). *(SUPERSEDED 2026-06-18: claude's `PostToolUse` turn-start hook is back; see "Turn hooks use each runtime's own events, and claude's PostToolUse re-asserts turn-start". `notify-check.js` stays liveness-only.)* *Consequence:* the `PostToolUse` `turn_busy` re-pulse (claude hook + `notify-check.js`) was REMOVED — claude turn hooks are `UserPromptSubmit` (start) + `Stop` (end) only — because re-arming `turn_busy` on every tool call would defeat the turn-END event; the bidirectional transcript detector is its robust replacement for ALL turn types (typed, channel, scheduled). Resident hermes has no equivalent transcript and no upstream turn-END hook, so it relies on the 30m ceiling (documented caveat; KNOWN_ISSUES.md #172).

**Resident status gates on WAKEABILITY: a missing-handle resident reads `stale`, not `available` (`4611588`).** A resident agent whose wake-mode ends in `-missing-handle` has no usable wake handle (a resident hermes with no usable `gatewayUrl`; a resident codex/opencode/pi with no `sessionHandle`) — it cannot be woken at all, so it is NOT `available`; `_compute_live_status_cache` now forces `resident_bridge_stale` for it, so it derives `stale`. *Why this was a hole:* the existing resident-bridge-stale gate is itself gated on `"resident-run" in _row_capabilities(...)`, and `_row_capabilities` STRIPS `resident-run` for a hermes with no `gatewayUrl` — so a missing-handle resident never reached that gate and fell through to `available`, while the dashboard DOT already rendered red/`unreachable` from the non-live-wake wake-mode (operator-reported `available`-label-plus-red-dot split). The fix closes the hole at the same liveness altitude, so the status LABEL and the sidebar DOT now share one live-state source and agree. A genuinely-live resident (fresh bridge + usable handle → `*-live`/`-thread-resume`) is unaffected and still reads `available`/`online`; a live-bound resident whose bridge later goes stale still reads `stale`.

**A send to a busy channel-capable target STEERS past the turn_busy claim-gate.** A channel/resident send to a steer-capable target (managed, or channel-enabled resident, claude — `steer` in `_row_capabilities`) is injected mid-turn rather than deferred behind `turn_busy`; claude queues multiple injects safely and in order. The wait-for-turn-end gate is preserved for non-steerable targets (resident codex/opencode/pi, claude without channel) and managed headless runs. An `rr=0` channel/resident delivery marked completed also CLEARS the recipient's `turn_busy` (an info/response wake is not sustained work), but only when no OTHER `require_reply=1` run is still open. *Why:* a channel-capable claude re-pulses `turn_busy` on every delivery, and the server only cleared it for `require_reply=1` replies — so `rr=0` deliveries left the recipient perpetually mid-turn and the claim-gate deferred every new send, deadlocking the team. The carve-out + the `rr=0` clear break that without ever re-arming `turn_busy` from derived status (anti-feedback-loop invariant preserved).

**Hermes is one process set per agent, reaped on relaunch and stop; the resident daemon is torn down on TUI exit.** kill-prior now also reaps the prior `hermes --tui --resume aify-<agent>` visible TUI (matched to the exact pinned handle, never a broad `hermes --tui`), gated pre-spawn only so the post-spawn self-reap-race call can't kill what the current launch just started. A dashboard STOP on a managed-hermes agent reaps the whole triad (gateway host + delivery loop + daemon), agent-scoped — a resident/claude/other-runtime stop is never touched. The resident wrapper runs the TUI as a child (no `exec`) and stops its per-agent api_server daemon on every exit path, so a resident TUI that exits no longer leaks a `hermes gateway run` daemon. Marker hygiene: gateway port/key markers are cleared on the agent-removed teardown, and a boot tombstoned-marker sweep deletes `aify-hermes-{port,daemon-pid,key}-<agent>` for agents absent from the live `/agents` keyset (fail-safe — a still-known or co-located other-env agent is never swept). *Why pre-spawn-only gating:* the post-spawn call runs after ensure-host started the CURRENT gateway on the agent's port, and a port-kill there killed the live gateway the TUI was about to attach to — the "gateway websocket connection failed" root cause.

**The managed gateway host launches plain `hermes dashboard` (no `--tui`), and worker-death is keyed on process-liveness, not the claimer (2026-06-04, `a363822` + `6664022`).** Two managed-worker decisions. (1) *Gateway host drops the `--tui` CLI flag and enables embedded-chat via `HERMES_DASHBOARD_TUI=1` instead.* Hermes 0.15.1 (2026.5.29) moved `--tui` to a TOP-LEVEL flag, so the `dashboard` subcommand now rejects it — `ensureGatewayHost` (`hermes-managed-host.js`) launching `hermes dashboard --tui …` arg-errored and died instantly, taking every managed-hermes dispatch down (the visible `hermes --tui` TUI flag is unaffected — only the hidden gateway host changed). The gateway host now spawns plain `hermes dashboard --port <P> --host 127.0.0.1 --no-open --skip-build`. *Correction (the "gateway websocket connection failed" incident):* an earlier note claimed plain `hermes dashboard` serves BOTH the index token AND a working `/api/ws`. That was WRONG — it only verified the index. `--tui` also enabled the dashboard's EMBEDDED-CHAT feature, which gates the `/api/ws` JSON-RPC WebSocket the bridge + visible TUI attach to (`web_server.py`: `if not _DASHBOARD_EMBEDDED_CHAT_ENABLED: ws.close(code=4403)`); plain `hermes dashboard` serves the index but `/api/ws` CLOSES (1006/4403). `_DASHBOARD_EMBEDDED_CHAT_ENABLED` is set by `--tui` OR the `HERMES_DASHBOARD_TUI=1` env, so the gateway-host child is now spawned with `env: { HERMES_YOLO_MODE: "1", HERMES_DASHBOARD_TUI: "1" }` — the crash-safe equivalent of the rejected `--tui` flag (verified: `/api/ws` OPENs with the env, CLOSEs without). **⚠ Binary-dependent — corrected 2026-06-05 (peer review):** that OPEN/CLOSE result was measured on the *pre-patch* 0.15.1 binary. A later hermes 0.15.1 patch (upstream `cae6b5486`, shipped by the same update that wiped `web_dist`) hardcodes `_DASHBOARD_EMBEDDED_CHAT_ENABLED = True` and removes the `--tui`/`HERMES_DASHBOARD_TUI` gate, so on the CURRENT binary plain `hermes dashboard` already serves `/api/ws` and `HERMES_DASHBOARD_TUI=1` is a HARMLESS NO-OP — retained only as a fallback for older/pinned hermes. The `--tui` drop was therefore sufficient on its own for the current binary; the load-bearing, binary-agnostic guard is the `b591a28` readiness probe below (re-verified 2026-06-05: plain dashboard and `+env` both → `/api/ws` OPEN). `ensureGatewayHost` also now PROBES that `/api/ws` actually accepts a WebSocket upgrade before declaring the host ready, so a half-enabled gateway fails loudly instead of surfacing later as a headless orphan. The gateway child's stderr also moved from `stdio:"ignore"` to a `~/.local/state/aify-comms/hermes-gateway-host-<port>.log` file so a future launch failure is visible instead of silent. (2) *The ghost-console reaper keys on process-liveness, not the lagging claimer.* The reaper (`_reconcile_managed_worker_hygiene` B1) used to declare a managed worker dead from the absence of a live channel-sidecar alone — but the claimer bridges register only AFTER claude finishes init, including SessionStart hooks that can run minutes (a one-time plugin dep-install was observed at 1m28s). A booting PTY is alive and streaming but has no claimer yet, so the sidecar-only check reaped live workers mid-boot. *Why process-liveness, not a fixed boot grace:* the reaper now requires ALL liveness signals absent — no channel-sidecar AND no managed-wrapper-child AND no fresh terminal output (`terminal_sessions.updated_at`, bumped by every bridge output frame). This is EVENT-driven off real process truth (a streaming PTY proves life regardless of how long the hook runs), so it tolerates an arbitrarily-slow first launch without a tunable timer that would either reap a slow-but-healthy boot or let a genuinely dead worker linger; it reuses the existing `MANAGED_ORPHAN_GRACE_SECONDS` rather than adding a new window.

**Caveat: dashboard REMOVE is not reaped SYNCHRONOUSLY.** Relaunch and STOP reap the triad instantly. REMOVE does not: deleting the agent FK-cascades `agents → agent_sessions → terminal_sessions → terminal_controls`, which wipes the emitted triad-reap stop control before the bridge claims it. The triad is durably cleaned by the next bridge boot's tombstoned-marker + survivor sweeps instead of the same instant. *Why accept it:* a synchronous REMOVE-reap would need to either run the teardown before the delete commit (it does emit the control + flip `status=stopped` in the claim window, best-effort) or hold the cascade open; the boot sweeps are the durable backstop and a lingering removed-agent process set is reaped within one bridge boot.

## Managed runtimes are bridge-owned: restart = clean slate, online = deliverable, turn-end is event-driven (2026-06-02)

Workplan `docs/superpowers/plans/2026-06-02-managed-hermes-lifecycle-and-restart-teardown.md` made managed runtimes (hermes first, codex/pi by extension) bridge-owned with a single lifecycle owner. The non-obvious choices below reflect the FINAL state after a series of same-day hotfixes that reversed/changed parts of the original WS6 design: the wrapper loop health-gate was removed, the deaf-target fail-fast was reversed to always-queue, the loop was stopped from killing the shared TUI gateway, and managed status was gated on the owning env bridge.

**The delivery loop supervises its own lifecycle; the gateway is SHARED with the visible TUI.** The managed-hermes triad is the gateway host, the delivery loop, and the console PTY. The **delivery loop** registers its liveness heartbeat and becomes a live claimer (a transient gateway failure is non-fatal/retried, not a fatal `process.exit`), and self-exits on any terminal condition (agent-deleted/410, dead gateway, gone console, release). Crucially, in the managed flow the **gateway host is shared**: the wrapper's ensure-host spawns it for the visible TUI and the loop REUSES it. So on teardown the loop kills the gateway **only if it spawned that host itself** (an owned child handle) and **never port-kills a reused/shared gateway**, and it no longer clears the gateway port/key markers. The gateway's lifetime ties to the TUI/console instead — reaped by **kill-prior on relaunch** and the **env-bridge survivor sweep on restart**. *Why:* an earlier teardown branch port-killed the gateway whenever the loop exited (e.g. a transient 410), but the visible TUI shares that same gateway, so killing it dropped the TUI's WebSocket ("gateway websocket connection failed"). Tying gateway lifetime to the TUI — not the loop — removes that, while the per-agent daemon kill-prior + the env-bridge teardown/boot-sweep still guarantee no orphaned gateway hosts or `hermes.exe` proliferation.

**The wrapper does NOT health-gate the TUI on the loop.** An earlier build inserted a wrapper "health-gate" between the loop spawn and the TUI launch (poll an `aify-hermes-loop-ready-<agent>` marker for up to 30s; fail loud if the loop didn't become a live claimer). It was **removed** — first demoted from FATAL to non-fatal WARN, then dropped entirely. *Why:* the gate turned a transient loop hiccup (agent not yet registered, service mid-restart, gateway warming up) into a dead agent with no TUI; and even non-fatal it dumped wrapper chatter into the dashboard PTY ahead of the TUI and could stall the console up to 30s, so the managed console showed wrapper output instead of the clean TUI (it took the team down on transient loop slowness). The managed flow is now ensure-gateway → spawn the background loop → exec `hermes --tui` **directly**. Nothing is lost: the loop keeps retrying the gateway + `/dispatch/claim` in the background, and **deliverability is reflected server-side by the claimer-lease gate** (an agent reads `online` only once the loop holds its lease), so the green-Console-means-live-claimer invariant is enforced by status, not by blocking the TUI. The WS connect to the gateway also gained a connect timeout so a half-open gateway (socket accepted, WS upgrade never completed) can't hang the loop forever.

**Restarting `aify-comms` is a guaranteed clean slate (bridge-owned teardown + boot sweep).** The env bridge tears down every managed session it owns on shutdown (and on the supersede path), and on the next boot sweeps for survivors of a crashed/SIGKILL'd predecessor whose owning bridge is no longer live in `bridge_instances`. *Why:* a crashed bridge used to leave orphaned gateway hosts/loops that held agents `working`/busy and proliferated processes — a restart made the problem worse, not better. Now a restart is the cure. **Blast radius is deliberately bounded to the agents THIS env bridge owns (its `cwdRoots`); it never touches resident sessions or another env's agents** — the operator decision was "clean slate for managed, never surprise-kill a resident terminal." Managed sessions are re-spawned fresh from their spec, not inherited.

**`online` means deliverable (a live claimer lease), not presence; managed status also requires a live owning env bridge.** Managed hermes joined the channel-sidecar-delivery gate, so `online` requires a live, non-superseded CLAIMER — not gateway reachability or console presence. The positive signal is an explicit **claimer lease** the delivery loop acquires when it becomes a live claimer and releases on clean teardown; a cleanly-exited loop is immediately non-deliverable instead of waiting out a staleness window. *Why:* presence-based health (a console PTY exists, the gateway answers) manufactured false `online` for workers that couldn't actually claim — the operator-observed "online but deaf" bug. **On top of the lease, a managed agent's status is gated on its owning environment bridge:** a managed agent can only be hosted by its owning env bridge, so when that bridge is offline/stale the agent computes `offline` outright — regardless of any surviving delivery-loop heartbeat. The status path resolves the STORED owning environment (resolved id → `runtime_config.environmentId` → `machine_id`+runtime match) and judges liveness with the same env-effective-status signal spawn uses. So killing `aify-comms` makes its managed agents read `offline` immediately, not a stale `available`/`online`. Resident agents are excluded — their liveness is the resident bridge, not the env bridge — so a down env bridge never forces a resident offline.

**Sends to a managed agent ALWAYS queue — no deaf fail-fast (operator-reversed).** The original WS6 design hard-rejected ("failed fast", no run written) a send to a managed sidecar-delivery agent whose claimer lease was released/stale. That was **reversed**: in live use it lost messages to an agent merely mid-restart (lease released then re-acquired moments later). A send to a managed agent now **always queues a dispatch run**; the **queued-run backstop reaper** (`queued_run_backstop_seconds`, 180s) is the **sole safety net**, failing a queued run only after it has been genuinely undeliverable for the backstop window (then mirroring the failure to the sender). Lazy-autostart-on-send and all live-agent delivery are preserved, and an agent that never recorded a lease is still treated as cold-startable. The lease helpers and deaf-detection are retained for status/deliverability reporting only — they no longer gate a send. *Why:* the operator judged "queue + a backstop that fails only after a real undeliverable window" strictly safer than "reject immediately and risk dropping a message to a worker that is about to be back," and the backstop still prevents unbounded `buffer_full` pileups on a genuinely dead target.

**Turn-end is event-driven; time windows are backstops only.** The delivery loop watches the gateway session and clears `turn_busy` the moment the session goes idle (a real turn-end signal — the previously-missing piece), so a finished managed-hermes turn flips off `working` immediately and any queued run delivers on the next claim. The second-based windows were demoted, split by role: STATUS staleness uses the long `TURN_BUSY_BACKSTOP_SECONDS` (a wall-clock ceiling for a DROPPED end-event) while the CLAIM-gate keeps the short `TURN_BUSY_STALE_SECONDS` (120s). *(2026-09-18: no longer true; that constant's only reader is `_turn_busy_state` in `service/api_core/turn_state.py`, and delivery gates use the single ceiling described in the 2026-07-26 entry.)* *Why:* a 120s status timer racing the 45s host re-pulse produced false-`working` flap; but a queued run must not be stranded behind a possibly-finished turn, so the claim gate stays conservative. **(The claim-gate half is SUPERSEDED 2026-07-26 — the gates read the raw flag bounded by `TURN_BUSY_BACKSTOP_SECONDS` instead; see below.)** (Superseded by the pure-event section above: STATUS no longer uses a window as the decider — the event decides — and `TURN_BUSY_BACKSTOP_SECONDS` is now the 30-min dropped-event ceiling.) The rule throughout WS5 was additive: introduce the event signal, prove it green, THEN lengthen/demote the timer — never remove a window before its event replacement is in place — keeping one long wall-clock backstop against dropped events.

**Managed-hermes turn-state mirrors the claude bidirectional detector — a CONTINUOUS gateway-`status` signal, debounced idle, no in-flight-window cap (2026-06-02, `2216c44`).** The original event-driven turn-end above latched on the FIRST gateway-idle read inside a dispatch's in-flight window. Two problems: the hermes gateway `session["running"]` flag flips False MID-TURN (between tool calls / generation gaps), surfacing `status` "idle" for a tick or two, so a single-idle latch false-cleared `turn_busy` mid-turn → the `working`↔`online` flap; and the probe only ran during a dispatch's submit window, so an autonomous / direct-typed-in-the-TUI turn (no `inFlight.submittedAt`) was never tracked → showed `online` while working (#172). The fix is the hermes mirror of the claude transcript detector: a continuous, bidirectional per-agent state machine (`hermes-gateway-turn-detector.js` — pure `makeGatewayTurnDetector` + `startHermesGatewayTurnDetector`) wired into `runDeliveryLoop` for the WHOLE loop lifetime, not just a dispatch window. It reads the gateway session `status` (`session.active_list`) every ~3s: gateway `working` → edge-triggered `/turn-start` (SET, once); gateway `idle` SUSTAINED (≥`AIFY_HERMES_GATEWAY_TURN_IDLE_DEBOUNCE` consecutive ticks, default 3 ≈ 9s) → `/turn-end` (CLEAR). *Why debounce:* requiring N consecutive idle reads (any `working` read resets the streak) means a momentary mid-turn `running=False` gap can never reach the threshold, killing the flap; the same debounce was added to the in-flight re-pulse probe (`makeInFlightProbe`). *Why continuous + no in-flight cap:* running independent of any dispatch covers autonomous turns (#172) and means a long turn is held `working` off the live gateway-running truth — there is no 15-min `REPULSE_WINDOW_MS` cap dropping a still-running turn to `online`. **Anti-feedback-loop invariant preserved:** decisions key ONLY on the gateway's own `session["running"]` process truth (the gateway `status`), NEVER the aify server's derived status, and `/turn-start` is edge-triggered so it cannot spam or self-reinforce. Submit-race guard preserved: an idle observed before the first `working` never ends a turn. The dispatch delivery pulse + in-flight re-pulse remain the instant path; the detector is the continuous backstop in both directions; the 120s/30m server windows are unchanged *(as of 2026-07-26 the delivery gates use the 30m ceiling and no longer the 120s one — see below)*. *Residual (narrowed 2026-06-18):* resident hermes DOES arm this same detector — `startHermesGatewayTurnDetector` runs for resident hermes whenever `AIFY_HERMES_GATEWAY_URL` is set (`server.js`), so a gateway-bound resident reports turn-end like managed. Only a **gateway-less** resident hermes (no `AIFY_HERMES_GATEWAY_URL`) leans on the long ceiling — and with no usable wake handle it derives `offline` anyway (KNOWN_ISSUES.md #172).

**Channel `require_reply` reply must be same-turn.** The channel wake text for `require_reply` dispatches now explicitly instructs a same-turn `comms_send(inReplyTo=...)` reply and warns the session won't be re-woken to finish a deferred reply. *Why:* a managed/channel session goes idle after its turn and is not re-woken; an agent that split read (turn 1) and reply (turn 2) stranded the reply until an unrelated dispatch happened to re-wake it (~20min). The durable platform mitigation is the instruction, not new infra (the reply threads correctly once sent).

## Status = f(liveness, activity, env, policy); managed online requires a visible console; collision-proof hermes ports (2026-06-01)

Workplan `docs/superpowers/plans/2026-06-01-status-liveness-worker-hygiene.md` finalized the status/worker-hygiene model. All shipped + deployed this pass:

**Two-axis status: liveness separated from activity.** Liveness (is the worker process alive?) and activity (is it mid-turn?) are now distinct signals. Every long-lived bridge (resident MCP `server.js`, channel-sidecar `claude-channel.js`, managed-hermes `hermes-managed-host.js`) emits an **unconditional 30s liveness heartbeat** regardless of activity, so idle-but-alive agents stay `online` instead of decaying to `idle`/`available`. The beat is gated OFF the moment the sidecar's controlling parent process dies, so an orphan stops beating immediately rather than faking liveness.

**Managed-claude `online` requires a visible console (visible-TUI enforcement).** Managed claude is `online` only with BOTH a live console PTY AND a live, non-superseded channel-sidecar. A live sidecar with no console is a "headless orphan" — a visible-TUI-requirement violation and a proliferation source — and now reports `available` and is reaped. A live console with a dead/superseded sidecar is also not `online` (it can't deliver). *Why:* the hard requirement that managed agents show a real TUI in the dashboard console; a headless worker silently breaks that contract and accumulates processes.

**Headless-orphan + ghost-row reaping, defense in depth.** Host-side: the managed worker tree is tree-killed when its console PTY closes, and the channel-sidecar self-exits once its parent claude process is gone. Server-side: `_reconcile_managed_worker_hygiene` (in the 60s reconcile loop) reaps ghost console rows (dead worker but stale `attached` terminal) and headless orphans (live sidecar, no console → agent downgraded to `available`).

**Collision-proof hermes gateway ports.** `resolveGatewayPort` now assigns a port that is both bindable AND cross-agent unique — it reads other agents' `aify-hermes-port-*` marker files and skips ports already claimed. Two agents that hash to the same base port (the comms-dev/graph-hermes-tl `9341` collision → "gateway websocket connection failed") now get distinct ports. Takes effect on hermes respawn; supersedes the manual deterministic-pin workaround.

**Server-authoritative, self-healing status + live push.** The live-status cache self-heals on the 60s reconcile loop (no longer dependent on a browser `setInterval` that bg tabs throttle), invalidates on state-changing events, and pushes `agent_status` over WebSocket on operator-driven transitions; the dashboard applies a pushed status to just that agent's row. Bundled status-bug fixes: `turn_busy` cache invalidation on heartbeat; `working` re-evaluated within the 120s turn-busy window; transcript-activity requires growth, not mere freshness; a dead worker that still owes a reply no longer shows `online`.

**Chat run-note gating (less noise).** The per-message dashboard chat run-note (the `<details>` showing "Delivered to Claude resident session; awaiting explicit reply" etc.) now renders ONLY for noteworthy runs — failed, cancelled, steered, queued-behind-active, or reply-present (`isNoteworthyDeliveryRun`). Routine deliveries no longer show it; the awaiting-reply state is still surfaced via the chat presence note.

**Routine delivered runs carry an empty `summary` (D2).** A successful, unremarkable `delivered` run now stores an empty `summary` so the Runs view stays quiet; failed/cancelled/noteworthy runs still carry their summary. A blank summary on a `delivered` run is not lost work — the team-visible answer is still the message/reply flow.

**The three compensating carve-outs were evaluated against the liveness beat and KEPT (not removed).** Sidecar claim-path self-heal, complementary-pair protection in `_record_bridge_registration`, and idle-resident-accepts-sidecar in `_resident_bridge_is_fresh`. The unconditional liveness beat only refreshes `last_seen` and short-circuits superseded rows — it never un-supersedes a row nor prevents register-time supersession — so each carve-out still does real work, and each removal probe broke its behaviour test. Removing them would reintroduce the queued-but-never-claimed delivery stalls they were added to fix. See KNOWN_ISSUES.md (task #154).

**Follow-up status fixes bundled this pass.** Live-status cache invalidation now also fires on worker-start, on console-stop reconcile, and on env (online/offline) transitions, so a started/stopped worker reflects immediately instead of on the next sweep. Stale-claimed runs gained a wall-clock ceiling so a run claimed but never progressed can't pin an agent `working` indefinitely. In-flight managed-hermes turns re-pulse `turn_busy` (`mcp/stdio/hermes-turn-repulse.js`) so a long fire-and-forget `prompt.submit` turn shows `working` for its full duration. The remaining gap — autonomous/direct-typed hermes work that trips neither an aify dispatch nor the `pre_llm_call` hook — still reads `online`; tracked in KNOWN_ISSUES.md (tasks #172 / #171).

## Managed-worker lifecycle + status hardening (2026-05-31, second pass)

A live stress-test surfaced a cascade of lifecycle/status bugs; all fixed at root cause:

**Managed-claude proliferation + a kill-prior reaper that must be AGENT-SCOPED.** Managed claude churns terminal_sessions (each dispatch/recover/restart spawns a fresh `claude-aify` PTY, prior marked `failed`); a server-marked-`failed` terminal leaves the bridge no live node-pty handle, so `terminateProcessTree` never reaps the native `claude.exe` → N siblings accumulate (12 observed for one agent), each polling `/dispatch/claim` under the same machine-keyed channel-sidecar bridge → split, non-deterministic delivery. Fix: `mcp/stdio/reap-managed-claude.js` reaps prior instances on managed launch (the wrapper; the bridge `startPty` path was deleted with the environment-bridge tier in v0.6.2). CRITICAL follow-up: keying the reap on `--resume <handle>` ALONE force-killed the operator's resident session when a managed agent had adopted that resident's live session id — so the reaper is **agent-scoped**: it kills a candidate only when its parent wrapper is `--aify-agent <thisAgent>` (fail-safe otherwise). Never kills another agent or a resident operator session.

**Cross-agent session-id collision guard (the kill's root cause).** A runtime session id must be owned by at most ONE live agent. `update_agent_session_handle` now rejects/parks a handle a DIFFERENT live agent already owns (`_session_handle_live_owner`), keeping the agent's own handle — the resident↔managed invariant. A stale/dead owner is not a collision. **`POST /agents` applies the same guard since 2026-09-16** (`service/api_core/registration_handle_collision.py`): until then a registration wrote whatever `sessionHandle` it was sent, and the bridge sends its own session id on every `comms_register`, so a second name registered from inside a live session held that conversation beside its owner. The newcomer now registers without the id, which is parked in `pending_session_id` for a Confirm. **"Live"
is a fresh HEARTBEAT, not a status**, so an agent whose window was closed a moment ago still holds its id for
the resident lease (150 s): measured 2026-09-16, an owner marked `stopped` or `offline` with a recent
`last_seen` still parks the newcomer's id. That is the safe direction -- an agent momentarily reading
offline must not lose its conversation to whoever registers next, which is the 2026-05-31 incident -- so the
operator's "close the window, register it under another name" either waits out the lease or takes the
dashboard's Confirm. **Waiting out the lease works only because the bridge offers the id again.** The first
version of this paragraph promised it before that was true: the service answers a refusal with HTTP 200 and
`state: "session-collision"`, and the session-id heartbeat recorded any 200 as delivered and never sent the id
again, so a refused agent stayed without its conversation until a Confirm or a relaunch (external review,
2026-09-16: 1 PATCH in about 15 ticks). The heartbeat now re-offers an id answered `session-collision` every
tick (60 s), and the route takes it once the owner's heartbeat is stale. Both halves are tested:
`mcp/stdio/tests/a-refused-session-id-is-offered-again.test.js` and
`service/tests/test_a_refused_session_id_is_taken_once_its_owner_is_gone.py`. It reaches an agent only once
its bridge runs the new heartbeat, so an agent still on older bridge code needs the Confirm or a relaunch. The guard does NOT clear a dead owner's id when a live agent takes it over: the id is the link to a conversation, and a takeover can be the wrong party (the 2026-09-15 pane-inheritance launch), so that leftover stays for `aify-comms doctor`'s `session-handles` row and an operator's decision.

**Claude channel delivery: wrapper-child must not race the channel-sidecar.** `wrapperChildExecutionModes` excluded only hermes from claiming channel/resident; claude's `aify-comms` wrapper-child (managed PTYs set `AIFY_MANAGED_VIA_WRAPPER=1`) raced the `claude-channel.js` channel-sidecar and, when it won, routed to the removed `claude -p` path → delivery FAILED. Fix: exclude `claude-code` too — only codex wrapper children claim channel (no separate sidecar); claude + hermes have dedicated sidecars.

**Status-split — `working` means actually running a turn.** `_compute_live_status_cache` forced `working` for any channel/resident delivered+require_reply run with no staleness bound → idle agents owing a reply showed orange `working` forever ("blink"). Now: an idle agent owing a reply is `online` with an "Idle — awaiting reply" reason + `awaiting_reply` flag; `working` is reserved for a fresh `turn_busy` or a claimed/running run.

**Status is PURE-EVENT and DECOUPLED from reply delivery (2026-06-19).** The `working`→`online`→`working` flicker on hermes AND claude had ONE shared root cause: `_clear_turn_busy_if_no_open_reply_owing_run` cleared the STATUS signal (`agent_status_state.in_turn`) the instant a dispatched REPLY landed — but the channel contract requires agents to send their reply MID-turn, so status flipped to `online` while still working, then the bridge re-asserted → flicker (the now-removed 20s turn-end grace had been masking it). **Root cause = conflating "reply landed" with "turn ended".** Fix = decouple the two consumers: the reply-landed path clears ONLY `agent_turn_state.turn_busy` (the claim/send-queue gate — preserves the send-deadlock fix, which reads `turn_busy` freshness) and NEVER `in_turn`; the status signal clears ONLY on a real turn-END (bridge turn detector / `/turn-end` / heartbeat `turnBusy:false` / dead-bridge sweep / 30-min backstop). No sub-minute time-decay — the 20s turn-end grace was removed from BOTH status paths; the flap is fixed at the source. Source-side sharpening: (a) **claude** — the `Stop` hook routes through `claude-stop-gate.js`, which suppresses a premature mid-turn Stop via a structural transcript check and FAIL-SAFE posts `/turn-end` on any doubt (never stuck-working); (b) **codex managed** — turn state now also comes from the native app-server `turn/started`/`turn/completed` events (event-exact, additive to the rollout-tail detector). `derive()` still liveness-gates `working` (a dead worker can't latch it). 4-reviewer audit (ponytail + superpowers) found no stuck-working regression. See KNOWN_ISSUES "Pure-event status branch watch-items".

**Event-driven `turn_busy` (precise working), all runtimes (latest-doc-verified).** turn-start/turn-end come from each runtime's own hooks/RPC: claude `UserPromptSubmit`→/turn-start + **`PostToolUse`→/turn-start re-pulse** (so `turn_busy` doesn't stale mid-turn — the "working sometimes" bug) + `Stop`→/turn-end; codex hooks + app-server `turn/completed`+`thread/status/changed`; hermes `post_llm_call` + `/v1/runs run.completed` (the older "no clean turn-end" note is stale); pi RPC `agent_end`. The 120s `turn_busy` staleness is now a fallback, not the primary signal. *(Superseded twice: the 2026-06-02 pure-event batch removed the claude `PostToolUse` re-pulse, and 2026-06-18 wired `PostToolUse` to turn-start again. Current hooks: "Turn hooks use each runtime's own events, and claude's PostToolUse re-asserts turn-start".)*

**Dashboard chat status sort:** `available` (reachable, not running) ranks BELOW `online`/`active` (a live worker) and above idle/transitioning.

## Governance: lazy-autostart, disable, and the same-mode race guard (2026-05-31)

**Lazy autostart + env auto-bind (Phase 2).** Sending to an `available` managed agent (registered, env online, no live worker) auto-starts it: if no live PTY backs it, the send cold-starts a `spawn_request` a bridge claims, auto-binding the freshest ONLINE environment that advertises the runtime when the agent has no env bound. Only when *no* online environment can host the runtime does the send reject — with a clear "no online environment can host" message, not the old misleading "wrapper PTY unavailable". A queued dispatch is always backed by a claimable `spawn_request` (no orphans). *Why:* the operator's policy — `available` means reachable/not-running and should start on first message ("100 sessions shouldn't all boot when I open the dashboard"). Previously codex/hermes/pi `available` agents hard-rejected ("cannot start live work now"); only Claude escaped because its channel branch was best-effort. Helpers: `_select_online_environment_for_runtime`, `_coldstart_spawn_request_for_dispatch`.

**Disable = explicit hard-block (Phase 3).** Operator **Stop** (`POST /agents/{id}/control` action=`stop`) sets `launch_mode='none'` + `status='stopped'`; that agent never auto-starts and refuses dispatches from *other* agents (preflight treats `stopped` as unavailable and `_agent_execution_mode` blocks `launch_mode='none'`). **Resume** reverses it. The Phase 2 cold-start respects this — a disabled agent is never auto-started. (`wakeMode='disabled'` signals it in the dashboard.)

**Same-mode resident race guard (Phase 4).** A re-register by a DIFFERENT bridge of a resident identity whose prior same-mode bridge is still LIVE (heartbeat within the resident lease) is hard-rejected with `409` instead of silently superseding it and killing the live wrapper's in-flight work. `force=true` (wrappers: `AIFY_FORCE_REGISTER=1`) is the deliberate take-over escape hatch after the operator restarted the prior wrapper. Stale prior bridges fall through and are superseded normally (self-heal). This is RESIDENT-only: managed bridges keep latest-launch-wins (zombie reaping), and the visible-TUI managed model runs a legitimate `channel-sidecar` + `managed-wrapper-child` pair concurrently — neither trips the guard. *Why:* the operator wanted an error on a genuine registration race rather than a silent collision; the 60s-grained heartbeat means the guard is gated on liveness + an explicit force override so legitimate fast restarts can still take over. Supersedes the unconditional latest-wins behavior for the fresh-resident case (the 2026-05-23 carve-out note below describes the prior model). Helper: `_fresh_same_mode_bridge_conflict`.

## Current managed/resident runtime shape (2026-05-27)

**Decision.** Managed Codex and Hermes default to wrapper-backed PTYs (`managed_via_wrapper=["codex","hermes"]`). The environment bridge starts or reuses `codex-aify` / `hermes-aify`, but the wrapper's child MCP bridge owns channel/resident dispatch because it has the runtime-local app-server or gateway metadata. Managed Pi and OpenCode use native managed controllers with virtual terminal streams; they are not wrapper-backed. Resident-visible live wake is supported for Claude, Codex, and Hermes. Pi/OpenCode resident registrations are presence/debug metadata only until those runtimes expose a safe multi-client resident injection surface.

**Why.** The dashboard Console must show the same backing process that receives the turn. Hidden session creation and raw PTY typing both break that contract. Wrapper-backed Codex/Hermes preserve the visible TUI path; Pi/OpenCode stay managed-native because their current resident surfaces are single-client.

## Resident same-handle carve-out is heartbeat-aware (2026-05-23)

**Decision.** The supersession carve-out that protects same-logical-owner resident re-registers (so an `omp --mode rpc` child doesn't kill its parent's in-flight runs) now ONLY applies when the prior bridge_instance is still heartbeating within the 5-minute stale window. A bridge whose `last_seen` is older than that is a dead process — its row is superseded so the table doesn't accumulate zombie entries across restarts.

**Why.** Operator-reported 2026-05-23: comms-lead had 10+ leaked bridge_instances from May 21–22 claude-aify restarts, all sharing the same `session_handle` and `session_mode='resident'`, none superseded because the pre-fix carve-out unconditionally protected same-handle resident rows regardless of liveness. Each restart wrote a new row but left the old one alive in the DB.

**Why this preserves the original protection.** Legitimate multi-window resident scenarios (two operator shells on the same identity, or an RPC child registering under its parent's session_handle) heartbeat continuously while the processes are alive — their rows stay within the 5-min window, the carve-out still protects them. Only DEAD same-handle rows get superseded.

Test: `test_resident_stale_same_handle_bridge_IS_superseded_by_fresh_reregister`.

## Superseded fallback: Codex managed dispatch uses persistent `codex app-server` (2026-05-23)

**Decision.** This was the native managed fallback before wrapper-backed Codex became the default. Current managed Codex normally uses a bridge-owned `codex-aify` PTY and child bridge. The persistent `codex app-server` controller remains a fallback/debug path when wrapper mode is disabled or unavailable.

**Why.** Symmetry with pi (persistent `omp --mode rpc`) and hermes (persistent `hermes acp`). The prior managed-codex controller spawned a fresh `codex app-server` per turn, paying ~1–3s of startup cost every dispatch and never giving the operator a "one PID per agent" mental model. After this change all four managed runtimes (pi, hermes, codex, opencode) follow the same UX shape: one persistent process per agentId, native conversation continuity, streaming notifications into the synth terminal, idle-reaper cleanup.

**Why per-agent pool (not per-thread).** The thread is the conversation unit; the codex app-server can host many threads but in our model each agent owns one. Pool key = agentId keeps the dispatcher and pool aligned.

**Why we kept the WS app-server path separate.** Resident codex with a shared `codexAppServerUrl` is already pooled at the app-server process level — the WebSocket is the persistent backing. Adding a CodexSession in front would be redundant and harder to reason about. Routing in `createCodexController`: `executionMode==='managed' && !hasCodexLiveAppServer(config)` → CodexSession; else → legacy controller.

**RPC handler swap, not multiplexer.** `createRpcClient` / `createWebSocketRpcClient` gained `setOnNotification(handler)` so the pooled RPC can bind a fresh per-turn handler. Simpler than a multiplexer and keeps the per-turn state (`activeTurnId`, `finalText`, `activeItems`, quiet-timeout, MCP-tool-stall detection) in `CodexSession._runTurnInner` where it can be reasoned about as a single function.

Tests in `mcp/stdio/tests/codex-session.test.js` + `fixtures/fake-codex-app-server.mjs`.

## Superseded fallback: Hermes managed dispatch uses persistent `hermes acp` JSON-RPC (2026-05-23)

**Decision.** This was the native managed fallback before wrapper-backed Hermes became the default. Current managed Hermes normally uses a bridge-owned `hermes-aify` PTY and child bridge connected to the local Hermes gateway. The persistent ACP controller remains a fallback/debug path when wrapper mode is disabled or unavailable.

**Why.** Operator quote (2026-05-22): *"I do not want pseudo terminal input because i might write while other agent sends message in and it gets scrambled. We neeed to be able to send in background like with claude code pseudo terminal."* ACP is JSON-RPC stdio with a persistent sessionId — the bridge can stream `session/update` notifications without sharing a PTY with the operator. The prior `hermes chat -q` per-turn spawn could not stream incremental tokens, could not carry native conversation context (`--continue <name>` requires a pre-existing session, see Phase 7 rollback note in mcp/stdio/runtimes.js), and had to embed all prior context in the wire prompt every turn.

**Why per-agent pool (not per-session, not per-machine).** `agentId` is the unit the dispatcher already knows about. Multiple sessions sharing one child would require routing `session/update` notifications by `sessionId`, which is bug surface for negligible memory savings.

**Why we decline `terminal/*` client requests from the agent.** The bridge has no operator-safe sandbox for hermes-spawned child processes. Hermes falls back to its own sandbox if one is configured. Revisit when there's an operator demand.

**Wire format note.** ACP method names are slash-separated (`session/new`, `session/prompt`, `session/update`) but field names are camelCase (`sessionId`, `protocolVersion`, `stopReason`) — confirmed live against Hermes 0.14.0; see `docs/plans/notes/2026-05-23-hermes-acp-spike.md`. The `sessionUpdate` discriminator value is snake_case (`agent_message_chunk`, `agent_thought_chunk`, `tool_call`, ...). Tests live in `mcp/stdio/tests/hermes-acp-protocol.test.js` and `mcp/stdio/tests/hermes-session-acp.test.js` with the `fake-hermes-acp.mjs` stdio fixture.


## Runtime limits

| Capability | Claude Code | Codex | Hermes | OpenCode | Oh My Pi |
|------------|-------------|-------|--------|----------|----------|
| Managed workers | yes | yes | yes | yes | yes |
| Default managed backing | `claude-aify` channel PTY | `codex-aify` wrapper PTY | `hermes-aify` wrapper PTY | native controller | native OMP RPC |
| Resident visible-wake | `claude-live` | `codex-live` | `hermes-live` | presence only | presence only |
| Interrupt | yes | yes | yes | yes | yes |
| In-flight steering | channel/resident | yes | gateway steer/follow-up | no | yes |
| Active dispatch hard timeout | 12 h | 12 h | 12 h | 12 h | 12 h |

**One active dispatched run per agent.** Later dispatches from the same sender merge into a buffered pending run (see below).

**SSE clients** can message, inspect runs, and request dispatch — but they cannot host triggerable sessions or be local launchers.

## Wake modes

Every agent registration resolves to one of these wake modes. `comms_agent_info` reports the current one:

| Wake mode | Meaning |
|-----------|---------|
| `claude-live` | Resident Claude session started via `claude-aify`; woken through the local aify channel bridge. |
| `codex-live` | Resident Codex session started via `codex-aify`; woken through the shared local WebSocket app-server that the visible TUI uses. |
| `codex-thread-resume` | Resident Codex session started with plain `codex`; woken by resuming the bound `thread.id` in a separate background app-server. |
| `hermes-live` | Resident Hermes session started via `hermes-aify`; woken through the local Hermes dashboard gateway. |
| `presence-only` | Resident Pi/OpenCode metadata is visible, but triggerable delivery must use a managed runtime session. |
| `managed-worker` | Detached managed worker created by dashboard Environment spawn or `comms_spawn`. Not visible in a live user CLI. |
| `message-only` | Legacy/no-live binding. Normal `comms_send` rejects these targets instead of storing future work; older inbox-only records may still display this mode. |
| `claude-needs-channel` | Claude agent is registered but no alive `claude-aify` wrapper exists on this machine. Fix: launch one. |

## Managed workers are persistent identities, not persistent processes

**Decision.** Dashboard Environment spawn and `comms_spawn` create a stable managed-worker registration with saved runtime state, but the underlying Codex/Claude/OpenCode process is launched per dispatch run and torn down when that run finishes, fails, times out, or is interrupted.

**Why.** Keeping a long-lived hidden terminal process around for every worker would be harder to supervise, leak resources across idle periods, and make stale-worker cleanup much messier. The state we actually care about is the resumable conversation handle (`threadId`, `sessionId`, etc.), not the lifetime of a specific shell process.

**Consequence.** A manager can keep a personal stable worker pool (`reviewer-worker`, `tester-worker`, etc.) throughout a project and reuse the same logical sessions between dispatches, but "killing a worker" operationally means either interrupting its active run, clearing its saved runtime state, or removing its registration — not hunting for a permanently running background TUI.

## Stale-run cleanup has a short bridge-replacement grace window

**Decision.** The `/dispatch/claim` endpoint treats an active run owned by a different bridge as stale only after a short grace window. During that window the replacement bridge gets `blockedBy.reason = "active_run_owned_by_previous_bridge"` and does not claim more work. After the window, the server marks the orphaned run failed inline and proceeds to hand out queued work. If the active run is owned by the *same* bridge that's polling, the server still blocks as a bridge-side safety net.

**Why.** The previous behavior had a ~60-line tree of heuristics (superseded-bridge check, timestamp comparison, legacy-unowned detection) that tried to distinguish "genuinely busy" from "stale orphan" based on bridge_instances metadata. These heuristics had timing gaps: if a bridge died and a replacement registered slightly before the dead bridge's last claim, the timestamp comparison failed and the stale run permanently blocked all wake delivery for that agent.

The structural insight that eliminates the old heuristics: the bridge-side gate in `server.js` prevents a live bridge from calling `/dispatch/claim` while it has work in flight. Therefore, if a bridge IS calling claim, it has no local active run. Any DB-level "active" row for that agent owned by a *different* bridge is stale once it survives the bridge-replacement grace window. The grace window avoids the opposite race: a fresh bridge starts polling while the previous bridge is still finishing the run it just claimed.

**Bridge liveness as heartbeat.** As a side effect of every `/dispatch/claim` call, the server now updates `bridge_instances.last_seen`. When a bridge has an active run and skips the claim path, it calls `/agents/{id}/heartbeat` instead. This makes `last_seen` a reliable liveness signal for dashboard display without using it as a gate.

**Failed messages stay in inbox.** When an orphaned stale run is cleaned up after the grace window, the original message that created the dispatch is still in the agent's inbox. The agent can read and act on it via `comms_inbox` even though the tracked dispatch run was marked failed. No message content is lost.

## Steer requests are message-backed and stale-safe

**Decision.** `comms_send(..., steer=true)` still writes the inbox message first. If the target already has a live active run on a steer-capable runtime, the server appends a steer control to that run and records the source inbox message ID. When the bridge later marks the control `completed`, the inbox copy is auto-marked read. If the only active run is owned by a superseded bridge, the server waits through the same bridge-replacement grace window before failing that stale run and falling back to a normal queued dispatch instead of steering into dead state.

**Why.** Steering is advisory work-routing, not a separate message transport. The sender still expects an auditable inbox record. Before this fix, steer results could look like "queued behind active run `<same run id>`", and a steer sent while the DB still pointed at a dead bridge could disappear into a stale control queue. Recording the source message ID and treating superseded active runs as stale before steering eliminates both failure modes.

**Consequence.** A successful live steer no longer leaves an unread inbox copy behind. If the active run was stale, you may see that older run fail with an auto-heal summary while the new message queues normally for the replacement bridge.

## Dispatch buffering (cap 10)

**Decision.** When an agent is already running a dispatch and the same sender tries to queue another, new dispatches are merged into one pending buffered run instead of stacking. The buffer caps at 10 items; past that, new dispatches are rejected with `reason: "buffer_full"` in `notStarted`.

**Why.** Without it, a sender that panic-retries (or a channel that fans out aggressively) can pile up 50+ queued runs on a stuck agent. Those runs all claim to be "queued" but there is nothing the operator can do except cancel them one by one. Merging collapses panic-retries into a single growing envelope with per-item timestamps; the cap prevents unbounded body growth.

**Why per-sender.** Different senders are different conversations; merging across senders would lose the thread. The cap is per (sender, recipient) pair.

**History note.** An earlier implementation briefly merged queued work across all senders for a target. That looked efficient in the queue, but it confused contract ownership and could route handoff replies to the wrong requester. Current code intentionally merges only within one `(sender, recipient)` pair.

**Why 10.** Picked to be high enough that normal bursty workflows never hit it, low enough that a buggy sender can't grow a single run body past ~100 KB.

## Re-register is a full state refresh (except description)

**Decision.** `comms_register` on an existing agent overwrites `sessionHandle`, `runtime_state`, `cwd`, `role`, `runtime`, `machineId`, `runtimeConfig`, and capabilities with whatever the new request contains. The only exception is `description`: omitting it preserves the existing value; passing `""` clears it.

**Why not preserve everything.** Earlier versions preserved `sessionHandle` and `runtime_state` across re-register. That let stale Codex thread IDs survive a fresh `codex-aify` start and broke `thread/resume` with `AbsolutePathBuf` or `no rollout found`. Making re-register authoritative is simpler and matches the user's mental model: "I just re-registered, the record should reflect *this* session".

**Why keep description.** Description is human-facing team context ("I work on the NRD ingest pipeline"). It changes on a slow cadence and should survive the common "kill + restart + re-register" loop. The explicit `""` clear is there for when you genuinely want to reset it.

## Codex requires exact wrapper binding; Claude falls back to any alive wrapper

**Decision.** When resolving the runtime marker for an agent's cwd:
- **Claude Code** falls back to *any* alive `claude-aify` wrapper on the machine if there is no per-cwd marker. Registration succeeds with `claude-live` as long as at least one wrapper is running.
- **Codex** requires an exact match. If there are multiple live markers for different cwds, the bridge refuses to pick one and falls back to `message-only` unless the caller passes explicit `sessionHandle` + `appServerUrl`.

**Why the asymmetry.** Claude's resident-wake path only needs the channel bridge to be loaded into *any* Claude session — it's a process-level wake, not a per-thread one. Codex's resident-wake path binds to a specific `codex app-server` WebSocket URL owned by a specific `codex-aify` wrapper; picking the wrong wrapper means the wake goes to a different Codex session than the one the user registered.

**Clarification: wake delivery is per-agent, not per-machine.** The "any alive wrapper" fallback is about *registration*: whether the agent gets `claude-live` or `claude-needs-channel` as its wake mode. Once registered, each Claude session runs its own `claude-channel.js` instance that polls `/dispatch/claim` for only its own agentId. Multiple Claude agents on the same machine do not cross-talk and do not share a wake binding.

**Practical consequence.** In multi-tab Claude setups on the same machine, everything Just Works — each tab registers a distinct agentId and receives only its own dispatches. In multi-tab Codex setups, you need to register each tab with explicit `sessionHandle="$CODEX_THREAD_ID"` and `appServerUrl="$AIFY_CODEX_APP_SERVER_URL"` from inside that tab.

## Codex path format is chosen from connection type, not from the launcher

**Decision.** The cwd we send in Codex JSON-RPC requests (`turn/start` cwd, `turn/start` sandboxPolicy.writableRoots, `thread/start` cwd) is chosen by `resolveCodexRequestCwdFor` in `mcp/stdio/codex-errors.js`. When `appServerUrl` is set (resident `codex-live` sessions spawned by `codex-aify`), we send a native host path — on Windows that means forward-slash with drive letter (`C:/Docker/project`). When `appServerUrl` is empty (managed workers that the bridge spawns itself via `defaultCodexCommand()`), we defer to the legacy `codexWorkingPath(launcher, cwd)` transform, which applies the WSL translation (`C:/foo` → `/mnt/c/foo`) whenever the launcher is `wsl.exe`.

**Why.** On Windows, `defaultCodexCommand()` returns `wsl.exe -e codex app-server`, so the legacy transform unconditionally produces `/mnt/c/...` paths. That is correct for a WSL-hosted Codex process (Linux `Path::is_absolute()` accepts it) but wrong for a native-Windows Codex (Windows `Path::is_absolute()` requires a drive-letter prefix). `codex-aify` always launches a native Codex on the host OS and publishes its local WebSocket via `AIFY_CODEX_APP_SERVER_URL`, so the bridge was happily sending `/mnt/c/Docker/...` over JSON-RPC to a process that interpreted it as non-absolute. Codex's `AbsolutePathBuf::deserialize` then threw `"AbsolutePathBuf deserialized without a base path"` and every resident dispatch on Windows failed. This was the load-bearing root cause behind the long tail of AbsolutePathBuf reports: corrupt rollouts and the MSYS-PID marker bug were real, but fixing them left the path-format bug still reliably breaking dispatch on the very next run.

**Why the connection type and not the platform.** Linux users running `codex-aify` have no launcher drama (their `defaultCodexCommand()` is `codex`, not `wsl.exe`), and their managed-worker path already does the right thing. Only the interaction of (Windows host) × (codex-aify resident path) × (legacy launcher-derived transform) produced the bug, and the discriminator that cleanly separates the fix case from the pass-through case is whether we connect to an existing app-server vs spawn our own.

**Regression coverage.** `mcp/stdio/tests/codex-cwd-transform.test.js` asserts: resident (appServerUrl set) on Windows produces `C:/...`; managed (no appServerUrl) on Windows keeps the legacy `/mnt/c/...` output; Linux is unchanged; mixed-separator inputs collapse to a single form. `npm test` runs it with the other bridge tests.

## Backend rejects impossible live Codex cwd/machine combinations

**Decision.** `POST /agents` rejects resident Codex registrations that include an `appServerUrl` but pair an obviously wrong cwd format with the reported host family: `linux:` / `darwin:` machine IDs may not register drive-letter cwds like `C:/repo`, and `win32:` machine IDs may not register WSL-style `/mnt/c/repo` cwds.

**Why.** Those records are not just "suboptimal"; they are structurally broken for resident dispatch. A Linux/WSL Codex app-server cannot safely consume a Windows drive-letter cwd, and a native Windows Codex app-server cannot safely consume a `/mnt/...` cwd. Before this guard, the bad record looked healthy until the first dispatch failed deep inside Codex with `AbsolutePathBuf deserialized without a base path`, which was noisy, delayed, and easy to misdiagnose as a queue bug or stale bridge race.

**Scope.** The guard is intentionally narrow. It only applies to resident Codex registrations with a live `appServerUrl`, because that is the case where the backend knows the agent is binding to an existing host-native Codex app-server. Managed workers and non-live registrations keep the old behavior.

## Channel history is canonical-only

**Decision.** Channel read endpoints (`GET /channels`, `GET /channels/{name}`) count and return only canonical channel rows (`to_agent IS NULL`). Per-member inbox fan-out rows are not part of channel history.

**Why.** Channel send writes one canonical row plus one inbox delivery row per recipient. Treating both as channel history duplicated every logical post in the UI and MCP reads, inflated message counts, and made channels look noisy even when delivery worked correctly. Canonical-only reads preserve the actual conversation while leaving inbox fan-out intact for unread counts and wake delivery.

## Corrupt Codex rollouts auto-heal instead of failing forever

**Decision.** When the Codex controller's `thread/resume` call fails with `AbsolutePathBuf deserialized without a base path`, `AbsolutePathBufGuard`, `no rollout found for thread id`, or Codex's websocket frame-limit error (`Space limit exceeded` / `Message too long`), the bridge automatically calls `thread/start` to create a brand-new Codex thread, fires `onSessionHandleChange(newHandle)` to update the cached agent state and the backend's stored `sessionHandle`, and continues the current dispatch against the new thread. This applies to both managed workers and resident sessions. Classification lives in `mcp/stdio/codex-errors.js` (`detectCodexResumeFailure`) so it can be unit-tested without a live Codex.

**Why.** The failure happens inside Codex's app-server while loading the thread's on-disk rollout file; no amount of payload normalization on our side can make Codex accept a rollout it can't deserialize or send one that exceeds its websocket transport frame limit. Before this fix, resident mode threw an actionable error and gave up. In practice the user's Codex process usually kept the poisoned thread ID cached in memory and re-exported it to any child process's `$CODEX_THREAD_ID`, so the next "fresh" re-register passed the same poisoned UUID and the dispatch failed again. The cycle only broke when the user fully killed Codex AND moved the rollout file aside AND relaunched from the right directory AND passed a genuinely new thread ID on re-register — a four-step recipe that rarely landed on the first try.

**Trade-off for resident sessions.** The healed thread is a fresh Codex thread that is *not* the one attached to the user's visible TUI. Dispatched work runs in the background and completes successfully, but the user sees no activity in their interactive Codex session. The alternative — the prior behavior — was that dispatches failed forever with `AbsolutePathBuf` until the user executed the hard-reset sequence perfectly. "Work happens invisibly but reliably" is strictly better than "work fails visibly and reliably", and the user can still run the hard-reset sequence on their own schedule to restore full TUI visibility.

**Regression coverage.** `mcp/stdio/tests/codex-resume-failure.test.js` locks down classification against every error string we have observed from Codex, plus a handful of unrelated errors that must NOT trigger the heal. `npm test` from `mcp/stdio/` runs it along with the other two bridge tests.

## Runtime markers are written by the bridge, not the wrapper

**Decision.** The `claude-code` and `codex` runtime markers under `~/.local/state/aify-comms/runtime-markers/` are written by the long-lived MCP bridge processes (`claude-channel.js` for Claude, `server.js` for Codex when `AIFY_CODEX_APP_SERVER_URL` is set), not by the `claude-aify` / `codex-aify` bash wrappers. The bash wrappers no longer touch markers at all.

**Why.** The wrappers used to write markers via a short-lived `node runtime-markers.js write` CLI call, passing bash `$$` as the `pid` field. On Linux that worked — `$$` is a real long-lived kernel PID. On Git Bash for Windows, `$$` is an MSYS shell PID that does not exist in Windows's process table. The bridge's `isProcessAlive` check uses `process.kill(pid, 0)`, which on Windows only understands real Windows PIDs, so it returned false and `listRuntimeMarkers` auto-deleted the marker on the next read. Every claude-aify/codex-aify session on Windows silently lost its marker within a second, and the resulting fallbacks produced a long tail of "can't find live wake mode" symptoms: `claude-needs-channel` wake mode, Codex auto-discovery binding to stale threads, and every `AbsolutePathBuf` dispatch failure that kept returning even after the cwd normalization fixes landed.

**Consequence.** Marker writing now happens inside a process whose `process.pid` is a real long-lived Windows PID. When the bridge exits, it deletes its own marker; if it crashes, the dead PID is detected on the next read and auto-cleaned. The wrappers are simpler (no marker write, no marker cleanup trap) and can't poison the marker store with unreadable PIDs.

## Bridges self-heal on persistent failures

**Decision.** The stdio bridge retries transient HTTP errors up to 3 times with exponential backoff (250ms → 500ms → 1s), and auto-re-registers an agent from its cached state when either (a) the server returns `404` on `/agents/{id}` or `/dispatch/claim` for that agent, or (b) 4 consecutive claim attempts fail for any reason.

**Why.** The most common "stale bridge needs manual re-registration" symptom has two root causes: a transient network blip that the old code didn't retry, and the server legitimately forgetting about the agent (via `comms_clear`, an operator DELETE, or a DB rotation) with no way for the bridge to notice. The first is handled by retries. The second is handled by treating a 404 as "re-register from what I remember" rather than silently polling a dead `agentId`. Both paths use the `REMOTE_AGENT_STATE` cache that already existed — no new state introduced.

**Retry is method-whitelisted to prevent duplicate side effects.** `GET`, `PATCH`, and `DELETE` are always retried because they are idempotent by design. `POST` is only retried on a narrow whitelist of known-idempotent endpoints: `POST /agents` (INSERT OR REPLACE), `POST /agents/{id}/heartbeat`, and `POST /channels/{name}/join`. Non-idempotent POSTs — `/dispatch`, `/dispatch/claim`, `/dispatch/controls/claim`, `/messages/send`, `/channels/{name}/send` — fail fast on the first transient error and surface the error to the caller. Without this restriction, a connection that drops mid-response after the server has already processed a `/dispatch/claim` would retry and claim a second run, leaving the first one orphaned in `claimed` state.

**Limits.** Auto-re-register only works if the bridge has a cached registration for the agent (i.e. it was registered at least once in this process). If the bridge starts up cold against a server that doesn't know about the agent, there's nothing to re-register from — the caller still has to do the first registration manually. Auto-re-register also cannot recover agents that failed their *first* registration attempt, since no cache entry exists yet.

## Superseded bridges are blocked at claim time

**Decision.** When an agent re-registers, the server marks the old bridge instance as `superseded_by: <new bridge id>`. The `/dispatch/claim` endpoint rejects claims from any superseded bridge with `blockedBy: {reason: "bridge_superseded"}`. For Codex/OpenCode stdio bridges, claim also checks `runtimeState.bridgeInstanceId`; if a stale process keeps polling with an ID that is no longer current, claim returns `blockedBy: {reason: "bridge_not_current"}` before it can consume a queued run.

**Why.** Without this, an old `codex-aify` process that didn't exit cleanly would keep polling, keep claiming fresh runs, and keep failing them with its stale in-memory state — even though the code on disk had been updated and a new bridge was ready to handle the same work. Blocking old bridges at claim time makes re-register a definitive handoff. The `bridge_not_current` guard covers the edge case where the old bridge's row has disappeared or cannot be classified as superseded, but the agent's current runtime state clearly points at a newer bridge.

The old bridge stays alive and keeps polling (that's fine — polling is cheap) but can no longer steal work.

## The unread-notification hook is opt-in and fires after every tool call

**Decision.** `install.sh --with-hook` installs `notify-check.js` as a post-tool hook: `PostToolUse` with matcher `.*` on Claude and Codex (`install_claude_hook`, `install_codex_hook`), and `post_tool_call` with matcher `.*` on Hermes (`install_hermes_hook`). Once installed, a later `install.sh` run refreshes it even without the flag (`scripts/hook-installed.sh`). OpenCode has no hook. The script rate-limits itself to one inbox check per agent every 10 seconds and sends a liveness-only heartbeat; it never sets `turn_busy`.

**Why every tool, not `Bash`.** The matcher was once `Bash`, so an agent working only through Edit/Read/Write never checked its inbox. The rate limit bounds the cost of firing on every tool.

**Consequence.** An agent without the hook, or one that runs no tools, learns of unread messages only from `comms_inbox`; agents should still check it at natural points (start of a task, between major steps).

## Dashboard actions use data attributes and one dispatcher, not interpolated JavaScript

**Decision.** Dynamic dashboard buttons carry a `data-action` attribute and their values as data attributes, and one delegated click dispatcher (`service/new_dashboard/click-dispatch.mjs`) routes them. Nothing interpolates agent IDs, run IDs, subjects, or channel names into an inline `onclick` string.

**Why.** Agent IDs and message subjects can contain characters that are safe as data but unsafe inside a hand-built JavaScript string literal. The previous pattern caused broken buttons such as Follow up and Continue as when a value introduced a quote or unmatched escape. Data attributes keep dynamic values as data, never as code.

**Consequence.** Button behavior does not depend on display text, and a value containing a quote cannot break a handler.

## Home is an operations queue, not the audit log

**Decision.** The dashboard Home page highlights live blockers, pending handoff repairs, failed spawns, and failed/cancelled runs, but reviewed historical failures can be dismissed locally from Home. Runs, spawn requests, and event history remain in their dedicated audit views.

**Why.** A control-plane homepage becomes useless if old, already-understood failures permanently look urgent. Operators need a current work queue first, with audit detail one click away.

**Consequence.** Dismissal is a browser-local presentation choice. It does not delete messages, runs, spawn requests, sessions, or artifacts.

## Ended sessions are debug history

> **Updated 2026-06-04:** the Sessions page is now agent-centric (one row per registered agent, see the 2026-06-04 entry at the top), so the standalone **Show ended/debug sessions** toggle described below is gone — visibility is now driven by the per-agent live status and the Statuses ▾ multiselect. The underlying intent (quiet terminal sessions are debug history, not primary view) is unchanged.

**Decision.** Sessions with terminal quiet statuses (`ended`, `completed`, `cancelled`) are hidden from the normal Sessions table by default. The table exposes a **Show ended/debug sessions** toggle for lifecycle investigation.

**Why.** Managed sessions are backing records, and old records are useful when debugging recovery. They should not dominate the day-to-day operator view where the user wants running, starting, failed, or recoverable sessions.

**Consequence.** Session counts still include hidden history where useful, but the primary list stays focused on actionable session state.

## Claude channel bridge completes runs only after delivery succeeds

**Decision.** The `claude-channel.js` bridge claims a dispatch run, attempts delivery to the Claude session via MCP notification, and marks the run as `completed` only after the notification succeeds. If delivery throws, the bridge marks the run as `failed` instead of pretending it completed.

**Why.** The older "leave it running" model was wrong because the bridge cannot observe Claude's progress, so runs hung for hours. But marking the run `completed` before the notification actually fired was also wrong: a failed notification silently dropped work while the server claimed success. "Delivered" is only honest after the notification call returns successfully.

**Consequence.** Dispatch run history for Claude resident sessions still shows `completed` immediately after successful delivery, but failed notification attempts now surface as failed runs instead of false positives. The actual "did Claude do the work" tracking remains the message/reply flow (`comms_send` → `comms_inbox` → `comms_send` back with `inReplyTo`). Interrupt/steer controls for Claude resident sessions are not supported through the dispatch run — use `comms_send` instead.

## Dispatch tracks handoff, with explicit replies preferred

**Decision.** `comms_dispatch` requires a reply handoff by default, and `comms_send(type="request")` does too. `requireReply=false` does NOT release it for a `request`, `review` or `error`: `_contract_list_query` enrols those three by TYPE whatever the flag says, so the flag releases the handoff only for `info`, `response` and `approval`. (Corrected 2026-08-29. Whether the flag SHOULD be honoured for all six is an open question recorded in `reply_contract.py` and in the weak-points doc; this sentence describes what happens, not what should.) Agents are still expected to send their own explicit `comms_send(..., inReplyTo=...)` reply. A reply-dispatch back to the requester also satisfies the handoff. As a recovery path, a recent unthreaded direct `response`/`review`/`approval`/`error` from the worker to the requester satisfies the latest matching pending handoff for that pair. If a required reply is still missing when the run ends, the bridge mirrors the run result back to the requester as a fallback inbox handoff.

**Why.** Pure run summaries were too easy to miss in real manager/worker loops: work finished, but the requester saw an empty inbox and the lane looked dead until someone manually polled `comms_run_status`. Fully automatic replies were also too blunt because the bridge cannot reliably decide what the agent meant to report. The compromise is: require a real reply for work handoff, prefer an intentional agent-authored message, accept reply-dispatches as real handoffs too, but refuse to let the lane silently stall if that handoff never happens.

**Consequence.** Once a real reply is linked to the run, fallback mirror messages are not generated. If an older fallback mirror already exists and a late real reply is linked later, that mirror is auto-marked read so it stops polluting unread counts. The dashboard's `Pending Handoffs` repair action applies the same fallback mirroring to old terminal runs so stale "done but nobody was told" records can be forced into the requester's inbox.

**Claude resident caveat.** Claude resident notification runs that complete with `Delivered to Claude resident session` are delivery acknowledgements, not proof that Claude finished the task. Those rows are not counted as pending handoffs; the real handoff remains the message/reply flow.

**Unread caveat.** When a dispatch is claimed, the server marks the source inbox message as read for the target because the work was already injected into that runtime. Buffered `Pending updates` runs mark every included `MessageId` read on claim, not only the first message, so delivered batches do not keep resurfacing as unread work.

## Channel messages land in inbox

**Decision.** `comms_channel_send` delivers the message to every member's inbox. There is no separate "channel view" the agent has to poll.

**Why.** Coding agents don't keep long-lived UI windows open on channels. If channel messages lived only in channel history, agents would miss them unless they remembered to poll. Delivering to the inbox means the normal unread-notification flow covers channel traffic automatically.

## Identifier name constraints

**Decision.** Agent IDs, channel names, and shared-artifact names must match `^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$` — start with an alphanumeric, then up to 127 more alphanumerics, dots, underscores, or hyphens (max 128 total).

**Why.** These end up in URLs (`/agents/{id}/...`), filesystem paths (shared artifacts), and shell arguments. The strict regex prevents path traversal, URL escaping issues, and shell injection without having to sanitize at every call site.

## Dashboard console is a PTY the bridge owns; the service only relays

**Decision.** The dashboard "Console" runs a real PTY (`node-pty`) on the connected environment's bridge, not in the container. The service stores terminal rows and relays output/input/resize/stop as control records the bridge claims. `agent_sessions.owner_mode` flips to `console` while a console is attached and reverts to `managed` when the terminal reaches a terminal state.

**Why.** Operators need direct interactive CLI access to managed agents (and to bypass `claude -p` subscription locks). A PTY must run where the runtime runs — the host — so the service is deliberately a relay, never a process owner. `node-pty` is the same battle-tested substrate VS Code uses (ConPTY on Windows); the console problems were never the PTY layer, they were the relay/render plumbing.

**Consequence.** Bridge changes under `mcp/stdio/` do not need a container rebuild — they take effect on bridge restart. Console-only runtimes (e.g. Hermes) expose a terminal-delivery controller that rejects bridge active-dispatch claims with an actionable message instead of looking mysteriously "unsupported".

## Terminal output sequence is server-owned, monotonic, and streamed as deltas

**Decision.** The service assigns a strictly monotonic `output_seq` per terminal via a coalescing write queue; the bridge never assigns seq. The dashboard streams each `terminal_output` websocket frame's delta straight into the live xterm keyed by seq, and only falls back to a full render on initial mount.

**Why.** The original console flicker was a full `renderChat()` (DOM rebuild + xterm remount + full-buffer repaint) on every output chunk at ~80/sec. Monotonicity must be guaranteed in the queue, not derived from a request-time DB read — a stale `output_seq` read during an uncommitted flush could regress seq and make the dashboard silently drop fresh output. A per-terminal seq floor enforces this regardless of flush/commit timing.

**Consequence.** Output POST responses intentionally omit the (up to 64KB) buffer — the bridge only needs `outputSeq`/`status`; clients read full scrollback via `GET /terminals/{id}`.

**Broadcast ordering.** The live `terminal_output` websocket frame is emitted by the coalescing queue's flush (post-commit, one ordered batch per flush), NOT per-POST. Per-POST broadcasts ran in concurrent request coroutines, so their order did not match the seq assigned at enqueue; the dashboard's `seq <= lastSeq` dedupe then discarded an out-of-order frame, leaving a hole in the byte stream that desynced the terminal's ANSI state ("scrambled text when working"). Flushes are serialized per terminal, so flush-time broadcast is ordered and gap-free, and the dedupe is now correct (it only guards mount-overlap/replays). This also cuts websocket message volume.

## Coalescing terminal writes + `busy_timeout` keep the single SQLite writer alive

**Decision.** Terminal output is batched through an idle/max-latency coalescing queue before hitting SQLite, every connection sets `PRAGMA busy_timeout` (WAL is persistent at the file level), and OperationalError surfaces as a JSON 503, never an HTML 500.

**Why.** A runaway flickering console produced ~80–94 output POSTs/sec, saturating SQLite's single write lock and starving heartbeat/dispatch/spawn-claim writers — that DOS'd the control plane and produced "database is locked" 500s that the dashboard then failed to parse. Fixing the flicker removed the load source; coalescing + `busy_timeout` + a JSON error contract make the remaining contention graceful.

> **Update (2026-06-18):** this entry addressed the *terminal-output* load source and remains valid for it, but it was NOT the steady-state `database is locked` cause. That cause was the live-status cache being a SQLite table written on every dashboard poll (the read-path write storm + WAL bloat). It is resolved by moving the cache in-memory — see "Live-status cache is in-memory, not SQLite" at the top of this file.

## One live-state engine is the single source of truth for status

**Decision.** `list_agents`, `get_agent`, and every write endpoint (heartbeat, register, dispatch status) derive agent status from one `_compute_live_status_cache` / live-state engine. A bridge-instance id change alone never marks a *live* session offline; `starting` counts as live; a console terminal reaching an end state falls through to active-run/heartbeat truth rather than flat "offline". An attached console reports `working` only while it is *actively producing output* (terminal `updated_at` within `console_active_seconds`, default 90s); an attached-but-quiet console is `active` (reachable, idle), not `working`. The live terminal status is also mirrored onto `agent_sessions.terminal_status` on every output so it advances past `starting` — otherwise the engine reports a permanent transitioning "working" for an idle console.

**Why.** "Statuses broken" had several causes: bridge restarts rotate the instance id and were collapsing running agents to offline; spawn-in-progress sessions were briefly false-offline; console-owned agents looked offline after a normal stop even though managed fallback was live; and write endpoints disagreed with the dashboard because they used a different heuristic. A single engine removes the disagreement; the bridge-instance/live-session and `starting` rules stop the false-offline cases.

## Pi RPC heals dead sessions once, fails auth fast, never silently hangs

**Decision.** The Pi RPC controller classifies child output: auth/provider/401 failures fail fast (no heal — re-running won't fix credentials); a missing/dead saved session heals once to a fresh session (managed only, guarded against loops); resident mode fails visibly with an actionable clear-handle message. On heal the stale handle is cleared server-side (explicit `sessionHandle:""` + cleared runtime-state), not left to be rediscovered.

**Why.** A mis-routed `--model` once sent Pi to a credential-less provider and it hung ~18 min silently. Auth problems must surface immediately; dead-session problems should self-heal like Codex; resident sessions are operator-owned so the dashboard must not silently mutate them.

## Startup reconcile closes runs nothing will ever close

**Decision.** A bounded startup pass closes `delivered` dispatch runs that are result-linked, or stale with no required reply, or — a require_reply run that is stale **and** has no active owner (no queued/claimed/running run and no live session) to ever produce the reply.

**Why.** Hundreds of `delivered` runs accumulated that no code path would ever finish, inflating "reply pending" handoff metrics and making lanes look alive forever. The orphaned-require_reply case is gated on demonstrable no-owner so a run a live session could still answer is never closed prematurely.

## Wrapper session-mode is declared, not inferred

**Decision.** Every `*-aify` wrapper (`claude-aify`, `codex-aify`, `pi-aify`/`omp-aify`, `hermes-aify`) accepts explicit `--resident` and `--managed` flags. The wrapper reads `AIFY_SESSION_MODE` from its inherited env first; if unset, the flag wins; if neither, the wrapper auto-detects via TTY presence (`[ -t 0 ]`) — interactive launches default to `resident`, non-TTY launches default to `managed`. The wrapper exports `AIFY_SESSION_MODE=resident|managed` for its child `mcp/stdio/server.js`, which puts that mode into the `/agents` register call. `terminal-env.js` (the env builder used by bridge-spawned PTYs) always sets `AIFY_SESSION_MODE=managed`, so the inherited env wins for bridge-spawned wrappers regardless of TTY shape.

**Why.** Earlier, session_mode was guessed from registration context (no session_handle ⇒ managed; with handle ⇒ resident). That inference broke when bridge-spawned PTYs (which run inside a node-pty allocated TTY) auto-detected as `resident` and registered as resident, then collided with the real resident bridge for the same agent. The collision triggered scope-mismatched supersession and killed in-flight runs. Making mode an explicit declaration removes the ambiguity at the wire.

**Why TTY auto-detect as a fallback.** Operator-launched wrappers (the human types `pi-aify --aify-agent ...` in a terminal) almost always want resident. Container/bridge-spawned wrappers want managed. TTY presence is the single Unix-shell signal that distinguishes those cases and works identically on Ubuntu bash, macOS, and Git Bash for Windows.

**Why claude-aify always exports `AIFY_CHANNELS_ENABLED=1`.** claude-aify is the channels-aware Claude wrapper. Server-side, `runtime_config.channelEnabled=true` is the precondition for `_row_capabilities` keeping resident-run/interrupt/steer caps; without it the strip reduces caps to just `managed-run/resume` and preflight rejects live sends. Declaring the channel-enabled flag at register time removes the manual DB patching that earlier sessions needed.

## claude-aify wraps with --strict-mcp-config + minimal MCP config

> **Superseded 2026-05-25** (see below): strict mode is now opt-in via `AIFY_CLAUDE_STRICT_MCP`.

**Decision.** `claude-aify` always launches Claude with `--strict-mcp-config` and a runtime-generated minimal MCP config containing ONLY `aify-comms` and `aify-comms-channel`. The operator's broader `~/.claude.json` MCP server list is NOT loaded inside the `claude-aify` wrapper session. The minimal MCP config is written to a temp file via `mktemp`; cleaned up on shell exit.

**Why.** Known Claude Code bug ([anthropics/claude-code#38462](https://github.com/anthropics/claude-code/issues/38462), [#21341](https://github.com/anthropics/claude-code/issues/21341)): when Claude loads many stdio MCP servers simultaneously, the slower ones get stuck in `still connecting` state. `aify-comms-channel` was consistently losing the init race against the 13-server operator config and never finished its initialize handshake — Claude's `notifications/claude/channel` listener wasn't registered, so every channel-routed dispatch was silently dropped despite the bridge reporting `delivered`. Confirmed via `claude -p` diagnostic listing both `aify-comms` and `aify-comms-channel` as "still connecting".

Trade-off: operator's other MCP servers (browsermcp, github, gitlab, etc.) do NOT load inside `claude-aify` sessions. They still work in plain `claude` sessions outside the wrapper. Channel delivery reliability requires this isolation.

Applies to BOTH `claude-aify` modes (resident operator-launched AND managed bridge-spawned). Previous gating on `AIFY_SESSION_MODE=managed` only fixed the bridge-spawned case; operator's own session still hit the bug.

## cygpath -m converts SCRIPT_DIR for the wrapper's MCP config on Git Bash Windows

> **Superseded.** `install.sh` now converts every path a native Windows process reads through `path_for_node`, which runs `cygpath -w`, and the launchers are rendered from aify-wrapper's templates. The need below is unchanged: native Windows Node cannot open an MSYS `/c/...` path.

**Decision.** When generating `claude-aify` on Git Bash Windows, `install.sh` uses `cygpath -m "$SCRIPT_DIR"` to convert the install dir to mixed-mode Windows-native path format (`C:/Docker/aify-comms`) before substituting into the generated wrapper script. The wrapper's minimal MCP config emits this Windows-native path in the MCP server `args`. On Linux/Mac (no cygpath available), `SCRIPT_DIR` is already native and used directly.

**Why.** `install.sh` runs in Git Bash where `$SCRIPT_DIR` is MSYS format (`/c/Docker/aify-comms`). Native-Windows Claude cannot resolve that POSIX path when spawning MCP server children. The MCP servers fail to start even with `--strict-mcp-config` in place. Symptom: wrapper output showed `2 MCP servers failed` and Claude reported `aify-comms is currently disconnected` in conversational replies despite all the other fixes being correct.

## Bridges coerce `http://localhost` to `http://127.0.0.1` before fetching

**Decision.** Both `mcp/stdio/claude-channel.js` and `mcp/stdio/server.js` apply a `coerceLoopbackToIPv4` normalization to `AIFY_SERVER_URL` / `CLAUDE_MCP_SERVER_URL` and to every fallback URL in `SERVER_URLS`. Any `http://localhost[:port][/path]` is rewritten to `http://127.0.0.1[:port][/path]` at the point of use. Wrapper-generated MCP configs also emit `127.0.0.1` directly instead of `localhost`. The coercion is universal, not Windows-gated.

**Why.** Docker Desktop on Windows reports IPv6 port bindings (`docker port` shows both `0.0.0.0:8800` and `[::]:8800`) but its IPv6 port forwarding is unreliable in practice — connections to `::1` hang silently. Windows resolves `localhost` to IPv6 `::1` first, so node's `fetch()` and curl both hit the broken path. Every `/dispatch/claim` poll aborted at the bridge's `HTTP_TIMEOUT_MS` (20s), no run was ever claimed, no `notifications/claude/channel` was ever emitted. Symptom looked identical to a channel-registration bug, a wrong-allowlist bug, or a queue-routing bug — but the actual blocker was network-level. Confirmed live: `curl http://localhost:8800/health` from host timed out at 30s while `curl http://127.0.0.1:8800/health` returned in 30ms.

Coercion lives in the bridges rather than only in the wrapper template because operators can override `AIFY_SERVER_URL` from their shell or `~/.claude/settings.local.json`. A wrapper-only fix would miss those cases; a bridge-level fix protects against any future config that says `localhost`. Linux/macOS resolve `localhost` to IPv4 `127.0.0.1` by default so the coercion is a no-op there.

Hindsight: when channel-routed dispatches sit queued forever, time `curl --max-time 5 http://localhost:8800/health` before chasing channel-registration or allowlist hypotheses. The IPv6/loopback bug shows up first.

## insert_messages_via_console (rename + semantic invert of the old channel-only setting)

**Decision.** A single universal flag controls managed delivery semantics across ALL runtimes:

- `insert_messages_via_console=false` (default, target architecture) — managed dispatch flows through each runtime's proper delivery channel:
  - managed claude → `claude-channel.js` notifications inside the wrapper PTY (channel transport).
  - managed codex / pi / opencode → native RPC adapters (`createCodexController`, `createPiController`, opencode SDK) via `executionModes=["managed"]` /dispatch/claim polling.
  - No PTY-input typing.
- `insert_messages_via_console=true` (legacy / opt-in escape hatch) — bridge writes the dispatch body directly into the wrapper PTY as a bracketed-paste `terminal_control`. Operator-visible Console pop-up. Used as a working baseline when channel/RPC delivery is misconfigured or under investigation.

Earlier name was `claude_managed_channel_only` and gated ONLY the claude split with inverted polarity (channel mode was opt-in true). The rename:
- Names what the flag actually does ("insert messages via console" = type them into the PTY).
- Inverts the polarity so the proper-delivery path is the default and the PTY-input fallback is the explicit opt-in.
- Covers ALL managed runtimes, not just claude. Native managed runtimes (codex/pi/opencode) also route through native RPC instead of PTY-input under the default-false.

**Why.** Operator's framing: "we want to deliver messages via channels and `*-aify` bridges like we have." The PTY-input path was a workaround layered on top of the proper-delivery architecture. Making it opt-in clarifies the intended design and removes the visible "console pops up on first send" UX symptom from the default flow.

**Why a legacy escape hatch instead of removal.** Channel delivery for managed claude depends on Claude CLI's `--dangerously-load-development-channels` flag and a first-launch acknowledgement, which the service answers (see "The service answers one console dialog, and never a resume menu"). The via-console path stays as a working baseline for a host where channel delivery is misconfigured or under investigation.

**Implementation.** Helper renamed `_claude_managed_channel_only` → `_insert_messages_via_console`. All call sites inverted (was-true ↔ was-false). Routing in `send_message`:
- NATIVE_MANAGED runtimes: PTY-input branch gated on `_managed_terminal_backing_enabled AND _insert_messages_via_console`. Default-false falls through to native adapter delivery.
- CHANNEL_MANAGED (claude): PTY-input branch gated on `_insert_messages_via_console`. Default-false leaves the run launchable; `_apply_channel_routing_to_claude_runs` flips `execution_mode='channel'` so claude-channel.js claims it.

Tests: regression suite's `setUp` opts the whole legacy suite into via-console mode so historical contracts (`consoleDeliveries`, terminal-control inputs, idle-prompt closes) still apply. Tests for the new default override.

## Managed Claude routes via channel events, not PTY input

> **Stale names, 2026-09-18.** The setting below was renamed `insert_messages_via_console` with INVERTED polarity (see `service/api_core/settings.py`), and `_apply_channel_only_to_claude_runs` no longer exists. The routing decision stands; read the current rule in the rename entry above and in `service/api_core/channel_delivery.py`.

**Decision.** When `claude_managed_channel_only=true` (settings, default false in `DEFAULT_SETTINGS`), dispatches targeting managed claude-code agents are claimed by `claude-channel.js` over the channel transport and emitted to the agent as `<channel source="aify-comms-channel" ...>` MCP notifications instead of being typed into the wrapper PTY. `_apply_channel_only_to_claude_runs` flips `execution_mode='channel'` on those runs at create time; the PTY-routing branch in `send_message` is gated by `not _claude_managed_channel_only(settings)`.

**Why.** Channel delivery is the architecturally-correct path for Claude — same protocol resident Claude already uses, no terminal-output parsing, no bracketed-paste injection, no operator-visible terminal pollution. Channel delivery has worked for >1 month for resident Claude; extending it to managed Claude was the natural unification.

**Why a setting (history).** It began opt-in so operators could flip it live and roll back. The current setting is `insert_messages_via_console`, default `false`, which makes channel delivery the default and PTY typing the opt-in.

## Wrapper-PTY pre-spawn at spawn-request running (managed_pty_eager_spawn)

**Both settings are internal, default ON, and must stay on.** `managed_pty_eager_spawn` and `managed_terminal_backing_enabled` are declared in `service/api_core/settings_spec.py` with `shown=False`, so the dashboard never draws them. Under aify-env every managed worker starts from its terminal row, so turning `managed_terminal_backing_enabled` off stops every managed worker. They remain settings only because the legacy regression suites switch them to exercise the pre-console delivery paths. `validate_update` still accepts both on `PUT /settings`, so the switch exists; do not use it on a live host.

**What the eager spawn does.** With both on, the spawn request's running transition launches the console for the newly registered managed agent (`managed_pty_eager_spawn` in `service/api_core/running_spawn.py`), so the console exists before the first dispatch; later dispatches and a manual Start Console reuse that terminal. A launch failure here does not fail the spawn request's running transition; the dispatch path's lazy start is the safety net.

## Console-start reuses existing live wrapper terminal

**Decision.** `POST /api/v1/sessions/{id}/console/start` checks whether the agent_session already has a `terminal_id` pointing to a `terminal_sessions` row in `{starting, attached, running, active, idle, recovering}` before doing anything else. If so, it returns the existing terminal envelope with `reused:true` and appends a `console_attach_reused_existing` audit event — no new terminal_sessions row, no sibling wrapper PTY.

**Why.** Multiple operator clicks on Start Console (or auto-attach flows that hit the endpoint) used to spawn sibling PTYs even when a wrapper was already running for the agent. Sibling PTYs confused the dashboard ("which one is current?") and wasted host processes. The dispatch path already had the same reuse semantics via `_active_terminal_for_agent`; this brings the manual-start path to parity.

## RPC-child env gate: AIFY_BRIDGE_DISABLED is per-spawn, not global

**Decision.** `runtimeChildEnv` does NOT default `AIFY_BRIDGE_DISABLED` for wrapper children. The pi RPC child spawn (`omp --mode rpc`, now spawned by the persistent pool in `mcp/stdio/pi-session.js`; `createPiController` no longer exists) sets `AIFY_BRIDGE_DISABLED=1` + `AIFY_AGENT_ID=""` in its explicit per-call env. Other runtimes' wrapper spawns (claude-aify, codex-aify, hermes-aify, opencode) deliberately get the full aify env so their inner MCP servers function.

**Why.** Pi's `omp --mode rpc` child accidentally launches a nested `mcp/stdio/server.js` that would register as a sibling bridge for the same agent and supersede the resident bridge while its run is in flight. The flag tells server.js to exit cleanly at startup. An earlier attempt set this default in `runtimeChildEnv` and broke claude-code's MCP chain because claude-aify legitimately needs the aify env to function. Per-spawn declaration in `createPiController` is the targeted fix.

## Channel-eligible managed claude bypasses the managed-run cap check

**Decision.** In `_agent_execution_mode`, the "managed-run cap required" check is SKIPPED when the runtime is `_CHANNEL_MANAGED_RUNTIMES` AND the agent's `runtime_config.channelEnabled=true`. Dispatch flows through `execution_mode='channel'` instead. The inverse (no `channelEnabled` and no `managed-run`) is still rejected.

**Why.** Managed claude default capabilities deliberately omit `managed-run` because claude has no headless managed-run API — there's no `claude --print` style RPC for arbitrary turns. The actual delivery path for managed claude under `claude_managed_channel_only=true` is the wrapper-PTY's `claude-channel.js` which polls `/dispatch/claim` and emits channel notifications. The cap-check was rejecting these dispatches before the channel branch could fire. Deep-test on `e2e-test-claude` caught it: spawn worked, wrapper PTY attached, but initial-message dispatch was cancelled with `agent capabilities do not include "managed-run"`. The skip lets channel-eligible managed claude dispatches reach `execution_mode='channel'` and get claimed by the in-PTY subscriber.

## Channel-only routing applies at every dispatch-create site

**Decision.** Every `_create_dispatch_runs` call site that creates runs for managed claude — `send_message`, the spawn request's running transition, and the auto-mirrored handoff — calls `_apply_channel_routing_to_claude_runs(...)` after creation (it was `_apply_channel_only_to_claude_runs` when the setting was `claude_managed_channel_only`). Without the helper at a given site, runs stay `execution_mode='managed'` under the default `insert_messages_via_console=false`, and (because no managed-claude path exists end-to-end) sit queued forever.

**Why.** Initially only `send_message` applied channel-only. Spawn-time initial messages and auto-mirrored handoffs bypassed it. The deep e2e test exposed this — spawned `e2e-test-claude` got an initial-message run with `execution_mode='managed'` that no subscriber could claim. Centralizing the post-create helper at every create site is the durable fix; per-call sites add one line each.

## Same-logical-owner supersession scope

**Decision.** `bridge_instances` supersession is scoped to `(agent_id, machine_id, runtime, session_mode, session_handle)`. A new bridge that re-registers an agent with the SAME tuple supersedes prior bridge instances for that tuple only — it does NOT supersede bridges for the same agent with a different session_mode (resident vs managed) or a different session_handle.

**Why.** Earlier supersession was scoped to `(agent_id, machine_id)` only. That triggered when a managed wrapper PTY registered for an agent whose resident bridge was alive — the managed registration superseded the resident bridge and killed its in-flight runs. Scope narrowing to the full logical-owner tuple lets resident and managed sessions for the same agent coexist when that's the intent (e.g. operator runs claude-aify resident while managed claude-aify PTYs handle dashboard dispatch).

## Managed pi uses persistent RPC + synthesized terminal; resident pi uses watchdog mutex

**Decision.** A managed pi agent's `omp --mode rpc` child is now spawned ONCE per agent and reused across dispatches (lives in `mcp/stdio/pi-session.js`'s pool, indexed by `agentId`). Each `AgentSessionEvent` the child emits is formatted into a human-readable frame and streamed into a virtual `terminal_session` row (status='running', command='aify://virtual-rpc/pi') via the bridge's existing `/terminals/{id}/output` ingest path — so the dashboard sees what the bridge sees. The `--mode rpc` channel has no PTY, but the synthesized stream gives operators the same shape of feedback as the real pi-aify TUI. Resident pi kept a legacy per-dispatch `createPiControllerLegacy` path at the time; it has since been deleted (noted 2026-09-18). A soft watchdog (`GET /agents/{id}/pi-session-state` + the `omp-aify`/`pi-aify` wrapper) refuses to launch an external omp on the same session-id while the bridge owns it; `omp-aify --standalone` is the operator's override.

**Why.** Three earlier symptoms drove this: (1) every managed-pi dispatch paid the full `omp --resume` startup cost, ~3-8 seconds of wall time before the first token, because the child died at `agent_end`; (2) managed pi was an operator black box — no PTY to watch, no way to see what the agent was doing mid-turn, unlike claude-aify or codex-aify which have visible TUIs; (3) two pi processes on the same OMP session-id (one bridge-driven, one operator-driven) silently corrupt each other's session file, and OMP has no multiplexing per upstream issue [#436](https://github.com/can1357/oh-my-pi/issues/436). Persistent reuse fixes (1); the synthesized terminal fixes (2); the watchdog fixes (3). The synthesized stream is the closest UX we can deliver without an OMP feature shipping — see the architectural narrative in `docs/plans/pi-persistent-rpc.md`.

**Consequence.** A managed-pi agent's `runtime_state` now carries `virtualTerminal: true` + `virtualTerminalId: "vterm_..."`. The dashboard reading those fields knows the terminal is bridge-synthesized rather than a real PTY (no resize semantics, no ANSI control flow from a real shell, and stop tears down the persistent RPC rather than killing a PTY). Local `omp-aify` / `pi-aify` invocations check the watchdog and exit 1 with a clear refusal text when the bridge is currently driving the session — pass `--standalone --resume <other-id>` if you intentionally want a parallel session. The persistent child idle-times out at 24h by default (`AIFY_PI_IDLE_TIMEOUT_MS`) as a leak-safety valve; OMP doesn't currently document upper bounds on per-session resource accumulation, so the timer is conservative.

## Status taxonomy: available / online / working (persistent-worker model)

> **Historical evolution note:** this entry records the original split from `active`. The
> canonical model is now the proof-based vocabulary documented above; `idle` and `stale` were
> removed, and raw legacy values are normalized to `online`/`offline` at the boundary.

**Decision.** Replace the overloaded `active` status with a clearer split: `available` (env online, agent registered, no live worker — sending wakes it), `online` (worker alive, idle), `working` (worker handling a turn). The live-status engine no longer emits `active`. The discriminator between `available` and `online` is `agent_sessions.status IN _LIVE_SESSION_STATUSES` for the agent — that's the "worker present" signal. Stale-heartbeat → `offline` for both `online` and `available`; idle-warning fires only for `online`. Stop is a unified `POST /agents/{id}/stop-worker` endpoint that ends live sessions, marks any synthesized virtual terminal_session as stopped, clears `runtime_state.virtualTerminal*` pointers, and zeros `turn_busy` — agent goes online → available cleanly.

**Why.** Operator feedback during live testing on 2026-05-22: `active` meant both "ready, watching for work" (worker idle) and "registered but never spawned." Same dot color, totally different operational state. New taxonomy matches the operator's mental model — `available` is the wake-able-but-cold state, `online` is the ready-to-receive state, `working` is the busy state. Send-to-`available` already works because the existing per-runtime dispatch handlers (PiSession.acquirePiSession, claude-aify wrapper spawn) spawn workers on first dispatch — Phase 2 just unblocked the preflight gate for `available`. Per-runtime persistent worker reuse for codex/opencode (one app-server/SDK session per agent across turns, mirroring PiSession's pool) is scoped in docs/plans/persistent-worker-status-taxonomy.md but not yet implemented — UX-equivalent today since per-dispatch still works.

**Consequence at the time.** Dashboard status split `active` into `available`/`online`/`working`; the later proof-based rewrite reduced the public vocabulary to `working`/`online`/`available`/`blocked`/`offline`/`stopped`. The manual override `agents.status='stopped'` still wins via `_MANUAL_STATUSES`. Legacy bookmarks/saved filters that compared to `active` no longer match. Historical Hermes native fallback used `hermes chat -Q -q` / synthesized terminal output; current default managed Hermes uses wrapper-backed `hermes-aify` PTY delivery when `managed_via_wrapper` includes `hermes`. Architecture detail in `docs/plans/persistent-worker-status-taxonomy.md`.

## Synthesized terminal coverage extends to codex and opencode

**Decision.** Codex and opencode native managed fallback can emit synthesized `terminal_session` rows (`command='aify://virtual-rpc/codex'` or `aify://virtual-rpc/opencode'`, `runtime_state.virtualTerminal=true`). Current default managed Codex uses wrapper-backed `codex-aify` PTY delivery when `managed_via_wrapper` includes `codex`; the synthesized Codex controller remains the fallback when wrapper mode is disabled or unavailable. `createOpenCodeController` still pushes coarser frames (prompt echo, connecting marker, final reply, turn ended) because the opencode SDK doesn't expose granular tool events. Full persistent-worker pool refactors stay scoped in `docs/plans/persistent-worker-status-taxonomy.md` as deferred follow-up.

**Why.** Operator-reported (2026-05-22) "Codex - I wrote to him, he answered, but I didn't see any change in console. not inbound, no outbound." Symmetry expectation: if pi and hermes have synthesized terminal feeds, codex and opencode should too. The intermediate (per-dispatch with synth feed, no pool refactor) closes the operator-visible UX gap without the 3-5 day per-runtime refactor of PiSession-style pooling. The full persistent-worker version is still worth doing later for one-spawn-per-agent efficiency, but the visibility win was the immediate ask.

**Consequence.** Managed codex/opencode dispatches show Console activity end-to-end. The auto-close idle-workers reconciler and the stop-worker endpoint already operate on any `command in VIRTUAL_RPC_COMMAND_SET`, so lifecycle is wired automatically. Codex dispatches that fail (provider missing, executable not found, etc.) push a red `✗ error` frame and the run is marked failed via the bridge-side `.catch` retry (3× exponential backoff) — closes the operator-reported "stuck working" symptom from the same testing pass. Service-side `_close_orphaned_managed_runs` (default 5 min via `active_managed_run_stale_minutes`) catches the edge case where the bridge crashed entirely between claim and failure-PATCH.

## Symmetric turn-start / turn-end hooks across *-aify wrappers

**Decision.** Direct CLI typing (operator typing into `claude-aify` / `codex-aify` / `hermes-aify` WITHOUT going through aify-comms's dispatch path) now flips the agent to `working` on prompt submit and back to `online`/`available` on turn-end, symmetric with channel-route dispatches. New service endpoint `POST /agents/{id}/turn-start` (mirror of the existing `/turn-end`) sets `agent_turn_state.turn_busy=1`. Per-runtime hook installs target whichever event surface each CLI exposes:
- **claude-aify**: `~/.claude/settings.json` → `UserPromptSubmit` + `Stop` hooks (Claude Code's standard hook events).
- **codex-aify**: `~/.codex/hooks.json` → same schema (`UserPromptSubmit` + `Stop`). Inert on codex CLI versions that don't yet recognize those event names.
- **hermes-aify**: `~/.hermes/config.yaml` → shell hooks on `pre_llm_call` (turn-start) and `on_session_end` (turn-end), plus `pre_approval_request` / `post_approval_response` (`install_hermes_turn_hooks`).
- pi-aify / opencode-aify: no documented hook surface today, but the wrappers now export `AIFY_COMMS_URL` so future hook surfaces (or operator-written tooling) can call `/turn-start` `/turn-end` without additional setup.

**Why.** Operator-asked 2026-05-22 ("we want stuff to be symmetrical and work in same way"). Before this, only channel-route dispatches set `turn_busy` — direct typing left the dashboard showing `online` while the assistant was actively mid-turn. Symmetry across runtimes was the explicit ask.

**Consequence.** All *-aify wrappers now export `AIFY_COMMS_URL` (was only claude-aify). install.sh's `install_claude_turn_start_hook`, `install_codex_turn_hooks`, and `install_hermes_turn_hooks` wire the hooks. The queue-gate fix (next entry) leans on this signal — without it, `queueIfBusy=true` would still fire prematurely on direct-typing turns.

## Queue gate respects turn_busy

*(SUPERSEDED 2026-07-26: the delivery gates no longer use the 120s `TURN_BUSY_STALE_SECONDS` window; they read raw `turn_busy` bounded by the long ceiling. See "Delivery gates read raw `turn_busy`".)* **Decision.** `queueIfBusy=true` defers when ANY of `hasActiveRun`, `queuedRuns > 0`, or `agent_turn_state.turn_busy=1` (fresh, within `TURN_BUSY_STALE_SECONDS`) is true. Previously only the first two were checked.

**Why.** Operator-reported 2026-05-22 — clicking dashboard "Queue" sent the message immediately when the target was mid-turn. Repro: target received an `info` (`require_reply=0`) message; the dispatch_run auto-completed server-side on delivery (delivery-only path); the assistant kept working but `hasActiveRun=False` because no dispatch_run was in `claimed`/`running`. Queue therefore saw "not busy" and dispatched the next message immediately.

**Consequence.** Queue now correctly defers across `require_reply=0` dispatches AND across direct-CLI typing (because the turn-start hooks set `turn_busy`). Authoritative clear paths (Stop hook, reply-landing, orphan reconciler, 120s stale safety) remain unchanged.

## Bridge takeover on virtual rpc terminal_sessions

**Decision.** When a `POST /terminals/{id}/output` arrives with a `bridgeId` that differs from the terminal_session's stored `bridge_id` AND the terminal's `command` is in `VIRTUAL_RPC_COMMAND_SET`, ownership transfers to the new bridge (UPDATE bridge_id) and the write proceeds. Audit event `virtual_rpc_bridge_takeover` records the transition. Real PTY terminals (node-pty spawned by a specific bridge) keep the strict ownership check unchanged.

**Why.** Operator-reported 2026-05-22 — graph-tester-pi's synthesized Console showed "▶ turn started + —" indefinitely while chat kept getting fresh replies. Every dispatch since the bridge restart at 00:24 was claimed by a different bridge UUID (each restart picks a fresh `BRIDGE_INSTANCE_ID`). The strict `bridge_id` check at the output endpoint returned 409 for every new bridge's synth frames → frames dropped → terminal content frozen.

**Consequence.** Synthesized rpc terminals are now portable across bridge processes — the operator's frame stream stays continuous across restarts. Real PTY terminals (where ownership matters because a specific bridge spawned a specific node-pty process) keep their strict check; only the synth-row case relaxes.

**Revive-when-stopped (follow-up, `0a0231a`).** A subtle race surfaced after the initial takeover landed: bridge-supersession cleanup (`_stop_virtual_terminals_for_superseded_bridges`) can mark a synth terminal_session `stopped` while a new bridge is concurrently writing frames to it via `/terminals/{id}/output`. The takeover transferred ownership and the writes succeeded (frames appeared in `terminal_events`), but the row's `status='stopped'` lingered — dashboard kept saying "terminal is not running" even with frames streaming in. Bridge-takeover now ALSO revives the row when `current_status == 'stopped'` (`status='running'`, `stopped_at=NULL`, `error=''`). The arriving POST is hard proof the bridge is actively writing. Audit payload extended with `revived: bool`.

## Orphan-managed-run reaper covers terminal-mode runs too

**Decision.** `_close_orphaned_managed_runs` (the 5-min fast reaper) drops its `dispatch_mode != 'terminal'` exclusion and ALSO catches terminal-mode runs whose `claim_bridge_id` is empty. Same 5-min `active_managed_run_stale_minutes` window. Plus: the reaper now requires positive evidence of no progress (`NOT EXISTS dispatch_events since cutoff`) to avoid false-positive reaping of slow-claim clients.

**Why.** Operator-reported 2026-05-22 — hermes-test's queued run sat behind a terminal-mode running run with empty `claim_bridge_id` for 45+ minutes waiting for the generic 30-min `_discard_unusable_active_run` to catch up. The dispatch_mode!='terminal' exclusion was designed to avoid overlap with the generic reaper but was excluding exactly the case where the queue couldn't make progress. Adding the dispatch_events evidence requirement (code-review C1) hardens against false positives from legitimate slow clients.

**Consequence.** Stuck wrapper-PTY-backed dispatches now clear in 5 min instead of 30, unblocking queued messages. Same `active_managed_run_stale_minutes` setting tunes it. Legitimate in-flight runs that DO emit dispatch_events (the normal case) are untouched.

## Container name, repo name

The repo is `zimdin12/aify-comms` and the Docker container is `aify-comms-service`. Earlier versions used `aify-claude`; the rename is cosmetic and GitHub auto-redirects old URLs. If you see `aify-claude` in a log or filesystem path on an older install, it's the same project.

## Resident codex uses the existing WS app-server channel (no separate codex-channel.js)

**Decision.** Resident-codex dispatch delivery is handled by the existing `CodexLegacyController` (`mcp/stdio/controllers/codex-legacy-controller.js`; it was `createCodexControllerLegacy`). The main bridge claims resident-codex runs through `/dispatch/claim` (`mcp/stdio/dispatch-execution.js` with `executionModes` from `supportedExecutionModes`), `launchRuntimeRun` → `createCodexController` routes resident runs with `runtimeConfig.appServerUrl` set to `CodexLegacyController`, which connects WebSocket to the per-instance `codex app-server` launched by `codex-aify` `mcp/stdio/node_modules/aify-wrapper/wrappers/codex-aify.sh.in` and issues `turn/start` on the resident's active thread. We did NOT create a separate `codex-channel.js` mirroring `claude-channel.js`.

**Why.** `claude-channel.js` is a separate process because Anthropic's `notifications/claude/channel` mechanism requires a separate MCP server entry registered via `--dangerously-load-development-channels server:aify-comms-channel`. Codex has no equivalent constraint — its native JSON-RPC `turn/start` against an existing `threadId` is the right primitive and is already used by the legacy controller. A separate process would duplicate the WS client, initialize/initialized handshake, turn lifecycle notification handling, and turn/interrupt support that `CodexLegacyController` already implements, increasing the surface area for divergence bugs. The dispatch loop's `reportTurnBusy` pulse (`mcp/stdio/claude-channel.js`) and explicit clear (same file) already give resident codex the same status taxonomy as claude.

**Visibility note (codex #15320).** Externally-injected `turn/start` against a thread that a `codex --remote` TUI is attached to may not visibly render in the TUI live (history fixes up later). Mitigated by also pushing synth-terminal frames for resident dispatches — the dashboard Console pane shows the wake event reliably. The `executionMode === "managed"` gate on `terminalSinkProvider` in `runtimes.js` was lifted on 2026-05-24 so resident dispatches feed the same Console surface that managed dispatches always did.

**Reconsider if.** A future codex version ships a custom MCP notification primitive analogous to `notifications/claude/channel` that requires a separate MCP server entry to subscribe. At that point a real `codex-channel.js` is justified.

## Resident hermes uses `hermes dashboard --tui` as a hidden background gateway

> **Superseded 2026-05-31** by the visible-TUI model: session continuity is now a deterministic stable `--resume aify-<agentId>` (delivery discovers the session via WS `session.active_list`; as of 2026-09-18 `pickSessionForKey` is still exported from `hermes-gateway-protocol.js` but only tests call it); `aify.session.bind_transport` / `HermesResidentController` and the synth-frame visibility path are retired.
>
> **Historical-flag note (2026-06-04):** the `hermes dashboard --tui` shown below is the pre-0.15.1 gateway-host launch. Hermes 0.15.1 moved `--tui` to a top-level flag and the `dashboard` subcommand now rejects it, so the CURRENT gateway host launches plain `hermes dashboard …` (no `--tui`) — see the managed gateway-host decision above. The text below is preserved as the original record.

**Decision.** `hermes-aify` (`install.sh:install_hermes_wrapper`) spawns `hermes dashboard --tui --port <free> --host 127.0.0.1 --no-open --skip-build` as a background child, captures the ephemeral `__HERMES_SESSION_TOKEN__` from the dashboard's `/` HTML response (hermes' own `web_server.py`, not ours), then `exec hermes chat --tui` with `HERMES_TUI_GATEWAY_URL=ws://127.0.0.1:<port>/api/ws?token=<token>` in env. The Ink TUI attaches via WebSocket to that gateway (`ui-tui/src/gatewayClient.ts:resolveGatewayAttachUrl`) instead of spawning its own stdio sidecar. The aify-comms bridge also attaches to the same `/api/ws`; for inbound aify-comms messages it calls `session.resume` on the durable Hermes session key, uses the returned bridge-owned short sid for `prompt.submit` / `session.steer`, and translates real gateway `event` frames (`message.delta`, `message.complete`, `tool.start`, `tool.complete`) into run output and chat replies. The operator's original TUI owns a different in-memory sid, so it is not expected to render bridge-injected resident dispatches live.

**Why.** Symmetric with the codex resident path at the control-plane level (`codex-aify` runs a local app server; `hermes-aify` runs a local gateway), but not identical at the visible terminal layer. Hermes's public gateway methods take the short in-memory sid, and `session.list` / `session.most_recent` expose durable session keys rather than the operator TUI's sid. `session.resume` is therefore required before `prompt.submit`. Mid-run insertion remains available through `session.steer` when the bridge-owned sid is busy.

**Why not `hermes acp` or `hermes gateway run`.** `hermes acp` is the bridge's managed path and is single-client by design (single `_conn` per session) — can't be shared with an operator's TUI. `hermes gateway run` is for messaging-platform integrations (Telegram/Discord/etc.), NOT the TUI gateway — the name collision misled initial research.

**Visibility.** Synth-terminal frames pushed in `HermesResidentController` show the dispatched prompt and streamed reply in dashboard Console. The operator's separate native Hermes TUI may remain visually idle during a bridge-dispatched turn; run events and aify-comms replies are the authoritative delivery evidence.

**Bypass (retired: `AIFY_HERMES_SKIP_GATEWAY` is read by nothing now).** `AIFY_HERMES_SKIP_GATEWAY=1` fell back to plain `hermes` exec for operators who don't want the dashboard child or have a broken install. Graceful internal fallback to plain hermes if any wrapper step fails (port allocation, dashboard timeout, token parse) — broken gateway never blocks operator-typed hermes.

**Reconsider if.** Upstream ships a dedicated `hermes chat --listen` flag that embeds the WS server in the chat process itself. At that point we drop the dashboard child and use the chat-embedded gateway directly.

## Dashboard Session Console widget cache + xterm.js render

**Decision (2026-05-24).** Dashboard Session Console renders the live PTY via xterm.js when an agent has a `runtime_state.virtualTerminalId` or `terminalId`. Iframe (hermes web UI) and synth WS-attached widgets are fallbacks for resident agents the bridge can't see. Widget choice is gated by a pure helper `chooseSessionConsoleWidget` (`service/new_dashboard/app.js`) that caches the most-recent terminalId per session in `state.sessionTerminals` and prefers the cached id over the live one when the live one disappears.

**Why the cache.** `_stop_virtual_terminals_for_superseded_bridges` (`service/routers/agents/shared.py`) runs from `_repair_*` reconcilers on every list-sessions refresh and clears `runtime_state.virtualTerminalId` when bridge ownership transitions. Combined with the per-dispatch controller dispose lifecycle and operator-stop paths, the field oscillates set→unset→set over the lifetime of a managed agent. Without the cache the dashboard would teardown+remount xterm on every list refresh — operator-visible flicker between iframe and xterm mid-conversation (2026-05-24 bug report).

**Reconsider if.** The server-side clear paths get reconciled into a single source of truth (e.g. the bridge writes through the supersede transition rather than the server stomping it), in which case the cache becomes redundant.

## Codex initial-thread-start persistence gap

**Decision (2026-05-24).** `CodexSession._handshake` (`mcp/stdio/codex-session.js`) fires `callbacks.onSessionHandleChange(this.threadId, {reason: "initial_thread_start"})` immediately after the no-hint `_startFreshThread` path, mirroring the existing heal-after-failure notification. Without this, the first managed dispatch creates a codex thread that the bridge knows about but never persists into `agents.session_handle` in the service DB — subsequent Console PTY launches read an empty handle and the bridge can't even theoretically recover the thread after a restart.

## Open architectural items: managed Console PTY can't share state with bridge

**Known limitations as of 2026-05-24:**

- **Codex managed Console PTY starts a fresh app-server**, not the bridge's existing one (`mcp/stdio/node_modules/aify-wrapper/wrappers/codex-aify.sh.in` allocates a new port per `codex-aify` invocation; the wrapper has no flag to attach to a pre-existing `codex app-server` URL). The bridge's `CodexSession` and the wrapper PTY are two separate app-server processes with two separate thread states. Operator-visible: clicking Open Console for a managed codex agent shows a brand new codex prompt, not the agent's running context. Bridge dispatches still deliver correctly via the bridge's own app-server connection — the Console PTY is supplementary visibility only.
- **Pi managed wrapper PTY exits with bridge-owned mutex.** `pi-aify` (`mcp/stdio/node_modules/aify-wrapper/wrappers/pi-aify.sh.in`) probes `GET /agents/<id>/pi-session-state` at startup and refuses to launch when `bridgeOwned: true`. The bridge's persistent `PiSession` claims that mutex on every dispatch via `acquirePiSession` (`mcp/stdio/pi-session.js`). Result: managed pi Console PTY launched via `_ensure_managed_pty_for_dispatch` exits 1 before omp ever runs. The synth-terminal view of `omp --mode rpc` is the only operator-visible surface for managed pi.

**Why not fix individually.** Both stem from the same architectural choice: managed agents have TWO competing backings — the bridge's native RPC adapter (`CodexSession` / `HermesSession` / `PiSession`) AND the (sometimes spawned) wrapper PTY. They don't share state. The proper fix is the **unified-backing refactor**: managed agents always go through `_ensure_managed_pty_for_dispatch` → `*-aify` in PTY → the wrapper's in-process bridge claims dispatches just like resident agents do. Drop the native RPC adapters for managed entirely. Same code path resident & managed. Significant change to dispatch routing; deferred pending operator confirmation.

## 2026-05-25 — claude-aify loads operator's full MCP list by default

**Decision (2026-05-25).** `install_claude_wrapper` (`install_claude_wrapper` in `install.sh`) no longer forces `--strict-mcp-config` on the spawned `claude` process. Default behavior is now "let claude load the operator's full `~/.claude.json` mcpServers list" — which already contains `aify-comms` and `aify-comms-channel` because `install_claude_config` merges them in at install time. The strict two-server temp config and `--strict-mcp-config` flag are still emitted, but only when the launching shell sets `AIFY_CLAUDE_STRICT_MCP=1`.

**Why.** The legacy always-strict behavior was a workaround for upstream Claude Code MCP init race (issues #38462 / #21341): when many stdio MCP servers compete for init, slower ones (including `aify-comms-channel`) get stuck in "still connecting" state and channel notifications never deliver. The workaround shipped channel-wake reliability but cost operators visibility into every *other* MCP server inside the wrapper — `aify-project-graph`, `github`, `browsermcp`, etc. were silently missing from claude-aify sessions even though their Skill files propagated. Operator pain over weeks ("why can't I use my MCP tools in claude-aify?") outweighed the residual race risk, especially since many operator setups don't trigger the race at all.

**Residual risk.** When the init race re-bites, channel-routed dispatches stop reaching the model — they queue at the service and never surface. Symptom: `comms_send` returns success, the dashboard shows a queued turn, but the receiving claude-aify session never wakes. Recovery: set `AIFY_CLAUDE_STRICT_MCP=1` in the launching shell and relaunch the wrapper. The two-server config restores guaranteed channel wake at the cost of the other MCP servers.

**Reconsider if.** Upstream Claude Code fixes the MCP init race (#38462 / #21341 close) — at which point the env-var escape hatch becomes dead code and can be removed. Until then, keep both branches.

**Plan 4 Task 15 verification (2026-05-25):** Wrapper redeployed at `~/.local/bin/claude-aify` (May 25 17:47) post-`./install.sh --client claude`. Static check: install.sh's claude-aify wrapper-generation gates `--strict-mcp-config` behind `AIFY_CLAUDE_STRICT_MCP=1` (verified by `mcp/stdio/tests/install-claude-strict-mcp.test.js`). Operator-side live smoke pending — should be done when operator returns: launch fresh `claude-aify` and verify `/mcp` lists the full `~/.claude.json` mcpServers (aify-comms, aify-comms-channel, browsermcp, github, aify-project-graph, etc.). If MCPs are still missing, root cause is deeper than the env-gate and needs investigation.

## 2026-05-25 — RuntimeAdapter foundation + unified session-handle capture

**Decision:** Introduce a `RuntimeAdapter` abstract class in `mcp/stdio/adapters/` with one concrete subclass per supported runtime (claude-code, codex, hermes, pi, opencode). Plan 1 implements session-lifecycle methods (`getCurrentSessionId`, `resumeArgs`, `normalizeSessionHandle`, `normalizeModelOverride`, `diagnosticEnv`). Bridge consumes the adapter to (a) report the current runtime session id in the startup banner, (b) fill `sessionHandle` in `comms_register` payloads, and (c) PATCH `/api/v1/agents/{id}/session-handle` every 60s when the handle changes.

The dashboard Console's `_default_console_command` is simplified to use the stored handle for `--resume` across all runtimes. The codex carve-out (always-fresh) is removed; codex-aify gains a try-resume-then-fresh fallback so a stale session file degrades gracefully instead of breaking the wrapper.

**Why:** Operator-reported "missing handles all the time" — `agents.session_handle` stayed empty for wrapper-backed managed agents because nothing was reporting back the runtime-created session id after first launch. Each runtime had its own ad-hoc capture path (`extractPiSessionState`, codex app-server events, hermes gateway query, claude channel sidecar) and the new `managed_via_wrapper` flow bypassed them all. The adapter pattern collapses every future per-runtime quirk to one method per runtime.

**Plans 2 and 3 (not yet implemented):** Plan 2 fills in the capability flags (`supportsResident`, `supportsManaged`, `supportsSteering`, `supportsInterrupt`, `supportsMultiClient`, `preferredDeliveryMode`) and routes pi delivery away from `pi-session-resume`'s spawn-fresh-worker pattern into `managed_via_wrapper`. Plan 3 extracts a Python `service/runtimes/` package and migrates `_default_console_command`, the dispatch dispatcher, and the delivery shims to consume adapter calls instead of branching on `runtime == "..."`.

**Trade-off accepted:** The very first turn of a brand-new agent still launches fresh (no handle exists yet); the first heartbeat (≤60s after that turn) captures the new id. Mid-session `/clear` operations (claude) won't update the env var the bridge already has cached — operator must restart the wrapper to recapture. Both are documented as known limitations.

**See also:** `docs/superpowers/specs/2026-05-25-runtime-adapter-design.md`, `docs/superpowers/plans/2026-05-25-plan1-runtime-adapter-session-handle.md`.

## 2026-05-25 — Plan 2: Runtime capabilities + pi delivery flip

**Decision:** Extend the Plan 1 `RuntimeAdapter` foundation with six capability properties (`supportsResident`, `supportsManaged`, `supportsSteering`, `supportsInterrupt`, `supportsMultiClient`, `preferredDeliveryMode`) implemented in both languages — JS adapter classes in `mcp/stdio/adapters/` (Plan 1 location) and a new mirror Python package at `service/runtimes/`. Cross-language consistency enforced by `service/tests/test_runtime_adapter_consistency.py` running `node mcp/stdio/scripts/dump-capabilities.mjs`.

Drop the `pi-session-resume` spawn-fresh-worker delivery pattern. Current Pi managed delivery uses the persistent native `omp --mode rpc` controller and virtual terminal stream; Pi is not routed through `managed_via_wrapper` because OMP is single-client and the dashboard Console must share the same bridge-owned RPC child. Legacy resident-Pi rows may be marked for migration, but normal ownership changes are manual through **Switch to resident/managed**.

Migrate the consumer call sites pi-flip touches: `_managed_via_wrapper_for_runtime`, `_default_capabilities_for`, `defaultCapabilitiesForRuntime`, `controlCapabilitiesForRuntime`. Remaining per-runtime branches in api_v2.py (`_default_console_command`, dispatch dispatcher, delivery shims) defer to Plan 3.

**Why:** Operator-reported recurring pi pain (`--model unknown`, `No API key for cloudflare-ai-gateway`) traced to the spawn-fresh-worker pattern. Pi's single-client RPC mutex makes resident/parallel wrapper delivery impossible without a multi-client gateway OMP doesn't provide. The fix is structural: dashboard-managed Pi owns one persistent RPC child and exposes it as a virtual terminal instead of spawning sibling `omp-aify` PTYs.

**Plan 3 (next):** Fill in `consoleCommand`, `injectMessage`, `interrupt`, `steer` on both adapter packages and migrate the remaining per-runtime branches.

**See:** `docs/superpowers/specs/2026-05-25-runtime-adapter-plan2-capabilities-design.md`, `docs/superpowers/plans/2026-05-25-plan2-runtime-capabilities-and-pi-flip.md`.

## 2026-05-25 — Plan 3: Controllers + delivery migration

**Decision:** Complete the `RuntimeAdapter` foundation by adding remaining Plan 3 methods (Python: `console_command`, `wrapper_name`, `is_resident_ready`; JS: `controllerFor` + delegate methods), extracting per-runtime controllers from `mcp/stdio/runtimes.js` into individual `mcp/stdio/controllers/<runtime>-controller.js` files, and migrating `_default_console_command`, `_default_capabilities_for`, and `launchRuntimeRun` to consume the adapter contract.

Closes #120 — restores the `channelEnabled` per-config resident gate that Plan 2 Task 14 simplification dropped. Claude resident agents now correctly require `runtime_config.channelEnabled=True` before advertising `resident-run`.

11 controller files now live under `mcp/stdio/controllers/`:
- `base-controller.js` (abstract)
- `opencode-controller.js`, `pi-controller.js`, `claude-controller.js`
- `hermes-controller.js` + `hermes-resident-controller.js` + `hermes-managed-controller.js` + `hermes-single-shot-controller.js`
- `codex-controller.js` + `codex-managed-controller.js` + `codex-legacy-controller.js` + `codex-legacy-helpers.js`

All ≤400 lines per the 500-line rule. `mcp/stdio/runtimes.js` shrank from 4106 → 2110 lines (still above the ≤350 target — the remaining 2110 are reusable helpers, follow-up tracked).

Module-load cycle (`adapters/X → controllers/X → runtimes.js → adapters/index.js → adapters/X`) was broken in Plan 3 Task 7.5 via lazy REGISTRY construction in `adapters/index.js` plus a `runtimes-helpers.js` re-export boundary for controllers.

**Why:** Operator's 500-line file rule + clean-architecture-always preference. `runtimes.js` was a 4100-line monolith — the worst in the codebase. Plan 3 splits the per-runtime delivery code into testable per-file modules. Adapter consumers (`_default_console_command` etc.) had per-runtime if-branches that grew quadratically with each new feature; Plan 3 collapses them to one rule.

**Follow-ups tracked:** runtimes.js helper extraction (the 2110 → ≤500 path is mapped — 4 clusters in `codex-config-helpers.js`, `codex-live-discovery.js`, `executable-resolution.js`, `rpc-clients.js`).

**See:** `docs/superpowers/specs/2026-05-25-runtime-adapter-plan3-controllers-and-delivery-design.md`, `docs/superpowers/plans/2026-05-25-plan3-controllers-and-delivery.md`.

## 2026-05-25 — Plan 4: Status, session-handle, default-path fixes

**Decision:** Close 12 operator-surfaced gaps from Plans 1+2+3 live testing.
Flip wrapper-backed delivery to default for Codex/Hermes (`managed_via_wrapper: ["codex","hermes"]` + `managed_pty_eager_spawn: true`). Pi stays structurally excluded from wrapper mode and uses persistent native OMP RPC; OpenCode uses its native controller. Per-adapter `discoverSessionId()` closes the "missing handles" gap for fresh managed launches where handles exist. Bridge heartbeat falls back to discoverSessionId when env-read returns null. Status taxonomy stops lying — managed agents without a live worker show `available` not `online`; new `ready` status sits between `online` and `working` (handshake-complete signal emitted by each controller). New `mcp/stdio/turn-busy-heartbeat.js` keeps `working` fresh during long turns. codex-aify wrapper probe accepts multi-layout codex session storage. `hermes-session-resume` wake-mode removed entirely (gateway path is the single source). `redeploy.sh` helper auto-detects installed wrappers and refreshes them after pulls.

**Why:** Operator-driven live testing after Plans 1+2+3 surfaced a tight cluster of issues each blocking everyday use. Plan 4 is the "polish layer that makes the architecture deployable."

**See:** `docs/superpowers/specs/2026-05-25-plan4-status-and-session-handle-fixes-design.md`,
`docs/superpowers/plans/2026-05-25-plan4-status-and-session-handle-fixes.md`.

## 2026-05-26 — Hermes-aify dashboard probe falls through silently when web_dist missing (Plan 5 Section A)

**Symptom.** Operator launches `hermes-aify`; agent registers but `wakeMode='hermes-missing-handle'`. `AIFY_HERMES_GATEWAY_URL` is unset in the shell. Resident hermes dispatches fail to wake the agent. Tiny (~240 byte) log files in `~/.local/state/aify-comms/hermes-aify-dashboard-*.log` contain only `✗ --skip-build was passed but no web dist found`.

**Architectural gap.** The wrapper invoked `hermes dashboard --tui --skip-build` to obtain a gateway URL, but never pre-built `hermes_cli/web_dist`. The dashboard subcommand exited immediately, `wait_for_http` timed out (30s), and the wrapper silently `exec`'d plain `hermes` without exporting `AIFY_HERMES_GATEWAY_URL`. Inside that plain shell the aify-comms MCP child registered with `runtime_config={}` and the server resolved a non-live wake mode. No visible error.

**Fix.** `install.sh --client hermes` now runs `npm install && npm run build` against the hermes web tree once at install (`install.sh`, commit `5057383`). The wrapper additionally prints a loud WARNING when it falls back to plain hermes (`7a544e8`) instead of failing silently. Right boundary: the build is a one-time install concern, not a per-launch cost; the WARNING is a runtime concern that keeps operator visibility intact when the install step was skipped or partial.

**See:** `docs/superpowers/specs/2026-05-25-plan5-plan4-fix-three-root-causes-design.md` Section A.

## 2026-05-26 — Channel-claim must be symmetric across runtimes (Plan 5 Section B)

**Symptom.** After Plan 4 flipped wrapper-backed delivery on for codex/hermes/pi, dashboard sends to graph-dev (codex managed), pi-managed, and hermes-managed agents stayed `status='queued', execution_mode='channel', claim_bridge_id=''` forever. Bridges were alive and heartbeating. Identical symptom across three runtimes.

**Architectural gap.** Plan 4 set the server route to `execution_mode='channel'` for any wrapper-backed runtime (`service/api_core/capabilities.py`, `_agent_execution_mode`), but the claim-side whitelist `_CHANNEL_MANAGED_RUNTIMES` only contained `claude-code`. Bridges for codex/hermes/pi never even requested `'channel'` in their claim poll (`dispatch-execution.js`), and the server would have rejected them at the claim gate anyway. Plan 4 was asymmetric: route added without claim added.

**Fix.** Introduced `_CHANNEL_CLAIM_RUNTIMES = _CHANNEL_MANAGED_RUNTIMES | {"codex","hermes","pi"}` in `service/api_core/channel_coldstart.py` (the *claim* whitelist, distinct from the route-routing set) — commit `ec363cf`. Bridges advertise `'channel'` for managed + wrapper-backed runtimes (`3bcbac2`). Controllers route channel-mode claims to the same runtime-native inject path used by resident-channel (`0beab57`). Right boundary: the bridge inside a wrapper-backed managed PTY is structurally identical to a resident bridge — same process, same inject path — so symmetric claim respects that, and a separate `_CHANNEL_CLAIM_RUNTIMES` set preserves the route/claim distinction without conflating concerns.

**See:** `docs/superpowers/specs/2026-05-25-plan5-plan4-fix-three-root-causes-design.md` Section B.

## 2026-05-26 — Live-state cache must not lie about 'online' (Plan 5 Section C)

**Symptom.** Dashboard shows a managed agent as `online` indefinitely after its wrapper PTY exited. No Console widget loads. `terminal_sessions` row is `stopped`/`failed`/missing, but `agent_live_state.status='online'` with `refresh_after` long past — and never re-validated on read.

**Architectural gap.** `_compute_live_status_cache` (`service/api_core/channel_delivery.py`) computed `has_live_worker` correctly when invoked, but the cache's `refresh_after` was keyed off heartbeat freshness, not worker presence. A parallel heartbeat (from a sibling bridge or operator's own session) kept the agent's `last_seen` fresh, so `refresh_after` stayed in the future and the cache was never re-validated. The Plan 4 Task 10 implementer claimed the cache implemented the new taxonomy "correctly" — that claim only covered the db-less fallback path.

**Fix.** Added `_enforce_live_worker_gate` in `service/api_core/registration_gates.py`, called at every agent read (every agent read) — commits `b58142e` + `f38f57d`. Before returning `status='online'` for a managed wrapper-backed agent, the gate validates that a non-`stopped`/`failed` `terminal_sessions` row exists. If not, downgrade to `available` and write back to `agent_live_state` so the next read is also corrected. *(Superseded 2026-06-18: the gate is READ-ONLY; it corrects only the response, and the 60s reconcile persists the same correction. See the comment in `_enforce_live_worker_gate`.)* Right boundary: the API read path is the cheapest, most self-correcting place to enforce the invariant — the cache stays for performance but cannot lie on the way out.

**See:** `docs/superpowers/specs/2026-05-25-plan5-plan4-fix-three-root-causes-design.md` Section C.


## 2026-05-26 — `/dispatch` must respect Plan 5 channel route (extra-check follow-up)

**Symptom.** `comms_dispatch` to a wrapper-backed managed codex/hermes/pi agent routed via raw PTY keystrokes (`console_recipients`) instead of channel-claim. Operator banned this delivery shape: "I do not want pseudo terminal input because i might write while other agent sends message in and it gets scrambled."

**Architectural gap.** `/dispatch` (`service/routers/dispatch_messages/dispatch.py`) received `execution_mode='channel'` from `_agent_execution_mode` (per Plan 5 Section B), then unconditionally fell through into the PTY-input branch and overwrote `execution_mode=None`. `/messages/send` (`service/routers/dispatch_messages/messages.py`) was already correct (gates the PTY-input branch on `execution_mode=='managed'`). The asymmetry was invisible to spec compliance and code-quality review because both endpoints look mostly identical — surfaced only by the feature-surrounding pass.

**Fix.** Narrow the `/dispatch` PTY-input branch to `execution_mode == "managed"` so wrapper-backed managed dispatches (`execution_mode='channel'`) flow through to channel-claim — commit `d12baae`. Regression test at `service/tests/test_dispatch_endpoint_wrapper_backed.py` asserts the persisted `dispatch_runs.execution_mode='channel'` for codex/hermes/pi.

**See:** `service/tests/test_dispatch_endpoint_wrapper_backed.py`; Plan 5 spec.


## 2026-05-26 — Known follow-up: wrapper-child / main-bridge channel-claim race

**Symptom.** Plan 5 Section B widened both ends of the channel-claim path. If two bridges register as the same wrapper-backed managed `agent_id` (rare: operator manually opens a second wrapper with `--aify-agent X`), both ask `/dispatch/claim` for `executionModes=['channel']`. The `BEGIN IMMEDIATE` + FCFS UPDATE in `claim_dispatch` prevents double-delivery, but the winning bridge may not have `appServerUrl` (codex) or `gatewayUrl` (hermes) from the wrapper's local env. If the loser was the in-wrapper bridge, the winner spawns a fresh codex/hermes process and the wrapper PTY becomes orphaned.

**Why we did not fix it now.** In practice the supersession mechanism (`bridge_instances.superseded_by`) kills the older bridge almost immediately, so the race window is small. None of the live traces from the 2026-05-26 debugging session showed multiple non-superseded bridges per agent. Filed as a follow-up; revisit if observed.

**Mitigation idea.** Reject channel-claims when the request's bridge is not the agent's "current" `runtimeState.bridgeInstanceId` — symmetric with the `_bridge_claim_block_reason` gate already in place for managed claims.


## 2026-05-26 — Bridge prefers runtime discovery over env-read for session handle (Plan 6 A)

**Symptom.** Dispatch fails at delivery time with `prompt.submit failed: session not found` (hermes) or analogous "session not found" / GC'd-rollout errors on codex/pi/claude. Observed 2026-05-26 in the `sc-hermes-test-1` ping-pong run and the `hermes-test` pseudo-terminal — bridges were alive, heartbeating, and reported `delivered`, but the runtime rejected the handle the server had on file. The stored `agents.session_handle` matched a session that no longer existed in the runtime.

**Architectural gap.** Both the bridge's session-handle heartbeat (`mcp/stdio/session-handle-heartbeat.js`) and its initial-register path (`mcp/stdio/server.js`) tried `adapter.getCurrentSessionId()` (env-read) FIRST and only fell back to `adapter.discoverSessionId()` (runtime-truth probe — filesystem scan for codex/claude, gateway RPC for hermes, RPC state for pi) when env was null. Operators routinely leave stale `HERMES_SESSION_ID` / `CODEX_THREAD_ID` / `PI_SESSION_ID` in their shells from earlier runtime sessions. The stale env value won at every register and every heartbeat, so the truthful runtime id was never written back — the lie persisted indefinitely.

**Fix.** Reverse priority: `adapter.discoverSessionId()` is authoritative; env-read is the fallback when discover throws or returns null. Heartbeat fix at `mcp/stdio/session-handle-heartbeat.js` (commit `3167423`). Initial-register fix extracts a pure `computeInitialSessionHandle({ adapter, envHandle })` helper in `mcp/stdio/auto-registration.mjs` and wires it into auto-register there (commit `edbc374`). Strictly additive — if discover fails for any reason, behavior is identical to before. Right boundary: the bridge is the only process that owns both the env handle and a live adapter pointed at the actual runtime, so it is the correct place to reconcile the two; the server cannot independently verify a handle without re-implementing per-runtime probes. Self-correcting within one heartbeat tick (60s) for already-registered agents; correct at first dispatch for fresh registrations.

**See:** `docs/superpowers/specs/2026-05-26-plan6-session-handle-truth-and-mode-switch-design.md` Section A; `mcp/stdio/tests/session-handle-heartbeat-priority.test.js` and `mcp/stdio/tests/auto-register-discover-priority.test.js`.


## 2026-05-26 — Wrappers rediscover and re-export real session id at start (Plan 6 B)

**Symptom.** Brand-new dispatches in the first 60 seconds after wrapper launch still failed with `session not found` even after Plan 6 A landed. The heartbeat self-corrects within 60s, but the FIRST register call (before the first heartbeat tick) baked whatever the operator's shell carried into `agents.session_handle`, and any dispatch in that window hit a stale handle.

**Architectural gap.** Plan 6 A solved the in-bridge correction loop but left the launch-time inheritance chain intact. Operators starting `hermes-aify` / `codex-aify` / `omp-aify` / `claude-aify` from a long-lived shell exported their previous-session env vars (`HERMES_SESSION_ID`, `CODEX_THREAD_ID`, `PI_SESSION_ID`, `CLAUDE_SESSION_ID`) straight into the wrapper, which then exec'd the runtime AND spawned the inner MCP bridge with the same env. The bridge's initial register read those stale env values. Each runtime has different "truth surfaces" — hermes exposes `session.most_recent` over its gateway WebSocket, codex stores rollouts in `~/.codex/sessions`, pi serves `GET /agents/{id}/pi-session-state`, claude writes `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl` — but they all happen BEFORE the bridge starts.

**Fix.** Each `*-aify` wrapper rediscovers its runtime's real session id at start and overwrites the inherited env vars before exec'ing the runtime + bridge. Hermes queries `session.most_recent` JSON-RPC after the dashboard probe succeeds (`install.sh` hermes block, commit `5e8bcf9`). Codex scans `~/.codex/sessions/**/rollout-*.jsonl` for the newest file and extracts the UUID, mirroring `service/runtimes/codex.py`'s `discover_session_id` (commit `842f725`, reordered post-review by `f28bdce` so explicit `--resume <id>` still wins). Pi reuses the Phase-4 watchdog's already-fetched `pi-session-state` body — no extra HTTP call (commit `11a15ed`). Claude validates `$CLAUDE_SESSION_ID` against `~/.claude/projects/*/<id>.jsonl` and unsets it when no transcript exists, letting claude create a fresh session and the bridge discover it (commit `eba3de0`). All four are non-fatal: empty discovery leaves env alone, and Plan 6 A's heartbeat is the safety net within 60s. Right boundary: the wrapper is the only process that runs BEFORE the bridge AND owns both the inherited env AND a way to probe the runtime — fixing it any later (e.g. inside the bridge) cannot retroactively repair the initial register.

**See:** `docs/superpowers/specs/2026-05-26-plan6-session-handle-truth-and-mode-switch-design.md` Section B; per-runtime rediscover tests under `service/tests/test_install_*_session_rediscover.py`; `install.md` family for per-wrapper docs.


## 2026-05-26 — Manual resident/managed mode switching (Plan 6 C)

**Symptom.** Operator wanted to flip a live agent between `resident` and `managed` mid-life without killing and relaunching its wrapper. Today's `*-aify` wrappers auto-detect mode at launch via `[ -t 0 ]` (TTY → resident, no TTY → managed), which is correct for new launches but cannot be re-evaluated once the wrapper is running. The recurring issue this enables: a resident wrapper that the operator wants to "demote" to managed (so the dashboard can drive dispatches without competing for the PTY), or a managed agent the operator wants to "promote" to resident (so the operator's CLI session adopts ownership). Operator quote: *"switching between resident and managed manual ... then this kind of issues would not happen."*

**Architectural gap.** `session_mode` was inferred at register time and stored on `agents.session_mode`, but no endpoint existed to change it post-registration, no dashboard control surfaced it, and no state-transition side effects fired (resident→managed should eager-spawn a managed PTY so the next dispatch lands in a ready Console; managed→resident should release the existing managed PTY so the operator-launched resident wrapper can claim ownership cleanly).

**Fix.** Three layers gated by a single setting:
- **API** (`service/routers/agents/session_mode.py`, commits `0c33003` + `4f1d2af`): `PATCH /api/v1/agents/{id}/session-mode {mode, force?}`. Returns 409 when an active dispatch is in flight (would stall the run) or when hermes managed→resident lacks `runtimeConfig.gatewayUrl` (resident hermes would be un-wakeable); `force=true` bypasses. Resident→managed best-effort eager-spawns via `_ensure_managed_pty_for_dispatch`; managed→resident flips the existing managed terminal to `stopping` for clean bridge reconcile. Side-effect failures don't roll back the mode change — they surface in `response.sideEffects`. Audit trail: a synthetic `dispatch_runs` anchor row + `dispatch_events {type: "mode_switch_<old>_to_<new>"}` so the switch is discoverable in per-agent dispatch history without a new table.
- **Setting** (`service/api_core/settings.py`, commit `697d526`): `manual_session_mode: false` in `DEFAULT_SETTINGS`. Default off — TTY auto-detect remains the sole source of truth unless the operator opts in. *(RETIRED 2026-09-19: `manual_session_mode` is in `RETIRED` in `service/api_core/settings_spec.py`, and the switch chips are no longer gated by it.)*
- **Dashboard** (`service/new_dashboard/app.js`, commits `57c29e8` + `d8fab5e` + `e42f2ec`): when setting is on, `renderModeSwitchChip(agent)` appears in the Session Console header card AND in each Sessions-rail row, plus an inline toggle in the Settings page. Chip clicks call the PATCH endpoint via `switchAgentSessionMode(agentId, target)`; the rail-row chip stops propagation so it doesn't double-fire the row's session-select handler.

Right boundary: the dashboard is the cheapest place to expose a mid-life knob (no shell access required), and gating it behind a setting means operators on auto-detect-only workflows see no UI churn. The audit anchor row reuses the existing `dispatch_runs`/`dispatch_events` schema rather than adding a sibling table — switches stay discoverable in the same place every other agent state change is logged.

**See:** `docs/superpowers/specs/2026-05-26-plan6-session-handle-truth-and-mode-switch-design.md` Section C; `service/tests/test_agent_session_mode_switch.py`; `service/tests/test_new_dashboard_session_mode_switch.py`.


## 2026-05-31 — Delivery/status/leak hardening (third pass: bridge supersession + per-agent sidecar id + truthful online)

**Symptoms (operator-reported, all reproduced live).** (1) Resident claude `project-s-manager` and managed claude `sc-claude` had dispatches sitting **queued, never claimed** — restarting the wrapper didn't help. (2) A managed claude showed `online` + "Console ready" while messages stayed queued (status lied about deliverability). (3) `bridge_instances` grew unbounded (83/98 rows superseded, never pruned).

**Root causes (cross-validated by a 4-agent holistic review).**
- **Resident channel-sidecar wrongly released.** The Task-4.1 mode-FSM release fired for any `channel-sidecar` claim when `session_mode != managed`, in both `/dispatch/claim` and `/heartbeat`. But `claude-channel.js` is the SOLE delivery path for a *natively-resident* claude and claims as `channel-sidecar` — so every resident claude/hermes sidecar got `release:true`, exited its poll loop, and stopped claiming. `session_mode` can't distinguish a displaced managed driver from a live resident agent's own sidecar; `driver_state` can (a live resident driver is `driving`; a managed→resident switch sets `idle`). Gated the release on `driver_state != 'driving'` (commit `f22ad9c`).
- **Wrapper-child superseded its complementary channel-sidecar.** The complementary-pair carve-out in `_record_bridge_registration` was an OR-branch *inside* the `stale OR NOT(protected)` predicate, so the 5-min-stale clause overrode it during managed-PTY churn. Once superseded, `_bridge_claim_block_reason` permanently blocked the live sidecar (block precedes the heartbeat upsert). Pulled the complementary-pair protection out as a leading absolute `AND NOT (...)`, and added **self-heal**: a live `channel-sidecar` claim un-supersedes its own row before the block check (a live poll is proof of life) — recovers already-superseded sidecars with no restart (commit `0b04740`).
- **Machine-global channel-sidecar bridge id.** `bridge_instances.id` is a PRIMARY KEY, but `claude-channel.js` / `hermes-channel.js` / `hermes-managed-host.js` used `channel-<machine>` — so only ONE co-located agent of a runtime could own the row; others couldn't refresh their liveness (lost heartbeats, wrong status, cross-agent supersession). The review confirmed no server code keys on the id FORMAT (all match `bridge_kind`+`agent_id`), so the id is now agent-scoped `channel-<machine>-<agentId>`, computed per-poll from the bound agentId (commit `b0c88f8`; takes effect on wrapper reinstall+restart).
- **`online` gated on PTY, not deliverability.** For managed claude the wrapper PTY only *renders*; the claude-channel.js sidecar is the claimer. `online` derived from the PTY's `terminal_session`, so a live "Console" + dead sidecar = falsely `online`. Now a managed claude REQUIRES a live, non-superseded channel-sidecar for `online`, else honestly `available` (commit `13c4ae8`). Scoped to claude-code only — managed hermes has two delivery models (visible-TUI sidecar AND a wrapper-child that claims), so it keeps its existing channelEnabled no-PTY gate; codex/pi are unaffected (their wrapper-child/RPC worker is the claimer).
- **Superseded bridge rows never pruned.** `_prune_superseded_bridges` added to the periodic reconcile: reclaims rows superseded > 24h (keyed on `superseded_at`, fallback `last_seen`), chunked, never touching live rows (commit `13c4ae8`).

**Deliberately NOT changed.** The `info`-reply close heuristic (a threaded `info` lacking a completion keyword does not close a require_reply run) is intentional — an agent may ack without claiming completion. The observed "Pending updates (N)" pile-up was queued (never-claimed) runs, fixed above.

**Operator actions after deploy.** Reinstall the `*-aify` wrappers (activates the per-agent bridge id) and restart resident claude-aify sessions once (already-exited sidecars from before the release fix resume; new sidecars use per-agent ids). Container rebuild already carries the server-side fixes.

**See:** `service/tests/test_session_mode_fsm.py` (native-resident release guard), `test_dispatch_channel_claim.py` (self-heal), `test_hermes_visible_tui_delivery_routing.py` (stale complementary-pair), `test_status_deliverability.py` (live-PTY/dead-sidecar), `test_api_v2_regressions.py` (`_prune_superseded_bridges`), `mcp/stdio/tests/channel-bridge-id.test.js`.


## 2026-05-31 — `working` status for managed hermes + dashboard truthfulness (fourth pass)

**Managed hermes never showed `working`.** `hermes-managed-host.js deliverRun` (the visible-TUI delivery loop) pulsed `turn_busy=true`, called `prompt.submit`, then cleared `turn_busy` in a `finally`. But `prompt.submit` over the gateway WS is FIRE-AND-FORGET — it resolves on *accept*, not turn completion — so the clear fired within milliseconds while the TUI's turn was only just starting. Net: `turn_busy` went 1→0 in one delivery call and the dashboard never observed `working` (confirmed live: a 22s project-s-coder turn showed `turn_busy` set-then-cleared). The `finally`-clear is correct for the BLOCKING sibling `hermes-channel.js` (its `chatStream` runs the turn to completion before clearing) but was wrong here. Fix mirrors `claude-channel.js`: on a successful submit, do NOT clear — leave `turn_busy` set and let the server's 120s `TURN_BUSY_STALE_SECONDS` window (since 2026-07-26 the long ceiling, not that window) + the agent's reply (`_mark_dispatch_run_answered`) close it; clear only on the not-attached requeue path or a failed delivery. Bridge-code change — activates as managed hermes agents respawn (commit `f96e587`; test `mcp/stdio/tests/hermes-managed-host.test.js` asserts the success path SUSTAINS `turn_busy` and requeue/failure clear it).

**Dashboard truthfulness (skills+dashboard review, commit `944dc30`).** A read-only review confirmed no dead buttons / all endpoints valid, and fixed three honesty gaps: (1) the console pill said "Console ready" purely on env PTY-capability — renamed to "Console available" (capability ≠ a live deliverable console); (2) the send toast laundered every outcome into "Sent" — it now reflects steered / queued-busy / console-delivered / woke / stored-offline and surfaces `res.warnings` (e.g. an unthreaded reply), defensively falling back to "Sent"; (3) the chat rail now tags the idle-owing-reply state as "· awaiting reply" (detected from `statusNote`, since the `awaiting_reply` flag isn't exposed as a field) so it's distinguishable from a freshly-idle agent. Also removed the retired `comms_run_steer` from `mcp/sse_server.py` (stdio dropped it — `comms_send` auto-steers a busy target) and documented that SSE is an intentionally reduced tool surface vs stdio. Skill docs corrected for the (already-decided 2026-05-25) strict-mcp default flip, a mislabeled claude turn-start hook, and a retired hermes session-discovery var; both `.claude` and `.agents` skill mirrors are now byte-identical.


## 2026-06-05 — Hermes durable resume marker, claude console working-signal, console auto-answer

Three independent fixes (commits `9353f86`, `0584b07`, `e8de449`, `dbb117c`). Implementation plans live under `docs/superpowers/plans/2026-06-05-*`.

**The hermes per-agent resume marker holds the DURABLE `session_key` ONLY — never the ephemeral runtime sid.** The durable-key fix (`9a71b72`) corrected the *resolve* path but left the *delivery loop* (`waitForActiveSession`) writing the ephemeral runtime id (`pickMostRecentSession` → `rowRealId`) into the same marker after every delivery. Invisible during normal operation (the ephemeral id still matched a live `active_list` row), it surfaced on every **aify-comms restart**: the gateway `active_list` is empty post-restart and the SessionDB (`session.list`) is keyed by `session_key`, so the ephemeral-sid marker matched no row → `runResolveSessionCli` cleared it → the agent started a FRESH session and abandoned its history (operator symptom: "session not found" → fresh on restart). *Fix:* the loop now persists `rowResumeKey(recentRow)` (durable) to the marker while keeping the ephemeral id bound for the live delivery only (`prompt.submit`/`steer` need the live id). Remediation for an already-poisoned marker: delete the ephemeral-format `/tmp/aify-hermes-session-<agent>` (durable keys contain underscores: `YYYYMMDD_HHMMSS_hex`) so it re-binds the durable key. Tests: `mcp/stdio/tests/hermes-durable-marker.test.js`, `hermes-resume-survives-restart.test.js`.

*(Current mechanism, 2026-09-14: the SERVICE reads the spinner from the rendered screen and stamps the lease (`service/api_core/console_working.py`), `CONSOLE_WORKING_LEASE_SECONDS` is 20, and an aify-env screen observation (`service/api_core/host_activity.py`) decides first. The bridge files and the 12s lease named below are gone.)* **Managed-claude `working` is derived from the TUI spinner footer via a TTL console lease — the transcript detector is structurally blind to live generation.** The claude transcript grows per *completed message*, so a long "✻ Crunched for 14m 58s" thinking phase isn't in the transcript yet — the tail shows the last ENDED message and the transcript turn-detector reads `online while thinking`. The only host-observable live-generation signal is the spinner footer streaming through the managed PTY. A pure classifier (`claude-console-spinner.js`) recognizes it ("`<glyph> <verb> for <time>`", or an "esc to interrupt" hint that — as of M-C, 2026-06-05 — must sit on the SAME LINE as a real spinner glyph, so claude's own PROSE mentioning the phrase can't manufacture `working`; latest-signal-wins so stale scrollback can't pin it); `terminal-runtime.js` tags `state.consoleClass`; `server.js` POSTs a debounced lease to `/agents/{id}/console-working` (table `agent_console_signal`) which `_compute_live_status_cache` ORs into derived `working`. *Design contract — additive/weak:* only POSITIVE spinner matches set `working`; the lease NEVER clears `turn_busy`; it is gated on `has_live_worker` (can't manufacture `working` for a dead/available agent); it feeds BOTH the legacy path and the v2 engine's `in_turn`; and `refresh_after` is clamped to the lease TTL (`CONSOLE_WORKING_LEASE_SECONDS=12`) so cached `working` self-expires ~12s after the spinner stops. This retires the crude any-output `pulseTerminalTurnBusy` for claude (which was in fact already dead — `stateFor` omitted `agentId`); non-claude runtimes keep their own native turn detectors and the dead pulse stays disabled. **Since 2026-09-14 the lease is the FALLBACK:** aify-env's aify-comms plugin reports what the screen shows (Herdr's rules, evaluated next to the authoritative screen), and a fresh observation decides a managed agent's status ahead of the lease (`service/api_core/host_activity.py`). The lease still answers for an aify-env without that observation, and can be retired once every supported aify-env sends it.

**RETIRED WITH ITS TIER IN v0.6.2 — the keepalive no longer exists; the lease it was tuned to does. The reasoning is kept because whatever solves this next has to solve the same problem, and KNOWN_ISSUES.md tracks the open question.** The console-working lease survived a CLOSED Console via a managed-claude PTY repaint keepalive (2026-06-05). The lease above refreshes from the spinner footer streaming through the managed PTY — but claude (Ink) only re-emits that footer while its PTY is *actively rendered*. With the dashboard Console **closed**, an unwatched-but-working claude goes quiet on the PTY (verified live, next-manager: `terminal_sessions.output` 74s stale, the 12s lease long expired), so status flapped to `online` while it was actually working. Delivery is unaffected — purely the dot. *Fix:* `terminal-runtime._armConsoleKeepalive` SIGWINCHes the managed claude PTY every ~4s so claude re-emits its footer regardless of whether anyone watches; the lease TTL was widened `12s → 20s` to span ~5 keepalive ticks. *The non-obvious part — a same-dims resize sends NO SIGWINCH:* the Linux kernel's `tty_do_resize` skips the signal when the winsize is unchanged (verified empirically: 0 WINCH on same-dims, 2 on a toggle), so the keepalive momentarily shrinks one column to force the signal, then restores the true dims **synchronously**. Because the restore is synchronous, claude's SIGWINCH handler reads the already-restored width and redraws an *identical* frame → no visible flicker even when the Console is open. *Scope/safety:* claude-managed-only (`runtime==="claude-code" && sessionMode==="managed" && kind==="pty"`), best-effort, armed in `startPty`/cleared in `_handleExit`; kill-switch `AIFY_NO_CONSOLE_KEEPALIVE=1`, cadence override `AIFY_CONSOLE_KEEPALIVE_MS` (both read by nothing since the keepalive was deleted). *Why a PTY keepalive and not a time-grace:* a deaf/stale console can be recent too, so no age threshold can tell "working but unwatched" from "wedged" — forcing the actual signal to keep flowing is the only truthful fix. Plan: `docs/superpowers/plans/2026-06-05-managed-claude-working-when-unwatched.md`. Tests: `mcp/stdio/tests/terminal-runtime-console-keepalive.test.js`, `service/tests/test_console_working_lease.py::test_lease_ttl_spans_the_keepalive_cadence`. *Evolution — idle-grace gate (2026-06-06) then re-probe (`cf6ef25`, 2026-06-18):* an idle-grace gate was later added so a genuinely-idle console stops churning; but stopping ENTIRELY after the grace meant a turn RESUMING after a long idle was never re-discovered (quiet PTY → no footer → lease lapses → false `online`; #224 residual). The gate now drops to a SLOW re-probe (`consoleKeepaliveIdleReprobeTicks`, ~16s, below the 20s lease) instead of a full stop, re-discovering resumed work within the lease window at negligible churn (idle re-emits only its idle residue → no working pulse). `decideConsolePulse` also treats a transient `unknown` footer as a lease refresh when a turn is known in-flight. The "fresh-output gate" alternative was rejected (catch-22: once stopped, no nudge → no output → never un-sticks).

**SUPERSEDED — see "The service answers one console dialog, and never a resume menu".** The service answers only the development-channels acknowledgement and refuses every resume menu; it answers no compaction, resume or bypass-permissions prompt. The bridge implementation below (`claude-console-prompts.js`, `terminal-runtime.js`) was deleted with the environment-bridge tier, and `AIFY_NO_AUTO_ANSWER` is read by nothing. Kept as the record of what the bridge did. The host bridge auto-answered managed-claude TUI boot prompts via a centralized console rules layer. `claude-console-prompts.js` is a registry mapping a recognized prompt to keystrokes; `terminal-runtime.js` types the answer once per on-screen appearance. Resume → **full session** (operator policy: ↓ then Enter, since the menu defaults to "Resume from summary"); compaction question, bypass-permissions accept, and channel auto-enter → Enter. *Why:* these prompts otherwise freeze a freshly-spawned/restarted managed claude. *Safety (the highest-risk surface):* gated to managed claude ONLY (never types into a resident/operator session); requires an interactive menu cursor (`❯`) AND `consoleClass !== "working"` so claude's own prose mentioning a prompt mid-turn can't inject keystrokes; once per appearance; kill-switch `AIFY_NO_AUTO_ANSWER=1`. The rules are claude-TUI-version-dependent and centralized in one file so a claude UI change is a one-file fix (re-capture a frame into `mcp/stdio/tests/fixtures/claude-console/` and re-tune).

**The hermes resume id is DB-VALIDATED — a GC'd/dead key starts fresh cleanly, never a stranded `--resume` (`5c1617a`).** Even after the durable-marker fix above, hermes **GC's empty sessions** (`delete_empty_sessions`), so a marker captured from a session that never took a turn becomes a pointer to a session that no longer exists in the SessionDB. The spawner passed that key straight to `hermes --resume <key>` via the explicit-resume short-circuit, which seeded it WITHOUT consulting the gateway → hermes errored `session not found` and stranded the console (`stopped · Console attached`). *Fix:* `runResolveSessionCli` now resolves the gateway URL first, and treats an explicit `--resume` id as a marker CANDIDATE that is DB-validated (against `session.list`) rather than seeding it blindly. A REAL id still wins over a stale marker (the operator contract); a flaky/absent gateway preserves operator intent (seed authoritatively — we can't prove it dead); but a **definitively-absent id (gateway responded, not in the DB) falls through to a clean fresh start + clears the dangling marker**. *Why this is correct, not a regression of the "operator id wins" contract:* the contract was "operator id beats a STALE marker", which is preserved (the explicit id is the preferred candidate); only a provably-dead id is downgraded, which is strictly better than launching a `--resume` that errors. Corollary surfaced live: agents whose workspace has ZERO persisted sessions in the SessionDB (e.g. `proj-next`/`proj-cms` had 0 non-empty sessions) correctly start fresh — there is nothing to resume; that is not a bug.

**A dead session never shows "Console attached"; a failed managed session stays `available`, NOT `blocked` (`b69bda3` + a deliberately-rejected change).** The legacy dashboard console label keyed purely on the terminal row's `attached` status, so a teardown race could show "Console attached" under a stopped/failed session. *Fix:* the label now renders the session's real state ("Console stopped"/"Console failed") whenever the session is in a dead state, never the terminal's stale "attached". *Deliberately NOT changed (a `failed → blocked`/`errored` status was implemented then REVERTED):* a managed agent whose last session ended in failure is correctly `available`, because it lazy-respawns on the next send — it is genuinely available-to-retry, not blocked. The regression test `test_managed_codex_online_from_fresh_wrapper_child_bridge` encodes exactly this, and a reason-only annotation was pre-empted by the existing sidecar reason and added marginal value. So there is NO status-vocabulary change here; the originally-reported "stopped · Console attached" was a transient teardown race during the hermes resume error, removed at the root by `5c1617a`. The console-working lease now feeds the sole proof-based `derive()` path through `StatusInputs`. Full reasoning: `docs/superpowers/plans/2026-06-05-stopped-vs-errored-console-truthfulness.md`.

**A BOOTING managed console (sidecar not yet registered) reads `online`; a DEAF one (sidecar registered then died) stays `available` — discriminated WITHOUT a time window.** A managed claude/hermes needs BOTH a live console PTY AND a live channel-sidecar (the claimer) to be `online` (status-F1 / `13c4ae8`: a console with a *dead* sidecar is "online but deaf" — undeliverable). But during BOOT the console streams for 1-2 min (SessionStart hooks / plugin installs) before the sidecar registers, so it read `available` and operators missed the live terminal. *Fix (operator-chosen):* a DISPLAY-ONLY override flips `available`→`online` when the console is BOOTING. *The discriminator is relational, not time-based* (an earlier age-grace attempt was reverted — time windows have repeatedly bitten this codebase, and a deaf console can be recent too): `_managed_console_is_booting` is true iff **no channel-sidecar has been last-seen AT/AFTER the current console's `created_at`**. The sidecar is the worker's own child so it always registers *after* its console; therefore "no sidecar since this console started" = it hasn't come up yet (booting), while "a sidecar was seen after console-start, now stale" = it came up then died (deaf). Cross-restart safe: an old sidecar row from a prior session has `last_seen` before the new console's `created_at`, so a relaunch correctly reads booting (the mp-manager "restarted, missed the terminal" case). **DISPLAY-ONLY** — `has_live_worker`/routing are untouched, so a send during boot still QUEUES until the sidecar claims (correct: not yet deliverable). The `13c4ae8` contract tests were re-modeled to set the deaf sidecar's `last_seen` *after* the console's `created_at` (the prior fixtures stamped a sidecar *before* its own console — physically impossible, and actually the *booting* shape); new tests cover booting + cross-restart. The sole `derive()` path now receives the same `console_booting` signal through `StatusInputs`.

## 2026-06-08 — A ghost-reaped managed console self-heals when its worker is alive again

**A managed claude console reaped as a "dead-worker ghost" on an INFERRED death now re-activates when the worker proves alive again.** Incident (next-manager): all three managed-claude liveness signals (channel-sidecar heartbeat, wrapper-child heartbeat, PTY output) lapsed simultaneously — almost certainly host/WSL starvation pausing the bridge heartbeat processes — so `_reconcile_managed_worker_hygiene` correctly-by-its-inputs reaped the console as `reconciled_managed_ghost_console_dead_worker`. But the claude process was NOT dead, just quiet; it resumed and kept streaming output (the row's `updated_at` advanced ~20 min past `stopped_at`) and its sidecar kept claiming + completing channel runs (task-manager's message completed) — yet the dashboard showed `available` the whole time, because (a) managed-claude `online` requires a live console row, and (b) the reap is MONOTONIC (`_terminal_status_transition` blocks `stopped→active`, so output alone can't un-reap it). The worker ran HEADLESS and stranded `available` until the operator manually re-attached a terminal. *Fix:* a new `_reconcile_resurrected_managed_consoles` pass (after the reaper in the 60s loop) re-activates a ghost-reaped console — STRICTLY scoped so it can never revive a genuinely-dead or operator-stopped one: only the ghost-reap error (an explicit Stop / real PTY exit is authoritative), only with a live channel-sidecar AND fresh output (worker unambiguously alive now), and only when the agent has NO other live terminal (a newly-attached console already recovered it → don't duplicate/clobber the binding). Idempotent. The reaper and the resurrector never fight in one pass (one fires only on stale signals, the other only on fresh). *Note — this is the symptom self-heal (fix #1); the deeper fix (don't infer death from simultaneously-stale heartbeats while the env bridge could still report a real PTY exit) is the deferred Phase-2 liveness work.* Test: `service/tests/test_resurrect_managed_console.py` (positive + stale-output / no-sidecar / stale-sidecar / operator-stop / already-has-a-live-console negatives).

## 2026-06-07 — Terminal-churn / liveness, terminal_controls retention, synchronous PTY kill, provider rate-limit notice, console-seed trim

A wave of small status/lifecycle/UX hardening fixes (commits `c2c9659`, `4ef1db3`, `d0a9b35`, `11e7a5a`, `4a0bfb8`, `8ef31a2` + a follow-up). All additive; deploy is a container rebuild (service-side) and, where noted, a bridge reinstall + wrapper relaunch.

**Output age ≠ liveness — the terminal owner is retained while the env bridge is live (`bridge_current`) (`4ef1db3`).** Terminal-churn fix: a quiet managed terminal (no recent output) was being treated as a dead/orphaned owner and churned (reaped + re-created), which flapped status and burned PTYs. The fix decouples "owner liveness" from "output recency": the terminal owner is kept alive as long as its owning environment bridge is live (`bridge_current`), regardless of how stale the last output frame is. A live-but-quiet terminal is a normal state (an idle agent emits nothing), not a dead one — only the owning bridge going away (or the explicit lifecycle teardown below) retires the owner. This is the same principle as the status engine's "a streaming PTY proves life, but the absence of output does NOT prove death" — liveness is keyed on the owning bridge, not on output age. Side effect bundled here: subagent/Task PROSE that merely discusses a decision no longer flips a busy managed claude to `blocked` — a live spinner footer (`✻ … esc to interrupt` / `✻ <verb> for <N>s`) short-circuits the awaiting-input hint, so `blocked` fires only when a real prompt has paused the spinner (see the debug skill `references/status.md` "Managed claude showed `blocked` mid-generation").

**`terminal_controls` gets a 24h retention sweep — added to the retention-TTL enumeration (`d0a9b35`).** The periodic reconcile already prunes superseded `bridge_instances` rows older than 24h (`_prune_superseded_bridges`, keyed on `superseded_at`/`last_seen`). The retention-TTL enumeration now also covers **`terminal_controls`**: completed/stale control rows older than 24h are swept on the same cadence, so the control table (every Stop/Restart/Reset/steer/interrupt enqueues a row) no longer grows unbounded. Chunked, never touches a live/unclaimed-but-recent control. *Retention-TTL set now:* superseded `bridge_instances` (24h) + `terminal_controls` (24h) on the periodic reconcile, alongside the existing dead-PTY console-row reap and tombstoned-agent `dispatch_runs` prune.

**Stop/Restart/Reset/cli_takeover SYNCHRONOUSLY kill the live managed PTY — no headless-orphan window (`8ef31a2` + follow-up).** A session-control action now enqueues a terminal stop, and `TERMINAL_MANAGER.stop` escalates SIGTERM→SIGKILL on the managed PTY in-band, so the live worker is gone by the time the action returns. *Why:* previously a Stop/Restart left a headless orphan (live PTY, no claimer) hanging until the 60s `_reconcile_managed_worker_hygiene` reaper swept it — a visible status flap and a (brief) proliferation source. The 60s hygiene reaper is now the BACKSTOP for crash/leak residue only; a clean operator lifecycle action no longer depends on it. Restart/Reset re-spawn fresh after the kill (the kill is the teardown half of the same action).

**A provider rate-limit failure delivers the SENDER a clear retry notice, not a raw API error (`11e7a5a`).** When a run fails because the underlying provider throttled the worker (Anthropic "temporarily limiting requests" / "hit your limit", HTTP 429/529, "overloaded"), the failure mirrored back to the sender is rewritten into a human notice — "provider rate-limiting, not your request — retry shortly" — instead of surfacing the raw provider/API error text. *Why:* a raw provider error reads like an aify/dispatch bug and sends operators debugging the wrong layer; the rewrite makes the meaning (request was fine, provider is throttling, retry shortly) unambiguous. The agent is healthy; nothing on the aify side needs repair. See the debug skill `references/dispatch-bridge.md`.

**The 64KB terminal-output buffer trims at a clean LINE boundary so a fresh xterm seed never starts mid-ANSI-escape (`4a0bfb8`).** The Console seed is the tail of the server-side terminal-output buffer (capped ~64KB). The cap used to trim at a raw BYTE boundary, so the seed could begin in the middle of an `ESC[...m` sequence → xterm rendered the leftover bytes as literal garbage at the top of a fresh attach. The buffer now trims to the next newline, so the seed always starts at a line boundary and never mid-escape. Cosmetic only — it never affected delivery or the live stream.

**Hermes most-recent-row status fallback (`c2c9659`).** A status-derivation edge in the hermes path now falls back to the most-recent matching row when the precise live row is ambiguous, rather than mis-deriving from a stale/duplicate row — a robustness fallback for the hermes status read, consistent with the "derive from live truth" model used elsewhere.

*(PARKED: nothing collects the pools. `collectOnce` and `collectConsumptionOnce` in `mcp/stdio/usage-collector.js` lost their only caller when the environment bridge was deleted (first released in v0.6.3); the operator chose on 2026-09-04 to keep them for a caller in another tier. `comms_usage` shows `?` or a stale figure until one exists. The advisory, per-pool design below stands.)* **Usage/quota is ADVISORY and tracked per billing POOL, not per agent (2026-06-26, branch `feature/usage-quota-stats`).** Two subscription pools: `anthropic-claude-max` (claude-code) read live from `GET api.anthropic.com/api/oauth/usage` with the host OAuth token; `openai-chatgpt-codex` (codex **and** hermes — hermes points at the same `chatgpt.com/backend-api/codex` backend) read from the latest codex rollout's `rate_limits` snapshot. The host env-bridge collector polls each pool (~3 min) and POSTs to `/usage`; the service keeps it in a process-global in-memory `_USAGE_CACHE` (single-worker invariant, like `_LIVE_STATE_CACHE` — no SQLite). Surfaced via `comms_usage`, `comms_agent_info` (`usageSource`/`poolWeeklyPctLeft`/`quotaCritical`), and Dashboard Next's Analytics page (Pools band + per-agent Consumption). **Advisory only — usage NEVER gates `comms_send` or changes `derive()`** (operator decision A): a pool near 0% is flagged so agents/managers route around it, but nothing is auto-rerouted. Each agent's `usageSource` is auto-derived from runtime at read time (overridable via `PATCH /agents/{id}/usage-source`). **OpenAI pool is LIVE + account-level, with NO waste (2026-06-26).** `GET chatgpt.com/backend-api/wham/usage` (a free, non-completion endpoint) returns `rate_limit.{primary_window,secondary_window}` (5h + weekly `used_percent`, `limit_reached`) for the whole ChatGPT account — so it reflects hermes usage, not just codex-CLI. The collector reads the **fresh ChatGPT OAuth token hermes keeps in `AppData/Local/hermes/auth.json`** (hermes auto-refreshes it; codex client_id `app_EMoamEEZ73f0CkXaXp7hrann`) and calls wham/usage; it falls back to the codex rollout snapshot only when that token is unavailable. No billed request is ever made (the earlier billed-probe idea was rejected). This corrected a real blind spot — the months-stale rollout showed "100% left" while the account was actually at 100% weekly *used*. Still deferred: per-agent codex/hermes token-consumption attribution (claude consumption is wired; codex rollouts are cumulative + currently no codex-CLI agents; hermes persists no per-message tokens). Token refresh is also deferred (the live claude CLI refreshes `.credentials.json`; a 401 degrades the pool to `unknown`, never a fake 0%).

## 2026-07-02 — Bug D coldstart self-heal, compaction auto-confirm, true console width, light reminders

**Bug D (first-send-after-bridge-restart spawns no worker) is fixed at the DEATH SITES, not by weakening the liveness check (`ddda949`).** Root cause: a team restart left fresh-but-dead `managed-wrapper-child` bridge rows (workers registered, then crashed); `_has_live_managed_wrapper_child` correctly read them as live for the stale window, which suppressed the send-path coldstart, so the first send sat in the 180s queued-run backstop and a resend double-spawned. Three coordinated fixes, none touching the liveness predicate itself (an earlier terminal-cross-check attempt was reverted — it broke the deliberate FIX-B3 semantics that a fresh wrapper-child counts even when its terminal row transiently failed): (1) `report_terminal_dead` now SUPERSEDES the wrapper-child bridge rows, so a dead worker stops masquerading as live the moment its death is reported (review hardening, e320ef5: scoped to the DEAD terminal's rows + legacy unbound rows so a stale report can't kill the NEW live worker's row; it also stamps `finished_at` on the agent's `running` spawn_requests so a dead worker's frozen "mid-boot" row can't suppress its own respawn for the 5-min coalescing window); (2) duplicate spawn requests per agent are COALESCED — a queued/claimed/recently-running spawn_request short-circuits a second coldstart (attach, don't double-spawn); (3) the queued-run backstop performs a ONE-SHOT coldstart rescue (event `coldstart_rescue`, dedup-guarded) before failing a managed-target run. Regression suite: `service/tests/test_bugd_coldstart_selfheal.py` (9 tests after the review hardening). Same-day adversarial review (e320ef5) also fixed: the A3 resize persistence had targeted `terminal_sessions.cols/rows` columns that didn't exist (added + migrated; every completed resize would have 500'd), and the channel-send coldstart is gated to wrapper-backed runtimes (managed pi/opencode would have been duplicate-spawned on every channel post).

**SUPERSEDED: no compaction dialog is answered any more.** The rule below lived in the environment bridge and was deleted with it; the service refuses every resume menu (see "The service answers one console dialog, and never a resume menu"), and `AIFY_AUTO_CONFIRM_COMPACTION` is read by nothing. Kept as the record. **The claude compaction-recommendation dialog is auto-confirmed — boot-configured, cursor-verified (`a4091bc`).** Previously deliberately skipped (fear of summarizing a session away), which stranded managed agents at "Resume from summary" while managers waited. New console-prompt rule fires only when the compaction flow markers are on-screen AND the live cursor row is exactly "Resume from summary" (never types blind); a two-option resume menu nearby defers to the existing cursor-aware resume rule (which prefers full session). Default ON; set `AIFY_AUTO_CONFIRM_COMPACTION=0` before starting the environment bridge to disable it. The retained service setting is compatibility data only and is intentionally not exposed in Dashboard Next because the bridge does not poll service settings.

**Resident console width is STORED truth, not inference (`270f97b`).** A completed `resize` terminal control persists its cols/rows into `terminal_sessions`; `GET /terminals` renders snapshots at stored width first, `infer_source_width` heuristic second, viewer width last. Kills the live-redraw garble that inference≠actual width caused.

**Reply reminders are LIGHT by default — one line (subject + message id), every Nth full (`fea68bb`).** Operator rejected exponential backoff ("might break loops so that they stop working"); cadence stays fixed, only VERBOSITY changes. `reply_reminder_full_every` (default 3; 0/1 = every reminder full) is available in DEFAULT_SETTINGS and Dashboard Next. Light bodies keep `inReplyTo` wiring so auto-close still works.

**Verified-as-designed, no change:** queueIfBusy already means "don't steer" (three busy signals gate steering), and digest-wake already exists (pending dispatches merge into ONE combined turn via `[AIFY PENDING DISPATCHES]` / "Pending updates (N)"). Both were suspected broken; both were confirmed correct with tests.

## 2026-07-26 — A queued terminal `stop` is exempt from the liveness sweep (and the rule lives in TWO places)

`stop_agent_worker` marks a real terminal `'stopping'` — deliberately transitional, because the stop
is only QUEUED and the host has not acknowledged it — and appends the `action='stop'` terminal
control in the same transaction. Two reconcilers then fail pending controls whose terminal is
`NOT IN ('starting','attached','running','active','idle')`, and `'stopping'` is not in that set. Both
run on timers while the bridge polls every ~3s, so whenever a sweep won the race it **cancelled the
very stop meant to kill the process**: the PTY survived a "successful" Stop worker, and 900s later
the `STUCK_STOPPING_GRACE_SECONDS` reaper wrote `'stopped'` over it — a row asserting a death that
never happened. Not theoretical; the live DB held 158 controls failed with exactly
`terminal is not active`, so the sweep fires against real traffic.

**Decision: `action='stop'` is never failed on liveness grounds.** Killing a process is idempotent
and stays desirable on a dead-looking row — `server.js` carries an orphan-pid fallback for exactly
the case where no bridge owns the PTY in memory any more. Everything else still fails fast, which is
the point of the sweep: keystrokes into a console that is gone cannot be honoured and the caller
should learn that instead of hanging.

**Rejected alternative:** adding `'stopping'` to the active set. The pre-existing VIRTUAL-terminal
path marks `'stopped'` and queues its stop together, so it had the identical exposure through a
different status. Exempting the action covers both; widening the status set covers only one.

**INVARIANT — this rule is implemented TWICE and both copies must carry the exemption:**
- `service/reconcilers/terminal_runs.py` → `_reconcile_ended_terminal_controls` (plus the
  `exclude_actions` parameter on `_fail_pending_terminal_controls`, because a terminal holding an
  input AND a stop is still selected on account of the input, and the helper would otherwise take
  the stop down as collateral);
- `service/reconcilers/terminal_controls.py` → `_reconcile_terminal_controls` (moved out of `service/db.py`, which still calls it).

They share the predicate and the error string. The first fix landed in `api_v2` only and **changed
nothing**, because the second copy (then in `db.py`) still cancelled the stop — found in self-review, not by the
suite. `service/tests/test_stop_control_survives_reconcile.py` now drives BOTH paths explicitly so
they cannot drift apart again.

Accumulation stays bounded: the env-currency sweep in `_reconcile_terminal_controls` still fails controls whose
environment/bridge is no longer current, stop included, so controls for a dead environment do not
pile up forever.

## 2026-07-26 — "This environment's bridge can act" has ONE definition, and it is the effective status

**Decision:** the reconcile sweeps in `service/reconcilers/terminal_controls.py` decide reachability with
`_environment_actionable_sql()` — `status IN ('online','degraded')` **AND** `last_seen` fresh within
`environment_offline_seconds` — which mirrors `environment_effective_status(...) in
{"online","degraded"}` (`service/env_status.py`). There is no second derivation.

**Why (N7, reviewer finding).** The sweeps asked `environments.status = 'online'` while the stop-
REQUEST path (`bridge_can_claim`, `service/reconcilers/terminal_controls.py`) asks for the *effective* status in
`{online, degraded}`. Two halves of one feature, two answers to the same question. For a degraded
environment the request path therefore left the stop **pending for its bridge** and the sweep then
**failed** it — so the PTY was never killed, `stop_agent_worker` had already written the session
`'ended'`, and Start was free to spawn a SECOND worker. That is the identical worker-duplication
chain fixed in v0.1 for a changed `bridge_id`, reached instead through `degraded`.

Reachability was **measured, not assumed**: `environments.status` holds only
`{online, offline, forgotten}` on the live fleet and no bridge reports `degraded` — it arrives only
from an explicit registration or status write. So this was latent-but-reachable. It is fixed because
eleven reachability gates in the service accept `degraded` and the sweeps did not, and a disagreement
that wide is reached eventually and silently.

**Two divergences closed, not one.** Raw `status = 'online'` never *ages*, so a silent ONLINE bridge
kept its controls pending indefinitely while the effective status already considered that environment offline.
Ageing both heartbeat statuses is also what preserves the accumulation bound once `degraded` is
admitted — otherwise a stop on a dead degraded bridge would sit pending forever.

**Degenerate `last_seen` values TRUST the stored status.** Absent, empty, malformed or non-canonical
stamps are not datable, so they do not age — exactly what `environment_effective_status` does when
`fromisoformat` raises (R3a's rule: do not invent a failure). Comparison is on the canonical 19-char
prefix so `...:00Z` and a legacy `...:00.123456Z` compare correctly (C2: never compare mixed-width
timestamps lexically).

**The setting is read, not hardcoded.** `_environment_offline_cutoff` loads
`environment_offline_seconds` from `settings` with the same `max(30, …)` floor as the other call
sites. A threshold honoured in one place and ignored in another is its own defect class.

**INVARIANT — the rule now has FOUR uses and they share one fragment:**
- the stop re-target's `SET bridge_id = (SELECT …)` subquery,
- the stop re-target's `EXISTS` guard,
- the `terminal_controls` env-currency failure sweep,
- the `environment_controls` env-currency failure sweep (same predicate, same error string, sibling
  table).

`environment_controls` was included deliberately: whether an environment's bridge is reachable must
not depend on which table the control lives in. Fixing only `terminal_controls` would have recreated
the same-rule-two-answers defect on purpose. `service/tests/test_stop_control_degraded_environment.py`
enumerates the whole `ENV_KNOWN_STATES` domain — online/degraded actionable, offline/forgotten/disabled
failed, stale-either-way failed, undatable trusted — so the set cannot be narrowed silently again.

## 2026-07-28 — The Sessions list collapses an agent's superseded rows, CLIENT-side

**Decision:** the Sessions list shows at most one entry per agent — every LIVE row, or if none are
live the newest non-live row — and the collapsed count is a toggle that reveals the rest.
Implemented in `service/new_dashboard/sessions-list.mjs`, applied at the list render, NOT in
`GET /sessions`.

**Why.** Operator report: *"i see multiple project-s-manager sessions… for me i know only one project-s-manager.
this one identification is one specific agent / session for me… seeing 2 makes me misunderstand."*
Measured: project-s-manager had 10 rows in `agent_sessions`, exactly ONE live. The server already hides pure
history (`SESSION_CLEAN_HISTORY_STATUSES`), so 8 were suppressed; what reached the dashboard was the
live row plus a `stopped` row from eight weeks earlier.

**Why not narrow the server response.** `stopped`/`failed`/`lost` are served deliberately — hiding
them once broke `comms_restart`, `comms_compact` and the drawer's Restart/Reset/Compact, because a
non-live session is exactly what those act on (see the entry on `SESSION_CLEAN_HISTORY_STATUSES`).
Checked the consumer BEFORE writing the filter: `comms_restart` resolves with
`sessions.find(live) || sessions[0]`, so it prefers the live row — which this never removes — and
falls back to newest only when nothing is live, where the filter is a no-op. Client-side also keeps
`state.sessions` complete, which `state.terminalOwners` and `sessionForAgent` depend on.

**Two live rows for one agent stay VISIBLE.** That is a duplicate-worker leak, a class this repo has
been bitten by, and collapsing it would make the dashboard hide a real fault. Only dead rows collapse.

**Nothing is hidden silently.** `countSupersededSessions` feeds a "N older sessions collapsed — show"
toggle. The first cut had a static note claiming the rows were "still on the agent's History view";
that was FALSE (`data-agent-history` opens `openCompactionHistory` — compaction history, not
sessions), and since "Delete session" is only offered on a visible row, collapsing them removed the
only way to delete an older session. The toggle exists because of that.

## 2026-07-28 — Queueing a chat message is a per-send act, never a sticky mode

**Decision:** the composer's `Queue if busy` checkbox is REMOVED. Queue is the second half of a split
Send button and passes an explicit per-message flag; Enter and Send are always an ordinary
steer-if-possible send.

**Why.** The checkbox was never reset after a send and lived inside the collapsed Options disclosure,
so one tick silently queued every LATER message. The operator hit exactly that: *"what does ordinary
pressing enter do? it should steer / ordinary send, not queue. message was queued."* A test already
asserted the checkbox was "not checked by default", commented *"Queue is an explicit operator
choice"* — the right intent, defeated by the mechanism, because a default only ever constrains the
FIRST send. A per-send choice must not have a persistent mode.

**Rejected:** surfacing the checkbox state instead of removing it. That keeps a hidden mode and adds
an indicator to compensate for it.

## 2026-07-28 — `comms_register` warns when a resident has no launch identity

**Decision:** `comms_register` appends a warning (never an error) when a RESIDENT registers from a
session whose `AIFY_AGENT_ID` is missing, or differs from the id being registered. See
`mcp/stdio/register-identity.js`.

**Diagnostic scope, corrected 2026-09-10.** Compare the sanitized bridge launch identity,
including its `AIFY_COMMS_AGENT_ID` alias. An unresolved template is unavailable, never an
identity to register under. A concrete different identity still warrants a warning.

The MCP child's environment does not establish the parent's hook environment. In particular,
Hermes can filter and configure its MCP environment separately. Registration preserves an explicit
native handle and can start registered-agent heartbeat paths independently of launch identity.
The warning therefore does not prove a missing handle, latched status, or a need to relaunch.
Check identity propagation, turn reporting and delivery binding separately before choosing a repair.
For resident Hermes, the legacy `hermes-missing-handle` wake label checks for a usable gateway URL,
not a missing native handle. This diagnostic correction changes neither predicate nor lifecycle.

**Scope:** residents only. Managed sessions get their identity from the spawner and their turn
signals from the runtime host, not shell hooks. A warning, not a refusal — anonymous
`claude` + comms sessions remain legal, they just stop being silent.

## 2026-07-31 — The agent status vocabulary has ONE owner per language, bound by a test

`status_engine.VALID_STATUSES` is the authority. The JS side has exactly one owner —
`new_dashboard/status.js`'s `AGENT_STATUSES` — and `service/tests/test_status_vocabulary_binding.py`
asserts the two are identical, in order.

Why this needed a decision rather than a tidy-up: the vocabulary was hand-retyped in three further
places (`SESSION_FILTER_KINDS`, `SESSION_LIVE_KINDS`, and an independent `new Set([...])` in
`chat.js`), nothing bound any copy to the source, and the vocabulary is not served by the API — so
there was no runtime path by which the client could learn it either. The drift could not announce
itself: `resolveStatus` ends `|| STATUS_KINDS.unknown`, so a seventh server-side state would render
as a muted grey "unknown" chip and filter into nothing rather than throwing.

Two consequences that must survive future edits:
- `LIVE_AGENT_STATUSES` is **derived** (`AGENT_STATUSES` minus `NON_LIVE_AGENT_STATUSES`), never
  retyped. Two independently-typed sets is the defect that was removed; a literal would restore it
  while looking tidy, so the test asserts the mechanism, not just today's values.
- Adding a status server-side REQUIRES a `STATUS_KINDS` entry. The test fails without one; that is
  deliberate, and it is the check that catches "added a state, forgot the dashboard".

## 2026-07-31 — Counts that claim reachability must DERIVE it, never read stored status

The dashboard's "Online envs" card counted `environments WHERE status = 'online'` while its tooltip
claimed "bridges reachable right now (managed agents can be spawned on these)". Nothing in this
codebase ages an environment row — every `UPDATE environments` writer is a registration, an explicit
disable, or a `last_seen` bump — so a bridge that died uncleanly kept `status='online'` forever and
was counted as reachable indefinitely.

This is the same false green `aify-doctor`'s `env-bridge` check exists to prevent (`756f3a5`), which
was fixed in the tool and never in the surface the operator actually watches. The rule, stated once:
**any surface asserting reachability derives it through `_environment_effective_status`.** The stored
column is a registration record, not a liveness signal.


## The service key is opt-in, and the operator key is not a substitute for it (2026-08-18, revised 2026-08-30)

**Decision: `API_KEY` stays opt-in; `OPERATOR_KEY` is the privilege credential.** With no `API_KEY`,
`APIKeyMiddleware` is never installed (`service/main.py` adds it only `if config.api_key`), so every
route is open to whoever reaches the port, and `cors_origins` defaults to `*`. That is the operator's
choice for a host that is their own machine, not an oversight.

**Setting a key no longer costs the dashboard.** The first version of this entry said an `API_KEY`
would 401 the whole dashboard, because a browser cannot send `X-API-Key`. Since 2026-08-30 a
navigation to `/?api_key=<value>` is exchanged for an HttpOnly, SameSite=Lax cookie
(`APIKeyMiddleware.COOKIE`), and `install.sh --with-api-key` generates a key, writes it to `.env`, and
passes the same value to every wrapper and MCP config, reusing an existing key rather than rotating
one. Every bridge sends that one shared key, so it proves "inside the trust boundary" and can never
tell the dashboard from an agent. A browser request made from a page on another site is refused
whatever the key (`CrossSiteBrowserMiddleware`, keyed on `Sec-Fetch-Site`).

**What `OPERATOR_KEY` does and does not do.** Added for R5-H1: until 2026-08-18 an actor string of
`operator` or `dashboard` was enough to unsend any message, delete any channel and unshare any
artifact. It now requires `X-Aify-Operator-Key`. That raises the bar from "type an English word" to
"hold a secret" — which stops the casual, the confused and the prompt-injected case. It is NOT a
boundary against an agent with filesystem access: `.env` is readable on the host, and the dashboard
page carries the key to the browser. Anyone reading this should not treat it as one. Since 2026-09-24
the service generates one when `.env` sets none (see "A key per other machine" below).

**The honest summary:** authorization is *auditable and non-trivial* rather than *absent*. It is not
authentication. The deployment's real perimeter is that the host is the operator's own machine.

**A console screen rebuilt from the stored tail says so (2026-09-16).** After a service restart the first chunk for an existing terminal seeds its live screen from `terminal_sessions.output`, a 64 KB tail that can start mid-escape. TUIs that redraw with relative cursor moves and never clear stay overlapping for as long as they are idle: after the 2026-09-16 rebuild three running consoles read like `ia-hHermes (all four lanes):agraftrisnenabledains`, with 0, 0 and 1 full clears in their tails. The screen is now marked `reconstructed` until the program issues `CSI 2J` or `ESC c` on the main screen. A clear inside the seed counts, because everything after it is in the seed. The replay path uses the same rule on the stored log. `GET /agents/{id}/console` returns the flag; `comms_console_tail` prints a note; `context-window` does not parse a figure from such a screen. The rule is CONSERVATIVE: a short log that really is the whole stream from byte 0 but holds no clear (claude never clears) is reported as reconstructed too, because nothing in the stored bytes says where the stream began. The screen itself is not changed and nothing is dropped; the dashboard does not show the flag yet.

## 2026-09-22 — An external agent sends here without registering, and says where it is

An agent on another machine must be able to send a message to this service without appearing in its
roster. Its env and wrapper belong to its own host; a row here would claim this service knows it,
and nothing here can vouch for it. That is the operator's call, taken after an agent from a second
PC turned up in the registry with a blank machine id: **"that external should not register here. he
is agent in another pc and it would not make sense if he would register here."**

Sending already required no row and still creates none. What was missing was any way to see that a
message came from outside, or who to answer. So a send may carry an `origin` — an endpoint and a
contact in the sender's own words — stored on the message. `fromRegistered` is derived per read.
Every reader carries both through one serializer (`api_core/message_view.py`): the dashboard feed and
inbox draw an `external` chip with the origin beside it, and the `From:` line an agent reads names
the sender as external with the origin it declared. That covers `comms_inbox` on both transports, the
prompt a dispatch wakes an agent with, and console-typed delivery. The service's own voices
(`dashboard`, `operator`, `aify-comms`, channel notices) have no roster row and are not external. A
message sent *to* such a sender is stored here only, and the send answers with the origin it declared
instead of "register the target first".

**DECLARED, NEVER MEASURED, and it is labelled as a claim wherever it is drawn.** The obvious design
is to record the client IP, and this deployment cannot: every peer the service observes is
`172.27.0.1`, the Docker bridge gateway, or a sibling container, because Docker NATs everything
arriving from outside. Traffic from this host and from another PC are indistinguishable at the
socket, so an IP field would hold one constant for both and read as provenance. Only the sender
knows, so the sender says. It is attacker-controlled text from a party with no identity beyond the
shared key: trimmed, capped at 200 characters, escaped where drawn, and never a default.

**Scoped to SHOWING the origin, not relaying a reply.** Answering an unregistered sender means
POSTing to *their* service, which needs a peers table holding each peer's endpoint and credential
and a decision about mismatched tokens. That is a cross-instance feature; this fits the current
shape. Derived at read time rather than stamped at send time, so a sender removed later reads as
external from then on.

**What this does NOT close:** holding the shared key still lets a caller register any agent id from
any machine, and send as any id: `fromRegistered` says a name exists here, not that the caller is
its owner. Auth is one instance-wide secret with no notion of which host is calling, which is how
the second PC's agent landed in the roster in the first place. Per-machine credentials are a
separate design, not started. **Started and shipped 2026-09-24: see "A key per other machine" below.**

## 2026-09-22 — the route gates walk fastapi's route contexts, and fastapi is held to 0.138-0.139

From fastapi 0.137.0 `include_router` leaves a lazy `_IncludedRouter` in `app.routes` instead of
flattening the child routes into it. Serving is unaffected — no product code walks `app.routes` —
but eight test files did, and every gate among them reads as a pass when it finds nothing, including
"the endpoints the fleet cannot lose". Measured on the same application: 0.136.1 builds 129 route
entries; 0.137.0 and 0.139.2 build 11, three of them `_IncludedRouter`.

**The first answer was an upper bound, and it was wrong twice.** `<0.140` (2026-09-22) resolved to
0.139.2, past the collapse, so the canary was red on every fresh install. `<0.137` would have fixed
the tests by DOWNGRADING the running service, which is on 0.139.2, at its next rebuild.

**So the gates moved instead** (2026-09-23). All eight walk through `service/tests/served_routes.py`,
which asks `fastapi.routing.iter_route_contexts(app.routes)`, added in 0.138.0. At 0.139.2 it yields
the same 129 (path, methods, name) rows as 0.136.1's flat walk, compared byte for byte, and the gates,
including the route-metadata snapshot, are green on fresh resolves of 0.138.0 and 0.139.2. A context
wraps the route, so the one thing that changes for a gate is the declared class: ask
`declared_class(route)`, never `type(route)`. Hand-recursing through `_IncludedRouter` was rejected:
a walker that gets the prefixes subtly wrong produces a WRONG inventory, which is worse than an empty
one.

The requirement is `fastapi>=0.138.0,<0.140`: the floor because nothing older has the helper, the
ceiling because 0.139.2 is what the service runs. `test_the_route_inventory_is_not_empty.py` is the
canary. With the helper returning raw `app.routes` on 0.139.2, three of its cases go red, and so do
all eight other files.

## 2026-09-24 — A key per other machine, and an operator key that exists without being asked for

**A key per other machine.** `EXTERNAL_KEYS=pc2:<key>,laptop:<key>` issues each other machine its
own key, named by the operator (its machine name is the obvious choice). Until now an agent on
another PC sent here with the shared `API_KEY`, which let it do anything a local agent can, send as
any local id, and left the service trusting whatever it wrote about where it was. A request carrying
an external key now:

- is **proven** to come from that machine: the service stores the key's name on the message
  (`messages.external_machine`, shown as `externalMachine`) beside the sender's declared `origin`.
  Every reader states the machine as a fact and still quotes the origin as a claim: the inbox and feed
  on both transports, the dispatch claim, a steer injected mid-turn, console delivery, the reply hint
  and the dashboard chip.
- opens **only** routes declared with `EXTERNAL_ROUTE` (today: `POST /api/v1/messages/send`). The
  allowed set is derived from that flag on the route, not listed anywhere else. Everything else answers
  403 naming whose key it is: the roster, registration, other agents' inboxes, consoles, spawns,
  deletes, `/mcp`. WebSockets accept the service key alone.
- **cannot send as anyone who lives here**, whether a registered agent or one of the service's own
  voices (`dashboard`, `aify-comms`). Names are compared case-insensitively, as the rest of the
  service compares them.
- **owns the names it uses**: the first machine to send as an id keeps it, so pc2 cannot send as the
  laptop's `lap-mgr` and take over where its replies go. The reply hint takes the declared address
  only from messages that machine's key carried. Without that, a caller holding the ordinary service
  key could redirect a proven sender's replies while the hint still called the machine "proven".
- **stays external**: a proven message is labelled external even if an agent of that name registers
  here later, because registration says a name exists here, not who sent this message. The dashboard
  draws it as `from pc2 · by key`. A claimed origin is always drawn as `external: <text>`, so no text
  a sender writes can reproduce the proven chip.

A malformed, short, duplicated or reused (`API_KEY`/`OPERATOR_KEY`) entry grants nothing, is logged
by name without its key, and never stops the service. With no `API_KEY` there is no authentication to
restrict, so the keys do nothing. The startup log says so, and `/health` reports
`externalKeys.enforced: false`, with counts and no machine names, because `/health` needs no key.

Not done, deliberately: replying to the other machine. A reply is still stored here only, and the hint
now names the machine to send it to. Relaying needs this service to hold the other one's endpoint and
key, which is a peers feature. An external message with `trigger` wakes a local agent exactly as a
local sender's does, which is the point of it.

**An operator key that exists without being asked for.** `OPERATOR_KEY` was never set by anything;
`.env.example` asked for `openssl rand -hex 32` by hand. So on most hosts the dashboard's delete
controls refused, and the service could not tell the operator sending **as** an agent from the agent.
When `.env` sets none, the service now generates one at startup into a small dedicated volume
(`operator-key` at `/keys/operator.key`, mode 0600). A fixed default was rejected because a secret
written in a public repo proves nothing. The dashboard container mounts that volume **read-only** and
injects the same key, and never creates one. The key has its own volume rather than the data volume so
the dashboard is not handed the database to read one file. Only the service writes it: it writes aside
and renames into place, and it replaces a file that is empty or too short to be a key. An adversarial
review found the first version could leave an empty file that disabled operator privilege silently
and for good. Any write failure is logged and leaves the key unset; it never stops the service.
`.env` still wins.

With a key always present, **a send carrying a valid operator key no longer counts as the agent being
present** (`_touch_agent(..., present=False)`). Sending as an agent from the dashboard's identity
picker had been hiding real absences from the away briefing, which was the open item left by PR #19.
The limit is unchanged: anything that can load the dashboard page can read the key, so it separates
the dashboard from the bridges, not from a determined local agent. **One real change on a host with no
`API_KEY`**: operator privilege used to be off there unless someone set the key by hand, and it is now
on for anyone who can load the dashboard. That is small beside what such a host already allows
(anyone who reaches the port can type into consoles), but it is a change. Setting `API_KEY` is still
the answer to "who may reach this at all".
