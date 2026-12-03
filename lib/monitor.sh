# Sourced only by the monitor lifecycle branch of bin/heimdall.
monitor_command() {
  [ "$#" = 1 ] || err 'Usage: monitor run|start|stop'
  action=$1
  "$ROOT/bin/heimdall" init >/dev/null
  if [ "$action" = start ] || [ "$action" = stop ]; then
    if [ "$action" = start ] && [ "$(jq -r '.mode' "$STATE")" = fixture ]; then err 'Fixture state cannot become live; use a separate live data directory'; fi
    if [ "$action" = stop ] && [ "$(jq -r '.mode' "$STATE")" = fixture ]; then
      "$ROOT/bin/heimdall" status
      return
    fi
    pid=$(jq -r '.monitor.pid // empty' "$STATE")
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null &&
      ps -p "$pid" -o command= | grep -F "$ROOT/bin/heimdall monitor run" >/dev/null; then
      "$ROOT/bin/heimdall" _monitor_pause "$action" >/dev/null
      "$ROOT/bin/heimdall" status
      return
    fi
    if [ "$action" = stop ]; then
      printf '%s\n' 'HEIMDALL_SERVICE_CONTROL: Monitor service is not running; no monitoring is active' >&2
      exit 77
    fi
    manager_info=$(python3 "$ROOT/lib/service.py" "$ROOT" "$DATA" inspect)
    manager=$(printf '%s\n' "$manager_info" | jq -r '.manager')
    if [ "$manager" = unavailable ]; then
      printf 'HEIMDALL_SERVICE_CONTROL: %s\n' "$(printf '%s\n' "$manager_info" | jq -r '.error')" >&2
      exit 77
    fi
    if [ "$manager" = systemd ]; then
      python3 "$ROOT/lib/service.py" "$ROOT" "$DATA" "$action" >/dev/null
      "$ROOT/bin/heimdall" status
      return
    fi
  fi
  case "$action" in
    start)
      if [ "$(jq -r '.mode' "$STATE")" = fixture ]; then err 'Fixture state cannot become live; use a separate live data directory'; fi
      old_pid=$(jq -r '.monitor.pid // "none"' "$STATE")
      nohup "$ROOT/bin/heimdall" monitor run >>"$DATA/monitor.log" 2>&1 </dev/null &
      # Wait until the NEW reader reports itself: the killed monitor's stale
      # state can still read "running available", so match on a changed pid.
      attempts=0
      while :; do
        sleep 0.1
        report=$(jq -r --arg old "$old_pid" '
          .monitor as $m |
          if (($m.pid // "none") | tostring) == ($old | tostring) then "starting"
          elif $m.state == "error" then "error"
          elif $m.coverage == "available" then "ready"
          else "starting" end' "$STATE" 2>/dev/null || echo starting)
        [ "$report" != starting ] && break
        attempts=$((attempts + 1))
        [ "$attempts" -lt 80 ] || break
      done
      "$ROOT/bin/heimdall" status
      ;;
    stop)
      pid=$(jq -r '.monitor.pid // empty' "$STATE")
      if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        ps -p "$pid" -o command= | grep -F "$ROOT/bin/heimdall monitor run" >/dev/null || err 'Refusing to signal an unrecognized process'
        kill -TERM "$pid"
        attempts=0
        while kill -0 "$pid" 2>/dev/null; do
          attempts=$((attempts + 1))
          [ "$attempts" -lt 30 ] || err 'Monitor did not stop promptly'
          sleep 0.1
        done
      fi
      "$ROOT/bin/heimdall" status
      ;;
    run)
      python3 "$ROOT/lib/service.py" "$ROOT" "$DATA" check-run >/dev/null
      monitor_run
      ;;
    *) err 'Usage: monitor run|start|stop' ;;
  esac
}
monitor_run() {
  [ "$(jq -r '.mode' "$STATE")" != fixture ] || err 'Use a separate live data directory'
  MONITOR_LOCK=$DATA/.monitor-lock
  # The OS advisory singleton lock is held before reaching this point. Only this
  # monitor can own the scratch directory; clean known leftovers from a crash.
  if [ -L "$MONITOR_LOCK" ]; then err 'Monitor scratch directory must not be a symbolic link'; fi
  mkdir -p "$MONITOR_LOCK"
  rm -f "$MONITOR_LOCK/journal" "$MONITOR_LOCK/probe" "$MONITOR_LOCK/pid"
  printf '%s\n' "$$" >"$MONITOR_LOCK/pid"
  journal_pid=''
  claimed=false
  fifo=$MONITOR_LOCK/journal
  monitor_finish() {
    trap - EXIT HUP INT TERM
    if [ -n "$journal_pid" ]; then
      kill "$journal_pid" 2>/dev/null || :
      wait "$journal_pid" 2>/dev/null || :
    fi
    if [ "$claimed" = true ]; then
      final_state=$(jq -r '.monitor.state' "$STATE")
      if [ "$final_state" = error ]; then
        "$ROOT/bin/heimdall" _monitor_state '{"pid":null,"coverage":"unavailable"}' >/dev/null || :
      else
        "$ROOT/bin/heimdall" _monitor_state '{"state":"stopped","pid":null,"coverage":"unavailable"}' >/dev/null || :
      fi
    fi
    rm -f "$fifo" "$MONITOR_LOCK/pid"
    rmdir "$MONITOR_LOCK" 2>/dev/null || :
  }
  trap monitor_finish EXIT
  trap 'exit 0' HUP INT TERM
  if ! ssh_unit=$(python3 "$ROOT/lib/ssh_unit.py" --probe 2>"$DATA/journal-error.log"); then
    "$ROOT/bin/heimdall" _monitor_state "{\"state\":\"error\",\"pid\":$$,\"coverage\":\"unavailable\",\"last_error\":\"Invalid HEIMDALL_SSH_UNIT; expected ssh or sshd\"}" >/dev/null
    claimed=true
    exit 1
  fi
  # Claim live state under the same transaction lock used by fixture ingestion.
  "$ROOT/bin/heimdall" _monitor_state "{\"state\":\"running\",\"pid\":$$,\"source\":\"journalctl -u $ssh_unit\",\"coverage\":\"unavailable\",\"last_error\":null,\"coverage_since\":$(date +%s)}" >/dev/null
  claimed=true
  if ! command -v journalctl >/dev/null 2>&1 ||
    ! journalctl -u "$ssh_unit" --no-pager -n 1 -o json >"$MONITOR_LOCK/probe" 2>"$DATA/journal-error.log" ||
    ! jq -es 'length == 1 and (.[0].__CURSOR | type == "string" and length > 0)' "$MONITOR_LOCK/probe" >/dev/null 2>&1; then
    "$ROOT/bin/heimdall" _monitor_state '{"state":"error","last_error":"SSH journal unavailable or empty; check journal access and SSH service","coverage":"unavailable"}' >/dev/null
    rm -f "$MONITOR_LOCK/probe"
    exit 1
  fi
  cursor=$(jq -r '.cursor // empty' "$STATE")
  if [ -z "$cursor" ]; then
    # Anchor the initial position before following. If the first record fails,
    # a restart must replay it rather than begin again at the new current time.
    cursor=$(jq -r '.__CURSOR' "$MONITOR_LOCK/probe")
    "$ROOT/bin/heimdall" _monitor_anchor "$cursor" >/dev/null
  fi
  rm -f "$MONITOR_LOCK/probe"
  if [ -n "$cursor" ]; then
    if ! journalctl -u "$ssh_unit" --no-pager -o json --cursor="$cursor" -n 1 >"$MONITOR_LOCK/probe" 2>"$DATA/journal-error.log" || ! jq -e --arg cursor "$cursor" '.__CURSOR == $cursor' "$MONITOR_LOCK/probe" >/dev/null 2>&1; then
      "$ROOT/bin/heimdall" _monitor_state '{"state":"error","last_error":"Saved journal cursor could not be verified; coverage gap requires owner inspection","coverage":"unavailable"}' >/dev/null
      rm -f "$MONITOR_LOCK/probe"
      exit 1
    fi
    rm -f "$MONITOR_LOCK/probe"
  fi
  mkfifo "$fifo"
  journalctl -u "$ssh_unit" --no-pager -o json --follow --after-cursor="$cursor" 9>&- >"$fifo" 2>"$DATA/journal-error.log" &
  journal_pid=$!
  {
    "$ROOT/bin/heimdall" _monitor_state '{"coverage":"available"}' >/dev/null
    while IFS= read -r record; do
      printf '%s\n' "$record" | "$ROOT/bin/heimdall" _journal_ingest - >/dev/null || {
        "$ROOT/bin/heimdall" _monitor_state '{"state":"error","last_error":"Journal event could not be persisted","coverage":"unavailable"}' >/dev/null
        exit 1
      }
    done
  } <"$fifo"
  "$ROOT/bin/heimdall" _monitor_state '{"state":"error","last_error":"Journal reader exited; coverage interrupted. Inspect journal-error.log","coverage":"unavailable"}' >/dev/null
  exit 1
}
