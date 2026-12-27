# Development reference

[AGENTS.md](../AGENTS.md) holds the working rules. Read the section here that matches your change. Commands and backticked paths are relative to the repository root unless noted.

## Developing on this repo

What you edited decides how it reaches the running system:

| edited | to make it live |
|---|---|
| `service/`, `mcp/` outside `mcp/stdio/`, `config/` | `bash scripts/stamp.sh && docker compose up -d --build`, then `curl http://localhost:8800/health` |
| `mcp/stdio/` (the bridge) | re-run `install.sh --client <runtime>` (it copies the bridge into `~/.aify-comms`), then relaunch each `*-aify` agent |
| `.claude/skills/` | push, rebuild the service at that commit, re-run `install.sh` (aify-env places skills from the service's stamped revision); or move the installed tree aside and run `--standalone` |
| `install.sh` | re-run it |
| docs | nothing |

- The Dockerfile copies all of `mcp/` into the image, so a new file beside `mcp/sse_server.py` is
  container runtime. `service/tests/test_service_runtime_boundary.py` keeps host-side bridge code out.
- The bridge runs from the native copy under `~/.aify-comms` (override with `AIFY_HOME`, honoured
  only with `--standalone`), not from the checkout: a 9p/WSL bind mount loaded it in about 5 s, past
  hermes' 0.75 s MCP-discovery window. So a bridge edit is live only after `install.sh` **and** a
  relaunch.
- Build with `scripts/stamp.sh` first. An unstamped image reports `0.0.0-dev` and the doctor's
  `service` row reads `unknown-build`.
- Codex threads on Windows need a forward-slash `cwd`, or a later `thread/resume` fails.
- Re-register refreshes all agent state except `description` (see DECISIONS.md).
- Keep `.claude/skills/aify-comms*/` and `.agents/skills/aify-comms*/` byte-identical
  (`test_skill_mirror_parity.py`).
- The container is `aify-comms-service` on the `aify-comms-network` network. `.env` is gitignored and
  holds secrets; never commit it.
- **Run one uvicorn worker.** aify-env owns agent state; Comms mirrors it. See the
  [process-local state inventory](ARCHITECTURE.md#where-state-lives-and-the-constraint-that-follows).

## Versioning

The release version lives in the repo-root `VERSION` file. `bash scripts/bump-version.sh X.Y.Z`
writes it into every file that must agree (`mcp/stdio/version.js`, `mcp/stdio/package.json`,
`mcp/stdio/package-lock.json`, `.claude-plugin/plugin.json`), and `test_version_single_source.py`,
`mcp/stdio/tests/version-consistency.test.js` and (for the lockfile) `test_repository_build_contract.py`
fail on any disagreement or a new hardcoded version.
`scripts/stamp.sh` bakes the version and git sha into `service/_build_stamp.json`, which
`service/config.py` reads.

To cut a release: bump, run all suites, stamp, rebuild, re-run `install.sh` for each client if
`mcp/stdio/` changed, confirm `aify-comms doctor` is green, then tag.

Leave `SERVICE_VERSION` out of `.env`: an environment value overrides the stamp. `config/service.json`
cannot set the six stamp-owned fields (`version`, `build_sha`, `build_short`, `build_branch`,
`built_at`, `build_dirty`); they are observations of a build, and `test_service_json_cannot_override_the_build_stamp.py`
holds that.

## Repo layout (what matters)

| Path | What |
|------|------|
| `service/` | FastAPI service. Routers expose endpoints and coordinate requests; `api_core/` owns shared behaviour and some HTTP helpers. `api_core/` and `reconcilers/` must not import router modules (`test_leaves_do_not_import_the_carrier.py`). Keep new behaviour with its subject. See [architecture](ARCHITECTURE.md#inside-the-service). |
| `service/routers/api_v2.py` | Composition only: the `include_router` calls. There is no compatibility re-export, so a stale import of a moved helper fails loudly. |
| `service/new_dashboard/` | Dashboard Next. Behaviour lives in `*.mjs` modules, each with a `*.test.mjs` that calls it in Node; `app.js` is the render orchestrator. |
| `service/new_dashboard/fixtures/messenger-browser.mjs` | The only test of the real message sanitizer: DOMPurify needs a DOM, so under `node --test` every `richMessageHtml` assertion runs the escape fallback. It runs in a browser by hand; `fixtures/README.md` has the procedure. |
| `mcp/stdio/` | The host-side MCP stdio bridge (`server.js`, `claude-channel.js`, the runtime adapters, `notify-check.js`) and the doctor. |
| `mcp/stdio/*-predicates.js`, `mcp/stdio/*-check.mjs` | Pure, unit-tested logic pulled out of the bridge and the doctor, so it fails a test instead of production. A `*-check.mjs` holds a whole doctor check, call site included, because importing `doctor.js` runs the doctor. Which files make up the doctor is derived (`mcp/stdio/tests/doctor-sources.mjs`, `service/tests/doctor_sources.py`), never listed. |
| `mcp/stdio/service-registry.mjs`, `register-service-cli.mjs` | Writes this service's entry into the shared registry `~/.aify/services.json`, which is how aify-env and the launchers learn the service exists. It owns only its own key and refuses an unreadable or wrong-version registry rather than rewriting it. |
| `mcp/stdio/node_modules/aify-wrapper/wrappers/` | The launcher templates `install.sh` renders. To move the pin, **delete `node_modules/aify-wrapper`**, run `npm install "aify-wrapper@github:zimdin12/aify-wrapper#<sha>"`, then grep the installed templates for the change: npm trusts a tree that matches the lock and will otherwise keep the old code while reporting success. Editing the sha by hand and running a bare `npm install` installs the right code but leaves the lock entry's `version` and `integrity` from the old commit. |
| `mcp/sse_server.py` | The MCP transport inside the container: Streamable HTTP at `/mcp/http` (the SSE it was named for was deleted in 0.9.11). |
| `install.sh` | Client installer: `--client <runtime>` (claude, codex or hermes), `--with-hook`, `--with-api-key`. `--emit-wrappers <dir>` renders a launcher and exits before npm or any config change, and `--prebuild-dry-run` exercises the hermes web_dist branch without npm; both exist so tests can run the real installer on a machine with a live fleet. |
| `scripts/installed-endpoint.sh`, `hook-installed.sh`, `api-key.sh` | Read back what the host already chose (endpoint, hook, key) so an update keeps it. `api-key.sh` reuses an existing key rather than rotating, because a new key 401s every installed bridge. |
| `examples/team-setup/` | An example team definition. |

## Verify a change took effect: `aify-comms doctor`

Every deploy path here can fail silently: a container serving the previous build, a native bridge
copy that is current while every running agent still runs what it loaded at boot, an agent registered
without `AIFY_AGENT_ID`. Report success from the doctor, not from the absence of an error.

```bash
aify-comms doctor            # human-readable report
aify-comms doctor --json     # {ok, passed, failed, skipped, repo, service_url, checks:[{id, ok, code, detail, fix?, skipped?}]}
aify-comms doctor --strict   # exit 1 if any check failed
```

`aify-comms` is a verifier and starts nothing: `doctor`, `--check`, `--version` and `--help`, and
anything else exits 2 and names aify-env. `aify-doctor` is the same script under its older name. A
check that could not run reports `skipped` (`ok: false, skipped: true` in `--json`, counted apart, and
not a `--strict` failure); one that ran and found no evidence reports an `unknown-*` code, which fails.
Neither reads ok.

| check | catches |
|---|---|
| `service` | the container serves a build other than repo HEAD; a healthy `/health` does not say which code |
| `bridge-installed` | installed copies of tracked `mcp/stdio/` runtime files missing or different from the checkout's working-tree bytes, even with an unchanged marker. It ignores untracked data, `node_modules` and bridge tests; the version marker is checked separately. |
| `bridge-running` | a running bridge started before the last install, so it runs old code; names the agents to relaunch. Linux only (reads `/proc`) |
| `agent-identity` | a registered agent whose process has no `AIFY_AGENT_ID`, so its status cannot be proven. Linux only |
| `bridge-current` | a live bridge (`GET /bridges`) whose self-reported `bridgeBuild` is behind; `unknown-all` when no live bridge reports one |
| `skills-installed` | a skill whose installed copy differs from the checkout |
| `spawn-delegation` | the aify-env serving this host is not answering, so spawns fail with no cause attached |
| `tier-version` | the aify-env serving this host is older than `MINIMUM_AIFY_ENV_VERSION` (`tier-version-check.mjs`) |
| `definitions-fresh` | a host whose agent definitions still govern here has not pushed them for 10 minutes; prints the service's `definitions.notice` (`definitions-fresh-check.mjs`) |
| `spawn-queue` | a spawn request a host claimed and never started, aged against the service's `SPAWN_ORPHAN_GRACE_SECONDS`; reports, never acts |
| `session-handles` | one native session handle claimed by more than one agent; reports, never refuses |
| `api-exposure` | an unauthenticated fleet listing that also returns live gateway tokens |
| `external-keys` | `EXTERNAL_KEYS` that restrict nothing: no `API_KEY` is set, or the entry is malformed |
| `refusals` | never red over a count: what the service turned away since it started, per path and reason, 0 included (`refusals-check.mjs`) |
| `client-api-key` | this host cannot authenticate against the service it points at, probed with the key it actually resolves |
| `agent-state-publishers` | no aify-env publisher reports fresh, or one says it cannot read its own state; every status word is built from these (`agent-state-publishers-check.mjs`) |
| `env-bridge` | no environment can claim a spawn now (it asks what `/spawn` asks: a fresh `metadata.bridgeLastSeen`), so dashboard-managed spawns cannot run |
| `usage-openai` | the ChatGPT quota token works, proven by calling the API |

`bridge-running` and `agent-identity` skip on Windows. Wrapper and runtime checks belong to
`aify-wrapper-check`, and terminal capability to `aify-env doctor` (docs/AIFY_ENV_BOUNDARY.md).
The host checks are in `aify-env doctor` since 0.9.7: `env-processes`, `managed-orphans`,
`context-window`, `claude-login`, and `env-code-currency` as its `code-current`; `gateway-orphans` since
0.9.10, with the hermes gateway records.

## Testing a change

No suite stays inside its own tree: bridge tests read `install.sh` and the service, python tests read
`mcp/stdio`, dashboard tests read both. A targeted run therefore includes the tests that read what you
changed, not only its own test file. `node --check` only parses. The counts below are a snapshot; the
run is the authority, and a very different number means a wrong invocation before it means anything
else.

```bash
python -m pytest service/tests scripts/tests -q -n 8 --dist loadfile # 5268 passed, 34 skipped
cd mcp/stdio && node tests/run-all.mjs                 # 367 suites
cd service/new_dashboard && node --test *.test.mjs     # 2006 tests
cd ~/projects/aify-wrapper && npm test                 # 2205 tests, 18 skipped
cd ~/projects/aify-env && npm test                     # 4908 tests, 9 skipped
```

- **Pi:** Tests for this deprecated runtime are off by default. Set `AIFY_TEST_DEPRECATED=pi` to run them.
- **Python:** `-n 8 --dist loadfile` is the invocation (about 3 minutes; serial is over 20).
  `loadfile` keeps a file's tests on one worker, so class state and the process-global status cache
  behave as they do serially. It needs fastapi 0.138 or newer in that interpreter; match the
  container. Across workers, a `subTest` label must be serialisable, and two files touching one
  external resource (`~/.claude.json`, the service registry, a fixed port) need pinning, not a retry.
- **Socket exhaustion:** on Windows every event loop opens a loopback TCP socketpair.
  `service/tests/conftest.py` closes them abortively (SO_LINGER 0). If a run fails a moving set of
  tests with `WinError 10055`, that fix has regressed: read every failure, run the named files alone,
  and compare against a stashed tree before calling anything flaky.
- **Bridge:** `run-all.mjs` runs every `.test.js` in `tests/`, `tests/adapters` and
  `tests/controllers` and judges each FILE by exit status, so its figure is a file count. It names
  skipped files under "skipped, so NOT verified here" and never counts them as passed.
- **Temporary folders:** a pytest run (`conftest.py` at the root) and `run-all.mjs` each give their run one folder in the
  system's temporary folder and remove it at the end. A run that cannot remove it fails and names what is left. For one
  bridge file use `node tests/run-all.mjs tests/x.test.js`: started directly, it can leave its folders behind.
- **aify-wrapper and aify-env:** use `npm test`, not a bare `node --test`. It runs under one temp root
  and carries the test timeout.
- **The runners drop the starting terminal's Herdr and agent session** (`HERDR_*`, `AIFY_HERDR_*`,
  `AIFY_AGENT_ID`, the lease). A single file run directly from an agent pane keeps them: it can reach
  the live Herdr, speak as you, and fail where the suite passes (`agent-lease.test.js` does). Unset
  them (`env -u ...`) when you run one file alone.
- **Cross-repo tests** read the sibling checkouts (`AIFY_ENV_REPO` / `AIFY_WRAPPER_REPO`, else beside
  this checkout, else `~/projects`; `mcp/stdio/tests/_sibling-checkout.mjs`). They read source and
  never start a daemon. An aify-env edit can redden this repo's suites (for example
  `the-credential-ref-we-write-is-one-aify-env-resolves.test.js` and
  `test_the_env_plugin_addresses_routes_this_service_serves.py`), so run both sides after a change to
  the seam.
- When a cross-check fails, measure the value independently rather than copying the number out of
  the failure message.

### The 1000-line gate

No product source file (`.py`, `.js`, `.mjs`, repo-wide, tests and fixtures excluded) may reach 1000
lines: `service/tests/test_no_new_oversized_source_file.py`, with its policy in
`oversized-allowlist.json`. The allowlist is empty. Adding a file to it is a reviewer's decision, never
a fix. `install.sh` and `service/new_dashboard/styles.css` are held at measured ceilings by
`mcp/stdio/tests/no-unwatched-oversized-file.test.js`, so any addition there is paid for elsewhere.

Ask the tree what is closest to the limit:

```bash
git ls-files '*.py' '*.js' '*.mjs' | grep -vE '(^|/)(tests|fixtures|node_modules)/|\.test\.m?js$' \
  | xargs wc -l | sort -rn | sed -n '2,11p'
```

When a file is near the limit, take out a subject somebody else also needs, not the longest block.
When you move code, measure the destination's line count too: a move once pushed `service/db.py` over
the limit while every other check stayed green.

## Writing a skill

The `SKILL.md` files load into every agent's context every session, so a byte there is paid by every
agent on every turn.

- **Size is a ratchet.** After editing a skill or the root `AGENTS.md` or `CLAUDE.md`, run
  `node --test mcp/stdio/tests/skill-size-ratchet.test.js` from the repo root. For root files the test
  normalizes line endings before comparing lengths against `ROOT_CONTEXT_CEILINGS`. If a file shrinks,
  lower its ceiling in the same commit. For growth, cut elsewhere in the file or justify the increase
  in the commit. Always-loaded files have a hard limit of 16,000 characters (`ALWAYS_LOADED_LIMIT`).
- **Steps in the skill, reference behind a pointer.** Inline what every run needs; put what only
  some branches reach in `references/`, and word the pointer so it says what the reader will find
  there.
- **Instruct positively.** A prohibition makes the banned behaviour more available. Keep a ban only
  for a hard guardrail you cannot phrase positively, such as "never start aify-env to find out whether
  one is running", and pair it with what to do instead ("ask `aify-env doctor`").
- **A rule carries its measurement**, like "1,248 self-wakes at a 27 s median". A rule with a number
  survives the next pruning; one with only rhetoric does not.
- **A sentence earns its place by changing a decision.** If it would not change what the agent does,
  delete it.
- **Both mirrors, byte-identical**, gated by `test_skill_mirror_parity.py`.

Prior art: [mattpocock/skills](https://github.com/mattpocock/skills) `writing-for-agents` and
[pstack-claude](https://github.com/michael-denyer/pstack-claude) `principle-minimize-reader-load`.

## Runtime symmetry

Adding or changing a harness follows two principles. Full rationale + per-runtime detail:
[docs/superpowers/specs/2026-05-30-runtime-symmetry-and-session-governance-design.md](superpowers/specs/2026-05-30-runtime-symmetry-and-session-governance-design.md).

- **P1 — Symmetry is the default.** Every harness realizes the SAME triad and behavior
  falls out. Code paths branch on **capabilities**, never on `if runtime == "x"`. Adding a
  harness = implement the triad. The registry-driven symmetry-guard test
  (`mcp/stdio/tests/adapter-contract-symmetry.test.js`) iterates every registered adapter and
  fails loudly if one omits a contract method.
- **P2 — Asymmetries are explicit and justified.** Where a runtime genuinely cannot be
  symmetric, express it as a capability flag **and** carry a `// ASYMMETRY(<runtime>): <why>`
  comment at the deviation. No silent special-casing.

### The triad

| Layer | File | Responsibility (symmetric across runtimes) |
|------|------|--------------------------------------------|
| **Adapter** (bridge) | `mcp/stdio/adapters/<rt>.js` | Capability flags (`supportsManaged/Resident/Interrupt/Steering`), `discoverSessionId()`, `sessionIdSource ∈ {pinned, captured, resume}`, `resumeCommand(sessionId)`, diagnostic env. |
| **Controller / delivery** (bridge) | `mcp/stdio/controllers/<rt>-*.js` (+ a `*-channel.js` sidecar for channel runtimes) | Deliver a dispatched run to the agent and surface the reply. Two shapes: **sidecar-channel** (claude, hermes) and **controller** (codex). |
| **Runtime class** (service) | `service/runtimes/<rt>.py` | Server-side execution-mode resolution, status/deliverability inputs, channel-enabled flag, resume-command metadata for the dashboard. |

### Realization matrix (symmetry + documented asymmetries)

| Concern | claude | hermes | codex |
|--------|--------|--------|-------|
| Session id source | `captured` (SessionStart hook) | `captured` (native session id via active-session file, stored as the handle) | `resume` |
| Delivery shape | sidecar-channel | gateway-host (WS tui_gateway) | controller |
| Reply author | agent self (`comms_send` + `inReplyTo`) | agent self (`comms_send`) | agent self |
| Owns its own process | process per agent | `ASYMMETRY(hermes)`: hidden `hermes dashboard` gateway host (embedded chat via `HERMES_DASHBOARD_TUI=1`, `HERMES_YOLO_MODE=1` so gateway-hosted turns never prompt) + a visible `hermes --tui` PTY resuming the agent's real native session, rendered in the dashboard console | process per agent |
| Wake mechanism | in-process MCP server-push | `ASYMMETRY(hermes)`: `hermes-managed-host.js` finds the real session in `session.active_list`, uses WS `prompt.submit` when idle and native `session.steer` for ordinary busy sends; explicit queue and a 4009 submit race wait for turn-end | controller inject |
| Advertised mid-turn steering | yes | yes — ordinary busy sends use native `session.steer`; explicit queue waits for turn-end | yes |
| Can be force-pinned | `ASYMMETRY(claude)`: mints its own id → `captured` not `pinned`; we capture+resume+guard | no — `captured` like claude: hermes uses its own native session id | partial (resume id) |

Pi (deprecated) follows the codex column. Shrink the asymmetry column over time.

### Session lifecycle verbs

| Verb | Meaning |
|------|---------|
| Spawn | Create a fresh managed backing (no resume). |
| Stop | Halt the running backing; keep spec/handle/identity. Reversible via Restart. |
| Restart | Re-spawn and RESUME native context (`resume_policy=native_first`; carries `session_handle`). |
| Reset (fresh context) | Re-spawn discarding native handle/state (`resume_policy=fresh_context`; the route action is `recreate`). |
| Resume wake | Re-enable wake/dispatch for a stopped RESIDENT agent — `POST /agents/{id}/control` action=`resume` (no spawn). |
| CLI takeover (API only, no dashboard button) | `cli_takeover` hands an UNDEFINED agent's session to the terminal: its `*-aify` launcher then registers and drives it. Restart is refused for an agent no host defines, so there is no return to managed without a definition. A defined agent's takeover is refused (409): flip its definition to resident in aify-env. |
| Switch managed/resident | Ownership flip (see below). |
| Edit… → Native session handle | Operator repair of the native resume target. |
| Interrupt / Steer | Run-level control. |
| Remove | Tombstone the identity. |
| Forget environment | Hide an offline environment; identities, chats and records remain. |

`POST /sessions/{id}/control` accepts exactly `restart`, `recreate`, `stop` and `cli_takeover`.

### resident↔managed switch + session display status

- **Full-duplex (both modes):** claude-code, codex, hermes. **Managed-only** (resident =
  presence/debug metadata, not live-wakeable): pi, opencode. `managed→resident` is
  **rejected** for them (`switch_agent_session_mode` guards on the adapter's
  `supports_resident`; the dashboard hides their "Switch to resident" button).
- **`resident→managed` carries the native `session_handle`** into the coldstart spawn, so the
  managed worker resumes the same codex thread / hermes session / claude transcript instead
  of starting fresh. Per-agent chat always carries over (keyed per agent). Binding a handle
  another live agent already owns warns.
- **Session display status is DERIVED from live truth** (`_compute_session_display_status`),
  exactly like the agent dot: managed keys on the live `terminal_sessions` row, resident on a
  fresh non-superseded bridge. The stored `agent_sessions.status`/`terminal_status` is a cache,
  never the display source. One canonical `LIVE_SESSION_STATUSES`, one `_agent_liveness`
  predicate.

### Agent status

The operator-facing status vocabulary, with what each state means and the normal action, is the
table in [.claude/skills/aify-comms/references/operations.md](../.claude/skills/aify-comms/references/operations.md)
("Status Meanings"); `VALID_STATUSES` in `service/status_vocabulary.py` is the code's list. Status is
proof-based and never time-decayed.

Since the 0.9.8 switch, aify-env owns agent state and turn busy. Comms mirrors the host publications
and serves an operational view with its own dispatch facts. It checks report freshness, not turn
age. `_LIVE_STATE_CACHE` caches the served view. See the
[single-worker constraint](ARCHITECTURE.md#where-state-lives-and-the-constraint-that-follows).
How the word is decided, and what to check when it is wrong:
`.claude/skills/aify-comms-debug/references/status-model.md`.

A resident bridge POSTs `/agents/{id}/resident-lost` on clean exit, so it drops to `stopped`
without waiting out the resident lease (a crash is caught when the lease goes silent → `offline`).
A **managed** agent hitting that same endpoint returns to `available` (cold-startable), not
`stopped`.

### Adding a new harness

Implement the triad (adapter + controller/delivery + runtime class), advertise honest
capability flags, mark any deviation with `// ASYMMETRY(<rt>): <why>`, and make
`adapter-contract-symmetry.test.js` pass — fix the adapter, not the test.
