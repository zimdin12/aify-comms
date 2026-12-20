"""Guarded input (#74): bytes a host writes only while the agent is idle at the prompt of the lifetime that asked.

A compaction an agent asks for itself is typed when its turn ends. Comms can see that the turn ended; only the host
can see that no new turn began between that sight and the write. So the command goes out as a `guarded-input`
control whose body names the guard, and the host checks it and writes in one step:

  {"text": "/compact\\r", "guard": {"version": 1, "agentId": "...", "lifetime": "...", "require": "idle"}}

A host declares the guard versions it checks on each terminal-control claim (`inputGuards`). A control of this action
is handed only to a claim that declared its version, so a host from before it never receives one, as input or at all.
Nothing here downgrades it to plain input.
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


def declares_guard(input_guards) -> bool:
    """Only the exact integer version: `True == 1` and `1.0 == 1` in Python, and neither is a declaration."""
    return isinstance(input_guards, list) and any(type(v) is int and v == GUARD_VERSION for v in input_guards)


def _declarations(environment) -> dict:
    """{bridge id: declared versions} for the environment's current machine; a previous owner's are not its host's."""
    stored = _json_loads_or(environment["input_guard_claim"], {})
    if not isinstance(stored, dict) or stored.get("machineId") != (environment["machine_id"] or ""):
        return {}
    bridges = stored.get("bridges")
    return bridges if isinstance(bridges, dict) else {}


def guard_observation(environment, bridge_id: str, input_guards) -> str:
    """The stored declarations once a claim from `bridge_id` declared `input_guards`: one entry per bridge, so two
    bridges polling one environment do not overwrite each other."""
    bridges = {**_declarations(environment), bridge_id or "": [GUARD_VERSION] if declares_guard(input_guards) else []}
    return json.dumps({"machineId": environment["machine_id"] or "", "bridges": bridges}, sort_keys=True)


async def record_guard_claim(db, environment, bridge_id: str, input_guards) -> bool:
    """Keep what this claim declared for the environment's host. Says whether the stored observation changed; the
    caller holds the write lock and commits."""
    observation = guard_observation(environment, bridge_id, input_guards)
    if observation == environment["input_guard_claim"]:
        return False
    await db.execute("UPDATE environments SET input_guard_claim = ? WHERE id = ?", (observation, environment["id"]))
    return True


async def host_guards(db, terminal) -> bool:
    """True only when `terminal`'s bridge declared this guard on its last claim from the environment's current machine.
    Another bridge's claim, a previous machine's, or none yet, is not a declaration."""
    environment = await (await db.execute(
        "SELECT machine_id, input_guard_claim FROM environments WHERE id = ?", (terminal["environment_id"],))).fetchone()
    if not environment:
        return False
    return declares_guard(_declarations(environment).get(terminal["bridge_id"] or ""))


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
    """The lifetime a request from `console` names, or "" when none can be bound to it: no single lifetime is published,
    or no report carrying it was applied after the console started, so it may be the replaced process's. Stamps have
    second resolution, so one in the console's own second is not after it."""
    known, lifetime = await published_lifetime_of(db, agent_id)
    if not known or not lifetime:
        return ""
    started = str(console["created_at"] or "")
    agent = await (await db.execute("SELECT machine_id FROM agents WHERE id = ?", (agent_id,))).fetchone()
    machine = str(agent["machine_id"] or "").strip() if agent else ""
    since = any(
        str(publisher.data_applied_at or "") > started
        for (mid, _instance), publisher in state_mirror.mirror.view().items() if mid == machine
        for row in publisher.rows if row.agent_id == agent_id and row.lifetime == lifetime)
    return lifetime if started and since else ""


async def published_state(db, agent_id: str) -> str:
    """What the agent's host publishes about it, without the parts that change on every report (a turn's age), so two
    reports of the same state read the same."""
    rows = await (await db.execute(
        "SELECT s.instance, s.record_json FROM agent_state_rows s JOIN agents a ON a.machine_id = s.machine_id"
        " WHERE a.id = ? AND s.agent_id = ? ORDER BY s.instance", (agent_id, agent_id))).fetchall()
    records = []
    for row in rows:
        record = _json_loads_or(row["record_json"], {})
        if isinstance(record, dict) and isinstance(record.get("turn"), dict):
            record = {**record, "turn": {k: v for k, v in record["turn"].items() if k != "ageMs"}}
        records.append([row["instance"], record])
    return json.dumps(records, sort_keys=True, separators=(",", ":"))


async def stop_owed(db, terminal_id: str) -> bool:
    """A stop for this console that is pending or claimed: it wins over anything typed into it."""
    marks = ", ".join("?" for _ in OPEN_STATUSES)
    row = await (await db.execute(
        f"SELECT 1 FROM terminal_controls WHERE terminal_id = ? AND action = 'stop' AND status IN ({marks}) LIMIT 1",
        (terminal_id, *OPEN_STATUSES))).fetchone()
    return row is not None


async def queue_guarded_input(db, terminal, *, caller: str, text: str, lifetime: str, purpose: str) -> str:
    """Queue `text` for `terminal` behind the idle guard for `caller`'s `lifetime`, and audit it. The caller commits."""
    body = json.dumps({"text": text, "guard": {"version": GUARD_VERSION, "agentId": caller, "lifetime": lifetime,
                                               "require": "idle"}}, separators=(",", ":"))
    control_id = await _append_terminal_control(
        db, terminal_id=terminal["id"], environment_id=terminal["environment_id"],
        bridge_id=terminal["bridge_id"] or "", action=GUARDED_INPUT, requested_by=caller, body=body)
    await _append_terminal_event(db, terminal["id"], "agent_console_input", json.dumps(
        {"from": caller, "controlId": control_id, "bytes": len(text), "purpose": purpose, "guard": GUARD_VERSION}))
    return control_id
