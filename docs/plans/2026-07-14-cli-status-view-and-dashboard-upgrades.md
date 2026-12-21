# Plan: a fleet status command, and finer analytics ranges (NOT STARTED)

**Status:** recorded 2026-07-14, deliberately not implemented (operator: *"save that as cli bridge upgrade plan, but let's not do it yet"*). Checked against the code on 2026-12-21.

The plan had five items. Three have shipped and were cut: console scrollback (`7ec120c3`), a Start button for a managed agent with no session (`1eb9ffdf`), and the terminal setup studied from hermes' in-browser TUI (`cd785afc`, `240682c2`, `dbabaf4c`). Git history has their text. Two are left.

---

## 1. `aify status`: what is my fleet doing, right now, and where?

The service knows what was *reported*; the host knows what is *true*. The day this was raised, a bridge was running code from before the last install, and an agent was registered with no `AIFY_AGENT_ID` in its process. Neither showed in the dashboard or the database. This view would put both sources next to each other.

### What exists now

- `aify-comms doctor` answers "is my install real?". Its `bridge-running` and `agent-identity` checks find the two faults above, on Linux only.
- `aify-env tui` lists the agents one aify-env started, with state, pid and uptime. `aify-env tui --once` prints one frame.

### What is still missing

- Resident agents that were not started through aify-env.
- More than one host in one view.
- Unread count and last message beside the process facts.
- Machine-readable output of the fleet.

### Shape

```
$ aify status                      # one-screen fleet summary
$ aify status --watch              # live refresh
$ aify status <agent>              # one agent: process, bridge, session, turn state, last events
$ aify status --json               # machine-readable (agents parse this)
$ aify status --stale              # only what needs attention
```

Each cell must be provable, not inferred:

| column | source of truth |
|---|---|
| agent / role | service |
| runtime · mode | service |
| status | the status word plus the evidence behind it (turn open or not, age of the last turn event) |
| where | machine id, tty, pid and cwd, from the host |
| bridge | pid and start time, marked **STALE** if it started before the last `install.sh` |
| identity | ✗ when the agent is registered but its process carries no `AIFY_AGENT_ID` |
| session | handle, and whether its transcript or gateway is live |
| unread / last message | service |

Group by machine, then by environment. Colour only for state. `--json` mirrors the table exactly.

### Notes

- Reuse the process checks that exist; do not write them again.
- A host whose processes cannot be read shows service data with an explicit `(process inspection unavailable)`, never a silent blank.
- **Decide first where it lives.** The original plan put it in `mcp/stdio/`. Since then aify-env has taken ownership of processes and agent state ([the boundary](../AIFY_ENV_BOUNDARY.md)), so extending `aify-env tui` may be the smaller change.

---

## 2. Analytics: the range selector is coarse, and the quota block does not say it ignores it

- The Analytics page has four ranges: `24h`, `30d`, `12m` and `All` (`ANALYTICS_RANGES` in `service/new_dashboard/analytics.js`). There is no 1h, 6h, 7d or 90d, and no custom window. The fleet pulse on the Chat page has its own windows, from 10 minutes to 24 hours.
- `/analytics` honours the range. `/usage` and `/usage/consumption` take none.
- The page heading says "over the selected range". Token consumption ("this session"), dispatch outcomes ("last 14 days") and capacity ("now") each say otherwise in their own headings. **Usage & quota does not.**

**Fix:**

- Ranges `1h · 6h · 24h · 7d · 30d · 90d · 12m · All`, plus a custom from and to. The message series are computed per hour, day and month, so a finer range needs a finer series, not only a filter.
- Say in the quota block that quota is a reading taken now. It is one, so do not invent a series for it.
- Window token consumption by the range once something collects it. Today nothing does ([KNOWN_ISSUES.md](../../KNOWN_ISSUES.md), "Per-agent usage consumption has no collector").
