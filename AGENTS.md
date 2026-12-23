# aify-comms working rules

This repo owns messaging, channels, dispatch and the agent dashboard. Keep those APIs stable. A run is an execution attempt attached to a message, not a second message type. Keep the dashboard the normal control surface: select an environment and workspace, start an agent, chat, inspect evidence and control sessions. Use inspectors for IDs, JSON and logs, not the primary view. Show cost and token data only where the adapter can report it.

## Primary entry points

- [Architecture](docs/ARCHITECTURE.md): tiers, message-to-work path and the tests for the service layer rules. Read it before changing code.
- [README](README.md), [target architecture](docs/TARGET_ARCHITECTURE.md) and [install guide](docs/INSTALL_ONBOARDING.md): usage, intended layout and operator procedures. Follow the [docs index](docs/README.md) to the per-runtime guides.
- [Development reference](docs/DEVELOPMENT.md): repo layout, release steps, doctor checks, suite commands and runtime matrices. Open the relevant section when building, verifying or changing a harness.
- [Session model](docs/SESSION_MODEL.md) and [operating modes](docs/OPERATING_MODES.md): managed backing, ownership and recovery.
- [Decisions](DECISIONS.md) and [known issues](KNOWN_ISSUES.md): rationale and open limits. Dated notes live in [the archive](docs/archive/CLAUDE-history.md).
- [Comms skill](.agents/skills/aify-comms/SKILL.md) and [debug skill](.agents/skills/aify-comms-debug/SKILL.md): messaging and troubleshooting. Use the debug skill before lifecycle or interruption work.

## Stack boundaries

Read [stack roles and evidence](docs/README.md#stack-roles-and-evidence) before cross-repo work. Comms stores records and routes work. aify-env owns processes, PTYs, state and busy and is the only spawner; aify-wrapper owns launchers and is a pinned dependency (see the [Env boundary](docs/AIFY_ENV_BOUNDARY.md)).

This repository is **public**: keep credentials and tokens (even truncated), personal emails, user-home paths, machine names, usage figures and screen captures out of every commit and PR. Report a published leak to the lead; history rewrites are the operator's call.

**Where work is tracked.** A GitHub issue states the need in neutral words and closes when the fix is on main. The task on the private project dashboard links to it and holds the rest: the operator's words, host details, attempts and evidence. It closes once the fix is installed and checked where it runs. Work that concerns only one host gets a task and no issue; without dashboard access, the issue is the whole record.

**Reviews.** Someone who did not write a change reviews it, in a pull request comment that starts "Reviewed at `<commit>`: ready" or "needs changes". The dashboard's State page names the reviewers.

Keep **one uvicorn worker**: tables are mirrored in [process memory](docs/ARCHITECTURE.md#where-state-lives-and-the-constraint-that-follows). Only the operator starts or restarts aify-env; a new process replaces the old one and reaps its managed workers. Use `aify-env doctor`, not a bare launch. Keep `.env` out of Git.

## Developing on this repo

| Changed | What makes it live |
|---|---|
| `service/`, `mcp/` outside `mcp/stdio/`, or `config/` | Stamp first (`bash scripts/stamp.sh`), then rebuild the service. Read back the running build. |
| `mcp/stdio/` | Run `install.sh --client <runtime>` and relaunch each affected `*-aify` agent. The bridge runs from its installed native copy, not this checkout; a container rebuild cannot update it. |
| Skills | Guided: push, rebuild the service at that commit, then run the installer so Env places the stamped revision. Standalone: move an existing tree aside before running `--standalone`. |
| `install.sh` | Re-run the installer. |
| Docs | No deployment. |

These are rollout dependencies, not permission to install, rebuild, relaunch or tag. `AIFY_HOME` overrides the bridge root only with `--standalone`. Changes in `mcp/` must respect the container/host boundary checked by `test_service_runtime_boundary.py`. Keep Codex thread `cwd` in forward slashes on Windows; `thread/resume` otherwise fails.

## Versioning

Use `scripts/bump-version.sh` to change the one `VERSION` and its generated copies. Stamp before building. Keep `SERVICE_VERSION` out of `.env` and build identity out of `config/service.json`; config must not override the stamp. Before a release, follow the [release checks](docs/DEVELOPMENT.md#versioning) and verify the deployed and installed versions. Tag only with approval.

## Verify a change took effect: aify-comms doctor

Use `aify-comms doctor` to read back running service, installed bridge and running bridge. A healthy endpoint or installer exit 0 proves neither. `--json` distinguishes failed, skipped and unknown; a skip is not a pass and missing evidence fails `--strict`. Read the [doctor check table](docs/DEVELOPMENT.md#verify-a-change-took-effect-aify-comms-doctor) before diagnosing a named row. Wrapper and host checks belong to `aify-wrapper-check` and `aify-env doctor` respectively.

## Testing a change

Use the [suite commands](docs/DEVELOPMENT.md#testing-a-change). Run the whole Python suite for service changes (`python -m pytest service/tests scripts/tests -q -n 8 --dist loadfile`) and include cross-tree readers. For bridge or dashboard export changes, also run `mcp/stdio/tests/every-export-is-named-by-a-test.test.js`. Strip inherited agent/Herdr variables for standalone tests, keep fixtures off the live host and report all skips.

### The 1000-line gate

No product `.py`, `.js` or `.mjs` file reaches 1000 lines. `test_no_new_oversized_source_file.py` excludes tests and fixtures; the allowlist is empty and changing it belongs to review, not the fix. `install.sh` and `service/new_dashboard/styles.css` have separate measured ceilings in `no-unwatched-oversized-file.test.js`. Keep ceilings honest as files shrink. Take out a coherent subject and measure the receiving file too.

## Writing a skill

Keep the `.claude/skills/aify-comms*` and `.agents/skills/aify-comms*` mirrors byte-identical (`test_skill_mirror_parity.py`). `skill-size-ratchet.test.js` holds every skill file to its measured size: when it shrinks, lower the ceiling in the same patch. Always-loaded `SKILL.md` files have a hard limit of 16,000 characters. Put shared steps inline and conditional detail behind precise pointers. Keep each line that changes a decision, not a duplicate of another source. See [writing skills](docs/SKILLS.md).

## Runtime symmetry

Prefer capability flags to runtime-name branches. The triad is adapter, controller or delivery sidecar, and service runtime class. Explain necessary deviations with `// ASYMMETRY(<runtime>): <why>` and run `adapter-contract-symmetry.test.js`; fix the adapter rather than weakening the contract. See [the realization matrix and lifecycle verbs](docs/DEVELOPMENT.md#runtime-symmetry) for the cases that differ.

Use environment-backed managed-warm agents by default; resident mode is for human-open CLI sessions. Pi is deprecated and managed OpenCode is unsupported. Backed does not mean CLI-attachable; use capability flags. Manual registration is for debugging and compatibility, not the dashboard spawn path. Keep environment, workspace, runtime, command/profile, process and session handles, lifecycle status and owner auditable. Preserve native context on restart unless the operator requests a reset.
