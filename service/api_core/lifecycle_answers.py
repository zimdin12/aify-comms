"""What became of a lifecycle request, in plain words, for whoever asked.

A restart or removal is only QUEUED when it is asked: the agent's host carries it out and reports. Until 2026-12-22
nobody was told the report, so a refusal looked like a restart that had worked. Here is the one wording of it, which
the tools, the later message, the dashboard notice and the drawer all show, and the one message to an asker that had
already been answered "still open".
"""
from __future__ import annotations

import json
import logging

from service.api_core.service_notice import send_service_notice
from service.lifecycle_models import OPEN_STATUSES

logger = logging.getLogger("aify_comms.api_core.lifecycle_answers")

WHAT = {"start": "Start", "spawn": "Start", "restart": "Restart", "delete": "Removal", "stop": "Hold", "kill": "Stop",
        "release": "Release"}

_CHANGED = "The agent's definition changed a moment ago, and the request was made for the older one. Send it again."
_REPLACED = ("The agent's worker stopped or was replaced after this was asked. Check the agent's status, and ask again "
             "if it is still needed.")
_REDEFINED = ("The agent was defined anew or moved to another host after this was asked. Check which agent has this id "
              "now before asking again.")
_WHICH_WORKER = "Its host could not tell which worker is this agent's. Run `aify-env doctor` on that host."
#: What each code a host or this service gives means, and what to do. A reason that is not here is shown as given.
REASONS = {
    "revision-moved": _CHANGED,
    "definition incarnation or revision moved": _CHANGED,
    "lifecycle-launch-binding-moved": _CHANGED,
    "lifetime-moved": _REPLACED,
    "identity-moved": _REPLACED,
    "incarnation-moved": _REDEFINED,
    "store-moved": _REDEFINED,
    "machine-moved": _REDEFINED,
    "identity-unknown": _WHICH_WORKER,
    "conflict": _WHICH_WORKER,
    "lifetime-kind-unknown": _WHICH_WORKER,
    "definition-unresolved": "Its host could not read the agent's definition. Run `aify-env doctor` on that host.",
    "agent-reserved": "Its host was still busy with an earlier request for this agent. Ask again when that has finished.",
    "stopped-by-operator": "The agent is on hold. Release the hold, or start it by hand.",
    "execution-unknown": "Its host cannot say whether it was carried out. Check the agent's status before asking again.",
}
#: A host that ended the worker and then could not finish says so in front of the reason.
_HALF_DONE = {
    "stopped; not restarted: ": "The agent was stopped but not started again.",
    "stopped; the definition was not removed: ": "The agent was stopped but not removed.",
}


def explanation(status: str, outcome: str) -> str:
    """PURE. What happened and what to do, with the code after it; "" when it did not fail, or its outcome says it all."""
    if status not in ("refused", "failed"):
        return ""
    before, reason = "", str(outcome or "").strip()
    for prefix, said in _HALF_DONE.items():
        if reason.startswith(prefix):
            before, reason = f"{said} ", reason[len(prefix):]
    known = REASONS.get(reason) or (_CHANGED if reason.startswith("changed on the host since you asked") else "")
    if known:
        return f"{before}{known} (code: {reason})"
    return f"{before}{_given(reason)}" if before else ""


def _given(reason: str) -> str:
    return f"Its host gave this reason: {reason or 'none'}"


def _why(record: dict) -> str:
    return record.get("explanation") or _given(record["outcome"])


def named(record: dict) -> str:
    return f'{WHAT.get(record["action"], record["action"])} of "{record["agentId"]}"'


def answer_text(record: dict, *, will_tell: bool, itself: bool) -> str:
    """PURE. What a tool answers its caller for `record` as it stands."""
    status, request_id = record["status"], record["id"]
    if status == "done":
        return f"{named(record)} is done."
    if status not in OPEN_STATUSES:
        return f"{named(record)} was {'refused' if status == 'refused' else 'not completed'}. {_why(record)}"
    later = ("You get a message if it is refused or fails, and none if it works." if will_tell else
             f"No one is told how it ends: read GET /api/v1/agent-lifecycle-requests/{request_id}.")
    if itself:
        return f"{named(record)} is queued as request {request_id}. Its host ends this session to carry it out. {later}"
    return f"{named(record)} is still open as request {request_id}: its host has not finished it. {later}"


async def tell_later(db, record: dict, asker: str) -> bool:
    """Owe `asker` a message if this open request ends refused or failed. False when it is no registered agent.
    The caller holds the write transaction `record` was read in."""
    if not await (await db.execute("SELECT 1 FROM agents WHERE id = ?", (asker,))).fetchone():
        return False
    row = await (await db.execute(
        "SELECT askers FROM agent_lifecycle_requests WHERE id = ?", (record["id"],))).fetchone()
    askers = json.loads(row["askers"])
    if asker not in askers:
        await db.execute("UPDATE agent_lifecycle_requests SET askers = ? WHERE id = ?",
                         (json.dumps([*askers, asker]), record["id"]))
    return True


async def tell_askers(db, record: dict, askers: str) -> None:
    """The one message owed to each of `askers`, in the transaction that settles the request, which happens once.
    A message that cannot be written is logged and dropped alone: the host's report must still be recorded."""
    if record["status"] not in ("refused", "failed"):
        return
    for asker in json.loads(askers or "[]"):
        await db.execute("SAVEPOINT tell_asker")
        try:
            if await (await db.execute("SELECT 1 FROM agents WHERE id = ?", (asker,))).fetchone():
                refused = "refused" if record["status"] == "refused" else "not completed"
                await send_service_notice(
                    db, asker, f"{named(record)} was {refused}",
                    f"You asked for this at {record['createdAt']} (request {record['id']}). {_why(record)}")
        except Exception:  # noqa: BLE001
            logger.exception("telling %s about lifecycle request %s failed", asker, record["id"])
            await db.execute("ROLLBACK TO tell_asker")
        await db.execute("RELEASE tell_asker")
