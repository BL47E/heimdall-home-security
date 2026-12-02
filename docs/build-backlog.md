# Build backlog

GitHub Issues are the implementation tracker. This index links the initial work packages; issue comments hold current ownership, status and verification evidence. Ready-for-human items cover lab/team work; dependent implementation packages begin as needs-triage until their inputs are settled.

## College work packages

Use the [status matrix](status.md) for implementation evidence and the [checklist](../checklist.md) for remaining acceptance checks. An issue can stay open after part of its scope ships.

The owner-requested shell monitor/dashboard extension is tracked in [issue 13](https://github.com/BL47E/heimdall-home-security/issues/13). Earlier issue comments are historical checkpoints; the linked evidence and checklist describe subsequent work.

Design decisions are tracked separately in [Chart the shell-first college milestone and CI decisions](https://github.com/BL47E/heimdall-home-security/issues/8). Query its native child issues for open decisions; see [Wayfinding operations](agents/issue-tracker.md#wayfinding-operations). The [development diary](../diary.md) records dated observations and the [checklist](../checklist.md) distinguishes completed preparation from planned runtime behavior.

- [Prepare the two-VM Ubuntu ARM64 lab and capture SSH log fixtures](https://github.com/BL47E/heimdall-home-security/issues/1) — Day 1.
- [Implement shell SSH parsing and rolling-window alerts](https://github.com/BL47E/heimdall-home-security/issues/2) — Days 2–3.
- [Add persistent investigations, CLI/TUI and background service management](https://github.com/BL47E/heimdall-home-security/issues/3) — Days 4–5.
- [Add Discord webhook alerts and grouped outage recovery](https://github.com/BL47E/heimdall-home-security/issues/4) — Day 6.
- [Add optional VirusTotal reputation context and investigation exports](https://github.com/BL47E/heimdall-home-security/issues/5) — Day 7.
- [Guided demonstration work package](https://github.com/BL47E/heimdall-home-security/issues/6) — Days 8–9. Its earlier optional enforcement scope was cancelled by [ADR 0004](adr/0004-abandon-ssh-blocking.md); earlier issue wording is historical.
- [Prepare rubric evidence, proposal and presentation with both team members](https://github.com/BL47E/heimdall-home-security/issues/7) — Throughout; finalize Day 10.

## Home deployment backlog

- [Provide private Tailscale access to the Heimdall dashboard on a Linux system](https://github.com/BL47E/heimdall-home-security/issues/16) — planned follow-up for the home deployment.

See [the checklist](../checklist.md) for the ordered acceptance gates and [the milestone plan](college-milestone-plan.md) for scope. SSH blocking is excluded from current and future scope. Preserve final-day rehearsal.
