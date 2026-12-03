#!/usr/bin/env python3
"""Install an already verified Heimdall release for the current account."""
import json
import fcntl
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

MARKER = '.heimdall-release-install.json'
PROJECT = 'BL47E/heimdall-ssh-security-monitor'


def confirm(prompt):
    return input(prompt + ' [y/N] ').strip().lower() in ('y', 'yes')


def command(args, **kwargs):
    return subprocess.run(args, check=True, **kwargs)


def existing_unit_directory():
    result = subprocess.run(['systemctl', 'show', '--system', '--no-ask-password',
                             '-p', 'LoadState', '-p', 'WorkingDirectory', 'heimdall-monitor.service'],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise RuntimeError('Unable to inspect the existing systemd monitor unit')
    fields = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
    if fields.get('LoadState') == 'not-found':
        other_units = ('heimdall-dashboard.service', 'heimdall-cleanup.service', 'heimdall-cleanup.timer',
                       'heimdall-discord.service', 'heimdall-discord.timer')
        remaining = subprocess.run(['systemctl', 'show', '--system', '--no-ask-password',
                                    '-p', 'LoadState', '--value', *other_units],
                                   capture_output=True, text=True, timeout=10)
        states = [line.strip() for line in remaining.stdout.splitlines() if line.strip()]
        if remaining.returncode or len(states) != len(other_units) or any(value != 'not-found' for value in states):
            raise RuntimeError('Other Heimdall services exist without the monitor; inspect them before installation')
        return None
    if fields.get('LoadState') != 'loaded' or not fields.get('WorkingDirectory'):
        raise RuntimeError('Existing Heimdall service identity is ambiguous')
    path = Path(fields['WorkingDirectory'])
    if not path.is_absolute() or path.is_symlink() or not (path / 'scripts/install-services.sh').is_file():
        raise RuntimeError('Existing Heimdall service directory is not recognizable')
    return path


def read_marker(app):
    path = app / MARKER
    if app.is_symlink() or path.is_symlink() or not path.is_file():
        raise RuntimeError(f'Existing installation is not managed by this installer: {app}')
    data = json.loads(path.read_text())
    if not isinstance(data, dict) or data.get('repository') != PROJECT or not isinstance(data.get('version'), str):
        raise RuntimeError(f'Invalid installation marker: {path}')
    return data


def release_state_format(release):
    path = release / 'STATE_FORMAT'
    if path.is_symlink() or not path.is_file():
        raise RuntimeError('Release has no safe state-format declaration')
    value = path.read_text().strip()
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,63}', value):
        raise RuntimeError('Invalid state-format declaration')
    return value


def verify_state_compatibility(state, previous_app, marker, expected_format):
    state_file = state / 'state.json'
    if not previous_app:
        if state.exists() and (not state.is_dir() or any(state.iterdir())):
            raise RuntimeError('Existing state has no verified installation; inspect it before migration')
        return
    if marker:
        previous_format = marker.get('state_format')
    else:
        declaration = previous_app / 'STATE_FORMAT'
        if declaration.is_file() and not declaration.is_symlink():
            previous_format = declaration.read_text().strip()
        else:
            version_file = previous_app / 'VERSION'
            version = version_file.read_text().strip() if version_file.is_file() and not version_file.is_symlink() else ''
            # The only pre-format installation supported for migration is the
            # existing 0.1.0 shell runtime, after checking its state shape.
            if version != '0.1.0' or expected_format != 'heimdall-state-v1':
                raise RuntimeError('Legacy installation has no recognized state format')
            previous_format = expected_format
    if previous_format != expected_format:
        raise RuntimeError('Existing state format is not compatible with this release')
    if state_file.is_symlink() or not state_file.is_file():
        raise RuntimeError('Existing state file is missing or unsafe')
    data = json.loads(state_file.read_text())
    if not isinstance(data, dict) or not isinstance(data.get('config'), dict) or not isinstance(data.get('events'), list) or not isinstance(data.get('alerts'), list):
        raise RuntimeError('Existing state has an unsupported structure')


def snapshot_state(state, destination):
    """Capture private state while the monitor, sender and cleanup are stopped."""
    if not state.is_dir() or state.is_symlink():
        raise RuntimeError('Existing state directory is missing or unsafe')
    for root, dirs, files in os.walk(state, followlinks=False):
        for name in dirs + files:
            path = Path(root) / name
            if path.is_symlink():
                raise RuntimeError(f'Refusing to follow a symbolic link in state: {path}')
            if not path.is_dir() and not path.is_file():
                raise RuntimeError(f'Unsupported special file in state: {path}')
    locks = []
    try:
        for name in ('.discord.lock', '.virustotal.lock', '.transaction.lock'):
            fd = os.open(str(state / name), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            locks.append(fd)
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError(f'Could not acquire state lock: {name}')
                    time.sleep(0.1)
        lock_names = {'.discord.lock', '.virustotal.lock', '.transaction.lock', '.monitor.lock', '.monitor-lock'}
        shutil.copytree(state, destination, symlinks=True,
                        ignore=lambda path, names: [name for name in names if Path(path) == state and name in lock_names])
        for root, dirs, files in os.walk(destination, followlinks=False):
            if any((Path(root) / name).is_symlink() for name in dirs + files):
                raise RuntimeError('State changed during snapshot; symbolic links are not allowed')
    finally:
        for fd in reversed(locks):
            os.close(fd)


def verify_running(app):
    last = 'Monitor did not become ready'
    for _ in range(20):
        result = subprocess.run([str(app / 'bin/heimdall'), 'status'],
                                capture_output=True, text=True, timeout=15)
        try:
            status = json.loads(result.stdout)
            monitor = status.get('monitor', {})
            dashboard = subprocess.run(['systemctl', 'is-active', '--quiet', 'heimdall-dashboard.service'],
                                       timeout=10).returncode == 0
            if result.returncode == 0 and monitor.get('state') == 'running' and monitor.get('coverage') == 'available' and dashboard:
                return
            last = f"monitor={monitor.get('state')}, coverage={monitor.get('coverage')}, dashboard_active={dashboard}"
        except (ValueError, AttributeError):
            last = 'Could not read monitor status'
        time.sleep(1)
    raise RuntimeError(last)


def install(release, version, home, ssh_unit=None, ssh_setup=False):
    base = home / '.local' / 'share' / 'heimdall'
    if base.is_symlink():
        raise RuntimeError('Installation directory must not be a symbolic link')
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = base / '.install.lock'
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError('Installer lock is not a private regular file owned by this user')
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another Heimdall installation is already running')
        return install_locked(release, version, home, ssh_unit, ssh_setup)
    finally:
        os.close(fd)


def install_locked(release, version, home, ssh_unit=None, ssh_setup=False):
    base = home / '.local' / 'share' / 'heimdall'
    app = base / 'app'
    launcher = home / '.local' / 'bin' / 'heimdall'
    state = Path(os.environ.get('HEIMDALL_DATA_DIR') or
                 str(Path(os.environ.get('XDG_STATE_HOME') or home / '.local/state') / 'heimdall')).absolute()
    if state.is_symlink():
        raise RuntimeError('State directory must not be a symbolic link')
    if base.is_symlink() or app.is_symlink():
        raise RuntimeError('Installation directory must not be a symbolic link')
    interrupted = sorted(base.glob('.install-*'))
    if interrupted:
        raise RuntimeError(f'An interrupted installation needs inspection before retrying: {interrupted[0]}')
    state_path, app_path = state.resolve(), app.resolve()
    common = Path(os.path.commonpath((state_path, app_path)))
    if common in (state_path, app_path):
        raise RuntimeError('State and application directories must not overlap')
    for path in (app_path, state_path):
        if any(character.isspace() or character in '%\\"' for character in str(path)):
            raise RuntimeError('Application and state paths cannot contain whitespace, percent signs, quotes or backslashes')
    if launcher.is_symlink() or (launcher.exists() and
                                  (not launcher.is_file() or '# Installed by Heimdall install-cli.sh' not in launcher.read_text(errors='replace'))):
        raise RuntimeError(f'Refusing to overwrite an existing command: {launcher}')
    previous = read_marker(app) if app.exists() else None
    unit_directory = existing_unit_directory()
    previous_app = app if previous else unit_directory
    if previous and unit_directory and unit_directory != app:
        raise RuntimeError('The existing service points to a different installation; refusing to replace it')
    if previous_app:
        subprocess.run(['bash', str(previous_app / 'scripts/install-services.sh'), '--verify'], check=True)
    if not (release / 'bin/heimdall').is_file() or not (release / 'scripts/install-services.sh').is_file():
        raise RuntimeError('The release is missing required application files')
    state_format = release_state_format(release)
    verify_state_compatibility(state, previous_app, previous, state_format)
    print(f"Release: {version}; installation: {app}")
    print('The installer will register the command and install or update Heimdall systemd services.')
    print('It may set SELinux labels on Fedora and will briefly stop monitoring during an upgrade.')
    print('Scheduled cleanup and Discord delivery are paused during an upgrade and restarted afterward.')
    if previous_app and previous_app != app:
        print(f'The existing verified installation at {previous_app} will be retained as a rollback copy.')
    print('Existing alert history, configuration and credentials remain in the separate state directory.')
    if ssh_setup:
        print(f'The previously approved SSH service {ssh_unit}.service will also be enabled and started.')
    if not confirm('Proceed with these changes?'):
        raise RuntimeError('Installation declined')

    if ssh_setup:
        command(['sudo', 'systemctl', 'enable', '--now', f'{ssh_unit}.service'])
    if ssh_unit:
        command(['systemctl', 'is-active', '--quiet', f'{ssh_unit}.service'])

    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging_parent = Path(tempfile.mkdtemp(prefix='.install-', dir=base))
    staged = staging_parent / 'app'
    backup = staging_parent / 'previous'
    stopped = False
    switched = False
    snapshot_complete = False
    try:
        shutil.copytree(release, staged)
        (staged / MARKER).write_text(json.dumps({'repository': PROJECT, 'version': version, 'state_format': state_format}) + '\n')
        if previous_app:
            print('Stopping Heimdall services and timers for the upgrade…', flush=True)
            stopped = True
            command(['sudo', 'systemctl', 'stop', 'heimdall-cleanup.timer', 'heimdall-discord.timer',
                     'heimdall-cleanup.service', 'heimdall-discord.service', 'heimdall-monitor.service'])
            snapshot_state(state, staging_parent / 'state-backup')
            snapshot_complete = True
            if previous:
                app.rename(backup)
        staged.rename(app)
        switched = True
        print('Installing services; sudo may ask for your administrator password.', flush=True)
        command(['sudo', 'env', f'HEIMDALL_DATA_DIR={state}', 'bash', str(app / 'scripts/install-services.sh')])
        verify_running(app)
        command(['bash', str(app / 'scripts/install-cli.sh')])
        print(f'Heimdall {version} is installed and monitoring is available.')
        print('Open a new terminal and run: heimdall --console')
    except BaseException as exc:
        if previous_app and (switched or stopped):
            print(f'Upgrade failed: {exc}. Attempting to restore the previous version…', file=sys.stderr, flush=True)
            try:
                subprocess.run(['sudo', 'systemctl', 'stop', 'heimdall-cleanup.timer', 'heimdall-discord.timer',
                                'heimdall-cleanup.service', 'heimdall-discord.service', 'heimdall-monitor.service'], check=True)
                if switched and app.exists():
                    app.rename(staging_parent / 'failed')
                if backup.exists():
                    backup.rename(app)
                command(['sudo', 'env', f'HEIMDALL_DATA_DIR={state}', 'bash', str(previous_app / 'scripts/install-services.sh')])
                verify_running(previous_app)
                print('Previous version restored. State was not automatically reverted.', file=sys.stderr)
                if snapshot_complete:
                    retained = staging_parent.with_name(staging_parent.name.replace('.install-', '.backup-', 1))
                    staging_parent.rename(retained)
                    print(f'Private pre-upgrade state snapshot retained at {retained / "state-backup"}.', file=sys.stderr)
                    staging_parent = None
            except BaseException as rollback:
                print(f'Rollback failed: {rollback}. Retained recovery files in {staging_parent}', file=sys.stderr)
                staging_parent = None
        elif switched:
            print(f'Installation incomplete. Files remain at {app}; inspect service status and the runbook.', file=sys.stderr)
        raise
    finally:
        if staging_parent is not None:
            shutil.rmtree(staging_parent, ignore_errors=True)


def main():
    if len(sys.argv) != 5 or sys.argv[3] not in ('ssh', 'sshd') or sys.argv[4] not in ('yes', 'no'):
        raise SystemExit('Usage: install-release.py VERIFIED_RELEASE VERSION ssh|sshd yes|no')
    try:
        def interrupted(signum, _frame):
            raise InterruptedError(f'Interrupted by signal {signum}')
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGHUP, interrupted)
        install(Path(sys.argv[1]), sys.argv[2], Path.home(), sys.argv[3], sys.argv[4] == 'yes')
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        raise SystemExit(f'Heimdall installer: {exc}')


if __name__ == '__main__':
    main()
