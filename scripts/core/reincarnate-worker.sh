#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="${MADOKA_PROJECT_DIR:-$(cd "$SCRIPT_DIR/../.." && pwd)}"
USER_HOME="${HOME:-$(eval echo ~"$(id -un)")}"
STATE_DIR="${MADOKA_STATE_DIR:-$USER_HOME/.local/state/madoka}"
JOB_FILE="${1:-$STATE_DIR/reincarnate-job.json}"
RELEASES_DIR="$STATE_DIR/releases"
BACKUPS_DIR="$STATE_DIR/backups"
BIN_DIR="$PROJECT_DIR/bin"
LIVE_BIN="$BIN_DIR/madoka"
LOCK_DIR="$STATE_DIR/reincarnate.lock"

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
STDERR_LOG="$STATE_DIR/stderr.log"
UID_NUM="$(id -u)"

export PATH="$USER_HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

log() {
  printf '[%s] [reincarnate-worker] %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*"
}

cleanup() {
  rm -rf "$LOCK_DIR"
}

# Acquire atomic lock
if ! mkdir "$LOCK_DIR" 2>/dev/null; then
  existing_pid="$(cat "$LOCK_DIR/pid" 2>/dev/null || true)"
  if [ -n "$existing_pid" ] && kill -0 "$existing_pid" 2>/dev/null; then
    log "Another worker is already running (PID $existing_pid), exiting."
    exit 1
  fi
  rm -rf "$LOCK_DIR"
  mkdir "$LOCK_DIR"
fi
echo "$$" > "$LOCK_DIR/pid"
trap cleanup EXIT

if [ ! -f "$JOB_FILE" ]; then
  log "ERROR: Job file not found: $JOB_FILE"
  exit 1
fi

ACTION="$(jq -r '.action // "upgrade"' "$JOB_FILE")"
RELEASE_ID="$(jq -r '.release_id // ""' "$JOB_FILE")"
STAGED_BIN="$(jq -r '.staged_bin // ""' "$JOB_FILE")"
BACKUP_BIN="$(jq -r '.backup_bin // ""' "$JOB_FILE")"
OLD_PID="$(jq -r '.old_pid // ""' "$JOB_FILE")"
TRIGGER_AGY_PID="$(jq -r '.trigger_agy_pid // ""' "$JOB_FILE")"
REASON="$(jq -r '.reason // "常规更新"' "$JOB_FILE")"
NOTIFY_TYPE="$(jq -r '.notify_type // "private"' "$JOB_FILE")"
NOTIFY_TARGET="$(jq -r '.notify_target // ""' "$JOB_FILE")"
RESUME_PROMPT="$(jq -r '.resume_prompt // ""' "$JOB_FILE")"
DRAIN_SECS="$(jq -r '.drain_secs // 0' "$JOB_FILE")"
STARTED_AT="$(jq -r '.started_at // 0' "$JOB_FILE")"

log "Starting job: action=$ACTION release=$RELEASE_ID old_pid=$OLD_PID trigger_agy_pid=$TRIGGER_AGY_PID"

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

CONF_LINES="$(read_kovi_conf)"
MAIN_ADMIN="$(echo "$CONF_LINES" | sed -n '1p')"
OB_HOST="$(echo "$CONF_LINES" | sed -n '2p')"
WS_PORT="$(echo "$CONF_LINES" | sed -n '3p')"
OB_TOKEN="$(echo "$CONF_LINES" | sed -n '4p')"
HTTP_PORT="${ONEBOT_HTTP_PORT:-$((WS_PORT - 1))}"
OB_HTTP_URL="${ONEBOT_HTTP_URL:-http://${OB_HOST}:${HTTP_PORT}}"
if [ -z "$NOTIFY_TARGET" ]; then
  NOTIFY_TARGET="$MAIN_ADMIN"
fi

send_qq() {
  local msg="$1"
  local endpoint payload
  if [ "$NOTIFY_TYPE" = "group" ]; then
    endpoint="${OB_HTTP_URL}/send_group_msg"
    payload="$(jq -n --argjson gid "$NOTIFY_TARGET" --arg msg "$msg" '{group_id: $gid, message: $msg}')"
  else
    endpoint="${OB_HTTP_URL}/send_private_msg"
    payload="$(jq -n --argjson uid "$NOTIFY_TARGET" --arg msg "$msg" '{user_id: $uid, message: $msg}')"
  fi

  local i
  for i in 1 2 3; do
    if curl -sS --noproxy '*' -m 10 \
      -H "Content-Type: application/json" \
      -H "Authorization: Bearer ${OB_TOKEN}" \
      -d "$payload" \
      "$endpoint" >/dev/null 2>&1; then
      log "QQ notification sent ($NOTIFY_TYPE -> $NOTIFY_TARGET)"
      return 0
    fi
    sleep 2
  done
  log "WARNING: Failed to send QQ notification after 3 attempts"
  return 1
}

get_service_pid() {
  launchctl list "$SERVICE_LABEL" 2>/dev/null | awk -F'= ' '/"PID"/{gsub(/;/,"",$2); print $2}' || true
}

atomic_swap_live_bin() {
  local target_bin="$1"
  mkdir -p "$BIN_DIR"
  local tmp_link="${LIVE_BIN}.next.$$"
  ln -s "$target_bin" "$tmp_link"
  mv -f "$tmp_link" "$LIVE_BIN"
  log "Swapped $LIVE_BIN -> $target_bin"
}

plist_uses_live_bin() {
  local cur_prog
  cur_prog="$(/usr/libexec/PlistBuddy -c 'Print :ProgramArguments:0' "$SERVICE_PLIST" 2>/dev/null || true)"
  [ "$cur_prog" = "$LIVE_BIN" ]
}

PLIST_MIGRATED=0
PLIST_BACKUP="$BACKUPS_DIR/${SERVICE_LABEL}.plist.pre-migrate"

ensure_plist_points_to_live_bin() {
  if plist_uses_live_bin; then
    return 0
  fi
  mkdir -p "$BACKUPS_DIR"
  cp -p "$SERVICE_PLIST" "$PLIST_BACKUP"
  /usr/libexec/PlistBuddy -c "Set :ProgramArguments:0 $LIVE_BIN" "$SERVICE_PLIST"
  PLIST_MIGRATED=1
  log "Migrated $SERVICE_PLIST ProgramArguments:0 -> $LIVE_BIN (backup at $PLIST_BACKUP)"
}

restore_plist_if_migrated() {
  if [ "$PLIST_MIGRATED" -eq 1 ] && [ -f "$PLIST_BACKUP" ]; then
    cp -p "$PLIST_BACKUP" "$SERVICE_PLIST"
    log "Restored original plist from $PLIST_BACKUP"
  fi
}

drain_active_children() {
  # Wait for the triggering agy turn and ALL other in-flight child replies to finish cleanly,
  # INCLUDING multi-bubble [[split]] typing pauses after agy exits!
  # When DRAIN_SECS == 0 (default), never interrupt running replies; wait indefinitely until idle.
  local waited=0
  local quiet_streak=0
  local last_reply_count=""
  if [ -f "$STDERR_LOG" ]; then
    last_reply_count="$(grep -c '\[reply\]' "$STDERR_LOG" 2>/dev/null || echo 0)"
  fi
  sleep 1
  while [ "$DRAIN_SECS" -eq 0 ] || [ "$waited" -lt "$DRAIN_SECS" ]; do
    local active_trigger=0
    local active_children=""
    if [ -n "$TRIGGER_AGY_PID" ] && kill -0 "$TRIGGER_AGY_PID" 2>/dev/null; then
      active_trigger=1
    fi
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
      active_children="$(pgrep -P "$OLD_PID" 2>/dev/null | tr '\n' ' ' || true)"
    fi

    local cur_reply_count="$last_reply_count"
    if [ -f "$STDERR_LOG" ]; then
      cur_reply_count="$(grep -c '\[reply\]' "$STDERR_LOG" 2>/dev/null || echo 0)"
    fi

    if [ "$active_trigger" -eq 0 ] && [ -z "${active_children// /}" ]; then
      if [ "$cur_reply_count" != "$last_reply_count" ]; then
        # A [[split]] bubble was just sent; reset quiet window so remaining bubbles finish cleanly.
        last_reply_count="$cur_reply_count"
        quiet_streak=0
      else
        quiet_streak=$((quiet_streak + 1))
      fi
      # Require 6 consecutive quiet seconds (no running agy + no new [reply] bubbles emitted)
      # so multi-bubble replies (1.5-2.5s typing pause per bubble) always finish before restart.
      if [ "$quiet_streak" -ge 6 ]; then
        log "All active child processes and reply bubbles drained cleanly after ${waited}s."
        return 0
      fi
    else
      last_reply_count="$cur_reply_count"
      quiet_streak=0
      if [ "$waited" -gt 0 ] && [ $((waited % 30)) -eq 0 ]; then
        log "Waiting for active replies to finish (${waited}s elapsed, trigger_alive=${active_trigger}, child_pids=${active_children:-none})..."
      fi
    fi

    sleep 1
    waited=$((waited + 1))
  done

  log "Explicit drain timeout (${DRAIN_SECS}s) reached; stopping lingering child processes..."
  if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
    local cpids
    cpids="$(pgrep -P "$OLD_PID" 2>/dev/null || true)"
    if [ -n "$cpids" ]; then
      kill -TERM $cpids 2>/dev/null || true
      sleep 3
      for c in $cpids; do
        if kill -0 "$c" 2>/dev/null; then
          kill -KILL "$c" 2>/dev/null || true
        fi
      done
    fi
  fi
}

restart_service() {
  local need_reload="$1"
  if [ "$need_reload" -eq 1 ]; then
    log "Reloading $SERVICE_LABEL via bootout + bootstrap..."
    launchctl bootout "gui/${UID_NUM}/${SERVICE_LABEL}" >/dev/null 2>&1 || true
    local b=0
    while [ "$b" -lt 8 ] && launchctl list "$SERVICE_LABEL" >/dev/null 2>&1; do
      sleep 1
      b=$((b + 1))
    done
    local ok=0
    local attempt
    for attempt in 1 2 3; do
      if launchctl bootstrap "gui/${UID_NUM}" "$SERVICE_PLIST"; then
        ok=1
        break
      fi
      log "bootstrap attempt $attempt failed, retrying..."
      sleep 1
    done
    if [ "$ok" -ne 1 ]; then
      log "ERROR: launchctl bootstrap failed after 3 attempts!"
      return 1
    fi
    launchctl kickstart -k "gui/${UID_NUM}/${SERVICE_LABEL}" >/dev/null 2>&1 || true
  else
    log "Restarting $SERVICE_LABEL via launchctl kickstart -k..."
    launchctl kickstart -k "gui/${UID_NUM}/${SERVICE_LABEL}"
  fi

  # Ensure old PID is actually gone and no orphaned children remain
  if [ -n "$OLD_PID" ]; then
    local w=0
    while [ "$w" -lt 8 ] && kill -0 "$OLD_PID" 2>/dev/null; do
      sleep 1
      w=$((w + 1))
    done
    if kill -0 "$OLD_PID" 2>/dev/null; then
      log "Old PID $OLD_PID still alive, sending SIGKILL"
      kill -KILL "$OLD_PID" 2>/dev/null || true
    fi
  fi
  return 0
}

HEALTH_ERROR=""
NEW_PID=""

health_check() {
  local log_offset="$1"
  local prev_pid="$2"
  HEALTH_ERROR=""
  NEW_PID=""

  # Phase 1: wait up to 15s for a new PID to start and connect to OneBot WS port
  local i connected=0
  for i in $(seq 1 15); do
    local pid
    pid="$(get_service_pid)"
    if [ -n "$pid" ] && [ "$pid" != "$prev_pid" ] && kill -0 "$pid" 2>/dev/null; then
      NEW_PID="$pid"
      if lsof -nP -a -p "$pid" -iTCP:"$WS_PORT" -sTCP:ESTABLISHED >/dev/null 2>&1; then
        connected=1
        log "New PID $NEW_PID established OneBot WS connection on port $WS_PORT (${i}s)"
        break
      fi
    fi
    sleep 1
  done

  if [ -z "$NEW_PID" ]; then
    HEALTH_ERROR="新进程未成功拉起"
    return 1
  fi
  if [ "$connected" -ne 1 ]; then
    HEALTH_ERROR="新进程 (PID $NEW_PID) 15秒内未建立 OneBot WS 连接 (port $WS_PORT)"
    return 1
  fi

  # Phase 2: stability window (6s) - ensure no crash-loop or fatal panic in new logs
  local s
  for s in $(seq 1 6); do
    sleep 1
    local cur_pid
    cur_pid="$(get_service_pid)"
    if [ "$cur_pid" != "$NEW_PID" ] || ! kill -0 "$NEW_PID" 2>/dev/null; then
      HEALTH_ERROR="新进程启动后异常退出或重启循环 (原 PID $NEW_PID -> 当前 ${cur_pid:-none})"
      return 1
    fi
    if ! lsof -nP -a -p "$NEW_PID" -iTCP:"$WS_PORT" -sTCP:ESTABLISHED >/dev/null 2>&1; then
      HEALTH_ERROR="新进程 (PID $NEW_PID) 的 OneBot WS 连接在稳定期断开"
      return 1
    fi
  done

  if [ -f "$STDERR_LOG" ]; then
    local new_logs
    new_logs="$(tail -c +"$((log_offset + 1))" "$STDERR_LOG" 2>/dev/null || true)"
    if echo "$new_logs" | grep -qE 'panicked at|Failed to load madoka config|Failed to load kovi'; then
      HEALTH_ERROR="启动日志检测到致命报错"
      return 1
    fi
  fi

  return 0
}

prune_old_releases() {
  local keep_good=""
  if [ -L "$RELEASES_DIR/last_good" ]; then
    keep_good="$(basename "$(readlink "$RELEASES_DIR/last_good")")"
  fi
  local count=0
  local name
  for name in $(ls -1t "$RELEASES_DIR" 2>/dev/null | grep -v '^last_good$' || true); do
    count=$((count + 1))
    if [ "$count" -gt 6 ] && [ "$name" != "$keep_good" ]; then
      rm -rf "$RELEASES_DIR/$name"
      log "Pruned old release: $name"
    fi
  done
}

# --- Main Execution ---
if [ ! -x "$STAGED_BIN" ]; then
  log "ERROR: Staged binary not executable: $STAGED_BIN"
  send_qq "没找到要切过去的新版本文件，我先维持原样没动"
  exit 1
fi

# Step 1: Drain in-flight turns so pre-restart reply reaches QQ cleanly
drain_active_children

# Step 2: Capture stderr log byte offset before swap
LOG_OFFSET=0
if [ -f "$STDERR_LOG" ]; then
  LOG_OFFSET="$(stat -f%z "$STDERR_LOG" 2>/dev/null || echo 0)"
fi

# Step 3: Atomic binary swap + plist migration if needed
atomic_swap_live_bin "$STAGED_BIN"
ensure_plist_points_to_live_bin

# Step 4: Restart service & run health check
RESTART_OK=0
if restart_service "$PLIST_MIGRATED" && health_check "$LOG_OFFSET" "$OLD_PID"; then
  RESTART_OK=1
fi

NOW_TS="$(date +%s)"
ELAPSED=$((NOW_TS - STARTED_AT))

if [ "$RESTART_OK" -eq 1 ]; then
  if [ -d "$RELEASES_DIR/$RELEASE_ID" ]; then
    ln -sfn "$RELEASES_DIR/$RELEASE_ID" "$RELEASES_DIR/last_good"
  fi
  prune_old_releases
  log "SUCCESS: Reincarnation complete ($OLD_PID -> $NEW_PID, release=$RELEASE_ID, elapsed=${ELAPSED}s)"
  if [ "$ACTION" = "rollback" ]; then
    send_qq "退回上一条时间线啦，这边没事的"
  else
    send_qq "我回来了
这一次，会是我期许的轮回吗"
  fi
  if [ -n "$RESUME_PROMPT" ]; then
    WAKEUPS_DIR="$STATE_DIR/wakeups"
    mkdir -p "$WAKEUPS_DIR"
    WAKE_ID="reincarnate-${RELEASE_ID:-$(date +%s)}"
    TARGET_ID="${NOTIFY_TARGET:-$MAIN_ADMIN}"
    WAKE_TMP="$WAKEUPS_DIR/${WAKE_ID}.json.tmp"
    WAKE_DST="$WAKEUPS_DIR/${WAKE_ID}.json"
    FULL_WAKE_PROMPT="[轮回后自动唤醒通知]
刚刚已完成安全轮回并切换到新版本 ${RELEASE_ID}（原因：${REASON}，耗时 ${ELAPSED}s）。
请直接继续推进轮回前交代的后续事项：
${RESUME_PROMPT}"
    if [ "$NOTIFY_TYPE" = "group" ] && [ -n "$TARGET_ID" ]; then
      jq -n \
        --arg id "$WAKE_ID" \
        --arg chat_key "owner:group:${TARGET_ID}" \
        --argjson group_id "$TARGET_ID" \
        --arg source "reincarnate" \
        --arg title "轮回后自唤醒（${RELEASE_ID}）" \
        --arg prompt "$FULL_WAKE_PROMPT" \
        '{id: $id, chat_key: $chat_key, group_id: $group_id, source: $source, title: $title, prompt: $prompt}' > "$WAKE_TMP"
    else
      jq -n \
        --arg id "$WAKE_ID" \
        --arg chat_key "owner:private:${TARGET_ID}" \
        --argjson target_qq "$TARGET_ID" \
        --arg source "reincarnate" \
        --arg title "轮回后自唤醒（${RELEASE_ID}）" \
        --arg prompt "$FULL_WAKE_PROMPT" \
        '{id: $id, chat_key: $chat_key, target_qq: $target_qq, source: $source, title: $title, prompt: $prompt}' > "$WAKE_TMP"
    fi
    mv -f "$WAKE_TMP" "$WAKE_DST"
    log "Dropped post-reincarnation self-wakeup event: $WAKE_DST"
  fi
  exit 0
fi

# --- Automatic Rollback Path ---
ORIG_ERROR="$HEALTH_ERROR"
log "FAILURE: $ORIG_ERROR. Initiating automatic rollback to $BACKUP_BIN"
ERR_TAIL=""
if [ -f "$STDERR_LOG" ]; then
  ERR_TAIL="$(tail -c +"$((LOG_OFFSET + 1))" "$STDERR_LOG" 2>/dev/null | tail -n 6 | tr '\r' ' ' || true)"
fi

ROLLBACK_OK=0
if [ -n "$BACKUP_BIN" ] && [ -x "$BACKUP_BIN" ]; then
  atomic_swap_live_bin "$BACKUP_BIN"
  restore_plist_if_migrated
  FAILED_PID="$(get_service_pid)"
  RB_OFFSET=0
  if [ -f "$STDERR_LOG" ]; then
    RB_OFFSET="$(stat -f%z "$STDERR_LOG" 2>/dev/null || echo 0)"
  fi
  if restart_service "$PLIST_MIGRATED" && health_check "$RB_OFFSET" "$FAILED_PID"; then
    ROLLBACK_OK=1
    log "ROLLBACK SUCCESS: restored $BACKUP_BIN (PID $NEW_PID)"
  else
    log "CRITICAL: Rollback health check failed: $HEALTH_ERROR"
  fi
fi

if [ "$ROLLBACK_OK" -eq 1 ]; then
  MSG="刚才切进新一轮时出了点意外（${ORIG_ERROR}），不过我已经退回上一版了，没事的
具体记在 ${STATE_DIR}/reincarnate-worker.log"
else
  MSG="刚才切进新一轮没成功（${ORIG_ERROR}），退回上一版也没能起来……可能得麻烦你帮我看一眼 ${STATE_DIR}/reincarnate-worker.log 了"
fi

if [ -n "$ERR_TAIL" ]; then
  MSG="${MSG}

最近报错：
${ERR_TAIL}"
fi

send_qq "$MSG"
exit 1
