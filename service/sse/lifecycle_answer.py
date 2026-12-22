"""How a queued restart or removal ended, for every tool that queues one (port of `mcp/stdio/lifecycle-answer.mjs`)."""
from __future__ import annotations

from urllib.parse import quote

from service.sse.api_client import call


async def lifecycle_answer(request_id: str, *, asker: str | None, receipt: str) -> tuple[str, bool]:
    """(what to say, whether it was refused or failed), in the service's words: it waits up to 10 s for the host, and
    an agent acting on itself is answered at once. A service that cannot answer leaves `receipt`, which is still true."""
    try:
        ended = await call("POST", f"/agent-lifecycle-requests/{quote(request_id, safe='')}/answer", {"asker": asker or ""})
    except Exception:  # noqa: BLE001
        ended = {}
    return ended.get("text") or receipt, (ended.get("request") or {}).get("status") in ("refused", "failed")
