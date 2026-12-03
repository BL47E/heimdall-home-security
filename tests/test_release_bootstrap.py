"""Exercise the exact metadata and archive validators embedded in install.sh."""
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
REPO = 'BL47E/heimdall-ssh-security-monitor'
SOURCE = (ROOT / 'scripts/install.sh').read_text()
HEREDOCS = [part.split('\nPY\n', 1)[0] for part in SOURCE.split("<<'PY'\n")[1:]]


class ReleaseBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.assertEqual(len(HEREDOCS), 2)

    def run_validator(self, code, *args):
        return subprocess.run([sys.executable, '-', *map(str, args)], input=code,
                              text=True, capture_output=True)

    def test_metadata_requires_matching_github_release_assets(self):
        name = 'heimdall-0.1.0.tar.gz'
        base = f'https://github.com/{REPO}/releases/download/v0.1.0/'
        release = {'tag_name': 'v0.1.0', 'draft': False, 'prerelease': False,
                   'assets': [{'name': item, 'browser_download_url': base + item}
                              for item in (name, name + '.sha256')]}
        metadata = self.root / 'release.json'
        output = self.root / 'assets'
        metadata.write_text(json.dumps(release))
        good = self.run_validator(HEREDOCS[0], metadata, output, REPO, 'api')
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(output.read_text().splitlines()[0], '0.1.0')
        release['assets'][0]['browser_download_url'] = 'https://evil.example/archive'
        metadata.write_text(json.dumps(release))
        self.assertNotEqual(self.run_validator(HEREDOCS[0], metadata, output, REPO, 'api').returncode, 0)

    def test_latest_redirect_fallback_requires_expected_stable_release_url(self):
        metadata = self.root / 'redirect'
        output = self.root / 'assets'
        metadata.write_text(f'https://github.com/{REPO}/releases/tag/v0.1.0')
        good = self.run_validator(HEREDOCS[0], metadata, output, REPO, 'redirect')
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertEqual(output.read_text().splitlines()[0], '0.1.0')
        for bad in (f'https://evil.example/{REPO}/releases/tag/v0.1.0',
                    f'https://github.com/{REPO}/releases/tag/v0.1.0-rc1',
                    f'https://github.com/{REPO}/releases/tag/v0.1.0?x=1'):
            metadata.write_text(bad)
            self.assertNotEqual(self.run_validator(HEREDOCS[0], metadata, output, REPO, 'redirect').returncode, 0)

    def test_stopped_ssh_requires_approval_before_scheduling_install(self):
        systemctl = self.root / 'systemctl'
        systemctl.write_text('#!/bin/sh\nif [ "$1" = show ]; then echo not-found; fi\nexit 1\n')
        systemctl.chmod(0o700)
        helpers = SOURCE.split('die() {', 1)[1].split('# SSH_SETUP_END', 1)[0]
        helpers = 'die() {' + helpers
        script = ("exec 3<&0 4>&1\n" + helpers +
                  "\nssh_unit=sshd\nmissing=()\nprepare_ssh\nprintf 'setup=%s packages=%s\\n' \"$ssh_setup\" \"${missing[*]}\"\n")
        env = dict(os.environ, PATH=str(self.root) + ':' + os.environ['PATH'])
        denied = subprocess.run(['bash', '-c', script], input='n\n', text=True, capture_output=True, env=env)
        self.assertNotEqual(denied.returncode, 0)
        self.assertIn('SSH setup declined', denied.stderr)
        approved = subprocess.run(['bash', '-c', script], input='y\n', text=True, capture_output=True, env=env)
        self.assertEqual(approved.returncode, 0, approved.stderr)
        self.assertIn('setup=yes packages=openssh-server', approved.stdout)

    def archive(self, member_name, *, symlink=False):
        archive = self.root / 'heimdall-0.1.0.tar.gz'
        with tarfile.open(archive, 'w:gz') as tar:
            item = tarfile.TarInfo(member_name)
            if symlink:
                item.type = tarfile.SYMTYPE
                item.linkname = '/etc/passwd'
                tar.addfile(item)
            else:
                data = b'test'
                item.size = len(data)
                tar.addfile(item, io.BytesIO(data))
            version = tarfile.TarInfo('heimdall-0.1.0/VERSION')
            version.size = len(b'0.1.0\n')
            tar.addfile(version, io.BytesIO(b'0.1.0\n'))
            state_format = tarfile.TarInfo('heimdall-0.1.0/STATE_FORMAT')
            state_format.size = len(b'heimdall-state-v1\n')
            tar.addfile(state_format, io.BytesIO(b'heimdall-state-v1\n'))
        checksum = self.root / (archive.name + '.sha256')
        checksum.write_text(hashlib.sha256(archive.read_bytes()).hexdigest() + '  ' + archive.name + '\n')
        return archive, checksum

    def test_valid_archive_is_verified_and_extracted(self):
        archive, checksum = self.archive('heimdall-0.1.0/scripts/install-release.py')
        result = self.run_validator(HEREDOCS[1], archive, checksum, self.root / 'out', '0.1.0')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((self.root / 'out/heimdall-0.1.0/scripts/install-release.py').is_file())

    def test_rejects_bad_checksum_traversal_and_symlink(self):
        archive, checksum = self.archive('heimdall-0.1.0/scripts/install-release.py')
        checksum.write_text('0' * 64 + '  ' + archive.name + '\n')
        self.assertNotEqual(self.run_validator(HEREDOCS[1], archive, checksum, self.root / 'out1', '0.1.0').returncode, 0)
        archive, checksum = self.archive('heimdall-0.1.0/../../escape')
        self.assertNotEqual(self.run_validator(HEREDOCS[1], archive, checksum, self.root / 'out2', '0.1.0').returncode, 0)
        archive, checksum = self.archive('heimdall-0.1.0/link', symlink=True)
        self.assertNotEqual(self.run_validator(HEREDOCS[1], archive, checksum, self.root / 'out3', '0.1.0').returncode, 0)
        self.assertFalse((self.root / 'escape').exists())


if __name__ == '__main__':
    unittest.main()
