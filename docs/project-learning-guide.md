# Learn Heimdall

This guide is a starting point for explaining and operating Heimdall on **Blazora**, the Fedora Linux PC. The Mac can open its dashboard over Tailscale and connect to it using SSH. The former Ubuntu virtual machines were an earlier lab, not the current system. For current evidence and open checks, see [status](status.md), the [checklist](../checklist.md), and [deployment verification](verification/2026-12-03-home-update.md).

## 1. What the project does

SSH is a way to access a computer over a network. Blazora's SSH service writes activity into the system journal, a local collection of service logs. Heimdall reads supported SSH password results and turns a repeated-failure pattern into an **alert**: an explanation with the source IP, the matching rule, timestamps and supporting observations.

The default rule raises an alert when **four failed password attempts from the same IP occur within five minutes**, even if they target different usernames. That is a heuristic, not proof of an attack. A successful password login can include a summary of preceding failures for the same user and IP when enough evidence exists; success alone does not establish compromise. Missing or unsupported information is identified rather than invented.

Heimdall keeps records on Blazora. You can inspect and review alerts in a terminal interface or browser dashboard. It can optionally send Discord notifications and request VirusTotal reputation for an eligible public IP. SSH blocking is explicitly excluded: reviewing an alert does not change access or firewall settings.

## 2. Follow one event through the project

```text
SSH service → journalctl → monitor → parse and normalize → rule
                                                        ↓
                                       local event and possible alert
                                              ↓              ↓
                                     CLI / terminal      Discord queue
                                              ↓
                                         dashboard
```

1. **Collect.** On Blazora the monitor follows JSON records from `journalctl -u sshd`. `journalctl` is the program for reading systemd's journal. A saved *cursor* identifies a journal position so a restart can resume from it.
2. **Interpret.** `lib/parse.jq` recognizes supported explicit password success and failure messages; `lib/normalize.py` validates addresses and creates stable identifiers. Other records can be kept as unsupported evidence without adding a password attempt.
3. **Apply the rule.** `lib/rules.jq` groups failures by source IP and time, checks the configured threshold and records an explainable alert. A new failure can reopen an active alert that was already reviewed.
4. **Save.** The Bash entry point `bin/heimdall` updates private local state. It uses locking to prevent simultaneous writers from corrupting records, and writes a temporary file before replacing the old state. Events and alerts survive ordinary restarts; the journal cursor supports resuming.
5. **Use the result.** The terminal app and browser request operations through the same CLI, short for command-line interface. Optional Discord delivery uses a saved queue, so a provider outage does not erase the local alert.

The implementation also detects gaps: for example, a journal record too large to process stops the monitor and reports coverage unavailable. A running process alone is not proof that monitoring is healthy.

## 3. What runs on Blazora

**systemd** is Linux software that starts and supervises background services. A *service* is a background program; a *timer* starts a service on a schedule. Heimdall's reviewed setup uses:

| Unit | Purpose |
|---|---|
| `heimdall-monitor.service` | Runs the live journal monitor. |
| `heimdall-dashboard.service` | Runs the dashboard supervisor and web server with the monitor. |
| `heimdall-discord.service` and `.timer` | Periodically attempt pending optional notifications. |
| `heimdall-cleanup.service` and `.timer` | Apply retention daily, preserving pending notification evidence. |

The monitor and dashboard started after an actual Blazora reboot. The dashboard normally binds the Tailscale address, and the local source fix was live-tested falling back to `127.0.0.1` when Tailscale was disconnected. An actual address change has not yet been verified live. A later unattended cleanup or missed-run catch-up remains open; see [evidence](verification/2026-12-03-home-update.md).

**Pause** and **stop the service** mean different things. `heimdall monitor stop` pauses monitoring while the service and dashboard stay up; activity during the pause is skipped. `heimdall monitor start` resumes with a new coverage window. Stopping the systemd monitor service stops the dashboard too. Do not confuse either operation with alert review or SSH blocking.

## 4. Find your way around the repository

Paths below are relative to the repository root, `/home/blaze/Heimdall` on Blazora.

| Location | What it holds |
|---|---|
| `bin/heimdall` | Main Bash executable: help, status, alerts, configuration, ingestion and service commands. |
| `lib/` | Monitor lifecycle, parser, rules, storage support, integrations and terminal application. Details below. |
| `web/server.py` | Python HTTP bridge: validates requests and calls fixed CLI operations. |
| `web/static/` | Dashboard HTML, CSS, JavaScript and locally stored fonts; no frontend build step or external font service is required. |
| `deploy/` | Six systemd service and timer **templates**. Installed unit files live under `/etc/systemd/system/`, outside the repository. |
| `scripts/` | CLI registration, service installation, release packaging and dashboard startup scripts. |
| `tests/` | Automated shell, Python and JavaScript checks; `tests/fixtures/` contains labelled synthetic and sanitized examples. |
| `docs/` | Runbook, current status, decisions, verification records and historical references. `docs/adr/` records architecture decisions. |
| `README.md` | Starting point, dependencies and project overview. |
| `HEIMDALL_BLUEPRINT.md` | Current boundaries and broader direction, including features not implemented in this milestone. |
| `checklist.md` | What is checked and what remains open; dated evidence matters more than an undated claim. |
| `GLOSSARY.md` | Agreed meanings of project terms such as event, alert and rule. |
| `diary.md` | Dated work and decisions; older entries may be summarized. |
| `VERSION` | Application version string; a Git commit identifies a specific source revision more precisely. |

### The main files in `lib/`

| Files | Responsibility |
|---|---|
| `monitor.sh`, `ssh_unit.py`, `service.py` | Follow the appropriate SSH journal, manage the monitor lifecycle and inspect the system service. |
| `parse.jq`, `normalize.py`, `rules.jq` | Read supported event facts, normalize them and apply the detection rule. |
| `lock.py`, `config-policy.json` | Coordinate concurrent access and define configuration limits. |
| `tui.py`, `tui_stats.py`, `tui_theme.py` | Terminal user interface, status panel data and presentation. |
| `connections.py` | Read SSH connection observations; the dashboard's history does not identify every login method or device. |
| `dashboard_supervisor.py` | Select the Tailscale address or localhost and start/restart the dashboard when the binding changes. |
| `discord.sh`, `discord_state.sh`, `discord_http.py`, `notifications.jq` | Configure optional notification delivery, persist queue state and contact Discord. |
| `virustotal.py` | Optional manual reputation lookups and related handling. |
| `demo.sh` | Synthetic, labelled walkthrough in separate state. |

### Scripts you may hear about

- `scripts/install-cli.sh` registers a command launcher for the account. It is an installation action, not needed every time you use Heimdall.
- `scripts/install-services.sh` installs or updates the reviewed services and can require administrator privileges. `bash scripts/install-services.sh --verify` is a read-only check of the existing deployment.
- `scripts/package.sh` builds a release archive and checksum from an allowlist. A checksum helps verify that transferred bytes match the archive; it is not an audit of the code.
- `scripts/start-dashboard.sh` starts the dashboard supervisor used by the service.

Do not rerun installers or start a second live monitor just to learn what they do. The existing Blazora services are already installed.

## 5. Languages and tools

| Tool | Why it is used |
|---|---|
| Bash | The main entry point and monitor/delivery orchestration. |
| `jq` | Reads and transforms JSON, the structured text format used for journal records and saved data; also runs the detection rules. |
| Python 3 standard library | HTTP server, terminal interface, IP normalization, locking, service support and provider/network helpers. The runtime does not require a separate pip web framework. |
| HTML, CSS and JavaScript | Browser dashboard structure, appearance and interaction. |
| systemd and `journalctl` | Supervise services/timers and read Linux's journal. |
| `ss` and optional Nmap | Inspect SSH transport connections and, when explicitly requested for an authorized target, estimate an operating system. Nmap is optional and sends network probes. |
| Tailscale | Private-network access between authorized devices; the existing dashboard still requires its own owner login. |
| Node.js | Runs the standalone JavaScript test; it is not a separate dashboard server. |
| Discord and VirusTotal | Optional external services for notifications and manually requested reputation. Local monitoring works without them. |

## 6. Safe commands to explore

Open a terminal **on Blazora** and enter the repository with `cd /home/blaze/Heimdall`. These first commands only read status or help; their output is information to inspect, not commands to copy into a public chat. Event and connection details can include private addresses or usernames.

```sh
./bin/heimdall --help
./bin/heimdall --version
./bin/heimdall status
./bin/heimdall config get
systemctl status heimdall-monitor.service --no-pager
bash scripts/install-services.sh --verify
```

`status` reports the monitor's state and **coverage**: `running` and `available` mean the current monitor reports that it can read the live source, not that it proves no event was missed. `config get` shows the threshold, window in seconds and retention in days. The last command checks installed unit identities and health without installing them.

For a labelled offline walkthrough, run `./bin/heimdall demo` from the same directory. It uses separate synthetic state, not your live records; it does not demonstrate a real SSH attack or a real VirusTotal result. For normal terminal operation use `./bin/heimdall --console`, then type `/exit` to leave. Leaving the interface does not stop the background monitor.

The state directory defaults to `~/.local/state/heimdall`, unless `HEIMDALL_DATA_DIR` or `XDG_STATE_HOME` changes it. It contains sensitive event records and credentials. Keep tokens and webhook URLs private; do not delete state or lock files to troubleshoot a running service.

## 7. What is real, simulated and planned

- **Implemented:** live password-event monitoring, explainable alerts, local review/history, terminal and browser interfaces, optional notification queue, manual reputation support and scheduled retention. Specific checks and deployments have different evidence; see [status](status.md).
- **Simulated:** the guided demo and prepared VirusTotal results. The automated tests use isolated fixtures and fake providers where stated; they do not establish that every real-network scenario was tested.
- **Still open:** actual Tailscale address-change verification, further live rule edge cases, later unattended cleanup/catch-up evidence and several owner decisions. A real VirusTotal lookup remains unverified and shares the selected eligible public IP with the provider.
- **Broader future direction:** NAS/router input, SQLite and Compose in the blueprint are not the current shell-first runtime. SSH blocking is abandoned under [ADR 0004](adr/0004-abandon-ssh-blocking.md).

## 8. Practice explaining it

Try answering in your own words:

1. What is the difference between an SSH event and an alert? What does the fourth failure trigger?
2. What does `journalctl` supply, and why does Heimdall save a cursor?
3. What happens to monitoring if the dashboard is closed, or if Discord is unavailable?
4. Which files parse an event and apply the rule? Where is live state kept?
5. What is different about a simulated demo, a real lookup and an unverified scenario?
6. What does reviewing an alert change, and what does it leave alone?

For deeper details, read the [runtime contract](runtime-contract.md), [runbook](runbook.md), [status](status.md) and [verification index](verification/README.md). Some older VM-specific commands describe historical setups; use the Blazora guidance and dated evidence for the current system.
