# SSH observation and response boundary

Status: SSH blocking abandoned by owner decision on 2026-12-02; see [ADR 0004](adr/0004-abandon-ssh-blocking.md). Manual and automatic blocking, time-limited restrictions, unblock controls, access limits, countdowns and session termination are excluded from current and future scope. The former design and recovery gates below are withdrawn, not pending implementation.

Heimdall supports monitoring, explainable alerts, investigation history, review, reports, optional reputation context and notifications. Review and reputation labels do not change access or prove that a source is safe or malicious. Earlier placeholder controls and the experimental fake-firewall coordinator are outside scope and do not establish active protection; this documentation update does not claim their removal.

## Device identification — current scope

Nmap OS detection is a separate optional, owner-initiated operation against a selected authorized IP. It sends active probes and produces an estimate, not a device identity; proxies, firewalls and address reassignment can make it unavailable or misleading. The terminal action confirms the IP, invokes Nmap through interactive sudo when required, and shows an estimate or Unknown without storing the result. No automatic scanning is approved. Nmap was installed on the Fedora testbench on December 2; a live scan remains unverified. SSH blocking is excluded; scan results provide investigation context only.

## Withdrawn design history

The complete earlier draft follows for provenance, including the December 2 manual-block proposal and experimental-coordinator description. All requests, proposed deliveries, implementation instructions and review gates in this historical section are superseded by ADR 0004. Its observations and limitations remain historical evidence; it does not authorize further enforcement work.

---

# Proposed SSH connection response design

Status: draft for owner review. No firewall or account changes are implemented by this document. The owner requested a connection detail view with a permanent block, a time-limited block measured in minutes, hours or days, a countdown, and a green/yellow/red assessment. The existing college milestone requires a separate response design review and tested VM-console recovery before real enforcement is activated.

## Proposed first delivery: manual block on Fedora — 2026-12-02

The owner requested a confirmed, manual block and unblock of a selected SSH source. This first delivery would be indefinite, apply only to new inbound TCP connections to port 22, and leave existing sessions alone until termination is separately designed and tested. It does not authorize automatic blocking, timed blocks, account bans, or a claim to identify a device from an IP address. Those remain planned.

The December 2 read-only inspection found firewalld active: `wlp1s0` is in `FedoraWorkstation`, and `tailscale0` is in `trusted`, whose target is ACCEPT. A rule tested only on the Wi-Fi zone cannot establish protection on Tailscale. The firewall backend and priority must be proven in an isolated Fedora test for both zones before adoption; do not assume a zone rule takes precedence over established connections or a trusted-zone ACCEPT.

Candidate design for review:

- Keep the dashboard and monitor unprivileged. A separately installed, root-owned helper accepts only fixed block, unblock and inspect operations with one canonical IPv4 or IPv6 address; reject loopback, unspecified and multicast addresses and malformed inputs. Its authorization must restrict callers to the intended Heimdall service identity. Root-owned code and configuration must not be writable by that identity. No shell interpolation or general-purpose privileged command is permitted.
- Investigate a dedicated firewalld policy scoped to traffic entering all relevant zones and destined for the host, with a priority and source/port-specific reject rule for each address. Verify actual ordering against `trusted`, other policies, and connection tracking before choosing it; if this cannot be demonstrated, do not install it. Do not alter unrelated existing zones or services. Account explicitly for future interfaces and zone changes.
- Record a durable request and audit result under privileged ownership, serialize operations, query both running and persistent firewall configuration, and show success only when both are confirmed. On partial failure, report the mismatch and recovery action; reconcile and verify at startup and after firewall reload. Do not infer a successful block solely from an application record. Removing a block must remove only Heimdall-owned rules.
- The connection detail must show the exact IP, explain that everyone sharing it is affected, and require explicit confirmation. A separate list of blocked sources must remain accessible even when a connection disappears, and provide confirmed unblock. Review status never changes a block. Failed or unverified actions remain visible and trigger the milestone's urgent notification requirement.
- Before enabling on the testbench, verify a local console login and practice recovery in an isolated Fedora environment. Exercise IPv4 and IPv6, Wi-Fi and Tailscale-equivalent trusted zones, unrelated ports, existing versus new sessions, duplicate and concurrent requests, partial failures, firewall reload, reboot persistence, unblock and recovery. Do not claim enforcement until observed from a second controlled source.

An experimental coordinator in `lib/ssh_blocking.py` is exercised only with an in-memory fake firewall. It validates individual IPs, records intent and audit history, checks both simulated firewall configurations, exposes partial failures, and can reconcile pending intent when explicitly called. It has no real firewall adapter or installed authorization boundary and is not connected to the TUI or services. Its configuration verification does not prove network enforcement. Root-owned state protection, a privileged helper, urgent notifications, detection reset, production recovery and real-firewall tests remain unimplemented; SSH blocking is still planned and inactive.

### Device identification

Nmap OS detection is a separate optional, owner-initiated operation against a selected authorized IP. It sends active probes and produces an estimate, not a device identity; proxies, firewalls and address reassignment can make it unavailable or misleading. The terminal action confirms the IP, invokes Nmap through interactive sudo when required, and shows an estimate or Unknown without storing the result. No automatic scanning is approved. Nmap was installed on the Fedora testbench on December 2; a live scan remains unverified. A scan result must not drive a blocking decision automatically.

## Scope and decisions

The current connection list observes established TCP connections to local port 22 and previously recorded successful password logins. Current connections do not reliably identify a username. A source IP can represent multiple users or devices. The proposed action target is the source IP. The owner asked to interrupt an existing SSH session and to base the assessment colors on VirusTotal reputation. The dashboard maps zero flags to green, 1–6 to yellow, and 7 or more to red; unknown remains gray. These colors summarize the existing vendor-count labels and do not prove safety or maliciousness. No classification should claim a connection is safe when evidence is missing.

A permanent block should remain active until the owner explicitly removes it. A timed block should expire at its recorded deadline. The countdown should use that deadline and show the actual enforcement result; reaching zero alone does not establish that a firewall rule was removed. The new timed expiry is an owner-requested extension to the milestone's indefinite-block behavior.

## Proposed source-IP approach, subject to the owner decision

Use a dedicated, narrowly scoped firewall component that targets inbound SSH only, supports both IPv4 and IPv6, and does not modify unrelated rules. Validate and canonicalize addresses before handing them to a privileged component. Keep the dashboard and terminal unprivileged; use a narrowly authorized helper with fixed operations and arguments. No shell command should be constructed from browser input.

Persist the source, action, start time, optional expiry, requested state, observed enforcement state, result and audit history. Serialize updates and recover from crashes or interrupted operations. Do not mark an action successful until the firewall confirms it. Reconcile persisted intent and actual firewall state at startup, including expired timed blocks and any downtime. Retention must preserve active blocks and their evidence. A failed block, removal or restoration must be visible and generate the urgent notification required by the milestone.

The interface should show the selected IP, explain that all SSH users from that IP are affected, and require an explicit action. Provide unblock with confirmation. Explain whether existing connections are affected after the firewall behavior is verified. New failures after an unblock must be counted separately from earlier failures, while preserving the earlier evidence. Review status must not change enforcement.

## Review and verification gates

1. Confirm the source-IP approach and review the VirusTotal color mapping. Verify a method for interrupting existing SSH sessions.
2. Choose the firewall backend and define ownership, ordering with existing rules, supported SSH ports, helper authorization and upgrade/removal behavior for the target Linux distribution.
3. Verify a fresh VM-console login and recovery path before enabling enforcement. Review the resolved configuration and obtain explicit owner approval before device or network changes.
4. Test IPv4 and IPv6 in isolated VMs, including unrelated traffic, retry and concurrent actions, crashes between state and firewall updates, reboot restoration, timed expiry during downtime, failed removal and manual unblock.
5. Test the real selected-session behavior and demonstrate that a blocked source cannot make the scoped SSH connection. Preserve honest status if enforcement cannot be verified.

For the Ubuntu VM, nftables timed sets are a candidate for enforcing expirations. A dedicated input chain could target only the configured SSH port and source IP, with IPv4 and IPv6 sets. The helper would separately attempt to terminate matching established SSH sockets and report its result. Chain priority, existing firewall compatibility, socket termination permissions, and recovery must be verified before approval. The final backend and ownership remain open. [nftables element timeouts](https://wiki.nftables.org/wiki-nftables/index.php/Element_timeouts)
