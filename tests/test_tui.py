"""Pseudo-terminal checks for the Heimdall terminal application.

Every session runs the real `bin/heimdall tui` against disposable state
directories. No live VM state, credentials or network is involved.
"""

import codecs
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location("tui", ROOT / "lib/tui.py")
tui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tui)

DOWN, UP, ESC, ENTER_KEY = "\x1b[B", "\x1b[A", "\x1b", "\r"


class LiveStatusRefreshTests(unittest.TestCase):
    def test_idle_terminal_refreshes_status(self):
        panel = object.__new__(tui.Panel)
        panel.screen = mock.Mock()
        panel.refresh = mock.Mock()
        panel.items = mock.Mock(return_value=[])
        panel.render = mock.Mock()
        panel.get_key = mock.Mock(side_effect=[-1, ord("q")])
        panel.command_mode = True
        panel.handle_command_key = mock.Mock(return_value=False)
        with mock.patch.object(tui.curses, "curs_set"), mock.patch.object(tui.curses, "napms"):
            panel.loop()
        self.assertEqual(panel.refresh.call_count, 2)


class SSHServiceStatusTests(unittest.TestCase):
    @mock.patch.object(tui.ssh_unit, "resolve_ssh_unit", return_value="sshd")
    @mock.patch.object(tui, "run")
    def test_service_states_and_boot_setting(self, run, resolve):
        for active, boot, expected in (
            ("active", "enabled", "SSH running"),
            ("inactive", "disabled", "SSH stopped (boot disabled)"),
            ("failed", "enabled", "SSH failed"),
            ("active", "disabled", "SSH running (boot disabled)"),
            ("active", "static", "SSH running (boot static)"),
        ):
            with self.subTest(active=active, boot=boot):
                run.return_value = subprocess.CompletedProcess([], 0, f"LoadState=loaded\nActiveState={active}\nUnitFileState={boot}\n")
                self.assertEqual(tui.ssh_service_status(), expected)
        run.return_value = subprocess.CompletedProcess([], 1, "")
        self.assertEqual(tui.ssh_service_status(), "SSH unknown")
        run.side_effect = subprocess.TimeoutExpired("systemctl", 3)
        self.assertEqual(tui.ssh_service_status(), "SSH unknown")


class NmapTests(unittest.TestCase):
    def test_os_matches_are_estimates_and_missing_matches_are_unknown(self):
        xml = '<nmaprun><host><os><osmatch name="Apple macOS" accuracy="92"/></os></host></nmaprun>'
        self.assertIn("Apple macOS (Nmap match: 92%)", tui.parse_nmap_os(xml))
        self.assertIn("Unknown", tui.parse_nmap_os('<nmaprun><host/></nmaprun>'))

    def test_confirmation_identifies_target_and_requires_consent(self):
        panel = object.__new__(tui.Panel)
        panel.confirm = mock.Mock()
        panel.confirm_scan("192.0.2.5")
        title, message, action = panel.confirm.call_args.args
        self.assertIn("192.0.2.5", message)
        self.assertIn("authorized", message)
        self.assertIn("estimate", message)
        self.assertTrue(callable(action))

    @mock.patch.object(tui, "trusted_system_program", return_value=None)
    def test_missing_nmap_reports_installation(self, which):
        panel = object.__new__(tui.Panel)
        panel.show = mock.Mock()
        panel.scan_device("192.0.2.5")
        self.assertIn("not installed", panel.show.call_args.args[1])

    def test_scan_selector_only_uses_recorded_addresses(self):
        panel = object.__new__(tui.Panel)
        panel.show = mock.Mock()
        panel.confirm_scan = mock.Mock()
        panel.select_scan_address(["192.0.2.5", "2001:db8::1"], 0)
        keys = panel.show.call_args.args[2]
        keys[ord("2")]()
        panel.confirm_scan.assert_called_once_with("2001:db8::1")

    @mock.patch.object(tui.subprocess, "run")
    def test_invalid_target_never_runs_a_command(self, run):
        panel = object.__new__(tui.Panel)
        panel.show = mock.Mock()
        panel.scan_device("not an address")
        run.assert_not_called()
        self.assertIn("no scan was started", panel.show.call_args.args[1])

    @mock.patch.object(tui.curses, "reset_prog_mode")
    @mock.patch.object(tui.curses, "endwin")
    @mock.patch.object(tui.curses, "def_prog_mode")
    @mock.patch.object(tui.os, "geteuid", return_value=1000)
    @mock.patch.object(tui, "trusted_system_program", side_effect=lambda name: "/usr/bin/" + name)
    @mock.patch.object(tui.subprocess, "run", side_effect=subprocess.TimeoutExpired("sudo", 120))
    def test_authentication_timeout_never_starts_scan(self, run, which, uid, *curses_calls):
        panel = object.__new__(tui.Panel)
        panel.screen = mock.Mock()
        panel.show = mock.Mock()
        panel.scan_device("192.0.2.5")
        self.assertEqual(run.call_count, 1)
        self.assertIn("authorization timed out", panel.show.call_args.args[1])
        self.assertIn("no scan was started", panel.show.call_args.args[1])

    @mock.patch.object(tui.curses, "reset_prog_mode")
    @mock.patch.object(tui.curses, "endwin")
    @mock.patch.object(tui.curses, "def_prog_mode")
    @mock.patch.object(tui.os, "geteuid", return_value=0)
    @mock.patch.object(tui, "trusted_system_program", return_value="/usr/bin/nmap")
    @mock.patch.object(tui.subprocess, "run")
    def test_scan_runs_only_selected_address_and_displays_estimate(self, run, which, uid, *curses_calls):
        panel = object.__new__(tui.Panel)
        panel.screen = mock.Mock()
        panel.show = mock.Mock()
        run.return_value = subprocess.CompletedProcess([], 0, '<nmaprun><host><os><osmatch name="Windows" accuracy="90"/></os></host></nmaprun>', '')
        panel.scan_device("2001:db8::1")
        command = run.call_args.args[0]
        self.assertEqual(command[-2:], ["--", "2001:db8::1"])
        self.assertIn("-6", command)
        self.assertIn("Windows", panel.show.call_args.args[1])
        self.assertEqual(run.call_args.kwargs["env"]["PATH"], "/usr/sbin:/usr/bin")

    def test_program_selection_ignores_user_path(self):
        with mock.patch.dict(os.environ, {"PATH": "/tmp/untrusted"}):
            program = tui.trusted_system_program("nmap")
            if program:
                self.assertNotIn("/tmp/untrusted", program)
            self.assertIsNone(tui.trusted_system_program("unrelated"))


class Screen:
    """A minimal terminal that reconstructs what the application actually shows.

    ncurses carves updates into cursor-hopped fragments, so concatenated output
    cannot be searched for text. This model decodes the UTF-8 stream, replays
    cursor addressing, inserts/deletes/erases and printed cells, and exposes the
    visible screen as text. Ubuntu's ncurses additionally uses vertical
    position addressing (CSI d); both platforms stay readable here.
    """

    def __init__(self):
        self.cells = {}
        self.row = 0
        self.col = 0
        self.last = " "
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def feed(self, data):
        text = self.decoder.decode(data)
        index, size = 0, len(text)
        while index < size:
            char = text[index]
            if char == "\x1b" and index + 1 < size and text[index + 1] == "[":
                index += 2
                params = ""
                while index < size and ("0" <= text[index] <= "?"):
                    params += text[index]
                    index += 1
                while index < size and (" " <= text[index] <= "/"):
                    index += 1
                if index >= size:
                    return
                self.control(params, text[index])
                index += 1
            elif char == "\x1b" and index + 1 < size and text[index + 1] == "]":
                bell, escape = text.find("\x07", index), text.find("\x1b\\", index)
                candidates = [end for end in (bell, escape) if end != -1]
                if not candidates:
                    return
                index = min(candidates) + (1 if min(candidates) == bell else 2)
            elif char == "\x1b" and index + 2 < size and text[index + 1] in "()" and text[index + 2]:
                index += 3
            elif char == "\x1b":
                index += 1
            elif char == "\r":
                self.col = 0
                index += 1
            elif char == "\x08":
                # ncurses moves one column left with a plain backspace after
                # vertical addressing; a real terminal honors it.
                self.col = max(0, self.col - 1)
                index += 1
            elif char == "\n":
                self.row += 1
                index += 1
            elif char == "\t":
                self.col = ((self.col // 8) + 1) * 8
                index += 1
            elif char >= " ":
                self.cells[(self.row, self.col)] = char
                self.last = char
                self.col += 1
                index += 1
            else:
                index += 1

    def control(self, params, final):
        private = params.startswith("?")
        plain = params[1:] if private else params
        numbers = [int(part) if part.isdigit() else 0 for part in plain.split(";")]

        def arg(position, default):
            return numbers[position] if position < len(numbers) and numbers[position] else default

        if final in ("H", "f"):
            self.row, self.col = max(0, arg(0, 1) - 1), max(0, arg(1, 1) - 1)
        elif final == "G":
            self.col = max(0, arg(0, 1) - 1)
        elif final == "d":
            self.row = max(0, arg(0, 1) - 1)
        elif final == "A":
            self.row = max(0, self.row - arg(0, 1))
        elif final == "B":
            self.row += arg(0, 1)
        elif final == "C":
            self.col += arg(0, 1)
        elif final == "D":
            self.col = max(0, self.col - arg(0, 1))
        elif final == "K":
            mode = numbers[0] if numbers else 0
            if mode == 1:
                for column in range(0, self.col + 1):
                    self.cells.pop((self.row, column), None)
            elif mode == 2:
                for column in range(0, 240):
                    self.cells.pop((self.row, column), None)
            else:
                for column in range(self.col, 240):
                    self.cells.pop((self.row, column), None)
        elif final == "J":
            mode = numbers[0] if numbers else 0
            if mode == 2:
                self.cells.clear()
            else:
                for (row, column) in list(self.cells):
                    if row > self.row or (row == self.row and column >= self.col):
                        del self.cells[(row, column)]
        elif final == "X":
            for column in range(self.col, self.col + arg(0, 1)):
                self.cells.pop((self.row, column), None)
        elif final == "P":
            width = arg(0, 1)
            for column in range(self.col, 240 - width):
                cell = self.cells.get((self.row, column + width))
                if cell is None:
                    self.cells.pop((self.row, column), None)
                else:
                    self.cells[(self.row, column)] = cell
        elif final == "@":
            width = arg(0, 1)
            for column in range(239, self.col - 1, -1):
                source = self.cells.get((self.row, column - width))
                if source is None:
                    self.cells.pop((self.row, column), None)
                else:
                    self.cells[(self.row, column)] = source
        elif final == "b":
            for _ in range(arg(0, 1)):
                self.cells[(self.row, self.col)] = self.last
                self.col += 1

    def text(self, rows=40, columns=200):
        lines = []
        for row in range(rows):
            line = "".join(self.cells.get((row, column), " ") for column in range(columns))
            lines.append(line.rstrip())
        return "\n".join(lines)


class Session:
    """A Heimdall terminal application running on a private pseudo-terminal.

    A reader thread drains the terminal continuously: the pty's small output
    buffer would otherwise block the application's own writes mid-session.
    """

    def __init__(self, data, rows=24, cols=80, env=None, cli=None):
        self.data = Path(data)
        self.rows, self.cols = rows, cols
        self.master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        environment = dict(os.environ, HEIMDALL_DATA_DIR=str(self.data), TERM="xterm-256color")
        if env:
            environment.update(env)
        command = (
            [sys.executable, str(ROOT / "lib/tui.py"), str(cli), str(self.data)]
            if cli is not None
            else [str(ROOT / "bin/heimdall"), "--console"]
        )
        self.process = subprocess.Popen(
            command,
            stdin=slave, stdout=slave, stderr=slave, env=environment, close_fds=True,
        )
        os.close(slave)
        self.screen = Screen()
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.reader = threading.Thread(target=self._drain, daemon=True)
        self.reader.start()

    def _drain(self):
        while not self.stopped.is_set():
            ready, _, _ = select.select([self.master], [], [], 0.2)
            if not ready:
                continue
            try:
                chunk = os.read(self.master, 65536)
            except OSError:
                return
            if not chunk:
                return
            with self.lock:
                self.screen.feed(chunk)

    def text(self):
        with self.lock:
            max_row = max((row for row, _ in self.screen.cells), default=0)
            return self.screen.text(rows=max(self.rows + 4, max_row + 1), columns=self.cols)

    def send(self, keys):
        os.write(self.master, keys.encode())

    def expect(self, pattern, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pattern in self.text():
                return
            if self.process.poll() is not None and not self.reader.is_alive():
                break
            time.sleep(0.1)
        if pattern not in self.text():
            raise AssertionError(
                f"Timed out waiting for {pattern!r}.\n--- screen ---\n{self.text()}"
            )

    def alive(self):
        return self.process.poll() is None

    def quit(self):
        self.send("/exit\r")
        return self.process.wait(timeout=15)

    def close(self):
        self.stopped.set()
        self.reader.join(timeout=2)
        if self.alive():
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                # ncurses can swallow SIGTERM while blocked in getch; SIGKILL cannot.
                self.process.kill()
            self.process.wait(timeout=10)
        try:
            os.close(self.master)
        except OSError:
            pass


class TerminalAppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"

    def tearDown(self):
        self.tmp.cleanup()

    def launch(self, rows=24, cols=80, env=None, cli=None):
        session = Session(self.data, rows, cols, env=env, cli=cli)
        self.addCleanup(session.close)
        session.expect("HEIMDALL")
        return session

    def make_fake_systemctl(self, script_body):
        mock = Path(self.tmp.name) / "mock-bin"
        mock.mkdir(exist_ok=True)
        systemctl = mock / "systemctl"
        systemctl.write_text(script_body)
        systemctl.chmod(0o700)
        return {"PATH": f"{mock}:{os.environ.get('PATH', '')}"}

    def make_install_stub(self, script_body):
        stub = Path(self.tmp.name) / "stub-install-services.sh"
        stub.write_text("#!/bin/bash\n" + script_body)
        stub.chmod(0o700)
        return stub

    def make_fake_tailscale(self, script_body):
        mock = Path(self.tmp.name) / "mock-bin"
        mock.mkdir(exist_ok=True)
        tailscale = mock / "tailscale"
        tailscale.write_text("#!/bin/sh\n" + script_body)
        tailscale.chmod(0o700)
        return {"PATH": f"{mock}:{os.environ.get('PATH', '')}"}

    def make_stub_cli(self, status_payload):
        stub = Path(self.tmp.name) / "stub-cli.py"
        stub.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, subprocess, sys\n"
            f"REAL_CLI = {str(ROOT / 'bin/heimdall')!r}\n"
            f"STATUS = {json.dumps(status_payload)!r}\n"
            "if sys.argv[1:] == ['status']:\n"
            "    print(STATUS)\n"
            "    sys.exit(0)\n"
            "sys.exit(subprocess.run([REAL_CLI, *sys.argv[1:]], env=os.environ).returncode)\n"
        )
        stub.chmod(0o700)
        return stub

    def complete_onboarding(self, session, initialize=True):
        session.expect("Welcome  (1/5)")
        session.send(ENTER_KEY)
        session.expect("Prerequisites  (2/5)")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Local state  (3/5)")
        if initialize and not (self.data / "state.json").is_file():
            session.send(DOWN + ENTER_KEY)
            session.expect("Initialize local state")
            session.send("y")
            session.expect("Local state initialized")
            session.send(DOWN + ENTER_KEY)
        else:
            session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Services  (4/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.expect("Finish in local mode")
        session.send(ENTER_KEY)
        session.expect("Overview")
        session.expect("Onboarding saved")

    def test_first_run_opens_onboarding_and_requires_exact_exit(self):
        session = self.launch()
        session.expect("Begin setup")
        # q and Escape must not exit the application.
        session.send("q")
        time.sleep(0.4)
        self.assertTrue(session.alive())
        session.send(ESC)
        time.sleep(0.4)
        self.assertTrue(session.alive())
        # A partial command is not the exact /exit.
        session.send("/exi" + ENTER_KEY)
        session.expect("Unknown command /exi")
        session.send("//exit" + ENTER_KEY)
        session.expect("Unknown command /exit")
        session.send("/exit " + ENTER_KEY)
        session.expect("Unknown command /exit")
        self.assertTrue(session.alive())
        session.send("/exit" + ENTER_KEY)
        self.assertEqual(session.process.wait(timeout=15), 0)
        # Opening and leaving the panel without finishing setup changed nothing.
        self.assertFalse(self.data.exists())

    def test_completed_onboarding_is_saved_and_reused(self):
        session = self.launch()
        self.complete_onboarding(session)
        self.assertTrue((self.data / "state.json").is_file())
        record = json.loads((self.data / "tui.json").read_text())
        self.assertTrue(record["onboarded"])
        self.assertEqual(record["mode"], "local")
        self.assertEqual(record["services"], "skipped")
        self.assertEqual(session.quit(), 0)

        second = self.launch()
        second.expect("Monitor")
        self.assertNotIn("Onboarding —", second.text())
        self.assertEqual(second.quit(), 0)

    def test_canceled_onboarding_leaves_no_completion_record(self):
        session = self.launch()
        session.send(ENTER_KEY)
        session.expect("Prerequisites")
        session.send(ESC)
        session.expect("Welcome")
        session.send("/exit" + ENTER_KEY)
        self.assertEqual(session.process.wait(timeout=15), 0)
        self.assertFalse((self.data / "tui.json").exists())

    def test_existing_state_is_adopted_without_reset(self):
        subprocess.run(
            [str(ROOT / "bin/heimdall"), "ingest", str(ROOT / "tests/fixtures/password-burst.jsonl")],
            env={**os.environ, "HEIMDALL_DATA_DIR": str(self.data)},
            capture_output=True, check=True,
        )
        before = json.loads((self.data / "state.json").read_text())
        self.assertEqual(len(before["alerts"]), 1)

        session = self.launch()
        session.expect("Begin setup")
        session.send(ENTER_KEY)
        session.expect("Prerequisites")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("adopted unchanged")
        session.send(DOWN + ENTER_KEY)
        session.expect("Services  (4/5)")
        session.expect("Monitoring will run standalone")
        session.send(ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.expect("Finish in local mode")
        session.send(DOWN + ENTER_KEY)
        session.expect("Onboarding saved (offline mode)")
        session.expect("10.37.129.4")

        # Normal in-app use: q and Escape stay inside the application.
        session.send("q" + ESC)
        time.sleep(0.4)
        self.assertTrue(session.alive())
        self.assertEqual(session.quit(), 0)

        after = json.loads((self.data / "state.json").read_text())
        self.assertEqual(len(after["alerts"]), 1)
        self.assertEqual(after["alerts"][0]["id"], before["alerts"][0]["id"])

    def test_offline_completion_without_journal_or_state(self):
        # The development Mac has no journalctl; onboarding still completes offline.
        session = self.launch()
        session.expect("Begin setup")
        session.send(ENTER_KEY)
        session.expect("Prerequisites")
        session.expect("SSH journal")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Continue without initializing")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Services  (4/5)")
        self.assertFalse((self.data / "state.json").exists())
        session.send(DOWN + ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.expect("Finish in offline mode")
        session.send(DOWN + ENTER_KEY)
        session.expect("Onboarding saved (offline mode)")
        record = json.loads((self.data / "tui.json").read_text())
        self.assertEqual(record["mode"], "offline")
        self.assertEqual(record["services"], "skipped")
        self.assertFalse((self.data / "state.json").exists())
        self.assertEqual(session.quit(), 0)

    def test_command_bar_navigation_and_config(self):
        session = self.launch()
        self.complete_onboarding(session)
        session.send("/setup" + ENTER_KEY)
        session.expect("Runtime")
        session.send("/providers" + ENTER_KEY)
        session.expect("Discord")
        session.send("/help" + ENTER_KEY)
        session.expect("/overview")
        session.send(ESC)
        session.send("/config {\"threshold\":5}" + ENTER_KEY)
        session.expect("Apply configuration change")
        session.send("y")
        session.expect("Configuration applied")
        config = json.loads((self.data / "state.json").read_text())["config"]
        self.assertEqual(config["threshold"], 5)
        self.assertEqual(session.quit(), 0)

    def test_command_bar_shows_the_dashboard_address(self):
        session = self.launch(cols=110, env=self.make_fake_tailscale("if [ \"$1\" = status ]; then echo '{\"BackendState\":\"Running\"}'; else printf '100.100.1.2\\n'; fi\n"))
        self.complete_onboarding(session)
        session.expect("dashboard http://100.100.1.2:8765")
        # After the transient welcome message clears, the hint shares the row.
        session.send(ESC)
        session.expect("/exit leaves")
        self.assertEqual(session.quit(), 0)

    def test_command_bar_falls_back_to_loopback_without_tailscale(self):
        session = self.launch(cols=110, env=self.make_fake_tailscale("exit 1\n"))
        self.complete_onboarding(session)
        session.expect("dashboard http://127.0.0.1:8765")
        self.assertEqual(session.quit(), 0)

    def test_narrow_terminal_hides_the_dashboard_address(self):
        session = self.launch(rows=24, cols=60,
                              env=self.make_fake_tailscale("if [ \"$1\" = status ]; then echo '{\"BackendState\":\"Running\"}'; else printf '100.100.1.2\\n'; fi\n"))
        self.complete_onboarding(session)
        self.assertNotIn("dashboard http://", session.text())
        self.assertEqual(session.quit(), 0)

    def test_rules_screen_edits_only_the_confirmed_setting(self):
        session = self.launch()
        self.complete_onboarding(session)
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Failure threshold  4")
        session.send("2")
        session.expect("Edit window")
        session.send("600" + ENTER_KEY)
        session.expect("Set window (seconds) to 600")
        session.send(ESC)

        session.send("/rules" + ENTER_KEY)
        session.expect("Window (seconds)  300")
        session.send("1")
        session.expect("Edit failure threshold")
        session.send("-5" + ENTER_KEY)
        session.expect("using digits 0")
        session.send("1" + ENTER_KEY)
        session.expect("Set failure threshold to 1")
        session.send("y")
        session.expect("Invalid configuration patch")
        session.send(ESC)

        session.send("/rules" + ENTER_KEY)
        session.expect("Failure threshold  4")
        session.send("3")
        session.expect("Edit retention")
        session.send("90" + ENTER_KEY)
        session.expect("Set retention (days) to 90")
        session.send("y")
        session.expect("Configuration applied")
        state = json.loads((self.data / "state.json").read_text())
        self.assertEqual(state["config"], {"threshold": 4, "window_seconds": 300, "retention_days": 90})
        self.assertEqual([change["patch"] for change in state["config_history"]], [{"retention_days": 90}])
        self.assertEqual(session.quit(), 0)

    def test_narrow_screen_shows_guidance_and_stays_controllable(self):
        session = Session(self.data, rows=20, cols=40)
        self.addCleanup(session.close)
        session.expect("Resize to 48")
        session.send("/exit" + ENTER_KEY)
        self.assertEqual(session.process.wait(timeout=15), 0)

    def test_five_step_order_and_skip_records_skipped(self):
        env = self.make_fake_systemctl("#!/bin/sh\necho LoadState=not-found\n")
        session = self.launch(env=env)
        self.assertEqual(
            tui.ONBOARDING_STEPS,
            ("Welcome", "Prerequisites", "Local state", "Services", "Finish"),
        )
        session.expect("Welcome  (1/5)")
        session.send(ENTER_KEY)
        session.expect("Prerequisites  (2/5)")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Local state  (3/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Initialize local state")
        session.send("y")
        session.expect("Local state initialized")
        session.send(DOWN + ENTER_KEY)

        session.expect("Services  (4/5)")
        screen = session.text()
        self.assertIn("Onboarding — Services", screen)
        self.assertIn("/etc/systemd/system", screen)
        self.assertIn("monitor + two timers", screen)
        self.assertIn("SELinux relabeling", screen)
        self.assertIn("standalone CLI-started monitor", screen)
        self.assertIn("Install services now", screen)
        self.assertIn("Skip and manage manually", screen)

        # Esc goes back to Local state, Enter advances back to Services.
        session.send(ESC)
        session.expect("Local state  (3/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Services  (4/5)")

        # Skip advances to Finish and records "skipped".
        session.send(DOWN + ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.send(ENTER_KEY)
        session.expect("Onboarding saved")
        record = json.loads((self.data / "tui.json").read_text())
        self.assertEqual(record["services"], "skipped")
        self.assertEqual(session.quit(), 0)

    def test_services_install_runs_stub_and_records_installed(self):
        marker = Path(self.tmp.name) / "install.marker"
        stub = self.make_install_stub(
            f'printf "installed\\n" > {str(marker)!r}\n'
            'echo "Stub service install complete"\n'
            "exit 0\n"
        )
        env = self.make_fake_systemctl("#!/bin/sh\necho LoadState=not-found\n")
        env["HEIMDALL_INSTALL_SCRIPT"] = str(stub)
        session = self.launch(env=env)

        session.expect("Welcome  (1/5)")
        session.send(ENTER_KEY)
        session.expect("Prerequisites  (2/5)")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Local state  (3/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Initialize local state")
        session.send("y")
        session.expect("Local state initialized")
        session.send(DOWN + ENTER_KEY)

        session.expect("Services  (4/5)")
        session.expect("Install services now")
        session.send(ENTER_KEY)
        session.expect("sudo itself will ask")
        session.expect("never sees")
        session.expect("Stub service install complete")
        session.expect("Press Enter to return to Heimdall")
        session.send(ENTER_KEY)

        session.expect("Onboarding — Services")
        session.expect("Services  (4/5)")
        session.expect("Installer finished (exit 0)")
        session.expect("Continue")
        self.assertTrue(marker.is_file())

        session.send(ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.send(ENTER_KEY)
        session.expect("Onboarding saved")
        record = json.loads((self.data / "tui.json").read_text())
        self.assertEqual(record["services"], "installed")
        self.assertEqual(session.quit(), 0)

    def test_services_install_failure_shows_honestly_and_allows_skip(self):
        stub = self.make_install_stub(
            'echo "Stub failure: administrator permission denied"\n'
            "exit 2\n"
        )
        env = self.make_fake_systemctl("#!/bin/sh\necho LoadState=not-found\n")
        env["HEIMDALL_INSTALL_SCRIPT"] = str(stub)
        session = self.launch(env=env)

        session.expect("Welcome  (1/5)")
        session.send(ENTER_KEY)
        session.expect("Prerequisites  (2/5)")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Local state  (3/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Initialize local state")
        session.send("y")
        session.expect("Local state initialized")
        session.send(DOWN + ENTER_KEY)

        session.expect("Services  (4/5)")
        session.send(ENTER_KEY)
        session.expect("Stub failure: administrator permission denied")
        session.expect("Press Enter to return to Heimdall")
        session.send(ENTER_KEY)

        session.expect("Service installation failed (exit 2)")
        session.expect("Retry installation")
        session.expect("Skip and manage manually")

        session.send(DOWN + ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.send(ENTER_KEY)
        session.expect("Onboarding saved")
        record = json.loads((self.data / "tui.json").read_text())
        self.assertEqual(record["services"], "skipped")
        self.assertEqual(session.quit(), 0)

    def test_services_already_installed_shows_continue_and_records_existing(self):
        stub_cli = self.make_stub_cli({
            "monitor": {
                "state": "running",
                "coverage": "available",
                "manager": "systemd",
                "service": {
                    "manager": "systemd",
                    "unit": "heimdall-monitor.service",
                    "active_state": "active",
                    "sub_state": "running",
                },
            },
            "counts": {"events": 3, "alerts": 0, "needs_review": 0},
            "providers": {"discord": "disabled", "virustotal": "disabled"},
            "mode": "live",
            "config": {"threshold": 4, "window_seconds": 300, "retention_days": 60},
        })
        session = self.launch(cli=stub_cli)
        session.expect("Welcome  (1/5)")
        session.send(ENTER_KEY)
        session.expect("Prerequisites  (2/5)")
        session.send(DOWN + DOWN + ENTER_KEY)
        session.expect("Local state  (3/5)")
        session.send(DOWN + ENTER_KEY)
        session.expect("Initialize local state")
        session.send("y")
        session.expect("Local state initialized")
        session.send(DOWN + ENTER_KEY)

        session.expect("Services  (4/5)")
        session.expect("Services already installed and healthy")
        screen = session.text()
        self.assertIn("running", screen)
        self.assertIn("available", screen)
        self.assertIn("Continue", screen)
        self.assertNotIn("Install services now", screen)

        session.send(ENTER_KEY)
        session.expect("Finish  (5/5)")
        session.send(ENTER_KEY)
        session.expect("Onboarding saved")
        record = json.loads((self.data / "tui.json").read_text())
        self.assertEqual(record["services"], "existing")
        self.assertEqual(session.quit(), 0)

    def test_services_graceful_degradation_when_standalone_or_no_systemd(self):
        cases = (
            ("env-standalone", {"HEIMDALL_MONITOR_MANAGER": "standalone"}),
            (
                "not-booted",
                self.make_fake_systemctl(
                    '#!/bin/sh\necho "System has not been booted with systemd" >&2\nexit 1\n'
                ),
            ),
        )
        for label, env in cases:
            with self.subTest(case=label):
                data = Path(self.tmp.name) / f"data-{label}"
                session = Session(data, env=env)
                self.addCleanup(session.close)
                session.expect("Welcome  (1/5)")
                session.send(ENTER_KEY)
                session.expect("Prerequisites  (2/5)")
                session.send(DOWN + DOWN + ENTER_KEY)
                session.expect("Local state  (3/5)")
                session.send(DOWN + DOWN + ENTER_KEY)
                session.expect("Services  (4/5)")
                session.expect("Monitoring will run standalone")
                screen = session.text()
                self.assertIn("Continue", screen)
                self.assertNotIn("Install services now", screen)
                session.send(ENTER_KEY)
                session.expect("Finish  (5/5)")
                session.send(DOWN + ENTER_KEY)
                session.expect("Onboarding saved (offline mode)")
                record = json.loads((data / "tui.json").read_text())
                self.assertEqual(record["services"], "skipped")
                self.assertEqual(session.quit(), 0)

    def test_setup_page_offers_service_installer_and_shows_status(self):
        marker = Path(self.tmp.name) / "setup-install.marker"
        stub = self.make_install_stub(
            f'printf "setup-installed\\n" > {str(marker)!r}\n'
            'echo "Setup installer complete"\n'
            "exit 0\n"
        )
        env = self.make_fake_systemctl("#!/bin/sh\necho LoadState=not-found\n")
        env["HEIMDALL_INSTALL_SCRIPT"] = str(stub)
        session = self.launch(env=env)
        self.complete_onboarding(session)

        session.send("/setup" + ENTER_KEY)
        session.expect("Services  /  Not installed")
        session.send(DOWN + DOWN + DOWN + ENTER_KEY)
        session.expect("Install systemd services")
        dialog = session.text()
        self.assertIn("/etc/systemd/system", dialog)
        self.assertIn("SELinux relabeling", dialog)
        self.assertIn("y install", dialog)

        session.send("y")
        session.expect("sudo itself will ask")
        session.expect("Setup installer complete")
        session.expect("Press Enter to return to Heimdall")
        session.send(ENTER_KEY)

        session.expect("Service installation")
        self.assertTrue(marker.is_file())
        session.send(ESC)
        session.expect("Services  /  Not installed")
        self.assertEqual(session.quit(), 0)

    def launch_wide_with_stub_status(self):
        """A 120-column session whose `status` comes from a stub CLI.

        Alerts and events pass through to the real CLI against the fixture
        state, so the Overview panel combines stubbed monitor health with
        the real retained records of the synthetic burst.
        """
        subprocess.run(
            [str(ROOT / "bin/heimdall"), "ingest", str(ROOT / "tests/fixtures/password-burst.jsonl")],
            env={**os.environ, "HEIMDALL_DATA_DIR": str(self.data)},
            capture_output=True, check=True,
        )
        stub_cli = self.make_stub_cli({
            "monitor": {
                "state": "running",
                "coverage": "available",
                "coverage_since": int(time.time()) - 3600,
                "manager": "systemd",
                "service": {
                    "manager": "systemd",
                    "unit": "heimdall-monitor.service",
                    "active_state": "active",
                    "sub_state": "running",
                },
            },
            "counts": {"events": 8, "alerts": 1, "needs_review": 1},
            "config": {"threshold": 4, "window_seconds": 300, "retention_days": 60},
            "discord": {"configured": True, "enabled": False, "pending": 0, "delivered": 2},
            "providers": {"discord": "disabled", "virustotal": "disabled"},
            "mode": "live",
        })
        session = Session(self.data, rows=40, cols=120, cli=stub_cli)
        self.addCleanup(session.close)
        return session

    def test_overview_status_panel_on_wide_screen(self):
        session = self.launch_wide_with_stub_status()
        self.complete_onboarding(session)
        screen = session.text()
        # Panel sections built from the stubbed status and real events.
        self.assertIn("MAIN", screen)
        self.assertIn("ADVANCED", screen)
        self.assertIn("RECENT ACTIVITY", screen)
        self.assertIn("systemd service", screen)
        self.assertIn("events       8", screen)
        # The synthetic burst renders as failure markers in recent activity.
        self.assertIn("FAIL", screen)
        # The main Overview content keeps the left workspace beside the panel.
        self.assertIn("Monitor  /  running", screen)
        self.assertIn("Pause monitoring", screen)
        self.assertEqual(session.quit(), 0)

    def test_overview_panel_hidden_on_narrow_screen(self):
        session = self.launch()
        self.complete_onboarding(session)
        screen = session.text()
        self.assertIn("Monitor", screen)
        # Below the panel's width the Overview keeps the full width: content wins.
        self.assertNotIn("RECENT ACTIVITY", screen)
        self.assertNotIn("ADVANCED", screen)
        self.assertNotIn("MAIN", screen)
        session.send(DOWN)
        time.sleep(0.3)
        self.assertTrue(session.alive())
        self.assertEqual(session.quit(), 0)

    def test_overview_panel_yields_to_dialog_and_returns(self):
        session = self.launch_wide_with_stub_status()
        self.complete_onboarding(session)
        session.expect("RECENT ACTIVITY")
        session.send(ENTER_KEY)  # The Monitor item opens its detail dialog.
        session.expect("Monitor status")
        self.assertNotIn("RECENT ACTIVITY", session.text())
        session.send(ESC)
        session.expect("RECENT ACTIVITY")
        self.assertEqual(session.quit(), 0)

    def test_old_tui_record_without_services_loads_and_opens_overview(self):
        self.data.mkdir(parents=True, mode=0o700)
        (self.data / "tui.json").write_text(
            json.dumps({"onboarded": True, "mode": "local", "completed_at": 1700000000}) + "\n"
        )
        loaded = tui.load_record(self.data)
        self.assertIsNotNone(loaded)
        self.assertNotIn("services", loaded)
        session = self.launch()
        session.expect("Monitor")
        self.assertNotIn("Onboarding —", session.text())
        self.assertEqual(session.quit(), 0)


class ConnectionViewTest(unittest.TestCase):
    def test_connection_dialog_shows_ssh_sources(self):
        panel = tui.Panel.__new__(tui.Panel)
        panel.command = lambda *args: {
            "ssh": {"status": "available", "active": [{"address": "10.0.0.1"}], "history": [{"address": "10.0.0.2", "username": "alice"}]},
        }
        shown = []
        panel.show = lambda title, detail, *args: shown.append((title, detail, *args))
        panel.open_connections()
        self.assertEqual(shown[0][0], "Connections")
        self.assertIn("Connected / 10.0.0.1", shown[0][1])
        self.assertIn("Previous login / 10.0.0.2 / alice", shown[0][1])
        self.assertIn(ord("s"), shown[0][2])


class RecordTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"

    def tearDown(self):
        self.tmp.cleanup()

    def test_record_roundtrip_is_private_and_atomic(self):
        self.assertIsNone(tui.load_record(self.data))
        tui.save_record(self.data, "local")
        record = tui.load_record(self.data)
        self.assertEqual(record["mode"], "local")
        self.assertEqual(record["onboarded"], True)
        self.assertNotIn("services", record)
        self.assertEqual((self.data / "tui.json").stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.data.stat().st_mode & 0o777, 0o700)

        for services_value in ("installed", "existing", "skipped"):
            with self.subTest(services=services_value):
                tui.save_record(self.data, "local", services=services_value)
                updated = tui.load_record(self.data)
                self.assertEqual(updated["services"], services_value)
        with self.assertRaises(ValueError):
            tui.save_record(self.data, "local", services="bogus")

    def test_old_record_without_services_field_loads_cleanly(self):
        self.data.mkdir(parents=True)
        (self.data / "tui.json").write_text('{"onboarded": true, "mode": "offline", "completed_at": 1700000000}\n')
        record = tui.load_record(self.data)
        self.assertEqual(record, {"onboarded": True, "mode": "offline", "completed_at": 1700000000})

    def test_classify_services_honest_states(self):
        healthy = tui.classify_services(
            {"mode": "live", "monitor": {"manager": "systemd", "state": "running", "coverage": "available", "service": {"active_state": "active"}}},
            manager_env="auto",
            systemd_status=(True, ""),
        )
        self.assertEqual(healthy["kind"], "existing")
        self.assertTrue(healthy["healthy"])

        unhealthy = tui.classify_services(
            {"mode": "live", "monitor": {"manager": "systemd", "state": "error", "coverage": "unavailable", "service": {"active_state": "active"}}},
            manager_env="auto",
            systemd_status=(True, ""),
        )
        self.assertEqual(unhealthy["kind"], "existing")
        self.assertFalse(unhealthy["healthy"])

        installable = tui.classify_services(
            {"mode": "live", "monitor": {"manager": "standalone", "state": "stopped", "coverage": "unavailable", "service": {"manager": "standalone"}}},
            manager_env="auto",
            systemd_status=(True, ""),
        )
        self.assertEqual(installable["kind"], "installable")

        no_systemd = tui.classify_services(
            {"mode": "live", "monitor": {"manager": "standalone", "state": "stopped", "coverage": "unavailable", "service": {"manager": "standalone"}}},
            manager_env="auto",
            systemd_status=(False, "systemctl is not available on this system."),
        )
        self.assertEqual(no_systemd["kind"], "standalone")

        env_standalone = tui.classify_services(
            {"mode": "live", "monitor": {"manager": "systemd", "state": "running", "coverage": "available", "service": {"active_state": "active"}}},
            manager_env="standalone",
            systemd_status=(True, ""),
        )
        self.assertEqual(env_standalone["kind"], "standalone")

    def test_corrupt_record_is_treated_as_unfinished(self):
        self.data.mkdir(parents=True)
        (self.data / "tui.json").write_text("{not json")
        self.assertIsNone(tui.load_record(self.data))
        (self.data / "tui.json").write_text('{"onboarded": false}')
        self.assertIsNone(tui.load_record(self.data))

    def test_journal_access_supports_sshd_unit(self):
        mock = self.data / "mock-bin"
        mock.mkdir(parents=True)
        journal = mock / "journalctl"
        journal.write_text(
            "#!/usr/bin/env python3\nimport json, sys\n"
            "if 'sshd' in sys.argv:\n"
            "    print(json.dumps({'__CURSOR': 'c1'}))\n"
        )
        journal.chmod(0o700)
        old_path = os.environ.get("PATH", "")
        old_unit = os.environ.get("HEIMDALL_SSH_UNIT")
        os.environ["PATH"] = str(mock) + ":" + old_path
        os.environ["HEIMDALL_SSH_UNIT"] = "sshd"
        try:
            state, detail = tui.journal_access()
            self.assertEqual(state, "Readable")
            self.assertIn("sshd", detail)
        finally:
            os.environ["PATH"] = old_path
            if old_unit is None:
                os.environ.pop("HEIMDALL_SSH_UNIT", None)
            else:
                os.environ["HEIMDALL_SSH_UNIT"] = old_unit


class LauncherTest(unittest.TestCase):
    def test_noninteractive_default_remains_help(self):
        result = subprocess.run(
            [str(ROOT / "bin/heimdall")], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage: heimdall [OPTION | COMMAND]", result.stdout)

    def test_explicit_help_lists_console_and_dashboard(self):
        result = subprocess.run(
            [str(ROOT / "bin/heimdall"), "--help"], capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--console, tui", result.stdout)
        self.assertIn("dashboard [OPTIONS]", result.stdout)

    def test_dashboard_command_passes_help_to_the_server(self):
        result = subprocess.run(
            [str(ROOT / "bin/heimdall"), "dashboard", "--help"],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--host", result.stdout)
        self.assertIn("--port", result.stdout)

    def test_noninteractive_console_refuses_with_guidance(self):
        for alias in ("--console", "tui"):
            with self.subTest(alias=alias):
                result = subprocess.run(
                    [str(ROOT / "bin/heimdall"), alias], capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 1)
                self.assertIn("needs an interactive terminal", result.stderr)


if __name__ == "__main__":
    unittest.main()
