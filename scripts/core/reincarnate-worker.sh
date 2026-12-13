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
SECRET_GUARD="$SCRIPT_DIR/secret-guard.py"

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
COMMIT_MSG="$(jq -r '.commit_msg // ""' "$JOB_FILE")"
AUTO_GIT_PUSH="$(jq -r '.auto_git_push // false' "$JOB_FILE")"
DRAIN_SECS="$(jq -r '.drain_secs // 0' "$JOB_FILE")"
STARTED_AT="$(jq -r '.started_at // 0' "$JOB_FILE")"

log "Starting job: action=$ACTION release=$RELEASE_ID notify=${NOTIFY_TYPE}:${NOTIFY_TARGET} auto_git_push=$AUTO_GIT_PUSH old_pid=$OLD_PID trigger_agy_pid=$TRIGGER_AGY_PID"

read_kovi_conf() {
  python3 - "$PROJECT_DIR/kovi.conf.toml" <<'PY'
import os, re, sys
path = sys.argv[1]
section = ""
vals = {"config.main_admin": "", "server.host": "127.0.0.1", "server.port": "3011", "server.access_token": ""}
if os.path.isfile(path):
    with open(path, "r", encoding="utf-8") as f:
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

read_channel_flags() {
  python3 - "$PROJECT_DIR/madoka.toml" <<'PY'
import os, pathlib, re, sys

def strip_comment(line: str) -> str:
    in_sq = in_dq = False
    out = []
    for ch in line:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            break
        out.append(ch)
    return "".join(out).strip()

def unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val

need_qq, need_tg, tg_owner = 1, 0, ""
candidates = []
if os.environ.get("MADOKA_CONFIG"):
    candidates.append(pathlib.Path(os.environ["MADOKA_CONFIG"]).expanduser())
candidates.append(pathlib.Path(sys.argv[1]))
candidates.append(pathlib.Path.home() / ".madoka" / "madoka.toml")
for cand in candidates:
    if not cand.is_file():
        continue
    section = ""
    backend = "qq_onebot"
    tg_enabled = False
    for raw in cand.read_text(encoding="utf-8").splitlines():
        line = strip_comment(raw)
        if not line:
            continue
        m_sec = re.match(r'^\[([^\]]+)\]$', line)
        if m_sec:
            section = m_sec.group(1).strip()
            continue
        if "=" not in line:
            continue
        k, v = [x.strip() for x in line.split("=", 1)]
        if section == "" and k == "channel_backend":
            backend = unquote(v).strip().lower()
        elif section == "telegram":
            if k == "enabled":
                tg_enabled = v.strip().lower() == "true"
            elif k == "owner_ids" and not tg_owner:
                nums = re.findall(r'-?\d+', v)
                if nums:
                    tg_owner = nums[0]
    need_qq = 1 if backend in ("", "qq", "qq_onebot", "both") else 0
    need_tg = 1 if (backend in ("telegram", "tg", "both") or tg_enabled) else 0
    break
print(need_qq)
print(need_tg)
print(tg_owner)
PY
}

CONF_LINES="$(read_kovi_conf)"
MAIN_ADMIN="$(echo "$CONF_LINES" | sed -n '1p')"
OB_HOST="$(echo "$CONF_LINES" | sed -n '2p')"
WS_PORT="$(echo "$CONF_LINES" | sed -n '3p')"
OB_TOKEN="$(echo "$CONF_LINES" | sed -n '4p')"
HTTP_PORT="${ONEBOT_HTTP_PORT:-$((WS_PORT - 1))}"
OB_HTTP_URL="${ONEBOT_HTTP_URL:-http://${OB_HOST}:${HTTP_PORT}}"

CH_LINES="$(read_channel_flags)"
NEED_QQ="$(echo "$CH_LINES" | sed -n '1p')"
NEED_TG="$(echo "$CH_LINES" | sed -n '2p')"
TG_DEFAULT_OWNER="$(echo "$CH_LINES" | sed -n '3p')"

if [ "$NOTIFY_TYPE" = "telegram" ]; then
  if [ -z "$NOTIFY_TARGET" ] || [ "$NOTIFY_TARGET" = "auto" ]; then
    NOTIFY_TARGET="$TG_DEFAULT_OWNER"
  fi
elif [ -z "$NOTIFY_TARGET" ]; then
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

send_telegram() {
  local msg="$1"
  local i
  for i in 1 2 3; do
    if python3 - "$PROJECT_DIR/madoka.toml" "$NOTIFY_TARGET" "$msg" <<'PY'
import json, os, pathlib, re, sys, urllib.request

def strip_comment(line: str) -> str:
    in_sq = in_dq = False
    out = []
    for ch in line:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif ch == "#" and not in_sq and not in_dq:
            break
        out.append(ch)
    return "".join(out).strip()

def unquote(val: str) -> str:
    val = val.strip()
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return val[1:-1]
    return val

cfg_path, target, msg = sys.argv[1], sys.argv[2].strip(), sys.argv[3]
token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
api_base = os.environ.get("TELEGRAM_API_BASE", "").strip() or "https://api.telegram.org"
proxy = os.environ.get("HTTPS_PROXY", "").strip() or os.environ.get("https_proxy", "").strip()

candidates = []
if os.environ.get("MADOKA_CONFIG"):
    candidates.append(pathlib.Path(os.environ["MADOKA_CONFIG"]).expanduser())
candidates.append(pathlib.Path(cfg_path))
candidates.append(pathlib.Path.home() / ".madoka" / "madoka.toml")
for cand in candidates:
    if not cand.is_file():
        continue
    section = ""
    for raw in cand.read_text(encoding="utf-8").splitlines():
        line = strip_comment(raw)
        if not line:
            continue
        m_sec = re.match(r'^\[([^\]]+)\]$', line)
        if m_sec:
            section = m_sec.group(1).strip()
            continue
        if "=" not in line:
            continue
        k, v = [x.strip() for x in line.split("=", 1)]
        if section == "" and k == "proxy_url" and not proxy:
            proxy = unquote(v)
        elif section == "telegram":
            if k == "bot_token" and not token:
                token = unquote(v)
            elif k == "api_base":
                val = unquote(v)
                if val:
                    api_base = val
            elif k == "owner_ids" and not target:
                nums = re.findall(r'-?\d+', v)
                if nums:
                    target = nums[0]
    break

if not token or not target:
    sys.exit(1)

url = f"{api_base.rstrip('/')}/bot{token}/sendMessage"
payload = json.dumps({"chat_id": int(target), "text": msg}).encode("utf-8")
req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy else []
opener = urllib.request.build_opener(*handlers)
with opener.open(req, timeout=15) as resp:
    body = json.loads(resp.read().decode("utf-8", errors="ignore"))
    if not body.get("ok"):
        sys.exit(1)
PY
    then
      log "Telegram notification sent (chat_id=$NOTIFY_TARGET)"
      return 0
    fi
    sleep 2
  done
  log "WARNING: Failed to send Telegram notification after 3 attempts"
  return 1
}

send_notify() {
  local msg="$1"
  if [ "$NOTIFY_TYPE" = "telegram" ]; then
    send_telegram "$msg"
  else
    send_qq "$msg"
  fi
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
        last_reply_count="$cur_reply_count"
        quiet_streak=0
      else
        quiet_streak=$((quiet_streak + 1))
      fi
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

  # Phase 1: wait up to 15s for a new PID to start and enabled channels to connect
  local i qq_ok=0 tg_ok=0
  [ "$NEED_QQ" -eq 0 ] && qq_ok=1
  [ "$NEED_TG" -eq 0 ] && tg_ok=1

  for i in $(seq 1 15); do
    local pid
    pid="$(get_service_pid)"
    if [ -n "$pid" ] && [ "$pid" != "$prev_pid" ] && kill -0 "$pid" 2>/dev/null; then
      NEW_PID="$pid"
      if [ "$qq_ok" -eq 0 ] && [ -n "$WS_PORT" ]; then
        if lsof -nP -a -p "$pid" -iTCP:"$WS_PORT" -sTCP:ESTABLISHED >/dev/null 2>&1; then
          qq_ok=1
          log "New PID $NEW_PID established OneBot WS connection on port $WS_PORT (${i}s)"
        fi
      fi
      if [ "$tg_ok" -eq 0 ] && [ -f "$STDERR_LOG" ]; then
        local recent_logs
        recent_logs="$(tail -c +"$((log_offset + 1))" "$STDERR_LOG" 2>/dev/null || true)"
        if echo "$recent_logs" | grep -q '\[telegram\] connected as @'; then
          tg_ok=1
          log "New PID $NEW_PID established Telegram Bot API connection (${i}s)"
        fi
      fi
      if [ "$qq_ok" -eq 1 ] && [ "$tg_ok" -eq 1 ]; then
        break
      fi
    fi
    sleep 1
  done

  if [ -z "$NEW_PID" ]; then
    HEALTH_ERROR="新进程未成功拉起"
    return 1
  fi
  if [ "$qq_ok" -ne 1 ]; then
    HEALTH_ERROR="新进程 (PID $NEW_PID) 15秒内未建立 OneBot WS 连接 (port $WS_PORT)"
    return 1
  fi
  if [ "$tg_ok" -ne 1 ]; then
    HEALTH_ERROR="新进程 (PID $NEW_PID) 15秒内未建立 Telegram Bot 连接"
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
    if [ "$NEED_QQ" -eq 1 ] && [ -n "$WS_PORT" ]; then
      if ! lsof -nP -a -p "$NEW_PID" -iTCP:"$WS_PORT" -sTCP:ESTABLISHED >/dev/null 2>&1; then
        HEALTH_ERROR="新进程 (PID $NEW_PID) 的 OneBot WS 连接在稳定期断开"
        return 1
      fi
    fi
  done

  if [ -f "$STDERR_LOG" ]; then
    local new_logs
    new_logs="$(tail -c +"$((log_offset + 1))" "$STDERR_LOG" 2>/dev/null || true)"
    if echo "$new_logs" | grep -qE 'panicked at|Failed to load madoka config|Failed to load kovi|\[telegram\] fatal error'; then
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

GIT_REPORT=""

run_git_push_safe() {
  local remote_url gh_user
  remote_url="$(git -C "$PROJECT_DIR" remote get-url origin 2>/dev/null || true)"
  gh_user="${MADOKA_GIT_GH_USER:-}"
  if [ -z "$gh_user" ]; then
    if [[ "$remote_url" =~ ^https://github\.com/([^/]+)/ ]]; then
      gh_user="${BASH_REMATCH[1]}"
    fi
  fi

  if [ -n "$gh_user" ] && command -v gh >/dev/null 2>&1 && gh auth token -u "$gh_user" >/dev/null 2>&1; then
    log "Pushing to origin via isolated gh credential for account '$gh_user'"
    git -C "$PROJECT_DIR" \
      -c credential.helper= \
      -c "credential.helper=!f() { [ \"\$1\" = get ] && printf 'username=x-access-token\npassword=%s\n' \"\$(gh auth token -u '$gh_user')\"; }; f" \
      push
  else
    log "Pushing to origin via default git credentials"
    git -C "$PROJECT_DIR" push
  fi
}

auto_git_commit_and_push() {
  GIT_REPORT=""
  if [ "$ACTION" != "upgrade" ] || [ "$AUTO_GIT_PUSH" != "true" ]; then
    return 0
  fi
  if ! git -C "$PROJECT_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    log "Skipping git auto-commit: $PROJECT_DIR is not a git repo"
    return 0
  fi

  local committed_sha=""
  if [ -n "$(git -C "$PROJECT_DIR" status --porcelain 2>/dev/null || true)" ]; then
    if [ -z "${COMMIT_MSG// /}" ]; then
      log "WARNING: Uncommitted changes exist but commit_msg is empty; skipping auto-commit"
      GIT_REPORT="跳过自动提交（未提供 commit message）"
      return 0
    fi

    git -C "$PROJECT_DIR" add -A

    if [ -f "$SECRET_GUARD" ]; then
      if ! python3 "$SECRET_GUARD" --repo "$PROJECT_DIR" --mode staged; then
        log "ERROR: secret-guard blocked staged commit! Unstaging changes."
        git -C "$PROJECT_DIR" reset -q
        GIT_REPORT="防泄漏门禁拦住了本次自动提交（已自动取消暂存，请排查 reincarnate-worker.log）"
        return 0
      fi
    fi

    if git -C "$PROJECT_DIR" commit -m "$COMMIT_MSG"; then
      committed_sha="$(git -C "$PROJECT_DIR" rev-parse --short HEAD 2>/dev/null || true)"
      log "Auto-committed changes as $committed_sha: $COMMIT_MSG"
    else
      log "ERROR: git commit failed"
      GIT_REPORT="自动 git commit 失败（服务本身已正常上线，请查看 reincarnate-worker.log）"
      return 0
    fi
  fi

  local ahead_count
  ahead_count="$(git -C "$PROJECT_DIR" rev-list --count '@{u}..HEAD' 2>/dev/null || echo 0)"
  if [ "${ahead_count:-0}" -gt 0 ]; then
    if run_git_push_safe; then
      local head_sha
      head_sha="${committed_sha:-$(git -C "$PROJECT_DIR" rev-parse --short HEAD 2>/dev/null || true)}"
      log "Auto-push succeeded (HEAD=$head_sha)"
      if [ -n "$committed_sha" ]; then
        GIT_REPORT="已自动提交并推送到远端（${head_sha}：${COMMIT_MSG}）"
      else
        GIT_REPORT="已自动推送本地待推提交到远端（${head_sha}）"
      fi
    else
      log "ERROR: git push failed"
      if [ -n "$committed_sha" ]; then
        GIT_REPORT="已本地提交（${committed_sha}），但自动推送远端失败，请稍后手动检查网络或凭据"
      else
        GIT_REPORT="自动推送远端失败，请查看 reincarnate-worker.log"
      fi
    fi
  elif [ -n "$committed_sha" ]; then
    GIT_REPORT="已本地提交（${committed_sha}，当前分支未配置远端上游）"
  fi
}

# --- Main Execution ---
if [ ! -x "$STAGED_BIN" ]; then
  log "ERROR: Staged binary not executable: $STAGED_BIN"
  send_notify "没找到要切过去的新版本文件，我先维持原样没动"
  exit 1
fi

# Step 1: Drain in-flight turns so pre-restart reply reaches QQ/Telegram cleanly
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

  auto_git_commit_and_push

  if [ "$ACTION" = "rollback" ]; then
    send_notify "退回上一条时间线啦，这边没事的"
  else
    SUCCESS_MSG="我回来了
这一次，会是我期许的轮回吗"
    if [ -n "$GIT_REPORT" ]; then
      SUCCESS_MSG="${SUCCESS_MSG}

${GIT_REPORT}"
    fi
    send_notify "$SUCCESS_MSG"
  fi

  if [ -n "$RESUME_PROMPT" ]; then
    WAKE_ID="reincarnate-${RELEASE_ID:-$(date +%s)}"
    FULL_WAKE_PROMPT="[轮回后自动唤醒通知]
刚刚已完成安全轮回并切换到新版本 ${RELEASE_ID}（原因：${REASON}，耗时 ${ELAPSED}s${GIT_REPORT:+；Git：${GIT_REPORT}}）。
请直接继续推进轮回前交代的后续事项：
${RESUME_PROMPT}"

    if [ "$NOTIFY_TYPE" = "telegram" ]; then
      WAKEUPS_DIR="$STATE_DIR/wakeups/telegram"
      mkdir -p "$WAKEUPS_DIR"
      TARGET_ID="${NOTIFY_TARGET:-$TG_DEFAULT_OWNER}"
      WAKE_TMP="$WAKEUPS_DIR/${WAKE_ID}.json.tmp"
      WAKE_DST="$WAKEUPS_DIR/${WAKE_ID}.json"
      if [ "${TARGET_ID:-0}" -lt 0 ] 2>/dev/null; then
        TG_CHAT_KEY="tg:owner:group:${TARGET_ID}"
      else
        TG_CHAT_KEY="tg:owner:private:${TARGET_ID}"
      fi
      jq -n \
        --arg id "$WAKE_ID" \
        --arg chat_key "$TG_CHAT_KEY" \
        --argjson chat_id "$TARGET_ID" \
        --arg source "reincarnate" \
        --arg title "轮回后自唤醒（${RELEASE_ID}）" \
        --arg prompt "$FULL_WAKE_PROMPT" \
        '{id: $id, chat_key: $chat_key, chat_id: $chat_id, source: $source, title: $title, prompt: $prompt}' > "$WAKE_TMP"
      mv -f "$WAKE_TMP" "$WAKE_DST"
      log "Dropped post-reincarnation Telegram self-wakeup event: $WAKE_DST"
    else
      WAKEUPS_DIR="$STATE_DIR/wakeups"
      mkdir -p "$WAKEUPS_DIR"
      TARGET_ID="${NOTIFY_TARGET:-$MAIN_ADMIN}"
      WAKE_TMP="$WAKEUPS_DIR/${WAKE_ID}.json.tmp"
      WAKE_DST="$WAKEUPS_DIR/${WAKE_ID}.json"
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
      log "Dropped post-reincarnation QQ self-wakeup event: $WAKE_DST"
    fi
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
  MSG="刚才切进新一轮时出了点意外（${ORIG_ERROR}），不过我已经退回上一版了，没事的（也没有触发 git 提交）
具体记在 ${STATE_DIR}/reincarnate-worker.log"
else
  MSG="刚才切进新一轮没成功（${ORIG_ERROR}），退回上一版也没能起来……可能得麻烦你帮我看一眼 ${STATE_DIR}/reincarnate-worker.log 了"
fi

if [ -n "$ERR_TAIL" ]; then
  MSG="${MSG}

最近报错：
${ERR_TAIL}"
fi

send_notify "$MSG"
exit 1
