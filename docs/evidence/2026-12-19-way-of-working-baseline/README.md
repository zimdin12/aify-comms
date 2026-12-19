# Stack team baseline before the way-of-working change

Taken 19 Dec 2026, before any part of the way-of-working proposal (planetary_golf `docs/plans/way-of-working.md` at
1affe4d4) lands on comms, env or wrapper. Compare against the same commands after a couple of days of work.

## Numbers

| Measure | Value | Command |
|---|---|---|
| Product share of changed files, 19 Nov–19 Dec | comms 40% (806 file changes, 91 commits); env 53% (451, 81); wrapper 36% (344, 45). Tests: 40%, 39%, 54% | `git log --since=2026-11-19 --until=2026-12-19 --name-only --format='' origin/main`, classified as tests (`tests/`, `.test.`, `test_`), docs (`docs/`, `.md`, `evidence`) or product |
| Drift, landings on main not running live | comms 0 (service build ddf0233ca = main); graph 0; dashboard 0; wrapper 0 (hooks run from the checkout); env 11 (daemon running e3baa5d since 13 Dec, checkout at main 02b59a70) | `git rev-parse` on each live checkout against `origin/main`; `/health` for comms |
| Dispatch runs (wakes), last 30 days | 5,996 runs for 6,028 messages; 435 from channels, of which 292 came from one review channel on 19 Dec; 1 failed or cancelled | read-only SQL on the comms DB: `dispatch_runs` by `requested_at`, joined to `messages.channel` |
| Replies, last 30 days | 3,598 `response` messages | same DB |
| Always-loaded bytes, comms-tech-lead seat | 36,008: global CLAUDE.md 13,771, AGENTS.md 6,825, CLAUDE.md 139, memory index 15,273 | `wc -c` |
| Open issues | comms 11, env 4, wrapper 4, dashboard 7, project-graph 2 | `gh api repos/zimdin12/aify-<repo>/issues?state=open` without PRs |

Not measured: the share of changes users see, time or turns per landing, tasks that crossed a compaction (nothing counts them yet).

## What would prove the change wrong for the stack team

Any of these during the trial:
- a stack repo lands with a red suite;
- the host falls more than five landings behind main without anyone noticing;
- the compact brief fails to name the in-progress task on a real compaction, checked against a seat with no task;
- the product share falls while open issues do not;
- always-loaded bytes for this seat rise.
