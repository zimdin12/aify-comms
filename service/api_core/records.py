"""Domain record -> API dict serializers. PURE — no database, no router.

Layer-0 slice of the v0.5.4 decomposition. Deliberately NOT folded into
`api_core/serialization.py`: that module holds primitives (json parsing, text clipping, timestamp
keys, machine-id normalisation) and has no domain dependencies. These three map a DB row onto the
shape the API returns, and `_environment_record_to_dict` needs `environment_effective_status` — a
domain rule. Putting them together would hand the primitives module a domain dependency it has no
reason to carry, and blur what either module is for.

Kept separate for the same reason `terminal_diagnostics.py` is separate: a module you can describe
in one sentence is one you can test in isolation.
"""

from __future__ import annotations

import json
from typing import Any, Optional

from service.secret_redaction import redact_config, redact_secrets
from service.api_core.terminal_tail_buffer import current_seq, current_tail
from service.api_core.capabilities import _row_capabilities
from service.api_core.native_fork import supports_native_fork
from service.api_core.liveness import _agent_wake_mode
from service.api_core.runtime import _normalize_runtime, _normalize_session_mode
from service.api_core.serialization import _json_loads_or
from service.api_core.workspace import add_fix, launch_host, outside_launch_roots
from service.api_core import operational_view
from service.reconcilers.status_cache import _live_state_get
from service.usage_cache import usage_get, usage_source_of
from service.env_status import (
    BRIDGE_STAMP_FRESH as _BRIDGE_STAMP_FRESH,
    bridge_stamp_state as _bridge_stamp_state,
    environment_effective_status as _environment_effective_status,
)
import re

from service.api_core.dispatch_text import (
    _MERGED_DISPATCH_HEADER,
    _pending_dispatch_count,
)
from service.api_core.reply_contract import (
    _dispatch_reply_pending,
    _dispatch_reply_state,
)
from service.api_core.code_currency import code_currency
from service.api_core.serialization import _dedupe_preserve, _row_require_reply



def _roots_outside_launch(row, metadata: dict[str, Any]) -> list[dict[str, str]]:
    """The service-side roots aify-env's reported `launchRoots` do not contain, each with the command that adds it ("" when
    there is none) and the sentence saying what to do (workspace.add_fix, the note's own); none when it reported none.
    Judged on the same host facts as the note."""
    roots = [r for r in _json_loads_or(row["cwd_roots"], []) if isinstance(r, str) and r.strip()]
    host = launch_host(row, metadata)
    entries = []
    for root in roots:
        if outside_launch_roots(root, host):
            add, fix = add_fix(root, host)
            entries.append({"root": root, "add": add, "fix": fix})
    return entries


def _environment_record_to_dict(row, *, offline_seconds: int = 90, definitions: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    status = _environment_effective_status(row, offline_seconds=offline_seconds)
    runtimes = _json_loads_or(row["runtimes"], [])
    metadata = _json_loads_or(row["metadata"], {})
    normalized_runtimes = []
    for runtime in runtimes:
        if not isinstance(runtime, dict):
            continue
        normalized_runtimes.append({**runtime, "modes": ["managed-warm"]})
    terminal = bool(metadata.get("terminal"))
    pty = bool(metadata.get("pty"))
    terminal_runtimes = metadata.get("terminalRuntimes") if isinstance(metadata.get("terminalRuntimes"), list) else []
    claim_state = _bridge_stamp_state({"metadata": metadata})
    return {
        "id": row["id"],
        "label": row["label"] or row["id"],
        "machineId": row["machine_id"] or "",
        "os": row["os"] or "",
        "kind": row["kind"] or "",
        "bridgeId": row["bridge_id"] or "",
        "bridgeVersion": (row["bridge_version"] if "bridge_version" in row.keys() else "") or "",
        "launcherVersion": (row["launcher_version"] if "launcher_version" in row.keys() else "") or "",
        "launcherRegistryFingerprint": (
            row["launcher_registry_fingerprint"]
            if "launcher_registry_fingerprint" in row.keys() else ""
        ) or "",
        "cwdRoots": _json_loads_or(row["cwd_roots"], []),
        # WHICH OF THOSE ROOTS THIS HOST'S aify-env WILL NOT START WORK IN, by the rule the misconfigured note uses
        # (workspace.py). The dashboard draws this verdict instead of carrying a third copy of the containment rule.
        "rootsOutsideLaunch": _roots_outside_launch(row, metadata),
        "runtimes": normalized_runtimes,
        "terminal": terminal,
        "pty": pty,
        "terminalRuntimes": terminal_runtimes,
        "status": status,
        # CAN A SPAWN BE CLAIMED HERE -- a DIFFERENT question from `status`, and every caller that
        # confused them shipped the same defect. `status` and `lastSeen` are refreshed by aify-env
        # ADVERTISING the host; claiming needs something offering to run work, which `/spawn` reads
        # from `metadata.bridgeLastSeen`. Measured 2026-09-02: a row read `online, lastSeen
        # 17:26:41Z` beside a `bridgeLastSeen` from the previous day, and the dashboard, the MCP
        # tool and the doctor all reported it ready while `/spawn` refused six times and was right.
        #
        # DERIVED HERE SO NOBODY DERIVES IT AGAIN. The doctor and `comms_envs` each grew their own
        # copy of this rule and each got it wrong once; a field on the row the caller already has is
        # the only version that cannot drift. `state` carries all four answers rather than a
        # boolean, because a caller must be able to tell "stopped" (start a claimer) from
        # "unreadable" (the row is corrupt) from "no stamp" (this service resolves that against
        # `bridge_instances`, so a listing genuinely cannot answer it).
        # NOT `offline_seconds`: that is the operator's ageing window for the ADVERTISEMENT, and
        # `/spawn` judges a claimer by `SPAWN_CLAIMER_FRESH_SECONDS`. Passing the caller's number
        # here would let a raised setting make this field say claimable while the endpoint refuses --
        # the drift this field exists to remove, reintroduced through the field itself.
        # IS THIS ENVIRONMENT RUNNING THE CODE ON ITS OWN DISK -- the question `bridge-current`
        # used to answer before v0.6.1 retired the tier that reported a build of this repo. The
        # advertiser sends two identities computed the same way and this compares them, so the
        # dashboard reads a verdict rather than reimplementing the comparison in a browser bundle.
        # Three states, never a boolean: `unknown` is the ordinary case mid-upgrade, which is
        # exactly when somebody is reading this, and it must not collapse into `current`.
        "codeCurrency": code_currency(metadata),
        "spawnClaim": {
            "state": claim_state,
            "canClaim": claim_state == _BRIDGE_STAMP_FRESH,
            "bridgeLastSeen": str(metadata.get("bridgeLastSeen") or ""),
        },
        "metadata": metadata,
        "registeredAt": row["registered_at"] or "",
        "lastSeen": row["last_seen"] or "",
        # WHETHER THIS HOST STILL PUSHES ITS AGENT DEFINITIONS (P0 C11), from `definition_freshness`; null
        # when no store pushes from it, or from a route that does not read the stores (only the list does).
        "definitions": definitions,
    }


def _agent_session_to_dict(row) -> dict[str, Any]:
    keys = set(row.keys())
    raw_owner_mode = str(row["owner_mode"] if "owner_mode" in keys else "").strip()
    session_mode = str(row["mode"] or "").strip().lower()
    if raw_owner_mode in {"resident", "console"}:
        owner_mode = raw_owner_mode
    elif session_mode == "resident":
        owner_mode = "resident"
    else:
        owner_mode = raw_owner_mode or "managed"
    owner_bridge_id = str(row["owner_bridge_id"] if "owner_bridge_id" in keys else "").strip()
    terminal_id = str(row["terminal_id"] if "terminal_id" in keys else "").strip()
    terminal_status = str(row["terminal_status"] if "terminal_status" in keys else "").strip()
    terminal_command = str(row["terminal_command"] if "terminal_command" in keys else "").strip()
    terminal_workspace = str(row["terminal_workspace"] if "terminal_workspace" in keys else "").strip()
    return {
        "id": row["id"],
        "agentId": row["agent_id"],
        "environmentId": row["environment_id"],
        "runtime": row["runtime"],
        "workspace": row["workspace"] or "",
        "mode": row["mode"] or "managed-warm",
        "ownerMode": owner_mode,
        "ownerBridgeId": owner_bridge_id,
        "terminalId": terminal_id,
        "terminalStatus": terminal_status,
        "terminalCommand": terminal_command,
        "terminalWorkspace": terminal_workspace,
        "terminal": {
            "id": terminal_id,
            "status": terminal_status,
            "command": terminal_command,
            "workspace": terminal_workspace,
            "ownerMode": owner_mode,
            "ownerBridgeId": owner_bridge_id,
        },
        # GUARDED like `argv` and `exit_code` above: several SELECTs are narrower than the table,
        # and a bare subscript on a column they did not fetch raises rather than defaulting.
        "processId": row["process_id"] or "",
        "sessionHandle": row["session_handle"] or "",
        "appServerUrl": row["app_server_url"] or "",
        "spawnSpecId": row["spawn_spec_id"] or "",
        "spawnRequestId": row["spawn_request_id"] or "",
        "supportsNativeFork": supports_native_fork(row["runtime"]),
        "capabilities": _json_loads_or(row["capabilities"], {}),
        "telemetry": _json_loads_or(row["telemetry"], {}),
        "status": row["status"] or "",
        "startedAt": row["started_at"] or "",
        "lastSeen": row["last_seen"] or "",
        "endedAt": row["ended_at"] or "",
    }


def _decoded_argv(raw: Any) -> list[str]:
    """A stored argv as a list of strings, or [] for anything that is not one.

    NEVER RAISES. A terminal fetch must not fail over an advisory field -- the same rule the role field
    follows one function along. A database predating the migration has no column at all, and a value
    that is valid JSON but not an array of strings is as unusable as one that is not JSON.
    """
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(part) for part in parsed]


def _terminal_session_to_dict(row) -> dict[str, Any]:
    keys = set(row.keys())
    return {
        "id": row["id"],
        "sessionId": row["session_id"],
        "agentId": row["agent_id"],
        "environmentId": row["environment_id"],
        "bridgeId": row["bridge_id"] or "",
        "runtime": row["runtime"],
        "workspace": row["workspace"] or "",
        "command": row["command"] or "",
        # v0.6 Phase 8: the launch as a list, beside the string it joins to. Empty means "no structural
        # form here", which every consumer already has to handle -- an operator-supplied command has
        # none, because splitting a human's shell string is the parse this design avoids.
        "argv": _decoded_argv(row["argv"] if "argv" in keys else ""),
        # THE LIVE PAIR, OR THE ROW'S PAIR, NEVER ONE OF EACH. The lazy tail writes `output` and
        # `output_seq` to the row together, once a second; this responder is read continuously. A
        # client seeded with live content and a row seq sees its next frame as a gap and resyncs,
        # which is the repaint storm the lazy-tail change introduced. Both come from the same place.
        "output": current_tail(str(row["id"]), (row["output"] if "output" in keys else "") or ""),
        "outputSeq": current_seq(str(row["id"]), (row["output_seq"] if "output_seq" in keys else 0) or 0),
        "cols": int((row["cols"] if "cols" in keys else 0) or 0),
        "rows": int((row["rows"] if "rows" in keys else 0) or 0),
        "status": row["status"] or "",
        "requestedBy": row["requested_by"] or "",
        # THE OS PID, and it was in the table and on NO response. `terminal_sessions.process_id`
        # has always held it -- 99 of 103 rows numeric, measured 2026-08-28 -- and this serialiser
        # is what every consumer of a terminal gets: `GET /terminals/{id}`, the console payloads,
        # the virtual-terminal ensure. None of them carried it, so nothing outside the database
        # could match a terminal against a process actually running on a host.
        #
        # That is the missing half of the reconciliation the operator asked for: aify-env reports
        # `pid` per process, and until this line there was nothing to compare it to.
        # GUARDED like `argv` and `exit_code` below: several SELECTs are narrower than the table,
        # and a bare subscript on a column they did not fetch raises rather than defaulting. Found
        # by 33 red tests, after an unanchored edit put the guard on the OTHER serialiser instead.
        "processId": (row["process_id"] if "process_id" in keys else "") or "",
        "createdAt": row["created_at"] or "",
        "updatedAt": row["updated_at"] or "",
        "stoppedAt": row["stopped_at"] or "",
        "error": redact_secrets(row["error"] or ""),
        # HOW IT ENDED, and it was missing from this serialiser for a day. The columns landed on
        # 2026-08-26 with a producer and a writer, and `GET /agents/{id}/console` reads them -- but
        # THIS is the terminal record every other consumer gets: `GET /terminals/{id}`, the console
        # start/stop payloads, the virtual-terminal ensure, the session-ops rows the dashboard
        # renders. All of them said `status: "stopped"` and nothing more, so the operator asking why
        # an agent died in the UI got the same silence the column was added to end.
        #
        # `exitCode` is passed through, NEVER defaulted: NULL means nobody reported one and 0 means
        # a clean exit, and `or 0` would turn the first into the second -- the exact collapse this
        # column exists to prevent. `"exit_code" in keys` guards the narrower SELECTs, the same way
        # `argv` above does.
        "exitCode": (row["exit_code"] if "exit_code" in keys else None),
        "exitSignal": str((row["exit_signal"] if "exit_signal" in keys else "") or ""),
    }


# v0.5.4: `_serialize_dispatch_run_row` arrived from `routers/dispatch_messages/dispatch.py`. It is a
# row-to-payload function like every other one here, and it was in a 1,725-line router only because
# that is where its two callers live. It could not leave until the reply-state family got real owners
# one slice earlier — it reads `_dispatch_reply_state`, `_dispatch_reply_pending`,
# `_pending_dispatch_count` and `_MERGED_DISPATCH_HEADER`, all of which were reachable then only
# through a SIBLING ROUTER module, which would have made this leaf import upward.

def _serialize_dispatch_run_row(row, *, blocked_by=None, include_body: bool = False, include_events=None, include_controls=None) -> dict[str, Any]:
    body_text = str((row["body"] if row and "body" in row.keys() else "") or "")
    merged_from_agents = []
    if body_text.startswith(_MERGED_DISPATCH_HEADER):
        merged_from_agents = _dedupe_preserve(
            match.group(1).strip()
            for match in re.finditer(r"^From:\s*(.+)$", body_text, flags=re.MULTILINE)
            if match.group(1).strip()
        )
    payload = {
        "id": row["id"],
        "messageId": row["message_id"],
        "from": row["from_agent"],
        "originalFrom": row["from_agent"],
        "targetAgentId": row["target_agent"],
        "status": row["status"],
        "mode": row["dispatch_mode"],
        "executionMode": row["execution_mode"] or "managed",
        "runtime": row["runtime"] or "",
        "claimBridgeId": row["claim_bridge_id"] or "",
        "requestedRuntime": row["requested_runtime"] or "",
        "subject": row["subject"],
        "summary": row["summary"] or "",
        "error": redact_secrets(row["error_text"] or ""),
        "resultMessageId": row["result_message_id"] or "",
        "requireReply": _row_require_reply(row),
        "queueIfBusy": bool(row["queue_if_busy"]),
        "steerIfBusy": bool(row["steer_if_busy"]),
        "replyState": _dispatch_reply_state(row),
        "replyPending": _dispatch_reply_pending(row),
        "requestedAt": row["requested_at"],
        "claimedAt": row["claimed_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "blockedByActiveRun": blocked_by,
    }
    if len(merged_from_agents) > 1:
        payload["from"] = "multiple"
        payload["mergedFromAgents"] = merged_from_agents
        payload["mergedDispatchCount"] = _pending_dispatch_count(body_text)
    if include_body:
        payload.update(
            {
                "type": row["message_type"],
                "body": row["body"],
                "priority": row["priority"],
                "inReplyTo": row["in_reply_to"],
                "externalThreadId": row["external_thread_id"] or "",
                "externalTurnId": row["external_turn_id"] or "",
            }
        )
    if include_events is not None:
        payload["events"] = include_events
    if include_controls is not None:
        payload["controls"] = include_controls
    return payload

# Legacy raw agents.status values that predate the proof-based 6-status vocabulary. The
# bridge heartbeat still stamps agents.status='active', and older DBs may carry 'idle'/
# 'stale' rows; if a live_state row is ever missing, that raw value must NOT leak to the UI
# as a non-canonical status. 'stale' was a time-decay state removed 2026-06-18 — any lingering
# row normalizes to 'offline' (the proof-based engine never writes it; the cleanup writer that
# used to stamp it was removed in the same pass).
_LEGACY_RAW_STATUS_TO_CANONICAL = {"active": "online", "idle": "online", "stale": "offline"}

def _row_status_note(row) -> str:
    if not row or "status_note" not in row.keys():
        return ""
    return str(row["status_note"] or "").strip()


def _status_with_dispatch(status: str, dispatch_state: Optional[dict[str, Any]]) -> str:
    """Row 5 of the operational view on a path that holds a word and the dispatch state (0.9.8 switch, plan page 3:
    "promotion, row 5, is applied inside the view, so it holds on every path").

    Only an actively RUNNING run promotes, never a merely claimed one, and only a word the view's row 5 names
    (`operational_view.PROMOTABLE_WORDS`: online, shell, starting, available). `unknown` is not among them: before the
    switch a running run promoted an unknown word to `working`, which is reading a delivery as aify-env's word.
    """
    if not dispatch_state:
        return status
    active = dispatch_state.get("activeRun") or {}
    return operational_view.promoted(status, active.get("status") == "running")


def _cached_last_known(row, status: str):
    if status != "unknown":
        return None
    try:
        return (_live_state_get(str(row["id"])) or {}).get("last_known")
    except Exception:
        return None


def herdr_space_of(row) -> bool:
    """Whether a managed agent is started with a herdr space. A row predating the column shows one."""
    value = row["herdr_space"] if row is not None and "herdr_space" in row.keys() else None
    return True if value is None else bool(int(value))


def _agent_record_to_dict(row, status: str, unread: int, dispatch_state: Optional[dict[str, Any]] = None, *, live_reason: Optional[str] = None, outbound: Optional[dict[str, Any]] = None):
    runtime = _normalize_runtime(row["runtime"] or "generic")
    session_mode = _normalize_session_mode(row["session_mode"] or "resident")
    # live_reason is the served note from the in-memory cache (switched_view.served_note), and an EMPTY one is the
    # answer: the row's status note records the last event written to the row ("Session handle set by
    # bridge-heartbeat."), not why the agent has its word, so it is read only where no cache note exists at all
    # (the legacy/JOIN paths). The operator's own note beside their stop comes through served_note (0.9.9 S3a).
    status_note = str(
        live_reason if live_reason is not None
        else ((row["live_reason"] if "live_reason" in row.keys() else "") or _row_status_note(row)) or ""
    ).strip()
    base_status = str((row["live_status"] if "live_status" in row.keys() else "") or status or row["status"] or "idle").strip()
    # `ready` is an internal bridge/controller readiness bit. Keep it out of
    # the public agent taxonomy so operators see one idle-live state: online.
    if base_status.lower() == "ready":
        base_status = "online"
    # Never surface a legacy raw status (e.g. heartbeat-stamped 'active') as-is.
    base_status = _LEGACY_RAW_STATUS_TO_CANONICAL.get(base_status.lower(), base_status)
    effective_status = _status_with_dispatch(base_status, dispatch_state)
    # Usage/quota (2026-06-26): bind the agent to a quota pool (explicit override in
    # runtime_config.usageSource, else derived from runtime) and merge that pool's live
    # remaining %% from the in-memory usage cache. Advisory only — never gates anything.
    _rc_for_usage = _json_loads_or(row["runtime_config"], {}) if "runtime_config" in row.keys() else {}
    _usage_source = usage_source_of(runtime, _rc_for_usage)
    _pool = usage_get(_usage_source) if _usage_source else None
    return {
        "role": row["role"],
        "name": row["name"],
        "cwd": row["cwd"],
        "model": row["model"],
        "description": (row["description"] if "description" in row.keys() else "") or "",
        "instructions": row["instructions"],
        "status": effective_status,
        # A7: beside `unknown`, the word comms showed for the last record it applied and that record's application time
        # ({status, appliedAt}), as the switched view cached it; None for every other word.
        "lastKnown": _cached_last_known(row, effective_status),
        "statusRaw": effective_status,
        "statusNote": status_note,
        "registeredAt": row["registered_at"],
        "lastSeen": row["last_seen"],
        "unread": unread,
        "runtime": runtime,
        "usageSource": _usage_source or "",
        "poolWeeklyPctLeft": ((_pool.get("weekly") or {}).get("left_pct") if _pool else None),
        "poolSeverity": ((_pool.get("severity") if _pool else None) or ""),
        "quotaCritical": bool(_pool and _pool.get("severity") == "critical"),
        "machineId": row["machine_id"] or "",
        "launchMode": row["launch_mode"] or "detached",
        "sessionMode": session_mode,
        "wakeMode": _agent_wake_mode(row),
        "sessionHandle": row["session_handle"] or "",
        # Sticky session identity (governance, 2026-05-30): a non-empty
        # pendingSessionId means the agent reported an in-session id different
        # from its persisted handle; delivery still targets sessionHandle and
        # the dashboard shows a `session-changed` badge with Confirm/Keep
        # actions until the operator resolves it.
        "pendingSessionId": (row["pending_session_id"] if "pending_session_id" in row.keys() else "") or "",
        "sessionChanged": bool((row["pending_session_id"] if "pending_session_id" in row.keys() else "") or ""),
        "managedBy": row["managed_by"] or "",
        "capabilities": _row_capabilities(row),
        "runtimeConfig": redact_config(_json_loads_or(row["runtime_config"], {})),
        "runtimeState": redact_config(_json_loads_or(row["runtime_state"], {})),
        "dispatchState": dispatch_state or {"hasActiveRun": False, "activeRun": None, "queuedRuns": 0},
        # What this agent last PRODUCED. Every other field here answers about inbound traffic or
        # registration liveness; see _get_outbound_activity_map for the false "silent lane" claim
        # that absence caused. Empty dict when unknown — never a fabricated timestamp.
        "outbound": outbound or {},
        "favorited": bool(int((row["favorited"] if "favorited" in row.keys() else 0) or 0)),
        "herdrSpace": herdr_space_of(row),
        # Whether aify-env defines this agent: "defined", "withdrawn", or "" (never). The owner and
        # revision are on the list and detail routes (api_core/definition_records.py).
        "definitionState": str((row["definition_state"] if "definition_state" in row.keys() else "") or ""),
        # Dashboard rendering hint: resident sessions live in an
        # operator-launched terminal outside aify's PTY tracking — the
        # dashboard's "Start Console" button can't open or attach to
        # them, so the dashboard hides the button for these.
        #
        # READ BY `session-console.mjs`, which derived the same answer itself until 2026-08-27 and
        # left this field with no consumer anywhere in the repo. The sentence above said the
        # dashboard "should" hide the button, and nothing made it so — the field was computed on
        # every request and dropped. Its own derivation also folded an unknown mode the other way,
        # offering a console that cannot attach; this value is the one that fails closed.
        # Managed sessions have either a real wrapper PTY OR a
        # synthesized virtual rpc terminal — Console attaches to either.
        "consoleAvailable": session_mode != "resident",
    }
