import importlib.util
import fcntl
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('release_installer', ROOT / 'scripts/install-release.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class ReleaseInstallerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.release = self.root / 'release'
        (self.release / 'bin').mkdir(parents=True)
        (self.release / 'scripts').mkdir()
        (self.release / 'bin/heimdall').write_text('new')
        (self.release / 'scripts/install-services.sh').write_text('new installer')
        (self.release / 'scripts/install-cli.sh').write_text('new launcher')
        (self.release / 'STATE_FORMAT').write_text('heimdall-state-v1\n')
        self.app = self.home / '.local/share/heimdall/app'
        self.data = self.home / '.local/state/heimdall/state.json'
        self.data.parent.mkdir(parents=True)
        self.state_text = json.dumps({'config': {}, 'events': [{'id': 'retained'}], 'alerts': []})
        self.data.write_text(self.state_text)

    def existing_install(self):
        (self.app / 'bin').mkdir(parents=True)
        (self.app / 'scripts').mkdir()
        (self.app / 'bin/heimdall').write_text('old')
        (self.app / 'scripts/install-services.sh').write_text('old installer')
        (self.app / installer.MARKER).write_text(json.dumps({'repository': installer.PROJECT, 'version': '0.1.0', 'state_format': 'heimdall-state-v1'}))

    def test_fresh_install_creates_managed_application(self):
        self.data.unlink()
        with mock.patch.object(installer, 'existing_unit_directory', return_value=None), \
             mock.patch.object(installer, 'confirm', return_value=True), \
             mock.patch.object(installer, 'command') as command, \
             mock.patch.object(installer, 'verify_running'):
            installer.install(self.release, '0.2.0', self.home)
        self.assertEqual((self.app / 'bin/heimdall').read_text(), 'new')
        self.assertFalse(self.data.exists())
        self.assertEqual(len(command.call_args_list), 2)

    def test_upgrade_failure_restores_previous_app_and_state(self):
        self.existing_install()
        (self.data.parent / 'important.lock').write_text('custom retained data')
        calls = []

        def execute(args, **kwargs):
            calls.append(args)
            if args[-1].endswith('scripts/install-services.sh') and (self.app / 'bin/heimdall').read_text() == 'new':
                raise subprocess.CalledProcessError(1, args)

        with mock.patch.object(installer, 'existing_unit_directory', return_value=self.app), \
             mock.patch.object(installer, 'confirm', return_value=True), \
             mock.patch.object(installer.subprocess, 'run'), \
             mock.patch.object(installer, 'command', side_effect=execute), \
             mock.patch.object(installer, 'verify_running'):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(self.release, '0.2.0', self.home)
        self.assertEqual((self.app / 'bin/heimdall').read_text(), 'old')
        self.assertEqual(self.data.read_text(), self.state_text)
        self.assertTrue(any(args[-1].endswith('scripts/install-services.sh') for args in calls))
        base = self.home / '.local/share/heimdall'
        snapshots = list(base.glob('.backup-*/state-backup'))
        self.assertEqual(len(snapshots), 1)
        self.assertEqual((snapshots[0] / 'state.json').read_text(), self.state_text)
        self.assertEqual((snapshots[0] / 'important.lock').read_text(), 'custom retained data')
        self.assertEqual(list(base.glob('.install-*')), [])

    def test_state_snapshot_rejects_symbolic_links(self):
        (self.data.parent / 'unsafe').symlink_to('/etc/passwd')
        with self.assertRaisesRegex(RuntimeError, 'symbolic link'):
            installer.snapshot_state(self.data.parent, self.root / 'backup')
        self.assertFalse((self.root / 'backup').exists())

    def test_unverified_service_is_not_replaced(self):
        existing = self.root / 'existing'
        (existing / 'scripts').mkdir(parents=True)
        (existing / 'scripts/install-services.sh').write_text('previous')
        with mock.patch.object(installer, 'existing_unit_directory', return_value=existing), \
             mock.patch.object(installer.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'verify')), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()
        self.assertFalse(self.app.exists())
        self.assertEqual(self.data.read_text(), self.state_text)

    def test_unowned_existing_state_is_not_adopted(self):
        with mock.patch.object(installer, 'existing_unit_directory', return_value=None), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'no verified installation'):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()
        self.assertEqual(self.data.read_text(), self.state_text)

    def test_unrelated_existing_heimdall_unit_is_not_overwritten(self):
        replies = [subprocess.CompletedProcess([], 0, 'LoadState=not-found\nWorkingDirectory=\n', ''),
                   subprocess.CompletedProcess([], 0, 'loaded\nnot-found\nnot-found\nnot-found\nnot-found\n', '')]
        with mock.patch.object(installer.subprocess, 'run', side_effect=replies):
            with self.assertRaisesRegex(RuntimeError, 'services exist without the monitor'):
                installer.existing_unit_directory()

    def test_incompatible_state_format_is_not_upgraded(self):
        self.existing_install()
        (self.release / 'STATE_FORMAT').write_text('heimdall-state-v2\n')
        with mock.patch.object(installer, 'existing_unit_directory', return_value=self.app), \
             mock.patch.object(installer.subprocess, 'run'), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'not compatible'):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()
        self.assertEqual((self.app / 'bin/heimdall').read_text(), 'old')
        self.assertEqual(self.data.read_text(), self.state_text)

    def test_overlapping_state_directory_is_rejected(self):
        with mock.patch.dict('os.environ', {'HEIMDALL_DATA_DIR': str(self.app / 'data')}), \
             mock.patch.object(installer, 'existing_unit_directory') as inspect:
            with self.assertRaisesRegex(RuntimeError, 'must not overlap'):
                installer.install(self.release, '0.2.0', self.home)
        inspect.assert_not_called()

    def test_systemd_unsafe_path_is_rejected_before_services_change(self):
        with mock.patch.dict('os.environ', {'HEIMDALL_DATA_DIR': str(self.root / 'state with space')}), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'cannot contain whitespace'):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()

    def test_second_installer_fails_before_changing_services(self):
        base = self.home / '.local/share/heimdall'
        base.mkdir(parents=True)
        lock = base / '.install.lock'
        with lock.open('w') as held:
            lock.chmod(0o600)
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with mock.patch.object(installer, 'command') as command:
                with self.assertRaisesRegex(RuntimeError, 'already running'):
                    installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()

    def test_interrupted_upgrade_is_preserved_for_inspection(self):
        interrupted = self.home / '.local/share/heimdall/.install-old/previous'
        interrupted.mkdir(parents=True)
        (interrupted / 'important').write_text('old release')
        with mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'interrupted installation'):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()
        self.assertEqual((interrupted / 'important').read_text(), 'old release')

    def test_verified_external_install_is_preserved_on_failed_migration(self):
        existing = self.root / 'existing'
        (existing / 'scripts').mkdir(parents=True)
        (existing / 'scripts/install-services.sh').write_text('old installer')
        (existing / 'keep.txt').write_text('old files')
        (existing / 'VERSION').write_text('0.1.0\n')
        calls = []

        def execute(args, **kwargs):
            calls.append(args)
            if args[-1] == str(self.app / 'scripts/install-services.sh'):
                raise subprocess.CalledProcessError(1, args)

        with mock.patch.object(installer, 'existing_unit_directory', return_value=existing), \
             mock.patch.object(installer, 'confirm', return_value=True), \
             mock.patch.object(installer.subprocess, 'run'), \
             mock.patch.object(installer, 'command', side_effect=execute), \
             mock.patch.object(installer, 'verify_running'):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.install(self.release, '0.2.0', self.home)
        self.assertEqual((existing / 'keep.txt').read_text(), 'old files')
        self.assertEqual(self.data.read_text(), self.state_text)
        self.assertFalse(self.app.exists())
        self.assertTrue(any(args[-1] == str(existing / 'scripts/install-services.sh') for args in calls))

    def test_keyboard_interrupt_restores_previous_installation(self):
        self.existing_install()

        def execute(args, **kwargs):
            if args[-1].endswith('scripts/install-services.sh') and (self.app / 'bin/heimdall').read_text() == 'new':
                raise KeyboardInterrupt()

        with mock.patch.object(installer, 'existing_unit_directory', return_value=self.app), \
             mock.patch.object(installer, 'confirm', return_value=True), \
             mock.patch.object(installer.subprocess, 'run'), \
             mock.patch.object(installer, 'command', side_effect=execute), \
             mock.patch.object(installer, 'verify_running'):
            with self.assertRaises(KeyboardInterrupt):
                installer.install(self.release, '0.2.0', self.home)
        self.assertEqual((self.app / 'bin/heimdall').read_text(), 'old')
        self.assertEqual(self.data.read_text(), self.state_text)

    def test_declined_install_does_not_create_application(self):
        self.data.unlink()
        with mock.patch.object(installer, 'existing_unit_directory', return_value=None), \
             mock.patch.object(installer, 'confirm', return_value=False), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'declined'):
                installer.install(self.release, '0.2.0', self.home)
        command.assert_not_called()
        self.assertFalse(self.app.exists())

    def test_ssh_is_never_enabled_when_installation_is_declined(self):
        self.data.unlink()
        with mock.patch.object(installer, 'existing_unit_directory', return_value=None), \
             mock.patch.object(installer, 'confirm', return_value=False), \
             mock.patch.object(installer, 'command') as command:
            with self.assertRaisesRegex(RuntimeError, 'declined'):
                installer.install(self.release, '0.2.0', self.home, 'sshd', True)
        command.assert_not_called()

    def test_approved_ssh_setup_enables_only_the_selected_service(self):
        self.data.unlink()
        with mock.patch.object(installer, 'existing_unit_directory', return_value=None), \
             mock.patch.object(installer, 'confirm', return_value=True), \
             mock.patch.object(installer, 'command') as command, \
             mock.patch.object(installer, 'verify_running'):
            installer.install(self.release, '0.2.0', self.home, 'sshd', True)
        self.assertEqual(command.call_args_list[0].args[0], ['sudo', 'systemctl', 'enable', '--now', 'sshd.service'])
        self.assertEqual(command.call_args_list[1].args[0], ['systemctl', 'is-active', '--quiet', 'sshd.service'])


if __name__ == '__main__':
    unittest.main()
