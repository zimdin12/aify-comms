# Known Issues & Concerns — aify-comms

What is open now: known limitations, deferred work, and things to watch. Complements
[DECISIONS.md](DECISIONS.md) (rationale) and the `aify-comms-debug` skill (troubleshooting). Resolved
and superseded entries are in [docs/archive/KNOWN_ISSUES-archive.md](docs/archive/KNOWN_ISSUES-archive.md),
kept as evidence. Last reviewed 2026-10-13.

- **A rare slow answer on aify-env's turn-event route, not reproduced since its fixes** (aify-env#39, closed
  2026-12-08). A hook sender once waited over 2 s on a loaded host. Both planned fixes landed in aify-env (b8bb57fe,
  ad1f8403). On aify-env 7b9cb11f a loaded scratch run with two CPU/fsync workers applied 800 of 800 events with
  none at or over 2 s (client p95 19.48 ms). A planted 2.25 s delay was caught, as a positive control. What to do if
  it recurs: when a sender reports a timeout, read `/health.turnEventTiming` from the same aify-env instance just
  before and after, and report the sender's elapsed time and the durable result separately. Don't pause or restart
  a live daemon to force it, and don't change the sender deadline.
- **Native fork requires a recorded default-profile source** (#57). Custom or unrecorded profiles are refused, not
  started fresh. Reopen when Comms records native profile custody for the source and destination.
- **Deferred by the operator: Codex work** (2026-11-29, "no to codex related stuff"). Three pieces wait for Codex
  to be resumed:
  - native Codex HTTP integration (aify-wrapper#24, closed);
  - Codex's move from the stdio tool copy to `/mcp/http`, and then deleting that copy (the Codex part of #47);
  - restart continuation for Codex agents (the Codex part of #67).
  - the idle bridge check-in of a managed Codex agent (the Codex part of #48 slice 2). A managed Codex app-server's
    stdio bridge has no execution mode and still beats and reads settings every 3 s; no Claude or Hermes launch
    reaches that branch. When Codex resumes, replace it with one held read on the existing long-poll bus.

  Meanwhile Codex keeps the stdio tool copy, and its restarts get no queued-run continuation. Reopen when the
  operator resumes Codex.
- **Deferred by decision: the remote-start wire still carries the definition-derived overlay** (the remaining part of
  #63). On a claimed lifecycle start, aify-env cae2943 applies the bound definition's env itself. The definition beats
  inherited values; explicit wire values and unsets still win. So the overlay Comms sends is duplication now, not a
  defect. Removing it needs byte-equivalent argv, cwd and environment across the terminal, start and restart paths,
  which is a large parity harness for no user-visible change. Reopen when a change to definition-derived launch
  fields would otherwise have to be made on both sides, or when a parity defect is seen.
- Deferred self-restart PID metadata: a late completed START can still write its reported process_id after an observed exit, although it no longer revives terminal status; source-traced, not live-attributed.
- Deferred diagnostic privacy: fatal-line forwarding to spawn_requests.error is bounded but does not redact secrets or distinguish conversation text; inherited behavior, not a privacy guarantee.
- A send to a WORKING managed hermes can be refused "Cannot start managed hermes for this agent: a spawn for this agent is ALREADY IN FLIGHT" (coder, 2026-10-06 22:30Z, twice); the message is stored, `queueIfBusy=true` queued normally. The send tried to cold-start a busy agent. Reported by manager, not yet traced; the lane was also calling the HTTP API directly at the time (possible confounder). Follow-up: that lane's hermes session (~47 h, 83 context compressions) had lost the comms MCP tools ("not available in this session"), which is why it fell back to raw HTTP. A `comms_restart` without fresh context brought the worker back; whether it restored the tools is unconfirmed. A long-lived hermes session losing its MCP tools after compression is its own defect to trace.
- **A hermes TUI pane loops "gateway websocket closed (1006)" once its session is too big (upstream Hermes, a
  documented limit).** The TUI resumes through the cold path (`_resume_cold` in `tui_gateway/methods_session.py`),
  which sends the whole display history in one websocket message, and undici refuses a message over 128 MiB.
  `%LOCALAPPDATA%\hermes\logs\gui.log` shows it as `client_disconnect(code=1009, reason=Max decompressed message size
  exceeded)`, and the TUI reports that as 1006. Seen 2026-10-20 on developer: a 321 MB session of 69,052
  messages. developer's session was 156 MB the same day. **Only the pane is blind:** the agent keeps working
  through its gateway, and comms shows it reading and replying. Restarting it or changing its model does not help.
  The operator's ruling: do not reset or hand off the agent for this. A fix belongs in Hermes, whose desktop app
  already pages its resume (`defer_history`) where the TUI does not. Reporting it upstream is the operator's call.
- **A hermes TUI stays disconnected when its gateway is recovered onto another port by aify-env** (developer,
  2026-10-26). A recovery reuses the TUI's token, and without aify-env its port (aify-wrapper b4b0d8f), so the
  TUI's retries reach the replacement. When aify-env must give a different port because the old one is busy, delivery
  recovers but the TUI keeps retrying its launch URL and shows the connection lost; a relaunch reattaches it. Kept
  deliberately: refusing that recovery would report a working agent lost.
- A managed hermes's own `response` came back to it as a buffered item carrying "Reply THIS turn" for that response id (coder, 2026-10-06). A reply contract should never attach to a response delivered to its sender. Reported, not yet traced.
- **A resident claude with background shells reads `online`, not `shell`** (the operator's ask of 2026-10-01). Its
  bridge counted background work from the transcript and posted the count to comms only; since the 0.9.8 switch the
  word is aify-env's, which lists `backgroundShells` as waiting on Herdr forwarding (D10). 0.9.9 S3b deleted the
  unread count route and the reporter S2b had already unwired. Managed agents keep `shell`: aify-env reads it from
  their screen. Restoring it for residents is aify-env's (the count would have to reach its record).
- **A usage-limited `blocked` assumes one account per runtime on the service** (manager's 0.9.9 review,
  F1). The pool is chosen by runtime alone (`usage_cache.usage_source_of`) and read with the service host's own
  credentials, so once that account hits its limit every agent of that runtime reads `blocked`: an agent on another
  account (its own `CLAUDE_CONFIG_DIR`) or, under the multi-PC goal, on another PC included. Harmless while each PC
  runs its own service on one account. Before agents of several accounts or PCs share a service, scope the word to
  agents on the account the pool was read for.
- **14 of aify-wrapper's Linux-only launcher tests fail in a plain container** (manager's 0.9.10 review).
  `a-launcher-holds-the-agent-lease` and `a-launcher-reports-its-runtimes-exit` drive the claude launcher, which
  exits 78 there ("no aify-comms-channel server is configured for the development route"). They fail identically
  on wrapper main and on the 0.9.10 branch, and Windows skips them, so they gate nothing until the test environment
  configures the channel. The hermes rows in the same files pass.

## Found while proving the 0.9.11 switch (2026-10-28)

- **A Claude agent with the channel received one message twice** (narrowed in 0.9.14): the PostToolUse unread notice
  (`notify-check.js`) and the channel's dispatch event both carried it when it arrived mid-turn (message
  1793142198531-dcb60c55, to lead). Now a Claude session on a channel route asks the inbox to leave out
  every message whose newest attempt for it is exactly one queued channel or resident run
  (`service/api_core/queued_for_channel.py`), and is told how many are queued, naming the newest twenty by sender and
  id, without bodies. Naming is LOSSY BY DESIGN and counted instead: the hook names each queued run once per session,
  ordered by (requestedAt, runId). A message batched into a run already named, a run requeued after a failure (it keeps
  its key), and a run arriving later at the same instant with a lower id are never named, only counted, and the
  count is reported whenever it rises. `comms_inbox(agentId)` lists them all. Two gaps remain open:
  - **A channel may never claim.** The notice names the message once and the body waits on the run. If the run
    stays queued, nothing shows the body again until the run fails or the agent reads its inbox.
  - **A claim marks the source read before its emission can fail.** A claimed run's message leaves the unread
    inbox at the claim (`dispatch_claim.py`), so if the channel then fails to emit it, neither path shows it.
  - **The hook's lock is exclusive in ordinary overlap only.** Recovery, where a dead or over-age lock is taken
    over, can repeat a cue and can let a stale holder replace the seen/cue record. The holder's ownership checks
    before printing and writing are best-effort, and several hooks can take over one lock. Extent and frequency
    are unmeasured (`notify-check.js`).
- **A turn-end can be posted for a turn that continues.** On 2026-11-28, a mid-turn compact closed a live
  Claude turn 66 seconds before `Stop`; it finished without another tool call. The agent can read idle and
  the claim (`dispatch_claim.py`, the busy hold) can release queued work before the next turn-start.
  `PostToolUse` reopens a continuing turn if it fires. There is no established maximum delay.
  See [the Stop decision](DECISIONS.md#claude-stop-posts-turn-end-without-a-transcript-gate).

## Deferred by the 0.9.1 review (2026-10-13)

- **aify-env ENV-3:** `aify-env agents --all` leaves out a member it cannot read, and an incomplete inventory reads
  as "no definitions". A CLI behaviour change, not a small fix.
- **aify-wrapper W2:** with `CLAUDE_CONFIG_DIR` set, resume validation checks only `$HOME`, so a relocated transcript
  loses its resume. Unset on this host at every level (2026-10-13), so it cannot trigger here.
- **aify-wrapper W1:** `--check` exits before the settings fallback and does not say which model it would pass.
- **Model reads for one agent are not coalesced:** 64 concurrent asks were 64 host reads in review; each waits at
  most 3 s, so it is bounded, not shared. Measured live 2026-10-13: the only caller is the dashboard's agent drawer,
  the host answered 9 reads in about 3.5 h, and one read costs about 1 ms (the last 256 KB of a transcript). Not worth
  coalescing unless something starts asking on a timer.
- **The test runner's leftover sweep (F1), accepted by the lead:** a child of a recorded test file counts as the
  run's only when born between the runner asking for that file and its exit. A pid a stranger takes and returns
  inside one spawn call, having named the run root, would still pass. Closing it needs each file's native birth
  (one process-table read per file) or a job object (`PROC_THREAD_ATTRIBUTE_JOB_LIST`).

## Deferred by the 0.9.3 whole-diff review (2026-10-13)

- **A hermes relaunch on Windows kills by number, not by the process it saw (aify-wrapper, W-new-2).** The kill-prior
  reap picks the previous delivery loop from one process-table snapshot and ends it with a numeric `taskkill /F
  /PID`. If that loop exits after the snapshot and its pid is reused, the new holder of the pid is killed. The
  exposure is new on Windows in 0.9.2: the pkill path before it never ran on Git for Windows. The dev reproduced it
  with a fake table, not on the live host. The lease's own stops (`agent-lease.mjs` lines 200 and 301) kill from an
  earlier table through the same `killTree` (`process-identity.mjs`, the Windows branch), so they share it.

  Measured on this host 2026-10-13, which is why it stays deferred: from a row being read to the kill took 0.4 to
  0.65 s typically and 1.26 s at worst (10 `processTable` runs), while no pid of 13,014 freed in 120 s came back
  sooner than 1.5 s (median 15 s). The window can still reach the 20 s query timeout on a stalled host, and how often
  a loop exits inside it is unmeasured. The fix belongs in `killTree`'s Windows branch, covering both callers: one
  PowerShell that opens the process, reads `.Handle`, checks the start time, then `Kill()`s that handle. It was
  prototyped under PowerShell 5.1 and 7 and costs about 0.37 s per kill that has a target. Node cannot hold a
  process handle without a native addon. Unlike F1 above, this is a production caller, not the test runner.

## A creation its host claimed and never reported holds the id (0.9 D8, 2026-10-11)

A spawn of a new id queues a creation on one host. Until that host reports it, another spawn of the id is
refused 409 naming the waiting request. A host that claims it and then crashes is handed it again on its next
claim, and a host whose store is replaced has it superseded. A host that never comes back leaves it `claimed`,
so the id cannot be spawned anywhere. It is deliberately not timed out: the host may already have applied it,
and a second creation elsewhere would leave two hosts defining one id. Spawn under another id, or bring that
host back. Found by the 0.9 self-review (M3).

## A lifecycle action that ends `execution-unknown` keeps its agent reserved (0.9 D9a, 2026-10-10)

aify-env records every lifecycle action in `~/.aify/agent-lifecycle.json` before it acts. When the
outcome cannot be proven (a stop whose process is not seen gone within 1 s, a start whose terminal
attachment report is refused), the request reports `failed / execution-unknown`. The record then
stays `pending`, so every later start, stop, restart or kill of that agent is refused
`agent-reserved`, and automatic starts are refused too. Nothing reconciles it yet. To recover, check
the agent by hand, then delete its `pending` record from the file. A missing or malformed file
refuses every lifecycle action. The host still boots, and its log names the file. Resetting it to
`{"version":1,"records":{},"stops":{}}` forgets every operator stop.

## Hermes 1.0.8: an agent starts but cannot take messages

Seen on 2026-12-22 on Linux with Hermes 1.0.8, an agent started by hand and a stand-in for the model. The install works
and the agent starts. Then two things stop it:

- **A message is refused.** Comms claims it and sends it to Hermes, which answers `permission_denied`: a connection has
  to resume the session before it may send to it. The run ends as failed and says that the agent did not get the message;
  Hermes' own word stays in the run's details. A sender who is owed a reply gets it as a `[FAILED]` message. For any
  other message only the run shows it, and the message counts as read by the agent.
- **The agent has no comms tools.** Hermes runs the turns of all agents of one Hermes profile in one shared process. That
  process does not have `AIFY_AGENT_ID`, which the tools' entry in Hermes' config needs, so Hermes does not connect it.

Use Claude or Codex agents until this is solved. Other versions of Hermes were not tried for this.

## A bare model on a hermes spawn can select a different provider (found 2026-10-05)

A hermes spawn with a bare model can switch away from the configured provider. In Hermes
`eb044063235fbf7a4e68dd2970ade05dbe637ff3`, an explicit `gpt-6.1-sol` seed selects `openai-api`
through startup's static model catalog detection, despite a configured `openai-codex` provider.
This selection is owned by Hermes; 0.8.7 makes no production fix for it. Use
`openai-codex:<model>` to name the provider, or leave the model empty to use the config default.
The offline startup-helper trace verified those selection paths, not an end-to-end managed spawn
or provider API call.

## A managed hermes agent respawned under a removed agent's id inherits its leftovers (found 2026-10-05)

Removing a managed hermes agent stops its triad and deletes its record, but leaves the id's hermes session marker
(`%TEMP%\aify-hermes-session-<id>`), loop-ready marker and the service's read history keyed by that id. Respawned
under the same id 2026-10-05, tester's TUI resumed the removed incarnation's conversation, and its new
delivery loop never completed a claim. The loop's log stayed empty, so whether the cause was these leftovers or the
keyless loop below is unattributed. A fresh id is the workaround. Fix owed: removal clears the id's markers, and a
loop that cannot claim says why in its log.

## A bridge process whose key lookup fails once stays keyless until relaunched (found 2026-10-05)

`aify-service-endpoint.mjs` resolves the API key once, at module load (`const API_KEY = keyForUrl(SERVER_URL)`),
and `registry-credential.mjs` answers any failure on the credential path -- registry read, path check, the
custody `icacls` call (5 s timeout), decode -- with an empty key and no log line. Nothing resolves it again. Measured
2026-10-05: the delivery loops of managed hermes apgtest-hm-3/4, started at 03:57-03:58Z under heavy load, never
held the key (absent from their memory; environment identical to working loops) and answered every poll with
`401 Invalid or missing API key`; six loops started after 0.8.5 was installed were fine. Which step failed is
unattributed (an `icacls` timeout under load is the leading candidate, not proven). A relaunch recovers it. Fix
owed: re-resolve on a 401 or an empty key, and say why the credential could not be read.
- Deferred: an interrupted HTTP 401 body read in shared `httpCall` can lose the status and retry an idempotent GET; source-traced only, not observed in a live agent.

## A healthy spawn's row ends `failed` after 30 minutes (found 2026-10-05)

`spawn_requests` has no success state (`SPAWN_REQUEST_STATUSES`: queued, claimed, starting, running, failed,
cancelled), and nothing sets `finished_at` on a worker that came up. So the orphan reconciler's wall ceiling
(`active_managed_run_wall_ceiling_minutes`, 30) fails every `running` row of a live claimer, healthy or not:
`Abandoned: claimed by a live bridge but never settled within 30 minutes`. Measured on the operator's service
2026-10-05: the rows of apgtest-cc-1..3 and hm-3/4 read that while their terminals were `attached`, and those
agents kept running. The status engine and its cache do not query `spawn_requests`; ten other service modules
do, and what each makes of a `failed` row on a live agent is not traced. It needs a terminal success outcome for a
spawn whose worker registered; 0.9 moves lifecycle to aify-env (C9's durable `done`).

## Left open by the external reviews of 0.8.1 and 0.8.4 (2026-10-03, 2026-10-04)

0.8.2 addressed the 0.8.1 review's HIGHs and MEDIUMs; review then found six of those fixes wrong, corrected in
0.8.4 and 0.8.5. The 0.8.4 review's triage, with what was fixed and why the rest was not, is
`docs/superpowers/plans/2026-10-04-external-review-of-0.8.4-triage.md`. These stay open, each with what it needs
to matter.

- **The host proof is trust on first use, and gives no protection against a hostile `API_KEY` holder** while
  `OPERATOR_KEY` is unset: an unenrolled machine is open, the first proof owns it, and the reset route is then
  open to any key holder. It keeps a stale or misconfigured host from speaking for a machine. An enrollment the
  operator approves is a redesign, the owner's to call.
- **With no `OPERATOR_KEY`, a spawn's env can pick the program a hermes or pi launcher runs** (`HERMES_COMMAND`,
  `PI_COMMAND`) for an UNDEFINED agent; with a key set it needs the operator (DECISIONS.md, 2026-10-04).
- **Registration rewrites an undefined agent's mode, effort and usage source without the operator key.** The
  dedicated routes refuse it (DECISIONS.md, 2026-10-02), but `POST /agents` is how a bridge reports its own
  state, and re-register is a full refresh. Found by developer (review of 5e2e3205). A definition-bound
  start takes its model and effort from its bound spec (720b4221); its usage source still comes from the
  record. 0.9 moves agent state to aify-env.
- **A refused terminal-control report waits for the write lock.** `PATCH /terminals/controls/{id}` now judges the
  host proof of the machine the control was queued for (25d9f325), under `BEGIN IMMEDIATE` held from its first
  read to its commit; a 404 or 403 can therefore wait up to the 5 s busy timeout per attempt under contention.
  The same route holds the SQLite write lock while it awaits the terminal output queue's lock, and a flush takes
  them the other way round: a flush meeting a report stalls until the busy timeout and fails with `database is
  locked` (reproduced by an independent review on the code before and after 25d9f325). Bounded, not a hang.
- **The bridge's virtual-terminal control handler has had no caller since 779099d7** (`handleVirtualTerminalControl`,
  `mcp/stdio/virtual-terminals.mjs`, and four test files): dead code to remove. UNVERIFIED, not measured: a
  control queued against a virtual terminal's row may sit pending, since nothing claims that bridge id now.
- **A hermes agent whose TUI is gone can still read online** (2026-10-05, manager): its gateway host and
  delivery loop outlived the TUI, and the aify-comms bridge inside the gateway kept heartbeating as the agent.
  `managed-orphans` names the loop; `gateway-orphans` passes the gateway, whose lifetime still holds its
  record. Liveness for hermes should need the session, not the gateway's bridge: 0.9 agent state.
- **The `comms_*` tools cannot present the operator key.** The bridge sends no `X-Aify-Operator-Key`, so with a
  key set an agent given the key (a main manager) can use it only by calling the API itself, naming `dashboard`
  and sending the header. Bridge support for it is a 0.9 candidate.
- **A defined agent's session built before its definition launches from its own record**, not the definition
  (DECISIONS.md, 2026-10-04): it needs such a session plus a caller rewriting the record's model with the API key.
- **A repository that shares object files with another is refused by aify-env's dashboard plugin**: a clone
  from a local path hard-links its objects, which refuses BOTH the clone and the original. The message names it;
  accepting a second-named object whose content is proven to match its name is deferred. The refusal exists
  because git does not re-hash a loose object it reads, so the owner of the other name could rewrite it under
  the old id. A clone from a URL and a `git worktree add` are read.
- **Dashboard plugin: a change, timed between a look's checks and git's read, to what a judged path names is not
  caught on that look.** Each look resolves the folder, its working tree, its git directories and every store it
  borrows from to real paths, and judges them against the grant. Git then follows them only as spelled when
  judged: `GIT_DIR` names the judged git directory, and a `commondir` or `alternates` line that does not name its
  judged real place, as spelled, refuses the folder. What it needs: write access to the granted repository, and a
  change timed into the milliseconds between the checks and git's read. That change is either a real directory on
  one of those paths renamed away with a link put in its place, or a write inside the judged git directories (a
  link created, or `commondir` or `alternates` rewritten). Node opens by path and cannot pin a path across that
  moment; a handle-based reader would close it. What it yields: one outside HEAD reported, or one commit range
  read, on that look. The next look refuses the folder and says why. Recorded, not fixed, by the operator-side
  decision for 0.8.2.
- **File and directory symlinks** in a granted folder are judged exactly as junctions are (`lstat` and
  `realpath`), so no escape is expected. ASSUMED, not measured: the account that tested this cannot make one.
- **aify-env resolves a launcher's interpreter from a relative PATH entry** (for example `.`), which then
  resolves against the agent's workspace. Needs such an entry on aify-env's PATH. A bare name is already
  refused (`start-spec.mjs`, 422); the dashboard plugin's git skips relative entries.
- **Every worker inherits aify-env's own environment.** `launchEnv` keeps the daemon's `process.env`, minus a
  launch's `unsetEnv`, so any key the daemon was started with reaches every agent it starts. Found by
  manager while designing project secrets (aify-dashboard `docs/DESIGN-SECRETS-INJECTION.md`); the
  dashboard's provider runner already passes its child a minimal environment. Matters when aify-env is started
  from a shell holding a key an agent should not have.

## Status writers and readers the 0.9 census found (2026-10-02)

The first finding, any key holder setting any agent's status (`stopped` included) through `PATCH /agents/{id}`, is
closed by D12: that route now takes only the words `comms_status` offers
(`service/tests/test_an_agent_reports_only_its_own_activity.py`).

Found beside it by the 0.9 reader census (`docs/superpowers/plans/evidence/2026-10-02-c2/reader-ledger.md`), each
read but not exercised:

- The dispatch run PATCH writes `agentStatus` when it is in `VALID_STATUSES`, `stopped` included. No bridge sends
  it.
- The pushed status (`_broadcast_engine_status`) and the polled one disagree for a resident with no wake handle
  (`misconfigured` against `offline`), and the push skips the roster's live-worker and environment gates.
- The orphaned-run reaper's fail-fast set omits `misconfigured` and still lists the retired `stale`. The agent drawer
  offers Stop for `misconfigured` and `starting`.
- The claim funnel checks only a raw `stopped`, while the status engine also treats `launch_mode='none'` as
  disabled.
- The pulse board overwrites the roster's gated status with an ungated one until the next poll.

## The installer's hermes entry is written by a line splice (found 2026-10-02)

`scripts/hermes-mcp-config.mjs` adds aify-comms to a hermes `config.yaml` by finding `^mcp_servers:` and
`^  aify-comms:` with regular expressions and splicing text lines. Its own header records a 2026-09-28
write that landed under `plugins:` and left the file unparseable. A config hermes wrote in flow style has
no `^mcp_servers:` line at all. hermes' own writer does the same job without a parser of ours:
`hermes config set mcp_servers.<name> '<JSON>'`, `config get` and `config unset`, measured
non-interactive with the operator's comments and other servers kept (aify-dashboard
docs/evidence/hermes-session-mcp-2026-10-02/config-set-writer.txt). aify-wrapper's hermes session
entries are being built on it; moving this installer's own entry is open. Any install-time hermes call
must first refuse when an update is pending (`installs/*/source-completion-pending`): such a call runs
hermes' update tail first, and an update an elevated install left unfinishable fails there.

## Left open by the external review of 0.7.1 (2026-09-26)

0.7.2 fixed the review's two security findings and items 3 and 6, and changed items 4 and 5 as far as
this host can prove: item 4's explicit-reply path is fixed and handling without a reply stays open, and
item 5's hook output is the shape Codex documents, not yet seen in a live Codex context. The plan
(`docs/superpowers/plans/2026-09-26-v0.7.1.md`, "0.7.2") lists each. These remain:

- **With no `OPERATOR_KEY`, any holder of the shared API key can send as `dashboard`, which skips the
  trust rule.** That is the v0.7.5 ruling (the API key is the trust boundary). An external key cannot
  send as it (`refuse_external_impersonation`, `service/api_core/external_keys.py`), and the dashboard
  page, which carries the operator key, needs the API key (`service/dashboard_access.py`). With
  `OPERATOR_KEY` set, no route accepts the name `dashboard` or `operator` without
  `X-Aify-Operator-Key`, checked before anything is looked up (since the review of 0.7.6; before it the
  key gated only unsend, channel delete and unshare). `test_no_route_accepts_an_unproven_operator_name.py`
  derives the routes from the app, so a new one cannot miss the check. An omitted name counts as
  `dashboard` where a route records it so (`recorded_operator_actor`); on a run control and a
  session-handle update it is an agent's ordinary call and is not the operator. The key proves the name,
  not the right to act: any API-key holder can stop or restart a worker under its own name. No agent
  id may be `dashboard` or `operator`, key or not (`refuse_a_reserved_agent_id` on register, rename and
  spawn): a rename to `dashboard` rewrote an agent's history to read as the operator's.
- **By design: a silent (inbox-only) message stays unread until `comms_inbox` reads it**, so a new
  session is shown it again. A message that woke a run is read when the run claims it, and a reply marks
  the message it answers read (0.7.2); the skill says so (0.7.4).
- **A claim attempt already running when its caller leaves still commits.** Since the 0.7.6 review (O1)
  the five claim long-polls read `http.disconnect` from `receive()` (`service/longpoll.py`): a caller
  that goes ends the wait, and no attempt runs after that. The attempt itself is one transaction of a
  few milliseconds, and a caller leaving inside it is not seen.
- **Where the hook shell has no `$EPOCHREALTIME` and `date` has no `%N`** (macOS's BSD `date`, most
  busybox builds), the hook passes no usable time and `agent-state-event.mjs` falls back to when node
  started, 32-160 ms late, as every shell did before 0.7.6. The parser's rejection of `%N` left
  unexpanded is tested; neither system has been run.
- **Fixed in aify-env fbc4373: a paste that pauses stays one paste.** Before, a pause of 500 ms or more closed it and the rest was typed, submitting early. A paste given up in part now closes on the detach key alone or after 5 s of silence (a lost end marker).
- **Codex's notify notice is proven against Codex's documentation only** (`additionalContext` "is added as
  extra developer context"), not observed in a live Codex agent's context.
- **The shutdown bound is proven by configuration only.** Whether `docker compose up -d --build` stops a
  container that was started with a 1 s stop timeout using the new 20 s grace period is unverified; after
  the deploy, the service log should not say "terminal output still queued after".
- **`test_turn_end_event_flips_managed_hermes_off_working_immediately` failed some of the reviewer's
  Linux runs.** It passed 30 of 30 serial runs here; the failure output was not available.
- **Ten Windows process-control tests fail in developer's isolated harness and pass on this
  host, at the same code.** That harness gives each suite a private HOME/APPDATA/TMP and sealed AIFY
  endpoints, and runs it with `subprocess.run`; whether those runs sat in a Windows Job, and with which
  limits, was not recorded and is unknown. Bridge: `a-default-argument-is-evaluated-in-production` (process enumeration
  omitted its own pid), `session-fixes` (EBUSY removing a scratch dir),
  `kill-prior-collects-what-a-previous-hermes-left`, `codex-legacy-controller-verbs`,
  `hermes-daemon-default-killtree` (a process survived a tree kill); three of those were deleted with
  comms' gateway start in 0.9.10. aify-env: four takeover and
  supersession tests could not rebind ephemeral ports after stopping the predecessor, and the
  dedicated Windows Job isolation test timed out. Not classified: the harness difference is ASSUMED
  to be the cause, not shown.

## A `claude` run from an agent's own shell: what refusing it (0.7.5) left open

Since 0.7.5 a child `claude`'s bridge registers the session Claude Code gave it and is refused 409 rather than
taking its parent over. ASSUMED, not checked: that other Claude Code versions keep the `CLAUDE_PID` /
`CLAUDE_CODE_SESSION_ID` behaviour that signal reads, and the managed registration path. Still possible: a machine
waking from sleep lets the parent beat before a running child. `env -u AIFY_AGENT_ID -u AIFY_COMMS_AGENT_ID claude`
registers nothing. Full trace in the archive.

## The resume-menu answer is tested against hand-written screens only (0.7.4)

Since 0.7.4 the service answers claude's resume menu with "Resume full session"
(`service/api_core/console_prompts.py`, rule `resume-full-session`; DECISIONS.md). The screens it is
tested with are written from the layouts recorded on 2026-08-01, not captured from a live worker, and the
menu has changed shape upstream before. It presses nothing unless it can see both the cursor and the
full-session row, so a new layout leaves the worker waiting at the menu, as before 0.7.4, rather than
choosing the summary. Since the review of 0.7.6 (F5) it reads only the last block drawn on screen,
whose rows must end it with nothing but a key hint or border below: before that, a live agent that
grepped a resume-menu fixture got arrow keys and Enter typed into its input box. That anchor is taken
from the captured development-channels dialog, and ASSUMED to hold for the resume menu. Any other
claude dialog is still left to the console.

## With "Type messages into the console" on, a message does not start a stopped Claude agent

Start the agent first. The setting is off by default; with it off, a message starts a stopped managed agent as usual.

## `scripts/stamp.sh` reads no checkout under a shell exporting `MSYS_NO_PATHCONV` (2026-09-26)

A shell that exports `MSYS_NO_PATHCONV=1` or `MSYS2_ARG_CONV_EXCL=*` (hermes' tool shell does) hands
native git a `/c/...` path it cannot use. With `GIT_SHA` unset, the stamp records sha `unknown`, so the
doctor's `service` row cannot match the build to a commit. With `GIT_SHA` set, the sha is that value
and `sha_from_env` is true (the doctor reports it as an override), but dirty is still recorded as
`false` whatever the tree holds, a falsely clean build. Either way, stamp and build from an ordinary
shell.
Running git from `cd "$REPO_ROOT"` instead of `git -C` would remove the dependence.

## Per-agent usage consumption has no collector

Since 0.7.4 the service reads both quota pools itself (`service/usage_openai.py`,
`service/usage_anthropic.py`), each at most once per `usage_poll_minutes` (default 5), from the
read-only `~/.codex` and `~/.claude` mounts; the Anthropic reading is proven by its tests against a
recorded response shape, not yet against the live endpoint from the container. What still has no
caller is `POST /usage/consumption`, the per-agent token rows (`collectConsumptionOnce` in
`mcp/stdio/usage-collector.js`, parked since the environment bridge was deleted in v0.6.3), so the
dashboard's Consumption section stays empty. aify-env, which already watches every process, is the
candidate caller.

## Found by the test-duplicate cleanup, not yet acted on (2026-09-19)

The v0.6.15 cleanup mutated product code to prove which tests cover what. These came out of that
work. Each was observed under a mutation or by reading; none has been seen misbehave live.

- **`_row_capabilities` raises `AttributeError` on a hermes row whose `runtime_config` is JSON
  `null`.** Whether a real row can ever hold `null` there is unchecked.
- **The `orphan_messages.py` docstring calls `m.to_agent IS NOT NULL` load-bearing.** Dropping it
  alone changes no result.
- **`_managed_via_wrapper_for_runtime`'s pi branch never changes the answer**, because pi already
  fails the delivery-mode check first.
- **Three tests are still weak**: no mutation reddens
  `test_status_is_pure_event_long_ceiling_not_short_window`; the orphan-reaper assertion in
  `test_managed_hygiene_keeps_live_console` is spared by two guards at once; and
  `test_it_binds_exactly_one_parameter` errors at setup instead of failing.

The per-test record (every removal with its surviving test) is in
[the audit plan](docs/superpowers/plans/2026-09-17-test-suite-audit.md).

## One live instance per agent: what v0.6.8 deliberately left (2026-09-15)

v0.6.8 gives every launcher a per-agent lease on the host, so one agent runs once per host. The design
and the reasoning behind each item are in
[the plan's "As built" section](docs/superpowers/plans/2026-09-14-one-live-instance-per-agent.md).
These were left on purpose:

- **The queued-run backstop is refused by a live but deaf instance.** That is the operator's policy
  for automatic starts. aify-env has no respawn loop, so nothing retries in a loop; replacing the
  instance takes a dashboard Start/Restart.
- **A clock stepped backwards can defeat `seenAliveAtMs`.** It is compared with no tolerance, so after
  a VM resume or a large time sync a pid reused after the step could read as the recorded one.
- **claude's managed reap (`reap-managed-claude.js`) does its own process matching** after a
  successful claim, rather than reading the lease's process table.
- **Launchers rendered before v0.6.8 have no lease** until `install.sh` is re-run for that client.
- **A terminal host started inside an agent's session keeps that session until it is restarted.**
  Found live on 2026-09-15: a Herdr server started from lead's Claude Code session gave
  every pane that agent's id and conversation, and a bare `claude-aify` in one replaced the live
  agent. Since then only `--aify-agent` replaces, a launcher ignores an inherited session, and
  `herdr-aify` starts its server clean (aify-wrapper `lib/inherited-session.mjs`). A server started
  earlier, or started outside `herdr-aify`, still hands its environment to every pane: the launchers
  now ignore it there, but a bare runtime such as `claude` typed into that pane does not.
- **An agent that hosts another agent cannot be replaced until what it hosts is stopped.** External
  review, 2026-09-15: a replace stopped the whole tree of the live instance, including a Herdr server or
  aify-env started from its shell and every agent inside it. A process whose tree holds another agent's
  leased process is now never stopped, a replace of an instance hosting one exits 75 naming
  `hosts-another-agent`, and collection leaves it running. The operator stops the hosted agents, or the
  host, first. A daemon started from the session that hosts no agent is still stopped with it.
- **The PR #11 notification hooks post turns for an inherited agent id.** The Claude hooks in
  `~/.claude/settings.json` gate only on `AIFY_AGENT_ID` and `AIFY_COMMS_URL`, so a bare `claude` in a
  pane that inherited an agent's environment reports its turns as that agent. Deferred: the hook needs
  to check that it runs under the launcher holding that agent's lease.
- **A worker started through an aify-env older than `dddcbcc` loses its role, cwd, terminal id and model.**
  That aify-env hands the worker its own agent id beside the session marker, so the launcher reads the
  environment as another agent's session and hands the worker none of it. It can no longer start a kill
  (aify-wrapper `81e076a`), but the worker runs without its terminal binding. Updating aify-env, and the
  service to 67faa2fe or newer, removes the leak at the source.
- **A lease record written before v0.6.8's clock fix mixes two clocks.** On Linux a record whose start time
  could not be read keeps the moment the pid was seen alive; before `c65593c` that moment was wall-clock while
  start times are anchored, so the first start after the upgrade can misjudge such a record by the drift
  between them. It lasts one instance: the next record is written on one clock.
- **With no `OPERATOR_KEY`, `requestedBy: "dashboard"` is a string any caller can send**, and it
  replaces. With the key set it must present the key, like every other operator name.
- **Not yet proven on the live fleet.** The suites and mutation runs pass; no live hermes, claude or
  codex agent had been restarted through the new launchers when this was written.

The plan also records two smaller residuals: the dashboard "Start console" route and a dashboard
spawn-spec assignment both store START, and the lock takeover leaves a microsecond window for two
holders, where the loser writes no record but what it already stopped stays stopped.

## A snapshot taken mid-escape-sequence loses the parser's half-read state (2026-09-09)

FOUND BY REVIEW during the v0.6.3 whole-diff pass, reproduced against BOTH the original base and the
current tip, and LOGGED rather than fixed -- the fix is a change to what a snapshot IS, not a patch.

**The construction.** Feed a live screen `ESC[HAA`, then an INCOMPLETE `ESC[31;`, take a snapshot,
then feed the suffix `1mB`.

  * Parsed CONTINUOUSLY, the two halves join into `ESC[31;1m` and the screen reads **AAB**.
  * Reconstructed FROM THE SNAPSHOT and then given the suffix, the screen reads **AA1mB** -- the
    orphaned tail is printed as text, because the rebuilt parser never saw the opening half.

**Why it is real and not theoretical.** A PTY chunk boundary can fall anywhere, including inside a
CSI sequence, and every reader that rebuilds a screen from a snapshot rather than from the byte
stream inherits this. `_UNTERMINATED_PRIVATE_CSI_RE` already holds back a chunk that ends mid-private
-CSI for exactly this reason; that guard covers the PRIVATE sequences the fleet emits and not the
general case.

**Why it is not fixed here.** A live screen currently carries painted cells plus the sequence it has
consumed. Making a snapshot resumable means carrying the emulator's PARSER state as well -- pyte's
`Stream` has one and it is not part of any serialisation this service performs. That is a contract
change with its own blast radius, and this version already carries several console fixes.

**What it is NOT.** No live browser incidence is claimed. Nobody has seen a console garble traced to
this, and the reproduction is a constructed pair of feeds. It is logged because the fix is real work
and the knowledge is worth more written down than remembered.

## Gateway hosts that outlive their agent: what v0.6.8 left open

Since v0.6.8 a hermes gateway ends with its agent: it carries the launcher's lease pid as
`HERMES_PARENT_PID` (`ownerEnv` in aify-wrapper `lib/hermes-gateway-start.mjs` since 0.9.10), the lease's
watch (aify-wrapper `lib/agent-lease-watch.mjs`) stops what a killed launcher left, and aify-env ends an older
lifetime's recorded gateway when the next one starts. Two gaps remain:

- A gateway started by a launcher older than v0.6.8 carries no parent pid.
- A gateway relaunched from an Administrator terminal (for example by `hermes update`) cannot be stopped
  from a non-elevated process.

**`gateway-orphans` is narrower since it moved to `aify-env doctor` (0.9.10).** It names a gateway in the
agent port range that no lifetime records, judged from command lines. Two cases comms' row caught now
pass: an elevated gateway whose command line cannot be read (comms resolved it through the socket table),
and a recorded gateway whose own `session.active_list` is empty (no TUI). The lease ends the second with
its agent; the first is reported by neither. The measurements and the chain that made a hard kill of the
host tier orphan every gateway are in the archive.

A fourth, found 2026-09-28: manager's resident gateway (started 2026-09-25) carried no
`AIFY_AGENT_LEASE`, so it had no `HERMES_PARENT_PID` and its launcher's death stopped nothing; what
started it without a lease is not known. Found on 2026-09-28 with no TUI (its session list was empty),
the agent still reading `online` through the gateway's own MCP bridge; manager had sent nothing
since 2026-09-10. Its delivery loop left no log, so which path it was on is not known. Two holes are
closed. A connect the gateway rejects any way but "refused" (a stale token answers 403) used to be
retried for ever; the loop now reports the agent undeliverable after a bounded run of them and ends,
killing nothing. And `gateway-orphans` exempted a gateway with a live loop or a resident owner; it
then reported any gateway whose own `session.active_list` was a recognised empty list (comms' row, until 0.9.10). A failed or
unrecognised read stays unknown in both.

## Two viewers of one agent share its terminal size: the one that types owns it (aify-env 3e8a7f4)

A worker has one PTY, shown in a herdr-aify pane (`aify-env attach`) and in the dashboard console.
The last resize used to win, so every other viewer showed redraws for a size it is not. On 2026-09-28
both scrambled workers had last been resized by the dashboard (157x32 and 157x29, the second half of
the repaint nudge a console sends when it opens, `dashboard-attach` in `terminal_controls`) while
their herdr panes were 40 rows. Since aify-env 3e8a7f4 each attach client names itself, and a
keystroke from a viewer that is not the owner gives the terminal that viewer's size before the key
lands (tmux `window-size latest`); if the PTY refuses that resize the key is withheld and the sender
told. Every dashboard console tab is ONE viewer, since a control carries no tab identity, so two tabs
of different sizes share the size last resized. Only the dashboard's console surfaces
(`dashboard:console`, `:attach`, `:refresh`, a namespace no agent id can enter) count as that viewer:
an auto-answer (`console-prompt`), an agent typing into a console, and a chat message or Compact from
the dashboard (bare `dashboard`, also what the service fills in for an unnamed caller) never resize.
A console tab loaded on older dashboard code sends an older name until it reloads: `dashboard-console`
from v0.7.6, bare `dashboard` from before it. Neither is a viewer to aify-env 0.7.2, so that tab's
keys do not restore its size, which is the old last-resize-wins behaviour. What remains: a pane stays scrambled until the operator types in it or resizes
it, opening or refreshing a dashboard console still takes the size, and what already reached herdr's
scrollback stays. Live only after an aify-env restart.

## A herdr pane's rows can land one column left on Windows (fixed in aify-env 3fcd5c9; live after an aify-env restart, not yet seen in a live pane)

Leftover letters inside words ("bot-" for "both") and stray box-drawing at column 0, in herdr panes
only; the dashboard console of the same agent is clean. The agent's PTY is a ConPTY, which moves the
cursor down with a bare LF meaning "same column". `aify-env attach` writes that stream to herdr's
pane, itself a Windows console, and two layers turn the LF into CR+LF: libuv's TTY writer
(`process.stdout`) and the console's auto-return while `DISABLE_NEWLINE_AUTO_RETURN` is clear. Measured
through the system ConPTY and herdr's bundled 1.24 on 2026-09-30: a raw fd write with that flag set keeps
the column; any write through `process.stdout`, or with the flag clear, loses it. Translating LF was
tried four times and withdrawn (aify-env 1736898): an LF and its replacements differ under some parser
modes (reverse-wrap, the order of BS and LF), so a translation changes some streams. Setting the flag
from a PowerShell helper worked, but Windows Defender blocked the pattern (`Trojan:Win32/SuspExec.SE`),
so it was not shipped. aify-env 3fcd5c9 (0.9.2) sets the flag and UTF-8 in-process through koffi (an
optional dependency, like node-pty), writes raw, and hands the console back on detach, a failed write and
exit; without koffi, or on a console that refuses, output is as before. Its test drives a real Windows
pseudo-console and fails with each part removed. Close this once a live herdr pane is seen clean.

## The session list calls a starting session with no terminal yet `stopped` (review, 2026-09-30)

`GET /sessions` serves a derived status (`_compute_session_display_status`,
`service/reconcilers/sessions.py`). For a managed session it reads `stopped` whenever the agent has no
live console, including a session still starting that has no terminal row yet. The conditional restart
guard (`_live_session_for`) correctly counts that session as live and refuses a second start with 409,
so the list and the guard disagree for that window. Reproduced offline by developer in review of
fbb4776a. The guard stays as it is: weakening it to match the list would allow a double start. Fix the
display on its own; its caller that matters is aify-env's start, which reads the list and then asks the
guard.

## Rare wrong statuses for a managed claude (traced 2026-09-26)

An unwatched console is NOT one: aify-env reads every terminal's output and reports its screen whether
or not anyone views it (`terminal-controls.mjs`, `runner.mjs`), and on 2026-09-26 all six live managed
claude agents read correctly, three working and three idle. Esc no longer latches `working` since 0.7.4
(`isInterruptMarker`, `adapters/claude.js`). A code trace left these, none seen live:

- **A turn past 30 minutes rests on the screen alone.** A hook-started turn stops counting after 30
  minutes; from then on `working` comes from aify-env's screen reading or the 20 s console lease. A
  layout that pushes the spinner out of the bottom twelve lines, or a footer without its `↓ N tokens`
  item, would read `online` (ASSUMED; depends on claude's layout).
- **Assistant text that looks like a spinner line** (a line starting `* `, `· ` or `✻ ` and ending in
  `…`) near the bottom of an idle screen reads `working` until the screen changes (ASSUMED).
- **A permission prompt the operator denies** reads `blocked` for up to 45 s, then `working` until
  the next turn event.

## An interrupt reaches the agent as a permission refusal (2026-08-25)

`comms_interrupt` works: three separate live processes were killed within five seconds of it, each
verified by pid, and a control run left alone ran ninety seconds untouched. What the AGENT is told is
wrong.

Claude Code cancels the in-flight tool call and the model sees **"The user doesn't want to proceed with
this tool use"** — the wording for a declined permission prompt. Observed live: the interrupted agent
concluded a permission gate existed, built two theories about what was being gated, reported both, and
corrected itself in the wrong direction. A production agent would stop retrying work nobody refused.

**The service half is fixed.** A run failed after a recorded interrupt now names it — the requester and
the time, out of `terminal_controls` — instead of listing four possible causes with a provider throttle
among them. See `api_core/authored_failures.py`.

**The runtime half is not ours.** That string comes from Claude Code, not from aify-comms, so it cannot
be corrected from here. Since 0.7.4 a completed interrupt of a claude agent leaves it one short unread
note, from `aify-comms`, saying who stopped it and when and that it was a stop, not a permission refusal
(`service/api_core/interrupt_notice.py`). It wakes nothing, so the agent reads it at its next turn,
after it may already have drawn the wrong conclusion in the interrupted one.

## A worker still inherits any harmful variable nobody has named

The service owns the list of variables a managed worker must not inherit from whatever started its
host (`NEVER_INHERITED` in `service/api_core/launch_env.py`) and sends it on
`GET /terminals/{id}/launch` as `unsetEnv`; aify-env removes those names before laying the launch
overlay on top. It is a denylist, so a harmful variable no one has named yet still reaches every
worker. The case that forced the list: `CLAUDE_CODE_CHILD_SESSION` from a host started inside a Claude
Code session turned transcript saving off in every managed claude (history in the archive).

## `undefined` is not a placeholder session handle, and JavaScript writes it (2026-08-17)

**Measured, not ruled on.** `HANDLE_PLACEHOLDERS` in `mcp/stdio/adapters/base.js` filters the strings
a shell writes when a variable was set from an empty expansion, so they never get registered as a
session id: `unknown`, `default`, `none`, `null`. The bridge is the only filter; the Python mirror was
deleted in 0.7.0 (`b2451d86`), and the service stores the handle it is sent.

What is missing is `undefined`, which is exactly what `String(undefined)` produces — and every bridge
in this fleet is Node. An unset value interpolated into `HERMES_SESSION_ID`, `CODEX_THREAD_ID` or
`CLAUDE_SESSION_ID` arrives as the literal text `undefined`, passes normalisation, and is registered
as the agent's `sessionHandle`. The symptom is a resume that cannot resolve, against a session named
`undefined`.

**Left unfixed and deliberately unasserted.** Widening the set changes handle normalisation for every
runtime, which is a reviewer's call rather than a test-slice fix.
`mcp/stdio/tests/adapters/contract.test.js` ("normalizeSessionHandle returns empty for placeholder")
pins two of the filtered strings, so adding `undefined` later does not fail a test.

## A claude MCP server inherits every variable the launcher holds, a neighbour service's key included (2026-10-01)

Claude Code's MCP `env` block is key-scoped (since 2.1.236): a variable it does not name is inherited by
the MCP server process from the launching environment. So any MCP server a claude-aify session starts,
aify-comms' bridge and a per-session one (`sessionInject`) alike, sees whatever the launcher's environment
holds, and that would include another service's key if something exported one there. The per-session
document itself never carries a key: aify-wrapper's `sessionMcpEntriesFor` binds each `endpointEnv` name to
the entry's endpoint and reads no environment (lib/registry.mjs at 1498037, asserted in
tests/session-mcp.test.js and in developer's review of 1498037). Measured by manager. NOT
traced: whether any path exports a service key into a launcher's environment today; aify-comms' own entry
carries no `keyEnv`. One path checked: `HARNESS_EXTRA_ENV`, which every launcher exports line by line (since aify-wrapper
0.8.1, every name but an `AIFY_` or `HARNESS_` one, in any case: external review of 0.8.1), is read by
the four aify-wrapper templates and spelled by nothing else in aify-comms, aify-env or aify-wrapper source
(searched 2026-10-01 for the literal name, the templates found as the positive control). That search could
not see a generic path, and two carry it (developer's gap audit of 0.8, 2026-10-02): an agent
definition's `env` admits any name outside the `AIFY_` prefix, and a spawn's `envVars` any name aify does not
own. Either is copied to the spawn's `env_vars`, kept by `managed_launch_env` under the aify-owned names,
merged by aify-env's `launchEnv`, and exported by the launcher. So the operator's shell is not the only
writer: whoever may set a definition's env or a spawn's variables can set it. Not measured: whether any
definition or spawn sets it today. The verb is not the place to fix it, since it predates the verb and
applies to every MCP server Claude starts.

## What the review of 0.8's model and effort left as follow-ups (2026-10-01)

developer's review of P6r (3ada3809 / aify-wrapper 9455583) blocked on ten findings, repaired on
next; it disclosed these beside them, not as blockers:

- **Who may change an agent's effort: ruled 2026-10-02.** the owner: changing an agent's model and data is
  operator-protected. `PATCH /agents/{id}/effort` now needs the operator for every agent (403 with an
  `OPERATOR_KEY` set and not presented), and so does `PATCH .../usage-source`. herdr-space stays open
  for an undefined agent by the owner's ruling: a display preference, set from the herdr menu through
  aify-env's plugin, which holds no operator key.
- **`runsWith` read during a definition push can mix the two.** `GET /agents/{id}` reads the agent row,
  then the definition rows; a push landing between them answers the new owner beside the old
  `definitionState` and values. The next read is consistent. The two-read shape predates `runsWith`.
- **A refused effort change carries no `appliesAt`.** Only an accepted change says when it applies; C12
  now says so.

## Open backlog, re-checked 2026-09-25

Each item below was read against the code on 2026-09-25; none has been seen misbehave live.

- **Bridge HTTP calls never retry a 429.** `aify-service-endpoint.mjs` retries only 5xx responses, and
  only for its idempotent requests. Latent: the service never answers 429.
- **`PATCH /dispatch/runs/{id}` checks no ownership** (`update_dispatch_run`). A terminal run can no
  longer be reopened, but any caller can still change a live run's status, so a late, superseded
  sidecar can overwrite the new owner's state.
- **A steered parent run closed by a reaper leaves its steer contract open.**
  `_close_steered_contracts_for_parent_run` is called only from the PATCH settlement path
  (`service/api_core/dispatch_run_settlement.py`).
- **`comms_usage`'s personal line drops the pool's `stale` flag**, so a stale percentage can read as
  current. Advisory only; it matters for the Anthropic pool, which nothing collects.
- **Crossed messages in fast two-way exchanges.** Two agents answering each other within seconds each
  reply to a state the other has already moved past. The teams' own tie-break protocol handles it; a
  per-pair sequence number surfaced in each delivery is an idea, not a design.
- **`aify status`, a fleet status view for the terminal**, was asked to be recorded rather than
  built (2026-07-14), with finer analytics ranges: [docs/plans/2026-07-14-cli-status-view-and-dashboard-upgrades.md](docs/plans/2026-07-14-cli-status-view-and-dashboard-upgrades.md).
- **Operator decisions, not defects:** the service port is published on every interface, and
  `cors_origins` defaults to `*` (DECISIONS.md "The service key is opt-in").

## Looks like a defect, is by design

- **Several unsuperseded `bridge_instances` rows per agent.** A `channel-sidecar` and a
  `managed-wrapper-child` for one managed agent play different roles, and PTY siblings sharing a
  terminal must not supersede each other (`_record_bridge_registration`); rows age out once their
  heartbeat passes the 5-minute window. `_requeue_orphaned_claimed_runs` keys on the one claim bridge
  row, so siblings cannot make a dead claim look alive. The 2026-08-07 retraction is in the archive.

## Watch

- **A bridge started without a launcher reads `HERMES_HOME` as "I am hermes".** `detectRuntime`
  (`mcp/stdio/runtimes.js`) checks `AIFY_RUNTIME` first, which every launcher and managed start sets,
  so only a hand-configured MCP entry is affected; on this host `HERMES_HOME` is set machine-wide, so
  such a claude would register as hermes.

- **Hermes `delegate_task` blocks the parent turn today.** If a future hermes makes it asynchronous,
  the gateway turn detector's idle debounce (`AIFY_HERMES_GATEWAY_TURN_IDLE_DEBOUNCE`, 3 ticks) would
  end a turn that is still delegating. Recheck on hermes upgrades.
- **The claude channel sidecar's parent-death guard reads the immediate `ppid`** (`ORIGINAL_PPID` in
  `mcp/stdio/claude-channel.js`). In a managed tree the immediate parent can be a transient shell that
  exits while claude lives. Seen once (2026-06-01); if consoles start dropping, walk to the real claude
  ancestor instead.
- **The claude console rules are TUI-version-dependent.** The spinner rule
  (`service/api_core/terminal_text.py`) and the one boot-prompt rule (`dev-channels-accept` in
  `service/api_core/console_prompts.py`) match claude's current TUI text. The prompt rule needs the
  dialog's question line under the cursor, so a claude UI change that rewords it stops the answer
  rather than misfiring, and the dev-channels acknowledgement then parks a new worker again.
