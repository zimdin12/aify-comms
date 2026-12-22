"""How often this service turned something away since it started, per path and reason (issue #75).

A path that refuses everything looks the same as an idle one unless something counts. The caller that refuses calls
`count` with a fixed reason, never the error text, so one cause always adds to one number.

IN MEMORY, from the service's start: a refusal must not need a database write, and `since` says how far back a 0 reaches.
EVERY PATH IS ALWAYS LISTED, so one that refused nothing shows 0. An agent is named only when it is registered here: an
unknown name counts for the path alone, so a sender's typos leave nothing behind.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from enum import Enum

from service import clock


class Path(str, Enum):
    NATIVE_COMPACT = "native-compact"
    SEND = "send"
    WAKE = "wake"
    DEFINITION = "definition"
    AGENT_STATE = "agent-state"


@dataclass(frozen=True)
class _About:
    says: str
    per_agent: bool = True


ABOUT = {
    Path.NATIVE_COMPACT: _About("native compactions refused"),
    Path.SEND: _About("sends refused, nothing stored: no such agent", per_agent=False),
    Path.WAKE: _About("messages stored without waking the agent"),
    Path.DEFINITION: _About("starts and host requests refused over an agent's definition"),
    Path.AGENT_STATE: _About("status reports from aify-env refused", per_agent=False),
}


class RefusalCounts:
    def __init__(self, now=clock.now):
        self._now, self.since = now, now()
        self._counts: Counter = Counter()
        self._last: dict[tuple[Path, str], str] = {}

    def count(self, path: Path, reason: str, agent_id: str = "") -> None:
        """One refusal on `path`. `agent_id` only for an agent registered here."""
        self._counts[(path, reason, agent_id)] += 1
        self._last[(path, agent_id)] = self._now()

    def report(self, agent_id: str = "") -> dict:
        """Every path, or for one agent the paths that can name one: the others would show a 0 that says nothing."""
        return {"since": self.since, "paths": [
            self._path(path, about, agent_id) for path, about in ABOUT.items() if about.per_agent or not agent_id]}

    def _path(self, path: Path, about: _About, agent_id: str) -> dict:
        reasons: Counter = Counter()
        for (counted, reason, agent), number in self._counts.items():
            if counted is path and agent_id in ("", agent):
                reasons[reason] += number
        last = [at for (counted, agent), at in self._last.items() if counted is path and agent_id in ("", agent)]
        return {"path": path.value, "says": about.says, "total": reasons.total(), "reasons": dict(reasons),
                "lastAt": max(last, default=None)}


#: The one count of this process. The service runs as one process, so this is all of it.
refusals = RefusalCounts()


def count_unwoken(hints: list[dict]) -> None:
    """The recipients a send stored a message for and could not wake. A recipient with no row here is an external
    sender (`unresolved_new_destinations` refused the rest), and is counted without its name."""
    for hint in hints:
        if hint.get("externalSender") or hint.get("unresolved"):
            refusals.count(Path.WAKE, "not-registered-here")
        else:
            reason = str(hint.get("recipientStatus") or "") or "start-refused"
            refusals.count(Path.WAKE, reason, str(hint.get("targetAgentId") or ""))
