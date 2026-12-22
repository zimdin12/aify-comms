# The target shape, as the operator has specified it

This is not a proposal and not a discussion. It is the operator's stated target, written down because it
had to be repeated several times before anyone recorded it. Anything that disagrees with this document
is the thing that is wrong. Where the system has not reached the target yet, the gap is named under
"What is left".

## Three places, and what lives in each

| where | what it is | owns |
|---|---|---|
| **the container** | aify-comms | its own database, its own config, its own doctor. Reached over HTTP. |
| **the host** (windows / linux / mac) | `aify-env` and the `*-aify` launchers | processes, terminals, launching runtimes, and which agents exist and how each launches (0.8) |
| **`~/.aify`** | the shared config directory | read and written by aify-env and the launchers, on the host: the service registry, and one definition file per agent that only aify-env writes |

The container is a service. The host is where agents actually run. `~/.aify` is how the host-side
pieces agree with each other without a fourth component to coordinate them.

## Installing is TWO paths, not one

They are separate installs for separate roles, and a machine may do either, both, or neither.

| path | what you install | what you get |
|---|---|---|
| **backend / service** | the container | aify-comms: its database, its config, the dashboard, its own doctor. Reached over HTTP. |
| **client / frontend** | `aify-env` + `aify-wrapper` | the host tier and the `*-aify` launchers, configured through `~/.aify`, pointed at a service that may live on another machine |

Nothing in the client path is aify-comms code. That is the test for whether the split is real: a host
that runs agents installs aify-env and the launchers, and carries no copy of the service.

aify-env's installer (`./install.sh` in its repo) asks for a service credential the host is missing,
which a bare `npm install -g` cannot notice: a host installed without one advertises, is refused with
401, and reports healthy throughout. The installers never write to npm's global folder: aify-env's install keeps the
stack's own Node, packages and commands ([format](https://github.com/zimdin12/aify-env/blob/main/docs/STACK-INSTALL-v1.md)).

**The git form, not the bare name.** Neither package is published to npm, so `npm install -g aify-env`
returns a 404. The `github:zimdin12/aify-env` and `github:zimdin12/aify-wrapper` forms are the ones that
resolve. Publishing is the operator's call, since it leaves the machine.

## Commands on PATH

```
aify-env            the host tier; subcommands doctor, tui, attach, run, credential, herdr, agents
claude-aify         launcher
codex-aify          launcher
hermes-aify         launcher
herdr-aify          launcher for Herdr: a persistent Herdr for residents, or `herdr-aify env`
                    for an isolated Herdr with its own aify-env
aify-herdr-pane     the aify side of an ordinary Herdr (mostly invoked by the wrapper and Herdr's hook)
aify-wrapper-check  asks each installed launcher whether it is current
aify-wrapper-install
```

The last four are aify-wrapper's own bins, so they arrive with the client path by construction; the
three `*-aify` launchers are rendered from its templates by the client's installer.
No `aify-comms` command, no `aify-doctor`, no `aify-env-doctor` as a second binary. An unknown
`aify-env` subcommand exits 64 rather than falling through to starting the daemon.

## Where each doctor lives

- **aify-comms' doctor runs inside the container.** It answers about the container: its build, its
  registrations, its reachability, its quota. It is reached from a container terminal or over HTTP.
- **aify-env's doctor is `aify-env doctor`**, plus the TUI. It answers about the host (PTYs,
  processes, the registry) and it **relays** what each registered service said about itself.
- **A launcher only REPORTS its state.** It does not host a doctor. Each launcher carries and exports
  `HARNESS_WRAPPER_VERSION` and `HARNESS_REGISTRY_FINGERPRINT`; `aify-wrapper-check` reads them to
  say whether a launcher is current, and aify-env reads the first to decide whether it may run the
  file at all.

Nothing inspects another component's internals. That rule is argued in
[AIFY_ENV_BOUNDARY.md](AIFY_ENV_BOUNDARY.md); this file only records where the pieces end up.

**Spawning is aify-env's alone.** Its `aify-comms` plugin claims spawn requests and terminal controls
from this service, runs the launcher as a file with structured `argv`, and streams the console back.
There is no second spawner and no fallback. Two spawners on one host is the collision the host tier
exists to end, so a retired aify-comms environment bridge still running somewhere never takes the
claimer role from aify-env. `aify-comms doctor`'s `spawn-delegation` says whether the aify-env serving
this host is answering.

An agent's definition is the host's; a service holds a copy aify-env pushes, and an edit made in a
service to a defined agent is a request the host applies. Live and historical state (sessions,
messages, runs, status) stays in the services.

## What is left

Four gaps between the system and the target.

1. **The client path still installs aify-comms code.** aify-comms' own `install.sh --client <runtime>`
   is today the client installer: it writes the service's entry into `~/.aify/services.json` and copies
   the MCP bridge into `~/.aify-comms`, which every launcher using the default stdio transport runs.
   `--mcp-transport http` (0.9.11) renders launchers whose Claude and hermes sessions take the
   `comms_*` tools from the container's `<endpoint>/mcp/http`, with the agent's id in a header. The
   deprecated `/mcp/sse` was deleted in 0.9.11. `~/.aify-comms` stays load-bearing for the Claude
   channel, the hermes delivery loop and Codex, which keeps its local tool process until
   `docs/CODEX_CATCHUP.md`; `mcp/stdio/tests/transport-parity.test.js` holds the two tool copies equal
   meanwhile.

2. **The verifier is still a host command.** `aify-comms` on PATH is a verifier and nothing else:
   `doctor`, `--check`, `--version`, `--help`; anything else exits 2 naming aify-env. `aify-doctor`
   is the same script under its older name. The target puts aify-comms' doctor inside the container,
   and moving it means giving the container a way to answer host questions it cannot see (the
   installed bridge copy and skills, the aify-env serving the host, running processes), so it is not a rename. Both names stay on
   PATH until that is answered.

3. **Launcher state does not reach the service.** The service accepts `launcherVersion` and
   `launcherRegistryFingerprint` on an environment heartbeat and shows them on the environment row,
   but the only sender was the environment bridge that v0.6.3 deleted, and aify-env does not send
   them. Until it does, the service cannot answer questions about a host's launchers;
   `aify-wrapper-check` on that host can.

4. **aify-comms still runs host work.** The operator, 2026-10-02: aify-comms becomes a pure comms
   service, and each repo's doctor checks only its own responsibilities. The hermes gateway host left
   aify-comms in 0.9.10: aify-env chooses the port, records the gateway, ends an older lifetime's and
   reports orphans, and the launcher starts it from the agent's own environment (where the start runs is
   the operator's open question; docs/superpowers/plans/2026-10-26-0.9.10-hermes-host-to-aify-env.md). The
   hermes resume marker stays. Turn status is aify-env's since the 0.9.8 switch: comms accepts a legacy
   launcher's turn posts and ignores them (`service/routers/agents/turn_boundaries.py`), and the host
   checks (processes, orphans, context window, claude login) left its doctor in 0.9.7. Still in
   aify-comms: the usage and quota readers (`mcp/stdio/usage-collector.js`), and the hook script that
   reports each turn to aify-env (`mcp/stdio/agent-state-event.mjs`, installed from the bridge copy into
   `~/.claude/settings.json`), which belongs with the launchers. Putting a message into a
   runtime session stays aify-comms' delivery. docs/ROADMAP.md has the order.

When the first two are closed, PATH holds `aify-env`, the launchers and aify-wrapper's commands, and nothing
from aify-comms.

## The client path, verified from a clean install

Documented install commands rot in a particular way: they are written on the machine that already has
the thing, and verified by the person who never has to run them. So verify the client path into a
throwaway npm prefix, which never touches the real install:

```
npm install -g --prefix <tmp> github:zimdin12/aify-wrapper
<tmp>/aify-wrapper-check            # one line per installed launcher, then a summary
<tmp>/aify-wrapper-install --help   # usage, no install performed
npm view github:zimdin12/aify-env version
```

On Windows this is also the check that a `.sh` entry behind a generated `.cmd` shim runs at all. Re-run
it whenever either package's packaging changes; it is the only check that does not depend on this
machine's own state.
