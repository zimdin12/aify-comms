"""One current deadline per cached agent. The change feed owns the only timer."""


class StatusDeadlines:
    def __init__(self) -> None:
        self._by_agent: dict[str, float] = {}
        self._by_time: dict[float, set[str]] = {}
        self.next_at: float | None = None

    def replace(self, agent_id: str, at: float | None) -> bool:
        """Set or cancel an agent's deadline. Return whether the first deadline moved."""
        old = self._by_agent.get(agent_id)
        if old == at:
            return False
        before = self.next_at
        if old is not None:
            del self._by_agent[agent_id]
            bucket = self._by_time[old]
            bucket.remove(agent_id)
            if not bucket:
                del self._by_time[old]
                if old == before:
                    self.next_at = min(self._by_time, default=None)
        if at is not None:
            self._by_agent[agent_id] = at
            self._by_time.setdefault(at, set()).add(agent_id)
            if self.next_at is None or at < self.next_at:
                self.next_at = at
        return self.next_at != before

    def take_due(self, now: float) -> set[str]:
        if self.next_at is None or now < self.next_at:
            return set()
        due = set()
        for at in [at for at in self._by_time if at <= now]:
            due.update(self._by_time.pop(at))
        for agent_id in due:
            del self._by_agent[agent_id]
        self.next_at = min(self._by_time, default=None)
        return due
