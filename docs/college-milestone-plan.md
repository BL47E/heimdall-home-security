# Heimdall college milestone

This is the agreed 2026-11-01 milestone scope, extended by the owner's dashboard request in [ADR 0003](adr/0003-shell-monitor-with-local-dashboard.md). SSH blocking was removed from scope by [ADR 0004](adr/0004-abandon-ssh-blocking.md) on 2026-12-02. The targets below include unfinished work; [status](status.md) maps implementation to evidence, and the [checklist](../checklist.md) tracks acceptance and open work. The [blueprint](../HEIMDALL_BLUEPRINT.md) describes the broader product.

## Goal and constraints

Deliver an explainable, live SSH security demonstration for a first Linux and shell programming project. Two students are involved, with the owner doing most development. Plan for ten working days from the agreed project start; the exact submission date is unconfirmed.

The owner supplied the 30-mark evaluation rubric and idea template on 2026-11-01, followed by a separate CSET213 report structure and formatting guide on 2026-12-03. See [evaluation alignment](evaluation-alignment.md) for the criteria and evidence plan. The rubric gives 6 marks each to analysis, design, implementation, the report and communication. The idea template allows at most three realistic quantified objectives and requires a Gantt chart. Whether a separate proposal is required, any separate feature requirements, exact deadline and presentation duration remain pending. The existing repository evaluation guide is supplementary material.

## Environment and architecture

- A MacBook M4 Air with 16 GB RAM hosts two Ubuntu ARM64 VMs in Parallels: one runs the SSH monitor and local interfaces; the other generates controlled attempts on a private virtual network. Shared adapters provide outbound routes. See [lab resume notes](../checklist.md#resume-the-lab) for observed identities, addresses and outstanding connectivity evidence.
- Shell and jq handle monitoring and rules; Python's standard library provides the HTTP bridge. Faculty approval of this addition remains open. Local files use restricted permissions, atomic updates and locking. A Linux service manager provides boot startup and bounded recovery; closing the browser does not stop the monitor. See the [runtime contract](runtime-contract.md) and [status](status.md) for implemented behavior and evidence.
- The dashboard defaults to loopback; binding a specific trusted local IP requires an explicit launch option. Owner-token login and protected mutations govern review, configuration and monitor start/stop. No automatic firewall, adapter or router changes accompany dashboard access.
- Local monitoring remains useful offline. There is no outage-triggered quarantine mode.

## Detection and investigation

- Read one documented Ubuntu SSH log source; discover and test its actual format before writing the parser.
- Raise an alert at four failures from the same source IP in a rolling five-minute window, across usernames. This is a configurable heuristic, not proof of compromise.
- Show missing source addresses as unknown; do not group all unknown sources into a single source-based alert.
- Keep a continuous burst in one alert until five minutes pass without another failure from that IP. A later burst creates a new alert.
- Explain the rule, source, timestamps, failure count, evidence timeline, severity and recommended manual next step.
- Show whether an address is private/local or public without implying that either category establishes safety.
- If a successful login occurs before the alert threshold, record the number of preceding failures for the same username and IP within five minutes. Missing matching fields produce an unknown count. Success alone does not establish compromise.
- Keep local alert history, allow inspection and report export, and display monitoring and provider health clearly. Missing or unreadable logs must not be reported as healthy monitoring.
- Alerts begin as Needs review. Owners can mark them Reviewed or return them to Needs review. Preserve review history.
- New failures after review reopen an active alert as Needs review and generate a Discord update on that transition, rather than on every subsequent failure.

## VirusTotal context

Optional and disabled until configured. The owner explicitly requests a lookup after inspecting the alert and choosing an eligible, non-sensitive public IP to share. The provider receives the IP only. Heimdall rejects private and special-use addresses, caches results, and respects account quotas and rate limits. A timeout, missing key or exhausted quota produces an Unknown reputation label. See the [runbook](runbook.md#virustotal-ip-reputation).

| Vendors flagging the IP | Reputation label |
|---:|---|
| 0 | No flags found |
| 1–3 | Low concern |
| 4–6 | Medium concern |
| 7–9 | High concern |
| 10 or more | Very high concern |
| Lookup unavailable | Unknown |

Keep reputation labels separate from SSH alert severity. The agreed starting severity is Medium for a qualifying failure burst and High with ten or more vendor flags. Always show the supporting facts and lookup time; neither vendor count nor severity is a probability of compromise.

The private VM source addresses are ineligible for external lookup. Demonstrate reputation bands using clearly labelled simulated results. Any separate live lookup must use an eligible public indicator with awareness that the query shares it with the provider.

## Discord delivery

- Use a channel webhook, not a required bot implementation.
- Send live alerts promptly, including the time, source, failure count, severity, rule explanation and reputation availability. Keep detailed evidence locally.
- Save notification state across restarts. Retry delivery when Discord becomes reachable; internet connectivity alone does not establish Discord availability.
- After an outage, send pending alerts together as a list, splitting only for message limits. Mark only accepted messages as delivered.
- Delivery is best effort, with backoff and provider rate limits; exact same-second delivery cannot be guaranteed. Handle ambiguous delivery outcomes without promising duplicate-free delivery.

## SSH response boundary

The owner abandoned SSH blocking on 2026-12-02; [ADR 0004](adr/0004-abandon-ssh-blocking.md) supersedes the earlier blocking exception in ADR 0002. Manual and automatic blocks, timed restrictions, unblock controls, access limits, countdowns and session termination are excluded from current and future project scope. The former response design is retained as [withdrawn history](ssh-response-design.md#withdrawn-design-history).

Heimdall detects, explains, records, notifies and supports owner review. Recommendations remain actions the owner may take independently. Optional, confirmed Nmap OS estimation against an authorized selected IP remains separate; it does not change access. Local monitoring and the demo remain useful offline without provider credentials.

## Management and retention

The browser dashboard and commands share application operations. The [runtime contract](runtime-contract.md) specifies the implemented interface. Review records a decision about an alert; it does not change SSH access.

Keep alerts for 60 days by default, configurable. Run cleanup daily. Preserve pending notifications beyond this period until delivered. Keep supporting records needed to interpret retained alerts.

## Ten-day sequence

1. Day 1: establish both VMs, private networking, SSH and representative logs; record setup.
2. Days 2–3: parser, sample fixtures, rolling-window rule, live monitoring and explanations.
3. Days 4–5: local history, review states, commands, browser dashboard and background service lifecycle.
4. Day 6: Discord alerts, outage queue and grouped recovery delivery.
5. Day 7: optional VirusTotal context and investigation reports.
6. Day 8: guided demo, health visibility and end-to-end checks.
7. Day 9: close remaining live detection, restart and notification-recovery evidence gaps; polish investigation reports and document limitations.
8. Day 10: rehearse, verify restart/outage behavior, finish the report and presentation, and freeze features.

This is a target sequence, not a guarantee of feature completion. Prioritize live detection and explanation, then TUI/history/Discord, then enrichment/reports. Reserve rehearsal time. Draft the academic report, capture test evidence and record each student's actual contributions throughout development; Day 10 is for final checks and rehearsal, not the first report draft. Keep the final design aligned with the delivered modules.

## Demonstration evidence

The [checklist](../checklist.md) records acceptance gates and remaining live scenarios. Label simulations and distinguish them from live results. Earlier simulated blocking is historical evidence only and is not a delivery target.

## Open prerequisites

- Whether a separate proposal is required, other course requirements, exact submission date, presentation duration and title-page dates; the marking rubric, idea template and report guide have been supplied.
- Additional live expired-window, concurrent-source and success-correlation evidence; Discord timer startup after a fresh reboot and later unattended cleanup/catch-up evidence. The VM platform, blue version and exported SSH examples are already recorded.
- Optional VirusTotal credentials for a live lookup. Discord is already privately configured for the owner-approved test destination; its credential must stay out of documents and Git.
