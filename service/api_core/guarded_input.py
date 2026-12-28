"""Guarded input (#74): bytes a host writes only while the agent is idle at the prompt of the lifetime that asked.

A compaction asked for a busy agent is typed when its turn ends. Comms can see that the turn ended; only the host
can see that no new turn began between that sight and the write. So the command goes out as a `guarded-input`
control whose body names the guard, and the host checks it and writes in one step:

  {"text": "/compact\\r", "guard": {"version": 1, "agentId": "...", "lifetime": "...", "require": "idle"}}

A host declares, on each terminal-control claim, the guard versions it checks (`inputGuards`) and the runtimes whose
prompt it can see (`guardedRuntimes`). A control of this action is handed only to a claim that declared both for its
console, so a host from before it never receives one, as input or at all. Nothing here downgrades it to plain input.

The lifetime a request names is the one the host's attach receipt bound to that console (`lifecycle_launches`), never
one inferred from when a report arrived. Readiness after a not-idle refusal is the host's `readyEdge`: a per-lifetime
count of the times its whole write-time eligibility became true, carried on its ready frame and on that refusal.
"""
from __future__ import annotations

import json

from fastapi import HTTPException

from service.api_core import agent_state_mirror as state_mirror
from service.api_core.events import _append_terminal_control, _append_terminal_event
from service.api_core.lifecycle_delegation import published_lifetime
from service.api_core.serialization import _json_loads_or
from service.lifecycle_models import OPEN_STATUSES

GUARDED_INPUT = "guarded-input"
GUARD_VERSION = 1
#: The largest integer a JSON number carries exactly; an edge beyond it is not a count.
MAX_SAFE_INTEGER = 2 ** 53 - 1


def declares_guard(input_guards) -> bool:
    """Only the exact integer version: `True == 1` and `1.0 == 1` in Python, and neither is a declaration."""
    return isinstance(input_guards, list) and any(type(v) is int and v == GUARD_VERSION for v in input_guards)


def guarded_runtimes(input_guards, runtimes) -> list:
    """The runtimes a claim may be handed guarded input for: the ones it named, and only if it declared the guard."""
    if not declares_guard(input_guards) or not isinstance(runtimes, list):
        return []
    return sorted({r for r in runtimes if isinstance(r, str) and r})


def is_edge(value, minimum: int) -> bool:
    return type(value) is int and minimum <= value <= MAX_SAFE_INTEGER


def ready_edge(activity) -> tuple[str, int] | None:
    """(lifetime, edge) from a frame's `activity` when it says the prompt became ready, else None. A malformed one says
    nothing: the frame still carries its liveness."""
    if not isinstance(activity, dict) or activity.get("inputReady") is not True:
        return None
    lifetime, edge = activity.get("lifetime"), activity.get("readyEdge")
    return (lifetime, edge) if isinstance(lifetime, str) and lifetime and is_edge(edge, 1) else None


def _declarations(environment) -> dict:
    """{bridge id: guarded runtimes} for the environment's current machine; a previous owner's are not its host's."""
    stored = _json_loads_or(environment["input_guard_claim"], {})
    if not isinstance(stored, dict) or stored.get("machineId") != (environment["machine_id"] or ""):
        return {}
    bridges = stored.get("bridges")
    return bridges if isinstance(bridges, dict) else {}


def guard_observation(environment, bridge_id: str, runtimes: list) -> str:
    """The stored declarations once a claim from `bridge_id` declared `runtimes`: one entry per bridge, so two bridges
    polling one environment do not overwrite each other."""
    bridges = {**_declarations(environment), bridge_id or "": list(runtimes)}
    return json.dumps({"machineId": environment["machine_id"] or "", "bridges": bridges}, sort_keys=True)


async def record_guard_claim(db, environment, bridge_id: str, runtimes: list) -> bool:
    """Keep what this claim declared for the environment's host. Says whether the stored observation changed; the
    caller holds the write lock and commits."""
    observation = guard_observation(environment, bridge_id, runtimes)
    if observation == environment["input_guard_claim"]:
        return False
    await db.execute("UPDATE environments SET input_guard_claim = ? WHERE id = ?", (observation, environment["id"]))
    return True


async def host_guards(db, terminal) -> bool:
    """True only when `terminal`'s bridge, on its last claim from the environment's current machine, declared the guard
    for the console's runtime. Another bridge's claim, a previous machine's, or none yet, is not a declaration."""
    environment = await (await db.execute(
        "SELECT machine_id, input_guard_claim FROM environments WHERE id = ?", (terminal["environment_id"],))).fetchone()
    if not environment:
        return False
    runtimes = _declarations(environment).get(terminal["bridge_id"] or "")
    return isinstance(runtimes, list) and str(terminal["runtime"] or "") in runtimes


async def published_lifetime_of(db, agent_id: str) -> tuple[bool, str | None]:
    """(known, lifetime): the one lifetime the agent's host publishes now (None: it runs nowhere), or known=False when
    no fresh state, or more than one lifetime, says which. Read from the agent's machine, as the operational view does."""
    agent = await (await db.execute("SELECT machine_id FROM agents WHERE id = ?", (agent_id,))).fetchone()
    machine = str(agent["machine_id"] or "").strip() if agent else ""
    if not machine:
        return False, None
    try:
        return True, published_lifetime(machine, agent_id, state_mirror.mirror.view(), state_mirror.clock())
    except HTTPException:
        return False, None


async def bound_lifetime(db, agent_id: str, console) -> str:
    """The lifetime the host's attach receipt bound to `console`, or "" when there is none to bind: no receipt (a
    console the lifecycle queue did not start), one for another terminal, session, environment, bridge or agent, or a
    lifetime that is not the single one the host publishes now."""
    launch = await (await db.execute(
        "SELECT l.*, r.agent_id FROM lifecycle_launches l JOIN agent_lifecycle_requests r ON r.id = l.request_id"
        " WHERE l.terminal_id = ?", (console["id"],))).fetchone()
    receipt = _json_loads_or(launch["attachment_json"], {}) if launch else {}
    lifetime = receipt.get("lifetime") if isinstance(receipt, dict) else None
    bound = (launch is not None and isinstance(lifetime, str) and lifetime
             and receipt.get("terminalId") == console["id"]
             and (launch["session_id"], launch["environment_id"], launch["bridge_id"], launch["agent_id"])
             == (console["session_id"], console["environment_id"], console["bridge_id"] or "", agent_id)
             and console["agent_id"] == agent_id)
    if not bound:
        return ""
    known, published = await published_lifetime_of(db, agent_id)
    return lifetime if known and published == lifetime else ""


async def stop_owed(db, terminal_id: str) -> bool:
    """A stop for this console that is pending or claimed: it wins over anything typed into it."""
    marks = ", ".join("?" for _ in OPEN_STATUSES)
    row = await (await db.execute(
        f"SELECT 1 FROM terminal_controls WHERE terminal_id = ? AND action = 'stop' AND status IN ({marks}) LIMIT 1",
        (terminal_id, *OPEN_STATUSES))).fetchone()
    return row is not None


async def queue_guarded_input(db, terminal, *, agent_id: str, caller: str, text: str, lifetime: str, purpose: str) -> str:
    """Queue `text` for `terminal` behind the idle guard for `agent_id`'s `lifetime`, audited as `caller`'s. The caller
    commits."""
    body = json.dumps({"text": text, "guard": {"version": GUARD_VERSION, "agentId": agent_id, "lifetime": lifetime,
                                               "require": "idle"}}, separators=(",", ":"))
    control_id = await _append_terminal_control(
        db, terminal_id=terminal["id"], environment_id=terminal["environment_id"],
        bridge_id=terminal["bridge_id"] or "", action=GUARDED_INPUT, requested_by=caller, body=body)
    await _append_terminal_event(db, terminal["id"], "agent_console_input", json.dumps(
        {"from": caller, "controlId": control_id, "bytes": len(text), "purpose": purpose, "guard": GUARD_VERSION}))
    return control_id
