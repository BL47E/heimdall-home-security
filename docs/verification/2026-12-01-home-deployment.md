# December 1 home deployment — Fedora target service installation and live checks

The owner approved installing the reviewed systemd units on the home deployment target (Fedora Workstation, hostname `blazeora`, Tailscale IPv4 `100.87.140.78`) so monitoring and the dashboard no longer depend on an open terminal tab. The target is not the Ubuntu lab VMs: its SSH journal unit is `sshd`, and it runs SELinux in enforcing mode. Both environment differences are firsts for Heimdall and are covered below.

All six unit templates from `deploy/` at commit `0717015` were resolved for owner `blaze`, group `blaze`, repository `/home/blaze/Heimdall` and state `/home/blaze/.local/state/heimdall`, passed `systemd-analyze verify`, and were installed root-owned into `/etc/systemd/system/` with the owner's administrator password supplied through a private prompt; the password stayed out of chat, commands and Git. The earlier CLI-started standalone monitor was retired cleanly before the service took over, following the runbook's single-monitor rule.

## Installed units

- `heimdall-monitor.service` — enabled (multi-user target), `Wants=heimdall-dashboard.service`, journal read through `SupplementaryGroups=systemd-journal`.
- `heimdall-dashboard.service` — same owner/release/state, `PartOf=heimdall-monitor.service`, pulled in by the monitor; the supervisor binds `tailscale ip -4` (`100.87.140.78:8765`) with the loopback fallback.
- `heimdall-cleanup.timer` (daily, persistent, 15-minute randomized delay) and `heimdall-discord.timer` (20 seconds after boot, 15-second cadence) — enabled; both services run as `blaze` with writes limited to the state directory.

## Environment findings

- The full local suite passed on the target before installation: 26 shell tests plus 106 Python tests, all green.
- **SELinux (Fedora-only):** with SELinux enforcing, system services cannot execute files labeled `user_home_t`. Both units first failed at step EXEC with status 203 and "Permission denied", and the monitor reached its start limit. The kernel log shows no AVC because the denial is dontaudited. Relabeling `bin/heimdall` and `scripts/start-dashboard.sh` to `bin_t` fixed execution, and `semanage fcontext` rules persist those labels across future relabels. The Ubuntu lab has no SELinux, so this failure mode could not appear there.
- `tailscale0` was already in firewalld's `trusted` zone, so dashboard port 8765 is reachable from the Tailscale network without any firewall change. No firewall or device change was made in this session.
- `journalctl -u sshd` is readable by `blaze` on this machine.

## Live checks after installation

- Monitor and dashboard report `active (running)`; the CLI reports manager `systemd` with a matching unit identity (release, data directory and owner).
- The persisted pause from the earlier standalone session survived the switch: the service monitor started paused, and the dashboard stayed reachable the whole time. A deliberate failed SSH password attempt while paused was not recorded — the failure count stayed at four with no new event — so paused events are skipped while the service and dashboard keep running.
- After resuming, four deliberate failed-password attempts from `127.0.0.1` (invalid user `heimdalltest`) produced exactly four counted failure events plus supporting observations explicitly marked "not counted as an attempt". The fourth failure raised alert `ssh-486e2d58378604aa9d10ad16` (MEDIUM, needs review, 4-in-300-seconds rule, all four event IDs referenced). The enabled production Discord webhook received the notification automatically through the timer: one delivered, zero pending.
- `systemctl stop heimdall-monitor.service` stopped the dashboard as designed (both inactive; the address refused connections), and starting the monitor restored both with all records preserved — 20 observations, one alert, cursor continuity, monitoring running unpaused with available coverage.
- Browser-equivalent dashboard checks over `http://100.87.140.78:8765`: login with the owner token succeeded with a browser `Origin` header (session cookie plus CSRF), authenticated `/api/status` and `/api/alerts` returned the live monitor state and alert, and wrong or missing credentials were rejected (401). Login without a browser-equivalent `Origin` is refused, matching the design.
- A manual `heimdall-cleanup.service` run finished successfully with nothing to expire; the timer is scheduled for its next daily slot.

## Limits and remaining checks

- Startup after an actual reboot is not yet observed; the units are enabled, so one owner reboot completes this check.
- Access from the owner's Mac over Tailscale, including sign-in from another device, remains for the owner to verify ([issue 16](https://github.com/BL47E/heimdall-home-security/issues/16)). Localhost fallback and automatic rebinding after a live Tailscale address change were not exercised.
- The monitor was resumed mid-session at 21:06 IST; the state file records no caller, so the controlling action (CLI, TUI or dashboard) is presumed owner-side and unconfirmed.
- The test alert from `127.0.0.1` was generated by this verification and remains `needs_review` for the owner to close.
- The owner pasted the dashboard web token into the agent chat earlier; rotation was recommended and remains an owner choice.
