# Architecture

**What this file is.** How aify-comms is built, for someone (human or agent) about to change it.
[DECISIONS.md](../DECISIONS.md) holds the *why* for individual non-obvious choices,
[AGENTS.md](../AGENTS.md) the working rules for editing the repo, and
[KNOWN_ISSUES.md](../KNOWN_ISSUES.md) what is known-broken. [ARCHITECTURE_PLAN.md](archive/ARCHITECTURE_PLAN.md)
is a proposal from before the service existed; where it disagrees with this file, this file and the
code win.

**Read [the layer rules](#the-layer-rules-and-the-test-that-enforces-each) before your first
change.** Every rule there names the test that fails when it is broken, so a rule is a gate, not
advice.

---

## The tiers, and what reloads each

The boundaries are where deploys, restarts and failures separate. Editing one tier and reloading
another is the most common way a change appears not to work.

| | Runs where | Reload by | Holds |
|---|---|---|---|
| **Service** | containers `aify-comms-service` (API, port 8800) and `aify-comms-dashboard-next` (dashboard, port 8801) | `bash scripts/stamp.sh && docker compose up -d --build` | FastAPI control plane, SQLite, dispatch, the dashboard, the MCP transport (`/mcp/http`) |
| **Bridge** | the host, one per agent: the MCP stdio server each agent's runtime starts from `~/.aify-comms` | `install.sh`, **then relaunch the agent** | MCP tools, runtime adapters, the dispatch claim and delivery loops. No PTYs |
| **Host tier** | the host, one per environment: **[aify-env](https://github.com/zimdin12/aify-env)**, a separate repo | restart `aify-env`, which is the operator's action | processes and PTYs, spawn claiming, terminal controls, console streaming. The only spawner |
| **Wrapper** | the host, a launcher on PATH, from the [aify-wrapper](https://github.com/zimdin12/aify-wrapper) package | `install.sh` alone: it is text written at install time | `claude-aify`, `codex-aify`, `hermes-aify` (and `pi-aify`, deprecated): resolve the runtime CLI, export the identity environment, wire the MCP config, exec the runtime |
| **Runtime** | the host, a child of a wrapper | its own process lifecycle | `claude`, `codex`, `hermes`: the coding agent itself |

**The wrapper and the bridge reload in opposite ways.** A bridge is a running process, so new code on
disk does nothing until the agent restarts; `aify-comms doctor`'s `bridge-current` compares the build
each live bridge last reported (`GET /bridges`), and reads `unknown-all` when none did. Every liveness
beat carries the build, so channel sidecars and hermes delivery loops are read as well as foreground
bridges. A wrapper is
generated text, so restarting it does nothing until `install.sh` is re-run; `aify-wrapper-check`
reports a stale one.

The four wrapper bodies are `*.sh.in` templates in aify-wrapper, consumed here as an npm dependency
pinned to a commit. Each reads six `HARNESS_*` inputs from its host rather than knowing it belongs to
aify-comms; see [the wrapper contract](superpowers/specs/2026-08-19-harness-wrapper-contract.md).
claude and codex wrappers are tested by rendering them and running them against a stub runtime on
PATH (`mcp/stdio/tests/wrapper-harness.mjs`). Hermes is guarded by rendered-text assertions instead:
before it execs anything it reaps by agent id, including whatever holds the port derived from that
id, so a test id colliding with a live agent's port would kill the operator's gateway host.

**A bridge is a peer of the service, not a client.** It long-polls for work, claims it, runs it and
reports back. That is why an agent can be *registered* and unable to receive anything: registration
is a row, liveness is a process.

**Editing the wrong tier is silent.** A container rebuild does nothing for `mcp/stdio/`, and
`install.sh` does nothing for a bridge already running: it copies files into `~/.aify-comms/`, and
every running agent keeps executing the copy it loaded at boot. `aify-comms doctor` exists because
each of these paths fails without an error; see [Verify a change took effect](DEVELOPMENT.md#verify-a-change-took-effect-aify-comms-doctor).

**`aify-comms` is a verifier and starts nothing.** `doctor`, `--check`, `--version` and `--help`
answer; anything else exits 2 and names aify-env. aify-env is the host tier and the only spawner, so
there is no second process for the command to start.

---

## Inside the service

Requests enter at a router. The enforced import boundary is that `service/api_core/` and
`service/reconcilers/` must not import router modules. `test_leaves_do_not_import_the_carrier.py`
checks static imports at module and function scope. The diagram shows the usual request path:

```text
service/routers/**             Route declarations, request/response shape, auth, and request coordination.
        |                      api_v2.py assembles routers with include_router calls.
        v
service/api_core/**            Shared behavior and helpers, organized by subject.
service/reconcilers/**         One responsibility per module, driven by the sweep loop.
service/*.py (top-level)       Service-level modules, e.g. dispatch_claim.py and
        |                      terminal_write_queue.py (each owns its own transaction),
        |                      status_vocabulary.py (the status words), clock.py, env_status.py.
        v
service/db.py, schema.py       SQLite. A pooled connection per call; writes serialise
                               through BEGIN IMMEDIATE.
```

Some `api_core` modules deliberately carry HTTP types. `service/api_core/routing.py` supplies the
shared FastAPI route wrapper, and `service/api_core/dispatch_controls_io.py` raises HTTP-shaped
refusals. Some routers still coordinate product workflows: `service/routers/dispatch_messages/messages.py`
stores and dispatches sends, and `service/routers/session_console.py` chooses, reuses, or starts a
console. Prefer shared policy in the module that owns the subject. Neither HTTP types nor workflow
placement is what the import gate checks.

`service/sse/**` is a **parallel entry point, not a layer**: the `comms_*` MCP tools agents reach
over `/mcp/http` (named for the SSE transport, deleted in 0.9.11). It calls the same API over HTTP through `service/sse/api_client.py` rather
than importing the handlers, so a tool's behaviour is tested by patching `_api` *in the tool's own
module*; each resolves it locally, by design.

**Why the flatness.** The control plane was once one 20,545-line router module. Logic inside a module
that size is only reachable through the running app, so it can only fail in production. The v0.5
series moved it out one subject at a time into the modules above. `service/terminal_diagnostics.py`
("which line of a dead terminal's output explains the death") is the shape to copy: **put new
behaviour in a module with one subject and import it.**

### Where state lives, and the constraint that follows

**aify-env owns agent state and whether an agent is busy.** Comms accepts host publications into
`agent_state_publishers` and `agent_state_rows` in SQLite, then updates the in-process mirror.
On startup, saved rows restore last-known state; they are not fresh until the publisher sends a
complete snapshot. The operational view combines that mirror with Comms' own delivery facts.
`_LIVE_STATE_CACHE` caches the resulting view for service reads; it does not decide turn state.
Use `comms_agent_info` or the dashboard to inspect the served view.

**Run one uvicorn worker, with one event loop.** Sharing SQLite does not share these objects:

| Process-local state | What uses it |
|---|---|
| `mirror` in `service/api_core/agent_state_mirror.py` | Publication ingest updates it; the operational view reads it for agent status and dispatch eligibility. |
| `_LIVE_STATE_CACHE` in `service/reconcilers/status_cache.py` | Status refresh writes it; agent and session views read it. |
| `MODEL_READS` in `service/api_core/model_reads.py` | The model endpoint waits for the host to claim and answer the same pending read. |
| `_waiters` in `service/longpoll.py` | Held claims register here; committed work wakes the local futures. |
| `CHANGE_FEED` in `service/change_feed.py` and `app.state.ws_manager` | Service changes invalidate dashboard views; WebSocket fan-out reaches clients connected to this process. |
| `TERMINAL_OUTPUT_WRITES` in `service/terminal_write_queue.py` | Terminal output appends and console flushes share the same queue and sequence state. |
| `_LIVE_SCREENS` in `service/terminal_snapshot.py` | Terminal output advances the screen that console snapshot reads render. |
| `_USAGE_CACHE` and `_CONSUMPTION_ROWS` in `service/usage_cache.py`; `_POOL_CACHE` in `service/usage_pools.py` | Usage reports and pool readings feed the quota and consumption views shown by the dashboard and `comms_usage`. |
| `_RELAY` in `service/ntfy.py` | Operator notifications share one relay and its deduplication window when enabled. |

A second worker can miss updates, leave waiters asleep, or process terminal output independently.
Before adding workers, give producers and readers a shared state or coordination mechanism for
these paths. Moving only the status cache, or pinning only the dashboard connection, is not enough.

---

## How a message becomes work

The path most defects live in. `service/tests/e2e/test_message_to_work.py` drives its two ends
against a real service over HTTP: the message is stored and readable, and the reply is threaded to it.
The dispatch, claim and delivery steps between them are not in that test.

```text
comms_send                     an agent, or the dashboard
  -> POST /messages/send       stored FIRST: a message exists even if nothing can run it
  -> capability lookup         can the target be woken? steered? only queued?
  -> dispatch run created      the audit record: queued -> claimed -> running -> completed
  -> bridge claims it          POST /dispatch/claim, long-poll; ONE claimant wins
  -> runtime adapter delivers  steer into the current turn, or queue as next-turn work
  -> result mirrored back      threaded to the original message
```

Four things about this path are load-bearing and non-obvious:

- **Storage precedes delivery.** A message that cannot be delivered is still a message. Nothing is
  dropped because a target was busy.
- **Steer and queue are opposite choices, not a fallback pair.** `queueIfBusy=true` turns steering
  off. A busy steer-capable target receives a send *into its current turn*; a busy non-steer target
  gets it as next-turn work.
- **A claim is serialised by `BEGIN IMMEDIATE`, and the loser must know it lost.**
  `service/dispatch_claim.py` holds one write transaction across selecting and marking the run, so
  two bridges cannot both take it. Two claimants both acting on one instruction is how this repo
  once lost a fleet.
- **Cleanup keys on state, never on an event.** Many code paths can end a terminal; a cleanup hooked
  to one of them leaves the rest stranded. Reapers sweep for the *state*.
- **A host answers questions about itself the same way: claimed, never pushed on a timer.** What a
  session actually runs (`GET /agents/{id}/model`) is queued in memory (`service/api_core/model_reads.py`) for the
  agent's host, which holds `/environments/{id}/model-reads/claim` and answers; the asker waits at most 3 s.

### Foreign text is untrusted, everywhere

A message body, a subject, a run summary, a terminal line: all of it is text somebody else wrote,
rendered into an agent's context where it can read as an instruction. Two mechanisms, both gated:

- `_quote_untrusted_subject` (`service/api_core/serialization.py`) collapses control characters,
  clips, and neutralises quotes. `mcp/stdio/quote-subject.mjs` is its bridge-side twin, and a
  cross-language agreement test pins them together.
- Multi-line foreign text is **fenced**, and the fence escapes internal fences so it cannot be
  closed early.

**Search for the guard's output shape, not its name.** Four sites once hand-typed `"{subject}"`
instead of calling the quoter. A test that only checks the quoter proves nothing about a site that
never called it, which is why `service/tests/test_untrusted_subject_rendering.py` walks the AST for
f-strings that interpolate a subject unquoted.

---

## The bridge side

`mcp/stdio/` is host-side Node. `mcp/stdio/server.js` is the MCP surface; `mcp/stdio/runtimes.js`,
`mcp/stdio/adapters/` and `mcp/stdio/controllers/` hold the per-runtime delivery. Processes and PTYs
belong to aify-env.

The pattern to follow is `mcp/stdio/doctor-predicates.js`: **pure decision logic extracted out of the
bridge so it can fail a test instead of only failing in production.** `mcp/stdio/doctor.js` was
untestable until its predicates moved out, and the first thing the new test caught was a real bug.

Two hazards specific to this tier:

- **An async shutdown is a window, not an instant.** Loop gates that never read `shutdownStarted`
  once let a bridge report OFFLINE and keep claiming work for the whole await chain. Check the flag
  *inside* the loop (`mcp/stdio/loop-gate.mjs`), not only before it.
- **Module-scope mutable state can have an owner; closure-captured state cannot.** Count the direct
  readers of a mutable name before proposing to move it.

---

## The layer rules, and the test that enforces each

Each row is a rule you can break without any obvious symptom, followed by what will tell you.

| Rule | Enforced by |
|---|---|
| No product source file reaches 1000 lines (`.py`, `.js`, `.mjs`, repo-wide) | `service/tests/test_no_new_oversized_source_file.py` |
| `service/api_core/` and `service/reconcilers/` never import a router | `service/tests/test_leaves_do_not_import_the_carrier.py` |
| No module-level import cycle among service modules | `service/tests/test_no_import_cycles.py` |
| No module imports a name nothing reaches | `service/tests/test_no_dead_imports.py` |
| Every reconciler has a production caller | `service/tests/test_no_reconciler_is_dead_code.py` |
| Container runtime must not import host-side bridge code | `service/tests/test_service_runtime_boundary.py` |
| Shipped service launch configurations must not request more than one uvicorn worker | `service/tests/test_single_uvicorn_worker.py` |
| One version, declared in the root `VERSION` file; `scripts/bump-version.sh` writes the four copies that must agree | `service/tests/test_version_single_source.py`, `mcp/stdio/tests/version-consistency.test.js` |
| Every registered `comms_*` tool is documented, and every documented one exists | `mcp/stdio/tests/skill-consistency.test.js` |
| The two skill trees are byte-identical | `service/tests/test_skill_mirror_parity.py` |
| The Python and JS subject quoters agree byte-for-byte | `service/tests/test_subject_quoting_agrees_across_transports.py` |

**The allowlist for the 1000-line gate is empty, and empty is the end state.** Adding your file to
`oversized-allowlist.json` to turn a red test green is the move the gate exists to stop; it is a
reviewer decision, not a fix.

**See [Testing a change](DEVELOPMENT.md#testing-a-change) for the suite commands.** `node --check` only
*parses*: it has passed on a module that referenced an undefined name and threw on its first real
call.

---

## Lessons that cost something to learn

Each is a defect class this codebase has shipped, and each will bite a newcomer in the same place.

**No evidence is not a pass.** A check that could not gather evidence must not report ok. Doctor's
`env-bridge` once reported "2 connected" with zero bridges alive because it counted *registered
rows*; `bridge-current` was green-by-default when no bridge reported a build. Distinguish "some
evidence, partial" from "no evidence" and fail the second.

**A test that cannot fail is not a test.** Prove a fix by mutating the product and requiring the test
to go red. A claim-race test here once passed *without* the fix, because sequential claims never
reach the branch; an assertion containing a literal backspace byte could never match, so a check had
never once run. Both looked correct in review.

**Location pins hide defects.** A test asserting that code *lives* at a path proves a line was
written, not that it behaves. Converting these to behavioural tests has found live defects here.

**Measure the destination of a move.** A relocation once put a 6-line helper in its correct owner
and took that file from 995 to 1006 lines. Every other gate was green, because none measured where
the code landed.

**Docs inherit intention, not outcome.** Prose written beside a change describes the *plan*, and no
suite reads prose except for the names it cites. Counts are absent from this file for that reason:
the run is the authority.
