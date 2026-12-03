# Implementation status

**Monitor update:** the monitor now stops and reports coverage unavailable if a journal record is too large or cannot be parsed. An initial journal position is saved so that a restart retries the failed record, including on first startup. This is covered by local simulated-journal tests. Commit `77b6640` was deployed on the Fedora home target and its normal startup verified after a reboot; the oversized-record scenario was not injected into the live service. [December 3 evidence](verification/2026-12-03-home-update.md)

Blazora, the owner's Fedora PC, is the primary system for operation and verification. The November 25 Ubuntu VM checkpoint is historical; the VMs are no longer a current deployment or verification target. The source tree's application version is `0.1.1`.

## Changes awaiting deployment

The persisted monitoring pause and dashboard systemd template are installed and live-verified on Blazora ([evidence](verification/2026-12-01-home-deployment.md)). The reviewed installer was subsequently run directly on the existing Blazora setup and reported it already installed and healthy ([December 3 evidence](verification/2026-12-03-home-update.md)); launching installation from onboarding remains unverified on this host. The old blue VM is not a current deployment target.

## Implemented and verified

| Capability | Code and tests | Evidence and limits |
| --- | --- | --- |
| Password-result parsing and four failures per IP in 300 seconds | `lib/parse.jq`, `lib/normalize.py`, `lib/rules.jq`; `tests/test_monitor.py` | [CLI verification](verification/2026-11-04-cli-blue.md), [red-to-blue checks](verification/2026-11-07-red-blue-recovery.md) and [Discord threshold test](verification/2026-11-17-discord.md). Only explicit password results count; supporting messages remain evidence. |
| Rolling windows, source separation, missing fields, replay and success correlation | Same parser/rules and monitor scenario tests | Synthetic boundary/multiple-IP tests and sanitized real exports pass. Concurrent-source failures, a successful password login following a failure and a real expired-window scenario passed on Blazora ([December 3 evidence](verification/2026-12-03-home-update.md)). |
| Persistent alerts, review/reopen history, configuration, text reports and isolated demo | `bin/heimdall`, `lib/lock.py`, `lib/demo.sh`; monitor and HTTP tests | [CLI evidence](verification/2026-11-04-cli-blue.md) and [November 17 deployment](verification/2026-11-17-deployment.md). Local file storage, not SQLite. |
| Authenticated local dashboard | `web/server.py`, `web/static/`; `tests/test_web.py` | [Dashboard checks](verification/2026-11-05-dashboard.md) and [November 17 HTTP checks](verification/2026-11-17-deployment.md). Four routes, private evidence, review, reports and settings; startup is service-managed on the home target since December 1 ([evidence](verification/2026-12-01-home-deployment.md)) and remains manual on blue. |
| Local terminal app | `bin/heimdall`, `lib/tui.py`, `lib/tui_theme.py`, `lib/tui_stats.py`; `tests/test_tui.py` | Blue's console demonstration verified first-use onboarding, adoption of existing state and live monitor status. The guided Rules editor is verified locally with temporary state. The five-step onboarding, grayscale theme, wide-screen Overview panel and dashboard address are covered by pseudo-terminal tests. The owner confirmed the Overview and status panel looked normal on Blazora ([evidence](verification/2026-12-03-home-update.md)); onboarding installation remains unverified live. |
| Guided service installation (CLI/TUI) | `scripts/install-services.sh`, `lib/tui.py` (onboarding Services step and Setup offer); `tests/test_install.sh`, `tests/test_tui.py` | Local tests cover idempotent install, non-privileged `--verify`, metadata repair and gap checks. A direct installer rerun on Blazora reported already installed and healthy ([December 3 evidence](verification/2026-12-03-home-update.md)); the onboarding launch path remains unverified live. No firewall or network changes are performed. |
| Background service and service-aware controls | `lib/monitor.sh`, `lib/service.py`, monitor unit; `tests/test_service.py`, HTTP tests | [November 7 boot/crash checks](verification/2026-11-07-systemd.md); [November 17 control checks](verification/2026-11-17-deployment.md). Existing Ubuntu policy denies unprivileged start/stop; the CLI/API show administrator commands without a process fallback. On Fedora the service executables must carry the SELinux `bin_t` label ([December 1 home deployment](verification/2026-12-01-home-deployment.md)). |
| Daily 60-day retention | CLI cleanup, `lib/notifications.jq`, cleanup service/timer; retention and Discord tests | Daily timer installed/enabled, trigger and successful cleanup observed. Pending notices preserve alert evidence. Expiration cases use disposable synthetic state; SSH blocking is excluded from scope. |
| Optional Discord queue and real delivery | `lib/discord.sh`, `lib/discord_state.sh`, `lib/discord_http.py`, `lib/notifications.jq`; `tests/test_discord.py` | [Live Discord verification](verification/2026-11-17-discord.md): owner-approved test destination, first alert, review-reopening updates, grouped recovery and automatic sender. Four notices in three messages, zero pending at checkpoint. |
| Optional VirusTotal IP reputation | `bin/heimdall`, `lib/virustotal.py`, `lib/demo.sh`; `tests/test_virustotal.py`, HTTP tests | Manual lookup, labelled simulation, report and dashboard context are implemented in source. Tests use a mocked HTTPS response. The release containing it is deployed on blue; a real provider lookup remains unverified. |
| SSH connection observations | `lib/connections.py`, CLI, terminal and dashboard; `tests/test_connections.py`, HTTP checks | The dashboard lists retained successful password logins from journal records, including repeated logins. It cannot identify every device or other login methods; IPs may be shared. CLI and terminal also show established TCP connections on port 22. The dashboard can select a source and display an existing VirusTotal result, using gray when unavailable. Color mapping is 0 flags green, 1–6 yellow, 7+ red. The owner confirmed a live Mac SSH session appeared in Connections, and the CLI reported an active connection ([December 3 evidence](verification/2026-12-03-home-update.md)). Blocking, timed restrictions, access limits and countdowns are abandoned under ADR 0004. |

Blue passed 82 packaged tests on November 25. The monitor, cleanup and Discord units and the launcher were switched to release `0.1.0-342daa1`. A subsequent terminal demonstration showed the monitor running with 80 stored events and zero alerts. These are historical VM results. [Release checks](verification/2026-11-25-release-verification.md) · [Service switch](verification/2026-11-25-service-switch.md)

The home Fedora deployment target runs commit `77b6640`; its monitor, dashboard and scheduled timers started after a December 3 reboot. [Latest verification](verification/2026-12-03-home-update.md). The six units were installed and live-verified on December 1, when 132 local checks passed and an automatic Discord delivery of a live alert was observed. [Home deployment](verification/2026-12-01-home-deployment.md)

## Simulated and planned

- Synthetic CLI/demo records are kept separate from live state. The archived browser simulation does not run the monitor or providers.
- The guided VirusTotal simulation uses a prepared vendor count in separate fixture state.
- SSH blocking is abandoned under [ADR 0004](adr/0004-abandon-ssh-blocking.md), not planned or an active protection. Earlier simulated blocking and the withdrawn design are historical evidence only.
- Discord browser configuration controls remain planned.
- NAS/router syslog intake, SQLite and Compose belong to the broader future blueprint, not this college runtime.

## Remaining work

1. Observe a later unattended cleanup/catch-up run. Live detection scenarios and Discord timer startup after a Blazora reboot have been observed ([evidence](verification/2026-12-03-home-update.md)).
2. Resolve owner decisions on rolling-window/replay semantics and durable recovery. The owner accepted the current SSH password-event scope; implementation choices do not alone close the remaining discussion tickets.
3. Settle required-check policy and manual deployment evidence. CI means automated repository checks; the GitHub Actions workflow passed on commit `41ef94a` ([run](https://github.com/BL47E/heimdall-ssh-security-monitor/actions/runs/47135105820)).
4. Rehearse the complete final demonstration with the labelled VirusTotal example. Verify a live public-IP lookup separately if needed. Reports must describe actual observations and reviews without implying enforcement.
5. Prepare the proposal/report, Gantt chart and presentation; record both students' real contributions. Faculty tool acceptance, final format, title-page dates, deadline and presentation duration remain unconfirmed.

Use the [backlog](build-backlog.md) for issue links, [runbook](runbook.md) for operating commands and [evaluation alignment](evaluation-alignment.md) for supplied academic requirements. The [verification index](verification/README.md) separates current evidence from earlier checkpoints.
