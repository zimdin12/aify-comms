"""
aify-comms v2 API — SQLite backend.
Drop-in replacement for api.py with identical endpoint signatures.
"""
import asyncio
import json
import math
import sys
import logging
import sqlite3
from collections import deque
import itertools
import re
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any, NamedTuple, Optional

from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.exceptions import RequestValidationError

# Per-agent wake-up events for comms_listen
_listen_events: dict[str, asyncio.Event] = {}

from pydantic import BaseModel
from service.config import get_config
from service.db import get_db, SQLITE_CLAIM_BUSY_TIMEOUT_MS
from service import longpoll
from service.usage_openai import collect_openai_pool
from service.terminal_diagnostics import (
    failure_tail as _terminal_failure_tail,
    meaningful_failure_line as _terminal_failure_line,
)
from service.terminal_snapshot import (
    render_snapshot as _render_terminal_snapshot,
    infer_source_width as _infer_terminal_source_width,
    feed_live_screen as _feed_live_terminal_screen,
    render_live_screen as _render_live_terminal_screen,
    resize_live_screen as _resize_live_terminal_screen,
    TERMINAL_MAX_COLS,
    TERMINAL_MAX_ROWS,
    drop_live_screen as _drop_live_terminal_screen,
)
from service.status_engine import apply_event, derive, StatusInputs, VALID_STATUSES
from service.dashboard_redirect import dashboard_url
from service.ntfy import notify_operator
from service.clock import now as _now
# v0.5 slice 1a. The status cache and the bridge reconcilers now live in their own module.
#
# FUNCTIONS are imported by name — safe, because a function object is never rebound. The CACHE DICT
# is deliberately NOT: `from ... import _LIVE_STATE_CACHE` would bind this module to whatever object
# existed at import time, and a later rebind in the owner would leave two dicts with reads and
# writes landing in different ones — silently. Reach it as `status_cache._LIVE_STATE_CACHE`.
# `service/tests/test_process_global_identity.py` fails the suite if that rule is broken.
from service.reconcilers import status_cache
from service.clock import iso_to_epoch as _iso_to_epoch
from service.env_status import environment_effective_status as _environment_effective_status
from service.reconcilers.status_cache import invalidate_agent_live_state as _invalidate_agent_live_state
# v0.5 slice 2: the spawn-lifecycle reconcilers moved to their own module.
from service.reconcilers.managed_workers import (
    _reconcile_managed_worker_hygiene,
    _repair_unusable_active_runs,
)
from service.reconcilers.dispatch_lifecycle import (
    _clear_turn_busy_for_dead_bridges,
    _close_orphaned_managed_runs,
    _close_steered_contracts_for_parent_run,
    _fail_stranded_delivered_reply_runs,
    _prune_orphaned_dispatch_runs,
    _sweep_unmirrored_failed_handoffs,
)
from service.reconcilers.dispatch_queue import (
    _close_reconcilable_delivered_runs,
    _reap_undeliverable_queued_runs,
    _replay_undelivered_channel_messages_on_env_recovery,
    _requeue_orphaned_claimed_runs,
    _reroute_orphaned_managed_channel_runs,
)
from service.reconcilers.terminal_runs import (
    _close_active_terminal_runs_for_terminal,
    _close_idle_claude_terminal_run_without_reply,
    _close_idle_pi_terminal_run_without_reply,
    _fail_pending_terminal_controls,
    _reconcile_ended_terminal_controls,
    _reconcile_stuck_terminal_and_session_rows,
)
from service.reconcilers.terminals import (
    _close_idle_virtual_rpc_workers,
    _prune_terminal_history,
    _reconcile_resurrected_managed_consoles,
    _reconcile_stale_managed_terminals_for_resident_agents,
)
from service.reconcilers.terminal_consistency import _repair_terminal_session_consistency
from service.reconcilers.sessions import (
    LIVE_SESSION_STATUSES,
    _compute_session_display_status,
    _reconcile_dead_session_status,
    _reconcile_duplicate_resident_sessions,
)
from service.reconcilers.spawn_lifecycle import (
    SPAWN_DEAD_TERMINAL_GRACE_SECONDS,
    _fail_orphaned_running_spawn_requests,
    _fail_running_spawns_superseded_by_current_session,
    _finalize_spawns_with_dead_terminals,
    _repair_spawn_requests_from_initial_dispatch_failures,
)
from service.reconcilers.status_cache import (
    BRIDGE_ORPHAN_STALE_SECONDS,
    _live_state_drop,
    _live_state_expire,
    _live_state_fresh,
    _live_state_get,
    _live_state_set,
    _prune_superseded_bridges,
    _reap_stale_orphan_bridges,
    stale_seconds_from_settings,
)
from service.usage_cache import usage_set, usage_all, usage_get, derive_usage_source, consumption_set, consumption_summary
from service.models import (
    AgentRegister, AgentStatusUpdate, AgentDescribeRequest, MessageSend, ClearRequest,
    ChannelCreate, ChannelMessage, ChannelJoin,
    AgentRuntimeStateUpdate, AgentSessionHandleUpdate, AgentSessionResolveRequest, AgentReadyUpdate, AgentSessionModeSwitchRequest, AgentResidentLostRequest, ConversationClearRequest, DispatchRequest, DispatchClaimRequest, DispatchRunUpdate,
    DispatchControlRequest, DispatchControlClaimRequest, DispatchControlUpdate,
    EnvironmentHeartbeat, EnvironmentControlRequest, EnvironmentControlClaim, EnvironmentControlUpdate, EnvironmentRootsUpdate,
    validate_model_shape,
    AgentEnvironmentAssignRequest, AgentRenameRequest, SpawnRequestCreate, SpawnRequestClaim, SpawnRequestUpdate, SessionControlRequest, AgentControlRequest,
    ConsoleStartRequest, TerminalControlRequest, TerminalControlClaim, TerminalControlUpdate, TerminalDeadReport, TerminalOutputRequest,
    VirtualTerminalEnsureRequest, AgentFavoriteUpdate, AgentConsoleInputRequest,
)

SAFE_NAME_RE = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._-]{0,127}$')
_WINDOWS_DRIVE_CWD_RE = re.compile(r"^[a-zA-Z]:/")
_WSL_DRIVE_CWD_RE = re.compile(r"^/mnt/[a-zA-Z](?:/|$)")
_CONTROL_ID_COUNTER = itertools.count()

logger = logging.getLogger("aify_comms.api_v2")


def validate_name(name: str, label: str = "name") -> None:
    if not SAFE_NAME_RE.match(name):
        raise HTTPException(status_code=400, detail=f"Invalid {label}: must be 1-128 alphanumeric chars, dots, hyphens, underscores.")


class JsonApiRoute(APIRoute):
    def get_route_handler(self):
        original_handler = super().get_route_handler()

        # Bounded retry on transient write-lock contention before surfacing a 503. busy_timeout
        # already lets SQLite spin on the lock for a few seconds; under a heavy concurrent-write
        # burst (e.g. many agents messaging during a test) a writer can still starve and raise
        # "database is locked", which previously 503'd and poisoned callers/tests. A lock error is
        # raised at BEGIN IMMEDIATE — before any commit — so re-running the handler is safe for the
        # atomic single-transaction writes this service uses; FastAPI caches the request body, so the
        # re-run re-reads it fine. Reads never take the write lock, so they never reach this path.
        _LOCK_RETRY_BACKOFFS = (0.1, 0.25, 0.5)

        async def custom_route_handler(request: Request):
            for attempt in range(len(_LOCK_RETRY_BACKOFFS) + 1):
                try:
                    return await original_handler(request)
                except (HTTPException, RequestValidationError):
                    raise
                except sqlite3.OperationalError as error:
                    message = str(error) or "database operation failed"
                    locked = "locked" in message.lower() or "busy" in message.lower()
                    if locked and attempt < len(_LOCK_RETRY_BACKOFFS):
                        await asyncio.sleep(_LOCK_RETRY_BACKOFFS[attempt])
                        continue  # the burst usually clears within a retry; absorb it, don't 503
                    status_code = 503 if locked else 500
                    logger.warning(
                        "DB OperationalError on %s %s after %d attempt(s): %s",
                        request.method, request.url.path, attempt + 1, message,
                    )
                    return JSONResponse(
                        status_code=status_code,
                        content={"ok": False, "error": f"Database temporarily unavailable: {message}"},
                    )
                except Exception as error:
                    # Never silently swallow an unexpected error into a tidy 500 —
                    # that is exactly what makes production incidents undebuggable.
                    logger.exception(
                        "Unhandled error on %s %s", request.method, request.url.path
                    )
                    return JSONResponse(
                        status_code=500,
                        content={"ok": False, "error": str(error) or error.__class__.__name__},
                    )

        return custom_route_handler


router = APIRouter(tags=["api"], route_class=JsonApiRoute)


def _is_lock_error(exc: BaseException) -> bool:
    """True for a transient SQLite contention error (`database is locked` / `busy`). Used by
    the read endpoints to skip their best-effort cache writes and serve cached data rather than
    503 — a SELECT never takes the write lock in WAL, so a read can always succeed."""
    message = str(exc or "").lower()
    return "locked" in message or "busy" in message




def _iso_from_ms(timestamp_ms: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0, int(timestamp_ms or 0)) / 1000))

def _shared_dir(request: Request) -> Path:
    try:
        d = Path(request.app.state.config.data_dir) / "shared_files"
    except Exception:
        d = Path("/data/shared_files")
    d.mkdir(parents=True, exist_ok=True)
    return d

_MANUAL_STATUSES = {"stopped"}

DEFAULT_SETTINGS = {
    "retention_days": 90,
    "max_messages_per_agent": 1000,
    "max_shared_size_mb": 500,
    "dashboard_refresh_seconds": 15,
    "rotation_enabled": True,
    # Proof-based status (2026-06-18): a single short liveness window replaces the old
    # idle_minutes(5)/offline_minutes(30) time-decay. Wrappers beat liveness every 30s, so
    # 90s = 3 missed beats cleanly separates "missed one" from "gone". No idle/stale decay.
    "agent_liveness_seconds": 90,
    "environment_offline_seconds": 90,
    # How long a SETTLED `offline` agent's status cache is trusted before the reconcile
    # sweep re-validates it. An offline agent only leaves that state via a cache-invalidating
    # event, so the hot read path need not re-derive it every poll (that was the `database is
    # locked` write-storm root cause, 2026-06-18). Bounds env-return lag in the rare no-event
    # case; recovery on any real agent event is immediate via invalidation.
    "agent_offline_revalidate_seconds": 180,
    # When a runtime reports (via bridge-heartbeat) a session id that DIFFERS from
    # the pinned handle and it is NOT owned by another live agent (a safe
    # self-change — e.g. claude compacted/restarted into a fresh session id),
    # auto-adopt the new id instead of parking it as `pending_session_id` and
    # waiting for a manual Confirm. Default ON: managed agents are single-owner,
    # so the drift is almost always a legit self-change, and parking it causes a
    # session-changed → stale-console-owner → recycle loop. The cross-agent
    # COLLISION guard runs BEFORE this and ALWAYS parks (never auto-stolen), so
    # turning this on cannot adopt a session id that belongs to another live agent.
    "auto_confirm_session_id": True,
    "reply_contracts_enabled": True,
    "reply_reminder_minutes": 10,
    "reply_reminder_repeat_minutes": 10,
    # Cap the number of reply reminders per unanswered require_reply run so an
    # owing agent is never nagged forever (runtime-agnostic governance). A
    # sane non-zero default bounds out-of-the-box behaviour; an operator can
    # set 0 to explicitly opt into unlimited reminders.
    "reply_reminder_max_count": 3,
    # Light-reminder cadence (operator decision 2026-07-02): reminders keep
    # firing (no backoff — loops must never stall), but only every Nth one is
    # the FULL teaching format; the ones in between are a one-line nudge that
    # still carries the reply anchor. With the default 3, reminders 1-2 are
    # light and 3 is full, 4-5 light, 6 full, ... 0 or 1 = every reminder full.
    "reply_reminder_full_every": 3,
    # After a delivered require_reply run has sat this long with no reply — well past the
    # reminder cycle (10/20/30 min) — its worker turn is presumed dead (model 429 / mid-turn
    # interrupt / stall). Reconcile FAILS it with a clear cause so it doesn't strand as
    # "delivered" forever (looking idle) and the sender gets a visible failure notice. 0 = off.
    "stranded_reply_fail_minutes": 45,
    "contract_stale_hours": 24,
    "active_run_stale_minutes": 30,
    # Tighter cleanup window for managed dispatches. Default 5 min.
    # A managed run with an empty claim_bridge_id that hasn't progressed
    # within this window is presumed orphaned — the bridge crashed
    # between claim and the controller's failure-PATCH, OR the failure
    # PATCH hit a transient connection error and was logged-but-lost.
    # Tuned tighter than the 30-min generic terminal window because
    # managed dispatches are typically per-turn and shouldn't linger.
    "active_managed_run_stale_minutes": 5,
    # Absolute wall-clock ceiling for a claimed/running managed run, applied
    # REGARDLESS of bridge liveness. Catches the case where the owning bridge
    # keeps heartbeating but the inner controller died without PATCHing the run
    # terminal — the bridge-liveness reaper above never fires, so the agent is
    # pinned `working` forever. Keyed on real staleness (no progress events +
    # started/claimed age) so genuinely-progressing runs are never aged out.
    "active_managed_run_wall_ceiling_minutes": 30,
    # WS3 Task 3.2 (2026-06-02): backstop for `queued` dispatch_runs that no
    # reaper otherwise covers. A queued run whose target has NO live claimer
    # (no fresh channel-sidecar AND no claiming bridge) and is older than this
    # is never deliverable — it would pile up to the buffer cap and hard-reject
    # future sends (buffer_full). After this window such a run is FAILED with an
    # actionable error and mirrored back to the sender. A queued run WITH a live
    # claimer is left alone (it will be claimed on the next poll). Default 180s
    # comfortably exceeds the claim poll cadence + lazy-autostart-on-claim spawn.
    "queued_run_backstop_seconds": 180,
    # WS4 Task 4.3: TTL before a TERMINAL dispatch_run whose endpoints have no
    # live owner (tombstoned/removed/unknown target AND from) is pruned. Keeps a
    # just-removed agent's recent audit history briefly, then GCs it so removed
    # agents and test teardown don't accrete dispatch_runs forever. Never touches
    # non-terminal runs or any run referencing a currently-live agent.
    "orphaned_dispatch_run_retention_hours": 24,
    "managed_claude_model": "",
    "managed_claude_effort": "high",
    # Retained for settings-response compatibility only. Prompt recognition
    # and confirmation belong to the bridge's cursor-verified rules layer.
    "console_auto_confirm_claude_dev_channels": True,
    # Retained for settings-response compatibility only. The bridge decides at
    # process start from AIFY_AUTO_CONFIRM_COMPACTION; it does not poll this
    # service setting. Dashboard Next therefore does not expose a no-op toggle.
    "console_auto_confirm_claude_compaction": True,
    "managed_terminal_backing_enabled": True,
    # Universal delivery-mode flag (operator's design):
    #   false (default, the target architecture) — managed dispatch
    #     uses each runtime's proper delivery channel:
    #       * managed claude: aify-comms-channel notifications (the
    #         claude-channel.js MCP server inside the wrapper PTY
    #         claims and emits notifications/claude/channel events).
    #       * managed codex/pi/opencode/hermes: native RPC adapters
    #         (createCodexController, createPiController, etc.) via
    #         executionModes=["managed"] /dispatch/claim polling.
    #         No PTY-input typing.
    #   true (legacy / opt-in escape hatch) — bridge writes the
    #     dispatch body directly into the wrapper PTY as a
    #     bracketed-paste terminal_control. Operator-visible Console
    #     pop-up. Used as a working baseline when channel/RPC
    #     delivery is misconfigured or under investigation.
    #
    # Earlier name was claude_managed_channel_only and gated only the
    # claude-channel split. The current name covers ALL managed
    # runtimes and inverts the polarity so the proper-delivery path
    # is the default.
    "insert_messages_via_console": False,
    # Reply contract for managed/delivered runs. The intended model is:
    # aify-comms message in -> reply OUT via comms_send(inReplyTo=...) (a tool
    # call the agent makes); genuinely-direct terminal input -> direct output.
    # The injected prompt always directs agents to reply with comms_send.
    # This flag only controls the fallback when an agent finishes a delivered
    # run WITHOUT sending an explicit reply:
    #   True  (B, safety-net) — the bridge auto-mirrors the run summary back to
    #          the sender so the human/teammate still gets something.
    #   False (A, strict)     — no auto-mirror; the run stays reply-owed and the
    #          missing reply is surfaced rather than fabricated from final text.
    # Default True preserves prior behavior; set False to enforce strict
    # comms_send-only replies.
    "managed_reply_capture_fallback": True,
    # Slices 1/2/4 (proactive wrapper-PTY at spawn-request completion).
    # When true AND managed_terminal_backing_enabled is also true, the
    # service eagerly launches the agent's wrapper PTY at spawn-request
    # transition to "running" — the console pre-exists by the time the
    # first dispatch arrives, no "console pop-up on first send" UI
    # symptom, and subsequent dispatches reuse via slice-3's
    # console-attach reuse + the existing dispatch _active_terminal_for_agent.
    # Default true for normal dashboard operation: terminal-backed managed
    # agents should have an operator-visible Console before the first turn
    # needs it. Roll back by flipping this false.
    "managed_pty_eager_spawn": True,                    # Plan 4 (2026-05-25): auto-spawn on dispatch; was False
    # Unified-backing refactor (2026-05-24): when set, managed dispatches for
    # the listed runtimes route through a *-aify wrapper PTY (mirror of how
    # managed claude already works via claude-channel.js inside claude-aify)
    # instead of through the bridge's native RPC adapters (CodexSession,
    # HermesSession, HermesManagedGatewaySession, PiSession). The wrapper's
    # in-process MCP bridge claims /dispatch/claim and delivers via the
    # wrapper's local backing. Dashboard Session Console renders the real
    # Ink TUI of the wrapper via xterm.js.
    #   false: existing native managed dispatch flow.
    #   true: eligible codex / hermes managed runs route via wrapper.
    #   ["hermes", "codex"]: per-runtime opt-in during rollout.
    # claude-code is always wrapper-backed (claude-channel.js); not gated.
    # pi is structurally excluded (omp single-client RPC + bridge-owned
    # mutex make the wrapper pattern impossible). pi managed stays on
    # the persistent PiSession synth-terminal path. See DECISIONS.md.
    "managed_via_wrapper": ["codex", "hermes"],  # wrapper-backed default for Codex/Hermes; was False
    # Auto-close persistent workers (virtual rpc terminals) that have
    # been idle for this many minutes. 0 disables (default). Operator
    # asked for this 2026-05-22: after sending a message the agent
    # comes online (worker spawns), but if no follow-up arrives within
    # the window the worker should close to free resources and reflect
    # the actual operational state (available). The reconciler checks
    # every cycle (60s) and only acts on workers with no in-flight
    # dispatch_runs.
    "worker_idle_close_enabled": False,
    "worker_idle_close_minutes": 0,
    "managed_codex_model": "",
    "managed_codex_effort": "high",
    "managed_pi_model": "",
    "managed_pi_effort": "",
    "resident_lease_seconds": 150,
    # Show dashboard controls for explicit resident<->managed ownership
    # switches. The wrappers still auto-detect at launch; this governs only
    # visibility of the manual override controls.
    "manual_session_mode": True,
    # (status_engine flag removed 2026-06-18: the proof-based event engine
    # service.status_engine.derive is now the ONE status authority.)
    "dashboard_title": "AIFY Comms",
    "dashboard_theme": "default",
    "dashboard_primary_color": "",
    "dashboard_secondary_color": "",
    "dashboard_tertiary_color": "",
}
_TERMINAL_MONOTONIC_STATUSES = {"stopping", "stopped", "failed", "lost", "ended", "completed", "cancelled"}
_TERMINAL_ACTIVE_STATUSES = {"starting", "attached", "running", "active", "idle"}
_RUNTIME_CONFIG_LIVE_KEYS = {
    "appServerUrl",
    "remoteAuthTokenEnv",
    "gatewayUrl",
    "gatewayTokenEnv",
    "channelEnabled",
}

_RUNTIME_ALIASES = {
    "claude": "claude-code",
    "claude-code": "claude-code",
    "claude_code": "claude-code",
    "codex": "codex",
    "hermes": "hermes",
    "hermes-agent": "hermes",
    "hermes_agent": "hermes",
    "oh-my-pi": "pi",
    "oh_my_pi": "pi",
    "opencode": "opencode",
    "omp": "pi",
    "pi": "pi",
    "pi-agent": "pi",
    "pi_agent": "pi",
    "generic": "generic",
}
_LAUNCHABLE_RUNTIMES = {"claude-code", "codex", "hermes", "opencode", "pi"}
_SESSION_MODES = {"resident", "managed"}
_DISPATCH_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_TERMINAL_END_STATUSES = {"stopped", "failed", "lost", "ended", "completed", "cancelled"}
# Deterministic, lowercase ordering of the SAME set, for SQL parameter binding. A set
# gives no ordering guarantee across builds and an inline literal list in a query is
# how the two managed-worker sweeps came to disagree about `degraded` (finding N7) —
# `test_terminal_status_sets_agree` fails the suite if these two ever diverge.
_TERMINAL_END_STATUSES_ORDERED = tuple(sorted(s.lower() for s in _TERMINAL_END_STATUSES))
_DISPATCH_ACTIVE_STATUSES = {"queued", "claimed", "running"}
_SPAWN_TERMINAL_STATUSES = {"running", "failed", "cancelled"}
_SESSION_DELETE_ALLOWED_STATUSES = {"stopped", "failed", "lost", "ended", "completed", "cancelled"}
# CLEAN history: finished AND nothing left to act on — the only rows GET /sessions hides by
# default. Deliberately NOT the same set as _SESSION_DELETE_ALLOWED_STATUSES above, and the
# difference is load-bearing (regression 2026-07-26, caught in review): "safe to eventually
# delete" is not "not worth showing".
#   * `stopped` is a session the OPERATOR stopped — Restart / Reset / Compact are precisely the
#     actions you take on it. `comms_restart` even falls back to `sessions[0]` on purpose so a
#     non-live session can be restarted; hiding `stopped` made it answer "no session to restart".
#   * `failed` / `lost` are crashed workers the operator may still restart or inspect.
# Hiding those three broke real consumers (comms_restart, comms_compact, the drawer's
# Restart/Reset/Compact buttons). Only a cleanly-finished session is pure history.
SESSION_CLEAN_HISTORY_STATUSES = {"ended", "completed", "cancelled"}
_TERMINAL_DELETE_ALLOWED_STATUSES = {"stopped", "failed", "lost", "ended", "completed", "cancelled"}
# A session whose spawn/run is in flight or live. "starting" is included so a
# spawn-in-progress is not marked offline merely because the environment bridge
# instance id rotated (same rationale as a running session surviving a bridge
# restart); genuine staleness is still caught by env-offline/heartbeat checks.
_LIVE_SESSION_STATUSES = {"starting", "running", "recovering", "restarting", "cli-takeover"}
ENDED_AGENT_SESSION_STATUSES = {
    "ended",
    "completed",
    "cancelled",
    "stopped",
    "failed",
    "lost",
}
_ENDED_AGENT_SESSION_STATUS_PARAMS = tuple(sorted(ENDED_AGENT_SESSION_STATUSES))
_ENDED_AGENT_SESSION_STATUS_PLACEHOLDERS = ", ".join("?" * len(_ENDED_AGENT_SESSION_STATUS_PARAMS))
# Terminal-session (terminal_sessions.status) end states: a managed session's
# backing console/worker is DEAD when its owning terminal row is in this set (or
# the terminal row is absent). Used by the new deriver + the dead-session
# reconcile case (a) to join the LIVE terminal truth instead of the frozen
# agent_sessions.terminal_status denorm.
TERMINAL_DEAD_STATUSES = {"failed", "stopped", "exited", "lost", "ended", "cancelled"}
# Terminal reached an end state (distinct from the transient "stopping").
_TERMINAL_DEAD_STATUSES = {"stopped", "failed", "lost", "ended", "completed", "cancelled"}
# A bridge-pushed turn_busy=1 is "working" only if refreshed within this
# window; the bridge re-sends true on every per-agent heartbeat during long
# turns (keep its cadence well under this).
#
# WS5 Task 5.2/5.3 (2026-06-02) — DEMOTED to a BACKSTOP. The PRIMARY off-`working`
# transition is now a real turn-END EVENT (POST /turn-end): claude's Stop hook,
# codex turn/completed + pi agent_end (native run terminal), and — newly — managed
# hermes observing its gateway session go idle (hermes-managed-host.js
# makeInFlightProbe → clearTurn). The event clears turn_busy=0 the instant a turn
# ends, so this window now ONLY fires when an end event is DROPPED. NOTE (2026-07-26):
# this is NO LONGER the claim-gate window. The delivery gates read the raw flag bounded
# by TURN_BUSY_BACKSTOP_SECONDS (_turn_busy_holds_delivery); this 120s value now only
# serves _turn_busy_state (reminder-loop busy definition). The
# STATUS staleness
# window is the longer TURN_BUSY_BACKSTOP_SECONDS so a missed end event self-heals
# at the single long wall-clock ceiling instead of flapping against the re-pulse
# cadence (the prior 120s-vs-45s race produced the false-working flap). Never key a
# re-arm of turn_busy on derived status — only the bridge sets it and only an event
# (or this backstop) clears it (anti-feedback-loop invariant).
TURN_BUSY_STALE_SECONDS = 120
# Console-working lease (2026-06-05): the managed-claude PTY spinner footer refreshes
# this lease every TERMINAL re-emit. When the dashboard Console is CLOSED, claude would
# otherwise go quiet on the PTY (it only re-emits its footer while actively rendered), so
# the bridge runs a ~4s repaint keepalive (terminal-runtime._armConsoleKeepalive) that
# SIGWINCHes the PTY to force a footer re-emit. The TTL spans that keepalive cadence — a
# small multiple of ~4s so a missed poke or two never drops `working`, yet it still
# self-expires within seconds of claude truly stopping. ADDITIVE only: OR'd into derived
# `working`, it never clears turn_busy.
CONSOLE_WORKING_LEASE_SECONDS = 20
# Analytics data-quality ceiling (2026-06-19). NOT a status timer — used only by the
# work-minutes analytics. Dispatch runs go queued→claimed→completed, and a run that is
# claimed but then abandoned/stuck is force-closed by a 24h reaper, leaving a completed row
# whose claimed→finished span is ~24h of NON-work. Counting COALESCE(started_at, claimed_at)→
# finished for those (a regression in 93f44df) inflated "working total" to absurd values
# (sc-architect showed 909h). A real worked span — even a long autonomous run — never
# approaches this; anything above it is a reaped/stuck run and contributes 0 worked minutes.
WORKED_SPAN_CEILING_SECONDS = 4 * 3600
# pure-event-status change #3 (2026-06-02): STATUS is now PURE-EVENT. The
# turn-START event sets turn_busy=1 → working; the turn-END event clears
# turn_busy=0 → idle, INSTANTLY (the /turn-end POST invalidates the live-status
# cache, so the transition does not wait on any timer). The seconds window is NO
# LONGER the deciding factor for STATUS.
#
# This LONG ceiling is the dropped-event SELF-HEAL ONLY — it catches a MISSED
# turn-end on a STILL-ALIVE agent (e.g. a claude Stop hook that didn't fire and
# whose transcript-detector backstop also somehow missed). It is NOT a primary
# transition: the event clears instantly, and the 60s reconcile + cache
# invalidation recompute, so a real dropped event self-heals at this single long
# wall-clock ceiling rather than flapping against any re-pulse cadence.
#
# The earlier 15-min-then-reverted-to-120s saga (commit 0fc84e6) collapsed this
# to 120s ONLY because the turn-END event was UNRELIABLE in live use, so the long
# window became the effective status window and idle agents showed `working`. That
# root cause is fixed by change #1 (the hook-independent transcript turn-END
# detector) + change #2 (liveness wins over turn_busy), so the long ceiling is
# now safe to restore: a missed Stop hook is caught by the detector in ~30s, and a
# dead worker is caught by the liveness lease — only a still-alive agent with BOTH
# event paths missed reaches this 30-min ceiling, which is exactly its purpose.
# ALSO the delivery gates' anti-strand bound (2026-07-26). The gates key on the RAW
# turn_busy flag so "explicit queue" means exactly "after this turn" (#236), and this
# ceiling is the single bound on that raw read — see _turn_busy_holds_delivery. Using
# the SAME ceiling as status is the invariant that matters: past it, derive() already
# reports the agent as not-in-turn, so delivery must not still be holding, or an
# abandoned flag strands queued work forever (and a target without `steer` goes
# permanently deaf).
#
# ANTI-FEEDBACK-LOOP: only a bridge/event sets turn_busy; only an event/this
# ceiling/the run-reply clear clears it. Status is NEVER read back to re-arm it.
TURN_BUSY_BACKSTOP_SECONDS = 30 * 60
# (TURN_END_GRACE_SECONDS removed 2026-06-19 — status is pure-event; the grace flap-absorber
# was deleted from both status paths and the flap is fixed at the bridge source.)
# Poll-load fix (2026-06-18): a settled `offline` agent's cached status only changes via an
# explicit cache-invalidating event (a returning heartbeat/turn/operator action all DELETE the
# row). Its refresh_after is otherwise `last_seen + liveness`, which is ANCIENT for a long-dead
# agent — so every roster poll re-derived + re-PERSISTED every offline agent, saturating SQLite's
# single writer (observed: 16/29 agents permanently expired -> sustained `database is locked`).
# Give offline a moderate future horizon so the hot read path serves cache; the reconcile sweep
# still re-validates each offline agent ~every interval (env-return safety), and recovery is
# immediate via invalidation. Tune via the agent_offline_revalidate_seconds setting.
OFFLINE_CACHE_REVALIDATE_SECONDS = 180
# A superseded env bridge polls env-control every ~3s, so it claims its stop
# within seconds. A `server:superseded-bridge` stop still pending well past this
# targets a bridge that never came back — drained on the next registration to
# keep environment_controls from growing one-row-per-restart (see the 2026-07-03
# accumulation that self-terminated fresh bridges).
SUPERSEDE_STOP_STALE_SECONDS = 300
# Runtimes with native managed adapters. Codex/Hermes may be promoted to the
# wrapper-backed channel path by managed_via_wrapper; otherwise these runtimes
# are claimed by the bridge's native controller. PTY-input is a legacy
# explicit opt-in only (insert_messages_via_console=true).
_NATIVE_MANAGED_RUNTIMES = {"codex", "pi", "opencode", "hermes"}
# Managed Claude uses a live Claude Code channel bridge. It is not a native
# managed runtime adapter and must not be claimed by the generic managed loop.
# Membership controls two distinct behaviors:
#   1. _agent_execution_mode (line 1063) returns 'channel' unconditionally for
#      these runtimes' managed dispatches — claude has no headless managed-run,
#      so all managed claude flows through claude-channel.js.
#   2. The PTY-spawn carve-outs at 9891/9917 fire only for these runtimes.
# Codex/hermes/pi support a real native managed-run path and must NOT be
# auto-routed to channel by membership alone — they route to channel ONLY when
# wrapper-backed (managed_via_wrapper setting includes codex/hermes; gate at
# line 1047). Pi stays native RPC. See _CHANNEL_CLAIM_RUNTIMES below for the
# claim-side whitelist.
_CHANNEL_MANAGED_RUNTIMES = {"claude-code"}
# Runtimes that route managed dispatches to execution_mode='channel' ONLY when
# the wrapper has set the channel-enabled runtime flag (runtime_config
# .channelEnabled, exported by the *-aify wrapper as AIFY_CHANNELS_ENABLED=1 —
# the SAME mechanism claude uses; see autoRegisterConfiguredAgent in
# mcp/stdio/server.js). This is the symmetric-with-claude delivery path: an
# channel-sidecar (for hermes: the `hermes-managed-host.js run <agent>` gateway
# delivery loop, the analogue of claude-channel.js) claims the channel run and
# delivers the wake; the agent self-replies via comms_send.
# ASYMMETRY(hermes): claude is in _CHANNEL_MANAGED_RUNTIMES and routes to
# channel UNCONDITIONALLY (claude has no headless managed-run API). hermes DOES
# have a native managed path, so it routes to channel only when the wrapper
# flag is present; without the flag it stays on its prior native/managed route
# (no false channel-deliverability claim). Membership here intentionally does
# NOT pull hermes into the claude-specific PTY-backing carve-outs keyed on
# _CHANNEL_MANAGED_RUNTIMES (those assume claude-aify hosts the sidecar); the
# hermes gateway delivery loop is a standalone per-agent process (Task 1.1/1.2).
_CHANNEL_FLAG_GATED_RUNTIMES = {"hermes"}
# Claim-side whitelist for execution_mode='channel' runs. Claude channel
# claims can come from the claude-aify channel bridge. Wrapper-backed managed
# Codex/Hermes claims must come from the wrapper PTY child bridge registered
# as bridge_kind='managed-wrapper-child'; the main environment bridge is
# intentionally blocked from claiming them because it lacks the live local
# app-server/gateway for the visible console. opencode is intentionally
# excluded — its adapter declares preferred_delivery_mode='managed'.
_CHANNEL_CLAIM_RUNTIMES = _CHANNEL_MANAGED_RUNTIMES | {"codex", "hermes"}
# Managed runtimes whose dispatches are delivered ONLY by a SEPARATE
# channel-sidecar process (bridge_kind='channel-sidecar'), where the visible
# wrapper PTY merely RENDERS and never claims. For these, a live PTY does NOT
# prove deliverability, so `online` REQUIRES a live, non-superseded
# channel-sidecar — overriding the PTY-derived has_live_worker (status-F1,
# operator-reported 2026-05-31: managed claude showed online + "Console ready"
# while its superseded sidecar delivered nothing and runs sat queued).
#
# claude-code: claude-aify's claude-channel.js sidecar is the sole claimer
# (wrapperChildExecutionModes excludes claude, so the PTY never claims).
#
# hermes (added WS3 Task 3.1, 2026-06-02): the managed-hermes lifecycle re-
# architecture makes the delivery loop (hermes-managed-host.js) the SINGLE
# claimer + lifecycle owner, registered as a `channel-sidecar` bridge, fronting a
# visible console PTY. A live console PTY ALONE no longer proves deliverability
# (the loop/claimer can be dead while the gateway/console still renders — the
# operator-observed "online but deaf" bug). So managed hermes now goes through
# the same both-required gate (sidecar_live AND console_live) as claude: `online`
# REQUIRES a live channel-sidecar claimer. This SUPERSEDES the prior "two delivery
# models" rationale (the wrapper-child claim variant is retired in favor of the
# single loop owner); the legacy channelEnabled no-PTY gate below still covers a
# channel-flag hermes that registers a sidecar but never opens a console.
#
# codex/pi: their wrapper-child / RPC worker IS the claimer, so PTY liveness
# already equals deliverability.
_CHANNEL_SIDECAR_DELIVERY_RUNTIMES = {"claude-code", "hermes"}

def _managed_terminal_backing_enabled(settings: dict[str, Any]) -> bool:
    return bool(settings.get("managed_terminal_backing_enabled", DEFAULT_SETTINGS["managed_terminal_backing_enabled"]))


def _managed_via_wrapper_for_runtime(settings: dict[str, Any], runtime: str) -> bool:
    """True when managed dispatches for this runtime should route through a
    *-aify wrapper PTY (the wrapper's child bridge claims and delivers) instead
    of the bridge's native RPC adapter. Unified-backing refactor 2026-05-24,
    extended in Plan 2 (2026-05-25) to consult the runtime adapter.

    claude-code is excluded — it's already wrapper-backed via claude-channel.js
    inside claude-aify regardless of this flag.

    For all other runtimes, eligibility is driven by the adapter's
    preferred_delivery_mode == "managed-via-wrapper". Pi is explicitly
    excluded because OMP is single-client RPC; dashboard chat and Console must
    share the same native managed controller and virtual terminal stream.
    """
    from service.runtimes import adapter_for

    val = settings.get("managed_via_wrapper", DEFAULT_SETTINGS.get("managed_via_wrapper", False))
    runtime_n = _normalize_runtime(runtime or "")
    if runtime_n == "claude-code":
        return False
    if runtime_n == "pi":
        return False
    try:
        adapter = adapter_for(runtime_n)
    except ValueError:
        return False
    if adapter.preferred_delivery_mode != "managed-via-wrapper":
        return False
    if isinstance(val, bool):
        return val
    if isinstance(val, list):
        return runtime_n in {str(item).strip().lower() for item in val if item}
    return False


def _channel_flag_enabled(runtime_config: Any) -> bool:
    """True when the wrapper set the channel-enabled runtime flag
    (runtime_config.channelEnabled, exported as AIFY_CHANNELS_ENABLED=1)."""
    rc = runtime_config if isinstance(runtime_config, dict) else {}
    return bool(rc.get("channelEnabled"))


def _channel_managed_eligible(runtime: str, runtime_config: Any) -> bool:
    """Runtime-agnostic gate for the sidecar-channel managed delivery path —
    the channelEnabled-flag eligibility that lets a managed dispatch resolve to
    execution_mode='channel' even when the agent lacks the managed-run
    capability (the in-session sidecar delivers; the agent self-replies via
    comms_send; no headless managed-run API is used).

    Both claude (_CHANNEL_MANAGED_RUNTIMES) and hermes
    (_CHANNEL_FLAG_GATED_RUNTIMES) require the wrapper-set channelEnabled flag
    here — claude-aify and hermes-aify both export AIFY_CHANNELS_ENABLED=1, the
    SAME mechanism. This preserves the prior claude contract (no flag + no
    managed-run cap → rejected, no silent channel path) and extends it
    symmetrically to hermes.

    ASYMMETRY(hermes): claude is in _CHANNEL_MANAGED_RUNTIMES, so once it
    clears the cap check it ALWAYS routes to channel (no native managed-run);
    hermes routes to channel ONLY via this flag and otherwise keeps its native
    'managed' path. See the route decision in _agent_execution_mode.
    """
    runtime_n = _normalize_runtime(runtime or "")
    if runtime_n in _CHANNEL_MANAGED_RUNTIMES or runtime_n in _CHANNEL_FLAG_GATED_RUNTIMES:
        return _channel_flag_enabled(runtime_config)
    return False


async def _has_live_terminal_session(db, agent_id: str) -> bool:
    """Plan 4: True when this agent has a live terminal_session row
    (managed-via-wrapper path).

    Plan 5 follow-up (2026-05-26): synth/virtual terminals (id prefix
    `vterm_`) MUST NOT count as live for this check. Plan 4 deprecated
    synth terminals for wrapper-backed runtimes (see
    `_synth_terminal_should_be_created`), but pre-Plan-4 rows persist in
    operator DBs with `status='running'` and no cleanup path. Observed
    2026-05-26 — project-s-coder, sc-architect kept showing `online` after Plan
    5 deploy because their stale 2026-05-24 `vterm_*` rows hid the dead
    worker from the gate.
    """
    if db is None:
        return False
    try:
        cursor = await db.execute(
            """
            SELECT COUNT(*) AS cnt FROM terminal_sessions
            WHERE agent_id = ?
              AND status IN ('starting', 'attached', 'running', 'active', 'idle', 'recovering')
              AND id NOT LIKE 'vterm_%'
            """,
            (agent_id,),
        )
        row = await cursor.fetchone()
        return bool(row and int(row["cnt"] or 0) > 0)
    except Exception:
        return False


def _has_live_rpc_controller(agent_id: str) -> bool:
    """Plan 4: True when an in-memory RPC controller is registered for this
    agent (managed-RPC synth fallback path). Today aify-comms doesn't
    maintain such a registry on the server side — the bridge owns RPC
    lifecycle. Returns False by default; wrapper-PTY backed agents go
    through _has_live_terminal_session above.

    Future: if a server-side registry of bridge-owned RPC children is
    introduced, query it here.
    """
    return False


# A channel-sidecar bridge heartbeat older than this is treated as a dead
# sidecar for deliverability/status purposes. The standalone sidecar's
# /dispatch/claim poll loop refreshes bridge_instances.last_seen on every tick
# (claim_dispatch: "the claim poll itself is the heartbeat"), so a live sidecar
# stays well within this window; a process that has exited goes stale quickly.
CHANNEL_SIDECAR_STALE_SECONDS = 180

# WS5 Task 5.1 (2026-06-02): an ACQUIRED claimer lease that has not been
# refreshed within this window is treated as stale (the loop died without
# POSTing `claimer-release` — e.g. SIGKILL / crash). The loop refreshes its
# lease on every successful /dispatch/claim round-trip (same cadence as the
# channel-sidecar heartbeat), so a live loop stays well inside this window.
# A clean `claimer-release` makes the lease not-live IMMEDIATELY (no wait);
# this window only backstops a MISSED release. Kept longer than the sidecar
# stale window so the lease is never the FIRST signal to expire on a live loop.
CLAIMER_LEASE_STALE_SECONDS = 240

# Workstream B2 (2026-06-01): grace before a managed claude with a LIVE sidecar
# but a DEAD console PTY is treated as a headless orphan worker. Must exceed the
# 30s liveness beat + console startup so a transiently-restarting console (PTY
# respawn between beats) is never falsely reaped.
MANAGED_ORPHAN_GRACE_SECONDS = 90


async def _has_live_channel_sidecar(db, agent_id: str) -> bool:
    """Task 1.6 (2026-05-30): True when a standalone channel sidecar
    (claude-channel.js for claude; the `hermes-managed-host.js run <agent>`
    gateway delivery loop for hermes) is currently heartbeating for this agent.

    This is the deliverability/liveness signal for runtimes whose managed wake
    is delivered by a standalone channel sidecar that owns NO wrapper PTY
    (hermes via its hidden `hermes dashboard --tui` gateway host). It is the
    runtime-agnostic equivalent of claude's `_has_live_terminal_session` gate:
    claude's sidecar runs INSIDE the claude-aify wrapper PTY (so a live PTY
    terminal_session is its liveness proof), whereas hermes's gateway loop is a
    separate process whose proof is its own `bridge_kind='channel-sidecar'`
    bridge_instances row with a fresh last_seen (kept fresh by the claim poll loop).

    Returns False when no such row exists (no sidecar ever ran), the row is
    superseded, or its heartbeat is older than CHANNEL_SIDECAR_STALE_SECONDS
    (the sidecar process died) — so status falls back to `available` instead of
    a falsely positive `online`.
    """
    if db is None:
        return False
    try:
        cursor = await db.execute(
            """
            SELECT last_seen FROM bridge_instances
            WHERE agent_id = ?
              AND bridge_kind = 'channel-sidecar'
              AND COALESCE(superseded_by, '') = ''
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return False
        last_seen = _iso_to_epoch(str(row["last_seen"] or ""))
        if not last_seen:
            return False
        age = datetime.now(timezone.utc).timestamp() - last_seen
        return age <= CHANNEL_SIDECAR_STALE_SECONDS
    except Exception:
        return False


async def _has_live_managed_wrapper_child(db, agent_id: str) -> bool:
    """FIX SET B2 (2026-06-03): True when a live `managed-wrapper-child` bridge
    (the visible TUI's in-session aify-comms MCP, registered by a wrapper-backed
    managed worker — codex/hermes) is currently heartbeating for this agent.

    This is the deliverability signal a wrapper-backed managed 'channel' run needs:
    the run is rejected `managed_wrapper_child_required` until such a bridge claims
    it, so the send-path autostart must NOT treat a leftover RESIDENT-mode terminal
    as satisfying the managed coldstart. Returns False when no row exists, the row
    is superseded, or its heartbeat is older than ACTIVE_RUN_BRIDGE_STALE_SECONDS
    (mirrors _has_live_channel_sidecar's cutoff construction exactly)."""
    if db is None:
        return False
    try:
        cursor = await db.execute(
            """
            SELECT last_seen FROM bridge_instances
            WHERE agent_id = ?
              AND bridge_kind = 'managed-wrapper-child'
              AND COALESCE(superseded_by, '') = ''
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id,),
        )
        row = await cursor.fetchone()
        if not row:
            return False
        last_seen = _iso_to_epoch(str(row["last_seen"] or ""))
        if not last_seen:
            return False
        age = datetime.now(timezone.utc).timestamp() - last_seen
        # NOTE (Bug D, 2026-07-02): a worker that crashed at boot leaves a fresh-but-dead
        # heartbeat row that would satisfy this age check for the full stale window and
        # suppress the send-path coldstart. That is fixed at the DEATH site, not here
        # (FIX B3 requires a fresh wrapper-child to count even when the terminal ROW
        # transiently failed): report_terminal_dead supersedes the dead terminal's
        # wrapper-child rows the moment the PTY is known dead. (The ghost-console
        # reconcile does NOT supersede — by the time it fires the heartbeat is already
        # past this stale window, so there is nothing left to mask.)
        return age <= ACTIVE_RUN_BRIDGE_STALE_SECONDS
    except Exception:
        return False


async def _claimer_lease_row(db, agent_id: str):
    """WS5 Task 5.1: fetch the agent's single claimer-lease row (or None when no
    lease has EVER been recorded). Returns the raw row so callers can distinguish
    'no lease ever' (fall back to the sidecar/bridge check — lazy-claim contract)
    from 'lease present' (the lease is authoritative)."""
    if db is None:
        return None
    try:
        cursor = await db.execute(
            "SELECT agent_id, bridge_id, state, updated_at FROM claimer_leases WHERE agent_id = ?",
            (agent_id,),
        )
        return await cursor.fetchone()
    except Exception:
        return None


async def _has_live_claimer_lease(db, agent_id: str) -> bool:
    """WS5 Task 5.1 (2026-06-02): True when the agent has a currently-LIVE
    delivery-loop claimer lease.

    A lease is the POSITIVE "a loop is a live claimer RIGHT NOW" signal the
    delivery loop POSTs on becoming ready (`claimer-acquire`) and clears on
    teardown (`claimer-release`). This is the disambiguator that unblocks the
    Task 5.1b deaf-target fail-fast: unlike the channel-sidecar heartbeat (which
    a not-yet-polled healthy loop has not written yet), a lease is set the moment
    the loop is ready and cleared the moment it exits.

    True ONLY when the lease state is 'acquired' AND its last refresh is within
    CLAIMER_LEASE_STALE_SECONDS (backstop for a missed release after a crash).
    A 'released' lease ⇒ False IMMEDIATELY (no staleness wait). No lease row ⇒
    False (caller must treat absence-of-lease as 'fall back to the sidecar check',
    NOT as deaf — see `_has_recorded_claimer_lease`).
    """
    row = await _claimer_lease_row(db, agent_id)
    if not row:
        return False
    if str(row["state"] or "").strip().lower() != "acquired":
        return False
    updated = _iso_to_epoch(str(row["updated_at"] or ""))
    if not updated:
        return False
    age = datetime.now(timezone.utc).timestamp() - updated
    return age <= CLAIMER_LEASE_STALE_SECONDS


async def _has_recorded_claimer_lease(db, agent_id: str) -> bool:
    """WS5 Task 5.1: True when a lease has EVER been recorded for this agent
    (acquired OR released). Used to decide whether the lease is AUTHORITATIVE
    (so a released/stale lease ⇒ deaf) vs whether to fall back to the
    sidecar/bridge-freshness check (no lease ever ⇒ pre-existing/older loop or a
    lazy claimer that has not polled — must NOT be treated as deaf)."""
    return await _claimer_lease_row(db, agent_id) is not None


async def _record_claimer_lease(db, agent_id: str, *, action: str, bridge_id: str, now: str) -> str:
    """WS5 Task 5.1: upsert the agent's claimer lease. `action` is 'acquire'
    (→ state='acquired') or 'release' (→ state='released'). Idempotent; one row
    per agent. Returns the resulting state."""
    state = "acquired" if str(action or "").strip().lower() == "acquire" else "released"
    await db.execute(
        """
        INSERT INTO claimer_leases (agent_id, bridge_id, state, updated_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(agent_id) DO UPDATE SET
            bridge_id = excluded.bridge_id,
            state = excluded.state,
            updated_at = excluded.updated_at
        """,
        (agent_id, str(bridge_id or "").strip(), state, now),
    )
    return state


async def _managed_target_is_deaf(db, agent_row, *, settings: Optional[dict[str, Any]] = None) -> bool:
    """WS5 Task 5.1b (2026-06-02): True when a managed sidecar-delivery target is
    genuinely DEAF — it HAD a delivery-loop claimer that has RELEASED its lease (or
    let it go stale), so a send would queue against a worker that will never claim
    it.

    DEPRECATED as a SEND GATE (reversed 2026-06-02): this predicate NO LONGER
    rejects a `comms_send`. The operator reversed the deaf fail-fast because it lost
    messages to agents that were merely mid-restart; sends now always queue and the
    `_reap_undeliverable_queued_runs` backstop is the sole safety net. The helper is
    retained for any status/deliverability classification that wants the signal.

    Deaf == ALL of:
      - the runtime is a managed sidecar-delivery runtime (claude-code / hermes:
        its delivery loop / channel sidecar is the SOLE claimer); AND
      - session_mode is managed; AND
      - a claimer lease has been RECORDED for this agent (so the loop has run at
        least once and we know the lease is authoritative); AND
      - that lease is NOT live (released cleanly, or stale past the backstop).

    NOT deaf (so lazy-autostart-on-send keeps working):
      - a cold `available` agent that NEVER recorded a lease (spawnable: no worker
        yet but a bridge will spawn-on-claim) — there is NO lease row, so this
        returns False and the send falls through to the cold-start path; AND
      - an agent whose lease is currently ACQUIRED+fresh (a live claimer).

    The WS3.2 queued-run backstop still covers any in-flight stranded run after
    its long age window (the lazy-claim ambiguity has resolved by then).
    """
    if agent_row is None:
        return False
    runtime = _normalize_runtime(agent_row["runtime"] or "")
    if runtime not in _CHANNEL_SIDECAR_DELIVERY_RUNTIMES:
        return False
    if _normalize_session_mode(agent_row["session_mode"] or "resident") != "managed":
        return False
    agent_id = agent_row["id"]
    # No lease EVER recorded ⇒ cold-startable, NOT deaf (preserve lazy delivery).
    if not await _has_recorded_claimer_lease(db, agent_id):
        return False
    # A lease was recorded: it is authoritative. Live ⇒ deliverable (not deaf);
    # released/stale ⇒ deaf.
    return not await _has_live_claimer_lease(db, agent_id)


async def _enforce_live_worker_gate(
    payload: dict[str, Any],
    db,
    settings: dict[str, Any],
    agent_id: str,
) -> dict[str, Any]:
    """Plan 5 Section C (2026-05-25): downgrade cached `online` to `available`
    for managed wrapper-backed agents that have no non-terminated
    `terminal_sessions` row.

    Why this lives at the read boundary (not in the cache):
    `_compute_live_status_cache` already consults `terminal_sessions` when it
    runs, but `agent_live_state.refresh_after` is keyed on heartbeat
    freshness via `_status_refresh_after` — NOT worker presence. When the
    wrapper PTY exits but a parallel heartbeat keeps the agent alive (e.g.
    another bridge polling the same agent), `refresh_after` stays in the
    future and `_refresh_expired_agent_live_states` never re-validates.
    Cached `status='online'` then persists indefinitely.

    Observed 2026-05-25: graph-dev (codex managed) —
    `agent_live_state.status='online'` `terminal_id=''`
    `updated_at=19:29:10Z` `refresh_after=19:30:28Z` (long past), but the
    API still returned `online` because the cache row never fell behind a
    fresh-enough heartbeat to trigger a recompute.

    This gate is a final-step correction at the API boundary. Cache stays
    for performance; the writeback below keeps subsequent reads honest
    without re-running the terminal_sessions check.
    """
    if payload.get("status") not in {"online", "ready"}:
        return payload
    session_mode = str(payload.get("sessionMode") or "").lower()
    if session_mode != "managed":
        return payload
    runtime = str(payload.get("runtime") or "").lower()
    if not _managed_via_wrapper_for_runtime(settings, runtime):
        return payload
    if await _has_live_terminal_session(db, agent_id):
        return payload
    payload["status"] = "available"
    payload["statusRaw"] = "available"
    payload["statusNote"] = "no-live-worker (Plan 5 read-path gate)"
    # READ-ONLY (2026-06-18): the cache writeback was REMOVED. This gate runs on the hot
    # read path (GET /agents | /agents/{id}) per agent; persisting the downgrade here meant
    # up to N writes per roster poll, which starved SQLite's single writer and 503'd the
    # fleet's claim/heartbeat writes (`database is locked`). The downgrade is computed
    # in-memory for THIS response; the 60s reconcile sweep persists the same correction
    # (it re-derives via _compute_live_status_cache, which applies the identical
    # terminal_sessions check). A read re-running the gate is just a couple of cheap reads.
    return payload


async def _enforce_env_reachable_gate(
    payload: dict[str, Any],
    db,
    settings: dict[str, Any],
    agent_id: str,
) -> dict[str, Any]:
    """Read-boundary correction #2 (2026-06-12 status audit): a cached LIVE/available
    status must not outlive its owning ENVIRONMENT. `agent_live_state.refresh_after` is
    keyed on heartbeat freshness, and nothing invalidates dependent agents when an env
    bridge dies (env death is computed-on-read from last_seen age — there is no
    transition event) — so a managed agent could keep serving cached `online`/`available`
    for the full refresh window after its machine went dark. (Masked until today: the
    read-path cache upserts were rolled back on close, hiding the staleness behind
    constant recomputes.) Sibling of `_enforce_live_worker_gate`: when the cached status
    claims the env is usable but the env row no longer reads online/degraded, recompute
    fresh — the full derivation applies the offline policy."""
    status = str(payload.get("status") or "").lower()
    if status not in {"online", "ready", "idle", "working", "available"}:
        return payload
    if str(payload.get("sessionMode") or "").lower() != "managed":
        return payload
    env_id = str((payload.get("runtimeState") or {}).get("environmentId") or "").strip()
    if not env_id:
        # The binding may live on the session row instead of runtime_state — the cached
        # live-state entry carries whichever environment the derivation actually used.
        _ls = _live_state_get(agent_id)
        env_id = str((_ls or {}).get("environment_id") or "").strip()
    env_row = None
    if env_id:
        env_row = await (await db.execute(
            "SELECT * FROM environments WHERE id = ?", (env_id,)
        )).fetchone()
    else:
        # No quick binding anywhere — resolve the owning env the same way the offline
        # derivation does (machine_id + runtime), so an agent with no session row and no
        # runtime_state binding still gets gated against its real environment.
        agent_row = await (await db.execute(
            "SELECT * FROM agents WHERE id = ?", (agent_id,)
        )).fetchone()
        if agent_row is None:
            return payload
        env_row = await _managed_owning_environment_row(db, agent_row, resolved_environment_id="")
        if env_row is None:
            return payload
    offline_seconds = max(30, int(settings.get("environment_offline_seconds", 90) or 90))
    if env_row and _environment_effective_status(env_row, offline_seconds=offline_seconds) in {"online", "degraded"}:
        return payload
    # Env is gone but the cached status predates its death → correct it IN-MEMORY for this
    # response. READ-ONLY (2026-06-18): the previous invalidate + _refresh_agent_live_state +
    # commit ran on the hot read path per agent — a per-poll write storm that starved SQLite's
    # single writer (`database is locked`, fleet-wide). A managed agent whose owning environment
    # is not online/degraded is `offline` (the same conclusion _compute_live_status_cache's
    # managed_env_bridge_offline branch reaches); set it here without persisting. The 60s
    # reconcile sweep persists the correction (env death has no transition event, so the sweep
    # is the durable re-derivation path).
    env_label = env_id or "owning environment"
    payload["status"] = "offline"
    payload["statusRaw"] = "offline"
    payload["statusNote"] = f'Environment "{env_label}" is offline; only its bridge can host this managed worker.'
    return payload


def _synth_terminal_should_be_created(runtime: str, settings: dict[str, Any]) -> bool:
    """Plan 4 (2026-05-25): synth-terminal (aify://virtual-rpc/<runtime>) is
    deprecated for wrapper-backed runtimes. The wrapper PTY IS the terminal.
    Synth stays for native managed runtimes such as pi/opencode and for
    native-controller fallback when wrapper backing is disabled.
    """
    if _managed_via_wrapper_for_runtime(settings, runtime):
        return False
    return True


def _insert_messages_via_console(settings: dict[str, Any]) -> bool:
    """Universal delivery-mode toggle (operator's design).

    Returns True when managed dispatches should write the message body
    DIRECTLY into the wrapper PTY (legacy console-typed delivery) and
    False (default, target architecture) when dispatches should flow
    through each runtime's proper delivery channel: claude-channel.js
    notifications for managed claude, native RPC adapters
    (createPiController / createCodexController / opencode SDK) for
    the native managed runtimes.

    Earlier name was _claude_managed_channel_only with INVERTED polarity
    (channel-mode was opt-in). Renamed + inverted so the proper-delivery
    path is the default and the PTY-input fallback is the opt-in
    escape hatch.
    """
    return bool(settings.get("insert_messages_via_console", DEFAULT_SETTINGS["insert_messages_via_console"]))


async def _apply_channel_routing_to_claude_runs(db, runs, settings: dict[str, Any]) -> None:
    """Post-create patch: when insert_messages_via_console=false (the
    default + target architecture), force the execution_mode of
    dispatch_runs targeting sidecar-channel managed agents from 'managed'
    to 'channel' so the in-session sidecar claims them instead of the
    generic managed worker. Idempotent; skips when via-console mode
    is enabled (in which case PTY-input delivery handles managed claude).

    Runtime-generic (Task 1.5, 2026-05-30): patches managed claude-code
    UNCONDITIONALLY and managed hermes ONLY when its channel-enabled flag
    (runtime_config.channelEnabled, set by the hermes-aify wrapper via
    AIFY_CHANNELS_ENABLED=1) is present — mirroring _channel_managed_eligible.
    claude-channel.js / hermes-channel.js claim the resulting channel runs.
    The function name is kept for call-site stability."""
    if _insert_messages_via_console(settings):
        return
    run_ids = [str(run.get("runId") or "") for run in (runs or []) if run and run.get("runId")]
    if not run_ids:
        return
    placeholders = ",".join("?" for _ in run_ids)
    # Unconditional channel-managed runtimes (claude-code).
    unconditional = sorted(_CHANNEL_MANAGED_RUNTIMES)
    if unconditional:
        rt_placeholders = ",".join("?" for _ in unconditional)
        await db.execute(
            f"""
            UPDATE dispatch_runs
            SET execution_mode = 'channel'
            WHERE id IN ({placeholders})
              AND execution_mode != 'channel'
              AND target_agent IN (
                SELECT id FROM agents
                WHERE LOWER(COALESCE(runtime, '')) IN ({rt_placeholders})
                  AND session_mode = 'managed'
              )
            """,
            [*run_ids, *unconditional],
        )
    # Flag-gated channel-managed runtimes (hermes): only when the wrapper set
    # runtime_config.channelEnabled. json_extract on the agents.runtime_config
    # column resolves the flag inline; truthy values ('true'/'1'/1) all qualify.
    flag_gated = sorted(_CHANNEL_FLAG_GATED_RUNTIMES)
    if flag_gated:
        rt_placeholders = ",".join("?" for _ in flag_gated)
        await db.execute(
            f"""
            UPDATE dispatch_runs
            SET execution_mode = 'channel'
            WHERE id IN ({placeholders})
              AND execution_mode != 'channel'
              AND target_agent IN (
                SELECT id FROM agents
                WHERE LOWER(COALESCE(runtime, '')) IN ({rt_placeholders})
                  AND session_mode = 'managed'
                  AND LOWER(COALESCE(
                        CASE
                          WHEN json_valid(runtime_config)
                          THEN json_extract(runtime_config, '$.channelEnabled')
                          ELSE NULL
                        END, ''
                      )) IN ('true', '1')
              )
            """,
            [*run_ids, *flag_gated],
        )
        # Visible-TUI managed model (2026-05-31): the channelEnabled flag is set
        # by an in-session wrapper MCP's auto-register. In the visible-TUI model
        # the managed agent's runtime IS the thin `hermes --tui` (a WS client),
        # so that flag is never set on an already-managed agent — but a LIVE
        # standalone channel-sidecar (the hermes-managed-host.js delivery loop)
        # is heartbeating and IS the authoritative channel mechanism. Route to
        # 'channel' whenever such a live sidecar exists, regardless of the flag.
        # (Observed on gov-tui 2026-05-30: a queued run stayed execution_mode=
        # 'managed' because runtime_config.channelEnabled was None, so the loop —
        # which claims only channel/resident — never matched it.) This is the
        # robust route: it reflects the live delivery reality, not a flag the
        # visible-TUI model structurally cannot set.
        sidecar_run_rows = await (
            await db.execute(
                f"""
                SELECT dr.id AS run_id, dr.target_agent AS target_agent
                FROM dispatch_runs dr
                JOIN agents a ON a.id = dr.target_agent
                WHERE dr.id IN ({placeholders})
                  AND dr.execution_mode != 'channel'
                  AND LOWER(COALESCE(a.runtime, '')) IN ({rt_placeholders})
                  AND a.session_mode = 'managed'
                """,
                [*run_ids, *flag_gated],
            )
        ).fetchall()
        live_sidecar_run_ids: list[str] = []
        live_sidecar_cache: dict[str, bool] = {}
        for row in sidecar_run_rows:
            target = str(row["target_agent"] or "")
            if target not in live_sidecar_cache:
                live_sidecar_cache[target] = await _has_live_channel_sidecar(db, target)
            if live_sidecar_cache[target]:
                live_sidecar_run_ids.append(str(row["run_id"]))
        if live_sidecar_run_ids:
            ls_placeholders = ",".join("?" for _ in live_sidecar_run_ids)
            await db.execute(
                f"""
                UPDATE dispatch_runs
                SET execution_mode = 'channel'
                WHERE id IN ({ls_placeholders})
                  AND execution_mode != 'channel'
                """,
                live_sidecar_run_ids,
            )




_SPAWN_MODES = {"managed-warm"}
ACTIVE_RUN_BRIDGE_STALE_SECONDS = 120
CLAUDE_RESIDENT_DELIVERY_SUMMARY_PREFIX = "Delivered to Claude resident session"
CLAUDE_CHANNEL_DELIVERY_SUMMARY_PREFIX = "Delivered to Claude channel session"

async def _get_ws(request: Request):
    try:
        return request.app.state.ws_manager
    except Exception:
        return None


async def _broadcast_agent_status(ws, db, agent_id: str) -> None:
    """Recompute one agent's live status and push it to dashboards so an
    operator-driven state transition is reflected without waiting for the 60s
    reconcile sweep or a full client refetch. Best-effort: never raise into the
    caller. Mirrors the single-agent GET status compute (_compute_live_status_cache).
    """
    if ws is None:
        return
    try:
        agent_id = str(agent_id or "").strip()
        if not agent_id:
            return
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            return
        settings = await _load_settings(db)
        cache = await _compute_live_status_cache(db, row, settings=settings)
        status = cache.get("status") or ""
        # PUSH/POLL PARITY: the WS push serves the SAME proof-engine value the polled read does
        # (derive of the assembled inputs), so a push never overwrites a correct polled status.
        note = cache.get("reason") or ""
        if status not in _MANUAL_STATUSES:
            try:
                _derived = derive(cache["status_inputs"])
                # PUSH/POLL PARITY of the NOTE too (2026-07-10 review): the polled
                # read blanks the legacy-cascade reason when derive() disagrees
                # (the reason describes the superseded status). Mirror it here so the
                # WS-pushed statusNote never contradicts the pushed status.
                if _derived != status:
                    note = ""
                status = _derived
            except Exception:
                pass
        await ws.broadcast("agent_status", {
            "agentId": agent_id,
            "status": status,
            "statusNote": note,
        })
    except Exception:
        pass

async def _touch_agent(db, agent_id: str):
    await db.execute(
        "UPDATE agents SET last_seen = ?, status = CASE WHEN status = 'stopped' THEN status ELSE 'active' END WHERE id = ?",
        (_now(), agent_id)
    )


def _json_loads_or(value: Any, default):
    if value in (None, ""):
        return default
    try:
        return json.loads(value)
    except Exception:
        return default


def _timestamp_sort_key(value: Any) -> str:
    try:
        raw = str(value or "").strip()
        if not raw:
            return ""
        from datetime import datetime, timezone
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
    except Exception:
        return str(value or "")


def _bridge_started_at(metadata: Any) -> str:
    if isinstance(metadata, dict):
        return _timestamp_sort_key(metadata.get("bridgeStartedAt"))
    return ""


def _normalize_session_mode(mode: Any) -> str:
    value = str(mode or "resident").strip().lower()
    return value if value in _SESSION_MODES else "resident"


def _resume_command_for(runtime: Any, session_handle: Any, agent_id: Any = "") -> str:
    """Takeover/resume command for a session, sourced from the runtime adapter.

    Used by the mode-switch response (managed -> resident takeover) and the
    mutual-exclusion collision guard's actionable error. For hermes the resume
    target is the per-agent daemon session `aify-<agentId>` when no concrete
    handle is pinned; everything else resumes by the pinned handle. Best-effort:
    returns "" if the adapter has no resume command (never raises).
    """
    handle = str(session_handle or "").strip()
    normalized = _normalize_runtime(runtime)
    if not handle and normalized == "hermes" and agent_id:
        handle = f"aify-{agent_id}"
    if not handle:
        return ""
    try:
        from service.runtimes import adapter_for
        # Pass the agent id: the wrapper needs `--aify-agent` to export AIFY_AGENT_ID,
        # without which the resumed session's turn detector and turn hooks all silently
        # no-op and its status latches (the general-manager incident). A resume command
        # that omits it is a command that breaks the agent it resumes.
        return adapter_for(normalized).resume_command(handle, str(agent_id or "").strip()) or ""
    except Exception:
        return ""


def _normalize_runtime(runtime: Any) -> str:
    key = str(runtime or "generic").strip().lower()
    return _RUNTIME_ALIASES.get(key, key or "generic")


def _runtime_handle_from_state(runtime: Any, runtime_state: Any) -> str:
    state = runtime_state if isinstance(runtime_state, dict) else _json_loads_or(runtime_state, {})
    normalized = _normalize_runtime(runtime)
    if normalized == "codex":
        return str(state.get("threadId") or state.get("sessionId") or "").strip()
    if normalized == "pi":
        return str(state.get("sessionId") or state.get("threadId") or state.get("sessionFile") or "").strip()
    if normalized == "hermes":
        return str(state.get("sessionId") or state.get("threadId") or state.get("sessionKey") or "").strip()
    return str(state.get("sessionId") or state.get("threadId") or "").strip()


_SHELL_PLACEHOLDER_HANDLE_RE = re.compile(r"^\$\{?[A-Za-z_][A-Za-z0-9_]*\}?$")


def _sanitize_session_handle(session_handle: Any) -> str:
    """Drop an unexpanded shell placeholder passed as a session handle.

    Callers sometimes register with sessionHandle="$HERMES_SESSION_ID" (or
    "$CODEX_THREAD_ID", "${VAR}") from a shell/MCP context where the variable was
    empty or never expanded, so the literal placeholder string gets stored. That
    can never resume a real runtime session and surfaces downstream as
    "session not found" plus a nonsensical `--resume ${HERMES_SESSION_ID}` resume
    command. Treat a handle that is *entirely* such a placeholder as no handle.
    Real handles (UUIDs, timestamp_hash ids) never match this shape.
    """
    handle = str(session_handle or "").strip()
    if handle and _SHELL_PLACEHOLDER_HANDLE_RE.match(handle):
        return ""
    return handle


def _runtime_state_with_handle(runtime: Any, runtime_state: Any, session_handle: str) -> dict[str, Any]:
    state = runtime_state if isinstance(runtime_state, dict) else _json_loads_or(runtime_state, {})
    result = dict(state or {})
    handle = str(session_handle or "").strip()
    if not handle:
        return result
    if _normalize_runtime(runtime) == "codex":
        result["threadId"] = handle
    else:
        result["sessionId"] = handle
    return result


def _runtime_state_replacing_handle(runtime: Any, runtime_state: Any, session_handle: str) -> dict[str, Any]:
    state = runtime_state if isinstance(runtime_state, dict) else _json_loads_or(runtime_state, {})
    result = dict(state or {})
    result.pop("sessionId", None)
    result.pop("threadId", None)
    return _runtime_state_with_handle(runtime, result, session_handle)


def _session_capabilities_replacing_handle(capabilities: Any, session_handle: str) -> dict[str, Any]:
    existing = capabilities if isinstance(capabilities, dict) else _json_loads_or(capabilities, {})
    result = dict(existing or {}) if isinstance(existing, dict) else {}
    handle_present = bool(str(session_handle or "").strip())
    result.setdefault("persistent", True)
    result["bridgeResume"] = True
    result["nativeResume"] = handle_present
    return result


def _normalize_machine_id(machine_id: Any) -> str:
    """Canonical machine_id form for storage AND comparison.

    The host machine_id is "<platform>:<hostname>" (e.g. "win32:DevBox-1").
    Different launch paths report the hostname with different casing, and
    machine_id is compared in bridge supersession + dispatch-claim routing.
    Comparing case-sensitively let a re-registered worker under a different
    casing escape supersession, leaving duplicate live bridge_instances.
    Lowercasing is safe (platform is already lowercase, only host casing
    varies) and idempotent, so we normalize at every store/compare site.
    """
    return str(machine_id or "").strip().lower()


def _machine_family(machine_id: Any) -> str:
    return str(machine_id or "").strip().split(":", 1)[0].lower()


def _machine_ids_same_host(a: Any, b: Any) -> bool:
    """Tolerant machine_id equality for dispatch-claim routing.

    machine_id is "<platform>:<host>". On WSL the platform tag is unstable
    across spawn contexts: the SAME machine registers as both
    "wsl-<distro>:host" (when WSL_DISTRO_NAME is set) and "linux:host" (when it
    isn't), because the env var is not propagated to every process. An exact
    comparison then treats one machine as two — a WSL delivery loop
    ("wsl-ubuntu:host") could never claim runs for a WSL-registered agent
    ("linux:host"), so deliveries sat queued forever (observed 2026-06-02,
    ci-senior-dev). Collapse the linux/WSL platform family so they match, while
    keeping win32/darwin distinct (a Windows bridge must NOT claim a WSL agent's
    runs). Fully generic: only the host component and a family collapse are
    compared, nothing machine-specific.
    """
    na, nb = _normalize_machine_id(a), _normalize_machine_id(b)
    if na == nb:
        return True
    if not na or not nb:
        return False
    fa, _, ha = na.partition(":")
    fb, _, hb = nb.partition(":")
    if not ha or ha != hb:
        return False

    def _fam(f: str) -> str:
        return "linux" if f == "linux" or f.startswith("wsl") else f

    return _fam(fa) == _fam(fb)


def _dedupe_preserve(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _dispatch_requires_reply(explicit: Optional[bool], *, default: bool) -> bool:
    if explicit is None:
        return bool(default)
    return bool(explicit)


def _message_type_expects_reply(message_type: str) -> bool:
    return (message_type or "").strip().lower() in {"request", "review", "error"}


def _row_require_reply(row) -> bool:
    return bool(int((row["require_reply"] if row and "require_reply" in row.keys() else 0) or 0))


def _is_delivery_only_claude_run(row) -> bool:
    if not row:
        return False
    if str((row["runtime"] if "runtime" in row.keys() else "") or "").strip() != "claude-code":
        return False
    if str((row["status"] if "status" in row.keys() else "") or "").strip().lower() != "completed":
        return False
    summary = str((row["summary"] if "summary" in row.keys() else "") or "").strip()
    # Both resident and channel bridges write a delivery-receipt summary
    # for runs they handed off to the Claude session. The summary is NOT
    # the agent's actual reply — it's just confirmation the dispatch
    # reached the bridge. Without including the channel prefix here, the
    # mirror function persisted the receipt as a fake "Re: Hello"
    # response with body "Delivered to Claude channel session; awaiting
    # explicit reply" — observed live as the misleading reply operator
    # caught.
    return (
        summary.startswith(CLAUDE_RESIDENT_DELIVERY_SUMMARY_PREFIX)
        or summary.startswith(CLAUDE_CHANNEL_DELIVERY_SUMMARY_PREFIX)
    )


def _dispatch_reply_state(row) -> str:
    if str((row["result_message_id"] if row else "") or "").strip():
        return "sent"
    if not _row_require_reply(row):
        return "not_required"
    if _is_delivery_only_claude_run(row):
        return "awaiting"
    status = str((row["status"] if row else "") or "").strip().lower()
    if status in _DISPATCH_TERMINAL_STATUSES:
        return "pending"
    return "awaiting"


def _dispatch_reply_pending(row) -> bool:
    return _dispatch_reply_state(row) == "pending"


def _is_operator_closed_contract(row) -> bool:
    if not row:
        return False
    status = str((row["status"] if "status" in row.keys() else "") or "").strip().lower()
    summary = str((row["summary"] if "summary" in row.keys() else "") or "").strip()
    return (
        status == "completed"
        and not _row_require_reply(row)
        and summary.startswith("Closed from Work Loop by dashboard operator.")
    )


def _contract_reply_expected(row) -> bool:
    if not row:
        return False
    if _is_operator_closed_contract(row):
        return False
    # Send creation has already normalized type defaults plus the explicit requireReply
    # override into this field. Re-inferring from type/priority here made an explicit
    # requireReply=false request actionable again and recreated reminder/reply debt.
    return _row_require_reply(row)


def _contract_state(row, *, settings: dict[str, Any], now_s: Optional[float] = None) -> dict[str, Any]:
    now_s = now_s or time.time()
    requested_s = _iso_to_epoch((row["requested_at"] if row and "requested_at" in row.keys() else "") or "")
    age_minutes = max(0.0, (now_s - requested_s) / 60.0) if requested_s else 0.0
    status = str((row["status"] if row and "status" in row.keys() else "") or "").strip().lower()
    result_message_id = str((row["result_message_id"] if row and "result_message_id" in row.keys() else "") or "").strip()
    reply_expected = _contract_reply_expected(row)
    reminder_minutes = max(1, int(settings.get("reply_reminder_minutes", DEFAULT_SETTINGS["reply_reminder_minutes"]) or DEFAULT_SETTINGS["reply_reminder_minutes"]))
    reminder_count = int((row["reminder_count"] if row and "reminder_count" in row.keys() else 0) or 0)
    source_read_at = str((row["source_read_at"] if row and "source_read_at" in row.keys() else "") or "").strip()
    same_agent = str((row["from_agent"] if row else "") or "") == str((row["target_agent"] if row else "") or "")

    if result_message_id:
        state = "answered"
    elif status in {"failed", "cancelled"}:
        state = "failed"
    elif status == "completed":
        state = "missing_reply" if reply_expected else "closed"
    elif status in {"claimed", "running"}:
        state = "working"
    elif status == "queued":
        state = "queued"
    elif source_read_at:
        state = "seen"
    else:
        state = "sent"

    overdue = bool(
        reply_expected
        and not result_message_id
        and status not in _DISPATCH_TERMINAL_STATUSES
        and age_minutes >= reminder_minutes
    )
    if overdue:
        state = "overdue"

    category = "self_wake" if same_agent else "direct"
    source = str((row["message_source"] if row and "message_source" in row.keys() else "") or "").strip().lower()
    if source == "channel":
        category = "channel"

    return {
        "state": state,
        "replyExpected": reply_expected,
        "overdue": overdue,
        "ageMinutes": round(age_minutes, 1),
        "reminderCount": reminder_count,
        "category": category,
        "actionable": bool(reply_expected and not result_message_id and category != "self_wake"),
    }


def _contract_row_to_dict(row, *, settings: dict[str, Any], now_s: Optional[float] = None) -> dict[str, Any]:
    state = _contract_state(row, settings=settings, now_s=now_s)
    body = str((row["message_body"] if row and "message_body" in row.keys() else "") or row["body"] or "")
    result_body = str((row["result_body"] if row and "result_body" in row.keys() else "") or "")
    result_message_id = str(row["result_message_id"] or "").strip()
    reply_state = _dispatch_reply_state(row)
    if state["replyExpected"] and reply_state == "not_required":
        reply_state = "sent" if result_message_id else "awaiting"
    return {
        "id": row["id"],
        "messageId": row["message_id"] or "",
        "from": row["from_agent"],
        "targetAgentId": row["target_agent"],
        "type": row["message_type"],
        "subject": row["subject"] or "",
        "preview": body[:420],
        "priority": row["priority"] or "normal",
        "status": row["status"],
        "runtime": row["runtime"] or "",
        "requireReply": _row_require_reply(row),
        "replyState": reply_state,
        "resultMessageId": result_message_id,
        "resultPreview": result_body[:420],
        "requestedAt": row["requested_at"],
        "claimedAt": row["claimed_at"],
        "startedAt": row["started_at"],
        "finishedAt": row["finished_at"],
        "sourceReadAt": row["source_read_at"] or "",
        "lastReminderAt": row["last_reminder_at"] or "",
        **state,
    }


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
        "error": row["error_text"] or "",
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


def _has_codex_live_app_server(runtime_config: Optional[dict[str, Any]] = None) -> bool:
    if not isinstance(runtime_config, dict):
        return False
    return str(runtime_config.get("appServerUrl") or "").strip().lower().startswith(("ws://", "wss://"))


def _has_hermes_gateway_url(runtime_config: Optional[dict[str, Any]] = None) -> bool:
    """Plan 4 Task 17: hermes resident uses the gateway path when a live
    gatewayUrl is present in runtime_config. Mirrors the bridge-side check
    in mcp/stdio/server.js."""
    if not isinstance(runtime_config, dict):
        return False
    return str(runtime_config.get("gatewayUrl") or "").strip().lower().startswith(("ws://", "wss://"))


def _normalize_channel_history_where(channel_name: str) -> tuple[str, tuple[Any, ...]]:
    return "channel = ? AND to_agent IS NULL", (channel_name,)


def _channel_fanout_message_id(canonical_message_id: str, agent_id: str) -> str:
    return f"{canonical_message_id}-{agent_id}"


def _validate_registration_cwd(
    *,
    agent_id: str,
    runtime: str,
    session_mode: str,
    machine_id: str,
    cwd: str,
    runtime_config: Optional[dict[str, Any]] = None,
) -> None:
    normalized_runtime = _normalize_runtime(runtime)
    normalized_session_mode = _normalize_session_mode(session_mode)
    resolved_cwd = str(cwd or "").strip()
    family = _machine_family(machine_id)
    if not resolved_cwd or normalized_runtime != "codex" or normalized_session_mode != "resident":
        return
    if not _has_codex_live_app_server(runtime_config):
        return
    if family in {"linux", "darwin", "wsl"} and _WINDOWS_DRIVE_CWD_RE.match(resolved_cwd):
        hint = '/mnt/<drive>/...' if family in {"linux", "wsl"} else "/Users/..."
        raise HTTPException(
            400,
            (
                f'Invalid cwd "{resolved_cwd}" for codex live agent "{agent_id}" on {family}. '
                f'Use a native host path such as "{hint}", not a Windows drive-letter path.'
            ),
        )
    if family == "win32" and _WSL_DRIVE_CWD_RE.match(resolved_cwd):
        raise HTTPException(
            400,
            (
                f'Invalid cwd "{resolved_cwd}" for codex live agent "{agent_id}" on Windows. '
                'Use forward-slash drive-letter form like "C:/repo", not a "/mnt/..." WSL path.'
            ),
        )


async def _select_message_ids(db, where_clause: str, params: tuple[Any, ...] = ()) -> list[str]:
    cursor = await db.execute(f"SELECT id FROM messages WHERE {where_clause}", params)
    return [str(row["id"]) for row in await cursor.fetchall() if str(row["id"] or "").strip()]


async def _delete_messages_by_ids(db, message_ids: list[str], *, chunk_size: int = 250) -> int:
    pending = _dedupe_preserve([str(message_id or "").strip() for message_id in message_ids if str(message_id or "").strip()])
    if not pending:
        return 0

    deleted = 0
    for start in range(0, len(pending), chunk_size):
        chunk = pending[start:start + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        await db.execute(f"UPDATE messages SET in_reply_to = NULL WHERE in_reply_to IN ({placeholders})", chunk)
        await db.execute(f"UPDATE dispatch_runs SET message_id = NULL WHERE message_id IN ({placeholders})", chunk)
        await db.execute(f"UPDATE dispatch_runs SET in_reply_to = NULL WHERE in_reply_to IN ({placeholders})", chunk)
        # Also clear the reply LINK (bughunt 2026-07-03): if a deleted/unsent message was
        # a run's recorded reply, leaving result_message_id pointing at the now-gone row
        # kept the contract 'answered' with no reply behind it — it never re-opened.
        await db.execute(f"UPDATE dispatch_runs SET result_message_id = NULL WHERE result_message_id IN ({placeholders})", chunk)
        await db.execute(f"UPDATE dispatch_controls SET source_message_id = '' WHERE source_message_id IN ({placeholders})", chunk)
        await db.execute(f"DELETE FROM read_receipts WHERE message_id IN ({placeholders})", chunk)
        cursor = await db.execute(f"DELETE FROM messages WHERE id IN ({placeholders})", chunk)
        deleted += cursor.rowcount or 0
    return deleted


async def _cancel_queued_dispatch_runs_for_message_ids(db, message_ids: list[str], *, chunk_size: int = 250) -> list[str]:
    pending = _dedupe_preserve([str(message_id or "").strip() for message_id in message_ids if str(message_id or "").strip()])
    if not pending:
        return []

    cancelled_ids = []
    finished_at = _now()
    summary = "Cancelled because source message was unsent."
    for start in range(0, len(pending), chunk_size):
        chunk = pending[start:start + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cursor = await db.execute(
            f"SELECT id FROM dispatch_runs WHERE status = 'queued' AND message_id IN ({placeholders})",
            chunk,
        )
        run_ids = [str(row["id"]) for row in await cursor.fetchall()]
        if not run_ids:
            continue
        run_placeholders = ",".join("?" for _ in run_ids)
        await db.execute(
            f"UPDATE dispatch_runs SET status = 'cancelled', summary = ?, finished_at = ? WHERE id IN ({run_placeholders})",
            (summary, finished_at, *run_ids),
        )
        for run_id in run_ids:
            await _append_dispatch_event(db, run_id, "cancelled", summary)
        cancelled_ids.extend(run_ids)
    return cancelled_ids


async def _delete_messages_where(db, where_clause: str, params: tuple[Any, ...] = ()) -> int:
    message_ids = await _select_message_ids(db, where_clause, params)
    return await _delete_messages_by_ids(db, message_ids)


async def _agent_tombstone(db, agent_id: str):
    # FIX 4 (2026-06-03): match case-insensitively so deleting `hermes-test` then
    # re-registering `Hermes-test` still hits the tombstone (the old case-sensitive
    # lookup let a different-casing re-register bypass the deletion).
    cursor = await db.execute(
        "SELECT * FROM agent_tombstones WHERE agent_id = ? COLLATE NOCASE", (agent_id,)
    )
    return await cursor.fetchone()


async def _tombstone_agent(
    db,
    agent_id: str,
    *,
    removed_by: str = "",
    bridge_id: str = "",
    reason: str = "",
    removed_at: Optional[str] = None,
):
    await db.execute(
        """
        INSERT OR REPLACE INTO agent_tombstones (
            agent_id, removed_at, removed_by, bridge_id, reason
        ) VALUES (?,?,?,?,?)
        """,
        (agent_id, removed_at or _now(), removed_by, bridge_id, reason),
    )


async def _remove_agent_record(
    db,
    agent_id: str,
    *,
    removed_by: str = "",
    reason: str = "",
) -> int:
    cursor = await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (agent_id,))
    row = await cursor.fetchone()
    runtime_state = _json_loads_or(row["runtime_state"], {}) if row else {}
    bridge_id = str(runtime_state.get("bridgeInstanceId") or "").strip()
    await _cancel_nonterminal_runs_for_agents(
        db,
        [agent_id],
        summary=f'Agent "{agent_id}" was removed before the run could finish.',
        event_type="agent_removed",
    )
    await _tombstone_agent(db, agent_id, removed_by=removed_by, bridge_id=bridge_id, reason=reason)
    await db.execute("DELETE FROM bridge_instances WHERE agent_id = ?", (agent_id,))
    # channel_members has no FK on agent_id, so removing an agent left GHOST memberships
    # (bughunt 2026-07-03): they permanently inflate memberCount AND every later channel
    # send INSERTs an undeliverable inbox row for the deleted agent (unbounded per-post
    # growth). Clean them up here.
    await db.execute("DELETE FROM channel_members WHERE agent_id = ?", (agent_id,))
    cursor = await db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
    # Evict the in-memory derived-status entry too (audit 2026-06-28): SQLite per-agent rows
    # cascade-delete, but _LIVE_STATE_CACHE is a process-global dict and would otherwise keep a
    # stale (never-served) entry forever — small unbounded leak across removed agent ids.
    _live_state_drop(agent_id)
    return cursor.rowcount or 0


def _default_capabilities_for(
    runtime: str,
    session_mode: str,
    session_handle: str = "",
    runtime_config: Optional[dict[str, Any]] = None,
) -> list[str]:
    """Build the default capability list for an agent registration.

    Plan 3 (2026-05-25): resident gating routes through adapter.is_resident_ready()
    which closes the #120 regression — claude resident needs channelEnabled,
    hermes resident needs a valid gatewayUrl, both rolled into the adapter.
    """
    from service.runtimes import adapter_for

    runtime_n = _normalize_runtime(runtime or "")
    try:
        adapter = adapter_for(runtime_n)
    except ValueError:
        return []

    caps: list[str] = []
    session_mode_n = _normalize_session_mode(session_mode or "")

    if session_mode_n == "resident":
        # Plan 3: adapter.is_resident_ready() encapsulates per-runtime,
        # per-config gating (channelEnabled for claude, gatewayUrl for hermes).
        if adapter.supports_resident and adapter.is_resident_ready(runtime_config or {}):
            caps.append("resident-run")
    else:
        if adapter.supports_managed:
            caps.append("managed-run")

    if adapter.supports_resident or adapter.supports_managed:
        caps.append("resume")
    if adapter.supports_interrupt:
        caps.append("interrupt")
    supports_steering = adapter.supports_steering
    # ASYMMETRY(hermes): wrapper/gateway delivery supports native steer. The
    # advanced single-client ACP fallback rejects concurrent session/prompt.
    if runtime_n == "hermes" and session_mode_n == "managed" and not bool((runtime_config or {}).get("channelEnabled")):
        supports_steering = False
    if supports_steering:
        caps.append("steer")

    # `spawn` capability is independent — every aify-comms managed-capable
    # runtime supports being spawned by another agent's environment.
    if session_mode_n != "resident" and adapter.supports_managed:
        caps.append("spawn")

    return caps


async def _resolve_recipient_ids(db, *, to: Optional[str], to_role: Optional[str], from_agent: str) -> list[str]:
    recipients: list[str] = []
    if to:
        recipients.append(to)
    if to_role:
        cursor = await db.execute("SELECT id FROM agents WHERE role = ? AND id != ?", (to_role, from_agent))
        recipients.extend([row["id"] for row in await cursor.fetchall()])
    return _dedupe_preserve(recipients)


def _row_capabilities(row) -> list[str]:
    if not row:
        return []
    capabilities = _json_loads_or(row["capabilities"], [])
    runtime = _normalize_runtime((row["runtime"] if "runtime" in row.keys() else "") or "generic")
    session_mode = _normalize_session_mode((row["session_mode"] if "session_mode" in row.keys() else "") or "resident")
    session_handle = str((row["session_handle"] if "session_handle" in row.keys() else "") or "").strip()
    runtime_config = _json_loads_or(row["runtime_config"], {}) if "runtime_config" in row.keys() else {}
    if runtime == "pi":
        if session_mode == "resident":
            return [cap for cap in capabilities if cap not in {"resident-run", "interrupt", "steer"}]
        if session_mode == "managed":
            for cap in ("managed-run", "resume", "interrupt", "steer", "spawn"):
                if cap not in capabilities:
                    capabilities = [*capabilities, cap]
    if runtime == "opencode" and session_mode == "resident":
        return [cap for cap in capabilities if cap not in {"resident-run", "interrupt", "steer"}]
    if runtime == "hermes":
        if session_mode == "managed":
            managed_caps = ["managed-run", "resume", "interrupt", "spawn"]
            if bool(runtime_config.get("channelEnabled")):
                managed_caps.append("steer")
            else:
                capabilities = [cap for cap in capabilities if cap != "steer"]
            for cap in managed_caps:
                if cap not in capabilities:
                    capabilities = [*capabilities, cap]
        elif _has_hermes_gateway_url(runtime_config):
            for cap in ("resident-run", "resume", "interrupt", "steer"):
                if cap not in capabilities:
                    capabilities = [*capabilities, cap]
        else:
            return [cap for cap in capabilities if cap not in {"resident-run", "interrupt", "steer"}]
    if runtime == "claude-code" and session_mode == "resident":
        channel_enabled = isinstance(runtime_config, dict) and runtime_config.get("channelEnabled") is True
        if not channel_enabled:
            return [cap for cap in capabilities if cap not in {"resident-run", "interrupt", "steer"}]
        for cap in ("resident-run", "interrupt", "steer"):
            if cap not in capabilities:
                capabilities = [*capabilities, cap]
    return capabilities


def _row_status_note(row) -> str:
    if not row or "status_note" not in row.keys():
        return ""
    return str(row["status_note"] or "").strip()


def _agent_wake_mode(row) -> str:
    runtime = _normalize_runtime((row["runtime"] if row else "") or "generic")
    session_mode = _normalize_session_mode((row["session_mode"] if row else "") or "resident")
    session_handle = str((row["session_handle"] if row else "") or "").strip()
    capabilities = _row_capabilities(row) if row else []
    runtime_config = _json_loads_or(row["runtime_config"], {}) if row else {}

    if (row["launch_mode"] or "detached") == "none":
        return "disabled"
    if session_mode == "managed" and "managed-run" in capabilities:
        return "managed-worker"
    if session_mode == "resident" and runtime == "claude-code" and "resident-run" in capabilities:
        return "claude-live"
    if session_mode == "resident" and runtime == "codex" and "resident-run" in capabilities and session_handle and _has_codex_live_app_server(runtime_config):
        return "codex-live"
    if session_mode == "resident" and runtime == "codex" and "resident-run" in capabilities and session_handle:
        return "codex-thread-resume"
    # Plan 4 Task 17: resident hermes uses gateway path (hermes-live) — the
    # bridge captures gatewayUrl via discoverSessionId after hermes-aify starts,
    # so resident hermes wake-mode is always gateway-channel. The legacy
    # hermes-session-resume mode (spawn fresh hermes with provider config) is
    # dead code post Plan 4 Task 7; gateway is the single source.
    if session_mode == "resident" and runtime == "hermes" and "resident-run" in capabilities and _has_hermes_gateway_url(runtime_config):
        return "hermes-live"
    if session_mode == "resident" and runtime in {"opencode", "pi"}:
        return "presence-only"
    if session_mode == "resident" and runtime == "codex" and not session_handle:
        return "codex-missing-handle"
    if session_mode == "resident" and runtime == "hermes" and not _has_hermes_gateway_url(runtime_config):
        return "hermes-missing-handle"
    if session_mode == "resident" and runtime == "opencode" and not session_handle:
        return "opencode-missing-handle"
    if session_mode == "resident" and runtime == "pi" and not session_handle:
        return "pi-missing-handle"
    if session_mode == "resident" and runtime == "claude-code":
        return "claude-needs-channel"
    return "message-only"


def _agent_execution_mode(row, requested_runtime: Optional[str] = None, settings: Optional[dict[str, Any]] = None) -> tuple[Optional[str], Optional[str]]:
    runtime = _normalize_runtime(row["runtime"] or "generic")
    session_mode = _normalize_session_mode(row["session_mode"] or "resident")
    session_handle = str(row["session_handle"] or "").strip()
    if requested_runtime and _normalize_runtime(requested_runtime) != runtime:
        return None, f'requested runtime "{requested_runtime}" does not match registered runtime "{runtime}"'
    if runtime not in _LAUNCHABLE_RUNTIMES:
        return None, f'runtime "{runtime}" does not support active dispatch'
    capabilities = _row_capabilities(row)
    if session_mode == "managed":
        if (row["launch_mode"] or "detached") == "none":
            return None, "launch mode is disabled"
        # Unified-backing refactor 2026-05-24: when this runtime is
        # wrapper-backed (managed_via_wrapper includes it), route managed
        # dispatches as execution_mode='channel'. The wrapper's child bridge
        # (loaded as MCP inside *-aify, running with sessionMode=resident)
        # claims via its resident-run capability and executionModes=['channel',
        # 'resident'] — same shape as channel-route managed claude. The main
        # bridge no longer claims 'managed' for wrapper-backed runtimes
        # (mcp/stdio/dispatch-execution.js supportedExecutionModes gate).
        if settings is not None and _managed_via_wrapper_for_runtime(settings, runtime):
            return "channel", None
        # Managed claude with channelEnabled=true uses the channel
        # transport, not the headless managed-run API (claude doesn't
        # have a true headless managed-run). The wrapper-PTY-hosted
        # claude-channel.js delivers via channel notifications. Skip
        # the managed-run cap check for that path; the dispatch flows
        # through execution_mode='channel' below.
        runtime_config = _json_loads_or(row["runtime_config"], {}) if "runtime_config" in row.keys() else {}
        # Sidecar-channel managed delivery (claude unconditional; hermes
        # gated on the wrapper-set channelEnabled flag). The in-session
        # sidecar claims the channel run and delivers the wake; the agent
        # self-replies via comms_send. The channel path needs no captured
        # session_handle — the sidecar drives the agent's own session — so
        # this returns before any handle requirement (Task 1.5: hermes
        # delivery no longer needs session_handle).
        _channel_eligible = _channel_managed_eligible(runtime, runtime_config)
        if capabilities and "managed-run" not in capabilities and not _channel_eligible:
            return None, 'agent capabilities do not include "managed-run"'
        # claude: unconditional channel (no native managed-run). hermes: channel
        # only when the flag is set; otherwise it falls through to its native
        # 'managed' route. ASYMMETRY(hermes): documented at the set definitions.
        if runtime in _CHANNEL_MANAGED_RUNTIMES:
            return "channel", None
        if runtime in _CHANNEL_FLAG_GATED_RUNTIMES and _channel_eligible:
            return "channel", None
        return "managed", None
    if runtime == "pi":
        return None, (
            f'agent "{row["id"]}" is a Pi/OMP presence session, not a triggerable resident target. '
            "Switch to managed or spawn a managed Pi agent so delivery uses the bridge-owned OMP RPC worker."
        )
    if runtime == "opencode":
        return None, (
            f'agent "{row["id"]}" is an OpenCode presence session, not a triggerable resident target. '
            "Create an environment-managed OpenCode agent; resident OpenCode delivery is disabled until a real multi-client surface is wired."
        )
    if "resident-run" not in capabilities:
        # Actionable diagnosis: identify the most likely missing wake-config
        # for this runtime so the operator can fix the registration without
        # spelunking docs. Mirror of mcp/stdio/runtimes.js:defaultCapabilities-
        # ForRuntime gating: bridge returns [] for resident agents missing
        # their runtime-specific wake handle (sessionHandle for codex/pi/
        # opencode; gatewayUrl for hermes; channelEnabled for claude).
        runtime_config = _json_loads_or(row["runtime_config"], {}) if "runtime_config" in row.keys() else {}
        runtime_config = runtime_config if isinstance(runtime_config, dict) else {}
        if runtime == "claude-code" and not runtime_config.get("channelEnabled"):
            return None, (
                f'agent "{row["id"]}" is a resident Claude session without channelEnabled. '
                "Restart with `claude-aify` (which sets AIFY_CHANNELS_ENABLED=1) and re-register from that session."
            )
        if runtime == "codex" and not _has_codex_live_app_server(runtime_config):
            return None, (
                f'agent "{row["id"]}" is a resident Codex session without a live appServerUrl. '
                "Restart with `codex-aify` and re-register passing `appServerUrl=\"$AIFY_CODEX_APP_SERVER_URL\"` and `sessionHandle=\"$CODEX_THREAD_ID\"`."
            )
        if runtime == "hermes":
            gateway_url = str(runtime_config.get("gatewayUrl") or "").strip()
            if not (gateway_url.startswith("ws://") or gateway_url.startswith("wss://")):
                return None, (
                    f'agent "{row["id"]}" is a resident Hermes session without a live gatewayUrl. '
                    "Restart with the updated `hermes-aify` (which exports AIFY_HERMES_GATEWAY_URL) and re-register — the bridge auto-detects the gateway from env. "
                    "Verify the wrapper is current with `head -30 ~/.local/bin/hermes-aify | grep pick_port` (function exists in the new wrapper)."
                )
        return None, 'agent capabilities do not include "resident-run" — re-register from a live aify-wrapper session with the runtime\'s wake handle.'
    if runtime == "codex" and not session_handle:
        return None, (
            f'agent "{row["id"]}" is a resident Codex session without a bound session handle. '
            "Re-register that live session or provide sessionHandle explicitly."
        )
    if runtime == "hermes" and not session_handle:
        # Hermes-with-gatewayUrl doesn't need a captured sessionHandle —
        # the bridge's gateway-channel controller resolves
        # session.most_recent at dispatch time. Mirror of the carve-out
        # in defaultCapabilitiesForRuntime (mcp/stdio/runtimes.js).
        # Operator-reported 2026-05-24: sc-hermes-test-1 registered with
        # gatewayUrl but no sessionHandle, capability check passed (resident-run
        # was granted) but this gate still rejected live delivery. Without this
        # carve-out the new gateway path can never deliver since hermes-aify
        # registers before any chat session exists.
        _rc = _json_loads_or(row["runtime_config"], {}) if "runtime_config" in row.keys() else {}
        _rc = _rc if isinstance(_rc, dict) else {}
        _gw = str(_rc.get("gatewayUrl") or "").strip()
        if not (_gw.startswith("ws://") or _gw.startswith("wss://")):
            return None, (
                f'agent "{row["id"]}" is a resident Hermes session without a bound session handle. '
                "Restart with hermes-aify and a resumable session handle, or create an environment-managed session."
            )
    if (row["launch_mode"] or "detached") == "none":
        return None, "launch mode is disabled"
    return "resident", None


async def _managed_environment_unavailable_reason(db, row) -> Optional[str]:
    environment_id, env_status, _env_bridge = await _managed_environment_status(db, row)
    if not environment_id:
        return None
    if env_status not in {"online", "degraded"}:
        return f'managed environment "{environment_id}" is {env_status}'
    return None


def _dispatch_fix_hint(recipient_id: str, row, reason: str) -> dict[str, Any]:
    runtime = _normalize_runtime((row["runtime"] if row else "") or "generic")
    session_mode = _normalize_session_mode((row["session_mode"] if row else "") or "resident")
    role = (row["role"] if row else "") or "coder"
    capabilities = _row_capabilities(row) if row else []
    session_handle = str((row["session_handle"] if row else "") or "").strip()

    hint: dict[str, Any] = {
        "targetAgentId": recipient_id,
        "reason": reason,
        "runtime": runtime,
        "sessionMode": session_mode,
        "capabilities": capabilities,
    }

    if row is None:
        hint["fix"] = "Register the target agent first, then try triggering again."
        return hint

    if session_mode == "resident" and "resident bridge" in reason:
        runtime_name = {
            "claude-code": "Claude",
            "codex": "Codex",
            "hermes": "Hermes",
            "opencode": "OpenCode",
            "pi": "Oh My Pi",
        }.get(runtime, runtime)
        hint["fix"] = (
            f"Restart the visible resident wrapper for this {runtime_name} session, then re-register from inside that same wrapper with comms_register. "
            "Raw /api/v1/agents metadata updates do not create the resident bridge heartbeat. "
            "Use Dashboard Switch to managed if the visible resident terminal should not own delivery."
        )
        hint["suggestedCommands"] = [
            f'comms_register(agentId="{recipient_id}", role="{role}", runtime="{runtime}")',
            f'comms_agent_info(agentId="{recipient_id}")',
        ]
        return hint

    if runtime == "codex" and session_mode == "resident" and not session_handle:
        hint["fix"] = "Restart Codex, then re-register from the exact live Codex session you want to wake."
        hint["suggestedCommands"] = [
            f'comms_register(agentId="{recipient_id}", role="{role}", runtime="codex")',
            f'comms_agent_info(agentId="{recipient_id}")',
        ]
        return hint

    if runtime == "claude-code" and session_mode == "resident" and "resident-run" not in capabilities:
        hint["fix"] = "Start Claude with claude-aify, then re-register from that exact live Claude session."
        hint["suggestedCommands"] = [
            "claude-aify",
            f'comms_register(agentId="{recipient_id}", role="{role}", runtime="claude-code")',
            f'comms_agent_info(agentId="{recipient_id}")',
        ]
        return hint

    if runtime == "opencode" and session_mode == "resident":
        hint["fix"] = (
            "Resident OpenCode sessions are presence-only. Spawn a persistent OpenCode agent from a connected dashboard environment."
        )
        hint["suggestedCommands"] = [
            f'comms_envs()',
            f'comms_spawn(from="<your-agent>", agentId="{recipient_id}-teammate", role="{role}", runtime="opencode")',
            f'comms_agent_info(agentId="{recipient_id}")',
        ]
        return hint

    if runtime == "pi" and session_mode == "resident":
        hint["fix"] = (
            "Resident Oh My Pi sessions are presence-only. Spawn a persistent Pi agent from a connected dashboard environment."
        )
        hint["suggestedCommands"] = [
            f'comms_envs()',
            f'comms_spawn(from="<your-agent>", agentId="{recipient_id}-teammate", role="{role}", runtime="pi")',
            f'comms_agent_info(agentId="{recipient_id}")',
        ]
        return hint

    if runtime not in _LAUNCHABLE_RUNTIMES:
        hint["fix"] = "This target is message-only right now. Check comms_agent_info before suggesting any runtime-specific reinstall or restart steps."
        hint["suggestedCommands"] = [f'comms_agent_info(agentId="{recipient_id}")']
        return hint

    if session_mode == "managed" and (row["launch_mode"] or "detached") == "none":
        hint["fix"] = "Enable launch mode or recreate this agent as an environment-managed session."
        hint["suggestedCommands"] = [f'comms_agent_info(agentId="{recipient_id}")']
        return hint

    hint["fix"] = "Inspect the target runtime/session with comms_agent_info, then retry with runtime-specific steps."
    hint["suggestedCommands"] = [f'comms_agent_info(agentId="{recipient_id}")']
    return hint


def _format_dispatch_state(active_row, queued_count: int) -> dict[str, Any]:
    active = None
    if active_row:
        active = {
            "runId": active_row["id"],
            "status": active_row["status"],
            "subject": active_row["subject"],
            "from": active_row["from_agent"],
            "dispatchMode": active_row["dispatch_mode"] or "",
            "executionMode": active_row["execution_mode"] or "managed",
            "runtime": active_row["runtime"] or "",
            "claimBridgeId": active_row["claim_bridge_id"] or "",
            "requestedAt": active_row["requested_at"] or "",
            "startedAt": active_row["started_at"] or active_row["claimed_at"] or "",
        }
    return {
        "hasActiveRun": bool(active),
        "activeRun": active,
        "queuedRuns": max(int(queued_count or 0), 0),
    }


async def _get_dispatch_state_for_agent(db, agent_id: str) -> dict[str, Any]:
    active_cursor = await db.execute(
        """
        SELECT id, from_agent, subject, status, dispatch_mode, execution_mode, runtime, requested_at, claimed_at, started_at
             , claim_bridge_id
        FROM dispatch_runs
        WHERE target_agent = ? AND status IN ('claimed', 'running')
        ORDER BY COALESCE(started_at, claimed_at, requested_at) ASC
        LIMIT 1
        """,
        (agent_id,)
    )
    active_row = await active_cursor.fetchone()
    queued_cursor = await db.execute(
        "SELECT COUNT(*) FROM dispatch_runs WHERE target_agent = ? AND status = 'queued'",
        (agent_id,)
    )
    queued_count = (await queued_cursor.fetchone())[0]
    return _format_dispatch_state(active_row, queued_count)


async def _get_dispatch_state_map(db, agent_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not agent_ids:
        return {}
    placeholders = ",".join("?" for _ in agent_ids)
    active_cursor = await db.execute(
        f"""
        SELECT id, target_agent, from_agent, subject, status, dispatch_mode, execution_mode, runtime, requested_at, claimed_at, started_at, claim_bridge_id
        FROM dispatch_runs
        WHERE target_agent IN ({placeholders}) AND status IN ('claimed', 'running')
        ORDER BY target_agent ASC, COALESCE(started_at, claimed_at, requested_at) ASC
        """,
        tuple(agent_ids),
    )
    active_rows = await active_cursor.fetchall()
    queued_cursor = await db.execute(
        f"SELECT target_agent, COUNT(*) AS queued_count FROM dispatch_runs WHERE target_agent IN ({placeholders}) AND status = 'queued' GROUP BY target_agent",
        tuple(agent_ids),
    )
    queued_rows = await queued_cursor.fetchall()
    queued_counts = {row["target_agent"]: int(row["queued_count"] or 0) for row in queued_rows}
    active_by_agent: dict[str, Any] = {}
    for row in active_rows:
        active_by_agent.setdefault(row["target_agent"], row)
    return {
        agent_id: _format_dispatch_state(active_by_agent.get(agent_id), queued_counts.get(agent_id, 0))
        for agent_id in agent_ids
    }


async def _get_unread_count_map(db, agent_ids: list[str]) -> dict[str, int]:
    if not agent_ids:
        return {}
    placeholders = ",".join("?" for _ in agent_ids)
    cursor = await db.execute(
        f"""
        SELECT m.to_agent AS agent_id, COUNT(*) AS unread_count
        FROM messages m
        LEFT JOIN read_receipts rr ON m.id = rr.message_id AND rr.agent_id = m.to_agent
        WHERE m.to_agent IN ({placeholders}) AND rr.message_id IS NULL
        GROUP BY m.to_agent
        """,
        tuple(agent_ids),
    )
    rows = await cursor.fetchall()
    return {row["agent_id"]: int(row["unread_count"] or 0) for row in rows}

async def _get_outbound_activity_map(db, agent_ids: list[str], *, include_runs: bool = True) -> dict[str, dict[str, Any]]:
    """When did each agent last PRODUCE something — send a message, finish a run?

    AUDIT FINDING 1 (2026-08-10). Every field on the agent-health surface answered about INBOUND
    or about registration liveness, and none about production:

        unread      inbound messages not yet read      — the wrong direction
        last read   the last message it CONSUMED       — the wrong direction
        last seen   registration/heartbeat liveness    — and a bare status PATCH advances it
        status      worker reachability                — not productivity

    During an outage every one of those stayed individually true while a reply sat undelivered, so
    a manager told the operator three times that a lane was dead. It was not.

    The reporter asked for a DEGRADED/STALE marker. The reviewer argued — correctly, and this is
    why the fix is shaped this way — that a STALE marker retires a DIFFERENT artifact ("the
    delivery path is verified") and STILL cannot say what an agent last produced. Even a perfect
    one leaves callers inferring productivity from inbound fields, which is exactly how the false
    claim was made. Outbound activity is the field that retires it; STALE is complementary.

    Deliberately reads `messages.from_agent` and finished runs — the two places production is
    recorded — and nothing about delivery. Answering one question well beats answering two vaguely,
    which is the failure being fixed.
    """
    if not agent_ids:
        return {}
    placeholders = ",".join("?" for _ in agent_ids)
    out: dict[str, dict[str, Any]] = {a: {} for a in agent_ids}

    # Last message SENT. `messages.timestamp` is epoch MILLISECONDS, not ISO — the schema's one
    # trap, and mixing it with the ISO columns below silently sorts wrong.
    cursor = await db.execute(
        f"""
        SELECT m.from_agent AS agent_id, MAX(m.timestamp) AS ts
        FROM messages m
        WHERE m.from_agent IN ({placeholders})
        GROUP BY m.from_agent
        """,
        tuple(agent_ids),
    )
    for row in await cursor.fetchall():
        ts = row["ts"]
        if ts:
            out.setdefault(row["agent_id"], {})["lastSentAt"] = time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts) / 1000)
            )

    # Last run this agent COMPLETED as the worker. Distinct from "a run targeting it exists",
    # which the dispatch-state field already reports and which says nothing about output.
    #
    # OFF BY DEFAULT ON THE ROSTER, and that is a measured decision rather than caution. The cost
    # is not in the aggregate, it is in the FAN-OUT: with one agent SQLite searches
    # `idx_dispatch_runs_target_status(target_agent, status, requested_at)`; with the whole roster
    # in an `IN (...)` list it abandons that index and builds a temp B-tree over every completed
    # run. Measured on the live DB (18,005 runs), same statement, only the parameter count differs:
    #
    #     42 agents (roster)   37.0 ms median / 42.0 ms p95   TEMP B-TREE FOR GROUP BY
    #      1 agent  (detail)    0.01 ms median /  0.34 ms p95  SEARCH USING idx_dispatch_runs_target_status
    #
    # `GET /agents` is the dashboard's poll path and DECISIONS.md (2026-06-29) is explicit that
    # cost there is what produced the last `database is locked` era — so the roster does not run
    # this at all. `lastSentAt` alone answers "has this agent produced anything", the question the
    # false silent-lane claim turned on, at 2.55 ms on a covering index.
    #
    # The reviewer's alternative was a new index shaped `(status, target_agent, finished_at DESC)`,
    # declined for the surviving detail path — but "index-covered" would be too strong and the
    # reviewer was right to push back on it. `idx_dispatch_runs_target_status` does not include
    # `finished_at`, so it assists the target/status SEARCH and MAX() still reads that agent's
    # matching rows. The single-agent cost therefore scales with ONE AGENT'S history, not the
    # table's — measured live, same plan throughout:
    #
    #     agent with ~0 completed runs      0.004 ms
    #     sc-claude,   3,109 completed       3.84 ms median /  4.83 ms p95
    #     project-s-manager,  7,383 completed      13.19 ms median / 16.20 ms p95
    #
    # 13 ms on a detail view someone opened deliberately is acceptable; 13 ms on a 2-second poll
    # across 42 agents is the lock class. That is the whole distinction. Reverse this decision if
    # either (a) run detail returns to a hot/poll path, or (b) a single heavy agent's detail view
    # gets a latency target this exceeds — then an index or a materialized outbound table earns
    # its write cost. Measure first; the 3,500× spread above is why assuming does not work here.
    if not include_runs:
        return out
    cursor = await db.execute(
        f"""
        SELECT target_agent AS agent_id, MAX(finished_at) AS ts
        FROM dispatch_runs
        WHERE target_agent IN ({placeholders})
          AND status = 'completed'
          AND COALESCE(finished_at, '') != ''
        GROUP BY target_agent
        """,
        tuple(agent_ids),
    )
    for row in await cursor.fetchall():
        if row["ts"]:
            out.setdefault(row["agent_id"], {})["lastCompletedRunAt"] = str(row["ts"])

    return out


async def _get_blocking_active_run(db, agent_id: str, exclude_run_id: str = "") -> Optional[dict[str, Any]]:
    state = await _get_dispatch_state_for_agent(db, agent_id)
    active = state.get("activeRun")
    if not active:
        return None
    if exclude_run_id and active.get("runId") == exclude_run_id:
        return None
    return active


async def _resident_bridge_is_fresh(db, row, *, lease_seconds: int) -> bool:
    lease = max(15, int(lease_seconds or 150))
    bridge_id = str(_json_loads_or(row["runtime_state"], {}).get("bridgeInstanceId") or "").strip()
    if bridge_id:
        cursor = await db.execute(
            "SELECT last_seen, superseded_by FROM bridge_instances WHERE id = ? AND agent_id = ?",
            (bridge_id, row["id"]),
        )
        bridge = await cursor.fetchone()
        if bridge and not str((bridge["superseded_by"] if "superseded_by" in bridge.keys() else "") or "").strip():
            seen_s = _iso_to_epoch((bridge["last_seen"] or ""))
            if seen_s and time.time() - seen_s <= lease:
                return True
    # Fallback (operator-reported 2026-05-31, project-s-manager): an IDLE resident
    # claude's MCP bridge is NOT heartbeated — the turn-busy heartbeat only fires
    # during an active turn, and the session-handle heartbeat only POSTs when the
    # session id CHANGES. So a live-but-idle resident goes stale after the lease
    # and the dashboard shows it dead. Its channel sidecar (claude-channel.js) is
    # a CHILD of the live session and polls /dispatch/claim every ~3s, so a fresh,
    # non-superseded channel-sidecar bridge is proof the resident session is
    # alive. Treat that as fresh too. (If the session dies, the sidecar child dies
    # and its bridge goes stale — so this never masks a genuinely dead resident.)
    # KEPT (Task A' #154, 2026-06-01): still needed even with the 30s liveness
    # beat. Residents are operator-launched and may run a MIXED bridge version
    # that predates liveness-heartbeat.js, so the resident MCP bridge can still
    # go stale while idle; a live channel sidecar is the proof-of-life fallback.
    # Removal probe broke test_idle_resident_with_live_sidecar_is_not_stale.
    if await _has_live_channel_sidecar(db, row["id"]):
        return True
    return False


async def _agent_has_live_terminal(db, agent_id: str) -> bool:
    """True when the agent owns a LIVE terminal_sessions row (the real console/
    worker truth), keyed on the terminal's OWN status — not the frozen
    agent_sessions.terminal_status denorm.

    A managed session's backing console is alive when SOME terminal_sessions row
    for the agent is in a live state (and is not a deprecated synth `vterm_*`
    row). Mirrors the live-truth join the dashboard agent-dot already trusts; the
    session deriver uses it so the badge stops reading the stale denorm.
    """
    if db is None:
        return False
    live_ph = ",".join("?" for _ in LIVE_SESSION_STATUSES)
    try:
        cur = await db.execute(
            f"""
            SELECT 1 FROM terminal_sessions
            WHERE agent_id = ?
              AND LOWER(COALESCE(status, '')) IN ({live_ph})
              AND id NOT LIKE 'vterm_%'
            LIMIT 1
            """,
            (agent_id, *[s.lower() for s in LIVE_SESSION_STATUSES]),
        )
        return (await cur.fetchone()) is not None
    except Exception:
        return False


# TODO consolidate existing *_is_fresh helpers (_resident_bridge_is_fresh,
# _owner_bridge_is_fresh, _agent_has_fresh_bridge, _has_live_channel_sidecar,
# _has_live_managed_wrapper_child, _has_live_terminal_session) into
# _agent_liveness — deferred this pass (their many callers make ripping them out a
# separate, risky migration). For now _agent_liveness is the SINGLE predicate the
# new session deriver uses; the legacy helpers stay for their existing callers.
async def _agent_liveness(db, agent_id: str, *, agent_row=None) -> dict[str, bool]:
    """ONE liveness predicate computed from terminal_sessions + bridge_instances.

    Returns {worker_live, console_live, resident_bridge_fresh, sidecar_live}
    using the EXACT lease/window the existing helpers use (resident_lease_seconds
    default 150; the channel-sidecar stale window). Used by
    _compute_session_display_status so the derived session badge reads the same
    live truth as the agent dot.
    """
    agent_id = str(agent_id or "").strip()
    out = {
        "worker_live": False,
        "console_live": False,
        "resident_bridge_fresh": False,
        "sidecar_live": False,
    }
    if db is None or not agent_id:
        return out
    if agent_row is None:
        try:
            agent_row = await (
                await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
            ).fetchone()
        except Exception:
            agent_row = None
    # console/worker truth: a live, non-synth terminal_sessions row.
    out["console_live"] = await _agent_has_live_terminal(db, agent_id)
    out["worker_live"] = out["console_live"]
    # channel-sidecar deliverability (claude-channel.js / hermes delivery loop).
    out["sidecar_live"] = await _has_live_channel_sidecar(db, agent_id)
    # resident bridge freshness — only meaningful for a resident agent. Reuse the
    # exact helper + lease the status engine uses.
    if agent_row is not None:
        try:
            settings = await _load_settings(db)
            lease = int(settings.get("resident_lease_seconds", 150) or 150)
        except Exception:
            lease = 150
        try:
            out["resident_bridge_fresh"] = await _resident_bridge_is_fresh(
                db, agent_row, lease_seconds=lease
            )
        except Exception:
            out["resident_bridge_fresh"] = False
    return out




async def _agent_session_dict_live(db, row, *, agent_row=None) -> dict[str, Any]:
    """Build the session dict (identical shape/keys to _agent_session_to_dict) but
    with the `status` value DERIVED from live truth via
    _compute_session_display_status. The stored row is never mutated; only the
    served `status` becomes derived so GET /sessions matches GET /agents."""
    data = _agent_session_to_dict(row)
    try:
        data["status"] = await _compute_session_display_status(db, row, agent_row=agent_row)
    except Exception:
        # Defensive: never fail a session list because the deriver hit an edge —
        # fall back to the stored status (the prior behavior).
        pass
    return data


async def _turn_busy_state(db, agent_id: str) -> tuple[bool, str]:
    """Return (fresh, turn_run_id) for the agent's agent_turn_state row.

    `fresh` is True when turn_busy=1 was updated within TURN_BUSY_STALE_SECONDS.
    `turn_run_id` is the run the bridge attributed that turn-busy pulse to (''
    when unknown). Callers wanting only the boolean ignore the run id;
    the reminder loop needs the run id so it can tell a GENUINE other-work
    turn_busy apart from a delivered-run's OWN delivery re-pulse (which would
    otherwise make a handoff skip its own reminder forever — deadlock)."""
    try:
        row = await (await db.execute(
            "SELECT turn_busy, turn_run_id, turn_updated_at FROM agent_turn_state WHERE agent_id = ?",
            (agent_id,),
        )).fetchone()
    except Exception:
        return (False, "")
    if not row or not int((row["turn_busy"] if "turn_busy" in row.keys() else 0) or 0):
        return (False, "")
    seen = _iso_to_epoch(str(row["turn_updated_at"] or ""))
    fresh = bool(seen and time.time() - seen <= TURN_BUSY_STALE_SECONDS)
    run_id = str((row["turn_run_id"] if "turn_run_id" in row.keys() else "") or "")
    return (fresh, run_id)


async def _turn_busy_holds_delivery(db, agent_id: str) -> bool:
    """True when the RAW turn_busy flag may still hold delivery back.

    The delivery gates (send-time queue decision + /dispatch/claim) key on the raw
    harness signal on purpose: "explicit queue" means exactly "after this turn", and
    re-deriving that through status or a short window is what made queued sends land
    mid-turn (#236). So this helper does NOT reinterpret the signal — it only applies
    the SAME anti-strand ceiling the status engine already applies to `in_turn`
    (TURN_BUSY_BACKSTOP_SECONDS, see the constant's own note).

    Why a ceiling is required (regression found 2026-07-26): the gates are pure-raw,
    but nothing guarantees turn_busy is ever cleared.
      * The dead-bridge sweeper (_clear_turn_busy_for_dead_bridges) deliberately
        SKIPS turn_bridge_id IN ('', 'user-prompt-submit') — i.e. every hook-driven
        resident-claude turn — and skips any turn whose bridge is still alive.
      * A missed turn-END (killed harness, hook error, or a transcript classifier
        that keeps reading in-flight) therefore latches turn_busy=1 permanently.
    Past the ceiling, status ALREADY stops reporting `working` (derive() clamps
    in_turn in both the push and poll paths). Holding delivery past that point makes
    the two disagree permanently: the dashboard shows an idle agent whose queued work
    can never be claimed. For a target WITHOUT `steer` the claim gate returns early,
    so that agent goes permanently deaf to every dispatch.

    A genuinely long turn is unaffected: the bridge turn detectors KEEP-FRESH re-stamp
    turn-start, so turn_updated_at keeps advancing for as long as real work runs. Only
    an ABANDONED flag ages out — which is exactly the strand this bounds.
    """
    try:
        row = await (await db.execute(
            "SELECT turn_busy, turn_updated_at FROM agent_turn_state WHERE agent_id = ?",
            (agent_id,),
        )).fetchone()
    except Exception:
        # Unreadable turn state must never block delivery — better to deliver.
        return False
    if not row or not int((row["turn_busy"] if "turn_busy" in row.keys() else 0) or 0):
        return False
    seen = _iso_to_epoch(str(row["turn_updated_at"] or ""))
    if not seen:
        # MISSING/UNPARSEABLE timestamp → do NOT hold (fixed 2026-07-26, review follow-up).
        # The first cut returned True here "to trust the raw flag", which quietly reproduced the
        # exact strand this helper exists to prevent: a latched turn_busy=1 whose turn_updated_at
        # is empty or malformed has NOTHING to age against, so it would hold delivery forever and
        # a non-steer target would stay permanently deaf — with no ceiling to rescue it.
        #
        # Releasing is the correct asymmetry. Every writer stamps turn_updated_at via _now()
        # (the /turn-start, /heartbeat and reconcile paths all do), so a blank or unparseable
        # value means a corrupt row, not a live turn. The worst case from releasing is ONE
        # message delivered mid-turn, which the harness queues or the reply reconciles; the worst
        # case from holding is an agent that never receives work again. Prefer the recoverable
        # failure.
        return False
    # A FUTURE timestamp must not hold either (review R4, 2026-07-26). `now - seen` goes NEGATIVE
    # for a clock-skewed or bad write, which trivially satisfies `<= CEILING` — so the flag would
    # hold delivery forever, the exact permanent strand this ceiling exists to bound. Requiring a
    # non-negative age closes it: only an age genuinely inside the window holds.
    age = datetime.now(timezone.utc).timestamp() - seen
    return 0 <= age <= TURN_BUSY_BACKSTOP_SECONDS


async def _fresh_same_mode_bridge_conflict(
    db,
    *,
    agent_id: str,
    machine_id: str,
    new_bridge_id: str,
    session_mode: str,
    lease_seconds: int,
):
    """Return a LIVE same-mode bridge that a new registration would race.

    Phase 4 race guard (2026-05-31, operator-chosen hard-error model). A fresh,
    non-superseded bridge for the SAME (agent, machine) and the SAME resident
    session_mode, owned by a DIFFERENT bridge_id, means a second live wrapper is
    about to claim an identity already being driven — silently superseding it
    would kill the first wrapper's work. We surface that as a 409 (unless the
    caller passes force=true to take over deliberately).

    Scope is RESIDENT-only: managed bridges intentionally use latest-launch-wins
    to reap zombie wrappers, and the visible-TUI managed model runs a legitimate
    sidecar + wrapper-child pair concurrently — neither should trip this guard.
    Returns the conflicting bridge row, or None when there is no live conflict.
    """
    if _normalize_session_mode(session_mode or "") != "resident":
        return None
    normalized_machine = _normalize_machine_id(machine_id)
    cutoff = max(15, int(lease_seconds or 150))
    cursor = await db.execute(
        """
        SELECT id, last_seen, bridge_kind, session_handle
        FROM bridge_instances
        WHERE agent_id = ?
          AND machine_id = ?
          AND id != ?
          AND session_mode = 'resident'
          AND COALESCE(bridge_kind, '') != 'channel-sidecar'
          AND COALESCE(superseded_by, '') = ''
        ORDER BY last_seen DESC
        """,
        (agent_id, normalized_machine, str(new_bridge_id or "").strip()),
    )
    for bridge in await cursor.fetchall():
        seen_s = _iso_to_epoch((bridge["last_seen"] or ""))
        if seen_s and (time.time() - seen_s) <= cutoff:
            return bridge
    return None


async def _session_handle_live_owner(db, handle: str, *, exclude_agent_id: str, lease_seconds: int):
    """Return a DIFFERENT, currently-LIVE agent that already owns `handle`.

    Cross-agent session-id collision guard (root cause of the 2026-05-31
    incident): a runtime session id must be owned by at most ONE live agent.
    When graph-lead (a managed launch) adopted comms-lead's live
    resident session id 651b895f, the kill-prior reaper then turned that
    collision fatal. This detects the collision at the source — before a handle
    is adopted — so it can be parked instead of bound.

    "Live" = another agent with the same session_handle whose heartbeat is fresh
    within the resident lease (a dead/stale owner means the id is effectively
    free to reassign, so it is NOT a collision). Returns {agentId, sessionMode}
    of the live owner, or None.
    """
    h = str(handle or "").strip()
    if not h:
        return None
    cutoff = max(60, int(lease_seconds or 150))
    cursor = await db.execute(
        "SELECT id, last_seen, session_mode FROM agents WHERE session_handle = ? AND id != ?",
        (h, str(exclude_agent_id or "").strip()),
    )
    for r in await cursor.fetchall():
        seen = _iso_to_epoch(r["last_seen"] or "")
        if seen and (time.time() - seen) <= cutoff:
            return {"agentId": r["id"], "sessionMode": str(r["session_mode"] or "")}
    return None


async def _latest_spawn_spec(db, agent_id: str):
    return await (await db.execute(
        "SELECT * FROM spawn_specs WHERE agent_id = ? ORDER BY updated_at DESC LIMIT 1",
        (agent_id,),
    )).fetchone()


async def _auto_return_resident_to_managed_if_possible(
    db,
    row,
    *,
    settings: dict[str, Any],
    force: bool = False,
    reason: str = "resident_lease_expired",
):
    # Manual ownership model: resident<->managed changes happen only through
    # PATCH /agents/{id}/session-mode. Keep the helper as a compatibility
    # no-op for older call sites while the automatic paths are removed.
    return row, ""


async def _apply_pending_resident_takeover_if_ready(db, agent_id: str) -> bool:
    # Manual ownership model: a resident CLI registration must not take over a
    # managed identity at a turn boundary. Operators use /session-mode.
    return False


async def _bridge_is_superseded(db, bridge_id: str, agent_id: str) -> bool:
    if not bridge_id:
        return False
    cursor = await db.execute(
        "SELECT superseded_by, bridge_kind FROM bridge_instances WHERE id = ? AND agent_id = ?",
        (bridge_id, agent_id)
    )
    row = await cursor.fetchone()
    if not row:
        return False
    return bool((row["superseded_by"] or "").strip())


async def _active_wrapper_terminal_id(db, agent_id: str, *, settings: dict[str, Any]) -> str:
    terminal = await _active_terminal_for_agent(db, agent_id, settings=settings)
    if not terminal:
        return ""
    try:
        return str(terminal["terminal_id"] or terminal["id"] or "").strip()
    except Exception:
        return str((terminal.get("terminal_id") or terminal.get("id") or "") if isinstance(terminal, dict) else "").strip()


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)")


def _terminal_text_compact(text: str) -> str:
    cleaned = _ANSI_RE.sub(" ", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip().lower()


def _hermes_terminal_still_resuming(text: str) -> bool:
    compact = _terminal_text_compact(text)
    if not compact:
        return False
    resume_idx = compact.rfind("resuming")
    if resume_idx < 0:
        return False
    ready_idx = compact.rfind("ready")
    return ready_idx < resume_idx


async def _active_wrapper_terminal_not_ready_reason(db, terminal_id: str, runtime: str) -> str:
    if _normalize_runtime(runtime or "") != "hermes" or not terminal_id:
        return ""
    row = await (await db.execute(
        "SELECT output FROM terminal_sessions WHERE id = ?",
        (terminal_id,),
    )).fetchone()
    if not row:
        return ""
    if _hermes_terminal_still_resuming(str(row["output"] or "")):
        return "Hermes wrapper Console is still resuming a saved session; waiting for ready/heal before claiming channel work."
    return ""


async def _bridge_claim_block_reason(
    db,
    *,
    bridge_id: str,
    agent_id: str,
    agent_row,
    execution_modes: Optional[list[str]] = None,
    bridge_kind_hint: str = "",
) -> Optional[dict[str, Any]]:
    """Return a blockedBy payload when an old stdio bridge should not claim work.

    `bridge_kind_hint` is the claimant-declared bridge kind from the request
    (DispatchClaimRequest.bridgeKind). Standalone channel sidecars
    (claude-channel.js / hermes-channel.js) declare "channel-sidecar"; it lets
    the wrapper-backed gate below distinguish them from a wrapper-PTY child.
    """
    if not bridge_id:
        return None

    cursor = await db.execute(
        "SELECT superseded_by, bridge_kind, terminal_id FROM bridge_instances WHERE id = ? AND agent_id = ?",
        (bridge_id, agent_id)
    )
    row = await cursor.fetchone()
    if row and (row["superseded_by"] or "").strip():
        return {
            "reason": "bridge_superseded",
            "bridgeId": bridge_id,
            "agentId": agent_id,
            "hint": "This bridge has been replaced by a newer registration. Shut it down.",
        }

    runtime = _normalize_runtime((agent_row["runtime"] if agent_row else "") or "generic")
    if runtime not in {"codex", "opencode", "pi", "hermes"}:
        return None

    # Plan 6 follow-up (2026-05-26): wrapper-child bridges (the in-process
    # mcp/stdio/server.js that runs INSIDE a *-aify wrapper PTY) legitimately
    # have a different bridge_id from the environment bridge. They claim
    # channel-mode runs for managed-via-wrapper agents (see _CHANNEL_CLAIM_RUNTIMES
    # at line 290 and dispatch-execution.js supportedExecutionModes). Without
    # this carve-out, every wrapper-child claim hits "environment_bridge_not_current"
    # at line 1701 because the env bridge_id != the wrapper-child bridge_id —
    # and managed codex/hermes dispatches sit queued forever even when the
    # wrapper PTY is alive and its inner MCP server has registered. Detect a
    # wrapper-child claim by: (a) the request includes 'channel' in executionModes;
    # (b) the runtime is in _CHANNEL_CLAIM_RUNTIMES (managed-via-wrapper-eligible);
    # (c) the claimant bridge is registered for this agent (in bridge_instances).
    # Operator-observed 2026-05-26 with graph-tester-pi before Pi was moved
    # back to native RPC: inner MCP bridge
    # `2e8b7d91-...` registered fine, but its claims were silently rejected
    # against the env bridge `e1ef4cae-...`.
    supported_modes = {str(m or "").strip().lower() for m in (execution_modes or []) if str(m or "").strip()}
    bridge_kind = str((row["bridge_kind"] if row and "bridge_kind" in row.keys() else "") or "").strip()
    bridge_terminal_id = str((row["terminal_id"] if row and "terminal_id" in row.keys() else "") or "").strip()
    is_wrapper_child_claim = (
        "channel" in supported_modes
        and runtime in _CHANNEL_CLAIM_RUNTIMES
        and bridge_kind == "managed-wrapper-child"
    )
    # Standalone channel sidecar (Task 1.5/1.5b): the per-agent
    # claude-channel.js / hermes-channel.js process. It is NOT a wrapper-PTY
    # child and owns no visible Console terminal — it drives the agent's own
    # session (claude via MCP push; hermes via the pinned api_server daemon).
    # It declares bridgeKind="channel-sidecar" on the claim. Accept it on the
    # SAME basis claude's standalone sidecar is already accepted (claude
    # bypasses the wrapper-child gate purely by runtime — it is not in the
    # {codex, opencode, pi, hermes} set above). hermes IS in that set (it also
    # has a legacy wrapper-PTY path), so without this signal its standalone
    # sidecar would be wrongly rejected with managed_wrapper_child_required and
    # delivery would silently never happen.
    is_channel_sidecar_claim = (
        "channel" in supported_modes
        and runtime in _CHANNEL_CLAIM_RUNTIMES
        and str(bridge_kind_hint or "").strip().lower() == "channel-sidecar"
    )

    session_mode = _normalize_session_mode((agent_row["session_mode"] if agent_row else "") or "resident")
    runtime_state = _json_loads_or(agent_row["runtime_state"], {}) if agent_row else {}
    current_bridge_id = str(runtime_state.get("bridgeInstanceId") or "").strip()
    runtime_state_environment_id = str(runtime_state.get("environmentId") or "").strip()
    managed_environment_id = runtime_state_environment_id
    if session_mode == "managed" and not managed_environment_id:
        session_cursor = await db.execute(
            """
            SELECT environment_id
            FROM agent_sessions
            WHERE agent_id = ?
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id,),
        )
        session_row = await session_cursor.fetchone()
        managed_environment_id = str((session_row["environment_id"] if session_row else "") or "").strip()
    # RC1 (2026-06-03): a declared channel-sidecar (hermes-managed-host.js loop /
    # claude-channel.js) is a LEGITIMATELY distinct bridge id from the agent's
    # in-session MCP bridge (runtime_state.bridgeInstanceId). For RESIDENT hermes,
    # delivery is owned by that sidecar (the resident MAIN bridge no longer claims
    # resident hermes — see mcp/stdio/dispatch-execution.js). Without this carve-out
    # the one-current-bridge guard rejects the sidecar's claim with bridge_not_current
    # and the run sits queued forever with no valid claimer. The managed path already
    # exempts the sidecar (below, lines ~2336/2395); the resident path must too.
    if (session_mode != "managed" or not managed_environment_id) and current_bridge_id and current_bridge_id != bridge_id and not is_channel_sidecar_claim:
        return {
            "reason": "bridge_not_current",
            "bridgeId": bridge_id,
            "currentBridgeId": current_bridge_id,
            "agentId": agent_id,
            "hint": "This bridge is not the current stdio bridge for the agent. Restart or shut down stale runtime bridge/wrapper processes such as codex-aify, omp-aify, or pi-aify.",
        }

    if session_mode == "managed":
        settings = await _load_settings(db)
        # A standalone channel sidecar (claude-channel.js / hermes-channel.js)
        # is accepted directly: it owns no wrapper PTY, so the
        # managed-wrapper-child requirement and the PTY-terminal availability /
        # mismatch / readiness checks below do not apply to it. This is the
        # symmetric route — claude's standalone sidecar already bypasses these
        # by runtime (claude is not in the wrapper-backed set); hermes's
        # standalone sidecar bypasses them by declaring bridgeKind=channel-
        # sidecar (hermes ALSO has a legacy wrapper-PTY path, so it can't be
        # carved out by runtime alone). The environment online/bridge checks
        # still run below (the sidecar must not deliver into a dead env).
        wrapper_backed_channel_claim = (
            "channel" in supported_modes
            and runtime in {"codex", "hermes"}
            and _managed_via_wrapper_for_runtime(settings, runtime)
            and not is_channel_sidecar_claim
        )
        if (
            wrapper_backed_channel_claim
            and not is_wrapper_child_claim
        ):
            return {
                "reason": "managed_wrapper_child_required",
                "bridgeId": bridge_id,
                "agentId": agent_id,
                "runtime": runtime,
                "hint": (
                    f"Managed {runtime} is wrapper-backed. The environment bridge must start/reuse the "
                    "*-aify PTY and let that wrapper's child bridge claim channel dispatches."
                ),
            }
        if wrapper_backed_channel_claim and is_wrapper_child_claim:
            active_terminal_id = await _active_wrapper_terminal_id(db, agent_id, settings=settings)
            if not active_terminal_id:
                return {
                    "reason": "managed_wrapper_terminal_unavailable",
                    "bridgeId": bridge_id,
                    "agentId": agent_id,
                    "runtime": runtime,
                    "hint": "Managed wrapper-backed dispatch has no active wrapper PTY. Recover or restart the managed session, then retry.",
                }
            if bridge_terminal_id != active_terminal_id:
                return {
                    "reason": "managed_wrapper_terminal_mismatch",
                    "bridgeId": bridge_id,
                    "agentId": agent_id,
                    "runtime": runtime,
                    "bridgeTerminalId": bridge_terminal_id,
                    "currentTerminalId": active_terminal_id,
                    "hint": "This wrapper child belongs to an old terminal. Stop the stale wrapper and let the current managed PTY child claim the run.",
                }
            not_ready_reason = await _active_wrapper_terminal_not_ready_reason(db, active_terminal_id, runtime)
            if not_ready_reason:
                return {
                    "reason": "managed_wrapper_terminal_not_ready",
                    "bridgeId": bridge_id,
                    "agentId": agent_id,
                    "runtime": runtime,
                    "terminalId": active_terminal_id,
                    "hint": not_ready_reason,
                }
        environment_id = managed_environment_id
        if environment_id:
            env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
            env_row = await env_cursor.fetchone()
            current_environment_bridge = str((env_row["bridge_id"] if env_row else "") or "").strip()
            env_status = _environment_effective_status(
                env_row,
                offline_seconds=settings.get("environment_offline_seconds", 90),
            ) if env_row else "offline"
            if (
                current_environment_bridge
                and current_environment_bridge != bridge_id
                and not is_wrapper_child_claim
                and not is_channel_sidecar_claim
            ):
                return {
                    "reason": "environment_bridge_not_current",
                    "bridgeId": bridge_id,
                    "currentBridgeId": current_environment_bridge,
                    "environmentId": environment_id,
                    "agentId": agent_id,
                    "hint": "This managed agent belongs to an environment whose current bridge is different. Restart or kill the stale aify-comms bridge, then recover/restart the agent from Sessions.",
                }
            if env_status and env_status not in {"online", "degraded"}:
                return {
                    "reason": "environment_not_online",
                    "bridgeId": bridge_id,
                    "environmentId": environment_id,
                    "environmentStatus": env_status,
                    "agentId": agent_id,
                    "hint": "The managed agent's environment is not online. Start the environment bridge or assign the agent to another online environment.",
                }

    return None


async def _bridge_registered_at(db, bridge_id: str, agent_id: str) -> str:
    if not bridge_id:
        return ""
    cursor = await db.execute(
        "SELECT registered_at FROM bridge_instances WHERE id = ? AND agent_id = ?",
        (bridge_id, agent_id)
    )
    row = await cursor.fetchone()
    if not row:
        return ""
    return row["registered_at"] or ""




STUCK_STOPPING_GRACE_SECONDS = 900  # a 'stopping' PTY that never reached 'stopped' is wedged








async def _record_channel_sidecar_heartbeat(
    db,
    *,
    bridge_id: str,
    agent_id: str,
    machine_id: str,
    runtime: str,
    session_mode: str,
    now: str,
) -> None:
    """Task 1.6b (2026-05-30): upsert the standalone channel sidecar's
    bridge_instances row from its /dispatch/claim poll, so the continuous idle
    poll itself is the liveness heartbeat.

    A standalone channel sidecar (hermes-channel.js / claude-channel.js) polls
    /dispatch/claim continuously even when idle, but until it has actually
    claimed a run there is no bridge_instances row to refresh — so the plain
    `UPDATE ... SET last_seen` in claim_dispatch matched zero rows and
    `_has_live_channel_sidecar` saw nothing, flapping the agent's status to
    `available`. Inserting (or refreshing) a `bridge_kind='channel-sidecar'`
    row keyed by the sidecar's own bridge_id makes the poll a true heartbeat.

    This deliberately does NOT run the supersession/active-run-failing pass that
    `_record_bridge_registration` does — it is a lightweight idempotent liveness
    stamp, not a (re)registration, so it must never disturb other bridge rows or
    in-flight runs. The row it writes matches exactly the columns
    `_has_live_channel_sidecar` predicates on (agent_id, bridge_kind, last_seen,
    superseded_by='').
    """
    if not bridge_id:
        return
    normalized_machine = _normalize_machine_id(machine_id)
    normalized_runtime_value = str(runtime or "generic")
    normalized_session_mode_value = _normalize_session_mode(session_mode or "managed")
    # Refresh in place if the row already exists (the common case after the
    # first poll); otherwise insert a fresh, non-superseded liveness row. Keyed
    # on the PRIMARY KEY (bridge_id) so repeated polls are idempotent.
    updated = await db.execute(
        """
        UPDATE bridge_instances
        SET last_seen = ?,
            machine_id = COALESCE(NULLIF(?, ''), machine_id),
            runtime = ?,
            session_mode = ?,
            bridge_kind = 'channel-sidecar'
        WHERE id = ? AND agent_id = ?
        """,
        (
            now,
            normalized_machine,
            normalized_runtime_value,
            normalized_session_mode_value,
            bridge_id,
            agent_id,
        ),
    )
    if getattr(updated, "rowcount", 0):
        return
    await db.execute(
        """
        INSERT OR IGNORE INTO bridge_instances (
            id, agent_id, machine_id, runtime, session_mode, session_handle,
            terminal_id, bridge_kind, registered_at, last_seen, superseded_by, superseded_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            bridge_id,
            agent_id,
            normalized_machine,
            normalized_runtime_value,
            normalized_session_mode_value,
            "",
            "",
            "channel-sidecar",
            now,
            now,
            "",
            None,
        ),
    )
    # If the INSERT OR IGNORE was a no-op because a row with this id already
    # existed (race / pre-existing non-sidecar row), still refresh its
    # heartbeat and kind so the liveness signal is correct.
    await db.execute(
        """
        UPDATE bridge_instances
        SET last_seen = ?,
            machine_id = COALESCE(NULLIF(?, ''), machine_id),
            runtime = ?,
            session_mode = ?,
            bridge_kind = 'channel-sidecar'
        WHERE id = ? AND agent_id = ?
        """,
        (
            now,
            normalized_machine,
            normalized_runtime_value,
            normalized_session_mode_value,
            bridge_id,
            agent_id,
        ),
    )
    # FIX/available->online-promptness (2026-06-03): reaching this point means a
    # channel-sidecar row was newly INSERTed — the ongoing-poll case returns early
    # above on the in-place UPDATE (rowcount>0), so we only get here when the
    # sidecar JUST came alive. That flips `_has_live_channel_sidecar` -> True, so
    # the agent's derived status goes available->online. Invalidate the cached
    # live-state so the NEXT read recomputes immediately instead of waiting out
    # `agent_live_state.refresh_after` (keyed on heartbeat freshness, NOT worker
    # presence) — otherwise the operator sees the agent "spontaneously" flip to
    # online up to a poll-interval later, with no operator action.
    await _invalidate_agent_live_state(db, agent_id)


async def _record_bridge_registration(
    db,
    *,
    bridge_id: str,
    agent_id: str,
    machine_id: str,
    runtime: str,
    session_mode: str,
    session_handle: str,
    terminal_id: str = "",
    managed_wrapper_child: bool = False,
    now: str,
) -> None:
    """Single source of truth for register-time bridge_instances writes.

    Inserts/updates the bridge_instance row carrying the new bridge_id and
    its logical identity, then supersedes older rows according to the
    runtime ownership model. Generic managed bridges use latest-wins;
    resident bridges and managed wrapper-child bridges protect fresh
    same-logical-owner rows so duplicate registration does not kill work.
    """
    normalized_machine = _normalize_machine_id(machine_id)
    normalized_runtime_value = str(runtime or "")
    normalized_session_mode_value = str(session_mode or "")
    normalized_session_handle_value = str(session_handle or "").strip()
    normalized_terminal_id_value = str(terminal_id or "").strip()
    bridge_kind = "managed-wrapper-child" if managed_wrapper_child else ""
    await db.execute(
        """
        INSERT OR REPLACE INTO bridge_instances (
            id, agent_id, machine_id, runtime, session_mode, session_handle,
            terminal_id, bridge_kind, registered_at, last_seen, superseded_by, superseded_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            bridge_id,
            agent_id,
            normalized_machine,
            normalized_runtime_value,
            normalized_session_mode_value,
            normalized_session_handle_value,
            normalized_terminal_id_value,
            bridge_kind,
            now,
            now,
            "",
            None,
        ),
    )
    # Supersession carve-out applies to resident session_mode and to
    # managed wrapper children. Resident covers operator-side multi-window
    # CLI scenarios where two human-launched shells legitimately coexist
    # for the same identity. Managed wrapper children are bridge-spawned
    # PTYs whose in-process bridge claims channel/resident work; a fresh
    # same-logical-owner re-register is the same wrapper-owner class and
    # must not kill its active turn. Generic MANAGED bridges still use
    # latest-registration-wins to prevent leaked zombies.
    #
    # IMPORTANT: `_fail_active_runs_for_superseded_bridges` will fail
    # in-flight runs owned by the superseded bridges. For generic managed
    # mode that's correct — only one bridge should be driving an active
    # run, and if a new bridge registers, the old in-flight one is
    # presumed orphaned. Resident and wrapper-child carve-outs protect
    # parent/wrapper in-flight runs from duplicate same-owner registrations.
    # Heartbeat-aware carve-out (operator-reported 2026-05-23: 10+ leaked
    # bridge_instances for comms-lead from May 21–22 claude-aify
    # restarts, never superseded). The resident-mode carve-out only
    # protects bridges whose heartbeat is FRESH — a same-identity bridge
    # whose last_seen is past the 5-min stale window is a dead process
    # whose row should be superseded so the table doesn't accumulate
    # zombie entries. Live multi-window resident scenarios still keep the
    # protection because their last_seen heartbeats stay fresh.
    # Latest-launch-wins for resident bridges (2026-05-29). The previous
    # blanket `session_mode == 'resident'` carve-out protected EVERY fresh
    # same-identity resident bridge from supersession, so each new wrapper
    # launch coexisted with the prior one instead of replacing it. In real use
    # that splits one logical agent into multiple live sessions (#1/#2…) and
    # lets stale rows accumulate, and the dashboard/delivery can land on the
    # wrong one. Operators need the tool to self-heal in a messy state, not to
    # require sterile single-launch discipline. So a new resident registration
    # now supersedes prior same-agent/same-machine bridges (the newest live
    # bridge is authoritative). The managed-wrapper-child protection is kept
    # intact: bridge-spawned PTY siblings sharing a terminal must not kill each
    # other. Same-process periodic re-register keeps the same bridge_id and is
    # excluded by `id != ?`, so only genuinely older launches are superseded.
    # Managed visible-TUI coexistence carve-out (2026-05-31). In the visible-TUI
    # managed model a single managed agent has TWO complementary live bridges:
    #   - a standalone `channel-sidecar` (the hermes-managed-host.js delivery
    #     loop) that CLAIMS channel runs and delivers via WS prompt.submit, and
    #   - a `managed-wrapper-child` (the visible TUI's in-session aify-comms MCP)
    #     that exists so the agent can self-reply via comms_send.
    # They play DIFFERENT roles for the same agent and must not supersede each
    # other. Before this carve-out the wrapper-child registration superseded the
    # sidecar (and vice versa on the sidecar's own bridge-registration path),
    # which blocked the superseded one from claiming → delivery silently stalled
    # (observed on gov-tui 2026-05-30: a queued run never claimed). Protect the
    # existing row whenever the registering bridge and the existing row form a
    # sidecar↔wrapper-child pair for the SAME managed agent+machine.
    new_kind = bridge_kind or "managed-resident"  # "" means resident/env bridge
    # KEPT (Task A' #154, 2026-06-01): the liveness beat does not prevent
    # register-time supersession (it only refreshes last_seen and cannot save a
    # row from a competing registration), so this is the only thing protecting a
    # sidecar↔wrapper-child complementary pair from killing each other. Removal
    # probe broke test_wrapper_child_registration_does_not_supersede_channel_sidecar
    # and test_wrapper_child_does_not_supersede_a_STALE_channel_sidecar.
    complementary_pair = (
        (new_kind == "managed-wrapper-child" and normalized_session_mode_value == "managed")
        or new_kind == "channel-sidecar"
    )
    # Complementary visible-TUI pair protection is ABSOLUTE (operator-reported
    # 2026-05-31, sc-claude). A channel-sidecar and a managed-wrapper-child for
    # the SAME managed agent play different roles and must NEVER supersede each
    # other — NOT EVEN when the sidecar's heartbeat is briefly stale during
    # managed-PTY churn. Previously this protection was an OR-branch inside the
    # `stale OR NOT(protected)` predicate, so the 5-min-stale clause overrode it:
    # a stale sidecar got superseded by the wrapper-child registration, and the
    # still-live sidecar's claims were then permanently blocked → delivery
    # silently stalled. Pulling it out as a leading `AND NOT (...)` makes it
    # absolute. The remaining stale/unprotected cleanup applies only to
    # NON-complementary rows (genuine zombies still age out; the live sidecar
    # reuses its stable id and self-refreshes).
    superseded_cursor = await db.execute(
        """
        SELECT id FROM bridge_instances
        WHERE agent_id = ? AND machine_id = ? AND id != ? AND superseded_by = ''
          AND NOT (
            ? = 'resident'
            AND COALESCE(bridge_kind, '') = 'channel-sidecar'
          )
          AND NOT (
            ? = 1
            AND session_mode = 'managed'
            AND COALESCE(bridge_kind, '') IN ('channel-sidecar', 'managed-wrapper-child')
            AND COALESCE(bridge_kind, '') != ?
          )
          AND (
            datetime(COALESCE(last_seen, '1970-01-01')) < datetime('now', '-5 minutes')
            OR NOT (
              runtime = ? AND session_mode = ?
              AND COALESCE(session_handle, '') = ?
              AND ? = 'managed-wrapper-child'
              AND COALESCE(bridge_kind, '') = 'managed-wrapper-child'
              AND COALESCE(terminal_id, '') = ?
            )
          )
        """,
        (
            agent_id,
            normalized_machine,
            bridge_id,
            normalized_session_mode_value,
            1 if complementary_pair else 0,
            new_kind,
            normalized_runtime_value,
            normalized_session_mode_value,
            normalized_session_handle_value,
            bridge_kind,
            normalized_terminal_id_value,
        ),
    )
    superseded_ids = [row["id"] for row in await superseded_cursor.fetchall()]
    if not superseded_ids:
        return
    placeholders = ",".join("?" for _ in superseded_ids)
    await db.execute(
        f"""
        UPDATE bridge_instances
        SET superseded_by = ?, superseded_at = ?
        WHERE id IN ({placeholders})
        """,
        (bridge_id, now, *superseded_ids),
    )
    await _fail_active_runs_for_superseded_bridges(
        db,
        agent_id=agent_id,
        machine_id=normalized_machine,
        superseding_bridge_id=bridge_id,
        finished_at=now,
        superseded_bridge_ids=superseded_ids,
    )
    await _stop_virtual_terminals_for_superseded_bridges(
        db,
        agent_id=agent_id,
        superseded_bridge_ids=superseded_ids,
        now=now,
    )


async def _stop_virtual_terminals_for_superseded_bridges(
    db,
    *,
    agent_id: str,
    superseded_bridge_ids: list[str],
    now: str,
) -> None:
    """Mark synthesized virtual rpc terminal_sessions stopped when the
    bridge that owned them is superseded.

    Operator-reported symptom (2026-05-22): after restarting aify-comms,
    multiple managed pi/hermes agents flipped to `online` immediately
    even though no message had been sent and the bridge had freshly
    started — its in-memory PiSession pool was empty so there was no
    actual omp process behind the terminal_session row. Stale rows
    survive bridge restarts; the worker-detection rule then trusts the
    DB and reports `online`. Cleaning them up at supersession time is
    the right correctness fix.
    """
    if not superseded_bridge_ids:
        return
    placeholders = ",".join("?" for _ in superseded_bridge_ids)
    # Defense-in-depth (code review I6, 2026-05-22): scope by agent_id
    # too. Each bridge process today has exactly one AIFY_AGENT_ID so
    # bridge_id is unique per agent, but if multi-agent bridges land
    # later this prevents cross-agent terminal slaughter.
    cursor = await db.execute(
        f"""
        SELECT id, agent_id FROM terminal_sessions
        WHERE bridge_id IN ({placeholders})
          AND agent_id = ?
          AND command IN ({",".join("?" for _ in VIRTUAL_RPC_COMMAND_SET)})
          AND status NOT IN ('stopped', 'failed')
        """,
        (*superseded_bridge_ids, agent_id, *VIRTUAL_RPC_COMMAND_SET),
    )
    rows = await cursor.fetchall()
    for row in rows:
        terminal_id = str(row["id"] or "").strip()
        owner_agent = str(row["agent_id"] or "").strip()
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = 'stopped',
                stopped_at = COALESCE(stopped_at, ?),
                updated_at = ?,
                error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
            WHERE id = ?
            """,
            (now, now, "Superseded by bridge re-registration; in-memory worker pool empty after restart.", terminal_id),
        )
        await _append_terminal_event(
            db,
            terminal_id,
            "virtual_rpc_stopped_on_bridge_supersession",
            json.dumps({"agentId": owner_agent, "supersededBridgeIds": superseded_bridge_ids}),
        )
        if owner_agent:
            # Clear the agent's virtualTerminal* pointers so dashboard
            # status correctly reports `available` until the next dispatch
            # spawns a fresh worker.
            agent_row = await (await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (owner_agent,))).fetchone()
            if agent_row:
                rs = _json_loads_or(agent_row["runtime_state"], {}) or {}
                if str(rs.get("virtualTerminalId") or "").strip() == terminal_id:
                    rs.pop("virtualTerminal", None)
                    rs.pop("virtualTerminalId", None)
                    await db.execute(
                        "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
                        (json.dumps(rs), now, owner_agent),
                    )
            await _invalidate_agent_live_state(db, owner_agent)


async def _fail_active_runs_for_superseded_bridges(
    db,
    *,
    agent_id: str,
    machine_id: str,
    superseding_bridge_id: str,
    finished_at: str,
    superseded_bridge_ids: Optional[list[str]] = None,
) -> list[str]:
    # Scope-narrowed: only fail runs whose claim_bridge_id is in the explicit
    # superseded-bridge list. Callers without an explicit list fall back to
    # the legacy "any bridge_id different from the new one" behavior.
    if superseded_bridge_ids is not None:
        if not superseded_bridge_ids:
            return []
        placeholders = ",".join("?" for _ in superseded_bridge_ids)
        cursor = await db.execute(
            f"""
            SELECT id, claim_bridge_id
            FROM dispatch_runs
            WHERE target_agent = ?
              AND status IN ('claimed', 'running')
              AND claim_machine_id = ?
              AND claim_bridge_id IN ({placeholders})
            """,
            (agent_id, machine_id, *superseded_bridge_ids),
        )
    else:
        cursor = await db.execute(
            """
            SELECT id, claim_bridge_id
            FROM dispatch_runs
            WHERE target_agent = ?
              AND status IN ('claimed', 'running')
              AND claim_machine_id = ?
              AND COALESCE(claim_bridge_id, '') != ?
            """,
            (agent_id, machine_id, superseding_bridge_id),
        )
    rows = await cursor.fetchall()
    if not rows:
        return []

    affected_run_ids: list[str] = []
    for row in rows:
        affected_run_ids.append(row["id"])
        previous_bridge_id = (row["claim_bridge_id"] or "").strip()
        owner_label = previous_bridge_id or "legacy-unowned"
        await db.execute(
            """
            UPDATE dispatch_runs
            SET status = 'failed', error_text = ?, finished_at = ?
            WHERE id = ?
            """,
            (
                f'Run was owned by superseded bridge instance "{owner_label}" and was replaced by "{superseding_bridge_id}" during re-registration',
                finished_at,
                row["id"],
            ),
        )
        await _append_dispatch_event(
            db,
            row["id"],
            "failed",
            f"Register supersession: {owner_label} -> {superseding_bridge_id}",
        )
    return affected_run_ids


async def _fail_pending_controls_for_run(
    db,
    run_id: str,
    *,
    handled_at: str,
    response_text: str,
):
    cursor = await db.execute(
        """
        SELECT id, action
        FROM dispatch_controls
        WHERE run_id = ? AND status IN ('pending', 'claimed')
        ORDER BY requested_at ASC, id ASC
        """,
        (run_id,),
    )
    controls = await cursor.fetchall()
    if not controls:
        return

    for control in controls:
        await db.execute(
            """
            UPDATE dispatch_controls
            SET status = 'failed', response_text = ?, handled_at = ?
            WHERE id = ?
            """,
            (response_text, handled_at, control["id"]),
        )
        await _append_dispatch_event(
            db,
            run_id,
            f"control:{control['action']}:failed",
            response_text,
        )


def _status_with_dispatch(status: str, dispatch_state: Optional[dict[str, Any]]) -> str:
    # Only an actively-RUNNING dispatch run means the agent is 'working'. A merely
    # 'claimed' run (a bridge claimed it to deliver, but the turn hasn't started — or
    # the agent already finished and the run just isn't closed yet) does NOT: an idle
    # agent with a stale claimed run must reflect the engine's turn_busy-based verdict
    # (online), not a phantom 'working'. This was the root cause of agents showing
    # 'working' while actually idle (2026-06-18). The running→working promotion is kept
    # so a just-delivered turn reads 'working' before the bridge's turn-start event lands.
    if not dispatch_state:
        return status
    active = dispatch_state.get("activeRun") or {}
    if active.get("status") == "running" and status not in _MANUAL_STATUSES and status not in {"stale", "offline", "blocked"}:
        return "working"
    return status


# Legacy raw agents.status values that predate the proof-based 6-status vocabulary. The
# bridge heartbeat still stamps agents.status='active', and older DBs may carry 'idle'/
# 'stale' rows; if a live_state row is ever missing, that raw value must NOT leak to the UI
# as a non-canonical status. 'stale' was a time-decay state removed 2026-06-18 — any lingering
# row normalizes to 'offline' (the proof-based engine never writes it; the cleanup writer that
# used to stamp it was removed in the same pass).
_LEGACY_RAW_STATUS_TO_CANONICAL = {"active": "online", "idle": "online", "stale": "offline"}


def _agent_record_to_dict(row, status: str, unread: int, dispatch_state: Optional[dict[str, Any]] = None, *, live_reason: Optional[str] = None, outbound: Optional[dict[str, Any]] = None):
    runtime = _normalize_runtime(row["runtime"] or "generic")
    session_mode = _normalize_session_mode(row["session_mode"] or "resident")
    # live_reason is the derived status reason from the in-memory cache (the live_state table
    # was retired 2026-06-18). Fall back to the row's live_reason column (legacy/JOIN paths) or
    # the raw status note. `status` carries the derived live status from the cache.
    status_note = str(
        (live_reason if live_reason is not None else (row["live_reason"] if "live_reason" in row.keys() else ""))
        or _row_status_note(row) or ""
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
    _usage_source = (_rc_for_usage.get("usageSource") if isinstance(_rc_for_usage, dict) else None) or derive_usage_source(runtime, _rc_for_usage)
    _pool = usage_get(_usage_source) if _usage_source else None
    return {
        "role": row["role"],
        "name": row["name"],
        "cwd": row["cwd"],
        "model": row["model"],
        "description": (row["description"] if "description" in row.keys() else "") or "",
        "instructions": row["instructions"],
        "status": effective_status,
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
        "runtimeConfig": _json_loads_or(row["runtime_config"], {}),
        "runtimeState": _json_loads_or(row["runtime_state"], {}),
        "dispatchState": dispatch_state or {"hasActiveRun": False, "activeRun": None, "queuedRuns": 0},
        # What this agent last PRODUCED. Every other field here answers about inbound traffic or
        # registration liveness; see _get_outbound_activity_map for the false "silent lane" claim
        # that absence caused. Empty dict when unknown — never a fabricated timestamp.
        "outbound": outbound or {},
        "favorited": bool(int((row["favorited"] if "favorited" in row.keys() else 0) or 0)),
        # Dashboard rendering hint: resident sessions live in an
        # operator-launched terminal outside aify's PTY tracking — the
        # dashboard's "Start Console" button can't open or attach to
        # them, so the dashboard should hide the button for these.
        # Managed sessions have either a real wrapper PTY OR a
        # synthesized virtual rpc terminal — Console attaches to either.
        "consoleAvailable": session_mode != "resident",
    }


#: Stored environment statuses that still claim a HEARTBEATING bridge, and must therefore be aged
#: against `last_seen`. `degraded` belongs here: a degraded bridge is reduced-capability, not
#: dead — so when it stops heartbeating it is just as offline as an `online` one.
_ENVIRONMENT_HEARTBEAT_STATUSES = {"online", "degraded"}




async def _managed_owning_environment_row(db, agent_row, *, resolved_environment_id: str = ""):
    """FIX B (2026-06-02): resolve the OWNING environment row for a MANAGED agent.

    A managed agent can only be spawned/hosted by its environment bridge, so its
    effective liveness must be gated on that env bridge — NOT on a surviving
    delivery-loop heartbeat. The operator killed the env bridge and managed agents
    stayed `available`/`online` because detached loops kept heartbeating; the hole
    was that the status compute resolved `environment_id` ONLY from the live session
    row / runtime_state, both of which are absent once the worker dies.

    Resolution order (the agent's STORED binding):
      1. the already-resolved id (session row / runtime_state.environmentId), then
      2. runtime_config.environmentId (the spawn-time binding), then
      3. the environment on the agent's machine_id that advertises its runtime.

    Returns the environments row, or None if no owning environment can be
    determined (e.g. an unbound agent with no machine/runtime match) — callers must
    NOT force offline on None (preserve the unbound `available` fall-through).
    """
    # 1. already-resolved id.
    env_id = str(resolved_environment_id or "").strip()
    # 2. spawn-time binding stored in runtime_config.
    if not env_id:
        try:
            runtime_config = _json_loads_or(agent_row["runtime_config"], {})
            env_id = str(runtime_config.get("environmentId") or "").strip()
        except Exception:
            env_id = ""
    # 2.5 (2026-06-17, Phase I flip parity): the agent's LIVE session binding. The
    # event-engine status callers (_gather_status_inputs / the _compute_live_status_cache
    # byproduct) pass resolved_environment_id="" — they don't pre-resolve the session env
    # the way the legacy derivation does (it passes environment_id at line ~4562). Without
    # this, a managed agent whose owning env is recorded only on its agent_sessions row
    # (no machine_id / no runtime_config.environmentId) resolved to NO env and wrongly read
    # `offline` under the new engine. Restores legacy parity. A dead env still reads offline
    # (the row resolves but its _environment_effective_status is offline → env_reachable False).
    if not env_id:
        try:
            sess = await (await db.execute(
                "SELECT environment_id FROM agent_sessions WHERE agent_id = ? "
                "AND status IN ('starting','running','recovering','restarting','cli-takeover') "
                "ORDER BY last_seen DESC LIMIT 1",
                (agent_row["id"],),
            )).fetchone()
            env_id = str((sess["environment_id"] if sess else "") or "").strip()
        except Exception:
            env_id = ""
    if env_id:
        row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (env_id,))).fetchone()
        if row:
            return row
    # 3. machine_id + runtime match (the environment that advertises this runtime
    #    on the agent's machine). Mirrors how spawn picks an environment.
    machine_id = str(agent_row["machine_id"] or "").strip()
    runtime = _normalize_runtime(agent_row["runtime"] or "")
    if not machine_id:
        return None
    candidates = await (await db.execute(
        "SELECT * FROM environments WHERE machine_id = ? ORDER BY last_seen DESC",
        (machine_id,),
    )).fetchall()
    for row in candidates:
        environment = _environment_record_to_dict(row)
        if _runtime_capability_for_environment(environment, runtime):
            return row
    return None


def _managed_env_reachable(agent_row, env_row, settings) -> bool:
    """Phase I flip parity: whether a MANAGED agent's owning environment is reachable
    (the engine's `available`/`online` gate). A RESOLVED env gates on its effective
    status; an UNRESOLVABLE env (None — unbound agent) is reachable ONLY while the agent
    is still heartbeating within the offline window, so a freshly-registered unbound
    agent is `available` (env resolves at claim time) while an ancient one is `offline`
    (matches the legacy last_seen offline threshold; without the heartbeat term an unbound
    dead agent would wrongly read `available`)."""
    if env_row is not None:
        return _environment_effective_status(
            env_row, offline_seconds=max(30, int(settings.get("environment_offline_seconds", 90) or 90))
        ) in {"online", "degraded"}
    last_seen_epoch = _iso_to_epoch(str(agent_row["last_seen"] or ""))
    if not last_seen_epoch:
        return False
    offline_secs = max(60, int(settings.get("agent_liveness_seconds", 90) or 90))
    return (datetime.now(timezone.utc).timestamp() - last_seen_epoch) <= offline_secs


def _environment_record_to_dict(row, *, offline_seconds: int = 90) -> dict[str, Any]:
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
    return {
        "id": row["id"],
        "label": row["label"] or row["id"],
        "machineId": row["machine_id"] or "",
        "os": row["os"] or "",
        "kind": row["kind"] or "",
        "bridgeId": row["bridge_id"] or "",
        "bridgeVersion": (row["bridge_version"] if "bridge_version" in row.keys() else "") or "",
        "cwdRoots": _json_loads_or(row["cwd_roots"], []),
        "runtimes": normalized_runtimes,
        "terminal": terminal,
        "pty": pty,
        "terminalRuntimes": terminal_runtimes,
        "status": status,
        "metadata": metadata,
        "registeredAt": row["registered_at"] or "",
        "lastSeen": row["last_seen"] or "",
    }


def _iso_add_seconds(value: str, seconds: int) -> str:
    # Compose the canonical parse/format helpers so refresh_after timestamps use
    # the same second-precision "...Z" form as _now() (what they're compared to).
    epoch = _iso_to_epoch(value)
    if not epoch:
        return ""
    return _iso_from_ms(int((epoch + max(0, int(seconds))) * 1000))


def _status_refresh_after(agent_last_seen: str, env_last_seen: str, *, liveness_seconds: int, env_offline_seconds: int) -> str:
    # Cache TTL keyed on the liveness windows (proof-based, 2026-06-18): recompute when the
    # agent could cross its liveness window or its env could go offline — no idle/offline
    # minute decay. The reconcile sweep + push events also keep the cache fresh.
    candidates = [
        _iso_add_seconds(agent_last_seen, int(liveness_seconds or 0)),
        _iso_add_seconds(env_last_seen, int(env_offline_seconds or 0)),
    ]
    candidates = [value for value in candidates if value]
    return min(candidates) if candidates else ""


async def _current_agent_session_row(db, agent_id: str):
    # Phase 3 item 4 (2026-06-03): the canonical live-session membership set is
    # the module-level LIVE_SESSION_STATUSES (running/attached/active/idle/
    # starting/recovering). This picker filters out the TERMINAL statuses
    # (the complement) and uses the CASE only as a PRIORITY tiebreak (prefer a
    # fresh actively-running row over a merely-attached one), not as a membership
    # test — so its narrower CASE list is intentionally a priority hint, kept
    # stable to avoid reordering which session a relaunch picks.
    #
    # R2c (2026-07-26): the WHERE used to exclude only ('ended','completed','cancelled') while the
    # docstring above already claimed the full complement — so `stopped`/`failed`/`lost` passed.
    # That was not a comment nit. The CASE promotes only FOUR statuses, so the live statuses
    # `attached`/`active`/`idle`/`starting` share tier 1 with the dead ones and LOSE the
    # `last_seen DESC` tiebreak to a fresher corpse: this picker answered "the agent's CURRENT
    # session" with a dead row. Downstream that made `_has_live_worker_for` report no live worker
    # for an agent with a live console, pointed both idle-reply closers at the wrong terminal_id,
    # and broke the terminal-close requeue compare. Same shadowing class as c2f0e38.
    # The WHERE is now the documented complement; the ORDER BY is untouched on purpose.
    cursor = await db.execute(
        f"""
        SELECT *
        FROM agent_sessions
        WHERE agent_id = ?
          AND status NOT IN ({_ENDED_AGENT_SESSION_STATUS_PLACEHOLDERS})
        ORDER BY
          CASE WHEN status IN ('running', 'recovering', 'restarting', 'cli-takeover') THEN 0 ELSE 1 END,
          last_seen DESC,
          started_at DESC
        LIMIT 1
        """,
        (agent_id, *_ENDED_AGENT_SESSION_STATUS_PARAMS),
    )
    return await cursor.fetchone()


async def _current_active_run_row(db, agent_id: str):
    # Only a genuinely claimed/running dispatch run counts as "working".
    # NOTE: terminal-delivery runs sit 'delivered'+unfinished as their
    # normal lingering state long after the agent finished (they reconcile
    # lazily), so 'delivered' is NOT a reliable working signal — treating it
    # as one pins idle agents to "working" (worse failure mode). Accurate
    # mid-turn detection needs a bridge-reported turn-busy signal, tracked
    # separately; do not re-add a delivered-run heuristic here.
    cursor = await db.execute(
        """
        SELECT id, status, subject, from_agent, dispatch_mode, execution_mode, runtime, requested_at, claimed_at, started_at, claim_bridge_id
        FROM dispatch_runs
        WHERE target_agent = ? AND status IN ('claimed', 'running')
        ORDER BY COALESCE(started_at, claimed_at, requested_at) ASC
        LIMIT 1
        """,
        (agent_id,),
    )
    return await cursor.fetchone()


async def _current_channel_awaiting_reply_run_row(db, agent_id: str):
    # claude-channel.js delivers both 'channel' and 'resident' execution_mode
    # dispatches and now (post-fix) marks any require_reply=1 run as
    # 'delivered' to preserve the reply contract. While in 'delivered'
    # awaiting the agent's reply, the agent IS working — surface that as
    # "working" in the dashboard. _current_active_run_row deliberately
    # excludes 'delivered' to avoid pinning idle terminal-delivery agents
    # to working. The discriminator that lets us treat THIS case safely
    # is execution_mode IN ('channel', 'resident') — terminal-delivery
    # runs carry execution_mode='managed', so they're filtered out.
    cursor = await db.execute(
        """
        SELECT id, subject, from_agent, execution_mode, runtime, requested_at, claimed_at, started_at
        FROM dispatch_runs
        WHERE target_agent = ?
          AND status = 'delivered'
          AND execution_mode IN ('channel', 'resident')
          AND require_reply = 1
        ORDER BY COALESCE(started_at, claimed_at, requested_at) DESC
        LIMIT 1
        """,
        (agent_id,),
    )
    return await cursor.fetchone()


_ANSI_RE = re.compile(
    r"\x1b\][\s\S]*?(?:\x07|\x1b\\)|"
    r"\x1b\[[0-?]*[ -/]*[@-~]|"
    r"\x1b[PX^_][\s\S]*?\x1b\\|"
    r"\x1b[()][A-Za-z0-9]|"
    r"\x1b[=>]"
)


_CLAUDE_WORKING_FOOTER_RE = re.compile(
    r"[✱✶✽✺✹✷✵✳✢✻][^\n]*esc to interrupt"
    r"|[✱✶✽✺✹✷✵✳✢✻]\s+\S+\s+for\s+\d+\s*[hms]\b",
    re.I,
)


def _terminal_awaiting_input_hint(output: str) -> str:
    clean = _ANSI_RE.sub("", str(output or ""))
    clean = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", clean)
    tail = clean[-2000:].strip()
    if not tail:
        return ""
    # WORKING beats AWAITING-INPUT: a live claude spinner footer ("✻ <verb> for <N>s" /
    # a spinner glyph on the "esc to interrupt" line) means claude is GENERATING — incl.
    # while running subagents/Task tools — not waiting on the operator. Without this, the
    # decision-flavored PROSE patterns below ("which option", "your call", "choose one")
    # matched a subagent's verbose report and a busy claude read `blocked` mid-work (the
    # subagent→blocked incident, 2026-06-07). A REAL interactive prompt pauses the spinner
    # (claude is waiting), so this never suppresses a genuine y/n / decision prompt.
    # Requires a real spinner glyph (mirrors claude-console-spinner.js), so claude writing
    # "esc to interrupt" in prose can't itself manufacture the suppression.
    # A real interactive prompt is the CURRENT bottom-of-screen state, so it appears AFTER the
    # last live spinner footer; only scan the region after it (text before is stale scrollback
    # while claude works — subagent/Task prose, or a y/n echoed in tool output mid-generation).
    # If the footer is the very last thing → generating, not awaiting. No footer → scan all.
    footer_end = -1
    for _m in _CLAUDE_WORKING_FOOTER_RE.finditer(tail):
        footer_end = _m.end()
    region = tail[footer_end:] if footer_end >= 0 else tail
    if not region.strip():
        return ""
    # A genuine interactive prompt is the CURRENT bottom-of-screen state. An auto-answered
    # startup artifact \u2014 the claude/hermes "Resume session? \u2026 2. Resume full session as-is \u2026
    # Enter to confirm" menu, or an old y/n echoed in tool output \u2014 lingers in the captured
    # buffer as SCROLLBACK: the agent already answered it and emitted more output since. When
    # substantial non-whitespace content follows a match, the prompt is NOT the live bottom of
    # the screen, so suppress it. This killed the false "Awaiting console confirmation" on idle
    # lca/mp that had long since answered the resume menu and were actively working
    # (2026-07-06/07). A real prompt has only a cursor / short hint after it, so the small
    # trailing budget never suppresses a genuine y/n or selection.
    def _live_prompt(pattern: str, max_trailing: int = 120) -> bool:
        last = None
        for _pm in re.finditer(pattern, region, re.I):
            last = _pm
        if last is None:
            return False
        trailing = re.sub(r"\s+", "", region[last.end():])
        return len(trailing) <= max_trailing

    # NOTE (2026-07-14): the old `resume_picker` SUPPRESSION lived here — if the text contained
    # "resume full session" / "don't ask me again" etc., the "Enter to confirm" branch below was
    # skipped, on the theory that the picker is an auto-answered startup screen lingering as
    # scrollback. It is DELETED, because it silenced the real thing: the claude COMPACTION dialog
    # offers the very same options ("Resume from summary / Resume full session as-is / Don't ask
    # me again"), so an agent genuinely stuck on it matched the picker signature and was
    # suppressed — it rendered as `working` while doing nothing, with no way for an operator to
    # see why (live: lc-manager, awaiting_input=0, sitting at the dialog).
    #
    # The suppression existed only to compensate for reading the raw byte LOG, where answered
    # scrollback is indistinguishable from a live dialog. Status callers now pass the
    # RECONSTRUCTED SCREEN (`_terminal_prompt_hint_from_raw`), where a dismissed dialog is simply
    # not present — so the heuristic is both unnecessary and harmful. Deleting it is what makes
    # `blocked` reachable for the case that actually blocks agents in practice.
    #
    # Hard confirmation prompts — always honored (near-bottom).
    if _live_prompt(r"(\(y/n\)|\[y/n\]|\by/n\b|\[y/N\]|\[Y/n\]|yes/no|are you sure|overwrite\?|\bpassword\s*:\s*$|passphrase\s*:\s*$)"):
        return "Awaiting console confirmation."
    if _live_prompt(r"(press\s+(enter|any key)|enter\s+to\s+confirm)"):
        return "Awaiting console confirmation."
    if _live_prompt(r"(use arrows|press enter to (select|confirm)|\(use arrow keys\))"):
        return "Awaiting console selection."
    # Claude Code can stop at an interactive prompt without emitting a formal
    # dashboard reply. This keeps the run active but no useful work is moving.
    # Do not match the normal Claude footer ("bypass permissions on",
    # "shift+tab", "for agents") by itself; that footer is present at idle
    # prompts after successful work too. Same near-bottom staleness guard applies \u2014
    # a decision prompt the agent already moved past is stale scrollback.
    if _live_prompt(r"(tell me which|need (?:a )?decision|which (option|one)|choose (one|an option)|say the word)"):
        return "Awaiting console input."
    if _live_prompt(r"your call\s*(?:[:\u2014-]|\n|$)") and re.search(
        r"(decision|option|choose|execute|continue|switch|revert|debug|drive|say the word)",
        region,
        re.I,
    ):
        return "Awaiting console input."
    return ""


async def _console_working_lease_fresh(db, agent_id: str) -> bool:
    """True when the agent's console-working spinner lease (agent_console_signal.working_at)
    is within CONSOLE_WORKING_LEASE_SECONDS. Both StatusInputs builders OR this (gated on a
    live worker) into in_turn so the spinner-driven `working` is identical on the served
    byproduct path AND the WS-push path (_gather_status_inputs) — without this, /console-working
    pushes `online` while the next poll serves `working` (push/poll flicker)."""
    if db is None:
        return False
    try:
        row = await (await db.execute(
            "SELECT working_at FROM agent_console_signal WHERE agent_id = ?", (agent_id,)
        )).fetchone()
    except Exception:
        return False
    if not row:
        return False
    seen = _iso_to_epoch(str((row["working_at"] if "working_at" in row.keys() else "") or "").strip())
    return bool(seen and datetime.now(timezone.utc).timestamp() - seen <= CONSOLE_WORKING_LEASE_SECONDS)


# ── Prompt detection reads the SCREEN, not the byte log (2026-07-14) ────────────────────
#
# Claude's TUI does not emit words separated by spaces — it paints each one with cursor-
# positioning escapes (`ESC[nG`). Strip the ANSI from the raw PTY log and the screen collapses
# into `Resumingthefullsessionwillconsumeasubstantialportionofyourusagelimits.` — so every
# multi-word regex below missed, and an agent STUCK on the compaction dialog produced no hint
# at all. It rendered as `working`: not merely "no blocked badge", but actively busy-looking
# while doing nothing. (Live: `lc-manager` sat at the dialog with awaiting_input=0.)
#
# The byte log also cannot distinguish a LIVE bottom-of-screen dialog from ANSWERED scrollback.
# That forced the old `resume_picker` / trailing-budget heuristics — which then suppressed the
# real thing, because the compaction dialog IS a resume picker (same three options). A fix for
# false positives had created a false negative.
#
# pyte reconstructs the ACTUAL screen: words have real spaces, and a dismissed dialog simply
# isn't there (`render_snapshot` already strips dismissed alt-screen dialogs). Rendering costs
# ~55-95ms on a 64KB log, so it is gated three ways: callers only ask for agents that are
# in_turn, a cheap space-collapsed pre-gate skips the render when no prompt marker exists
# anywhere in the buffer (the overwhelmingly common case), and the result is memoized per
# unchanged buffer for a few seconds.
# The pre-gate must be a SUPERSET of every phrase _terminal_awaiting_input_hint can fire on —
# it is only allowed to skip the render when NO prompt of any kind could possibly match. Written
# space-collapsed, because that is the form it is tested against (and because claude's TUI emits
# no spaces anyway). Miss a family here and you silently reintroduce the invisible-blocked bug for
# it: a "…I need a decision… Say the word" prompt has no menu cursor and no "Enter to confirm".
_PROMPT_MARKER_RE = re.compile(
    r"(\(y/n\)|\[y/n\]|\by/n\b|yes/no|areyousure|overwrite\?|password:|passphrase:"
    r"|entertoconfirm|pressenter|pressanykey|usearrow"
    r"|tellmewhich|needadecision|needdecision|whichoption|whichone|chooseone|chooseanoption|saytheword"
    r"|❯|›|▶)",
    re.I,
)
_PROMPT_HINT_TTL_SECONDS = 5.0
_PROMPT_HINT_CACHE: dict[str, tuple[str, float, str]] = {}


def _terminal_prompt_hint_from_raw(cache_key: str, raw: Any, cols: Any = 0) -> str:
    """Awaiting-input hint derived from the reconstructed SCREEN of a raw PTY log."""
    text = str(raw or "")
    if not text:
        return ""
    # Cheap pre-gate: collapse whitespace the way the escape-painted screen already is, and
    # look for ANY prompt marker. No marker anywhere -> the agent cannot be at a prompt -> skip
    # the expensive reconstruction entirely.
    if not _PROMPT_MARKER_RE.search(re.sub(r"\s+", "", _ANSI_RE.sub("", text))):
        return ""
    now = time.monotonic()
    digest = str(len(text)) + ":" + str(hash(text[-8192:]))
    cached = _PROMPT_HINT_CACHE.get(cache_key)
    if cached and cached[0] == digest and cached[1] > now:
        return cached[2]
    try:
        screen = _render_terminal_snapshot(text, int(cols or 0) or 100, 40)
    except Exception:
        screen = text  # pyte absent/failed: degrade to the old behaviour rather than lie
    hint = _terminal_awaiting_input_hint(screen)
    _PROMPT_HINT_CACHE[cache_key] = (digest, now + _PROMPT_HINT_TTL_SECONDS, hint)
    return hint


async def _agent_awaiting_input(db, agent_id: str) -> bool:
    """WS-5 (2026-06-17): True when the agent's live console tail looks like it is
    awaiting operator input/a decision (the `_terminal_awaiting_input_hint` signal).

    This is the engine input that makes `blocked` reachable under status_engine=new:
    derive() returns `blocked` for `in_turn AND live AND awaiting_input`. Callers gate
    the call on in_turn (a turn must be in flight for `blocked` to apply), so the
    terminal read happens only for the few agents currently mid-turn. Both StatusInputs
    build sites (_gather_status_inputs and the _compute_live_status_cache byproduct)
    call THIS helper so they derive the same value (the byproduct-parity promise)."""
    if db is None:
        return False
    try:
        row = await (await db.execute(
            """
            SELECT output, cols, runtime FROM terminal_sessions
            WHERE agent_id = ?
              AND status IN ('starting','attached','running','active','idle','recovering')
              AND id NOT LIKE 'vterm_%'
            ORDER BY updated_at DESC LIMIT 1
            """,
            (agent_id,),
        )).fetchone()
    except Exception:
        return False
    if not row:
        return False
    # The screen patterns below model Claude Code's interactive permission,
    # resume, and compaction prompts. Hermes/Codex/Pi terminal output includes
    # the model's own prose; phrases such as "which option" or "say the word"
    # there are ordinary output, not proof that the harness is waiting for an
    # operator. Their controllers report turn state through native events.
    if _normalize_runtime(str(row["runtime"] or "")) != "claude-code":
        return False
    keys = row.keys()
    return bool(_terminal_prompt_hint_from_raw(
        f"agent:{agent_id}",
        row["output"] if "output" in keys else "",
        row["cols"] if "cols" in keys else 0,
    ))


def _terminal_idle_prompt_hint(output: str) -> str:
    clean = _ANSI_RE.sub("", str(output or ""))
    clean = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", clean)
    tail = clean[-3000:].strip()
    if not tail or _terminal_awaiting_input_hint(tail):
        return ""
    marker_positions = [
        tail.lower().rfind("bypass permissions"),
        tail.lower().rfind("for agents"),
        tail.rfind("❯"),
    ]
    marker_at = max(marker_positions)
    if marker_at < 0:
        return ""
    suffix = tail[marker_at:]
    if re.search(r"(calling|cogitat|honking|thinking|running|undulating|press\s+esc|esc\s+to\s+interrupt)", suffix, re.I):
        return ""
    return "Claude PTY returned to an idle prompt without an explicit reply."


class _WorkerLiveness(NamedTuple):
    """Result of the managed/resident live-worker probe.

    `has_live_worker` is the single boolean both the legacy derivation
    (_compute_live_status_cache) and the event engine (_gather_status_inputs)
    consume. The two reason flags are status-F1 / hermes-sidecar diagnostics the
    legacy reason text uses; they are NOT part of the engine's input contract.
    """
    has_live_worker: bool
    channel_managed_no_sidecar: bool
    channel_managed_no_console: bool


# How long a claimed spawn may report `starting` before it stops getting the benefit of the doubt.
#
# THE WINDOW IS THE POINT. Without it, this morning's genuinely-broken restart — spawn `running`, no
# terminal, ever — would have rendered as `starting` indefinitely, which is worse than the
# `available` it replaced: it turns a visible fault into a reassuring animation.
#
# IT MUST MATCH THE IN-FLIGHT SUPPRESSOR, and my first cut did not. I picked 180s from measured boot
# times while `_has_pending_or_booting_spawn_request` has counted a `running` spawn as in-flight for
# 300s since the 2026-07-02 Bug D fix. Between those two numbers the display said `available` —
# which PROMISES a cold-start on the next send — while the dispatcher was still refusing to start a
# second one. Caught in review; that contradiction is the precise class this status was added to
# remove, so the two are now one number with one reason.
#
# Change them together or not at all: a display that expires before the mechanism invites the
# operator to send into a suppressed window, and one that expires after keeps a broken spawn looking
# hopeful past the point anything is still trying.
SPAWN_INFLIGHT_WINDOW_SECONDS = 300
SPAWN_STARTING_WINDOW_SECONDS = SPAWN_INFLIGHT_WINDOW_SECONDS


async def _managed_spawn_is_starting(db, agent_id: str) -> bool:
    """True when a spawn for this agent is RUNNING, has no worker yet, and is still inside the
    startup window.

    Deliberately narrower than "a spawn row says running": the row alone is exactly the signal that
    was wrong all morning. Requires a claim (`started_at`), so a queued-but-unclaimed spawn — which
    nothing is starting yet — does not qualify either.
    """
    row = await (await db.execute(
        """
        SELECT started_at, updated_at, created_at
        FROM spawn_requests
        WHERE agent_id = ?
          AND status = 'running'
          AND COALESCE(started_at, '') != ''
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (agent_id,),
    )).fetchone()
    if not row:
        return False
    started = _iso_to_epoch(row["started_at"] or row["updated_at"] or row["created_at"])
    if not started:
        # Undeterminable age is NOT inside the window. `_iso_to_epoch` returns 0.0 on an
        # unparseable value, and 0.0 would otherwise compute as "56 years old" — harmless here, but
        # only by accident. Stated explicitly: an age we cannot measure must not buy an unbounded
        # `starting`, so it falls back to what this window reported before the state existed.
        return False
    return (time.time() - started) <= SPAWN_STARTING_WINDOW_SECONDS


async def _managed_console_is_booting(db, agent_id: str) -> bool:
    """True when the agent's live console came up but NO channel-sidecar has registered for it
    YET — a worker BOOTING (sidecar still coming), distinct from a sidecar that registered for
    THIS console and then died (the 13c4ae8 'online but deaf' case → stays `available`).

    TIME-WINDOW-FREE (2026-06-05): keys purely on a relational fact — has any channel-sidecar
    been last-seen AT/AFTER the current console's `created_at`? The sidecar is the worker's own
    child, so it always registers AFTER its console; therefore:
      - no sidecar seen since this console started  → it hasn't come up yet → BOOTING.
      - a sidecar WAS seen at/after console start (now stale) → it came up then died → DEAF.
    Cross-restart safe: an old sidecar row from a PRIOR session has last_seen < the new
    console's created_at, so a relaunch correctly reads BOOTING until its own sidecar registers.
    No arbitrary grace: a boot whose sidecar never arrives shows `online` only while its console
    is live/streaming (the existing liveness gate); a dead/hung console is reaped separately.
    """
    console = await (await db.execute(
        """
        SELECT created_at FROM terminal_sessions
        WHERE agent_id = ?
          AND status IN ('starting','attached','running','active','idle','recovering')
        ORDER BY updated_at DESC LIMIT 1
        """,
        (agent_id,),
    )).fetchone()
    if not console:
        return False
    console_started = _iso_to_epoch(str(console["created_at"] or ""))
    if not console_started:
        return False
    sidecar = await (await db.execute(
        "SELECT MAX(last_seen) AS last_seen FROM bridge_instances "
        "WHERE agent_id = ? AND bridge_kind = 'channel-sidecar'",
        (agent_id,),
    )).fetchone()
    sidecar_seen = _iso_to_epoch(str((sidecar["last_seen"] if sidecar else "") or ""))
    # BOOTING iff no channel-sidecar has been seen since this console started.
    return not (sidecar_seen and sidecar_seen >= console_started)


async def _worker_liveness_for(
    db, agent_row, *, agent_session_mode: str, live_session: bool
) -> _WorkerLiveness:
    """Decide whether an agent currently has a LIVE serving worker.

    This is the SINGLE definition of "has_live_worker" — extracted verbatim from
    _compute_live_status_cache (status-F1 console+sidecar rule, the channel-flag
    hermes channel-sidecar rule, and the FIX B3 codex managed-wrapper-child rule,
    plus the live_session terminal-row probe and resident fallback). Both the
    legacy derivation and _gather_status_inputs call it so old/new always agree on
    worker liveness. Behavior-preserving: callers pass the same `live_session` and
    `agent_session_mode` the original computed inline.
    """
    has_live_worker = False
    if live_session:
        worker_row = await (await db.execute(
            """
            SELECT status, command FROM terminal_sessions
            WHERE agent_id = ?
              AND status NOT IN ('stopped', 'failed')
            ORDER BY updated_at DESC LIMIT 1
            """,
            (agent_row["id"],),
        )).fetchone()
        if worker_row:
            w_status = str(worker_row["status"] or "").strip().lower()
            w_command = str(worker_row["command"] or "")
            if w_status in {"starting", "attached", "running", "active", "idle", "recovering"}:
                if (
                    w_command in VIRTUAL_RPC_COMMAND_SET
                    or "-aify" in w_command
                    or w_command.startswith("opencode")
                ):
                    has_live_worker = True
        # Resident mode fallback: an operator-launched wrapper might
        # not register a terminal_session (it lives outside the
        # dashboard-tracked PTY). live_session is the only signal
        # available — trust it.
        if not has_live_worker and agent_session_mode == "resident":
            has_live_worker = True
    # Task 1.6 (2026-05-30): standalone-channel-sidecar deliverability gate —
    # runtime-agnostic for channel-enabled managed agents. claude's sidecar
    # runs inside the claude-aify wrapper PTY, so the terminal_sessions check
    # above is its liveness proof and this branch is a no-op for it (it has no
    # separate channel-sidecar bridge row). hermes's sidecar
    # (hermes-channel.js) is a SEPARATE process that owns no PTY — its liveness
    # proof is a fresh channel-sidecar bridge heartbeat. Without this, a
    # channel-enabled managed hermes with no live_session/terminal would have
    # has_live_worker=False and report `available` even while its sidecar is
    # actively delivering; with it, `online` is gated on REAL deliverability
    # (channelEnabled AND a live sidecar heartbeat) and falls back to
    # `available` the moment the sidecar dies — never a falsely positive online.
    # ASYMMETRY(hermes): hermes is the runtime that needs the standalone-sidecar
    # liveness probe because it has no wrapper PTY in the channel path; claude
    # is covered by its PTY terminal_session and harmlessly passes through here.
    channel_managed_no_sidecar = False
    # #166: distinguish "sidecar is alive but the console PTY is dead" (a headless
    # orphan being reaped) from a genuinely dead sidecar — they need different
    # operator-facing reasons. Both still produce `available` (not deliverable).
    channel_managed_no_console = False
    runtime_for_delivery = _normalize_runtime(agent_row["runtime"] or "")
    if (
        agent_session_mode == "managed"
        and runtime_for_delivery in _CHANNEL_SIDECAR_DELIVERY_RUNTIMES
    ):
        # status-F1 (refined 2026-06-01, Workstream B; extended to hermes WS3
        # 2026-06-02): a managed claude/hermes worker IS its visible console PTY;
        # the channel-sidecar (claude-channel.js / the hermes delivery loop) is the
        # actual claimer that delivers. Visible-TUI is a HARD requirement, so
        # `online` REQUIRES BOTH a live console PTY AND a live channel sidecar — a
        # live console with a dead claimer is the operator-observed "online but
        # deaf" bug. A live sidecar with NO console is a headless orphan worker
        # (reaped by _reconcile_managed_worker_hygiene) → report `available`, never a
        # falsely-positive `online`. A live console with a dead sidecar is also not
        # deliverable → `available` (the original status-F1 intent, preserved).
        sidecar_live = await _has_live_channel_sidecar(db, agent_row["id"])
        console_live = await _has_live_terminal_session(db, agent_row["id"])
        if sidecar_live and console_live:
            has_live_worker = True
        else:
            has_live_worker = False
            if sidecar_live and not console_live:
                # Headless orphan: the delivery sidecar is alive but the visible
                # console PTY is gone (a visible-TUI violation being reaped by
                # _reconcile_managed_worker_hygiene). The sidecar is NOT the issue.
                channel_managed_no_console = True
            else:
                channel_managed_no_sidecar = True
    elif (
        not has_live_worker
        and agent_session_mode == "managed"
        and _channel_flag_enabled(_json_loads_or(agent_row["runtime_config"], {}))
    ):
        # Standalone channel-sidecar liveness for channel-flag runtimes that have
        # no wrapper PTY (hermes hermes-channel.js). Only fills in has_live_worker
        # when the PTY signal is absent — see ASYMMETRY(hermes) note above.
        if await _has_live_channel_sidecar(db, agent_row["id"]):
            has_live_worker = True
        else:
            channel_managed_no_sidecar = True
    elif (
        not has_live_worker
        and agent_session_mode == "managed"
        and runtime_for_delivery == "codex"
    ):
        # FIX B3 (2026-06-03): a managed CODEX run hosted by a wrapper-backed
        # worker proves liveness with a fresh, non-superseded
        # `managed-wrapper-child` bridge heartbeat (the visible console's
        # in-session aify-comms MCP) — mirroring the hermes channel-sidecar gate
        # above. Without this, a transient app-server close (now no longer
        # instant-fatal per FIX B1) could fail the terminal rows → has_live_worker
        # stays False → the agent flips to `available` mid-work even while its
        # console is live and heartbeating. The wrapper-child heartbeat is the
        # real deliverability proof, so honor it here.
        if await _has_live_managed_wrapper_child(db, agent_row["id"]):
            has_live_worker = True
    return _WorkerLiveness(has_live_worker, channel_managed_no_sidecar, channel_managed_no_console)


async def _has_live_worker_for(db, agent_row, *, settings=None) -> bool:
    """True when the agent has a LIVE serving worker (managed: console+sidecar /
    channel-sidecar / wrapper-child; resident: live tracked session/terminal).

    Thin boolean wrapper over _worker_liveness_for — the shared definition used by
    BOTH the legacy _compute_live_status_cache derivation and the event-engine
    _gather_status_inputs, so old/new never disagree on worker liveness. Resolves
    `live_session` from the agent's current session row exactly as the legacy path
    does (a live agent_sessions.status), so the result matches for a given DB state.
    """
    agent_session_mode = _normalize_session_mode(agent_row["session_mode"] or "resident")
    session_row = await _current_agent_session_row(db, agent_row["id"])
    session_status = str((session_row["status"] if session_row else "") or "").strip().lower()
    live_session = session_status in _LIVE_SESSION_STATUSES
    result = await _worker_liveness_for(
        db, agent_row, agent_session_mode=agent_session_mode, live_session=live_session
    )
    return result.has_live_worker


async def _gather_status_inputs(db, agent_row, *, settings=None) -> StatusInputs:
    """Build a StatusInputs from the SAME live signals the legacy derivation reads.

    No new derivation logic — just adapts existing signals (agent_status_state
    turn flags, _has_live_worker_for, _managed_owning_environment_row /
    _environment_effective_status for env reachability, _resident_bridge_is_fresh
    for resident liveness) into the engine's pure input contract. status v2.
    """
    settings = settings or await _load_settings(db)
    aid = agent_row["id"]
    mode = _normalize_session_mode(agent_row["session_mode"] or "resident")
    st = await (await db.execute(
        "SELECT in_turn, awaiting_input, last_event, last_event_at FROM agent_status_state WHERE agent_id=?", (aid,))).fetchone()
    in_turn = bool(st and st["in_turn"])
    awaiting_stored = bool(st and st["awaiting_input"])
    # status v2 (Fix B, 2026-06-05): in_turn staleness backstop. The OLD engine
    # clamps a stuck `working` via TURN_BUSY_BACKSTOP_SECONDS, but the NEW engine
    # had NO ceiling on in_turn — so an agent with a turn-START signal but a
    # DROPPED/absent turn-END (e.g. resident hermes, which has a start hook but no
    # end hook) would latch `working` forever. Treat in_turn as ended once the
    # row's last_event_at is older than the same backstop (dropped-event safety).
    if in_turn:
        last_event_epoch = _iso_to_epoch(st["last_event_at"] if st else "")
        if last_event_epoch and (
            datetime.now(timezone.utc).timestamp() - last_event_epoch
        ) > TURN_BUSY_BACKSTOP_SECONDS:
            in_turn = False
    # PURE-EVENT (2026-06-19): the turn-end GRACE was removed from BOTH status paths — this
    # WS-push path (_gather_status_inputs) and the byproduct/poll path (_compute_live_status_cache).
    # It held in_turn for 20s after a turn-END to mask a managed wrapper's premature Stop, but
    # that 20s time-decay is exactly what the operator rejects, and leaving it ONLY here made the
    # pushed status disagree with the polled status for 20s. The flap is fixed at the SOURCE (fast
    # bridge turn detectors re-assert a premature clear within a tick); derive() stays pure-event.
    # DISABLED = explicit stop OR wake disabled (launch_mode='none' — the operator's "Stop
    # wake"). The engine only knew 'stopped' (2026-06-12 audit): wake-disabled agents served
    # `available` under status_engine=new — inviting sends that can never wake them — while
    # the legacy path correctly said offline (Phase 3: offline = explicit disable). This was
    # the bulk of the old/new status-disagreement log noise (ef-* fleet).
    disabled = (
        str(agent_row["status"] or "").lower() == "stopped"
        or str(agent_row["launch_mode"] or "").lower() == "none"
    )
    # Compute the live-worker signal first (it gates the console-working lease below), then
    # fold the worker-gated spinner lease into in_turn — MUST match the byproduct path so the
    # WS-push status equals the served poll status (bughunt: lease was missing here).
    console_lease = await _console_working_lease_fresh(db, aid)
    if mode == "managed":
        env_row = await _managed_owning_environment_row(db, agent_row, resolved_environment_id="")
        env_reachable = _managed_env_reachable(agent_row, env_row, settings)
        worker_present = await _has_live_worker_for(db, agent_row, settings=settings)
        live_signal = worker_present
    else:
        worker_present = await _resident_bridge_is_fresh(db, agent_row,
            lease_seconds=int(settings.get("resident_lease_seconds", 150) or 150))
        live_signal = worker_present
    in_turn = in_turn or (console_lease and live_signal)
    # WS-5 (2026-06-17): make `blocked` reachable under new — an in-turn agent whose console
    # tail looks like it awaits operator input derives `blocked`. Gate on the (lease-folded)
    # in_turn so the terminal read is bounded to agents currently mid-turn.
    awaiting = awaiting_stored or (in_turn and await _agent_awaiting_input(db, aid))
    if mode == "managed":
        # WS-12 (2026-06-17): a managed console that is up but whose sidecar hasn't claimed yet
        # is BOOTING → display `online` (parity with the legacy display-only promotion). Only
        # relevant when it would otherwise read `available` (no worker, env reachable).
        console_booting = (
            not worker_present and env_reachable
            and await _managed_console_is_booting(db, aid)
        )
        config_defect = ""
        if not worker_present and env_reachable and not console_booting:
            config_defect = await _agent_config_defect(db, agent_row, mode)
        # The EARLIER boot phase than console_booting: a claimed spawn whose worker has not appeared
        # yet, bounded by SPAWN_STARTING_WINDOW_SECONDS so a spawn that never produces one stops
        # claiming to be on its way. Only computed when it could change the answer.
        spawn_starting = (
            not worker_present and env_reachable and not console_booting and not config_defect
            and await _managed_spawn_is_starting(db, aid)
        )
        return StatusInputs(mode=mode, alive=worker_present, in_turn=in_turn, awaiting_input=awaiting,
                            worker_present=worker_present, env_reachable=env_reachable, disabled=disabled,
                            bridge_stale=False, has_live_session=worker_present,
                            console_booting=console_booting, config_defect=config_defect,
                            spawn_starting=spawn_starting)
    # Phase I flip parity: a resident in a `*-missing-handle` wake-mode (no usable wake
    # handle — e.g. resident hermes with no live gatewayUrl, resident codex/pi without a
    # sessionHandle) CANNOT be woken, so it reads `stale` even if a bridge looks fresh
    # (mirrors the legacy resident missing-handle gate; matches the dashboard's red dot).
    missing_handle = str(_agent_wake_mode(agent_row) or "").endswith("-missing-handle")
    return StatusInputs(mode=mode, alive=worker_present, in_turn=in_turn, awaiting_input=awaiting,
                        worker_present=worker_present, env_reachable=True, disabled=disabled,
                        bridge_stale=(not worker_present) or missing_handle, has_live_session=worker_present,
                        console_booting=False,
                        config_defect=await _agent_config_defect(db, agent_row, mode, missing_handle=missing_handle))


async def _agent_config_defect(db, agent_row, mode: str, *, missing_handle: bool = False) -> str:
    """Why this identity can NEVER be started, or "" if it can.

    Operator-requested 2026-08-03. Both fallthroughs this feeds used to report a state that
    quietly promises recovery: a managed identity with nothing to spawn from reported
    `available`, which tells the operator "just send to it and it will cold-start", and a
    resident with no wake handle reported `offline`, which reads as "not here right now".
    Both are false, in the direction that costs the most — the operator hunts a delivery bug
    that does not exist. This returns the DEFECT so status can say so instead.

    Deliberately narrow: only conditions under which starting is structurally impossible.
    A status that cried misconfigured on a recoverable agent would be worse than the promise it
    replaces — and the first cut of this DID. It also flagged a managed agent with no spawn spec,
    which is wrong: the cold-start path synthesises a spawn request from the environment, so a
    spec-less agent starts fine. An existing parity test caught it. What remains are the two
    conditions that no start path can route around: an unlaunchable runtime, and a resident with
    no wake handle.
    """
    if mode != "managed":
        if missing_handle:
            return f"no usable wake handle (wakeMode={_agent_wake_mode(agent_row) or 'unknown'})"
        return ""
    runtime = _normalize_runtime(agent_row["runtime"] or "") if "_normalize_runtime" in globals() else str(agent_row["runtime"] or "").strip().lower()
    if runtime not in _LAUNCHABLE_RUNTIMES:
        return f"runtime {runtime or '(unset)'!r} cannot be launched — no adapter can start it"
    return ""


async def engine_status(db, agent_row, *, settings=None) -> str:
    """status v2: serve one of VALID_STATUSES from the pure engine."""
    return derive(await _gather_status_inputs(db, agent_row, settings=settings))


async def _compute_live_status_cache(db, agent_row, *, settings: Optional[dict[str, Any]] = None, now: Optional[str] = None) -> dict[str, Any]:
    settings = settings or await _load_settings(db)
    now = now or _now()
    manual_status = str(agent_row["status"] or "").strip().lower()
    if manual_status in _MANUAL_STATUSES:
        return {
            "status": manual_status,
            "reason": _row_status_note(agent_row),
            "environment_id": "",
            "session_id": "",
            "terminal_id": "",
            "active_run_id": "",
            "refresh_after": "9999-12-31T23:59:59Z",
            "updated_at": now,
        }
    session_row = await _current_agent_session_row(db, agent_row["id"])
    active_run = await _current_active_run_row(db, agent_row["id"])
    channel_pending_reply_run = await _current_channel_awaiting_reply_run_row(db, agent_row["id"])
    # Authoritative mid-turn signal pushed by the bridge (contract). Fresh
    # turn_busy=1 means the runtime is executing a turn right now → working,
    # even when the dispatch row is delivered/ambiguous. Stale (no refresh
    # within TURN_BUSY_STALE_SECONDS) is treated as not-busy.
    turn_busy = False
    turn_runtime = ""
    turn_updated_at = ""
    # Plan 4 task 12 (2026-05-25): `ready` is the bridge-pushed
    # handshake-complete signal. It remains an internal readiness bit; the
    # public idle-live status is `online` so operators do not see both
    # `ready` and `available` as competing positive states.
    turn_state_ready = False
    try:
        _tb = await (await db.execute(
            "SELECT turn_busy, turn_runtime, turn_updated_at, ready FROM agent_turn_state WHERE agent_id = ?",
            (agent_row["id"],),
        )).fetchone()
        if _tb:
            if int(_tb["turn_busy"] or 0) == 1:
                _age = datetime.now(timezone.utc).timestamp() - _iso_to_epoch(str(_tb["turn_updated_at"] or ""))
                # WS5 Task 5.2/5.3: STATUS staleness uses the LONG backstop. The
                # turn-END event (POST /turn-end) is the primary clear; this window
                # only catches a DROPPED event, so it sits at the single long
                # wall-clock ceiling rather than racing the re-pulse cadence.
                if _iso_to_epoch(str(_tb["turn_updated_at"] or "")) and _age <= TURN_BUSY_BACKSTOP_SECONDS:
                    turn_busy = True
                    turn_runtime = str(_tb["turn_runtime"] or "").strip()
                    turn_updated_at = str(_tb["turn_updated_at"] or "").strip()
            # PURE-EVENT (2026-06-19): the turn-end GRACE (#224, 20s) was REMOVED. It held
            # `working` for 20s after turn_busy cleared to mask a managed claude's premature/
            # duplicate Stop hooks — a TIME-BASED hold that (a) stacked on the hermes bridge's
            # 9s idle-debounce to show "working" ~30s after a real idle (operator-reported), and
            # (b) is exactly the time-decay the status engine must not have. The flap is now
            # fixed AT THE SOURCE: the bridge turn detectors (hermes gateway / claude transcript)
            # only clear turn_busy on EVENT-confirmed end, and run fast enough to re-assert a
            # premature clear within a tick. Status here is pure-event: turn_busy=1 (within the
            # far 30-min wedged-bridge backstop) AND live → working; otherwise online.
            try:
                turn_state_ready = int(_tb["ready"] or 0) == 1
            except (IndexError, KeyError):
                # Pre-migration row (column absent on a foreign DB schema).
                turn_state_ready = False
    except Exception:
        turn_busy = False
        turn_state_ready = False
    # Console-working lease (2026-06-05): a fresh spinner-gated lease is the managed-claude
    # "working" signal the per-completed-message transcript can't see (a long thinking phase
    # shows the last ENDED message). Read it HERE, but fold it into turn_busy / the v2 in_turn
    # input only AFTER worker liveness is known (below) — gated on a live worker so it can
    # never manufacture `working` for a dead/available agent (additive-only contract).
    console_working_lease = False
    console_lease_iso = ""
    subagents_active = False
    try:
        _cw = await (await db.execute(
            "SELECT working_at, subagents_at FROM agent_console_signal WHERE agent_id = ?",
            (agent_row["id"],),
        )).fetchone()
        if _cw:
            _cw_iso = str(_cw["working_at"] or "").strip()
            _seen = _iso_to_epoch(_cw_iso)
            if _seen and datetime.now(timezone.utc).timestamp() - _seen <= CONSOLE_WORKING_LEASE_SECONDS:
                console_working_lease = True
                console_lease_iso = _cw_iso
            # Subagents mini-tag (2026-06-11): the bridge stamps subagents_at while the
            # claude background-agents manager shows a RUNNING row. Same TTL as the lease.
            _sa_seen = _iso_to_epoch(str(_cw["subagents_at"] or "").strip()) if "subagents_at" in _cw.keys() else 0
            if _sa_seen and datetime.now(timezone.utc).timestamp() - _sa_seen <= CONSOLE_WORKING_LEASE_SECONDS:
                subagents_active = True
    except Exception:
        console_working_lease = False
    runtime_state = _json_loads_or(agent_row["runtime_state"], {})
    environment_id = str((session_row["environment_id"] if session_row else "") or runtime_state.get("environmentId") or "").strip()
    env_row = None
    env_status = ""
    env_bridge_id = ""
    env_last_seen = ""
    if environment_id:
        env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))).fetchone()
        env_last_seen = str((env_row["last_seen"] if env_row else "") or "").strip()
        env_status = _environment_effective_status(env_row, offline_seconds=max(30, int(settings.get("environment_offline_seconds", 90) or 90))) if env_row else "offline"
        env_bridge_id = str((env_row["bridge_id"] if env_row else "") or "").strip()
    session_id = str((session_row["id"] if session_row else "") or "").strip()
    terminal_id = str((session_row["terminal_id"] if session_row and "terminal_id" in session_row.keys() else "") or "").strip()
    session_status = str((session_row["status"] if session_row else "") or "").strip().lower()
    terminal_status = str((session_row["terminal_status"] if session_row and "terminal_status" in session_row.keys() else "") or "").strip().lower()
    session_bridge_id = str((session_row["owner_bridge_id"] if session_row and "owner_bridge_id" in session_row.keys() else "") or "").strip()
    agent_last_seen = str(agent_row["last_seen"] or "").strip()
    # A live session stays reachable across bridge restarts: a new bridge
    # instance for the same environment re-adopts it on the next dispatch
    # claim, and dispatch routing safety is enforced separately by the
    # superseded-bridge checks. So a bridge-instance id change must NOT by
    # itself mark a running session offline -- only genuine env-down or
    # heartbeat staleness should. Stale "running" rows are still caught by
    # the env-offline branch below and the heartbeat-freshness else-branch.
    live_session = session_status in _LIVE_SESSION_STATUSES
    # New status taxonomy (persistent-worker model — see
    # docs/plans/persistent-worker-status-taxonomy.md).
    # `has_live_worker` discriminates `available` (env online, no
    # worker) from `online` (worker alive, idle). The "worker" is
    # whichever runtime process actually serves dispatches:
    #   - Virtual rpc child (pi managed, hermes managed) → a
    #     terminal_session row with command in VIRTUAL_RPC_COMMAND_SET
    #     and active status.
    #   - Wrapper PTY (claude-aify, codex-aify, hermes-aify, pi-aify,
    #     omp-aify, opencode wrapper) → terminal_session whose command
    #     contains "-aify" or "opencode", with active status.
    #   - Resident without any terminal row → fall back to live_session
    #     (operator launched the wrapper outside the dashboard's
    #     terminal_sessions tracking).
    # A live agent_session ALONE is NOT enough — the bridge keeps the
    # row across worker restarts (graph-lead symptom: Console
    # stopped, session row stale-running, agent should be `available`
    # not `online`).
    agent_session_mode = _normalize_session_mode(agent_row["session_mode"] or "resident")
    # status v2 (2026-06-04): capture the raw resident bridge-freshness ONCE so the
    # StatusInputs byproduct assembled below can reuse it without a second
    # _resident_bridge_is_fresh call. Mirrors _gather_status_inputs, which calls it
    # UNGATED for residents; the legacy resident_bridge_stale below stays gated on
    # the resident-run capability exactly as before (behavior-preserving).
    resident_bridge_fresh: Optional[bool] = None
    if agent_session_mode == "resident":
        resident_bridge_fresh = await _resident_bridge_is_fresh(
            db,
            agent_row,
            lease_seconds=int(settings.get("resident_lease_seconds", 150) or 150),
        )
    resident_bridge_stale = False
    if agent_session_mode == "resident" and "resident-run" in _row_capabilities(agent_row):
        resident_bridge_stale = not resident_bridge_fresh
    # fix/resident-hermes-status (2026-06-02): a resident agent whose wake-mode is
    # a `*-missing-handle` mode has NO usable wake handle (resident hermes with no
    # usable gatewayUrl; resident codex/opencode/pi with no sessionHandle) — it
    # cannot be woken at all, so it is NOT `available`. It must read `stale`,
    # CONSISTENT with the dashboard dot, which already derives a red/unreachable
    # dot from the non-live-wake wake-mode (operator-reported `available`+red+
    # "Hermes missing handle" split). NOTE: the resident_bridge_stale gate above
    # is itself gated on `"resident-run" in _row_capabilities(...)`, and
    # _row_capabilities STRIPS resident-run for a hermes with no gatewayUrl — so a
    # missing-handle resident never reaches that gate and would otherwise fall
    # through to `available`. This flag closes that hole at the same liveness
    # altitude. A genuinely-live resident (fresh bridge + usable handle →
    # `*-live`/`-thread-resume`) is unaffected. Excludes `presence-only`
    # (opencode/pi resident) and inbox/`message-only` agents, which are not
    # wake-handle-backed targets and have their own taxonomy.
    resident_missing_handle = False
    if agent_session_mode == "resident":
        _wake_mode = _agent_wake_mode(agent_row)
        if _wake_mode.endswith("-missing-handle"):
            resident_missing_handle = True
            resident_bridge_stale = True
    # has_live_worker (+ the two channel-sidecar reason flags) is now decided by
    # the SHARED _worker_liveness_for helper so the legacy derivation and the
    # event engine (_gather_status_inputs → _has_live_worker_for) can never
    # disagree on worker liveness. Behavior-preserving extraction — same inputs
    # (agent_session_mode, live_session), same result.
    _worker_live = await _worker_liveness_for(
        db, agent_row, agent_session_mode=agent_session_mode, live_session=live_session
    )
    has_live_worker = _worker_live.has_live_worker
    channel_managed_no_sidecar = _worker_live.channel_managed_no_sidecar
    channel_managed_no_console = _worker_live.channel_managed_no_console
    # FIX B (2026-06-02): a MANAGED agent can only be spawned/hosted by its OWNING
    # environment bridge. If that env bridge is offline/stale, the agent is
    # effectively offline — even when a surviving detached delivery loop keeps a
    # fresh sidecar/lease/heartbeat (which would otherwise compute `online`). The
    # operator killed the `aify-comms` env bridge and managed agents stayed
    # `available`/`online` for exactly this reason: the env-bound offline branch
    # below only fires when `environment_id` resolved from a LIVE session row /
    # runtime_state, both absent once the worker died. This gate resolves the
    # STORED owning environment (runtime_config.environmentId / machine_id+runtime
    # match) and hard-forces offline, short-circuiting the online/available
    # derivation. Resident agents are EXCLUDED — their liveness is the resident
    # bridge, not the env bridge — so a down env bridge must not force them offline.
    managed_env_bridge_offline = False
    if agent_session_mode == "managed":
        owning_env_row = await _managed_owning_environment_row(
            db, agent_row, resolved_environment_id=environment_id
        )
        if owning_env_row is not None:
            owning_env_status = _environment_effective_status(
                owning_env_row,
                offline_seconds=max(30, int(settings.get("environment_offline_seconds", 90) or 90)),
            )
            if owning_env_status not in {"online", "degraded"}:
                managed_env_bridge_offline = True
                # Bind environment_id so the reason/offline branch below and the
                # cache row reflect the resolved owning environment.
                if not environment_id:
                    environment_id = str(owning_env_row["id"] or "").strip()
                    env_status = owning_env_status
                    env_last_seen = str((owning_env_row["last_seen"] or "")).strip()
    if managed_env_bridge_offline:
        # Owning env bridge is down → hard offline regardless of any surviving loop.
        has_live_worker = False
        effective_status = "offline"
    elif has_live_worker:
        # A live worker that is not handling a turn is public `online`.
        # `turn_state_ready` remains useful internally for readiness and cache
        # invalidation, but is not a separate user-facing agent status.
        effective_status = "online"
    elif environment_id and env_status not in {"online", "degraded"}:
        # An env IS bound but it's unreachable → offline. Unbound agents
        # (no environment_id yet) fall through to "available" — they can
        # still receive a message, the dispatch path resolves the env at
        # claim time.
        effective_status = "offline"
    else:
        effective_status = "available"
    # Fold the console-working lease into turn_busy now that worker liveness is known.
    # Gated on has_live_worker so it can NEVER manufacture `working` for a dead/available
    # agent — only a live managed worker showing its spinner reads `working` (the
    # turn_busy branch below). Additive: it never clears turn_busy.
    if console_working_lease and has_live_worker and not turn_busy:
        turn_busy = True
        if not turn_runtime:
            turn_runtime = "claude-code"
    reason = ""
    awaiting_reply = False  # set True when the agent is idle but owes a channel reply
    terminal_input_hint = ""
    if (
        _normalize_runtime(str(agent_row["runtime"] or "")) == "claude-code"
        and terminal_id
        and (active_run or (agent_session_mode == "managed" and has_live_worker))
    ):
        try:
            terminal_row = await (await db.execute(
                "SELECT output, cols FROM terminal_sessions WHERE id = ?",
                (terminal_id,),
            )).fetchone()
            terminal_input_hint = _terminal_prompt_hint_from_raw(
                f"term:{terminal_id}",
                terminal_row["output"] if terminal_row else "",
                (terminal_row["cols"] if terminal_row and "cols" in terminal_row.keys() else 0),
            )
        except Exception:
            terminal_input_hint = ""
    active_run_runtime = _normalize_runtime(str(active_run["runtime"] or "")) if active_run else ""
    active_run_mode = str(active_run["dispatch_mode"] or "").strip().lower() if active_run else ""
    active_run_terminal_missing = (
        active_run
        and active_run_mode == "terminal"
        and (not terminal_id or terminal_status not in _TERMINAL_ACTIVE_STATUSES)
    )
    if managed_env_bridge_offline:
        # FIX B: owning env bridge is down — hard offline takes precedence over the
        # active-run/terminal derivations below (only the env bridge can host the
        # worker, so any surviving run is moot).
        effective_status = "offline"
        reason = (
            f'Owning environment "{environment_id}" is {env_status or "offline"}; '
            "only its bridge can host this managed worker."
        )
    elif active_run_terminal_missing:
        effective_status = "blocked"
        reason = f'Managed terminal-backed active run has no live terminal backing. Active run: {active_run["subject"] or active_run["id"]}.'
    elif (
        environment_id
        and env_status
        and env_status not in {"online", "degraded"}
        and not (agent_session_mode == "resident" and not resident_bridge_stale)
    ):
        effective_status = "offline"
        reason = f'Environment "{environment_id}" is {env_status}.'
    elif (
        agent_session_mode != "managed"
        and session_bridge_id
        and env_bridge_id
        and session_bridge_id != env_bridge_id
        and not live_session
        and not active_run
    ):
        # STATUS POLICY (2026-06-04): a MANAGED agent is `offline` ONLY when it is
        # disabled/stopped OR its owning environment is unreachable (both handled
        # above: managed_env_bridge_offline + the env-unreachable branches). An
        # orphaned session row whose owning bridge != the current env bridge just
        # means the previous WORKER died — with a reachable env the agent is still
        # lazy-autostartable, so it must rest at `available` (the base derivation at
        # ~L4041), NOT be demoted to offline here. Excluding managed keeps this
        # branch for resident-style sessions, whose liveness is their own bridge.
        effective_status = "offline"
        reason = "Current environment bridge no longer owns the active session."
    elif resident_bridge_stale and not active_run:
        # An expired resident bridge means a DEAD worker → `offline` (the proof-based
        # rewrite dropped the resident-only `stale` label; a lapsed bridge lease IS
        # offline), even when the agent owes a channel reply. (Previously `and not
        # channel_pending_reply_run`
        # suppressed this so the channel-pending branch could manufacture `online`
        # for a dead agent — the FIX-3 bug. The channel-pending branch now refuses
        # to upgrade a dead worker, so this stale derivation is the correct landing.)
        #
        # pure-event-status change #2 (2026-06-02): liveness wins over turn_busy.
        # The `and not turn_busy` guard was REMOVED here. With STATUS now pure-event
        # (the short status window is gone — change #3), a DEAD resident stuck with a
        # lingering turn_busy=1 (a missed turn-end on a now-dead worker) would have
        # SKIPPED this stale branch and fallen into `elif turn_busy → working`, i.e.
        # working-forever. The resident bridge lease (150s, _resident_bridge_is_fresh)
        # is the liveness signal: an expired bridge is a dead worker regardless of any
        # turn_busy=1, so it must derive offline BEFORE the turn_busy branch is reached.
        effective_status = "offline"
        reason = "Resident bridge heartbeat is gone; restart the resident wrapper or switch to managed."
    # A console terminal reaching an end state returns ownership to managed (the
    # runtime contract reverts owner_mode to managed on stop/fail). So it is a
    # fallback-to-managed candidate, not final unavailability: fall through to
    # active-run / heartbeat-freshness, which is the real source of truth.
    elif active_run and terminal_input_hint:
        effective_status = "blocked"
        reason = f'{terminal_input_hint} Active run: {active_run["subject"] or active_run["id"]}.'
    elif (
        agent_session_mode == "managed"
        and has_live_worker
        and terminal_input_hint
        and terminal_status in _TERMINAL_ACTIVE_STATUSES
    ):
        effective_status = "blocked"
        reason = terminal_input_hint
    elif active_run:
        effective_status = "working"
        reason = f'Active run: {active_run["subject"] or active_run["id"]}.'
    elif turn_busy:
        effective_status = "working"
        reason = f"Executing turn ({turn_runtime})." if turn_runtime else "Executing turn."
    elif channel_pending_reply_run:
        # Status-split (2026-05-31): reaching this branch means NOT active_run
        # and NOT turn_busy — the turn ENDED, the agent is IDLE but owes a reply.
        # That is NOT "working" (actively computing) — showing orange working for
        # an idle agent was the operator-reported "blink when not working". It is
        # `online` with an `awaitingReply` flag (the reminder loop nudges it; the
        # Work Loop tracks the open contract). `working` is reserved for a fresh
        # turn_busy or a claimed/running run. NOTE: the runtime's own turn-end
        # signal (claude Stop hook / hermes post_llm_call / codex turn/completed /
        # pi agent_end) clears turn_busy precisely; this branch is the
        # idle-owes-reply state after that.
        # FIX (2026-06-01): only show `online` when the worker is actually live.
        # A DEAD worker that owes a reply must NOT be manufactured into `online`
        # (visible-TUI truthfulness): a managed claude with a dead console/sidecar
        # has has_live_worker=False (status-F1), and a resident with a stale bridge
        # is positively dead. In either case fall through so the
        # available/stale/offline derivation below stands. A live resident with no
        # tracked terminal row (resident_bridge_stale=False, has_live_worker may be
        # False) is NOT dead and keeps the online-awaiting-reply state.
        worker_is_dead = (
            (agent_session_mode == "managed" and not has_live_worker)
            or resident_bridge_stale
        )
        if not worker_is_dead:
            awaiting_reply = True
            if effective_status not in {"offline", "blocked"}:
                effective_status = "online"
            reason = (
                f'Idle — awaiting reply: '
                f'{channel_pending_reply_run["subject"] or channel_pending_reply_run["id"]}.'
            )
    elif session_status in {"recovering", "restarting"} or terminal_status == "stopping":
        effective_status = "working"
        reason = session_status or terminal_status or "Session is transitioning."
    # NOTE: "working" deliberately requires a tracked active run/turn (or a
    # genuine recover/restart transition) — NOT console attachment or console
    # byte activity. Long-lived managed consoles emit ambient output (prompt
    # redraws, keepalives) while the agent is idle; treating that as "working"
    # made idle agents show working forever. An attached-but-runless console
    # is reachable, so it falls through to the heartbeat branch as "active",
    # never "working". (Supersedes the B1 / console-activity heuristics.)
    else:
        # Proof-based rewrite (2026-06-18): the time-decay staleness block that lived
        # here (idle_minutes→`idle`, offline_minutes→`offline`) was REMOVED. It only ever
        # set `effective_status`, which is a byproduct overridden by derive() — and derive()
        # (the authority) does NOT demote a live-but-quiet agent by wall-clock minutes:
        # `offline` comes from worker/bridge liveness, and `idle` no longer exists. Heartbeat
        # liveness is enforced by `refresh_after` (agent_liveness_seconds) + has_live_worker,
        # not a minute threshold here.
        # Task 1.6: surface WHY a channel-enabled managed agent is only
        # `available` rather than deliverable — the channel sidecar
        # (hermes-channel.js) is not heartbeating. Only annotate when we
        # haven't already attached a more specific reason (e.g. offline).
        if effective_status == "available" and channel_managed_no_console and not reason:
            reason = "Worker has no visible console (headless orphan being reaped)."
        elif effective_status == "available" and channel_managed_no_sidecar:
            # BOOT vs DEAF (2026-06-05, operator-chosen): a live console whose sidecar hasn't
            # registered SINCE THE CONSOLE STARTED is BOOTING → DISPLAY `online` so the operator
            # doesn't miss the terminal. A console whose sidecar registered then died stays
            # `available` (not deliverable; 13c4ae8). DISPLAY-ONLY — has_live_worker is unchanged,
            # so a send during boot still QUEUES until the sidecar claims (routing untouched).
            # (Legacy-path display; live engine is `old`. A `status_engine=new` flip would need
            # the same signal in StatusInputs for parity.)
            if await _managed_console_is_booting(db, agent_row["id"]):
                effective_status = "online"
                if not reason:
                    reason = "Console booting (worker starting; deliverable once it claims)."
            elif not reason:
                reason = "No live channel sidecar heartbeat (not deliverable)."
    # NOTE (2026-06-05): a managed agent whose last session ended FAILED stays `available` by
    # design — it lazy-respawns on the next send (genuinely available-to-retry, NOT blocked; see
    # test_managed_codex_online_from_fresh_wrapper_child_bridge). The originally-reported
    # "stopped · Console attached" was a TRANSIENT teardown race during a hermes resume error,
    # removed at the root by the DB-validated resume fix (5c1617a); the dashboard console label
    # is the honest surface (never "attached" for a dead session — Dashboard Next).
    refresh_after = _status_refresh_after(
        agent_last_seen,
        env_last_seen,
        liveness_seconds=int(settings.get("agent_liveness_seconds", 90) or 90),
        env_offline_seconds=max(30, int(settings.get("environment_offline_seconds", 90) or 90)),
    )
    # When `working` is driven by a fresh turn_busy (NOT an active run, which has
    # its own lifecycle), clamp refresh_after to the turn-busy BACKSTOP window so a
    # DROPPED turn-end event self-heals at the single long ceiling (~15m) instead of
    # waiting out the 5-30min heartbeat windows. WS5 Task 5.2/5.3: the normal off-
    # working transition is the turn-END EVENT (which invalidates the cache
    # immediately via /turn-end), so this clamp is purely the dropped-event
    # backstop. `active_run` working is intentionally left untouched.
    if effective_status == "working" and turn_busy and not active_run and turn_updated_at:
        busy_deadline = _iso_add_seconds(turn_updated_at, TURN_BUSY_BACKSTOP_SECONDS)
        if busy_deadline:
            refresh_after = min([v for v in (refresh_after, busy_deadline) if v])
    # (Turn-end grace removed 2026-06-19 — pure-event; see the turn_busy block above.)
    # M2: when `working` is driven by the console-working lease (turn_updated_at is unset,
    # so the backstop clamp above is skipped), clamp refresh_after to the lease TTL so the
    # cache self-expires when the spinner stops — the bridge stops POSTing, so nothing else
    # forces a recompute, and the cached `working` would otherwise persist to the next
    # heartbeat window (minutes) rather than the 12s lease.
    if effective_status == "working" and console_working_lease and console_lease_iso:
        lease_deadline = _iso_add_seconds(console_lease_iso, CONSOLE_WORKING_LEASE_SECONDS)
        if lease_deadline:
            refresh_after = min([v for v in (refresh_after, lease_deadline) if v])
    # POLL-LOAD FIX (2026-06-18): a settled `offline` agent computes refresh_after from
    # agent_last_seen + liveness — ANCIENT for a long-dead agent, so it is PERMANENTLY expired
    # and gets re-derived + re-persisted on EVERY roster poll (GET /agents | /sessions), a
    # write storm that saturated the single SQLite writer (sustained `database is locked`).
    # An offline agent needs no poll-driven recompute: its status only changes via an explicit
    # cache-invalidating event (heartbeat/turn/operator action -> _invalidate_agent_live_state).
    # Push refresh_after to a moderate future horizon so the hot read path serves cache; the
    # reconcile sweep still re-validates it each horizon (env-return safety), recovery on any
    # real event is immediate via invalidation. (`stopped`/manual already short-circuit at the
    # top with a 9999 horizon.)
    if effective_status == "offline":
        offline_revalidate = int(settings.get("agent_offline_revalidate_seconds", OFFLINE_CACHE_REVALIDATE_SECONDS) or OFFLINE_CACHE_REVALIDATE_SECONDS)
        horizon = _iso_add_seconds(now, max(60, offline_revalidate))
        if horizon:
            refresh_after = horizon
    # status v2 (2026-06-04): assemble the engine's StatusInputs from the raw
    # signals THIS function already computed, so _refresh_agent_live_state can
    # derive the `new` status with a PURE derive() call instead of re-running the
    # full _gather_status_inputs double-gather (the 10x idle-CPU regression). This
    # MUST produce the same StatusInputs _gather_status_inputs does — the field
    # semantics below mirror it exactly (see _gather_status_inputs).
    #   - mode/disabled: same source rows.
    #   - in_turn/awaiting_input: one cheap indexed agent_status_state lookup (the
    #     SAME table _gather_status_inputs reads; the legacy derivation above uses
    #     agent_turn_state.turn_busy instead, so this single query is required).
    #   - worker_present (managed): the already-computed `has_live_worker` local —
    #     the SHARED _worker_liveness_for result, identical to _has_live_worker_for,
    #     so the expensive worker re-scan is eliminated.
    #   - env_reachable (managed): resolved exactly as _gather_status_inputs (owning
    #     env row with resolved_environment_id="" -> effective status in online/
    #     degraded). A cheap indexed env lookup, NOT the expensive worker re-scan.
    #   - resident liveness: the `resident_bridge_fresh` local captured above (the
    #     SAME _resident_bridge_is_fresh call _gather_status_inputs makes, computed
    #     once and reused).
    _si_st = await (await db.execute(
        "SELECT in_turn, awaiting_input, last_event_at FROM agent_status_state WHERE agent_id=?",
        (agent_row["id"],),
    )).fetchone()
    # M-B parity (2026-06-05): mirror the _gather_status_inputs in_turn staleness backstop
    # (Fix B) here too. This byproduct is the SERVED path under status_engine=new; without
    # the clamp a DROPPED/absent turn-END would latch `working` here forever while the
    # authoritative _gather_status_inputs would correctly clear it past the backstop — so the
    # "MUST produce the same StatusInputs" promise above would be violated for stale in_turn.
    _si_raw_in_turn = bool(_si_st and _si_st["in_turn"])
    if _si_raw_in_turn:
        _si_last_event_epoch = _iso_to_epoch(_si_st["last_event_at"] if _si_st else "")
        if _si_last_event_epoch and (
            datetime.now(timezone.utc).timestamp() - _si_last_event_epoch
        ) > TURN_BUSY_BACKSTOP_SECONDS:
            _si_raw_in_turn = False
    # H1: the console-working lease must feed BOTH engines. The v2 engine reads in_turn from
    # agent_status_state (which the lease never writes), so OR the worker-gated lease in here
    # too — otherwise the feature is a no-op under status_engine=new. (The lease has its OWN
    # short TTL, so OR-ing it after the staleness clamp can't resurrect a truly-stale turn.)
    _si_in_turn = _si_raw_in_turn or (console_working_lease and has_live_worker)
    _si_awaiting = bool(_si_st and _si_st["awaiting_input"])
    # WS-5 parity: compute the awaiting-input signal via the SAME helper _gather_status_inputs
    # uses (NOT the legacy terminal_input_hint above, which keys on the bound terminal_id) so
    # both StatusInputs builders agree. Gated on _si_in_turn (blocked only applies mid-turn).
    if _si_in_turn and not _si_awaiting:
        _si_awaiting = await _agent_awaiting_input(db, agent_row["id"])
    # Mirrors _gather_status_inputs exactly (the byproduct-parity promise): disabled =
    # stopped OR wake disabled (launch_mode='none') — see the 2026-06-12 audit note there.
    _si_disabled = (
        str(agent_row["status"] or "").lower() == "stopped"
        or str(agent_row["launch_mode"] or "").lower() == "none"
    )
    if agent_session_mode == "managed":
        _si_env_row = await _managed_owning_environment_row(db, agent_row, resolved_environment_id="")
        _si_env_reachable = _managed_env_reachable(agent_row, _si_env_row, settings)
        # WS-12 parity: booting-console → display online (same helper as _gather_status_inputs).
        _si_console_booting = (
            not has_live_worker and _si_env_reachable
            and await _managed_console_is_booting(db, agent_row["id"])
        )
        status_inputs = StatusInputs(
            mode=agent_session_mode, alive=has_live_worker, in_turn=_si_in_turn,
            awaiting_input=_si_awaiting, worker_present=has_live_worker,
            env_reachable=_si_env_reachable, disabled=_si_disabled,
            bridge_stale=False, has_live_session=has_live_worker,
            console_booting=_si_console_booting,
        )
    else:
        _si_fresh = bool(resident_bridge_fresh)
        # Phase I flip parity (see _gather_status_inputs): a *-missing-handle resident → stale.
        _si_missing_handle = str(_agent_wake_mode(agent_row) or "").endswith("-missing-handle")
        status_inputs = StatusInputs(
            mode=agent_session_mode, alive=_si_fresh, in_turn=_si_in_turn,
            awaiting_input=_si_awaiting, worker_present=_si_fresh,
            env_reachable=True, disabled=_si_disabled,
            bridge_stale=(not _si_fresh) or _si_missing_handle, has_live_session=_si_fresh,
            console_booting=False,
        )
    # Subagents mini-tag (2026-06-11): surfaced through the reason string (the dashboard
    # already derives nuances like awaiting-reply from it) so no payload-shape change.
    if subagents_active and effective_status == "working":
        reason = f"{reason} Running subagents.".strip()
    return {
        "status": effective_status,
        "reason": reason,
        "awaiting_reply": awaiting_reply,
        "environment_id": environment_id,
        "session_id": session_id,
        "terminal_id": terminal_id,
        "active_run_id": str((active_run["id"] if active_run else "") or "").strip(),
        "refresh_after": refresh_after,
        "updated_at": now,
        "status_inputs": status_inputs,
    }














async def _refresh_agent_live_state(db, agent_id: str, *, settings: Optional[dict[str, Any]] = None, now: Optional[str] = None):
    row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if not row:
        return None
    settings = settings or await _load_settings(db)
    cache = await _compute_live_status_cache(db, row, settings=settings, now=now)
    # status v2 flag-branch (2026-06-04). The served status is the cache `status`.
    # Under `status_engine=new` the event-driven engine becomes authoritative for
    # the served value; under `old` (default) the legacy derivation is unchanged.
    # Disagreements are always logged so the new engine can be validated before
    # the flip. Manual statuses (stop/disable) short-circuit the engine too — they
    # are operator overrides that both paths must honor identically.
    # Proof-based engine is the ONE authority (2026-06-18: the status_engine old|new flag is
    # gone). Manual statuses (stop/disable) are an operator override derive() already encodes
    # via the `disabled` input; we keep the short-circuit so a stopped agent never depends on
    # the rest of the input gather. The served status is derive() of the assembled inputs (a
    # PURE call on the byproduct _compute_live_status_cache already built — no second gather).
    if cache["status"] not in _MANUAL_STATUSES:
        try:
            _legacy_status = cache["status"]
            _derived = derive(cache["status_inputs"])
            # derive() is the ONE authority for the served status. `cache["reason"]`
            # (served as statusNote) was computed by the legacy cascade for the
            # legacy status; when derive() DISAGREES, that reason describes the
            # superseded status and contradicts what the operator sees (e.g. a
            # dead-worker-mid-turn: derive→"available" but reason="Active run: X").
            # Drop the stale reason on disagreement so the note never mismatches the
            # status. (Cosmetic-only: dispatch keys on worker_present, not reason.)
            if _derived != _legacy_status:
                cache["reason"] = ""
            cache["status"] = _derived
        except Exception:
            logger.exception("status derive failed for agent=%s; keeping computed status", agent_id)
    # Store in the in-memory cache — NOT the DB (was the write-storm source). No lock possible.
    _live_state_set(agent_id, cache)
    return cache










def _terminal_pi_idle_prompt_hint(output: str) -> str:
    """Detect Pi (omp) idle input prompt at the tail of terminal output.

    The omp interactive prompt renders a two-line input box:

        ╭── π  > ⬢ GPT-5.5 · ◕ high > 📁 C:\\tmp > ◫ 49.1%/272K ⟲ > $... ▶──╮
        ╰─                                                                ─╯

    When this idle box appears at the tail of the buffer and there is no
    active-thinking indicator below, pi is sitting at the input prompt
    waiting for new input — meaning whatever turn was in flight is done.
    Used by _close_idle_pi_terminal_run_without_reply the same way claude's
    idle-prompt detection closes PTY-delivered runs whose interactive
    runtime returned to ready state without a structured reply event.
    """
    clean = _ANSI_RE.sub("", str(output or ""))
    clean = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", clean)
    tail = clean[-3000:]
    if not tail:
        return ""
    # The bottom-border of the omp input box. Distinctive enough that
    # plain log content won't false-positive. Both upper and lower box
    # corners must be present near the tail to confirm idle state.
    has_top = ("▶──╮" in tail) or ("π" in tail and "⬢" in tail)
    has_bottom = "╰─" in tail and "─╯" in tail
    if not (has_top and has_bottom):
        return ""
    # Bail if a streaming-thinking marker appears AFTER the idle box —
    # would mean pi went back to thinking after a momentary prompt flash.
    last_box_idx = tail.rfind("╰─")
    suffix = tail[last_box_idx:]
    if re.search(r"(thinking|cogitating|streaming|honking|press\s+esc|esc\s+to\s+interrupt)", suffix, re.I):
        return ""
    return "Pi PTY returned to an idle prompt without an explicit reply."




LIST_AGENTS_REFRESH_LIMIT = 8


async def _refresh_expired_agent_live_states(db, *, settings: Optional[dict[str, Any]] = None, agent_ids: Optional[list[str]] = None, limit: Optional[int] = None) -> int:
    """Recompute expired/missing live-status entries INTO THE IN-MEMORY CACHE. Returns how many
    were refreshed. No DB writes happen here anymore — the status cache lives in _LIVE_STATE_CACHE
    (2026-06-18), so there is nothing to commit and a read can never take SQLite's write lock.

    `limit` bounds the per-call recompute count (CPU only) for the hot GET /agents path; the
    reconcile sweep calls it unbounded (limit=None). Missing entries are refreshed first, then
    the oldest, so the most-stale agents recompute soonest under the cap."""
    settings = settings or await _load_settings(db)
    now = _now()
    if agent_ids:
        ids = [str(a or "").strip() for a in agent_ids if str(a or "").strip()]
    else:
        rows = await (await db.execute("SELECT id FROM agents")).fetchall()
        ids = [r["id"] for r in rows]
    # Order: missing-from-cache first, then by oldest refresh_after — so the most-stale recompute
    # soonest when `limit` caps the batch.
    def _sort_key(aid: str):
        entry = status_cache._LIVE_STATE_CACHE.get(aid)
        if not entry:
            return (0, "")
        return (1, str(entry.get("refresh_after") or ""))
    ids.sort(key=_sort_key)
    refreshed = 0
    for aid in ids:
        if limit is not None and refreshed >= limit:
            break
        if _live_state_fresh(aid, now=now) is None:
            await _refresh_agent_live_state(db, aid, settings=settings, now=now)
            refreshed += 1
    return refreshed


async def _managed_environment_status(db, row) -> tuple[str, str, str]:
    if not row or _normalize_session_mode(row["session_mode"] or "resident") != "managed":
        return "", "", ""
    runtime_state = _json_loads_or(row["runtime_state"], {})
    environment_id = str(runtime_state.get("environmentId") or "").strip()
    if not environment_id:
        session_cursor = await db.execute(
            """
            SELECT environment_id
            FROM agent_sessions
            WHERE agent_id = ?
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (row["id"],),
        )
        session = await session_cursor.fetchone()
        environment_id = str((session["environment_id"] if session else "") or "").strip()
    if not environment_id:
        return "", "", ""

    settings = await _load_settings(db)
    env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
    env = await env_cursor.fetchone()
    env_status = _environment_effective_status(
        env,
        offline_seconds=settings.get("environment_offline_seconds", 90),
    ) if env else "offline"
    env_bridge = str((env["bridge_id"] if env else "") or "").strip()
    return environment_id, env_status, env_bridge


# OWNED BY service/reconcilers/spawn_lifecycle.py since v0.5 slice 2. Imported rather than
# re-declared: two literals with the same value today is precisely how finding N7 happened.
# Caught by my own pre-tag review, which is the only reason it is not shipping duplicated.
from service.reconcilers.spawn_lifecycle import SPAWN_ORPHAN_GRACE_SECONDS  # noqa: E402

# Grace before a spawn is finalized because its bound terminal reached a terminal
# status. Deliberately SHORTER than SPAWN_ORPHAN_GRACE_SECONDS: that reaper infers
# death from a missing bridge heartbeat and must be generous, whereas this one has
# PROOF (the terminal row itself says stopped/failed) and the cost of waiting is that
# the dead worker keeps suppressing its own respawn. Long enough to lose a rebind
# race — a managed respawn can create the new terminal seconds before the session is
# re-pointed at it, and the guard below also requires that no live terminal shares
# the session.










async def _repair_superseded_recovering_sessions(db) -> int:
    now = _now()
    cursor = await db.execute(
        """
        SELECT old.id
        FROM agent_sessions old
        WHERE old.status IN ('starting', 'recovering', 'restarting')
          AND EXISTS (
            SELECT 1
            FROM agent_sessions current
            WHERE current.agent_id = old.agent_id
              AND current.id != old.id
              AND current.status = 'running'
              AND COALESCE(NULLIF(current.last_seen, ''), NULLIF(current.started_at, ''), '') >=
                  COALESCE(NULLIF(old.last_seen, ''), NULLIF(old.started_at, ''), '')
          )
        """
    )
    rows = await cursor.fetchall()
    if not rows:
        return 0
    for row in rows:
        await db.execute(
            """
            UPDATE agent_sessions
            SET status = 'ended',
                ended_at = COALESCE(NULLIF(ended_at, ''), NULLIF(last_seen, ''), ?),
                last_seen = COALESCE(NULLIF(ended_at, ''), NULLIF(last_seen, ''), ?)
            WHERE id = ?
              AND status IN ('starting', 'recovering', 'restarting')
            """,
            (now, now, row["id"]),
        )
    await db.commit()
    return len(rows)


async def _repair_current_session_freshness(db) -> int:
    cursor = await db.execute(
        """
        SELECT id, last_seen, runtime_state
        FROM agents
        WHERE session_mode = 'managed'
          AND runtime_state IS NOT NULL
          AND runtime_state != ''
          AND runtime_state != '{}'
        """
    )
    repaired = 0
    for row in await cursor.fetchall():
        runtime_state = _json_loads_or(row["runtime_state"], {})
        if not (runtime_state.get("spawnRequestId") or runtime_state.get("environmentId")):
            continue
        before = db.total_changes
        await _touch_current_agent_session(db, row["id"], runtime_state, row["last_seen"] or _now())
        if db.total_changes > before:
            repaired += 1
    if repaired:
        await db.commit()
    return repaired




def _runtime_capability_for_environment(environment: dict[str, Any], runtime: str) -> Optional[dict[str, Any]]:
    normalized = _normalize_runtime(runtime)
    for item in environment.get("runtimes") or []:
        if _normalize_runtime(item.get("runtime") or "") == normalized:
            return item
    return None


def _environment_supports_terminal(environment: dict[str, Any], runtime: str) -> bool:
    if not bool(environment.get("terminal")) or not bool(environment.get("pty")):
        return False
    allowed = [
        _normalize_runtime(str(item or ""))
        for item in (environment.get("terminalRuntimes") or [])
        if str(item or "").strip()
    ]
    if allowed and _normalize_runtime(runtime) not in allowed:
        return False
    return True


def _environment_uses_windows_paths(environment: dict[str, Any]) -> bool:
    text = " ".join(
        str(environment.get(key) or "")
        for key in ("id", "os", "kind", "machineId")
    ).lower()
    if "win32" in text or "windows" in text:
        return True
    roots = [str(root or "").strip() for root in (environment.get("cwdRoots") or []) if str(root or "").strip()]
    return any(re.match(r"^[A-Za-z]:[\\/]", root) for root in roots)


def _normalize_workspace_for_environment(environment: dict[str, Any], workspace: str) -> str:
    value = str(workspace or "").strip()
    if not value:
        return ""
    if _environment_uses_windows_paths(environment):
        return value
    return value.replace("\\", "/")


def _workspace_root_for(environment: dict[str, Any], workspace: str) -> str:
    workspace_value = _normalize_workspace_for_environment(environment, workspace)
    roots = [str(root or "").strip() for root in (environment.get("cwdRoots") or []) if str(root or "").strip()]
    if not workspace_value or not roots:
        return roots[0] if roots else ""
    normalized_workspace = workspace_value.replace("\\", "/").rstrip("/")
    for root in roots:
        normalized_root = root.replace("\\", "/").rstrip("/")
        if normalized_workspace == normalized_root or normalized_workspace.startswith(normalized_root + "/"):
            return root
    raise HTTPException(400, f'Workspace "{workspace_value}" is outside the roots advertised by environment "{environment.get("id")}"')


def _workspace_for_environment(environment: dict[str, Any], requested_workspace: Optional[str], fallback_workspace: Optional[str] = "") -> tuple[str, str]:
    roots = [str(root or "").strip() for root in (environment.get("cwdRoots") or []) if str(root or "").strip()]
    workspace = _normalize_workspace_for_environment(environment, requested_workspace or fallback_workspace or "")
    if not workspace:
        workspace = roots[0] if roots else ""
    try:
        workspace_root = _workspace_root_for(environment, workspace)
    except HTTPException:
        if requested_workspace:
            raise
        workspace = _normalize_workspace_for_environment(environment, roots[0] if roots else "")
        workspace_root = _workspace_root_for(environment, workspace)
    if not workspace and workspace_root:
        workspace = workspace_root
    return workspace, workspace_root


def _normalize_roots(roots: Optional[list[str]]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for root in roots or []:
        value = str(root or "").strip()
        if not value or value.startswith("-"):
            continue
        key = value.replace("\\", "/").rstrip("/").lower()
        if key in seen:
            continue
        seen.add(key)
        result.append(value)
    return result


def _spawn_spec_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "agentId": row["agent_id"],
        "environmentId": row["environment_id"],
        "runtime": row["runtime"],
        "workspace": row["workspace"] or "",
        "model": row["model"] or "",
        "profile": row["profile"] or "",
        "mode": row["mode"] or "managed-warm",
        "systemPrompt": row["system_prompt"] or "",
        "instructions": row["standing_instructions"] or "",
        "envVars": _json_loads_or(row["env_vars"], {}),
        "channelIds": _json_loads_or(row["channel_ids"], []),
        "budgetPolicy": _json_loads_or(row["budget_policy"], {}),
        "contextPolicy": _json_loads_or(row["context_policy"], {}),
        "restartPolicy": _json_loads_or(row["restart_policy"], {}),
        "metadata": _json_loads_or(row["metadata"], {}),
        "createdAt": row["created_at"] or "",
        "updatedAt": row["updated_at"] or "",
    }


def _spawn_request_to_dict(row, spec: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    payload = {
        "id": row["id"],
        "spawnSpecId": row["spawn_spec_id"],
        "createdBy": row["created_by"] or "",
        "environmentId": row["environment_id"],
        "agentId": row["agent_id"],
        "role": row["role"] or "coder",
        "name": row["name"] or "",
        "runtime": row["runtime"],
        "workspace": row["workspace"] or "",
        "workspaceRoot": row["workspace_root"] or "",
        "initialMessage": row["initial_message"] or "",
        "priority": row["priority"] or "normal",
        "subject": row["subject"] or "",
        "mode": row["mode"] or "managed-warm",
        "resumePolicy": row["resume_policy"] or "native_first",
        "status": row["status"] or "queued",
        "claimedByBridgeId": row["claimed_by_bridge_id"] or "",
        "claimMachineId": row["claim_machine_id"] or "",
        "processId": row["process_id"] or "",
        "sessionHandle": row["session_handle"] or "",
        "sessionId": row["session_id"] or "",
        "error": row["error"] or "",
        "createdAt": row["created_at"] or "",
        "updatedAt": row["updated_at"] or "",
        "claimedAt": row["claimed_at"] or "",
        "startedAt": row["started_at"] or "",
        "finishedAt": row["finished_at"] or "",
    }
    if spec is not None:
        payload["spawnSpec"] = spec
    return payload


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
        "processId": row["process_id"] or "",
        "sessionHandle": row["session_handle"] or "",
        "appServerUrl": row["app_server_url"] or "",
        "spawnSpecId": row["spawn_spec_id"] or "",
        "spawnRequestId": row["spawn_request_id"] or "",
        "capabilities": _json_loads_or(row["capabilities"], {}),
        "telemetry": _json_loads_or(row["telemetry"], {}),
        "status": row["status"] or "",
        "startedAt": row["started_at"] or "",
        "lastSeen": row["last_seen"] or "",
        "endedAt": row["ended_at"] or "",
    }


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
        "output": (row["output"] if "output" in keys else "") or "",
        "outputSeq": int((row["output_seq"] if "output_seq" in keys else 0) or 0),
        "cols": int((row["cols"] if "cols" in keys else 0) or 0),
        "rows": int((row["rows"] if "rows" in keys else 0) or 0),
        "status": row["status"] or "",
        "requestedBy": row["requested_by"] or "",
        "createdAt": row["created_at"] or "",
        "updatedAt": row["updated_at"] or "",
        "stoppedAt": row["stopped_at"] or "",
        "error": row["error"] or "",
    }


def _terminal_event_to_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "terminalId": row["terminal_id"],
        "eventType": row["event_type"],
        "body": row["body"] or "",
        "createdAt": row["created_at"] or "",
    }


def _terminal_control_to_dict(
    row,
    *,
    pid: str = "",
    agent_id: str = "",
    runtime: str = "",
    session_mode: str = "",
) -> dict[str, Any]:
    return {
        "id": row["id"],
        "terminalId": row["terminal_id"],
        "environmentId": row["environment_id"],
        "bridgeId": row["bridge_id"] or "",
        "action": row["action"],
        "body": row["body"] or "",
        "cols": int(row["cols"] or 0),
        "rows": int(row["rows"] or 0),
        "status": row["status"] or "",
        "requestedBy": row["requested_by"] or "",
        "requestedAt": row["requested_at"] or "",
        "claimedAt": row["claimed_at"] or "",
        "handledAt": row["handled_at"] or "",
        "error": row["error"] or "",
        # Stored PTY root pid for the target terminal (terminal_sessions.
        # process_id). Lets a claiming bridge kill an orphaned PTY by-pid on a
        # `stop` control when it never owned the PTY in its in-memory Map
        # (owning bridge restarted/died). Empty when unknown.
        "pid": str(pid or ""),
        # Target terminal's agent + runtime, and the agent's session_mode, so a
        # claiming bridge can detect a MANAGED-HERMES `stop` and run the triad
        # teardown (gateway/loop/daemon), not just the PTY stop (fix/hermes-leak
        # P2). Empty when the terminal/agent is gone (e.g. claimed after REMOVE
        # deleted the agent) — REMOVE therefore stamps the body sentinel below so
        # the triad reap still fires.
        "agentId": str(agent_id or ""),
        "runtime": str(runtime or ""),
        "sessionMode": str(session_mode or ""),
    }


def _trim_terminal_output(text: str, max_chars: int = 65536) -> str:
    value = str(text or "")
    if len(value) <= max_chars:
        return value
    tail = value[-max_chars:]
    # Start the kept tail at a clean LINE boundary (2026-06-07). A raw char-count slice
    # routinely cuts mid-line or — worse — mid-ANSI-escape-sequence, so when the dashboard
    # seeds a FRESH xterm with this buffer the leading bytes are a broken escape that xterm
    # misparses into on-screen garbage (part of the "glitchy console" report). Dropping at
    # most the first partial line makes the seed parse cleanly. If the whole window is one
    # huge line (no newline), fall back to the raw tail rather than return empty.
    newline = tail.find("\n")
    if 0 <= newline < len(tail) - 1:
        return tail[newline + 1:]
    return tail


def _row_get(row, key, default=None):
    """Safely fetch a field from either a dict or a sqlite3.Row."""
    try:
        value = row[key]
    except (KeyError, IndexError, TypeError):
        return default
    return value if value is not None else default


def _merge_runtime_policy_for_wrapper_reregister(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Keep durable model/effort policy when a wrapper child refreshes live metadata."""
    previous = existing if isinstance(existing, dict) else {}
    current = incoming if isinstance(incoming, dict) else {}
    durable_previous = {key: value for key, value in previous.items() if key not in _RUNTIME_CONFIG_LIVE_KEYS}
    return {**durable_previous, **current}


async def _compute_agent_status(row, db=None):
    # Single source of truth: delegate to the live-state engine that
    # list_agents/get_agent already use, so write endpoints (heartbeat,
    # register, dispatch status) never disagree with the dashboard about
    # whether an agent is active/idle/offline. The db-less fallback below is
    # only the minimal heartbeat heuristic for callers without a connection.
    status = row["status"]
    if status in _MANUAL_STATUSES:
        return status
    if db is not None:
        # The CPU fix: the in-memory live-status entry is kept fresh by push events
        # (status-event ingest invalidates it) + the reconcile backstop, so a hot read
        # serves the cached status directly instead of recomputing on EVERY call (claim
        # deliverability / write endpoints / send preflight all funnel through here).
        # Only recompute when the cache entry is missing or expired.
        settings = await _load_settings(db)
        cached = _live_state_fresh(row["id"])
        if cached:
            return cached["status"]
        cache = await _refresh_agent_live_state(db, row["id"], settings=settings)
        if cache:
            return cache["status"]

    # Plan 4 (2026-05-25): db-less fallback. With a db, `_compute_live_status_cache`
    # already gates `online` on `has_live_worker` (wrapper PTY or RPC child) and
    # falls back to `available`. Without a db we cannot inspect terminal_sessions,
    # so a managed agent's persisted `status` column (likely `online`) is a lie
    # — degrade to `available` so the taxonomy stays honest. The db-less branch
    # is informational only (used by callers without a connection); db-backed
    # callers go through _compute_live_status_cache above, which DOES layer the
    # offline-via-stale-heartbeat check on top.
    session_mode = str(_row_get(row, "session_mode", "") or "")
    if session_mode == "managed":
        agent_id = _row_get(row, "id", "")
        if agent_id:
            has_terminal = await _has_live_terminal_session(db, agent_id)
            has_rpc = _has_live_rpc_controller(agent_id)
            if not has_terminal and not has_rpc:
                return "available"

    # Proof-based (2026-06-18): no idle/offline MINUTE decay. The only time element is the
    # short liveness window — heartbeat older than it = offline (gone). Otherwise online.
    try:
        last = datetime.fromisoformat(str(row["last_seen"] or "").replace("Z", "+00:00"))
        age = datetime.now(timezone.utc) - last
        liveness = int(DEFAULT_SETTINGS.get("agent_liveness_seconds", 90) or 90)
        if age > timedelta(seconds=liveness):
            status = "offline"
        elif status in ("idle", "active", "ready"):
            status = "online"  # legacy raw values are not engine statuses
    except Exception:
        pass
    return status


# In-memory settings cache (perf, 2026-06-04). _load_settings is called on nearly
# every hot request (dispatch/claim, heartbeat, status compute) — 55 call sites — so
# re-reading + JSON-parsing the settings table each time was a measurable chunk of the
# poll-load CPU that was hammering the service. Cache the merged dict with a short TTL;
# writes invalidate immediately (_invalidate_settings_cache) so changes still apply at
# once. Callers get a shallow copy so they can't mutate the cached dict.
_SETTINGS_CACHE: dict[str, Any] = {"value": None, "at": 0.0}
_SETTINGS_CACHE_TTL = 5.0


def _invalidate_settings_cache() -> None:
    _SETTINGS_CACHE["value"] = None
    _SETTINGS_CACHE["at"] = 0.0


async def _load_settings(db):
    cached = _SETTINGS_CACHE["value"]
    if (
        cached is not None
        and "pytest" not in sys.modules  # bypass under tests: preserves isolation + set-then-read
        and (time.monotonic() - _SETTINGS_CACHE["at"]) < _SETTINGS_CACHE_TTL
    ):
        return dict(cached)
    settings = {**DEFAULT_SETTINGS}
    sc = await db.execute("SELECT key, value FROM settings")
    for row in await sc.fetchall():
        try:
            settings[row["key"]] = json.loads(row["value"])
        except Exception:
            pass
    _SETTINGS_CACHE["value"] = dict(settings)
    _SETTINGS_CACHE["at"] = time.monotonic()
    return settings


async def _apply_managed_runtime_defaults(db, settings: dict[str, Any]) -> None:
    defaults = [
        ("claude-code", settings.get("managed_claude_model", DEFAULT_SETTINGS["managed_claude_model"]), settings.get("managed_claude_effort") or DEFAULT_SETTINGS["managed_claude_effort"]),
        ("codex", settings.get("managed_codex_model", DEFAULT_SETTINGS["managed_codex_model"]), settings.get("managed_codex_effort") or DEFAULT_SETTINGS["managed_codex_effort"]),
        ("pi", settings.get("managed_pi_model", DEFAULT_SETTINGS["managed_pi_model"]), settings.get("managed_pi_effort") or DEFAULT_SETTINGS["managed_pi_effort"]),
    ]
    for runtime, model, effort in defaults:
        model = str(model or "").strip()
        effort = str(effort or "").strip()
        await db.execute(
            """
            UPDATE agents
            SET model = ?
            WHERE runtime = ?
              AND (session_mode = 'managed' OR launch_mode = 'managed' OR managed_by != '')
            """,
            (model, runtime),
        )
        cursor = await db.execute(
            """
            SELECT id, runtime_config
            FROM agents
            WHERE runtime = ?
              AND (session_mode = 'managed' OR launch_mode = 'managed' OR managed_by != '')
            """,
            (runtime,),
        )
        for row in await cursor.fetchall():
            runtime_config = _json_loads_or(row["runtime_config"], {})
            runtime_config["effort"] = effort
            await db.execute(
                "UPDATE agents SET runtime_config = ? WHERE id = ?",
                (json.dumps(runtime_config), row["id"]),
            )
        await db.execute("UPDATE spawn_specs SET model = ? WHERE runtime = ?", (model, runtime))
        spec_cursor = await db.execute("SELECT id, metadata FROM spawn_specs WHERE runtime = ?", (runtime,))
        for row in await spec_cursor.fetchall():
            metadata = _json_loads_or(row["metadata"], {})
            runtime_config = metadata.get("runtimeConfig") if isinstance(metadata.get("runtimeConfig"), dict) else {}
            runtime_config = {**runtime_config, "effort": effort}
            metadata = {**metadata, "runtimeConfig": runtime_config}
            await db.execute(
                "UPDATE spawn_specs SET metadata = ?, updated_at = ? WHERE id = ?",
                (json.dumps(metadata), _now(), row["id"]),
            )


async def _drain_and_flip_pi_resident_agents() -> None:
    """Pi delivery flip (Plan 2, 2026-05-25).

    Every ~5s the periodic loop calls this helper. For each pi agent
    marked with runtime_state.pi_resident_pending_flip == True it checks
    that no active or queued dispatch run is currently targeting the
    agent. When clear, the agent migrates from sessionMode=resident to
    sessionMode=managed: session_handle is preserved, capabilities are
    recomputed via _default_capabilities_for (PiAdapter no longer
    supports_resident), the pending-flip flag is cleared, and a
    flipped_at timestamp is recorded.
    """
    db = await get_db()
    try:
        now_iso = _now()
        cursor = await db.execute(
            """
            SELECT id, session_handle, runtime_state, runtime_config
            FROM agents
            WHERE runtime = 'pi'
              AND session_mode = 'resident'
            """
        )
        rows = await cursor.fetchall()
        if not rows:
            return

        for row in rows:
            runtime_state = _json_loads_or(row["runtime_state"], {})
            # Plan 2 backfill: any pi-resident agent is flip-eligible by
            # definition (PiAdapter no longer supports_resident). The
            # pi_resident_pending_flip marker stays useful as a
            # "newly-detected" signal but is not the only gate — agents
            # registered before the Task 16 marker rolled out would
            # otherwise never flip without manual re-registration.

            # Block the flip while any open run is targeting the agent.
            run_cursor = await db.execute(
                """
                SELECT COUNT(*) AS cnt FROM dispatch_runs
                WHERE target_agent = ?
                  AND status IN ('queued', 'claimed', 'running')
                """,
                (row["id"],),
            )
            run_row = await run_cursor.fetchone()
            if run_row and int(run_row["cnt"] or 0) > 0:
                continue  # wait until next tick

            runtime_state["pi_resident_pending_flip"] = False
            runtime_state["flipped_at"] = now_iso

            runtime_config = _json_loads_or(row["runtime_config"], {})
            new_caps = _default_capabilities_for(
                "pi",
                "managed",
                str(row["session_handle"] or ""),
                runtime_config,
            )

            await db.execute(
                """
                UPDATE agents
                SET session_mode = 'managed',
                    runtime_state = ?,
                    capabilities = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    json.dumps(runtime_state),
                    json.dumps(new_caps),
                    now_iso,
                    row["id"],
                ),
            )
        await db.commit()
    finally:
        await db.close()


async def _periodic_pi_resident_flip_loop() -> None:
    """Background loop — every ~5s drain & flip pi resident agents.

    Best-effort: any exception during a tick is swallowed so the next
    tick retries. Wired into the FastAPI lifespan in service/main.py.
    """
    while True:
        try:
            await asyncio.sleep(5.0)
            await _drain_and_flip_pi_resident_agents()
        except asyncio.CancelledError:
            raise
        except Exception:
            # next tick retries
            pass


async def _get_recipient_info(db, recipient_id: str):
    if recipient_id == "dashboard":
        return {
            "status": "active",
            "unread": 0,
            "runtime": "dashboard",
            "machineId": "dashboard",
        }
    settings = await _load_settings(db)
    await _refresh_expired_agent_live_states(db, settings=settings, agent_ids=[recipient_id])
    c = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
    row = await c.fetchone()
    if not row:
        return None
    unread_map = await _get_unread_count_map(db, [recipient_id])
    dispatch_state = await _get_dispatch_state_map(db, [recipient_id])
    entry = _live_state_get(recipient_id) or {}
    return _agent_record_to_dict(
        row, entry.get("status") or row["status"], unread_map.get(recipient_id, 0),
        dispatch_state.get(recipient_id), live_reason=entry.get("reason"),
    )


async def _preflight_live_send_recipients(
    db,
    recipients: list[str],
    *,
    allow_steer: bool = False,
    allow_queue_busy: bool = False,
) -> tuple[list[tuple[str, str]], list[dict[str, Any]]]:
    """Return launchable recipients or per-recipient reasons without writing messages.

    Normal chat is live-wake-only: do not leave future inbox work behind when a
    recipient cannot start handling the message now.
    """
    settings = await _load_settings(db)
    launchable: list[tuple[str, str]] = []
    not_started: list[dict[str, Any]] = []
    unavailable_statuses = {"offline", "stale", "stopped"}
    allow_busy_enqueue = allow_queue_busy or allow_steer

    for recipient_id in recipients:
        agent_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
        row = await agent_cursor.fetchone()
        if not row:
            not_started.append(_dispatch_fix_hint(recipient_id, None, "agent is not registered"))
            continue
        row, _transition = await _auto_return_resident_to_managed_if_possible(db, row, settings=settings)
        if _normalize_runtime(row["runtime"] or "") == "pi":
            runtime_state = _json_loads_or(row["runtime_state"], {})
            if runtime_state.get("pi_resident_pending_flip"):
                hint = _dispatch_fix_hint(
                    recipient_id,
                    row,
                    "agent is migrating from resident to managed (pi flip pending)",
                )
                hint["recipientStatus"] = "migrating"
                hint["fix"] = (
                    f'Agent "{recipient_id}" is migrating from resident to managed. '
                    "Retry after the drain loop flips the agent once active runs complete."
                )
                not_started.append(hint)
                continue
        if _normalize_session_mode(row["session_mode"] or "resident") == "resident":
            if not await _resident_bridge_is_fresh(db, row, lease_seconds=settings.get("resident_lease_seconds", 150)):
                hint = _dispatch_fix_hint(recipient_id, row, "resident bridge heartbeat is gone; restart the resident wrapper or switch to managed")
                hint["recipientStatus"] = "offline"
                not_started.append(hint)
                continue

        dispatch_state = await _get_dispatch_state_for_agent(db, recipient_id)
        active = dispatch_state.get("activeRun")
        if active and await _discard_unusable_active_run(db, recipient_id, active):
            dispatch_state = await _get_dispatch_state_for_agent(db, recipient_id)
        base_status = await _compute_agent_status(row, db)
        effective_status = _status_with_dispatch(base_status, dispatch_state)

        if effective_status in unavailable_statuses:
            hint = _dispatch_fix_hint(recipient_id, row, f'agent status is "{effective_status}"')
            hint["recipientStatus"] = effective_status
            not_started.append(hint)
            continue

        execution_mode, reason = _agent_execution_mode(row, settings=settings)
        if reason or not execution_mode:
            hint = _dispatch_fix_hint(recipient_id, row, reason or "active dispatch unavailable")
            hint["recipientStatus"] = effective_status
            not_started.append(hint)
            continue

        environment_reason = await _managed_environment_unavailable_reason(db, row)
        if environment_reason:
            hint = _dispatch_fix_hint(recipient_id, row, environment_reason)
            hint["recipientStatus"] = "offline"
            not_started.append(hint)
            continue

        if dispatch_state.get("hasActiveRun"):
            active = dispatch_state.get("activeRun") or {}
            capabilities = _row_capabilities(row)
            if allow_steer and "steer" in capabilities:
                launchable.append((recipient_id, execution_mode))
                continue
            if allow_busy_enqueue:
                launchable.append((recipient_id, execution_mode))
                continue
            hint = _dispatch_fix_hint(recipient_id, row, "agent is working")
            hint["recipientStatus"] = "working"
            hint["activeRun"] = active
            active_suffix = f" on {active.get('runId')}" if active.get("runId") else ""
            hint["fix"] = (
                f'Agent "{recipient_id}" is already working{active_suffix}. '
                "Wait, interrupt the active run, or send with steer=true so aify can inject now when supported and queue/merge as the next-turn fallback otherwise."
            )
            not_started.append(hint)
            continue

        queued_runs = int(dispatch_state.get("queuedRuns") or 0)
        if queued_runs > 0:
            if allow_busy_enqueue:
                launchable.append((recipient_id, execution_mode))
                continue
            hint = _dispatch_fix_hint(recipient_id, row, "agent already has queued work")
            hint["recipientStatus"] = effective_status
            hint["queuedRuns"] = queued_runs
            hint["fix"] = (
                f'Agent "{recipient_id}" already has {queued_runs} queued run(s). '
                "Wait for the queue to drain, cancel stale runs, or send normally so aify can steer or merge when possible. Use queueIfBusy=true only when you intentionally want next-turn delivery."
            )
            not_started.append(hint)
            continue

        # WS5 Task 5.1b REVERSED (2026-06-02): the deaf-target fail-fast was
        # removed. A send to a managed sidecar-delivery target whose delivery loop
        # released/lost its claimer lease previously failed fast (ok:false, no run)
        # — but in live use that LOST messages to an agent that was merely
        # mid-restart (lease released then re-acquired moments later). The operator
        # reversed the decision: ALWAYS QUEUE here. The
        # `_reap_undeliverable_queued_runs` backstop reaper is now the sole safety
        # net — it fails a queued run only after it has been genuinely
        # undeliverable for the backstop window. `_managed_target_is_deaf` and the
        # lease helpers remain for status/deliverability use and no longer reject a
        # send.
        launchable.append((recipient_id, execution_mode))

    return launchable, not_started


async def _append_dispatch_event(db, run_id: str, event_type: str, body: str = ""):
    await db.execute(
        "INSERT INTO dispatch_events (run_id, event_type, body, created_at) VALUES (?,?,?,?)",
        (run_id, event_type, body or "", _now())
    )


_TERMINAL_EVENT_CAP = 500
_TERMINAL_EVENT_PRUNE_EVERY = 200
_terminal_event_counts: dict[str, int] = {}


async def _append_terminal_event(db, terminal_id: str, event_type: str, body: str = ""):
    await db.execute(
        "INSERT INTO terminal_events (terminal_id, event_type, body, created_at) VALUES (?,?,?,?)",
        (terminal_id, event_type, body or "", _now()),
    )
    # terminal_events gets a row per flushed output chunk and is only ever read
    # back LIMIT ~200; without pruning it grows unbounded per terminal for the
    # life of the DB. Amortize the prune (every Nth insert) to keep it bounded
    # without paying a DELETE on every chunk.
    count = _terminal_event_counts.get(terminal_id, 0) + 1
    if count >= _TERMINAL_EVENT_PRUNE_EVERY:
        _terminal_event_counts[terminal_id] = 0
        await db.execute(
            """
            DELETE FROM terminal_events
            WHERE terminal_id = ?
              AND id NOT IN (
                SELECT id FROM terminal_events
                WHERE terminal_id = ?
                ORDER BY id DESC
                LIMIT ?
              )
            """,
            (terminal_id, terminal_id, _TERMINAL_EVENT_CAP),
        )
    else:
        _terminal_event_counts[terminal_id] = count


async def _clear_console_terminal_binding(db, agent_id: str, terminal_id: str, *, now: Optional[str] = None) -> None:
    agent_id = str(agent_id or "").strip()
    terminal_id = str(terminal_id or "").strip()
    if not agent_id or not terminal_id:
        return
    row = await (await db.execute("SELECT runtime_state, status_note FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if not row:
        return
    runtime_state = _json_loads_or(row["runtime_state"], {})
    if not isinstance(runtime_state, dict):
        return
    cleared = False
    console_terminal = runtime_state.get("consoleTerminal")
    if isinstance(console_terminal, dict) and str(console_terminal.get("terminalId") or "").strip() == terminal_id:
        runtime_state.pop("consoleTerminal", None)
        cleared = True
    # The dashboard-start path writes the TOP-LEVEL runtime_state.terminalId (and the synth
    # path virtualTerminalId); leaving either pointing at a dead terminal made the dashboard
    # auto-mount an xterm over a stopped PTY's stale buffer with no Start affordance
    # (graph-lead incident, 2026-07-02).
    for key in ("terminalId", "virtualTerminalId"):
        if str(runtime_state.get(key) or "").strip() == terminal_id:
            runtime_state.pop(key, None)
            cleared = True
    if not cleared:
        return
    status_note = str(row["status_note"] or "").strip()
    if status_note == "Dashboard Console PTY attached.":
        status_note = ""
    await db.execute(
        """
        UPDATE agents
        SET runtime_state = ?,
            status_note = ?,
            last_seen = ?
        WHERE id = ?
        """,
        (json.dumps(runtime_state), status_note, now or _now(), agent_id),
    )
    await _invalidate_agent_live_state(db, agent_id)


async def _append_terminal_control(
    db,
    *,
    terminal_id: str,
    environment_id: str,
    bridge_id: str,
    action: str,
    requested_by: str = "dashboard",
    body: str = "",
    cols: int = 0,
    rows: int = 0,
) -> str:
    control_id = f"termctl_{int(time.time() * 1000)}_{next(_CONTROL_ID_COUNTER):06d}_{uuid.uuid4().hex[:8]}"
    if str(action or "").strip().lower() == "resize":
        cursor = await db.execute(
            """
            INSERT INTO terminal_controls (
                id, terminal_id, environment_id, bridge_id, action, body, cols, rows,
                status, requested_by, requested_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(terminal_id) WHERE action = 'resize' AND status = 'pending'
            DO UPDATE SET
                environment_id = excluded.environment_id,
                bridge_id = excluded.bridge_id,
                body = excluded.body,
                cols = excluded.cols,
                rows = excluded.rows,
                requested_by = excluded.requested_by,
                requested_at = excluded.requested_at
            RETURNING id
            """,
            (
                control_id,
                terminal_id,
                environment_id,
                bridge_id,
                "resize",
                body or "",
                int(cols or 0),
                int(rows or 0),
                "pending",
                requested_by or "dashboard",
                _now(),
            ),
        )
        row = await cursor.fetchone()
        return str(row["id"])
    await db.execute(
        """
        INSERT INTO terminal_controls (
            id, terminal_id, environment_id, bridge_id, action, body, cols, rows, status, requested_by, requested_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            control_id,
            terminal_id,
            environment_id,
            bridge_id,
            action,
            body or "",
            int(cols or 0),
            int(rows or 0),
            "pending",
            requested_by or "dashboard",
            _now(),
        ),
    )
    return control_id


def _terminal_status_transition(current_status: str, next_status: str) -> str:
    current = str(current_status or "").strip().lower()
    next_value = str(next_status or "").strip().lower()
    if not next_value:
        return ""
    if current in _TERMINAL_MONOTONIC_STATUSES and next_value in _TERMINAL_ACTIVE_STATUSES:
        return ""
    return next_value


async def _append_terminal_output(db, terminal, output: str, *, status: str = "", seq: Optional[int] = None):
    chunk = str(output or "")
    if not chunk and not status:
        return
    current = terminal["output"] if "output" in terminal.keys() else ""
    next_output = _trim_terminal_output(f"{current or ''}{chunk}")

    # LIVE SCREEN (2026-07-14). Feed this chunk into the terminal's persistent screen, the way a
    # real terminal consumes bytes. The console renders from THAT, not from a replay of the
    # stored log — because the stored log is a 64KB TAIL and claude never clears the screen (zero
    # ESC[2J fleet-wide; it paints one line per frame), so replaying a suffix into a blank screen
    # can only ever rebuild part of it. That is the scrambled / half-empty / "old state stuck on
    # screen" console, and why Refresh did not help: it re-rendered the same broken buffer.
    # Best-effort and non-fatal: on any failure the screen is dropped and the reader falls back to
    # the replay path, i.e. exactly today's behaviour. Never worse.
    if chunk:
        try:
            keys = terminal.keys()
            _feed_live_terminal_screen(
                str(terminal["id"]),
                chunk,
                cols=(terminal["cols"] if "cols" in keys else 0),
                rows=(terminal["rows"] if "rows" in keys else 0),
                seed=str(current or ""),  # only used when the screen does not exist yet
            )
        except Exception:
            logger.debug("live screen feed failed for terminal=%s", terminal["id"], exc_info=True)
    updates = ["output = ?", "updated_at = ?"]
    params: list[Any] = [next_output, _now()]
    if seq is not None:
        updates.append("output_seq = ?")
        params.append(int(seq))
    next_status = _terminal_status_transition(terminal["status"] if "status" in terminal.keys() else "", status)
    if next_status:
        updates.append("status = ?")
        params.append(next_status)
        if next_status in {"stopped", "failed"}:
            updates.append("stopped_at = COALESCE(stopped_at, ?)")
            params.append(_now())
    params.append(terminal["id"])
    await db.execute(
        f"UPDATE terminal_sessions SET {', '.join(updates)} WHERE id = ?",
        tuple(params),
    )
    if chunk:
        await _append_terminal_event(db, terminal["id"], "terminal_output", chunk[-2000:])


class TerminalOutputWriteQueue:
    def __init__(
        self,
        *,
        idle_flush_ms: int = 4,
        max_latency_ms: int = 24,
        max_batch_chars: int = 16 * 1024,
        max_pending_chars: int = 256 * 1024,
    ):
        self.idle_flush_seconds = max(0.001, idle_flush_ms / 1000)
        self.max_latency_seconds = max(self.idle_flush_seconds, max_latency_ms / 1000)
        self.max_batch_chars = max(1024, int(max_batch_chars))
        self.max_pending_chars = max(self.max_batch_chars, int(max_pending_chars))
        self._pending: dict[str, dict[str, Any]] = {}
        self._idle_handles: dict[str, asyncio.Handle] = {}
        self._max_handles: dict[str, asyncio.Handle] = {}
        self._flush_tasks: dict[str, asyncio.Task] = {}
        # Highest seq ever issued per terminal. Guarantees strict monotonicity
        # across pending-state recreation even if a concurrent request reads a
        # stale output_seq from the DB while a prior flush hasn't committed yet
        # (otherwise seq could regress and the dashboard's seq-dedupe would
        # silently drop fresh output).
        self._seq_floor: dict[str, int] = {}
        # Set by the output endpoint so the queue can emit ONE ordered,
        # gap-free terminal_output broadcast per flush. Per-POST broadcast
        # reordered vs seq under concurrency, causing the dashboard's
        # seq-dedupe to drop frames -> ANSI desync -> scrambled console.
        self.ws_manager = None
        self._lock = asyncio.Lock()
        # ponytail: SQLite has one writer; queue high-rate terminal flushes here instead of
        # letting per-terminal tasks create a retry storm against the database lock.
        self._write_lock = asyncio.Lock()

    async def enqueue(self, terminal_id: str, output: str = "", *, status: str = "", base_seq: int = 0, autoschedule: bool = True) -> int:
        chunk = str(output or "")
        terminal_status = str(status or "").strip()
        if not terminal_id or (not chunk and not terminal_status):
            return 0
        flush_now = False
        async with self._lock:
            state = self._pending.get(terminal_id)
            if not state:
                seq_start = max(int(base_seq or 0), int(self._seq_floor.get(terminal_id, 0)))
                state = {"chunks": deque(), "chars": 0, "status": "", "dropped": 0, "last_seq": seq_start}
                self._pending[terminal_id] = state
                if autoschedule:
                    self._schedule_max_flush_locked(terminal_id)
            state["last_seq"] = int(state.get("last_seq") or 0) + 1
            self._seq_floor[terminal_id] = state["last_seq"]
            if chunk:
                state["chunks"].append(chunk)
                state["chars"] += len(chunk)
                self._bound_pending_locked(state)
            if terminal_status:
                state["status"] = terminal_status
            if not autoschedule:
                return int(state["last_seq"])
            flush_now = state["chars"] >= self.max_batch_chars or terminal_status in {"stopped", "failed"}
            if flush_now:
                self._schedule_flush_locked(terminal_id, delay=0)
            else:
                self._schedule_idle_flush_locked(terminal_id)
            return int(state["last_seq"])

    def _bound_pending_locked(self, state: dict[str, Any]) -> None:
        chunks = state["chunks"]
        while state["chars"] > self.max_pending_chars and chunks:
            removed = chunks.popleft()
            removed_len = len(removed)
            state["chars"] -= removed_len
            state["dropped"] += removed_len

    def _schedule_idle_flush_locked(self, terminal_id: str) -> None:
        handle = self._idle_handles.pop(terminal_id, None)
        if handle:
            handle.cancel()
        self._idle_handles[terminal_id] = asyncio.get_running_loop().call_later(
            self.idle_flush_seconds,
            self._schedule_flush_from_timer,
            terminal_id,
        )

    def _schedule_max_flush_locked(self, terminal_id: str) -> None:
        handle = self._max_handles.pop(terminal_id, None)
        if handle:
            handle.cancel()
        self._max_handles[terminal_id] = asyncio.get_running_loop().call_later(
            self.max_latency_seconds,
            self._schedule_flush_from_timer,
            terminal_id,
        )

    def _track_flush_task(self, terminal_id: str, task: asyncio.Task) -> None:
        self._flush_tasks[terminal_id] = task
        task.add_done_callback(lambda done, key=terminal_id: self._on_flush_done(key, done))

    def _on_flush_done(self, terminal_id: str, task: asyncio.Task) -> None:
        self._flush_tasks.pop(terminal_id, None)
        try:
            task.result()
        except BaseException:
            if terminal_id in self._pending:
                try:
                    asyncio.get_running_loop().call_later(0.1, self._schedule_flush_from_timer, terminal_id)
                except RuntimeError:
                    pass

    def _schedule_flush_from_timer(self, terminal_id: str) -> None:
        try:
            self._track_flush_task(terminal_id, asyncio.create_task(self.flush_terminal(terminal_id)))
        except RuntimeError:
            # No active loop; the next explicit flush will persist the backlog.
            return

    def _schedule_flush_locked(self, terminal_id: str, *, delay: float) -> None:
        next_delay = delay if delay > 0 else 0.001
        asyncio.get_running_loop().call_later(next_delay, self._schedule_flush_from_timer, terminal_id)

    async def flush_terminal(self, terminal_id: str) -> None:
        existing = self._flush_tasks.get(terminal_id)
        if existing and existing is not asyncio.current_task():
            await asyncio.shield(existing)
            return
        async with self._lock:
            state = self._pending.pop(terminal_id, None)
            idle_handle = self._idle_handles.pop(terminal_id, None)
            max_handle = self._max_handles.pop(terminal_id, None)
            if idle_handle:
                idle_handle.cancel()
            if max_handle:
                max_handle.cancel()
        if not state:
            return
        prefix = ""
        if state["dropped"]:
            prefix = f"[aify-comms dropped {state['dropped']} chars from terminal output backlog]\n"
        output = prefix + "".join(state["chunks"])
        status = state["status"]
        seq = int(state.get("last_seq") or 0)
        try:
            async with self._write_lock:
                await self._write_terminal_output(terminal_id, output, status=status, seq=seq)
        except BaseException:
            await self._requeue_front(terminal_id, output, status=status, seq=seq)
            raise

    async def _requeue_front(self, terminal_id: str, output: str, *, status: str = "", seq: int = 0) -> None:
        if not output and not status:
            return
        async with self._lock:
            state = self._pending.get(terminal_id)
            if not state:
                state = {"chunks": deque(), "chars": 0, "status": "", "dropped": 0, "last_seq": int(seq or 0)}
                self._pending[terminal_id] = state
            if output:
                state["chunks"].appendleft(output)
                state["chars"] += len(output)
                self._bound_pending_locked(state)
            if status:
                state["status"] = status
            if seq:
                state["last_seq"] = max(int(state.get("last_seq") or 0), int(seq))

    async def _write_terminal_output(self, terminal_id: str, output: str, *, status: str = "", seq: int = 0) -> None:
        db = await get_db()
        try:
            terminal = await (await db.execute(
                """
                SELECT id, session_id, agent_id, environment_id, bridge_id, runtime,
                       output, status, output_seq, created_at, cols, rows
                FROM terminal_sessions WHERE id = ?
                """,
                (terminal_id,),
            )).fetchone()
            if not terminal:
                return
            await _append_terminal_output(db, terminal, output, status=status, seq=seq or int(terminal["output_seq"] or 0))
            norm_status = str(status or "").strip().lower()
            if norm_status in {"stopped", "failed"}:
                await db.execute(
                    """
                    UPDATE agent_sessions
                    SET terminal_status = ?,
                        owner_mode = 'managed',
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (norm_status, _now(), terminal["session_id"]),
                )
            elif norm_status in {"attached", "running", "live", "idle", "starting", "stopping"}:
                # Mirror the live terminal status onto the session so the
                # status engine sees the console advance past "starting".
                # Without this agent_sessions.terminal_status stays "starting"
                # forever and the engine reports a permanent transitioning
                # "working" even for an idle console.
                await db.execute(
                    """
                    UPDATE agent_sessions
                    SET terminal_status = ?,
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (norm_status, _now(), terminal["session_id"]),
                )
            await _invalidate_agent_live_state(db, terminal["agent_id"])
            await db.commit()
        finally:
            await db.close()
        # Ordered, post-commit, coalesced broadcast — the single source of
        # live terminal output for the dashboard. Best-effort.
        if self.ws_manager is not None and (output or norm_status):
            try:
                await self.ws_manager.broadcast(
                    "terminal_output",
                    {
                        "terminalId": terminal_id,
                        "agentId": str(terminal["agent_id"] or ""),
                        "status": norm_status,
                        "output": output or "",
                        "seq": seq or int(terminal["output_seq"] or 0),
                    },
                )
            except BaseException:
                pass

    async def flush_all(self) -> None:
        while True:
            async with self._lock:
                ids = list(self._pending.keys())
            if not ids:
                return
            for terminal_id in ids:
                await self.flush_terminal(terminal_id)


TERMINAL_OUTPUT_WRITES = TerminalOutputWriteQueue()


async def flush_terminal_output_writes_for_tests() -> None:
    await TERMINAL_OUTPUT_WRITES.flush_all()

async def _release_stale_console_owner_for_claim(db, owner_session, req: DispatchClaimRequest) -> Optional[dict[str, Any]]:
    terminal_id = str(owner_session["terminal_id"] or "").strip()
    terminal_status = str(owner_session["terminal_status"] or "").strip().lower()
    terminal = None
    if terminal_id:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if terminal:
            terminal_status = str(terminal["status"] or terminal_status or "").strip().lower()

    settings = await _load_settings(db)
    stale_after = max(30, int(settings.get("environment_offline_seconds", 90) or 90))
    terminal_bridge_id = str((terminal["bridge_id"] if terminal else "") or "").strip()
    env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (owner_session["environment_id"],))).fetchone()
    env_status = _environment_effective_status(env_row, offline_seconds=stale_after) if env_row else "offline"
    bridge_current = bool(
        env_row
        and env_status in {"online", "degraded"}
        and terminal_bridge_id
        and terminal_bridge_id == str(env_row["bridge_id"] or "").strip()
    )
    active_status = terminal_status in {"starting", "attached", "running", "active", "idle"}
    # Keep a live Console owner regardless of how long it has been QUIET. Liveness is
    # bridge_current (the owning env bridge is online AND still owns this terminal's
    # bridge_id) + active_status (the PTY has not posted a terminal/exit status) — NOT
    # output age. An alive-but-quiet managed worker (idle between turns, or mid-turn
    # not printing) legitimately emits nothing for minutes; releasing it on a ~90s
    # output-age then respawned a fresh PTY on the NEXT dispatch — the terminal-churn
    # / "terminal closes constantly" + accumulating terminal_sessions rows incident
    # (2026-06-06). Age is not liveness; the env-offline + bridge-mismatch checks below
    # (real liveness) still release a genuinely-dead owner.
    if terminal and active_status and bridge_current:
        return {
            "reason": "console_owner_active",
            "sessionId": owner_session["id"],
            "terminalId": terminal_id,
            "terminalStatus": terminal_status,
            "hint": "Console owns this runtime handle. Stop or return Console to managed before claiming managed Messenger work.",
        }

    now = _now()
    reason = "Released stale Console owner before managed dispatch claim."
    await db.execute(
        """
        UPDATE agent_sessions
        SET owner_mode = 'managed',
            terminal_status = 'failed',
            last_seen = ?
        WHERE id = ?
        """,
        (now, owner_session["id"]),
    )
    if terminal:
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = 'failed',
                updated_at = ?,
                stopped_at = COALESCE(stopped_at, ?),
                error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
            WHERE id = ?
            """,
            (now, now, reason, terminal_id),
        )
        await _append_terminal_event(
            db,
            terminal_id,
            "terminal_owner_released",
            json.dumps({
                "reason": "stale Console owner",
                "requestedByBridge": req.bridgeId or "",
                "previousBridge": terminal_bridge_id,
                "environmentBridge": str(env_row["bridge_id"] or "").strip() if env_row else "",
                "terminalStatus": terminal_status,
            }),
        )
    return None


async def _release_stale_terminal_owner(db, row, *, reason: str):
    terminal_id = str(row["terminal_id"] or "").strip()
    session_id = str(row["session_id"] or "").strip()
    if not terminal_id or not session_id:
        return
    now = _now()
    await db.execute(
        """
        UPDATE terminal_sessions
        SET status = 'failed',
            updated_at = ?,
            stopped_at = COALESCE(stopped_at, ?),
            error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
        WHERE id = ?
        """,
        (now, now, reason, terminal_id),
    )
    await db.execute(
        """
        UPDATE agent_sessions
        SET owner_mode = 'managed',
            terminal_status = 'failed',
            last_seen = ?
        WHERE id = ?
          AND terminal_id = ?
        """,
        (now, session_id, terminal_id),
    )
    await _append_terminal_event(
        db,
        terminal_id,
        "terminal_owner_released",
        json.dumps({"reason": reason}),
    )


async def _active_terminal_for_agent(db, agent_id: str, *, settings: Optional[dict[str, Any]] = None):
    row = await (await db.execute(
        """
        SELECT
            s.id AS session_id,
            s.environment_id AS session_environment_id,
            s.owner_mode,
            s.terminal_status,
            s.runtime AS session_runtime,
            t.id AS terminal_id,
            t.environment_id,
            t.bridge_id,
            t.runtime,
            t.workspace,
            t.command,
            t.status,
            t.updated_at
        FROM agent_sessions s
        JOIN terminal_sessions t ON t.id = s.terminal_id
        WHERE s.agent_id = ?
          AND COALESCE(s.terminal_id, '') != ''
        ORDER BY s.last_seen DESC
        LIMIT 1
        """,
        (agent_id,),
    )).fetchone()
    if not row:
        return None

    status = str(row["status"] or row["terminal_status"] or "").strip().lower()
    if status not in {"starting", "attached", "running", "active", "idle"}:
        return None
    runtime = _normalize_runtime(row["runtime"] or row["session_runtime"] or "")
    command = str(row["command"] or "").strip()
    if runtime == "claude-code" and command and "claude-aify" not in command:
        await _release_stale_terminal_owner(
            db,
            row,
            reason="Released legacy raw Claude terminal before managed channel dispatch; Claude backing must start through claude-aify.",
        )
        return None

    settings = settings or await _load_settings(db)
    # FIX B3 (2026-06-03): raise the Console-owner staleness-release floor to align
    # with resident_lease_seconds (~150s). The 90s environment_offline_seconds
    # default reaped an idle-but-live managed console between turns — a codex
    # worker that finished a turn and is waiting for the next dispatch can sit
    # quiet for >90s, get its terminal released here, and then read `available`
    # mid-work. Floor at resident_lease_seconds so an alive-but-quiet console
    # survives the inter-turn gap.
    stale_after = max(
        30,
        int(settings.get("environment_offline_seconds", 90) or 90),
        int(settings.get("resident_lease_seconds", 150) or 150),
    )
    # Do NOT release on terminal output-age: a live-but-quiet managed worker emits
    # nothing for minutes between/within turns. Liveness is the owning env bridge being
    # online + still owning this terminal's bridge_id (checked below) — not how long
    # since the last PTY byte. (Output-age release caused the terminal churn /
    # accumulating terminal_sessions rows; 2026-06-06.)
    env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (row["environment_id"],))).fetchone()
    env_status = _environment_effective_status(env_row, offline_seconds=stale_after) if env_row else "offline"
    if env_status not in {"online", "degraded"}:
        await _release_stale_terminal_owner(db, row, reason="Released unavailable Console owner before managed PTY dispatch.")
        return None
    if str(row["bridge_id"] or "").strip() != str(env_row["bridge_id"] or "").strip():
        await _release_stale_terminal_owner(db, row, reason="Released stale Console owner before managed PTY dispatch.")
        return None
    return row


async def _has_claimable_spawn_request(db, agent_id: str) -> bool:
    """True when a queued/claimed spawn_request already backs this agent.

    A claimable spawn_request means a bridge will (or already did) spawn the
    worker, so the dispatch can safely sit queued instead of being rejected.
    """
    row = await (await db.execute(
        "SELECT id FROM spawn_requests WHERE agent_id = ? AND status IN ('queued','claimed') LIMIT 1",
        (agent_id,),
    )).fetchone()
    return bool(row)


async def _has_pending_or_booting_spawn_request(db, agent_id: str) -> bool:
    """Like _has_claimable_spawn_request, but ALSO counts a RECENT `running` request
    (worker mid-boot, before it registers a session). Bug D fix (2026-07-02): a second
    cold-start created while one worker was still booting produced a duplicate whose
    kill-prior could murder the booting worker. Time-bound (5 min) so a stuck `running`
    orphan never blocks future autostarts (the orphan reaper frees those anyway)."""
    # Shared with the `starting` display window — see SPAWN_INFLIGHT_WINDOW_SECONDS. These were two
    # independent numbers (300 here, 180 there) and the gap between them was a window where the
    # status said "idle, send something" while this function was still refusing to start a second
    # worker.
    running_cutoff = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - SPAWN_INFLIGHT_WINDOW_SECONDS)
    )
    # `starting` is the bridge's pre-`running` PATCH — count it with the time-bounded
    # arm so a concurrent coldstart in that sub-second window can't duplicate.
    # `running` rows with finished_at set are KNOWN-DEAD workers (report_terminal_dead
    # stamps them) — a dead worker must not suppress the respawn it just made necessary.
    row = await (await db.execute(
        """
        SELECT id
        FROM spawn_requests
        WHERE agent_id = ?
          AND (
            status IN ('queued', 'claimed')
            OR (
              status IN ('starting', 'running')
              AND COALESCE(finished_at, '') = ''
              AND COALESCE(NULLIF(updated_at, ''), created_at) >= ?
            )
          )
        LIMIT 1
        """,
        (agent_id, running_cutoff),
    )).fetchone()
    return bool(row)


async def _has_claimable_steerable_run(
    db,
    *,
    agent_row,
    supported_modes: set[str],
    agent_runtime: str,
) -> bool:
    """True when the turn-busy claim gate should be BYPASSED because a queued
    channel/resident run can be steered (injected) into a mid-turn target.

    Used only by the /dispatch/claim turn-busy gate (send-deadlock fix,
    2026-06-02). The carve-out fires when BOTH hold:

      * the TARGET can accept a mid-turn inject — `steer` is in its computed
        capabilities (_row_capabilities). For claude that means a managed or
        channelEnabled-resident session; a plain resident claude without
        channelEnabled, or a resident codex/opencode/pi, has no `steer` and is
        NOT bypassed. This is the SAME predicate the send-time steer path uses
        (line ~6770: `active_run and "steer" in capabilities`), so the gate and
        the steer route agree on who is injectable.
      * there is at least one QUEUED run in channel/resident execution mode that
        this bridge's supported_modes can actually claim. A managed (headless)
        run is never injectable, so it stays queued behind the turn as before.

    Returning False preserves the original "wait for the turn to end" behavior.
    """
    capabilities = _row_capabilities(agent_row)
    if "steer" not in capabilities:
        return False
    target_agent = str((agent_row["id"] if agent_row else "") or "")
    if not target_agent:
        return False
    cursor = await db.execute(
        """
        SELECT execution_mode, requested_runtime, queue_if_busy, steer_if_busy
        FROM dispatch_runs
        WHERE target_agent = ? AND status = 'queued'
        ORDER BY requested_at ASC
        LIMIT 25
        """,
        (target_agent,),
    )
    for run in await cursor.fetchall():
        if bool(run["queue_if_busy"]) or not bool(run["steer_if_busy"]):
            continue
        run_execution_mode = str((run["execution_mode"] or "managed")).strip().lower()
        if run_execution_mode not in {"channel", "resident"}:
            continue
        if supported_modes and run_execution_mode not in supported_modes:
            continue
        requested_runtime = str(run["requested_runtime"] or "").strip()
        if requested_runtime and _normalize_runtime(requested_runtime) != agent_runtime:
            continue
        return True
    return False


async def _select_online_environment_for_runtime(
    db, runtime: str, *, offline_seconds: int = 90
) -> Optional[dict[str, Any]]:
    """Pick the freshest ONLINE environment that advertises `runtime`.

    Used by Phase 2 auto-bind: when a managed agent has no usable session
    environment, bind it to a live env so it can be cold-started on first
    message. Deterministic order: most-recently-seen environment first, so a
    freshly-heartbeating bridge is preferred. Returns the environment dict, or
    None when no online environment advertises the runtime.
    """
    normalized_runtime = _normalize_runtime(runtime or "")
    if not normalized_runtime:
        return None
    cursor = await db.execute("SELECT * FROM environments ORDER BY last_seen DESC")
    for env_row in await cursor.fetchall():
        environment = _environment_record_to_dict(env_row, offline_seconds=offline_seconds)
        if str(environment.get("status") or "").lower() != "online":
            continue
        if not _runtime_capability_for_environment(environment, normalized_runtime):
            continue
        return environment
    return None


# N8 (operator-reported twice: 2026-07-31 and 2026-08-07). `_coldstart_spawn_request_for_dispatch`
# returns a bare False for FIVE distinct causes, and every caller rendered ONE sentence for all of
# them: "No online environment can host managed <runtime> for this agent". On 2026-08-07 that
# sentence was shown while the environment was demonstrably online (last_seen 9s earlier) — the
# real cause was a spawn request already in flight. The message sent a competent agent to
# investigate the one thing that was fine.
#
# Reasons are appended to the caller's existing `warnings` list behind this prefix rather than
# changing the return type, so no call site's contract moves. Callers strip the prefix and show
# the reason; a caller that ignores warnings behaves exactly as before.
COLDSTART_REFUSED_PREFIX = "coldstart-refused: "


def _coldstart_refusal(warnings: Optional[list[str]], reason: str) -> bool:
    """Record WHY cold-start refused, then return False (the caller's expected falsey)."""
    if warnings is not None:
        warnings.append(f"{COLDSTART_REFUSED_PREFIX}{reason}")
    return False

def _coldstart_refusal_message(warnings: Optional[list[str]], runtime: str) -> str:
    """Render the REAL reason cold-start refused, falling back to the generic sentence.

    See COLDSTART_REFUSED_PREFIX. Falls back only when no reason was recorded, so a path that
    somehow refuses without one degrades to the old wording rather than to silence.
    """
    for entry in reversed(list(warnings or [])):
        text = str(entry or "")
        if text.startswith(COLDSTART_REFUSED_PREFIX):
            return f"Cannot start managed {runtime} for this agent: {text[len(COLDSTART_REFUSED_PREFIX):]}"
    return (
        f"Cannot start managed {runtime} for this agent; no reason was recorded. "
        f"Check the environment bridge advertises {runtime}, and whether a spawn is already in flight."
    )



async def _coldstart_spawn_request_for_dispatch(
    db,
    agent_id: str,
    *,
    runtime: str,
    settings: dict[str, Any],
    requested_by: str,
    warnings: Optional[list[str]] = None,
) -> bool:
    """Cold-start a managed worker on the send path.

    When a managed agent has no live agent_sessions row, _ensure_managed_pty_for_dispatch
    cannot build a PTY (it has nothing to launch into) and returns None — the dispatch
    then sits queued with nothing that will ever claim it (root cause G). This creates a
    spawn_request through the SAME mechanism as create_spawn_request so a bridge claims it,
    registers a session, and the PATCH->running eager-spawn brings up the wrapper PTY.

    Idempotent: returns False (creating nothing) when a claimable spawn_request
    (queued/claimed) already exists for the agent, or when no environment/runtime can be
    resolved. Returns True when a new spawn_request was inserted.

    G1 (2026-06-03): the inserted spawn_request now carries the agent's current
    native session_handle so the managed worker RESUMES the existing native session
    rather than starting fresh (resident->managed no longer loses the thread).

    G3 (2026-06-03): when `warnings` is provided and the bound handle is already
    owned by a DIFFERENT live agent, an advisory (non-blocking) warning string is
    appended for the caller to surface.
    """
    normalized_runtime = _normalize_runtime(runtime or "")
    if normalized_runtime not in {"claude-code", "codex", "hermes", "opencode", "pi"}:
        return _coldstart_refusal(
            warnings, f"runtime {normalized_runtime or '(unset)'!r} is not cold-startable")

    # Resident-safety (2026-07-06): NEVER auto-cold-start a MANAGED worker for a
    # session_mode='resident' agent — regardless of whether its resident bridge is
    # fresh or disconnected. resident<->managed is OPERATOR-ONLY (manual ownership
    # model); an automatic switch is wrong in both states:
    #   * resident LIVE  → its own claude-channel.js sidecar claims the channel
    #     dispatch; a managed worker would be a DUPLICATE beside the resident
    #     (operator-reported "2 aicm-lc-managers": lc's reply spawned a managed twin).
    #   * resident DISCONNECTED → auto-switching to managed SPLITS delivery: the
    #     resident (on reconnect) still sends, but replies land on the managed twin,
    #     so "none come back to the actual agent" (operator-rejected). The dispatch
    #     should queue for the resident and deliver when it reconnects, not fork a
    #     managed identity behind the operator's back.
    # A deliberate Switch-to-managed flips session_mode to 'managed' BEFORE cold-start,
    # so this never blocks an intentional resident->managed transition.
    _agent_row = await (await db.execute("SELECT session_mode FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if _agent_row is not None and str(_agent_row["session_mode"] or "").strip().lower() == "resident":
        return _coldstart_refusal(
            warnings,
            "this agent is RESIDENT — auto-cold-start is refused so a managed twin cannot be "
            "forked beside a live resident session. Switch it to managed first if that is intended")

    # Don't pile up duplicate cold-starts — a queued/claimed/recently-running spawn_request
    # is already a (possibly mid-boot) backing for this agent. Bug D fix (2026-07-02): the
    # live repro created a duplicate 41s after the first while the worker was still booting,
    # and the duplicate's kill-prior can murder the booting worker.
    existing = await _has_pending_or_booting_spawn_request(db, agent_id)
    if existing:
        return _coldstart_refusal(
            warnings,
            "a spawn for this agent is ALREADY IN FLIGHT (queued/claimed/starting/running) — "
            "waiting for it rather than starting a second one that could kill the booting worker. "
            "If it never becomes live, that spawn request is the thing to inspect")

    # Resolve environment/runtime/workspace from the agent's most-recent session
    # (any status). A previously-managed agent always leaves one behind.
    session = await (await db.execute(
        """
        SELECT *
        FROM agent_sessions
        WHERE agent_id = ?
        ORDER BY last_seen DESC
        LIMIT 1
        """,
        (agent_id,),
    )).fetchone()

    offline_seconds = settings.get("environment_offline_seconds", 90)
    environment = None
    fallback_workspace = ""
    prior_spec = None

    # Prefer the agent's prior-session environment when it is still ONLINE and
    # still advertises the runtime — preserves workspace + spawn_spec continuity.
    if session and str(session["environment_id"] or "").strip():
        env_row = await (await db.execute(
            "SELECT * FROM environments WHERE id = ?", (str(session["environment_id"]).strip(),)
        )).fetchone()
        if env_row:
            candidate = _environment_record_to_dict(env_row, offline_seconds=offline_seconds)
            if (
                str(candidate.get("status") or "").lower() == "online"
                and _runtime_capability_for_environment(candidate, normalized_runtime)
            ):
                environment = candidate
                fallback_workspace = session["workspace"] or ""
                prior_spec_id = str(session["spawn_spec_id"] or "").strip()
                if prior_spec_id:
                    prior_spec = await (await db.execute(
                        "SELECT * FROM spawn_specs WHERE id = ?", (prior_spec_id,)
                    )).fetchone()

    # Phase 2 auto-bind: a managed agent with NO usable session env (never run,
    # or no env binding at all) gets bound to the freshest ONLINE environment
    # that advertises the runtime so an `available` agent can be woken on first
    # message — mirroring comms_spawn's env-omission auto-select. Without this
    # the send path rejects with "cannot start live work now" (operator-reported
    # project-s-coder bug). No online env supports the runtime → decline (caller
    # surfaces a clear "no environment available" rejection).
    #
    # NOTE: an agent whose SPECIFIC bound env is merely offline does NOT reach
    # this fallback via the send path — preflight (_managed_environment_unavailable_reason)
    # rejects it first, and that is deliberate: a managed agent's workspace lives
    # on its bound env's machine, so it should wait for that env to return rather
    # than silently migrating to a different machine where its workspace may not
    # exist. This fallback only fires when there is no usable bound env to wait for.
    if environment is None:
        environment = await _select_online_environment_for_runtime(
            db, normalized_runtime, offline_seconds=offline_seconds
        )
        if environment is None:
            return _coldstart_refusal(
                warnings, f"the environment bound to this agent could not be resolved")

    environment_id = str(environment.get("id") or "").strip()
    if not environment_id:
        return _coldstart_refusal(warnings, "the resolved environment has no id (corrupt row)")

    workspace, workspace_root = _workspace_for_environment(environment, None, fallback_workspace)

    # G1 (2026-06-03): carry the agent's CURRENT native session handle into the
    # cold-start spawn_request so the managed worker RESUMES the existing native
    # session (codex thread / hermes gateway session / claude transcript) instead
    # of starting a fresh one. Without this the resident->managed switch (which
    # cold-starts via this helper) silently loses the live native session — the
    # dedicated restart path already carries session["session_handle"] for the
    # same reason. Sourced from the agents row (the durable pinned handle), with a
    # fallback to the prior session row's handle when the agent row has none.
    agent_row = await (await db.execute(
        "SELECT session_handle FROM agents WHERE id = ?", (agent_id,)
    )).fetchone()
    coldstart_session_handle = str(
        (agent_row["session_handle"] if agent_row else "")
        or (session["session_handle"] if session else "")
        or ""
    ).strip()

    # G3 (2026-06-03): warn (do NOT block) when the handle we're about to bind is
    # already owned by a DIFFERENT live agent — two live agents must not share one
    # native session id (e.g. lc-coder + lc-tech-lead on one codex thread). The
    # caller surfaces this via the returned warning; cold-start still proceeds.
    if coldstart_session_handle:
        _settings_g3 = settings if isinstance(settings, dict) else await _load_settings(db)
        _owner_g3 = await _session_handle_live_owner(
            db, coldstart_session_handle, exclude_agent_id=agent_id,
            lease_seconds=_settings_g3.get("resident_lease_seconds", 150),
        )
        if _owner_g3 and warnings is not None:
            warnings.append(
                f"session id '{coldstart_session_handle}' is already owned by live agent "
                f"'{_owner_g3['agentId']}' ({_owner_g3['sessionMode']}); two live agents "
                "should not share one native session."
            )

    now = _now()
    spec_id = f"spec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    request_id = f"spawn_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    await db.execute(
        """
        INSERT INTO spawn_specs (
            id, agent_id, environment_id, runtime, workspace, model, profile, mode,
            system_prompt, standing_instructions, env_vars, channel_ids, budget_policy,
            context_policy, restart_policy, metadata, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            spec_id,
            agent_id,
            environment_id,
            normalized_runtime,
            workspace,
            str(prior_spec["model"] or "") if prior_spec else "",
            str(prior_spec["profile"] or "") if prior_spec else "",
            "managed-warm",
            str(prior_spec["system_prompt"] or "") if prior_spec else "",
            str(prior_spec["standing_instructions"] or "") if prior_spec else "",
            str(prior_spec["env_vars"] or "{}") if prior_spec else "{}",
            str(prior_spec["channel_ids"] or "[]") if prior_spec else "[]",
            str(prior_spec["budget_policy"] or "{}") if prior_spec else "{}",
            str(prior_spec["context_policy"] or "{}") if prior_spec else "{}",
            str(prior_spec["restart_policy"] or "{}") if prior_spec else "{}",
            str(prior_spec["metadata"] or "{}") if prior_spec else "{}",
            now,
            now,
        ),
    )
    await db.execute(
        """
        INSERT INTO spawn_requests (
            id, spawn_spec_id, created_by, environment_id, agent_id, role, name, runtime,
            workspace, workspace_root, initial_message, priority, subject, mode,
            resume_policy, status, session_handle, created_at, updated_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            request_id,
            spec_id,
            requested_by or "dispatch-coldstart",
            environment_id,
            agent_id,
            "coder",
            agent_id,
            normalized_runtime,
            workspace,
            workspace_root,
            "",
            "normal",
            f"Cold-start for {agent_id}",
            "managed-warm",
            "native_first",
            "queued",
            coldstart_session_handle,
            now,
            now,
        ),
    )
    return True


async def _ensure_managed_pty_for_dispatch(
    db, agent_id: str, *, runtime: str, settings: dict[str, Any], requested_by: str,
    for_session_id: str = "",
):
    """`for_session_id` scopes adoption to ONE session, and a restart is why it exists.

    REPRODUCED LIVE 2026-08-11 (restarttest-claude, first attempt, deterministic). A managed
    restart creates a new spawn and a new session, and the new spawn reaches `running` about two
    seconds BEFORE the old worker's terminal is torn down. `_active_terminal_for_agent` picks the
    agent's most-recently-seen session that has a terminal — which at that instant is still the OLD
    one — so this function said "there is already a PTY" and created nothing. The restart then
    killed that terminal, leaving:

        spawn_requests.status = 'running'   with NO terminal at all, ever
        agent status           = available
        the operator            looking at a session that says stopped

    `project-e-manager` sat in exactly that state today after `graph-lead` restarted it, and it took a
    cold-start send to recover. The v0.2.0 dead-terminal finalizer cannot clean it up either,
    because that keys on a terminal being DEAD and here none was ever created.

    Adoption across dispatches WITHIN a session is the whole point of this function and is
    unchanged. What is no longer allowed is adopting a terminal belonging to a DIFFERENT session —
    at a restart that terminal is, by definition, the one being destroyed.
    """
    wanted_session = str(for_session_id or "").strip()
    active = await _active_terminal_for_agent(db, agent_id, settings=settings)
    # `active` is a sqlite3.Row, NOT a dict — it has no `.get()`. The first version of this line
    # called `active.get("session_id")`, which raises AttributeError, and the caller's
    # `except Exception: pass` swallowed it whole. Worse than a plain crash: it only triggered when
    # an active terminal EXISTED, i.e. exactly the restart case this function was being fixed for,
    # and only when the outgoing terminal had not yet flipped to `stopped` — so the first live test
    # passed by luck and the second hung with no worker and no log line.
    if active and (not wanted_session or str(active["session_id"] or "") == wanted_session):
        return active
    normalized_runtime = _normalize_runtime(runtime or "")
    if normalized_runtime not in {"claude-code", "codex", "hermes", "opencode", "pi"}:
        return None

    if wanted_session:
        # Use the caller's session outright. Re-deriving it by `last_seen` would land on the
        # outgoing session for the same two seconds that caused the bug above.
        session = await (await db.execute(
            "SELECT * FROM agent_sessions WHERE id = ? AND agent_id = ?", (wanted_session, agent_id)
        )).fetchone()
    else:
        session = await (await db.execute(
            """
            SELECT *
            FROM agent_sessions
            WHERE agent_id = ?
              AND runtime = ?
              AND status IN ('running', 'recovering')
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id, normalized_runtime),
        )).fetchone()
    if not session:
        return None
    if normalized_runtime == "pi" and not str(session["session_handle"] or "").strip():
        return None

    env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (session["environment_id"],))).fetchone()
    if not env_row:
        return None
    environment = _environment_record_to_dict(env_row, offline_seconds=settings.get("environment_offline_seconds", 90))
    if str(environment.get("status") or "").lower() != "online":
        return None
    if not _environment_supports_terminal(environment, session["runtime"]):
        return None

    workspace, _workspace_root = _workspace_for_environment(environment, None, session["workspace"] or "")
    terminal_id = f"term_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    bridge_id = str(environment.get("bridgeId") or "").strip()
    command = _default_console_command(session, workspace)
    now = _now()
    await db.execute(
        """
        INSERT INTO terminal_sessions (
            id, session_id, agent_id, environment_id, bridge_id, runtime, workspace, command,
            output, status, requested_by, created_at, updated_at, stopped_at, error
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            terminal_id,
            session["id"],
            agent_id,
            session["environment_id"],
            bridge_id,
            session["runtime"],
            workspace,
            command,
            "",
            "starting",
            requested_by or "dashboard",
            now,
            now,
            None,
            "",
        ),
    )
    await _append_terminal_event(
        db,
        terminal_id,
        "managed_pty_start_requested",
        json.dumps({"requestedBy": requested_by or "dashboard", "sessionId": session["id"], "workspace": workspace, "command": command}),
    )
    await _append_terminal_control(
        db,
        terminal_id=terminal_id,
        environment_id=session["environment_id"],
        bridge_id=bridge_id,
        action="start",
        requested_by=requested_by or "dashboard",
        body=command,
    )
    # Publish the wrapper PTY's terminal_session id into agent.runtime_state.terminalId
    # so the dashboard's chooseSessionConsoleWidget (service/new_dashboard/app.js)
    # can render xterm against it. Without this the row is orphaned from the
    # runtime_state-driven rendering — only ensure_virtual_terminal publishes
    # virtualTerminalId (native RPC adapter path). Operator-reported 2026-05-24:
    # wrapper PTY existed but dashboard couldn't see it.
    agent_runtime_state_row = await (await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (agent_id,))).fetchone()
    if agent_runtime_state_row:
        _agent_rs = _json_loads_or(agent_runtime_state_row["runtime_state"], {})
        if not isinstance(_agent_rs, dict):
            _agent_rs = {}
        _agent_rs["terminalId"] = terminal_id
        await db.execute(
            "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
            (json.dumps(_agent_rs), now, agent_id),
        )

    await db.execute(
        """
        UPDATE agent_sessions
        SET owner_mode = 'managed',
            owner_bridge_id = ?,
            terminal_id = ?,
            terminal_status = 'starting',
            terminal_command = ?,
            terminal_workspace = ?,
            -- Spawning a NEW managed PTY for this session IS the "backing (re)started" event:
            -- promote a dead-state denorm back to running, else the row keeps the previous
            -- backing's 'stopped' and the Console label reads "Console stopped" for a live
            -- attached terminal forever (cms-manager, 2026-06-10 — the lazy auto-start-on-send
            -- bound a fresh PTY to a session left 'stopped' by the old backing's death; the
            -- display deriver deliberately never promotes, so the bind moment must).
            status = CASE WHEN status IN ('stopped','ended','failed','lost','cancelled','completed')
                          THEN 'running' ELSE status END,
            ended_at = CASE WHEN status IN ('stopped','ended','failed','lost','cancelled','completed')
                            THEN NULL ELSE ended_at END,
            last_seen = ?
        WHERE id = ?
        """,
        (bridge_id, terminal_id, command, workspace, now, session["id"]),
    )
    return await _active_terminal_for_agent(db, agent_id, settings=settings)


def _console_dispatch_input_body(req: DispatchRequest, *, recipient_id: str, message_id: str, bracketed_paste: bool = True) -> str:
    subject = str(req.subject or "").strip()
    body = str(req.body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    message = "\n".join(
        part for part in [
            "AIFY dashboard message",
            f"From: {req.from_agent}",
            f"To: {recipient_id}",
            f"Type: {req.type}",
            # Quoted like every other echo — see _quote_untrusted_subject. This one has
            # From/To framing around it, so it is the least dangerous site; one rule
            # beats four judgement calls about how much framing is enough.
            f"Subject: {_quote_untrusted_subject(subject, 240)}" if subject else "",
            f"MessageId: {message_id}",
            "",
            body,
            "",
            "Reply in the dashboard when appropriate, using the available aify-comms tools.",
        ] if part != ""
    )
    if bracketed_paste:
        return f"\x1b[200~{message}\x1b[201~\r"
    return f"{message}\r"


async def _append_dispatch_control(
    db,
    run_id: str,
    *,
    from_agent: str,
    action: str,
    body: str = "",
    source_message_id: str = "",
):
    control_id = f"ctl_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    await db.execute(
        """
        INSERT INTO dispatch_controls (
            id, run_id, from_agent, source_message_id, action, body, status, requested_at
        ) VALUES (?,?,?,?,?,?,?,?)
        """,
        (control_id, run_id, from_agent or "", source_message_id or "", action, body or "", "pending", _now())
    )
    await _append_dispatch_event(db, run_id, f"control:{action}", f"requested by {from_agent or 'unknown'}")
    return control_id


async def _record_terminal_delivery_contract(
    db,
    *,
    source_message_id: str,
    from_agent: str,
    recipient_id: str,
    message_type: str,
    subject: str,
    body: str,
    priority: str,
    in_reply_to: Optional[str],
    require_reply: bool,
    terminal_id: str,
    control_id: str,
    runtime: str = "",
) -> str:
    run_id = f"run_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    requested_at = _now()
    normalized_runtime = _normalize_runtime(runtime or "")
    existing_active_turn = None
    if normalized_runtime in {"claude-code", "codex", "hermes", "opencode", "pi"}:
        active_cursor = await db.execute(
            """
            SELECT id
            FROM dispatch_runs
            WHERE target_agent = ?
              AND dispatch_mode = 'terminal'
              AND execution_mode = 'managed'
              AND runtime = ?
              AND status IN ('claimed', 'running')
            ORDER BY COALESCE(started_at, claimed_at, requested_at) ASC
            LIMIT 1
            """,
            (recipient_id, normalized_runtime),
        )
        existing_active_turn = await active_cursor.fetchone()
    if existing_active_turn:
        parent_run_id = str(existing_active_turn["id"] or "").strip()
        await _append_dispatch_event(
            db,
            parent_run_id,
            "terminal_delivered",
            f"Additional dashboard input delivered into terminal {terminal_id} with control {control_id}",
        )
        await _append_dispatch_event(
            db,
            parent_run_id,
            "terminal_coalesced",
            f"Coalesced message {source_message_id or 'unknown'} into active terminal-backed turn",
        )
        if source_message_id:
            await db.execute(
                "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                (source_message_id, recipient_id, requested_at),
            )
        await _invalidate_agent_live_state(db, recipient_id)
        return parent_run_id

    tracks_active_turn = normalized_runtime in {"claude-code", "codex", "hermes", "opencode", "pi"}
    status = "running" if tracks_active_turn else "delivered"
    await db.execute(
        """
        INSERT INTO dispatch_runs (
            id, message_id, from_agent, target_agent, dispatch_mode, execution_mode, requested_runtime, runtime,
            message_type, subject, body, priority, in_reply_to, status, require_reply, requested_at, started_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            run_id,
            source_message_id or None,
            from_agent,
            recipient_id,
            "terminal",
            "managed",
            "",
            normalized_runtime,
            message_type,
            subject,
            body,
            priority,
            in_reply_to,
            status,
            1 if require_reply else 0,
            requested_at,
            requested_at if tracks_active_turn else None,
        ),
    )
    await _append_dispatch_event(
        db,
        run_id,
        "terminal_delivered",
        f"Delivered into terminal {terminal_id} with control {control_id}",
    )
    if tracks_active_turn:
        await _append_dispatch_event(
            db,
            run_id,
            "running",
            "Awaiting explicit reply from terminal-backed turn",
        )
    if source_message_id:
        await db.execute(
            "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
            (source_message_id, recipient_id, requested_at),
        )
    await _invalidate_agent_live_state(db, recipient_id)
    return run_id


_PRIORITY_ORDER = {"normal": 0, "high": 1, "urgent": 2}
_MERGED_DISPATCH_HEADER = "[AIFY PENDING DISPATCHES]"
_MERGED_DISPATCH_FOOTER = "[/AIFY PENDING DISPATCHES]"
_DISPATCH_BUFFER_CAP = 10
_CHANNEL_FANOUT_DEDUP_WINDOW_MS = 30_000


def _stronger_priority(left: str, right: str) -> str:
    left_key = str(left or "normal").strip().lower() or "normal"
    right_key = str(right or "normal").strip().lower() or "normal"
    return left_key if _PRIORITY_ORDER.get(left_key, 0) >= _PRIORITY_ORDER.get(right_key, 0) else right_key


def _clip_text(text: str, limit: int = 240) -> str:
    value = str(text or "").strip()
    if len(value) <= limit:
        return value
    return value[: max(limit - 1, 0)].rstrip() + "…"


def _quote_untrusted_subject(subject: str, limit: int = 80) -> str:
    """Render another agent's subject so it cannot read as an instruction to whoever sees it.

    OPERATOR-REPORTED 2026-08-11: "when you restart agent then it gives some text ... but my agent
    decided to restart himself after reading this."

    A subject is free text written BY one agent FOR another, and these summaries strip the addressing
    away. So `Restart lc-coder` — a request aimed at somebody else — arrives in a third agent's
    context as a bare imperative line, and an agent that treats its context as instructions acts on
    it. Nothing was wrong with the routing; the RENDERING made a quotation look like a command.

    Quoting is the whole fix, and it must be applied wherever a foreign subject is echoed:
    a quoted string reads as a thing being talked about, an unquoted imperative reads as a thing to
    do. The same reasoning as the inbox safety header, applied to the one-line summaries that do not
    carry it.
    """
    text = _clip_text(subject, limit) or "(no subject)"
    # Neutralise any embedded quote so the quoting cannot be escaped by the subject itself.
    return '"' + text.replace('"', "'") + '"'


def _render_pending_dispatch_item(
    index: int,
    *,
    from_agent: str,
    message_type: str,
    subject: str,
    body: str,
    priority: str,
    message_id: str = "",
    in_reply_to: str = "",
    requested_at: str = "",
) -> str:
    lines = [
        f"=== ITEM {index} ===",
        f"From: {from_agent or 'unknown'}",
        f"Type: {message_type or 'request'}",
        # QUOTED: this is somebody else's subject line, not an instruction to the reader.
        f"Subject: {_quote_untrusted_subject(subject, 240)}",
        f"Priority: {priority or 'normal'}",
    ]
    if requested_at:
        lines.append(f"At: {requested_at}")
    if message_id:
        lines.append(f"MessageId: {message_id}")
        lines.append("Full details are in the inbox. Read them there if you need the complete context.")
        preview = _clip_text(body or "", 240)
        if preview:
            lines.extend(["Body preview:", preview])
    else:
        if in_reply_to:
            lines.append(f"InReplyTo: {in_reply_to}")
        lines.extend(["Body:", str(body or "").strip()])
    return "\n".join(lines).strip()


def _pending_dispatch_count(body: str) -> int:
    text = str(body or "")
    if text.startswith(_MERGED_DISPATCH_HEADER):
        return len(re.findall(r"^=== ITEM \d+ ===$", text, flags=re.MULTILINE))
    return 1 if text.strip() else 0


def _build_pending_dispatch_subject(count: int, latest_subject: str) -> str:
    # QUOTED for the same reason as the item renderer: `Restart lc-coder` as a bare subject line
    # reads as a command to whoever receives this summary, and at least one agent acted on exactly
    # that. A quoted string is plainly a quotation.
    latest = _quote_untrusted_subject(latest_subject, 80)
    if count <= 1:
        return latest
    return f"Pending updates ({count}); latest: {latest}"


def _append_pending_dispatch_body(
    existing_run,
    *,
    from_agent: str,
    message_type: str,
    subject: str,
    body: str,
    priority: str,
    requested_at: str,
    message_id: str = "",
    in_reply_to: str = "",
) -> Optional[tuple[str, int]]:
    """
    Returns (merged_body, item_count) on success, or None if the buffer cap
    is already at _DISPATCH_BUFFER_CAP and the new item cannot be appended.
    """
    existing_body = str(existing_run["body"] or "")
    if existing_body.startswith(_MERGED_DISPATCH_HEADER):
        current_count = _pending_dispatch_count(existing_body)
        if current_count >= _DISPATCH_BUFFER_CAP:
            return None
        count = current_count + 1
        new_item = _render_pending_dispatch_item(
            count,
            from_agent=from_agent,
            message_type=message_type,
            subject=subject,
            body=body,
            priority=priority,
            message_id=message_id,
            in_reply_to=in_reply_to,
            requested_at=requested_at,
        )
        merged_body = existing_body.replace(_MERGED_DISPATCH_FOOTER, f"\n\n{new_item}\n{_MERGED_DISPATCH_FOOTER}")
        return merged_body, count

    first_item = _render_pending_dispatch_item(
        1,
        from_agent=str(existing_run["from_agent"] or ""),
        message_type=str(existing_run["message_type"] or ""),
        subject=str(existing_run["subject"] or ""),
        body=str(existing_run["body"] or ""),
        priority=str(existing_run["priority"] or "normal"),
        message_id=str(existing_run["message_id"] or ""),
        in_reply_to=str(existing_run["in_reply_to"] or ""),
        requested_at=str(existing_run["requested_at"] or ""),
    )
    second_item = _render_pending_dispatch_item(
        2,
        from_agent=from_agent,
        message_type=message_type,
        subject=subject,
        body=body,
        priority=priority,
        message_id=message_id,
        in_reply_to=in_reply_to,
        requested_at=requested_at,
    )
    merged_body = "\n".join([
        _MERGED_DISPATCH_HEADER,
        f"Additional dispatches arrived while another run was active (cap: {_DISPATCH_BUFFER_CAP} items).",
        "Process the buffered items in order. For message-backed items, use comms_inbox(...) if you need the full original text.",
        "",
        first_item,
        "",
        second_item,
        _MERGED_DISPATCH_FOOTER,
    ]).strip()
    return merged_body, 2


def _dispatch_buffer_full_hint(
    recipient_id: str,
    row,
    *,
    from_agent: str,
    current_count: int,
    recipient_status: str,
    has_active_run: bool,
) -> dict[str, Any]:
    runtime = _normalize_runtime((row["runtime"] if row else "") or "generic")
    session_mode = _normalize_session_mode((row["session_mode"] if row else "") or "resident")
    return {
        "targetAgentId": recipient_id,
        "reason": "buffer_full",
        "runtime": runtime,
        "sessionMode": session_mode,
        "bufferCap": _DISPATCH_BUFFER_CAP,
        "bufferedCount": current_count,
        "recipientStatus": recipient_status,
        "hasActiveRun": has_active_run,
        "fromAgent": from_agent,
        "fix": (
            f"Target agent already has {current_count} buffered dispatches from {from_agent} "
            f"(cap: {_DISPATCH_BUFFER_CAP}). Wait for the current run to drain, "
            f"interrupt the active run with comms_run_interrupt, or call "
            f"comms_agent_info to inspect the queue before retrying."
        ),
    }


async def _find_mergeable_queued_run(
    db,
    *,
    recipient_id: str,
    from_agent: str,
):
    # Keep queued merge ownership scoped to one sender. Cross-sender merge
    # loses the contract owner and makes handoff replies go to the wrong agent.
    cursor = await db.execute(
        """
        SELECT *
        FROM dispatch_runs
        WHERE target_agent = ?
          AND from_agent = ?
          AND status = 'queued'
        ORDER BY requested_at ASC
        LIMIT 1
        """,
        (recipient_id, from_agent),
    )
    return await cursor.fetchone()


async def _discard_superseded_active_run(db, recipient_id: str, active_run: dict[str, Any]) -> bool:
    owner_bridge_id = str(active_run.get("claimBridgeId") or "").strip()
    if not owner_bridge_id or not await _bridge_is_superseded(db, owner_bridge_id, recipient_id):
        return False

    finished_at = _now()
    await db.execute(
        "UPDATE dispatch_runs SET status = 'failed', summary = ?, finished_at = ? WHERE id = ?",
        (
            f'Auto-healed before steer: bridge "{owner_bridge_id}" was already superseded',
            finished_at,
            active_run["runId"],
        ),
    )
    await _append_dispatch_event(
        db,
        active_run["runId"],
        "auto_heal",
        f"Steer fallback cleaned stale run owned by superseded bridge {owner_bridge_id}",
    )
    await _fail_pending_controls_for_run(
        db,
        active_run["runId"],
        handled_at=finished_at,
        response_text=f'Stale run cleaned before steer by live server path. Superseded bridge: "{owner_bridge_id}".',
    )
    return True


# How many times a claimed-but-never-delivered run may be rescued before we accept that it
# is genuinely undeliverable and let it fail. Bounded on purpose: an unbounded prefer-recovery
# rule turns a dead run into an immortal one, which is the strand class DECISIONS.md warns
# about ("delivery gates read raw turn_busy, bounded by exactly one ceiling"). Counted from the
# run's OWN `requeued_orphaned_claim` events, so the bound needs no schema and survives a
# restart.
UNDELIVERED_CLAIM_REQUEUE_LIMIT = 3


async def _requeue_instead_of_failing_undelivered_claim(db, run_id: str, *, reason: str) -> bool:
    """Prefer RECOVERY over failure for a run that was claimed and never delivered.

    THE RESTART BUG'S SECOND PATH (KNOWN_ISSUES, `claimed_at` set; traced on
    `run_1785537062959_4da30337`, 2026-07-31T22:31). A restart's new initial-brief run is
    CLAIMED by the OLD worker's channel sidecar one second before that sidecar is torn down.
    The sidecar dies holding the claim, so the run is never delivered and the spawn fails
    with it — the operator hits Restart and gets no worker.

    Two existing paths have the same trigger and opposite outcomes:

      _requeue_orphaned_claimed_runs      RECOVERS (requeue → a live bridge re-claims)
      _discard_unclaimable_active_run     FAILS the run, taking the spawn with it

    Both gate on the SAME `ACTIVE_RUN_BRIDGE_STALE_SECONDS`, so they become eligible together.
    KNOWN_ISSUES called that a race whose coin flip recovery kept losing. Verified 2026-08-07,
    it is worse than a race and the reason is ORDERING, not luck: inside one reconcile sweep
    `_repair_unusable_active_runs` (which reaches the failing path) runs at `main.py:113` and
    `_requeue_orphaned_claimed_runs` at `main.py:171`, with a commit between. The failing path
    is 58 steps earlier in the same pass, so recovery can never rescue a run it already
    failed. It is a DETERMINISTIC loss.

    The asymmetry is even wider than the ordering, and wider still than I first wrote.
    Recovery has exactly ONE call site — that sweep step. The failing funnel is reached from
    the sweep (`:9114`), from two SEND paths (`:7242`, `:9191`), AND — reviewer's catch,
    verified — from `GET /agents` itself (`list_agents`, `:13515`, one of the read-path writes
    DECISIONS.md deliberately keeps). The dashboard polls that roster, so pre-fix the failing
    path effectively ran on a dashboard cadence while recovery ran once a minute, strictly
    later. Recovery was not losing a coin flip; it was being lapped.

    That is why this belongs in the funnel rather than in the recovery path or in the sweep
    order: only the funnel covers all four callers at once. Reordering the sweep would have
    fixed one of them and left the read path and both send paths untouched.

    So the tie is broken here, at the single funnel every failing branch passes through:
    a run still at `claimed` with NO `delivered` event never reached the agent, and requeueing
    it is strictly better than failing it — a live bridge re-claims and delivers.

    NOT re-attempting the reverted shape (`0b948d2` → `70e03aa`). That one superseded the
    sidecar at terminal death, which cannot work: the claim happens one second BEFORE the
    death, and `_discard_superseded_active_run` then failed the run instantly with no grace,
    DELETING the rescue window. This change does the opposite — it widens the window rather
    than closing it, and adds no new machinery: the requeue is the existing, tested one.

    Deliberately narrow. Returns False (→ caller fails the run as before) unless ALL of:
      - the run is STILL `claimed` (a `running`/`delivered`/terminal run reached the agent —
        failing those is correct and untouched),
      - it has NO `delivered` event (same proof `_requeue_orphaned_claimed_runs` uses),
      - it has been rescued fewer than `UNDELIVERED_CLAIM_REQUEUE_LIMIT` times, so a
        genuinely undeliverable run still terminates instead of cycling forever.
    """
    row = await (await db.execute(
        "SELECT status, target_agent FROM dispatch_runs WHERE id = ?", (run_id,)
    )).fetchone()
    if not row or str(row["status"] or "").strip().lower() != "claimed":
        return False
    counts = await (await db.execute(
        """
        SELECT
          SUM(CASE WHEN event_type = 'delivered' THEN 1 ELSE 0 END) AS delivered,
          SUM(CASE WHEN event_type = 'requeued_orphaned_claim' THEN 1 ELSE 0 END) AS requeues
        FROM dispatch_events
        WHERE run_id = ?
        """,
        (run_id,),
    )).fetchone()
    if int((counts["delivered"] if counts else 0) or 0) > 0:
        return False  # it reached the agent — failing it is the caller's correct behaviour
    if int((counts["requeues"] if counts else 0) or 0) >= UNDELIVERED_CLAIM_REQUEUE_LIMIT:
        return False  # rescued enough times; accept that it is undeliverable
    await db.execute(
        """
        UPDATE dispatch_runs
        SET status = 'queued', claim_bridge_id = '', claim_machine_id = '', claimed_at = ''
        WHERE id = ? AND status = 'claimed'
        """,
        (run_id,),
    )
    await _append_dispatch_event(
        db,
        run_id,
        "requeued_orphaned_claim",
        "Requeued INSTEAD of failed: the run was claimed and never delivered, so it never "
        f"reached the agent and a live bridge can still deliver it. Would have failed with: {reason}",
    )
    target_agent = str(row["target_agent"] or "").strip()
    if target_agent:
        await _invalidate_agent_live_state(db, target_agent)
    return True


async def _fail_stale_active_run(
    db,
    active_run: dict[str, Any],
    *,
    reason: str,
    summary: str,
    event_body: str,
) -> bool:
    run_id = str(active_run.get("runId") or "").strip()
    if not run_id:
        return False
    if await _requeue_instead_of_failing_undelivered_claim(db, run_id, reason=reason):
        return True
    target_cursor = await db.execute("SELECT target_agent FROM dispatch_runs WHERE id = ?", (run_id,))
    target_row = await target_cursor.fetchone()
    target_agent = str((target_row["target_agent"] if target_row else "") or "").strip()
    finished_at = _now()
    await db.execute(
        "UPDATE dispatch_runs SET status = 'failed', summary = ?, error_text = ?, finished_at = ? WHERE id = ?",
        (summary, reason, finished_at, run_id),
    )
    await _append_dispatch_event(db, run_id, "auto_heal", event_body)
    await _fail_pending_controls_for_run(
        db,
        run_id,
        handled_at=finished_at,
        response_text=reason,
    )
    if target_agent:
        await _invalidate_agent_live_state(db, target_agent)
    return True


async def _discard_unclaimable_active_run(db, recipient_id: str, active_run: dict[str, Any]) -> bool:
    """Fail active runs whose owner cannot possibly consume controls anymore.

    Steer controls are only useful while the owning bridge is current and
    heartbeating. If the environment is offline or the bridge row is stale, a
    normal send would otherwise appear successful while its control sits
    unclaimed forever.
    """
    owner_bridge_id = str(active_run.get("claimBridgeId") or "").strip()
    if not owner_bridge_id:
        if str(active_run.get("dispatchMode") or "").strip().lower() != "terminal":
            return False
        started_at = str(active_run.get("startedAt") or active_run.get("requestedAt") or "").strip()
        started_epoch = _iso_to_epoch(started_at)
        if not started_epoch:
            return False
        settings = await _load_settings(db)
        stale_seconds = max(300, int(settings.get("active_run_stale_minutes", 30) or 30) * 60)
        if time.time() - started_epoch <= stale_seconds:
            return False
        return await _fail_stale_active_run(
            db,
            active_run,
            reason=f"Active run has no owning bridge and has exceeded {stale_seconds}s.",
            summary="Active run failed because no bridge owner was recorded and no reply completed before the stale-run timeout.",
            event_body="Stale unowned active run cleaned by periodic repair.",
        )
    execution_mode = str(active_run.get("executionMode") or "").strip().lower()
    channel_owned = execution_mode == "channel"

    agent_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
    agent = await agent_cursor.fetchone()
    runtime_state = _json_loads_or(agent["runtime_state"], {}) if agent else {}
    current_agent_bridge = str(runtime_state.get("bridgeInstanceId") or "").strip()
    environment_id = str(runtime_state.get("environmentId") or "").strip()

    if agent and _normalize_session_mode(agent["session_mode"] or "resident") == "managed":
        if not environment_id:
            session_cursor = await db.execute(
                """
                SELECT environment_id
                FROM agent_sessions
                WHERE agent_id = ?
                ORDER BY last_seen DESC
                LIMIT 1
                """,
                (recipient_id,),
            )
            session = await session_cursor.fetchone()
            environment_id = str((session["environment_id"] if session else "") or "").strip()
        if environment_id:
            settings = await _load_settings(db)
            env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
            env = await env_cursor.fetchone()
            env_status = _environment_effective_status(
                env,
                offline_seconds=settings.get("environment_offline_seconds", 90),
            ) if env else "offline"
            env_bridge = str((env["bridge_id"] if env else "") or "").strip()
            if env_status not in {"online", "degraded"}:
                return await _fail_stale_active_run(
                    db,
                    active_run,
                    reason=f'Managed environment "{environment_id}" is {env_status}; active run owner bridge "{owner_bridge_id}" can no longer receive controls.',
                    summary=f'Active run failed because environment "{environment_id}" is {env_status}. Restart the environment bridge and retry.',
                    event_body=f"Stale active run cleaned before send: environment {environment_id} is {env_status}",
                )
            if env_bridge and env_bridge != owner_bridge_id and not channel_owned:
                return await _fail_stale_active_run(
                    db,
                    active_run,
                    reason=f'Active run owner bridge "{owner_bridge_id}" is not the current environment bridge "{env_bridge}".',
                    summary=f'Active run failed because bridge "{owner_bridge_id}" was replaced by "{env_bridge}". Retry after the current bridge is stable.',
                    event_body=f"Stale active run cleaned before send: {owner_bridge_id} -> {env_bridge}",
                )

    if current_agent_bridge and current_agent_bridge != owner_bridge_id and not channel_owned:
        # Scope-narrow: don't fail the run just because the agent's stored
        # bridgeInstanceId changed. With same-logical-owner re-register
        # (slice 4dbb2e2) the prior bridge stays NOT-superseded; it's still
        # a valid owner. Only fail when the owner bridge has actually been
        # superseded — that's a real ownership change.
        owner_state_cursor = await db.execute(
            "SELECT superseded_by FROM bridge_instances WHERE id = ? AND agent_id = ?",
            (owner_bridge_id, recipient_id),
        )
        owner_state = await owner_state_cursor.fetchone()
        owner_is_superseded = bool(owner_state and str(owner_state["superseded_by"] or "").strip())
        if owner_is_superseded:
            return await _fail_stale_active_run(
                db,
                active_run,
                reason=f'Active run owner bridge "{owner_bridge_id}" is not the current agent bridge "{current_agent_bridge}".',
                summary=f'Active run failed because bridge "{owner_bridge_id}" was replaced by "{current_agent_bridge}". Retry after the current bridge is stable.',
                event_body=f"Stale active run cleaned before send: {owner_bridge_id} -> {current_agent_bridge}",
            )

    bridge_cursor = await db.execute(
        "SELECT last_seen FROM bridge_instances WHERE id = ? AND agent_id = ?",
        (owner_bridge_id, recipient_id),
    )
    bridge = await bridge_cursor.fetchone()
    bridge_last_seen = _iso_to_epoch((bridge["last_seen"] if bridge else "") or "")
    if bridge and bridge_last_seen and time.time() - bridge_last_seen > ACTIVE_RUN_BRIDGE_STALE_SECONDS:
        return await _fail_stale_active_run(
            db,
            active_run,
            reason=f'Active run owner bridge "{owner_bridge_id}" has not heartbeated for more than {ACTIVE_RUN_BRIDGE_STALE_SECONDS}s.',
            summary=f'Active run failed because bridge "{owner_bridge_id}" stopped heartbeating. Restart the bridge and retry.',
            event_body=f"Stale active run cleaned before send: bridge heartbeat expired for {owner_bridge_id}",
        )

    return False


async def _discard_unusable_active_run(db, recipient_id: str, active_run: dict[str, Any]) -> bool:
    if await _discard_superseded_active_run(db, recipient_id, active_run):
        return True
    return await _discard_unclaimable_active_run(db, recipient_id, active_run)




async def _finalize_dispatch_runs(
    db,
    runs: list[dict[str, Any]],
    launchable_recipients: list[tuple[str, str]],
    not_started: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    finalized = []
    for run, (_, execution_mode) in zip(runs, launchable_recipients):
        if run.get("rejected"):
            not_started.append(run["rejectionHint"])
            continue

        if run.get("steered"):
            dispatch_state = await _get_dispatch_state_for_agent(db, run["targetAgentId"])
            run["queuedRunsForTarget"] = dispatch_state.get("queuedRuns", 0)
            finalized.append(run)
            continue

        await db.execute(
            "UPDATE dispatch_runs SET execution_mode = ? WHERE id = ?",
            (execution_mode, run["runId"])
        )
        active = await _get_blocking_active_run(db, run["targetAgentId"], exclude_run_id=run["runId"])
        if active:
            run["queuedBehindActiveRun"] = {
                "runId": active["runId"],
                "status": active["status"],
                "subject": active["subject"],
            }
        dispatch_state = await _get_dispatch_state_for_agent(db, run["targetAgentId"])
        run["queuedRunsForTarget"] = dispatch_state.get("queuedRuns", 0)
        finalized.append(run)
    return finalized


async def _create_dispatch_runs(
    db,
    recipients: list[str],
    *,
    from_agent: str,
    message_type: str,
    subject: str,
    body: str,
    priority: str,
    in_reply_to: Optional[str],
    dispatch_mode: str,
    execution_mode: str,
    requested_runtime: Optional[str],
    message_id: Optional[str] = None,
    source_message_ids: Optional[dict[str, str]] = None,
    steer: bool = False,
    queue_if_busy: bool = False,
    require_reply: bool = False,
    allow_merge: bool = True,
):
    runs = []
    requested_at = _now()
    for recipient_id in recipients:
        source_message_id = _dispatch_message_id_for_recipient(
            recipient_id,
            message_id=message_id,
            source_message_ids=source_message_ids,
        )
        # steer=true: if target has an active run, deliver as a steer
        # control on that run (injected between tool calls) instead of
        # queuing a new dispatch. Symmetric for Claude and Codex.
        if steer:
            row_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
            recipient_row = await row_cursor.fetchone()
            capabilities = _row_capabilities(recipient_row) if recipient_row else []
            active_state = await _get_dispatch_state_for_agent(db, recipient_id)
            active_run = active_state.get("activeRun")
            if active_run and await _discard_unusable_active_run(db, recipient_id, active_run):
                active_state = await _get_dispatch_state_for_agent(db, recipient_id)
                active_run = active_state.get("activeRun")
            active_execution_mode = str((active_run.get("executionMode") if active_run else "") or "").strip().lower()
            recipient_runtime = _normalize_runtime((recipient_row["runtime"] if recipient_row else "") or requested_runtime)
            # ASYMMETRY(hermes): its gateway sidecar does not consume dispatch_controls;
            # route channel/resident steer through its claim loop and native session.steer.
            steer_via_claim = recipient_runtime == "hermes" and active_execution_mode in {"channel", "resident"}
            if steer and active_run and "steer" in capabilities and not steer_via_claim:
                steer_body = f"[Message from {from_agent}]\nSubject: {subject}\n\n{body}"
                control_id = await _append_dispatch_control(
                    db,
                    active_run["runId"],
                    from_agent=from_agent,
                    action="steer",
                    body=steer_body,
                    source_message_id=source_message_id,
                )
                steer_contract_run_id = None
                if source_message_id:
                    steer_contract_run_id = f"run_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
                    await db.execute(
                        """
                        INSERT INTO dispatch_runs (
                            id, message_id, from_agent, target_agent, dispatch_mode, execution_mode, requested_runtime,
                            message_type, subject, body, priority, in_reply_to, status, require_reply, requested_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (
                            steer_contract_run_id,
                            source_message_id,
                            from_agent,
                            recipient_id,
                            "steer",
                            execution_mode,
                            requested_runtime or "",
                            message_type,
                            subject,
                            body,
                            priority,
                            in_reply_to,
                            "delivered",
                            1 if require_reply else 0,
                            requested_at,
                        ),
                    )
                    await _append_dispatch_event(
                        db,
                        steer_contract_run_id,
                        "steered",
                        f"Delivered as steer control {control_id} into active run {active_run['runId']}",
                    )
                runs.append({
                    "runId": active_run["runId"],
                    "targetAgentId": recipient_id,
                    "status": "steered",
                    "steered": True,
                    "requireReply": require_reply,
                    "controlId": control_id,
                    "contractRunId": steer_contract_run_id,
                    "steeredIntoActiveRun": {
                        "runId": active_run["runId"],
                        "status": active_run["status"],
                        "subject": active_run["subject"],
                    },
                })
                continue

        # allow_merge=False (channel offline-replay, #238): a merge folds this dispatch
        # into an existing queued run but KEEPS that run's original message_id (see the
        # "Keep message_id … pointing at the FIRST item" comment below), so the replayed
        # message's fanout id would NEVER land on any run — the replay watermark
        # (NOT EXISTS dispatch_runs WHERE message_id = fanout_id) would stay true and the
        # reconciler would re-replay it every 60s sweep, appending the body forever. The
        # replay must therefore insert a DEDICATED run keyed on its own message_id.
        mergeable_run = None
        if allow_merge:
            mergeable_run = await _find_mergeable_queued_run(
                db,
                recipient_id=recipient_id,
                from_agent=from_agent,
            )
        if mergeable_run:
            merge_result = _append_pending_dispatch_body(
                mergeable_run,
                from_agent=from_agent,
                message_type=message_type,
                subject=subject,
                body=body,
                priority=priority,
                requested_at=requested_at,
                message_id=source_message_id,
                in_reply_to=str(in_reply_to or ""),
            )
            if merge_result is None:
                # Buffer cap hit. Surface a rejection without dropping the existing
                # buffered run. Caller propagates this into notStarted.
                current_count = _pending_dispatch_count(str(mergeable_run["body"] or ""))
                row_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
                recipient_row = await row_cursor.fetchone()
                recipient_status = "unknown"
                has_active = False
                if recipient_row:
                    settings = await _load_settings(db)
                    recipient_status = await _compute_agent_status(recipient_row, db)
                    dispatch_state = await _get_dispatch_state_for_agent(db, recipient_id)
                    has_active = bool(dispatch_state.get("hasActiveRun"))
                    recipient_status = _status_with_dispatch(recipient_status, dispatch_state)
                rejection_hint = _dispatch_buffer_full_hint(
                    recipient_id,
                    recipient_row,
                    from_agent=from_agent,
                    current_count=current_count,
                    recipient_status=recipient_status,
                    has_active_run=has_active,
                )
                await _append_dispatch_event(
                    db,
                    mergeable_run["id"],
                    "buffer_full",
                    f"Rejected dispatch from {from_agent}: buffer cap {_DISPATCH_BUFFER_CAP} reached",
                )
                runs.append({
                    "runId": None,
                    "targetAgentId": recipient_id,
                    "status": "rejected",
                    "rejected": True,
                    "rejectionHint": rejection_hint,
                })
                continue

            merged_body, merged_count = merge_result
            # Keep message_id and in_reply_to pointing at the FIRST item that
            # opened this buffered run. Per-item ids are preserved in the body
            # text so the receiver can still pull each original from inbox.
            # GUARDED merge (review must-fix, 2026-06-10): the run was read as 'queued' but a
            # concurrent /dispatch/claim (BEGIN IMMEDIATE) can flip it to 'claimed' between the
            # read and this write — the bridge then delivers the PRE-merge body and completes the
            # run, silently losing the merged message. Guard on status='queued' and check
            # rowcount: 0 rows updated → the run was claimed mid-merge → fall through to insert a
            # FRESH queued run instead.
            merge_cursor = await db.execute(
                """
                UPDATE dispatch_runs
                SET subject = ?, body = ?, priority = ?, dispatch_mode = ?, message_type = ?, require_reply = ?,
                    queue_if_busy = ?, steer_if_busy = ?
                WHERE id = ? AND status = 'queued'
                """,
                (
                    _build_pending_dispatch_subject(merged_count, subject),
                    merged_body,
                    _stronger_priority(mergeable_run["priority"], priority),
                    "require_start" if mergeable_run["dispatch_mode"] == "require_start" or dispatch_mode == "require_start" else mergeable_run["dispatch_mode"],
                    message_type,
                    1 if (bool(mergeable_run["require_reply"]) or require_reply) else 0,
                    1 if (bool(mergeable_run["queue_if_busy"]) or queue_if_busy) else 0,
                    1 if (bool(mergeable_run["steer_if_busy"]) or steer) else 0,
                    mergeable_run["id"],
                ),
            )
            if merge_cursor.rowcount and merge_cursor.rowcount > 0:
                await _append_dispatch_event(
                    db,
                    mergeable_run["id"],
                    "merged",
                    f"Buffered update from {from_agent}: {subject}",
                )
                runs.append({
                    "runId": mergeable_run["id"],
                    "targetAgentId": recipient_id,
                    "status": "queued",
                    "merged": True,
                    "mergedCount": merged_count,
                    "requireReply": bool(mergeable_run["require_reply"]) or require_reply,
                })
                continue
            # else: claimed mid-merge — fall through to the fresh-insert path below.

        run_id = f"run_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        await db.execute(
            """
            INSERT INTO dispatch_runs (
                id, message_id, from_agent, target_agent, dispatch_mode, execution_mode, requested_runtime,
                message_type, subject, body, priority, in_reply_to, status, require_reply,
                queue_if_busy, steer_if_busy, requested_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                run_id, source_message_id or None, from_agent, recipient_id, dispatch_mode, execution_mode, requested_runtime or "",
                message_type, subject, body, priority, in_reply_to, "queued", 1 if require_reply else 0,
                1 if queue_if_busy else 0, 1 if steer else 0, requested_at
            )
        )
        await _append_dispatch_event(db, run_id, "queued", f"{message_type}: {subject}")
        runs.append({"runId": run_id, "targetAgentId": recipient_id, "status": "queued", "requireReply": require_reply})
    return runs


async def _resolve_reply_parent_message_id(db, reply_id: Optional[str]) -> tuple[Optional[str], bool]:
    candidate = str(reply_id or "").strip()
    if not candidate:
        return None, True

    cursor = await db.execute("SELECT id FROM messages WHERE id = ? LIMIT 1", (candidate,))
    row = await cursor.fetchone()
    if row:
        return candidate, True

    cursor = await db.execute("SELECT message_id FROM dispatch_runs WHERE id = ? LIMIT 1", (candidate,))
    row = await cursor.fetchone()
    resolved = str((row["message_id"] if row else "") or "").strip()
    if resolved:
        return resolved, True

    return None, False


def _primary_result_message_id(message_id: str, recipients: list[str]) -> str:
    if len(recipients) == 1:
        return message_id
    if not recipients:
        return message_id
    return f"{message_id}-{recipients[0]}"


def _dispatch_message_id_for_recipient(
    recipient_id: str,
    *,
    message_id: Optional[str],
    source_message_ids: Optional[dict[str, str]] = None,
) -> str:
    return str((source_message_ids or {}).get(recipient_id, message_id or "") or "").strip()


def _dispatch_source_message_ids(row) -> list[str]:
    ids = []
    primary = str((row["message_id"] if row and "message_id" in row.keys() else "") or "").strip()
    if primary:
        ids.append(primary)
    body = str((row["body"] if row and "body" in row.keys() else "") or "")
    ids.extend(match.group(1).strip() for match in re.finditer(r"\bMessage\s*Id:\s*([^\s]+)", body, re.IGNORECASE))
    return _dedupe_preserve([message_id for message_id in ids if message_id])


async def _mark_dispatch_source_messages_read(db, row, agent_id: str, read_at: str) -> int:
    message_ids = _dispatch_source_message_ids(row)
    if not message_ids:
        return 0
    placeholders = ",".join("?" for _ in message_ids)
    cursor = await db.execute(
        f"SELECT id FROM messages WHERE id IN ({placeholders})",
        message_ids,
    )
    existing_ids = {str(existing["id"]) for existing in await cursor.fetchall()}
    if not existing_ids:
        return 0
    for message_id in message_ids:
        if message_id not in existing_ids:
            continue
        await db.execute(
            "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
            (message_id, agent_id, read_at),
        )
    return len(existing_ids)


async def _dispatch_conversation_context(db, row, *, limit: int = 8) -> list[dict[str, Any]]:
    from_agent = str((row["from_agent"] if row else "") or "").strip()
    target_agent = str((row["target_agent"] if row else "") or "").strip()
    if not from_agent or not target_agent:
        return []
    current_message_ids = set(_dispatch_source_message_ids(row))
    cursor = await db.execute(
        """
        SELECT id, from_agent, to_agent, type, subject, body, priority, timestamp, in_reply_to
        FROM messages
        WHERE source = 'direct'
          AND (
            (from_agent = ? AND to_agent = ?)
            OR (from_agent = ? AND to_agent = ?)
          )
        ORDER BY timestamp DESC, rowid DESC
        LIMIT ?
        """,
        (from_agent, target_agent, target_agent, from_agent, max(1, int(limit or 8)) + len(current_message_ids)),
    )
    rows = await cursor.fetchall()
    context = []
    for message in reversed(rows):
        if message["id"] in current_message_ids:
            continue
        context.append({
            "id": message["id"],
            "from": message["from_agent"],
            "to": message["to_agent"],
            "type": message["type"],
            "subject": message["subject"],
            "body": message["body"] or "",
            "priority": message["priority"],
            "timestamp": message["timestamp"],
            "inReplyTo": message["in_reply_to"],
        })
        if len(context) >= limit:
            break
    return context


def _serialize_inbox_message(row, *, include_body: bool) -> dict[str, Any]:
    msg = {
        "id": row["id"],
        "from": row["from_agent"],
        # `to` is implicit for an inbox (every row is addressed to the requested agent), but
        # the dashboard's unread/mark-read logic filters on it and falls back to inbox data
        # when /messages/recent blips — without this field that fallback silently matched
        # nothing (review finding).
        "to": row["to_agent"] if "to_agent" in row.keys() else None,
        "type": row["type"],
        "source": row["source"],
        "channel": row["channel"],
        "subject": row["subject"],
        "preview": _clip_text(row["body"] or "", 240),
        "priority": row["priority"],
        "timestamp": row["timestamp"],
        "inReplyTo": row["in_reply_to"],
        "dispatchRequested": bool(row["dispatch_requested"]) if "dispatch_requested" in row.keys() else False,
        "read": row["read_at"] is not None,
        "readAt": row["read_at"],
    }
    if include_body:
        msg["body"] = row["body"]
    if row["in_reply_to"]:
        msg["parentContext"] = None
    return msg


def _is_replaceable_auto_handoff_message(existing_message, replied_run) -> bool:
    if not existing_message or not replied_run:
        return True
    existing_body = str((existing_message["body"] if "body" in existing_message.keys() else "") or "")
    if existing_body.startswith("Auto-mirrored dispatch "):
        return True
    return (
        existing_body == _auto_handoff_body_for_run(replied_run)
        and str((existing_message["subject"] if "subject" in existing_message.keys() else "") or "").strip()
        == _auto_handoff_subject_for_run(replied_run)
        and str((existing_message["from_agent"] if "from_agent" in existing_message.keys() else "") or "").strip()
        == str((replied_run["target_agent"] if "target_agent" in replied_run.keys() else "") or "").strip()
        and str((existing_message["to_agent"] if "to_agent" in existing_message.keys() else "") or "").strip()
        == str((replied_run["from_agent"] if "from_agent" in replied_run.keys() else "") or "").strip()
        and str((existing_message["in_reply_to"] if "in_reply_to" in existing_message.keys() else "") or "").strip()
        == str((replied_run["message_id"] if "message_id" in replied_run.keys() else "") or "").strip()
    )


_HANDOFF_REPLY_TYPES = {"response", "review", "error", "approval"}
_COMPLETION_INFO_RE = re.compile(
    r"\b(done|complete(?:d)?|finished|fixed|pushed|committed|shipped|merged|resolved|verified|ready|answered)\b",
    re.I,
)


def _message_satisfies_reply_contract(reply_type: str, subject: str = "", body: str = "") -> bool:
    msg_type = str(reply_type or "").strip().lower()
    if msg_type in _HANDOFF_REPLY_TYPES:
        return True
    # `info` closes a run ONLY when it signals completion (keyword) — an agent
    # may thread an `info` "ack / I'm looking" WITHOUT claiming the work is done,
    # which intentionally leaves the run open (see
    # test_threaded_non_answer_message_does_not_close_reply_contract). Reviewed
    # 2026-05-31 (holistic review "F4"): this is deliberate, NOT a stuck-run bug —
    # the operator-observed "Pending updates (N)" pile-up was QUEUED (never
    # claimed) runs, fixed by the release + channel-sidecar self-heal fixes.
    if msg_type == "info" and _COMPLETION_INFO_RE.search(f"{subject or ''}\n{body or ''}"):
        return True
    return False


async def _clear_turn_busy_if_no_open_reply_owing_run(db, target_agent: str, exclude_run_id: str) -> bool:
    """Clear turn_busy for a channel/resident target ONLY when no OTHER
    require_reply=1 channel/resident run is still open for it.

    Event-based working-state clear shared by two completion paths:

      * a reply landing for an rr=1 run (_mark_dispatch_run_answered); and
      * an rr=0 channel/resident delivery being marked completed by the bridge
        (PATCH /dispatch/runs) — an info/response wake is NOT sustained work, so
        leaving turn_busy stamped from its delivery re-pulse (claude-channel.js
        re-pulses turn_busy on every delivery) was the send-deadlock: the next
        queued send saw a fresh phantom turn_busy and waited out the 120s window.

    The "no other open rr=1 run" guard is the anti-feedback-loop safety: we only
    clear when the agent is NOT owing a reply on some other in-flight turn, so we
    never race a legitimate, still-running reply turn to 0. We never RE-ARM
    turn_busy here (anti-loop invariant) — only ever clear it.
    """
    if not target_agent:
        return False
    remaining_cursor = await db.execute(
        """
        SELECT COUNT(*) AS open_count
        FROM dispatch_runs
        WHERE target_agent = ?
          AND id != ?
          AND status IN ('claimed', 'running', 'delivered')
          AND execution_mode IN ('channel', 'resident')
          AND COALESCE(require_reply, 0) = 1
        """,
        (target_agent, exclude_run_id),
    )
    remaining = await remaining_cursor.fetchone()
    if not remaining or int(remaining["open_count"] or 0) != 0:
        return False
    await db.execute(
        """
        INSERT INTO agent_turn_state (agent_id, turn_busy, turn_run_id, turn_bridge_id, turn_runtime, turn_updated_at)
        VALUES (?, 0, '', '', '', ?)
        ON CONFLICT(agent_id) DO UPDATE SET
            turn_busy = 0,
            turn_run_id = '',
            turn_bridge_id = '',
            turn_runtime = '',
            turn_updated_at = excluded.turn_updated_at
        """,
        (target_agent, _now()),
    )
    # PURE-EVENT FIX (2026-06-19): do NOT clear the v2 status signal (agent_status_state.in_turn)
    # here. A reply landing is NOT a turn-end — the channel contract REQUIRES the agent to send
    # its reply mid-turn, before it finishes, so clearing in_turn on reply-landed flipped the
    # derived status to `online` while the agent was still working, then the bridge's turn
    # detector re-asserted → the working→online→working flicker the operator reported on BOTH
    # hermes (project-s-coder) and claude (sc-claude). The 20s grace used to mask this; with the grace
    # gone (pure-event), the premature clear was exposed.
    #
    # We STILL clear agent_turn_state.turn_busy above — that releases the claim/send-queue gate
    # (the original send-deadlock fix: the queue gate reads turn_busy freshness, and a phantom
    # turn_busy from the delivery re-pulse stranded the next queued send for 120s). The two
    # consumers are now decoupled: turn_busy (queue gate) clears on reply-landed; in_turn
    # (status) clears ONLY on a real turn-end (the bridge turn detector / Stop / heartbeat-false
    # / dead-bridge sweep / 30-min backstop). This matches the file's anti-feedback invariant
    # ("only a bridge/event clears turn state") with ZERO new time-based logic.
    return True


async def _mark_dispatch_run_answered(
    db,
    run_id: str,
    reply_message_id: str,
    current_status: str = "",
    execution_mode: str = "",
):
    status = str(current_status or "").strip().lower()
    mode = str(execution_mode or "").strip().lower()
    target_cursor = await db.execute("SELECT target_agent, dispatch_mode FROM dispatch_runs WHERE id = ?", (run_id,))
    target_row = await target_cursor.fetchone()
    target_agent = str((target_row["target_agent"] if target_row else "") or "").strip()
    dispatch_mode = str((target_row["dispatch_mode"] if target_row and "dispatch_mode" in target_row.keys() else "") or "").strip().lower()
    if (
        status in {"queued", "delivered"}
        or (mode in {"channel", "resident"} and status in {"claimed", "running"})
        or (dispatch_mode == "terminal" and status in {"claimed", "running"})
    ):
        await db.execute(
            """
            UPDATE dispatch_runs
            SET result_message_id = ?,
                status = 'completed',
                finished_at = COALESCE(finished_at, ?)
            WHERE id = ?
            """,
            (reply_message_id, _now(), run_id),
        )
        # Event-based working-state clear. claude-channel.js pulses
        # turn_busy=true on every delivery and relies on the 120s
        # TURN_BUSY_STALE_SECONDS window for cleanup. That window is too
        # long after the agent's reply lands — operator sees "working"
        # linger when the actual work is done. Clear it here for any
        # channel-or-resident dispatch that just got answered AND has
        # no other in-flight rr=1 runs for the same agent (so we don't
        # clear while real reply-owing work is still in flight).
        if mode in {"channel", "resident"} and target_agent:
            await _clear_turn_busy_if_no_open_reply_owing_run(db, target_agent, run_id)
        await _invalidate_agent_live_state(db, target_agent)
        return
    await db.execute(
        "UPDATE dispatch_runs SET result_message_id = ? WHERE id = ?",
        (reply_message_id, run_id),
    )
    await _invalidate_agent_live_state(db, target_agent)


async def _link_reply_message_to_dispatch_run(
    db,
    *,
    from_agent: str,
    resolved_in_reply_to: str,
    reply_message_id: str,
    reply_type: str,
    reply_body: str,
) -> bool:
    # A linked request may answer the current contract while asking a follow-up. Keep
    # non-answer info messages open; their completion semantics remain content-aware.
    if str(reply_type or "").strip().lower() != "request" and not _message_satisfies_reply_contract(
        reply_type,
        body=reply_body,
    ):
        return False
    run_cursor = await db.execute(
        """
        SELECT * FROM dispatch_runs
        WHERE target_agent = ? AND message_id = ?
        ORDER BY requested_at DESC
        LIMIT 1
        """,
        (from_agent, resolved_in_reply_to),
    )
    replied_run = await run_cursor.fetchone()
    if not replied_run:
        return False
    existing_result_id = str(replied_run["result_message_id"] or "").strip()
    if existing_result_id:
        existing_cursor = await db.execute("SELECT * FROM messages WHERE id = ?", (existing_result_id,))
        existing_message = await existing_cursor.fetchone()
        if not _is_replaceable_auto_handoff_message(existing_message, replied_run):
            return False

    current_status = str(replied_run["status"] or "").strip().lower()
    await _mark_dispatch_run_answered(
        db,
        replied_run["id"],
        reply_message_id,
        current_status,
        str(replied_run["execution_mode"] or ""),
    )
    await db.execute(
        """
        INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at)
        SELECT id, to_agent, ?
        FROM messages
        WHERE from_agent = ?
          AND to_agent = ?
          AND in_reply_to = ?
          AND dispatch_requested = 0
          AND body LIKE 'Auto-mirrored dispatch %'
        """,
        (_now(), from_agent, replied_run["from_agent"], replied_run["message_id"]),
    )
    handoff_note = (
        f"Result reply linked after run completion from {from_agent}"
        if current_status in _DISPATCH_TERMINAL_STATUSES
        else f"Result reply recorded from {from_agent}"
    )
    await _append_dispatch_event(db, replied_run["id"], "handoff", handoff_note)
    return True


_UNTHREADED_HANDOFF_WINDOW_MS = 24 * 60 * 60 * 1000




async def _link_unthreaded_reply_to_recent_dispatch_run(
    db,
    *,
    from_agent: str,
    to_agent: str,
    reply_message_id: str,
    reply_type: str,
    reply_subject: str = "",
    reply_body: str = "",
    reply_timestamp_ms: int,
) -> bool:
    if not _message_satisfies_reply_contract(reply_type, subject=reply_subject, body=reply_body):
        return False
    if not from_agent or not to_agent or not reply_message_id:
        return False

    latest_requested_at = _iso_from_ms(reply_timestamp_ms)
    earliest_requested_at = _iso_from_ms(max(0, reply_timestamp_ms - _UNTHREADED_HANDOFF_WINDOW_MS))
    run_cursor = await db.execute(
        """
        SELECT * FROM dispatch_runs
        WHERE target_agent = ?
          AND from_agent = ?
          AND status IN ('delivered', 'claimed', 'running', 'completed', 'failed', 'cancelled')
          AND requested_at >= ?
          AND requested_at <= ?
          AND (
            require_reply = 1
            OR (
              dispatch_mode = 'terminal'
              AND runtime = 'claude-code'
              AND status IN ('claimed', 'running')
            )
          )
        ORDER BY requested_at DESC
        LIMIT 1
        """,
        (from_agent, to_agent, earliest_requested_at, latest_requested_at),
    )
    replied_run = await run_cursor.fetchone()
    if not replied_run:
        return False
    existing_result_id = str(replied_run["result_message_id"] or "").strip()
    if existing_result_id:
        existing_cursor = await db.execute("SELECT * FROM messages WHERE id = ?", (existing_result_id,))
        existing_message = await existing_cursor.fetchone()
        if not _is_replaceable_auto_handoff_message(existing_message, replied_run):
            return False

    await _mark_dispatch_run_answered(
        db,
        replied_run["id"],
        reply_message_id,
        str(replied_run["status"] or ""),
        str(replied_run["execution_mode"] or ""),
    )
    await _append_dispatch_event(
        db,
        replied_run["id"],
        "handoff",
        f"Unthreaded result reply linked from {from_agent}",
    )
    return True


async def _link_unthreaded_completion_message_for_run(db, row) -> bool:
    if not row:
        return False
    is_active_claude_terminal_turn = (
        str((row["dispatch_mode"] if "dispatch_mode" in row.keys() else "") or "").strip().lower() == "terminal"
        and _normalize_runtime(str((row["runtime"] if "runtime" in row.keys() else "") or "")) == "claude-code"
        and str((row["status"] if "status" in row.keys() else "") or "").strip().lower() in {"claimed", "running"}
    )
    if not bool(int((row["require_reply"] if "require_reply" in row.keys() else 0) or 0)) and not is_active_claude_terminal_turn:
        return False
    if str((row["result_message_id"] if "result_message_id" in row.keys() else "") or "").strip():
        return False
    from_agent = str(row["from_agent"] or "").strip()
    target_agent = str(row["target_agent"] or "").strip()
    if not from_agent or not target_agent:
        return False
    requested_ms = int(_iso_to_epoch(str(row["requested_at"] or "")) * 1000)
    if not requested_ms:
        return False
    cursor = await db.execute(
        """
        SELECT id, type, subject, body, timestamp
        FROM messages
        WHERE from_agent = ?
          AND to_agent = ?
          AND source = 'direct'
          AND COALESCE(in_reply_to, '') = ''
          AND timestamp >= ?
        ORDER BY timestamp ASC, id ASC
        LIMIT 50
        """,
        (target_agent, from_agent, requested_ms),
    )
    for message in await cursor.fetchall():
        if not _message_satisfies_reply_contract(message["type"], subject=message["subject"], body=message["body"]):
            continue
        await _mark_dispatch_run_answered(
            db,
            row["id"],
            message["id"],
            str(row["status"] or ""),
            str(row["execution_mode"] or ""),
        )
        await _append_dispatch_event(
            db,
            row["id"],
            "handoff",
            f"Unthreaded completion message {message['id']} linked during reconcile",
        )
        return True
    return False


def _auto_handoff_subject_for_run(row) -> str:
    subject = str((row["subject"] if row else "") or (row["id"] if row else "") or "dispatch result").strip()
    status = str((row["status"] if row else "") or "").strip().lower()
    if status == "failed":
        return f"[FAILED] {subject}"
    if status == "cancelled":
        return f"[CANCELLED] {subject}"
    return f"Re: {subject}"


def _is_provider_rate_limit_error(text: str) -> bool:
    """A model-provider rate / usage / capacity limit (NOT an aify-comms bug).

    These surface as run failures with provider error text; the sender deserves a clear,
    actionable note ("retry shortly") rather than a raw API error string.
    """
    t = str(text or "").lower()
    if any(
        s in t
        for s in (
            "temporarily limiting requests",
            "rate limit",
            "rate-limit",
            "ratelimit",
            "hit your limit",
            "usage limit",
            "too many requests",
            "overloaded",
            "quota exceeded",
            "usage quota",
        )
    ):
        return True
    # Bare HTTP status codes only count as a throttle when they appear as a standalone token
    # (word-bounded) — so "code 429"/"429 Too Many Requests" match but "exited with code 4290"
    # or a token count like "529 tokens" do not.
    return bool(re.search(r"\b(429|529)\b", t))


def _auto_handoff_body_for_run(row) -> str:
    status = str((row["status"] if row else "") or "").strip().lower()
    from_agent = str((row["from_agent"] if row else "") or "").strip()
    if status == "failed":
        detail = str((row["error_text"] if row else "") or (row["summary"] if row else "") or "Run failed.").strip()
        if _is_provider_rate_limit_error(detail):
            # Sender-facing notice (2026-06-07): a provider rate/usage limit is transient and
            # NOT the sender's fault — say so plainly so they retry instead of assuming the
            # recipient ignored them. Flows through the existing auto-handoff delivery.
            who = str((row["target_agent"] if row else "") or "").strip() or "The agent"
            note = (
                f"⚠️ {who} couldn't respond — its model provider is rate-limiting / at a usage "
                "limit right now (a provider-side throttle, not your request). Please retry shortly."
            )
            return f"{note}\n\n{detail}"
        if from_agent == "dashboard":
            return f"The run failed before the agent sent a chat reply.\n\n{detail}"
        intro = "Auto-mirrored dispatch failure because no explicit reply message was recorded for the run."
    elif status == "cancelled":
        detail = str((row["summary"] if row else "") or "Run cancelled.").strip()
        if from_agent == "dashboard":
            return f"The run was cancelled before the agent sent a chat reply.\n\n{detail}"
        intro = "Auto-mirrored dispatch cancellation because no explicit reply message was recorded for the run."
    else:
        detail = str((row["summary"] if row else "") or "Run completed.").strip()
        return detail
    return f"{intro}\n\n{detail}"






async def _mirror_missing_dispatch_handoff(db, row) -> Optional[str]:
    if not row or not _row_require_reply(row) or str(row["result_message_id"] or "").strip():
        return None
    if _is_delivery_only_claude_run(row):
        return None

    status = str(row["status"] or "").strip().lower()
    if status not in _DISPATCH_TERMINAL_STATUSES:
        return None

    ts = int(time.time() * 1000)
    message_id = f"{ts}-{uuid.uuid4().hex[:8]}"
    message_type = "error" if status == "failed" else "response"
    from_agent = str(row["target_agent"] or "").strip()
    to_agent = str(row["from_agent"] or "").strip()
    subject = _auto_handoff_subject_for_run(row)
    body = _auto_handoff_body_for_run(row)
    priority = row["priority"] or "normal"
    launchable_recipients: list[tuple[str, str]] = []
    not_started: list[dict[str, Any]] = []
    if to_agent and to_agent != "dashboard":
        launchable_recipients, not_started = await _preflight_live_send_recipients(
            db,
            [to_agent],
            allow_steer=True,
            allow_queue_busy=True,
        )

    await db.execute(
        """
        INSERT INTO messages (
            id, from_agent, to_agent, source, type, subject, body, priority,
            dispatch_requested, in_reply_to, timestamp
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            from_agent,
            to_agent,
            "direct",
            message_type,
            subject,
            body,
            priority,
            1 if launchable_recipients else 0,
            row["message_id"],
            ts,
        ),
    )
    await db.execute(
        "UPDATE dispatch_runs SET result_message_id = ? WHERE id = ?",
        (message_id, row["id"]),
    )
    await _append_dispatch_event(
        db,
        row["id"],
        "handoff",
        f"Auto-mirrored missing handoff to {to_agent}",
    )
    if launchable_recipients:
        delivery_runs = await _create_dispatch_runs(
            db,
            [recipient_id for recipient_id, _ in launchable_recipients],
            from_agent=from_agent,
            message_type=message_type,
            subject=subject,
            body=body,
            priority=priority,
            in_reply_to=row["message_id"],
            dispatch_mode="start_if_possible",
            execution_mode="managed",
            requested_runtime=None,
            message_id=message_id,
            steer=True,
            require_reply=False,
        )
        # Auto-mirrored handoff dispatches for managed claude must also
        # honor insert_messages_via_console=false (channel-route default).
        settings_for_handoff = await _load_settings(db)
        await _apply_channel_routing_to_claude_runs(db, delivery_runs, settings_for_handoff)
        delivery_runs = await _finalize_dispatch_runs(
            db,
            delivery_runs,
            launchable_recipients,
            not_started,
        )
        run_ids = [str(run.get("runId") or "") for run in delivery_runs if run.get("runId")]
        if run_ids:
            await _append_dispatch_event(
                db,
                row["id"],
                "handoff",
                f"Queued mirrored handoff delivery to {to_agent}: {', '.join(run_ids)}",
            )
    elif not_started:
        reasons = "; ".join(str(item.get("reason") or "not startable") for item in not_started)
        await _append_dispatch_event(
            db,
            row["id"],
            "handoff",
            f"Mirrored handoff stored for {to_agent}; live delivery not queued: {reasons}",
        )
    return message_id


async def _mirror_dashboard_run_summary_to_chat(db, row) -> Optional[str]:
    """Persist dashboard-started managed run final text as a chat reply.

    Work Loop reply debt and operator-visible chat delivery are separate
    concerns. Routine dashboard `info` asks should not become contracts, but
    their managed runtime final text still needs to land in dashboard chat.
    """
    if not row:
        return None
    if str((row["from_agent"] if "from_agent" in row.keys() else "") or "").strip() != "dashboard":
        return None
    if str((row["status"] if "status" in row.keys() else "") or "").strip().lower() != "completed":
        return None
    if str((row["result_message_id"] if "result_message_id" in row.keys() else "") or "").strip():
        return None
    if _is_delivery_only_claude_run(row):
        return None
    current_cursor = await db.execute("SELECT result_message_id FROM dispatch_runs WHERE id = ?", (row["id"],))
    current_row = await current_cursor.fetchone()
    if str((current_row["result_message_id"] if current_row else "") or "").strip():
        return None

    summary = str((row["summary"] if "summary" in row.keys() else "") or "").strip()
    target_agent = str((row["target_agent"] if "target_agent" in row.keys() else "") or "").strip()
    if not summary or not target_agent:
        return None

    start_ms = int(
        _iso_to_epoch(
            (row["started_at"] if "started_at" in row.keys() else "")
            or (row["claimed_at"] if "claimed_at" in row.keys() else "")
            or (row["requested_at"] if "requested_at" in row.keys() else "")
        )
        * 1000
    )
    source_message_id = str((row["message_id"] if "message_id" in row.keys() else "") or "").strip()
    explicit_cursor = await db.execute(
        """
        SELECT id
        FROM messages
        WHERE from_agent = ?
          AND to_agent = 'dashboard'
          AND source = 'direct'
          AND timestamp >= ?
        ORDER BY timestamp ASC, id ASC
        LIMIT 1
        """,
        (target_agent, max(0, start_ms)),
    )
    explicit = await explicit_cursor.fetchone()
    if explicit:
        message_id = str(explicit["id"] or "").strip()
        await db.execute("UPDATE dispatch_runs SET result_message_id = ? WHERE id = ?", (message_id, row["id"]))
        await _append_dispatch_event(
            db,
            row["id"],
            "handoff",
            f"Linked existing dashboard reply {message_id}",
        )
        return message_id

    ts = int(time.time() * 1000)
    message_id = f"{ts}-{uuid.uuid4().hex[:8]}"
    subject = _auto_handoff_subject_for_run(row)
    await db.execute(
        """
        INSERT INTO messages (
            id, from_agent, to_agent, source, type, subject, body, priority,
            dispatch_requested, in_reply_to, timestamp
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            target_agent,
            "dashboard",
            "direct",
            "response",
            subject,
            summary,
            row["priority"] or "normal",
            0,
            source_message_id or None,
            ts,
        ),
    )
    await db.execute("UPDATE dispatch_runs SET result_message_id = ? WHERE id = ?", (message_id, row["id"]))
    await _append_dispatch_event(
        db,
        row["id"],
        "handoff",
        f"Stored dashboard-visible final reply as {message_id}",
    )
    return message_id


async def _maybe_report_async_manager_result_to_dashboard(db, row) -> Optional[str]:
    """Store manager/operator async run summaries in dashboard chat.

    The bridge already captures managed runtime final text as the run summary.
    Older running agents may not have the latest prompt/skill telling them to
    call comms_send(to="dashboard") after teammate replies arrive, so make the
    operator-visible report a backend invariant for manager-style coordinators.
    """
    if not row:
        return None
    if _row_require_reply(row):
        return None
    if str((row["from_agent"] if "from_agent" in row.keys() else "") or "").strip() == "dashboard":
        return None
    if str((row["status"] if "status" in row.keys() else "") or "").strip().lower() != "completed":
        return None

    summary = str((row["summary"] if "summary" in row.keys() else "") or "").strip()
    if not summary:
        return None

    target_agent = str((row["target_agent"] if "target_agent" in row.keys() else "") or "").strip()
    if not target_agent:
        return None

    event_cursor = await db.execute(
        "SELECT 1 FROM dispatch_events WHERE run_id = ? AND event_type = 'dashboard_report' LIMIT 1",
        (row["id"],),
    )
    if await event_cursor.fetchone():
        return None

    agent_cursor = await db.execute("SELECT role FROM agents WHERE id = ?", (target_agent,))
    agent_row = await agent_cursor.fetchone()
    role = str((agent_row["role"] if agent_row else "") or "").strip().lower()
    if role not in {"manager", "operator", "lead", "coordinator"}:
        return None

    start_ms = int(
        _iso_to_epoch(
            (row["started_at"] if "started_at" in row.keys() else "")
            or (row["claimed_at"] if "claimed_at" in row.keys() else "")
            or (row["requested_at"] if "requested_at" in row.keys() else "")
        )
        * 1000
    )
    source_message_id = str((row["message_id"] if "message_id" in row.keys() else "") or "").strip()
    if source_message_id:
        source_cursor = await db.execute("SELECT timestamp FROM messages WHERE id = ? LIMIT 1", (source_message_id,))
        source_row = await source_cursor.fetchone()
        if source_row:
            start_ms = max(start_ms, int(source_row["timestamp"] or 0))
    explicit_cursor = await db.execute(
        """
        SELECT 1
        FROM messages
        WHERE from_agent = ?
          AND to_agent = 'dashboard'
          AND source = 'direct'
          AND timestamp >= ?
        LIMIT 1
        """,
        (target_agent, max(0, start_ms)),
    )
    if await explicit_cursor.fetchone():
        await _append_dispatch_event(
            db,
            row["id"],
            "dashboard_report_skipped",
            "Skipped async dashboard summary mirror because an explicit dashboard message already exists for this run window.",
        )
        return None

    ts = int(time.time() * 1000)
    message_id = f"{ts}-{uuid.uuid4().hex[:8]}"
    subject = str((row["subject"] if "subject" in row.keys() else "") or "").strip()
    if subject and not subject.lower().startswith(("re:", "update:")):
        subject = f"Update: {subject}"
    elif not subject:
        subject = "Update from managed run"

    await db.execute(
        """
        INSERT INTO messages (
            id, from_agent, to_agent, source, type, subject, body, priority,
            dispatch_requested, in_reply_to, timestamp
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            target_agent,
            "dashboard",
            "direct",
            "info",
            subject,
            summary,
            row["priority"] or "normal",
            0,
            row["message_id"],
            ts,
        ),
    )
    await _append_dispatch_event(
        db,
        row["id"],
        "dashboard_report",
        f"Stored async manager/operator report for dashboard as {message_id}",
    )
    return message_id


async def _cancel_nonterminal_runs_for_agents(
    db,
    agent_ids: list[str],
    *,
    summary: str,
    event_type: str,
) -> int:
    targets = _dedupe_preserve([str(agent_id or "").strip() for agent_id in agent_ids if str(agent_id or "").strip()])
    if not targets:
        return 0

    cancelled = 0
    finished_at = _now()
    chunk_size = 250
    for i in range(0, len(targets), chunk_size):
        chunk = targets[i : i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cursor = await db.execute(
            f"""
            SELECT id
            FROM dispatch_runs
            WHERE target_agent IN ({placeholders})
              AND status IN ('queued', 'claimed', 'running')
            """,
            chunk,
        )
        rows = await cursor.fetchall()
        if not rows:
            continue
        for row in rows:
            await db.execute(
                "UPDATE dispatch_runs SET status = 'cancelled', summary = ?, finished_at = ? WHERE id = ?",
                (summary, finished_at, row["id"]),
            )
            await _append_dispatch_event(db, row["id"], event_type, summary)
            await _fail_pending_controls_for_run(
                db,
                row["id"],
                handled_at=finished_at,
                response_text=summary,
            )
            cancelled += 1
    return cancelled


async def _has_recent_direct_delivery_for_channel_fanout(
    db,
    *,
    from_agent: str,
    recipient_id: str,
    message_type: str,
    body: str,
    timestamp_ms: int,
) -> bool:
    lower_bound = int(timestamp_ms) - _CHANNEL_FANOUT_DEDUP_WINDOW_MS
    upper_bound = int(timestamp_ms) + _CHANNEL_FANOUT_DEDUP_WINDOW_MS
    cursor = await db.execute(
        """
        SELECT 1
        FROM messages
        WHERE from_agent = ?
          AND to_agent = ?
          AND source = 'direct'
          AND type = ?
          AND body = ?
          AND timestamp BETWEEN ? AND ?
        ORDER BY timestamp DESC
        LIMIT 1
        """,
        (from_agent, recipient_id, message_type, body, lower_bound, upper_bound),
    )
    return await cursor.fetchone() is not None

# ─── Root ────────────────────────────────────────────────────────────────────

@router.get("/")
async def root():
    # Version comes from the loaded config (repo-root VERSION -> stamp -> config), never a
    # literal: this endpoint claimed "4.0.0" through the v0.1, v0.1.1 and v0.1.2 releases.
    return {
        "service": "aify-comms",
        "version": get_config().version,
        "storage": "sqlite",
        "endpoints": {
            "agents": "/api/v1/agents",
            "environments": "/api/v1/environments",
            "spawnRequests": "/api/v1/spawn-requests",
            "sessions": "/api/v1/sessions",
            "messages": "/api/v1/messages",
            "dispatch": "/api/v1/dispatch",
            "shared": "/api/v1/shared",
            "channels": "/api/v1/channels",
            "settings": "/api/v1/settings",
            "dashboard": "/api/v1/dashboard",
            "stats": "/api/v1/stats",
        },
    }


# ─── Environments ────────────────────────────────────────────────────────────

@router.get("/environments")
async def list_environments(request: Request):
    db = await get_db()
    try:
        settings = await _load_settings(db)
        cursor = await db.execute("SELECT * FROM environments WHERE status != 'forgotten'")
        environments = [
            _environment_record_to_dict(row, offline_seconds=settings.get("environment_offline_seconds", 90))
            for row in await cursor.fetchall()
        ]
        status_rank = {"online": 0, "degraded": 1, "unknown": 2, "offline": 3, "disabled": 4}
        environments.sort(key=lambda env: (status_rank.get(env.get("status") or "", 5), str(env.get("label") or "").lower(), str(env.get("id") or "").lower()))
        return {"ok": True, "environments": environments}
    finally:
        await db.close()


@router.post("/environments/heartbeat")
async def environment_heartbeat(req: EnvironmentHeartbeat, request: Request):
    env_id = str(req.id or "").strip()
    if not env_id:
        raise HTTPException(400, "Environment id is required")

    now = _now()
    cwd_roots = _normalize_roots(req.cwdRoots or [])
    runtimes = req.runtimes or []
    metadata = req.metadata or {}
    if req.terminal is not None:
        metadata["terminal"] = bool(req.terminal)
    if req.pty is not None:
        metadata["pty"] = bool(req.pty)
    if req.terminalRuntimes is not None:
        metadata["terminalRuntimes"] = [
            _normalize_runtime(str(runtime or ""))
            for runtime in req.terminalRuntimes
            if str(runtime or "").strip()
        ]
    requested_status = str(req.status or "online").strip().lower()
    if requested_status not in {"online", "degraded", "offline"}:
        requested_status = "online"
    db = await get_db()
    try:
        existing_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (env_id,))
        existing = await existing_cursor.fetchone()
        # Forget-tombstone guard (2026-06-03): a row in `forgotten` status is the
        # environment-level equivalent of an agent tombstone. A passive heartbeat
        # from a still-running aify-comms bridge that predates the forget MUST NOT
        # resurrect it (the old bug: the blind UPDATE below flipped status back to
        # 'online' seconds after the operator forgot the env). Only a genuine fresh
        # (re)launch — a bridge whose bridgeStartedAt is newer than forgottenAt —
        # is allowed to clear the tombstone and re-register. Mirrors how agent
        # registration honors agent_tombstones unless explicitly restored.
        if existing and str(existing["status"] or "").strip().lower() == "forgotten":
            forgotten_meta = _json_loads_or(existing["metadata"], {})
            forgotten_at = _timestamp_sort_key(forgotten_meta.get("forgottenAt"))
            incoming_started = _bridge_started_at(metadata)
            relaunched = bool(incoming_started) and (not forgotten_at or incoming_started > forgotten_at)
            if not relaunched:
                # Lingering/passive heartbeat — keep the env forgotten, do not touch
                # last_seen or status. Return the tombstoned record as-is.
                return {"ok": True, "environment": _environment_record_to_dict(existing), "forgotten": True}
        registered_at = existing["registered_at"] if existing else now
        existing_metadata = _json_loads_or(existing["metadata"], {}) if existing else {}
        manual_roots = bool(existing_metadata.get("manualRoots"))
        effective_roots = _json_loads_or(existing["cwd_roots"], []) if existing and manual_roots else cwd_roots
        next_metadata = {**metadata, "advertisedCwdRoots": cwd_roots}
        if manual_roots:
            next_metadata.update({
                "manualRoots": True,
                "manualRootsUpdatedAt": existing_metadata.get("manualRootsUpdatedAt", ""),
                "manualRootsUpdatedBy": existing_metadata.get("manualRootsUpdatedBy", ""),
            })
        superseded_bridge_id = ""
        if existing and str(existing["bridge_id"] or "").strip() and str(req.bridgeId or "").strip():
            existing_bridge_id = str(existing["bridge_id"] or "").strip()
            incoming_bridge_id = str(req.bridgeId or "").strip()
            if existing_bridge_id != incoming_bridge_id:
                existing_metadata = _json_loads_or(existing["metadata"], {})
                existing_started = _bridge_started_at(existing_metadata)
                incoming_started = _bridge_started_at(metadata)
                if existing_started and (not incoming_started or incoming_started < existing_started):
                    return {"ok": True, "environment": _environment_record_to_dict(existing)}
                if incoming_started and (not existing_started or incoming_started > existing_started):
                    superseded_bridge_id = existing_bridge_id
        if (
            existing
            and requested_status != "online"
            and str(existing["bridge_id"] or "").strip()
            and str(req.bridgeId or "").strip()
            and str(existing["bridge_id"] or "").strip() != str(req.bridgeId or "").strip()
        ):
            return {"ok": True, "environment": _environment_record_to_dict(existing)}
        if existing:
            await db.execute(
                """
                UPDATE environments
                SET label = ?, machine_id = ?, os = ?, kind = ?, bridge_id = ?,
                    bridge_version = ?, cwd_roots = ?, runtimes = ?, status = ?,
                    metadata = ?, last_seen = ?
                WHERE id = ?
                """,
                (
                    req.label or env_id,
                    req.machineId or "",
                    req.os or "",
                    req.kind or "",
                    req.bridgeId or "",
                    req.bridgeVersion or "",
                    json.dumps(effective_roots),
                    json.dumps(runtimes),
                    requested_status,
                    json.dumps(next_metadata),
                    now,
                    env_id,
                ),
            )
        else:
            await db.execute(
                """
                INSERT INTO environments (
                    id, label, machine_id, os, kind, bridge_id, bridge_version,
                    cwd_roots, runtimes, status, metadata, registered_at, last_seen
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    env_id,
                    req.label or env_id,
                    req.machineId or "",
                    req.os or "",
                    req.kind or "",
                    req.bridgeId or "",
                    req.bridgeVersion or "",
                    json.dumps(effective_roots),
                    json.dumps(runtimes),
                    requested_status,
                    json.dumps(next_metadata),
                    registered_at,
                    now,
                ),
            )
        if superseded_bridge_id:
            # Bound accumulation: drain superseded-bridge stops for this env that have
            # been pending well past the point a live superseded bridge would have
            # claimed them (it polls every ~3s). Anything still pending after the TTL
            # targets a bridge that never came back; left unbounded these accumulate
            # one-per-restart (99 observed for a single env, 2026-07-03). The claim-side
            # guard already prevents any of them from stopping a live bridge; this just
            # keeps the table from growing without limit.
            drain_cutoff = (
                datetime.now(timezone.utc) - timedelta(seconds=SUPERSEDE_STOP_STALE_SECONDS)
            ).strftime("%Y-%m-%dT%H:%M:%SZ")
            await db.execute(
                """
                UPDATE environment_controls
                SET status = 'failed',
                    handled_at = ?,
                    error = 'stale superseded-bridge stop drained (target bridge never claimed)'
                WHERE environment_id = ?
                  AND action = 'stop'
                  AND status = 'pending'
                  AND requested_by = 'server:superseded-bridge'
                  AND requested_at < ?
                """,
                (now, env_id, drain_cutoff),
            )
            pending_cursor = await db.execute(
                """
                SELECT id
                FROM environment_controls
                WHERE environment_id = ?
                  AND bridge_id = ?
                  AND action = 'stop'
                  AND status IN ('pending', 'claimed')
                LIMIT 1
                """,
                (env_id, superseded_bridge_id),
            )
            pending = await pending_cursor.fetchone()
            if not pending:
                await db.execute(
                    """
                    INSERT INTO environment_controls (
                        id, environment_id, bridge_id, machine_id, action, status, requested_by, requested_at
                    ) VALUES (?,?,?,?,?,?,?,?)
                    """,
                    (
                        f"envctl-{uuid.uuid4().hex}",
                        env_id,
                        superseded_bridge_id,
                        req.machineId or "",
                        "stop",
                        "pending",
                        "server:superseded-bridge",
                        now,
                    ),
                )
        # Env recovery / status transition: when the env flips between online and
        # offline/degraded, bound agents' derived status (offline ↔ available/online)
        # changes too. Invalidate their live-status cache so the transition shows
        # immediately rather than after the ~90s env window / 60s sweep.
        prior_status = str((existing["status"] if existing else "") or "").strip().lower()
        # Env-down is DERIVED from staleness and never writes environments.status, so on
        # recovery prior_status == requested_status == 'online' and the stored-column
        # check below is skipped — leaving bound agents cached 'offline' up to the ~180s
        # horizon (bughunt 2026-07-03). Also invalidate when the env was EFFECTIVELY
        # offline (stale last_seen) before this heartbeat, regardless of the stored column.
        _env_offline_seconds = max(30, int((await _load_settings(db)).get("environment_offline_seconds", 90) or 90))
        prior_effective = _environment_effective_status(existing, offline_seconds=_env_offline_seconds) if existing else "offline"
        if existing and (prior_status != requested_status or prior_effective == "offline"):
            bound_rows = await (await db.execute(
                "SELECT DISTINCT agent_id FROM agent_sessions WHERE environment_id = ?",
                (env_id,),
            )).fetchall()
            for bound in bound_rows:
                bound_agent = str(bound["agent_id"] or "").strip()
                if bound_agent:
                    await _invalidate_agent_live_state(db, bound_agent)
        await db.commit()
        row_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (env_id,))
        row = await row_cursor.fetchone()
        environment = _environment_record_to_dict(row)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("environment_heartbeat", {"environmentId": env_id, "bridgeId": req.bridgeId or ""})
        return {"ok": True, "environment": environment}
    finally:
        await db.close()


@router.patch("/environments/{environment_id:path}/roots")
async def update_environment_roots(environment_id: str, req: EnvironmentRootsUpdate, request: Request):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
        env = await cursor.fetchone()
        if not env:
            raise HTTPException(404, "Environment not found")
        now = _now()
        metadata = _json_loads_or(env["metadata"], {})
        if req.resetToBridgeAdvertised:
            roots = _normalize_roots(metadata.get("advertisedCwdRoots") or _json_loads_or(env["cwd_roots"], []))
            next_metadata = {k: v for k, v in metadata.items() if k not in {"manualRoots", "manualRootsUpdatedAt", "manualRootsUpdatedBy"}}
            next_metadata["manualRoots"] = False
            next_metadata["manualRootsResetAt"] = now
            next_metadata["manualRootsResetBy"] = req.requestedBy or "dashboard"
        else:
            roots = _normalize_roots(req.roots or [])
            if not roots:
                raise HTTPException(400, "At least one root is required. Use resetToBridgeAdvertised to return to bridge-advertised roots.")
            next_metadata = {
                **metadata,
                "manualRoots": True,
                "manualRootsUpdatedAt": now,
                "manualRootsUpdatedBy": req.requestedBy or "dashboard",
                "previousCwdRoots": _json_loads_or(env["cwd_roots"], []),
            }
        await db.execute(
            """
            UPDATE environments
            SET cwd_roots = ?,
                metadata = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (json.dumps(roots), json.dumps(next_metadata), now, environment_id),
        )
        await db.commit()
        row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))).fetchone()
        environment = _environment_record_to_dict(row)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("environment_roots_updated", {"environmentId": environment_id})
        return {"ok": True, "environment": environment}
    finally:
        await db.close()


# ─── Usage / Quota ───────────────────────────────────────────────────────────
# Per-pool subscription quota snapshots POSTed by the env-bridge collector and read
# by the dashboards + comms_usage. In-memory only (single-worker invariant) — see
# service/usage_cache.py and docs/superpowers/specs/2026-06-26-usage-quota-stats-design.md.

@router.post("/usage")
async def post_usage(request: Request):
    body = await request.json()
    source_id = str((body or {}).get("source_id") or "").strip()
    if not source_id:
        raise HTTPException(400, "source_id is required")
    payload = dict(body)
    payload["updated_at"] = _now()
    usage_set(source_id, payload)
    return {"ok": True, "source_id": source_id}


_OPENAI_POOL_TTL_SECONDS = 120.0
_OPENAI_POOL_CACHE: dict[str, Any] = {"at": 0.0, "pool": None}


@router.get("/usage")
async def get_usage():
    """Usage pools — collected BY THE SERVICE for OpenAI, so a fix costs no agent restart.

    The collector used to live only in the environment bridge, so every quota fix required
    restarting it — which cycles the operator's managed agents. Quota is a file read plus one HTTP
    GET; it has no business costing a restart. Bridge posts are still accepted (other hosts), but
    a fresh service-side reading wins.
    """
    pools = usage_all()
    try:
        now = time.monotonic()
        if now - float(_OPENAI_POOL_CACHE["at"] or 0) > _OPENAI_POOL_TTL_SECONDS:
            fresh = await collect_openai_pool()
            _OPENAI_POOL_CACHE["at"] = now
            _OPENAI_POOL_CACHE["pool"] = fresh
        fresh = _OPENAI_POOL_CACHE["pool"]
        if fresh:
            fresh = dict(fresh)
            fresh["updated_at"] = _now()
            fresh["stale"] = False
            pools = [p for p in pools if p.get("source_id") != fresh["source_id"]] + [fresh]
    except Exception:
        logger.debug("service-side OpenAI usage collection failed; keeping bridge-posted pool", exc_info=True)
    return {"pools": pools}


@router.post("/usage/consumption")
async def post_usage_consumption(request: Request):
    body = await request.json()
    rows = (body or {}).get("rows") or []
    consumption_set(rows)
    return {"ok": True, "count": len(rows)}


@router.get("/usage/consumption")
async def get_usage_consumption():
    return consumption_summary()


@router.patch("/agents/{agent_id}/usage-source")
async def patch_usage_source(agent_id: str, request: Request):
    """Operator override of an agent's quota-pool binding. Empty value clears the
    override, reverting to the runtime-derived source."""
    body = await request.json()
    source = str((body or {}).get("usageSource") or "").strip()
    db = await get_db()
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT runtime_config FROM agents WHERE id = ?", (agent_id,))
        row = await cursor.fetchone()
        if not row:
            await db.rollback()
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        rc = _json_loads_or(row["runtime_config"], {})
        if not isinstance(rc, dict):
            rc = {}
        if source:
            rc["usageSource"] = source
        else:
            rc.pop("usageSource", None)
        await db.execute("UPDATE agents SET runtime_config = ? WHERE id = ?", (json.dumps(rc), agent_id))
        await db.commit()
        return {"ok": True, "agentId": agent_id, "usageSource": source}
    finally:
        await db.close()


# ─── Spawn Requests And Sessions ─────────────────────────────────────────────

@router.get("/spawn-requests")
async def list_spawn_requests(
    request: Request,
    status: Optional[str] = None,
    environmentId: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
):
    db = await get_db()
    try:
        # Read-path-write fix (2026-06-29): these two WRITE repairs used to run on EVERY dashboard
        # poll of this GET endpoint (~every 15s), opening write transactions that contended with all
        # concurrent reads — the #1 SLOW-REQ source and a "database is locked" contributor. They now
        # run in the 60s reconcile loop instead; this endpoint is a pure read.
        where = []
        params: list[Any] = []
        if status:
            where.append("sr.status = ?")
            params.append(status)
        if environmentId:
            where.append("sr.environment_id = ?")
            params.append(environmentId)
        where_sql = "WHERE " + " AND ".join(where) if where else ""
        cursor = await db.execute(
            f"""
            SELECT sr.*, ss.id AS spec_row_id
            FROM spawn_requests sr
            LEFT JOIN spawn_specs ss ON ss.id = sr.spawn_spec_id
            {where_sql}
            ORDER BY sr.created_at DESC
            LIMIT ?
            """,
            (*params, limit),
        )
        rows = await cursor.fetchall()
        result = []
        for row in rows:
            spec_cursor = await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (row["spawn_spec_id"],))
            spec_row = await spec_cursor.fetchone()
            result.append(_spawn_request_to_dict(row, _spawn_spec_to_dict(spec_row) if spec_row else None))
        return {"ok": True, "spawnRequests": result}
    finally:
        await db.close()


@router.post("/environments/{environment_id:path}/control")
async def control_environment(environment_id: str, req: EnvironmentControlRequest, request: Request):
    action = str(req.action or "").strip().lower()
    if action not in {"stop", "forget"}:
        raise HTTPException(400, "Environment control action must be stop or forget")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
        env = await cursor.fetchone()
        if not env:
            raise HTTPException(404, "Environment not found")
        now = _now()
        if action == "forget":
            await db.execute("DELETE FROM environment_controls WHERE environment_id = ?", (environment_id,))
            await db.execute(
                """
                UPDATE environments
                SET status = 'forgotten',
                    bridge_id = '',
                    bridge_version = '',
                    runtimes = '[]',
                    metadata = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (json.dumps({**_json_loads_or(env["metadata"], {}), "forgottenAt": now, "forgottenBy": req.requestedBy or "dashboard"}), now, environment_id),
            )
            await db.commit()
            ws = await _get_ws(request)
            if ws: await ws.broadcast("environment_forgotten", {"environmentId": environment_id})
            return {"ok": True, "action": action, "environmentId": environment_id}

        control_id = f"envctl-{uuid.uuid4().hex}"
        await db.execute(
            """
            INSERT INTO environment_controls (
                id, environment_id, bridge_id, machine_id, action, status, requested_by, requested_at
            ) VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                control_id,
                environment_id,
                env["bridge_id"] or "",
                env["machine_id"] or "",
                action,
                "pending",
                req.requestedBy or "dashboard",
                now,
            ),
        )
        await db.execute("UPDATE environments SET status = ? WHERE id = ?", ("disabled", environment_id))
        await db.execute(
            """
            UPDATE agent_sessions
            SET status = 'lost',
                ended_at = COALESCE(ended_at, ?),
                last_seen = ?
            WHERE environment_id = ?
              AND status IN ('starting', 'running', 'recovering', 'restarting')
            """,
            (now, now, environment_id),
        )
        await db.execute(
            """
            UPDATE agents
            SET status = CASE WHEN status = 'stopped' THEN status ELSE 'offline' END,
                launch_mode = 'none',
                runtime_state = '{}',
                last_seen = ?
            WHERE id IN (SELECT DISTINCT agent_id FROM agent_sessions WHERE environment_id = ?)
            """,
            (now, environment_id),
        )
        # `offline` is not a manual-status short-circuit, so the live-status cache
        # would otherwise keep serving the old status for these bound agents until
        # the 60s sweep. Invalidate each so the disable reflects immediately.
        bound_rows = await (await db.execute(
            "SELECT DISTINCT agent_id FROM agent_sessions WHERE environment_id = ?",
            (environment_id,),
        )).fetchall()
        for bound in bound_rows:
            bound_agent = str(bound["agent_id"] or "").strip()
            if bound_agent:
                await _invalidate_agent_live_state(db, bound_agent)
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("environment_control_requested", {"environmentId": environment_id, "action": action})
        return {"ok": True, "controlId": control_id, "action": action, "environmentId": environment_id}
    finally:
        await db.close()


@router.post("/environments/controls/claim")
async def claim_environment_control(req: EnvironmentControlClaim):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Wait only on the
    # exact "nothing pending" shape; a claimed control (has controlId) returns at once.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_environment_control_once(req),
        lambda r: r.get("control") is None and "controlId" not in r,
        scope="env-control",
        fallback_s=3.0,
        lock_result={"ok": True, "control": None},
    )


async def _claim_environment_control_once(req: EnvironmentControlClaim):
    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        row = None
        while True:
            cursor = await db.execute(
                """
                SELECT *
                FROM environment_controls
                WHERE environment_id = ?
                  AND status = 'pending'
                  AND (bridge_id = '' OR bridge_id = ?)
                ORDER BY requested_at ASC
                LIMIT 1
                """,
                (req.environmentId, req.bridgeId),
            )
            candidate = await cursor.fetchone()
            if not candidate:
                return {"ok": True, "control": None}
            env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (req.environmentId,))
            env = await env_cursor.fetchone()
            env_bridge_id = str((env["bridge_id"] if env else "") or "").strip()
            metadata = _json_loads_or(env["metadata"], {}) if env else {}
            bridge_started_at = metadata.get("bridgeStartedAt") or ""
            claimer_is_current_owner = bool(env_bridge_id) and env_bridge_id == req.bridgeId
            is_supersede_stop = (
                candidate["action"] == "stop"
                and str(candidate["requested_by"] or "") == "server:superseded-bridge"
            )
            requested_before_bridge_start = (
                _iso_to_epoch(candidate["requested_at"]) > 0
                and _iso_to_epoch(bridge_started_at) > 0
                and _iso_to_epoch(candidate["requested_at"]) < _iso_to_epoch(bridge_started_at)
            )
            # Void a stop the CURRENT env owner must never honor:
            #   1. A `server:superseded-bridge` stop that targets the current owner is
            #      self-contradictory — a bridge cannot be both the live owner AND a
            #      superseded predecessor. This is the race that self-terminated
            #      freshly-registered env bridges (2026-07-03): the supersede-stop was
            #      created at/after the bridge became current, so the timestamp guard
            #      (case 2) missed it and the current owner claimed its own stop and
            #      exited. 99 such controls had accumulated for a single env.
            #   2. Any stop requested BEFORE this bridge started — it predates this
            #      incarnation (the original stale guard).
            # An OPERATOR env-stop for the current owner (requested_by != superseded,
            # fresh timestamp) matches neither and correctly stops the bridge.
            if candidate["action"] == "stop" and claimer_is_current_owner and (
                is_supersede_stop or requested_before_bridge_start
            ):
                now = _now()
                reason = (
                    "superseded-bridge stop targeted the current live owner"
                    if is_supersede_stop
                    else f'requested before bridge "{req.bridgeId}" started'
                )
                await db.execute(
                    "UPDATE environment_controls SET status = 'failed', handled_at = ?, error = ? WHERE id = ? AND status = 'pending'",
                    (
                        now,
                        f"Stale stop control ignored: {reason}.",
                        candidate["id"],
                    ),
                )
                await db.commit()
                continue
            row = candidate
            break
        now = _now()
        await db.execute(
            "UPDATE environment_controls SET status = 'claimed', machine_id = ?, claimed_at = ? WHERE id = ? AND status = 'pending'",
            (req.machineId or "", now, row["id"]),
        )
        await db.commit()
        return {
            "ok": True,
            "control": {
                "id": row["id"],
                "environmentId": row["environment_id"],
                "bridgeId": row["bridge_id"] or "",
                "action": row["action"],
                "requestedBy": row["requested_by"] or "",
                "requestedAt": row["requested_at"] or "",
                "currentEnvironment": _environment_record_to_dict(env) if env else None,
            },
        }
    finally:
        await db.close()


@router.patch("/environments/controls/{control_id}")
async def update_environment_control(control_id: str, req: EnvironmentControlUpdate, request: Request):
    status = str(req.status or "").strip().lower()
    if status not in {"completed", "failed"}:
        raise HTTPException(400, "Environment control status must be completed or failed")
    db = await get_db()
    try:
        now = _now()
        await db.execute(
            "UPDATE environment_controls SET status = ?, handled_at = ?, error = ? WHERE id = ?",
            (status, now, req.error or "", control_id),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("environment_control_updated", {"controlId": control_id, "status": status})
        return {"ok": True, "controlId": control_id, "status": status}
    finally:
        await db.close()


@router.post("/spawn-requests")
async def create_spawn_request(req: SpawnRequestCreate, request: Request):
    validate_name(req.agentId, "agent ID")
    normalized_runtime = _normalize_runtime(req.runtime)
    mode = str(req.mode or "managed-warm").strip()
    if mode not in _SPAWN_MODES:
        raise HTTPException(400, f'Unsupported spawn mode "{mode}"')

    db = await get_db()
    try:
        env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (req.environmentId,))
        env_row = await env_cursor.fetchone()
        if not env_row:
            raise HTTPException(404, f'Environment "{req.environmentId}" not found')
        environment = _environment_record_to_dict(env_row)
        if str(environment.get("status") or "").lower() != "online":
            raise HTTPException(409, f'Environment "{req.environmentId}" is {environment.get("status") or "unknown"}; restart its bridge before spawning.')
        runtime_capability = _runtime_capability_for_environment(environment, normalized_runtime)
        if not runtime_capability:
            raise HTTPException(400, f'Environment "{req.environmentId}" does not advertise runtime "{normalized_runtime}"')
        workspace = _normalize_workspace_for_environment(environment, req.workspace or "")
        workspace_root = _workspace_root_for(environment, workspace)
        if not workspace and workspace_root:
            workspace = workspace_root
        settings = await _load_settings(db)
        model = str(req.model or "").strip()
        if not model:
            if normalized_runtime == "codex":
                model = str(settings.get("managed_codex_model", DEFAULT_SETTINGS["managed_codex_model"])).strip()
            elif normalized_runtime == "claude-code":
                model = str(settings.get("managed_claude_model", DEFAULT_SETTINGS["managed_claude_model"])).strip()
            elif normalized_runtime == "pi":
                model = str(settings.get("managed_pi_model", DEFAULT_SETTINGS["managed_pi_model"])).strip()
        runtime_config = req.runtimeConfig or {}
        if normalized_runtime == "codex" and not str(runtime_config.get("effort") or "").strip():
            runtime_config = {**runtime_config, "effort": str(settings.get("managed_codex_effort") or DEFAULT_SETTINGS["managed_codex_effort"]).strip()}
        elif normalized_runtime == "claude-code" and not str(runtime_config.get("effort") or "").strip():
            runtime_config = {**runtime_config, "effort": str(settings.get("managed_claude_effort") or DEFAULT_SETTINGS["managed_claude_effort"]).strip()}
        elif normalized_runtime == "pi" and not str(runtime_config.get("effort") or runtime_config.get("thinking") or "").strip():
            pi_effort = str(settings.get("managed_pi_effort") or DEFAULT_SETTINGS["managed_pi_effort"]).strip()
            if pi_effort:
                runtime_config = {**runtime_config, "effort": pi_effort}
        metadata = req.metadata or {}
        if runtime_config:
            metadata = {**metadata, "runtimeConfig": runtime_config}

        now = _now()
        spec_id = f"spec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        request_id = f"spawn_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        await db.execute(
            """
            INSERT INTO spawn_specs (
                id, agent_id, environment_id, runtime, workspace, model, profile, mode,
                system_prompt, standing_instructions, env_vars, channel_ids, budget_policy,
                context_policy, restart_policy, metadata, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                spec_id,
                req.agentId,
                req.environmentId,
                normalized_runtime,
                workspace,
                model,
                req.profile or "",
                mode,
                req.systemPrompt or "",
                req.instructions or "",
                json.dumps(req.envVars or {}),
                json.dumps(req.channelIds or []),
                json.dumps(req.budgetPolicy or {}),
                json.dumps(req.contextPolicy or {}),
                json.dumps(req.restartPolicy or {}),
                json.dumps(metadata),
                now,
                now,
            ),
        )
        await db.execute(
            """
            INSERT INTO spawn_requests (
                id, spawn_spec_id, created_by, environment_id, agent_id, role, name, runtime,
                workspace, workspace_root, initial_message, priority, subject, mode,
                resume_policy, status, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                request_id,
                spec_id,
                req.createdBy or "dashboard",
                req.environmentId,
                req.agentId,
                req.role or "coder",
                req.name or req.agentId,
                normalized_runtime,
                workspace,
                workspace_root,
                req.initialMessage or "",
                req.priority or "normal",
                req.subject or "",
                mode,
                req.resumePolicy or "native_first",
                "queued",
                now,
                now,
            ),
        )
        await db.commit()
        row = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (request_id,))).fetchone()
        spec = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (spec_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("spawn_request_created", {"spawnRequestId": request_id, "environmentId": req.environmentId})
        return {"ok": True, "spawnRequest": _spawn_request_to_dict(row, _spawn_spec_to_dict(spec))}
    finally:
        await db.close()


@router.post("/spawn-requests/claim")
async def claim_spawn_request(req: SpawnRequestClaim, request: Request):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Wait only when there
    # is nothing to spawn; a claimed request OR a blockedBy directive returns immediately.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_spawn_request_once(req, request),
        lambda r: r.get("spawnRequest") is None and not r.get("blockedBy") and "spawnRequest" in r,
        scope="spawn",
        fallback_s=3.0,
        is_disconnected=request.is_disconnected,
        lock_result={"ok": True, "spawnRequest": None},
    )


async def _claim_spawn_request_once(req: SpawnRequestClaim, request: Request):
    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        await db.execute("BEGIN IMMEDIATE")
        env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (req.environmentId,))
        env_row = await env_cursor.fetchone()
        if not env_row:
            await db.rollback()
            raise HTTPException(404, f'Environment "{req.environmentId}" not found')
        env_bridge_id = str(env_row["bridge_id"] or "").strip()
        if env_bridge_id and env_bridge_id != str(req.bridgeId or "").strip():
            await db.commit()
            return {
                "ok": True,
                "spawnRequest": None,
                "blockedBy": {
                    "reason": "bridge_not_current",
                    "environmentId": req.environmentId,
                    "bridgeId": req.bridgeId,
                    "currentBridgeId": env_bridge_id,
                },
            }

        row_cursor = await db.execute(
            """
            SELECT *
            FROM spawn_requests
            WHERE environment_id = ? AND status = 'queued'
            ORDER BY created_at ASC
            LIMIT 1
            """,
            (req.environmentId,),
        )
        row = await row_cursor.fetchone()
        if not row:
            await db.commit()
            return {"ok": True, "spawnRequest": None}

        claimed_at = _now()
        await db.execute(
            """
            UPDATE spawn_requests
            SET status = 'claimed', claimed_by_bridge_id = ?, claim_machine_id = ?,
                claimed_at = ?, updated_at = ?
            WHERE id = ? AND status = 'queued'
            """,
            (req.bridgeId, req.machineId or "", claimed_at, claimed_at, row["id"]),
        )
        await db.execute(
            "UPDATE environments SET last_seen = ? WHERE id = ?",
            (claimed_at, req.environmentId),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (row["id"],))).fetchone()
        spec_row = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (updated["spawn_spec_id"],))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("spawn_request_claimed", {"spawnRequestId": row["id"], "environmentId": req.environmentId})
        return {"ok": True, "spawnRequest": _spawn_request_to_dict(updated, _spawn_spec_to_dict(spec_row) if spec_row else None)}
    finally:
        await db.close()


@router.patch("/spawn-requests/{spawn_request_id}")
async def update_spawn_request(spawn_request_id: str, req: SpawnRequestUpdate, request: Request):
    status_value = str(req.status or "").strip().lower()
    if status_value not in {"claimed", "starting", "running", "failed", "cancelled"}:
        raise HTTPException(400, f'Unsupported spawn request status "{req.status}"')
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f'Spawn request "{spawn_request_id}" not found')
        current_status = str(row["status"] or "").strip().lower()
        if current_status in {"failed", "cancelled"} and status_value != current_status:
            raise HTTPException(
                409,
                f'Spawn request "{spawn_request_id}" is already {current_status}; late bridge update "{status_value}" was ignored.',
            )
        if req.bridgeId and row["claimed_by_bridge_id"] and row["claimed_by_bridge_id"] != req.bridgeId:
            raise HTTPException(409, f'Spawn request "{spawn_request_id}" is claimed by another bridge')

        now = _now()
        session_id = row["session_id"] or ""
        finished_at = row["finished_at"]
        started_at = row["started_at"]
        if status_value == "starting" and not started_at:
            started_at = now
        if status_value in _SPAWN_TERMINAL_STATUSES:
            finished_at = now if status_value in {"failed", "cancelled"} else finished_at

        spec_row = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (row["spawn_spec_id"],))).fetchone()
        if not spec_row:
            raise HTTPException(500, f'Spawn spec "{row["spawn_spec_id"]}" missing')

        runtime_state = req.runtimeState or {}
        if req.bridgeId:
            runtime_state = {**runtime_state, "bridgeInstanceId": req.bridgeId}

        if status_value == "running":
            session_id = session_id or f"sess_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            effective_session_handle = req.sessionHandle or row["session_handle"] or ""
            if effective_session_handle:
                runtime_state = _runtime_state_with_handle(row["runtime"], runtime_state, effective_session_handle)
            spec_metadata = _json_loads_or(spec_row["metadata"], {})
            runtime_config = spec_metadata.get("runtimeConfig") if isinstance(spec_metadata, dict) else {}
            if not isinstance(runtime_config, dict):
                runtime_config = {}
            agent_capabilities = _default_capabilities_for(row["runtime"], "managed", effective_session_handle, runtime_config)
            await db.execute(
                """
                INSERT INTO agents (
                    id, role, name, cwd, model, description, instructions, status, status_note,
                    runtime, machine_id, launch_mode, session_mode, session_handle, managed_by,
                    capabilities, runtime_config, runtime_state, registered_at, last_seen
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    role = excluded.role,
                    name = excluded.name,
                    cwd = excluded.cwd,
                    model = excluded.model,
                    instructions = excluded.instructions,
                    status = excluded.status,
                    runtime = excluded.runtime,
                    machine_id = excluded.machine_id,
                    launch_mode = excluded.launch_mode,
                    session_mode = excluded.session_mode,
                    session_handle = excluded.session_handle,
                    managed_by = excluded.managed_by,
                    capabilities = excluded.capabilities,
                    runtime_config = excluded.runtime_config,
                    runtime_state = excluded.runtime_state,
                    last_seen = excluded.last_seen
                """,
                (
                    row["agent_id"],
                    row["role"] or "coder",
                    row["name"] or row["agent_id"],
                    row["workspace"] or "",
                    spec_row["model"] or "",
                    "",
                    spec_row["standing_instructions"] or "",
                    "idle",
                    "",
                    row["runtime"],
                    row["claim_machine_id"] or "",
                    "managed",
                    "managed",
                    effective_session_handle,
                    row["created_by"] or "dashboard",
                    json.dumps(agent_capabilities),
                    json.dumps(runtime_config),
                    json.dumps(runtime_state),
                    now,
                    now,
                ),
            )
            await db.execute(
                """
                INSERT OR REPLACE INTO bridge_instances (
                    id, agent_id, machine_id, runtime, session_mode, registered_at, last_seen, superseded_by, superseded_at
                ) VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (
                    req.bridgeId or row["claimed_by_bridge_id"] or "",
                    row["agent_id"],
                    row["claim_machine_id"] or "",
                    row["runtime"],
                    "managed",
                    now,
                    now,
                    "",
                    None,
                ),
            )
            # UPSERT, not INSERT OR REPLACE (bughunt 2026-07-03, HIGH): a duplicate/retried
            # 'running' PATCH (routine on the slow 9p/WSL host, where the bridge marks all
            # PATCHes retriable) re-ran this block. INSERT OR REPLACE DELETES the existing
            # row on the reused session_id, and foreign_keys=ON then CASCADE-dropped the
            # live terminal_sessions + terminal_events + pending terminal_controls — the
            # dashboard showed "Console not started" for a live PTY and queued keystrokes/
            # Stop were lost. ON CONFLICT DO UPDATE omits terminal_id/terminal_status so a
            # console bound between PATCHes survives (mirrors the resident path ~15051).
            await db.execute(
                """
                INSERT INTO agent_sessions (
                    id, agent_id, environment_id, runtime, workspace, mode,
                    owner_mode, owner_bridge_id, terminal_id, terminal_status, terminal_command, terminal_workspace,
                    process_id, session_handle,
                    app_server_url, spawn_spec_id, spawn_request_id, capabilities, telemetry, status,
                    started_at, last_seen, ended_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET
                    runtime = excluded.runtime,
                    workspace = excluded.workspace,
                    mode = excluded.mode,
                    owner_mode = excluded.owner_mode,
                    owner_bridge_id = excluded.owner_bridge_id,
                    process_id = excluded.process_id,
                    session_handle = excluded.session_handle,
                    app_server_url = excluded.app_server_url,
                    capabilities = excluded.capabilities,
                    telemetry = excluded.telemetry,
                    status = 'running',
                    last_seen = excluded.last_seen,
                    ended_at = NULL
                """,
                (
                    session_id,
                    row["agent_id"],
                    row["environment_id"],
                    row["runtime"],
                    row["workspace"] or "",
                    row["mode"] or "managed-warm",
                    "managed",
                    req.bridgeId or row["claimed_by_bridge_id"] or "",
                    "",
                    "",
                    "",
                    "",
                    req.processId or "",
                    effective_session_handle,
                    "",
                    row["spawn_spec_id"],
                    row["id"],
                    json.dumps(req.capabilities or {"persistent": True, "bridgeResume": True}),
                    json.dumps(req.telemetry or {}),
                    "running",
                    started_at or now,
                    now,
                    None,
                ),
            )
            # Migrate a live terminal orphaned by this rotation (operator-reported
            # 2026-05-31, sc-architect). A managed respawn's bridge can create the
            # visible-TUI/console terminal a few seconds BEFORE this running
            # transition mints the new session, so the live terminal stays bound to
            # the prior (about-to-be-ended) session and the new running session gets
            # terminal_id=''. The dashboard then shows "Console not started" while
            # the real TUI is alive — and the live terminal row hangs off an ended
            # session, so the FK ON DELETE CASCADE could later drop a running TUI's
            # tracking. Re-point this agent's freshest LIVE, same-bridge terminal
            # onto the new session BEFORE ending the prior sessions.
            #
            # BOUNDED BY THIS SPAWN'S OWN AGE (2026-08-03). "A few seconds BEFORE this
            # transition" was the intent but never a constraint, so the same-bridge match also
            # adopted the PREVIOUS generation's terminal — and on a Restart that is precisely
            # the terminal being killed. Live on project-e-manager: the adopted terminal predated its
            # spawn request by 10h16m, the restart's own stop landed one second later, and
            # _close_active_terminal_runs_for_terminal (which keys on the CURRENT session's
            # terminal) then failed the replacement's queued brief. Every dashboard Restart
            # destroyed the brief it was created to deliver, the spawn died on "Initial brief
            # failed", and the reaper killed the leftover sidecar as a headless orphan.
            #
            # A terminal this respawn produced cannot predate the spawn request that ordered
            # it, so that is the bound: same clock (_now() on both inserts), and it still
            # admits the whole legitimate window — bridge claims, creates the terminal, then
            # PATCHes running. COALESCE keeps a row with no created_at migrating as before
            # rather than silently disabling the rescue.
            migrate_bridge_id = req.bridgeId or row["claimed_by_bridge_id"] or ""
            if migrate_bridge_id:
                live_terminal = await (await db.execute(
                    """
                    SELECT id, status, command, workspace, session_id FROM terminal_sessions
                    WHERE agent_id = ?
                      AND bridge_id = ?
                      AND id NOT LIKE 'vterm_%'
                      AND status IN ('starting', 'attached', 'running', 'active', 'idle', 'recovering')
                      AND datetime(COALESCE(NULLIF(created_at, ''), '1970-01-01'))
                          >= datetime(COALESCE(NULLIF(?, ''), '1970-01-01'))
                    ORDER BY datetime(COALESCE(updated_at, created_at, '1970-01-01')) DESC, rowid DESC
                    LIMIT 1
                    """,
                    (row["agent_id"], migrate_bridge_id, row["created_at"]),
                )).fetchone()
                if live_terminal and str(live_terminal["session_id"] or "") != session_id:
                    await db.execute(
                        "UPDATE terminal_sessions SET session_id = ? WHERE id = ?",
                        (session_id, live_terminal["id"]),
                    )
                    await db.execute(
                        """
                        UPDATE agent_sessions
                        SET terminal_id = ?, terminal_status = ?,
                            terminal_command = ?, terminal_workspace = ?,
                            -- Binding a LIVE terminal is the authoritative "backing (re)started"
                            -- event: promote a dead-state denorm back to running, else the row
                            -- keeps the PREVIOUS backing's 'stopped' and the Console label reads
                            -- "Console stopped" for a live attached terminal forever (cms-manager,
                            -- 2026-06-10; the display deriver deliberately never promotes).
                            status = CASE WHEN status IN ('stopped','ended','failed','lost','cancelled','completed')
                                          THEN 'running' ELSE status END,
                            ended_at = CASE WHEN status IN ('stopped','ended','failed','lost','cancelled','completed')
                                            THEN NULL ELSE ended_at END
                        WHERE id = ?
                        """,
                        (
                            live_terminal["id"],
                            live_terminal["status"] or "",
                            live_terminal["command"] or "",
                            live_terminal["workspace"] or "",
                            session_id,
                        ),
                    )
            await db.execute(
                """
                UPDATE agent_sessions
                SET status = 'ended',
                    ended_at = COALESCE(NULLIF(ended_at, ''), ?),
                    last_seen = COALESCE(NULLIF(ended_at, ''), NULLIF(last_seen, ''), ?)
                WHERE agent_id = ?
                  AND id != ?
                  AND status IN ('starting', 'running', 'recovering', 'restarting')
                """,
                (now, now, row["agent_id"], session_id),
            )
            if row["status"] != "running" and str(row["initial_message"] or "").strip():
                settings_for_runs = await _load_settings(db)
                runs = await _create_dispatch_runs(
                    db,
                    [row["agent_id"]],
                    from_agent=row["created_by"] or "dashboard",
                    message_type="request",
                    subject=row["subject"] or f"Spawn {row['agent_id']}",
                    body=row["initial_message"],
                    priority=row["priority"] or "normal",
                    in_reply_to=None,
                    dispatch_mode="start_if_possible",
                    execution_mode=(
                        "channel"
                        if _managed_via_wrapper_for_runtime(settings_for_runs, row["runtime"] or "")
                        else "managed"
                    ),
                    requested_runtime=row["runtime"],
                    message_id=None,
                    require_reply=True,
                )
                # Spawn-time initial-message dispatches for managed claude
                # must honor insert_messages_via_console=false (the channel-
                # route default). Deep-test caught this earlier — without
                # the helper here e2e-test-claude's initial run stayed
                # execution_mode='managed' and claude-channel.js never
                # claimed it.
                await _apply_channel_routing_to_claude_runs(db, runs, settings_for_runs)
                for run in runs:
                    _wake_agent(run["targetAgentId"])

            # Slices 1/2/4 (architectural): when managed_terminal_backing
            # is enabled, proactively launch the wrapper PTY for this
            # newly-registered managed agent. The wrapper stays alive
            # across dispatches; subsequent sends reuse it via slice 3's
            # console-attach reuse + the existing
            # _active_terminal_for_agent lookup in
            # _ensure_managed_pty_for_dispatch. Operator-visible win: no
            # "console pops up when I send" — the console pre-exists by
            # the time the first dispatch arrives. Best-effort: a
            # wrapper-launch failure here does NOT fail the spawn-request
            # running transition (the dispatch path's lazy spawn is the
            # fallback).
            settings_for_pty = await _load_settings(db)
            _is_claude_managed = _normalize_runtime(row["runtime"]) == "claude-code"
            _eager_flag = bool(settings_for_pty.get("managed_pty_eager_spawn", DEFAULT_SETTINGS["managed_pty_eager_spawn"]))
            # When insert_messages_via_console=false (the default), managed
            # claude needs a wrapper PTY hosting claude-aify so its
            # claude-channel.js child polls /dispatch/claim for this
            # specific agent. Without it, channel dispatches sit queued
            # forever (originally observed in run_1779309370301).
            _claude_needs_wrapper = _is_claude_managed and not _insert_messages_via_console(settings_for_pty)
            # Unified-backing refactor 2026-05-24: when this runtime is
            # wrapper-backed, the wrapper PTY MUST pre-exist by spawn-request
            # running transition — otherwise nothing claims dispatches (the
            # main bridge dispatch loop drops 'managed' from supportedExecutionModes
            # for this runtime, and the wrapper's child bridge doesn't exist
            # until the PTY launches).
            _wrapper_backed = _managed_via_wrapper_for_runtime(settings_for_pty, row["runtime"] or "")
            if _managed_terminal_backing_enabled(settings_for_pty) and (_eager_flag or _claude_needs_wrapper or _wrapper_backed):
                try:
                    await _ensure_managed_pty_for_dispatch(
                        db,
                        row["agent_id"],
                        runtime=row["runtime"],
                        settings=settings_for_pty,
                        requested_by="spawn-request",
                        # Scope adoption to THIS spawn's session. Without it a restart adopts the
                        # outgoing worker's terminal — which is killed two seconds later — and the
                        # agent ends up `running` with no worker at all. Reproduced live.
                        for_session_id=str(row["session_id"] or ""),
                    )
                except Exception as exc:
                    # The dispatch path's lazy spawn is still the fallback — this must never fail a
                    # spawn-request transition. But it must not be SILENT either: a bare `pass` here
                    # hid an AttributeError of mine for two live restarts, during which the operator
                    # saw an agent with no worker and the logs said nothing at all. A best-effort
                    # step that fails invisibly is indistinguishable from one that had nothing to do.
                    logger.warning(
                        "eager managed PTY for %s failed (%s: %s); falling back to lazy spawn on dispatch",
                        row["agent_id"], type(exc).__name__, exc,
                    )

        # TOCTOU guard (bughunt 2026-07-03): the status check above read `current_status`
        # ONCE; between that read and this write a concurrent operator Stop/CLI-takeover
        # can commit status='cancelled'. Without a WHERE guard this write would clobber it
        # back to 'running' AFTER the PTY was already spawned — silently losing the Stop and
        # leaving a live zombie worker. Make the write CONDITIONAL on the row not already
        # being terminal; a 0-rowcount means a concurrent finalize won, so we return that
        # real state instead of the phantom success (and skip the running/registered casts).
        upd = await db.execute(
            """
            UPDATE spawn_requests
            SET status = ?, process_id = ?, session_handle = ?, session_id = ?, error = ?,
                updated_at = ?, started_at = ?, finished_at = ?
            WHERE id = ? AND status NOT IN ('cancelled', 'failed')
            """,
            (
                status_value,
                req.processId or row["process_id"] or "",
                req.sessionHandle or row["session_handle"] or "",
                session_id,
                req.error or "",
                now,
                started_at,
                finished_at,
                spawn_request_id,
            ),
        )
        await db.commit()
        if (upd.rowcount or 0) == 0 and status_value not in {"cancelled", "failed"}:
            # A concurrent Stop/fail finalized the row first — honor it, don't resurrect.
            concurrent = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))).fetchone()
            concurrent_status = str((concurrent["status"] if concurrent else "") or "").strip().lower()
            if concurrent_status in {"cancelled", "failed"}:
                raise HTTPException(
                    409,
                    f'Spawn request "{spawn_request_id}" was concurrently {concurrent_status}; the "{status_value}" update was dropped to avoid resurrecting a stopped worker.',
                )
        updated = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (spawn_request_id,))).fetchone()
        updated_spec = await (await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (updated["spawn_spec_id"],))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("spawn_request_updated", {"spawnRequestId": spawn_request_id, "status": status_value})
            if status_value == "running":
                await ws.broadcast("agent_registered", {"agentId": row["agent_id"], "runtime": row["runtime"], "sessionMode": "managed"})
                if row["status"] != "running" and str(row["initial_message"] or "").strip():
                    await ws.broadcast("dispatch_queued", {"targetAgentId": row["agent_id"]})
        return {"ok": True, "spawnRequest": _spawn_request_to_dict(updated, _spawn_spec_to_dict(updated_spec) if updated_spec else None)}
    finally:
        await db.close()


@router.get("/sessions")
async def list_sessions(
    request: Request,
    agentId: Optional[str] = None,
    environmentId: Optional[str] = None,
    limit: int = Query(100, ge=1, le=500),
    includeEnded: bool = Query(
        False,
        description="Include TERMINAL (ended/stopped/failed/lost/cancelled/completed) sessions. "
                    "Off by default: this endpoint lists CURRENT sessions.",
    ),
):
    """List sessions. CURRENT ones by default — this is not a history feed.

    Why the default changed (2026-07-26): the query filtered only on agentId/environmentId, so it
    returned every historical row and the dashboard's Sessions rail became an accidental history
    dump — one entry per worker process ever started. project-m-dev showed 79, all of them the SAME
    native conversation (`session_handle` 20260715_001441_960b8f) resumed by 75 successive boots,
    which is exactly why it read as "duplicates". Session HISTORY already has a home: the
    spawn-requests list under Environments.

    Two latent bugs came with it, which is why this is a correctness fix and not just tidying:
      * the dashboard picks an agent's session with `state.sessions.find(...)` — the FIRST match.
        Ordering is `last_seen DESC`, and a dead row can carry a newer `last_seen` than the live
        one, so the console/drawer could bind to an ENDED session.
      * the dashboard requests `limit=80`. With 449 rows, one agent's dead history could push
        another agent's LIVE session out of the window entirely, making it invisible.

    `includeEnded=true` preserves the old behaviour for anything that genuinely wants history.
    """
    db = await get_db()
    try:
        # Best-effort consistency repairs — serve cached on a write-lock rather than 503 (see list_agents).
        # These stay on the read path (NOT moved to reconcile): they correct the console/terminal
        # binding shown in THIS response (e.g. a just-stopped terminal must immediately read as
        # unbound), so a 60s reconcile lag would surface a dead terminal as still-attached. The
        # functions no-op when nothing needs repair, so steady-state polls do not write.
        try:
            await _repair_superseded_recovering_sessions(db)
            await _repair_current_session_freshness(db)
            await _repair_terminal_session_consistency(db)
        except sqlite3.OperationalError as exc:
            if not _is_lock_error(exc):
                raise
            try:
                await db.rollback()
            except Exception:
                pass
        where = []
        params: list[Any] = []
        if agentId:
            where.append("agent_id = ?")
            params.append(agentId)
        if environmentId:
            where.append("environment_id = ?")
            params.append(environmentId)
        if not includeEnded:
            # Filter on the STORED status only. A row stored live but derived dead below stays in
            # the response on purpose — the operator should see it (and the reconcilers heal it);
            # what must not appear is a row that is finished AND has nothing left to act on.
            hidden = sorted(SESSION_CLEAN_HISTORY_STATUSES)
            where.append(
                f"LOWER(COALESCE(status,'')) NOT IN ({','.join('?' for _ in hidden)})"
            )
            params.extend(hidden)
        where_sql = "WHERE " + " AND ".join(where) if where else ""
        cursor = await db.execute(
            f"SELECT * FROM agent_sessions {where_sql} ORDER BY last_seen DESC LIMIT ?",
            (*params, limit),
        )
        rows = await cursor.fetchall()
        # Phase 3 (2026-06-03): DERIVE the served session status from live truth
        # (terminal_sessions / bridge_instances) so GET /sessions matches GET
        # /agents — the stored agent_sessions.status is a cache, never the display
        # source. Cache the agent row per agent so a multi-session list resolves
        # each agent's liveness once.
        agent_cache: dict[str, Any] = {}
        sessions: list[dict[str, Any]] = []
        for row in rows:
            aid = str(row["agent_id"] or "")
            if aid and aid not in agent_cache:
                agent_cache[aid] = await (
                    await db.execute("SELECT * FROM agents WHERE id = ?", (aid,))
                ).fetchone()
            sessions.append(await _agent_session_dict_live(db, row, agent_row=agent_cache.get(aid)))
        return {"ok": True, "sessions": sessions}
    finally:
        await db.close()


def _default_console_command(session, workspace: str, *, interactive: bool = False) -> str:
    """Build the dashboard Console launch command for an agent session.

    Plan 3 (2026-05-25): per-runtime tail collapses to
    `adapter.console_command(...)`. The adapter owns the per-runtime quirks
    (claude interactive stays fresh, codex always resumes, pi interactive
    avoids the 026H trap, opencode is plain CLI).
    """
    from service.runtimes import adapter_for

    agent_id = str(session["agent_id"] or "").strip()
    handle = str(session["session_handle"] or "").strip()
    runtime = _normalize_runtime(session["runtime"] or "")

    try:
        adapter = adapter_for(runtime)
    except ValueError:
        return f"{runtime or 'agent'} --aify-agent {agent_id}"

    return adapter.console_command(
        agent_id=agent_id,
        handle=handle,
        interactive=interactive,
    )


@router.post("/sessions/{session_id}/console/start")
async def start_session_console(session_id: str, req: ConsoleStartRequest, request: Request):
    db = await get_db()
    try:
        session = await (await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))).fetchone()
        if not session:
            raise HTTPException(404, f'Session "{session_id}" not found')
        env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (session["environment_id"],))).fetchone()
        if not env_row:
            raise HTTPException(409, f'Environment "{session["environment_id"]}" is not available')
        settings = await _load_settings(db)

        # Slice 3: reuse the existing live wrapper PTY for this agent
        # session when one is already attached. Avoids the symptom
        # where each "Start Console" click (or auto-attach via the
        # dashboard) spawns a fresh wrapper PTY even though a previous
        # one is still running — operator-visible "console pops up
        # again". The dispatch path (via _ensure_managed_pty_for_dispatch
        # -> _active_terminal_for_agent) already reuses; this brings the
        # manual-start path to parity.
        existing_terminal_id = str(session["terminal_id"] or "").strip()
        if existing_terminal_id:
            existing_terminal = await (await db.execute(
                "SELECT * FROM terminal_sessions WHERE id = ?",
                (existing_terminal_id,),
            )).fetchone()
            if existing_terminal:
                existing_status = str(existing_terminal["status"] or "").strip().lower()
                if existing_status in {"starting", "attached", "running", "active", "idle", "recovering"}:
                    await _append_terminal_event(
                        db,
                        existing_terminal_id,
                        "console_attach_reused_existing",
                        json.dumps({
                            "requestedBy": str(req.requestedBy or "dashboard").strip() or "dashboard",
                            "sessionId": session_id,
                            "agentId": session["agent_id"],
                        }),
                    )
                    await db.commit()
                    return {
                        "ok": True,
                        "terminal": _terminal_session_to_dict(existing_terminal),
                        "reused": True,
                    }

        # Agent-scoped virtual terminal reattach (Phase 2 follow-up).
        # The virtual terminal_session created by /agents/{id}/virtual-terminal/ensure
        # is canonical per-agent: ONE row per agent regardless of how many
        # agent_sessions exist over the agent's lifetime. The bridge creates
        # it tied to whichever agent_session was active at first dispatch,
        # but a later dashboard Console click on a DIFFERENT agent_session
        # for the same agent must attach to that same virtual terminal —
        # otherwise the dashboard would spawn a fresh pi-aify PTY console
        # and the operator sees a different terminal than the one actually
        # driving their dispatches. Skip the PTY env-supports check too:
        # virtual terminals don't need node-pty.
        agent_row_for_virtual = await (await db.execute(
            "SELECT id, runtime, runtime_state FROM agents WHERE id = ?",
            (session["agent_id"],),
        )).fetchone()
        if agent_row_for_virtual:
            agent_runtime_state = _json_loads_or(agent_row_for_virtual["runtime_state"], {}) or {}
            virtual_terminal_id = str(agent_runtime_state.get("virtualTerminalId") or "").strip()
            if virtual_terminal_id:
                virtual_terminal = await (await db.execute(
                    "SELECT * FROM terminal_sessions WHERE id = ?",
                    (virtual_terminal_id,),
                )).fetchone()
                if virtual_terminal:
                    virtual_status = str(virtual_terminal["status"] or "").strip().lower()
                    virtual_command = str(virtual_terminal["command"] or "")
                    if (
                        virtual_command in VIRTUAL_RPC_COMMAND_SET
                        and virtual_status in {"starting", "running", "recovering", "active", "idle"}
                    ):
                        attach_now = _now()
                        # Point the requesting session at the canonical
                        # virtual terminal so the dashboard's session view
                        # follows it.
                        await db.execute(
                            """
                            UPDATE agent_sessions
                            SET terminal_id = ?,
                                terminal_status = ?,
                                terminal_command = ?,
                                last_seen = ?
                            WHERE id = ?
                            """,
                            (virtual_terminal_id, virtual_status, virtual_command, attach_now, session_id),
                        )
                        await _append_terminal_event(
                            db,
                            virtual_terminal_id,
                            "virtual_pi_rpc_console_attached",
                            json.dumps({
                                "requestedBy": str(req.requestedBy or "dashboard").strip() or "dashboard",
                                "sessionId": session_id,
                                "agentId": session["agent_id"],
                            }),
                        )
                        await db.commit()
                        updated_session_for_virtual = await (await db.execute(
                            "SELECT * FROM agent_sessions WHERE id = ?",
                            (session_id,),
                        )).fetchone()
                        ws_for_virtual = await _get_ws(request)
                        if ws_for_virtual:
                            await ws_for_virtual.broadcast(
                                "terminal_started",
                                {
                                    "terminalId": virtual_terminal_id,
                                    "sessionId": session_id,
                                    "agentId": session["agent_id"],
                                    "virtual": True,
                                    "reused": True,
                                },
                            )
                        return {
                            "ok": True,
                            "terminal": _terminal_session_to_dict(virtual_terminal),
                            "session": _agent_session_to_dict(updated_session_for_virtual),
                            "reused": True,
                            "virtual": True,
                        }

        runtime = _normalize_runtime(session["runtime"] or "")
        if runtime == "pi":
            environment = _environment_record_to_dict(env_row, offline_seconds=settings.get("environment_offline_seconds", 90))
            if str(environment.get("status") or "").lower() != "online":
                raise HTTPException(409, f'Environment "{environment.get("id")}" is {environment.get("status") or "unknown"}')
            if not str(session["session_handle"] or "").strip() and not bool(req.freshContext):
                raise HTTPException(409, 'Pi Console needs a session handle to preserve context. Set a handle or request freshContext=true.')
            workspace, _workspace_root = _workspace_for_environment(environment, req.workspace, session["workspace"] or "")
            terminal_id = f"vterm_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            now = _now()
            bridge_id = str(environment.get("bridgeId") or "").strip()
            virtual_command = VIRTUAL_RPC_COMMANDS_BY_RUNTIME["pi"]
            requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
            await db.execute(
                """
                INSERT INTO terminal_sessions (
                    id, session_id, agent_id, environment_id, bridge_id, runtime, workspace, command,
                    output, status, requested_by, created_at, updated_at, stopped_at, error
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    terminal_id,
                    session_id,
                    session["agent_id"],
                    session["environment_id"],
                    bridge_id,
                    session["runtime"],
                    workspace,
                    virtual_command,
                    "",
                    "running",
                    requested_by,
                    now,
                    now,
                    None,
                    "",
                ),
            )
            await _append_terminal_event(
                db,
                terminal_id,
                "virtual_pi_rpc_console_started",
                json.dumps({"requestedBy": requested_by, "sessionId": session_id, "workspace": workspace}),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET owner_mode = 'managed',
                    owner_bridge_id = ?,
                    terminal_id = ?,
                    terminal_status = 'running',
                    terminal_command = ?,
                    terminal_workspace = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (bridge_id, terminal_id, virtual_command, workspace, now, session_id),
            )
            next_runtime_state = _json_loads_or((agent_row_for_virtual["runtime_state"] if agent_row_for_virtual else "") or "{}", {}) or {}
            next_runtime_state["virtualTerminal"] = True
            next_runtime_state["virtualTerminalId"] = terminal_id
            await db.execute(
                "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
                (json.dumps(next_runtime_state), now, session["agent_id"]),
            )
            # The agent now has a live worker (virtualTerminalId + terminal_status
            # running). Invalidate the live-status cache so it recomputes to online
            # immediately instead of lying `available` until the 60s sweep.
            await _invalidate_agent_live_state(db, session["agent_id"])
            await db.commit()
            terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
            updated_session = await (await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))).fetchone()
            ws_for_virtual = await _get_ws(request)
            if ws_for_virtual:
                await ws_for_virtual.broadcast(
                    "terminal_started",
                    {"terminalId": terminal_id, "sessionId": session_id, "agentId": session["agent_id"], "virtual": True},
                )
            return {
                "ok": True,
                "terminal": _terminal_session_to_dict(terminal),
                "session": _agent_session_to_dict(updated_session),
                "reused": False,
                "virtual": True,
            }

        environment = _environment_record_to_dict(env_row, offline_seconds=settings.get("environment_offline_seconds", 90))
        if str(environment.get("status") or "").lower() != "online":
            raise HTTPException(409, f'Environment "{environment.get("id")}" is {environment.get("status") or "unknown"}')
        if not _environment_supports_terminal(environment, session["runtime"]):
            env_id = environment.get("id")
            if not bool(environment.get("terminal")) or not bool(environment.get("pty")):
                # Whole-environment PTY capability is off — not a per-runtime
                # issue. The bridge on that host reports no terminal/pty
                # (usually node-pty is not installed/built there).
                detail = (
                    f'Environment "{env_id}" has no PTY/terminal capability — its bridge reports '
                    f'terminal={bool(environment.get("terminal"))}, pty={bool(environment.get("pty"))}. '
                    f'This blocks the Console for ALL runtimes there (not just "{session["runtime"]}"). '
                    f'Fix: install/build node-pty for the aify-comms bridge on that host '
                    f'(reinstall via install.sh and restart the bridge), then retry. '
                    f'Use an environment that advertises terminal support in the meantime.'
                )
            else:
                advertised = ", ".join(
                    str(r) for r in (environment.get("terminalRuntimes") or [])
                ) or "none"
                detail = (
                    f'Environment "{env_id}" supports the Console but not for runtime '
                    f'"{session["runtime"]}". It advertises terminal runtimes: {advertised}. '
                    f'Spawn/select a supported runtime, or update that bridge.'
                )
            raise HTTPException(409, detail)
        if runtime == "pi" and not str(session["session_handle"] or "").strip() and not bool(req.freshContext):
            raise HTTPException(409, 'Pi Console needs a session handle to preserve context. Set a handle or request freshContext=true.')

        workspace, _workspace_root = _workspace_for_environment(environment, req.workspace, session["workspace"] or "")
        terminal_id = f"term_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        now = _now()
        command = str(req.command or "").strip() or _default_console_command(session, workspace, interactive=True)
        requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
        bridge_id = str(environment.get("bridgeId") or "").strip()
        await db.execute(
            """
            INSERT INTO terminal_sessions (
                id, session_id, agent_id, environment_id, bridge_id, runtime, workspace, command,
                output, status, requested_by, created_at, updated_at, stopped_at, error
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                terminal_id,
                session_id,
                session["agent_id"],
                session["environment_id"],
                bridge_id,
                session["runtime"],
                workspace,
                command,
                "",
                "starting",
                requested_by,
                now,
                now,
                None,
                "",
            ),
        )
        await _append_terminal_event(
            db,
            terminal_id,
            "console_start_requested",
            json.dumps({"requestedBy": requested_by, "sessionId": session_id, "workspace": workspace, "command": command}),
        )
        await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=session["environment_id"],
            bridge_id=bridge_id,
            action="start",
            requested_by=requested_by,
            body=command,
        )

        await db.execute(
            """
            UPDATE agent_sessions
            SET owner_mode = 'console',
                owner_bridge_id = ?,
                terminal_id = ?,
                terminal_status = 'starting',
                terminal_command = ?,
                terminal_workspace = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (bridge_id, terminal_id, command, workspace, now, session_id),
        )
        await db.commit()
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        updated_session = await (await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_started", {"terminalId": terminal_id, "sessionId": session_id, "agentId": session["agent_id"]})
        return {
            "ok": True,
            "terminal": _terminal_session_to_dict(terminal),
            "session": _agent_session_to_dict(updated_session),
        }
    finally:
        await db.close()


VIRTUAL_PI_RPC_COMMAND = "aify://virtual-rpc/pi"
VIRTUAL_HERMES_RPC_COMMAND = "aify://virtual-rpc/hermes"
VIRTUAL_CODEX_RPC_COMMAND = "aify://virtual-rpc/codex"
VIRTUAL_OPENCODE_RPC_COMMAND = "aify://virtual-rpc/opencode"
VIRTUAL_RPC_COMMANDS_BY_RUNTIME = {
    "pi": VIRTUAL_PI_RPC_COMMAND,
    "hermes": VIRTUAL_HERMES_RPC_COMMAND,
    "codex": VIRTUAL_CODEX_RPC_COMMAND,
    "opencode": VIRTUAL_OPENCODE_RPC_COMMAND,
}
VIRTUAL_RPC_COMMAND_SET = set(VIRTUAL_RPC_COMMANDS_BY_RUNTIME.values())


@router.get("/agents/{agent_id}/pi-session-state")
async def get_agent_pi_session_state(agent_id: str):
    """Watchdog readout for omp-aify (Phase 4).

    Reports whether the aify-comms bridge currently drives this agent's pi
    session through a persistent RPC child. The omp-aify wrapper queries this
    before exec'ing omp; if the bridge owns the session it refuses to start,
    avoiding two processes racing on the same OMP session-id (the upstream
    RPC channel has no multiplexing — see DECISIONS.md). Soft mutex: this
    endpoint never kills anything. It is a fast read against
    terminal_sessions + agents.runtime_state.
    """
    db = await get_db()
    try:
        agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        runtime_state = _json_loads_or(agent_row["runtime_state"], {}) or {}
        virtual_terminal_id = str(runtime_state.get("virtualTerminalId") or "").strip()
        bridge_owned = False
        terminal_payload: Optional[dict[str, Any]] = None
        if virtual_terminal_id:
            row = await (await db.execute(
                "SELECT * FROM terminal_sessions WHERE id = ?",
                (virtual_terminal_id,),
            )).fetchone()
            if row and (row["command"] or "") == VIRTUAL_PI_RPC_COMMAND:
                status = str(row["status"] or "").strip().lower()
                if status in {"starting", "running", "recovering", "active", "idle"}:
                    bridge_owned = True
                    terminal_payload = _terminal_session_to_dict(row)
        return {
            "ok": True,
            "agentId": agent_id,
            "runtime": _normalize_runtime(agent_row["runtime"] or ""),
            "bridgeOwned": bridge_owned,
            "virtualTerminalId": virtual_terminal_id if bridge_owned else "",
            "terminal": terminal_payload,
        }
    finally:
        await db.close()


@router.post("/agents/{agent_id}/virtual-terminal/ensure")
async def ensure_virtual_terminal(agent_id: str, req: VirtualTerminalEnsureRequest, request: Request):
    """Bridge-driven creation of a synthesized terminal_session row.

    Managed pi runs use a persistent `omp --mode rpc` child whose AgentSessionEvent
    stream is synthesized by the bridge into a human-readable terminal_output
    feed. There is no real PTY — the bridge owns the lifecycle. This endpoint is
    idempotent: a second call for the same agent on the same bridge returns the
    existing virtual terminal row. See docs/plans/pi-persistent-rpc.md.
    """
    db = await get_db()
    try:
        agent = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        bridge_id = str(req.bridgeId or "").strip()
        if not bridge_id:
            raise HTTPException(400, "bridgeId is required")
        runtime = _normalize_runtime(req.runtime or agent["runtime"] or "pi")
        virtual_command = VIRTUAL_RPC_COMMANDS_BY_RUNTIME.get(runtime)
        if not virtual_command:
            raise HTTPException(
                409,
                f'Virtual terminal is available for runtimes {sorted(VIRTUAL_RPC_COMMANDS_BY_RUNTIME)} only (got runtime="{runtime}")',
            )

        env_row = await (await db.execute(
            "SELECT * FROM environments WHERE bridge_id = ? ORDER BY last_seen DESC LIMIT 1",
            (bridge_id,),
        )).fetchone()
        if not env_row:
            raise HTTPException(404, f'No environment registered for bridgeId "{bridge_id}"')
        environment_id = env_row["id"]

        session_row = await (await db.execute(
            """
            SELECT *
            FROM agent_sessions
            WHERE agent_id = ?
              AND environment_id = ?
              AND status IN ('running', 'recovering', 'starting', 'managed-warm')
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id, environment_id),
        )).fetchone()
        if not session_row:
            raise HTTPException(
                409,
                f'No active agent_session for "{agent_id}" on environment "{environment_id}". '
                f'The bridge should dispatch at least once before requesting a virtual terminal.',
            )
        session_id = session_row["id"]

        # Agent-scoped lookup: one virtual terminal per agent across all of
        # its agent_sessions. If a prior session created the row and is now
        # stale, re-anchor the terminal's session_id (and the new session's
        # terminal_id pointer) to the requesting session so the
        # CASCADE-on-delete FK keeps the row alive once the original
        # session row is eventually cleaned up.
        existing = await (await db.execute(
            """
            SELECT *
            FROM terminal_sessions
            WHERE agent_id = ?
              AND command = ?
              AND status NOT IN ('stopped', 'failed')
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (agent_id, virtual_command),
        )).fetchone()
        if existing:
            existing_session_id = existing["session_id"]
            if existing_session_id != session_id:
                rebind_now = _now()
                await db.execute(
                    """
                    UPDATE terminal_sessions
                    SET session_id = ?,
                        bridge_id = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (session_id, bridge_id, rebind_now, existing["id"]),
                )
                # Detach the prior session from the terminal but keep its
                # historical record otherwise intact.
                await db.execute(
                    """
                    UPDATE agent_sessions
                    SET terminal_id = '',
                        terminal_status = '',
                        terminal_command = ''
                    WHERE id = ? AND terminal_id = ?
                    """,
                    (existing_session_id, existing["id"]),
                )
                # Point the new active session at the terminal.
                await db.execute(
                    """
                    UPDATE agent_sessions
                    SET terminal_id = ?,
                        terminal_status = 'running',
                        terminal_command = ?,
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (existing["id"], virtual_command, rebind_now, session_id),
                )
                await _append_terminal_event(
                    db,
                    existing["id"],
                    "virtual_pi_rpc_reanchored",
                    json.dumps({
                        "fromSessionId": existing_session_id,
                        "toSessionId": session_id,
                        "bridgeId": bridge_id,
                    }),
                )
                await db.commit()
                existing = await (await db.execute(
                    "SELECT * FROM terminal_sessions WHERE id = ?",
                    (existing["id"],),
                )).fetchone()
                session_row = await (await db.execute(
                    "SELECT * FROM agent_sessions WHERE id = ?",
                    (session_id,),
                )).fetchone()
            return {
                "ok": True,
                "terminal": _terminal_session_to_dict(existing),
                "session": _agent_session_to_dict(session_row),
                "reused": True,
            }

        # Plan 4 (2026-05-25) synth-terminal deprecation: when this runtime
        # routes through a *-aify wrapper PTY, the wrapper IS the terminal —
        # don't create a synth row in parallel. Reuse of a pre-existing synth
        # row (handled above) is still allowed for backwards compatibility
        # and for the hard-failure fallback path that may seed one explicitly.
        settings_for_synth_gate = await _load_settings(db)
        if not _synth_terminal_should_be_created(runtime, settings_for_synth_gate):
            raise HTTPException(
                409,
                f'Synth terminal creation skipped for wrapper-backed runtime "{runtime}" '
                f'(Plan 4 deprecation — the wrapper PTY is the terminal).',
            )

        workspace = str(req.workspace or session_row["workspace"] or "").strip()
        terminal_id = f"vterm_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        now = _now()
        requested_by = str(req.requestedBy or "bridge-rpc").strip() or "bridge-rpc"
        await db.execute(
            """
            INSERT INTO terminal_sessions (
                id, session_id, agent_id, environment_id, bridge_id, runtime, workspace, command,
                output, status, requested_by, created_at, updated_at, stopped_at, error
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                terminal_id,
                session_id,
                agent_id,
                environment_id,
                bridge_id,
                runtime,
                workspace,
                virtual_command,
                "",
                "running",
                requested_by,
                now,
                now,
                None,
                "",
            ),
        )
        await _append_terminal_event(
            db,
            terminal_id,
            f"virtual_{runtime}_rpc_attached",
            json.dumps({
                "requestedBy": requested_by,
                "sessionId": session_id,
                "bridgeId": bridge_id,
                "sessionHandle": req.sessionHandle or "",
            }),
        )
        await db.execute(
            """
            UPDATE agent_sessions
            SET terminal_id = ?,
                terminal_status = 'running',
                terminal_command = ?,
                terminal_workspace = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (terminal_id, virtual_command, workspace, now, session_id),
        )
        next_runtime_state = _json_loads_or(agent["runtime_state"], {}) or {}
        next_runtime_state["virtualTerminal"] = True
        next_runtime_state["virtualTerminalId"] = terminal_id
        await db.execute(
            """
            UPDATE agents
            SET runtime_state = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (json.dumps(next_runtime_state), now, agent_id),
        )
        # The agent now has a live worker (virtualTerminalId + terminal_status
        # running). Invalidate the live-status cache so it recomputes to online
        # immediately instead of lying `available` until the 60s sweep.
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        updated_session = await (await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast(
                "terminal_started",
                {
                    "terminalId": terminal_id,
                    "sessionId": session_id,
                    "agentId": agent_id,
                    "virtual": True,
                },
            )
        return {
            "ok": True,
            "terminal": _terminal_session_to_dict(terminal),
            "session": _agent_session_to_dict(updated_session),
            "reused": False,
        }
    finally:
        await db.close()


@router.get("/terminals/{terminal_id}")
async def get_terminal(terminal_id: str, cols: Optional[int] = None, rows: Optional[int] = None):
    await TERMINAL_OUTPUT_WRITES.flush_terminal(terminal_id)
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        events = await (await db.execute(
            "SELECT * FROM terminal_events WHERE terminal_id = ? ORDER BY id ASC LIMIT 200",
            (terminal_id,),
        )).fetchall()
        term_dict = _terminal_session_to_dict(terminal)
        # The agent's ROLE travels with the terminal, so a launch never depends on a second call.
        #
        # Found reviewing my own AIFY_AGENT_ROLE fix: the bridge reads the role from
        # `GET /agents/{id}` and falls back to `{}` on ANY failure (server.js, the terminal-start
        # control). A transient 503 or lock there silently reinstates the exact bug the fix closed —
        # the child defaults to "coder" and its self-register overwrites the spawn's role. The
        # fallback I wrote in terminal-env.js (`terminal.role`) was DEAD CODE, because this payload
        # never carried one.
        #
        # One indexed lookup on a control path that already does several, and it makes the fallback
        # real: the role now arrives with the terminal the bridge is already fetching.
        try:
            if terminal["agent_id"]:
                agent_row = await (await db.execute(
                    "SELECT role FROM agents WHERE id = ?", (terminal["agent_id"],)
                )).fetchone()
                term_dict["role"] = str((agent_row["role"] if agent_row else "") or "")
            else:
                term_dict["role"] = ""
        except Exception:
            # Never fail a terminal fetch over an advisory field.
            term_dict["role"] = ""
        # Clean replay (2026-06-30): when the viewer passes its grid size, render the raw
        # byte log through a headless VT emulator sized to that grid and return a clean
        # current-screen snapshot. Replaying THIS (instead of the raw log) into a fresh
        # xterm fixes the full-screen-TUI scramble in BOTH dashboards. One-shot per attach,
        # offloaded to a thread so the parse never blocks the event loop; falls back to the
        # raw output on any error / when pyte is absent. See service/terminal_snapshot.py.
        # LIVE SCREEN FIRST (2026-07-14). If we have been feeding this terminal's screen, IT is
        # the truth — render it directly. Replaying the stored log (below) cannot reconstruct a
        # differential painter's screen from a 64KB tail, which is the scrambled/half-missing
        # console. The live screen is rendered at the PTY's OWN geometry; the client already
        # widens its xterm to `renderedCols` (applyRenderedWidth), so a wide mirror still fits.
        live = None
        if term_dict.get("id"):
            try:
                live = _render_live_terminal_screen(str(term_dict["id"]))
            except Exception:
                live = None
        if live:
            snap, live_cols, live_rows = live
            term_dict["snapshot"] = snap
            term_dict["renderedCols"] = live_cols
            term_dict["renderedRows"] = live_rows
        elif cols and rows and term_dict.get("output"):
            try:
                loop = asyncio.get_event_loop()
                raw = term_dict["output"]
                # Never render NARROWER than the source: a resident wrapper mirrors the
                # operator's real (often much wider) terminal, and its native width is not
                # stored. Rendering at the pane's fit-width wrapped/mangled every line
                # ("gappy / bugged console"). Infer the source width and render at the max
                # of it and the viewer width; the client widens its xterm to renderedCols so
                # the wide mirror scrolls instead of re-wrapping. Managed terminals are drawn
                # at the size we set, so inferred≈viewer and behaviour is unchanged.
                # A3 real-cols (2026-07-02): prefer the PTY's AUTHORITATIVE size (recorded
                # when a resize control completes) over the heuristic — inference guesses
                # from drawn cells and can mis-size a live redraw. Fall back to inference
                # for rows that predate real-cols recording (stored cols 0/NULL).
                stored_cols = int(term_dict.get("cols") or 0)
                if stored_cols > 0:
                    src_w = stored_cols
                else:
                    src_w = await loop.run_in_executor(None, _infer_terminal_source_width, raw)
                eff_cols = max(20, min(max(int(cols), int(src_w or 0)), 500))
                eff_rows = max(5, min(int(rows), 200))
                term_dict["snapshot"] = await loop.run_in_executor(
                    None, _render_terminal_snapshot, raw, eff_cols, eff_rows
                )
                term_dict["renderedCols"] = eff_cols
                term_dict["renderedRows"] = eff_rows
            except Exception:
                pass
        return {
            "ok": True,
            "terminal": term_dict,
            "events": [_terminal_event_to_dict(row) for row in events],
        }
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/output")
async def append_terminal_output(terminal_id: str, req: TerminalOutputRequest, request: Request):
    db = await get_db()
    try:
        # Deliberately omit the (up to 64KB) `output` blob: this is the
        # high-frequency ingest path and never needs the existing buffer. The
        # queue flush re-reads only what it concatenates.
        terminal = await (await db.execute(
            """
            SELECT id, session_id, agent_id, environment_id, bridge_id, runtime,
                   workspace, command, output_seq, status, requested_by,
                   created_at, updated_at, stopped_at, error
            FROM terminal_sessions WHERE id = ?
            """,
            (terminal_id,),
        )).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        # Bridge-ownership check: for REAL PTY terminals (a node-pty process
        # spawned by one bridge), a mismatched bridge_id MUST 409 — only the
        # owning bridge can write to its PTY. But synthesized virtual rpc
        # terminals (pi/hermes/codex/opencode) are just frame buffers with no
        # underlying owned process; sequential bridges that take over an
        # agent (e.g., aify-comms restarted between dispatches) need to
        # write to the SAME terminal_session row so the operator's Console
        # view stays continuous. Operator-reported 2026-05-22:
        # graph-tester-pi's synth terminal stopped updating at the
        # timestamp of the bridge that originally created it — every later
        # dispatch was rejected with 409.
        new_bridge_id = str(req.bridgeId or "").strip()
        existing_bridge_id = str(terminal["bridge_id"] or "").strip()
        terminal_command = str(terminal["command"] or "")
        is_virtual_rpc = terminal_command in VIRTUAL_RPC_COMMAND_SET
        if new_bridge_id and existing_bridge_id and new_bridge_id != existing_bridge_id:
            if is_virtual_rpc:
                # Transfer ownership of the synth terminal to the new bridge.
                # Audit so operators see the takeover in the event log.
                #
                # Revive if previously stopped — the bridge-supersession
                # cleanup (`_stop_virtual_terminals_for_superseded_bridges`)
                # can race against an in-flight dispatch on the new bridge:
                # supersession stops the row, then the new bridge's
                # /output POST arrives. Operator-reported 2026-05-22:
                # codex synth terminal showed "started then stopped" yet
                # the agent still replied — frames were accumulating
                # in terminal_events while the row was stale-stopped,
                # leaving the dashboard rendering "terminal is not
                # running" despite a healthy stream of frames. The
                # arriving POST is hard proof the new bridge is
                # actively writing, so undo the stale stop.
                current_status = str(terminal["status"] or "").strip().lower()
                if current_status == "stopped":
                    await db.execute(
                        """
                        UPDATE terminal_sessions
                        SET bridge_id = ?, status = 'running', stopped_at = NULL, error = ''
                        WHERE id = ?
                        """,
                        (new_bridge_id, terminal_id),
                    )
                else:
                    await db.execute(
                        "UPDATE terminal_sessions SET bridge_id = ? WHERE id = ?",
                        (new_bridge_id, terminal_id),
                    )
                await _append_terminal_event(
                    db,
                    terminal_id,
                    "virtual_rpc_bridge_takeover",
                    json.dumps({
                        "from": existing_bridge_id,
                        "to": new_bridge_id,
                        "revived": current_status == "stopped",
                    }),
                )
                # Commit immediately — the endpoint's only other commit
                # is inside the _TERMINAL_END_STATUSES branch, which
                # doesn't fire for normal "running" output POSTs. Without
                # this, the bridge_id transfer + revive would silently
                # be lost on the next connection (failing the takeover
                # contract for any subsequent reader).
                await db.commit()
            else:
                raise HTTPException(409, "Terminal is owned by a different bridge")
        status = str(req.status or "").strip()
        next_seq = await TERMINAL_OUTPUT_WRITES.enqueue(
            terminal_id,
            req.output or "",
            status=status,
            base_seq=int(terminal["output_seq"] or 0),
            autoschedule=not bool(getattr(request.app.state, "testing", False)),
        )
        if status in _TERMINAL_END_STATUSES:
            now = _now()
            summary = f"Terminal {status} before an explicit reply was recorded."
            await _close_active_terminal_runs_for_terminal(db, terminal, status, now=now, reason=summary)
            await db.execute(
                """
                UPDATE terminal_sessions
                SET status = ?,
                    updated_at = ?,
                    stopped_at = COALESCE(stopped_at, ?)
                WHERE id = ?
                """,
                (status, now, now, terminal_id),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET terminal_status = ?,
                    owner_mode = 'managed',
                    last_seen = ?
                WHERE id = ?
                """,
                (status, now, terminal["session_id"]),
            )
            await _clear_console_terminal_binding(db, terminal["agent_id"], terminal_id, now=now)
            await db.commit()
        # Do NOT broadcast per-POST here: concurrent POSTs reorder vs seq and
        # the dashboard's seq-dedupe then drops frames (scrambled console).
        # Hand the ws manager to the write queue, which emits one ordered,
        # coalesced, post-commit broadcast per flush instead.
        ws = await _get_ws(request)
        if ws is not None:
            TERMINAL_OUTPUT_WRITES.ws_manager = ws
        # Ingest ack only — the response intentionally carries no output buffer
        # (clients read full output via GET /terminals/{id}). The sole caller
        # is the bridge, which uses outputSeq/status and ignores the rest.
        terminal_payload = _terminal_session_to_dict(terminal)
        terminal_payload["outputSeq"] = next_seq
        if status:
            terminal_payload["status"] = status
        return {"ok": True, "terminal": terminal_payload}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/input")
async def send_terminal_input(terminal_id: str, req: TerminalControlRequest, request: Request):
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="input",
            requested_by=requested_by,
            body=req.body or "",
        )
        await _append_terminal_event(db, terminal_id, "terminal_input_requested", json.dumps({"requestedBy": requested_by, "controlId": control_id}))
        await db.commit()
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal_id, "action": "input"})
        return {"ok": True, "control": _terminal_control_to_dict(control)}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/resize")
async def resize_terminal(terminal_id: str, req: TerminalControlRequest, request: Request):
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
        # Clamp the resize to sane maxima before it is ever recorded or forwarded to the bridge
        # (Hermes parity). An absurd winsize crashes node-pty's TIOCSWINSZ ioctl (their WSL2
        # `columns=131072` incident); clamping at the service means a bad value can never reach any
        # bridge, even one running older code. 0 stays 0 (the bridge substitutes its own default).
        _cols = int(req.cols or 0)
        _rows = int(req.rows or 0)
        # Clamp to what the RENDERER can represent (C1). These used to be 2000x1000 while the live
        # screen clamped to 500x200, so a wider console got a snapshot at the wrong width — the
        # garbling the snapshot exists to prevent. One max, owned by terminal_snapshot.
        _cols = 0 if _cols <= 0 else min(_cols, TERMINAL_MAX_COLS)
        _rows = 0 if _rows <= 0 else min(_rows, TERMINAL_MAX_ROWS)
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="resize",
            requested_by=requested_by,
            cols=_cols,
            rows=_rows,
        )
        await _append_terminal_event(db, terminal_id, "terminal_resize_requested", json.dumps({"requestedBy": requested_by, "cols": _cols, "rows": _rows}))
        await db.commit()
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal_id, "action": "resize"})
        return {"ok": True, "control": _terminal_control_to_dict(control)}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/stop")
async def stop_terminal(terminal_id: str, req: TerminalControlRequest, request: Request):
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        now = _now()
        requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
        env_row = await (await db.execute("SELECT * FROM environments WHERE id = ?", (terminal["environment_id"],))).fetchone()
        settings = await _load_settings(db)
        env_status = _environment_effective_status(
            env_row,
            offline_seconds=max(30, int(settings.get("environment_offline_seconds", 90) or 90)),
        ) if env_row else "offline"
        current_bridge_id = str((env_row["bridge_id"] if env_row else "") or "").strip()
        terminal_bridge_id = str(terminal["bridge_id"] or "").strip()
        terminal_status = str(terminal["status"] or "").strip().lower()
        bridge_can_claim = bool(
            terminal_bridge_id
            and current_bridge_id
            and terminal_bridge_id == current_bridge_id
            and env_status in {"online", "degraded"}
        )
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal_id,
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="stop",
            requested_by=requested_by,
            body=req.body or "",
        )
        await _append_terminal_event(
            db,
            terminal_id,
            "console_stop_requested",
            json.dumps({"requestedBy": requested_by, "body": req.body or "", "controlId": control_id}),
        )
        if terminal_status in {"stopped", "failed"} or not bridge_can_claim:
            reason = "Terminal bridge is no longer current; stop reconciled in control plane."
            await db.execute(
                """
                UPDATE terminal_controls
                SET status = 'completed',
                    claimed_at = COALESCE(claimed_at, ?),
                    handled_at = ?
                WHERE id = ?
                """,
                (now, now, control_id),
            )
            await db.execute(
                """
                UPDATE terminal_sessions
                SET status = 'stopped',
                    updated_at = ?,
                    stopped_at = COALESCE(stopped_at, ?),
                    error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
                WHERE id = ?
                """,
                (now, now, reason if terminal_status not in {"stopped", "failed"} else "", terminal_id),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET owner_mode = 'managed',
                    terminal_status = 'stopped',
                    last_seen = ?
                WHERE id = ?
                """,
                (now, terminal["session_id"]),
            )
            await _clear_console_terminal_binding(db, terminal["agent_id"], terminal_id, now=now)
            # _clear_console_terminal_binding only invalidates when the agent's
            # consoleTerminal pointer matches (no-ops for virtual/RPC terminals,
            # whose pointer is virtualTerminalId). Invalidate explicitly here —
            # mirroring the sibling bridge-reported completion path — so the
            # reconciled stop drops the agent out of `online`/`working`
            # immediately rather than lying until the 60s sweep.
            await _invalidate_agent_live_state(db, terminal["agent_id"])
            await _append_terminal_event(
                db,
                terminal_id,
                "console_stop_reconciled",
                json.dumps({
                    "requestedBy": requested_by,
                    "reason": reason,
                    "terminalBridge": terminal_bridge_id,
                    "environmentBridge": current_bridge_id,
                    "environmentStatus": env_status,
                }),
            )
            await db.commit()
            updated = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("terminal_stopped", {"terminalId": terminal_id, "sessionId": terminal["session_id"]})
            return {"ok": True, "terminal": _terminal_session_to_dict(updated)}
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = 'stopping', updated_at = ?
            WHERE id = ?
            """,
            (now, terminal_id),
        )
        await db.execute(
            """
            UPDATE agent_sessions
            SET terminal_status = 'stopping',
                last_seen = ?
            WHERE id = ?
            """,
            (now, terminal["session_id"]),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_stopped", {"terminalId": terminal_id, "sessionId": terminal["session_id"]})
        return {"ok": True, "terminal": _terminal_session_to_dict(updated)}
    finally:
        await db.close()


@router.post("/terminals/{terminal_id}/report-dead")
async def report_terminal_dead(terminal_id: str, req: TerminalDeadReport, request: Request):
    """Host-reported dead-PTY signal (WS4 Task 4.2).

    The server cannot probe a remote host's PID; only the OWNING environment
    bridge can. When a bridge observes that one of its `attached` console PTY
    rows has a `process_id` that is no longer alive locally, it POSTs here so the
    server can mark the row stopped, close any active runs, clear the console
    binding, and invalidate the agent's live state (a frozen/crashed console
    can otherwise keep manufacturing presence).

    SAFETY: if a `processId` is supplied it MUST match the stored process_id.
    A bridge that has since restarted the console owns a NEW pid; a stale
    report carrying the OLD pid must NOT stop the live row. Already-terminal
    rows are a harmless idempotent no-op.
    """
    db = await get_db()
    try:
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{terminal_id}" not found')
        now = _now()
        current_status = str(terminal["status"] or "").strip().lower()
        # Idempotent: already terminal → nothing to do.
        if current_status in _TERMINAL_END_STATUSES:
            return {"ok": True, "terminal": _terminal_session_to_dict(terminal), "changed": False}
        # PID guard: a supplied pid must match the stored process_id so a stale
        # report can't stop a row a restarted bridge now owns with a NEW pid.
        reported_pid = str(req.processId or "").strip()
        stored_pid = str(terminal["process_id"] or "").strip()
        if reported_pid and stored_pid and reported_pid != stored_pid:
            await _append_terminal_event(
                db,
                terminal_id,
                "console_dead_report_ignored",
                json.dumps({"reportedPid": reported_pid, "storedPid": stored_pid, "bridgeId": req.bridgeId or ""}),
            )
            await db.commit()
            return {"ok": True, "terminal": _terminal_session_to_dict(terminal), "changed": False, "ignored": "pid-mismatch"}
        reason = str(req.reason or "").strip() or "Console PTY process is no longer alive (host-reported)."
        # Close any active runs bound to this terminal before stopping the row.
        await _close_active_terminal_runs_for_terminal(
            db,
            terminal,
            "stopped",
            now=now,
            reason=reason,
        )
        await db.execute(
            """
            UPDATE terminal_sessions
            SET status = 'stopped',
                updated_at = ?,
                stopped_at = COALESCE(stopped_at, ?),
                error = CASE WHEN COALESCE(error, '') = '' THEN ? ELSE error END
            WHERE id = ?
            """,
            (now, now, reason, terminal_id),
        )
        await db.execute(
            """
            UPDATE agent_sessions
            SET owner_mode = 'managed',
                terminal_status = 'stopped',
                last_seen = ?
            WHERE id = ?
            """,
            (now, terminal["session_id"]),
        )
        await _clear_console_terminal_binding(db, terminal["agent_id"], terminal_id, now=now)
        # Bug D fix (2026-07-02): the dead PTY's in-session wrapper-child bridge died with it,
        # but its heartbeat row would otherwise look "live" for up to
        # ACTIVE_RUN_BRIDGE_STALE_SECONDS and suppress the send-path coldstart. Supersede the
        # rows now so the very next send cold-starts a fresh worker instead of queuing.
        # SCOPED to this terminal (review 2026-07-02): a stale dead-report for an OLD
        # terminal must not kill the NEW live worker's row. Rows with no terminal_id
        # (flag-only wrapper children) are still covered — nothing else supersedes them
        # at death, and a false-positive there only costs one redundant coldstart check.
        await db.execute(
            """
            UPDATE bridge_instances
            SET superseded_by = 'terminal-dead:' || ?,
                superseded_at = ?
            WHERE agent_id = ?
              AND bridge_kind = 'managed-wrapper-child'
              AND COALESCE(superseded_by, '') = ''
              AND (COALESCE(terminal_id, '') = '' OR terminal_id = ?)
            """,
            (terminal_id, now, terminal["agent_id"], terminal_id),
        )
        # Phantom-pending fix (review 2026-07-02): a `running` spawn_request is the
        # terminal SUCCESS state and its timestamps freeze at boot, so for 5 minutes
        # after boot _has_pending_or_booting_spawn_request would treat this now-dead
        # worker as "mid-boot" and suppress the very respawn its death requires (and
        # burn the backstop's one-shot rescue on a phantom). Mark the death terminal.
        # SCOPED to THIS terminal's session (review 2026-07-03): an unscoped agent-wide
        # stamp would also finish a NEW live worker's still-booting spawn (bound to a
        # different session) — a stale dead-report for an OLD terminal would then trigger a
        # DUPLICATE spawn whose registration supersedes and fails the live worker, exactly
        # what the terminal-scoped bridge supersede above exists to prevent. Set status too
        # so the row reaches a terminal state (else it lingers `running`+finished forever,
        # skipped by _fail_orphaned_running_spawn_requests). Empty-session_id arm covers
        # legacy rows written before session binding.
        await db.execute(
            """
            UPDATE spawn_requests
            SET status = 'failed',
                finished_at = ?,
                error = COALESCE(NULLIF(error, ''), 'Worker terminal died (report-dead); spawn finalized.'),
                updated_at = ?
            WHERE agent_id = ?
              AND status = 'running'
              AND COALESCE(finished_at, '') = ''
              AND (COALESCE(session_id, '') = '' OR session_id = ?)
            """,
            (now, now, terminal["agent_id"], terminal["session_id"]),
        )
        await _invalidate_agent_live_state(db, terminal["agent_id"])
        await _append_terminal_event(
            db,
            terminal_id,
            "console_dead_reported",
            json.dumps({"reportedPid": reported_pid, "bridgeId": req.bridgeId or "", "reason": reason}),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_stopped", {"terminalId": terminal_id, "sessionId": terminal["session_id"]})
        return {"ok": True, "terminal": _terminal_session_to_dict(updated), "changed": True}
    finally:
        await db.close()


@router.post("/terminals/controls/claim")
async def claim_terminal_controls(req: TerminalControlClaim):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Fallback 1s matches
    # the legacy 800ms console-control poll so interactivity latency never regresses.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_terminal_controls_once(req),
        lambda r: r.get("controls") == [],
        scope="terminal-control",
        fallback_s=1.0,
        lock_result={"ok": True, "controls": []},
    )


async def _claim_terminal_controls_once(req: TerminalControlClaim):
    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        now = _now()
        cursor = await db.execute(
            """
            SELECT *
            FROM terminal_controls
            WHERE environment_id = ?
              AND COALESCE(bridge_id, '') = ?
              AND status = 'pending'
            ORDER BY requested_at ASC, id ASC
            LIMIT 20
            """,
            (req.environmentId, req.bridgeId),
        )
        controls = await cursor.fetchall()
        if controls:
            ids = [row["id"] for row in controls]
            await db.executemany(
                "UPDATE terminal_controls SET status = 'claimed', claimed_at = ? WHERE id = ? AND status = 'pending'",
                [(now, control_id) for control_id in ids],
            )
            await db.commit()
            refreshed = []
            for control_id in ids:
                row = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
                if row:
                    refreshed.append(row)
            controls = refreshed
        # Attach the target terminal's stored PTY root pid so a claiming bridge
        # can kill-by-pid when its in-memory terminals Map misses (orphaned PTY,
        # owning bridge gone). The claim is already env+bridge scoped, so the pid
        # only ever reaches the bridge for terminals on its own machine.
        out = []
        for row in controls:
            term_row = await (await db.execute(
                "SELECT process_id, agent_id, runtime FROM terminal_sessions WHERE id = ?",
                (row["terminal_id"],),
            )).fetchone()
            pid = str((term_row["process_id"] if term_row else "") or "")
            agent_id = str((term_row["agent_id"] if term_row else "") or "")
            runtime = str((term_row["runtime"] if term_row else "") or "")
            # Surface the target agent's session_mode so a claiming bridge can
            # decide whether a `stop` control needs a MANAGED-HERMES triad teardown
            # (fix/hermes-leak P2). Best-effort; resident/unknown → "".
            session_mode = ""
            if agent_id:
                agent_row = await (await db.execute(
                    "SELECT session_mode FROM agents WHERE id = ?",
                    (agent_id,),
                )).fetchone()
                session_mode = _normalize_session_mode((agent_row["session_mode"] if agent_row else "") or "")
            out.append(_terminal_control_to_dict(
                row, pid=pid, agent_id=agent_id, runtime=runtime, session_mode=session_mode,
            ))
        return {"ok": True, "controls": out}
    finally:
        await db.close()


@router.patch("/terminals/controls/{control_id}")
async def update_terminal_control(control_id: str, req: TerminalControlUpdate, request: Request):
    status = str(req.status or "").strip().lower()
    if status not in {"completed", "failed"}:
        raise HTTPException(400, f'Unsupported terminal control status "{req.status}"')
    db = await get_db()
    try:
        control = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        if not control:
            raise HTTPException(404, f'Terminal control "{control_id}" not found')
        terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (control["terminal_id"],))).fetchone()
        if not terminal:
            raise HTTPException(404, f'Terminal "{control["terminal_id"]}" not found')
        now = _now()
        await db.execute(
            """
            UPDATE terminal_controls
            SET status = ?, handled_at = ?, error = ?
            WHERE id = ?
            """,
            (status, now, req.error or "", control_id),
        )
        # Persist the PTY root pid reported by the owning bridge (start-control
        # attach). Stored so Dashboard Stop/Restart can kill-by-pid even if the
        # owning bridge later dies and the PTY is orphaned. Only set on a real
        # positive value — never blank out an existing pid.
        report_pid = str(req.processId or "").strip()
        if report_pid:
            await db.execute(
                "UPDATE terminal_sessions SET process_id = ? WHERE id = ?",
                (report_pid, terminal["id"]),
            )
        terminal_status = str(req.terminalStatus or "").strip()
        if status == "failed":
            terminal_status = terminal_status or "failed"
        if control["action"] == "stop" and status == "completed":
            terminal_status = terminal_status or "stopped"
        if terminal_status:
            terminal_status_norm = terminal_status.strip().lower()
            if terminal_status_norm in _TERMINAL_END_STATUSES:
                await _close_active_terminal_runs_for_terminal(
                    db,
                    terminal,
                    terminal_status_norm,
                    now=now,
                    reason=f"Terminal {terminal_status_norm} before an explicit reply was recorded.",
                )
            await db.execute(
                """
                UPDATE terminal_sessions
                SET status = ?, updated_at = ?, stopped_at = CASE WHEN ? IN ('stopped','failed') THEN COALESCE(stopped_at, ?) ELSE stopped_at END,
                    error = CASE WHEN ? = 'failed' THEN ? ELSE error END
                WHERE id = ?
                """,
                (terminal_status, now, terminal_status, now, status, req.error or "", terminal["id"]),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET terminal_status = ?,
                    owner_mode = CASE WHEN ? IN ('stopped','failed') THEN 'managed' ELSE owner_mode END,
                    last_seen = ?
                WHERE id = ?
                """,
                (terminal_status, terminal_status, now, terminal["session_id"]),
            )
        if terminal_status in {"stopped", "failed"}:
            await _clear_console_terminal_binding(db, terminal["agent_id"], terminal["id"], now=now)
        if terminal_status.strip().lower() in _TERMINAL_END_STATUSES:
            await _invalidate_agent_live_state(db, terminal["agent_id"])
        # A3 real-cols (2026-07-02): a COMPLETED resize control means the bridge actually
        # applied these dims to the PTY — record them as the terminal's authoritative size.
        # GET /terminals prefers this over the infer_source_width heuristic, so the console
        # snapshot renders at the PTY's true width (kills the live-redraw garble caused by
        # inferred≠actual width).
        if (
            status == "completed"
            and str(control["action"] or "").strip().lower() == "resize"
            and int(control["cols"] or 0) > 0
            and int(control["rows"] or 0) > 0
        ):
            await db.execute(
                "UPDATE terminal_sessions SET cols = ?, rows = ? WHERE id = ?",
                (int(control["cols"]), int(control["rows"]), terminal["id"]),
            )
            _resize_live_terminal_screen(terminal["id"], control["cols"], control["rows"])
        if req.output:
            latest_terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal["id"],))).fetchone()
            await _append_terminal_output(db, latest_terminal or terminal, req.output, status=terminal_status)
        await _append_terminal_event(
            db,
            terminal["id"],
            f"terminal_control_{status}",
            json.dumps({"controlId": control_id, "action": control["action"], "error": req.error or ""}),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM terminal_controls WHERE id = ?", (control_id,))).fetchone()
        updated_terminal = await (await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal["id"],))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_updated", {"terminalId": terminal["id"], "controlId": control_id, "status": status})
        return {"ok": True, "control": _terminal_control_to_dict(updated), "terminal": _terminal_session_to_dict(updated_terminal)}
    finally:
        await db.close()


@router.post("/sessions/{session_id}/control")
async def control_session(session_id: str, req: SessionControlRequest, request: Request):
    action = str(req.action or "").strip().lower()
    # Lifecycle cleanup (2026-06-03): `recover` + `resume` were byte-identical
    # aliases of `restart` with NO dashboard caller — dropped. (Resident
    # wake-resume lives on POST /agents/{id}/control, a different endpoint.)
    if action not in {"stop", "restart", "recreate", "cli_takeover"}:
        raise HTTPException(400, f'Unsupported session control action "{req.action}"')

    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))
        session = await cursor.fetchone()
        if not session:
            raise HTTPException(404, f'Session "{session_id}" not found')

        now = _now()
        agent_id = session["agent_id"]
        active_run = await _get_blocking_active_run(db, agent_id)
        control_id = ""
        if active_run:
            control_id = await _append_dispatch_control(
                db,
                active_run["runId"],
                from_agent=req.from_agent or "dashboard",
                action="interrupt",
                body=req.body or f"Session {action} requested from dashboard.",
            )

        spawn_request_row = None
        spawn_spec_row = None
        cancelled_spawns = 0
        coldstart_warnings: list[str] = []
        if action in {"restart", "recreate"}:
            pending_cursor = await db.execute(
                """
                SELECT *
                FROM spawn_requests
                WHERE agent_id = ?
                  AND status IN ('queued', 'claimed', 'starting')
                ORDER BY created_at DESC
                LIMIT 1
                """,
                (agent_id,),
            )
            pending_spawn = await pending_cursor.fetchone()
            if pending_spawn:
                raise HTTPException(
                    409,
                    f'Agent "{agent_id}" already has pending spawn request "{pending_spawn["id"]}" ({pending_spawn["status"]}).',
                )

        if action in {"restart", "recreate"}:
            spec_id = str(session["spawn_spec_id"] or "").strip()
            if not spec_id:
                # FIX 5 (2026-06-03): a resident-origin session has a NULL spawn_spec,
                # yet the SEND path already auto-starts it via the cold-start helper.
                # Mirror that here instead of hard-erroring: cold-start a managed worker
                # (creates a queued spawn_request a bridge can claim), then continue to
                # the status-update tail with that queued/claimed spawn_request row. Only
                # raise when nothing can host it (no cold-start AND no claimable request).
                settings = await _load_settings(db)
                coldstarted = await _coldstart_spawn_request_for_dispatch(
                    db,
                    agent_id,
                    runtime=str(session["runtime"] or ""),
                    settings=settings,
                    requested_by=req.from_agent or "dashboard",
                    warnings=coldstart_warnings,
                )
                if not coldstarted and not await _has_claimable_spawn_request(db, agent_id):
                    raise HTTPException(
                        409,
                        (
                            f'Session "{session_id}" has no stored spawn spec and no online '
                            f'environment can host managed {session["runtime"] or "runtime"}.'
                        ),
                    )
                spawn_request_row = await (await db.execute(
                    """
                    SELECT *
                    FROM spawn_requests
                    WHERE agent_id = ?
                      AND status IN ('queued', 'claimed')
                    ORDER BY created_at DESC
                    LIMIT 1
                    """,
                    (agent_id,),
                )).fetchone()
                # Fall through to the shared status-update tail below.
                spawn_spec_row = None
            else:
                spec_cursor = await db.execute("SELECT * FROM spawn_specs WHERE id = ?", (spec_id,))
                spawn_spec_row = await spec_cursor.fetchone()
                if not spawn_spec_row:
                    raise HTTPException(409, f'Session "{session_id}" references missing spawn spec "{spec_id}"')
                env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (spawn_spec_row["environment_id"],))
                env_row = await env_cursor.fetchone()
                if not env_row:
                    raise HTTPException(409, f'Environment "{spawn_spec_row["environment_id"]}" is not available')

                agent_cursor = await db.execute("SELECT role, name FROM agents WHERE id = ?", (agent_id,))
                agent_row = await agent_cursor.fetchone()
                environment = _environment_record_to_dict(env_row)
                if str(environment.get("status") or "").lower() != "online":
                    raise HTTPException(409, f'Environment "{environment.get("id")}" is {environment.get("status") or "unknown"}; assign a live environment before {action}.')
                workspace = _normalize_workspace_for_environment(environment, spawn_spec_row["workspace"] or session["workspace"] or "")
                workspace_root = _workspace_root_for(environment, workspace)
                request_id = f"spawn_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
                resume_policy = "fresh_context" if action == "recreate" else "native_first"
                request_session_handle = "" if action == "recreate" else (session["session_handle"] or "")
                await db.execute(
                    """
                    INSERT INTO spawn_requests (
                        id, spawn_spec_id, created_by, environment_id, agent_id, role, name, runtime,
                        workspace, workspace_root, initial_message, priority, subject, mode,
                        resume_policy, status, session_handle, created_at, updated_at
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        request_id,
                        spec_id,
                        req.from_agent or "dashboard",
                        spawn_spec_row["environment_id"],
                        agent_id,
                        (agent_row["role"] if agent_row else "") or "coder",
                        (agent_row["name"] if agent_row else "") or agent_id,
                        spawn_spec_row["runtime"],
                        workspace,
                        workspace_root,
                        req.body or "",
                        req.priority or "normal",
                        req.subject or f"{action.title()} {agent_id}",
                        spawn_spec_row["mode"] or session["mode"] or "managed-warm",
                        resume_policy,
                        "queued",
                        request_session_handle,
                        now,
                        now,
                    ),
                )
                spawn_request_row = await (await db.execute("SELECT * FROM spawn_requests WHERE id = ?", (request_id,))).fetchone()
                if action == "recreate":
                    await db.execute(
                        """
                        UPDATE agents
                        SET session_handle = '',
                            runtime_state = '{}',
                            last_seen = ?
                        WHERE id = ?
                        """,
                        (now, agent_id),
                    )

        next_status = {
            "stop": "stopped",
            "restart": "restarting",
            "recreate": "ended",
            "cli_takeover": "cli-takeover",
        }[action]
        await db.execute(
            """
            UPDATE agent_sessions
            SET status = ?, last_seen = ?, ended_at = CASE WHEN ? IN ('stopped','restarting','recovering','ended') THEN ? ELSE ended_at END
            WHERE id = ?
            """,
            (next_status, now, next_status, now, session_id),
        )
        if action in {"stop", "cli_takeover"}:
            pending_spawn_cursor = await db.execute(
                """
                SELECT id
                FROM spawn_requests
                WHERE agent_id = ?
                  AND status IN ('queued', 'claimed', 'starting')
                """,
                (agent_id,),
            )
            for pending_spawn in await pending_spawn_cursor.fetchall():
                await db.execute(
                    """
                    UPDATE spawn_requests
                    SET status = 'cancelled',
                        error = ?,
                        finished_at = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND status IN ('queued', 'claimed', 'starting')
                    """,
                    (
                        f'Session "{session_id}" was {"paused for CLI takeover" if action == "cli_takeover" else "stopped from the dashboard"} before spawn completed.',
                        now,
                        now,
                        pending_spawn["id"],
                    ),
                )
                cancelled_spawns += 1
            if action == "cli_takeover":
                await db.execute(
                    """
                    UPDATE agents
                    SET status = 'stopped',
                        status_note = ?,
                        launch_mode = 'none',
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (
                        "Paused for direct CLI takeover. Close the CLI session and use Sessions -> Restart to return control to the dashboard.",
                        now,
                        agent_id,
                    ),
                )
            else:
                agent_current = await (await db.execute("SELECT session_mode FROM agents WHERE id = ?", (agent_id,))).fetchone()
                if agent_current and _normalize_session_mode(agent_current["session_mode"] or "resident") == "resident":
                    await db.execute(
                        """
                        UPDATE agents
                        SET status = 'stopped',
                            status_note = ?,
                            launch_mode = 'none',
                            last_seen = ?
                        WHERE id = ?
                        """,
                        ("Resident session stop requested from dashboard; live bridge should terminate the CLI host.", now, agent_id),
                    )
                else:
                    await db.execute(
                        "UPDATE agents SET status = CASE WHEN status = 'stopped' THEN status ELSE 'offline' END, last_seen = ? WHERE id = ?",
                        (now, agent_id),
                    )
        else:
            await db.execute(
                "UPDATE agents SET status = CASE WHEN status = 'stopped' THEN status ELSE 'idle' END, last_seen = ? WHERE id = ?",
                (now, agent_id),
            )

        # Halt the running backing (2026-06-07): Stop/Restart/Reset/CLI-takeover must PROMPTLY
        # kill the live managed PTY, not just flip DB status. Previously only the agent-control
        # stop enqueued a terminal stop, so the UI's session-control Stop left the worker running
        # as a headless orphan until a reaper / the next Restart's reap-prior. Enqueue a terminal
        # 'stop' for the session's live terminal(s). For restart/recreate the new spawn_request
        # was already queued above (and an env-offline target 409'd before reaching here), so we
        # never kill the old backing without a replacement queued. Resume is unaffected — it
        # carries via the durable session_handle, not the live PTY.
        live_terminals = await (await db.execute(
            "SELECT id, environment_id, bridge_id, status FROM terminal_sessions WHERE session_id = ?",
            (session_id,),
        )).fetchall()
        for term_row in live_terminals:
            if str(term_row["status"] or "").strip().lower() in _TERMINAL_ACTIVE_STATUSES:
                await _append_terminal_control(
                    db,
                    terminal_id=term_row["id"],
                    environment_id=term_row["environment_id"] or "",
                    bridge_id=term_row["bridge_id"] or "",
                    action="stop",
                    requested_by=req.from_agent or "dashboard",
                    body=f"Session {action} from dashboard.",
                )

        await db.commit()
        updated = await (await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))).fetchone()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("session_control_requested", {"sessionId": session_id, "agentId": agent_id, "action": action})
            if spawn_request_row:
                await ws.broadcast(
                    "spawn_request_created",
                    {"spawnRequestId": spawn_request_row["id"], "environmentId": spawn_request_row["environment_id"]},
                )
        return {
            "ok": True,
            "action": action,
            "session": _agent_session_to_dict(updated),
            "interruptControlId": control_id,
            "cancelledSpawns": cancelled_spawns,
            "warnings": coldstart_warnings,
            "spawnRequest": _spawn_request_to_dict(spawn_request_row, _spawn_spec_to_dict(spawn_spec_row) if spawn_spec_row else None) if spawn_request_row else None,
        }
    finally:
        await db.close()


@router.delete("/sessions/{session_id}")
async def delete_session(session_id: str, request: Request):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM agent_sessions WHERE id = ?", (session_id,))
        session = await cursor.fetchone()
        if not session:
            raise HTTPException(404, f'Session "{session_id}" not found')

        status = str(session["status"] or "").strip().lower()
        if status not in _SESSION_DELETE_ALLOWED_STATUSES:
            raise HTTPException(
                409,
                f'Session "{session_id}" is {status or "active"}; stop or finish it before deleting the session record.',
            )

        terminal_rows = await (await db.execute("SELECT * FROM terminal_sessions WHERE session_id = ?", (session_id,))).fetchall()
        stale_active_terminal_ids = [
            terminal["id"]
            for terminal in terminal_rows
            if str(terminal["status"] or "").strip().lower() not in _TERMINAL_DELETE_ALLOWED_STATUSES
        ]

        for terminal in terminal_rows:
            # Release the live screen with the terminal it belongs to. (A merely STOPPED console
            # keeps its screen on purpose — you can still read the last thing it showed, e.g. an
            # agent that stopped sitting at a dialog. The registry is bounded regardless.)
            try:
                _drop_live_terminal_screen(str(terminal["id"]))
            except Exception:
                pass
            await db.execute("DELETE FROM terminal_controls WHERE terminal_id = ?", (terminal["id"],))
            await db.execute("DELETE FROM terminal_events WHERE terminal_id = ?", (terminal["id"],))
        await db.execute("DELETE FROM terminal_sessions WHERE session_id = ?", (session_id,))
        await db.execute("DELETE FROM agent_sessions WHERE id = ?", (session_id,))
        await db.commit()

        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("session_deleted", {"sessionId": session_id, "agentId": session["agent_id"]})
        return {
            "ok": True,
            "deleted": True,
            "sessionId": session_id,
            "agentId": session["agent_id"],
            "staleActiveTerminalsDeleted": stale_active_terminal_ids,
        }
    finally:
        await db.close()


# ─── Agents ──────────────────────────────────────────────────────────────────

@router.get("/agents")
async def list_agents(request: Request):
    db = await get_db()
    try:
        settings = await _load_settings(db)
        # The cache refresh/repair below is BEST-EFFORT: a SELECT never takes SQLite's write
        # lock (WAL), so when the single writer is briefly contended we serve slightly-stale
        # cached rows instead of 503ing the whole roster — a 503 here broke the dashboard load
        # entirely (the browser surfaces it as "Failed to fetch"). The 60s reconcile sweep
        # persists the refresh on its next pass. (2026-06-18 — read paths must never 503 on a lock.)
        try:
            repaired_active_runs = await _repair_unusable_active_runs(db)
            refreshed_live_states = await _refresh_expired_agent_live_states(db, settings=settings, limit=LIST_AGENTS_REFRESH_LIMIT)
            if repaired_active_runs or refreshed_live_states:
                await db.commit()
        except sqlite3.OperationalError as exc:
            if not _is_lock_error(exc):
                raise
            try:
                await db.rollback()
            except Exception:
                pass
        cursor = await db.execute("SELECT * FROM agents")
        agents = await cursor.fetchall()
        agent_ids = [row["id"] for row in agents]
        unread_map = await _get_unread_count_map(db, agent_ids)
        dispatch_map = await _get_dispatch_state_map(db, agent_ids)
        # Roster: cheap half only — see include_runs.
        outbound_map = await _get_outbound_activity_map(db, agent_ids, include_runs=False)
        result = {}
        for row in agents:
            aid = row["id"]
            entry = _live_state_get(aid) or {}
            payload = _agent_record_to_dict(row, entry.get("status") or row["status"], unread_map.get(aid, 0), dispatch_map.get(aid), live_reason=entry.get("reason"), outbound=outbound_map.get(aid))
            # Plan 5 Section C: read-path live-worker gate — see
            # _enforce_live_worker_gate for full rationale. (In-memory correction
            # only; the writeback was removed 2026-06-18 to cut read-path writes.)
            payload = await _enforce_live_worker_gate(payload, db, settings, aid)
            payload = await _enforce_env_reachable_gate(payload, db, settings, aid)
            result[aid] = payload
        return {"agents": result}
    finally:
        await db.close()


@router.post("/agents")
async def register_agent(req: AgentRegister, request: Request):
    validate_name(req.agentId, "agent ID")
    db = await get_db()
    try:
        normalized_runtime = _normalize_runtime(req.runtime or "generic")
        normalized_session_mode = _normalize_session_mode(req.sessionMode or "resident")
        resolved_cwd = req.cwd or ""
        runtime_config = req.runtimeConfig or {}
        _validate_registration_cwd(
            agent_id=req.agentId,
            runtime=normalized_runtime,
            session_mode=normalized_session_mode,
            machine_id=req.machineId or "",
            cwd=resolved_cwd,
            runtime_config=runtime_config,
        )
        now = _now()
        tombstone = await _agent_tombstone(db, req.agentId)
        if tombstone and not req.restoreDeleted:
            if req.autoRegister:
                raise HTTPException(
                    410,
                    (
                        f"Agent '{req.agentId}' was intentionally removed at "
                        f"{tombstone['removed_at']}; auto re-registration is blocked."
                    ),
                )
            raise HTTPException(
                410,
                (
                    f"Agent '{req.agentId}' was intentionally removed. "
                    "Pass restoreDeleted=true to register this ID again."
                ),
            )
        if tombstone and req.restoreDeleted:
            # Tombstone-resurrection guard (2026-06-03). The bridge sets
            # restoreDeleted=true UNCONDITIONALLY on every auto/comms_register, so
            # a still-running bridge that predates the deletion would otherwise
            # clear the tombstone and resurrect a deliberately-removed agent
            # (it reappears in /api/v1/agents and the dashboard DM rail). Mirror
            # the environment forget-tombstone freshness check: only a GENUINE
            # fresh relaunch — a bridge whose bridgeStartedAt is NEWER than the
            # tombstone's removed_at — may restore. A passive auto re-register
            # from a bridge that launched BEFORE the deletion (or with no/older
            # bridgeStartedAt) keeps the agent deleted (410, tombstone untouched).
            #
            # An explicit, operator-initiated restore (restoreDeleted=true with
            # autoRegister=false — not a passive bridge beat) is preserved: a
            # deliberate operator bring-back still clears the tombstone.
            removed_at = _timestamp_sort_key(tombstone["removed_at"] if "removed_at" in tombstone.keys() else "")
            incoming_started = _timestamp_sort_key(req.bridgeStartedAt)
            relaunched = bool(incoming_started) and (not removed_at or incoming_started > removed_at)
            if req.autoRegister and not relaunched:
                raise HTTPException(
                    410,
                    (
                        f"Agent '{req.agentId}' was intentionally removed at "
                        f"{tombstone['removed_at']}; a lingering bridge cannot "
                        "resurrect it. Relaunch the agent to restore."
                    ),
                )
            # FIX 4 (2026-06-03): COLLATE NOCASE so the explicit-restore clear path
            # matches the same row the case-insensitive lookup above found.
            await db.execute(
                "DELETE FROM agent_tombstones WHERE agent_id = ? COLLATE NOCASE",
                (req.agentId,),
            )
        existing = await db.execute("SELECT * FROM agents WHERE id = ?", (req.agentId,))
        row = await existing.fetchone()
        bridge_id = (req.bridgeId or "").strip()
        terminal_id = str(req.terminalId or "").strip()
        # Mutual-exclusion collision guard (Task 4.1, 2026-05-30). One-driver
        # invariant: at most one driver per session at a time. If a process tries
        # to attach in a DIFFERENT session_mode than the one currently DRIVING
        # the session, reject with an actionable error so the operator switches
        # mode in the dashboard first (which releases the prior driver) rather
        # than silently colliding N wrappers / overwriting an active session.
        #
        # Scope: the guard fires ONLY on a cross-mode attach to a session that
        # is actively `driving`. Two cases are deliberately NOT hard-rejected
        # here because each is handled gracefully elsewhere, preserving the
        # invariant without an error:
        #   - SAME-mode re-attach/supersession by the same logical agent (a
        #     managed restart, or a second resident window) -> existing
        #     machine_id bridge supersession.
        #   - a RESIDENT registration against a DRIVING MANAGED agent -> the
        #     established `manualResidentCandidate` flow below parks the resident
        #     and returns `ownershipTransition=manual_switch_required` (it never
        #     lets the resident drive; the operator switches in the dashboard).
        # That leaves the genuinely-unhandled collision — a MANAGED registration
        # against a DRIVING RESIDENT session (which would otherwise silently
        # overwrite the live resident driver) — which is hard-rejected here.
        if row and not bool(req.restoreDeleted):
            existing_mode = _normalize_session_mode(row["session_mode"] or "resident")
            driver_state = str((row["driver_state"] if "driver_state" in row.keys() else "") or "idle").strip().lower()
            graceful_resident_candidate = (
                normalized_session_mode == "resident" and existing_mode == "managed"
            )
            if (
                driver_state == "driving"
                and existing_mode != normalized_session_mode
                and not graceful_resident_candidate
            ):
                resume_command = _resume_command_for(
                    row["runtime"] or normalized_runtime,
                    row["session_handle"] or "",
                    req.agentId,
                )
                detail = (
                    f"agent '{req.agentId}' is currently {existing_mode} — "
                    f"switch it to {normalized_session_mode} in the dashboard first, then run: "
                    f"{resume_command}"
                    if resume_command
                    else (
                        f"agent '{req.agentId}' is currently {existing_mode} — "
                        f"switch it to {normalized_session_mode} in the dashboard first."
                    )
                )
                raise HTTPException(409, detail)
        # Same-mode race guard (Phase 4, 2026-05-31). A fresh resident bridge of
        # the SAME mode, owned by a DIFFERENT bridge_id, is already driving this
        # identity — a second live wrapper would race it. Hard-reject (operator-
        # chosen) unless force=true: the operator deliberately takes over after
        # restarting the prior wrapper (wrappers surface this via the
        # AIFY_FORCE_REGISTER escape hatch). Stale prior bridges fall through and
        # are superseded normally (self-heal). Same-process periodic re-register
        # keeps its bridge_id and is excluded by `id != ?` in the helper.
        # NB: do NOT gate this on restoreDeleted — the bridge's auto-register
        # sends restoreDeleted=true unconditionally, so gating here would make
        # the guard dead in production. Restoring a tombstone is orthogonal: a
        # tombstoned agent has no live bridge to conflict with, so the freshness
        # check below simply finds nothing and the register proceeds.
        if row and bridge_id and not bool(getattr(req, "force", False)):
            settings_for_guard = await _load_settings(db)
            conflict = await _fresh_same_mode_bridge_conflict(
                db,
                agent_id=req.agentId,
                machine_id=req.machineId or "",
                new_bridge_id=bridge_id,
                session_mode=normalized_session_mode,
                lease_seconds=settings_for_guard.get("resident_lease_seconds", 150),
            )
            # SAME-SESSION RELAUNCH TAKEOVER (2026-06-13, the project-s-manager stale+deaf
            # incident): a quick close-and-relaunch of a resident wrapper ALWAYS hit this
            # guard — kill-prior killed the old session seconds before the new bridge
            # booted, but the dead bridge's heartbeat lease (150s) made it look like a
            # "LIVE owner", the auto-register was 409'd (never retried), and the session
            # ran for hours with no binding file: sidecar mute (no inbound delivery, no
            # sidecar liveness) + runtime_state pinned to the dead bridge → `stale`.
            # When the incoming registration RESUMES the very session handle the
            # conflicting bridge holds, it is a relaunch of that same native session —
            # one session can only have one living process — so take over: supersede the
            # old bridge and proceed. A conflict with a DIFFERENT (or unknown) session
            # stays hard-409 (the real Phase-4 duplicate-identity protection).
            incoming_handle = str(req.sessionHandle or "").strip()
            conflict_handle = str(
                (conflict["session_handle"] if conflict and "session_handle" in conflict.keys() else "") or ""
            ).strip()
            if conflict and incoming_handle and incoming_handle == conflict_handle:
                # IN-FLIGHT PROTECTION (the Phase-4 operator-chosen invariant stays): a
                # prior bridge actively driving a claimed/running run is genuinely-live
                # evidence — never silently supersede it; the hard 409 below stands and
                # the bridge-side retry waits it out. Only an IDLE same-session owner
                # (the killed-prior relaunch case) is taken over.
                in_flight = await (await db.execute(
                    """
                    SELECT COUNT(*) FROM dispatch_runs
                    WHERE target_agent = ? AND status IN ('claimed', 'running')
                    """,
                    (req.agentId,),
                )).fetchone()
                if not int(in_flight[0] or 0):
                    await db.execute(
                        "UPDATE bridge_instances SET superseded_by = ?, superseded_at = ? WHERE id = ?",
                        (bridge_id, _now(), conflict["id"]),
                    )
                    logger.info(
                        "same-session relaunch takeover: agent=%s handle=%s superseded=%s by=%s",
                        req.agentId, incoming_handle, conflict["id"], bridge_id,
                    )
                    conflict = None
            if conflict:
                seen_s = _iso_to_epoch((conflict["last_seen"] or ""))
                ago = int(max(0, time.time() - seen_s)) if seen_s else 0
                resume_command = _resume_command_for(
                    row["runtime"] or normalized_runtime,
                    row["session_handle"] or "",
                    req.agentId,
                )
                detail = (
                    f"agent '{req.agentId}' already has a LIVE {normalized_session_mode} "
                    f"bridge (seen {ago}s ago). Stop that instance first, or pass force=true "
                    f"(AIFY_FORCE_REGISTER=1) to take over."
                )
                if resume_command:
                    detail += f" To resume after taking over: {resume_command}"
                raise HTTPException(409, detail)
        managed_wrapper_child = bool(req.managedWrapperChild) or (
            normalized_session_mode == "managed"
            and bool(terminal_id)
            and normalized_runtime in _CHANNEL_CLAIM_RUNTIMES
        )
        if managed_wrapper_child and row:
            runtime_config = _merge_runtime_policy_for_wrapper_reregister(
                _json_loads_or(row["runtime_config"], {}),
                runtime_config,
            )
        model_value = req.model or ""
        if managed_wrapper_child and not model_value and row and "model" in row.keys():
            model_value = row["model"] or ""
        # Re-register is a full state refresh: sessionHandle and runtime_state come
        # from the new request only. Preserving them across re-register let stale
        # Codex thread IDs survive a fresh codex-aify start, which then made
        # thread/resume fail with AbsolutePathBuf or "no rollout found".
        # Reject unexpanded shell placeholders (e.g. "$HERMES_SESSION_ID") so a
        # literal never gets stored as the resume handle — see
        # _sanitize_session_handle.
        session_handle = _sanitize_session_handle(req.sessionHandle or "")
        existing_state = json.dumps(_runtime_state_with_handle(normalized_runtime, {}, session_handle))
        # Description is team-facing metadata that survives re-register when the
        # caller does not pass a new value. Passing "" explicitly clears it.
        if req.description is None:
            description_value = (row["description"] if row and "description" in row.keys() else "") or ""
        else:
            description_value = req.description
        capabilities = req.capabilities
        if capabilities is None:
            capabilities = _default_capabilities_for(normalized_runtime, normalized_session_mode, session_handle, runtime_config)
        console_terminal = None
        if terminal_id and normalized_session_mode == "resident":
            console_terminal = await (
                await db.execute(
                    """
                    SELECT *
                    FROM terminal_sessions
                    WHERE id = ?
                      AND agent_id = ?
                      AND status IN ('starting','attached','running','active','idle')
                    """,
                    (terminal_id, req.agentId),
                )
            ).fetchone()
        if console_terminal:
            existing_mode = _normalize_session_mode((row["session_mode"] if row else "") or "managed")
            existing_state = _json_loads_or((row["runtime_state"] if row else "") or "{}", {})
            existing_capabilities = (row["capabilities"] if row and "capabilities" in row.keys() else "") or json.dumps(capabilities or [])
            existing_runtime_config = (row["runtime_config"] if row and "runtime_config" in row.keys() else "") or json.dumps(runtime_config)
            next_state = _runtime_state_with_handle(normalized_runtime, existing_state, session_handle)
            next_state["consoleTerminal"] = {
                "terminalId": terminal_id,
                "bridgeId": bridge_id,
                "sessionHandle": session_handle,
                "at": now,
            }
            await db.execute(
                """
                UPDATE agents
                SET role = ?,
                    name = ?,
                    cwd = ?,
                    runtime = ?,
                    machine_id = ?,
                    session_handle = CASE WHEN ? != '' THEN ? ELSE session_handle END,
                    capabilities = ?,
                    runtime_config = ?,
                    runtime_state = ?,
                    status = CASE WHEN status = 'stopped' THEN status ELSE 'active' END,
                    status_note = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    req.role,
                    req.name or req.agentId,
                    resolved_cwd,
                    normalized_runtime,
                    req.machineId or "",
                    session_handle,
                    session_handle,
                    existing_capabilities,
                    existing_runtime_config,
                    json.dumps(next_state),
                    "Dashboard Console PTY attached.",
                    now,
                    req.agentId,
                ),
            )
            await db.execute(
                """
                UPDATE agent_sessions
                SET owner_mode = 'console',
                    owner_bridge_id = ?,
                    terminal_id = ?,
                    terminal_status = ?,
                    session_handle = CASE WHEN ? != '' THEN ? ELSE session_handle END,
                    -- A live console PTY attaching IS the authoritative "backing (re)started"
                    -- event: promote a dead-state denorm back to running, else the session row
                    -- stays 'stopped' from the PREVIOUS backing's death and the Console label
                    -- reads "Console stopped" for a live attached terminal forever (cms-manager,
                    -- 2026-06-10 — the display deriver deliberately never promotes, so the bind
                    -- moment must). Operator disable is enforced on agents.status, not here.
                    status = CASE WHEN status IN ('cli-takeover','stopped','ended','failed','lost','cancelled','completed')
                                  THEN 'running' ELSE status END,
                    ended_at = CASE WHEN status IN ('cli-takeover','stopped','ended','failed','lost','cancelled','completed')
                                    THEN NULL ELSE ended_at END,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    console_terminal["bridge_id"] or "",
                    terminal_id,
                    console_terminal["status"] or "attached",
                    session_handle,
                    session_handle,
                    now,
                    console_terminal["session_id"],
                ),
            )
            if bridge_id:
                await _record_bridge_registration(
                    db,
                    bridge_id=bridge_id,
                    agent_id=req.agentId,
                    machine_id=req.machineId or "",
                    runtime=normalized_runtime,
                    session_mode="managed",
                    session_handle=session_handle,
                    terminal_id=terminal_id,
                    now=now,
                )
            await _invalidate_agent_live_state(db, req.agentId)
            await db.commit()
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("agent_registered", {
                    "agentId": req.agentId,
                    "role": req.role,
                    "runtime": normalized_runtime,
                    "machineId": req.machineId or "",
                    "sessionMode": existing_mode,
                    "ownershipTransition": "console_terminal_attached",
                })
            return {
                "ok": True,
                "agentId": req.agentId,
                "role": req.role,
                "status": req.status or "idle",
                "runtime": normalized_runtime,
                "machineId": req.machineId or "",
                "bridgeId": bridge_id,
                "sessionMode": existing_mode,
                "ownershipTransition": "console_terminal_attached",
            }
        fresh_state = _runtime_state_with_handle(normalized_runtime, {}, session_handle)
        if bridge_id:
            fresh_state["bridgeInstanceId"] = bridge_id
        if normalized_session_mode == "resident":
            fresh_state["ownership"] = {
                "mode": "resident",
                "previousMode": _normalize_session_mode(row["session_mode"] or "managed") if row else "",
                "reason": "registered_cli",
                "at": now,
            }
        elif normalized_session_mode == "managed" and req.launchMode == "managed":
            fresh_state["ownership"] = {
                "mode": "managed",
                "previousMode": _normalize_session_mode(row["session_mode"] or "resident") if row else "",
                "reason": "registered_managed",
                "at": now,
            }
        # Plan 2 (2026-05-25) pi flip mechanics: pi-runtime no longer
        # supports a true resident session, but operators may still try
        # to register one (e.g. via legacy wrapper). Mark it pending-flip
        # so _drain_and_flip_pi_resident_agents (Task 17) can migrate it
        # to managed once any active runs drain. Once flipped, the agent
        # row's session_mode becomes "managed" and capabilities are
        # recomputed from PiAdapter (supports_resident=False).
        if normalized_runtime == "pi" and normalized_session_mode == "resident":
            fresh_state["pi_resident_pending_flip"] = True
        existing_state = json.dumps(fresh_state)
        if row and normalized_session_mode == "resident" and _normalize_session_mode(row["session_mode"] or "resident") == "managed":
            active_run = await _get_blocking_active_run(db, req.agentId)
            existing_state_dict = _json_loads_or(row["runtime_state"], {})
            existing_state_dict.pop("pendingResidentTakeover", None)
            existing_state_dict["manualResidentCandidate"] = {
                "bridgeId": bridge_id,
                "machineId": req.machineId or "",
                "runtime": normalized_runtime,
                "sessionHandle": session_handle,
                "runtimeConfig": runtime_config,
                "capabilities": capabilities or [],
                "cwd": resolved_cwd,
                "launchMode": req.launchMode or "detached",
                "registeredAt": now,
            }
            await db.execute(
                """
                UPDATE agents
                SET runtime_state = ?,
                    status_note = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    json.dumps(existing_state_dict),
                    (
                        f"Resident CLI registered, but agent remains managed. Use Switch to resident when ready."
                        + (f" Active run {active_run.get('runId') or ''} is still running." if active_run else "")
                    ),
                    now,
                    req.agentId,
                ),
            )
            if session_handle:
                await db.execute(
                    """
                    UPDATE agent_sessions
                    SET session_handle = ?,
                        telemetry = CASE
                            WHEN COALESCE(NULLIF(telemetry, ''), '{}') = '{}' THEN ?
                            ELSE telemetry
                        END,
                        last_seen = ?
                    WHERE id = (
                        SELECT id
                        FROM agent_sessions
                        WHERE agent_id = ?
                          AND runtime = ?
                          AND status = 'cli-takeover'
                        ORDER BY last_seen DESC
                        LIMIT 1
                    )
                    """,
                    (
                        session_handle,
                        json.dumps({"registeredHandle": _runtime_state_with_handle(normalized_runtime, {}, session_handle)}),
                        now,
                        req.agentId,
                        normalized_runtime,
                    ),
                )
            if bridge_id:
                await _record_bridge_registration(
                    db,
                    bridge_id=bridge_id,
                    agent_id=req.agentId,
                    machine_id=req.machineId or "",
                    runtime=normalized_runtime,
                    session_mode="resident",
                    session_handle=session_handle,
                    terminal_id=terminal_id,
                    now=now,
                )
            await _invalidate_agent_live_state(db, req.agentId)
            await db.commit()
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("agent_registered", {
                    "agentId": req.agentId,
                    "role": req.role,
                    "runtime": normalized_runtime,
                    "machineId": req.machineId or "",
                    "sessionMode": "managed",
                    "residentBridgeId": bridge_id,
                })
            return {
                "ok": True,
                "agentId": req.agentId,
                "role": req.role,
                "status": row["status"] or "active",
                "runtime": normalized_runtime,
                "machineId": req.machineId or "",
                "bridgeId": bridge_id,
                "sessionMode": "managed",
                "ownershipTransition": "manual_switch_required",
                # Task 4.1: the takeover command the operator runs after flipping
                # the agent to resident in the dashboard (one-driver invariant).
                "resumeCommand": _resume_command_for(normalized_runtime, session_handle, req.agentId),
                "blockedByRun": active_run,
            }
        await db.execute(
            """
            INSERT INTO agents (
                id, role, name, cwd, model, description, instructions, status, status_note, runtime, machine_id,
                launch_mode, session_mode, session_handle, managed_by, capabilities,
                runtime_config, runtime_state, driver_state, registered_at, last_seen
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                role = excluded.role,
                name = excluded.name,
                cwd = excluded.cwd,
                model = excluded.model,
                description = excluded.description,
                instructions = excluded.instructions,
                status = excluded.status,
                status_note = excluded.status_note,
                runtime = excluded.runtime,
                machine_id = excluded.machine_id,
                launch_mode = excluded.launch_mode,
                session_mode = excluded.session_mode,
                session_handle = excluded.session_handle,
                managed_by = excluded.managed_by,
                capabilities = excluded.capabilities,
                runtime_config = excluded.runtime_config,
                runtime_state = excluded.runtime_state,
                driver_state = excluded.driver_state,
                last_seen = excluded.last_seen
            """,
            (
                req.agentId, req.role, req.name or req.agentId, resolved_cwd, model_value,
                description_value, req.instructions or "", req.status or "idle",
                (row["status_note"] if row and "status_note" in row.keys() else "") or "",
                normalized_runtime,
                req.machineId or "", req.launchMode or "detached",
                normalized_session_mode, session_handle, req.managedBy or "",
                json.dumps(capabilities or []), json.dumps(runtime_config),
                existing_state,
                # One-driver FSM: an attaching process carrying a bridge_id is a
                # live driver for this session -> mark driving. A metadata-only
                # (re)register without a bridge keeps the prior driver_state.
                ("driving" if bridge_id else (str((row["driver_state"] if row and "driver_state" in row.keys() else "") or "idle"))),
                row["registered_at"] if row and row["registered_at"] else now, now
            )
        )
        if session_handle:
            app_server_url = ""
            if isinstance(runtime_config, dict):
                app_server_url = str(runtime_config.get("appServerUrl") or "").strip()
            session_runtime_state = _runtime_state_with_handle(normalized_runtime, {}, session_handle)
            await db.execute(
                """
                UPDATE agent_sessions
                SET session_handle = ?,
                    app_server_url = CASE WHEN ? != '' THEN ? ELSE app_server_url END,
                    last_seen = ?,
                    capabilities = CASE
                        WHEN COALESCE(NULLIF(capabilities, ''), '{}') = '{}' THEN ?
                        ELSE capabilities
                    END,
                    telemetry = CASE
                        WHEN COALESCE(NULLIF(telemetry, ''), '{}') = '{}' THEN ?
                        ELSE telemetry
                    END
                WHERE id = (
                    SELECT id
                    FROM agent_sessions
                    WHERE agent_id = ?
                      AND runtime = ?
                    ORDER BY last_seen DESC
                    LIMIT 1
                )
                """,
                (
                    session_handle,
                    app_server_url,
                    app_server_url,
                    now,
                    json.dumps({"persistent": True, "nativeResume": True, "bridgeResume": True, "cliAttach": True}),
                    json.dumps({"registeredHandle": session_runtime_state}),
                    req.agentId,
                    normalized_runtime,
                ),
            )
        if bridge_id:
            await _record_bridge_registration(
                db,
                bridge_id=bridge_id,
                agent_id=req.agentId,
                machine_id=req.machineId or "",
                runtime=normalized_runtime,
                session_mode=normalized_session_mode,
                session_handle=session_handle,
                terminal_id=terminal_id,
                managed_wrapper_child=managed_wrapper_child,
                now=now,
            )
        await _invalidate_agent_live_state(db, req.agentId)
        # Universal rule: when a *-aify wrapper registers an agent as
        # resident, the operator's real terminal owns it. ANY managed
        # wrapper PTY that exists for this agent must be torn down at
        # that moment — no time-based detection, just the resident-
        # register event itself triggers it. Mark active terminal_sessions
        # as stopped with a clear reason; clear the agent_session
        # terminal_id binding so the dashboard stops displaying a ghost
        # console; send a 'stop' terminal_control to the owning bridge
        # so the underlying PTY process is killed if still alive.
        if normalized_session_mode == "resident":
            stale_terminals = await (
                await db.execute(
                    """
                    SELECT id, environment_id, bridge_id
                    FROM terminal_sessions
                    WHERE agent_id = ?
                      AND status IN ('starting','attached','running','active','idle','recovering')
                      AND (? = '' OR id != ?)
                    """,
                    (req.agentId, terminal_id, terminal_id),
                )
            ).fetchall()
            for term in stale_terminals:
                await db.execute(
                    """
                    UPDATE terminal_sessions
                    SET status = 'stopped',
                        stopped_at = ?,
                        updated_at = ?,
                        error = COALESCE(NULLIF(error, ''), 'superseded_by_resident_takeover')
                    WHERE id = ?
                    """,
                    (now, now, term["id"]),
                )
                await _append_terminal_event(
                    db,
                    term["id"],
                    "superseded_by_resident_takeover",
                    json.dumps({
                        "agentId": req.agentId,
                        "residentBridge": bridge_id,
                        "newSessionMode": "resident",
                    }),
                )
                # Best-effort kill: enqueue 'stop' so the owning bridge
                # tears down the wrapper subprocess if still alive. If
                # the bridge is dead, the row is already marked stopped
                # so it doesn't matter that the control is never claimed.
                await _append_terminal_control(
                    db,
                    terminal_id=term["id"],
                    environment_id=term["environment_id"] or "",
                    bridge_id=term["bridge_id"] or "",
                    action="stop",
                    requested_by="resident-takeover",
                    body="",
                )
            if stale_terminals:
                # Clear agent_sessions.terminal_id binding for sessions
                # that pointed at any of the just-stopped terminals so
                # the dashboard stops rendering a ghost Console.
                stopped_ids = [t["id"] for t in stale_terminals]
                placeholders = ",".join(["?"] * len(stopped_ids))
                await db.execute(
                    f"""
                    UPDATE agent_sessions
                    SET terminal_id = '',
                        terminal_status = ''
                    WHERE agent_id = ?
                      AND terminal_id IN ({placeholders})
                    """,
                    (req.agentId, *stopped_ids),
                )
            await _upsert_resident_agent_session(
                db,
                agent_id=req.agentId,
                runtime=normalized_runtime,
                workspace=resolved_cwd,
                machine_id=req.machineId or "",
                session_handle=session_handle,
                runtime_config=runtime_config,
                bridge_id=bridge_id,
                capabilities=capabilities or [],
                now=now,
            )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_registered", {
                "agentId": req.agentId,
                "role": req.role,
                "runtime": normalized_runtime,
                "machineId": req.machineId or "",
                "sessionMode": normalized_session_mode,
            })
        return {
            "ok": True,
            "agentId": req.agentId,
            "role": req.role,
            "status": req.status or "idle",
            "runtime": normalized_runtime,
            "machineId": req.machineId or "",
            "bridgeId": bridge_id,
            "sessionMode": normalized_session_mode,
        }
    finally:
        await db.close()


@router.get("/agents/{agent_id}")
async def get_agent(agent_id: str, request: Request):
    db = await get_db()
    try:
        settings = await _load_settings(db)
        # Best-effort cache refresh — serve cached on a write-lock rather than 503 (see list_agents).
        try:
            refreshed_live_states = await _refresh_expired_agent_live_states(db, settings=settings, agent_ids=[agent_id])
            if refreshed_live_states:
                await db.commit()
        except sqlite3.OperationalError as exc:
            if not _is_lock_error(exc):
                raise
            try:
                await db.rollback()
            except Exception:
                pass
        cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        row = await cursor.fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        unread_map = await _get_unread_count_map(db, [agent_id])
        dispatch_map = await _get_dispatch_state_map(db, [agent_id])
        outbound_map = await _get_outbound_activity_map(db, [agent_id])
        entry = _live_state_get(agent_id) or {}
        payload = _agent_record_to_dict(row, entry.get("status") or row["status"], unread_map.get(agent_id, 0), dispatch_map.get(agent_id), live_reason=entry.get("reason"), outbound=outbound_map.get(agent_id))
        # Plan 5 Section C: read-path live-worker gate (in-memory correction only; the
        # writeback was removed 2026-06-18 to cut read-path writes — see the gate bodies).
        payload = await _enforce_live_worker_gate(payload, db, settings, agent_id)
        payload = await _enforce_env_reachable_gate(payload, db, settings, agent_id)
        return {"ok": True, "agentId": agent_id, "agent": payload}
    finally:
        await db.close()


_CONSOLE_TAIL_MAX_LINES = 200
_CONSOLE_TAIL_MAX_BYTES = 16 * 1024


async def _resolve_live_console_terminal(db, agent_id: str):
    """Resolve an agent's LIVE console terminal row.

    Prefers the terminal_sessions row pointed at by runtime_state.consoleTerminal.
    terminalId (managed claude) or runtime_state.virtualTerminalId (pi/hermes
    virtual). If that pointer is unset or points at an ended terminal, FALL BACK to
    the agent's newest genuinely-live PTY terminal (2026-06-17): the consoleTerminal
    pointer is only written on a register-with-console path, so a managed console that
    LAZY-STARTS on a message leaves it empty — console_tail/console_input then wrongly
    reported "no live console" while the dashboard (which resolves via the live terminal
    row) showed it. The fallback makes the MCP tools agree with the dashboard. Returns
    None only when the agent truly has no live console. Agent-scoped on purpose: callers
    can only reach a terminal *through* the agent, never by arbitrary id; the fallback
    only ever returns a LIVE row that belongs to this agent (no stale/foreign extras).
    """
    agent_row = await (
        await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (agent_id,))
    ).fetchone()
    if not agent_row:
        return None
    runtime_state = _json_loads_or(agent_row["runtime_state"], {})
    terminal_id = ""
    if isinstance(runtime_state, dict):
        console_terminal = runtime_state.get("consoleTerminal")
        if isinstance(console_terminal, dict):
            terminal_id = str(console_terminal.get("terminalId") or "").strip()
        if not terminal_id:
            terminal_id = str(runtime_state.get("virtualTerminalId") or "").strip()
    if terminal_id:
        terminal = await (
            await db.execute(
                "SELECT * FROM terminal_sessions WHERE id = ? AND agent_id = ?",
                (terminal_id, agent_id),
            )
        ).fetchone()
        if terminal and str(terminal["status"] or "").strip().lower() not in _TERMINAL_END_STATUSES:
            return terminal
    # Fallback: the agent's newest LIVE, non-virtual PTY terminal (the same live-terminal
    # source the dashboard renders), for lazy-started managed consoles whose pointer is unset.
    return await (
        await db.execute(
            "SELECT * FROM terminal_sessions WHERE agent_id = ? "
            "AND status IN ('starting','attached','running','active','idle','recovering') "
            "AND id NOT LIKE 'vterm_%' ORDER BY updated_at DESC LIMIT 1",
            (agent_id,),
        )
    ).fetchone()


@router.get("/agents/{agent_id}/console")
async def get_agent_console(agent_id: str, lines: int = 40):
    """Read the tail of an agent's console output, live or LAST RECORDED (read-only).

    Side-effect-free: never starts a worker. Resolves the agent's live console
    terminal via runtime_state; if none, falls back to the most recent terminal the
    agent had and returns its RECORDED tail with live=false, historical=true.

    Why the fallback exists (v0.2 WS-1). Until v0.2 this returned only "no live
    console", which made a DEAD worker's output — the case that matters most —
    unreachable by the agent that needed it. On 2026-08-07 the cause of a failed
    managed hermes launch sat in `terminal_sessions.output` for 2.5 hours while the
    requesting agent was told "No online environment can host managed hermes", and
    the operator had to relay the real error to a human. The bytes were never
    missing; nothing would serve them.
    """
    db = await get_db()
    try:
        terminal = await _resolve_live_console_terminal(db, agent_id)
        if not terminal:
            agent_row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone()
            if not agent_row:
                raise HTTPException(404, f"Agent '{agent_id}' not found")
            # Most recent terminal this agent had, whatever its state. Ordered by
            # created_at (not updated_at) so a late touch on an old row cannot
            # outrank the genuinely newest attempt.
            past = await (await db.execute(
                """
                SELECT id, status, output, error, stopped_at, updated_at, command
                FROM terminal_sessions
                WHERE agent_id = ?
                ORDER BY datetime(COALESCE(NULLIF(created_at, ''), '1970-01-01')) DESC, rowid DESC
                LIMIT 1
                """,
                (agent_id,),
            )).fetchone()
            recorded = str((past["output"] if past is not None else "") or "")
            if past is not None and (recorded.strip() or str(past["error"] or "").strip()):
                tail_lines = max(1, min(int(lines or 40), _CONSOLE_TAIL_MAX_LINES))
                output = _terminal_failure_tail(recorded, max_lines=tail_lines)
                cause = _terminal_failure_line(recorded) or str(past["error"] or "").strip()
                died_at = str(past["stopped_at"] or past["updated_at"] or "")
                status = str(past["status"] or "").strip().lower() or "unknown"
                return {
                    "ok": True,
                    "live": False,
                    "historical": True,
                    "terminalId": str(past["id"] or ""),
                    "status": status,
                    "stoppedAt": died_at,
                    "command": str(past["command"] or ""),
                    "failureLine": cause,
                    "lines": len(output.splitlines()) if output else 0,
                    "output": output,
                    "message": (
                        f"{agent_id} has NO live console. This is the last recorded output of "
                        f"terminal {past['id']} ({status}"
                        + (f" at {died_at}" if died_at else "")
                        + "), not a running session."
                    ),
                }
            return {
                "ok": True,
                "live": False,
                "historical": False,
                "message": f"{agent_id} has no live console (it lazy-starts on a message).",
            }
        # Drain any buffered output for this terminal so the tail is current,
        # then re-read the row to pick up the flushed bytes.
        await TERMINAL_OUTPUT_WRITES.flush_terminal(terminal["id"])
        terminal = await (
            await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (terminal["id"],))
        ).fetchone()
        tail_lines = max(1, min(int(lines or 40), _CONSOLE_TAIL_MAX_LINES))
        keys = terminal.keys()
        full_output = (terminal["output"] if "output" in keys else "") or ""
        screen_output = full_output
        terminal_id = str(terminal["id"] or "")
        if terminal_id and not terminal_id.startswith("vterm_"):
            try:
                live = _render_live_terminal_screen(terminal_id)
                if live:
                    screen_output = live[0]
                elif "\x1b" in full_output:
                    screen_output = await asyncio.to_thread(
                        _render_terminal_snapshot,
                        full_output,
                        int(terminal["cols"] or 0) if "cols" in keys else 100,
                        int(terminal["rows"] or 0) if "rows" in keys else 40,
                    )
            except Exception:
                screen_output = full_output
        clean = _ANSI_RE.sub("", screen_output)
        clean = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", clean)
        screen_lines = clean.splitlines()
        while screen_lines and not screen_lines[-1].strip():
            screen_lines.pop()
        selected = screen_lines[-tail_lines:]
        output = "\n".join(selected)
        if len(output.encode("utf-8", "ignore")) > _CONSOLE_TAIL_MAX_BYTES:
            output = output.encode("utf-8", "ignore")[-_CONSOLE_TAIL_MAX_BYTES:].decode("utf-8", "ignore")
        return {
            "ok": True,
            "live": True,
            "historical": False,
            "terminalId": terminal["id"],
            "status": terminal["status"] or "",
            "lines": len(selected),
            "output": output,
        }
    finally:
        await db.close()


@router.post("/agents/{agent_id}/console/input")
async def post_agent_console_input(agent_id: str, req: AgentConsoleInputRequest, request: Request):
    """Send input (keystrokes/text) into an agent's live console. Audited.

    SAFETY: the caller (`from`) must be a registered agent; the input is
    recorded against that caller in both the terminal control's requested_by
    and an `agent_console_input` audit event. Callers can only target the
    agent's own resolved console terminal — never an arbitrary terminal id.
    Managed agents only (v1). This explicit recovery/control path is intentionally
    independent of `insert_messages_via_console`, which gates only legacy automatic
    message delivery through a PTY. Disabling that legacy path must never disable
    deliberate console control.
    """
    db = await get_db()
    try:
        agent_row = await (await db.execute("SELECT id, runtime, session_mode FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        caller = str(req.from_ or "").strip()
        if not caller:
            raise HTTPException(400, "console input requires a `from` caller (the requesting agent id)")
        caller_row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (caller,))).fetchone()
        if not caller_row:
            raise HTTPException(403, f"caller '{caller}' is not a registered agent")

        settings = await _load_settings(db)
        terminal = await _resolve_live_console_terminal(db, agent_id)
        if not terminal:
            # Best-effort lazy-autostart the SAME way dispatch does so the
            # visible-TUI requirement is preserved. If nothing can be started
            # (no live session / offline env), return the clear message.
            started = await _ensure_managed_pty_for_dispatch(
                db,
                agent_id,
                runtime=str(agent_row["runtime"] or ""),
                settings=settings,
                requested_by=caller,
            )
            await db.commit()
            if not started:
                return {
                    "ok": False,
                    "live": False,
                    "message": f"{agent_id} has no live console; send a message to start it first.",
                }
            # Re-resolve via runtime_state (autostart publishes the pointer).
            terminal = await _resolve_live_console_terminal(db, agent_id)
            if not terminal:
                # The freshly-started terminal row exists but its runtime_state
                # pointer may not be the consoleTerminal shape yet (e.g. the
                # `starting` row from _ensure_managed_pty_for_dispatch). Use it
                # directly — it is agent-scoped (the helper only returns this
                # agent's own session terminal).
                started_id = started["terminal_id"] if "terminal_id" in started.keys() else started["id"]
                terminal = await (
                    await db.execute("SELECT * FROM terminal_sessions WHERE id = ?", (started_id,))
                ).fetchone()
            if not terminal:
                return {
                    "ok": False,
                    "live": False,
                    "message": f"{agent_id} has no live console; send a message to start it first.",
                }

        text = str(req.text or "")
        body = text + ("\r" if (req.enter is None or req.enter) else "")
        control_id = await _append_terminal_control(
            db,
            terminal_id=terminal["id"],
            environment_id=terminal["environment_id"],
            bridge_id=terminal["bridge_id"] or "",
            action="input",
            requested_by=caller,
            body=body,
        )
        await _append_terminal_event(
            db,
            terminal["id"],
            "agent_console_input",
            json.dumps({"from": caller, "controlId": control_id, "bytes": len(body)}),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("terminal_control_requested", {"terminalId": terminal["id"], "action": "input"})
        # HONESTY (C8, 2026-07-26). `ok` here means the control was QUEUED — nothing more. It was
        # being read as "the input landed and the runtime acted on it", and that is not a claim this
        # endpoint can make: an operator's project-s-manager issued two text writes and three bare-Enter
        # retries against a stuck managed-claude draft, ALL of which reached status='completed' with
        # handled_at set, while the draft never submitted. A completed control proves only that the
        # bridge wrote the bytes to the PTY; whether the TUI consumed them as a keypress is
        # unobservable from here. The tool lied to an AGENT, which then burned ~15 minutes of
        # critical path retrying a lever that could not work.
        #
        # Deliberately NOT verified here. Two reasons, and the second is why there is no byte-diff
        # affordance either:
        #   * confirming would mean waiting for the bridge's poll cycle inside this handler, and the
        #     service is single-worker by hard constraint (_LIVE_STATE_CACHE) — a blocking wait would
        #     stall every other request;
        #   * a tail diff CANNOT prove submission (review finding on `35cc646`). A managed claude
        #     repaints its spinner and footer continuously, so the console output changes constantly
        #     whether or not the keystroke was consumed. An earlier cut of this returned
        #     `consoleBytesBefore` for the caller to diff; that was a misleading affordance dressed
        #     as evidence, so it is gone rather than documented.
        # What is left is the honest shape: say it is queued, say submission is unknown, and point at
        # the only thing that actually settles it — a human or agent READING the console and judging
        # whether the draft is still sitting at the prompt.
        return {
            "ok": True,
            "live": True,
            "terminalId": terminal["id"],
            "controlId": control_id,
            "queued": True,
            # Tri-state on purpose: not False (no failure was observed) and not True (no submit was
            # observed). Unknown is the only defensible value, and it is not knowable from here.
            "submitted": None,
            "note": (
                "QUEUED, not confirmed. A completed control proves only that the bytes were "
                "written to the PTY — not that the runtime acted on them. Nothing this endpoint "
                "returns can confirm a submit; read the console with comms_console_tail and judge "
                "whether the draft is still at the prompt."
            ),
        }
    finally:
        await db.close()


@router.post("/agents/{agent_id}/rename")
async def rename_agent(agent_id: str, req: AgentRenameRequest, request: Request):
    validate_name(agent_id, "agent ID")
    new_agent_id = str(req.newAgentId or "").strip()
    validate_name(new_agent_id, "new agent ID")
    if new_agent_id == agent_id:
        return {"ok": True, "agentId": agent_id, "newAgentId": new_agent_id, "changed": False}

    db = await get_db()
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        agent = await cursor.fetchone()
        if not agent:
            await db.rollback()
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        existing = await (await db.execute("SELECT id FROM agents WHERE id = ?", (new_agent_id,))).fetchone()
        if existing:
            await db.rollback()
            raise HTTPException(409, f'Agent "{new_agent_id}" already exists')
        tombstone = await _agent_tombstone(db, new_agent_id)
        if tombstone:
            await db.rollback()
            raise HTTPException(409, f'Agent "{new_agent_id}" was intentionally removed before; clear that ID before reusing it')

        now = _now()
        await db.execute(
            """
            INSERT INTO agents (
                id, role, name, cwd, model, description, instructions, status, status_note,
                runtime, machine_id, launch_mode, session_mode, session_handle, managed_by,
                capabilities, runtime_config, runtime_state, registered_at, last_seen
            )
            SELECT ?, role, CASE WHEN name = id THEN ? ELSE name END, cwd, model, description,
                   instructions, status, status_note, runtime, machine_id, launch_mode,
                   session_mode, session_handle, managed_by, capabilities, runtime_config,
                   runtime_state, registered_at, ?
            FROM agents
            WHERE id = ?
            """,
            (new_agent_id, new_agent_id, now, agent_id),
        )
        for table, column in (
            ("agent_sessions", "agent_id"),
            ("spawn_specs", "agent_id"),
            ("spawn_requests", "agent_id"),
            ("bridge_instances", "agent_id"),
            ("read_receipts", "agent_id"),
            ("channel_members", "agent_id"),
        ):
            await db.execute(f"UPDATE {table} SET {column} = ? WHERE {column} = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE messages SET from_agent = ? WHERE from_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE messages SET to_agent = ? WHERE to_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE shared_artifacts SET from_agent = ? WHERE from_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE dispatch_runs SET from_agent = ? WHERE from_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE dispatch_runs SET target_agent = ? WHERE target_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE dispatch_controls SET from_agent = ? WHERE from_agent = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE channels SET created_by = ? WHERE created_by = ?", (new_agent_id, agent_id))
        await db.execute("UPDATE agents SET managed_by = ? WHERE managed_by = ?", (new_agent_id, agent_id))
        await db.execute("DELETE FROM agents WHERE id = ?", (agent_id,))
        await db.execute(
            """
            INSERT OR REPLACE INTO agent_tombstones (agent_id, removed_at, removed_by, bridge_id, reason)
            VALUES (?,?,?,?,?)
            """,
            (agent_id, now, req.requestedBy or "dashboard", "", f"renamed_to:{new_agent_id}"),
        )
        await db.commit()
        # Rename is DB-only: a still-running session is bootstrapped under the OLD id (now
        # tombstoned), so it is orphaned — its heartbeats bounce and it does NOT keep the new id
        # live. Surface that + the recovery in the response so the caller/dashboard doesn't have to
        # rediscover it by hand (2026-07-07: a rename silently orphaned the live session and notified
        # nobody). We report facts + a plain note; the dashboard can format the exact relaunch command.
        session_mode = str(agent["session_mode"] or "resident").strip().lower()
        runtime = str(agent["runtime"] or "").strip()
        # "Live" needs a FRESHNESS predicate, not merely a row that was never superseded.
        #
        # This asked `bridge_instances` for any row with an empty `superseded_by`, which is not the
        # same question. Those rows accumulate BY DESIGN (KNOWN_ISSUES.md, 2026-08-07 retraction) and
        # a bridge that died without a clean supersede keeps `superseded_by = ''` until the sweep's
        # `_reap_stale_orphan_bridges` gets to it. So a rename minutes after a crashed wrapper told
        # the operator "A live session is still running as '<old>' and is now orphaned — relaunch it",
        # sending them to recover a session that had already been dead for hours.
        #
        # `_agent_liveness` is the repo's single liveness predicate and already applies the exact
        # leases the status engine uses, so the note now agrees with the dot the operator is looking
        # at. Advisory text only — nothing here changes state either way — but a wrong instruction is
        # the same class of defect as a wrong status, and this file has spent a week on that class.
        liveness = await _agent_liveness(db, new_agent_id)
        had_live_bridge = bool(
            liveness.get("worker_live")
            or liveness.get("sidecar_live")
            or liveness.get("resident_bridge_fresh")
        )
        note = (
            f"History + session handle preserved under '{new_agent_id}'; old id '{agent_id}' is "
            f"tombstoned (sends to it are now rejected). "
            + (
                (
                    f"A live {session_mode} session is still running as '{agent_id}' and is now orphaned — "
                    f"re-register/relaunch it as '{new_agent_id}' "
                    + ("(dashboard Restart, or delete-session then send to cold-start a fresh worker) "
                       if session_mode == "managed"
                       else f"(relaunch the wrapper with the new id, e.g. --aify-agent {new_agent_id}) ")
                    + "so the live identity matches. "
                )
                if had_live_bridge else ""
            )
            + "Notify teammates to address the new id."
        )
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_renamed", {"oldAgentId": agent_id, "newAgentId": new_agent_id})
        return {
            "ok": True, "agentId": agent_id, "newAgentId": new_agent_id, "changed": True,
            "hadLiveBridge": had_live_bridge, "sessionMode": session_mode, "runtime": runtime,
            "note": note,
        }
    except Exception:
        try:
            await db.rollback()
        except Exception:
            pass
        raise
    finally:
        await db.close()


@router.post("/agents/{agent_id}/environment")
async def assign_agent_environment(agent_id: str, req: AgentEnvironmentAssignRequest, request: Request):
    validate_name(agent_id, "agent ID")
    environment_id = str(req.environmentId or "").strip()
    if not environment_id:
        raise HTTPException(400, "environmentId is required")

    db = await get_db()
    try:
        agent_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        agent = await agent_cursor.fetchone()
        if not agent:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        env_cursor = await db.execute("SELECT * FROM environments WHERE id = ?", (environment_id,))
        env_row = await env_cursor.fetchone()
        if not env_row:
            raise HTTPException(404, f'Environment "{environment_id}" not found')
        environment = _environment_record_to_dict(env_row)
        if str(environment.get("status") or "").lower() != "online":
            raise HTTPException(409, f'Environment "{environment_id}" is {environment.get("status") or "unknown"}, not online')

        runtime = _normalize_runtime(req.runtime or agent["runtime"] or "generic")
        if not _runtime_capability_for_environment(environment, runtime):
            raise HTTPException(400, f'Environment "{environment_id}" does not advertise runtime "{runtime}"')
        workspace, workspace_root = _workspace_for_environment(environment, req.workspace, agent["cwd"] or "")
        settings = await _load_settings(db)
        model = str(req.model if req.model is not None else (agent["model"] or "")).strip()
        if not model:
            if runtime == "codex":
                model = str(settings.get("managed_codex_model", DEFAULT_SETTINGS["managed_codex_model"])).strip()
            elif runtime == "claude-code":
                model = str(settings.get("managed_claude_model", DEFAULT_SETTINGS["managed_claude_model"])).strip()
            elif runtime == "pi":
                model = str(settings.get("managed_pi_model", DEFAULT_SETTINGS["managed_pi_model"])).strip()
        existing_runtime_config = _json_loads_or(agent["runtime_config"], {})
        requested_runtime_config = req.runtimeConfig or {}
        runtime_config = {**existing_runtime_config, **requested_runtime_config}
        if runtime == "codex" and not str(runtime_config.get("effort") or "").strip():
            runtime_config = {**runtime_config, "effort": str(settings.get("managed_codex_effort") or DEFAULT_SETTINGS["managed_codex_effort"]).strip()}
        elif runtime == "claude-code" and not str(runtime_config.get("effort") or "").strip():
            runtime_config = {**runtime_config, "effort": str(settings.get("managed_claude_effort") or DEFAULT_SETTINGS["managed_claude_effort"]).strip()}
        elif runtime == "pi" and not str(runtime_config.get("effort") or runtime_config.get("thinking") or "").strip():
            pi_effort = str(settings.get("managed_pi_effort") or DEFAULT_SETTINGS["managed_pi_effort"]).strip()
            if pi_effort:
                runtime_config = {**runtime_config, "effort": pi_effort}
        now = _now()
        previous_runtime = _normalize_runtime(agent["runtime"] or runtime)
        latest_session = await (await db.execute(
            """
            SELECT *
            FROM agent_sessions
            WHERE agent_id = ?
            ORDER BY
                CASE WHEN COALESCE(NULLIF(session_handle, ''), '') != '' THEN 0 ELSE 1 END,
                last_seen DESC
            LIMIT 1
            """,
            (agent_id,),
        )).fetchone()
        latest_session_handle = str((latest_session["session_handle"] if latest_session else "") or "").strip()
        agent_runtime_state = _json_loads_or(agent["runtime_state"], {})
        state_handle = _runtime_handle_from_state(previous_runtime, agent_runtime_state)
        preserve_handle = ""
        if previous_runtime == runtime:
            preserve_handle = str(agent["session_handle"] or latest_session_handle or state_handle or "").strip()
        preserved_runtime_state = _runtime_state_with_handle(runtime, {}, preserve_handle)

        spec_cursor = await db.execute(
            "SELECT * FROM spawn_specs WHERE agent_id = ? ORDER BY updated_at DESC LIMIT 1",
            (agent_id,),
        )
        spec = await spec_cursor.fetchone()
        if spec:
            spec_id = spec["id"]
            await db.execute(
                """
                UPDATE spawn_specs
                SET environment_id = ?, runtime = ?, workspace = ?, model = ?, metadata = ?, updated_at = ?
                WHERE agent_id = ?
                """,
                (
                    environment_id,
                    runtime,
                    workspace,
                    model,
                    json.dumps({**_json_loads_or(spec["metadata"], {}), **({"runtimeConfig": runtime_config} if runtime_config else {})}),
                    now,
                    agent_id,
                ),
            )
        else:
            spec_id = f"spec_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            await db.execute(
                """
                INSERT INTO spawn_specs (
                    id, agent_id, environment_id, runtime, workspace, model, profile, mode,
                    system_prompt, standing_instructions, env_vars, channel_ids, budget_policy,
                    context_policy, restart_policy, metadata, created_at, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    spec_id,
                    agent_id,
                    environment_id,
                    runtime,
                    workspace,
                    model,
                    "",
                    "managed-warm",
                    "",
                    agent["instructions"] or "",
                    "{}",
                    "[]",
                    "{}",
                    "{}",
                    "{}",
                    json.dumps({"createdBy": req.requestedBy or "dashboard", "assignedFromDashboard": True, **({"runtimeConfig": runtime_config} if runtime_config else {})}),
                    now,
                    now,
                ),
            )

        await db.execute(
            """
            UPDATE agent_sessions
            SET environment_id = ?,
                runtime = ?,
                workspace = ?,
                session_handle = ?,
                spawn_spec_id = COALESCE(NULLIF(spawn_spec_id, ''), ?),
                status = CASE WHEN status IN ('starting','running','recovering','restarting') THEN 'lost' ELSE status END,
                ended_at = CASE WHEN status IN ('starting','running','recovering','restarting') THEN COALESCE(ended_at, ?) ELSE ended_at END,
                last_seen = ?
            WHERE agent_id = ?
            """,
            (environment_id, runtime, workspace, preserve_handle, spec_id, now, now, agent_id),
        )
        session_cursor = await db.execute(
            "SELECT id FROM agent_sessions WHERE agent_id = ? ORDER BY last_seen DESC LIMIT 1",
            (agent_id,),
        )
        existing_session = await session_cursor.fetchone()
        if not existing_session:
            session_id = f"sess_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
            await db.execute(
                """
                INSERT INTO agent_sessions (
                    id, agent_id, environment_id, runtime, workspace, mode,
                    owner_mode, owner_bridge_id, terminal_id, terminal_status, terminal_command, terminal_workspace,
                    process_id, session_handle,
                    app_server_url, spawn_spec_id, spawn_request_id, capabilities, telemetry, status,
                    started_at, last_seen, ended_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    session_id,
                    agent_id,
                    environment_id,
                    runtime,
                    workspace,
                    "managed-warm",
                    "managed",
                    "",
                    "",
                    "",
                    "",
                    "",
                    "",
                    preserve_handle,
                    "",
                    spec_id,
                    None,
                    json.dumps({"persistent": True, "nativeResume": bool(preserve_handle), "bridgeResume": True, "adopted": True}),
                    "{}",
                    "stopped",
                    now,
                    now,
                    now,
                ),
            )
        await db.execute(
            """
            UPDATE spawn_requests
            SET environment_id = ?,
                runtime = ?,
                workspace = ?,
                workspace_root = ?,
                updated_at = ?
            WHERE agent_id = ?
              AND status IN ('queued','claimed','starting')
            """,
            (environment_id, runtime, workspace, workspace_root, now, agent_id),
        )
        capabilities = _default_capabilities_for(runtime, "managed", preserve_handle, runtime_config)
        await db.execute(
            """
            UPDATE agents
            SET cwd = ?,
                model = ?,
                runtime = ?,
                machine_id = ?,
                launch_mode = 'none',
                session_mode = 'managed',
                session_handle = ?,
                capabilities = ?,
                runtime_config = ?,
                runtime_state = ?,
                status = CASE WHEN status = 'stopped' THEN status ELSE 'offline' END,
                last_seen = ?
            WHERE id = ?
            """,
            (
                workspace,
                model,
                runtime,
                _normalize_machine_id(environment.get("machineId")),
                preserve_handle,
                json.dumps(capabilities),
                json.dumps(runtime_config),
                json.dumps(preserved_runtime_state),
                now,
                agent_id,
            ),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_environment_assigned", {"agentId": agent_id, "environmentId": environment_id})
        return {
            "ok": True,
            "agentId": agent_id,
            "environmentId": environment_id,
            "runtime": runtime,
            "workspace": workspace,
            "spawnSpecId": spec_id,
        }
    finally:
        await db.close()


@router.delete("/agents/{agent_id}")
async def unregister_agent(agent_id: str, request: Request):
    db = await get_db()
    try:
        # fix/hermes-leak P2 (REMOVE): for a MANAGED agent, tear the triad down by
        # signalling the bridge BEFORE the agent record is gone. We cannot use a
        # terminal_control here: deleting the agent cascades agents → agent_sessions
        # → terminal_sessions → terminal_controls, so any control emitted in this
        # request is wiped by the same delete. Instead REMOVE drives the triad reap
        # through the SAME agent-control STOP path (status=stopped + the bridge's
        # managed-hermes terminal stop reaps the triad), committed in its own
        # transaction, THEN tombstones. This makes REMOVE = STOP-then-tombstone, so
        # the surviving stop control (claimed before the tombstone delete) carries
        # the triad-reap. Resident agents are skipped (operator's own session).
        cursor = await db.execute("SELECT session_mode FROM agents WHERE id = ?", (agent_id,))
        agent_row = await cursor.fetchone()
        managed = bool(agent_row) and _normalize_session_mode(agent_row["session_mode"] or "resident") == "managed"
        if managed:
            now = _now()
            await db.execute(
                "UPDATE agents SET status = 'stopped', status_note = ?, launch_mode = 'none', last_seen = ? WHERE id = ?",
                ("Removed from dashboard; tearing down managed session.", now, agent_id),
            )
            await _request_stop_agent_terminals(
                db, agent_id, requested_by="api", now=now, reap_triad=True,
            )
            await db.commit()
        deleted = await _remove_agent_record(
            db,
            agent_id,
            removed_by="api",
            reason="delete_agent",
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("agent_removed", {"agentId": agent_id})
        return {"ok": deleted > 0, "agentId": agent_id}
    finally:
        await db.close()


# Body sentinel prefix on a `stop` terminal control that must ALSO reap the
# MANAGED-HERMES triad (gateway host + delivery loop + daemon), not just the PTY
# (fix/hermes-leak P2). Used by REMOVE: after the agent row is deleted the claim
# can no longer resolve session_mode, so the sentinel carries the triad-reap
# intent forward. The bridge honors runtime=hermes + (sessionMode=managed OR this
# sentinel). The human-readable suffix is preserved for the console.
_REAP_TRIAD_BODY_SENTINEL = "__aify_reap_triad__"


async def _request_stop_agent_terminals(
    db, agent_id: str, *, requested_by: str, now: str, reap_triad: bool = False,
) -> int:
    """Stop an agent's live MANAGED terminals — an operator Stop must kill the
    running console/TUI, since aify-comms is the lifecycle driver for managed
    sessions (operator-reported 2026-05-31: Stop interrupted the run + marked the
    agent stopped but left the host TUI running). Appends a 'stop' terminal
    control (the bridge's terminal-control poll reaps the PTY) and marks the
    terminal 'stopping'. Skips synthetic (vterm_) and already terminal-state
    rows. Returns the number of terminals signaled.

    reap_triad (fix/hermes-leak P2): stamp the body sentinel so a MANAGED-HERMES
    stop also tears down the detached triad (gateway/loop/daemon) on the bridge,
    even when the agent row is already gone (REMOVE) and session_mode can't be
    resolved at claim time."""
    cursor = await db.execute(
        """
        SELECT id, environment_id, bridge_id, session_id FROM terminal_sessions
        WHERE agent_id = ?
          AND id NOT LIKE 'vterm_%'
          AND status IN ('starting', 'attached', 'running', 'active', 'idle', 'recovering', 'stopping')
        """,
        (agent_id,),
    )
    stop_body = "Agent stopped from dashboard."
    if reap_triad:
        stop_body = f"{_REAP_TRIAD_BODY_SENTINEL} {stop_body}"
    count = 0
    for t in await cursor.fetchall():
        await _append_terminal_control(
            db,
            terminal_id=t["id"],
            environment_id=t["environment_id"] or "",
            bridge_id=t["bridge_id"] or "",
            action="stop",
            requested_by=requested_by,
            body=stop_body,
        )
        await db.execute(
            "UPDATE terminal_sessions SET status = 'stopping', updated_at = ? WHERE id = ?",
            (now, t["id"]),
        )
        if t["session_id"]:
            await db.execute(
                "UPDATE agent_sessions SET terminal_status = 'stopping', last_seen = ? WHERE id = ?",
                (now, t["session_id"]),
            )
        count += 1
    return count


@router.post("/agents/{agent_id}/control")
async def control_agent(agent_id: str, req: AgentControlRequest, request: Request):
    action = str(req.action or "").strip().lower()
    if action not in {"interrupt", "stop", "resume", "start"}:
        raise HTTPException(400, f'Unsupported agent control action "{req.action}"')

    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
        agent = await cursor.fetchone()
        if not agent:
            raise HTTPException(404, f"Agent '{agent_id}' not found")

        now = _now()

        # START (2026-07-14). A managed agent with NO session row could not be started from the
        # dashboard at all: the Console tab returns early on "no session" (above the start
        # buttons, which all need a session id), so the only way to bring one up was to send it a
        # message and hope. Operator: "why can't I start hermes models?" — the cold-start itself
        # was never broken; there was simply no button.
        #
        # This is the SAME mechanism the send path uses (_coldstart_spawn_request_for_dispatch):
        # create a spawn request, a bridge claims it, registers a session and brings the worker
        # up — resuming the agent's saved session handle when it has one, which for the hermes
        # coders means their existing conversation (lc-coder alone is 12,780 messages).
        if action == "start":
            if _normalize_session_mode(agent["session_mode"] or "resident") == "resident":
                raise HTTPException(
                    409,
                    f'Agent "{agent_id}" is resident — its terminal is the CLI you launched, '
                    "not a dashboard-owned worker. Switch it to managed to start one from here.",
                )
            # ALLOWLIST, never a blocklist (fixed 2026-07-26). This gate used to be
            # `status NOT IN ('stopped','failed','ended','cancelled')`, which silently treats
            # every status NOT on that list as LIVE. `lost` is not on it — so an agent whose
            # worker was lost months ago read as "already running" forever: Start returned
            # alreadyRunning, no spawn request was ever created, the agent stayed `available`,
            # and clicking again just repeated the toast. Live-reproduced on the whole ef- team
            # (project-e-manager / ef-coder-lead / ef-tech-lead / project-e-tester — four sessions stuck
            # `lost` with ended_at 2026-04-30), which were permanently unstartable from the
            # dashboard. Note the asymmetry that made it invisible: derive() correctly reported
            # `available` off real liveness, so status and this gate disagreed.
            #
            # Use the canonical live sets instead, so a new session status can never silently
            # mean "live" here again. The union of both is deliberate: LIVE_SESSION_STATUSES is
            # the session-row set the reconcilers use, _LIVE_SESSION_STATUSES the narrower
            # status-engine set that also covers restarting/cli-takeover. A row must ALSO not be
            # marked ended — a live status with ended_at set is a stale row the reconcilers heal,
            # and trusting it would re-create exactly this permanent block.
            _start_live_statuses = sorted(
                {s.lower() for s in LIVE_SESSION_STATUSES}
                | {s.lower() for s in _LIVE_SESSION_STATUSES}
            )
            _live_ph = ",".join("?" for _ in _start_live_statuses)
            live = await (await db.execute(
                f"""
                SELECT id FROM agent_sessions
                WHERE agent_id = ?
                  AND LOWER(COALESCE(status,'')) IN ({_live_ph})
                  AND COALESCE(ended_at,'') = ''
                LIMIT 1
                """,
                (agent_id, *_start_live_statuses),
            )).fetchone()
            if live:
                # Already running — starting again would spawn a duplicate worker.
                return {"ok": True, "agentId": agent_id, "action": "start", "alreadyRunning": True}
            settings = await _load_settings(db)
            started = await _coldstart_spawn_request_for_dispatch(
                db,
                agent_id,
                runtime=_normalize_runtime(agent["runtime"] or ""),
                settings=settings,
                requested_by=req.from_agent or "dashboard",
            )
            await db.commit()
            if not started:
                # _coldstart returns False for an already-pending/booting spawn too (idempotent
                # success, not a failure). Clicking Start twice during a slow boot — before the
                # session row exists — must not surface a false "no environment bridge" error.
                if await _has_pending_or_booting_spawn_request(db, agent_id):
                    return {"ok": True, "agentId": agent_id, "action": "start", "spawnPending": True}
                raise HTTPException(
                    409,
                    f'Could not start "{agent_id}" — no environment bridge is available to run it. '
                    "Start one on its host with `aify-comms`.",
                )
            await _invalidate_agent_live_state(db, agent_id)
            return {"ok": True, "agentId": agent_id, "action": "start", "spawnRequested": True}
        active_run = await _get_blocking_active_run(db, agent_id)
        control_id = ""
        if action in {"interrupt", "stop"}:
            if active_run:
                control_id = await _append_dispatch_control(
                    db,
                    active_run["runId"],
                    from_agent=req.from_agent or "dashboard",
                    action="interrupt",
                    body=req.body or f"Agent {action} requested from dashboard.",
                )
            elif action == "interrupt":
                raise HTTPException(409, f'Agent "{agent_id}" has no active run to interrupt')

        cancelled_queued = 0
        if action == "stop":
            queued_cursor = await db.execute(
                "SELECT id FROM dispatch_runs WHERE target_agent = ? AND status = 'queued'",
                (agent_id,),
            )
            queued_rows = await queued_cursor.fetchall()
            for row in queued_rows:
                await db.execute(
                    "UPDATE dispatch_runs SET status = 'cancelled', summary = ?, finished_at = ? WHERE id = ?",
                    (f'Agent "{agent_id}" was stopped from the dashboard before the run could start.', now, row["id"]),
                )
                await _append_dispatch_event(db, row["id"], "agent_stopped", "Agent stopped from dashboard")
                cancelled_queued += 1
            stop_note = "Stopped from dashboard. Resume to allow wake/dispatch again."
            if _normalize_session_mode(agent["session_mode"] or "resident") == "resident":
                stop_note = "Resident session stop requested from dashboard; live bridge should terminate the CLI host."
            await db.execute(
                """
                UPDATE agents
                SET status = 'stopped', status_note = ?, launch_mode = 'none', last_seen = ?
                WHERE id = ?
                """,
                (stop_note, now, agent_id),
            )
            # Kill the managed console/TUI too — aify-comms is the lifecycle driver
            # for managed sessions, so Stop must tear down the running terminal
            # instead of leaving an abandoned TUI (operator-reported 2026-05-31).
            # Resident windows are the operator's OWN process; the bridge teardown
            # handles those (see stop_note), so this is managed-only.
            if _normalize_session_mode(agent["session_mode"] or "resident") == "managed":
                await _request_stop_agent_terminals(
                    db, agent_id, requested_by=req.from_agent or "dashboard", now=now,
                )
        elif action == "resume":
            await db.execute(
                """
                UPDATE agents
                SET status = 'idle', status_note = '', launch_mode = CASE WHEN launch_mode = 'none' THEN 'detached' ELSE launch_mode END,
                    last_seen = ?
                WHERE id = ?
                """,
                (now, agent_id),
            )

        await db.commit()
        updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        settings = await _load_settings(db)
        status = await _compute_agent_status(updated, db)
        dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast(
                "agent_control_requested",
                {"agentId": agent_id, "action": action, "controlId": control_id, "cancelledQueued": cancelled_queued},
            )
        await _broadcast_agent_status(ws, db, agent_id)
        return {
            "ok": True,
            "agentId": agent_id,
            "action": action,
            "controlId": control_id,
            "cancelledQueued": cancelled_queued,
            "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
        }
    finally:
        await db.close()


@router.patch("/agents/{agent_id}")
async def update_agent(agent_id: str, req: AgentStatusUpdate, request: Request):
    db = await get_db()
    try:
        note = getattr(req, 'note', None) or ''
        status_val = f"{req.status}: {note}" if note else req.status
        cursor = await db.execute(
            "UPDATE agents SET status = ?, status_note = ?, last_seen = ? WHERE id = ?",
            (req.status, note, _now(), agent_id)
        )
        await db.commit()
        if cursor.rowcount == 0:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        ws = await _get_ws(request)
        if ws:
            # Keep req.status authoritative (operator-set), enrich with the note
            # so dashboards can render it on the agent's row without a refetch.
            await ws.broadcast("agent_status", {"agentId": agent_id, "status": req.status, "statusNote": note})
        return {"ok": True, "agentId": agent_id, "status": status_val, "statusRaw": req.status, "statusNote": note}
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/session-handle")
async def update_agent_session_handle(agent_id: str, req: AgentSessionHandleUpdate, request: Request):
    validate_name(agent_id, "agent ID")
    # Drop unexpanded shell placeholders ("$HERMES_SESSION_ID", "${VAR}") so a
    # literal is never stored as the resume handle — see _sanitize_session_handle.
    session_handle = _sanitize_session_handle(req.sessionHandle)
    if len(session_handle) > 512:
        raise HTTPException(400, "sessionHandle must be 512 characters or fewer")
    db = await get_db()
    try:
        now = _now()
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")

        # ── Sticky session identity + new-id guard (governance, 2026-05-30) ──
        # The bridge heartbeat (session-handle-heartbeat.js, requestedBy=
        # "bridge-heartbeat") continuously reports the runtime's *discovered*
        # session id. We must NOT silently overwrite the persisted handle when
        # that discovered id DRIFTS from what we already pinned — a drift is the
        # observable symptom of a split (agent landed on a fresh id) or a merge
        # (two agents converging on one id). Instead we park the proposed id in
        # `pending_session_id`, flag the agent `session-changed`, and KEEP
        # delivery pointed at the old handle until the operator resolves it.
        #
        # Scope is deliberately narrow so we never break the existing flows:
        #   • First-id auto-accept — no persisted handle yet → accept (current).
        #   • Same id re-reported → no-op (no pending, no churn).
        #   • Clearing (empty handle) → allowed (heal paths clear poisoned ids).
        #   • Deliberate operator re-pin (any other requestedBy, e.g. dashboard
        #     manual set, console attach) → unguarded, as before.
        #   • Re-register (POST /agents) is a separate write site and remains a
        #     full state refresh — it is NOT routed through here.
        requested_by = str(req.requestedBy or "").strip()
        persisted_handle = str(row["session_handle"] or "").strip()

        # ── Cross-agent collision guard (root-cause fix, 2026-05-31) ──
        # A runtime session id must be owned by at most ONE live agent. Never let
        # agent X ADOPT a session id that a DIFFERENT LIVE agent already owns —
        # the resident<->managed invariant. (Incident: graph-lead adopted
        # comms-lead's live resident id 651b895f at 06:07; the kill-prior
        # reaper then turned that collision fatal.) This fires for ANY source
        # (capture, heartbeat, manual set) and covers the first-id case too. Park
        # the colliding id as `pending_session_id` and KEEP this agent's own
        # handle (empty stays empty → the agent launches fresh and captures its
        # OWN id, which won't collide). A stale/dead owner is NOT a collision
        # (the id is free to reassign) — _session_handle_live_owner gates on
        # heartbeat freshness.
        if session_handle and session_handle != persisted_handle:
            _settings_g = await _load_settings(db)
            _owner = await _session_handle_live_owner(
                db, session_handle, exclude_agent_id=agent_id,
                lease_seconds=_settings_g.get("resident_lease_seconds", 150),
            )
            if _owner:
                _note = (
                    f"session-collision: reported id '{session_handle}' is already owned by live "
                    f"agent '{_owner['agentId']}' ({_owner['sessionMode']}); kept own handle. "
                    "Two live agents must not share one session id."
                )
                await db.execute(
                    "UPDATE agents SET pending_session_id = ?, status_note = ?, last_seen = ? WHERE id = ?",
                    (session_handle, _note, now, agent_id),
                )
                await db.commit()
                updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
                settings = await _load_settings(db)
                status = await _compute_agent_status(updated, db)
                dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
                ws = await _get_ws(request)
                if ws:
                    await ws.broadcast("agent_session_changed", {
                        "agentId": agent_id,
                        "sessionHandle": persisted_handle,
                        "pendingSessionId": session_handle,
                        "collisionWith": _owner["agentId"],
                    })
                return {
                    "ok": True,
                    "agentId": agent_id,
                    "state": "session-collision",
                    "collisionWith": _owner["agentId"],
                    # Delivery keeps targeting THIS agent's own handle; the
                    # colliding id is NOT adopted.
                    "sessionHandle": persisted_handle,
                    "pendingSessionId": session_handle,
                    "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
                }

        # Auto-confirm (2026-06-04): when ON (default), a SAFE self-change — the
        # cross-agent collision guard above already returned for a live-owned id —
        # is adopted immediately (fall through to the bind path below) instead of
        # parked. This breaks the managed-claude session-changed → stale-console-
        # owner → recycle loop. When OFF, park as `pending_session_id` and wait for
        # a manual Confirm (the original sticky-identity governance behavior).
        _auto_confirm_sid = bool(
            (await _load_settings(db)).get(
                "auto_confirm_session_id", DEFAULT_SETTINGS["auto_confirm_session_id"]
            )
        )
        # FRESH-START GUARD (2026-06-12, the ci-manager lost-context incident): auto-adopt
        # exists for SAFE self-changes (a compaction/resume issues a new id that CARRIES the
        # context). But when the live terminal started FRESH (its command has no --resume —
        # e.g. the wrapper dropped an unresumable handle after days offline), the reported id
        # is an EMPTY session: adopting it overwrites the pinned handle of the real
        # context-bearing session, and every later Restart then "correctly" resumes the empty
        # one. Park such ids for manual Confirm instead, even when auto-confirm is ON.
        _fresh_start_terminal = False
        if (
            _auto_confirm_sid
            and requested_by == "bridge-heartbeat"
            and session_handle
            and persisted_handle
            and session_handle != persisted_handle
        ):
            try:
                _lt = await (await db.execute(
                    "SELECT command FROM terminal_sessions WHERE agent_id = ? "
                    "AND status IN ('starting','attached','running','active','idle') "
                    "AND id NOT LIKE 'vterm_%' ORDER BY datetime(COALESCE(updated_at, created_at)) DESC LIMIT 1",
                    (agent_id,),
                )).fetchone()
                if _lt is not None:
                    _fresh_start_terminal = "--resume" not in str(_lt["command"] or "")
            except Exception:
                _fresh_start_terminal = False
        if (
            requested_by == "bridge-heartbeat"
            and session_handle
            and persisted_handle
            and session_handle != persisted_handle
            and (not _auto_confirm_sid or _fresh_start_terminal)
        ):
            await db.execute(
                """
                UPDATE agents
                SET pending_session_id = ?,
                    status_note = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    session_handle,
                    (
                        f"session-changed: reported id '{session_handle}' differs from "
                        f"pinned '{persisted_handle}'. Confirm new or keep current."
                    ),
                    now,
                    agent_id,
                ),
            )
            await db.commit()
            updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
            settings = await _load_settings(db)
            status = await _compute_agent_status(updated, db)
            dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
            ws = await _get_ws(request)
            if ws:
                await ws.broadcast("agent_session_changed", {
                    "agentId": agent_id,
                    "sessionHandle": persisted_handle,
                    "pendingSessionId": session_handle,
                })
            return {
                "ok": True,
                "agentId": agent_id,
                "state": "session-changed",
                # Delivery still targets the OLD (persisted) handle — unchanged.
                "sessionHandle": persisted_handle,
                "pendingSessionId": session_handle,
                "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
            }

        runtime = _normalize_runtime(row["runtime"] or "generic")
        session_mode = _normalize_session_mode(row["session_mode"] or "resident")
        runtime_config = _json_loads_or(row["runtime_config"], {})
        runtime_state = _runtime_state_replacing_handle(runtime, row["runtime_state"], session_handle)
        capabilities = _default_capabilities_for(runtime, session_mode, session_handle, runtime_config)
        registered_handle = _runtime_state_with_handle(runtime, {}, session_handle)

        # G3 (2026-06-03): advisory (non-blocking) warning when the handle being
        # bound is already owned by a DIFFERENT live agent. The strict cross-agent
        # collision guard above already HARD-BLOCKS the `handle != persisted` live
        # case; this warning covers the remaining binds (e.g. re-pinning the same
        # handle another live agent already shares) so the operator sees that two
        # live agents are pointing at one native session id.
        handle_share_warning = ""
        if session_handle:
            _settings_g3 = await _load_settings(db)
            _owner_g3 = await _session_handle_live_owner(
                db, session_handle, exclude_agent_id=agent_id,
                lease_seconds=_settings_g3.get("resident_lease_seconds", 150),
            )
            if _owner_g3:
                handle_share_warning = (
                    f"session id '{session_handle}' is also owned by live agent "
                    f"'{_owner_g3['agentId']}' ({_owner_g3['sessionMode']}); two live agents "
                    "should not share one native session."
                )
        await db.execute(
            """
            UPDATE agents
            SET session_handle = ?,
                pending_session_id = '',
                runtime_state = ?,
                capabilities = ?,
                status_note = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (
                session_handle,
                json.dumps(runtime_state),
                json.dumps(capabilities),
                f"Session handle set by {req.requestedBy or 'operator'}." if session_handle else f"Session handle cleared by {req.requestedBy or 'operator'}.",
                now,
                agent_id,
            ),
        )
        latest_session = await (await db.execute(
            """
            SELECT id, capabilities, telemetry
            FROM agent_sessions
            WHERE agent_id = ?
              AND runtime = ?
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (agent_id, runtime),
        )).fetchone()
        if latest_session:
            session_telemetry = _json_loads_or(latest_session["telemetry"], {})
            if registered_handle:
                session_telemetry["registeredHandle"] = registered_handle
            else:
                session_telemetry.pop("registeredHandle", None)
            session_capabilities = _session_capabilities_replacing_handle(latest_session["capabilities"], session_handle)
            await db.execute(
                """
                UPDATE agent_sessions
                SET session_handle = ?,
                    capabilities = ?,
                    telemetry = ?,
                    last_seen = ?
                WHERE id = ?
                """,
                (
                    session_handle,
                    json.dumps(session_capabilities),
                    json.dumps(session_telemetry),
                    now,
                    latest_session["id"],
                ),
            )
        await db.commit()

        updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        settings = await _load_settings(db)
        status = await _compute_agent_status(updated, db)
        dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_session_handle_updated", {"agentId": agent_id, "sessionHandle": session_handle})
        handle_response = {
            "ok": True,
            "agentId": agent_id,
            "sessionHandle": session_handle,
            "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
        }
        if handle_share_warning:
            handle_response["warning"] = handle_share_warning
        return handle_response
    finally:
        await db.close()


@router.post("/agents/{agent_id}/session/confirm")
async def confirm_agent_session(agent_id: str, req: AgentSessionResolveRequest, request: Request):
    """Sticky session identity (governance, 2026-05-30): operator confirms the
    NEW (pending) session id. Re-pins `session_handle := pending_session_id`,
    clears the pending id, and exits the `session-changed` state. Delivery now
    follows the new id. Idempotent: a 409 is returned if there is no pending id
    to confirm (nothing to resolve).
    """
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        now = _now()
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        pending = str(row["pending_session_id"] or "").strip()
        if not pending:
            raise HTTPException(409, f"Agent '{agent_id}' has no pending session id to confirm")

        runtime = _normalize_runtime(row["runtime"] or "generic")
        session_mode = _normalize_session_mode(row["session_mode"] or "resident")
        runtime_config = _json_loads_or(row["runtime_config"], {})
        # Re-pin: the new id becomes the live handle. Mirror the normal handle
        # write so runtime_state / capabilities stay consistent with the handle.
        runtime_state = _runtime_state_replacing_handle(runtime, row["runtime_state"], pending)
        capabilities = _default_capabilities_for(runtime, session_mode, pending, runtime_config)
        await db.execute(
            """
            UPDATE agents
            SET session_handle = ?,
                pending_session_id = '',
                runtime_state = ?,
                capabilities = ?,
                status_note = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (
                pending,
                json.dumps(runtime_state),
                json.dumps(capabilities),
                f"session-changed resolved: re-pinned to '{pending}' by {req.requestedBy or 'operator'}.",
                now,
                agent_id,
            ),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        settings = await _load_settings(db)
        status = await _compute_agent_status(updated, db)
        dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_session_handle_updated", {"agentId": agent_id, "sessionHandle": pending})
        return {
            "ok": True,
            "agentId": agent_id,
            "resolution": "confirm",
            "sessionHandle": pending,
            "pendingSessionId": "",
            "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
        }
    finally:
        await db.close()


@router.post("/agents/{agent_id}/session/keep")
async def keep_agent_session(agent_id: str, req: AgentSessionResolveRequest, request: Request):
    """Sticky session identity (governance, 2026-05-30): operator keeps the
    CURRENT (persisted) session id. Clears `pending_session_id`, leaves
    `session_handle` untouched, and surfaces the runtime's resume command so the
    operator can re-attach the agent to the persisted id (e.g. the agent drifted
    onto a fresh id and must be resumed back onto the pinned one). Idempotent:
    409 if there is no pending id to keep.
    """
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        now = _now()
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        pending = str(row["pending_session_id"] or "").strip()
        if not pending:
            raise HTTPException(409, f"Agent '{agent_id}' has no pending session id to keep")

        persisted_handle = str(row["session_handle"] or "").strip()
        runtime = _normalize_runtime(row["runtime"] or "generic")
        # Resume command for the operator to re-attach to the persisted id,
        # sourced from the runtime adapter (Python mirror of the JS contract).
        resume_command = ""
        try:
            from service.runtimes import adapter_for
            resume_command = adapter_for(runtime).resume_command(persisted_handle, agent_id=agent_id)
        except Exception:
            resume_command = ""
        await db.execute(
            """
            UPDATE agents
            SET pending_session_id = '',
                status_note = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (
                (
                    f"session-changed resolved: keeping pinned id '{persisted_handle}' "
                    f"(resume: {resume_command}) by {req.requestedBy or 'operator'}."
                    if resume_command
                    else f"session-changed resolved: keeping pinned id '{persisted_handle}' by {req.requestedBy or 'operator'}."
                ),
                now,
                agent_id,
            ),
        )
        await db.commit()
        updated = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        settings = await _load_settings(db)
        status = await _compute_agent_status(updated, db)
        dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_session_handle_updated", {"agentId": agent_id, "sessionHandle": persisted_handle})
        return {
            "ok": True,
            "agentId": agent_id,
            "resolution": "keep",
            "sessionHandle": persisted_handle,
            "pendingSessionId": "",
            "resumeCommand": resume_command,
            "agent": _agent_record_to_dict(updated, status, 0, dispatch_state),
        }
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/session-mode")
async def switch_agent_session_mode(agent_id: str, req: AgentSessionModeSwitchRequest, request: Request):
    """Plan 6 C1 (2026-05-26): operator-driven resident/managed mode flip.

    Today the wrapper auto-detects via `[ -t 0 ]`; this endpoint lets the
    operator override the agent's `session_mode` regardless of how the
    wrapper was launched. Edge cases the server protects against (unless
    `force=true` is passed):

    - Active dispatch run in flight -> 409 (switching mid-turn would
      stall the run; wait for it to finish).

    (The former hermes-without-gatewayUrl 409 guard was removed: under the
    api_server model resident hermes resumes its pinned session via
    `--resume` and never needs a gateway URL — it was a tui_gateway-era
    requirement.)

    Audit log: a `dispatch_events` row of type
    `mode_switch_<old>_to_<new>` is appended with body
    `agentId=<id> by=<requestedBy>`, providing traceability without a
    new table.

    State-transition side effects (C2):
    - resident -> managed: best-effort eager-spawn of a wrapper PTY so
      the next dispatch lands in a ready Console (mirrors the spawn
      path used by `_ensure_managed_pty_for_dispatch` during /dispatch).
    - managed -> resident: best-effort release of any active managed
      PTY by flipping its status to 'stopping' so the bridge reconciles
      the close cleanly. Operator must launch a resident `*-aify`
      session themselves for the agent to come back online.

    Side-effect failures do not roll back the mode change itself —
    operators can always re-attach manually. The `sideEffects` field in
    the response surfaces what happened (or what failed).
    """
    validate_name(agent_id, "agent ID")
    new_mode = _normalize_session_mode(req.mode)
    requested_raw = str(req.mode or "").strip().lower()
    if requested_raw not in _SESSION_MODES:
        raise HTTPException(400, "mode must be 'resident' or 'managed'")
    db = await get_db()
    try:
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")

        current_mode = _normalize_session_mode(row["session_mode"] or "resident")
        runtime = _normalize_runtime(row["runtime"] or "generic")
        current_runtime_state = _json_loads_or(row["runtime_state"], {})
        resident_candidate = current_runtime_state.get("manualResidentCandidate")
        if not isinstance(resident_candidate, dict):
            resident_candidate = {}
        row_runtime_config = _json_loads_or(row["runtime_config"], {})
        candidate_runtime_config = resident_candidate.get("runtimeConfig") if isinstance(resident_candidate.get("runtimeConfig"), dict) else {}
        switch_runtime_config = (
            {**row_runtime_config, **candidate_runtime_config}
            if new_mode == "resident" and candidate_runtime_config
            else row_runtime_config
        )
        switch_session_handle = str(
            (resident_candidate.get("sessionHandle") if new_mode == "resident" else "")
            or row["session_handle"]
            or ""
        ).strip()
        # Adopt the resident candidate's runtime when switching to resident. A
        # resident wrapper of a different runtime (e.g. a hermes hermes-aify
        # session registering against an agent last seen as managed pi) records
        # itself as a manualResidentCandidate with runtime="hermes". Without
        # this, the switch promoted the candidate's bridge/handle/config but
        # kept the stale runtime, producing an inconsistent pi-resident agent
        # pointing at a hermes bridge — the switch appeared to do nothing.
        effective_runtime = runtime
        if new_mode == "resident":
            candidate_runtime = str(resident_candidate.get("runtime") or "").strip()
            if candidate_runtime:
                effective_runtime = _normalize_runtime(candidate_runtime)

        if current_mode == new_mode:
            return {
                "ok": True,
                "agentId": agent_id,
                "mode": new_mode,
                "previousMode": current_mode,
                "changed": False,
            }

        # G2 (2026-06-03): block managed->resident for runtimes that don't
        # support a resident bridge (pi, opencode). Without this guard the flip
        # produces a `presence-only` agent whose every dispatch is rejected as
        # undeliverable — a silent footgun. Source resident support from the
        # runtime adapter (claude/codex/hermes = True; pi/opencode = False).
        # `force=true` may override (operator-initiated metadata-only flip), but
        # we still attach a clear warning to the response so the limbo is visible.
        forced_resident_warning = ""
        switch_warnings = []
        if new_mode == "resident":
            try:
                from service.runtimes import adapter_for
                _resident_supported = bool(adapter_for(effective_runtime).supports_resident)
            except Exception:
                _resident_supported = False
            if not _resident_supported:
                if not req.force:
                    raise HTTPException(
                        409,
                        (
                            f"resident mode is not supported for {effective_runtime}; "
                            "it is managed-only. Keep this agent managed, or pass "
                            "force=true to change metadata only (it will be undeliverable)."
                        ),
                    )
                forced_resident_warning = (
                    f"resident mode is not supported for {effective_runtime} (managed-only); "
                    "forced switch leaves this agent presence-only and every dispatch will be "
                    "rejected until it is switched back to managed."
                )

        if not req.force:
            blocking = await _get_blocking_active_run(db, agent_id)
            if blocking:
                raise HTTPException(
                    409,
                    f"Agent has an active dispatch run (runId={blocking.get('runId')}); wait for it to finish or pass force=true",
                )
            # api_server model: resident hermes resumes its pinned session via --resume; no gatewayUrl needed (was a tui_gateway-era guard)
            if new_mode == "managed":
                managed_session = await (await db.execute(
                    """
                    SELECT id
                    FROM agent_sessions
                    WHERE agent_id = ?
                      AND runtime = ?
                      AND status NOT IN ('failed','lost','stopped','ended','completed','cancelled')
                    ORDER BY last_seen DESC
                    LIMIT 1
                    """,
                    (agent_id, runtime),
                )).fetchone()
                if not managed_session:
                    # RELAXED (2026-06-11): this used to 409, but since lazy auto-start a
                    # managed agent with no live backing is simply `available` — it cold-starts
                    # on the next send and resolves its environment at claim time. Blocking the
                    # flip stranded resident agents on offline machines (operator-reported: an
                    # old resident session on another PC could not be switched). Allow the
                    # switch and surface a warning instead.
                    switch_warnings.append(
                        "No live managed backing yet — the agent reads `available` and a managed "
                        "worker will cold-start on the next send once its environment is online."
                    )

        now = _now()
        requested_by = str(req.requestedBy or "dashboard").strip() or "dashboard"
        runtime_config = switch_runtime_config
        runtime_state = dict(current_runtime_state)
        runtime_state.pop("pendingResidentTakeover", None)
        if new_mode == "resident":
            if resident_candidate.get("bridgeId"):
                runtime_state["bridgeInstanceId"] = str(resident_candidate.get("bridgeId") or "")
            if resident_candidate:
                runtime_state["manualResidentCandidate"] = resident_candidate
        else:
            runtime_state.pop("manualResidentCandidate", None)
        runtime_state["ownership"] = {
            "mode": new_mode,
            "previousMode": current_mode,
            "reason": "manual_session_mode_switch",
            "requestedBy": requested_by,
            "at": now,
        }
        if new_mode == "managed" and not str(runtime_state.get("environmentId") or "").strip():
            # ENV-BINDING INFERENCE (2026-06-12, operator-reported): flipping resident→managed
            # left runtime_state without an environmentId — the agent then rendered in the
            # Sessions page's "unassigned" group and looked unreachable until the operator
            # hand-edited the identity or a spawn re-bound it. The right binding is almost
            # always derivable: the latest session row's environment, else the (online-first,
            # newest) environment registered for the agent's own machine.
            inferred_env = ""
            try:
                _ls = await (await db.execute(
                    "SELECT environment_id FROM agent_sessions WHERE agent_id = ? "
                    "AND COALESCE(environment_id, '') != '' "
                    "ORDER BY datetime(COALESCE(last_seen, created_at)) DESC LIMIT 1",
                    (agent_id,),
                )).fetchone()
                inferred_env = str((_ls["environment_id"] if _ls else "") or "").strip()
                if not inferred_env:
                    _machine = _normalize_machine_id(row["machine_id"] or "")
                    if _machine:
                        _er = await (await db.execute(
                            "SELECT id FROM environments WHERE machine_id = ? "
                            "AND status NOT IN ('forgotten', 'disabled') "
                            "ORDER BY CASE WHEN status = 'online' THEN 0 ELSE 1 END, "
                            "datetime(COALESCE(last_seen, '')) DESC LIMIT 1",
                            (_machine,),
                        )).fetchone()
                        inferred_env = str((_er["id"] if _er else "") or "").strip()
            except Exception:
                inferred_env = ""
            if inferred_env:
                runtime_state["environmentId"] = inferred_env
            else:
                switch_warnings.append(
                    "No environment binding could be inferred for this machine — the agent "
                    "will appear under 'unassigned' on the Sessions page until an environment "
                    "bridge for its machine comes online."
                )
        next_launch_mode = "managed" if new_mode == "managed" else "detached"
        capabilities = _default_capabilities_for(
            effective_runtime,
            new_mode,
            switch_session_handle,
            runtime_config,
        )
        next_machine_id = _normalize_machine_id(
            resident_candidate.get("machineId") or row["machine_id"] or ""
            if new_mode == "resident"
            else row["machine_id"] or ""
        )
        next_cwd = (
            str(resident_candidate.get("cwd") or row["cwd"] or "")
            if new_mode == "resident"
            else str(row["cwd"] or "")
        )
        await db.execute(
            """
            UPDATE agents
            SET session_mode = ?,
                runtime = ?,
                launch_mode = ?,
                session_handle = ?,
                machine_id = ?,
                cwd = ?,
                capabilities = ?,
                runtime_config = ?,
                runtime_state = ?,
                driver_state = ?,
                status = CASE WHEN status = 'stopped' THEN 'idle' ELSE status END,
                status_note = ?,
                last_seen = ?
            WHERE id = ?
            """,
            (
                new_mode,
                effective_runtime,
                next_launch_mode,
                switch_session_handle,
                next_machine_id,
                next_cwd,
                json.dumps(capabilities),
                json.dumps(runtime_config),
                json.dumps(runtime_state),
                # Switching TO resident while adopting a LIVE resident bridge keeps that
                # session as the active driver. The previous unconditional 'idle' clobbered
                # the 'driving' the just-registered resident session had set, so its OWN
                # channel sidecar was told to RELEASE on its next claim/heartbeat and
                # resident delivery silently died — sends said "sent", runs queued forever
                # (project-s-manager, 2026-06-12: launch terminal first, click switch second).
                ("driving" if (new_mode == "resident" and str(resident_candidate.get("bridgeId") or "").strip()) else "idle"),
                f"Manually switched from {current_mode} to {new_mode} by {requested_by}"
                + (f" (runtime {runtime}->{effective_runtime})" if effective_runtime != runtime else "")
                + ".",
                now,
                agent_id,
            ),
        )
        # C1 audit log — `dispatch_events.run_id` is a NOT NULL FK to
        # `dispatch_runs(id)`, so we can't attach an agent-level event with
        # an empty run_id. Workaround: insert a synthetic anchor row into
        # `dispatch_runs` with status='completed' (so it never enters the
        # claim/queue paths) and a recognizable subject. Then attach the
        # mode_switch event to it. Operators see the audit row in the same
        # per-agent dispatch history view; no new table needed.
        event_type = f"mode_switch_{current_mode}_to_{new_mode}"
        audit_run_id = f"mode_switch_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
        await db.execute(
            """
            INSERT INTO dispatch_runs (
                id, from_agent, target_agent, dispatch_mode, execution_mode,
                runtime, message_type, subject, body, status, summary, requested_at, finished_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                audit_run_id,
                requested_by,
                agent_id,
                "audit",
                "audit",
                effective_runtime,
                "audit",
                "session-mode-switch",
                f"agentId={agent_id} {current_mode}->{new_mode} by={requested_by}",
                "completed",
                event_type,
                now,
                now,
            ),
        )
        await _append_dispatch_event(
            db,
            audit_run_id,
            event_type,
            f"agentId={agent_id} by={requested_by}",
        )

        # C2 state-transition side effects. Wrapped in try/except so a side
        # effect failure (e.g., environment offline, no live agent_sessions
        # row) does NOT roll back the mode change — operators can still
        # re-spawn/attach manually. Failures surface in the response's
        # `sideEffects.error` field.
        settings = await _load_settings(db)
        side_effects: dict[str, Any] = {}
        try:
            if new_mode == "managed":
                # FIX SET B1 (2026-06-03): wrapper-backed managed runtimes
                # (codex/hermes) must NOT eager-start via
                # _ensure_managed_pty_for_dispatch — that re-attaches a PTY to the
                # leftover RESIDENT agent_sessions row (a resident `*-aify --resume`,
                # NOT a managed-warm worker), so no `managed-wrapper-child` bridge
                # registers and the next 'channel' run is rejected
                # `managed_wrapper_child_required` → queued forever (the lc-coder
                # resident→managed strand). Instead: RETIRE the leftover non-terminal
                # resident agent_sessions row(s) and cold-start a managed-warm
                # spawn_request so a bridge spawns a real managed worker whose
                # in-session MCP registers the wrapper-child claimer.
                if _managed_via_wrapper_for_runtime(settings, runtime):
                    await db.execute(
                        """
                        UPDATE agent_sessions
                        SET status = 'retired', last_seen = ?
                        WHERE agent_id = ?
                          AND COALESCE(status, '') NOT IN ('retired', 'stopped', 'terminated', 'failed')
                        """,
                        (now, agent_id),
                    )
                    _switch_coldstart_warnings: list[str] = []
                    coldstarted = await _coldstart_spawn_request_for_dispatch(
                        db, agent_id, runtime=runtime, settings=settings, requested_by=requested_by,
                        warnings=_switch_coldstart_warnings,
                    )
                    if _switch_coldstart_warnings:
                        side_effects["handleCollisionWarnings"] = _switch_coldstart_warnings
                    if coldstarted:
                        side_effects["managedSpawnRequested"] = True
                    else:
                        side_effects["error"] = _coldstart_refusal_message(
                            _switch_coldstart_warnings, runtime)
                else:
                    terminal = await _ensure_managed_pty_for_dispatch(
                        db, agent_id, runtime=runtime, settings=settings, requested_by=requested_by
                    )
                    if terminal is not None:
                        # `_ensure_managed_pty_for_dispatch` returns either a sqlite
                        # Row (existing active terminal) or a dict (newly spawned).
                        try:
                            side_effects["managedTerminalId"] = terminal["id"] if "id" in terminal.keys() else terminal.get("id")
                        except Exception:
                            side_effects["managedTerminalId"] = None
                    else:
                        side_effects["error"] = "No managed session/backing was available for eager PTY start."
            else:
                # managed -> resident: best-effort stop of any active managed PTY.
                active = await _active_terminal_for_agent(db, agent_id, settings=settings)
                if active is not None:
                    terminal_id = active["terminal_id"] if "terminal_id" in active.keys() else None
                    session_id = active["session_id"] if "session_id" in active.keys() else ""
                    if terminal_id:
                        await db.execute(
                            "UPDATE terminal_sessions SET status = 'stopping', updated_at = ? WHERE id = ?",
                            (now, terminal_id),
                        )
                        if session_id:
                            await db.execute(
                                "UPDATE agent_sessions SET terminal_status = 'stopping', last_seen = ? WHERE id = ?",
                                (now, session_id),
                            )
                        side_effects["stoppedTerminalId"] = terminal_id
        except Exception as exc:  # pragma: no cover — surface, do not abort
            logger.warning("session-mode side-effect failed for %s: %s", agent_id, exc)
            side_effects["error"] = str(exc)

        await db.commit()
        # Takeover/resume command for the operator. On a managed -> resident
        # switch this is the command the operator runs to drive the SAME session
        # interactively; mirrored in the dashboard. Best-effort (empty if the
        # adapter has none).
        resume_command = _resume_command_for(effective_runtime, switch_session_handle, agent_id)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast(
                "agent_session_mode_updated",
                {"agentId": agent_id, "mode": new_mode, "previousMode": current_mode},
            )
        updated_agent = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        updated_status = await _compute_agent_status(updated_agent, db)
        updated_dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        response_payload = {
            "ok": True,
            "agentId": agent_id,
            "mode": new_mode,
            "previousMode": current_mode,
            "changed": True,
            "resumeCommand": resume_command,
            "sideEffects": side_effects,
            "agent": _agent_record_to_dict(updated_agent, updated_status, 0, updated_dispatch_state),
        }
        if forced_resident_warning:
            switch_warnings.insert(0, forced_resident_warning)
        if switch_warnings:
            response_payload["warning"] = " ".join(switch_warnings)
        return response_payload
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/ready")
async def update_agent_ready(agent_id: str, req: AgentReadyUpdate, request: Request):
    """Plan 4 task 12 (2026-05-25): bridge POSTs here when an adapter
    controller's start() has completed initial handshake. This stores an
    internal readiness bit; public idle-live status remains `online`.

    Upsert preserves any existing turn_busy/turn_run_id state — clearing
    ready does NOT also clear turn_busy and vice versa.
    """
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            tombstone = await _agent_tombstone(db, agent_id)
            if tombstone:
                raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        now = _now()
        ready_int = 1 if req.ready else 0
        # Upsert agent_turn_state: insert with ready, or update only ready
        # (and updated_at) on conflict — turn_busy and run/bridge/runtime
        # fields are owned by the dispatch path, not by this endpoint.
        await db.execute(
            """
            INSERT INTO agent_turn_state
                (agent_id, turn_busy, turn_run_id, turn_bridge_id,
                 turn_runtime, turn_updated_at, ready)
            VALUES (?, 0, '', '', '', ?, ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                ready = excluded.ready,
                turn_updated_at = excluded.turn_updated_at
            """,
            (agent_id, now, ready_int),
        )
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast(
                "agent_ready",
                {"agentId": agent_id, "ready": bool(req.ready)},
            )
        return {"ok": True, "agentId": agent_id, "ready": bool(req.ready)}
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/runtime-state")
async def update_agent_runtime_state(agent_id: str, req: AgentRuntimeStateUpdate, request: Request):
    db = await get_db()
    try:
        now = _now()
        current = await (await db.execute("SELECT runtime, session_mode, session_handle, capabilities, runtime_config, runtime_state FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not current:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        next_state = dict(req.runtimeState or {})
        current_state = _json_loads_or(current["runtime_state"], {})
        # Preserve service-managed runtime_state keys that the bridge
        # doesn't know about (or won't repopulate on every PATCH).
        # Without this, a bridge PATCH from the dispatch path (which
        # only carries sessionId/sessionFile etc.) silently clobbers
        # virtualTerminalId set earlier by /virtual-terminal/ensure —
        # the dashboard Console-reattach then looks up a stale pointer.
        # Bridges that genuinely need to clear these should send
        # explicit null (handled below).
        SERVICE_MANAGED_RUNTIME_STATE_KEYS = ("virtualTerminal", "virtualTerminalId", "manualResidentCandidate")
        for key in SERVICE_MANAGED_RUNTIME_STATE_KEYS:
            if key not in next_state and key in current_state:
                next_state[key] = current_state[key]
            elif next_state.get(key) is None and key in next_state:
                # Caller explicitly passed null → honor the clear.
                next_state.pop(key, None)
        if _normalize_session_mode(current["session_mode"] or "resident") == "managed":
            current_bridge = str(current_state.get("bridgeInstanceId") or "").strip()
            next_bridge = str(next_state.get("bridgeInstanceId") or "").strip()
            if current_bridge and next_bridge and current_bridge != next_bridge:
                next_state["bridgeInstanceId"] = current_bridge
                if current_state.get("environmentId"):
                    next_state["environmentId"] = current_state.get("environmentId")
        # Automatic resident takeover is disabled. A resident bridge heartbeat
        # must not stash or preserve pending takeover state; operators flip
        # ownership explicitly with PATCH /agents/{id}/session-mode.
        next_state.pop("pendingResidentTakeover", None)
        reported_handle = _runtime_handle_from_state(current["runtime"], next_state)
        if reported_handle:
            capabilities = _default_capabilities_for(
                current["runtime"],
                current["session_mode"] or "resident",
                reported_handle,
                _json_loads_or(current["runtime_config"], {}),
            )
            await db.execute(
                "UPDATE agents SET runtime_state = ?, session_handle = ?, capabilities = ?, last_seen = ? WHERE id = ?",
                (json.dumps(next_state), reported_handle, json.dumps(capabilities), now, agent_id)
            )
        else:
            await db.execute(
                "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
                (json.dumps(next_state), now, agent_id)
            )
        await _touch_current_agent_session(db, agent_id, next_state, now)
        await db.commit()
        return {"ok": True, "agentId": agent_id, "runtimeState": next_state}
    finally:
        await db.close()


@router.post("/agents/{agent_id}/resident-lost")
async def resident_lost(agent_id: str, req: AgentResidentLostRequest, request: Request):
    db = await get_db()
    try:
        now = _now()
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")

        runtime_state = _json_loads_or(row["runtime_state"], {})
        current_bridge_id = str(runtime_state.get("bridgeInstanceId") or "").strip()
        bridge_id = str(req.bridgeId or "").strip()
        if bridge_id and current_bridge_id and bridge_id != current_bridge_id:
            return {
                "ok": True,
                "ignored": True,
                "reason": "bridge_not_current",
                "agentId": agent_id,
                "currentBridgeId": current_bridge_id,
                "bridgeId": bridge_id,
            }

        if bridge_id:
            await db.execute(
                """
                UPDATE bridge_instances
                SET superseded_by = CASE WHEN COALESCE(superseded_by, '') = '' THEN 'resident-lost' ELSE superseded_by END,
                    superseded_at = COALESCE(superseded_at, ?)
                WHERE id = ? AND agent_id = ?
                """,
                (now, bridge_id, agent_id),
            )

        settings = await _load_settings(db)
        returned, transition = await _auto_return_resident_to_managed_if_possible(
            db,
            row,
            settings=settings,
            force=True,
            reason="resident_runtime_lost",
        )

        if not transition:
            # A session_mode='managed' agent reaching here is NOT a resident that lost
            # its runtime — it's a MANAGED worker whose backing died (the hermes
            # managed-host reuses this signal via reportGatewayDead when its gateway
            # port goes dead). The server can re-spawn a managed worker on the next
            # message, so it must rest at a COLD-STARTABLE state, not 'stopped'.
            #
            # The old code stopped it (status='stopped', launch_mode='none'), which the
            # send-gate rejects outright ("agent status is stopped") — so a dead-gateway
            # hermes could NEVER wake; every send bounced and the only recovery was a
            # manual hermes-aify restart (operator-reported: whole hermes team stuck
            # 'stopped', 2026-07-06/07). Wake test proved status='stopped' hard-blocks
            # delivery (dispatchRuns:[], reason "agent status is stopped").
            #
            # Fix: for a managed agent, mirror an idle-available managed worker
            # (stored status='active' → _compute_agent_status derives 'available' with
            # no live worker; launch_mode='detached') so the next send cold-starts a
            # fresh session (new gateway). The bound env still gates via the send
            # preflight, so an offline env yields a clean "env unavailable" wait rather
            # than a permanent stop. Resident agents keep the stop fallback (a resident
            # that lost its runtime with no managed backing is correctly stopped).
            agent_is_managed = str(row["session_mode"] or "").strip().lower() == "managed"
            if agent_is_managed:
                await db.execute(
                    """
                    UPDATE agents
                    SET status = 'active',
                        status_note = ?,
                        launch_mode = 'detached',
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (
                        (
                            "Managed worker backing ended ("
                            + str(req.reason or "runtime/gateway lost").strip()[:200]
                            + "); will cold-start a fresh session on the next message."
                        )[:500],
                        now,
                        agent_id,
                    ),
                )
                returned = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
                transition = "managed_worker_lost_available"
            else:
                await db.execute(
                    """
                    UPDATE agents
                    SET status = 'stopped',
                        status_note = ?,
                        launch_mode = 'none',
                        last_seen = ?
                    WHERE id = ?
                    """,
                    (
                        str(req.reason or "Resident runtime bridge was lost and no managed backing was available.")[:500],
                        now,
                        agent_id,
                    ),
                )
                returned = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
                transition = "resident_to_stopped"

        await db.commit()
        dispatch_state = await _get_dispatch_state_for_agent(db, agent_id)
        status = await _compute_agent_status(returned, db)
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_resident_lost", {"agentId": agent_id, "transition": transition})
        return {
            "ok": True,
            "agentId": agent_id,
            "transition": transition,
            "agent": _agent_record_to_dict(returned, status, 0, dispatch_state),
        }
    finally:
        await db.close()


async def _touch_current_agent_session(db, agent_id: str, runtime_state: dict[str, Any] | None, now: str) -> None:
    """Keep the dashboard backing record fresh when a managed runtime is used."""
    state = runtime_state or {}
    spawn_request_id = str(state.get("spawnRequestId") or "").strip()
    environment_id = str(state.get("environmentId") or "").strip()
    runtime_handle = str(state.get("sessionId") or state.get("threadId") or state.get("sessionFile") or "").strip()
    if spawn_request_id:
        await db.execute(
            """
            UPDATE agent_sessions
            SET last_seen = ?,
                session_handle = CASE WHEN ? != '' THEN ? ELSE session_handle END,
                status = CASE
                    WHEN status IN ('starting', 'recovering', 'restarting') THEN 'running'
                    ELSE status
                END
            WHERE agent_id = ?
              AND spawn_request_id = ?
              AND status NOT IN ('failed', 'lost', 'stopped', 'ended', 'completed', 'cancelled')
            """,
            (now, runtime_handle, runtime_handle, agent_id, spawn_request_id),
        )
        return
    if environment_id:
        await db.execute(
            """
            UPDATE agent_sessions
            SET last_seen = ?,
                session_handle = CASE WHEN ? != '' THEN ? ELSE session_handle END,
                status = CASE
                    WHEN status IN ('starting', 'recovering', 'restarting') THEN 'running'
                    ELSE status
                END
            WHERE id = (
                SELECT id
                FROM agent_sessions
                WHERE agent_id = ?
                  AND environment_id = ?
                  AND status NOT IN ('failed', 'lost', 'stopped', 'ended', 'completed', 'cancelled')
                ORDER BY last_seen DESC
                LIMIT 1
            )
            """,
            (now, runtime_handle, runtime_handle, agent_id, environment_id),
        )


async def _upsert_resident_agent_session(
    db,
    *,
    agent_id: str,
    runtime: str,
    workspace: str,
    machine_id: str,
    session_handle: str,
    runtime_config: dict[str, Any] | None,
    bridge_id: str,
    capabilities: list[str] | None,
    now: str,
) -> str:
    """Create the dashboard-visible session row for an operator-open CLI."""

    config = runtime_config if isinstance(runtime_config, dict) else {}
    machine = str(machine_id or "").strip()
    env_row = None
    if machine:
        env_row = await (await db.execute(
            """
            SELECT id
            FROM environments
            WHERE lower(machine_id) = lower(?)
              AND status != 'forgotten'
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (machine,),
        )).fetchone()
    if not env_row:
        return ""

    # FIX 1 (2026-06-03): the resident session id must be STABLE across relaunches
    # so a relaunch UPSERTs the SAME row instead of minting a new resident_* every
    # launch. session_handle / gatewayUrl / bridge_id all ROTATE per launch, so the
    # ON CONFLICT(id) DO UPDATE could never match and duplicate rows accumulated.
    # Key on (machine or env id or agent) — stable per (agent_id, runtime, machine).
    key_material = machine or str(env_row["id"]) or agent_id
    session_id = f"resident_{uuid.uuid5(uuid.NAMESPACE_URL, f'aify-comms:{agent_id}:{runtime}:{key_material}').hex[:16]}"
    app_server_url = str(config.get("appServerUrl") or "").strip()
    telemetry = {
        "resident": True,
        "nativeResume": bool(session_handle),
        "bridgeResume": bool(bridge_id),
        "cliAttach": True,
        "gateway": bool(str(config.get("gatewayUrl") or "").strip()),
    }
    await db.execute(
        """
        INSERT INTO agent_sessions (
            id, agent_id, environment_id, runtime, workspace, mode,
            owner_mode, owner_bridge_id, terminal_id, terminal_status, terminal_command, terminal_workspace,
            process_id, session_handle, app_server_url, spawn_spec_id, spawn_request_id,
            capabilities, telemetry, status, started_at, last_seen, ended_at
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET
            runtime = excluded.runtime,
            workspace = excluded.workspace,
            mode = excluded.mode,
            owner_mode = excluded.owner_mode,
            owner_bridge_id = excluded.owner_bridge_id,
            session_handle = excluded.session_handle,
            app_server_url = excluded.app_server_url,
            capabilities = excluded.capabilities,
            telemetry = excluded.telemetry,
            status = 'running',
            last_seen = excluded.last_seen,
            ended_at = NULL
        """,
        (
            session_id,
            agent_id,
            env_row["id"],
            runtime,
            workspace or "",
            "resident",
            "resident",
            bridge_id or "",
            "",
            "",
            "",
            "",
            "",
            session_handle or "",
            app_server_url,
            None,
            None,
            json.dumps({"resident": True, "cliAttach": True, "capabilities": capabilities or []}),
            json.dumps(telemetry),
            "running",
            now,
            now,
            None,
        ),
    )
    # RC3 (2026-06-03): collapse duplicate resident sessions. The resident session
    # id is a hash of the session_handle (line ~12879), so a relaunch with a new
    # native handle mints a NEW resident_* row while the prior one stays 'running'
    # — the dashboard then shows two live resident sessions for one agent. Retire
    # every OTHER resident session for this agent so exactly one stays live.
    await db.execute(
        """
        UPDATE agent_sessions
        SET status = 'stopped', ended_at = ?
        WHERE agent_id = ?
          AND mode = 'resident'
          AND id != ?
          AND status NOT IN ('stopped', 'failed', 'exited')
        """,
        (now, agent_id, session_id),
    )
    return session_id


# ─── Messages ────────────────────────────────────────────────────────────────

def _reject_sender_truncated_body(body):
    if re.search(r"(?:\.\.\.|…)\[truncated\](?:\s*```)?\s*$", str(body or ""), re.I):
        raise HTTPException(
            422,
            "Message body was already truncated by the sender; resend a complete concise body or link a durable artifact.",
        )


@router.post("/messages/send")
async def send_message(req: MessageSend, request: Request):
    if not req.to and not req.toRole:
        raise HTTPException(400, "Need 'to' or 'toRole'")
    _reject_sender_truncated_body(req.body)
    db = await get_db()
    try:
        await _touch_agent(db, req.from_agent)
        # NOTE: do NOT clear turn_busy here based on the agent sending a
        # message. The agent might send a reply and then keep working
        # (more tool calls, more analysis, more messages) — clearing on
        # response would flip status to "active" while real work is
        # still happening. Turn-end is a harness-level signal: each
        # runtime delivers its own (codex turn/completed, pi agent_end,
        # hermes process exit, opencode SDK turn-complete). Resident
        # claude under claude-channel.js needs its Stop hook to call
        # the bridge — see install.sh's claude wrapper installation.
        # Idempotency (#240): a bridge send that hit a transient socket error may have
        # actually landed server-side. /messages/send is otherwise non-idempotent (a fresh
        # msg_id per call), so a retry would DOUBLE-send — which is why the bridge excluded
        # it from its retry list and instead DROPPED the send, stranding owed replies. With
        # an optional clientNonce, a retry of the same logical send collapses to the original
        # message: look it up by (from_agent, client_nonce) and short-circuit with the SAME
        # messageId so the bridge can retry safely. Scoped per sender; absent nonce = today's
        # behavior (old bridges omit it, so no dedup — fully backward compatible).
        client_nonce = str(req.clientNonce or "").strip()
        if client_nonce:
            prior = await (await db.execute(
                "SELECT id FROM messages WHERE from_agent = ? AND client_nonce = ? ORDER BY timestamp ASC LIMIT 1",
                (req.from_agent, client_nonce),
            )).fetchone()
            if prior is not None:
                return {
                    "ok": True,
                    "messageId": prior["id"],
                    "replayed": True,
                    "recipients": [],
                    "recipientStatus": {},
                    "dispatchRuns": [],
                    "notStarted": [],
                    "consoleDeliveries": [],
                    "warnings": [],
                }
        msg_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        ts = int(time.time() * 1000)
        resolved_in_reply_to, reply_parent_found = await _resolve_reply_parent_message_id(db, req.inReplyTo)
        warnings = []
        if req.inReplyTo and not reply_parent_found:
            warnings.append(
                f'inReplyTo "{req.inReplyTo}" did not match an existing message; message was sent unthreaded.'
            )

        # ASYMMETRY: replies bypass the live-wake hard-gate by design.
        # A reply must ALWAYS be persisted + threaded (and close its
        # require_reply run) even when the recipient can't be live-woken —
        # the recipient simply sees it in their inbox. Hard-rejecting a
        # reply because the recipient's bridge is stale dropped legitimate
        # replies (broke managed-hermes self-reply when the original
        # sender's resident bridge was stale) and left the require_reply
        # run open forever. The live-wake hard-gate below stays in force
        # only for NEW dispatches (requests/etc.), never for replies.
        # A reply is identified by a resolved inReplyTo OR type=="response".
        is_reply = bool(resolved_in_reply_to) or str(req.type or "").strip().lower() == "response"

        recipients = await _resolve_recipient_ids(db, to=req.to, to_role=req.toRole, from_agent=req.from_agent)

        if not recipients:
            return {"ok": False, "error": "No recipients found", "recipients": []}

        launchable_recipients = []
        not_started = []
        console_recipients = {}
        dispatch_recipients = [r for r in recipients if r != "dashboard"]
        if req.trigger:
            prefer_steer = (req.steer is not False) and not bool(req.queueIfBusy)
            allow_queue_busy = bool(req.queueIfBusy) or prefer_steer or str(req.type or "").strip().lower() == "response"
            launchable_recipients, not_started = await _preflight_live_send_recipients(
                db,
                dispatch_recipients,
                allow_steer=prefer_steer,
                allow_queue_busy=allow_queue_busy,
            )
            # ASYMMETRY: do NOT hard-reject a reply here. Replies fall through
            # to persist + thread regardless of recipient live-startability
            # (see is_reply note above). Only NEW dispatches hard-gate.
            if not_started and not is_reply:
                recipient_info = {}
                for r in recipients:
                    info = await _get_recipient_info(db, r)
                    if info:
                        recipient_info[r] = {
                            "status": info["status"],
                            "unread": info["unread"],
                            "runtime": info["runtime"],
                            "machineId": info["machineId"],
                        }
                await db.commit()
                return {
                    "ok": False,
                    "error": "Message was not sent because one or more recipients cannot start live work now.",
                    "recipients": recipients,
                    "recipientStatus": recipient_info,
                    "dispatchRuns": [],
                    "notStarted": not_started,
                    "consoleDeliveries": [],
                    "warnings": warnings,
                }
            settings = await _load_settings(db)
            channel_backing_failed = set()
            for recipient_id, _execution_mode in launchable_recipients:
                row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))).fetchone()
                if row:
                    row, _transition = await _auto_return_resident_to_managed_if_possible(db, row, settings=settings)
                if not row:
                    continue
                runtime = _normalize_runtime(row["runtime"] or "generic")
                # Queue only waits behind real active/queued work. For an idle
                # terminal-backed target, it should still use the normal live
                # delivery path instead of creating an orphan dispatch queue.
                if bool(req.queueIfBusy):
                    dispatch_state = await _get_dispatch_state_for_agent(db, recipient_id)
                    # Three signals of "currently busy":
                    # 1. hasActiveRun: tracked dispatch_run in claimed/running
                    # 2. queuedRuns > 0: prior queue already pending
                    # 3. raw turn_busy=1: the agent is mid-turn even if
                    #    no tracked dispatch_run is in flight. Operator-
                    #    reported 2026-05-22: queue button sent immediately
                    #    because require_reply=0 info messages auto-complete
                    #    their dispatch_run on delivery → hasActiveRun goes
                    #    false → queue fires the next message immediately
                    #    while the assistant is still working. turn_busy
                    #    is the harness-level signal that survives the
                    #    auto-completion.
                    # Raw signal, bounded ONLY by the anti-strand ceiling that also bounds the
                    # claim gate — otherwise an abandoned turn_busy=1 makes every later send to
                    # this agent queue behind a turn that already ended (and the claim gate then
                    # never releases it). See _turn_busy_holds_delivery.
                    try:
                        is_turn_busy = await _turn_busy_holds_delivery(db, recipient_id)
                    except Exception:
                        is_turn_busy = False
                    if (
                        dispatch_state.get("hasActiveRun")
                        or int(dispatch_state.get("queuedRuns") or 0) > 0
                        or is_turn_busy
                    ):
                        continue
                execution_mode = str(_execution_mode or "").strip().lower()
                # Native-managed runtimes (codex/pi/opencode/hermes) — only
                # route through PTY-input when the operator opted into
                # the legacy via-console delivery mode AND managed-
                # terminal-backing is enabled. Default
                # (insert_messages_via_console=false) falls through and
                # the dispatch is claimed by the runtime's native RPC
                # adapter (createCodexController, createPiController,
                # opencode SDK) on its /dispatch/claim poll.
                if runtime in _NATIVE_MANAGED_RUNTIMES:
                    # Wrapper-backed managed (operator-stated 2026-05-25): if
                    # the runtime is in managed_via_wrapper, the wrapper PTY
                    # MUST exist to claim — auto-spawn here so an available
                    # agent gets its console started on first message arrival
                    # (mirror of the operator's "send → console auto-starts
                    # → status flips" model).
                    if (
                        execution_mode == "channel"
                        and _managed_terminal_backing_enabled(settings)
                        and _managed_via_wrapper_for_runtime(settings, runtime)
                    ):
                        console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                        # FIX SET B2 (2026-06-03): for a wrapper-backed runtime a
                        # leftover RESIDENT-mode terminal_session must NOT short-
                        # circuit the managed coldstart. _active_terminal_for_agent /
                        # _ensure_managed_pty_for_dispatch would re-attach a PTY to
                        # that stale resident row (a resident `--resume`, NOT a
                        # managed-warm worker), so no `managed-wrapper-child` bridge
                        # ever registers and the 'channel' run is rejected
                        # `managed_wrapper_child_required` → queued forever (the
                        # lc-coder strand). Only a LIVE managed-wrapper-child proves a
                        # managed worker is actually backing this agent; absent it,
                        # drop the leftover terminal so the coldstart branch below
                        # fires and a managed-warm worker is spawned.
                        if console_terminal and not await _has_live_managed_wrapper_child(db, recipient_id):
                            console_terminal = None
                        if not console_terminal:
                            console_terminal = await _ensure_managed_pty_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                            )
                            # The PTY re-attach above can still resolve a leftover
                            # resident row; re-gate on the live wrapper-child so a
                            # non-managed terminal never suppresses the coldstart.
                            if console_terminal and not await _has_live_managed_wrapper_child(db, recipient_id):
                                console_terminal = None
                        if not console_terminal:
                            # Phase 2 lazy-autostart: no live wrapper PTY to
                            # back this agent (it was only registered, never
                            # run — the operator's `available` project-s-coder case).
                            # Instead of rejecting, cold-start a spawn_request
                            # (auto-binding an online env when none is bound)
                            # so a bridge spawns the wrapper and claims this
                            # dispatch on its next poll. Only reject when no
                            # online environment can host the runtime.
                            # N8: collect WHY so a refusal reports its real cause, not the
                            # environment sentence that fired for all five of them.
                            _cs_reasons: list[str] = []
                            coldstarted = await _coldstart_spawn_request_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                                warnings=_cs_reasons,
                            )
                            if not coldstarted and not await _has_claimable_spawn_request(db, recipient_id):
                                not_started.append(
                                    _dispatch_fix_hint(
                                        recipient_id,
                                        row,
                                        _coldstart_refusal_message(_cs_reasons, runtime),
                                    )
                                )
                                channel_backing_failed.add(recipient_id)
                        # Do NOT add to console_recipients (that's the legacy
                        # PTY-input delivery path). Wrapper child bridge claims
                        # via /dispatch/claim once its in-process MCP boots.
                        # Just let the dispatch sit queued; it'll get picked up
                        # within a polling cycle (3s) once the wrapper is up.
                        continue
                    if (
                        execution_mode == "managed"
                        and _managed_terminal_backing_enabled(settings)
                        and _insert_messages_via_console(settings)
                        and runtime not in {"pi", "opencode"}
                    ):
                        console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                        if not console_terminal:
                            console_terminal = await _ensure_managed_pty_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                            )
                        if console_terminal:
                            console_recipients[recipient_id] = console_terminal
                            continue
                    continue
                # Managed Claude PTY-input branch — only fires when the
                # operator has opted into the legacy via-console delivery
                # mode (insert_messages_via_console=true). Default-false
                # routing flows through the channel branch below: the run
                # is left launchable with execution_mode='channel' (see
                # _apply_channel_routing_to_claude_runs after
                # _create_dispatch_runs) so claude-channel.js inside the
                # wrapper-hosted claude-aify claims it and emits the
                # message as a channel wake-up event.
                if (
                    runtime in _CHANNEL_MANAGED_RUNTIMES
                    and _execution_mode == "channel"
                    and _insert_messages_via_console(settings)
                ):
                    console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                    if not console_terminal:
                        console_terminal = await _ensure_managed_pty_for_dispatch(
                            db,
                            recipient_id,
                            runtime=runtime,
                            settings=settings,
                            requested_by=req.from_agent,
                        )
                    if console_terminal:
                        console_recipients[recipient_id] = console_terminal
                    else:
                        not_started.append(
                            _dispatch_fix_hint(
                                recipient_id,
                                row,
                                "Claude claude-aify backing PTY is unavailable; restart the environment bridge or recover the session.",
                            )
                        )
                        channel_backing_failed.add(recipient_id)
                    continue
                if runtime in _CHANNEL_MANAGED_RUNTIMES:
                    # Channel-mode managed Claude (insert_messages_via_console=false)
                    # needs a wrapper PTY running so claude-aify's
                    # claude-channel.js child actually polls
                    # /dispatch/claim for this agent and picks up the
                    # channel-routed dispatch. Without it, the run sits
                    # queued forever (originally observed in
                    # run_1779309370301). We don't inject input — the
                    # PTY is the host for the subscriber, not the
                    # delivery channel. Existing terminal is reused
                    # (slice-3 reuse semantics); only spawned if absent.
                    if (
                        not _insert_messages_via_console(settings)
                        and _managed_terminal_backing_enabled(settings)
                        and _execution_mode == "channel"
                    ):
                        existing = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                        # B2 parity (2026-06-12): a leftover non-managed terminal row must not
                        # suppress the cold start — only a LIVE managed-wrapper-child proves a
                        # worker actually backs this agent (same strand class as lc-coder).
                        if existing and not await _has_live_managed_wrapper_child(db, recipient_id):
                            existing = None
                        if not existing:
                            started = None
                            try:
                                started = await _ensure_managed_pty_for_dispatch(
                                    db,
                                    recipient_id,
                                    runtime=runtime,
                                    settings=settings,
                                    requested_by=req.from_agent,
                                )
                            except Exception:
                                started = None
                            if not started:
                                # ROOT-CAUSE-G PARITY (2026-06-12, graph-lead strand):
                                # _ensure_managed_pty_for_dispatch returns None when the agent
                                # has no usable session row to launch into — exactly the state
                                # after an env-bridge restart retires every session. The native
                                # runtimes fall back to a cold-start spawn_request here; managed
                                # claude never did, so the channel run sat queued with a claimer
                                # that could never exist until the 180s backstop FAILED it.
                                coldstarted = False
                                # N8: declared OUTSIDE the try so a reason recorded before an
                                # exception is still reportable.
                                _cs_reasons_b: list[str] = []
                                try:
                                    coldstarted = await _coldstart_spawn_request_for_dispatch(
                                        db,
                                        recipient_id,
                                        runtime=runtime,
                                        settings=settings,
                                        requested_by=req.from_agent,
                                        warnings=_cs_reasons_b,
                                    )
                                except Exception as _cs_err:
                                    coldstarted = False
                                    _cs_reasons_b.append(
                                        f"{COLDSTART_REFUSED_PREFIX}cold-start raised: {_cs_err}")
                                if not coldstarted and not await _has_claimable_spawn_request(db, recipient_id):
                                    not_started.append(
                                        _dispatch_fix_hint(
                                            recipient_id,
                                            row,
                                            _coldstart_refusal_message(_cs_reasons_b, runtime),
                                        )
                                    )
                                    channel_backing_failed.add(recipient_id)
                    # Final safety (2026-07-04): a channel-managed claude dispatch must
                    # never strand until the 180s queued-run backstop. If — after the
                    # terminal reuse / PTY-ensure above — there is STILL no live
                    # managed-wrapper-child to run claude-channel.js AND no claimable
                    # spawn request, cold-start one now so a bridge spawns the wrapper
                    # and claims this run on its next poll (the aicm-lc-manager
                    # 'queued, never spawned' strand). Idempotent: a live claimer or a
                    # pending spawn short-circuits it, so no duplicate workers.
                    if recipient_id not in channel_backing_failed and (
                        not await _has_live_managed_wrapper_child(db, recipient_id)
                        and not await _has_claimable_spawn_request(db, recipient_id)
                    ):
                        try:
                            await _coldstart_spawn_request_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                            )
                        except Exception:
                            pass
                    continue
                console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                if not console_terminal:
                    console_terminal = await _ensure_managed_pty_for_dispatch(
                        db,
                        recipient_id,
                        runtime=runtime,
                        settings=settings,
                        requested_by=req.from_agent,
                    )
                if console_terminal:
                    console_recipients[recipient_id] = console_terminal
            launchable_recipients = [
                (recipient_id, execution_mode)
                for recipient_id, execution_mode in launchable_recipients
                if recipient_id not in console_recipients and recipient_id not in channel_backing_failed
            ]
            # ASYMMETRY: replies are never hard-rejected — see is_reply note
            # above. Fall through to persist + thread the reply.
            if not_started and not is_reply:
                recipient_info = {}
                for r in recipients:
                    info = await _get_recipient_info(db, r)
                    if info:
                        recipient_info[r] = {
                            "status": info["status"],
                            "unread": info["unread"],
                            "runtime": info["runtime"],
                            "machineId": info["machineId"],
                        }
                await db.commit()
                return {
                    "ok": False,
                    "error": "Message was not sent because one or more recipients cannot start live work now.",
                    "recipients": recipients,
                    "recipientStatus": recipient_info,
                    "dispatchRuns": [],
                    "notStarted": not_started,
                    "consoleDeliveries": [],
                    "warnings": warnings,
                }

        linked_result_message_id = _primary_result_message_id(msg_id, recipients)

        inserted_rows = 0
        for r in recipients:
            recipient_message_id = f"{msg_id}-{r}" if len(recipients) > 1 else msg_id
            dispatch_requested = 1 if req.trigger and r != "dashboard" else 0
            # INSERT OR IGNORE is the ATOMIC half of idempotency (#240): the upfront SELECT
            # is only a fast path and races under concurrent retries; the partial UNIQUE
            # index on (from_agent, client_nonce, to_agent) rejects a duplicate here, and
            # rowcount tells us whether THIS request actually wrote the row. (Empty nonce =
            # not in the index, so nonce-less sends always insert, exactly as before.)
            cursor = await db.execute(
                "INSERT OR IGNORE INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested, in_reply_to, client_nonce, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (recipient_message_id,
                 req.from_agent, r, "direct", req.type, req.subject, req.body, req.priority, dispatch_requested, resolved_in_reply_to, client_nonce, ts)
            )
            inserted_rows += cursor.rowcount or 0

        # Lost the concurrent race (#240): a nonce was supplied but every row was ignored as
        # a duplicate → another (racing) request already committed this exact send. Return
        # its ORIGINAL messageId with ok:true and create NO dispatch runs (the winner made
        # them), so a retry that overlapped the first in-flight request never double-sends.
        if client_nonce and inserted_rows == 0:
            prior = await (await db.execute(
                "SELECT id FROM messages WHERE from_agent = ? AND client_nonce = ? ORDER BY timestamp ASC LIMIT 1",
                (req.from_agent, client_nonce),
            )).fetchone()
            return {
                "ok": True,
                "messageId": prior["id"] if prior is not None else msg_id,
                "replayed": True,
                "recipients": [],
                "recipientStatus": {},
                "dispatchRuns": [],
                "notStarted": [],
                "consoleDeliveries": [],
                "warnings": [],
            }

        if resolved_in_reply_to:
            await _link_reply_message_to_dispatch_run(
                db,
                from_agent=req.from_agent,
                resolved_in_reply_to=resolved_in_reply_to,
                reply_message_id=linked_result_message_id,
                reply_type=req.type,
                reply_body=req.body,
            )
        else:
            for r in recipients:
                recipient_message_id = f"{msg_id}-{r}" if len(recipients) > 1 else msg_id
                await _link_unthreaded_reply_to_recent_dispatch_run(
                    db,
                    from_agent=req.from_agent,
                    to_agent=r,
                    reply_message_id=recipient_message_id,
                    reply_type=req.type,
                    reply_subject=req.subject,
                    reply_body=req.body,
                    reply_timestamp_ms=ts,
                )

        dispatch_runs = []
        if req.trigger:
            require_reply = _dispatch_requires_reply(req.requireReply, default=_message_type_expects_reply(req.type))
            source_message_ids = {
                recipient_id: (f"{msg_id}-{recipient_id}" if len(recipients) > 1 else msg_id)
                for recipient_id in recipients
            }
            dispatch_runs = await _create_dispatch_runs(
                db,
                [recipient_id for recipient_id, _ in launchable_recipients],
                from_agent=req.from_agent,
                message_type=req.type,
                subject=req.subject,
                body=req.body,
                priority=req.priority,
                in_reply_to=resolved_in_reply_to,
                dispatch_mode="start_if_possible",
                execution_mode="managed",
                requested_runtime=None,
                message_id=msg_id if len(recipients) == 1 else None,
                source_message_ids=source_message_ids,
                steer=prefer_steer,
                queue_if_busy=bool(req.queueIfBusy),
                require_reply=require_reply,
            )
            dispatch_runs = await _finalize_dispatch_runs(db, dispatch_runs, launchable_recipients, not_started)
            await _apply_channel_routing_to_claude_runs(db, dispatch_runs, settings)

        console_deliveries = []
        if req.trigger:
            source_message_ids = {
                recipient_id: (f"{msg_id}-{recipient_id}" if len(recipients) > 1 else msg_id)
                for recipient_id in recipients
            }
            for recipient_id, terminal in console_recipients.items():
                terminal_id = str(terminal["terminal_id"] or "").strip()
                recipient_message_id = source_message_ids.get(recipient_id, msg_id)
                terminal_runtime = _normalize_runtime(terminal["runtime"] or "")
                control_id = await _append_terminal_control(
                    db,
                    terminal_id=terminal_id,
                    environment_id=terminal["environment_id"],
                    bridge_id=terminal["bridge_id"] or "",
                    action="input",
                    requested_by=req.from_agent,
                    body=_console_dispatch_input_body(
                        req,
                        recipient_id=recipient_id,
                        message_id=recipient_message_id,
                        bracketed_paste=True,
                    ),
                )
                submit_control_id = ""
                await _append_terminal_event(
                    db,
                    terminal_id,
                    "terminal_input_requested",
                    json.dumps({
                        "requestedBy": req.from_agent,
                        "controlId": control_id,
                        "submitControlId": submit_control_id,
                        "source": "message_send",
                        "messageId": recipient_message_id,
                    }),
                )
                contract_run_id = await _record_terminal_delivery_contract(
                    db,
                    source_message_id=recipient_message_id,
                    from_agent=req.from_agent,
                    recipient_id=recipient_id,
                    message_type=req.type,
                    subject=req.subject,
                    body=req.body,
                    priority=req.priority,
                    in_reply_to=resolved_in_reply_to,
                    require_reply=_dispatch_requires_reply(req.requireReply, default=_message_type_expects_reply(req.type)),
                    terminal_id=terminal_id,
                    control_id=control_id,
                    runtime=terminal["runtime"] or "",
                )
                console_deliveries.append({
                    "targetAgentId": recipient_id,
                    "terminalId": terminal_id,
                    "controlId": control_id,
                    "contractRunId": contract_run_id,
                    "status": "sent_to_console",
                })

        # Gather recipient status info for sender context
        recipient_info = {}
        for r in recipients:
            info = await _get_recipient_info(db, r)
            if info:
                recipient_info[r] = {
                    "status": info["status"],
                    "unread": info["unread"],
                    "runtime": info["runtime"],
                    "machineId": info["machineId"],
                }

        await db.commit()
        # v0.4 C1 — AFTER commit, so a phone can never buzz for a message that rolled back, and the
        # enqueue can never roll one back. Deliberately OUTSIDE the `if ws:` below: the entire point
        # of the mobile alert is to reach the operator when no dashboard is connected, so gating it
        # on a live websocket would silence it exactly when it is the only channel left.
        # Sync, non-raising, network-free — see service/ntfy.py.
        notify_operator(
            "message_sent",
            {"id": msg_id, "from": req.from_agent, "to": recipients, "subject": req.subject},
        )
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("message_sent", {"id": msg_id, "from": req.from_agent, "to": recipients, "subject": req.subject})
            for r in recipients:
                await ws.notify_agent(r, "new_message", {"from": req.from_agent, "subject": req.subject})
            for run in dispatch_runs:
                if run.get("steered"):
                    continue
                await ws.broadcast("dispatch_queued", {"runId": run["runId"], "targetAgentId": run["targetAgentId"]})
            for delivery in console_deliveries:
                await ws.broadcast("terminal_control_requested", {"terminalId": delivery["terminalId"], "action": "input"})
        # Wake up any listening agents
        for r in recipients:
            _wake_agent(r)
        return {
            "ok": True,
            "messageId": msg_id,
            "recipients": recipients,
            "recipientStatus": recipient_info,
            "dispatchRuns": dispatch_runs,
            "notStarted": not_started,
            "consoleDeliveries": console_deliveries,
            "warnings": warnings,
        }
    finally:
        await db.close()


@router.get("/messages/inbox/{agent_id}")
async def get_inbox(
    agent_id: str, request: Request,
    filter: str = Query("unread", pattern="^(unread|read|all)$"),
    fromAgent: Optional[str] = None, fromRole: Optional[str] = None,
    type: Optional[str] = None, limit: int = Query(200, ge=1, le=1000),
    mode: str = Query("full", pattern="^(full|headers)$"),
    messageId: Optional[str] = None,
    peek: Optional[str] = None,
):
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        include_body = mode != "headers"
        if messageId:
            base = """SELECT m.*, r.read_at FROM messages m
                      LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ?
                      WHERE m.to_agent = ? AND m.id = ?"""
            params = [agent_id, agent_id, messageId]
        else:
            # Build query
            if filter == "unread":
                base = """SELECT m.*, NULL as read_at FROM messages m
                          LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ?
                          WHERE m.to_agent = ? AND r.message_id IS NULL"""
                params = [agent_id, agent_id]
            elif filter == "read":
                base = """SELECT m.*, r.read_at FROM messages m
                          JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ?
                          WHERE m.to_agent = ?"""
                params = [agent_id, agent_id]
            else:
                base = """SELECT m.*, r.read_at FROM messages m
                          LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ?
                          WHERE m.to_agent = ?"""
                params = [agent_id, agent_id]

        if fromAgent:
            base += " AND m.from_agent = ?"
            params.append(fromAgent)
        if fromRole:
            base += " AND m.from_agent IN (SELECT id FROM agents WHERE role = ?)"
            params.append(fromRole)
        if type:
            base += " AND m.type = ?"
            params.append(type)

        base += " ORDER BY m.timestamp DESC LIMIT ?"
        params.append(1 if messageId else limit)

        cursor = await db.execute(base, params)
        rows = await cursor.fetchall()

        # Count total (without limit)
        count_q = base.replace("SELECT m.*, NULL as read_at", "SELECT COUNT(*)").replace("SELECT m.*, r.read_at", "SELECT COUNT(*)")
        count_q = count_q[:count_q.rfind("LIMIT")]
        c = await db.execute(count_q, params[:-1])
        total = (await c.fetchone())[0]

        messages = []
        for row in rows:
            msg = _serialize_inbox_message(row, include_body=include_body)
            # Include parent message context for replies
            if row["in_reply_to"]:
                pc = await db.execute("SELECT from_agent, subject, body FROM messages WHERE id = ?", (row["in_reply_to"],))
                parent = await pc.fetchone()
                if parent:
                    msg["parentContext"] = {"from": parent["from_agent"], "subject": parent["subject"], "preview": (parent["body"] or "")[:100]}
            messages.append(msg)

        # Mark as read + update status (unless peek)
        if not peek:
            now = _now()
            unread_found = 0
            for msg in messages:
                if not msg["read"]:
                    unread_found += 1
                    await db.execute(
                        "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                        (msg["id"], agent_id, now)
                    )
            # Complete stuck dispatch runs linked to messages we just read.
            # Only claimed/running (stuck from dead bridges) — NOT queued.
            # Queued dispatches should be left for the bridge to claim and
            # execute as a turn. Completing them here would prevent the wake.
            if unread_found > 0:
                read_msg_ids = [msg["id"] for msg in messages if not msg["read"]]
                for msg_id in read_msg_ids:
                    await db.execute(
                        """
                        UPDATE dispatch_runs
                        SET status = 'completed', summary = 'Message read via inbox', finished_at = ?
                        WHERE message_id = ? AND target_agent = ? AND status IN ('claimed', 'running')
                        """,
                        (now, msg_id, agent_id),
                    )

            # Smart status: got messages = working, no messages = idle
            new_status = "working" if unread_found > 0 else "idle"
            await db.execute(
                "UPDATE agents SET last_seen = ?, status = CASE WHEN status = 'stopped' THEN status ELSE ? END WHERE id = ?",
                (now, new_status, agent_id)
            )
            await db.commit()

        return {"total": total, "showing": len(messages), "messages": messages}
    finally:
        await db.close()


@router.get("/messages/recent")
async def recent_messages(
    request: Request,
    limit: int = Query(80, ge=1, le=250),
):
    """Recent human-scale message activity without channel fanout duplicates."""
    db = await get_db()
    try:
        cursor = await db.execute(
            """
            SELECT m.*, rr.read_at AS read_at
            FROM messages m
            LEFT JOIN read_receipts rr ON rr.message_id = m.id AND rr.agent_id = m.to_agent
            WHERE
              (m.source = 'direct' AND m.to_agent IS NOT NULL)
              OR (m.source = 'channel' AND m.to_agent IS NULL)
            ORDER BY m.timestamp DESC
            LIMIT ?
            """,
            (limit,),
        )
        messages = []
        for row in await cursor.fetchall():
            messages.append({
                "id": row["id"],
                "from": row["from_agent"],
                "to": row["to_agent"],
                "channel": row["channel"],
                "source": row["source"],
                "type": row["type"],
                "subject": row["subject"],
                # Full body so the dashboard chat renders complete messages — the bubble
                # reads `m.body` and previously fell back to the 240-char `preview`, so
                # EVERY message was truncated to 240 chars in the conversation view
                # (operator-reported 2026-07-10). `preview` is kept for the light DM-rail
                # one-liner; `body` carries the real content.
                "body": row["body"] or "",
                "preview": _clip_text(row["body"] or "", 240),
                "priority": row["priority"],
                "timestamp": row["timestamp"],
                "inReplyTo": row["in_reply_to"],
                "dispatchRequested": bool(row["dispatch_requested"]) if "dispatch_requested" in row.keys() else False,
                # Recipient-perspective read state (rr.agent_id = to_agent) so the dashboard's
                # unread badges work; channel rows (to_agent NULL) have no receipt → read=False.
                "read": ("read_at" in row.keys()) and (row["read_at"] is not None),
                "readAt": row["read_at"] if "read_at" in row.keys() else None,
            })
        return {"ok": True, "messages": messages, "total": len(messages)}
    finally:
        await db.close()


@router.get("/messages/search")
async def search_messages(
    request: Request, query: str = "",
    agentId: Optional[str] = None,
    scope: str = Query("all", pattern="^(inbox|shared|all)$"),
    limit: int = Query(10, ge=1, le=100),
):
    db = await get_db()
    try:
        q = f"%{query.lower()}%"
        results = []
        # What was ACTUALLY consulted. Returned to the caller because an empty result from this
        # endpoint was being read as "no such message exists" when messages had never been
        # searched at all — see below. A search that cannot say what it searched cannot support an
        # absence claim, and this one was being used to license work on exactly that basis.
        searched: list[str] = []
        skipped: list[str] = []

        if scope in ("inbox", "all"):
            if agentId:
                # BOTH DIRECTIONS. This was `to_agent = ?` only, so an agent could not find
                # messages it had SENT. Reported 2026-08-10 by project-s-manager, who searched for a term
                # it had dispatched itself and got nothing: of 101 messages containing "P0-Q", 49
                # were TO it (findable) and 52 were FROM it (invisible). "My own record" plainly
                # includes what I said, not just what I was told.
                cursor = await db.execute(
                    "SELECT * FROM messages WHERE (to_agent = ? OR from_agent = ?) "
                    "AND (LOWER(subject) LIKE ? OR LOWER(body) LIKE ? OR LOWER(from_agent) LIKE ?) "
                    "ORDER BY timestamp DESC LIMIT ?",
                    (agentId, agentId, q, q, q, limit)
                )
                for row in await cursor.fetchall():
                    results.append({
                        "type": "message", "id": row["id"], "from": row["from_agent"],
                        "to": row["to_agent"], "subject": row["subject"],
                        "preview": (row["body"] or "")[:150],
                    })
                searched.append("messages")
            else:
                # NO agentId MEANS MESSAGES WERE NEVER SEARCHED, and the old response gave no sign
                # of it — it just returned artifact hits, or nothing. That silence is what makes
                # this dangerous rather than merely limited: a caller using this to check "was
                # this already ruled?" reads the empty result as "no", and proceeds. It FAILS
                # OPEN. Naming the omission is the fix; the access model is unchanged.
                skipped.append("messages (no agentId supplied — messages were NOT searched)")

        if scope in ("shared", "all"):
            cursor = await db.execute(
                "SELECT * FROM shared_artifacts WHERE LOWER(name) LIKE ? OR LOWER(description) LIKE ? LIMIT ?",
                (q, q, limit)
            )
            for row in await cursor.fetchall():
                results.append({
                    "type": "shared", "name": row["name"], "from": row["from_agent"],
                    "description": row["description"], "size": row["size"],
                })
            searched.append("shared")

        return {
            "results": results[:limit],
            "total": len(results),
            "searched": searched,
            "skipped": skipped,
        }
    finally:
        await db.close()


# ─── Agent Info ──────────────────────────────────────────────────────────────

@router.get("/agents/{agent_id}/last-read")
async def agent_last_read(agent_id: str, request: Request):
    """Get the last message this agent read — useful for checking if they've seen your message."""
    db = await get_db()
    try:
        cursor = await db.execute(
            "SELECT m.*, r.read_at FROM read_receipts r JOIN messages m ON m.id = r.message_id WHERE r.agent_id = ? ORDER BY r.read_at DESC LIMIT 1",
            (agent_id,)
        )
        row = await cursor.fetchone()
        if not row:
            return {"agentId": agent_id, "lastRead": None}
        return {"agentId": agent_id, "lastRead": {
            "messageId": row["id"], "from": row["from_agent"], "subject": row["subject"],
            "type": row["type"], "readAt": row["read_at"], "timestamp": row["timestamp"],
        }}
    finally:
        await db.close()


async def _adopt_live_resident_driver(db, agent_id: str) -> bool:
    """SELF-HEAL for the launch-terminal-first / switch-second ordering (2026-06-12,
    project-s-manager strand): a channel sidecar claiming/beating for a RESIDENT-mode agent with
    driver_state != 'driving' is only a DISPLACED MANAGED driver when no live resident
    session exists. When a FRESH resident bridge row is beating, this sidecar IS that live
    resident session's own delivery path — the operator launched the resident terminal
    FIRST (registration set driver_state='driving') and clicked "switch to resident"
    SECOND, and the switch clobbered driver_state back to 'idle'. Releasing the sidecar
    then silently killed resident delivery: sends reported "sent", runs queued forever,
    nothing claimed. Adopt the driving state instead of releasing. Returns True when
    adopted (caller skips the release)."""
    # bridge_kind is '' on a registration-created row (only heartbeats stamp the kind) —
    # accept that shape only when the bridge row itself was registered as a RESIDENT
    # session; a managed registration's kindless bridge must never count as a live
    # resident driver (it would re-adopt a genuinely displaced agent).
    row = await (await db.execute(
        "SELECT id FROM bridge_instances WHERE agent_id = ? "
        "AND (bridge_kind = 'resident' OR (COALESCE(bridge_kind, '') = '' AND session_mode = 'resident')) "
        "AND COALESCE(superseded_by, '') = '' AND datetime(last_seen) > datetime('now', '-150 seconds') "
        "LIMIT 1",
        (agent_id,),
    )).fetchone()
    if not row:
        return False
    await db.execute("UPDATE agents SET driver_state = 'driving' WHERE id = ?", (agent_id,))
    return True


@router.post("/agents/{agent_id}/heartbeat")
async def agent_heartbeat(agent_id: str, request: Request):
    """Lightweight heartbeat — bridge poll loop calls this to signal liveness."""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    bridge_id = str(body.get("bridgeId", "") or "").strip()
    terminal_id = str(body.get("terminalId", "") or "").strip()
    bridge_kind = str(body.get("bridgeKind", "") or "").strip().lower()
    now = _now()
    db = await get_db()
    try:
        tombstone = await _agent_tombstone(db, agent_id)
        if tombstone:
            raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
        # Mode FSM release signal (Task 4.1, 2026-05-30). Symmetric with the
        # claim path: a DISPLACED managed sidecar (bridgeKind="channel-sidecar")
        # pulsing turn_busy via heartbeat is told to RELEASE once the agent has
        # been switched to resident, so it stops driving even between claims.
        # driver_state guard (2026-05-31, project-s-manager): see the claim-path comment.
        # A live resident driver (driver_state='driving') keeps its own delivery
        # sidecar; only a displaced managed driver (not 'driving') is released.
        if bridge_kind == "channel-sidecar":
            mode_row = await (await db.execute(
                "SELECT session_mode, driver_state FROM agents WHERE id = ?",
                (agent_id,),
            )).fetchone()
            if (
                mode_row
                and _normalize_session_mode(mode_row["session_mode"] or "resident") != "managed"
                and str((mode_row["driver_state"] if "driver_state" in mode_row.keys() else "") or "").strip().lower() != "driving"
            ):
                # Live resident bridge ⇒ this is the resident's OWN delivery sidecar,
                # not a displaced managed driver — adopt driving instead of releasing
                # (see _adopt_live_resident_driver).
                if await _adopt_live_resident_driver(db, agent_id):
                    await db.commit()
                else:
                    return {"ok": True, "release": True}
        if bridge_id:
            bridge_row = await (await db.execute(
                "SELECT superseded_by FROM bridge_instances WHERE id = ? AND agent_id = ?",
                (bridge_id, agent_id),
            )).fetchone()
            if bridge_row and str(bridge_row["superseded_by"] or "").strip():
                return {
                    "ok": False,
                    "ignored": True,
                    "reason": "bridge_superseded",
                    "supersededBy": str(bridge_row["superseded_by"] or "").strip(),
                }
        await db.execute(
            "UPDATE agents SET last_seen = ?, status = CASE WHEN status = 'stopped' THEN status ELSE 'active' END WHERE id = ?",
            (now, agent_id),
        )
        if bridge_id:
            if terminal_id:
                await db.execute(
                    "UPDATE bridge_instances SET last_seen = ?, terminal_id = ? WHERE id = ? AND agent_id = ?",
                    (now, terminal_id, bridge_id, agent_id),
                )
            else:
                await db.execute(
                    "UPDATE bridge_instances SET last_seen = ? WHERE id = ? AND agent_id = ?",
                    (now, bridge_id, agent_id),
                )
        # Unconditional liveness beat (Workstream A, 2026-06-01). A long-lived
        # bridge posts {bridgeId, bridgeKind, liveness:true} on a fixed interval
        # regardless of turn activity, so last_seen is a true "alive now" signal.
        # Unlike the plain UPDATE above (which no-ops when the bridge has no row
        # yet — e.g. an idle channel-sidecar that never claimed), this UPSERTS the
        # row, refreshing its current agent identity as well as last_seen +
        # bridge_kind. It never clears superseded_by and never touches turn
        # state. (A superseded existing row is already short-circuited by the
        # guard above.)
        if body.get("liveness") and bridge_id:
            arow = await (await db.execute(
                "SELECT machine_id, runtime, session_mode FROM agents WHERE id = ?", (agent_id,),
            )).fetchone()
            arow_machine = (arow["machine_id"] if arow else "") or ""
            arow_runtime = (arow["runtime"] if arow else "") or "generic"
            if bridge_kind == "channel-sidecar":
                await _record_channel_sidecar_heartbeat(
                    db,
                    bridge_id=bridge_id,
                    agent_id=agent_id,
                    machine_id=arow_machine,
                    runtime=arow_runtime,
                    session_mode=(arow["session_mode"] if arow else "") or "managed",
                    now=now,
                )
            else:
                # FIX SET B3 (2026-06-03): the 30s liveness beat from the host-side
                # bridge (server.js) posts bridgeKind="resident", but the SAME agent
                # may have a wrapper-child / channel-sidecar bridge row that registered
                # the authoritative managed kind. A plain COALESCE(NULLIF(?,''),...)
                # let that generic "resident" beat DEMOTE a 'managed-wrapper-child'
                # (or 'channel-sidecar') back to 'resident' — after which
                # _has_live_managed_wrapper_child / _has_live_channel_sidecar stop
                # matching and the managed agent loses its claimer (the lc-coder /
                # codex-managed strand). Guard: an incoming '' or 'resident' can NEVER
                # overwrite an existing 'managed-wrapper-child' or 'channel-sidecar';
                # any other incoming kind still COALESCE-wins as before.
                updated = await db.execute(
                    "UPDATE bridge_instances SET last_seen = ?, "
                    "bridge_kind = CASE "
                    "WHEN COALESCE(bridge_kind, '') IN ('managed-wrapper-child', 'channel-sidecar') "
                    "AND COALESCE(?, '') IN ('', 'resident') THEN bridge_kind "
                    "ELSE COALESCE(NULLIF(?, ''), bridge_kind) END "
                    "WHERE id = ? AND agent_id = ?",
                    (now, bridge_kind, bridge_kind, bridge_id, agent_id),
                )
                if not getattr(updated, "rowcount", 0):
                    await db.execute(
                        """
                        INSERT OR IGNORE INTO bridge_instances (
                            id, agent_id, machine_id, runtime, session_mode,
                            session_handle, terminal_id, bridge_kind,
                            registered_at, last_seen, superseded_by, superseded_at
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        (bridge_id, agent_id,
                         _normalize_machine_id(arow_machine),
                         arow_runtime,
                         "managed", "", "", bridge_kind or "resident",
                         now, now, "", None),
                    )
                    await db.execute(
                        "UPDATE bridge_instances SET last_seen = ? WHERE id = ? AND agent_id = ?",
                        (now, bridge_id, agent_id),
                    )
        # Liveness recovery (audit 2026-06-28): a plain liveness beat (no turnBusy) doesn't flip
        # turn state, but it DOES prove the bridge is alive again. If the agent was cached
        # `offline`, drop that entry so the next read recomputes to available/online instead of
        # serving offline for the full ~180s horizon (the documented "recovery on any real event
        # is immediate" contract was violated — invalidation only ran on the turnBusy path).
        # Surgical: only the offline-cached case, so normal online agents keep their warm cache.
        if body.get("liveness"):
            _cached_live = _live_state_get(agent_id)
            if _cached_live and _cached_live.get("status") == "offline":
                await _invalidate_agent_live_state(db, agent_id)

        # Authoritative turn-busy signal (contract with the bridge). Missing
        # "turnBusy" → liveness only (old-bridge safe). turnBusy=true: latest
        # bridge wins. turnBusy=false: only the owning bridge+run may clear,
        # so a stale false from a superseded bridge/run cannot wipe a newer
        # active turn.
        turn_flip = False  # WS-1: did this heartbeat actually change turn_busy (working⇄ready)?
        if "turnBusy" in body:
            turn_busy = bool(body.get("turnBusy"))
            turn_run_id = str(body.get("turnRunId", "") or "").strip()
            turn_runtime = str(body.get("turnRuntime", "") or "").strip()
            _prev_row = await (await db.execute(
                "SELECT turn_busy FROM agent_turn_state WHERE agent_id = ?", (agent_id,))).fetchone()
            _prev_busy = bool(_prev_row and _prev_row["turn_busy"])
            if turn_busy:
                await db.execute(
                    """
                    INSERT INTO agent_turn_state (agent_id, turn_busy, turn_run_id, turn_bridge_id, turn_runtime, turn_updated_at)
                    VALUES (?, 1, ?, ?, ?, ?)
                    ON CONFLICT(agent_id) DO UPDATE SET
                        turn_busy = 1,
                        turn_run_id = excluded.turn_run_id,
                        turn_bridge_id = excluded.turn_bridge_id,
                        turn_runtime = excluded.turn_runtime,
                        turn_updated_at = excluded.turn_updated_at
                    """,
                    (agent_id, turn_run_id, bridge_id, turn_runtime, now),
                )
                turn_flip = not _prev_busy  # to-working transition
                # status v2 (Fix A, 2026-06-05): the /heartbeat turnBusy field is the
                # DOMINANT turn signal for MANAGED runtimes (hermes/codex/pi/opencode)
                # and claude channel-woken turns — the dispatch lifecycle pulses it,
                # but it only ever wrote agent_turn_state (OLD engine) and never fed
                # agent_status_state, so the `new` engine showed online/idle mid-turn.
                # Feed turn_start here too. Flag-agnostic at the write layer (only the
                # `new` read path consumes agent_status_state, so it is a no-op for
                # `old`); idempotent with any resident turn-start hook (turn_start just
                # sets in_turn=1). Mirrors the /turn-start endpoint's same pattern.
                await _apply_status_event(db, agent_id, {"kind": "turn_start", "runId": turn_run_id})
            else:
                cur = await (await db.execute(
                    "SELECT turn_bridge_id, turn_run_id FROM agent_turn_state WHERE agent_id = ?",
                    (agent_id,),
                )).fetchone()
                if cur:
                    stored_bridge = str(cur["turn_bridge_id"] or "").strip()
                    stored_run = str(cur["turn_run_id"] or "").strip()
                    if stored_bridge == bridge_id and (not stored_run or stored_run == turn_run_id):
                        await db.execute(
                            "UPDATE agent_turn_state SET turn_busy = 0, turn_updated_at = ? WHERE agent_id = ?",
                            (now, agent_id),
                        )
                        # status v2 (Fix A): clear in_turn ONLY inside the SAME
                        # ownership guard that gates the turn_busy=0 write, so a
                        # stale/superseded bridge or a non-owning run can never wipe
                        # a live turn's in_turn. Mirrors exactly the guard the
                        # turn_busy=0 write uses — never clears where the old code
                        # would not clear turn_busy.
                        await _apply_status_event(db, agent_id, {"kind": "turn_end", "runId": ""})
                        turn_flip = _prev_busy  # to-ready transition (only when we actually cleared)
            # A turn_busy flip changes derived status (working ⇄ idle). Invalidate
            # the live-state cache so the next read recomputes immediately, instead
            # of lagging up to the 60s reconcile sweep. Symmetric with the dedicated
            # /turn-start and /turn-end endpoints, which already invalidate.
            await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        # WS-1 (2026-06-17): the /heartbeat turnBusy field is the DOMINANT turn signal for
        # managed runtimes, but it only invalidated the cache — the dashboard still waited its
        # ~60s poll to see the flip. Push it immediately, but ONLY on an actual working⇄ready
        # flip (not every 3s liveness/refresh beat), flag-gated to keep `old` unchanged.
        if turn_flip:
            settings = await _load_settings(db)
            await _broadcast_engine_status(await _get_ws(request), db, agent_id, settings=settings)
        return {"ok": True}
    finally:
        await db.close()


@router.post("/agents/{agent_id}/claimer-lease")
async def post_claimer_lease(agent_id: str, request: Request):
    """WS5 Task 5.1 (2026-06-02): record a delivery-loop claimer lease.

    The managed sidecar-delivery loop (hermes-managed-host.js) POSTs
    {action: "acquire"} the moment it becomes a live claimer (gateway ok +
    heartbeat + first successful /dispatch/claim — the same point it writes the
    loop-ready marker) and {action: "release"} in its terminal teardown path.

    The lease is the positive deliverability signal that lets the send path tell
    a genuinely-deaf target (released/stale lease) apart from a healthy claimer
    that simply has not polled yet (no lease ever ⇒ fall back to lazy delivery).
    Best-effort/no-throw on the bridge side; tombstoned agents 410 so a removed
    agent's loop stops re-acquiring.
    """
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    action = str(body.get("action", "") or "").strip().lower()
    bridge_id = str(body.get("bridgeId", "") or "").strip()
    if action not in {"acquire", "release"}:
        raise HTTPException(400, "action must be 'acquire' or 'release'")
    now = _now()
    db = await get_db()
    try:
        tombstone = await _agent_tombstone(db, agent_id)
        if tombstone:
            raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
        agent_row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        state = await _record_claimer_lease(db, agent_id, action=action, bridge_id=bridge_id, now=now)
        # A lease flip changes deliverability/derived status — invalidate the
        # live-state cache so the next read recomputes immediately.
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        return {"ok": True, "state": state}
    finally:
        await db.close()


@router.post("/agents/{agent_id}/stop-worker")
async def stop_agent_worker(agent_id: str, request: Request):
    """Phase 4: dashboard Stop → agent.status = 'available'.

    Single endpoint that tears down whatever persistent worker the agent
    has (virtual rpc terminal_session, live agent_sessions, terminal
    bindings, runtime_state.virtualTerminalId pointer, turn_busy pulse).
    Bridge-side resources (PiSession pool entry, codex/opencode session
    pools, claude-aify wrapper PTY) get cleaned up by the bridge on its
    next reconcile cycle — the service-side teardown here is
    authoritative for the agent's reported status.

    The agent's persistent identity (registration, capabilities,
    conversation history, session_handle for resume) is preserved.
    Only the live worker lifecycle ends.
    """
    db = await get_db()
    try:
        try:
            body = await request.json()
        except Exception:
            body = {}
        requested_by = str(body.get("requestedBy") or "dashboard").strip() or "dashboard"
        agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        now = _now()
        runtime_state = _json_loads_or(agent_row["runtime_state"], {}) or {}
        virtual_terminal_id = str(runtime_state.get("virtualTerminalId") or "").strip()
        terminal_payload = None
        terminal_control_id = ""
        if virtual_terminal_id:
            row = await (await db.execute(
                "SELECT * FROM terminal_sessions WHERE id = ?",
                (virtual_terminal_id,),
            )).fetchone()
            if row:
                # Database state cannot stop a process on the owning host. Queue
                # the bridge-side stop before marking the row stopped. For managed
                # Hermes, server.js also uses this control to reap the detached
                # gateway/loop/daemon triad for this agent only.
                terminal_control_id = await _append_terminal_control(
                    db,
                    terminal_id=virtual_terminal_id,
                    environment_id=str(row["environment_id"] or ""),
                    bridge_id=str(row["bridge_id"] or ""),
                    action="stop",
                    requested_by=requested_by,
                )
                await db.execute(
                    """
                    UPDATE terminal_sessions
                    SET status = 'stopped',
                        stopped_at = COALESCE(stopped_at, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now, now, virtual_terminal_id),
                )
                await _append_terminal_event(
                    db,
                    virtual_terminal_id,
                    "agent_worker_stopped",
                    json.dumps({"agentId": agent_id, "requestedAt": now}),
                )
                terminal_payload = _terminal_session_to_dict(row)
            runtime_state.pop("virtualTerminal", None)
            runtime_state.pop("virtualTerminalId", None)
        # REAL terminals too (R2, 2026-07-26). The block above only ever stopped
        # runtime_state.virtualTerminalId — Pi's synthesized RPC terminal — so for every
        # wrapper-backed runtime (claude-aify / hermes-aify / codex-aify PTYs) this endpoint
        # tore down DB state and reported success while the actual process kept running. The
        # operator's "Stop worker" button therefore lied on a destructive action.
        #
        # No new machinery: the same `_append_terminal_control(action="stop")` the virtual path
        # uses is what session-control already relies on, and host-side TERMINAL_MANAGER.stop
        # escalates SIGTERM→SIGKILL. Only the target was wrong.
        #
        # `id NOT LIKE 'vterm_%'` skips the synthesized rows (handled above, and already marked
        # stopped) so a virtual terminal is never double-stopped.
        live_terminals = await (await db.execute(
            """
            SELECT * FROM terminal_sessions
            WHERE agent_id = ?
              AND id NOT LIKE 'vterm_%'
              AND LOWER(COALESCE(status,'')) IN
                  ('starting','attached','running','active','idle','recovering')
            """,
            (agent_id,),
        )).fetchall()
        for row in live_terminals:
            real_terminal_id = str(row["id"] or "")
            if not real_terminal_id:
                continue
            await _append_terminal_control(
                db,
                terminal_id=real_terminal_id,
                environment_id=str(row["environment_id"] or ""),
                bridge_id=str(row["bridge_id"] or ""),
                action="stop",
                requested_by=requested_by,
            )
            # 'stopping', NOT 'stopped' — the TRANSITIONAL state, matching the shared
            # session-control path (api_v2.py:12407). The stop is only QUEUED here; the host has
            # not acknowledged it yet, so claiming 'stopped' asserts a process death that has not
            # happened — the same "state that lies" defect this release exists to remove. A wedged
            # 'stopping' row is caught by the STUCK_STOPPING_GRACE_SECONDS reaper.
            await db.execute(
                """
                UPDATE terminal_sessions
                SET status = 'stopping',
                    updated_at = ?
                WHERE id = ?
                """,
                (now, real_terminal_id),
            )
            await _append_terminal_event(
                db,
                real_terminal_id,
                "agent_worker_stopped",
                json.dumps({"agentId": agent_id, "requestedAt": now, "terminal": "real"}),
            )
            if terminal_payload is None:
                terminal_payload = _terminal_session_to_dict(row)
        await db.execute(
            "UPDATE agents SET runtime_state = ?, last_seen = ? WHERE id = ?",
            (json.dumps(runtime_state), now, agent_id),
        )
        # End any live agent_sessions for the agent — they tracked the
        # worker process which is being torn down.
        await db.execute(
            """
            UPDATE agent_sessions
            SET status = 'ended',
                ended_at = COALESCE(ended_at, ?),
                last_seen = ?
            WHERE agent_id = ?
              AND status IN ('starting', 'running', 'recovering', 'restarting', 'cli-takeover', 'managed-warm')
            """,
            (now, now, agent_id),
        )
        # Clear turn_busy.
        await db.execute(
            """
            INSERT INTO agent_turn_state (agent_id, turn_busy, turn_run_id, turn_bridge_id, turn_runtime, turn_updated_at)
            VALUES (?, 0, '', '', '', ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                turn_busy = 0,
                turn_run_id = '',
                turn_bridge_id = '',
                turn_runtime = '',
                turn_updated_at = excluded.turn_updated_at
            """,
            (agent_id, now),
        )
        # Keep the v2 engine in sync (dual-table drift guard, review M3 2026-06-10).
        await _clear_status_state_in_turn(db, agent_id)
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_worker_stopped", {"agentId": agent_id, "virtualTerminalId": virtual_terminal_id})
        await _broadcast_agent_status(ws, db, agent_id)
        return {
            "ok": True,
            "agentId": agent_id,
            "virtualTerminalId": virtual_terminal_id,
            "terminalControlId": terminal_control_id,
            "terminal": terminal_payload,
        }
    finally:
        await db.close()


class AgentStatusEventRequest(BaseModel):
    kind: str
    runId: str | None = None
    bridgeId: str | None = None
    detail: str | None = None

async def _clear_status_state_in_turn(db, agent_id: str) -> None:
    """Clear the v2 engine's in_turn alongside an agent_turn_state turn_busy clear.

    Dual-table drift guard (review M3, 2026-06-10): the busy SETTERS feed both tables, but
    several reaper/clear paths cleared only agent_turn_state — under status_engine=new the
    agent stayed `working` until the 30-min backstop (and under `old` the disagreement log
    spammed). Commit-free on purpose: callers (reapers inside the reconcile transaction,
    endpoints with their own commit) own the transaction boundary.
    """
    now = _now()
    await db.execute(
        "UPDATE agent_status_state SET in_turn = 0, turn_run_id = '', "
        "last_event = 'turn_end', last_event_at = ?, updated_at = ? "
        "WHERE agent_id = ? AND in_turn = 1",
        (now, now, agent_id),
    )


async def _apply_status_event(db, agent_id: str, event: dict) -> dict:
    now = _now()
    row = await (await db.execute(
        "SELECT in_turn, awaiting_input, turn_run_id FROM agent_status_state WHERE agent_id = ?",
        (agent_id,))).fetchone()
    cur = {"in_turn": (row["in_turn"] if row else 0),
           "awaiting_input": (row["awaiting_input"] if row else 0),
           "turn_run_id": (row["turn_run_id"] if row else "")}
    new = apply_event(cur, event)
    await db.execute("""
        INSERT INTO agent_status_state (agent_id, in_turn, awaiting_input, turn_run_id,
                                        last_event, last_event_at, updated_at)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(agent_id) DO UPDATE SET
            in_turn=excluded.in_turn, awaiting_input=excluded.awaiting_input,
            turn_run_id=excluded.turn_run_id, last_event=excluded.last_event,
            last_event_at=excluded.last_event_at, updated_at=excluded.updated_at
    """, (agent_id, new["in_turn"], new["awaiting_input"], new["turn_run_id"],
          str(event.get("kind") or ""), now, now))
    await db.commit()
    return new

async def _broadcast_engine_status(ws, db, agent_id: str, *, settings=None) -> None:
    """status v2 (Phase D1): push the EVENT-ENGINE status for one agent over WS
    so the dashboard reflects a turn start/end the instant the event lands — not
    on its next poll. Best-effort: never raise into the caller. Only meaningful
    under `status_engine=new`; callers gate on the flag so the legacy `old` path
    stays push-identical to before (it uses `_broadcast_agent_status`).
    """
    if ws is None:
        return
    try:
        agent_id = str(agent_id or "").strip()
        if not agent_id:
            return
        row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            return
        settings = settings or await _load_settings(db)
        # Manual statuses (stop/disable) are operator overrides both paths honor
        # identically — surface the persisted status, not an engine derivation.
        manual = str(row["status"] or "").strip().lower()
        if manual in _MANUAL_STATUSES:
            status = manual
            note = _row_status_note(row)
        else:
            status = await engine_status(db, row, settings=settings)
            note = ""
        await ws.broadcast("agent_status", {
            "agentId": agent_id,
            "status": status or "",
            "statusNote": note or "",
        })
    except Exception:
        pass


@router.post("/agents/{agent_id}/status-event")
async def post_status_event(agent_id: str, req: AgentStatusEventRequest, request: Request):
    db = await get_db()
    try:
        row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        await _apply_status_event(db, agent_id, req.model_dump())
        await _invalidate_agent_live_state(db, agent_id)  # pops the in-memory live-status cache
        # The invalidate is an in-memory dict pop now (2026-06-18) — immediate, not tied to a
        # commit. The commit below persists _apply_status_event's turn-state write.
        await db.commit()
        # Push the transition immediately so the dashboard updates the instant a turn
        # starts/ends (proof-based engine is the only path).
        settings = await _load_settings(db)
        ws = await _get_ws(request)
        await _broadcast_engine_status(ws, db, agent_id, settings=settings)
        return {"ok": True, "agentId": agent_id, "kind": req.kind}
    finally:
        await db.close()


@router.post("/agents/{agent_id}/console-working")
async def agent_console_working(agent_id: str, request: Request):
    """Spinner-gated working lease from the managed-claude console PTY.

    The host bridge POSTs this while the claude TUI working footer
    ("esc to interrupt" / "<glyph> <verb> for <time>") is visible. It stamps a
    short TTL lease that is OR'd into derived `working` — additive, never clears
    turn_busy, self-expires when the spinner stops. This closes the
    "online while thinking" under-report the per-completed-message transcript
    cannot see. Idempotent best-effort.
    """
    now = _now()
    db = await get_db()
    try:
        agent_row = await (await db.execute(
            "SELECT id FROM agents WHERE id = ?", (agent_id,)
        )).fetchone()
        if not agent_row:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        try:
            body = await request.json()
        except Exception:
            body = {}
        subagents = bool(isinstance(body, dict) and body.get("subagents"))
        await db.execute(
            "INSERT INTO agent_console_signal (agent_id, working_at, subagents_at) VALUES (?, ?, ?) "
            "ON CONFLICT(agent_id) DO UPDATE SET working_at = excluded.working_at, "
            "subagents_at = CASE WHEN ? THEN excluded.working_at ELSE '' END",
            (agent_id, now, now if subagents else "", 1 if subagents else 0),
        )
        # Invalidate the in-memory live-status cache (a dict pop now, 2026-06-18 — immediate,
        # not tied to the commit) so the next read recomputes the spinner-driven to-working.
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        # Push the working lease immediately so the spinner-driven to-working shows without
        # the ~60s poll wait.
        settings = await _load_settings(db)
        await _broadcast_engine_status(await _get_ws(request), db, agent_id, settings=settings)
    finally:
        await db.close()
    return {"ok": True}


@router.post("/agents/{agent_id}/turn-start")
async def agent_turn_start(agent_id: str, request: Request):
    """Harness-level turn-START signal — symmetric counterpart to /turn-end.

    Called by per-runtime UserPromptSubmit hooks (claude-aify's
    UserPromptSubmit hook installed via install.sh) when the operator
    types a prompt directly into the resident CLI without going through
    aify-comms's dispatch path. Without this, channel-route dispatches
    correctly flip the agent to "working" but direct CLI typing leaves
    the status at "online" while the assistant is actually mid-turn —
    operator-asked 2026-05-22 to make the two surfaces symmetric.

    Idempotent: refreshes turn_updated_at on every call so the 120s
    server-side staleness window keeps resetting while the assistant
    works.
    """
    db = await get_db()
    try:
        tombstone = await _agent_tombstone(db, agent_id)
        if tombstone:
            raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
        agent_row = await (await db.execute(
            "SELECT id, runtime FROM agents WHERE id = ?", (agent_id,)
        )).fetchone()
        if not agent_row:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        now = _now()
        runtime = _normalize_runtime(agent_row["runtime"] or "claude-code")
        # If a managed dispatch is already in flight (turn_run_id set,
        # fresh, set by a real bridge), DON'T clobber the dispatch
        # context with our user-prompt-submit attribution. Just refresh
        # turn_updated_at so the existing run linkage keeps the
        # dashboard's "working on subject X" display intact.
        await db.execute(
            """
            INSERT INTO agent_turn_state (agent_id, turn_busy, turn_run_id, turn_bridge_id, turn_runtime, turn_updated_at)
            VALUES (?, 1, '', 'user-prompt-submit', ?, ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                turn_busy = 1,
                turn_bridge_id = CASE
                    WHEN turn_busy = 1 AND COALESCE(turn_run_id, '') != ''
                         AND COALESCE(turn_bridge_id, '') NOT IN ('', 'user-prompt-submit')
                    THEN turn_bridge_id
                    ELSE 'user-prompt-submit'
                END,
                turn_runtime = excluded.turn_runtime,
                turn_updated_at = excluded.turn_updated_at
            """,
            (agent_id, runtime, now),
        )
        await db.execute(
            "UPDATE agents SET last_seen = ? WHERE id = ?",
            (now, agent_id),
        )
        # status v2: feed the event-driven engine from the SAME turn signal so the
        # `new` engine reflects working without a separate post. Flag-agnostic — only
        # the `new` read path reads agent_status_state, so this is a no-op for `old`.
        await _apply_status_event(db, agent_id, {"kind": "turn_start", "runId": ""})
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        # Push the transition immediately so the dashboard reflects to-working within a
        # second instead of waiting out its ~60s poll.
        settings = await _load_settings(db)
        await _broadcast_engine_status(await _get_ws(request), db, agent_id, settings=settings)
        return {"ok": True, "agentId": agent_id}
    finally:
        await db.close()


@router.post("/agents/{agent_id}/turn-end")
async def agent_turn_end(agent_id: str, request: Request):
    """Harness-level turn-end signal.

    Called by per-runtime Stop hooks (claude-aify's Stop hook, hermes's
    post_tool_call hook variant, etc.) when the agent has finished its
    current turn at the HARNESS level — i.e., the assistant turn is
    actually over, not just "the agent sent a message." Authoritative
    clear of turn_busy regardless of which bridge originally set it,
    because the harness itself is the source of truth about when its
    own turns end. This is the architectural complement to the
    per-runtime native turn-end signals (codex turn/completed, pi
    agent_end, hermes process exit) that already exist for managed
    runs but were missing for resident claude under claude-channel.js.

    Idempotent: calling when turn_busy is already 0 is a no-op (still
    refreshes turn_updated_at for liveness tracking).
    """
    db = await get_db()
    try:
        tombstone = await _agent_tombstone(db, agent_id)
        if tombstone:
            raise HTTPException(410, f"Agent '{agent_id}' was intentionally removed")
        agent_row = await (await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))).fetchone()
        if not agent_row:
            raise HTTPException(404, f'Agent "{agent_id}" not found')
        # WS-4a (2026-06-17): a turn-end carrying a bridgeId comes from a bridge-side turn
        # DETECTOR (the harness Stop hook posts no body, so it stays authoritative). If that
        # bridge has been SUPERSEDED by a newer one for this agent, ignore the clear — a stale
        # detector from a replaced bridge must not false-clear the live successor's turn (the
        # F5 working→idle flap on bridge restart mid-turn). The heartbeat turnBusy=false path
        # already has this guard; this brings the dedicated endpoint in line for detector posts.
        try:
            _body = await request.json()
        except Exception:
            _body = {}
        _posting_bridge = str((_body or {}).get("bridgeId") or "").strip()
        if _posting_bridge:
            _sup = await (await db.execute(
                "SELECT superseded_by FROM bridge_instances WHERE id = ? AND agent_id = ?",
                (_posting_bridge, agent_id),
            )).fetchone()
            if _sup and str((_sup["superseded_by"] if "superseded_by" in _sup.keys() else "") or "").strip():
                return {"ok": True, "agentId": agent_id, "ignored": "superseded_bridge"}
        # No-op fast path (2026-07-19): a KEEP-CLEARED detector re-assert fires every ~45s for the
        # WHOLE idle life of every agent. When there is genuinely nothing to clear — turn_busy already 0
        # AND the engine's in_turn already 0 — the full write+commit+broadcast is pure waste (the
        # periodic-write anti-pattern the _LIVE_STATE_CACHE redesign removed). Skip it. A real stray
        # (either bit set) still takes the full clear below, preserving KEEP-CLEARED's healing purpose.
        # last_seen refresh is safe to skip here: the unconditional liveness beat owns liveness.
        _tb = await (await db.execute(
            "SELECT turn_busy FROM agent_turn_state WHERE agent_id = ?", (agent_id,)
        )).fetchone()
        _st = await (await db.execute(
            "SELECT in_turn FROM agent_status_state WHERE agent_id = ?", (agent_id,)
        )).fetchone()
        _turn_busy = int((_tb["turn_busy"] if _tb and "turn_busy" in _tb.keys() else 0) or 0)
        _in_turn = int((_st["in_turn"] if _st and "in_turn" in _st.keys() else 0) or 0)
        if _turn_busy == 0 and _in_turn == 0:
            return {"ok": True, "agentId": agent_id, "noop": "already-cleared"}
        now = _now()
        await db.execute(
            """
            INSERT INTO agent_turn_state (agent_id, turn_busy, turn_run_id, turn_bridge_id, turn_runtime, turn_updated_at)
            VALUES (?, 0, '', '', '', ?)
            ON CONFLICT(agent_id) DO UPDATE SET
                turn_busy = 0,
                turn_run_id = '',
                turn_bridge_id = '',
                turn_runtime = '',
                turn_updated_at = excluded.turn_updated_at
            """,
            (agent_id, now),
        )
        await db.execute(
            "UPDATE agents SET last_seen = ? WHERE id = ?",
            (now, agent_id),
        )
        # status v2: feed the event-driven engine (clears in_turn). Flag-agnostic —
        # only the `new` read path reads agent_status_state, so it's a no-op for `old`.
        await _apply_status_event(db, agent_id, {"kind": "turn_end", "runId": ""})
        await _invalidate_agent_live_state(db, agent_id)
        await db.commit()
        # Push the to-ready transition immediately — this is the hop the operator most needs
        # ("send queued work after the agent goes ready"); waiting the ~60s poll looked stuck.
        settings = await _load_settings(db)
        await _broadcast_engine_status(await _get_ws(request), db, agent_id, settings=settings)
        return {"ok": True, "agentId": agent_id}
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/description")
async def update_agent_description(agent_id: str, req: AgentDescribeRequest, request: Request):
    """Update an agent's team-facing description without re-registering."""
    validate_name(agent_id, "agent ID")
    description = str(req.description or "")
    if len(description) > 2000:
        raise HTTPException(400, "description must be 2000 chars or fewer")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        await db.execute(
            "UPDATE agents SET description = ?, last_seen = ? WHERE id = ?",
            (description, _now(), agent_id),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_description_updated", {"agentId": agent_id, "description": description})
        return {"ok": True, "agentId": agent_id, "description": description}
    finally:
        await db.close()


@router.patch("/agents/{agent_id}/favorite")
async def update_agent_favorite(agent_id: str, req: AgentFavoriteUpdate, request: Request):
    """Dashboard favorites — pin/unpin an agent in the chat list.

    Operator-set per-deployment flag (not synced across remote
    dashboards). Dashboard renders favorited agents at the top of the
    list and shows a visual marker. Pure metadata — no behavior change.
    """
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT id FROM agents WHERE id = ?", (agent_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Agent '{agent_id}' not found")
        flag = 1 if bool(req.favorited) else 0
        await db.execute(
            "UPDATE agents SET favorited = ?, last_seen = ? WHERE id = ?",
            (flag, _now(), agent_id),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("agent_favorite_updated", {"agentId": agent_id, "favorited": bool(flag)})
        return {"ok": True, "agentId": agent_id, "favorited": bool(flag)}
    finally:
        await db.close()


@router.get("/agents/{agent_id}/listen")
async def listen_for_messages(agent_id: str, request: Request, timeout: int = Query(300, ge=1, le=600)):
    """Long-poll: blocks until agent has unread messages or timeout. Returns the messages."""
    validate_name(agent_id, "agent ID")

    # Set status to idle (waiting for work)
    db = await get_db()
    try:
        await db.execute("UPDATE agents SET status = 'idle', last_seen = ? WHERE id = ?", (_now(), agent_id))
        await db.commit()
    finally:
        await db.close()

    # Create/get wake-up event for this agent
    if agent_id not in _listen_events:
        _listen_events[agent_id] = asyncio.Event()
    event = _listen_events[agent_id]
    event.clear()

    # Poll for unread messages, waiting on the event
    deadline = time.time() + timeout
    while time.time() < deadline:
        db = await get_db()
        try:
            cursor = await db.execute(
                "SELECT COUNT(*) FROM messages m LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ? WHERE m.to_agent = ? AND r.message_id IS NULL",
                (agent_id, agent_id)
            )
            unread = (await cursor.fetchone())[0]
            if unread > 0:
                # Fetch and return the messages (mark as read)
                now = _now()
                mc = await db.execute(
                    "SELECT m.* FROM messages m LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = ? WHERE m.to_agent = ? AND r.message_id IS NULL ORDER BY m.timestamp DESC",
                    (agent_id, agent_id)
                )
                rows = await mc.fetchall()
                messages = []
                for row in rows:
                    msg = {
                        "id": row["id"], "from": row["from_agent"], "type": row["type"],
                        "source": row["source"], "channel": row["channel"],
                        "subject": row["subject"], "body": row["body"],
                        "priority": row["priority"], "timestamp": row["timestamp"],
                        "inReplyTo": row["in_reply_to"],
                        "dispatchRequested": bool(row["dispatch_requested"]) if "dispatch_requested" in row.keys() else False,
                    }
                    # Parent context for replies
                    if row["in_reply_to"]:
                        pc = await db.execute("SELECT from_agent, subject, body FROM messages WHERE id = ?", (row["in_reply_to"],))
                        parent = await pc.fetchone()
                        if parent:
                            msg["parentContext"] = {"from": parent["from_agent"], "subject": parent["subject"], "preview": (parent["body"] or "")[:100]}
                    messages.append(msg)
                    await db.execute("INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)", (row["id"], agent_id, now))

                # Set status to working
                await db.execute("UPDATE agents SET status = 'working', last_seen = ? WHERE id = ?", (now, agent_id))
                await db.commit()
                return {"total": len(messages), "messages": messages}
        finally:
            await db.close()

        # Wait for wake-up signal or check every 2 seconds
        try:
            await asyncio.wait_for(event.wait(), timeout=2.0)
            event.clear()
        except asyncio.TimeoutError:
            pass

    # Timeout — no messages arrived
    return {"total": 0, "messages": []}


def _wake_agent(agent_id: str):
    """Signal a listening agent that they have new messages."""
    ev = _listen_events.get(agent_id)
    if ev:
        ev.set()


# ─── Dispatch Runs ────────────────────────────────────────────────────────────

@router.post("/dispatch")
async def create_dispatch(req: DispatchRequest, request: Request):
    if not req.to and not req.toRole:
        raise HTTPException(400, "Need 'to' or 'toRole'")
    _reject_sender_truncated_body(req.body)
    if req.mode == "message_only":
        raise HTTPException(400, "Dispatch no longer supports mode='message_only'. Use comms_send for normal live messaging or comms_dispatch without message_only for tracked work.")

    db = await get_db()
    try:
        await _touch_agent(db, req.from_agent)
        resolved_in_reply_to, reply_parent_found = await _resolve_reply_parent_message_id(db, req.inReplyTo)
        warnings = []
        if req.inReplyTo and not reply_parent_found:
            warnings.append(
                f'inReplyTo "{req.inReplyTo}" did not match an existing message; dispatch was sent unthreaded.'
            )
        recipients = await _resolve_recipient_ids(db, to=req.to, to_role=req.toRole, from_agent=req.from_agent)

        if not recipients:
            return {"ok": False, "error": "No recipients found", "recipients": [], "runs": []}

        not_started = []
        launchable_recipients = []
        console_recipients = {}
        recipient_rows = {}
        settings = await _load_settings(db)
        for recipient_id in recipients:
            cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
            row = await cursor.fetchone()
            if row:
                row, _transition = await _auto_return_resident_to_managed_if_possible(db, row, settings=settings)
            if row:
                recipient_rows[recipient_id] = row
                # Plan 2 (2026-05-25) pi flip: reject new dispatches to a pi
                # agent that's currently mid-flip from resident -> managed.
                # _drain_and_flip_pi_resident_agents will migrate it once
                # any active runs drain (~5s). The operator should retry
                # after the flip completes. Without this gate, dispatches
                # queue against a session_mode the runtime no longer
                # supports.
                if _normalize_runtime(row["runtime"] or "") == "pi":
                    _rs = _json_loads_or(row["runtime_state"], {})
                    if _rs.get("pi_resident_pending_flip"):
                        raise HTTPException(
                            409,
                            f'Agent "{recipient_id}" is migrating from resident '
                            f"to managed (pi flip pending). Retry in a few "
                            f"seconds — the drain loop will flip the agent "
                            f"once any active runs complete."
                        )
            execution_mode = None
            reason = None if row else "agent is not registered"
            if row:
                runtime = _normalize_runtime(row["runtime"] or "generic")
                if req.requestedRuntime and _normalize_runtime(req.requestedRuntime) != runtime:
                    reason = f'requested runtime "{req.requestedRuntime}" does not match registered runtime "{runtime}"'
                elif runtime in _NATIVE_MANAGED_RUNTIMES:
                    # Plan 5 (2026-05-25): pass settings so
                    # _agent_execution_mode can detect wrapper-backed managed
                    # runtimes (managed_via_wrapper) and return
                    # execution_mode='channel'. Without settings the helper
                    # short-circuits to 'managed' (line 1065) and the
                    # wrapper-backed dispatch path never fires.
                    execution_mode, reason = _agent_execution_mode(row, req.requestedRuntime, settings=settings)
                    # Plan 5 follow-up (2026-05-26): the PTY-input
                    # (console_recipients) downgrade below MUST only fire
                    # for execution_mode='managed'. When the helper returns
                    # 'channel' for wrapper-backed codex/hermes, leave
                    # the run as channel-mode so the wrapper PTY's child
                    # bridge can pick it up. Falling through to
                    # console_recipients would route the message via raw PTY
                    # keystrokes — the scrambled-text failure mode the
                    # operator explicitly banned.
                    if (
                        not reason
                        and execution_mode == "channel"
                        and _managed_terminal_backing_enabled(settings)
                        and _managed_via_wrapper_for_runtime(settings, runtime)
                    ):
                        console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                        if not console_terminal:
                            console_terminal = await _ensure_managed_pty_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                            )
                        if not console_terminal:
                            reason = f"Managed {runtime} wrapper PTY is unavailable; recover or restart the environment-managed session."
                    if not reason and execution_mode == "managed":
                        if (
                            _managed_terminal_backing_enabled(settings)
                            and _insert_messages_via_console(settings)
                            and runtime not in {"pi", "opencode"}
                        ):
                            console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                            if not console_terminal:
                                console_terminal = await _ensure_managed_pty_for_dispatch(
                                    db,
                                    recipient_id,
                                    runtime=runtime,
                                    settings=settings,
                                    requested_by=req.from_agent,
                                )
                            if console_terminal:
                                console_recipients[recipient_id] = console_terminal
                                execution_mode = None
                            else:
                                reason = await _managed_environment_unavailable_reason(db, row)
                elif runtime in _CHANNEL_MANAGED_RUNTIMES:
                    # Plan 5 (2026-05-25): pass settings (parity with the
                    # NATIVE_MANAGED branch above). _agent_execution_mode
                    # uses settings to gate the wrapper-backed channel route.
                    execution_mode, reason = _agent_execution_mode(row, req.requestedRuntime, settings=settings)
                    if not reason and execution_mode == "channel":
                        reason = await _managed_environment_unavailable_reason(db, row)
                    if not reason and execution_mode == "channel" and _insert_messages_via_console(settings):
                        # PTY-input path — only the opt-in via-console
                        # delivery mode goes through here. Default-false
                        # routing leaves the run launchable and the post-
                        # create _apply_channel_routing_to_claude_runs
                        # flips execution_mode='channel' so claude-channel.js
                        # claims it.
                        console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                        if not console_terminal:
                            console_terminal = await _ensure_managed_pty_for_dispatch(
                                db,
                                recipient_id,
                                runtime=runtime,
                                settings=settings,
                                requested_by=req.from_agent,
                            )
                        if console_terminal:
                            console_recipients[recipient_id] = console_terminal
                            execution_mode = None
                        else:
                            reason = "Claude claude-aify backing PTY is unavailable; restart the environment bridge or recover the session."
                    elif reason:
                        execution_mode = None
                else:
                    console_terminal = await _active_terminal_for_agent(db, recipient_id, settings=settings)
                    if not console_terminal:
                        console_terminal = await _ensure_managed_pty_for_dispatch(
                            db,
                            recipient_id,
                            runtime=runtime,
                            settings=settings,
                            requested_by=req.from_agent,
                        )
                    if console_terminal:
                        console_recipients[recipient_id] = console_terminal
                    else:
                        # Plan 5 (2026-05-25): pass settings — see sibling
                        # branches above for rationale.
                        execution_mode, reason = _agent_execution_mode(row, req.requestedRuntime, settings=settings)
                        if not reason and execution_mode:
                            reason = await _managed_environment_unavailable_reason(db, row)
            if reason or not execution_mode:
                if recipient_id not in console_recipients:
                    not_started.append(_dispatch_fix_hint(recipient_id, row, reason or "active dispatch unavailable"))
            else:
                launchable_recipients.append((recipient_id, execution_mode))

        if req.mode == "require_start" and not_started:
            details = "; ".join(f"{item['targetAgentId']}: {item['reason']}" for item in not_started)
            return {
                "ok": False,
                "error": f"Active dispatch unavailable for: {details}",
                "recipients": recipients,
                "runs": [],
                "notStarted": not_started,
            }

        message_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        source_message_ids = {}
        ts = int(time.time() * 1000)
        for recipient_id in recipients:
            recipient_message_id = f"{message_id}-{recipient_id}" if len(recipients) > 1 else message_id
            source_message_ids[recipient_id] = recipient_message_id
            await db.execute(
                "INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested, in_reply_to, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    recipient_message_id,
                    req.from_agent, recipient_id, "direct", req.type, req.subject, req.body,
                    req.priority, 0 if recipient_id in console_recipients else 1, resolved_in_reply_to, ts
                )
            )
        if resolved_in_reply_to:
            await _link_reply_message_to_dispatch_run(
                db,
                from_agent=req.from_agent,
                resolved_in_reply_to=resolved_in_reply_to,
                reply_message_id=_primary_result_message_id(message_id, recipients),
                reply_type=req.type,
                reply_body=req.body,
            )

        runs = []
        if launchable_recipients:
            require_reply = _dispatch_requires_reply(req.requireReply, default=_message_type_expects_reply(req.type))
            runs = await _create_dispatch_runs(
                db,
                [recipient_id for recipient_id, _ in launchable_recipients],
                from_agent=req.from_agent,
                message_type=req.type,
                subject=req.subject,
                body=req.body,
                priority=req.priority,
                in_reply_to=resolved_in_reply_to,
                dispatch_mode=req.mode,
                execution_mode="managed",
                requested_runtime=req.requestedRuntime,
                message_id=message_id if len(recipients) == 1 else None,
                source_message_ids=source_message_ids,
                steer=req.steer,
                require_reply=require_reply,
            )
            runs = await _finalize_dispatch_runs(db, runs, launchable_recipients, not_started)
            await _apply_channel_routing_to_claude_runs(db, runs, settings)

        console_deliveries = []
        for recipient_id, terminal in console_recipients.items():
            terminal_id = str(terminal["terminal_id"] or "").strip()
            recipient_message_id = source_message_ids.get(recipient_id, message_id)
            terminal_runtime = _normalize_runtime(terminal["runtime"] or "")
            control_id = await _append_terminal_control(
                db,
                terminal_id=terminal_id,
                environment_id=terminal["environment_id"],
                bridge_id=terminal["bridge_id"] or "",
                action="input",
                requested_by=req.from_agent,
                body=_console_dispatch_input_body(
                    req,
                    recipient_id=recipient_id,
                    message_id=recipient_message_id,
                    bracketed_paste=True,
                ),
            )
            submit_control_id = ""
            await _append_terminal_event(
                db,
                terminal_id,
                "terminal_input_requested",
                json.dumps({
                    "requestedBy": req.from_agent,
                    "controlId": control_id,
                    "submitControlId": submit_control_id,
                    "source": "dispatch",
                    "messageId": recipient_message_id,
                }),
            )
            contract_run_id = await _record_terminal_delivery_contract(
                db,
                source_message_id=recipient_message_id,
                from_agent=req.from_agent,
                recipient_id=recipient_id,
                message_type=req.type,
                subject=req.subject,
                body=req.body,
                priority=req.priority,
                in_reply_to=resolved_in_reply_to,
                require_reply=_dispatch_requires_reply(req.requireReply, default=_message_type_expects_reply(req.type)),
                terminal_id=terminal_id,
                control_id=control_id,
                runtime=terminal["runtime"] or "",
            )
            console_deliveries.append({
                "targetAgentId": recipient_id,
                "terminalId": terminal_id,
                "controlId": control_id,
                "contractRunId": contract_run_id,
                "status": "sent_to_console",
            })

        recipient_info = {}
        for recipient_id in recipients:
            info = await _get_recipient_info(db, recipient_id)
            if info:
                recipient_info[recipient_id] = {
                    "status": info["status"],
                    "unread": info["unread"],
                    "runtime": info["runtime"],
                    "machineId": info["machineId"],
                }

        await db.commit()
        # Wake any long-polling claim waiters now that work is committed and visible.
        # A new run was queued and/or a steer control / console delivery appended;
        # over-notifying is harmless (a woken waiter that finds nothing re-sleeps).
        longpoll.notify("dispatch")
        longpoll.notify("control")
        if console_deliveries:
            longpoll.notify("terminal-control")
        ws = await _get_ws(request)
        if ws:
            for recipient_id in recipients:
                await ws.notify_agent(recipient_id, "dispatch_request", {"from": req.from_agent, "subject": req.subject})
            for run in runs:
                if run.get("steered"):
                    continue
                await ws.broadcast("dispatch_queued", {"runId": run["runId"], "targetAgentId": run["targetAgentId"]})
            for delivery in console_deliveries:
                await ws.broadcast("terminal_control_requested", {"terminalId": delivery["terminalId"], "action": "input"})
        for recipient_id in recipients:
            _wake_agent(recipient_id)

        return {
            "ok": True,
            "messageId": message_id,
            "recipients": recipients,
            "recipientStatus": recipient_info,
            "runs": runs,
            "notStarted": not_started,
            "consoleDeliveries": console_deliveries,
            "warnings": warnings,
        }
    finally:
        await db.close()


@router.post("/dispatch/claim")
async def claim_dispatch(req: DispatchClaimRequest, request: Request):
    # Long-poll wrapper (2026-06-30): hold the request open until work is claimable
    # or the client-requested wait elapses, instead of the bridge re-polling every 3s.
    # `_claim_dispatch_once` is the unchanged, self-contained atomic claim — calling it
    # repeatedly here is identical to the bridge calling it repeatedly over HTTP, so
    # claim/supersession/grace semantics are untouched. waitMs defaults to 0 → legacy
    # single-attempt behaviour (old bridges keep working unchanged). The per-iteration
    # fallback (3s = the legacy poll interval) bounds latency even if a notify() is missed.
    # See service/longpoll.py + DECISIONS.md "claim endpoints are long-poll".
    def _is_empty(result: dict) -> bool:
        # Keep waiting ONLY for a pure "nothing to do" result. Any actionable signal
        # (a claimed run, or a stopped/release/blockedBy directive) returns immediately.
        return (
            result.get("run") is None
            and not result.get("stopped")
            and not result.get("release")
            and not result.get("blockedBy")
        )

    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_dispatch_once(req, request),
        _is_empty,
        scope="dispatch",
        fallback_s=3.0,
        is_disconnected=request.is_disconnected,
        lock_result={"ok": True, "run": None},
    )


async def _claim_dispatch_once(req: DispatchClaimRequest, request: Request):
    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        await db.execute("BEGIN IMMEDIATE")
        # Plan 5 (2026-05-25): settings is needed below for the
        # _agent_execution_mode call (so the wrapper-backed channel route
        # at line 1047 fires symmetrically with the dispatch-create path).
        claim_settings = await _load_settings(db)
        cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (req.agentId,))
        agent = await cursor.fetchone()
        if not agent:
            tombstone = await _agent_tombstone(db, req.agentId)
            if tombstone:
                await db.rollback()
                raise HTTPException(410, f"Agent '{req.agentId}' was intentionally removed")
            await db.rollback()
            raise HTTPException(404, f"Agent '{req.agentId}' not found")

        if req.machineId and agent["machine_id"] and not _machine_ids_same_host(agent["machine_id"], req.machineId):
            await db.rollback()
            return {"ok": True, "run": None}

        # Phase H1 (status v2): an explicitly DISABLED agent (status "stopped")
        # must terminate its worker + polling bridge, not poll forever. Surface a
        # terminal `stopped` signal (reversible — unlike 410 removed, this does NOT
        # clear the agent's session binding) so the channel-sidecar / delivery loop
        # self-exits and the orphan terminal reaps itself.
        if str(agent["status"] or "").strip().lower() == "stopped":
            await db.commit()
            return {"ok": True, "run": None, "stopped": True}

        agent_runtime = _normalize_runtime(agent["runtime"] or "generic")

        # Mode FSM release signal (Task 4.1, 2026-05-30). A DISPLACED managed
        # sidecar (claude-channel.js / hermes-channel.js, bridgeKind="channel-sidecar")
        # must STOP driving once the operator switches the agent to resident.
        # We surface `release: true` in the claim response so the sidecar exits
        # its poll loop / goes idle. This is the one-driver invariant in action:
        # the managed driver releases so the resident TUI can take the session.
        #
        # driver_state guard (operator-reported 2026-05-31, project-s-manager): the
        # original condition was the blunt `session_mode != managed`, which ALSO
        # fired for a NATIVELY-resident agent whose channel sidecar is its SOLE
        # delivery path — so every resident claude/hermes agent's sidecar was told
        # to release and queued runs never got claimed (delivery silently stalled).
        # A live resident driver has driver_state='driving' (set on resident
        # register/claim); a managed→resident switch sets driver_state='idle'
        # (the displaced managed driver, awaiting a resident takeover). Release
        # ONLY when not actively driven, so the resident delivery sidecar keeps
        # claiming for a live resident session.
        if (
            str(req.bridgeKind or "").strip().lower() == "channel-sidecar"
            and _normalize_session_mode(agent["session_mode"] or "resident") != "managed"
            and str((agent["driver_state"] if "driver_state" in agent.keys() else "") or "").strip().lower() != "driving"
        ):
            # Live resident bridge ⇒ this is the resident's OWN delivery sidecar, not a
            # displaced managed driver — adopt driving and keep claiming instead of
            # releasing (see _adopt_live_resident_driver; the project-s-manager strand).
            if not await _adopt_live_resident_driver(db, agent["id"]):
                await db.commit()
                return {"ok": True, "run": None, "release": True, "sessionMode": _normalize_session_mode(agent["session_mode"] or "resident")}

        # Self-heal a superseded channel-sidecar (operator-reported 2026-05-31,
        # sc-claude). A managed agent's channel sidecar and the visible TUI's
        # managed-wrapper-child bridge legitimately COEXIST (complementary pair).
        # During managed-PTY churn the sidecar's row briefly goes stale and a
        # wrapper-child registration superseded it (the 5-min-stale clause
        # overrode the complementary-pair carve-out in _record_bridge_registration).
        # Once superseded, _bridge_claim_block_reason permanently BLOCKED the
        # still-live sidecar — and the block fires BEFORE the heartbeat upsert,
        # so it could never recover; queued channel runs were never delivered.
        # A live channel-sidecar poll is proof of life: un-supersede its OWN row
        # so it resumes claiming. The mode-FSM release above (driver_state-gated)
        # is the ONLY legitimate "stop driving" signal for a channel sidecar.
        # KEPT (Task A' #154, 2026-06-01): the 30s liveness beat does NOT revive a
        # superseded bridge (it short-circuits on superseded rows — see
        # test_liveness_beat_does_not_revive_superseded_bridge), so only this
        # claim-path self-heal can un-supersede a still-live sidecar. Removal
        # probe broke test_superseded_channel_sidecar_self_heals_on_claim.
        if str(req.bridgeKind or "").strip().lower() == "channel-sidecar" and req.bridgeId:
            await db.execute(
                """
                UPDATE bridge_instances
                SET superseded_by = '', superseded_at = NULL, last_seen = ?
                WHERE id = ? AND agent_id = ? AND COALESCE(superseded_by, '') != ''
                """,
                (_now(), req.bridgeId, req.agentId),
            )

        # Reject claims from stale stdio bridges. The bridge_instances row
        # catches normal supersession, while runtimeState.bridgeInstanceId
        # catches the more dangerous case where an old process keeps polling
        # after its bridge row has disappeared or been compacted away.
        blocked_by = await _bridge_claim_block_reason(
            db,
            bridge_id=req.bridgeId or "",
            agent_id=req.agentId,
            agent_row=agent,
            execution_modes=req.executionModes or [],
            bridge_kind_hint=req.bridgeKind or "",
        )
        if blocked_by:
            await db.commit()
            return {
                "ok": True,
                "run": None,
                "blockedBy": blocked_by,
            }

        # Update bridge liveness — the claim poll itself is the heartbeat.
        if req.bridgeId:
            is_channel_sidecar_claim = (
                str(req.bridgeKind or "").strip().lower() == "channel-sidecar"
            )
            if is_channel_sidecar_claim:
                # Task 1.6b: a standalone channel sidecar (hermes-channel.js /
                # claude-channel.js) has no bridge row until it claims a run, so
                # a plain UPDATE would no-op for an idle poller and status would
                # flap to `available`. Upsert its channel-sidecar liveness row so
                # the continuous idle poll keeps last_seen fresh and
                # `_has_live_channel_sidecar` stays true. Claude is unaffected
                # (its liveness is the wrapper PTY terminal_session) but this is
                # harmless if claude-channel.js also declares the flag.
                await _record_channel_sidecar_heartbeat(
                    db,
                    bridge_id=req.bridgeId,
                    agent_id=req.agentId,
                    machine_id=req.machineId or "",
                    runtime=agent_runtime,
                    session_mode=agent["session_mode"] or "managed",
                    now=_now(),
                )
            else:
                await db.execute(
                    "UPDATE bridge_instances SET last_seen = ? WHERE id = ? AND agent_id = ?",
                    (_now(), req.bridgeId, req.agentId),
                )

        # Stale-run cleanup.
        #
        # The bridge-side gate (ACTIVE_RUNS in server.js) prevents a live
        # bridge from calling /dispatch/claim while it has work in flight.
        # That only proves the *polling* bridge is idle. Wrapper-backed
        # managed agents have two bridge identities in play: the environment
        # bridge keeps polling, while the wrapper-child bridge owns the
        # active turn. Treat a different owner as stale only after the owner
        # bridge itself stops heartbeating or is superseded.
        active_state = await _get_dispatch_state_for_agent(db, req.agentId)
        active_run = active_state.get("activeRun")
        if active_run:
            owner = (active_run.get("claimBridgeId") or "").strip()
            if owner and owner == req.bridgeId:
                await db.commit()
                return {"ok": True, "run": None, "blockedBy": active_run}
            if owner:
                owner_cursor = await db.execute(
                    """
                    SELECT last_seen, superseded_by, bridge_kind
                    FROM bridge_instances
                    WHERE id = ? AND agent_id = ?
                    """,
                    (owner, req.agentId),
                )
                owner_bridge = await owner_cursor.fetchone()
                owner_superseded_by = str((owner_bridge["superseded_by"] if owner_bridge else "") or "").strip()
                owner_last_seen = _iso_to_epoch(str((owner_bridge["last_seen"] if owner_bridge else "") or ""))
                owner_heartbeat_age = time.time() - owner_last_seen if owner_last_seen else None
                if (
                    owner_bridge
                    and not owner_superseded_by
                    and owner_heartbeat_age is not None
                    and owner_heartbeat_age < ACTIVE_RUN_BRIDGE_STALE_SECONDS
                ):
                    await db.commit()
                    return {
                        "ok": True,
                        "run": None,
                        "blockedBy": {
                            **active_run,
                            "reason": "active_run_owner_bridge_still_heartbeating",
                            "ownerBridgeId": owner,
                            "ownerBridgeKind": str(owner_bridge["bridge_kind"] or ""),
                            "currentBridgeId": req.bridgeId or "",
                            "retryAfterSeconds": max(1, int(ACTIVE_RUN_BRIDGE_STALE_SECONDS - owner_heartbeat_age)),
                            "hint": "The active run owner bridge is still heartbeating; waiting avoids killing a live wrapper-managed turn.",
                        },
                    }
            active_since = _iso_to_epoch(active_run.get("startedAt") or active_run.get("requestedAt"))
            if owner:
                stale_seconds = ACTIVE_RUN_BRIDGE_STALE_SECONDS
                wait_hint = "A previous bridge claimed this run recently. Waiting avoids killing a run that may still complete."
            else:
                stale_seconds = max(300, int(claim_settings.get("active_run_stale_minutes", 30) or 30) * 60)
                wait_hint = "An unowned terminal turn is still within its stale timeout. Waiting avoids interrupting a visible PTY turn."
            active_age = time.time() - active_since if active_since else stale_seconds + 1
            if active_age < stale_seconds:
                await db.commit()
                return {
                    "ok": True,
                    "run": None,
                    "blockedBy": {
                        **active_run,
                        "reason": "active_run_owned_by_previous_bridge",
                        "ownerBridgeId": owner or "",
                        "currentBridgeId": req.bridgeId or "",
                        "retryAfterSeconds": max(1, int(stale_seconds - active_age)),
                        "hint": wait_hint,
                    },
                }
            finished_at = _now()
            owner_label = owner or "unowned"
            await db.execute(
                "UPDATE dispatch_runs SET status = 'failed', summary = ?, finished_at = ? WHERE id = ?",
                (
                    f'Auto-healed: bridge "{owner_label}" replaced by "{req.bridgeId}"',
                    finished_at,
                    active_run["runId"],
                ),
            )
            await _append_dispatch_event(db, active_run["runId"], "auto_heal", f"Stale run cleanup: {owner_label} -> {req.bridgeId}")
            await _fail_pending_controls_for_run(db, active_run["runId"], handled_at=finished_at, response_text=f'Stale run cleaned by live bridge "{req.bridgeId}".')
        owner_cursor = await db.execute(
            """
            SELECT id, environment_id, owner_mode, terminal_id, terminal_status
            FROM agent_sessions
            WHERE agent_id = ?
              AND status IN ('starting','running','recovering','restarting')
            ORDER BY last_seen DESC
            LIMIT 1
            """,
            (req.agentId,),
        )
        owner_session = await owner_cursor.fetchone()
        supported_modes = {str(mode or "").strip().lower() for mode in (req.executionModes or []) if str(mode or "").strip()}
        # See _CHANNEL_CLAIM_RUNTIMES and _bridge_claim_block_reason: managed
        # wrapper-backed Codex/Hermes channel runs are claimable only by the
        # wrapper PTY child bridge, not the main environment bridge.
        channel_claim = agent_runtime in _CHANNEL_CLAIM_RUNTIMES and "channel" in supported_modes
        if owner_session and str(owner_session["owner_mode"] or "").strip().lower() == "console" and not channel_claim:
            blocked_by_console = await _release_stale_console_owner_for_claim(db, owner_session, req)
            if blocked_by_console:
                await db.commit()
                return {
                    "ok": True,
                    "run": None,
                    "blockedBy": blocked_by_console,
                }
        # Turn-busy claim gate: if the raw harness state says the agent is mid-turn
        # (turn_busy=1),
        # don't return queued runs. Operator-asked 2026-05-22:
        # "queue should wait until agent stops working" — without this
        # gate, the SENDER's queueIfBusy=true correctly held the run
        # in 'queued' state, but the bridge's next claim cycle picked
        # it up and delivered immediately because the claim endpoint
        # didn't respect turn_busy. The turn-end event is the authoritative clear;
        # once that fires, next claim
        # picks up the queued run as designed.
        #
        # CHANNEL/RESIDENT STEER CARVE-OUT (2026-06-02, send-deadlock fix):
        # a channel/resident-mode run to a STEER-capable target (a managed or
        # channelEnabled Claude/Hermes — `steer` in _row_capabilities, the
        # same signal used by the send-time steer path) is INJECTED into the
        # agent's native mid-turn input path; these harnesses accept multiple injects
        # in order. Deferring an ordinary send behind turn_busy was the deadlock, so when the
        # target can steer AND a claimable channel/resident run is queued, do NOT
        # defer — fall through and let it claim + inject immediately. The gate is
        # PRESERVED for every other case (non-steer-capable runtimes, managed
        # headless runs) so a genuinely-uninjectable target still waits for the
        # turn to end.
        hold_explicit_queue = False
        try:
            # Explicit queue means exactly "after this turn": key on the RAW harness signal,
            # never on derived status (that reinterpretation is what let queued sends land
            # mid-turn, #236). The ONE bound is the anti-strand ceiling — see
            # _turn_busy_holds_delivery: an abandoned turn_busy=1 that the dead-bridge sweeper
            # cannot reach (hook-owned turns, live bridge) would otherwise hold queued work
            # FOREVER, and for a target without `steer` the early return below makes that agent
            # permanently deaf while status already reports it idle.
            if await _turn_busy_holds_delivery(db, req.agentId):
                hold_explicit_queue = True
                if not await _has_claimable_steerable_run(
                    db,
                    agent_row=agent,
                    supported_modes=supported_modes,
                    agent_runtime=agent_runtime,
                ):
                    await db.commit()
                    return {"ok": True, "run": None}
        except Exception:
            # If turn state is unreadable, fall through and let the normal claim
            # flow proceed — better to deliver than block.
            pass

        run_cursor = await db.execute(
            """
            SELECT * FROM dispatch_runs
            WHERE target_agent = ? AND status = 'queued'
              AND COALESCE(result_message_id, '') = ''
            ORDER BY requested_at ASC
            LIMIT 25
            """,
            # Exclude runs already answered from the inbox before being claimed
            # (bughunt 2026-07-03): a require_reply run answered while still 'queued'
            # kept status='queued' (the answered-run reconcile only scans 'delivered'),
            # so the claimer re-woke the target to redo already-answered work.
            (req.agentId,)
        )
        runs = await run_cursor.fetchall()
        selected_run = None
        for run in runs:
            if hold_explicit_queue and (
                bool(run["queue_if_busy"]) or not bool(run["steer_if_busy"])
            ):
                continue
            run_execution_mode = (run["execution_mode"] or "managed").strip().lower()
            if supported_modes and run_execution_mode not in supported_modes:
                continue
            if run["dispatch_mode"] == "message_only":
                await db.execute(
                    "UPDATE dispatch_runs SET status = 'cancelled', finished_at = ? WHERE id = ?",
                    (_now(), run["id"])
                )
                await _append_dispatch_event(db, run["id"], "skipped", "Dispatch mode is message_only")
                continue
            requested_runtime = run["requested_runtime"] or ""
            if requested_runtime and _normalize_runtime(requested_runtime) != agent_runtime:
                continue

            # Plan 5 (2026-05-25): pass settings so the wrapper-backed
            # channel route (line 1047) matches what _agent_execution_mode
            # returned when the run was created. Without settings here, the
            # helper short-circuits to 'managed', then line 11258 below sees
            # run.execution_mode='channel' != 'managed' and cancels the run.
            execution_mode, reason = _agent_execution_mode(agent, requested_runtime or None, settings=claim_settings)
            if reason or not execution_mode:
                final_status = "failed" if run["dispatch_mode"] == "require_start" else "cancelled"
                await db.execute(
                    "UPDATE dispatch_runs SET status = ?, error_text = ?, finished_at = ? WHERE id = ?",
                    (final_status, reason or "active dispatch unavailable", _now(), run["id"])
                )
                await _append_dispatch_event(db, run["id"], "skipped", reason or "active dispatch unavailable")
                continue
            if (run["execution_mode"] or execution_mode) != execution_mode:
                final_status = "failed" if run["dispatch_mode"] == "require_start" else "cancelled"
                reason = (
                    f'Run execution mode "{run["execution_mode"] or "unknown"}" does not match the '
                    f'current capabilities of agent "{req.agentId}" ({execution_mode}).'
                )
                await db.execute(
                    "UPDATE dispatch_runs SET status = ?, error_text = ?, finished_at = ? WHERE id = ?",
                    (final_status, reason, _now(), run["id"])
                )
                await _append_dispatch_event(db, run["id"], "skipped", reason)
                continue

            selected_run = run
            break

        if not selected_run:
            await db.commit()
            return {"ok": True, "run": None}

        claimed_at = _now()
        await db.execute(
            "UPDATE dispatch_runs SET status = 'claimed', claimed_at = ?, claim_machine_id = ?, claim_bridge_id = ?, runtime = ? WHERE id = ?",
            (claimed_at, req.machineId or "", req.bridgeId or "", agent_runtime, selected_run["id"])
        )
        # One-driver FSM (Task 4.1): a managed sidecar that successfully claims a
        # run for a managed agent is the live driver -> mark driving so a
        # cross-mode resident attach is rejected by the collision guard.
        if (
            str(req.bridgeKind or "").strip().lower() == "channel-sidecar"
            and _normalize_session_mode(agent["session_mode"] or "resident") == "managed"
        ):
            await db.execute(
                "UPDATE agents SET driver_state = 'driving' WHERE id = ?",
                (req.agentId,),
            )
        await _invalidate_agent_live_state(db, req.agentId)
        await _touch_current_agent_session(
            db,
            req.agentId,
            _json_loads_or(agent["runtime_state"], {}),
            claimed_at,
        )
        marked_read = await _mark_dispatch_source_messages_read(db, selected_run, req.agentId, claimed_at)
        await _append_dispatch_event(db, selected_run["id"], "claimed", f"machine={req.machineId or ''}")
        if marked_read > 1:
            await _append_dispatch_event(db, selected_run["id"], "read_receipts", f"Marked {marked_read} dispatched source messages read")
        await db.commit()

        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("dispatch_claimed", {"runId": selected_run["id"], "targetAgentId": req.agentId})

        return {
            "ok": True,
            "run": {
                "id": selected_run["id"],
                "messageId": selected_run["message_id"],
                "from": selected_run["from_agent"],
                "targetAgentId": selected_run["target_agent"],
                "type": selected_run["message_type"],
                "subject": selected_run["subject"],
                "body": selected_run["body"],
                "priority": selected_run["priority"],
                "inReplyTo": selected_run["in_reply_to"],
                "status": "claimed",
                "mode": selected_run["dispatch_mode"],
                "executionMode": selected_run["execution_mode"] or "managed",
                "queueIfBusy": bool(selected_run["queue_if_busy"]),
                "steerIfBusy": bool(selected_run["steer_if_busy"]),
                "runtime": agent_runtime,
                "requireReply": _row_require_reply(selected_run),
                "conversationContext": await _dispatch_conversation_context(db, selected_run),
                "claimBridgeId": req.bridgeId or "",
                "requestedRuntime": selected_run["requested_runtime"] or None,
                "claimedAt": claimed_at,
            }
        }
    finally:
        await db.close()


@router.get("/dispatch/runs")
async def list_dispatch_runs(
    request: Request,
    agentId: Optional[str] = None,
    fromAgent: Optional[str] = None,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
):
    db = await get_db()
    try:
        # Read-path-write fix (2026-06-29): _repair_unusable_active_runs scanned the runs table on
        # every poll of this endpoint and is already run by the 60s reconcile loop — removed here so
        # this stays a pure read (no write-txn contention on the single writer).
        # Plan 6 follow-up (2026-05-26): Section C's mode-switch audit
        # inserts synthetic `dispatch_runs` rows with dispatch_mode='audit'
        # to satisfy the dispatch_events.run_id FK constraint. Those rows
        # are never claimed/queued/started — they exist only as audit
        # anchors. Hide them from the listing endpoint so the dashboard's
        # dispatch history view doesn't fill with mode_switch_* entries.
        # Audit anchors are still queryable individually via the
        # per-id endpoint and via dispatch_events.
        query = "SELECT * FROM dispatch_runs WHERE (dispatch_mode IS NULL OR dispatch_mode != 'audit')"
        params = []
        if agentId:
            query += " AND target_agent = ?"
            params.append(agentId)
        if fromAgent:
            query += " AND from_agent = ?"
            params.append(fromAgent)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY requested_at DESC LIMIT ?"
        params.append(limit)
        cursor = await db.execute(query, params)
        rows = await cursor.fetchall()
        # Perf (audit 2026-06-28): batch the per-run source-controls lookup into ONE query keyed
        # by all run_ids on the page, instead of a sub-query per row (was ~80 queries/poll on the
        # dashboard's 15s cycle → 1). Read-only; output is identical (same fields, ASC order, the
        # per-run 50 cap is applied in Python below).
        run_ids = [row["id"] for row in rows]
        controls_by_run: dict[str, list[dict[str, Any]]] = {}
        if run_ids:
            placeholders = ",".join("?" * len(run_ids))
            controls_cursor = await db.execute(
                f"""
                SELECT run_id, id, action, status, source_message_id, response_text
                FROM dispatch_controls
                WHERE run_id IN ({placeholders}) AND source_message_id != ''
                ORDER BY requested_at ASC
                """,
                run_ids,
            )
            for control in await controls_cursor.fetchall():
                controls_by_run.setdefault(control["run_id"], []).append({
                    "id": control["id"],
                    "action": control["action"],
                    "status": control["status"],
                    "sourceMessageId": control["source_message_id"],
                    "response": control["response_text"] or "",
                })
        runs = []
        for row in rows:
            blocked_by = None
            if row["status"] == "queued":
                blocked_by = await _get_blocking_active_run(db, row["target_agent"], row["id"])
            payload = _serialize_dispatch_run_row(row, blocked_by=blocked_by)
            source_controls = controls_by_run.get(row["id"], [])[:50]
            if source_controls:
                payload["sourceControls"] = source_controls
            runs.append(payload)
        return {"runs": runs}
    finally:
        await db.close()


@router.get("/dispatch/runs/{run_id}/events")
async def list_dispatch_run_events(
    run_id: str,
    limit: int = Query(50, ge=1),
    before: Optional[int] = Query(None, ge=1),
    order: str = Query("desc", pattern="^(asc|desc)$"),
):
    db = await get_db()
    try:
        run_cursor = await db.execute("SELECT 1 FROM dispatch_runs WHERE id = ?", (run_id,))
        if not await run_cursor.fetchone():
            raise HTTPException(404, f"Run '{run_id}' not found")

        bounded_limit = min(limit, 50)
        params: list[Any] = [run_id]
        cursor_clause = ""
        direction = "DESC" if order == "desc" else "ASC"
        if before is not None:
            cursor_clause = "AND id < ?" if order == "desc" else "AND id > ?"
            params.append(before)
        params.append(bounded_limit + 1)
        events_cursor = await db.execute(
            f"""
            SELECT id, event_type, body, created_at
            FROM dispatch_events
            WHERE run_id = ? {cursor_clause}
            ORDER BY id {direction}
            LIMIT ?
            """,
            tuple(params),
        )
        rows = await events_cursor.fetchall()
        page = rows[:bounded_limit]
        return {
            "ok": True,
            "runId": run_id,
            "events": [
                {
                    "id": str(event["id"]),
                    "type": event["event_type"],
                    "eventType": event["event_type"],
                    "body": event["body"] or "",
                    "createdAt": event["created_at"],
                }
                for event in page
            ],
            "hasMore": len(rows) > bounded_limit,
            "nextBefore": str(page[-1]["id"]) if len(rows) > bounded_limit and page else "",
            "order": order,
            "limit": bounded_limit,
        }
    finally:
        await db.close()


@router.get("/dispatch/runs/{run_id}")
async def get_dispatch_run(run_id: str, request: Request):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM dispatch_runs WHERE id = ?", (run_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Run '{run_id}' not found")
        ec = await db.execute(
            "SELECT event_type, body, created_at FROM dispatch_events WHERE run_id = ? ORDER BY id ASC LIMIT 200",
            (run_id,)
        )
        events = [
            {"type": event["event_type"], "body": event["body"], "createdAt": event["created_at"]}
            for event in await ec.fetchall()
        ]
        cc = await db.execute(
            """
            SELECT id, from_agent, action, body, status, response_text, source_message_id, requested_at, claimed_at, handled_at
            FROM dispatch_controls WHERE run_id = ? ORDER BY requested_at ASC LIMIT 200
            """,
            (run_id,)
        )
        controls = [
            {
                "id": control["id"],
                "from": control["from_agent"],
                "action": control["action"],
                "body": control["body"],
                "status": control["status"],
                "response": control["response_text"],
                "sourceMessageId": control["source_message_id"],
                "requestedAt": control["requested_at"],
                "claimedAt": control["claimed_at"],
                "handledAt": control["handled_at"],
            }
            for control in await cc.fetchall()
        ]
        blocked_by = None
        if row["status"] == "queued":
            blocked_by = await _get_blocking_active_run(db, row["target_agent"], row["id"])
        return {
            "run": _serialize_dispatch_run_row(
                row,
                blocked_by=blocked_by,
                include_body=True,
                include_events=events,
                include_controls=controls,
            )
        }
    finally:
        await db.close()












async def _agent_has_live_claimer(db, agent_row, *, settings: Optional[dict[str, Any]] = None) -> bool:
    """WS3 (2026-06-02): True when SOME process can claim + deliver a dispatch to
    this agent right now — the runtime-agnostic "live claimer" deliverability
    predicate used by the queued-run backstop (Task 3.2). (Task 3.3 deaf-target
    fail-fast was BLOCKED — see report — because a healthy wrapper-backed managed
    agent legitimately has a live console but no yet-registered claimer before its
    first /dispatch/claim poll, so this predicate cannot distinguish a deaf target
    from a not-yet-polled-healthy one at SEND time. The backstop reaper applies it
    only AFTER a long age window, where that ambiguity has resolved.)

    A live claimer is one of:
      - managed sidecar-delivery runtimes (claude-code / hermes): a fresh,
        non-superseded channel-sidecar bridge heartbeat (the claude-channel.js /
        hermes delivery loop that actually claims) — the SAME signal as the
        Task 3.1 status gate.
      - resident: a fresh resident bridge (its MCP bridge or its channel sidecar).
      - native managed (codex / pi / opencode): any fresh, non-superseded
        bridge_instances row for the agent (the managed env bridge / RPC worker
        that claims via /dispatch/claim).

    NOTE deliberately distinct from "available for cold lazy-autostart": a managed
    agent that is registered but has NO worker yet has no claimer here, but the
    send path still queues to it so the bridge can spawn-on-claim. This predicate
    only proves a claimer is ALIVE RIGHT NOW — callers decide whether absence is
    a fail-fast (up-but-deaf) or a benign cold start.
    """
    if agent_row is None:
        return False
    settings = settings or await _load_settings(db)
    runtime = _normalize_runtime(agent_row["runtime"] or "")
    session_mode = _normalize_session_mode(agent_row["session_mode"] or "resident")
    if session_mode == "resident":
        return await _resident_bridge_is_fresh(
            db, agent_row, lease_seconds=int(settings.get("resident_lease_seconds", 150) or 150)
        )
    # Managed sidecar-delivery runtimes: the channel-sidecar / delivery loop IS
    # the claimer. WS5 Task 5.1 (2026-06-02): PREFER the explicit claimer lease.
    # A lease is the positive "the loop is a live claimer right now" signal the
    # delivery loop POSTs on ready and clears on teardown — it resolves the
    # lazy-claim ambiguity that BLOCKED the Task 3.3/5.1b deaf-target fail-fast.
    # Precedence:
    #   1. A lease has been recorded ⇒ the lease is AUTHORITATIVE:
    #        acquired+fresh ⇒ deliverable; released/stale ⇒ NOT deliverable
    #        (immediately — no waiting for the 180s sidecar staleness window).
    #   2. No lease has EVER been recorded ⇒ fall back to the channel-sidecar
    #        heartbeat (pre-existing/older loops + the lazy-claim contract: a
    #        not-yet-polled healthy claimer must NOT be treated as deaf).
    if runtime in _CHANNEL_SIDECAR_DELIVERY_RUNTIMES:
        if await _has_recorded_claimer_lease(db, agent_row["id"]):
            return await _has_live_claimer_lease(db, agent_row["id"])
        return await _has_live_channel_sidecar(db, agent_row["id"])
    # Native managed (codex / pi / opencode): a fresh, non-superseded bridge row
    # for the agent is the claiming worker. Channel sidecar also counts (defensive).
    if await _has_live_channel_sidecar(db, agent_row["id"]):
        return True
    try:
        stale_param = f"-{ACTIVE_RUN_BRIDGE_STALE_SECONDS} seconds"
        cursor = await db.execute(
            """
            SELECT 1 FROM bridge_instances
            WHERE agent_id = ?
              AND COALESCE(superseded_by, '') = ''
              AND datetime(last_seen) > datetime('now', ?)
            LIMIT 1
            """,
            (agent_row["id"], stale_param),
        )
        return await cursor.fetchone() is not None
    except Exception:
        return False


async def _mirror_undeliverable_queued_run_to_sender(db, row, *, reason: str) -> Optional[str]:
    """Write a reply/handoff message from the target back to the original sender
    so an undeliverable queued run (Task 3.2) surfaces instead of vanishing.

    Mirrors the shape of `_mirror_missing_dispatch_handoff` but works for a
    QUEUED run that never reached the agent (no result handoff path applies).
    Skips dashboard senders (the dashboard reads the failed run directly).
    """
    from_agent = str((row["target_agent"] if row else "") or "").strip()
    to_agent = str((row["from_agent"] if row else "") or "").strip()
    if not to_agent or to_agent == "dashboard" or not from_agent:
        return None
    subject = str((row["subject"] if row else "") or (row["id"] if row else "") or "dispatch").strip()
    ts = int(time.time() * 1000)
    message_id = f"{ts}-{uuid.uuid4().hex[:8]}"
    body = (
        "Your queued message was never delivered: the target has no live worker "
        f"(no live claimer) and the run was failed by the queued-run backstop.\n\n{reason}"
    )
    await db.execute(
        """
        INSERT INTO messages (
            id, from_agent, to_agent, source, type, subject, body, priority,
            dispatch_requested, in_reply_to, timestamp
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            message_id,
            from_agent,
            to_agent,
            "direct",
            "error",
            f"[NOT DELIVERED] {subject}",
            body,
            str((row["priority"] if row else "") or "normal"),
            0,
            str((row["message_id"] if row and "message_id" in row.keys() else "") or "") or None,
            ts,
        ),
    )
    return message_id


















@router.post("/dispatch/handoffs/repair")
async def repair_dispatch_handoffs(request: Request, limit: int = Query(100, ge=1, le=500)):
    db = await get_db()
    try:
        closed_delivered = await _close_reconcilable_delivered_runs(db, limit=limit)
        cursor = await db.execute(
            """
            SELECT *
            FROM dispatch_runs
            WHERE require_reply = 1
              AND status IN ('completed', 'failed', 'cancelled')
              AND COALESCE(result_message_id, '') = ''
            ORDER BY requested_at ASC
            LIMIT ?
            """,
            (max(1, limit - len(closed_delivered)),),
        )
        rows = await cursor.fetchall()
        mirrored = []
        dashboard_reports = []
        skipped_delivery_only = 0
        skipped = 0
        for row in rows:
            if _is_delivery_only_claude_run(row):
                skipped_delivery_only += 1
                continue
            message_id = await _mirror_missing_dispatch_handoff(db, row)
            if message_id:
                mirrored.append({"runId": row["id"], "messageId": message_id})
            else:
                skipped += 1

        report_cursor = await db.execute(
            """
            SELECT *
            FROM dispatch_runs
            WHERE require_reply = 0
              AND status = 'completed'
              AND COALESCE(summary, '') != ''
            ORDER BY requested_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        report_rows = await report_cursor.fetchall()
        for row in report_rows:
            message_id = await _maybe_report_async_manager_result_to_dashboard(db, row)
            if message_id:
                dashboard_reports.append({"runId": row["id"], "messageId": message_id})

        await db.commit()
        ws = await _get_ws(request)
        if ws and (mirrored or dashboard_reports or closed_delivered):
            await ws.broadcast(
                "dispatch_handoffs_repaired",
                {"mirrored": len(mirrored), "dashboardReports": len(dashboard_reports), "closedDelivered": len(closed_delivered)},
            )
        return {
            "ok": True,
            "mirrored": len(mirrored),
            "dashboardReports": len(dashboard_reports),
            "closedDelivered": len(closed_delivered),
            "skippedDeliveryOnly": skipped_delivery_only,
            "skipped": skipped,
            "runs": mirrored,
            "reports": dashboard_reports,
            "closed": closed_delivered,
        }
    finally:
        await db.close()


def _contract_list_query(
    *,
    where_sql: str = "",
    order_sql: str = "ORDER BY r.requested_at DESC",
    limit_sql: str = "LIMIT ?",
) -> str:
    return f"""
        SELECT
            r.*,
            m.source AS message_source,
            m.body AS message_body,
            m.timestamp AS message_timestamp,
            rr.read_at AS source_read_at,
            result.body AS result_body,
            result.timestamp AS result_timestamp,
            COALESCE(reminder.reminder_count, 0) AS reminder_count,
            COALESCE(reminder.last_reminder_at, '') AS last_reminder_at
        FROM dispatch_runs r
        LEFT JOIN messages m ON m.id = r.message_id
        LEFT JOIN read_receipts rr ON rr.message_id = r.message_id AND rr.agent_id = r.target_agent
        LEFT JOIN messages result ON result.id = r.result_message_id
        LEFT JOIN (
            SELECT run_id, COUNT(*) AS reminder_count, MAX(created_at) AS last_reminder_at
            FROM dispatch_events
            WHERE event_type = 'reply_reminder'
            GROUP BY run_id
        ) reminder ON reminder.run_id = r.id
        WHERE (
            r.require_reply = 1
            OR r.message_type IN ('request','review','error')
            OR (r.priority IN ('high','urgent') AND r.message_type NOT IN ('info','response','approval'))
        )
        {where_sql}
        {order_sql}
        {limit_sql}
    """


@router.get("/contracts")
async def list_work_contracts(
    request: Request,
    agentId: Optional[str] = None,
    fromAgent: Optional[str] = None,
    state: Optional[str] = Query(None, pattern="^(open|overdue|working|queued|seen|sent|missing_reply|failed|answered|closed)$"),
    category: Optional[str] = Query(None, pattern="^(direct|channel|self_wake)$"),
    includeClosed: bool = Query(False),
    limit: int = Query(120, ge=1, le=500),
):
    db = await get_db()
    try:
        settings = await _load_settings(db)
        where = []
        params: list[Any] = []
        if agentId:
            where.append("AND r.target_agent = ?")
            params.append(agentId)
        if fromAgent:
            where.append("AND r.from_agent = ?")
            params.append(fromAgent)
        if category == "direct":
            where.append("AND r.from_agent != r.target_agent AND COALESCE(m.source, 'direct') != 'channel'")
        elif category == "channel":
            where.append("AND COALESCE(m.source, '') = 'channel'")
        elif category == "self_wake":
            where.append("AND r.from_agent = r.target_agent")
        stale_hours = max(1, int(settings.get("contract_stale_hours", 24) or 24))
        normalized_state = str(state or "").strip().lower()
        if normalized_state == "open":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status NOT IN ('completed','failed','cancelled')")
        elif normalized_state == "answered":
            where.append("AND COALESCE(r.result_message_id, '') != ''")
        elif normalized_state == "closed":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status = 'completed' AND r.require_reply = 0")
        elif normalized_state == "missing_reply":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status = 'completed'")
        elif normalized_state == "failed":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status IN ('failed','cancelled')")
        elif normalized_state == "working":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status IN ('claimed','running')")
        elif normalized_state == "queued":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status = 'queued'")
        elif normalized_state == "overdue":
            reminder_minutes = max(1, int(settings.get("reply_reminder_minutes", DEFAULT_SETTINGS["reply_reminder_minutes"]) or DEFAULT_SETTINGS["reply_reminder_minutes"]))
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status NOT IN ('completed','failed','cancelled') AND datetime(r.requested_at) <= datetime('now', ?)")
            params.append(f"-{reminder_minutes} minutes")
        elif normalized_state == "seen":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status NOT IN ('queued','claimed','running','completed','failed','cancelled') AND COALESCE(rr.read_at, '') != ''")
        elif normalized_state == "sent":
            where.append("AND COALESCE(r.result_message_id, '') = '' AND r.status NOT IN ('queued','claimed','running','completed','failed','cancelled') AND COALESCE(rr.read_at, '') = ''")

        closed_state_requested = normalized_state in {"answered", "closed", "missing_reply", "failed"}
        if includeClosed or closed_state_requested:
            where.append(
                """
                AND (
                    COALESCE(r.result_message_id, '') = ''
                    OR r.status IN ('queued','claimed','running')
                    OR datetime(COALESCE(r.finished_at, r.requested_at)) >= datetime('now', ?)
                )
                """
            )
            params.append(f"-{stale_hours} hours")
        else:
            where.append(
                """
                AND COALESCE(r.result_message_id, '') = ''
                AND r.status NOT IN ('completed','failed','cancelled')
                """
            )
        params.append(limit)
        cursor = await db.execute(_contract_list_query(where_sql="\n".join(where)), params)
        now_s = time.time()
        rows = [_contract_row_to_dict(row, settings=settings, now_s=now_s) for row in await cursor.fetchall()]
        if normalized_state == "open":
            rows = [row for row in rows if row["state"] in {"sent", "seen", "queued", "working", "overdue"}]
        elif normalized_state:
            rows = [row for row in rows if row["state"] == normalized_state]

        summary = {
            "total": len(rows),
            "open": sum(1 for row in rows if row["state"] in {"sent", "seen", "queued", "working", "overdue"}),
            "overdue": sum(1 for row in rows if row["overdue"]),
            "working": sum(1 for row in rows if row["state"] == "working"),
            "queued": sum(1 for row in rows if row["state"] == "queued"),
            "missingReply": sum(1 for row in rows if row["state"] == "missing_reply"),
            "answered": sum(1 for row in rows if row["state"] == "answered"),
            "selfWake": sum(1 for row in rows if row["category"] == "self_wake"),
            "channel": sum(1 for row in rows if row["category"] == "channel"),
        }
        return {"ok": True, "summary": summary, "contracts": rows, "settings": {
            "replyContractsEnabled": bool(settings.get("reply_contracts_enabled", True)),
            "replyReminderMinutes": int(settings.get("reply_reminder_minutes", DEFAULT_SETTINGS["reply_reminder_minutes"]) or DEFAULT_SETTINGS["reply_reminder_minutes"]),
            "replyReminderRepeatMinutes": int(settings.get("reply_reminder_repeat_minutes", DEFAULT_SETTINGS["reply_reminder_repeat_minutes"]) or DEFAULT_SETTINGS["reply_reminder_repeat_minutes"]),
            "replyReminderMaxCount": max(0, int(settings.get("reply_reminder_max_count", 0) or 0)),
            "contractStaleHours": int(settings.get("contract_stale_hours", 24) or 24),
        }}
    finally:
        await db.close()


def _contract_reminder_due(
    row,
    *,
    settings: dict[str, Any],
    now_s: Optional[float] = None,
    ignore_repeat: bool = False,
) -> tuple[bool, str]:
    if not settings.get("reply_contracts_enabled", True):
        return False, "reply contract reminders are disabled"
    state = _contract_state(row, settings=settings, now_s=now_s)
    if not state["overdue"]:
        return False, f'contract state is {state["state"]}'
    max_count = max(0, int(settings.get("reply_reminder_max_count", 0) or 0))
    if max_count and state["reminderCount"] >= max_count:
        return False, f"max reminders reached ({state['reminderCount']}/{max_count})"
    last_reminder_at = str((row["last_reminder_at"] if row and "last_reminder_at" in row.keys() else "") or "").strip()
    if last_reminder_at and not ignore_repeat:
        repeat_minutes = max(1, int(settings.get("reply_reminder_repeat_minutes", DEFAULT_SETTINGS["reply_reminder_repeat_minutes"]) or DEFAULT_SETTINGS["reply_reminder_repeat_minutes"]))
        last_s = _iso_to_epoch(last_reminder_at)
        if last_s and ((now_s or time.time()) - last_s) < repeat_minutes * 60:
            return False, f"last reminder was less than {repeat_minutes} minutes ago"
    return True, ""


def _contract_reminder_full_every(settings: dict[str, Any]) -> int:
    try:
        return max(0, int(settings.get("reply_reminder_full_every", DEFAULT_SETTINGS["reply_reminder_full_every"]) or 0))
    except (TypeError, ValueError):
        return int(DEFAULT_SETTINGS["reply_reminder_full_every"])


def _contract_reminder_is_full(reminder_number: int, *, settings: dict[str, Any]) -> bool:
    """Reminder number N (1-based) gets the FULL format when full_every <= 1
    (always full) or N is a multiple of full_every. Everything in between is a
    LIGHT one-liner — reminders never stop firing (no backoff), they just get
    cheaper between the periodic full nudges."""
    full_every = _contract_reminder_full_every(settings)
    if full_every <= 1:
        return True
    if reminder_number <= 0:
        return True  # unknown ordinal — fail safe to the full format
    return reminder_number % full_every == 0


def _contract_reminder_body(row, *, full: bool = True) -> str:
    message_id = str(row["message_id"] or "").strip()
    target = str(row["target_agent"] or "").strip()
    sender = str(row["from_agent"] or "").strip()
    subject = str(row["subject"] or "").strip() or "(no subject)"
    read_hint = (
        f'comms_inbox(agentId="{target}", messageId="{message_id}")'
        if message_id
        else f'comms_run_status(runId="{row["id"]}")'
    )
    # The snippet MUST be a valid comms_send call: `body` is a REQUIRED zod field
    # (mcp/stdio/server.js:4472 `body: z.string()`), so it cannot be omitted. An earlier attempt
    # here moved the body out of the call and described it in prose — that produced a snippet an
    # agent could not run at all, which is strictly worse than a conventional placeholder. Keep the
    # placeholder inside the call.
    #
    # NO subject-based matching claim. `_link_reply_message_to_dispatch_run` matches on
    # `WHERE target_agent = ? AND message_id = ?` keyed on the reply's inReplyTo — it never reads
    # the subject. A previous version of this text told the agent "the subject matches it to the
    # run", which is simply false; do not re-add any variant of it.
    #
    # HONEST LIMIT for a run with no source message: every DASHBOARD-originated run
    # (Restart/Stop/Start) has no message row, so there is no id to thread to and the reply CANNOT
    # be linked by the matcher. Such a run is closed by the reconcile completed-without-reply path,
    # not by threading. Say so plainly rather than implying an anchor exists.
    reply_hint = (
        f'comms_send(from="{target}", to="{sender}", type="response", inReplyTo="{message_id}", '
        f'subject="Re: {subject}", body="<answer, blocker, or result>")'
        if message_id and sender
        else (
            f'comms_send(from="{target}", to="{sender or "dashboard"}", type="response", '
            f'subject="Re: {subject}", body="<answer, blocker, or result>") '
            f'(operator-initiated — no source message to thread to)'
        )
    )
    if not full:
        # LIGHT reminder (operator decision 2026-07-02): one line — the owed
        # message id + subject + the same comms_send/inReplyTo wiring the full
        # format uses, so the recipient can still reply to the right message.
        # No original body, no boilerplate. The message row itself still
        # carries in_reply_to, so threading is identical to a full reminder.
        return f'Reply owed to {message_id or row["id"]}: "{subject}" — {reply_hint}'
    # Terse on purpose (2026-06-18): efficacy comes from the reply ANCHOR, not prose. The
    # sender/subject/ids are already in the agent's inbox, so we don't restate them at length —
    # that was ~210 tokens of context burn per reminder (the system already reminds rarely).
    return (
        f'aify-comms reminder: "{subject}" from {sender} still needs an explicit reply (run {row["id"]}).\n'
        f"Reply to the ORIGINAL, not this nudge: {reply_hint}\n"
        f"Read it first if needed: {read_hint}\n"
        "If blocked, reply with the blocker, what you checked, and your next action."
    )


async def _run_contract_reminders_once(
    db,
    *,
    request: Optional[Request] = None,
    run_id: Optional[str] = None,
    dry_run: bool = False,
    limit: int = 50,
    now_s: Optional[float] = None,
    recent_only: bool = False,
    target_agent_id: Optional[str] = None,
    ignore_repeat: bool = False,
) -> dict[str, Any]:
    settings = await _load_settings(db)
    where = [
        "AND COALESCE(r.result_message_id, '') = ''",
        "AND r.status NOT IN ('completed','failed','cancelled')",
        "AND r.from_agent != r.target_agent",
        "AND r.target_agent != 'dashboard'",
    ]
    params: list[Any] = []
    if run_id:
        where.append("AND r.id = ?")
        params.append(run_id)
    if target_agent_id:
        where.append("AND r.target_agent = ?")
        params.append(str(target_agent_id).strip())
    if recent_only:
        stale_hours = max(1, int(settings.get("contract_stale_hours", 24) or 24))
        where.append("AND datetime(r.requested_at) >= datetime('now', ?)")
        params.append(f"-{stale_hours} hours")
    params.append(limit)
    cursor = await db.execute(_contract_list_query(where_sql="\n".join(where), order_sql="ORDER BY r.requested_at ASC"), params)
    candidates = await cursor.fetchall()
    reminded = []
    skipped = []
    now_s = now_s or time.time()
    for row in candidates:
        due, reason = _contract_reminder_due(row, settings=settings, now_s=now_s, ignore_repeat=ignore_repeat)
        if not due:
            skipped.append({"runId": row["id"], "reason": reason})
            continue

        terminal_blocked_without_live_backing = False
        if (
            str(row["dispatch_mode"] or "").strip().lower() == "terminal"
            and str(row["status"] or "").strip().lower() in {"claimed", "running"}
        ):
            agent_row = await (await db.execute("SELECT * FROM agents WHERE id = ?", (row["target_agent"],))).fetchone()
            live_state = await _compute_live_status_cache(db, agent_row, settings=settings) if agent_row else {}
            if str(live_state.get("status") or "").strip().lower() == "blocked":
                live_reason = str(live_state.get("reason") or "").strip().lower()
                if live_reason.startswith("awaiting console"):
                    reason = "target is blocked awaiting operator input"
                    skipped.append({"runId": row["id"], "targetAgentId": row["target_agent"], "reason": reason})
                    await _append_dispatch_event(db, row["id"], "reply_reminder_skipped", reason)
                    continue
                if "no live terminal backing" in live_reason:
                    terminal_blocked_without_live_backing = True

        active_state = await _get_dispatch_state_for_agent(db, row["target_agent"])
        # Busy = a claimed/running dispatch run OR a fresh turn_busy (the same
        # definition the status engine + claim-gate use). Without the turn_busy
        # half, a mid-turn agent with no tracked run (resident claude on its own
        # turn) was reminder-nagged while it was clearly working.
        #
        # BUT: a delivered require_reply run sets turn_busy with turn_run_id =
        # THAT run on its own delivery re-pulse. If we treat that as "busy" we
        # skip THIS run's own reminder — forever — and the handoff never gets
        # nudged, so the agent never replies and the run closes stale (confirmed
        # deadlock: ~24 consecutive reply_reminder_skipped "target is busy" then
        # "Closed stale delivered run requiring a reply"). So turn_busy only
        # counts as busy-for-skip when it is for OTHER work — a DIFFERENT run id
        # than the one we are about to remind. A claimed/running dispatch run
        # (hasActiveRun) always counts: the agent is genuinely executing.
        turn_fresh, turn_run_id = await _turn_busy_state(db, row["target_agent"])
        busy_for_other_work = turn_fresh and turn_run_id != row["id"]
        target_busy = bool(active_state.get("hasActiveRun")) or busy_for_other_work
        if target_busy and not terminal_blocked_without_live_backing:
            reason = "target is busy; reminder will be retried when the agent is idle"
            skipped.append({"runId": row["id"], "targetAgentId": row["target_agent"], "reason": reason})
            await _append_dispatch_event(db, row["id"], "reply_reminder_skipped", reason)
            continue

        subject = f"Reminder: reply overdue - {str(row['subject'] or row['id'])[:96]}"
        # The reminder about to be sent is ordinal reminder_count + 1 (the
        # contract query counts prior 'reply_reminder' events for this run).
        prior_reminders = int((row["reminder_count"] if "reminder_count" in row.keys() else 0) or 0)
        body = _contract_reminder_body(
            row,
            full=_contract_reminder_is_full(prior_reminders + 1, settings=settings),
        )
        if dry_run:
            reminded.append({"runId": row["id"], "targetAgentId": row["target_agent"], "subject": subject, "dryRun": True})
            continue

        launchable, not_started = await _preflight_live_send_recipients(
            db,
            [row["target_agent"]],
            allow_steer=True,
            allow_queue_busy=True,
        )
        if not launchable:
            skipped.append({"runId": row["id"], "targetAgentId": row["target_agent"], "reason": "target cannot receive live reminder", "notStarted": not_started})
            await _append_dispatch_event(db, row["id"], "reply_reminder_skipped", json.dumps(not_started))
            continue

        message_id = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:8]}"
        timestamp_ms = int(time.time() * 1000)
        await db.execute(
            """
            INSERT INTO messages (id, from_agent, to_agent, source, type, subject, body, priority, dispatch_requested, in_reply_to, timestamp)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                message_id,
                row["from_agent"],
                row["target_agent"],
                "direct",
                "info",
                subject,
                body,
                "high" if str(row["priority"] or "").lower() == "urgent" else "normal",
                1,
                row["message_id"] or None,
                timestamp_ms,
            ),
        )
        runs = await _create_dispatch_runs(
            db,
            [target for target, _ in launchable],
            from_agent=row["from_agent"],
            message_type="info",
            subject=subject,
            body=body,
            priority="high" if str(row["priority"] or "").lower() == "urgent" else "normal",
            in_reply_to=row["message_id"] or None,
            dispatch_mode="start_if_possible",
            execution_mode="managed",
            requested_runtime=None,
            message_id=message_id,
            source_message_ids={row["target_agent"]: message_id},
            steer=True,
            require_reply=False,
        )
        finalized = await _finalize_dispatch_runs(db, runs, launchable, not_started)
        await _append_dispatch_event(db, row["id"], "reply_reminder", f"Sent reminder message {message_id}")
        reminded.append({
            "runId": row["id"],
            "targetAgentId": row["target_agent"],
            "messageId": message_id,
            "dispatchRuns": finalized,
        })

    ws = await _get_ws(request) if request else None
    if ws and reminded and not dry_run:
        await ws.broadcast("contract_reminders_sent", {"count": len(reminded)})
    return {"ok": True, "dryRun": dry_run, "reminded": reminded, "skipped": skipped}


@router.post("/contracts/reminders/run")
async def run_contract_reminders(
    request: Request,
    runId: Optional[str] = None,
    dryRun: bool = Query(False),
    limit: int = Query(50, ge=1, le=200),
):
    db = await get_db()
    try:
        payload = await _run_contract_reminders_once(db, request=request, run_id=runId, dry_run=dryRun, limit=limit)
        await db.commit()
        return payload
    finally:
        await db.close()


@router.post("/contracts/hygiene/repair-read-receipts")
async def repair_contract_read_receipts(request: Request, limit: int = Query(500, ge=1, le=2000)):
    db = await get_db()
    try:
        cursor = await db.execute(
            """
            SELECT *
            FROM dispatch_runs
            WHERE COALESCE(message_id, '') != ''
              AND status IN ('claimed','running','completed','failed','cancelled')
            ORDER BY requested_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        now = _now()
        repaired = 0
        for row in await cursor.fetchall():
            repaired += await _mark_dispatch_source_messages_read(db, row, row["target_agent"], now)
        await db.commit()
        ws = await _get_ws(request)
        if ws and repaired:
            await ws.broadcast("contract_read_receipts_repaired", {"count": repaired})
        return {"ok": True, "repaired": repaired}
    finally:
        await db.close()


@router.patch("/dispatch/runs/{run_id}")
async def update_dispatch_run(run_id: str, req: DispatchRunUpdate, request: Request):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM dispatch_runs WHERE id = ?", (run_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Run '{run_id}' not found")

        updates = []
        params = []
        now = _now()
        current_status = str(row["status"] or "").strip().lower()
        requested_status = str(req.status or "").strip().lower()
        effective_status = req.status
        if current_status in _DISPATCH_TERMINAL_STATUSES and requested_status != current_status:
            effective_status = None

        if effective_status:
            updates.append("status = ?")
            params.append(effective_status)
            if effective_status == "running" and not row["started_at"]:
                updates.append("started_at = ?")
                params.append(now)
            if effective_status in _DISPATCH_TERMINAL_STATUSES:
                updates.append("finished_at = ?")
                params.append(now)
        if req.summary is not None:
            updates.append("summary = ?")
            params.append(req.summary)
        if req.error is not None:
            updates.append("error_text = ?")
            params.append(req.error)
        if req.resultMessageId is not None:
            normalized_result_message_id = str(req.resultMessageId or "").strip()
            if normalized_result_message_id or not str(row["result_message_id"] or "").strip():
                updates.append("result_message_id = ?")
                params.append(normalized_result_message_id)
        if req.externalThreadId is not None:
            updates.append("external_thread_id = ?")
            params.append(req.externalThreadId)
        if req.externalTurnId is not None:
            updates.append("external_turn_id = ?")
            params.append(req.externalTurnId)
        if req.runtime is not None:
            updates.append("runtime = ?")
            params.append(req.runtime)
        if req.requireReply is not None:
            updates.append("require_reply = ?")
            params.append(1 if req.requireReply else 0)

        if updates:
            params.append(run_id)
            await db.execute(f"UPDATE dispatch_runs SET {', '.join(updates)} WHERE id = ?", params)
            await _invalidate_agent_live_state(db, row["target_agent"])
            if effective_status in ("completed", "failed", "cancelled"):
                await _fail_pending_controls_for_run(
                    db,
                    run_id,
                    handled_at=now,
                    response_text=f'Run ended with status "{effective_status}" before the control could be handled.',
                )
                refreshed_cursor = await db.execute("SELECT * FROM dispatch_runs WHERE id = ?", (run_id,))
                refreshed_row = await refreshed_cursor.fetchone()
                mirrored_message_id = await _mirror_missing_dispatch_handoff(db, refreshed_row)
                dashboard_message_id = await _mirror_dashboard_run_summary_to_chat(db, refreshed_row)
                result_message_id = str((refreshed_row["result_message_id"] if refreshed_row else "") or mirrored_message_id or dashboard_message_id or "").strip()
                await _close_steered_contracts_for_parent_run(
                    db,
                    refreshed_row,
                    result_message_id=result_message_id,
                )
                await _maybe_report_async_manager_result_to_dashboard(db, refreshed_row)
                if refreshed_row:
                    # Send-deadlock fix (2026-06-02): an rr=0 channel/resident
                    # delivery that the bridge just marked completed is NOT
                    # sustained work — clear the recipient's turn_busy (which the
                    # delivery re-pulse left stamped) so a queued send isn't held
                    # behind a phantom turn for up to 120s. rr=1 runs keep their
                    # turn_busy and clear via _mark_dispatch_run_answered when the
                    # reply lands; the guard ensures we never clear while another
                    # rr=1 turn is still open (anti-feedback-loop invariant).
                    if (
                        effective_status == "completed"
                        and not _row_require_reply(refreshed_row)
                        and str((refreshed_row["execution_mode"] or "")).strip().lower() in {"channel", "resident"}
                    ):
                        await _clear_turn_busy_if_no_open_reply_owing_run(
                            db, refreshed_row["target_agent"], run_id
                        )
                    await _apply_pending_resident_takeover_if_ready(db, refreshed_row["target_agent"])
                    if effective_status == "completed":
                        await _run_contract_reminders_once(
                            db,
                            request=request,
                            target_agent_id=refreshed_row["target_agent"],
                            limit=25,
                            recent_only=True,
                        )

        # MC1 (2026-06-06): only persist a status that is in the 8-status vocabulary.
        # Delivery PATCHes historically sent a non-vocab agentStatus:"active", which got
        # written raw into agents.status and leaked to the dashboard as a 9th status. Now an
        # out-of-vocab value is ignored (status is DERIVED from turn/liveness signals anyway);
        # only an explicit valid operator/runtime status is written. last_seen still refreshes.
        if req.agentStatus and req.agentStatus in VALID_STATUSES:
            await db.execute(
                "UPDATE agents SET status = ?, last_seen = ? WHERE id = ?",
                (req.agentStatus, now, row["target_agent"])
            )
            agent_row = await (await db.execute("SELECT runtime_state FROM agents WHERE id = ?", (row["target_agent"],))).fetchone()
            await _touch_current_agent_session(
                db,
                row["target_agent"],
                _json_loads_or(agent_row["runtime_state"], {}) if agent_row else {},
                now,
            )

        if req.appendEvent:
            await _append_dispatch_event(db, run_id, req.eventType or "info", req.appendEvent)

        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("dispatch_updated", {"runId": run_id, "status": effective_status or row["status"]})
        return {"ok": True, "runId": run_id}
    finally:
        await db.close()


@router.post("/dispatch/runs/{run_id}/control")
async def request_dispatch_control(run_id: str, req: DispatchControlRequest, request: Request):
    action = (req.action or "").strip().lower()
    if action not in {"interrupt", "steer"}:
        raise HTTPException(400, "Unsupported control action")

    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM dispatch_runs WHERE id = ?", (run_id,))
        run = await cursor.fetchone()
        if not run:
            raise HTTPException(404, f"Run '{run_id}' not found")
        if run["status"] not in {"claimed", "running"}:
            raise HTTPException(409, f"Run '{run_id}' is not active")

        control_id = await _append_dispatch_control(
            db,
            run_id,
            from_agent=req.from_agent or "",
            action=action,
            body=req.body or "",
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("dispatch_control_requested", {"runId": run_id, "controlId": control_id, "action": action})
        return {"ok": True, "controlId": control_id, "runId": run_id, "action": action, "status": "pending"}
    finally:
        await db.close()


@router.post("/dispatch/controls/claim")
async def claim_dispatch_controls(req: DispatchControlClaimRequest, request: Request):
    # Long-poll wrapper — see claim_dispatch / service/longpoll.py. Wait only while the
    # controls list is exactly empty; any pending control returns immediately.
    return await longpoll.longpoll(
        getattr(req, "waitMs", 0),
        lambda: _claim_dispatch_controls_once(req, request),
        lambda r: r.get("controls") == [],
        scope="control",
        fallback_s=3.0,
        is_disconnected=request.is_disconnected,
        lock_result={"ok": True, "controls": []},
    )


async def _claim_dispatch_controls_once(req: DispatchControlClaimRequest, request: Request):
    db = await get_db(busy_timeout_ms=SQLITE_CLAIM_BUSY_TIMEOUT_MS)
    try:
        await db.execute("BEGIN IMMEDIATE")
        cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (req.agentId,))
        agent = await cursor.fetchone()
        if not agent:
            await db.rollback()
            raise HTTPException(404, f"Agent '{req.agentId}' not found")

        machine_id = req.machineId or ""
        if machine_id and agent["machine_id"] and not _machine_ids_same_host(agent["machine_id"], machine_id):
            await db.rollback()
            return {"ok": True, "controls": []}

        # Claim pending controls for this agent. No filter on run status —
        # Claude resident runs complete immediately on delivery, so their
        # controls would never be claimable under the old ('claimed','running')
        # filter. The channel bridge polls for controls independently and
        # delivers them as notifications regardless of run state.
        controls_cursor = await db.execute(
            """
            SELECT dc.*, dr.target_agent, dr.status as run_status
            FROM dispatch_controls dc
            JOIN dispatch_runs dr ON dr.id = dc.run_id
            WHERE dr.target_agent = ? AND dc.status = 'pending'
              AND (? = '' OR dc.run_id = ?)
            ORDER BY dc.requested_at ASC, dc.id ASC
            LIMIT 20
            """,
            (req.agentId, req.runId or "", req.runId or "")
        )
        controls = await controls_cursor.fetchall()
        if not controls:
            await db.commit()
            return {"ok": True, "controls": []}

        claimed_at = _now()
        results = []
        for control in controls:
            await db.execute(
                "UPDATE dispatch_controls SET status = 'claimed', claim_machine_id = ?, claimed_at = ? WHERE id = ?",
                (machine_id, claimed_at, control["id"])
            )
            results.append({
                "id": control["id"],
                "runId": control["run_id"],
                "from": control["from_agent"],
                "action": control["action"],
                "body": control["body"],
                "requestedAt": control["requested_at"],
                "claimedAt": claimed_at,
            })

        await db.commit()
        return {"ok": True, "controls": results}
    finally:
        await db.close()


@router.patch("/dispatch/controls/{control_id}")
async def update_dispatch_control(control_id: str, req: DispatchControlUpdate, request: Request):
    if req.status not in {"completed", "failed"}:
        raise HTTPException(400, "Unsupported control status")

    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM dispatch_controls WHERE id = ?", (control_id,))
        control = await cursor.fetchone()
        if not control:
            raise HTTPException(404, f"Control '{control_id}' not found")

        handled_at = _now()
        await db.execute(
            "UPDATE dispatch_controls SET status = ?, response_text = ?, handled_at = ? WHERE id = ?",
            (req.status, req.response or "", handled_at, control_id)
        )
        if req.status == "completed" and (control["source_message_id"] or "").strip():
            run_cursor = await db.execute(
                "SELECT target_agent FROM dispatch_runs WHERE id = ?",
                (control["run_id"],),
            )
            run = await run_cursor.fetchone()
            if run and (run["target_agent"] or "").strip():
                msg_cursor = await db.execute(
                    "SELECT 1 FROM messages WHERE id = ?",
                    ((control["source_message_id"] or "").strip(),),
                )
                if await msg_cursor.fetchone():
                    await db.execute(
                        "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                        ((control["source_message_id"] or "").strip(), run["target_agent"], handled_at),
                    )
        await _append_dispatch_event(
            db,
            control["run_id"],
            f"control:{control['action']}:{req.status}",
            req.response or "",
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("dispatch_control_updated", {"controlId": control_id, "status": req.status})
        return {"ok": True, "controlId": control_id, "status": req.status}
    finally:
        await db.close()


@router.delete("/messages/{message_id}")
async def unsend_message(message_id: str, request: Request):
    """Delete a message by ID. Also removes associated read receipts."""
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM messages WHERE id = ?", (message_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Message '{message_id}' not found")
        message_ids = [message_id]
        if (row["source"] or "") == "channel" and not (row["to_agent"] or ""):
            fanout_cursor = await db.execute(
                "SELECT id FROM messages WHERE id LIKE ? AND channel = ? AND source = 'channel'",
                (f"{message_id}-%", row["channel"] or ""),
            )
            message_ids.extend([fanout["id"] for fanout in await fanout_cursor.fetchall()])
        cancelled_dispatch_run_ids = await _cancel_queued_dispatch_runs_for_message_ids(db, message_ids)
        deleted = await _delete_messages_by_ids(db, message_ids)
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("message_deleted", {"id": message_id, "deleted": deleted})
            for run_id in cancelled_dispatch_run_ids:
                await ws.broadcast("dispatch_updated", {"runId": run_id, "status": "cancelled"})
        return {
            "ok": True,
            "id": message_id,
            "deleted": deleted,
            "cancelledDispatchRuns": len(cancelled_dispatch_run_ids),
            "cancelledDispatchRunIds": cancelled_dispatch_run_ids,
        }
    finally:
        await db.close()


@router.post("/messages/{message_id}/read")
async def set_message_read_state(message_id: str, request: Request):
    body = await request.json()
    agent_id = str(body.get("agentId") or "").strip()
    read = bool(body.get("read", True))
    if not agent_id:
        raise HTTPException(400, "Need agentId")
    validate_name(agent_id, "agent ID")

    db = await get_db()
    try:
        cursor = await db.execute("SELECT id, to_agent FROM messages WHERE id = ?", (message_id,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Message '{message_id}' not found")
        if row["to_agent"] != agent_id:
            raise HTTPException(403, f'Message "{message_id}" is not addressed to "{agent_id}"')

        if read:
            await db.execute(
                "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                (message_id, agent_id, _now()),
            )
        else:
            await db.execute(
                "DELETE FROM read_receipts WHERE message_id = ? AND agent_id = ?",
                (message_id, agent_id),
            )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("message_read_state", {"id": message_id, "agentId": agent_id, "read": read})
        return {"ok": True, "id": message_id, "agentId": agent_id, "read": read}
    finally:
        await db.close()


@router.post("/messages/conversation/clear")
async def clear_direct_conversation(req: ConversationClearRequest, request: Request):
    agent_id = str(req.agentId or "").strip()
    peer_id = str(req.peerId or "").strip()
    if not agent_id or not peer_id:
        raise HTTPException(400, "Need agentId and peerId")
    validate_name(agent_id, "agent ID")
    validate_name(peer_id, "peer agent ID")

    db = await get_db()
    try:
        deleted = await _delete_messages_where(
            db,
            """
            source = 'direct'
            AND channel IS NULL
            AND (
                (from_agent = ? AND to_agent = ?)
                OR (from_agent = ? AND to_agent = ?)
            )
            """,
            (agent_id, peer_id, peer_id, agent_id),
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("conversation_cleared", {"agentId": agent_id, "peerId": peer_id, "deleted": deleted})
        return {"ok": True, "agentId": agent_id, "peerId": peer_id, "deleted": deleted}
    finally:
        await db.close()


@router.post("/messages/cleanup/orphan-unread")
async def cleanup_orphan_unread_messages(request: Request):
    """Delete unread inbox messages addressed to removed agents."""
    db = await get_db()
    try:
        deleted = await _delete_messages_where(
            db,
            """
            id IN (
                SELECT m.id
                FROM messages m
                LEFT JOIN agents a ON a.id = m.to_agent
                LEFT JOIN read_receipts r ON r.message_id = m.id AND r.agent_id = m.to_agent
                WHERE m.to_agent IS NOT NULL AND a.id IS NULL AND r.message_id IS NULL
            )
            """,
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws and deleted:
            await ws.broadcast("messages_cleaned", {"kind": "orphan_unread", "deleted": deleted})
        return {"ok": True, "deleted": deleted}
    finally:
        await db.close()


# ─── Shared Artifacts ────────────────────────────────────────────────────────

@router.get("/shared")
async def list_shared(request: Request):
    db = await get_db()
    try:
        # Project ONLY metadata (bughunt 2026-07-03): `SELECT *` pulled every row's inline
        # `content` blob (text shares are stored inline, capped only at max_shared_size_mb =
        # 500MB default) though the response uses none of it — a Files-tab / comms_files poll
        # transiently allocated the sum of all blobs → OOM on the single-worker hub.
        cursor = await db.execute(
            "SELECT name, from_agent, description, size, shared_at "
            "FROM shared_artifacts ORDER BY shared_at DESC LIMIT 2000"
        )
        files = []
        for row in await cursor.fetchall():
            files.append({
                "name": row["name"], "from": row["from_agent"],
                "description": row["description"], "size": row["size"],
                "sharedAt": row["shared_at"],
            })
        return {"files": files}
    finally:
        await db.close()


@router.post("/shared")
async def share_artifact(
    request: Request,
    from_agent: str = Form(...), name: str = Form(...),
    description: str = Form(""), content: str = Form(None),
    file: UploadFile = File(None),
):
    validate_name(name, "artifact name")
    db = await get_db()
    try:
        now = _now()
        size = 0
        is_binary = False
        # Enforce the configured upload cap (Settings → max_shared_size_mb) on both paths.
        settings = await _load_settings(db)
        max_mb = settings.get("max_shared_size_mb", DEFAULT_SETTINGS.get("max_shared_size_mb", 500))
        max_bytes = int(max_mb) * 1024 * 1024 if max_mb else 0
        if file:
            shared_dir = _shared_dir(request)
            file_path = shared_dir / name
            # Stream-read with an early cap (bughunt 2026-07-03): `await file.read()`
            # materialized the ENTIRE multipart body in RAM before the 413 check, so a
            # 5GB POST against a 500MB cap OOM-killed the single-worker hub for every
            # agent. Read in chunks and abort the moment we exceed the limit.
            chunks = []
            size = 0
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if max_bytes and size > max_bytes:
                    raise HTTPException(status_code=413, detail=f"File exceeds the {max_mb} MB shared-file limit.")
                chunks.append(chunk)
            data = b"".join(chunks)
            is_binary = True
            file_path.write_bytes(data)
            await db.execute(
                "INSERT OR REPLACE INTO shared_artifacts (name, from_agent, description, file_path, size, is_binary, shared_at) VALUES (?,?,?,?,?,?,?)",
                (name, from_agent, description, str(file_path), size, 1, now)
            )
        else:
            text = content or ""
            size = len(text.encode("utf-8"))
            if max_bytes and size > max_bytes:
                raise HTTPException(status_code=413, detail=f"Content exceeds the {max_mb} MB shared-file limit.")
            # If a BINARY artifact with this name already exists, its on-disk file would be
            # orphaned by this text overwrite (bughunt 2026-07-03): the row flips to
            # is_binary=0, file_path=NULL, and both reclaim paths gate on is_binary=1, so
            # the file leaks forever. Unlink the prior file first.
            prior = await (await db.execute(
                "SELECT file_path FROM shared_artifacts WHERE name = ? AND is_binary = 1", (name,)
            )).fetchone()
            if prior and prior["file_path"]:
                try: Path(prior["file_path"]).unlink(missing_ok=True)
                except Exception: pass
            await db.execute(
                "INSERT OR REPLACE INTO shared_artifacts (name, from_agent, description, content, size, is_binary, shared_at) VALUES (?,?,?,?,?,?,?)",
                (name, from_agent, description, text, size, 0, now)
            )
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("file_shared", {"name": name, "from": from_agent})
        return {"ok": True, "name": name, "size": size, "isBinary": is_binary}
    finally:
        await db.close()


@router.get("/shared/{name}")
async def read_shared(name: str, request: Request):
    validate_name(name, "artifact name")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM shared_artifacts WHERE name = ?", (name,))
        row = await cursor.fetchone()
        if not row:
            raise HTTPException(404, f"Artifact '{name}' not found")
        meta = {"from": row["from_agent"], "description": row["description"], "size": row["size"], "sharedAt": row["shared_at"]}
        if row["is_binary"] and row["file_path"]:
            from fastapi.responses import FileResponse
            return FileResponse(row["file_path"], filename=name)
        return {"content": row["content"], "meta": meta}
    finally:
        await db.close()


@router.delete("/shared/{name}")
async def delete_shared(name: str, request: Request):
    validate_name(name, "artifact name")
    db = await get_db()
    try:
        # Delete file if binary
        cursor = await db.execute("SELECT file_path FROM shared_artifacts WHERE name = ? AND is_binary = 1", (name,))
        row = await cursor.fetchone()
        if row and row["file_path"]:
            p = Path(row["file_path"])
            if p.exists(): p.unlink()
        await db.execute("DELETE FROM shared_artifacts WHERE name = ?", (name,))
        await db.commit()
        return {"ok": True}
    finally:
        await db.close()


# ─── Channels ────────────────────────────────────────────────────────────────

@router.get("/channels")
async def list_channels(request: Request, agentId: Optional[str] = None):
    viewer_id = str(agentId or "").strip()
    if viewer_id:
        validate_name(viewer_id, "agent ID")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM channels")
        channels = []
        for ch in await cursor.fetchall():
            mc = await db.execute("SELECT COUNT(*) FROM channel_members WHERE channel_name = ?", (ch["name"],))
            member_count = (await mc.fetchone())[0]
            history_where, history_params = _normalize_channel_history_where(ch["name"])
            msg_c = await db.execute(f"SELECT COUNT(*) FROM messages WHERE {history_where}", history_params)
            msg_count = (await msg_c.fetchone())[0]
            last_c = await db.execute(f"SELECT MAX(timestamp) FROM messages WHERE {history_where}", history_params)
            last_message_at = (await last_c.fetchone())[0]
            unread_count = 0
            if viewer_id:
                unread_c = await db.execute(
                    """
                    SELECT COUNT(*)
                    FROM messages m
                    LEFT JOIN read_receipts r ON r.message_id = m.id AND r.agent_id = ?
                    WHERE m.channel = ? AND m.to_agent = ? AND m.source = 'channel' AND r.message_id IS NULL
                    """,
                    (viewer_id, ch["name"], viewer_id),
                )
                unread_count = (await unread_c.fetchone())[0]
            channels.append({
                "name": ch["name"], "description": ch["description"],
                "createdBy": ch["created_by"], "createdAt": ch["created_at"],
                "members": [], "memberCount": member_count, "messageCount": msg_count,
                "unreadCount": unread_count, "lastMessageAt": last_message_at,
            })
            # Fetch member list
            mem_c = await db.execute("SELECT agent_id FROM channel_members WHERE channel_name = ?", (ch["name"],))
            channels[-1]["members"] = [r["agent_id"] for r in await mem_c.fetchall()]
        return {"channels": channels}
    finally:
        await db.close()


@router.post("/channels")
async def create_channel(req: ChannelCreate, request: Request):
    validate_name(req.name, "channel name")
    db = await get_db()
    try:
        now = _now()
        try:
            await db.execute(
                "INSERT INTO channels (name, description, created_by, created_at) VALUES (?,?,?,?)",
                (req.name, req.description or "", req.createdBy, now)
            )
        except Exception:
            raise HTTPException(409, f"Channel '{req.name}' already exists")
        await db.execute(
            "INSERT INTO channel_members (channel_name, agent_id, joined_at) VALUES (?,?,?)",
            (req.name, req.createdBy, now)
        )
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("channel_created", {"name": req.name})
        return {"ok": True, "channel": req.name}
    finally:
        await db.close()


@router.get("/channels/{name}")
async def get_channel(
    name: str,
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = 0,
    agentId: Optional[str] = None,
):
    validate_name(name, "channel name")
    viewer_id = str(agentId or "").strip()
    if viewer_id:
        validate_name(viewer_id, "agent ID")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM channels WHERE name = ?", (name,))
        ch = await cursor.fetchone()
        if not ch:
            raise HTTPException(404, f"Channel '{name}' not found")

        mem_c = await db.execute("SELECT agent_id FROM channel_members WHERE channel_name = ?", (name,))
        members = [r["agent_id"] for r in await mem_c.fetchall()]

        history_where, history_params = _normalize_channel_history_where(name)
        total_c = await db.execute(f"SELECT COUNT(*) FROM messages WHERE {history_where}", history_params)
        total = (await total_c.fetchone())[0]

        # Paginate newest first
        msg_c = await db.execute(
            f"SELECT * FROM messages WHERE {history_where} ORDER BY timestamp DESC LIMIT ? OFFSET ?",
            history_params + (limit, offset)
        )
        messages = []
        for row in await msg_c.fetchall():
            read = True
            fanout_id = ""
            if viewer_id and row["from_agent"] != viewer_id and row["from_agent"] != "_system":
                fanout_id = _channel_fanout_message_id(row["id"], viewer_id)
                read_cursor = await db.execute(
                    "SELECT 1 FROM read_receipts WHERE message_id = ? AND agent_id = ?",
                    (fanout_id, viewer_id),
                )
                read = bool(await read_cursor.fetchone())
            messages.append({
                "id": row["id"], "from": row["from_agent"], "type": row["type"],
                "body": row["body"], "priority": row["priority"], "timestamp": row["timestamp"],
                "dispatchRequested": bool(row["dispatch_requested"]) if "dispatch_requested" in row.keys() else False,
                "read": read,
                "fanoutMessageId": fanout_id,
            })
        # Reverse so oldest is first in the returned slice (chat order)
        messages.reverse()

        return {
            "name": ch["name"], "description": ch["description"],
            "members": members, "totalMessages": total, "messages": messages,
        }
    finally:
        await db.close()


@router.delete("/channels/{name}")
async def delete_channel(name: str, request: Request):
    db = await get_db()
    try:
        await db.execute("DELETE FROM channel_members WHERE channel_name = ?", (name,))
        await _delete_messages_where(db, "channel = ?", (name,))
        cursor = await db.execute("DELETE FROM channels WHERE name = ?", (name,))
        await db.commit()
        if cursor.rowcount == 0:
            raise HTTPException(404, f"Channel '{name}' not found")
        return {"ok": True}
    finally:
        await db.close()


@router.post("/channels/{name}/join")
async def join_channel(name: str, req: ChannelJoin, request: Request):
    validate_name(name, "channel name")
    validate_name(req.agentId, "agent ID")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM channels WHERE name = ?", (name,))
        if not await cursor.fetchone():
            raise HTTPException(404, f"Channel '{name}' not found")
        now = _now()
        insert_cursor = await db.execute(
            "INSERT OR IGNORE INTO channel_members (channel_name, agent_id, joined_at) VALUES (?,?,?)",
            (name, req.agentId, now)
        )
        changed = insert_cursor.rowcount > 0
        if changed:
            await db.execute(
                "INSERT INTO messages (id, from_agent, channel, source, type, subject, body, timestamp) VALUES (?,?,?,?,?,?,?,?)",
                (f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}", "_system", name, "channel", "info", f"#{name}", f"{req.agentId} joined the channel", int(time.time()*1000))
            )
        await db.commit()
        mem_c = await db.execute("SELECT agent_id FROM channel_members WHERE channel_name = ?", (name,))
        members = [r["agent_id"] for r in await mem_c.fetchall()]
        ws = await _get_ws(request)
        if ws and changed:
            await ws.broadcast("channel_membership", {"channel": name, "agentId": req.agentId, "action": "join", "members": members})
        return {"ok": True, "members": members, "changed": changed}
    finally:
        await db.close()


@router.post("/channels/{name}/leave")
async def leave_channel(name: str, req: ChannelJoin, request: Request):
    validate_name(name, "channel name")
    validate_name(req.agentId, "agent ID")
    db = await get_db()
    try:
        cursor = await db.execute("SELECT * FROM channels WHERE name = ?", (name,))
        if not await cursor.fetchone():
            raise HTTPException(404, f"Channel '{name}' not found")
        delete_cursor = await db.execute("DELETE FROM channel_members WHERE channel_name = ? AND agent_id = ?", (name, req.agentId))
        changed = delete_cursor.rowcount > 0
        if changed:
            await db.execute(
                "INSERT INTO messages (id, from_agent, channel, source, type, subject, body, timestamp) VALUES (?,?,?,?,?,?,?,?)",
                (f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}", "_system", name, "channel", "info", f"#{name}", f"{req.agentId} left the channel", int(time.time()*1000))
            )
        await db.commit()
        mem_c = await db.execute("SELECT agent_id FROM channel_members WHERE channel_name = ?", (name,))
        members = [r["agent_id"] for r in await mem_c.fetchall()]
        ws = await _get_ws(request)
        if ws and changed:
            await ws.broadcast("channel_membership", {"channel": name, "agentId": req.agentId, "action": "leave", "members": members})
        return {"ok": True, "members": members, "changed": changed}
    finally:
        await db.close()


@router.post("/channels/{name}/read")
async def mark_channel_read(name: str, request: Request):
    validate_name(name, "channel name")
    body = await request.json()
    agent_id = str(body.get("agentId") or "").strip()
    if not agent_id:
        raise HTTPException(400, "Need agentId")
    validate_name(agent_id, "agent ID")
    db = await get_db()
    try:
        member_cursor = await db.execute(
            "SELECT 1 FROM channel_members WHERE channel_name = ? AND agent_id = ?",
            (name, agent_id),
        )
        if not await member_cursor.fetchone():
            raise HTTPException(403, f'Agent "{agent_id}" is not a member of #{name}')
        now = _now()
        cursor = await db.execute(
            """
            SELECT id
            FROM messages
            WHERE channel = ? AND to_agent = ? AND source = 'channel'
            """,
            (name, agent_id),
        )
        rows = await cursor.fetchall()
        for row in rows:
            await db.execute(
                "INSERT OR IGNORE INTO read_receipts (message_id, agent_id, read_at) VALUES (?,?,?)",
                (row["id"], agent_id, now),
            )
        await db.commit()
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("channel_read", {"channel": name, "agentId": agent_id, "count": len(rows)})
        return {"ok": True, "channel": name, "agentId": agent_id, "read": len(rows)}
    finally:
        await db.close()


@router.post("/channels/{name}/send")
async def send_channel_message(name: str, req: ChannelMessage, request: Request):
    validate_name(name, "channel name")
    _reject_sender_truncated_body(req.body)
    db = await get_db()
    try:
        await _touch_agent(db, req.from_agent)

        # Verify membership
        cursor = await db.execute("SELECT 1 FROM channel_members WHERE channel_name = ? AND agent_id = ?", (name, req.from_agent))
        if not await cursor.fetchone():
            raise HTTPException(403, f"Agent '{req.from_agent}' is not a member of #{name}. Join first.")

        msg_id = f"{int(time.time()*1000)}-{uuid.uuid4().hex[:8]}"
        ts = int(time.time() * 1000)
        subject = f"#{name}: {req.body[:80]}"
        should_trigger = False if req.silent else req.trigger is not False

        mem_c = await db.execute("SELECT agent_id FROM channel_members WHERE channel_name = ?", (name,))
        members = [r["agent_id"] for r in await mem_c.fetchall()]
        recipients = []
        inbox_message_ids = {}
        suppressed_duplicates = []
        for member in members:
            if member == req.from_agent:
                continue
            if await _has_recent_direct_delivery_for_channel_fanout(
                db,
                from_agent=req.from_agent,
                recipient_id=member,
                message_type=req.type,
                body=req.body,
                timestamp_ms=ts,
            ):
                suppressed_duplicates.append(member)
                continue
            recipient_msg_id = f"{msg_id}-{member}"
            recipients.append(member)
            inbox_message_ids[member] = recipient_msg_id

        launchable_recipients = []
        not_started = []
        dispatch_recipients = [recipient_id for recipient_id in recipients if recipient_id != "dashboard"]
        # Channel fan-out is a SHARED surface: a single offline/non-startable member must not
        # silence the post for everyone (audit 2026-06-28 — the old code returned ok:False and
        # stored NOTHING when any member couldn't start live work). Always store the canonical
        # message + every member's inbox copy below; the preflight here only narrows WHICH live
        # members get woken now, and unreachable ones are surfaced in `notStarted` (they still
        # have the message waiting in their inbox). Mirrors the direct-send "stored even if not
        # live-woken" semantics.
        not_started = []
        if should_trigger and recipients:
            prefer_steer = (req.steer is not False) and not bool(req.queueIfBusy)
            allow_queue_busy = bool(req.queueIfBusy) or prefer_steer
            launchable_recipients, not_started = await _preflight_live_send_recipients(
                db,
                dispatch_recipients,
                allow_steer=prefer_steer,
                allow_queue_busy=allow_queue_busy,
            )
            # Only wake the members who can actually start; the rest are stored-only.
            dispatch_recipients = launchable_recipients

        # Channel message (canonical)
        await db.execute(
            "INSERT INTO messages (id, from_agent, channel, source, type, subject, body, priority, dispatch_requested, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (msg_id, req.from_agent, name, "channel", req.type, subject, req.body, req.priority or "normal", 1 if should_trigger else 0, ts)
        )

        # Deliver to each member's inbox (except sender)
        for member in members:
            if member != req.from_agent:
                recipient_msg_id = inbox_message_ids.get(member)
                if not recipient_msg_id:
                    continue
                await db.execute(
                    "INSERT INTO messages (id, from_agent, to_agent, channel, source, type, subject, body, priority, dispatch_requested, timestamp) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        recipient_msg_id, req.from_agent, member, name, "channel", req.type, subject,
                        req.body, req.priority or "normal", 1 if should_trigger and member != "dashboard" else 0, ts
                    )
                )

        dispatch_runs = []
        if should_trigger and dispatch_recipients:
            dispatch_runs = await _create_dispatch_runs(
                db,
                [recipient_id for recipient_id, _ in launchable_recipients],
                from_agent=req.from_agent,
                message_type=req.type,
                subject=subject,
                body=req.body,
                priority=req.priority or "normal",
                in_reply_to=None,
                dispatch_mode="start_if_possible",
                execution_mode="managed",
                requested_runtime=None,
                message_id=inbox_message_ids.get(recipients[0]) if len(recipients) == 1 else None,
                source_message_ids=inbox_message_ids,
                steer=prefer_steer,
                queue_if_busy=bool(req.queueIfBusy),
                require_reply=False,
            )
            dispatch_runs = await _finalize_dispatch_runs(db, dispatch_runs, launchable_recipients, not_started)
            # Send-time coldstart for COLD managed members (2026-07-02). Channel posts
            # previously created queued runs and relied entirely on the 180s queued-run
            # backstop to spawn workers (and before the backstop's coldstart-rescue existed,
            # those runs just FAILED — the "project-s-manager's broadcasts left targets available,
            # no answers" incident, #191). Mirror the direct-send path: spawn a managed-warm
            # worker NOW for each launchable member with no live wrapper child, so a channel
            # roll-call wakes a cold team in seconds, not minutes. The helper is idempotent
            # (pending/booting spawn_request short-circuits; unresolvable env returns False,
            # leaving the run queued for the backstop rescue as before).
            coldstart_settings = await _load_settings(db)
            for recipient_id, _exec_mode in launchable_recipients:
                agent_cursor = await db.execute("SELECT * FROM agents WHERE id = ?", (recipient_id,))
                agent_row = await agent_cursor.fetchone()
                if not agent_row:
                    continue
                if _normalize_session_mode(agent_row["session_mode"] or "resident") != "managed":
                    continue
                member_runtime = _normalize_runtime(agent_row["runtime"] or "")
                # Wrapper-child rows only exist for the channel-claim runtimes; for
                # pi/opencode (native RPC controllers inside the env bridge) the gate
                # below is permanently False, so coldstarting on it would duplicate-spawn
                # a LIVE worker on every channel post. Those runtimes spawn on claim,
                # same as the direct-send path.
                if member_runtime not in _CHANNEL_CLAIM_RUNTIMES:
                    continue
                if await _has_live_managed_wrapper_child(db, recipient_id):
                    continue
                await _coldstart_spawn_request_for_dispatch(
                    db,
                    recipient_id,
                    runtime=member_runtime,
                    settings=coldstart_settings,
                    requested_by=req.from_agent,
                )

        recipient_info = {}
        for recipient_id in recipients:
            info = await _get_recipient_info(db, recipient_id)
            if info:
                recipient_info[recipient_id] = {
                    "status": info["status"],
                    "unread": info["unread"],
                    "runtime": info["runtime"],
                    "machineId": info["machineId"],
                }

        await db.commit()
        # v0.4 C1/C7 — post-commit, and outside the websocket gate for the same reason as the direct
        # send. `members` was already loaded above, so the operator's membership is answered from
        # authoritative data with no extra query: this is the asymmetry the agreement table records
        # as allowed, where the browser has to fail closed and the server does not.
        notify_operator(
            "channel_message",
            {"channel": name, "from": req.from_agent, "body": req.body[:200]},
            channel_joined=("dashboard" in members),
        )
        ws = await _get_ws(request)
        if ws:
            await ws.broadcast("channel_message", {"channel": name, "from": req.from_agent, "body": req.body[:200]})
            for recipient_id in recipients:
                await ws.notify_agent(recipient_id, "new_message", {"from": req.from_agent, "subject": subject, "channel": name})
            for run in dispatch_runs:
                if run.get("steered"):
                    continue
                await ws.broadcast("dispatch_queued", {"runId": run["runId"], "targetAgentId": run["targetAgentId"]})
        # Wake up any listening members
        for member in members:
            if member != req.from_agent:
                _wake_agent(member)
        return {
            "ok": True,
            "messageId": msg_id,
            "members": members,
            "recipients": recipients,
            "suppressedDuplicates": suppressed_duplicates,
            "recipientStatus": recipient_info,
            "dispatchRuns": dispatch_runs,
            "notStarted": not_started,
        }
    finally:
        await db.close()


# ─── Settings ────────────────────────────────────────────────────────────────

@router.get("/settings")
async def get_settings(request: Request):
    db = await get_db()
    try:
        cursor = await db.execute("SELECT key, value FROM settings")
        saved = {}
        for row in await cursor.fetchall():
            try:
                saved[row["key"]] = json.loads(row["value"])
            except Exception:
                saved[row["key"]] = row["value"]
        return {**DEFAULT_SETTINGS, **saved}
    finally:
        await db.close()


# Per-key server-side floors for settings consumed server-side that would break behavior at
# zero/negative (audit 2026-06-28 — PUT /settings previously accepted ANY value for a known
# key; the min/max in the dashboards were advisory only, so a raw API/MCP caller could set e.g.
# max_shared_size_mb=0 and zero out all uploads). Keys not listed are merely floored at 0.
_SETTINGS_MIN = {
    "max_shared_size_mb": 1,
    "dashboard_refresh_seconds": 5,
    "agent_liveness_seconds": 10,
    "environment_offline_seconds": 10,
    "resident_lease_seconds": 10,
    "max_messages_per_agent": 1,
    "retention_days": 1,
    # 0 is meaningful (= every reminder full); listed for documentation only —
    # unlisted numeric keys are floored at 0 anyway.
    "reply_reminder_full_every": 0,
}


@router.put("/settings")
async def update_settings(request: Request):
    body = await request.json()
    db = await get_db()
    try:
        for key, value in body.items():
            if key not in DEFAULT_SETTINGS:
                continue
            default = DEFAULT_SETTINGS[key]
            # Validate/clamp numeric settings (bool first — bool is a subclass of int).
            if isinstance(default, bool):
                # Bughunt 2026-07-03: a raw API/MCP caller sending the STRING "false"
                # got bool("false")==True (any non-empty string is truthy) — silently
                # flipping a boolean setting on. Only accept an actual JSON bool; also
                # accept the case-insensitive "true"/"false" strings a form might send.
                if isinstance(value, bool):
                    pass
                elif isinstance(value, str) and value.strip().lower() in ("true", "false"):
                    value = value.strip().lower() == "true"
                else:
                    continue  # reject anything ambiguous for a bool setting
            elif isinstance(default, (int, float)) and not isinstance(value, bool):
                try:
                    num = float(value)
                except (TypeError, ValueError):
                    continue  # reject non-numeric for a numeric setting
                # Reject NaN AND ±inf (bughunt 2026-07-03: a JSON `1e999` literal parses
                # to float('inf'); the old `num != num` NaN guard missed it, and int(inf)
                # then raised OverflowError → HTTP 500).
                if not math.isfinite(num):
                    continue
                num = max(num, float(_SETTINGS_MIN.get(key, 0)))
                value = int(num) if isinstance(default, int) else num
            elif key.endswith("_model"):
                # THE THIRD MODEL INGRESS, and the one with the longest fuse. `managed_*_model`
                # settings are substituted into a spawn AFTER Pydantic has validated the request
                # (see create_spawn_request), and `_apply_managed_runtime_defaults` writes them onto
                # agents and spawn_specs — so a malformed value set here reaches a runtime CLI for
                # every future managed spawn of that runtime, with no request to trace it back to.
                #
                # Same shape rule as the request models, so there is one definition of "that is not
                # a model name" rather than three that can drift.
                #
                # Raises rather than the `continue` the numeric branches use: a silently ignored
                # numeric clamps to something sane, but silently ignoring this would leave the
                # operator believing they had changed the fleet's model. Reporting success for work
                # not done is the failure this repo keeps paying for.
                try:
                    value = validate_model_shape(value) or ""
                except ValueError as exc:
                    raise HTTPException(400, f'Setting "{key}": {exc}') from exc
            await db.execute(
                "INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)",
                (key, json.dumps(value))
            )
        _invalidate_settings_cache()
        settings = await _load_settings(db)
        if any(str(key).startswith("managed_") for key in body.keys()):
            await _apply_managed_runtime_defaults(db, settings)
        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("settings_updated")
        return await get_settings(request)
    finally:
        await db.close()


# ─── Stats ───────────────────────────────────────────────────────────────────

@router.get("/stats")
async def get_stats(request: Request):
    db = await get_db()
    try:
        # Read-path-write fix (2026-06-29): _repair_unusable_active_runs scanned the runs table on
        # every poll of this stats endpoint. It already runs in the 60s reconcile loop AND on every
        # GET /agents poll (the constantly-polled live roster), so the copy here was redundant
        # write-txn contention — removed so /stats is a pure read.
        agents_c = await db.execute("SELECT COUNT(*) FROM agents")
        agents = (await agents_c.fetchone())[0]

        environments_c = await db.execute("SELECT COUNT(*) FROM environments WHERE status != 'forgotten'")
        environments = (await environments_c.fetchone())[0]

        spawn_c = await db.execute("SELECT status, COUNT(*) as cnt FROM spawn_requests GROUP BY status")
        spawn_by_status = {row["status"]: row["cnt"] for row in await spawn_c.fetchall()}

        sessions_c = await db.execute("SELECT COUNT(*) FROM agent_sessions WHERE status IN ('starting','running')")
        active_sessions = (await sessions_c.fetchone())[0]

        total_c = await db.execute("SELECT COUNT(*) FROM messages WHERE source = 'direct'")
        total = (await total_c.fetchone())[0]

        # Unread direct inbox messages for currently registered agents only
        unread_c = await db.execute(
            """
            SELECT COUNT(*)
            FROM messages m
            JOIN agents a ON a.id = m.to_agent
            LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = m.to_agent
            WHERE m.to_agent IS NOT NULL AND m.source = 'direct' AND r.message_id IS NULL
            """
        )
        unread = (await unread_c.fetchone())[0]

        channel_unread_c = await db.execute(
            """
            SELECT COUNT(*)
            FROM messages m
            JOIN agents a ON a.id = m.to_agent
            LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = m.to_agent
            WHERE m.to_agent IS NOT NULL AND m.source = 'channel' AND r.message_id IS NULL
            """
        )
        channel_unread = (await channel_unread_c.fetchone())[0]

        orphan_unread_c = await db.execute(
            """
            SELECT COUNT(*)
            FROM messages m
            LEFT JOIN agents a ON a.id = m.to_agent
            LEFT JOIN read_receipts r ON m.id = r.message_id AND r.agent_id = m.to_agent
            WHERE m.to_agent IS NOT NULL AND a.id IS NULL AND r.message_id IS NULL
            """
        )
        orphan_unread = (await orphan_unread_c.fetchone())[0]

        # Today
        today_start = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d"), "%Y-%m-%d")) * 1000)
        today_c = await db.execute("SELECT COUNT(*) FROM messages WHERE timestamp >= ?", (today_start,))
        today = (await today_c.fetchone())[0]
        since_24h_ms = int((time.time() - 24 * 60 * 60) * 1000)
        since_24h_iso = _iso_from_ms(since_24h_ms)
        direct_24h_c = await db.execute(
            "SELECT COUNT(*) FROM messages WHERE source = 'direct' AND timestamp >= ?",
            (since_24h_ms,),
        )
        direct_24h = (await direct_24h_c.fetchone())[0]
        channel_24h_c = await db.execute(
            "SELECT COUNT(*) FROM messages WHERE source = 'channel' AND to_agent IS NULL AND timestamp >= ?",
            (since_24h_ms,),
        )
        channel_24h = (await channel_24h_c.fetchone())[0]
        active_pairs_c = await db.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT
                    CASE WHEN from_agent < to_agent THEN from_agent ELSE to_agent END AS a,
                    CASE WHEN from_agent < to_agent THEN to_agent ELSE from_agent END AS b
                FROM messages
                WHERE source = 'direct'
                  AND to_agent IS NOT NULL
                  AND timestamp >= ?
                GROUP BY a, b
            )
            """,
            (since_24h_ms,),
        )
        active_pairs_24h = (await active_pairs_c.fetchone())[0]
        run_failures_24h_c = await db.execute(
            "SELECT COUNT(*) FROM dispatch_runs WHERE status IN ('failed','cancelled') AND COALESCE(finished_at, requested_at) >= ?",
            (since_24h_iso,),
        )
        run_failures_24h = (await run_failures_24h_c.fetchone())[0]
        failed_spawns_24h_c = await db.execute(
            "SELECT COUNT(*) FROM spawn_requests WHERE status = 'failed' AND updated_at >= ?",
            (since_24h_iso,),
        )
        failed_spawns_24h = (await failed_spawns_24h_c.fetchone())[0]
        completed_runs_24h_c = await db.execute(
            "SELECT COUNT(*) FROM dispatch_runs WHERE status = 'completed' AND COALESCE(finished_at, requested_at) >= ?",
            (since_24h_iso,),
        )
        completed_runs_24h = (await completed_runs_24h_c.fetchone())[0]

        # By type
        type_c = await db.execute("SELECT type, COUNT(*) as cnt FROM messages WHERE source = 'direct' GROUP BY type")
        by_type = {row["type"]: row["cnt"] for row in await type_c.fetchall()}

        # By agent
        agent_c = await db.execute("SELECT to_agent, COUNT(*) as cnt FROM messages WHERE to_agent IS NOT NULL GROUP BY to_agent")
        by_agent = {row["to_agent"]: row["cnt"] for row in await agent_c.fetchall()}

        # Shared
        shared_c = await db.execute("SELECT COUNT(*) as cnt, COALESCE(SUM(size),0) as total_size FROM shared_artifacts")
        shared_row = await shared_c.fetchone()

        dispatch_c = await db.execute(
            """
            SELECT status, COUNT(*) as cnt
            FROM dispatch_runs
            GROUP BY status
            """
        )
        dispatch_by_status = {row["status"]: row["cnt"] for row in await dispatch_c.fetchall()}
        reply_pending_c = await db.execute(
            """
            SELECT COUNT(*)
            FROM dispatch_runs
            WHERE require_reply = 1
              AND status IN ('completed', 'failed', 'cancelled')
              AND COALESCE(result_message_id, '') = ''
              AND NOT (
                  runtime = 'claude-code'
                  AND status = 'completed'
                  AND COALESCE(summary, '') LIKE 'Delivered to Claude resident session%'
              )
            """
        )
        reply_pending = (await reply_pending_c.fetchone())[0]

        return {
            "agents": agents,
            "environments": environments,
            "spawn_requests_total": sum(spawn_by_status.values()),
            "spawn_requests_by_status": spawn_by_status,
            "active_sessions": active_sessions,
            "total_messages": total,
            "unread_messages": unread,
            "channel_unread_messages": channel_unread,
            "orphan_unread_messages": orphan_unread,
            "messages_today": today,
            "direct_messages_24h": direct_24h,
            "channel_posts_24h": channel_24h,
            "active_dm_pairs_24h": active_pairs_24h,
            "run_failures_24h": run_failures_24h,
            "failed_spawns_24h": failed_spawns_24h,
            "completed_runs_24h": completed_runs_24h,
            "messages_by_type": by_type,
            "messages_by_agent": by_agent,
            "shared_files": shared_row["cnt"],
            "shared_size_bytes": shared_row["total_size"],
            "shared_size_mb": round(shared_row["total_size"] / 1048576, 2),
            "dispatch_runs_total": sum(dispatch_by_status.values()),
            "dispatch_runs_by_status": dispatch_by_status,
            "dispatch_reply_pending": reply_pending,
        }
    finally:
        await db.close()


@router.get("/analytics")
async def get_analytics(request: Request, analytics_range: str = Query("hour", alias="range", pattern="^(hour|day|month|all)$")):
    selected_range = analytics_range
    db = await get_db()
    try:
        settings = await _load_settings(db)
        now_s = int(time.time())
        message_where = """
          (
            (source = 'direct' AND to_agent IS NOT NULL)
            OR (source = 'channel' AND to_agent IS NULL)
          )
        """

        async def count_messages_between(start_ms: int, end_ms: int) -> int:
            cursor = await db.execute(
                f"SELECT COUNT(*) FROM messages WHERE {message_where} AND timestamp >= ? AND timestamp < ?",
                (start_ms, end_ms),
            )
            return int((await cursor.fetchone())[0])

        hourly = []
        hour_start = (now_s // 3600) * 3600
        for i in range(23, -1, -1):
            start_s = hour_start - i * 3600
            hourly.append({
                "label": time.strftime("%H:00", time.localtime(start_s)),
                "start": _iso_from_ms(start_s * 1000),
                "count": await count_messages_between(start_s * 1000, (start_s + 3600) * 1000),
            })

        daily = []
        today_struct = time.localtime(now_s)
        today_start_s = int(time.mktime(time.strptime(time.strftime("%Y-%m-%d", today_struct), "%Y-%m-%d")))
        for i in range(29, -1, -1):
            start_s = today_start_s - i * 86400
            daily.append({
                "label": time.strftime("%m-%d", time.localtime(start_s)),
                "start": _iso_from_ms(start_s * 1000),
                "count": await count_messages_between(start_s * 1000, (start_s + 86400) * 1000),
            })

        monthly = []
        year = today_struct.tm_year
        month = today_struct.tm_mon
        for i in range(11, -1, -1):
            m = month - i
            y = year
            while m <= 0:
                m += 12
                y -= 1
            next_m = m + 1
            next_y = y
            if next_m > 12:
                next_m = 1
                next_y += 1
            start_s = int(time.mktime((y, m, 1, 0, 0, 0, 0, 0, -1)))
            end_s = int(time.mktime((next_y, next_m, 1, 0, 0, 0, 0, 0, -1)))
            monthly.append({
                "label": f"{y}-{m:02d}",
                "start": _iso_from_ms(start_s * 1000),
                "count": await count_messages_between(start_s * 1000, end_s * 1000),
            })

        all_time_c = await db.execute(
            f"""
            SELECT strftime('%Y-%m', datetime(timestamp / 1000, 'unixepoch')) AS bucket,
                   MIN(timestamp) AS start_ms,
                   COUNT(*) AS cnt
            FROM messages
            WHERE {message_where}
            GROUP BY bucket
            ORDER BY bucket ASC
            """
        )
        all_time = [
            {"label": row["bucket"] or "unknown", "start": _iso_from_ms(int(row["start_ms"] or 0)), "count": int(row["cnt"] or 0)}
            for row in await all_time_c.fetchall()
        ]

        since_s_by_range = {
            "hour": now_s - 24 * 3600,
            "day": now_s - 30 * 86400,
            "month": now_s - 366 * 86400,
        }
        since_s = since_s_by_range.get(selected_range)
        run_where = ""
        run_params: tuple[Any, ...] = ()
        spawn_where = ""
        spawn_params: tuple[Any, ...] = ()
        message_count_where = message_where
        message_count_params: tuple[Any, ...] = ()
        if since_s is not None:
            since_iso = _iso_from_ms(since_s * 1000)
            since_ms = since_s * 1000
            run_where = "WHERE COALESCE(finished_at, requested_at) >= ?"
            run_params = (since_iso,)
            spawn_where = "WHERE updated_at >= ?"
            spawn_params = (since_iso,)
            message_count_where = f"{message_where} AND timestamp >= ?"
            message_count_params = (since_ms,)

        status_c = await db.execute(
            f"SELECT status, COUNT(*) as cnt FROM dispatch_runs {run_where} GROUP BY status",
            run_params,
        )
        runs_by_status = {row["status"]: row["cnt"] for row in await status_c.fetchall()}
        message_total_c = await db.execute(
            f"SELECT COUNT(*) FROM messages WHERE {message_count_where}",
            message_count_params,
        )
        message_total = int((await message_total_c.fetchone())[0])
        spawn_status_c = await db.execute(
            f"SELECT status, COUNT(*) as cnt FROM spawn_requests {spawn_where} GROUP BY status",
            spawn_params,
        )
        spawns_by_status = {row["status"]: row["cnt"] for row in await spawn_status_c.fetchall()}

        agents_c = await db.execute("SELECT * FROM agents")
        agent_rows = await agents_c.fetchall()
        live_agents = 0
        online_agents = 0
        working_agents = 0
        for row in agent_rows:
            mode = _agent_wake_mode(row)
            if mode != "message-only" and mode != "disabled":
                live_agents += 1
            status = await _compute_agent_status(row, db)
            if not status.startswith("offline") and not status.startswith("stale"):
                online_agents += 1
            if status.startswith("working"):
                working_agents += 1

        # N9 (bug-hunt 2026-07-31): this counted STORED status and the card it feeds claims
        # "bridges reachable right now". Nothing ages an environment — every `UPDATE environments`
        # writer is a registration, an explicit disable, or a `last_seen` bump — so a bridge that
        # died uncleanly kept `status='online'` forever and was counted as reachable indefinitely.
        # That is the same false green `aify-doctor`'s env-bridge check exists to prevent (756f3a5),
        # surviving in the surface the operator actually watches. Derive it like every other reader:
        # `_environment_effective_status` IS the liveness truth, and the three sibling cards in this
        # grid were already derived — this was the only raw one.
        env_offline_seconds = max(30, int(settings.get("environment_offline_seconds", 90) or 90))
        env_rows_c = await db.execute("SELECT status, last_seen FROM environments")
        online_environments = sum(
            1
            for env_row in await env_rows_c.fetchall()
            if _environment_effective_status(env_row, offline_seconds=env_offline_seconds)
            in _ENVIRONMENT_HEARTBEAT_STATUSES
        )

        # ── Fleet operational analytics (2026-06-17 round: "real analytics") ──
        # Everything below is additive; all run-time math uses julianday() on the ISO TEXT
        # run columns (never epoch arithmetic on those) and is windowed by `run_where`.
        from datetime import datetime as _dt

        def _iso_to_epoch(value: Any) -> float | None:
            try:
                return _dt.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
            except Exception:
                return None

        # Dispatch success rate over the window (completed vs. completed+failed+cancelled).
        runs_completed_n = int(runs_by_status.get("completed", 0))
        runs_failed_n = int(runs_by_status.get("failed", 0)) + int(runs_by_status.get("cancelled", 0))
        runs_finished_n = runs_completed_n + runs_failed_n
        success_rate = round((runs_completed_n / runs_finished_n) * 100, 1) if runs_finished_n else None

        # Open + overdue reply contracts fleet-wide (NOT windowed — what's outstanding right now).
        # Overdue = an unanswered required reply whose run was requested more than 30 min ago.
        contracts_c = await db.execute(
            """
            SELECT requested_at FROM dispatch_runs
            WHERE require_reply = 1
              AND status IN ('queued', 'claimed', 'running', 'delivered')
              AND COALESCE(result_message_id, '') = ''
            """
        )
        contract_rows = await contracts_c.fetchall()
        open_reply_contracts = len(contract_rows)
        overdue_cut = now_s - 30 * 60
        overdue_reply_contracts = sum(
            1 for r in contract_rows
            if (_iso_to_epoch(r["requested_at"]) or now_s) < overdue_cut
        )

        # Fleet median reply latency (completed required-reply runs in window), minutes.
        _extra = "status = 'completed' AND require_reply = 1 AND requested_at IS NOT NULL AND finished_at IS NOT NULL"
        reply_where = (f"{run_where} AND {_extra}") if run_where else f"WHERE {_extra}"
        reply_c = await db.execute(
            f"SELECT (julianday(finished_at) - julianday(requested_at)) * 1440 AS mins FROM dispatch_runs {reply_where}",
            run_params,
        )
        reply_mins = sorted(float(r["mins"]) for r in await reply_c.fetchall() if r["mins"] is not None and float(r["mins"]) >= 0)
        fleet_median_reply = round(reply_mins[len(reply_mins) // 2], 1) if reply_mins else None

        # Dispatch outcomes over time — last 14 days, completed vs. failed (stacked), zero-filled.
        outcomes = {}
        out_c = await db.execute(
            """
            SELECT date(COALESCE(finished_at, requested_at)) AS day,
                   SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                   SUM(CASE WHEN status IN ('failed', 'cancelled') THEN 1 ELSE 0 END) AS failed
            FROM dispatch_runs
            WHERE julianday(COALESCE(finished_at, requested_at)) > julianday('now') - 14
            GROUP BY day
            """
        )
        for row in await out_c.fetchall():
            if row["day"]:
                outcomes[str(row["day"])] = {"completed": int(row["completed"] or 0), "failed": int(row["failed"] or 0)}
        out_day_rows = await (await db.execute(
            "SELECT date('now', '-' || value || ' days') AS day FROM "
            "(SELECT 0 AS value UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 "
            "UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9 "
            "UNION SELECT 10 UNION SELECT 11 UNION SELECT 12 UNION SELECT 13) ORDER BY day"
        )).fetchall()
        dispatch_outcomes = [
            {"date": str(r["day"]), **outcomes.get(str(r["day"]), {"completed": 0, "failed": 0})}
            for r in out_day_rows
        ]

        # Agent leaderboard — top dispatch targets in the window, with per-agent success rate.
        leader_c = await db.execute(
            f"""
            SELECT target_agent AS agent,
                   SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                   SUM(CASE WHEN status IN ('failed', 'cancelled') THEN 1 ELSE 0 END) AS failed,
                   COUNT(*) AS total
            FROM dispatch_runs
            {run_where}
            GROUP BY target_agent
            ORDER BY completed DESC, total DESC
            LIMIT 10
            """,
            run_params,
        )
        agent_leaderboard = []
        for row in await leader_c.fetchall():
            if not row["agent"]:
                continue
            comp = int(row["completed"] or 0)
            fail = int(row["failed"] or 0)
            fin = comp + fail
            agent_leaderboard.append({
                "agent": row["agent"],
                "completed": comp,
                "failed": fail,
                "total": int(row["total"] or 0),
                "successRate": round((comp / fin) * 100, 1) if fin else None,
            })

        # Busiest channels — channel-message volume in the window.
        chan_where = "source = 'channel' AND channel IS NOT NULL AND TRIM(channel) != ''"
        chan_params: tuple[Any, ...] = ()
        if since_s is not None:
            chan_where += " AND timestamp >= ?"
            chan_params = (since_s * 1000,)
        chan_c = await db.execute(
            f"SELECT channel, COUNT(*) AS cnt FROM messages WHERE {chan_where} GROUP BY channel ORDER BY cnt DESC LIMIT 8",
            chan_params,
        )
        busiest_channels = [
            {"channel": row["channel"], "count": int(row["cnt"] or 0)}
            for row in await chan_c.fetchall()
        ]

        # Failure reasons — failed/cancelled runs grouped by (truncated) error text, in window.
        fail_extra = "status IN ('failed', 'cancelled')"
        fail_where = (f"{run_where} AND {fail_extra}") if run_where else f"WHERE {fail_extra}"
        fail_c = await db.execute(
            f"""
            SELECT COALESCE(NULLIF(TRIM(error_text), ''), '(no error text recorded)') AS reason, COUNT(*) AS cnt
            FROM dispatch_runs
            {fail_where}
            GROUP BY reason
            ORDER BY cnt DESC
            LIMIT 8
            """,
            run_params,
        )
        failure_reasons = [
            {"reason": str(row["reason"] or "")[:120], "count": int(row["cnt"] or 0)}
            for row in await fail_c.fetchall()
        ]

        return {
            "ok": True,
            "messagesPerHour": hourly,
            "messagesPerDay": daily,
            "messagesPerMonth": monthly,
            "messagesPerAllTime": all_time,
            "range": selected_range,
            "rangeLabel": {"hour": "last 24 hours", "day": "last 30 days", "month": "last 12 months", "all": "all time"}[selected_range],
            "messageTotal": message_total,
            "runsByStatus": runs_by_status,
            "runTotal": sum(runs_by_status.values()),
            "spawnRequestsByStatus": spawns_by_status,
            "spawnRequestTotal": sum(spawns_by_status.values()),
            "liveAgents": live_agents,
            "onlineAgents": online_agents,
            "workingAgents": working_agents,
            "onlineEnvironments": online_environments,
            "successRate": success_rate,
            "runsCompleted": runs_completed_n,
            "runsFailed": runs_failed_n,
            "openReplyContracts": open_reply_contracts,
            "overdueReplyContracts": overdue_reply_contracts,
            "fleetMedianReplyMinutes": fleet_median_reply,
            "dispatchOutcomes": dispatch_outcomes,
            "agentLeaderboard": agent_leaderboard,
            "busiestChannels": busiest_channels,
            "failureReasons": failure_reasons,
        }
    finally:
        await db.close()


@router.get("/analytics/agent/{agent_id}")
async def get_agent_analytics(agent_id: str, request: Request):
    """Per-agent chat analytics (additive — leaves GET /analytics untouched).

    All counts are over the agent's DIRECT messages (source='direct'). Returns:
      - messageTotal           total direct messages to/from the agent
      - messagesPerHourOfDay   24 buckets keyed on hour-of-day (UTC)
      - byPeer                 direct message counts grouped by the other party
      - workingMinutes         minutes the agent spent as a dispatch target

    PITFALL honored: messages.timestamp is epoch-ms INTEGER but
    dispatch_runs.{started,finished}_at are ISO TEXT — working-minutes uses
    julianday() on the run columns (never epoch arithmetic), NULL-guards both
    run timestamps, and clamps the result >= 0.
    """
    db = await get_db()
    try:
        direct_where = "source = 'direct' AND (from_agent = ? OR to_agent = ?)"

        total_c = await db.execute(
            f"SELECT COUNT(*) FROM messages WHERE {direct_where}",
            (agent_id, agent_id),
        )
        message_total = int((await total_c.fetchone())[0])

        # Hour-of-day histogram (UTC) — 0..23, zero-filled.
        hour_counts = {h: 0 for h in range(24)}
        hod_c = await db.execute(
            f"""
            SELECT CAST(strftime('%H', datetime(timestamp / 1000, 'unixepoch')) AS INTEGER) AS hour,
                   COUNT(*) AS cnt
            FROM messages
            WHERE {direct_where}
            GROUP BY hour
            """,
            (agent_id, agent_id),
        )
        for row in await hod_c.fetchall():
            h = row["hour"]
            if h is not None and 0 <= int(h) <= 23:
                hour_counts[int(h)] = int(row["cnt"] or 0)
        messages_per_hour_of_day = [
            {"hour": h, "count": hour_counts[h]} for h in range(24)
        ]

        # Per-peer counts: the other party on each direct message.
        peer_c = await db.execute(
            f"""
            SELECT CASE WHEN from_agent = ? THEN to_agent ELSE from_agent END AS peer,
                   COUNT(*) AS cnt
            FROM messages
            WHERE {direct_where}
            GROUP BY peer
            ORDER BY cnt DESC, peer ASC
            """,
            (agent_id, agent_id, agent_id),
        )
        by_peer = [
            {"peer": row["peer"], "count": int(row["cnt"] or 0)}
            for row in await peer_c.fetchall()
            if row["peer"] is not None
        ]

        # Working minutes from dispatch_runs where this agent is the target.
        # julianday() gives fractional days; *1440 -> minutes. Guard NULL run
        # timestamps and clamp the sum >= 0. Work-start proxy = COALESCE(started_at,
        # claimed_at): production runs go queued→claimed→completed and almost never
        # populate started_at, so the old `started_at IS NOT NULL` gate made this 0
        # for every agent (operator-reported "work amount is 0 for all agents",
        # 2026-06-19). Same fix as the /analytics/pulse working-minutes query.
        work_c = await db.execute(
            """
            SELECT COALESCE(SUM(MAX(0, (julianday(finished_at) - julianday(COALESCE(started_at, claimed_at))) * 1440)), 0)
            FROM dispatch_runs
            WHERE target_agent = ?
              AND COALESCE(started_at, claimed_at) IS NOT NULL
              AND finished_at IS NOT NULL
              AND (julianday(finished_at) - julianday(COALESCE(started_at, claimed_at))) * 86400 <= ?
            """,
            (agent_id, WORKED_SPAN_CEILING_SECONDS),
        )
        working_minutes_raw = (await work_c.fetchone())[0]
        working_minutes = max(0.0, float(working_minutes_raw or 0))

        # ── 2026-06-12 revamp (operator: "really bad stats, not that useful") ──
        # Operationally meaningful additions; everything above is kept for
        # back-compat. All run-time comparisons use julianday() (ISO TEXT-safe).

        sent_c = await db.execute(
            "SELECT COUNT(*) FROM messages WHERE source = 'direct' AND from_agent = ?",
            (agent_id,),
        )
        messages_sent = int((await sent_c.fetchone())[0])
        messages_received = max(0, message_total - messages_sent)

        # Daily in/out activity, last 14 days, zero-filled (UTC days).
        daily = {}
        daily_c = await db.execute(
            """
            SELECT date(timestamp / 1000, 'unixepoch') AS day,
                   SUM(CASE WHEN from_agent = ? THEN 1 ELSE 0 END) AS sent,
                   SUM(CASE WHEN to_agent = ? THEN 1 ELSE 0 END) AS received
            FROM messages
            WHERE source = 'direct' AND (from_agent = ? OR to_agent = ?)
              AND timestamp / 1000 >= CAST(strftime('%s', 'now', '-14 days') AS INTEGER)
            GROUP BY day
            """,
            (agent_id, agent_id, agent_id, agent_id),
        )
        for row in await daily_c.fetchall():
            if row["day"]:
                daily[str(row["day"])] = {
                    "sent": int(row["sent"] or 0),
                    "received": int(row["received"] or 0),
                }
        day_rows = await (await db.execute(
            "SELECT date('now', '-' || value || ' days') AS day FROM "
            "(SELECT 0 AS value UNION SELECT 1 UNION SELECT 2 UNION SELECT 3 UNION SELECT 4 "
            "UNION SELECT 5 UNION SELECT 6 UNION SELECT 7 UNION SELECT 8 UNION SELECT 9 "
            "UNION SELECT 10 UNION SELECT 11 UNION SELECT 12 UNION SELECT 13) ORDER BY day"
        )).fetchall()
        daily_activity = [
            {"date": str(r["day"]), **daily.get(str(r["day"]), {"sent": 0, "received": 0})}
            for r in day_rows
        ]

        # Dispatch runs targeting this agent, last 7 days.
        runs_c = await db.execute(
            """
            SELECT status, require_reply, requested_at, started_at, finished_at, subject
            FROM dispatch_runs
            WHERE target_agent = ?
              AND dispatch_mode != 'audit'
              AND julianday(requested_at) > julianday('now') - 7
            """,
            (agent_id,),
        )
        runs = await runs_c.fetchall()
        runs_completed = sum(1 for r in runs if str(r["status"] or "") == "completed")
        runs_failed = sum(1 for r in runs if str(r["status"] or "") in ("failed", "cancelled"))
        runs_open = sum(1 for r in runs if str(r["status"] or "") in ("queued", "claimed", "running", "delivered"))
        last_failed_subject = next(
            (str(r["subject"] or "") for r in sorted(runs, key=lambda r: str(r["requested_at"] or ""), reverse=True)
             if str(r["status"] or "") in ("failed", "cancelled")),
            "",
        )

        def _run_minutes(row, start_col):
            try:
                s = str(row[start_col] or "")
                f = str(row["finished_at"] or "")
                if not s or not f:
                    return None
                from datetime import datetime as _dt
                sv = _dt.fromisoformat(s.replace("Z", "+00:00"))
                fv = _dt.fromisoformat(f.replace("Z", "+00:00"))
                m = (fv - sv).total_seconds() / 60.0
                return m if m >= 0 else None
            except Exception:
                return None

        run_durations = sorted(
            m for m in (_run_minutes(r, "started_at") for r in runs if str(r["status"] or "") == "completed")
            if m is not None
        )
        avg_run_minutes = (sum(run_durations) / len(run_durations)) if run_durations else 0.0
        # Reply latency: request arrival → reply landing, rr=1 completed runs only —
        # "how fast does this agent answer".
        reply_latencies = sorted(
            m for m in (
                _run_minutes(r, "requested_at")
                for r in runs
                if str(r["status"] or "") == "completed" and int(r["require_reply"] or 0) == 1
            )
            if m is not None
        )
        median_reply_minutes = (
            reply_latencies[len(reply_latencies) // 2] if reply_latencies else 0.0
        )

        # Open reply contracts RIGHT NOW (not windowed) — what the agent still owes.
        owed_c = await db.execute(
            """
            SELECT COUNT(*) FROM dispatch_runs
            WHERE target_agent = ? AND require_reply = 1
              AND status IN ('queued', 'claimed', 'running', 'delivered')
              AND COALESCE(result_message_id, '') = ''
            """,
            (agent_id,),
        )
        open_contracts = int((await owed_c.fetchone())[0])

        return {
            "ok": True,
            "agentId": agent_id,
            "messageTotal": message_total,
            "messagesPerHourOfDay": messages_per_hour_of_day,
            "byPeer": by_peer,
            "workingMinutes": working_minutes,
            "messagesSent": messages_sent,
            "messagesReceived": messages_received,
            "dailyActivity": daily_activity,
            "runs7d": {
                "completed": runs_completed,
                "failed": runs_failed,
                "open": runs_open,
                "lastFailedSubject": last_failed_subject,
            },
            "avgRunMinutes7d": round(avg_run_minutes, 1),
            "medianReplyMinutes7d": round(median_reply_minutes, 1),
            "openContracts": open_contracts,
        }
    finally:
        await db.close()


@router.get("/analytics/pulse")
async def get_analytics_pulse(request: Request, window_minutes: int = Query(60, ge=5, le=1440)):
    """Fleet 'pulse' for the Chat landing dashboard — a glanceable, window-scoped
    (5min .. 24h) view of comms performance + a board of online agents.

    Returns message rate, fleet working-utilization (working agent-minutes over
    available online agent-minutes in the window), open/overdue reply contracts,
    and per online agent: status, last-worked, currently-working, and in-window
    message + working-minute activity. All run-time math uses julianday() on the
    ISO TEXT run columns (never epoch arithmetic), NULL-guarded and clamped >= 0.
    """
    db = await get_db()
    try:
        from datetime import datetime as _dt
        settings = await _load_settings(db)
        now_s = int(time.time())
        win_s = now_s - window_minutes * 60
        win_ms = win_s * 1000
        now_iso = _iso_from_ms(now_s * 1000)
        win_iso = _iso_from_ms(win_ms)

        def _ep(value):
            try:
                return _dt.fromisoformat(str(value or "").replace("Z", "+00:00")).timestamp()
            except Exception:
                return None

        # Messages in window (direct + channel, same filter as GET /analytics).
        msg_where = "((source='direct' AND to_agent IS NOT NULL) OR (source='channel' AND to_agent IS NULL))"
        mc = await db.execute(f"SELECT COUNT(*) FROM messages WHERE {msg_where} AND timestamp >= ?", (win_ms,))
        msg_count = int((await mc.fetchone())[0])
        per_hour = round(msg_count / (window_minutes / 60.0), 1) if window_minutes else 0.0

        # Per-agent direct-message counts in window (credit both parties).
        mpa = await db.execute(
            "SELECT agent, COUNT(*) c FROM ("
            " SELECT from_agent AS agent FROM messages WHERE source='direct' AND timestamp >= ?"
            " UNION ALL"
            " SELECT to_agent AS agent FROM messages WHERE source='direct' AND to_agent IS NOT NULL AND timestamp >= ?"
            ") GROUP BY agent",
            (win_ms, win_ms),
        )
        msgs_by_agent = {r["agent"]: int(r["c"] or 0) for r in await mpa.fetchall() if r["agent"]}

        # Working minutes per agent = clamped overlap of each run with the window.
        # Work-start proxy = COALESCE(started_at, claimed_at): production dispatch runs go
        # queued→claimed→completed and almost never populate started_at, so gating on
        # started_at IS NOT NULL left working_min empty for every agent → Utilization stuck
        # at 0 forever (operator-reported 2026-06-19). claimed_at is the moment the worker
        # took the run, which is the correct work-start signal. Same COALESCE convention as
        # the Runs queries (lines ~2167/2190).
        runs_c = await db.execute(
            "SELECT target_agent, started_at, claimed_at, finished_at FROM dispatch_runs "
            "WHERE COALESCE(started_at, claimed_at) IS NOT NULL "
            "AND julianday(COALESCE(finished_at, ?)) >= julianday(?)",
            (now_iso, win_iso),
        )
        working_min = {}
        for r in await runs_c.fetchall():
            a = r["target_agent"]
            if not a:
                continue
            s = _ep(r["started_at"] or r["claimed_at"])
            f = _ep(r["finished_at"]) if r["finished_at"] else now_s
            if s is None:
                continue
            if f <= s:
                continue  # negative/zero span (clock skew or late-backfilled claimed_at) → no work; parity with the per-agent MAX(0,...)
            # Skip reaped/stuck runs: their claimed→finished span is non-work and would
            # otherwise add the whole window as "working". Applies to OPEN runs too
            # (2026-07-02 screenshot incident): a `delivered` run whose worker died is a
            # legitimately-open reply contract (reminders recover it), but its ever-growing
            # span is not work. The ceiling must never be SMALLER than the window, or a
            # genuine long run (a 5h task viewed in the 12h/24h pulse) would be dropped as
            # if it were a reaped orphan (review 2026-07-03). overlap already clamps the
            # contribution to the in-window slice; this only discards spans that exceed both.
            if (f - s) > max(WORKED_SPAN_CEILING_SECONDS, window_minutes * 60):
                continue
            overlap = min(f, now_s) - max(s, win_s)
            if overlap > 0:
                working_min[a] = working_min.get(a, 0.0) + overlap / 60.0

        # Last-worked + currently-working across ALL runs (not just the window). Same
        # COALESCE(started_at, claimed_at) work-start proxy as the working-minutes query —
        # gating on started_at IS NOT NULL hid every production run (started_at unpopulated).
        lw_c = await db.execute(
            "SELECT target_agent, MAX(COALESCE(finished_at, ?)) AS lw "
            "FROM dispatch_runs WHERE COALESCE(started_at, claimed_at) IS NOT NULL GROUP BY target_agent",
            (now_iso,),
        )
        last_worked = {}
        for r in await lw_c.fetchall():
            if r["target_agent"]:
                last_worked[r["target_agent"]] = r["lw"]

        # Online-agent board (exclude offline/stopped).
        agents_c = await db.execute("SELECT * FROM agents")
        board = []
        online_count = 0
        working_now = 0
        fleet_working = 0.0
        for row in await agents_c.fetchall():
            if row["id"] == "dashboard":
                continue
            status = await _compute_agent_status(row, db)
            if status.startswith("offline") or status.startswith("stopped"):
                continue
            online_count += 1
            aid = row["id"]
            # Cap at wall-clock: OVERLAPPING runs (e.g. several orphaned `delivered`
            # contracts from a dead worker epoch) each accrue the full window and
            # summed to absurd "240m work in 1h" (2026-07-02 screenshot incident).
            # An agent cannot work more than the window's wall-clock.
            wm = round(min(working_min.get(aid, 0.0), float(window_minutes)), 1)
            fleet_working += wm
            if status.startswith("working"):
                working_now += 1
            board.append({
                "id": aid,
                "role": row["role"],
                "runtime": row["runtime"],
                "mode": row["session_mode"],
                "status": status,
                "lastWorkedAt": last_worked.get(aid),
                # SINGLE SOURCE OF TRUTH (2026-07-02): the per-row label previously used
                # open-runs (`active_now`) while the tile count + status dot use derive()
                # — orphaned `delivered` contracts made three rows say "working now" under
                # a "2 Working now" tile with online dots. derive() is the sole authority.
                "workingNow": status.startswith("working"),
                "messagesInWindow": msgs_by_agent.get(aid, 0),
                "workingMinutesInWindow": wm,
            })
        # Working agents first, then most-active, then alphabetical.
        board.sort(key=lambda a: (0 if a["workingNow"] else 1, -a["messagesInWindow"], a["id"]))
        utilization = (
            round((fleet_working / (online_count * window_minutes)) * 100, 1)
            if online_count and window_minutes else 0.0
        )

        # Open + overdue (>30min) reply contracts, fleet-wide, right now.
        owed_c = await db.execute(
            "SELECT requested_at FROM dispatch_runs WHERE require_reply=1 "
            "AND status IN ('queued','claimed','running','delivered') AND COALESCE(result_message_id,'')=''"
        )
        owed = await owed_c.fetchall()
        overdue = sum(1 for r in owed if (_ep(r["requested_at"]) or now_s) < now_s - 30 * 60)

        return {
            "ok": True,
            "windowMinutes": window_minutes,
            "messages": {"count": msg_count, "perHour": per_hour},
            "onlineAgents": online_count,
            "workingNow": working_now,
            "fleetWorkingMinutes": round(fleet_working, 1),
            "fleetUtilizationPct": utilization,
            "openReplyContracts": len(owed),
            "overdueReplyContracts": overdue,
            "agents": board,
        }
    finally:
        await db.close()


# ─── Clear ───────────────────────────────────────────────────────────────────

@router.post("/clear")
async def clear_data(req: ClearRequest, request: Request):
    db = await get_db()
    try:
        cutoff = None
        if req.olderThanHours:
            cutoff = int((time.time() - req.olderThanHours * 3600) * 1000)

        deleted_messages = 0
        deleted_files = 0
        deleted_agents = 0

        if req.target in ("inbox", "all"):
            if req.agentId:
                if cutoff:
                    deleted_messages += await _delete_messages_where(
                        db,
                        "to_agent = ? AND timestamp < ?",
                        (req.agentId, cutoff),
                    )
                else:
                    deleted_messages += await _delete_messages_where(db, "to_agent = ?", (req.agentId,))
            else:
                if cutoff:
                    deleted_messages += await _delete_messages_where(
                        db,
                        "to_agent IS NOT NULL AND timestamp < ?",
                        (cutoff,),
                    )
                else:
                    deleted_messages += await _delete_messages_where(db, "to_agent IS NOT NULL")

        if req.target in ("shared", "all"):
            # Delete binary files from disk
            cursor = await db.execute("SELECT file_path FROM shared_artifacts WHERE is_binary = 1")
            for row in await cursor.fetchall():
                if row["file_path"]:
                    p = Path(row["file_path"])
                    if p.exists(): p.unlink()
            count_cursor = await db.execute("SELECT COUNT(*) FROM shared_artifacts")
            deleted_files = (await count_cursor.fetchone())[0]
            await db.execute("DELETE FROM shared_artifacts")

        if req.target in ("agents", "all"):
            if req.agentId and req.target == "agents":
                agent_rows = await (await db.execute("SELECT id FROM agents WHERE id = ?", (req.agentId,))).fetchall()
            else:
                agent_rows = await (await db.execute("SELECT id FROM agents")).fetchall()
            agent_ids = [row["id"] for row in agent_rows]
            for agent_id in agent_ids:
                deleted_agents += await _remove_agent_record(
                    db,
                    agent_id,
                    removed_by="clear",
                    reason=f'clear(target="{req.target}")',
                )

        if req.target in ("channels", "all"):
            await db.execute("DELETE FROM channel_members")
            deleted_messages += await _delete_messages_where(db, "channel IS NOT NULL")
            await db.execute("DELETE FROM channels")

        if req.target == "all":
            await db.execute("DELETE FROM read_receipts")
            await db.execute("DELETE FROM agent_sessions")
            await db.execute("DELETE FROM spawn_requests")
            await db.execute("DELETE FROM spawn_specs")
            await db.execute("DELETE FROM environments")

        await db.commit()
        ws = await _get_ws(request)
        if ws: await ws.broadcast("data_cleared", {"target": req.target})
        return {
            "ok": True,
            "deletedMessages": deleted_messages,
            "cleared": {
                "messages": deleted_messages,
                "files": deleted_files,
                "agents": deleted_agents,
            },
        }
    finally:
        await db.close()


# ─── Rotate ──────────────────────────────────────────────────────────────────

@router.post("/rotate")
async def rotate(request: Request):
    settings = await get_settings(request)
    if not settings.get("rotation_enabled", True):
        return {"ok": False, "reason": "Rotation disabled"}

    db = await get_db()
    try:
        stats = {"expired_messages": 0, "trimmed_messages": 0, "expired_files": 0, "stale_agents": 0}

        # Expire old messages
        retention_ms = int(settings["retention_days"] * 86400 * 1000)
        cutoff = int(time.time() * 1000) - retention_ms
        stats["expired_messages"] = await _delete_messages_where(db, "timestamp < ?", (cutoff,))

        # Trim per-agent inboxes
        max_msgs = settings["max_messages_per_agent"]
        agents_c = await db.execute("SELECT id FROM agents")
        for agent in await agents_c.fetchall():
            aid = agent["id"]
            c = await db.execute("SELECT COUNT(*) FROM messages WHERE to_agent = ?", (aid,))
            count = (await c.fetchone())[0]
            if count > max_msgs:
                trim = count - max_msgs
                stats["trimmed_messages"] += await _delete_messages_where(
                    db,
                    """
                    id IN (
                        SELECT id FROM messages
                        WHERE to_agent = ?
                        ORDER BY timestamp ASC
                        LIMIT ?
                    )
                    """,
                    (aid, trim),
                )

        # NOTE (2026-06-18): the old "Mark stale agents" UPDATE (stamped agents.status='stale'
        # for agents not seen in stale_agent_hours) was REMOVED. Under the proof-based status
        # model, offline/staleness is DERIVED from liveness at read time (status_engine.derive),
        # never stamped — and 'stale' is no longer a valid status word. Stamping it was a pure
        # write (one per cleanup cycle) of a dead vocabulary value that the live-state cache
        # already overrode. Any legacy 'stale' raw row now canonicalizes to 'offline' via
        # _LEGACY_RAW_STATUS_TO_CANONICAL. The vestigial `stale_agent_hours` setting itself was
        # also removed (2026-07-01) — it had no remaining consumer after this UPDATE was deleted.

        # Clean orphaned read receipts
        await db.execute("DELETE FROM read_receipts WHERE message_id NOT IN (SELECT id FROM messages)")

        await db.commit()
        return {"ok": True, "stats": stats}
    finally:
        await db.close()


# ─── Dashboard compatibility redirects ──────────────────────────────────────

@router.get("/dashboard", response_class=RedirectResponse)
async def dashboard(request: Request):
    return RedirectResponse(url=dashboard_url(request))


@router.get("/dashboard/dispatches", response_class=RedirectResponse)
async def dashboard_dispatches(request: Request):
    return RedirectResponse(url=dashboard_url(request))


@router.get("/favicon.svg", include_in_schema=False)
async def favicon_svg():
    return FileResponse(Path(__file__).parent.parent / "favicon.svg", media_type="image/svg+xml")


@router.get("/favicon.ico", include_in_schema=False)
async def favicon_ico():
    return FileResponse(Path(__file__).parent.parent / "favicon.svg", media_type="image/svg+xml")
