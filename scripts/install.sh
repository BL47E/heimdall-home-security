#!/usr/bin/env bash
# Interactive bootstrap. The release archive supplies the actual installer.
set -euo pipefail
umask 077

REPOSITORY='BL47E/heimdall-ssh-security-monitor'
API="https://api.github.com/repos/$REPOSITORY/releases/latest"

die() { printf 'Heimdall installer: %s\n' "$*" >&2; exit 1; }
confirm() {
  local answer
  printf '%s [y/N] ' "$1" >&4
  IFS= read -r answer <&3 || return 1
  [[ "$answer" = y || "$answer" = Y || "$answer" = yes || "$answer" = YES ]]
}

# SSH_SETUP_BEGIN
prepare_ssh() {
  ssh_setup=no
  if ! systemctl is-active --quiet "$ssh_unit.service"; then
    printf '%s\n' 'The SSH server is not running. Starting it can allow network connections to this machine.' >&4
    confirm 'Install the SSH server if needed and enable and start it?' || die 'SSH setup declined; Heimdall monitoring was not installed.'
    ssh_setup=yes
    if [ "$(systemctl show -p LoadState --value "$ssh_unit.service" 2>/dev/null || true)" != loaded ]; then
      missing+=(openssh-server)
    fi
  fi
}

# SSH_SETUP_END

[ "$(id -u)" -ne 0 ] || die 'Run as the account that will own Heimdall, without sudo.'
[ -r /etc/os-release ] || die 'Cannot identify the Linux distribution.'
# /etc/os-release is the host's system-managed operating-system identification.
. /etc/os-release
case "${ID:-}" in
  fedora) package_manager=dnf ;;
  ubuntu) package_manager=apt-get ;;
  *) die 'Only Fedora and Ubuntu are supported by this installer.' ;;
esac
[ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1 || die 'An active systemd system is required.'
command -v curl >/dev/null 2>&1 || die 'Install curl first, then rerun this command.'
command -v sudo >/dev/null 2>&1 || die 'Install and configure sudo first, then rerun.'
exec 3</dev/tty 4>/dev/tty || die 'An interactive terminal is required.'

printf 'Heimdall installs a local SSH monitor and dashboard on %s.\n' "${PRETTY_NAME:-$ID}" >&4
printf '%s\n' 'It does not change firewall rules, SSH configuration, accounts, or network settings.' >&4
stage=$(mktemp -d "${TMPDIR:-/tmp}/heimdall-bootstrap.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
printf '%s\n' 'Finding the latest published Heimdall release…' >&4
metadata_mode=api
if ! curl --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --connect-timeout 10 --max-time 60 "$API" -o "$stage/release.json"; then
  printf '%s\n' 'GitHub release metadata is unavailable; trying the public latest-release link.' >&4
  metadata_mode=redirect
  curl --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --connect-timeout 10 --max-time 60 -o /dev/null -w '%{url_effective}' "https://github.com/$REPOSITORY/releases/latest" > "$stage/release.json" || die 'Could not find the latest release. Check connectivity and whether a release exists.'
fi
missing=()
command -v python3 >/dev/null 2>&1 || missing+=(python3)
command -v jq >/dev/null 2>&1 || missing+=(jq)
if ! command -v ps >/dev/null 2>&1; then
  if [ "$package_manager" = dnf ]; then missing+=(procps-ng); else missing+=(procps); fi
fi
if ! command -v ss >/dev/null 2>&1; then
  if [ "$package_manager" = dnf ]; then missing+=(iproute); else missing+=(iproute2); fi
fi
if [ "$package_manager" = dnf ]; then ssh_unit=sshd; else ssh_unit=ssh; fi
prepare_ssh
if [ "$package_manager" = dnf ] && [ -r /sys/fs/selinux/enforce ] &&
   [ "$(cat /sys/fs/selinux/enforce 2>/dev/null || true)" = 1 ]; then
  command -v getenforce >/dev/null 2>&1 || missing+=(policycoreutils)
  command -v semanage >/dev/null 2>&1 || missing+=(policycoreutils-python-utils)
fi
if [ "${#missing[@]}" -gt 0 ]; then
  printf 'Missing packages: %s\n' "${missing[*]}" >&4
  confirm "Install these packages with $package_manager?" || die 'Package installation declined; nothing installed by Heimdall.'
  if [ "$package_manager" = dnf ]; then
    sudo dnf install -y "${missing[@]}" <&3
  else
    sudo apt-get update <&3
    sudo apt-get install -y "${missing[@]}" <&3
  fi
fi
command -v python3 >/dev/null 2>&1 && command -v jq >/dev/null 2>&1 || die 'Required tools are still missing.'
python3 - "$stage/release.json" "$stage/assets" "$REPOSITORY" "$metadata_mode" <<'PY'
import json, re, sys
from pathlib import Path
from urllib.parse import urlparse

if sys.argv[4] == 'redirect':
    parsed = urlparse(Path(sys.argv[1]).read_text())
    match = re.fullmatch(r'/' + re.escape(sys.argv[3]) + r'/releases/tag/(v?[0-9]+\.[0-9]+\.[0-9]+)', parsed.path)
    if parsed.scheme != 'https' or parsed.netloc != 'github.com' or parsed.query or parsed.fragment or not match:
        raise SystemExit('Latest release redirect is not the expected GitHub URL')
    tag = match.group(1)
    release = None
else:
    release = json.loads(Path(sys.argv[1]).read_text())
    tag = release.get('tag_name', '')
if (release and (release.get('draft') or release.get('prerelease'))) or not re.fullmatch(r'v?[0-9]+\.[0-9]+\.[0-9]+', tag):
    raise SystemExit('Unsupported or invalid latest release tag')
version = tag[1:] if tag.startswith('v') else tag
archive = f'heimdall-{version}.tar.gz'
expected = [archive, archive + '.sha256']
urls = []
for name in expected:
    found = ([a.get('browser_download_url') for a in release.get('assets', []) if a.get('name') == name]
             if release else [f'https://github.com/{sys.argv[3]}/releases/download/{tag}/{name}'])
    if len(found) != 1 or not isinstance(found[0], str):
        raise SystemExit(f'Release must contain exactly one {name}')
    parsed = urlparse(found[0])
    if parsed.scheme != 'https' or parsed.netloc != 'github.com' or parsed.path != f'/{sys.argv[3]}/releases/download/{tag}/{name}':
        raise SystemExit('Release asset URL is not the expected GitHub URL')
    urls.append(found[0])
Path(sys.argv[2]).write_text('\n'.join([version, *urls]) + '\n')
PY
mapfile -t assets < "$stage/assets"
version=${assets[0]}
archive="heimdall-$version.tar.gz"
curl --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --connect-timeout 10 --max-time 180 --max-filesize 104857600 "${assets[1]}" -o "$stage/$archive" || die 'Release archive download failed.'
curl --proto '=https' --proto-redir '=https' --fail --location --silent --show-error --connect-timeout 10 --max-time 60 --max-filesize 4096 "${assets[2]}" -o "$stage/$archive.sha256" || die 'Checksum download failed.'
python3 - "$stage/$archive" "$stage/$archive.sha256" "$stage/extracted" "$version" <<'PY'
import hashlib, re, sys, tarfile
from pathlib import Path

archive, checksum, dest = map(Path, sys.argv[1:4])
version = sys.argv[4]
parts = checksum.read_text().split()
if len(parts) != 2 or not re.fullmatch(r'[0-9a-fA-F]{64}', parts[0]) or parts[1].lstrip('*') != archive.name:
    raise SystemExit('Invalid checksum file')
if hashlib.sha256(archive.read_bytes()).hexdigest() != parts[0].lower():
    raise SystemExit('Release checksum mismatch')
dest.mkdir(mode=0o700)
prefix = f'heimdall-{version}'
with tarfile.open(archive, 'r:gz') as tar:
    members = tar.getmembers()
    names = set()
    total = 0
    for member in members:
        path = Path(member.name)
        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != prefix:
            raise SystemExit('Unsafe archive path')
        canonical = tuple(path.parts)
        if canonical in names or not (member.isfile() or member.isdir()) or member.mode & 0o7000:
            raise SystemExit('Unsafe or duplicate archive member')
        names.add(canonical)
        total += member.size
        if total > 104857600:
            raise SystemExit('Archive is too large')
    tar.extractall(dest, members=members)
if not (dest / prefix / 'scripts' / 'install-release.py').is_file():
    raise SystemExit('Release installer missing from archive')
if not (dest / prefix / 'VERSION').is_file() or (dest / prefix / 'VERSION').read_text().strip() != version:
    raise SystemExit('Release version does not match archive contents')
if not (dest / prefix / 'STATE_FORMAT').is_file():
    raise SystemExit('Release state-format declaration is missing')
PY
printf 'Verified release %s. A checksum detects corruption but does not independently authenticate the publisher.\n' "$version" >&4
python3 "$stage/extracted/heimdall-$version/scripts/install-release.py" "$stage/extracted/heimdall-$version" "$version" "$ssh_unit" "$ssh_setup" <&3 >&4
