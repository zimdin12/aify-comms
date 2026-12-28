# Session Model

## Core Rule

Every dashboard-spawned agent must be **backed**.

Backed means the system stores enough state to recover the agent after a process exit, bridge restart, service restart, or machine reboot. It does not mean the official human CLI can always attach to the same conversation.

## Identity vs Session

Agent identity is stable:

- `agent_id`
- role
- name
- standing instructions
- owner/manager
- default channel memberships (future policy field; current channel membership is explicit channel state)
- permissions/budgets

Agent sessions are replaceable runtime instances:

- environment/bridge
- runtime
- workspace
- process ID
- runtime session/thread handle if available
- app-server URL if relevant
- started/ended timestamps
- status
- telemetry

One agent can have many sessions over time. The dashboard should show both:

- **Agent**: the stable comms identity.
- **Session**: the current or historical concrete runtime backing for that identity.

## Spawn Spec

The spawn spec is the durable recipe for recreating an agent session.

Fields:

- `agent_id`
- `environment_id`
- `runtime`
- `workspace`
- `mode`
- `model`
- `profile`
- `system_prompt`
- `standing_instructions`
- `env_vars`
- `cwd`
- `channel_ids`
- `budget_policy`
- `context_policy`
- `idle_timeout`
- `restart_policy`

The spawn spec must be persisted separately from the live process. Without it, dashboard respawn becomes guesswork.

## Persistent Backing Layers

A warm managed session is backed by four layers:

1. **Agent record**
   Stable identity and team membership.

2. **Spawn spec**
   How to recreate the runtime in the right environment and workspace.

3. **Runtime state**
   Native runtime handles when available: Codex thread ID, app-server state, process IDs, resume IDs, or equivalent.

4. **Conversation state**
   Transcript, summaries, memory, artifacts, handoff cursor, last processed message IDs, and budget state.

The bridge should prefer native runtime state when it is reliable, but it must still keep conversation state so the system can recover when native resume is unavailable or unsafe.

Native runtime handles must not be silently discarded. If a Claude session ID is locked or a user wants a fresh backing thread/session, that should be an explicit operator action such as **Reset**. Restart should preserve the stored handle and use the saved spawn spec. It must not erase native memory unless the operator explicitly chooses Reset.

Native runtime handles also must not be silently invented during ordinary recovery. A new Claude session ID, Codex thread ID, OpenCode session ID, or Pi session handle is expected only when:

- the operator creates a new managed identity through spawn
- the operator resumes/starts directly in the native CLI and re-registers that exact live session
- the operator explicitly repairs a known native ID with the agent's **Edit…** → *Native session handle* field
- the operator explicitly chooses **Reset**

Claude names a session before it holds a conversation. Its ID is saved with the first turn; until then the agent keeps the saved one, or none after a **Reset**, which clears the saved ID when its host prepares the new launch.

When a managed session is taken over in CLI, the CLI should re-register with the same `agentId` and its real runtime handle. The backend records that handle on the latest session. Later **Adopt env** and **Restart** should carry that stored handle forward when the runtime is unchanged. If the handle is missing or locked, the system should surface the problem instead of quietly creating a contextless replacement. Editing the native session handle is an operator repair for a known native ID; it updates saved state but must not start a fresh context by itself.

## Capability Flags

Each session should expose capability flags. The dashboard must use these flags instead of assuming every runtime behaves like Codex or Claude.

Suggested flags:

```json
{
  "persistent": true,
  "nativeResume": true,
  "bridgeResume": true,
  "cliAttach": false,
  "interrupt": true,
  "streaming": true,
  "tokenTelemetry": true,
  "costTelemetry": true,
  "contextReset": true
}
```

Meaning:

- `persistent`: session has durable backing and can be recovered in some form.
- `nativeResume`: runtime has a real session/thread handle we can reuse.
- `bridgeResume`: bridge can recreate continuity from stored transcript/memory even without native resume.
- `cliAttach`: a human can open the same session in the official CLI.
- `interrupt`: bridge can stop an active turn without killing the whole session.
- `streaming`: bridge can stream partial output/events.
- `tokenTelemetry`: runtime exposes tokens or bridge can estimate them.
- `costTelemetry`: bridge can estimate cost from token telemetry and pricing config.
- `contextReset`: bridge can start a fresh runtime context while preserving identity/memory.

## Managed Warm

Managed warm is the default dashboard-spawned agent mode.

Behavior:

- The bridge owns the runtime session.
- The agent is reachable through dashboard chat and channels. Runs are the execution/delivery audit records attached to those messages, not a separate normal conversation mode.
- Messages are delivered into the same logical agent context.
- The bridge stores transcript/memory and native handles.
- The dashboard can stop, restart, or respawn the session from the stored spawn spec.

Managed warm can be implemented two ways:

### Native Warm

The runtime supports a durable session/thread.

Runtime model defaults and overrides:

- aify-env fills a new definition's empty model and effort from the host's `agents.defaults` in `~/.aify/config.json`. A supplied field wins. Without a host default the field stays empty, leaving the choice to the harness.
- To see the defaults, run `aify-env agents defaults` on the host. For example, `aify-env agents defaults codex effort=high` sets only the effort for new Codex agents. It does not update existing agents.
- managed Oh My Pi uses its runtime defaults unless model/thinking are supplied through runtime config; blank or `default` model means no explicit `--model` override, and Pi effort maps to OMP `--thinking`
- managed Oh My Pi supports active-run steering by sending OMP's native RPC `steer` command; explicit queueing remains available with `queueIfBusy=true`
- managed Hermes uses the wrapper-backed visible-TUI gateway path; the agent's real Hermes session id is captured and stored (native-session-id model), and an active wrapper PTY attached to the per-agent gateway host is the primary warm backing while it is alive
- Settings offers a command for each nonempty default stored by an older service. Run it on each intended host and check the result before choosing **I moved it, remove it here**. That removes just the saved copy in Comms.
- Bridge-spawned `claude-aify` receives model/effort through managed wrapper env and passes them to Claude as `--model` / `--effort` at wrapper launch; existing running PTYs need restart after a policy change
- Codex uses the managed `CODEX_HOME` plus explicit turn effort values, and only sends thread/turn model values when the global model override is set

Codex target model:

- bridge starts or connects to Codex app-server
- bridge creates a thread
- server stores the thread/session handle
- each message becomes a turn in the same thread
- if the process dies, bridge resumes the thread when possible

### Bridge-Emulated Warm

The bridge owns continuity when a runtime does not expose a durable native session API.

Current/fallback model:

- bridge stores the transcript and summaries
- terminal-capable runtimes start or reuse a bridge-owned PTY when possible, and browser Console can attach to that same backing
- non-terminal fallbacks may invoke a headless command with reconstructed context
- bridge appends the answer to transcript
- context is compacted when needed

Bridge-emulated warmth is still persistent because the bridge can recreate the agent from stored state. It may not be CLI-attachable.

Current implementation note: managed Claude, Codex, Hermes, OpenCode, and Pi prefer native runtime handles or managed PTY backing when available. Ordinary Restart should preserve those handles and surface lock/resume failures instead of silently falling back to a contextless reconstructed prompt. Fresh backing context belongs behind the explicit **Reset** or handoff **Compact** paths.

## Resident Visible

Resident visible is for human-open CLI sessions:

- `codex-aify`
- `claude-aify`
- `hermes-aify`

Use this when the user wants to personally watch and type into the official CLI while dashboard/comms can also reach it. Pi and OpenCode are exceptions: `omp-aify` / `pi-aify` and manual OpenCode registration can record presence and standalone operator sessions, but triggerable delivery is managed because those current resident surfaces do not provide the multi-client injection point that Claude/Codex/Hermes expose.

Resident visible sessions are not the default for dashboard-spawned agents. They are an attach/register mode for visible humans and debugging.

## Run Once

Run once is not the normal persistent agent mode.

Use it for:

- quick checks
- short utility tasks
- smoke tests
- implementation internals

It can be exposed later as an advanced tool, but the normal **Spawn Session** flow (Dashboard **Environments**) should default to managed warm.

## CLI Attach

CLI attach is optional.

A session can be persistent and recoverable without being attachable in the official CLI.

Examples:

- Codex session with a stored thread ID may become attachable if the same Codex installation and thread store can resume it safely.
- Claude managed-warm uses a bridge-owned interactive `claude-aify` PTY backing. It may not show up in the `claude-aify` resume picker, but the same session can be opened by ID with `claude-aify --resume <session-id>` when the backing has recorded a resume ID.
- Resume with `claude-aify --resume <session-id>`: the launcher applies the unattended permission default itself. Use `--safe` / `--no-auto` to turn it off for that launch. `--permanently-skip-permissions` is not a [documented Claude Code CLI option](https://code.claude.com/docs/en/cli-reference).
- Codex managed-warm stores threads in the managed Codex home used by the bridge. To open one in a CLI, use the dashboard-generated resume command so `CODEX_HOME` points at that managed store before `codex resume --include-non-interactive <thread-id>`.
- Hermes managed-warm delivers through the wrapper-backed visible-TUI gateway; open a visible resident terminal with `hermes-aify --aify-agent <agent-id> --resume <session-id>` when a real Hermes session ID is known.
- Pi managed-warm should stay managed for triggerable dashboard delivery. `omp-aify --resume <session-id>` or `pi-aify --resume <session-id>` is a presence/standalone takeover command; do not run it against the same session id while the bridge owns the managed RPC child.

Dashboard rule:

- Show **Open in CLI** only when `cliAttach=true`.
- Show the CLI resume command as a copyable code block when a runtime handle is known but attach is not guaranteed. This is a takeover/resume command, not proof that the dashboard and human CLI can safely write the same session concurrently.
- Prefer wrapper auto-registration with `--aify-agent <agentId>` when opening the native CLI. Manual `comms_register(...)` remains the fallback and is still required for a new ID when the wrapper was launched without an ID.
- Resident/managed ownership is manual. A resident wrapper registration against an existing managed identity records a `manualResidentCandidate` for later use, but does not take over the identity or stop the managed PTY.
- Operators switch ownership from **Sessions -> Actions -> Switch to resident/managed** or the Chat details switch. Active runs block the switch unless the operator explicitly forces it. Stale resident bridges do not silently return to managed; dashboard sends fail visibly until the operator switches to managed or restarts the resident wrapper.
- Offer the *Native session handle* field (the agent's **Edit…**) when a saved native handle may need operator repair. The action updates the saved handle and runtime state; it is not a compact or reset path.
- **Stop wake** / session **Stop** on a resident identity sets `launch_mode=none`; the live resident bridge observes that state and terminates its host CLI/app process where the OS allows it.
- Show **View transcript/logs** for all persistent sessions.
- Dashboard chat and terminal input must not drive the same active turn concurrently.

## Workspace Rule

Workspace is part of the spawn spec and must be native to the environment that owns the session.

Examples:

- Windows bridge: `C:/Users/dev/Project E`
- WSL bridge: `/mnt/c/Users/dev/Project E`
- Linux bridge: `/home/user/projects/echoes`

The service container should not translate paths on behalf of the bridge. The bridge advertises allowed workspace roots and validates requested workspaces locally.

## Recovery Flow

When a warm managed session dies:

1. Server marks session `lost` or `offline`.
2. Dashboard shows recovery options.
3. User or policy requests restart.
4. Spawn request targets the previous environment unless changed.
5. Bridge validates workspace and runtime capability.
6. Bridge tries native resume if `nativeResume=true`.
7. If native resume fails or is unavailable, bridge reports the failure or uses bridge-resume only when the runtime adapter can do so without silently discarding native memory. Fresh backing handles require the explicit dashboard **Reset** action.
8. New session row is created and linked to the same agent identity.

## Continue From Previous Session

The dashboard should support starting a new session from an old session.

This is different from native resume:

- native resume tries to reopen the same runtime session/thread
- continue-from starts a new runtime session using a compacted handoff from the old one

Continue-from is required for:

- context compaction
- switching models
- switching runtimes, for example Claude -> Codex
- switching environments, for example Windows -> WSL
- recovering when native resume is unavailable or undesirable
- moving from a messy long session into a clean new one

## Compaction Packet

A compaction packet is a portable summary generated from the old session and used to seed the new session.

Fields:

- `id`
- `source_agent_id`
- `source_session_id`
- `target_agent_id`
- `target_runtime`
- `target_environment_id`
- `target_workspace`
- `summary`
- `current_goal`
- `completed_work`
- `open_tasks`
- `decisions`
- `constraints`
- `important_files`
- `artifacts`
- `recent_messages`
- `handoff_instructions`
- `risk_notes`
- `created_by`
- `created_at`

The packet should be human-readable and editable before launch. It is not just an internal blob.

## Compaction Flow

1. User clicks **Compact**.
2. User chooses **Handoff** or **Native**. Native types the runtime's own command into the live console, keeps the session and ends here; for a busy Claude Code agent it waits for the turn to end. The steps below are a handoff.
3. Dashboard asks the source session/agent to produce a compaction packet, or generates one from transcript/logs if the source is offline.
4. User chooses target runtime, bridge/environment, workspace, and whether to keep the same agent identity. Managed model/effort comes from global runtime settings.
5. Dashboard shows the generated compaction packet for review/edit.
6. Server creates a new spawn request with `continuation_of_session_id` and `compaction_packet_id`.
7. Target bridge launches a new managed-warm session.
8. New session receives the compaction packet as initial context.
9. New session links back to the old session for audit.

## Cross-Runtime Continuation

Cross-runtime continuation should be supported by design.

Example:

```text
old session:
  runtime: Claude Code
  environment: Windows
  workspace: C:/Users/dev/Project E

new session:
  runtime: Codex
  environment: WSL
  workspace: /mnt/c/Users/dev/Project E
```

The bridge must validate the target workspace in the target environment. The dashboard may help map equivalent roots, but the target bridge is the authority.

Cross-runtime handoff continuation is bridge-resume, not native resume. It relies on the compaction packet, transcript summaries, and artifacts, not on the old runtime's native thread handle.

## Compaction Quality Bar

A good compaction packet should let a new model continue without re-reading the full transcript.

It should include:

- the actual user goal
- current repo/project state
- decisions already made
- files changed or under discussion
- commands/tests already run
- known failures and why they matter
- pending handoffs/messages
- constraints and standing instructions
- what not to redo
- exact next recommended action

It should avoid:

- raw full transcript dumps
- vague progress summaries
- hidden assumptions
- runtime-specific phrasing that another model cannot use

## Agent Identity During Continuation

The user should choose:

- **same agent identity, new session**: default for compaction/context reset
- **new agent identity from old session**: useful when changing role/model/runtime
- **archive old and replace**: useful when a session became noisy or broken

In all cases, the old session remains visible in history.

## Non-Negotiable Invariants

- A dashboard-spawned managed identity must never depend on manual `comms_register`.
- A warm managed identity must always have a stored spawn spec.
- A managed session must have exactly one owning bridge at a time.
- A workspace must be validated by the owning bridge, not guessed by the container.
- CLI attach is capability-driven, not assumed.
- Handoff compaction creates a new session from a compaction packet; it is not the same as native resume or native in-place compact.
