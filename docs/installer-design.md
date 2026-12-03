# Release installer design

Status: implemented in the source tree and tested with simulated releases. Check the repository's Releases page for publication status.

The owner requests an interactive installer for Fedora and Ubuntu that selects the latest GitHub release, installs missing prerequisites, installs Heimdall's existing services with confirmation, and can safely upgrade a previous installation while preserving local state. The owner approved offering to install and start an SSH server only after explaining its network exposure and receiving the installing user's explicit confirmation. The installer must not modify firewall rules, SSH server configuration, network settings, accounts or group membership. It must fail with actionable guidance if journal access is unavailable rather than silently changing permissions.

## Release and verification

- Download release metadata from the GitHub API's latest-release endpoint. If the API is unavailable, such as when its anonymous rate limit is reached, use GitHub's latest-release redirect and strictly validate its destination. Require the expected versioned release archive and matching SHA-256 checksum asset; reject missing, malformed or ambiguous metadata. Never silently install from `main` when a release is absent.
- Verify the archive before using it. A checksum obtained from the same release detects corruption but does not independently authenticate a compromised release. Reject absolute paths, traversal, links, devices and unexpected archive structure when extracting into a private staging directory.
- The bootstrap script is public source fetched over HTTPS. The one-line command executes downloaded code, so the user must trust the repository and transport; provide a review-first alternative in the README.

## Host and approval

- Require a non-root interactive user, a working terminal, Fedora or Ubuntu, systemd, `curl`, and `sudo`. Refuse unsupported systems or noninteractive execution before making changes. For `curl | bash`, use the controlling terminal for all questions and sudo input rather than consuming the script stream.
- List missing dependencies and install them via `dnf` or `apt` only after explicit confirmation. If SSH is stopped, explain the network exposure and ask separately before installing or enabling and starting it. Reuse the existing Heimdall service installer only after separately explaining and receiving confirmation for its systemd and SELinux changes. Do not alter SSH configuration or firewall/network settings, or grant journal group membership.
- Check that the SSH service and journal are usable and explain manual recovery if they are not. Discord, VirusTotal, and Tailscale remain optional.

## Installation and upgrade

- Install the application under a stable, owner-controlled directory, with local state kept separately. Do not overwrite an unrecognized existing installation, launcher, service or state path. A previous manually installed checkout can be migrated only if its service configuration verifies and its state has the expected legacy shape; retain the checkout.
- A recognized upgrade stages and verifies the new release first, checks its `STATE_FORMAT` declaration against the existing installation, stops monitoring and the scheduled send/cleanup work briefly, and snapshots private state before switching application files. Restart services and verify monitor coverage and dashboard state. On failure restore the previous application and service configuration and retain the private state snapshot for inspection; do not automatically overwrite potentially newer state with that snapshot. Report rollback failure and retain recovery files. Future incompatible state changes must use a new format declaration and a separately reviewed migration.
- Keep existing alert history, configuration, tokens and notification queue untouched. Do not make credential-dependent network requests as part of installation.
- Test success, declined operations, unsupported hosts, missing assets, invalid checksums and archive paths, pre-existing foreign installations, upgrade failure and rollback using isolated fake providers and disposable state. No test should alter the host's real services, network or user files.

Disposable Ubuntu 24.04 and Fedora 45 systemd containers have exercised fresh installations, including package installation and the SSH confirmation. Ubuntu also exercised an upgrade and recovery from a deliberately broken release. These used simulated release downloads; they do not establish that the public GitHub release or Fedora SELinux enforcement has been verified.
