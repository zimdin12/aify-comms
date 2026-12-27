"""Every service setting, declared once: its type, bounds, meaning and where the operator sees it.

WHY ONE DECLARATION. Until 2026-09-19 a setting was described three times: a default here, a control
with its own bounds in the dashboard, and a floor table in the write route. They disagreed (liveness:
floor 10 on the server, 30 in the panel), the route dropped bad values silently and still answered
"saved", and six settings had no control at all. Now the dashboard draws its panel from this list
(`GET /settings/schema`), the write route validates against it and refuses with the reason, and
`DEFAULT_SETTINGS` is derived from it.

A key that stopped being a setting joins `RETIRED`. Its stored row is ignored, not deleted.
"""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from service.models import validate_model_shape

#: The dashboard's colour schemes (`service/new_dashboard/theme.js` THEMES).
THEMES = ("default", "forest", "violet", "ember", "ocean", "graphite", "crimson", "indigo")
EFFORTS = ("low", "medium", "high", "xhigh")
_HEX = re.compile(r"\A#[0-9a-fA-F]{6}\Z")

#: Groups in the order the panel shows them.
GROUPS = ("Replies & messages", "Managed workers", "Files & retention", "Appearance", "Usage")


class SettingError(ValueError):
    """A value this setting cannot hold. The message names the setting and the rule."""


class Setting:
    """One setting: what it holds, its bounds, and what the operator is told about it."""

    def __init__(self, key: str, default: Any, kind: str, group: str, label: str, help: str = "",
                 *, unit: str = "", min: Optional[float] = None, max: Optional[float] = None,
                 choices: tuple = (), applies: str = "now") -> None:
        self.key = key
        self.default = default
        self.kind = kind  # bool | int | text | choice | model | color
        self.group = group
        self.label = label
        self.help = help
        self.unit = unit
        self.min = min
        self.max = max
        self.choices = choices
        self.applies = applies  # now | next worker start | next rotation

    def validate(self, value: Any) -> Any:
        """The value to store, or SettingError saying why it cannot be stored."""
        if self.kind == "bool":
            if isinstance(value, bool):
                return value
            if isinstance(value, str) and value.strip().lower() in ("true", "false"):
                return value.strip().lower() == "true"
            raise SettingError(f'"{self.key}" must be true or false')
        if self.kind == "int":
            if isinstance(value, bool):
                raise SettingError(f'"{self.key}" must be a number')
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise SettingError(f'"{self.key}" must be a number') from None
            if not math.isfinite(number) or number != int(number):
                raise SettingError(f'"{self.key}" must be a whole number')
            if (self.min is not None and number < self.min) or (self.max is not None and number > self.max):
                raise SettingError(f'"{self.key}" must be between {self.min:g} and {self.max:g}')
            return int(number)
        text = "" if value is None else str(value).strip()
        if self.kind == "choice":
            if text not in self.choices:
                raise SettingError(f'"{self.key}" must be one of: {", ".join(c or "(default)" for c in self.choices)}')
            return text
        if self.kind == "model":
            try:
                return validate_model_shape(text) or ""
            except ValueError as exc:
                raise SettingError(f'"{self.key}": {exc}') from None
        if self.kind == "color":
            if text and not _HEX.match(text):
                raise SettingError(f'"{self.key}" must be a colour like #aabbcc, or empty for the scheme default')
            return text.lower()
        if len(text) > 120:
            raise SettingError(f'"{self.key}" must be at most 120 characters')
        return text

    def describe(self) -> dict:
        """The declaration as the dashboard reads it."""
        return {
            "key": self.key, "default": self.default, "kind": self.kind, "group": self.group,
            "label": self.label, "help": self.help, "unit": self.unit, "min": self.min, "max": self.max,
            "choices": list(self.choices), "applies": self.applies,
        }


_R, _W, _F, _A, _U = GROUPS

SETTINGS: tuple[Setting, ...] = (
    # ── Replies & messages ──
    Setting("reply_contracts_enabled", True, "bool", _R, "Remind agents who owe a reply"),
    Setting("reply_reminder_minutes", 10, "int", _R, "First reminder after",
            "Also when a reply counts as overdue on every screen.", unit="min", min=1, max=240),
    Setting("reply_reminder_repeat_minutes", 10, "int", _R, "Repeat reminders every", unit="min", min=1, max=1440),
    Setting("reply_reminder_max_count", 3, "int", _R, "Stop after this many reminders", "0 = no limit.",
            min=0, max=20),
    Setting("reply_reminder_full_every", 3, "int", _R, "Full reminder every Nth",
            "The others are one-line nudges. 0 or 1 = every reminder full.", min=0, max=20),
    Setting("contract_stale_hours", 24, "int", _R, "Stop reminding after",
            "Replies owed longer than this stop being reminded; they stay listed until answered or closed. "
            "Answered ones older than this leave the list.",
            unit="h", min=1, max=720),
    Setting("managed_reply_capture_fallback", True, "bool", _R, "Send the agent's output when it forgets to reply",
            "Off: the reply stays owed and is shown as missing instead."),
    Setting("away_briefing_hours", 4, "int", _R, "Brief agents returning after",
            "An agent back after this long is sent what arrived while it was gone. 0 = off.",
            unit="h", min=0, max=720),
    # ── Managed workers ──
    Setting("managed_claude_model", "", "model", _W, "Claude model for new workers", "Empty = Claude's default.",
            applies="next worker start"),
    Setting("managed_claude_effort", "high", "choice", _W, "Claude effort for new workers", choices=EFFORTS,
            applies="next worker start"),
    Setting("managed_codex_model", "", "model", _W, "Codex model for new workers", "Empty = Codex's default.",
            applies="next worker start"),
    Setting("managed_codex_effort", "high", "choice", _W, "Codex effort for new workers", choices=EFFORTS,
            applies="next worker start"),
    Setting("managed_hermes_model", "", "model", _W, "Hermes model for new workers", "Empty = hermes' own configuration.",
            applies="next worker start"),
    Setting("managed_hermes_effort", "", "choice", _W, "Hermes effort for new workers",
            "Empty = hermes' own configuration.", choices=("",) + EFFORTS, applies="next worker start"),
    # ── Files & retention ──
    Setting("max_shared_size_mb", 500, "int", _F, "Largest shared file", unit="MB", min=1, max=100000),
    Setting("message_retention_days", 0, "int", _F, "Delete messages older than", unit="days",
            help="Checked hourly. Deleted messages cannot be recovered. 0 = keep forever.", min=0, max=3650),
    Setting("message_cap_per_agent", 0, "int", _F, "Keep at most this many messages per agent",
            help="The oldest go first, and a channel message counts once per member it was delivered to. "
                 "Checked hourly. 0 = no limit.",
            min=0, max=1000000),
    Setting("orphaned_dispatch_run_retention_hours", 24, "int", _F, "Keep a removed agent's run history for",
            unit="h", min=1, max=8760),
    # ── Appearance ──
    Setting("dashboard_theme", "default", "choice", _A, "Colour scheme", choices=THEMES),
    Setting("dashboard_primary_color", "", "color", _A, "Primary colour", "Actions, brand, focus."),
    Setting("dashboard_secondary_color", "", "color", _A, "Secondary colour", "Selection, links."),
    Setting("dashboard_tertiary_color", "", "color", _A, "Tertiary colour", "Depth, charts."),
    Setting("dashboard_title", "AIFY Comms", "text", _A, "Dashboard title"),
    # ── Usage ──
    Setting("usage_poll_minutes", 5, "int", _U, "Read the usage pools every",
            "How often the service asks OpenAI and Anthropic for the subscription quota. One read serves every agent.",
            unit="min", min=1, max=1440),
)

BY_KEY: dict[str, Setting] = {setting.key: setting for setting in SETTINGS}

#: Keys that were settings once. A PUT naming one (a dashboard tab opened before the upgrade) is
#: ignored rather than refused; a stored row for one is never read.
RETIRED = frozenset({
    "console_auto_confirm_claude_dev_channels", "console_auto_confirm_claude_compaction",
    "manual_session_mode", "worker_idle_close_enabled",
    "idle_minutes", "offline_minutes", "stale_agent_hours", "status_engine",
    # Rotation's old keys. Nothing ever scheduled rotation, so they never took effect, and hosts whose
    # settings page was saved hold 90 / 1000 in the table. Retired, not reused, so that scheduling it
    # (2026-09-19) cannot start deleting under a value nobody chose knowingly.
    "rotation_enabled", "retention_days", "max_messages_per_agent",
    # Fixed since 2026-12-27, in service/fixed_times.py and new_dashboard/change-refresh.mjs.
    "agent_liveness_seconds", "environment_offline_seconds", "resident_lease_seconds",
    "active_run_stale_minutes", "active_managed_run_stale_minutes",
    "active_managed_run_wall_ceiling_minutes", "queued_run_backstop_seconds", "dashboard_refresh_seconds",
    # Gone since 2026-12-27: what each did at its default is what the service does.
    "managed_terminal_backing_enabled", "managed_pty_eager_spawn", "managed_via_wrapper",
    "insert_messages_via_console", "auto_confirm_session_id", "worker_idle_close_minutes",
    "managed_pi_model", "managed_pi_effort",
})


def defaults() -> dict[str, Any]:
    return {setting.key: setting.default for setting in SETTINGS}


def validate_update(body: dict) -> dict[str, Any]:
    """The values to store from a PUT body, or SettingError listing every problem at once.

    An unknown key is an error rather than skipped: a dashboard that sends a removed key is out of
    date, and saying so beats silently dropping what the operator typed.
    """
    clean, problems = {}, []
    for key, value in (body or {}).items():
        setting = BY_KEY.get(key)
        if setting is None and key in RETIRED:
            continue
        if setting is None:
            problems.append(f'"{key}" is not a setting')
            continue
        try:
            clean[key] = setting.validate(value)
        except SettingError as exc:
            problems.append(str(exc))
    if problems:
        raise SettingError("; ".join(problems))
    return clean
