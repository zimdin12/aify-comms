# Multi-Agent Team Setup Example

Example CLAUDE.md files for a 5-agent development team using aify-comms for coordination.

## Agents

| Role | File | Responsibility |
|------|------|---------------|
| Manager | `CLAUDE.MANAGER.md` | Task assignment, progress tracking, push approval |
| Coder | `CLAUDE.CODER.md` | Implementation, commits (no push until verified) |
| Tester | `CLAUDE.TESTER.md` | Verification, testing, bug reporting |
| Reviewer | `CLAUDE.REVIEWER.md` | Code review, regression spotting, test-gap detection |
| Architect | `CLAUDE.ARCHITECT.md` | System design, architecture enforcement |
| Researcher | `CLAUDE.RESEARCHER.md` | Research, state-of-the-art analysis |

## How to use

1. Copy the role files to your project root
2. Edit each file to include your project-specific details (build commands, architecture rules, task tracker IDs)
3. Copy `TEAM_START.md` to your project — agents use it to register and orient themselves
4. Start each agent with: `Read TEAM_START.md — you are the <role>.`

## Key patterns

- **Push workflow**: Coder commits locally → Tester verifies → Manager tells coder to push
- **Communication**: `game-dev` channel for team updates and group wakeups, DMs for direct collaboration
- **Message shape**: one clear ask, one clear result, or one clear status update; keep subjects short and specific
- **Scoped delegation**: hand each agent only the context its subtask needs (a file, a prior result, a `comms_share` pointer) — not the whole thread; saves context/tokens and sharpens the answer
- **Explicit review verdicts**: reviews lead with `APPROVE` or `REVISE` (`inReplyTo` the request); `APPROVE` closes the loop, `REVISE` lists specific changes, and work cycles implement→review→revise until `APPROVE`
- **Status awareness**: Agents use `comms_agent_info` to check before messaging
- **File sharing**: `comms_share` for handoffs (logs, screenshots, test results)
- **Long outputs**: send a short result message first, then attach deeper detail via `comms_share` when needed
- **Active starts**: register the live resident session first, then use `comms_send(...)` or `comms_channel_send(...)` as the normal wake paths.
- **Busy-agent behavior**: an `available` managed target auto-starts; busy steer-capable targets receive a mid-turn update and busy non-steer targets queue/merge for the next turn. A send to an offline, stopped or no-wake target is saved in its inbox without waking it; recover the agent rather than sending again.
- **Explicit handoffs**: after any bounded dispatched result, send a short reply to the requester or acting manager even if the run summary already contains the detail
- **Team-facing descriptions**: use `comms_describe(...)` to set a short description of what you're working on. Visible to teammates in `comms_agents`. Persists across re-register
- **Live wake startup**: use `claude-aify` for Claude live wakeups and `codex-aify` for Codex live wakeups when you want the visible session itself to wake
- **Persistent teammates**: use `comms_spawn(...)` or dashboard **Environments -> Spawn Agent** when you want a separate managed teammate with its own runtime state
- **Run correction**: a normal `comms_send` reaches a busy agent mid-turn when its runtime can take it; `queueIfBusy=true` waits for the next turn, and `comms_run_interrupt` stops the run
- **Acknowledgements**: send one only when it affects coordination; do not reply to closed informational or completion messages just to acknowledge them
- **Subagents**: short-lived subagents should normally report to their parent/coordinator, not register themselves into comms or message the wider team directly

## Customization

These files are from a game development project. Adapt them to your domain:
- Replace architecture rules with your project's constraints
- Replace build commands with your toolchain
- Replace task tracker references with your system (Jira, Linear, GitHub Issues, etc.)
- Add or remove roles as needed
