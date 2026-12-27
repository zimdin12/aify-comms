"""Plan 6 B4 — claude-aify validates its session handle against the on-disk transcript.

Unlike hermes/codex/pi (which query a live runtime), claude has no probe endpoint — but its session
id maps 1:1 to a JSONL transcript at ~/.claude/projects/<encoded-cwd>/<id>.jsonl. If
an inherited or saved id has no matching file, it is stale (the prior session was GC'd, or the operator
cd'd into a different project). It must be unset before exec'ing claude so the runtime creates a fresh
session and the bridge's discover picks up the new id. An id typed after `--resume` is refused instead.

REWRITTEN 2026-08-19 (v0.6 Phase 2). These were "static-text smoke checks on install.sh — no bash
exec": they grepped the INSTALLER SOURCE for substrings. When the wrapper body moved out of its
heredoc into wrappers/claude-aify.sh.in, all five went red while the wrapper's behaviour was proven
byte-identical. That is the exact failure mode of a location pin — it asserts where text lives, so it
breaks on a move and stays green on a defect.

They now render the wrapper and assert on the ARTIFACT an operator installs, which survives the text
moving and would fail if the rendering broke. The behaviour itself — a stale id actually being
cleared, a valid one actually being kept — is proven by EXECUTING the launcher in aify-wrapper's
own tests; these remain as cheap structural guards on the
rendered output.
"""

from __future__ import annotations

import re

from service.tests._launchers import launcher


def _rendered_wrapper() -> str:
    """The RENDERED claude-aify wrapper, the artifact an operator installs."""
    return launcher("claude")


def test_claude_wrapper_checks_projects_directory():
    assert "$HOME/.claude}/projects" in _rendered_wrapper(), (
        "Plan 6 B4: the validator must consult ~/.claude/projects/..."
    )


def test_claude_wrapper_unsets_stale_session_id():
    text = _rendered_wrapper()
    assert "unset CLAUDE_SESSION_ID" in text
    assert "unset CLAUDE_RESUME_ID" in text, (
        "both must be cleared — leaving CLAUDE_RESUME_ID would re-export the stale id below"
    )


def test_claude_wrapper_validate_is_non_fatal():
    """The wrapper runs under `set -e`, so an unguarded non-zero return would abort the launch.

    A stale saved id must degrade to a fresh session, and a typed one must get its own refusal.
    """
    calls = [line.strip() for line in _rendered_wrapper().splitlines()
             if not line.lstrip().startswith('#') and re.search(r'\bvalidate_claude_session_id\s+', line)]
    assert calls, 'the rendered launcher must call the validator'
    assert all(re.fullmatch(r'if\s+.+&&\s+!\s+(\w+="\$\()?validate_claude_session_id\s+[^;]+;\s*then', line) for line in calls), (
        'the validator must be called inside a condition, where a non-zero return is not fatal'
    )


def test_claude_wrapper_strips_stale_explicit_resume_args():
    """An explicit `--resume <id>` is validated before it is forwarded.

    Otherwise a stale dashboard handle stays in argv after CLAUDE_SESSION_ID is cleared, and claude
    exits with "No conversation found" instead of creating a fresh, repairable session.
    """
    text = _rendered_wrapper()
    assert "CLAUDE_RESUME_FROM_ARG=false" in text
    assert 'CLAUDE_ARGS+=("${CLAUDE_RESUME_FLAG:---resume}" "$CLAUDE_RESUME_ID")' in text, (
        "the resume flag must be re-added from the VALIDATED id, not passed through from argv"
    )
