# Stack team baseline before the way-of-working change

Taken 19–20 Dec 2026, before any part of the way-of-working proposal (planetary_golf `docs/plans/way-of-working.md` at
1affe4d4) lands on comms, env or wrapper. Every number below comes from the command beside it, with fixed UTC bounds and
pinned commits, so a rerun gives the same answer. Compare after a couple of days of work with the same commands and a
later window.

## Product share of changed files, 19 Nov to 19 Dec (UTC)

| Repo @ commit | Commits | File changes | Product | Tests | Docs and evidence |
|---|---|---|---|---|---|
| aify-comms @ ddf0233ca | 99 | 819 | 321 (39%) | 335 (41%) | 163 (20%) |
| aify-env @ 02b59a70 | 84 | 455 | 240 (53%) | 179 (39%) | 36 (8%) |
| aify-wrapper @ 324b0e10 | 49 | 352 | 126 (36%) | 188 (53%) | 38 (11%) |

```bash
B='--since=2026-11-19T00:00:00Z --until=2026-12-19T00:00:00Z'
git rev-list --count $B <commit>
git log $B --name-only --format='' <commit> | grep -v '^$' | awk '{
  if ($0 ~ /(^|\/)tests?\/|\.test\.|_test\.|test_/) t++;
  else if ($0 ~ /^docs\/|\.md$|evidence/) d++;
  else p++ } END { print p, t, d }'
```

A bare `--until=2026-12-19` takes the current time of day, so it is not used here.

## Drift: landings on main not running on the live host (19 Dec)

comms 0 (service `/health` build ddf0233ca equals main); project-graph 0; dashboard 0; wrapper 0 (its hooks run from
the checkout); env 11 (the daemon started 13 Dec runs e3baa5d, Env build 96854697; the checkout is main 02b59a70,
build 72ee30b6). Command: `git rev-parse --short HEAD` against `origin/main` in each live checkout, `/health` for comms,
`aify-env doctor` for the Env builds.

## Comms traffic (read-only SQL on the comms DB, `file:/data/aify.db?mode=ro`)

| Measure | Value | SQL |
|---|---|---|
| Wakes (dispatch runs), 19 Nov–19 Dec | 5,130 | `SELECT count(*) FROM dispatch_runs WHERE requested_at >= '2026-11-19T00:00:00' AND requested_at < '2026-12-19T00:00:00'` |
| Decisions: requests and reviews answered by a response, same window | 1,120 | `SELECT count(*) FROM messages q WHERE q.type IN ('request','review') AND q.timestamp >= 1795046400000 AND q.timestamp < 1797638400000 AND EXISTS (SELECT 1 FROM messages a WHERE a.in_reply_to = q.id AND a.type = 'response')` |
| Wakes per decision | 4.6 | 5,130 / 1,120 |
| Failed or cancelled runs, same window | 1 | `SELECT count(*) FROM dispatch_runs WHERE status IN ('failed','cancelled') AND requested_at >= '2026-11-19T00:00:00' AND requested_at < '2026-12-19T00:00:00'` |
| One review channel, all of 19 Dec | 435 wakes for 56 posts | `SELECT count(*) FROM dispatch_runs r JOIN messages m ON m.id = r.message_id WHERE m.channel = 'way-of-working-review' AND r.requested_at >= '2026-12-19T00:00:00' AND r.requested_at < '2026-12-20T00:00:00'` |

A "decision" here is a request or review that got a response. It is a proxy: it counts closed asks, not their weight.

## Other measures

| Measure | Value | How |
|---|---|---|
| Always-loaded bytes, the comms lead's seat | 36,008 (global CLAUDE.md 13,771, AGENTS.md 6,825, CLAUDE.md 139, memory index 15,273) | `wc -c` on 19 Dec |
| Open issues | comms 11, env 4, wrapper 4, dashboard 7, project-graph 2 | `gh api repos/zimdin12/aify-<repo>/issues?state=open`, PRs excluded, 19 Dec |
| Steven's repeated asks to the stack team | NOT MEASURED | his asks to this team live in chat and in my memory notes, not in a list that counts repeats |
| Share of changes users see | NOT MEASURED | product code is not the same as what users see |
| Time or turns per landing | NOT MEASURED | |
| Tasks that crossed a compaction | NOT MEASURED | nothing counts them yet (aify-comms#74 and the dashboard's compact brief) |

## What would prove the change wrong for the stack team

Any of these during the trial:
- a stack repo lands with a red suite;
- the host falls more than five landings behind main without anyone noticing;
- the compact brief fails to name the in-progress task on a real compaction, checked against a seat with no task;
- the product share falls while open issues do not;
- always-loaded bytes for this seat rise;
- wakes per decision rise.
