#!/usr/bin/env python3
"""Resolve the host OpenSSH systemd journal unit (`ssh` or `sshd`)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

VALID_UNITS = ("ssh", "sshd")
UNIT_DIRS = (
    Path("/etc/systemd/system"),
    Path("/run/systemd/system"),
    Path("/usr/lib/systemd/system"),
    Path("/lib/systemd/system"),
)


def validate_unit(unit):
    """Validate an explicit SSH unit override against the strict allowlist."""
    if unit not in VALID_UNITS:
        raise ValueError("HEIMDALL_SSH_UNIT must be ssh or sshd")
    return unit


def _unit_file_exists(unit):
    filename = f"{unit}.service"
    return any((directory / filename).exists() for directory in UNIT_DIRS)


def _systemctl_loaded(unit):
    if not shutil.which("systemctl"):
        return False
    try:
        result = subprocess.run(
            ["systemctl", "--system", "--no-ask-password", "show", "-p", "LoadState", "--value", f"{unit}.service"],
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0 and result.stdout.strip() == "loaded"


def _journal_readable(unit):
    if not shutil.which("journalctl"):
        return False
    try:
        result = subprocess.run(
            ["journalctl", "-u", unit, "--no-pager", "-n", "1", "-o", "json"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if result.returncode != 0 or not result.stdout.strip():
        return False
    first_line = result.stdout.strip().splitlines()[0]
    try:
        record = json.loads(first_line)
    except ValueError:
        return False
    cursor = record.get("__CURSOR") if isinstance(record, dict) else None
    return isinstance(cursor, str) and len(cursor) > 0


def resolve_ssh_unit(probe_journal=False):
    """Return `ssh` (Debian/Ubuntu) or `sshd` (Fedora/RHEL/Arch) for this host."""
    override = os.environ.get("HEIMDALL_SSH_UNIT", "").strip()
    if override:
        return validate_unit(override)
    if probe_journal:
        for unit in VALID_UNITS:
            if _systemctl_loaded(unit):
                return unit
        for unit in VALID_UNITS:
            if _journal_readable(unit):
                return unit
    for unit in VALID_UNITS:
        if _unit_file_exists(unit):
            return unit
    return "ssh"


def main():
    probe = "--probe" in sys.argv[1:]
    try:
        print(resolve_ssh_unit(probe_journal=probe))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
