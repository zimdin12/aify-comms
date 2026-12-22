# Install For Hermes

Connects Hermes Agent to an aify-comms service: the `hermes-aify` launcher, the MCP server, the aify
Hermes plugin, turn hooks and skills. The service must already be running (see
[README.md](README.md#quick-start), which also lists the prerequisites).

**With Hermes 1.0.8, an agent starts but can't take messages yet, and it doesn't get the comms tools.** The install
itself works. See [the known issue](KNOWN_ISSUES.md#hermes-108-an-agent-starts-but-cannot-take-messages).

## Prerequisites beyond the README's

- **Hermes Agent**, with `hermes` on PATH. The guided chain looks for Hermes only on PATH; without it,
  the chain skips the Hermes assets as `pending (CLI absent)`, and an interactive run still ends with
  `chain: complete`. `AIFY_HERMES_COMMAND` names an executable elsewhere for `--standalone` and for
  `hermes-aify`.
- **Node.js 22 or newer** where `hermes-aify` runs: the Hermes TUI's gateway client uses the global
  `WebSocket`, which older Node lacks, and fails as `gateway exited`.
- **A Hermes that is not in its default place.** The guided install uses Hermes' own default home, `~/.hermes` or on
  Windows `%LOCALAPPDATA%\hermes`, and the checkout `hermes-agent` in it. For another profile, export `HERMES_HOME`
  as its absolute path in the shell that will run the install. For a checkout elsewhere, export `AIFY_HERMES_AGENT`
  with its absolute path. A running Hermes does not pass its profile on to your shell.

## Install

Stop every Hermes agent on this host first, and relaunch them after the install: Hermes reloads
`mcp_servers` when `config.yaml` changes, so a running agent's MCP connection is swapped mid-session.

```bash
git clone https://github.com/zimdin12/aify-comms.git ~/aify-comms
cd ~/aify-comms
bash install.sh --client hermes http://<service-host>:8800
```

- On Windows from PowerShell or cmd, run `.\install.cmd` with the same arguments: a bare `bash` there is
  WSL's and installs into WSL, not for this host. `install.cmd` finds Git Bash and runs `install.sh` with it.
- With no URL, `install.sh` asks for one when run in a terminal and otherwise uses
  `http://127.0.0.1:8800`.
- It writes the service into `~/.aify/services.json`, which is how aify-env learns the service exists.
- It writes into Hermes' active config home, which on native Windows is often
  `%LOCALAPPDATA%\hermes` rather than `~/.hermes`. `hermes config path` and `hermes mcp list` show
  where. Re-running replaces the `aify-comms` block in `config.yaml` in place.
- It gives Hermes the MCP servers any service in `~/.aify/services.json` opts into every session
  (`"sessionInject": {"mcp": true}`), through `hermes config set`, marked as aify-wrapper's. Hermes has no
  per-session way in, so they reach every Hermes session on the host. A registry Hermes could not be given
  stops the install before `hermes-aify` is written; a same-named server you wrote yourself is refused, never
  replaced; and the step refuses while a Hermes update is pending.
- It decides at install time whether the wrapped `hermes` is a Linux or a native Windows binary and
  bakes the matching path style. Re-run it if you switch which Hermes `hermes-aify` wraps.

**Re-run `install.sh --client hermes` after every Hermes update.** An update deletes the prebuilt
`hermes_cli/web_dist` bundle, the gateway host runs `hermes dashboard --skip-build` and dies without
it, and the installer rebuilds it (`npm install && npm run build` in Hermes' `web/`). Set
`AIFY_HERMES_INSTALL_ROOT` if the installer cannot find the Hermes install root. Run `hermes update`
from an ordinary terminal: from an Administrator one it can relaunch a gateway elevated, where no aify
cleanup can stop it.

The guided chain asks before using an artifact tuple that is not already approved. Review the shown source and
revision before consenting. An unattended run refuses instead of approving for you. That one refusal names every
artifact to approve, with its source and digest, and ends with the command that approves them all and installs.
After reviewing them, run that command, or
`AIFY_INSTALL_APPROVE='<digest> <digest>' bash install.sh --client hermes http://<service-host>:8800` with the same
digests. This approves those exact tuples, and only for that run: the next client and an update ask again. Keep the
API key out of the command.

## Run agents on this host

Managed agents are started by [aify-env](https://github.com/zimdin12/aify-env), a separate repo. The
guided install above installs it if it is missing and stores this host's service key. After a
`--standalone` install, or to choose the aify-env version yourself, clone it and run its `./install.sh`
(it asks for the service key this host is missing; `npm install -g` installs the command and cannot
notice one). It installs copies; only `./install.sh --link` makes the commands run the clone.
Start it in the directory that holds your workspaces:

```bash
cd /path/to/workspaces
aify-env
```

It spawns only into workspaces under that directory, and offers Hermes when the `hermes-aify`
launcher this install wrote is on the PATH it was started with. Starting a second `aify-env` for the
same environment replaces the first, and the one replaced stops its managed agents, so starting it is
the operator's call. Ask a running one with `aify-env doctor`. More in
[docs/BRIDGE_SETUP.md](docs/BRIDGE_SETUP.md).

## Confirm it took effect

```bash
aify-comms doctor          # --json for scripts, --strict to exit non-zero on a failure
```

`service`, `bridge-installed` and `skills-installed` should be green. Then relaunch every agent that
was running before the install, because a running agent keeps the bridge code it loaded.
`bridge-current` names any live bridge still running an older build, and reads `unknown-all` until
bridges started on 0.7.0 or later report one. `aify-comms` only verifies (`doctor`, `--check`, `--version`, `--help`); anything
else exits 2.

## Start a Hermes agent

```bash
hermes-aify --aify-agent <agent-id>                          # resumes the agent's stored session
hermes-aify --aify-agent <agent-id> --resume <session-id>    # a specific session
hermes-aify --shared --aify-agent <agent-id>                 # aify-env owns the terminal
```

- **Pass `--aify-agent` for a registered agent.** The agent registers under that id at startup, and
  the id reaches the turn hooks only through the launch environment; started without it, its status
  stops tracking its turns.
- `--resume <session-id>` without `--aify-agent` recovers the agent from the handle: `aify-<id>` maps
  to `<id>` directly, and any other handle is looked up by that handle on the service, using this
  host's API key; if the lookup finds nothing, the launch goes on without an agent id.
- Starting `hermes-aify --aify-agent <id>` in a terminal replaces that agent's live instance on this
  host, a managed worker included, with its gateway host and delivery loop. An automatic start (a
  message waking the agent, `comms_spawn`) is refused with exit 75 instead. The rules are in
  aify-wrapper's README, "One live instance per agent".
- `--shared` hands the terminal to aify-env; `aify-env attach <agent>` reattaches and `Ctrl+]`
  detaches.
- `hermes-aify` passes `--yolo` by default, so approval prompts are skipped. The gateway host, which
  runs every delivered turn, always has `HERMES_YOLO_MODE=1`, so `--safe` (or `--no-auto`) does not
  restore approvals there; it only removes `--yolo` from the visible TUI client.
- `AIFY_HERMES_DISABLE_PLUGIN=1` launches without the aify Hermes plugin, for comparing against
  upstream Hermes. The plugin is what binds the visible session for delivery, so leave it on otherwise.

Hermes names MCP tools with a server prefix: in a Hermes turn they are `mcp_aify_comms_comms_send`,
`mcp_aify_comms_comms_agent_info` and so on. Agents answer a message with
`comms_send(type="response", inReplyTo="<message id>", to="<sender>")`; final text, stdout and run
summaries are not the reply. The `aify-comms` skill has the rest.

Register a Hermes agent only from inside `hermes-aify`. A record written by hand with
`POST /api/v1/agents` has no live bridge behind it, reads `offline`, and refuses sends until
`hermes-aify` is restarted.

## How messages reach Hermes

Resident and managed agents work the same way. `hermes-aify` starts three processes:

1. A hidden gateway host, `hermes dashboard --port <P> --host 127.0.0.1 --no-open --skip-build`,
   with `HERMES_DASHBOARD_TUI=1` so it serves the `/api/ws` gateway.
2. A delivery loop, `hermes-managed-host.js run <agent>`, which claims the agent's messages and sends
   each to the live session over that gateway: `prompt.submit` while idle, `session.steer` while a
   turn runs. A rejected or racing busy delivery is requeued rather than interrupting the turn.
3. The visible `hermes --tui`, attached to the same gateway and resumed on the agent's native Hermes
   session id, which is the agent's `sessionHandle`.

The launcher starts the gateway host through aify-wrapper's `aify-hermes-gateway`, which asks aify-env for
the agent's port and its current gateway. A hand launch works without aify-env: when none answers, the
gateway starts on a free port the OS gives and aify-env's record and doctor cannot see it until a later launch
with aify-env running. A managed launch needs aify-env. The gateway joins the launcher's lease and carries its pid as `HERMES_PARENT_PID`, so Hermes' own
watchdog ends it with the agent, and aify-env ends an older lifetime's gateway when the next one starts. After
a hard kill of aify-env, `aify-env doctor` `gateway-orphans` names gateways no lifetime records.

The launcher mints the gateway's session token (`HERMES_DASHBOARD_SESSION_TOKEN`) and exports
`AIFY_HERMES_GATEWAY_URL` and `AIFY_HERMES_GATEWAY_TOKEN` before it starts the delivery loop, which reads them
from its own environment. No marker file holds the URL (one did until 0.9.10). The URL carries the token, so do not print the gateway's
environment; the agent's own tool commands inherit it too, so an environment dump in a build log carries it. aify-env records each agent's `{port, pid, lifetime}` in `~/.aify/hermes-gateways/<agent>.json`;
the session-id and loop-ready markers stay in the temp directory.

**When a live Hermes turn has no `mcp_aify_comms_*` tools**, its gateway could not reach the service's
`/mcp/http` when it started (the service was down, or the gateway had no `AIFY_AGENT_ID`): restart `hermes-aify`. **When a send fails with `visible session not found`**, the terminal was started
by an older launcher, with the plugin disabled, or before the TUI attached: re-run the installer,
restart that `hermes-aify`, and register again from inside it. Gateway host logs are in
`~/.local/state/aify-comms/hermes-gateway-host-<port>.log`.

## What the install writes

- The `aify-comms` MCP entry in Hermes' active config file: the service's `/mcp/http`, the agent named by
  `X-Aify-Agent-Id: "${AIFY_AGENT_ID}"`, which Hermes fills in from the gateway's environment and refuses to
  connect without.
- `hermes-aify` and the `aify-comms` verifier in `~/.local/bin`, plus `.cmd` shims on Git Bash as in
  [install.claude.md](install.claude.md#windows). `hermes-aify` exports `AIFY_COMMS_URL` and loads
  `integrations/hermes-aify-plugin`.
- Skills in the Hermes skills tree.
- The bridge runtime, copied to `~/.aify-comms` (`AIFY_HOME` is honoured only with `--standalone`).
  An edit under `mcp/stdio/` reaches agents only after `install.sh` re-runs and the agents relaunch.
- Shell hooks under Hermes' own config root, in `agent-hooks/`: `aify-turn-start.sh` on
  `pre_llm_call`, `aify-turn-end.sh` on `on_session_end`, and `aify-blocked.sh` / `aify-unblocked.sh`
  on `pre_approval_request` / `post_approval_response`, posting through `agent-state-event.mjs`, which
  carries the API key. Hermes runs a shell hook only after its exact command is approved once
  (`hermes hooks list`). The bridge also sets and clears `working` from the gateway's own state,
  which covers a turn that ended without `on_session_end`, such as one ended by an API error.
- No notification hook, with or without `--with-hook`: Hermes drops a `post_tool_call` hook's output, and
  the bridge heartbeats itself. A re-run removes the one an earlier install added.

## OpenAI usage check

At the end of every install, `install.sh` prints a `[usage]` line saying whether an OpenAI token
works. Hermes delegates OpenAI auth to the codex CLI's store, so the token comes from `codex login`.
The service reads the OpenAI quota pool itself from that token (`GET /usage`, cached 120 s). Nothing
collects the Anthropic pool (`mcp/stdio/usage-collector.js` has no caller), so it reads `?` or
`stale`.

## More

[docs/HERMES_INTEGRATION.md](docs/HERMES_INTEGRATION.md) covers the integration in depth. Herdr pane
restore and the aify-wrapper commands work as in [install.claude.md](install.claude.md#herdr). The
`aify-comms-debug` skill, installed above, covers delivery, status and console problems.
