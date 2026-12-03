<div align="center">

# 🛡️ Heimdall

### Explainable SSH security monitoring with Linux shell scripts

A college project for Linux & Shell Programming (CSET-213).

**[Status](docs/status.md)** · **[Runbook](docs/runbook.md)** · **[Milestone plan](docs/college-milestone-plan.md)** · **[Evaluation requirements](docs/evaluation-alignment.md)** · **[Dashboard decision](docs/adr/0003-shell-monitor-with-local-dashboard.md)**

**[Learn the project](docs/project-learning-guide.md)**

</div>

## What Heimdall does

Heimdall reads supported SSH password events from the Ubuntu system journal and groups repeated failures into explainable local alerts. By default, four failures from one IP within five minutes trigger an alert. The owner can investigate evidence, record a review, and export a text report through the terminal or authenticated local dashboard.

- **Implemented:** local SSH monitoring, persistent investigations, terminal and browser interfaces, service controls, scheduled retention, and optional Discord notifications.
- **Simulated:** the isolated demo and VirusTotal example use labelled sample data. Manual VirusTotal lookups are implemented, but a live lookup has not been verified on the lab installation.
- **Planned:** general Linux deployment and private remote dashboard access.
- **Excluded:** SSH blocking and access restrictions were abandoned by the owner on December 2; see [ADR 0004](docs/adr/0004-abandon-ssh-blocking.md).

The current Blazora deployment was verified after a reboot on December 3. See [implementation status](docs/status.md) for evidence and limitations.

## Try the offline demo

From the repository directory, with Bash, `jq` and Python 3 installed, run:

```sh
./bin/heimdall demo
```

The demo uses separate synthetic state and needs no credentials or internet connection. For live Ubuntu monitoring, installation, dashboard login and service management, follow the [runbook](docs/runbook.md).

## Release installer

The interactive Fedora and Ubuntu installer requires a published GitHub release containing the installer, archive and checksum. Check the repository's Releases page for availability before running:

```sh
(set -o pipefail; curl -fsSL https://github.com/BL47E/heimdall-ssh-security-monitor/releases/latest/download/install.sh | bash)
```

Run it in a terminal as the account that should own Heimdall; do not run the command as root. The machine needs `curl`, configured `sudo` access and systemd beforehand. The installer fetches the latest stable release, checks its checksum, asks before installing missing dependencies or starting an SSH server, and asks before installing Heimdall services. On a recognized installation it preserves local state, checks the state format, and attempts to restore the previous version if the upgrade fails.

A checksum detects corruption but does not independently authenticate the release. Piping a downloaded script into Bash executes it immediately; to inspect it first, download it and read it before running it:

```bash
curl -fsSL -o heimdall-install.sh https://github.com/BL47E/heimdall-ssh-security-monitor/releases/latest/download/install.sh
less heimdall-install.sh
bash heimdall-install.sh
```

The installer does not modify firewall rules, SSH configuration, accounts or network settings. Discord, VirusTotal and Tailscale are optional. The implementation and limitations are described in the [installer design](docs/installer-design.md).

## Checks and deployment

Run the local checks from the repository root:

```sh
bash tests/test_monitor.sh
python3 -m unittest discover -s tests
bash tests/test_install.sh
node tests/test_connections_refresh.js
```

The last check requires Node.js; the other checks use the project's shell and Python tools.

An offline GitHub Actions workflow runs these checks on pushes and pull requests; the hosted run for commit `41ef94a` passed ([run](https://github.com/BL47E/heimdall-ssh-security-monitor/actions/runs/47135105820)). Required-check policy and manual deployment evidence are still being decided in [issue #12](https://github.com/BL47E/heimdall-home-security/issues/12). The [runbook](docs/runbook.md) describes the current Blazora setup.

## Home deployment target

Blazora, the owner's Fedora Linux PC, is Heimdall's main system. Monitoring, the dashboard and records run there. Open the terminal user interface (TUI) on Blazora with `heimdall`; the owner has also confirmed dashboard login from the Mac over Tailscale. Dashboard fallback, monitoring and an automated terminal session during a Tailscale disconnection were verified; an actual address change remains open. See [private remote access](https://github.com/BL47E/heimdall-home-security/issues/16).

The Ubuntu VMs were an earlier development lab and are no longer a current deployment or verification target. See the [blueprint](HEIMDALL_BLUEPRINT.md) for the broader direction.

## Current status

On Blazora, the monitor, dashboard, cleanup and Discord units are installed and started after a reboot; the Mac accessed the dashboard and a live SSH connection appeared in Connections ([evidence](docs/verification/2026-12-03-home-update.md)). The Ubuntu VM results remain historical. VirusTotal supports manual lookups and labelled simulation; a live lookup remains unverified. SSH blocking is excluded from current and future scope under [ADR 0004](docs/adr/0004-abandon-ssh-blocking.md).

See the [status matrix](docs/status.md) for implementation and evidence, the [runbook](docs/runbook.md) for operation, and the [verification index](docs/verification/README.md) for dated results. Faculty acceptance of the Python dashboard bridge remains unconfirmed. The earlier browser simulation is not the Linux monitor.

## Terminal onboarding

From a retained release directory on Linux, run `bash scripts/install-cli.sh` once to make `heimdall` available by name for your Bash account. Open a new terminal and run `heimdall --help` for the command list or `heimdall --console` to open the keyboard-driven terminal app.

First launch checks prerequisites and SSH journal access, guides you through local state setup, and can install the background services (sudo itself asks for your password; the app never sees it) before saving completion when you confirm. It adopts existing records unchanged. Later launches open Overview, where you can check the monitor, review alerts and open **Rules** to edit the failure threshold, time window or retention; on wide terminals a permanent right-side panel shows main and advanced system stats with up to five recent activities. Type `/exit` to leave. [Terminal panel controls](docs/runbook.md#terminal-panel-and-onboarding)

## Milestone behavior and remaining targets

Heimdall watches SSH login records, explains a configurable alert when four failures from one IP occur within five minutes, and retains local investigation history. Optional Discord delivery and VirusTotal reputation add context without making local monitoring depend on internet access. The guided demo labels synthetic data and actions.

The [milestone plan](docs/college-milestone-plan.md) defines behavior and safety boundaries; [status](docs/status.md) records remaining work and evidence. The broader home-system design in the [blueprint](HEIMDALL_BLUEPRINT.md) remains planned.

## Systems and historical lab

Blazora runs Fedora and is the main Heimdall system; the MacBook is an authorized dashboard and SSH client. Earlier work used two Ubuntu ARM64 virtual machines in Parallels on the MacBook:

1. **Heimdall VM:** SSH service, shell monitor, terminal management and local records.
2. **Test VM:** controlled SSH attempts over a private virtual network.

Those VMs are historical evidence, not required for current operation. Blazora reads the `sshd` system journal. Private addresses must not be sent to VirusTotal; the guided reputation demonstration uses labelled simulated results.

## Continue the milestone

The runtime uses shell scripts, jq, local files and the Python standard library on Fedora. The [backlog](docs/build-backlog.md) links GitHub Issues, and [status](docs/status.md) tracks verification and open decisions. Ten working days was a planning target, not a confirmed submission date.

## Academic documents

- [Supplied 30-mark rubric](docs/reference/evaluation-rubric.docx)
- [Supplied idea template](docs/reference/idea-template.docx)
- [Criteria, formatting and evidence mapping](docs/evaluation-alignment.md)

The idea template allows at most three realistic quantified objectives and requires a Gantt chart. The rubric awards 6 marks each for analysis, design, implementation, report and communication. Keep the final design consistent with working modules and record both students' actual contributions.

A separate CSET213 report structure and formatting guide was supplied on December 3. Whether the idea template is also required as a separate proposal, the submission date, presentation duration and correct title-page dates remain open for faculty confirmation.

## Earlier reference artifacts

[Historical references](docs/archive/README.md) include the earlier browser simulation, proposal artifacts and supplementary rubric guide. They predate the current milestone and may describe broader or older behavior; they do not establish implemented features or replace the supplied rubric. The current plan and evaluation mapping take precedence. The [documentation index](docs/index.html) links current documents and the archive.

The browser simulation can be opened directly from disk; it does not run the Linux monitor or send real notifications.

## Academic context and authors

- Anirdeep Das — S25CSEU1973
- Harshit Gupta — S25CSEU1971
- Faculty guide: Dr. Vimal Kumar Baghel
- Course: Linux & Shell Programming (CSET-213)

Use the [glossary](GLOSSARY.md) for project terminology and [AGENTS.md](AGENTS.md) for contribution guidance. Work is tracked in this repository's GitHub Issues.
