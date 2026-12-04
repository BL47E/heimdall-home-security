"""Heimdall's local terminal application.

The shell CLI owns every state change; this panel only calls it and renders
results. Opening the panel never modifies accounts, groups, network, firewall
or services. Leaving the application requires the typed /exit command, so a
stray key cannot end a session.
"""

from dataclasses import dataclass
import getpass
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import time
from typing import Callable
import warnings
import xml.etree.ElementTree as ET

_LIB_DIR = str(Path(__file__).resolve().parent)
if _LIB_DIR not in sys.path:
    sys.path.insert(0, _LIB_DIR)
import dashboard_supervisor
import service
import ssh_unit
import tui_stats
import tui_theme

try:
    import curses
except ImportError:
    curses = None


PAGES = ("Overview", "Setup", "Providers", "Demo")
ONBOARDING_STEPS = ("Welcome", "Prerequisites", "Local state", "Services", "Finish")
ENTER = (10, 13)
MIN_ROWS, MIN_COLS = 14, 48
#: Below this width the Overview status panel hides entirely; content wins.
PANEL_MIN_COLS = 100
RECORD_NAME = "tui.json"
REPO_ROOT = Path(_LIB_DIR).parent
DEFAULT_INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install-services.sh"
_REAL_CLI = (REPO_ROOT / "bin" / "heimdall").resolve()

INSTALL_EXPLANATION = (
    "• Six systemd units under /etc/systemd/system",
    "• Boot enablement of monitor + two timers",
    "• SELinux relabeling of two repo executables on enforcing Fedora",
    "• Any standalone CLI-started monitor runner will be stopped first",
)

WELCOME = """Heimdall watches this machine's SSH journal and records explainable local alerts.

The panel reads and controls Heimdall through its existing commands only. Opening it changes no accounts, groups, network, firewall or services, and nothing is sent anywhere.

Setup checks the runtime, SSH journal access, private local state and background services. Finish in local mode for live monitoring, or offline mode to explore the labelled demo first."""

COMMAND_HELP = """/overview  /setup  /providers  /demo    Open a page
/rules    View or edit rule settings
/refresh    Reload monitor status and lists
/config {"threshold":5}    Apply a validated settings patch (asks first)
/help    Show this list
/exit    Leave Heimdall

Anything else is unknown. Leaving normally requires the exact command /exit; Ctrl+C also interrupts the process and restores the terminal."""

RULE_FIELDS = (
    ("threshold", "Failure threshold"),
    ("window_seconds", "Window (seconds)"),
    ("retention_days", "Retention (days)"),
)


@dataclass(frozen=True)
class Item:
    title: str
    detail: str
    action: Callable


def run(*command, secret=None, timeout=10):
    # A child CLI cannot read navigation keys or print directly into the panel.
    return subprocess.run(
        command, stdin=subprocess.DEVNULL if secret is None else None,
        input=secret, capture_output=True, text=True, errors="replace",
        timeout=timeout,
    )


def journal_access():
    if not shutil.which("journalctl"):
        return "Unavailable", "Live SSH monitoring needs the systemd journal."
    try:
        unit = ssh_unit.resolve_ssh_unit(probe_journal=True)
        check = run("journalctl", "-u", unit, "-n", "1", "--no-pager", "-o", "json")
        if check.returncode == 0 and check.stdout.strip():
            record = json.loads(check.stdout)
            if isinstance(record, dict) and record.get("__CURSOR"):
                return "Readable", f"This login can read an SSH journal record ({unit})."
        detail = check.stderr.lower()
        if any(hint in detail for hint in ("permission", "access", "not seeing messages")):
            return "Access needed", "Ask the system administrator to review journal access for this login."
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "Check failed", "Run the journal check in the Permissions guide from the Linux terminal."
    return "Unverified", f"The journal returned no readable SSH records for {unit}. Check the SSH service and its logs."


SERVICE_RECORD_VALUES = ("installed", "existing", "skipped")


def resolve_install_script():
    """Return the service installer script path (env-overridable for tests)."""
    override = os.environ.get("HEIMDALL_INSTALL_SCRIPT", "").strip()
    return Path(override) if override else DEFAULT_INSTALL_SCRIPT


def systemd_available():
    """Return (available, reason) for the host systemd service manager."""
    if not shutil.which("systemctl"):
        return False, "systemctl is not available on this system."
    try:
        check = run(
            "systemctl", "--system", "--no-ask-password",
            "show", "--no-pager", "--property=LoadState", service.UNIT,
            timeout=3,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "Cannot reach systemd on this system."
    if "LoadState=" in check.stdout:
        return True, ""
    detail = check.stderr.strip()
    lower = detail.lower()
    if "not been booted with systemd" in lower or "failed to connect to bus" in lower:
        return False, "This host is not booted with systemd."
    return False, detail or "Cannot inspect systemd on this system."


def ssh_service_status():
    """Report the SSH service and its boot setting without changing either."""
    try:
        unit = ssh_unit.resolve_ssh_unit(probe_journal=True)
        check = run("systemctl", "--system", "--no-ask-password", "show",
                    "--no-pager", "--property=LoadState,ActiveState,UnitFileState",
                    f"{unit}.service", timeout=3)
        fields = dict(line.split("=", 1) for line in check.stdout.splitlines() if "=" in line)
        if check.returncode or fields.get("LoadState") != "loaded":
            return "SSH unknown"
        active = fields.get("ActiveState")
        boot = fields.get("UnitFileState")
        state = {"active": "running", "inactive": "stopped", "failed": "failed",
                 "activating": "starting", "deactivating": "stopping"}.get(active, "unknown")
        if boot in ("disabled", "masked", "masked-runtime"):
            return f"SSH {state} ({'masked' if boot.startswith('masked') else 'boot disabled'})"
        if boot not in ("enabled", "enabled-runtime"):
            return f"SSH {state} (boot {boot or 'unknown'})"
        return f"SSH {state}"
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return "SSH unknown"


def parse_nmap_os(output):
    """Extract OS guesses from Nmap XML, never claiming a device identity."""
    root = ET.fromstring(output)
    matches = root.findall("./host/os/osmatch")
    if not matches:
        return "Unknown — Nmap did not find an operating system match."
    lines = []
    for match in matches[:3]:
        name = match.get("name", "Unknown")
        accuracy = match.get("accuracy", "?")
        lines.append(f"{name} (Nmap match: {accuracy}%)")
    return "\n".join(lines)


def trusted_system_program(name):
    """Find an administrator-owned executable without trusting the user's PATH."""
    if name not in ("nmap", "sudo"):
        return None
    try:
        binary = Path("/usr/bin", name).resolve(strict=True)
        for path in (binary, *binary.parents):
            info = path.stat()
            if info.st_uid != 0 or info.st_mode & 0o022:
                return None
        if not binary.is_file() or not os.access(binary, os.X_OK):
            return None
        return str(binary)
    except OSError:
        return None


def classify_services(status_data, manager_env=None, systemd_status=None):
    """Classify service setup state as existing, installable, or standalone."""
    selection = (
        os.environ.get("HEIMDALL_MONITOR_MANAGER", "auto").strip()
        if manager_env is None else manager_env
    ) or "auto"
    status_data = status_data or {}
    monitor = status_data.get("monitor") or {}
    svc = monitor.get("service") or {}
    mode = status_data.get("mode") or "live"
    manager = monitor.get("manager") or svc.get("manager") or "unavailable"
    active_state = svc.get("active_state", "")
    mon_state = monitor.get("state", "unverified")
    coverage = monitor.get("coverage", "unavailable")
    unit = svc.get("unit") or service.UNIT
    error = svc.get("error") or monitor.get("last_error") or ""

    def result(kind, reason="", healthy=False):
        return {
            "kind": kind,
            "healthy": healthy,
            "reason": reason,
            "state": mon_state,
            "coverage": coverage,
            "manager": manager,
            "active_state": active_state,
            "unit": unit,
            "error": error,
        }

    if selection == "standalone":
        return result("standalone", "HEIMDALL_MONITOR_MANAGER=standalone is set; monitoring will run standalone.")
    if selection not in ("auto", "standalone", "systemd"):
        return result("standalone", error or "HEIMDALL_MONITOR_MANAGER must be auto, standalone or systemd; monitoring will run standalone.")
    if mode == "fixture" or svc.get("applicable") is False or svc.get("standalone_only") is True:
        reason = (
            "Fixture state uses standalone mode; live services are not installed here."
            if mode == "fixture" or svc.get("applicable") is False
            else "Manager reported standalone-only mode; monitoring will run standalone."
        )
        return result("standalone", reason)
    if manager == "systemd" and active_state == "active":
        return result("existing", healthy=(mon_state == "running" and coverage == "available"))

    systemd_ok, systemd_reason = systemd_available() if systemd_status is None else systemd_status
    if manager == "systemd":
        note = error or f"Unit {unit} is {active_state or 'inactive'} (state: {mon_state}, coverage: {coverage})."
        return result("installable", note)
    if manager == "standalone":
        if systemd_ok:
            return result("installable")
        return result("standalone", systemd_reason or "Systemd is unavailable; monitoring will run standalone.")

    unusable = ("belongs to systemd", "cannot inspect", "ambiguous", "not been booted", "must be auto")
    if not systemd_ok or any(marker in error.lower() for marker in unusable):
        return result("standalone", error or systemd_reason or "Systemd is unavailable; monitoring will run standalone.")
    if "identity does not match" in error.lower() or "requested systemd" in error.lower():
        return result("installable", error)
    return result("standalone", error or systemd_reason or "Systemd service inspection is unavailable; monitoring will run standalone.")


def load_record(data):
    """Return the saved onboarding record, or None when setup has not completed."""
    try:
        record = json.loads((Path(data) / RECORD_NAME).read_text())
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and record.get("onboarded") is True else None


def save_record(data, mode, services=None):
    """Persist onboarding completion atomically in the private state directory."""
    data = Path(data)
    if data.is_symlink():
        raise ValueError("State directory must not be a symbolic link")
    if services is not None and services not in SERVICE_RECORD_VALUES:
        raise ValueError(f"Unsupported services status: {services}")
    data.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(data, 0o700)
    record = {"onboarded": True, "mode": mode, "completed_at": int(time.time())}
    if services is not None:
        record["services"] = services
    payload = json.dumps(record, indent=2) + "\n"
    handle, temporary = tempfile.mkstemp(dir=data, prefix=".tui.")
    try:
        with os.fdopen(handle, "w") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, data / RECORD_NAME)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


class Panel:
    def __init__(self, screen, cli, data):
        self.screen, self.cli, self.data = screen, cli, Path(data)
        self.record = load_record(self.data)
        self.onboarding = 0 if self.record is None else None
        self.page, self.cursor, self.offset = 0, 0, 0
        self.dialog = None
        self.dialog_keys = {}
        self.dialog_hint = ""
        self.scroll = 0
        self.status = {}
        self.status_error = ""
        self.ready = False
        self.alerts = []
        self.alerts_error = ""
        self.journal = ("Unchecked", "")
        self.service_info = None
        self.services_choice = None
        self.service_install_outcome = None
        self.command_text = ""
        self.command_mode = False
        self.rule_field = None
        self.message = ""
        self.events = []
        self.events_error = ""
        # Where the dashboard serves, resolved on refresh through the same
        # Tailscale-or-loopback discovery the dashboard supervisor uses.
        self.dashboard_address = ""
        self.ssh_status = "SSH unknown"
        # Grayscale theme from the owner-approved control-panel palette
        # (docs/control-panel-design.md), shared through lib/tui_theme.py:
        # white primary text on a genuine black canvas, gray secondary,
        # quiet and rule tones. Green, yellow and red stay reserved for
        # the connection dots and state markers alone. Without colors the
        # panel falls back honestly to plain curses attributes.
        self.heading = curses.A_BOLD
        self.secondary = self.quiet = self.rule = self.muted = curses.A_DIM
        self.ok = self.warn = self.bad = 0
        self.connection_active = self.connection_previous = 0
        self.normal = 0
        self.selected = curses.A_REVERSE | curses.A_BOLD
        self.role_attrs = dict.fromkeys(tui_theme.PAIR_NUMBERS, 0)
        self.theme_colors = False
        try:
            # Colors never activated before: start_color() was never called,
            # so the color block below could never engage. It stays guarded
            # so a terminal without colors still opens the panel.
            curses.start_color()
        except curses.error:
            pass
        else:
            self.theme_colors = tui_theme.init_pairs(curses)
        if self.theme_colors:
            def pair(role):
                return curses.color_pair(tui_theme.pair_for(role))
            self.normal = pair("primary")
            self.heading = curses.A_BOLD | self.normal
            self.selected = curses.A_REVERSE | curses.A_BOLD | self.normal
            self.role_attrs = {role: pair(role) for role in tui_theme.PAIR_NUMBERS}
            if getattr(curses, "COLORS", 0) < 256:
                # 8/16-color terminal: every gray collapses to white, so dim
                # the supporting roles to keep the hierarchy readable.
                for role in ("secondary", "quiet", "rule"):
                    self.role_attrs[role] |= curses.A_DIM
            self.secondary = self.role_attrs["secondary"]
            self.quiet = self.role_attrs["quiet"]
            self.rule = self.role_attrs["rule"]
            self.muted = self.quiet
            self.ok = self.role_attrs["ok"]
            self.warn = self.role_attrs["warn"]
            self.bad = self.role_attrs["bad"]
            self.connection_active = self.ok
            self.connection_previous = self.warn
        screen.bkgd(" ", self.normal)

    # -- data access ---------------------------------------------------------

    def command(self, *args, raw=False, secret=None, timeout=10):
        result = run(self.cli, *args, secret=secret, timeout=timeout)
        if result.returncode:
            error = result.stderr.strip() if secret is None else "Heimdall rejected the credential."
            raise ValueError(error or f"Heimdall exited with status {result.returncode}.")
        return result.stdout if raw else json.loads(result.stdout)

    def inspect_services(self):
        """Return classified service installation state without creating uninitialized local state."""
        status_data = self.status
        if not status_data:
            if Path(self.cli).resolve() != _REAL_CLI and not self.status_error:
                try:
                    status_data = self.command("status")
                except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                    return classify_services({"monitor": {"manager": "unavailable", "last_error": str(error)}})
            else:
                svc = service.inspect(REPO_ROOT.resolve(), self.data.resolve())
                status_data = {
                    "mode": "live",
                    "monitor": {
                        "manager": svc.get("manager", "unavailable"),
                        "state": "uninitialized" if not self.ready else "unverified",
                        "coverage": "unavailable",
                        "last_error": self.status_error or svc.get("error"),
                        "service": svc,
                    },
                }
        return classify_services(status_data)

    def refresh(self):
        self.ready = (self.data / "state.json").is_file()
        self.status, self.status_error = {}, ""
        self.alerts, self.alerts_error = [], ""
        self.events, self.events_error = [], ""
        self.dashboard_address = dashboard_supervisor.dashboard_address()
        self.ssh_status = ssh_service_status()
        if self.ready or self.data.is_symlink():
            try:
                self.status = self.command("status")
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.status_error = str(error)
        step_name = ONBOARDING_STEPS[self.onboarding] if self.onboarding is not None else None
        if self.page == 1 or step_name == "Prerequisites":
            self.journal = journal_access()
        if self.page == 1 or step_name == "Services":
            self.service_info = self.inspect_services()
        if self.page == 0 and self.status:
            try:
                self.alerts = self.command("alerts")
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.alerts_error = str(error)
            if self.onboarding is None:
                # The permanent Overview status panel shares this refresh
                # cycle; no extra CLI calls happen while drawing.
                try:
                    self.events = self.command("events")
                except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                    self.events_error = str(error)

    # -- dialogs -------------------------------------------------------------

    def show(self, title, content, keys=None, hint=""):
        self.dialog = (title, content)
        self.dialog_keys = dict(keys or {})
        self.dialog_hint = hint
        self.scroll = 0

    def confirm(self, title, body, action):
        def run_confirmed():
            action()
            self.refresh()
        self.show(title, body + "\n\nPress y to confirm or Esc to go back.",
                  {ord("y"): run_confirmed}, "y confirm")

    def permissions(self):
        try:
            unit = ssh_unit.resolve_ssh_unit(probe_journal=True)
        except ValueError:
            unit = "ssh"
        self.show("Review journal permissions", f"""On the monitored Linux system, run this as the account that will use Heimdall.

journalctl -u {unit} -n 1 --no-pager -o json

A record confirms read access. An empty result can also mean that the SSH service has written no records. Check the service and its logs before changing permissions.

If access is denied, ask the system administrator to review systemd-journal membership for your account. This group can read system logs beyond SSH. If approved, run the command below on that system, then sign out and sign back in.

sudo usermod -aG systemd-journal "$USER"

Press r in Setup after signing back in. Use your regular login for Heimdall.""")

    # -- actions -------------------------------------------------------------

    def credential(self, provider):
        if not self.status:
            self.show("Set up local state", "Initialize private local state before saving a credential.")
            return
        # Pause curses while getpass uses the real terminal with echo disabled.
        curses.def_prog_mode()
        curses.endwin()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                print(f"\n{provider} setup. Press Enter to cancel.", flush=True)
                if provider == "Discord":
                    print("Use a webhook for a channel you control and approve.", flush=True)
                value = getpass.getpass("Discord webhook URL: " if provider == "Discord" else "VirusTotal API key: ")
            if value:
                self.command(provider.lower(), "configure", secret=value + "\n")
                self.refresh()
                self.show(provider, "Credential saved in private local state."
                          + (" Open Enable Discord delivery when the channel is ready."
                             if provider == "Discord" else " Use the CLI to request a lookup for an eligible public IP."))
        except (getpass.GetPassWarning, EOFError, KeyboardInterrupt):
            self.show(provider, "Setup canceled. Enter credentials in a terminal that supports hidden input.")
        finally:
            curses.reset_prog_mode()
            self.screen.clear()
            try:
                curses.curs_set(0)
            except curses.error:
                pass

    def set_monitor(self, action):
        result = self.command("monitor", action)["monitor"]
        self.show("Monitor status", f"State  {result['state']}\nCoverage  {result['coverage']}"
                  + (f"\n\n{result['last_error']}" if result.get("last_error") else ""))

    def start_monitor(self):
        if not self.status:
            self.show("Before starting", "Initialize private local state first.")
        elif self.status.get("mode") == "fixture":
            self.show("Sample data", "Use a separate live state directory to start SSH monitoring.")
        elif self.status["monitor"]["state"] == "running":
            self.show("Monitor already running", "Open the monitor status for the current journal coverage.")
        elif self.journal[0] != "Readable" and journal_access()[0] != "Readable":
            self.show("Before starting", "Verify SSH journal access in Setup and refresh with r.")
        else:
            self.set_monitor("start")

    def stop_monitor(self):
        self.confirm("Pause monitoring", "SSH activity during the pause is skipped. The service keeps running.",
                     lambda: self.set_monitor("stop"))

    def monitor_detail(self):
        monitor = self.status.get("monitor", {})
        text = (f"State  {monitor.get('state', 'unverified')}"
                f"\nCoverage  {monitor.get('coverage', 'unverified')}"
                f"\nManager  {monitor.get('manager', 'unverified')}")
        if monitor.get("last_error"):
            text += "\n\n" + monitor["last_error"]
        if monitor.get("manager") == "systemd":
            text += ("\n\nPausing keeps the Linux service running. An administrator can "
                     "start or stop the whole service using systemctl on the monitored system.")
        else:
            text += "\n\nFor boot startup, follow the reviewed systemd setup in docs/runbook.md."
        text += "\n\nPause or resume from the Overview page."
        self.show("Monitor status", text)

    def open_investigation(self, alert):
        report = self.command("report", alert["id"], raw=True)
        self.show("Investigation  ·  " + alert["id"], report,
                  {ord("y"): lambda: self.confirm_review(alert)}, "y review/reopen")

    def confirm_review(self, alert):
        if alert.get("review_status") == "reviewed":
            self.confirm("Reopen alert", "Return this alert to needs-review so new failures reopen it.",
                         lambda: self.apply_review(alert, "reopen"))
        else:
            self.confirm("Mark reviewed", "Record that the owner reviewed this investigation.",
                         lambda: self.apply_review(alert, "review"))

    def apply_review(self, alert, verb):
        self.command(verb, alert["id"])
        status = "needs review" if verb == "reopen" else "reviewed"
        self.show("Review updated", f"Alert {alert['id']} is now {status}. The change is recorded in its history.")

    def open_connections(self):
        try:
            data = self.command("connections")
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            self.show("Connections", str(error))
            return
        ssh = data["ssh"]
        lines = ["SSH — established TCP on local port 22"]
        if ssh["status"] != "available":
            lines.append(ssh["message"])
        for item in ssh["active"]:
            lines.append("● Connected / " + item["address"])
        for item in ssh["history"]:
            lines.append("● Previous login / " + item["address"] + " / " + (item.get("username") or "Unknown user"))
        if ssh.get("history_message"):
            lines.append(ssh["history_message"])
        if ssh["status"] == "available" and not ssh["active"] and not ssh["history"]:
            lines.append("No current connections or recorded successful logins.")
        addresses = []
        for item in ssh["active"] + ssh["history"]:
            try:
                address = str(ipaddress.ip_address(item.get("address", "")))
            except (TypeError, ValueError):
                continue
            if address not in addresses:
                addresses.append(address)
        if addresses:
            lines += ["", "Press s to scan a listed source with Nmap."]
        self.show("Connections", "\n".join(lines),
                  {ord("s"): lambda: self.select_scan_address(addresses, 0)} if addresses else {},
                  "s scan device" if addresses else "")

    def select_scan_address(self, addresses, page):
        start = page * 9
        selected = addresses[start:start + 9]
        lines = ["Select an IP to scan. Historical addresses may now belong to another device.", ""]
        lines.extend(f"{index + 1}. {address}" for index, address in enumerate(selected))
        keys = {ord(str(index + 1)): (lambda address=address: self.confirm_scan(address))
                for index, address in enumerate(selected)}
        if start + 9 < len(addresses):
            keys[ord("n")] = lambda: self.select_scan_address(addresses, page + 1)
            lines.append("n  Next page")
        if page:
            keys[ord("p")] = lambda: self.select_scan_address(addresses, page - 1)
            lines.append("p  Previous page")
        self.show("Scan device using Nmap", "\n".join(lines), keys, "1–9 select  Esc back")

    def confirm_scan(self, address):
        self.confirm("Scan device using Nmap", f"Scan {address}? Nmap probes ports on this IP to estimate its OS. "
                     "Only scan a device you own or are authorized to test. "
                     "A previous login's IP may now refer to another device. "
                     "The operating system result is an estimate.",
                     lambda: self.scan_device(address))

    def scan_device(self, address):
        try:
            address = str(ipaddress.ip_address(address))
        except (TypeError, ValueError):
            self.show("Nmap scan", "Invalid IP address; no scan was started.")
            return
        nmap = trusted_system_program("nmap")
        if not nmap:
            self.show("Nmap unavailable", "Nmap is not installed or its system executable is not trusted. Install it using your system's package manager "
                      "(on Fedora: sudo dnf install nmap; on Ubuntu: sudo apt install nmap), then try again.")
            return
        sudo = trusted_system_program("sudo") if os.geteuid() != 0 else None
        if os.geteuid() != 0 and not sudo:
            self.show("Nmap unavailable", "OS detection requires administrator privileges, but the system sudo executable is unavailable or not trusted.")
            return
        curses.def_prog_mode()
        curses.endwin()
        result_text = "Scan canceled."
        authenticating = False
        try:
            if sudo:
                print("\nNmap OS detection requires administrator access. Sudo may ask for your password.", flush=True)
                authenticating = True
                auth = subprocess.run([sudo, "-v"], timeout=120)
                authenticating = False
                if auth.returncode:
                    self.show("Nmap scan", "Administrator authorization failed or was canceled.")
                    return
            print(f"Scanning {address}; this may take up to one minute...", flush=True)
            command = ([sudo, "-n"] if sudo else []) + [nmap, "-O", "-Pn", "--host-timeout", "45s", "-oX", "-"]
            if ipaddress.ip_address(address).version == 6:
                command.append("-6")
            command += ["--", address]
            result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=75,
                                    env={"PATH": "/usr/sbin:/usr/bin", "LANG": "C"})
            if result.returncode:
                result_text = "Scan failed: " + (result.stderr.strip()[:500] or f"Nmap exited with status {result.returncode}.")
            else:
                result_text = parse_nmap_os(result.stdout)
        except subprocess.TimeoutExpired:
            result_text = ("Administrator authorization timed out; no scan was started." if authenticating
                           else "Scan timed out. The operating system is unknown.")
        except (OSError, ET.ParseError) as error:
            result_text = f"Scan failed or returned invalid output: {error}"
        except KeyboardInterrupt:
            result_text = "Scan canceled."
        finally:
            curses.reset_prog_mode()
            self.screen.clear()
        self.show("Nmap OS estimate", f"Source IP  {address}\n\n{result_text}\n\n"
                  "This is an estimate, not proof of device identity. Results are not saved.")

    def open_events(self):
        events = self.command("events")
        lines = ["Latest observations, newest first.", ""]
        for event in events[:12]:
            when = event.get("timestamp") or "unknown time"
            who = event.get("username") or "unknown user"
            note = (event.get("message") or "")[:70]
            lines.append(f"{when}  {who}  {note}")
        if len(events) > 12:
            lines.append(f"... {len(events) - 12} older records retained.")
        elif not events:
            lines.append("No observations yet. The monitor records them as SSH activity arrives.")
        self.show("Recent events", "\n".join(lines))

    def open_rules(self):
        if not self.status:
            self.show("Rule settings", self.status_error or "Initialize private local state in Setup first.")
            return
        config = self.status.get("config", {}) or {}
        history = self.command("config", "history")
        changes = (f"{len(history)} recorded change(s), latest: {json.dumps(history[-1]['patch'])}."
                    if history else "No configuration changes recorded.")
        values = "\n".join(
            f"{index}. {label}  {config.get(field, 'unset')}"
            for index, (field, label) in enumerate(RULE_FIELDS, 1)
        )
        keys = {
            ord(str(index)): lambda field=field, label=label: self.edit_rule(field, label)
            for index, (field, label) in enumerate(RULE_FIELDS, 1)
        }
        self.show("Rule settings", f"{values}\n\n{changes}", keys, "1–3 edit")

    def edit_rule(self, field, label):
        self.rule_field = (field, label)
        self.command_mode, self.command_text = True, ""
        self.show(f"Edit {label.lower()}", "Enter a whole number, then press Enter to review.")

    def review_rule_edit(self, text):
        field, label = self.rule_field
        if not text:
            self.rule_field = None
            self.open_rules()
            return
        if not text.isdecimal() or len(text) > 10:
            self.edit_rule(field, label)
            self.show(f"Edit {label.lower()}", "Enter a whole number using digits 0–9.")
            return
        self.rule_field = None
        value = int(text)
        patch = json.dumps({field: value})
        self.confirm("Apply configuration change", f"Set {label.lower()} to {value}.",
                     lambda: self.apply_config(patch))

    def apply_config(self, patch):
        self.command("config", "set", patch)
        self.message = "Configuration applied."

    def initialize_state(self):
        self.command("init")
        self.message = "Local state initialized with default settings."

    # -- onboarding ----------------------------------------------------------

    def advance_onboarding(self):
        self.onboarding = min(self.onboarding + 1, len(ONBOARDING_STEPS) - 1)
        self.cursor, self.offset = 0, 0

    def step_back(self):
        if self.onboarding:
            self.onboarding -= 1
            self.service_install_outcome = None
            self.cursor, self.offset = 0, 0
            self.refresh()
        else:
            self.message = "Enter continues onboarding; /exit leaves."

    def review_setup_again(self):
        self.onboarding = ONBOARDING_STEPS.index("Prerequisites")
        self.services_choice = None
        self.service_install_outcome = None
        self.cursor, self.offset = 0, 0
        self.refresh()

    def finish_services(self, choice):
        self.services_choice = choice
        self.service_install_outcome = None
        self.advance_onboarding()

    def run_install_script(self):
        """Suspend curses, stream scripts/install-services.sh to the terminal, and redraw."""
        script = resolve_install_script()
        bash = shutil.which("bash") or "/bin/bash"
        curses.def_prog_mode()
        curses.endwin()
        returncode = 2
        try:
            print(
                "\nHeimdall service installation — sudo itself will ask for your password below if needed.",
                flush=True,
            )
            print("Heimdall never sees, collects, or stores your password.\n", flush=True)
            if not script.is_file():
                print(f"Installer script not found: {script}", flush=True)
            else:
                result = subprocess.run([bash, str(script)])
                returncode = result.returncode
        except KeyboardInterrupt:
            print("\nService installation canceled.", flush=True)
            returncode = 130
        except OSError as error:
            print(f"Could not start installer: {error}", flush=True)
            returncode = 2
        finally:
            try:
                input("\nPress Enter to return to Heimdall...")
            except (EOFError, KeyboardInterrupt):
                pass
            curses.reset_prog_mode()
            try:
                self.screen.keypad(True)
            except curses.error:
                pass
            self.screen.clear()
            try:
                curses.curs_set(0)
            except curses.error:
                pass
        return returncode

    def install_services(self):
        returncode = self.run_install_script()
        self.refresh()
        info = self.service_info or self.inspect_services()
        self.service_install_outcome = ("installed" if returncode == 0 else "failed", returncode, info)
        self.cursor, self.offset = 0, 0

    def finish_onboarding(self, mode):
        save_record(self.data, mode, services=self.services_choice or "skipped")
        self.record = load_record(self.data)
        self.onboarding = None
        self.navigate(0)
        self.message = f"Onboarding saved ({mode} mode)"

    def onboarding_notice(self):
        if self.onboarding is None or ONBOARDING_STEPS[self.onboarding] != "Services":
            return []
        if self.service_install_outcome is not None:
            outcome, returncode, info = self.service_install_outcome
            if outcome == "installed":
                if info["kind"] == "existing":
                    headline = (
                        "Services installed and healthy."
                        if info.get("healthy")
                        else f"Services installed (monitor {info['state']})."
                    )
                    lines = [
                        headline,
                        f"State: {info['state']} · coverage: {info['coverage']} · unit: {info['unit']}",
                    ]
                    if not info.get("healthy") and info.get("error"):
                        lines.append(info["error"])
                    return lines
                lines = [
                    "Installer finished (exit 0); live service status is not yet active.",
                    f"State: {info['state']} · coverage: {info['coverage']} · manager: {info['manager']}",
                ]
                if info.get("reason"):
                    lines.append(info["reason"])
                return lines
            return [
                f"Service installation failed (exit {returncode}).",
                "Review the installer output shown in the terminal, or skip and install manually via docs/runbook.md.",
                f"Live status: state {info['state']} · coverage {info['coverage']} · manager {info['manager']}",
            ]

        info = self.service_info or self.inspect_services()
        if info["kind"] == "existing":
            headline = (
                "Services already installed and healthy."
                if info.get("healthy")
                else "Services already installed (monitoring paused)."
                if info["state"] == "paused"
                else "Services already installed (monitor needs attention)."
            )
            lines = [
                headline,
                f"State: {info['state']} · coverage: {info['coverage']} · unit: {info['unit']}",
            ]
            if not info.get("healthy") and info.get("error"):
                lines.append(info["error"])
            return lines
        if info["kind"] == "standalone":
            return [
                "Monitoring will run standalone (systemd services are not used here).",
                info["reason"],
            ]
        lines = [info["reason"]] if info.get("reason") else []
        lines.extend(INSTALL_EXPLANATION)
        return lines

    def onboarding_items(self):
        step_name = ONBOARDING_STEPS[self.onboarding]
        if step_name == "Welcome":
            return [
                Item("Begin setup", "Check requirements, prepare state and choose a working mode.",
                     self.advance_onboarding),
                Item("About Heimdall", "What this application watches and what it never touches.",
                     lambda: self.show("Welcome", WELCOME)),
            ]
        if step_name == "Prerequisites":
            missing = [name for name in ("bash", "jq", "python3") if not shutil.which(name)]
            details = "Missing  " + ", ".join(missing) if missing else "Bash, jq, and Python 3 available"
            return [
                Item("Runtime  /  " + ("Missing tools" if missing else "Ready"), details,
                     lambda: self.show("Runtime requirements",
                                       details + "\n\nOn Ubuntu, the administrator can install prerequisites with:\n\n"
                                       "sudo apt install bash jq python3 openssh-server\n\n"
                                       "The offline demo needs Bash, jq and Python 3. Live monitoring also needs an SSH journal.")),
                Item(f"SSH journal  /  {self.journal[0]}", self.journal[1], self.permissions),
                Item("Continue to local state", "Adopt existing records or initialize private state.",
                     self.advance_onboarding),
            ]
        if step_name == "Local state":
            if self.ready:
                counts = self.status.get("counts", {}) or {}
                return [
                    Item("Local state  /  Existing", f"{counts.get('events', 0)} events    "
                           f"{counts.get('alerts', 0)} alerts — adopted unchanged",
                         lambda: self.show("Existing local state",
                                           f"Heimdall will adopt the existing records in {self.data} without resetting anything. "
                                           "No history, reviews or provider configuration are touched.")),
                    Item("Continue to services", "Check or install background systemd services.",
                         self.advance_onboarding),
                ]
            return [
                Item("Local state  /  Pending", str(self.data),
                     lambda: self.show("Local state",
                                       f"Heimdall keeps private records in {self.data}. "
                                       "Initialize creates it with default settings; nothing is created until you confirm.")),
                Item("Initialize local state", "Create private state with default settings.",
                     lambda: self.confirm("Initialize local state",
                                          f"Prepare {self.data} with Heimdall's default settings.",
                                          self.initialize_state)),
                Item("Continue without initializing", "Continue offline; initialize later from Setup.",
                     self.advance_onboarding),
            ]
        if step_name == "Services":
            if self.service_install_outcome is not None:
                outcome, _, _ = self.service_install_outcome
                if outcome == "installed":
                    return [
                        Item("Continue", "Proceed to finish onboarding.",
                             lambda: self.finish_services("installed")),
                    ]
                return [
                    Item("Retry installation", "Run the service installer again.", self.install_services),
                    Item("Skip and manage manually",
                         "Continue without installing; see docs/runbook.md for manual setup.",
                         lambda: self.finish_services("skipped")),
                ]
            info = self.service_info or self.inspect_services()
            if info["kind"] == "existing":
                return [
                    Item("Continue", "Services are active; advance to finish onboarding.",
                         lambda: self.finish_services("existing")),
                ]
            if info["kind"] == "standalone":
                return [
                    Item("Continue", "Proceed with standalone monitoring (no systemd services).",
                         lambda: self.finish_services("skipped")),
                ]
            script = resolve_install_script()
            return [
                Item("Install services now",
                     f"Run {script.name} with sudo (terminal password prompt).",
                     self.install_services),
                Item("Skip and manage manually",
                     "Continue without installing; follow docs/runbook.md to set up later.",
                     lambda: self.finish_services("skipped")),
            ]
        return [
            Item("Finish in local mode", "Save setup and open the workspace for live SSH monitoring.",
                 lambda: self.finish_onboarding("local")),
            Item("Finish in offline mode", "Save setup for the labelled demo and offline use.",
                 lambda: self.finish_onboarding("offline")),
            Item("Review setup again", "Recheck requirements, state and services.", self.review_setup_again),
        ]

    # -- pages ---------------------------------------------------------------

    def navigate(self, page):
        self.page, self.cursor, self.offset = page, 0, 0
        self.dialog, self.dialog_keys, self.dialog_hint = None, {}, ""
        self.refresh()

    def overview_items(self):
        monitor = self.status.get("monitor", {})
        counts = self.status.get("counts", {}) or {}
        state = monitor.get("state", "unverified")
        items = [
            Item(f"Monitor  /  {state}",
                 f"Coverage {monitor.get('coverage', 'unverified')}    "
                 f"Manager {monitor.get('manager', 'unverified')}",
                 self.monitor_detail),
            Item("Pause monitoring" if state == "running" else "Resume monitoring",
                 "Skip SSH activity until monitoring resumes." if state == "running"
                 else "Begin reading SSH activity through the monitor command.",
                 self.stop_monitor if state == "running" else self.start_monitor),
            Item(f"Rules  /  {(self.status.get('config') or {}).get('threshold', '?')} failures in "
                 f"{(self.status.get('config') or {}).get('window_seconds', '?')}s",
                 "Edit threshold, window and retention.", self.open_rules),
        ]
        if self.alerts:
            items += [
                Item(f"{alert.get('source_ip') or 'Unknown source'}  /  {alert['severity'].title()}",
                     f"{alert['failure_count']} failures    {alert['review_status'].replace('_', ' ')}",
                     lambda alert=alert: self.open_investigation(alert))
                for alert in self.alerts
            ]
        else:
            message = self.alerts_error or "Heimdall lists findings here when a rule matches."
            items.append(Item("No alerts", message, lambda: self.show("Alerts", message)))
        items += [
            Item("Connections", "Current SSH transports and recorded successful logins.", self.open_connections),
            Item(f"Recent events  /  {counts.get('events', 0)} stored",
                 "Latest SSH observations and their outcomes.", self.open_events),
            Item("Providers  /  Discord " + (self.status.get("providers", {}) or {}).get("discord", "unconfigured").replace("_", " ")
                 + " · VirusTotal " + (self.status.get("providers", {}) or {}).get("virustotal", "unconfigured").replace("_", " "),
                 "Optional delivery and reputation. Enter opens configuration.", lambda: self.navigate(2)),
            Item("Setup", "Runtime, permissions, local state and services.", lambda: self.navigate(1)),
            Item("Demo", "Labelled synthetic walkthrough in separate state.", lambda: self.navigate(3)),
        ]
        return items

    def open_services_setup(self):
        self.service_info = self.inspect_services()
        info = self.service_info
        if info["kind"] == "existing":
            headline = (
                "Services already installed and healthy."
                if info.get("healthy")
                else "Services already installed (monitoring paused)."
                if info["state"] == "paused"
                else "Services installed; monitor needs attention."
            )
            lines = [
                headline,
                "",
                f"State     {info['state']}",
                f"Coverage  {info['coverage']}",
                f"Manager   {info['manager']}",
                f"Unit      {info['unit']}",
            ]
            if info.get("error"):
                lines += ["", info["error"]]
            lines += ["", "See docs/runbook.md for administrator systemctl commands."]
            if info.get("healthy") or info["state"] == "paused":
                self.show("Services", "\n".join(lines))
            else:
                lines += ["", "Press y to run the service installer or Esc to go back."]
                self.show("Services", "\n".join(lines),
                          {ord("y"): self.install_services_from_setup}, "y reinstall")
            return
        if info["kind"] == "standalone":
            self.show(
                "Services",
                f"Monitoring will run standalone.\n\n{info['reason']}\n\n"
                "For manual systemd instructions on supported Linux hosts, see docs/runbook.md.",
            )
            return
        lines = []
        if info.get("reason"):
            lines += [info["reason"], ""]
        lines += [
            f"Current status: state {info['state']} · coverage {info['coverage']} · manager {info['manager']}",
            "",
            "What installing does:",
            *INSTALL_EXPLANATION,
            "",
            "Press y to install services now (sudo itself will ask for your password in the terminal), "
            "or Esc to go back and manage manually via docs/runbook.md.",
        ]
        self.show("Install systemd services", "\n".join(lines),
                  {ord("y"): self.install_services_from_setup}, "y install")

    def install_services_from_setup(self):
        returncode = self.run_install_script()
        self.refresh()
        info = self.service_info or self.inspect_services()
        if returncode == 0:
            if info["kind"] == "existing" and info.get("healthy"):
                body = (
                    f"Services installed and healthy.\n\n"
                    f"State     {info['state']}\nCoverage  {info['coverage']}\nUnit      {info['unit']}"
                )
            elif info["kind"] == "existing":
                body = (
                    f"Services installed (monitor {info['state']}).\n\n"
                    f"State     {info['state']}\nCoverage  {info['coverage']}\nUnit      {info['unit']}"
                    + (f"\n\n{info['error']}" if info.get("error") else "")
                )
            else:
                body = (
                    "Installer finished (exit 0), but live service status is not yet active.\n\n"
                    f"State     {info['state']}\nCoverage  {info['coverage']}\nManager   {info['manager']}"
                    + (f"\n\n{info['reason']}" if info.get("reason") else "")
                )
            self.show("Service installation", body)
        else:
            body = (
                f"Service installation failed (exit {returncode}).\n\n"
                "Review the installer output shown in the terminal, or install manually via docs/runbook.md.\n\n"
                f"State     {info['state']}\nCoverage  {info['coverage']}\nManager   {info['manager']}\n\n"
                "Press y to retry or Esc to go back."
            )
            self.show("Service installation failed", body,
                      {ord("y"): self.install_services_from_setup}, "y retry")

    def setup_items(self):
        missing = [name for name in ("bash", "jq", "python3") if not shutil.which(name)]
        details = "Missing  " + ", ".join(missing) if missing else "Bash, jq, and Python 3 available"
        state_label = "Ready" if self.status else "Needs attention" if self.status_error else "Pending"
        info = self.service_info or self.inspect_services()
        if info["kind"] == "existing":
            service_label = (
                "Healthy" if info.get("healthy")
                else "Paused" if info["state"] == "paused"
                else "Attention"
            )
            service_detail = f"State {info['state']} · coverage {info['coverage']} · {info['unit']}"
        elif info["kind"] == "standalone":
            service_label = "Standalone"
            service_detail = info["reason"]
        else:
            service_label = "Inactive" if info["manager"] == "systemd" else "Not installed"
            service_detail = info.get("reason") or "Install six systemd units and boot timers, or manage manually."
        return [
            Item("Runtime  /  " + ("Missing tools" if missing else "Ready"), details,
                 lambda: self.show("Runtime requirements",
                                   details + "\n\nOn Ubuntu, the administrator can install prerequisites with:\n\n"
                                   "sudo apt install bash jq python3 openssh-server\n\n"
                                   "The offline demo needs Bash, jq and Python 3. Live monitoring also needs an SSH journal.")),
            Item(f"Local state  /  {state_label}", str(self.data),
                 lambda: self.show("Local state", f"Private storage is ready in {self.data}.")
                 if self.status else self.confirm(
                     "Initialize local state", f"Prepare {self.data} with Heimdall's default settings.",
                     self.initialize_state)),
            Item(f"SSH journal  /  {self.journal[0]}", self.journal[1], self.permissions),
            Item(f"Services  /  {service_label}", service_detail, self.open_services_setup),
            Item("Optional integrations", "Set up Discord or VirusTotal when you have credentials.",
                 lambda: self.navigate(2)),
            Item("Overview", "Back to the workspace.", lambda: self.navigate(0)),
        ]

    def provider_items(self):
        providers = self.status.get("providers", {})
        discord = self.status.get("discord", {})
        discord_state = (providers.get("discord", "unconfigured") or "unconfigured").replace("_", " ")
        vt_state = (providers.get("virustotal", "unconfigured") or "unconfigured").replace("_", " ")
        options = [Item(f"Discord  /  {discord_state}",
                        f"{discord.get('pending', 0)} queued    {discord.get('delivered', 0)} delivered",
                        lambda: self.show("Discord delivery",
                                          "Discord receives summaries of new Heimdall alerts when delivery is enabled. "
                                          "Use an approved destination. On a service-managed installation, the Discord "
                                          "sender timer is set up separately in docs/runbook.md.")),
                   Item("Save Discord webhook", "Enter the webhook URL through a hidden prompt.",
                        lambda: self.credential("Discord"))]
        if discord.get("configured"):
            if discord.get("enabled"):
                options.append(Item("Disable Discord delivery", "Pause sending and retain queued notices.",
                                    lambda: self.confirm("Disable Discord delivery",
                                                         "Queued notices are retained and delivery pauses.",
                                                         lambda: self.command("discord", "disable"))))
            else:
                options.append(Item("Enable Discord delivery", "Authorize sending summaries to the configured channel.",
                                    lambda: self.confirm(
                                        "Enable Discord delivery",
                                        "Confirm that you approve this channel receiving SSH alert summaries, including source IPs.",
                                        lambda: self.command("discord", "enable"))))
        options += [
            Item(f"VirusTotal  /  {vt_state}", "Save an API key for optional manual public-IP lookups.",
                 lambda: self.credential("VirusTotal")),
            Item("Overview", "Back to the workspace.", lambda: self.navigate(0)),
        ]
        return options

    def demo_items(self):
        return [
            Item("Run offline demo", "Walk through detection, review, reopening and simulated reputation.",
                 lambda: self.show("Synthetic demonstration", self.command("demo", raw=True, timeout=45))),
            Item("Overview", "Back to the workspace.", lambda: self.navigate(0)),
        ]

    def items(self):
        if self.onboarding is not None:
            return self.onboarding_items()
        return (self.overview_items, self.setup_items,
                self.provider_items, self.demo_items)[self.page]()

    # -- commands ------------------------------------------------------------

    def run_command(self, text):
        """Run one bar command. Returns False only for the exact /exit."""
        if text == "exit":
            return False
        command = "/" + text.strip().lstrip("/")
        if command == "/help":
            self.show("Commands", COMMAND_HELP)
            return True
        if command == "/refresh":
            self.refresh()
            self.message = "Refreshed."
            return True
        if (command not in ("/overview", "/setup", "/providers", "/demo", "/rules", "/config")
                and not command.startswith("/config ")):
            self.message = f"Unknown command {command.split()[0]} — /help lists commands."
            return True
        if self.onboarding is not None:
            self.message = "Onboarding is open — Enter continues, /exit leaves."
            return True
        if command == "/overview":
            self.navigate(0)
        elif command == "/setup":
            self.navigate(1)
        elif command == "/providers":
            self.navigate(2)
        elif command == "/demo":
            self.navigate(3)
        elif command == "/rules":
            self.open_rules()
        else:
            patch = command[len("/config"):].strip()
            try:
                json.loads(patch)
            except ValueError:
                self.message = 'Usage: /config {"threshold":5}'
            else:
                self.confirm("Apply configuration change",
                             f"Set {patch} in local rule settings.", lambda: self.apply_config(patch))
        return True

    # -- rendering ------------------------------------------------------------

    def write(self, row, col, value, limit, attrs=None):
        if limit <= 0:
            return
        # SSH evidence may contain control characters or terminal escape sequences.
        safe = "".join(char if char.isprintable() else " " for char in str(value))
        try:
            self.screen.addnstr(row, col, safe, limit, self.normal if attrs is None else attrs)
        except curses.error:
            pass

    def status_right(self):
        if not self.status:
            return "state pending"
        monitor = self.status.get("monitor", {})
        counts = self.status.get("counts", {}) or {}
        alerts = counts.get("alerts", 0)
        text = f"{monitor.get('state', 'unverified')} · {monitor.get('coverage', 'unverified')} · {alerts} alert"
        if alerts != 1:
            text += "s"
        needs = counts.get("needs_review", 0)
        if needs:
            text += f" ({needs} to review)"
        if self.status.get("mode") == "fixture":
            text += " · samples"
        return text

    def draw_command_bar(self, rows, cols):
        # The dashboard segment is read-only discovery: it names the address
        # the dashboard service binds to, and narrow terminals drop it so the
        # hint and typed commands keep the full bar.
        dashboard = ""
        if self.dashboard_address and cols >= 68:
            dashboard = (f"dashboard http://{self.dashboard_address}:"
                         f"{dashboard_supervisor.DASHBOARD_PORT}")
        segment = f"{self.ssh_status}  {dashboard}" if dashboard else self.ssh_status
        if len(segment) > cols - 30:
            segment = self.ssh_status
        # Give feedback and typed commands room before reserving status space.
        left_text = (("> " if self.rule_field else "/") + self.command_text
                     if self.command_mode else (self.message or "/ commands    /exit leaves"))
        if len(left_text) > cols - 6 - len(segment):
            segment = dashboard if dashboard and len(left_text) <= cols - 6 - len(dashboard) else ""
        left_limit = cols - 3
        if segment:
            self.write(rows - 1, cols - 2 - len(segment), segment, len(segment), self.muted)
            # Two columns of air between the segments; the left text yields.
            left_limit = cols - 6 - len(segment)
        if self.command_mode:
            prefix = "> " if self.rule_field else "/"
            self.write(rows - 1, 2, prefix + self.command_text, left_limit)
        else:
            text = self.message or "/ commands    /exit leaves"
            self.write(rows - 1, 2, text, left_limit,
                       self.normal if self.message else self.muted)

    def place_cursor(self, rows, cols):
        # Runs last so list rendering cannot move the typing cursor away.
        try:
            if self.command_mode:
                prefix_width = 2 if self.rule_field else 1
                self.screen.move(rows - 1, min(2 + prefix_width + len(self.command_text), cols - 2))
                curses.curs_set(1)
            else:
                curses.curs_set(0)
        except curses.error:
            pass

    def draw_context_line(self, rows, cols):
        if self.dialog:
            hint = "↑↓ scroll    Esc back"
            if self.dialog_hint:
                hint += "    " + self.dialog_hint
        elif self.onboarding is not None:
            hint = "↑↓ move  Enter open  Esc back    / commands"
        else:
            hint = "↑↓ move  Enter open  Tab page  r refresh"
        self.write(rows - 2, 2, hint, cols - 3, self.muted)

    def render(self, items):
        screen = self.screen
        screen.erase()
        rows, cols = screen.getmaxyx()
        if rows < MIN_ROWS or cols < MIN_COLS:
            self.write(0, 0, "Resize to 48 × 14. /exit leaves", cols - 1)
            if rows >= 2:
                self.draw_command_bar(rows, cols)
            self.place_cursor(rows, cols)
            return
        label = (f"{ONBOARDING_STEPS[self.onboarding]}  ({self.onboarding + 1}/{len(ONBOARDING_STEPS)})"
                 if self.onboarding is not None else PAGES[self.page])
        left_label = "·  " + label
        self.write(0, 2, "▥ HEIMDALL", cols - 3, self.heading)
        self.write(0, 14, left_label, cols - 17, self.normal)
        right = self.status_right()
        if cols >= 68:
            min_col = 14 + len(left_label) + 2
            avail = (cols - 2) - min_col
            if avail >= 12:
                shown_right = right if len(right) <= avail else right[:avail - 1] + "…"
                self.write(0, cols - 2 - len(shown_right), shown_right, len(shown_right), self.secondary)
        self.write(1, 2, "─" * (cols - 4), cols - 3, self.rule)
        self.write(rows - 3, 2, "─" * (cols - 4), cols - 3, self.rule)
        self.draw_context_line(rows, cols)
        self.draw_command_bar(rows, cols)

        if self.dialog:
            title, detail = self.dialog
            self.write(3, 2, title, cols - 4, self.heading)
            wrapped = [line for paragraph in detail.split("\n")
                       for line in (textwrap.wrap(paragraph, min(cols - 5, 88)) or [""])]
            height = rows - 9
            self.scroll = min(self.scroll, max(0, len(wrapped) - height))
            for line_index, line in enumerate(wrapped[self.scroll:self.scroll + height], 5):
                self.write(line_index, 2, line, cols - 3)
                if title == "Connections" and line.startswith("● "):
                    color = (self.connection_active if line.startswith("● Connected")
                             else self.connection_previous if line.startswith("● Previous") else self.muted)
                    self.write(line_index, 2, "●", 1, color)
            self.place_cursor(rows, cols)
            return

        wide = cols >= 76
        if self.onboarding is not None:
            left, content_top = 2, 6
            if self.onboarding == 0:
                # A quiet dotted wordmark opens the guided welcome.
                content_top = 8
                self.write(4, 4, "· ˖ · ˙ ·  ˖ · ˖  · ˙ · ˖ ·", cols - 6, self.muted)
                self.write(5, 4, "ᚼ   H E I M D A L L   ᚼ", cols - 6, self.heading)
        elif wide:
            left, content_top = 21, 6
            for index, name in enumerate(PAGES):
                active = index == self.page
                self.write(4 + index, 2, f"{index + 1} {name}".ljust(15), 15,
                           self.selected if active else self.normal)
        else:
            left, content_top = 2, 7
            tabs = [f"{index + 1} {name}" for index, name in enumerate(PAGES)]
            self.write(4, 2, "  ".join(tabs), cols - 3)
            offset = sum(len(tab) + 2 for tab in tabs[:self.page])
            self.write(4, 2 + offset, tabs[self.page], len(tabs[self.page]), self.selected)
        # The permanent status panel owns the right side of the Overview
        # workspace. Dialogs and onboarding use the full width instead, and
        # a narrow terminal hides the panel entirely: content always wins.
        geometry = self.panel_geometry(cols)
        bound = (geometry[0] - 3) if geometry else (cols - 3)
        if self.onboarding != 0:
            title = (f"Onboarding — {ONBOARDING_STEPS[self.onboarding]}" if self.onboarding is not None
                     else PAGES[self.page])
            self.write(content_top - 2, left, title, bound - left, self.heading)
        if self.status_error:
            self.write(content_top - 1, left, self.status_error, bound - left, self.heading)
        notice = self.onboarding_notice()
        if notice:
            first_row = content_top if self.status_error else content_top - 1
            wrapped = [line for paragraph in notice
                       for line in (textwrap.wrap(paragraph, max(20, cols - left - 4)) or [""])]
            needed_items = min(len(items), 2) * 2
            available_rows = (rows - 4) - first_row
            room = (len(wrapped) if available_rows >= len(wrapped) + 1 + needed_items
                    else max(0, available_rows - needed_items - 1))
            for offset_row, line in enumerate(wrapped[:room]):
                attrs = self.normal if offset_row == 0 and not line.startswith("• ") else self.secondary
                self.write(first_row + offset_row, left, line, bound - left - 1, attrs)
            if room > 0:
                content_top = max(content_top, first_row + room + 1)
        visible = max(1, (rows - 4 - content_top) // 2)
        self.cursor = min(self.cursor, len(items) - 1)
        self.offset = min(max(self.offset, self.cursor - visible + 1), self.cursor)
        for index in range(self.offset, min(len(items), self.offset + visible)):
            item = items[index]
            row = content_top + 2 * (index - self.offset)
            width = bound - left
            selected = index == self.cursor
            self.write(row, left, ("› " + item.title).ljust(width) if selected else "  " + item.title,
                       width, self.selected if selected else self.normal)
            self.write(row + 1, left + 2, item.detail, width - 2, self.secondary)
        if geometry:
            self.draw_status_panel(rows, geometry)
        self.place_cursor(rows, cols)

    def panel_geometry(self, cols):
        """Return (panel_left, rule_col) for the Overview panel, or None.

        The panel needs the full Overview workspace with no dialog or
        onboarding, and a terminal wide enough for the main content to
        keep a readable column beside it.
        """
        if (self.onboarding is not None or self.page != 0 or self.dialog
                or cols < PANEL_MIN_COLS):
            return None
        panel_left = cols - 1 - tui_stats.PANEL_WIDTH
        return panel_left, panel_left - 2

    def draw_status_panel(self, rows, geometry):
        """Draw the always-on status panel from the latest refresh data.

        Lines beyond the visible height are trimmed silently; the panel
        never reaches the separator, context line or command bar rows,
        and every line carries its role's color pair.
        """
        panel_left, rule_col = geometry
        for row in range(3, rows - 3):
            self.write(row, rule_col, "│", 1, self.rule)
        for offset_row, line in enumerate(tui_stats.render(self.status, self.alerts, self.events)[:max(0, rows - 6)]):
            self.write(3 + offset_row, panel_left, line.text, tui_stats.PANEL_WIDTH,
                       self.role_attrs.get(line.role, 0))

    # -- input ---------------------------------------------------------------

    def handle_command_key(self, key):
        """Handle one keystroke while the command bar has focus. Returns False to exit."""
        if key == 27:
            self.command_mode, self.command_text = False, ""
            if self.rule_field:
                self.review_rule_edit("")
        elif key in ENTER + (curses.KEY_ENTER,):
            self.command_mode = False
            text, self.command_text = self.command_text, ""
            if self.rule_field:
                self.review_rule_edit(text)
                return True
            return self.run_command(text)
        elif key in (8, 127, curses.KEY_BACKSPACE):
            self.command_text = self.command_text[:-1]
        elif 32 <= key <= 126:
            self.command_text += chr(key)
        return True

    def get_key(self):
        """Read one key, reassembling arrow sequences where ncurses splits them.

        macOS's bundled ncurses can deliver "\x1b[B" byte-by-byte even with
        keypad enabled; on Ubuntu ncurses returns KEY_DOWN directly and this
        helper never sees a split sequence.
        """
        key = self.screen.getch()
        if key != 27:
            return key
        self.screen.nodelay(True)
        try:
            following = []
            while len(following) < 2:
                nxt = self.screen.getch()
                if nxt == -1:
                    break
                following.append(nxt)
        finally:
            self.screen.timeout(15000)
        arrows = {(91, 65): curses.KEY_UP, (91, 66): curses.KEY_DOWN,
                  (91, 67): curses.KEY_RIGHT, (91, 68): curses.KEY_LEFT}
        if len(following) == 2 and tuple(following) in arrows:
            return arrows[tuple(following)]
        for leftover in reversed(following):
            curses.ungetch(leftover)
        return 27

    def loop(self):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.screen.timeout(15000)
        self.refresh()
        while True:
            items = self.items()
            self.render(items)
            key = self.get_key()
            if key == -1:
                # Refresh idle views so changes made in the dashboard appear here.
                self.refresh()
                curses.napms(50)  # Avoid spinning if the terminal read fails.
                continue
            if key == curses.KEY_RESIZE:
                continue
            try:
                if self.command_mode:
                    if not self.handle_command_key(key):
                        return
                elif key == ord("/"):
                    self.command_mode, self.command_text = True, ""
                elif self.dialog:
                    if key in self.dialog_keys:
                        action = self.dialog_keys[key]
                        self.dialog, self.dialog_keys, self.dialog_hint = None, {}, ""
                        action()
                    elif key == 27:
                        self.dialog, self.dialog_keys, self.dialog_hint = None, {}, ""
                    elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE):
                        delta = {curses.KEY_UP: -1, curses.KEY_DOWN: 1,
                                 curses.KEY_PPAGE: -10, curses.KEY_NPAGE: 10}
                        self.scroll = max(0, self.scroll + delta[key])
                elif key == 27:
                    if self.onboarding is not None:
                        self.step_back()
                    else:
                        self.message = ""
                elif key == ord("r"):
                    self.refresh()
                elif self.onboarding is None and key in (9, curses.KEY_RIGHT, curses.KEY_LEFT, curses.KEY_BTAB):
                    change = -1 if key in (curses.KEY_LEFT, curses.KEY_BTAB) else 1
                    self.navigate((self.page + change) % len(PAGES))
                elif self.onboarding is None and ord("1") <= key <= ord("4"):
                    self.navigate(key - ord("1"))
                elif key in (curses.KEY_UP, curses.KEY_DOWN):
                    self.cursor = max(0, min(len(items) - 1, self.cursor + (1 if key == curses.KEY_DOWN else -1)))
                elif key in ENTER + (curses.KEY_ENTER,) and all(
                    size >= minimum for size, minimum in zip(self.screen.getmaxyx(), (MIN_ROWS, MIN_COLS))
                ):
                    items[self.cursor].action()
                    if not self.dialog:
                        self.refresh()
            except (OSError, ValueError, subprocess.TimeoutExpired) as error:
                self.show("Action could not complete", str(error))


def main():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Heimdall's terminal app needs an interactive terminal. "
              "Run heimdall --console in a terminal.", file=sys.stderr)
        return 1
    if curses is None or os.environ.get("TERM") in (None, "", "dumb"):
        print("Heimdall's terminal app needs Python curses and a supported TERM.", file=sys.stderr)
        return 1
    if len(sys.argv) != 3:
        print("Internal error: the launcher must pass the CLI and state directory.", file=sys.stderr)
        return 2
    # Recognize the Escape key promptly instead of pausing on partial sequences.
    os.environ.setdefault("ESCDELAY", "25")
    cli, data = sys.argv[1], sys.argv[2]
    try:
        curses.wrapper(lambda screen: Panel(screen, cli, Path(data)).loop())
    except KeyboardInterrupt:
        return 130
    except curses.error:
        print("The terminal could not start Heimdall's panel. Check TERM and try again.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
