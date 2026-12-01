"""Content checks for the right-side status panel renderer (lib/tui_stats.py).

Fixtures mirror the JSON shapes emitted by the Heimdall CLI (`status`,
`alerts`, `events`). Every check is pure: no state directories, services,
credentials or curses are involved.
"""

import importlib.util
from pathlib import Path
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("tui_stats", ROOT / "lib/tui_stats.py")
tui_stats = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui_stats)

# Fixed epoch so age wording ("1h 12m", "3m ago") stays deterministic.
NOW = 1796140000

COUNT_LABEL_WIDTH = 13


def live_status():
    """The `heimdall status` shape as captured from a live systemd install."""
    return {
        "monitor": {
            "state": "running",
            "pid": 192108,
            "source": "journalctl -u sshd",
            "last_event_at": NOW - 180,
            "last_error": None,
            "coverage": "available",
            "coverage_since": NOW - 4320,  # 1h 12m ago
            "paused": False,
            "resume_after_us": 0,
            "manager": "systemd",
            "service": {
                "manager": "systemd",
                "unit": "heimdall-monitor.service",
                "active_state": "active",
                "sub_state": "running",
                "main_pid": 192108,
            },
        },
        "counts": {"events": 20, "alerts": 1, "needs_review": 0},
        "providers": {"discord": "delivered", "virustotal": "configured"},
        "discord": {
            "enabled": True,
            "configured": True,
            "destination_kind": "production",
            "blocked": False,
            "last_result": "accepted",
            "retry_after": 0,
            "pending": 0,
            "delivered": 1,
            "transport_allowed": True,
            "provider_state": "delivered",
        },
        "mode": "live",
        "config": {"threshold": 4, "window_seconds": 300, "retention_days": 60},
    }


def an_alert(review_status="needs_review"):
    """The `heimdall alerts` shape as captured from live state."""
    return {
        "id": "ssh-486e2d58378604aa9d10ad16",
        "source_ip": "127.0.0.1",
        "severity": "MEDIUM",
        "review_status": review_status,
        "first_seen": NOW - 120.0,
        "last_seen": NOW - 60.0,
        "failure_count": 4,
        "rule": {"id": "ssh-password-burst", "version": 1, "threshold": 4, "window_seconds": 300},
        "explanation": "4 failed password attempts from this source within 300 seconds.",
        "recommendation": "Review the attempted accounts and supporting SSH records.",
        "event_ids": ["a" * 64, "b" * 64],
        "review_history": [],
        "provenance": "journal",
    }


def an_event(timestamp, outcome="failure", username=None, source_ip=None):
    """The `heimdall events` shape as captured from live state."""
    return {
        "id": "c" * 64,
        "cursor": "s=7faf0379;i=8321b;m=3b24a90e",
        "timestamp": timestamp,
        "timestamp_us": str(int(timestamp * 1000000)),
        "source_ip": source_ip,
        "username": username,
        "outcome": outcome,
        "invalid_user": None,
        "message": "Failed password for invalid user from 127.0.0.1 port 35858 ssh2",
        "notes": [],
        "provenance": "journal",
        "preceding_failures": None,
        "received_at": int(timestamp),
    }


def clock_time(timestamp):
    return time.strftime("%H:%M", time.localtime(timestamp))


class PanelRenderTest(unittest.TestCase):
    def render(self, status=None, alerts=None, events=None, width=tui_stats.PANEL_WIDTH):
        """Render under a frozen clock, then verify the panel-wide guarantees."""
        with mock.patch.object(tui_stats.time, "time", return_value=NOW):
            lines = tui_stats.render(
                live_status() if status is None else status,
                [] if alerts is None else alerts,
                [] if events is None else events,
                width,
            )
        self.assert_fits(lines, width)
        return lines

    def assert_fits(self, lines, width):
        for line in lines:
            self.assertLessEqual(len(line.text), width, f"line too wide: {line.text!r}")
            self.assertEqual(line.text, line.text.rstrip(), f"trailing space: {line.text!r}")
            self.assertTrue(
                all(32 <= ord(char) < 127 for char in line.text),
                f"non-ASCII or control char: {line.text!r}",
            )

    def line(self, lines, text):
        matches = [line for line in lines if line.text == text]
        self.assertEqual(len(matches), 1, f"expected exactly one line {text!r} in {lines!r}")
        return matches[0]

    def section(self, lines, label):
        texts = [line.text for line in lines]
        return lines[texts.index(label) + 1:]

    # -- overall shape -------------------------------------------------------

    def test_live_panel_header_sections_and_roles(self):
        events = [an_event(NOW - 60, "failure", "heimdalltest", "127.0.0.1")]
        lines = self.render(events=events)

        self.assertEqual(lines[0], tui_stats.Line("HEIMDALL", "primary"))
        self.assertEqual(lines[1], tui_stats.Line("-" * 36, "rule"))

        texts = [line.text for line in lines]
        main = texts.index("MAIN")
        advanced = texts.index("ADVANCED")
        recent = texts.index("RECENT ACTIVITY")
        self.assertLess(main, advanced)
        self.assertLess(advanced, recent)
        for label in (main, advanced, recent):
            self.assertEqual(lines[label].role, "primary")
        # Rules separate the sections; nothing precedes MAIN but the header rule.
        self.assertEqual(lines[advanced - 1].role, "rule")
        self.assertEqual(lines[recent - 1].role, "rule")

        self.assertEqual(self.line(lines, "RUNNING").role, "ok")
        self.assertEqual(self.line(lines, "systemd service").role, "secondary")
        self.assertEqual(self.line(lines, "coverage since 1h 12m").role, "secondary")
        self.assertEqual(self.line(lines, f"{'events'.ljust(COUNT_LABEL_WIDTH)}20").role, "primary")
        self.assertEqual(self.line(lines, f"{'alerts'.ljust(COUNT_LABEL_WIDTH)}1").role, "primary")
        self.assertEqual(self.line(lines, f"{'needs review'.ljust(COUNT_LABEL_WIDTH)}0").role, "primary")
        self.assertEqual(self.line(lines, "4 failures / 300 s window").role, "secondary")
        self.assertEqual(self.line(lines, "60-day retention").role, "secondary")
        self.assertEqual(self.line(lines, "journal: journalctl -u sshd").role, "secondary")
        self.assertEqual(self.line(lines, "last event 3m ago").role, "secondary")
        self.assertEqual(self.line(lines, "discord enabled, 1 delivered").role, "secondary")
        self.assertEqual(self.line(lines, "virustotal configured").role, "secondary")
        self.assertEqual(self.line(lines, "mode live").role, "secondary")

    def test_line_is_a_text_plus_role_named_tuple(self):
        line = tui_stats.Line(text="RUNNING", role="ok")
        self.assertEqual(line.text, "RUNNING")
        self.assertEqual(line.role, "ok")
        self.assertEqual(tui_stats.Line._fields, ("text", "role"))
        self.assertEqual(tui_stats.PANEL_WIDTH, 36)

    def test_module_is_content_only_and_curses_free(self):
        source = (ROOT / "lib/tui_stats.py").read_text()
        self.assertNotIn("import curses", source)
        self.assertIn("curses-free", source)

    # -- recent activity -------------------------------------------------------

    def test_event_lines_show_outcome_roles_and_run_newest_first(self):
        events = [
            an_event(NOW - 180, "unsupported"),
            an_event(NOW - 60, "failure", "heimdalltest", "127.0.0.1"),
            an_event(NOW - 120, "success", "alice", "10.0.0.8"),
        ]
        lines = self.render(events=events)
        fail = self.line(lines, f"{clock_time(NOW - 60)}  FAIL  heimdalltest@127.0.0.1")
        ok = self.line(lines, f"{clock_time(NOW - 120)}  OK  alice@10.0.0.8")
        note = self.line(lines, f"{clock_time(NOW - 180)}  NOTE  unknown@unknown")
        self.assertEqual(fail.role, "bad")
        self.assertEqual(ok.role, "ok")
        self.assertEqual(note.role, "quiet")
        positions = [lines.index(item) for item in (fail, ok, note)]
        self.assertEqual(positions, sorted(positions))

    def test_five_latest_events_cap_keeps_newest_first(self):
        events = [
            an_event(NOW - 30 * index, "failure", f"user{index}", f"10.0.0.{index}")
            for index in range(1, 8)
        ]
        lines = self.render(events=events)
        activity = self.section(lines, "RECENT ACTIVITY")
        self.assertEqual(len(activity), 5)
        self.assertTrue(activity[0].text.endswith("user1@10.0.0.1"))
        self.assertTrue(activity[-1].text.endswith("user5@10.0.0.5"))

    def test_zero_events_show_honest_empty_note(self):
        status = live_status()
        status["monitor"]["last_event_at"] = None
        lines = self.render(status=status, events=[])
        activity = self.section(lines, "RECENT ACTIVITY")
        self.assertEqual(activity, [tui_stats.Line("No events recorded yet", "quiet")])
        self.assertEqual(self.line(lines, "no events yet").role, "secondary")

    def test_empty_list_with_recorded_events_is_not_claimed_empty(self):
        # The monitor field says an event was seen, so an empty list means the
        # list is unavailable, not that nothing was ever recorded.
        lines = self.render(events=[])
        activity = self.section(lines, "RECENT ACTIVITY")
        self.assertEqual(activity, [tui_stats.Line("events unavailable", "quiet")])

    def test_long_identity_is_trimmed_to_fit_the_width(self):
        events = [an_event(NOW - 60, "failure", "verylongusername12345", "203.0.113.254")]
        lines = self.render(events=events)
        prefix = f"{clock_time(NOW - 60)}  FAIL  "
        matches = [line for line in lines if line.text.startswith(prefix)]
        self.assertEqual(len(matches), 1)
        self.assertEqual(len(matches[0].text), 36)
        self.assertTrue(matches[0].text.endswith("..."))

    # -- honest monitor states ---------------------------------------------------

    def test_paused_monitor_is_worded_honestly(self):
        status = live_status()
        status["monitor"].update(
            state="paused", paused=True, coverage="unavailable", last_event_at=None,
        )
        lines = self.render(status=status, events=[])
        self.assertEqual(self.line(lines, "PAUSED - events skipped").role, "warn")
        self.assertEqual(self.line(lines, "coverage unavailable").role, "secondary")

    def test_stopped_monitor_is_worded_honestly(self):
        status = live_status()
        status["monitor"].update(
            state="stopped", pid=None, coverage="unavailable",
            manager="standalone", last_event_at=None,
        )
        lines = self.render(status=status, events=[])
        self.assertEqual(self.line(lines, "STOPPED").role, "warn")
        self.assertEqual(self.line(lines, "standalone").role, "secondary")
        self.assertEqual(self.line(lines, "coverage unavailable").role, "secondary")

    def test_error_monitor_shows_wrapped_last_error(self):
        status = live_status()
        status["monitor"].update(
            state="error",
            coverage="unavailable",
            manager="unavailable",
            last_error=("Monitor service is not active with the recorded process; "
                        "inspect systemctl status heimdall-monitor.service"),
        )
        lines = self.render(status=status, events=[])
        self.assertEqual(self.line(lines, "ERROR").role, "bad")
        self.assertEqual(self.line(lines, "manager unavailable").role, "secondary")

        texts = [line.text for line in lines]
        detail = []
        for line in lines[texts.index("ERROR") + 1:]:
            if line.role != "bad":
                break
            detail.append(line.text)
        self.assertGreater(len(detail), 1, "the long error must wrap onto several lines")
        self.assertEqual(" ".join(detail), status["monitor"]["last_error"])

    def test_manager_wording_covers_every_real_field_value(self):
        for manager, expected in (
            ("systemd", "systemd service"),
            ("standalone", "standalone"),
            ("unavailable", "manager unavailable"),
        ):
            with self.subTest(manager=manager):
                status = live_status()
                status["monitor"]["manager"] = manager
                self.line(self.render(status=status), expected)
        status = live_status()
        del status["monitor"]["manager"]
        self.line(self.render(status=status), "manager unknown")

    # -- missing, null and derived data -------------------------------------------

    def test_unknown_data_renders_as_unknown_instead_of_crashing(self):
        for status in ({}, {"monitor": {}, "counts": {}, "config": {}}):
            with self.subTest(status=status):
                lines = self.render(status=status, alerts=[], events=[])
                self.assertEqual(self.line(lines, "UNKNOWN").role, "warn")
                self.assertEqual(
                    self.line(lines, f"{'events'.ljust(COUNT_LABEL_WIDTH)}unknown").role, "primary")
                # The alerts list is complete, so it stays an honest source.
                self.line(lines, f"{'alerts'.ljust(COUNT_LABEL_WIDTH)}0")
                self.line(lines, f"{'needs review'.ljust(COUNT_LABEL_WIDTH)}0")
                self.line(lines, "manager unknown")
                self.line(lines, "coverage unknown")
                self.line(lines, "rule summary unknown")
                self.line(lines, "retention unknown")
                self.line(lines, "journal: unknown")
                self.line(lines, "no events yet")
                self.line(lines, "discord unknown")
                self.line(lines, "virustotal unknown")
                self.line(lines, "mode unknown")

    def test_null_fields_render_as_unknown(self):
        status = live_status()
        status["monitor"] = {
            "state": None, "source": None, "last_event_at": None,
            "coverage": None, "coverage_since": None, "manager": None,
        }
        status["counts"] = {"events": None, "alerts": None, "needs_review": None}
        status["config"] = {"threshold": None, "window_seconds": None, "retention_days": None}
        lines = self.render(status=status, alerts=[], events=[])
        self.line(lines, "UNKNOWN")
        self.line(lines, f"{'events'.ljust(COUNT_LABEL_WIDTH)}unknown")
        self.line(lines, "rule summary unknown")
        self.line(lines, "retention unknown")

    def test_counts_fall_back_to_the_alerts_list(self):
        status = live_status()
        del status["counts"]
        alerts = [an_alert("needs_review"), an_alert("reviewed")]
        lines = self.render(status=status, alerts=alerts)
        self.assertEqual(self.line(lines, f"{'alerts'.ljust(COUNT_LABEL_WIDTH)}2").role, "primary")
        self.assertEqual(self.line(lines, f"{'needs review'.ljust(COUNT_LABEL_WIDTH)}1").role, "primary")
        self.line(lines, f"{'events'.ljust(COUNT_LABEL_WIDTH)}unknown")

    def test_missing_last_event_with_records_is_not_claimed_empty(self):
        status = live_status()
        status["monitor"]["last_event_at"] = None
        lines = self.render(status=status, events=[an_event(NOW - 60)])
        self.assertEqual(self.line(lines, "last event unknown").role, "secondary")

    # -- provider and mode wording ---------------------------------------------

    def test_discord_states_stay_on_one_honest_line(self):
        cases = (
            ({"configured": False, "enabled": False, "pending": 0, "delivered": 0},
             "discord unconfigured"),
            ({"configured": True, "enabled": False, "pending": 2, "delivered": 1},
             "discord disabled, 2 queued"),
            ({"configured": True, "enabled": True, "pending": 2, "delivered": 1},
             "discord enabled, 2 of 3 delivered"),
            ({"configured": True, "enabled": True, "pending": 0, "delivered": 5},
             "discord enabled, 5 delivered"),
        )
        for summary, expected in cases:
            with self.subTest(summary=summary):
                status = live_status()
                status["discord"] = {
                    "enabled": summary["enabled"], "configured": summary["configured"],
                    "destination_kind": "production", "blocked": False,
                    "last_result": None, "retry_after": 0,
                    "pending": summary["pending"], "delivered": summary["delivered"],
                    "transport_allowed": True, "provider_state": "configured",
                }
                self.line(self.render(status=status), expected)

    def test_fixture_mode_is_labelled_as_sample_data(self):
        status = live_status()
        status["mode"] = "fixture"
        self.line(self.render(status=status), "mode fixture (sample data)")

    # -- width handling ----------------------------------------------------------

    def test_narrow_width_still_produces_valid_lines(self):
        status = live_status()
        status["monitor"]["source"] = "journalctl -u a-very-long-unit-name-with-many-chars"
        events = [an_event(NOW - 60, "failure", "verylongusername12345", "203.0.113.254")]
        lines = self.render(status=status, events=events, width=24)
        self.assertLessEqual(len(lines[0].text), 24)
        rules = [line for line in lines if line.role == "rule"]
        self.assertTrue(rules)
        for rule in rules:
            self.assertEqual(rule.text, "-" * 24)
        advanced = self.section(lines, "ADVANCED")
        self.assertTrue(any(line.text.startswith("journal:") for line in advanced))
        self.assertTrue(any(line.text.endswith("...") for line in lines))


if __name__ == "__main__":
    unittest.main()
