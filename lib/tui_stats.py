"""Content builder for the permanent right-side status panel on the TUI Overview page.

This module is panel CONTENT only and deliberately curses-free: it turns the
JSON shapes emitted by the Heimdall CLI (`status`, `alerts`, `events`) into a
list of width-safe :class:`Line` records tagged with semantic roles. It never
imports curses and never touches state, so the terminal app (or any other
renderer) can draw the panel however it likes; the planned ``lib/tui_theme``
module maps the roles to curses color pairs.

Every line is at most ``width`` characters, ASCII-safe and free of trailing
whitespace. Wording stays honest to the input JSON: missing or null fields
render as ``unknown``, and a paused, stopped, errored or unavailable monitor
is never presented as healthy.
"""

from typing import NamedTuple
import textwrap
import time

#: Recommended panel width in characters.
PANEL_WIDTH = 36

#: Compact rows align their values at this label column.
_COUNT_LABEL_WIDTH = 13

#: How many latest events the RECENT ACTIVITY section shows.
_EVENT_LIMIT = 5


class Line(NamedTuple):
    """One drawable panel row: the text plus the role it should carry."""

    text: str
    role: str


# -- width and text helpers -------------------------------------------------

def _ascii(value):
    """Return an ASCII-safe rendering of arbitrary input text.

    Journal evidence can carry UTF-8 or control characters; panel lines keep
    printable ASCII, mark other glyphs with ``?`` and blank control codes.
    """
    text = str(value)
    return "".join(
        char if 32 <= ord(char) < 127 else (" " if ord(char) < 32 else "?")
        for char in text
    )


def _line(text, role, width):
    """Build one width-safe, ASCII-safe, trailing-whitespace-free line."""
    safe = _ascii(text)
    if width <= 0:
        return Line("", role)
    if len(safe) > width:
        if width <= 3:
            safe = safe[:width]
        else:
            safe = safe[: width - 3].rstrip() + "..."
    return Line(safe.rstrip(), role)


def _rule(width):
    return _line("-" * width, "rule", width)


def _number(value):
    """Return value when it is a real number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


def _count(value):
    """Return value when it is a real integer count, else None."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _age(seconds):
    """Render an elapsed age compactly: 45s, 3m, 1h 12m, 2d 5h."""
    total = max(0, int(seconds))
    if total < 60:
        return f"{total}s"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h {minutes}m"
    days, hours = divmod(hours, 24)
    return f"{days}d {hours}h"


def _mapping(value):
    return value if isinstance(value, dict) else {}


# -- MAIN section ------------------------------------------------------------

_STATE_MARKERS = {
    "running": ("RUNNING", "ok"),
    "paused": ("PAUSED - events skipped", "warn"),
    "stopped": ("STOPPED", "warn"),
    "error": ("ERROR", "bad"),
}


def _state_lines(monitor, width):
    """The monitor state marker line, plus wrapped error detail for errors."""
    state = monitor.get("state")
    if not isinstance(state, str) or not state:
        return [_line("UNKNOWN", "warn", width)]
    text, role = _STATE_MARKERS.get(state.lower(), (state.upper(), "warn"))
    lines = [_line(text, role, width)]
    if state.lower() == "error":
        detail = monitor.get("last_error")
        if detail:
            wrapped = textwrap.wrap(
                _ascii(detail), width=max(1, width), break_on_hyphens=False) or [""]
            lines.extend(_line(piece, "bad", width) for piece in wrapped)
    return lines


def _manager_line(monitor, width):
    manager = monitor.get("manager")
    if not isinstance(manager, str) or not manager:
        return _line("manager unknown", "secondary", width)
    if manager == "systemd":
        return _line("systemd service", "secondary", width)
    if manager == "unavailable":
        return _line("manager unavailable", "secondary", width)
    return _line("standalone", "secondary", width)


def _coverage_line(monitor, width):
    coverage = monitor.get("coverage")
    if coverage is None:
        return _line("coverage unknown", "secondary", width)
    if coverage != "available":
        return _line("coverage unavailable", "secondary", width)
    since = _number(monitor.get("coverage_since"))
    if since is None:
        return _line("coverage since unknown", "secondary", width)
    return _line(f"coverage since {_age(time.time() - since)}", "secondary", width)


def _count_lines(status, alerts, width):
    """Compact events / alerts / needs review rows.

    Counts come from ``status.counts``. When that field is absent the alerts
    list is a complete source for the alert rows; the events row reads
    ``unknown`` instead because the CLI caps the events list at 200 records.
    """
    counts = _mapping(status.get("counts"))
    events = _count(counts.get("events"))
    alert_count = _count(counts.get("alerts"))
    if alert_count is None:
        alert_count = len(alerts)
    needs_review = _count(counts.get("needs_review"))
    if needs_review is None:
        needs_review = sum(
            1 for alert in alerts
            if isinstance(alert, dict) and alert.get("review_status") == "needs_review"
        )
    return [
        _line(f"{'events'.ljust(_COUNT_LABEL_WIDTH)}{'unknown' if events is None else events}",
              "primary", width),
        _line(f"{'alerts'.ljust(_COUNT_LABEL_WIDTH)}{alert_count}", "primary", width),
        _line(f"{'needs review'.ljust(_COUNT_LABEL_WIDTH)}{needs_review}", "primary", width),
    ]


def _config_lines(status, width):
    config = _mapping(status.get("config"))
    threshold = _count(config.get("threshold"))
    window = _count(config.get("window_seconds"))
    if threshold is None or window is None:
        summary = "rule summary unknown"
    else:
        summary = f"{threshold} failures / {window} s window"
    retention = _count(config.get("retention_days"))
    retention_text = "retention unknown" if retention is None else f"{retention}-day retention"
    return [
        _line(summary, "secondary", width),
        _line(retention_text, "secondary", width),
    ]


# -- ADVANCED section ----------------------------------------------------------

def _journal_line(monitor, width):
    source = monitor.get("source")
    if not isinstance(source, str) or not source:
        return _line("journal: unknown", "secondary", width)
    return _line(f"journal: {source}", "secondary", width)


def _last_event_line(monitor, events, width):
    last = _number(monitor.get("last_event_at"))
    if last is not None:
        return _line(f"last event {_age(time.time() - last)} ago", "secondary", width)
    if events:
        # The monitor field is missing while records exist; do not claim emptiness.
        return _line("last event unknown", "secondary", width)
    return _line("no events yet", "secondary", width)


def _discord_line(status, width):
    discord = _mapping(status.get("discord"))
    if not discord:
        return _line("discord unknown", "secondary", width)
    pending = _count(discord.get("pending")) or 0
    delivered = _count(discord.get("delivered")) or 0
    if not discord.get("configured"):
        return _line("discord unconfigured", "secondary", width)
    if not discord.get("enabled"):
        text = "discord disabled"
        if pending:
            text += f", {pending} queued"
        return _line(text, "secondary", width)
    if pending:
        return _line(f"discord enabled, {pending} of {pending + delivered} delivered",
                     "secondary", width)
    return _line(f"discord enabled, {delivered} delivered", "secondary", width)


def _virustotal_line(status, width):
    state = _mapping(status.get("providers")).get("virustotal")
    if not isinstance(state, str) or not state:
        return _line("virustotal unknown", "secondary", width)
    return _line(f"virustotal {state}", "secondary", width)


def _mode_line(status, width):
    mode = status.get("mode")
    if not isinstance(mode, str) or not mode:
        return _line("mode unknown", "secondary", width)
    if mode == "fixture":
        return _line("mode fixture (sample data)", "secondary", width)
    return _line(f"mode {mode}", "secondary", width)


# -- RECENT ACTIVITY section ----------------------------------------------------

def _event_marker(outcome):
    if outcome == "failure":
        return "FAIL", "bad"
    if outcome == "success":
        return "OK", "ok"
    return "NOTE", "quiet"


def _event_lines(monitor, events, width):
    """Up to five latest events, newest first, one per line."""
    if not events:
        # The monitor field says records exist, so an empty list means the
        # list itself is unavailable; never claim no events were recorded.
        if _number(monitor.get("last_event_at")) is not None:
            return [_line("events unavailable", "quiet", width)]
        return [_line("No events recorded yet", "quiet", width)]

    def sort_key(event):
        stamp = _number(event.get("timestamp")) if isinstance(event, dict) else None
        return stamp if stamp is not None else float("-inf")

    lines = []
    for event in sorted(events, key=sort_key, reverse=True)[:_EVENT_LIMIT]:
        event = event if isinstance(event, dict) else {}
        stamp = _number(event.get("timestamp"))
        when = "unknown" if stamp is None else time.strftime("%H:%M", time.localtime(stamp))
        marker, role = _event_marker(event.get("outcome"))
        username = event.get("username")
        address = event.get("source_ip")
        who = f"{username or 'unknown'}@{address or 'unknown'}"
        prefix = f"{when}  {marker}  "
        room = width - len(prefix)
        if len(who) > room > 3:
            who = who[: room - 3].rstrip() + "..."
        lines.append(_line(prefix + who, role, width))
    return lines


# -- panel assembly --------------------------------------------------------------

def render(status: dict, alerts: list, events: list, width: int = PANEL_WIDTH) -> list:
    """Return the full right-side panel content as a list of Line records.

    ``status`` is the parsed `heimdall status` object, ``alerts`` the parsed
    `heimdall alerts` list and ``events`` the parsed `heimdall events` list
    (newest first from the CLI; the renderer re-sorts defensively). The
    integrator draws each line at the panel's left edge, mapping ``role`` to
    its color pairs; no other contract with the caller exists.
    """
    status = _mapping(status)
    alerts = alerts if isinstance(alerts, list) else []
    events = events if isinstance(events, list) else []
    monitor = _mapping(status.get("monitor"))
    lines = [
        _line("HEIMDALL", "primary", width),
        _rule(width),
        _line("MAIN", "primary", width),
    ]
    lines.extend(_state_lines(monitor, width))
    lines.append(_manager_line(monitor, width))
    lines.append(_coverage_line(monitor, width))
    lines.extend(_count_lines(status, alerts, width))
    lines.extend(_config_lines(status, width))
    lines.append(_rule(width))
    lines.append(_line("ADVANCED", "primary", width))
    lines.append(_journal_line(monitor, width))
    lines.append(_last_event_line(monitor, events, width))
    lines.append(_discord_line(status, width))
    lines.append(_virustotal_line(status, width))
    lines.append(_mode_line(status, width))
    lines.append(_rule(width))
    lines.append(_line("RECENT ACTIVITY", "primary", width))
    lines.extend(_event_lines(monitor, events, width))
    return lines
