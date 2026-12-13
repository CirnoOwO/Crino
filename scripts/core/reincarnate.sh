#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${MADOKA_PROJECT_DIR:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
USER_HOME="${HOME:-$(eval echo ~"$(id -un)")}"
STATE_DIR="${MADOKA_STATE_DIR:-$USER_HOME/.local/state/madoka}"
RELEASES_DIR="$STATE_DIR/releases"
BACKUPS_DIR="$STATE_DIR/backups"
BIN_DIR="$PROJECT_DIR/bin"
LIVE_BIN="$BIN_DIR/madoka"
LOCK_DIR="$STATE_DIR/reincarnate.lock"
JOB_FILE="$STATE_DIR/reincarnate-job.json"
WORKER_SCRIPT="$SCRIPT_DIR/reincarnate-worker.sh"

_detect_service_label() {
  if [ -n "${MADOKA_SERVICE_LABEL:-}" ]; then
    printf '%s' "$MADOKA_SERVICE_LABEL"
    return
  fi
  local p
  for p in "$USER_HOME"/Library/LaunchAgents/*.madoka.plist "$USER_HOME"/Library/LaunchAgents/com.madoka.bot.plist; do
    if [ -f "$p" ]; then
      basename "$p" .plist
      return
    fi
  done
  printf '%s' "com.madoka.bot"
}

SERVICE_LABEL="$(_detect_service_label)"
SERVICE_PLIST="${MADOKA_SERVICE_PLIST:-$USER_HOME/Library/LaunchAgents/${SERVICE_LABEL}.plist}"
WORKER_LABEL="${SERVICE_LABEL}.reincarnate"
WORKER_PLIST="$STATE_DIR/${WORKER_LABEL}.plist"
UID_NUM="$(id -u)"

export PATH="$USER_HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

mkdir -p "$STATE_DIR" "$RELEASES_DIR" "$BACKUPS_DIR" "$BIN_DIR"

usage() {
  cat <<'EOF'
Usage: reincarnate.sh <command> [options]

Commands:
  status
      Show running madoka PID, live binary target, OneBot connection, and recent releases.

  build [--skip-tests]
      Snapshot current known-good binary, run cargo test & cargo build --release,
      stage into releases/<id>/madoka, and run --check. Zero impact on live service.
      Prints RELEASE_ID=<id> on success.

  launch [--release <id>] [--reason <text>] [--notify-qq <qq>] [--notify-group <gid>] [--drain-secs <n>]
      Hand off atomic switch + graceful drain + restart + healthcheck + auto-rollback + QQ notify
      to an independent launchd job (<service_label>.reincarnate). Returns immediately.

  rollback [--to <release_id>] [--reason <text>] [--notify-qq <qq>] [--notify-group <gid>]
      Roll back live binary to last_good (or specified release_id) via detached launchd worker.

  stop-children [--grace <secs>]
      Gracefully stop child processes (e.g. hung agy workers) of current madoka without restarting madoka.

  notify --message <text> [--notify-qq <qq>] [--notify-group <gid>]
      Send a plain-text QQ notification via OneBot HTTP API.
EOF
}

get_service_pid() {
  launchctl list "$SERVICE_LABEL" 2>/dev/null | awk -F'= ' '/"PID"/{gsub(/;/,"",$2); print $2}' || true
}

find_ancestor_agy_pid() {
  local p="$$"
  while [ -n "$p" ] && [ "$p" -gt 1 ]; do
    local cmd
    cmd="$(ps -o command= -p "$p" 2>/dev/null || true)"
    if [[ "$cmd" == *"/agy "* ]] || [[ "$cmd" == *"/agy" ]]; then
      echo "$p"
      return 0
    fi
    p="$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ' || true)"
  done
  echo ""
}

read_kovi_conf() {
  python3 - "$PROJECT_DIR/kovi.conf.toml" <<'PY'
import re, sys
section = ""
vals = {"config.main_admin": "", "server.host": "127.0.0.1", "server.port": "3011", "server.access_token": ""}
with open(sys.argv[1], "r", encoding="utf-8") as f:
    for raw in f:
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        m_sec = re.match(r'^\[([^\]]+)\]$', line)
        if m_sec:
            section = m_sec.group(1).strip()
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            key = f"{section}.{k.strip()}"
            val = v.strip().strip('"').strip("'")
            if key in vals:
                vals[key] = val
print(vals["config.main_admin"])
print(vals["server.host"])
print(vals["server.port"])
print(vals["server.access_token"])
PY
}

send_qq_notify() {
  local msg="$1"
  local notify_type="${2:-private}"
  local notify_target="${3:-}"

  local conf_lines
  conf_lines="$(read_kovi_conf)"
  local main_admin host ws_port token
  main_admin="$(echo "$conf_lines" | sed -n '1p')"
  host="$(echo "$conf_lines" | sed -n '2p')"
  ws_port="$(echo "$conf_lines" | sed -n '3p')"
  token="$(echo "$conf_lines" | sed -n '4p')"

  local http_port="${ONEBOT_HTTP_PORT:-$((ws_port - 1))}"
  local base_url="${ONEBOT_HTTP_URL:-http://${host}:${http_port}}"
  if [ -z "$notify_target" ]; then
    notify_target="$main_admin"
  fi

  local endpoint payload
  if [ "$notify_type" = "group" ]; then
    endpoint="${base_url}/send_group_msg"
    payload="$(jq -n --argjson gid "$notify_target" --arg msg "$msg" '{group_id: $gid, message: $msg}')"
  else
    endpoint="${base_url}/send_private_msg"
    payload="$(jq -n --argjson uid "$notify_target" --arg msg "$msg" '{user_id: $uid, message: $msg}')"
  fi

  curl -sS --noproxy '*' -m 10 \
    -H "Content-Type: application/json" \
    -H "Authorization: Bearer ${token}" \
    -d "$payload" \
    "$endpoint" >/dev/null
}

check_lock_not_active() {
  if [ -d "$LOCK_DIR" ]; then
    local lock_pid=""
    if [ -f "$LOCK_DIR/pid" ]; then
      lock_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
    fi
    if [ -n "$lock_pid" ] && kill -0 "$lock_pid" 2>/dev/null; then
      echo "ERROR: Another reincarnation worker is already running (PID $lock_pid)." >&2
      exit 1
    else
      rm -rf "$LOCK_DIR"
    fi
  fi
}

cmd_status() {
  local pid
  pid="$(get_service_pid)"
  echo "service_label=$SERVICE_LABEL"
  echo "service_pid=${pid:-NOT_RUNNING}"
  if [ -L "$LIVE_BIN" ]; then
    echo "live_bin=$LIVE_BIN -> $(readlink "$LIVE_BIN")"
  elif [ -f "$LIVE_BIN" ]; then
    echo "live_bin=$LIVE_BIN (regular file)"
  else
    echo "live_bin=UNSET (still using plist target)"
  fi
  echo "plist_program=$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$SERVICE_PLIST" 2>/dev/null || echo 'UNKNOWN')"
  if [ -L "$RELEASES_DIR/last_good" ]; then
    echo "last_good=$(readlink "$RELEASES_DIR/last_good")"
  else
    echo "last_good=NONE"
  fi
  if [ -n "$pid" ]; then
    local ws_port
    ws_port="$(read_kovi_conf | sed -n '3p')"
    if lsof -nP -a -p "$pid" -iTCP:"$ws_port" -sTCP:ESTABLISHED >/dev/null 2>&1; then
      echo "onebot_ws=CONNECTED (port $ws_port)"
    else
      echo "onebot_ws=DISCONNECTED (port $ws_port)"
    fi
    local children
    children="$(pgrep -P "$pid" 2>/dev/null | tr '\n' ' ' || true)"
    echo "child_pids=${children:-none}"
  fi
  if [ -d "$LOCK_DIR" ]; then
    echo "reincarnate_lock=ACTIVE (pid=$(cat "$LOCK_DIR/pid" 2>/dev/null || echo '?'))"
  else
    echo "reincarnate_lock=IDLE"
  fi
  echo "recent_releases:"
  ls -1t "$RELEASES_DIR" 2>/dev/null | grep -v '^last_good$' | head -n 6 | sed 's/^/  - /' || true
}

cmd_build() {
  local skip_tests=0
  while [ $# -gt 0 ]; do
    case "$1" in
      --skip-tests) skip_tests=1; shift ;;
      *) echo "Unknown build option: $1" >&2; exit 2 ;;
    esac
  done

  check_lock_not_active

  # Ensure current live binary is backed up BEFORE cargo build touches target/release/madoka
  local current_prog
  current_prog="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$SERVICE_PLIST" 2>/dev/null || echo "$PROJECT_DIR/target/release/madoka")"
  if [ ! -L "$RELEASES_DIR/last_good" ] && [ -x "$current_prog" ]; then
    local seed_id="baseline-$(date +%Y%m%d-%H%M%S)"
    local seed_dir="$RELEASES_DIR/$seed_id"
    mkdir -p "$seed_dir"
    cp -p "$current_prog" "$seed_dir/madoka"
    cp -p "$PROJECT_DIR/madoka.toml" "$seed_dir/madoka.toml" 2>/dev/null || true
    cp -p "$PROJECT_DIR/kovi.conf.toml" "$seed_dir/kovi.conf.toml" 2>/dev/null || true
    ln -sfn "$seed_dir" "$RELEASES_DIR/last_good"
    echo "Seeded baseline release: $seed_id"
  fi

  cd "$PROJECT_DIR"
  if [ "$skip_tests" -eq 0 ]; then
    echo "[build] Running cargo test..."
    cargo test
  fi

  echo "[build] Running cargo build --release..."
  cargo build --release

  local release_id="rel-$(date +%Y%m%d-%H%M%S)"
  local release_dir="$RELEASES_DIR/$release_id"
  mkdir -p "$release_dir"
  cp -p "$PROJECT_DIR/target/release/madoka" "$release_dir/madoka"
  chmod +x "$release_dir/madoka"
  cp -p "$PROJECT_DIR/madoka.toml" "$release_dir/madoka.toml" 2>/dev/null || true
  cp -p "$PROJECT_DIR/kovi.conf.toml" "$release_dir/kovi.conf.toml" 2>/dev/null || true

  echo "[build] Running binary self-check (--check)..."
  (cd "$PROJECT_DIR" && "$release_dir/madoka" --check)

  echo "RELEASE_ID=$release_id"
  echo "STAGED_BIN=$release_dir/madoka"
}

write_worker_plist() {
  cat > "$WORKER_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>${WORKER_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>${WORKER_SCRIPT}</string>
    <string>${JOB_FILE}</string>
  </array>
  <key>WorkingDirectory</key>
  <string>${PROJECT_DIR}</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>HOME</key>
    <string>${USER_HOME}</string>
    <key>PATH</key>
    <string>${USER_HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <false/>
  <key>StandardOutPath</key>
  <string>${STATE_DIR}/reincarnate-worker.log</string>
  <key>StandardErrorPath</key>
  <string>${STATE_DIR}/reincarnate-worker.log</string>
</dict>
</plist>
EOF
}

launch_worker_job() {
  local action="$1"
  local release_id="$2"
  local staged_bin="$3"
  local backup_bin="$4"
  local reason="$5"
  local notify_type="$6"
  local notify_target="$7"
  local drain_secs="$8"
  local resume_prompt="${9:-}"

  check_lock_not_active

  local old_pid trigger_agy_pid started_at
  old_pid="$(get_service_pid)"
  trigger_agy_pid="$(find_ancestor_agy_pid)"
  started_at="$(date +%s)"

  if [ -z "$notify_target" ]; then
    notify_target="$(read_kovi_conf | sed -n '1p')"
  fi

  jq -n \
    --arg action "$action" \
    --arg release_id "$release_id" \
    --arg staged_bin "$staged_bin" \
    --arg backup_bin "$backup_bin" \
    --arg old_pid "$old_pid" \
    --arg trigger_agy_pid "$trigger_agy_pid" \
    --arg reason "$reason" \
    --arg notify_type "$notify_type" \
    --arg notify_target "$notify_target" \
    --arg resume_prompt "$resume_prompt" \
    --argjson drain_secs "$drain_secs" \
    --argjson started_at "$started_at" \
    '{
      action: $action,
      release_id: $release_id,
      staged_bin: $staged_bin,
      backup_bin: $backup_bin,
      old_pid: $old_pid,
      trigger_agy_pid: $trigger_agy_pid,
      reason: $reason,
      notify_type: $notify_type,
      notify_target: $notify_target,
      resume_prompt: $resume_prompt,
      drain_secs: $drain_secs,
      started_at: $started_at
    }' > "$JOB_FILE"

  write_worker_plist

  # Clean any finished previous job instance and launch detached worker in gui/$UID
  launchctl bootout "gui/${UID_NUM}/${WORKER_LABEL}" >/dev/null 2>&1 || true
  launchctl bootstrap "gui/${UID_NUM}" "$WORKER_PLIST"

  echo "REINCARNATE_LAUNCHED=true"
  echo "ACTION=$action"
  echo "RELEASE_ID=$release_id"
  echo "OLD_PID=${old_pid:-none}"
  echo "TRIGGER_AGY_PID=${trigger_agy_pid:-none}"
  echo "WORKER_LOG=$STATE_DIR/reincarnate-worker.log"
}

cmd_launch() {
  local release_id=""
  local reason="常规更新"
  local notify_type="private"
  local notify_target=""
  local drain_secs=0
  local resume_prompt=""

  while [ $# -gt 0 ]; do
    case "$1" in
      --release) release_id="$2"; shift 2 ;;
      --reason) reason="$2"; shift 2 ;;
      --notify-qq) notify_type="private"; notify_target="$2"; shift 2 ;;
      --notify-group) notify_type="group"; notify_target="$2"; shift 2 ;;
      --drain-secs) drain_secs="$2"; shift 2 ;;
      --resume) resume_prompt="$2"; shift 2 ;;
      *) echo "Unknown launch option: $1" >&2; exit 2 ;;
    esac
  done

  if [ -z "$release_id" ]; then
    release_id="$(ls -1t "$RELEASES_DIR" 2>/dev/null | grep '^rel-' | head -n 1 || true)"
  fi
  if [ -z "$release_id" ] || [ ! -x "$RELEASES_DIR/$release_id/madoka" ]; then
    echo "ERROR: Valid staged release not found ($release_id). Run 'reincarnate.sh build' first." >&2
    exit 1
  fi

  local staged_bin="$RELEASES_DIR/$release_id/madoka"
  local backup_bin=""
  if [ -L "$RELEASES_DIR/last_good" ] && [ -x "$RELEASES_DIR/last_good/madoka" ]; then
    backup_bin="$(readlink "$RELEASES_DIR/last_good")/madoka"
  elif [ -L "$LIVE_BIN" ] && [ -x "$LIVE_BIN" ]; then
    backup_bin="$(readlink "$LIVE_BIN")"
  else
    backup_bin="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$SERVICE_PLIST" 2>/dev/null || echo "$PROJECT_DIR/target/release/madoka")"
  fi

  launch_worker_job "upgrade" "$release_id" "$staged_bin" "$backup_bin" "$reason" "$notify_type" "$notify_target" "$drain_secs" "$resume_prompt"
}

cmd_rollback() {
  local target_rel=""
  local reason="手动回退"
  local notify_type="private"
  local notify_target=""
  local drain_secs=0

  while [ $# -gt 0 ]; do
    case "$1" in
      --to) target_rel="$2"; shift 2 ;;
      --reason) reason="$2"; shift 2 ;;
      --notify-qq) notify_type="private"; notify_target="$2"; shift 2 ;;
      --notify-group) notify_type="group"; notify_target="$2"; shift 2 ;;
      --drain-secs) drain_secs="$2"; shift 2 ;;
      *) echo "Unknown rollback option: $1" >&2; exit 2 ;;
    esac
  done

  local target_bin=""
  if [ -n "$target_rel" ]; then
    target_bin="$RELEASES_DIR/$target_rel/madoka"
  elif [ -L "$RELEASES_DIR/last_good" ]; then
    target_rel="$(basename "$(readlink "$RELEASES_DIR/last_good")")"
    target_bin="$(readlink "$RELEASES_DIR/last_good")/madoka"
  fi

  if [ -z "$target_bin" ] || [ ! -x "$target_bin" ]; then
    echo "ERROR: Rollback target binary not found ($target_bin)." >&2
    exit 1
  fi

  launch_worker_job "rollback" "$target_rel" "$target_bin" "$target_bin" "$reason" "$notify_type" "$notify_target" "$drain_secs"
}

cmd_stop_children() {
  local grace=5
  while [ $# -gt 0 ]; do
    case "$1" in
      --grace) grace="$2"; shift 2 ;;
      *) echo "Unknown stop-children option: $1" >&2; exit 2 ;;
    esac
  done

  local pid self_agy
  pid="$(get_service_pid)"
  self_agy="$(find_ancestor_agy_pid)"
  if [ -z "$pid" ]; then
    echo "madoka is not running."
    return 0
  fi

  local targets=()
  for cpid in $(pgrep -P "$pid" 2>/dev/null || true); do
    if [ "$cpid" != "$self_agy" ]; then
      targets+=("$cpid")
    fi
  done

  if [ "${#targets[@]}" -eq 0 ]; then
    echo "No other child processes found under madoka (PID $pid)."
    return 0
  fi

  echo "Sending SIGTERM to child PIDs: ${targets[*]}"
  kill -TERM "${targets[@]}" 2>/dev/null || true
  sleep "$grace"
  for cpid in "${targets[@]}"; do
    if kill -0 "$cpid" 2>/dev/null; then
      echo "Force killing lingering child PID $cpid"
      kill -KILL "$cpid" 2>/dev/null || true
    fi
  done
  echo "Done."
}

cmd_notify() {
  local msg=""
  local notify_type="private"
  local notify_target=""
  while [ $# -gt 0 ]; do
    case "$1" in
      --message) msg="$2"; shift 2 ;;
      --notify-qq) notify_type="private"; notify_target="$2"; shift 2 ;;
      --notify-group) notify_type="group"; notify_target="$2"; shift 2 ;;
      *) echo "Unknown notify option: $1" >&2; exit 2 ;;
    esac
  done
  if [ -z "$msg" ]; then
    echo "ERROR: --message is required." >&2
    exit 2
  fi
  send_qq_notify "$msg" "$notify_type" "$notify_target"
  echo "Notification sent."
}

main() {
  local sub="${1:-}"
  shift || true
  case "$sub" in
    status) cmd_status "$@" ;;
    build) cmd_build "$@" ;;
    launch) cmd_launch "$@" ;;
    rollback) cmd_rollback "$@" ;;
    stop-children) cmd_stop_children "$@" ;;
    notify) cmd_notify "$@" ;;
    -h|--help|"") usage ;;
    *) echo "Unknown command: $sub" >&2; usage; exit 2 ;;
  esac
}

main "$@"
