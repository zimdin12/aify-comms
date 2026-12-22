"""A terminal's text without its escapes, for comparing what it says.

`_ANSI_RE` comes from `service/terminal_diagnostics.py`, its one owner.
"""

from __future__ import annotations

import re

from service.terminal_diagnostics import _ANSI_RE


def _terminal_text_compact(text: str) -> str:
    cleaned = _ANSI_RE.sub(" ", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip().lower()
