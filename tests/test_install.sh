#!/bin/bash
# Isolated tests for scripts/install-services.sh using PATH-stubbed binaries and
# temporary state/unit directories. Never touches /etc/systemd/system or live state.
set -euo pipefail

REAL_ROOT=$(cd "$(dirname "$0")/.." && pwd -P)
WORK=$(mktemp -d "${TMPDIR:-/tmp}/heimdall-install-test.XXXXXX")
trap 'rm -rf -- "$WORK"' EXIT

REAL_USER=$(/usr/bin/id -un)
REAL_GROUP=$(/usr/bin/id -gn)

fail() {
  printf 'FAIL: %s\n' "$*" >&2
  exit 1
}

assert_eq() {
  local expected=$1 actual=$2 msg=$3
  if [ "$expected" != "$actual" ]; then
    fail "$msg (expected '$expected', got '$actual')"
  fi
}

assert_contains() {
  local haystack=$1 needle=$2 msg=$3
  if [[ "$haystack" != *"$needle"* ]]; then
    fail "$msg (missing '$needle')"
  fi
}

assert_not_contains() {
  local haystack=$1 needle=$2 msg=$3
  if [[ "$haystack" == *"$needle"* ]]; then
    fail "$msg (unexpected '$needle')"
  fi
}

# Build a clean base PATH containing only coreutils/bash/sed/python3 wrappers so
# host /usr/bin/{getenforce,semanage,systemctl,...} never leak into tests.
BASE_BIN="$WORK/base-bin"
mkdir -p "$BASE_BIN"
for cmd in bash python3 sed dirname basename mktemp rm chmod chown install sleep cat stat mkdir cp touch; do
  real_cmd=$(PATH="/usr/bin:/bin" command -v "$cmd" || true)
  [ -n "$real_cmd" ] || fail "Required test tool missing on host: $cmd"
  cat > "$BASE_BIN/$cmd" <<EOF
#!/bin/sh
exec "$real_cmd" "\$@"
EOF
  chmod 0755 "$BASE_BIN/$cmd"
done

# Build fake binary layers.
make_fake_env() {
  local name=$1
  local env_dir="$WORK/envs/$name"
  local repo="$env_dir/repo"
  local home_dir="$env_dir/home"
  local systemd_dir="$env_dir/systemd"
  local fake_bin="$env_dir/fake-bin"
  local id_bin="$env_dir/id-bin"
  local state_dir="$env_dir/mock-state"

  mkdir -p "$repo/deploy" "$repo/bin" "$repo/scripts" "$home_dir" "$systemd_dir" "$fake_bin" "$id_bin" "$state_dir"
  cp "$REAL_ROOT"/deploy/*.in "$repo/deploy/"
  cp "$REAL_ROOT/scripts/install-services.sh" "$repo/scripts/install-services.sh"
  chmod 0755 "$repo/scripts/install-services.sh"

  cat > "$repo/bin/heimdall" <<'EOF'
#!/bin/sh
exit 0
EOF
  chmod 0755 "$repo/bin/heimdall"

  cat > "$repo/scripts/start-dashboard.sh" <<'EOF'
#!/bin/sh
exit 0
EOF
  chmod 0755 "$repo/scripts/start-dashboard.sh"

  # Fake id (root UID 0, owner = REAL_USER/REAL_GROUP)
  cat > "$id_bin/id" <<EOF
#!/bin/sh
case "\${1:-}" in
  -u) printf '0\n' ;;
  -un) printf '%s\n' "$REAL_USER" ;;
  -gn) printf '%s\n' "$REAL_GROUP" ;;
  *) exec /usr/bin/id "\$@" ;;
esac
EOF
  chmod 0755 "$id_bin/id"

  # Fake sudo (logs call, injects id_bin onto PATH, runs command once)
  cat > "$fake_bin/sudo" <<EOF
#!/bin/sh
printf 'sudo %s\n' "\$*" >> "\$MOCK_CALLS"
export SUDO_USER="$REAL_USER"
export PATH="\$MOCK_ID_BIN:\$PATH"
exec "\$@"
EOF
  chmod 0755 "$fake_bin/sudo"

  # Fake systemctl
  cat > "$fake_bin/systemctl" <<'EOF'
#!/bin/bash
set -euo pipefail
printf 'systemctl %s\n' "$*" >> "$MOCK_CALLS"
state="$MOCK_STATE"

if [ -n "${MOCK_SYSTEMCTL_FAIL_PATTERN:-}" ] && [[ "$*" == *"$MOCK_SYSTEMCTL_FAIL_PATTERN"* ]]; then
  printf 'Simulated systemctl failure for: %s\n' "$*" >&2
  exit 1
fi

sub=${1:-}
case "$sub" in
  daemon-reload)
    exit 0
    ;;
  enable)
    now=false
    if [ "${2:-}" = "--now" ]; then
      now=true
      unit=${3:-}
    else
      unit=${2:-}
    fi
    : > "$state/enabled.$unit"
    if [ "$now" = true ]; then
      : > "$state/active.$unit"
      if [ "$unit" = "heimdall-monitor.service" ]; then
        : > "$state/active.heimdall-dashboard.service"
      fi
    fi
    exit 0
    ;;
  start | restart)
    unit=${2:-}
    : > "$state/active.$unit"
    if [ "$unit" = "heimdall-monitor.service" ]; then
      : > "$state/active.heimdall-dashboard.service"
    fi
    exit 0
    ;;
  is-active)
    unit=${2:-}
    if [ -e "$state/activating.$unit" ]; then
      printf 'activating\n'
      exit 3
    fi
    if [ -e "$state/active.$unit" ]; then
      printf 'active\n'
      exit 0
    fi
    printf 'inactive\n'
    exit 3
    ;;
  is-enabled)
    unit=${2:-}
    if [ -e "$state/enabled.$unit" ]; then
      printf 'enabled\n'
      exit 0
    fi
    printf 'disabled\n'
    exit 1
    ;;
  show)
    unit=${@: -1}
    if [ -e "$state/active.$unit" ]; then
      printf 'ActiveState=active\n'
    else
      printf 'ActiveState=inactive\n'
    fi
    if [ -f "$state/mainpid.$unit" ]; then
      printf 'MainPID=%s\n' "$(cat "$state/mainpid.$unit")"
    else
      printf 'MainPID=0\n'
    fi
    exit 0
    ;;
  *)
    printf 'Unexpected fake systemctl args: %s\n' "$*" >&2
    exit 2
    ;;
esac
EOF
  chmod 0755 "$fake_bin/systemctl"

  # Fake systemd-analyze
  cat > "$fake_bin/systemd-analyze" <<'EOF'
#!/bin/bash
set -euo pipefail
printf 'systemd-analyze %s\n' "$*" >> "$MOCK_CALLS"
if [ "${MOCK_ANALYZE_FAIL:-0}" = "1" ]; then
  printf 'Mocked systemd-analyze failure\n' >&2
  exit 1
fi
if [ "${MOCK_ANALYZE_WARN:-0}" = "1" ]; then
  printf 'Mocked systemd-analyze warning with zero exit\n' >&2
  exit 0
fi
if [ "${1:-}" != "verify" ] || [ "$#" -ne 7 ]; then
  printf 'Expected verify with 6 unit files, got %d args\n' "$#" >&2
  exit 1
fi
shift
for f in "$@"; do
  [ -f "$f" ] || { printf 'Missing rendered file: %s\n' "$f" >&2; exit 1; }
done
exit 0
EOF
  chmod 0755 "$fake_bin/systemd-analyze"

  # Fake getenforce (defaults to Enforcing; tests can swap to Disabled or remove)
  cat > "$fake_bin/getenforce" <<'EOF'
#!/bin/sh
printf '%s\n' "${MOCK_GETENFORCE:-Enforcing}"
EOF
  chmod 0755 "$fake_bin/getenforce"

  # Fake chcon
  cat > "$fake_bin/chcon" <<'EOF'
#!/bin/sh
printf 'chcon %s\n' "$*" >> "$MOCK_CALLS"
if [ "${MOCK_CHCON_FAIL:-0}" = "1" ]; then
  printf 'Simulated chcon failure\n' >&2
  exit 1
fi
exit 0
EOF
  chmod 0755 "$fake_bin/chcon"

  # Fake semanage
  cat > "$fake_bin/semanage" <<'EOF'
#!/bin/sh
printf 'semanage %s\n' "$*" >> "$MOCK_CALLS"
if [ "${MOCK_SEMANAGE_EXISTS:-0}" = "1" ]; then
  printf 'ValueError: File context for target already defined\n' >&2
  exit 1
fi
if [ "${MOCK_SEMANAGE_FAIL:-0}" = "1" ]; then
  printf 'Simulated semanage error\n' >&2
  exit 1
fi
exit 0
EOF
  chmod 0755 "$fake_bin/semanage"

  # Fake restorecon
  cat > "$fake_bin/restorecon" <<'EOF'
#!/bin/sh
printf 'restorecon %s\n' "$*" >> "$MOCK_CALLS"
exit 0
EOF
  chmod 0755 "$fake_bin/restorecon"

  # Fake ps
  cat > "$fake_bin/ps" <<'EOF'
#!/bin/bash
set -euo pipefail
printf 'ps %s\n' "$*" >> "$MOCK_CALLS"
pid=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -p) pid=${2:-}; shift 2 ;;
    *) shift ;;
  esac
done
if [ -f "$MOCK_STATE/ps.$pid" ]; then
  cat "$MOCK_STATE/ps.$pid"
  exit 0
fi
exit 1
EOF
  chmod 0755 "$fake_bin/ps"

  # Fake kill (intercepted via PATH by run_kill)
  cat > "$fake_bin/kill" <<'EOF'
#!/bin/bash
set -euo pipefail
sig="-TERM"
if [ "${1:-}" = "-0" ] || [ "${1:-}" = "-TERM" ]; then
  sig=$1
  shift
fi
pid=${1:-}
printf 'kill %s %s\n' "$sig" "$pid" >> "$MOCK_CALLS"
alive_file="$MOCK_STATE/alive.$pid"
case "$sig" in
  -0)
    [ -e "$alive_file" ]
    ;;
  -TERM)
    [ -e "$alive_file" ] || exit 1
    rm -f "$alive_file"
    exit 0
    ;;
  *)
    exit 1
    ;;
esac
EOF
  chmod 0755 "$fake_bin/kill"

  printf '%s\n' "$env_dir"
}

run_in_env() {
  local env_dir=$1
  local use_root_id=$2
  shift 2
  local test_path="$env_dir/fake-bin:$BASE_BIN"
  if [ "$use_root_id" = "root" ]; then
    test_path="$env_dir/id-bin:$test_path"
  else
    # Include real id at the end only for non-root sudo re-exec test
    mkdir -p "$env_dir/real-id-bin"
    if [ ! -e "$env_dir/real-id-bin/id" ]; then
      printf '#!/bin/sh\nexec /usr/bin/id "$@"\n' > "$env_dir/real-id-bin/id"
      chmod 0755 "$env_dir/real-id-bin/id"
    fi
    test_path="$test_path:$env_dir/real-id-bin"
  fi
  env -i \
    PATH="$test_path" \
    HOME="$env_dir/home" \
    HEIMDALL_SYSTEMD_DIR="$env_dir/systemd" \
    MOCK_CALLS="$env_dir/calls.log" \
    MOCK_STATE="$env_dir/mock-state" \
    MOCK_ID_BIN="$env_dir/id-bin" \
    MOCK_GETENFORCE="${MOCK_GETENFORCE:-Enforcing}" \
    MOCK_ANALYZE_FAIL="${MOCK_ANALYZE_FAIL:-0}" \
    MOCK_ANALYZE_WARN="${MOCK_ANALYZE_WARN:-0}" \
    MOCK_CHCON_FAIL="${MOCK_CHCON_FAIL:-0}" \
    MOCK_SEMANAGE_EXISTS="${MOCK_SEMANAGE_EXISTS:-0}" \
    MOCK_SEMANAGE_FAIL="${MOCK_SEMANAGE_FAIL:-0}" \
    MOCK_SYSTEMCTL_FAIL_PATTERN="${MOCK_SYSTEMCTL_FAIL_PATTERN:-}" \
    bash "$env_dir/repo/scripts/install-services.sh" "$@"
}

# 1. Verify mode fails (exit 1) with gaps on empty deployment and never calls sudo.
E1=$(make_fake_env verify_gaps)
set +e
out=$(run_in_env "$E1" nonroot --verify 2>&1)
rc=$?
set -e
assert_eq "1" "$rc" "--verify on empty deployment should exit 1"
assert_contains "$out" "Missing installed unit file" "--verify should list missing units"
assert_contains "$out" "Unit is not active" "--verify should list inactive services"
assert_contains "$out" "Unit is not enabled" "--verify should list disabled units"
if [ -e "$E1/calls.log" ] && grep -q '^sudo ' "$E1/calls.log"; then
  fail "--verify must never invoke sudo"
fi

# 2. Non-root install mode re-execs under sudo exactly once and performs full Enforcing install.
E2=$(make_fake_env install_enforcing)
out=$(run_in_env "$E2" nonroot 2>&1)
calls=$(cat "$E2/calls.log")
sudo_count=$(grep -c '^sudo ' "$E2/calls.log")
assert_eq "1" "$sudo_count" "Install mode should re-exec via sudo exactly once"
assert_contains "$calls" "sudo bash $E2/repo/scripts/install-services.sh" "sudo re-exec command mismatch"
assert_contains "$out" "./bin/heimdall status" "Install summary should instruct owner to check ./bin/heimdall status"

# Check DATA_DIR was created privately with mode 700.
DATA_DIR_E2="$E2/home/.local/state/heimdall"
[ -d "$DATA_DIR_E2" ] || fail "Expected DATA_DIR to be created"
assert_eq "700" "$(stat -c '%a' "$DATA_DIR_E2")" "DATA_DIR should have mode 700"

# Check all 6 resolved unit files exist, have mode 644, and carry exact tokens.
for u in heimdall-monitor.service heimdall-dashboard.service heimdall-cleanup.service heimdall-cleanup.timer heimdall-discord.service heimdall-discord.timer; do
  unit_file="$E2/systemd/$u"
  [ -f "$unit_file" ] || fail "Missing installed unit: $unit_file"
  assert_eq "644" "$(stat -c '%a' "$unit_file")" "Unit $u should have mode 644"
  if grep -qE '@[A-Z_]+@' "$unit_file"; then
    fail "Unresolved placeholder left in $unit_file"
  fi
done

mon=$(cat "$E2/systemd/heimdall-monitor.service")
assert_contains "$mon" "User=$REAL_USER" "Monitor unit User mismatch"
assert_contains "$mon" "Group=$REAL_GROUP" "Monitor unit Group mismatch"
assert_contains "$mon" "WorkingDirectory=$E2/repo" "Monitor unit WorkingDirectory mismatch"
assert_contains "$mon" "Environment=HEIMDALL_DATA_DIR=$DATA_DIR_E2" "Monitor unit DATA_DIR mismatch"
assert_contains "$mon" "ExecStart=$E2/repo/bin/heimdall monitor run" "Monitor unit ExecStart mismatch"
assert_contains "$mon" "ReadWritePaths=$DATA_DIR_E2" "Monitor unit ReadWritePaths mismatch"

dash=$(cat "$E2/systemd/heimdall-dashboard.service")
assert_contains "$dash" "ExecStart=$E2/repo/scripts/start-dashboard.sh" "Dashboard unit ExecStart mismatch"
assert_contains "$dash" "Environment=HEIMDALL_DATA_DIR=$DATA_DIR_E2" "Dashboard unit DATA_DIR mismatch"

# Check call sequence order for Enforcing install.
python3 - "$E2/calls.log" "$E2/repo" <<'PY'
from pathlib import Path
import re
import sys

lines = Path(sys.argv[1]).read_text().splitlines()
repo = sys.argv[2]
esc_repo = re.sub(r"([.\[\]{}()*+?^$|\\])", r"\\\1", repo)

def idx(prefix):
    for i, line in enumerate(lines):
        if prefix in line:
            return i
    raise AssertionError(f"Missing expected call containing: {prefix!r}\nCalls:\n" + "\n".join(lines))

i_sudo = idx("sudo bash ")
i_analyze = idx("systemd-analyze verify ")
i_chcon = idx(f"chcon -t bin_t {repo}/bin/heimdall {repo}/scripts/start-dashboard.sh")
i_sem1 = idx(f"semanage fcontext -a -t bin_t {esc_repo}/bin/heimdall")
i_sem2 = idx(f"semanage fcontext -a -t bin_t {esc_repo}/scripts/start-dashboard\\.sh")
i_rest = idx(f"restorecon -v {repo}/bin/heimdall {repo}/scripts/start-dashboard.sh")
i_reload = idx("systemctl daemon-reload")
i_en_mon = idx("systemctl enable --now heimdall-monitor.service")
i_en_cln = idx("systemctl enable --now heimdall-cleanup.timer")
i_en_dis = idx("systemctl enable --now heimdall-discord.timer")
i_act_mon = idx("systemctl is-active heimdall-monitor.service")
i_act_dsh = idx("systemctl is-active heimdall-dashboard.service")
i_is_en = idx("systemctl is-enabled heimdall-discord.timer")

assert i_sudo < i_analyze < i_chcon < i_sem1 < i_sem2 < i_rest < i_reload < i_en_mon < i_en_cln < i_en_dis < i_act_mon
assert i_act_mon < i_is_en and i_act_dsh < i_is_en
PY

# 3. Verify mode exits 0 when healthy, and exits 1 when a unit file drifts.
out=$(run_in_env "$E2" nonroot --verify 2>&1)
assert_contains "$out" "healthy" "--verify should report healthy deployment"

printf '# drift\n' >> "$E2/systemd/heimdall-dashboard.service"
set +e
out=$(run_in_env "$E2" nonroot --verify 2>&1)
rc=$?
set -e
assert_eq "1" "$rc" "--verify should exit 1 when unit file content differs"
assert_contains "$out" "differs from resolved template" "--verify should identify drifted unit"

# Restore valid dashboard unit for idempotency check.
cp "$E2/systemd/heimdall-dashboard.service" "$E2/systemd/heimdall-dashboard.service.bak"
sed -i '/^# drift$/d' "$E2/systemd/heimdall-dashboard.service"
rm -f "$E2/systemd/heimdall-dashboard.service.bak"

# Also check --verify detects a single disabled timer when everything else looks healthy.
rm -f "$E2/mock-state/enabled.heimdall-discord.timer"
set +e
out=$(run_in_env "$E2" nonroot --verify 2>&1)
rc=$?
set -e
assert_eq "1" "$rc" "--verify should exit 1 when a timer is disabled"
assert_contains "$out" "Unit is not enabled: heimdall-discord.timer" "--verify should name disabled timer"
: > "$E2/mock-state/enabled.heimdall-discord.timer"

# 4. Idempotent second run: systemd-managed monitor PID stays alive, units not rewritten, no restarts.
printf '{"monitor":{"pid":77777}}\n' > "$DATA_DIR_E2/state.json"
printf '77777\n' > "$E2/mock-state/mainpid.heimdall-monitor.service"
printf '%s/bin/heimdall monitor run\n' "$E2/repo" > "$E2/mock-state/ps.77777"
: > "$E2/mock-state/alive.77777"
: > "$E2/calls.log"
before_mtimes=$(stat -c '%n:%Y' "$E2/systemd"/*)
out=$(MOCK_SEMANAGE_EXISTS=1 run_in_env "$E2" root 2>&1)
after_mtimes=$(stat -c '%n:%Y' "$E2/systemd"/*)
assert_eq "$before_mtimes" "$after_mtimes" "Idempotent second run should not rewrite unchanged units"
assert_contains "$out" "already installed and healthy" "Second run should report already installed and healthy"
calls2=$(cat "$E2/calls.log")
assert_not_contains "$calls2" "systemctl daemon-reload" "Second run should not daemon-reload when unchanged"
assert_not_contains "$calls2" "systemctl restart" "Second run should not restart when unchanged"
assert_not_contains "$calls2" "kill -TERM" "Second run must not SIGTERM systemd-owned monitor PID"
assert_contains "$calls2" "chcon -t bin_t" "Second run should re-ensure SELinux labels"
assert_contains "$calls2" "semanage fcontext" "Second run should re-ensure semanage rules (already defined = OK)"
assert_contains "$calls2" "systemctl enable --now heimdall-monitor.service" "Second run should re-ensure enablement"
[ -e "$E2/mock-state/alive.77777" ] || fail "Systemd monitor PID should remain untouched"

# 5. Differing unit triggers update + daemon-reload + restart of that unit only.
printf '# changed monitor\n' >> "$E2/systemd/heimdall-monitor.service"
: > "$E2/calls.log"
out=$(MOCK_SEMANAGE_EXISTS=1 run_in_env "$E2" root 2>&1)
calls_upd=$(cat "$E2/calls.log")
assert_contains "$out" "Updating heimdall-monitor.service" "Should report updating modified unit"
assert_contains "$out" "Unchanged heimdall-dashboard.service" "Should leave matching units unchanged"
assert_contains "$calls_upd" "systemctl daemon-reload" "Unit change must trigger daemon-reload"
assert_contains "$calls_upd" "systemctl restart heimdall-monitor.service" "Changed active monitor unit must be restarted"
assert_not_contains "$calls_upd" "systemctl restart heimdall-cleanup.timer" "Unchanged timer must not be restarted"

# Also check updating dashboard alone restarts dashboard without restarting monitor.
printf '# changed dashboard\n' >> "$E2/systemd/heimdall-dashboard.service"
: > "$E2/calls.log"
out=$(MOCK_SEMANAGE_EXISTS=1 run_in_env "$E2" root 2>&1)
calls_dash=$(cat "$E2/calls.log")
assert_contains "$calls_dash" "systemctl restart heimdall-dashboard.service" "Changed active dashboard unit must be restarted"
assert_not_contains "$calls_dash" "systemctl restart heimdall-monitor.service" "Unchanged monitor should not be restarted when only dashboard changed"

# 6. SELinux Disabled variant skips chcon/semanage/restorecon completely.
E3=$(make_fake_env selinux_disabled)
out=$(MOCK_GETENFORCE=Disabled run_in_env "$E3" root 2>&1)
calls3=$(cat "$E3/calls.log")
assert_not_contains "$calls3" "chcon" "SELinux Disabled must not run chcon"
assert_not_contains "$calls3" "semanage" "SELinux Disabled must not run semanage"
assert_not_contains "$calls3" "restorecon" "SELinux Disabled must not run restorecon"

# Missing getenforce (non-SELinux system like Ubuntu) skips silently.
E4=$(make_fake_env selinux_absent)
rm -f "$E4/fake-bin/getenforce" "$E4/fake-bin/chcon" "$E4/fake-bin/semanage" "$E4/fake-bin/restorecon"
out=$(run_in_env "$E4" root 2>&1)
assert_not_contains "$out" "SELinux" "Non-SELinux system should skip SELinux silently"

# 7. semanage missing under Enforcing prints warning and continues without restorecon undoing chcon.
E5=$(make_fake_env semanage_missing)
rm -f "$E5/fake-bin/semanage"
out=$(MOCK_GETENFORCE=Enforcing run_in_env "$E5" root 2>&1)
calls5=$(cat "$E5/calls.log")
assert_contains "$out" "WARNING:" "Missing semanage should emit a warning"
assert_contains "$out" "will not survive a relabel" "Warning should explain relabel persistence risk"
assert_contains "$calls5" "chcon -t bin_t" "chcon should still run when semanage is missing"
assert_not_contains "$calls5" "restorecon" "restorecon must not run without semanage rule or it reverts chcon"

# 8. Standalone runner handling: matching ps command line is SIGTERMed cleanly.
E6=$(make_fake_env standalone_match)
mkdir -p "$E6/home/.local/state/heimdall"
printf '{"monitor":{"pid":51515}}\n' > "$E6/home/.local/state/heimdall/state.json"
printf '%s/bin/heimdall monitor run\n' "$E6/repo" > "$E6/mock-state/ps.51515"
: > "$E6/mock-state/alive.51515"
out=$(MOCK_GETENFORCE=Disabled run_in_env "$E6" root 2>&1)
calls6=$(cat "$E6/calls.log")
assert_contains "$calls6" "kill -TERM 51515" "Matching standalone monitor PID must receive SIGTERM"
[ ! -e "$E6/mock-state/alive.51515" ] || fail "Standalone monitor PID should have stopped"
[ -f "$E6/systemd/heimdall-monitor.service" ] || fail "Install should proceed after stopping standalone monitor"

# 9. Standalone PID mismatch refuses with exit 2 and never calls kill -TERM.
E7=$(make_fake_env standalone_mismatch)
mkdir -p "$E7/home/.local/state/heimdall"
printf '{"monitor":{"pid":61616}}\n' > "$E7/home/.local/state/heimdall/state.json"
printf '/usr/bin/sleep 999\n' > "$E7/mock-state/ps.61616"
: > "$E7/mock-state/alive.61616"
set +e
out=$(MOCK_GETENFORCE=Disabled run_in_env "$E7" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "Unrecognized monitor PID must fail with exit 2"
assert_contains "$out" "Check and stop any standalone monitor runner" "Failure must name the standalone-stop step"
assert_contains "$out" "Resolve owner, repository, and state paths" "Failure must list already-completed step"
calls7=$(cat "$E7/calls.log")
assert_not_contains "$calls7" "kill -TERM" "Unrecognized PID must never receive SIGTERM"
[ -e "$E7/mock-state/alive.61616" ] || fail "Unrecognized PID must remain untouched"
[ ! -e "$E7/systemd/heimdall-monitor.service" ] || fail "Units must not be installed after step failure"

# 10. Step failures produce exit 2 with failed step name and completed steps.
E8=$(make_fake_env fail_analyze)
set +e
out=$(MOCK_ANALYZE_FAIL=1 run_in_env "$E8" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "systemd-analyze failure must exit 2"
assert_contains "$out" "Verify rendered unit files with systemd-analyze" "Must name failed verify step"
assert_contains "$out" "Render systemd unit templates" "Must list completed render step"
[ ! -e "$E8/systemd/heimdall-monitor.service" ] || fail "Must not install units after systemd-analyze failure"

# Zero-exit complaint from systemd-analyze verify must also abort with exit 2.
E9=$(make_fake_env fail_analyze_warn)
set +e
out=$(MOCK_ANALYZE_WARN=1 run_in_env "$E9" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "systemd-analyze warning complaint must exit 2"
assert_contains "$out" "Verify rendered unit files with systemd-analyze" "Must name failed verify step on warning"

# Failure during SELinux step lists prior completed steps.
E10=$(make_fake_env fail_selinux)
set +e
out=$(MOCK_CHCON_FAIL=1 MOCK_GETENFORCE=Enforcing run_in_env "$E10" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "chcon failure must exit 2"
assert_contains "$out" "Apply SELinux bin_t labels for service executables" "Must name failed SELinux step"
assert_contains "$out" "Verify rendered unit files with systemd-analyze" "Must list completed verify step"
[ ! -e "$E10/systemd/heimdall-monitor.service" ] || fail "Must not install units after SELinux step failure"

# Failure during systemctl enable --now lists installed step as completed.
E11=$(make_fake_env fail_enable)
set +e
out=$(MOCK_GETENFORCE=Disabled MOCK_SYSTEMCTL_FAIL_PATTERN="enable --now heimdall-cleanup.timer" run_in_env "$E11" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "systemctl enable failure must exit 2"
assert_contains "$out" "Enable and start Heimdall systemd units" "Must name failed enable step"
assert_contains "$out" "Install updated unit files and reload systemd" "Must list completed install step"

# Failure during final verification step (Step h) exits 2 and names completed steps.
E12=$(make_fake_env fail_verify_step)
set +e
out=$(MOCK_GETENFORCE=Disabled MOCK_SYSTEMCTL_FAIL_PATTERN="is-enabled heimdall-discord.timer" run_in_env "$E12" root 2>&1)
rc=$?
set -e
assert_eq "2" "$rc" "Step h verification failure must exit 2"
assert_contains "$out" "Verify active and enabled service state" "Must name failed verify step"
assert_contains "$out" "Enable and start Heimdall systemd units" "Must list completed enable step"

# 13. Metadata repair: matching units with wrong mode (and, under root, wrong
# ownership) are repaired; --verify reports wrong modes as gaps.
E13=$(make_fake_env metadata_repair)
# First a normal install so all six units exist with matching content.
run_in_env "$E13" nonroot >/dev/null 2>&1
[ -f "$E13/systemd/heimdall-monitor.service" ] || fail "Setup install should create units"
chmod 600 "$E13/systemd/heimdall-monitor.service"
chmod 666 "$E13/systemd/heimdall-cleanup.timer"
set +e
out=$(run_in_env "$E13" nonroot --verify 2>&1)
rc=$?
set -e
assert_eq "1" "$rc" "--verify must exit 1 on wrong unit modes"
assert_contains "$out" "Unit file mode is not 644: $E13/systemd/heimdall-monitor.service (600)" "Verify should name the 600-mode unit"
assert_contains "$out" "Unit file mode is not 644: $E13/systemd/heimdall-cleanup.timer (666)" "Verify should name the 666-mode unit"

# Root-simulated repair run: a targeted python3 fake answers only the
# is_real_root probe (real euid stays untouched for every other call), and a
# logging chown fake records the ownership repair without real privileges.
cat > "$E13/id-bin/python3" <<'EOF'
#!/bin/sh
if [ "${1:-}" = "-c" ]; then
  case "${2:-}" in
    *geteuid*) exit 0 ;;
  esac
fi
exec /usr/bin/python3 "$@"
EOF
chmod 0755 "$E13/id-bin/python3"
cat > "$E13/id-bin/chown" <<'EOF'
#!/bin/sh
printf 'chown %s\n' "$*" >> "$MOCK_CALLS"
exit 0
EOF
chmod 0755 "$E13/id-bin/chown"

set +e
out=$(run_in_env "$E13" root 2>&1)
rc=$?
set -e
assert_eq "0" "$rc" "Metadata repair run should succeed"
assert_contains "$out" "Repairing ownership of heimdall-monitor.service" "Should repair non-root ownership"
assert_contains "$out" "Repairing mode of heimdall-monitor.service (was 600)" "Should repair 600 mode"
assert_contains "$out" "Repairing mode of heimdall-cleanup.timer (was 666)" "Should repair 666 mode"
assert_contains "$out" "All six units match resolved templates; daemon-reload not needed." "Metadata repair must not force a reload"
assert_not_contains "$out" "Restarting updated unit" "Metadata repair must not restart units"
assert_eq "644" "$(stat -c '%a' "$E13/systemd/heimdall-monitor.service")" "Monitor unit mode must end as 644"
assert_eq "644" "$(stat -c '%a' "$E13/systemd/heimdall-cleanup.timer")" "Timer unit mode must end as 644"
grep -q "^chown 0:0 $E13/systemd/heimdall-monitor.service$" "$E13/calls.log" || fail "Ownership repair should chown the unit to 0:0"

printf 'PASS: service installer and verifier tests (13 scenarios)\n'
