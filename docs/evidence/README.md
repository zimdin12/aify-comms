# Evidence

A folder stays here, or in `docs/superpowers/plans/evidence`, while code, a test or a current document names it.

| Folder in `docs/evidence` | Named by |
|---|---|
| `2026-10-21-sw3a-gate` | `DECISIONS.md` |
| `2026-10-28-upgrade-rehearsal` | `docs/INSTALL_ONBOARDING.md`, and evidence in aify-env |
| `issue49-e1-consent` | `docs/roadmap/e2e-staging.md` |
| `staging-e1-first` | `docs/roadmap/2026-11-04-issue-map.md` |
| `staging-e5-first` | `docs/roadmap/e2e-staging.md`, and evidence in aify-dashboard |

| Folder in `docs/superpowers/plans/evidence` | Named by |
|---|---|
| `2026-10-01-p3` | `service/tests/test_a_p3a_database_gains_the_replay_outcome.py` |
| `2026-10-01-p6` | `mcp/stdio/hermes-session-effort.mjs` and its test, and launchers and tests in aify-wrapper |
| `2026-10-01-p6r2` | `install.sh`, `DECISIONS.md` and `service/tests/test_install_hermes_session_rediscover.py` |
| `2026-10-02-c2` | `KNOWN_ISSUES.md` |

Everything else was removed on 2026-12-22. The last commit that holds all of it is
`62827bc8fc5b43c196f571b5fbec8c7ceb6b7245`:

```sh
git ls-tree -r --name-only 62827bc8 docs/evidence docs/superpowers/plans/evidence
git show 62827bc8:docs/evidence/FOLDER/README.md
```

A text that names a folder no longer here, in this repository or another, means the folder as it was in that commit.
