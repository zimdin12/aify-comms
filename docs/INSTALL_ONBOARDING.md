# Agent-led installation and updates

An agent can follow this guide across repositories, ask for the missing choices, install the selected
components and verify the result. Each repository installs its own product. aify-comms points to
[aify-env's guide](https://github.com/zimdin12/aify-env); that guide points to
[herdr's own installer](https://github.com/herdrdev/herdr#install) for optional panes. A plain Comms
install hands off to Env's guided chain. The standalone Comms path installs the selected client
only. This follows the
[repo-owner contract](superpowers/plans/2026-09-07-herdr-as-the-pane-surface.md#installing-it-every-repo-installs-its-own-and-points-at-the-next).

## Optional Herdr scope

The available `aify-env herdr` adapter attaches to existing workers only. It does not launch an env-first Herdr workspace, populate native available-agent rows, automatically synchronize worker workspaces, or restore aify launches after reboot. Full integration is on hold while plugin-style and other extension options are evaluated; installing the adapter does not complete it. Read [aify-env's current Herdr contract](https://github.com/zimdin12/aify-env/blob/main/docs/HERDR.md) before offering this option.

## Start with the selected repository's instructions

An older installed skill is not the update authority. For an existing installation, including
v0.5.6, read this guide from the selected current checkout before running its installer. A release
tag and the default branch can contain different fixes even when a package VERSION is unchanged.
Report the chosen commit as well as the version. A successful client reinstall does not update the
service container, environment daemon or already-running workers.

A user who wants the current default-branch fixes can give their agent this prompt:

> Read the current main branch's docs/INSTALL_ONBOARDING.md. Inspect this installation, then install
> or update the components this host needs from current main. Preserve my configuration and data.
> Ask about missing choices and optional Herdr or LAN HTTPS. Report installed and running revisions
> separately, and ask before any action that interrupts the service or running agents.

This is an agent-guided workflow, not an all-in-one unattended installer. The agent must follow the
owning repositories and verify each selected component. The legacy-upgrade fixture in
`scripts/tests/test_legacy_upgrade.py` checks the standalone client upgrade from old installer-produced
configuration. It substitutes runtime CLIs and package/network operations. It does not exercise the
full guided chain or qualify a real host.

## A new PC: the order for all four repositories

This is for one PC that runs the service, the agents and the dashboard. Without aify-dashboard, leave out
steps 2 and 5. On a PC that only runs agents, leave out step 3 and use the service host's address in step 4.
All commands are for bash. On Windows that is a Git Bash window, not PowerShell, cmd or WSL.

1. **Install the prerequisites:** git, Docker with Compose v2, Node.js 22 (from 22.20), 24 (from 24.11) or 26
   (from 26.13), and the coding agents you use (`claude`, `codex`, `hermes`), each started once and logged in.
   On Windows that means Git for Windows and Docker Desktop. Start Docker Desktop, then open a new Git Bash: an old
   window doesn't find the new programs.
   On Linux also `python3`, `make` and a C++ compiler: `sudo apt install python3 build-essential`, or
   `sudo dnf install python3 make gcc-c++`. The commands go into `~/.local/bin`. Where a login puts that folder on
   PATH only when it exists, as on Ubuntu, create it now and log in again.
2. **Log in to GitHub.** aify-dashboard is private. Install the GitHub
   CLI, run `gh auth login`, and let it set up Git. Go on when this prints a commit:

   ```bash
   git ls-remote https://github.com/zimdin12/aify-dashboard.git HEAD
   ```
3. **Start the aify-comms service.**

   ```bash
   git clone https://github.com/zimdin12/aify-comms && cd aify-comms
   ./setup.sh
   bash scripts/stamp.sh && docker compose up -d --build
   curl http://localhost:8800/health    # "status":"healthy"
   ```

   `setup.sh` also creates `~/.claude`, `~/.codex` and `~/.hermes` where they are missing. Docker would create them
   as root, and step 4 would end with `EACCES`. If that has happened, run `sudo chown "$USER":` on those folders.
4. **Connect each coding agent,** from the same folder, once per client:

   ```bash
   bash install.sh --client claude http://localhost:8800    # then codex, hermes
   ```

   This also installs aify-env and aify-wrapper. It asks before it uses an artifact that is not approved yet. When it
   stops, do what its last lines say and run it again. Exit code 79 means that only the printed PATH step is left: do
   it, and go on in a new window. Read the client's own guide first: [Claude](../install.claude.md),
   [Codex](../install.codex.md), [Hermes](../install.hermes.md). **Use Claude and Codex for now:** a Hermes 1.0.8 agent
   [can't take messages yet](../KNOWN_ISSUES.md#hermes-108-an-agent-starts-but-cannot-take-messages).
5. **Install aify-dashboard** beside aify-comms. It needs aify-env installed, not running, and gives its tools to the
   clients from step 4.

   ```bash
   cd .. && git clone https://github.com/zimdin12/aify-dashboard && cd aify-dashboard
   npm run bootstrap -- --dry-run    # prints the steps, runs nothing
   npm run bootstrap
   ```

   When a step stops, fix what it prints and run the last command again. Its
   [install guide](https://github.com/zimdin12/aify-dashboard/blob/main/docs/INSTALL.md) explains exit code 79 and a
   change that waits for a running Hermes.
6. **Start aify-env** in a new window, in the folder that contains all your workspaces, and leave it running:

   ```bash
   cd ~/projects && aify-env    # Windows, drive D: cd /d/work
   ```
7. **Check it** in a second window. `aify-comms doctor` and `aify-env doctor` name what is missing. Then open
   `http://localhost:8801` and create the first agent under **Environments**, **Spawn Session**. aify-dashboard
   is at `http://localhost:9700`; it asks for the `API_KEY` in its `.env`.

## Upgrading a host from before 0.6

A host installed before the three-repo split (v0.5.x) upgrades through the guided chain. This is an
upgrade, not a fresh-install check. See the [older rehearsal](evidence/2026-10-28-upgrade-rehearsal/README.md)
for its exact versions and gaps.

1. **Inventory the host before changing it.** In the shell that will run the installer, follow
   [Discover and choose](#discover-and-choose). Record which commands resolve first, the npm global
   prefix, the selected runtime profiles, endpoint, hooks, and the old bridge and launchers. On WSL,
   read the Linux paths, not the Windows copies. Preserve an existing Herdr installation unless an
   update is selected. Find a legacy bridge with `pgrep -af -- "[-]-environment-bridge"`; its presence
   can make Comms' `env-bridge` doctor row pass before Env is running. Check `spawn-delegation` as well.
2. **Back up and agree on the cutover.** Keep the current config, launcher paths and service revision.
   For a service upgrade, take a SQLite backup and open a restored copy with the old version before
   proceeding; copying only a live `aify.db` can miss its write-ahead log (WAL). Use the same Comms
   commit for the selected service build and client checkout. Resolve any foreign or linked npm
   installation at its source, using the named refusal rather than overwriting it. Have the operator
   stop the old agents and legacy environment bridge before the cutover; verify the old bridge no
   longer runs. Starting the new Env and relaunching agents are separate decisions.
3. **Verify the upgraded service before installing any client.** After the backup and approved
   interruption, on the service host run `bash scripts/stamp.sh && docker compose up -d --build`
   from the selected Comms checkout. If the selected build is already running, skip the rebuild.
   From the client shell, check that `<endpoint>/health` is healthy and its `build` matches the
   selected commit. Check that `<endpoint>/.well-known/aify-service` returns a spec declaring
   `comms-bridge` and `comms-skills`. A pre-split service cannot supply that spec. Stop before the
   client pass if either check fails; have the service owner complete the upgrade first.
4. **Move the legacy skill trees aside.** For each selected client, confirm its actual skill root and
   identify the old Comms trees using [the migration names below](#migrating-skills-copied-by-an-older-installer).
   The operator moves those trees intact to a backup outside every skill search root. Preserve
   unrelated skills and Env-managed trees. If Env reports another conflict, stop and resolve the
   named path before retrying; do not delete trees or edit receipts.
5. **Run one guided pass per selected client.** Use `bash install.sh --client <runtime> <endpoint>`
   from the selected Comms checkout, once for each of Claude, Codex and Hermes that is selected. A
   guided Codex pass needs a Codex whose `codex debug prompt-input` prints a skill-roots table, 0.160
   or later. It refreshes an existing Codex notification hook; only adding a new one needs
   `--standalone --with-hook`, which never replaces an existing skill tree. For Hermes, export the
   [profile and checkout settings](../install.hermes.md#prerequisites-beyond-the-readmes)
   in that same shell before running the installer. Address Comms by IP, `localhost`, or
   `host.docker.internal`. Other hostnames need `TRUSTED_HOSTS`; Docker Engine clients may also need
   a `host-gateway` mapping.

   Use a real terminal to review each artifact approval and the separate [Claude channel policy
   step](../install.claude.md#channel-policy-on-linux-and-wsl). Without a terminal, unapproved
   artifacts stop the run. Its one refusal names them all and ends with the command that approves them
   and installs. `AIFY_INSTALL_APPROVE='<digest> <digest>'` does the same for the reviewed digests,
   separated by spaces. It covers only those artifacts, not the policy step. An approval holds for
   one run: the next client and an update ask again. If the policy file is
   absent on Linux or WSL, a run as root writes it. For any other user the refusal also prints the
   policy-only command for the operator to review and run before retrying as the original user.
6. **Start Env and import the managed definitions before relaunching agents.** After checking the
   installed launchers and skills, have the operator start the selected Env from the intended
   workspace root. On Linux and WSL use `herdr-aify env` from a real terminal if panes were selected;
   `aify-env herdr` is Windows-only. Run without a terminal, `herdr-aify env` leaves a herdr server and an
   aify-env running; `herdr-aify env --stop` cleans up. The herdr server fetches herdr.dev/agent-detection
   at runtime, which a work network may block.

   Run `aify-env agents import` without flags first. Compare the proposed definitions with the
   managed agents this host should own. After the operator approves the plan, run
   `aify-env agents import --write` and check that those definitions are published to Comms.
   Comms cannot start managed agents with no owning definition. Finish any runtime's first-run
   setup before asking the operator to relaunch its agents.
7. **Verify what is running.** Run both doctors, read back the running revisions, and confirm the
   old bridge is still absent. Keep unrelated MCP configuration in place. A healthy upgrade does
   not prove a fresh install.

For Claude, the installer removes the old `aify-comms` tool entry and the launcher adds Streamable
HTTP per launch. Hermes uses Streamable HTTP for the tools as well. Codex still uses the local stdio
bridge for tools and delivery. Keep Codex on stdio for the upgrade; the installer removes and
recreates its entry. [Codex catch-up](CODEX_CATCHUP.md)
tracks the separate transport migration.

aify-env and herdr after that upgrade were rehearsed separately on Linux ([aify-env evidence 786f957](https://github.com/zimdin12/aify-env/tree/786f957/docs/evidence/2026-10-28-work-pc-rehearsal)):
with aify-env started, the comms doctor reads 14 passed and 3 skipped. Not covered: WSL itself, a
logged-in agent doing work, and hermes on Linux.

## Discover and choose

1. Inspect this host's OS, architecture and shell. Distinguish native Windows from WSL; they have
   different processes, PATH and configuration. On Git Bash, use shell paths for shell tools and
   `C:/...` paths for native Node/Python/PowerShell when MSYS argument conversion is disabled.
   Convert a native path with `cygpath -u` before inserting it into Bash's colon-delimited PATH.
   Check `node --version` there. The separate aify-dashboard package requires Node 22.20 or later.

   The guided install brings the stack's own copy of Node, its packages and its commands in `~/.local/bin`, so a Node
   version switch does not take them away. It never writes to npm's global folder. What it installed is in
   `stack.json`, in `%LOCALAPPDATA%\aify` on Windows or `${XDG_DATA_HOME:-$HOME/.local/share}/aify` elsewhere. Put
   `~/.local/bin` on PATH before installing.
   - **First install, or an aify-env that is too old or has files missing:** the installer brings the aify-env it is
     pinned to through a temporary folder and runs that. The first time this needs `node` and `npm` on PATH, with Node
     24.11 or later within 24 (22.20 within 22 and 26.13 within 26 work too). Later the stack's own Node and npm do it.
   - **Some `node` must always be on PATH** to start this installer, also later: it reads `stack.json` with it. Which
     version that is does not matter to the stack.
   - **A linked checkout** of aify-env is never replaced. The installer stops and names the checkout to update.
   - **An older aify-env in npm's global folder** stays where it is. When PATH still finds it first, the install ends
     with exit code 79 and names the `npm uninstall -g` step.
   - **Exit code 79** means that everything is installed and connected, and only the printed PATH step is left: do not
     start over. On a new Linux account a new terminal is often enough.
   - `--take-over-commands` lets the install move a command file it did not write to a backup folder.
   - A `stack.json` that cannot be used is refused. aify-env's own `./install.sh` repairs it.
2. Run `bash scripts/install-state.sh --json` from the comms checkout. It reads endpoint, hooks,
   credential presence and app locations, and makes bounded service health queries. It never
   installs anything or starts a daemon. It may call `hermes config path` through the existing
   installer resolver. `HERMES_HOME` selects the intended profile; resolve uncertainty before writes.
3. Use `bash scripts/components.sh` for the required-component inventory, then each installed
   product's doctor for version and identity. Read launcher markers and installed package metadata,
   not just the checkout's VERSION. Do not run launchers to identify them. Missing commands and
   unreadable metadata are incomplete evidence, not permission to overwrite a working installation.
4. Report a row per relevant component: role, installed path/version, running version/build identity,
   intended version, installed/missing/outdated/unknown verdict, and proposed action. Docker errors,
   authentication failures and unresolved hook roots stay unknown. `apiKey=none` is a successful
   local resolution with no key, not evidence that a remote service accepts unauthenticated traffic.
5. Infer existing roles/clients/endpoint from the report; ask only unresolved intent, missing clients,
   endpoint and credential gaps. Also ask whether to install/update optional herdr or skip it. If no
   app was found, ask about a portable/custom install before choosing a new location. Skipping herdr
   does not block comms, managed agents, or `aify-env attach`.
6. For LAN/browser access, ask whether to enable optional HTTPS and obtain the exact URL and client
   devices. Follow [HTTPS setup and limits](HTTPS.md). Certificate trust is per device; successful
   validation on the server's own Windows account does not establish trust on a phone or another PC.
   Preserve TLS verification and the chosen hostname. Treat CA imports and proxy changes as explicit
   selections, not prerequisites for a local agent-only installation.

If the operator asked for verify-only, stop after the report. If they asked for plan-only, add the
selected versions and exact commands with restart impact, but execute no changes. These are workflow
modes, not flags on comms `install.sh`. Its `--emit-wrappers` writes files and is not a plan mode.

## Apply selected components

Before updates, inspect each checkout's origin, branch and dirty state. Choose an explicit target
release/commit with the operator, record the old SHA, then update the selected checkout without
resetting local work. Compare against that saved SHA, not an assumed `HEAD@{1}`. A failed upstream
lookup means the latest version is unknown. Do not invent an update verdict.

- **Service host:** preserve `.env` and service configuration; run `./setup.sh` only on first setup.
  Before a database-bearing update, create and verify a backup with SQLite's online backup API or
  the documented stopped-service procedure. Copying only a live `.db` file can omit WAL contents.
  Keep the backup outside the active data volume and retain the previous source/image identity.
  For a selected service update, `bash scripts/stamp.sh` then `docker compose up -d --build` after
  separate approval for the service interruption. Service runtime includes `service/`, `mcp/` outside
  `mcp/stdio/`, and `config/`. A healthy container alone is no reason to skip an outdated build.
- **Host with a guided install:** [update it with aify-env's installer](#updating-a-guided-install),
  after the service runs the new commit. The Comms installer alone leaves aify-env and aify-wrapper at
  their old versions, and still ends with `chain: complete`.
- **Client host:** use `bash install.sh --client <claude|codex|hermes> <endpoint>` to enter the
  guided chain for each selected missing client. Use `--standalone` only for a deliberate
  Comms client-only install. An existing Claude or Codex notification hook is refreshed; adding a new
  one requires `--standalone --with-hook`. Hermes gets no hook, because it drops `post_tool_call`
  output: the installer removes the one an earlier install added. Read the relevant
  `install.<client>.md` for runtime-specific requirements.
  The guided chain requires aify-env's skills handoff v1 and a service build that advertises
  `comms-skills`. Env places the approved package's skills before the Comms assets step. The
  installer refuses an older handoff before it resolves the service key. Standalone creates
  missing skill directories and leaves existing ones alone. It records the verified destination
  and checkout revision in `~/.aify-comms/standalone-skill-placements/<client>.json`. Re-run
  standalone to record a byte-identical install made before receipts. A different or linked tree
  is preserved, as is any prior receipt. The installer finishes with exit 0 and names the unverified
  skills; use `aify-comms doctor` to check the recorded placements. Untrusted placement evidence or
  a receipt that cannot be published still gives exit 78. Source without a Git revision still installs
  missing skills but warns that it cannot record the placement. Re-running standalone does not
  upgrade existing skill trees.
- **Environment tier:** a guided client install installs aify-env if it is missing and stores the
  service key. Run aify-env's own installer to update a guided install, after a `--standalone` client
  install, or to choose its version yourself. It installs copies; only `--link` makes the commands run
  the checkout.
  Follow the reviewed [aify-env checkout](https://github.com/zimdin12/aify-env)
  README and `install.sh`. Register the selected service through the comms client installer first,
  so env can check its registered-service credentials. In the aify-env checkout:

  ```bash
  bash install.sh --plan-only   # reports the plan and credential gaps; installs nothing
  bash install.sh --no-prompt   # apply only after selection; fails on missing credentials
  ```

  These flags belong to aify-env, not comms. With a human terminal, `bash install.sh` prompts for
  missing credentials. A plan exit of zero is not proof that credentials exist: the reviewed env
  plan path reports credential-check errors but still exits zero. A no-prompt install can update
  packages before discovering a missing credential; report partial completion, not success.
  Read env's credential helper instructions to supply missing values privately, then rerun its
  installer. Preserve existing credentials, never echo them into reports or create a replacement key
  just because a resolver failed. Bare npm installs bypass this credential step.

No installer completion message authorizes starting or restarting aify-env. A second instance can
supersede the first and reap its workers. Get separate approval for host starts/restarts, service
rebuilds, wrapper relaunches and herdr launches. Identify affected sessions and offer deferral.

### Updating a guided install

One run updates the bridge, the skills, the launcher, aify-env and aify-wrapper. The service has to run
at the new commit first. Then, in the updated aify-comms checkout, on Windows in Git Bash:

```bash
COMMS=$(pwd -W 2>/dev/null || pwd)
COMMIT=$(node -p 'require("./mcp/stdio/package.json").dependencies["aify-env"].split("#")[1]')
git clone -c core.autocrlf=false https://github.com/zimdin12/aify-env ../aify-env-update
cd ../aify-env-update && git checkout --detach "$COMMIT"
./install.sh --connect aify-comms=<endpoint> --client claude --installer "aify-comms=$COMMS/install.sh"
```

- **Keep `-c core.autocrlf=false`.** With Git for Windows' default line endings, aify-env's installer stops
  with "npm did not install the packages it was given" and changes nothing.
- **It asks for two approvals,** `comms-bridge` and then `comms-skills`. A "no" leaves the installed commands
  and the bridge as they were. The stored service key stays and is not asked for.
- **Without a terminal,** add `--no-prompt --approve <digest> --approve <digest>`. A run without the digests is
  refused, and the refusal prints both.
- **It worked when** the run ends with `chain: complete` and exit 0, **and** `aify-env --version` names the same
  build as `node bin/aify-env.mjs --version` in the new clone. The first alone proves nothing about aify-env.
- The running aify-env keeps its old code until its next restart. The clone can be deleted afterwards.

This was tried on Windows with Claude, on a copy of a guided install. Not tried: Linux, Codex and Hermes.

## Migrating skills copied by an older installer

The older installer copied the `aify-comms`, `aify-comms-debug`, and `aify-comms-install` directories
without recording ownership in aify-env. The guided install will not take over an existing tree
without a matching Env placement record, even if the files are identical. An unchanged tree that Env
placed can be updated by a guided re-run.

If Env names conflicting trees, **the operator moves each named directory to a backup outside every
skill search root, then re-runs the guided install for the affected client.** Move the directories;
do not delete them or edit the placement records. Keep unrelated skills in place. The paths in the
refusal reflect the selected profile. Default roots for older copies were:

- Claude: `~/.claude/skills/`
- Codex: `${CODEX_HOME:-~/.codex}/skills/`
- Hermes: `${HERMES_HOME:-~/.hermes}/skills/autonomous-ai-agents/`

`--standalone` only creates missing directories. It will not replace the conflicting copies.

## Optional herdr through its own installer

Upstream is **https://github.com/herdrdev/herdr**, not a similarly named npm package. Source reviewed
for this guide is tag **v0.9.0**, including `README.md`, `distribution/install.sh`,
`distribution/install.ps1`, and `src/main.rs`. This is a verified reference version, not a permanent
claim about the latest release. Recheck the official release/manifest before an actual installation.

Discovery and execution are separate:

```bash
bash scripts/herdr-state.sh          # files only, JSON
bash scripts/herdr-state.sh --probe  # explicit bounded --version, after checking the executable origin
```

`installed` records a discovered executable file, not full package integrity. `runnable` is unknown
until the opt-in version probe succeeds or fails; a timeout stays unknown. `version` is unknown
unless the successful output identifies herdr's version. `onPath` describes this shell only.
No hit in known locations is unknown because portable and package manager installs can live
elsewhere. With `HERDR_INSTALL_DIR` set, missing is scoped to that configured directory, never to
all applications on the host. Inspect a broken install before replacing it.

- **Linux/macOS:** download https://herdr.dev/install.sh to a local file, read it, then run that
  reviewed file with `sh` after opt-in. The official script selects OS/architecture from the release
  manifest and verifies SHA-256 before replacing `herdr` in `${HERDR_INSTALL_DIR:-$HOME/.local/bin}`.
  If Homebrew/mise/Nix owns the installed copy, follow that package manager's documented update path
  rather than installing a second copy. Direct installs support `herdr update`; review its impact
  and channel first, and do not run it during verify-only or plan-only.
- **Native Windows:** use herdr's PowerShell installer, not its Linux/macOS shell script under Git
  Bash. Download https://herdr.dev/install.ps1 and review before execution. If that endpoint is blocked,
  the same official source is
  https://raw.githubusercontent.com/herdrdev/herdr/v0.9.0/distribution/install.ps1.
  In PowerShell, after review and approval, run `& .\install.ps1 -Channel stable` from the downloaded
  script's directory. For an existing preview install, preserve its channel unless a switch was
  selected. Respect enterprise execution-policy/security restrictions rather than bypassing them.
  The Windows stable v0.9.0 asset is `herdr-windows-x86_64.zip`, not a bare exe. Preserve its bundled
  ConPTY runtime. The installer verifies the manifest SHA-256 and package completeness, stores
  versioned releases under `%USERPROFILE%\.herdr\packages\standalone\releases`, and points
  `%LOCALAPPDATA%\Programs\Herdr\bin` plus `current` at the active release. `HERDR_HOME` and
  `HERDR_INSTALL_DIR` are official overrides. It updates PATH; an already-open shell may still resolve
  an older copy. A pinned installer script still fetches a mutable release manifest: record the
  actual selected manifest version and asset digest, or use the official local-package options
  documented in that script for an approved, verified pinned archive.

After installation/update, inspect the resolved executable, run its bounded `--version`, and compare
with the approved version. Reopen/refresh the shell only as needed to observe PATH. Version success
alone does not prove ConPTY, a running herdr server, or env integration works.

## Integration support and final verification

The target command is `aify-env herdr`. It is a launch, not a check. Support in the installed env
build is **not guaranteed** by either herdr's presence or this guide. Inspect that build's source or
its documented safe help for the subcommand; an unknown-command exit means unsupported, not missing
herdr. Follow aify-env's guide for the integration and require its real named-pipe/socket, attach and
resize probe evidence before calling it operational. Stage 0 in the linked plan gates full integration.
Do not promise locked panes, status/sidebar features or lifecycle reconciliation without proof.

Finish with `aify-comms doctor` and `aify-env doctor` on the selected host. Match the service's running
build SHA with the selected source, compare installed bridge/package/launcher fingerprints, and
report still-running old workers separately. Check registry and credential status without printing
secret values. With approval for a disposable smoke test, verify managed spawn/attach against the
selected endpoint. If that test or the herdr integration probe was not run, state the gap. Report
installed/updated, verified, skipped, unknown and pending disruptive actions separately.
