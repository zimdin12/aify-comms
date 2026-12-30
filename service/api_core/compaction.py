"""Compaction: an agent's working memory replaced by a summary of it. Both ways, decided here.

NATIVE types the runtime's own compaction command (`/compact`, hermes `/compress`) into a managed
agent's live console, then Enter. The runtime summarises in place and the session id is kept. The
command is a property of the runtime and lives on its adapter (`native_compact_command`); a runtime
with none is refused rather than sent a guess.

HANDOFF ends the session and starts a fresh one. Its first message no longer carries the old
conversation: it names the previous session, says where its transcript is when the runtime's layout
makes that derivable, and tells the agent to read its last N messages with `comms_inbox`. Message
bodies copied into a brief were a second, staler copy of what the inbox already holds.

Pure: no database, no clock. The route gathers the facts and these decide.
"""

from __future__ import annotations

from dataclasses import dataclass

from service.api_core.virtual_rpc import VIRTUAL_RPC_COMMAND_SET
from service.runtimes import adapter_for
from service.status_vocabulary import NON_LIVE_AGENT_STATUSES, WORKER_AT_REST_STATUSES

#: How many recent messages a fresh session is told to read when the caller names no number.
DEFAULT_RECENT_MESSAGES = 10
#: The most it may be told to read. A brief asking for hundreds is a context flood by another road.
MAX_RECENT_MESSAGES = 80

#: What a refusal is about, for a caller that branches on it. The message says it to a person.
RESIDENT = "resident"
UNSUPPORTED_RUNTIME = "unsupported-runtime"
NO_CONSOLE = "no-console"
NO_TUI = "no-tui"
MID_TURN = "mid-turn"
PROMPT_ON_SCREEN = "prompt-on-screen"
NOT_AT_PROMPT = "not-at-prompt"
NOT_THE_LIVE_SESSION = "not-the-live-session"


@dataclass(frozen=True)
class NativeCompactTarget:
    """What the route knows about the agent, gathered before anything is decided."""

    agent_id: str
    session_mode: str
    runtime: str
    status: str
    terminal_id: str = ""
    terminal_command: str = ""
    # The session the caller picked (the dashboard's row), and the session the live console runs.
    requested_session_id: str = ""
    terminal_session_id: str = ""
    failed_at_rest: bool = False


@dataclass(frozen=True)
class NativeCompactDecision:
    """Either the command to type, or why not. Never both."""

    command: str = ""
    refused: str = ""
    message: str = ""

    @property
    def allowed(self) -> bool:
        return bool(self.command) and not self.refused


def native_compact_command(runtime) -> str:
    """The runtime's verified compaction command, or "" for none (an unknown runtime included)."""
    try:
        return str(adapter_for(runtime).native_compact_command or "")
    except ValueError:
        return ""


#: What the other mode costs, said wherever it is named: a caller refused here must not take it for the same thing.
_FRESH_SESSION = 'Mode "handoff" starts a fresh session instead, which does not know what this one knows.'


def _refuse(code: str, message: str) -> NativeCompactDecision:
    return NativeCompactDecision(refused=code, message=message)


def decide_native_compact(target: NativeCompactTarget) -> NativeCompactDecision:
    """Whether typing the runtime's compaction command into this console is safe, and which command.

    FAILS CLOSED at every step: a missing mode, runtime, console or status is a refusal.
    """
    agent = target.agent_id
    mode = str(target.session_mode or "").strip().lower()
    if mode != "managed":
        return _refuse(
            RESIDENT,
            f"{agent} is {mode or 'not managed'}: its console is the operator's own terminal, and typing "
            "into it is not aify-comms' to do. Ask the operator to run the runtime's compact command "
            f"there. {_FRESH_SESSION}",
        )
    runtime = str(target.runtime or "").strip() or "unknown"
    command = native_compact_command(runtime)
    if not command:
        return _refuse(
            UNSUPPORTED_RUNTIME,
            f'Runtime "{runtime}" has no verified native compaction command, so nothing is typed. '
            f"{_FRESH_SESSION}",
        )
    terminal_id = str(target.terminal_id or "").strip()
    if not terminal_id:
        return _refuse(
            NO_CONSOLE,
            f"{agent} has no live console to type {command} into. Native compaction acts on a running "
            f"session, and none is running. {_FRESH_SESSION}",
        )
    if terminal_id.startswith("vterm_") or str(target.terminal_command or "") in VIRTUAL_RPC_COMMAND_SET:
        return _refuse(
            NO_TUI,
            f"{agent}'s console is synthesized by the bridge, not a {runtime} TUI, so {command} would "
            f"arrive as a prompt rather than run. {_FRESH_SESSION}",
        )
    # THE SESSION THAT WAS PICKED, not whichever one is live now (review of 7f638a65): the dashboard
    # form belongs to one session row, and a historical or replaced row must not compact the current one.
    requested = str(target.requested_session_id or "").strip()
    if requested and requested != str(target.terminal_session_id or "").strip():
        return _refuse(
            NOT_THE_LIVE_SESSION,
            f"The session you picked is not the one {agent}'s console runs now, so nothing is typed. "
            "Reopen the agent's current session and compact that.",
        )
    status = str(target.status or "").strip().lower()
    if status in WORKER_AT_REST_STATUSES or (status == 'blocked' and target.failed_at_rest):
        return NativeCompactDecision(command=command)
    if status == "working":
        return _refuse(
            MID_TURN,
            f"{agent} is mid-turn: {command} typed now would be queued behind the turn or taken as input "
            "to it.",
        )
    if status == "blocked":
        return _refuse(
            PROMPT_ON_SCREEN,
            f"{agent} is showing a prompt, and typed text would answer it. Read it with "
            "comms_console_tail and settle the prompt first.",
        )
    return _refuse(
        NOT_AT_PROMPT,
        f"{agent} is {status or 'of unknown status'}, not idle at its prompt "
        f"({' or '.join(WORKER_AT_REST_STATUSES)}), so {command} is not typed.",
    )


def goes_through_guard(decision: NativeCompactDecision, *, caller: str, agent_id: str) -> bool:
    """A compaction refused only as mid-turn waits for the turn to end, whoever asked. An agent asking for itself is
    mid-turn when it asks, whatever its published status says: that status can lag the turn it is in, so its ask is
    never typed as plain input. Another caller's ask of an agent at rest, and every other refusal, is answered at once."""
    itself = str(caller or "").strip() == str(agent_id or "").strip()
    return decision.refused == MID_TURN or (decision.allowed and itself)


#: What a state change does to a deferred request.
QUEUE, WAIT, DROP = "queue", "wait", "drop"
#: The console it was recorded against is gone, or another one is live.
STOPPED = "stopped"
REPLACED = "replaced"
#: The console's host never declared guarded input, so nothing can check the agent is idle as the bytes are written.
HOST_CANNOT_GUARD = "host-cannot-guard"
#: No single running lifetime could be read beside the console when it was asked for.
NO_LIFETIME = "no-lifetime"
#: The host found the agent not idle; it is not tried again until the host reports it ready since.
AWAITING_READY = "awaiting-ready"


@dataclass(frozen=True)
class DeferredCompactState:
    """The facts on a state change, against the console, session and lifetime the request was admitted for."""

    recorded_terminal_id: str
    recorded_session_id: str
    live_terminal_id: str
    live_session_id: str
    status: str
    stop_owed: bool  # a stop for the recorded console is pending or claimed
    host_guards: bool  # the console's host declared guarded input on its last claim
    recorded_lifetime: str
    live_lifetime: str | None  # the one lifetime published now; None when it runs nowhere
    lifetime_known: bool  # False when no fresh state, or more than one lifetime, says which
    awaiting_ready: bool  # the host refused it as not idle and has reported no readiness since


def settle_deferred_compact(state: DeferredCompactState, decision: NativeCompactDecision) -> tuple[str, str, str]:
    """(QUEUE | WAIT | DROP, reason code, message). `decision` is today's check on the same live facts.

    Only the exact console, session and lifetime that were live when it was asked for may be typed into. A newer turn,
    or a prompt on screen, waits for the next state change. A stopped or replaced agent drops the request: its new
    session is not the one it was asked for. A stop asked for that console wins before the status says so.
    """
    if not state.live_terminal_id:
        return DROP, STOPPED, "the agent's console ended before it went idle"
    if (state.live_terminal_id, state.live_session_id) != (state.recorded_terminal_id, state.recorded_session_id):
        return DROP, REPLACED, "another console or session replaced the one it was asked for"
    if state.stop_owed:
        return DROP, STOPPED, "a stop was asked for its console before it went idle"
    if not state.host_guards:
        return DROP, HOST_CANNOT_GUARD, "its host no longer declares guarded input, so nothing can check it is idle"
    if state.lifetime_known and state.live_lifetime != state.recorded_lifetime:
        return DROP, STOPPED, "the process it was asked for ended before it went idle"
    if state.awaiting_ready:
        return WAIT, AWAITING_READY, "its host found it not idle; waiting for it to report the prompt ready again"
    if decision.allowed:
        return QUEUE, "", ""
    if decision.refused in (MID_TURN, PROMPT_ON_SCREEN):
        return WAIT, decision.refused, decision.message
    if decision.refused != NOT_AT_PROMPT:
        return DROP, decision.refused, decision.message
    status = str(state.status or "").strip().lower()
    if status in NON_LIVE_AGENT_STATUSES:
        # aify-env may report the stop before the console row ends. Failing closed: a later console is not this one.
        return DROP, STOPPED, f"the agent became {status} before it went idle"
    return WAIT, decision.refused, decision.message


#: What a guarded write's report can say besides QUEUE/WAIT/DROP.
WRITTEN, UNKNOWN = "written", "unknown"
#: What the host's structured refusal of a guarded write proves: not written. Each code it may send, and what follows.
NOT_IDLE = "not-idle"
GUARD_REFUSALS = {
    NOT_IDLE: (WAIT, NOT_IDLE, "its host found it not idle when it came to type"),
    "lifetime-ended": (DROP, STOPPED, "its host no longer runs the process it was asked for"),
    "guard-invalid": (DROP, "guard-invalid", "its host could not read the guard it was sent"),
    "write-refused": (DROP, "write-refused", "its host refused to write to the console"),
}


def settle_guard_report(status: str, refusal_code: str) -> tuple[str, str, str]:
    """(WRITTEN | WAIT | DROP | UNKNOWN, reason, message) for the host's report on a guarded write. Only `completed` says
    it was written, and only a refusal with a code above says it was not. Any other report leaves it unknown, and an
    unknown write is never typed again."""
    if status == "completed":
        return WRITTEN, "", ""
    if status == "refused" and refusal_code in GUARD_REFUSALS:
        return GUARD_REFUSALS[refusal_code]
    return UNKNOWN, "unknown", "its host could not say whether the command was typed"


def recent_messages_count(value) -> int:
    """The number of messages a brief asks for: the default when unset, clamped to the range."""
    if value is None or value == "":
        return DEFAULT_RECENT_MESSAGES
    return max(0, min(MAX_RECENT_MESSAGES, int(value)))


def transcript_location(runtime, session_handle, workspace) -> str:
    """Where the previous session's transcript can be read, from the runtime's layout, or ""."""
    try:
        adapter = adapter_for(runtime)
    except ValueError:
        return ""
    return adapter.transcript_location(str(session_handle or ""), str(workspace or ""))


def handoff_brief(*, agent_id, source_session_id, session_handle, runtime, transcript, recent_messages) -> str:
    """The first message of a handoff's fresh session.

    It points at the history rather than copying it: the inbox holds the messages, the transcript
    holds the conversation, and the brief says how to reach both.
    """
    count = recent_messages_count(recent_messages)
    handle = str(session_handle or "").strip()
    lines = [
        f'Handoff compaction: this is a fresh session for agent "{agent_id}". The previous session was '
        "ended to free its context, and none of it is loaded here.",
        "",
        f"Previous session: {source_session_id or 'unknown'}" + (f" ({runtime})" if runtime else ""),
        f"Previous native session id: {handle}" if handle else "Previous native session id: not recorded",
        f"Previous transcript: {transcript}" if transcript else "Previous transcript: location not known to aify-comms",
        "Read the transcript only for a detail your messages do not hold; it can be large.",
        "",
    ]
    if count:
        lines.append(
            f"To get up to date, read the last {count} messages first: "
            f'comms_inbox(agentId="{agent_id}", filter="all", limit={count}, peek=true).'
        )
    else:
        lines.append("No recent messages were requested. Check comms_inbox for unread work.")
    return "\n".join(lines)
