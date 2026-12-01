#!/bin/bash
# Idempotent, fail-safe installer and verifier for Heimdall's six systemd units.
set -euo pipefail
umask 077

readonly UNITS=(
  "heimdall-monitor.service"
  "heimdall-dashboard.service"
  "heimdall-cleanup.service"
  "heimdall-cleanup.timer"
  "heimdall-discord.service"
  "heimdall-discord.timer"
)
readonly ACTIVE_UNITS=(
  "heimdall-monitor.service"
  "heimdall-dashboard.service"
  "heimdall-cleanup.timer"
  "heimdall-discord.timer"
)
readonly ENABLED_UNITS=(
  "heimdall-monitor.service"
  "heimdall-cleanup.timer"
  "heimdall-discord.timer"
)

MODE="install"
CURRENT_STEP=""
COMPLETED_STEPS=()
TMP_DIR=""

usage() {
  cat <<'USAGE'
Usage: bash scripts/install-services.sh [--verify | --help]

Modes:
  (default)   Install or update Heimdall's six systemd units (re-execs via sudo once if not root)
  --verify    Non-privileged check-only mode; exits 0 when healthy, 1 when gaps exist
  --help      Show this help text
USAGE
}

cleanup() {
  if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
    rm -rf -- "$TMP_DIR"
  fi
}
trap cleanup EXIT

parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --verify)
        MODE="verify"
        ;;
      -h | --help)
        usage
        exit 0
        ;;
      *)
        printf 'ERROR: Unknown option: %s\n' "$1" >&2
        usage >&2
        exit 2
        ;;
    esac
    shift
  done
}

begin_step() {
  CURRENT_STEP=$1
  printf '==> %s\n' "$CURRENT_STEP"
}

finish_step() {
  if [ -n "$CURRENT_STEP" ]; then
    COMPLETED_STEPS+=("$CURRENT_STEP")
    CURRENT_STEP=""
  fi
}

abort_step() {
  local reason=$1
  trap - ERR
  printf 'ERROR: Failed during step "%s": %s\n' "${CURRENT_STEP:-initialization}" "$reason" >&2
  if [ "${#COMPLETED_STEPS[@]}" -eq 0 ]; then
    printf 'Completed before failure: none\n' >&2
  else
    printf 'Completed before failure:\n' >&2
    local item
    for item in "${COMPLETED_STEPS[@]}"; do
      printf '  - %s\n' "$item" >&2
    done
  fi
  exit 2
}

on_err() {
  local rc=$1
  abort_step "command exited with status $rc"
}

# Use external kill from PATH when available so tests can stub ps/kill without
# modifying the script; bash's builtin kill bypasses PATH lookups.
run_kill() {
  local kill_bin
  kill_bin=$(type -P kill 2>/dev/null || true)
  if [ -n "$kill_bin" ]; then
    "$kill_bin" "$@"
  else
    kill "$@"
  fi
}

is_real_root() {
  python3 -c 'import os, sys; sys.exit(0 if os.geteuid() == 0 else 1)'
}

resolve_identity() {
  local script_dir raw_data_dir
  script_dir=$(cd "$(dirname "$0")" && pwd -P)
  REPO_DIR=$(cd "$script_dir/.." && pwd -P)

  OWNER=${SUDO_USER:-$(id -un)}
  GROUP=$(id -gn "$OWNER")

  local root_home
  root_home=$(python3 -c '
import pwd
try:
    print(pwd.getpwnam("root").pw_dir)
except KeyError:
    print("/root")
' 2>/dev/null || printf '/root')

  if [ "$OWNER" != "root" ] && { [ -z "${HOME:-}" ] || [ "$HOME" = "$root_home" ]; }; then
    OWNER_HOME=$(python3 -c 'import pwd, sys; print(pwd.getpwnam(sys.argv[1]).pw_dir)' "$OWNER")
  else
    OWNER_HOME=${HOME:-$(python3 -c 'import pwd, sys; print(pwd.getpwnam(sys.argv[1]).pw_dir)' "$OWNER")}
  fi

  raw_data_dir=${HEIMDALL_DATA_DIR:-${XDG_STATE_HOME:-$OWNER_HOME/.local/state}/heimdall}
  DATA_DIR=$(python3 -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$raw_data_dir")
  SYSTEMD_DIR=${HEIMDALL_SYSTEMD_DIR:-/etc/systemd/system}
  TARGET_BIN="$REPO_DIR/bin/heimdall"
  TARGET_DASH="$REPO_DIR/scripts/start-dashboard.sh"

  for val in "$OWNER" "$GROUP" "$REPO_DIR" "$DATA_DIR"; do
    if [ -z "$val" ] || [[ "$val" == *$'\n'* ]]; then
      return 1
    fi
  done
}

ensure_data_dir() {
  if [ -L "$DATA_DIR" ]; then
    abort_step "State directory must not be a symbolic link: $DATA_DIR"
  fi
  if [ -e "$DATA_DIR" ] && [ ! -d "$DATA_DIR" ]; then
    abort_step "State path exists and is not a directory: $DATA_DIR"
  fi
  if [ ! -d "$DATA_DIR" ]; then
    # Create missing parents with owner ownership when running as real root so
    # systemd Private/ReadWritePaths and later CLI runs can traverse them.
    python3 - "$DATA_DIR" "$OWNER" "$GROUP" <<'PY'
import grp
import os
from pathlib import Path
import pwd
import sys

data_dir = Path(sys.argv[1])
owner, group = sys.argv[2], sys.argv[3]
is_root = os.geteuid() == 0
uid = gid = -1
if is_root:
    uid = pwd.getpwnam(owner).pw_uid
    gid = grp.getgrnam(group).gr_gid

missing = []
cursor = data_dir
while not cursor.exists():
    missing.append(cursor)
    if cursor.parent == cursor:
        break
    cursor = cursor.parent

for path in reversed(missing):
    mode = 0o700 if path == data_dir else 0o755
    path.mkdir(mode=mode, exist_ok=True)
    os.chmod(path, mode)
    if is_root:
        os.chown(path, uid, gid)
PY
  fi
}

read_monitor_pid() {
  local state_file="$DATA_DIR/state.json"
  if [ ! -e "$state_file" ]; then
    return 0
  fi
  if [ -L "$state_file" ] || [ ! -f "$state_file" ]; then
    printf 'State file is not a regular file: %s\n' "$state_file" >&2
    return 1
  fi
  python3 - "$state_file" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if not isinstance(data, dict):
    raise ValueError("state.json root must be an object")
monitor = data.get("monitor")
if isinstance(monitor, dict):
    pid = monitor.get("pid")
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        print(pid)
PY
}

pid_owned_by_monitor_service() {
  local pid=$1
  if [ -r "/proc/$pid/cgroup" ]; then
    local line
    while IFS= read -r line; do
      if [[ "$line" == */heimdall-monitor.service ]]; then
        return 0
      fi
    done < "/proc/$pid/cgroup"
  fi
  if command -v systemctl >/dev/null 2>&1; then
    local show_out key val active="" main_pid=""
    show_out=$(systemctl show --no-pager --property=ActiveState,MainPID heimdall-monitor.service 2>/dev/null || true)
    while IFS='=' read -r key val; do
      case "$key" in
        ActiveState) active=$val ;;
        MainPID) main_pid=$val ;;
      esac
    done <<< "$show_out"
    if [ "$active" = "active" ] && [ "$main_pid" = "$pid" ]; then
      return 0
    fi
  fi
  return 1
}

render_templates() {
  local out_dir=$1
  python3 - "$REPO_DIR/deploy" "$out_dir" "$OWNER" "$GROUP" "$REPO_DIR" "$DATA_DIR" "${UNITS[@]}" <<'PY'
from pathlib import Path
import re
import sys

deploy_dir = Path(sys.argv[1])
out_dir = Path(sys.argv[2])
tokens = {
    "@OWNER@": sys.argv[3],
    "@GROUP@": sys.argv[4],
    "@REPO_DIR@": sys.argv[5],
    "@DATA_DIR@": sys.argv[6],
}
units = sys.argv[7:]

for unit in units:
    template = deploy_dir / f"{unit}.in"
    if not template.is_file():
        raise SystemExit(f"Missing unit template: {template}")
    content = template.read_text(encoding="utf-8")
    for key, value in tokens.items():
        content = content.replace(key, value)
    unresolved = re.findall(r"@[A-Z_]+@", content)
    if unresolved:
        raise SystemExit(f"Unresolved template token(s) in {unit}: {', '.join(unresolved)}")
    (out_dir / unit).write_text(content, encoding="utf-8")
PY
}

files_identical() {
  python3 - "$1" "$2" <<'PY'
from pathlib import Path
import sys

sys.exit(0 if Path(sys.argv[1]).read_bytes() == Path(sys.argv[2]).read_bytes() else 1)
PY
}

ensure_unit_metadata() {
  # Matching content is not sufficient: an installed unit must stay root-owned
  # with mode 644. Ownership is repaired only when actually running as root;
  # mode is repaired by the file owner either way.
  local dst=$1 unit=$2 owner group mode
  [ -f "$dst" ] || return 0
  if is_real_root; then
    owner=$(stat -c '%u' "$dst" 2>/dev/null) || return 1
    group=$(stat -c '%g' "$dst" 2>/dev/null) || return 1
    if [ "$owner" != 0 ] || [ "$group" != 0 ]; then
      printf '  Repairing ownership of %s\n' "$unit"
      chown 0:0 "$dst" || return 1
    fi
  fi
  mode=$(stat -c '%a' "$dst" 2>/dev/null) || return 1
  if [ "$mode" != 644 ]; then
    printf '  Repairing mode of %s (was %s)\n' "$unit" "$mode"
    chmod 644 "$dst" || return 1
  fi
  return 0
}

get_unit_state() {
  local verb=$1
  local unit=$2
  local out rc=0
  out=$(systemctl "$verb" "$unit" 2>/dev/null) || rc=$?
  printf '%s\n' "$out"
  return "$rc"
}

is_unit_active() {
  local unit=$1
  local out="" rc=0
  out=$(systemctl is-active "$unit" 2>/dev/null) || rc=$?
  if [ "$rc" -eq 0 ] && { [ -z "$out" ] || [ "$out" = "active" ]; }; then
    return 0
  fi
  return 1
}

is_unit_enabled() {
  local unit=$1
  local out="" rc=0
  out=$(systemctl is-enabled "$unit" 2>/dev/null) || rc=$?
  if [ "$rc" -eq 0 ] && { [ -z "$out" ] || [ "$out" = "enabled" ] || [ "$out" = "enabled-runtime" ]; }; then
    return 0
  fi
  return 1
}

escape_fcontext_path() {
  python3 -c 'import re, sys; print(re.sub(r"([.\[\]{}()*+?^$|\\])", r"\\\1", sys.argv[1]))' "$1"
}

run_verify() {
  if ! resolve_identity; then
    printf 'ERROR: Failed to resolve Heimdall owner, repository, or state paths.\n' >&2
    exit 1
  fi

  TMP_DIR=$(mktemp -d)
  local gaps=()

  if [ ! -f "$TARGET_BIN" ] || [ ! -x "$TARGET_BIN" ]; then
    gaps+=("Missing or non-executable launcher: $TARGET_BIN")
  fi
  if [ ! -f "$TARGET_DASH" ] || [ ! -x "$TARGET_DASH" ]; then
    gaps+=("Missing or non-executable dashboard supervisor launcher: $TARGET_DASH")
  fi
  if [ ! -d "$DATA_DIR" ]; then
    gaps+=("Missing state directory: $DATA_DIR")
  fi

  if ! render_templates "$TMP_DIR" 2>/dev/null; then
    gaps+=("Failed to render unit templates from $REPO_DIR/deploy")
  else
    local unit installed resolved
    for unit in "${UNITS[@]}"; do
      resolved="$TMP_DIR/$unit"
      installed="$SYSTEMD_DIR/$unit"
      if [ ! -e "$installed" ]; then
        gaps+=("Missing installed unit file: $installed")
      elif [ -L "$installed" ] || [ ! -f "$installed" ]; then
        gaps+=("Installed unit is not a regular file: $installed")
      elif [ ! -r "$installed" ]; then
        gaps+=("Installed unit is unreadable: $installed")
      elif ! files_identical "$resolved" "$installed"; then
        gaps+=("Unit file differs from resolved template: $installed")
      else
        local umeta
        umeta=$(stat -c '%a' "$installed" 2>/dev/null) || umeta=unknown
        if [ "$umeta" != 644 ]; then
          gaps+=("Unit file mode is not 644: $installed (${umeta})")
        fi
        if is_real_root; then
          umeta=$(stat -c '%u' "$installed" 2>/dev/null) || umeta=unknown
          if [ "$umeta" != 0 ]; then
            gaps+=("Unit file is not root-owned: $installed (uid ${umeta})")
          fi
        fi
      fi
    done
  fi

  if [ -e "$DATA_DIR/state.json" ]; then
    local pid=""
    if ! pid=$(read_monitor_pid 2>/dev/null); then
      gaps+=("Cannot read monitor PID from $DATA_DIR/state.json")
    elif [ -n "$pid" ] && run_kill -0 "$pid" 2>/dev/null; then
      if ! pid_owned_by_monitor_service "$pid"; then
        gaps+=("Standalone monitor process (PID $pid) is still running outside systemd")
      fi
    fi
  fi

  if ! command -v systemctl >/dev/null 2>&1; then
    gaps+=("systemctl command is unavailable")
  else
    local unit state
    for unit in "${ACTIVE_UNITS[@]}"; do
      if ! state=$(get_unit_state is-active "$unit"); then
        gaps+=("Unit is not active: $unit (${state:-inactive})")
      fi
    done
    for unit in "${ENABLED_UNITS[@]}"; do
      if ! state=$(get_unit_state is-enabled "$unit"); then
        gaps+=("Unit is not enabled: $unit (${state:-disabled})")
      fi
    done
  fi

  # When SELinux is enforcing and a core service is down, surface missing bin_t
  # labels as a likely EXEC failure cause without breaking non-root mock checks.
  if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null || true)" = "Enforcing" ]; then
    if ! is_unit_active heimdall-monitor.service || ! is_unit_active heimdall-dashboard.service; then
      local exe ctx
      for exe in "$TARGET_BIN" "$TARGET_DASH"; do
        if [ -e "$exe" ]; then
          ctx=$(stat -c '%C' "$exe" 2>/dev/null || true)
          if [ -n "$ctx" ] && [ "$ctx" != "?" ] && [[ "$ctx" != *:bin_t:* ]]; then
            gaps+=("SELinux context on $exe is '$ctx' (expected bin_t)")
          fi
        fi
      done
    fi
  fi

  if [ "${#gaps[@]}" -gt 0 ]; then
    printf 'Heimdall service deployment has gaps:\n'
    local gap
    for gap in "${gaps[@]}"; do
      printf '  - %s\n' "$gap"
    done
    exit 1
  fi

  printf 'Heimdall service deployment is healthy (%s, repo %s, state %s).\n' "$OWNER" "$REPO_DIR" "$DATA_DIR"
  exit 0
}

run_install() {
  if [ "$(id -u)" -ne 0 ]; then
    if ! command -v sudo >/dev/null 2>&1; then
      printf 'ERROR: Root privileges are required to install systemd units, and sudo was not found.\n' >&2
      exit 2
    fi
    printf 'Root privileges are required to install systemd units; invoking sudo...\n'
    exec sudo bash "$0" "$@"
  fi

  trap 'on_err $?' ERR

  begin_step "Resolve owner, repository, and state paths"
  resolve_identity || abort_step "Could not resolve owner, group, repository, or state path"
  [ -f "$TARGET_BIN" ] && [ -x "$TARGET_BIN" ] || abort_step "Missing or non-executable launcher: $TARGET_BIN"
  [ -f "$TARGET_DASH" ] && [ -x "$TARGET_DASH" ] || abort_step "Missing or non-executable launcher: $TARGET_DASH"
  [ -d "$REPO_DIR/deploy" ] || abort_step "Missing deploy template directory: $REPO_DIR/deploy"
  command -v systemctl >/dev/null 2>&1 || abort_step "systemctl is required"
  command -v systemd-analyze >/dev/null 2>&1 || abort_step "systemd-analyze is required"
  ensure_data_dir
  printf '  Owner: %s (%s)\n  Repo:  %s\n  State: %s\n' "$OWNER" "$GROUP" "$REPO_DIR" "$DATA_DIR"
  finish_step

  begin_step "Check and stop any standalone monitor runner"
  local stopped_standalone=false
  local monitor_pid=""
  if ! monitor_pid=$(read_monitor_pid); then
    abort_step "Unable to inspect monitor PID in $DATA_DIR/state.json"
  fi
  if [ -n "$monitor_pid" ] && run_kill -0 "$monitor_pid" 2>/dev/null; then
    local ps_cmd=""
    ps_cmd=$(ps -p "$monitor_pid" -o command= 2>/dev/null || true)
    if [ -z "$ps_cmd" ] && ! run_kill -0 "$monitor_pid" 2>/dev/null; then
      printf '  Monitor PID %s exited before signal was needed.\n' "$monitor_pid"
    elif [[ "$ps_cmd" != *"$REPO_DIR/bin/heimdall monitor run"* ]]; then
      abort_step "Refusing to signal PID $monitor_pid: command '${ps_cmd:-unknown}' does not match '$REPO_DIR/bin/heimdall monitor run'"
    elif pid_owned_by_monitor_service "$monitor_pid"; then
      printf '  Monitor PID %s is already managed by heimdall-monitor.service; skipping standalone stop.\n' "$monitor_pid"
    else
      printf '  Stopping active standalone monitor runner (PID %s) with SIGTERM...\n' "$monitor_pid"
      run_kill -TERM "$monitor_pid" || abort_step "Failed to send SIGTERM to standalone monitor PID $monitor_pid"
      local attempts=0
      while run_kill -0 "$monitor_pid" 2>/dev/null; do
        attempts=$((attempts + 1))
        if [ "$attempts" -ge 50 ]; then
          abort_step "Standalone monitor PID $monitor_pid did not exit promptly after SIGTERM"
        fi
        sleep 0.1
      done
      stopped_standalone=true
      printf '  Standalone monitor runner stopped.\n'
    fi
  else
    printf '  No active standalone monitor runner found.\n'
  fi
  finish_step

  begin_step "Render systemd unit templates"
  TMP_DIR=$(mktemp -d) || abort_step "Could not create temporary directory"
  local render_err=""
  if ! render_err=$(render_templates "$TMP_DIR" 2>&1); then
    abort_step "$render_err"
  fi
  local resolved_files=()
  local unit
  for unit in "${UNITS[@]}"; do
    resolved_files+=("$TMP_DIR/$unit")
  done
  printf '  Rendered %d unit templates into temporary directory.\n' "${#UNITS[@]}"
  finish_step

  begin_step "Verify rendered unit files with systemd-analyze"
  local verify_out="" verify_rc=0
  verify_out=$(systemd-analyze verify "${resolved_files[@]}" 2>&1) || verify_rc=$?
  if [ "$verify_rc" -ne 0 ] || [ -n "$verify_out" ]; then
    abort_step "systemd-analyze verify reported errors: ${verify_out:-exit status $verify_rc}"
  fi
  printf '  All %d rendered units passed systemd-analyze verify.\n' "${#UNITS[@]}"
  finish_step

  if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null || true)" = "Enforcing" ]; then
    begin_step "Apply SELinux bin_t labels for service executables"
    command -v chcon >/dev/null 2>&1 || abort_step "SELinux is Enforcing, but chcon was not found"
    chcon -t bin_t "$TARGET_BIN" "$TARGET_DASH" || abort_step "chcon -t bin_t failed"
    if command -v semanage >/dev/null 2>&1; then
      local exe spec semanage_out semanage_rc
      for exe in "$TARGET_BIN" "$TARGET_DASH"; do
        spec=$(escape_fcontext_path "$exe")
        semanage_out=""
        semanage_rc=0
        semanage_out=$(semanage fcontext -a -t bin_t "$spec" 2>&1) || semanage_rc=$?
        if [ "$semanage_rc" -ne 0 ]; then
          if [[ "${semanage_out,,}" == *"already defined"* ]] || [[ "${semanage_out,,}" == *"already exists"* ]]; then
            printf '  SELinux fcontext rule already exists for %s.\n' "$exe"
          else
            abort_step "semanage fcontext failed for $exe: $semanage_out"
          fi
        else
          printf '  Persisted SELinux fcontext rule for %s.\n' "$exe"
        fi
      done
      command -v restorecon >/dev/null 2>&1 || abort_step "restorecon was not found"
      restorecon -v "$TARGET_BIN" "$TARGET_DASH" || abort_step "restorecon failed"
    else
      printf 'WARNING: semanage was not found; chcon labels were applied, but labels will not survive a relabel.\n' >&2
    fi
    finish_step
  fi

  begin_step "Install updated unit files and reload systemd"
  if [ ! -d "$SYSTEMD_DIR" ]; then
    if is_real_root; then
      install -d -o 0 -g 0 -m 0755 "$SYSTEMD_DIR" || abort_step "Cannot create $SYSTEMD_DIR"
    else
      install -d -m 0755 "$SYSTEMD_DIR" || abort_step "Cannot create $SYSTEMD_DIR"
    fi
  fi

  local changed_units=()
  local updated_existing_units=()
  local install_opts=(-m 0644)
  if is_real_root; then
    install_opts=(-o 0 -g 0 -m 0644)
  fi

  for unit in "${UNITS[@]}"; do
    local src="$TMP_DIR/$unit"
    local dst="$SYSTEMD_DIR/$unit"
    if [ ! -e "$dst" ]; then
      printf '  Installing %s (missing)\n' "$unit"
      install "${install_opts[@]}" "$src" "$dst" || abort_step "Failed to install $dst"
      changed_units+=("$unit")
    elif [ -L "$dst" ] || [ ! -f "$dst" ]; then
      abort_step "Refusing to overwrite non-regular file or symlink at $dst"
    elif ! files_identical "$src" "$dst"; then
      printf '  Updating %s (content changed)\n' "$unit"
      install "${install_opts[@]}" "$src" "$dst" || abort_step "Failed to update $dst"
      changed_units+=("$unit")
      updated_existing_units+=("$unit")
    else
      printf '  Unchanged %s\n' "$unit"
      ensure_unit_metadata "$dst" "$unit" || abort_step "Failed to repair metadata of $dst"
    fi
  done

  local already_healthy=false
  if [ "${#changed_units[@]}" -eq 0 ] && [ "$stopped_standalone" = false ]; then
    already_healthy=true
    for unit in "${ACTIVE_UNITS[@]}"; do
      if ! is_unit_active "$unit"; then
        already_healthy=false
        break
      fi
    done
    if [ "$already_healthy" = true ]; then
      for unit in "${ENABLED_UNITS[@]}"; do
        if ! is_unit_enabled "$unit"; then
          already_healthy=false
          break
        fi
      done
    fi
  fi

  if [ "${#changed_units[@]}" -gt 0 ]; then
    systemctl daemon-reload || abort_step "systemctl daemon-reload failed"
    local restarted_monitor=false
    if [ "${#updated_existing_units[@]}" -gt 0 ]; then
      for unit in "${updated_existing_units[@]}"; do
        case "$unit" in
          heimdall-monitor.service | heimdall-dashboard.service | heimdall-cleanup.timer | heimdall-discord.timer)
            if [ "$unit" = "heimdall-dashboard.service" ] && [ "$restarted_monitor" = true ]; then
              continue
            fi
            if is_unit_active "$unit"; then
              printf '  Restarting updated unit %s...\n' "$unit"
              systemctl restart "$unit" || abort_step "Failed to restart updated unit $unit"
              if [ "$unit" = "heimdall-monitor.service" ]; then
                restarted_monitor=true
              fi
            fi
            ;;
        esac
      done
    fi
  else
    printf '  All six units match resolved templates; daemon-reload not needed.\n'
  fi
  finish_step

  begin_step "Enable and start Heimdall systemd units"
  systemctl enable --now heimdall-monitor.service || abort_step "Failed to enable/start heimdall-monitor.service"

  # Wait briefly for Wants=heimdall-dashboard.service; start it explicitly only
  # if monitor was already active while dashboard was stopped.
  local dash_wait=0 dash_state=""
  while [ "$dash_wait" -lt 10 ]; do
    dash_state=$(get_unit_state is-active heimdall-dashboard.service || true)
    if [ "$dash_state" = "active" ] || [ "$dash_state" != "activating" ]; then
      break
    fi
    dash_wait=$((dash_wait + 1))
    sleep 0.2
  done
  if [ "$dash_state" != "active" ]; then
    systemctl start heimdall-dashboard.service || abort_step "Failed to start heimdall-dashboard.service"
  fi

  systemctl enable --now heimdall-cleanup.timer || abort_step "Failed to enable/start heimdall-cleanup.timer"
  systemctl enable --now heimdall-discord.timer || abort_step "Failed to enable/start heimdall-discord.timer"
  finish_step

  begin_step "Verify active and enabled service state"
  local wait_tries=0 dash_verify_state=""
  while [ "$wait_tries" -lt 25 ]; do
    dash_verify_state=$(get_unit_state is-active heimdall-dashboard.service || true)
    if [ "$dash_verify_state" = "active" ] || [ "$dash_verify_state" != "activating" ]; then
      break
    fi
    wait_tries=$((wait_tries + 1))
    sleep 0.2
  done

  local state
  for unit in "${ACTIVE_UNITS[@]}"; do
    if [ "$unit" = "heimdall-dashboard.service" ] && [ "$dash_verify_state" = "active" ]; then
      continue
    fi
    if ! state=$(get_unit_state is-active "$unit"); then
      abort_step "Unit $unit is not active (state: ${state:-unknown})"
    fi
  done
  for unit in "${ENABLED_UNITS[@]}"; do
    if ! state=$(get_unit_state is-enabled "$unit"); then
      abort_step "Unit $unit is not enabled (state: ${state:-unknown})"
    fi
  done

  printf '  Active services and timers:\n'
  for unit in "${ACTIVE_UNITS[@]}"; do
    printf '    - %s: active\n' "$unit"
  done
  printf '  Enabled units:\n'
  for unit in "${ENABLED_UNITS[@]}"; do
    printf '    - %s: enabled\n' "$unit"
  done
  finish_step

  if [ "$already_healthy" = true ]; then
    printf '\nHeimdall systemd deployment is already installed and healthy.\n'
  else
    printf '\nHeimdall systemd deployment installed and verified healthy.\n'
  fi
  printf 'Next, check live monitor status as normal user %s (not root):\n' "$OWNER"
  printf '  cd "%s" && ./bin/heimdall status\n' "$REPO_DIR"
}

main() {
  parse_args "$@"
  if [ "$MODE" = "verify" ]; then
    run_verify
  else
    run_install "$@"
  fi
}

main "$@"
