#!/usr/bin/env python3
"""Manage Madoka's dynamic Telegram whitelist & pending approval queue.

Updates `<state_dir>/telegram_access.json` atomically so the live Madoka
Telegram poller hot-reloads changes immediately without restarting.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys
import tempfile
import urllib.request


def default_state_dir() -> pathlib.Path:
    env_dir = os.environ.get("MADOKA_STATE_DIR", "").strip()
    if env_dir:
        return pathlib.Path(env_dir).expanduser()
    return pathlib.Path.home() / ".local" / "state" / "madoka"


def load_data(path: pathlib.Path) -> dict:
    if not path.is_file():
        return {
            "approved_users": [],
            "approved_chats": [],
            "denied_users": [],
            "denied_chats": [],
            "pending": {},
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    return {
        "approved_users": list(dict.fromkeys(int(x) for x in data.get("approved_users", []))),
        "approved_chats": list(dict.fromkeys(int(x) for x in data.get("approved_chats", []))),
        "denied_users": list(dict.fromkeys(int(x) for x in data.get("denied_users", []))),
        "denied_chats": list(dict.fromkeys(int(x) for x in data.get("denied_chats", []))),
        "pending": dict(data.get("pending", {})),
    }


def save_data(path: pathlib.Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def read_tg_token_and_proxy() -> tuple[str, str, str]:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    api_base = os.environ.get("TELEGRAM_API_BASE", "").strip() or "https://api.telegram.org"
    proxy = os.environ.get("HTTPS_PROXY", "").strip() or os.environ.get("https_proxy", "").strip()

    cfg_candidates = []
    if os.environ.get("MADOKA_CONFIG"):
        cfg_candidates.append(pathlib.Path(os.environ["MADOKA_CONFIG"]).expanduser())
    repo_root = pathlib.Path(__file__).resolve().parents[3]
    cfg_candidates.append(repo_root / "madoka.toml")
    cfg_candidates.append(pathlib.Path.home() / ".madoka" / "madoka.toml")

    for cand in cfg_candidates:
        if not cand.is_file():
            continue
        try:
            section = ""
            for raw in cand.read_text(encoding="utf-8").splitlines():
                in_sq = in_dq = False
                cleaned = []
                for ch in raw:
                    if ch == "'" and not in_dq:
                        in_sq = not in_sq
                    elif ch == '"' and not in_sq:
                        in_dq = not in_dq
                    elif ch == "#" and not in_sq and not in_dq:
                        break
                    cleaned.append(ch)
                line = "".join(cleaned).strip()
                if not line:
                    continue
                m_sec = re.match(r"^\[([^\]]+)\]$", line)
                if m_sec:
                    section = m_sec.group(1).strip()
                    continue
                if "=" not in line:
                    continue
                k, v = [x.strip() for x in line.split("=", 1)]
                val = v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in ('"', "'") else v
                if section == "" and k == "proxy_url" and not proxy:
                    proxy = val.strip()
                elif section == "telegram":
                    if k == "bot_token" and not token:
                        token = val.strip()
                    elif k == "api_base" and val.strip():
                        api_base = val.strip()
            break
        except Exception:
            continue
    return token, api_base.rstrip("/"), proxy


def notify_telegram_chat(chat_id: int, text: str) -> bool:
    token, api_base, proxy = read_tg_token_and_proxy()
    if not token:
        return False
    url = f"{api_base}/bot{token}/sendMessage"
    payload = json.dumps({"chat_id": chat_id, "text": text}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    handlers = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=12) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def cmd_pending(path: pathlib.Path) -> int:
    data = load_data(path)
    pending = data["pending"]
    if not pending:
        print("没有待审核的 Telegram 白名单申请")
        return 0
    for key, req in sorted(pending.items(), key=lambda kv: kv[1].get("requested_at_unix", 0)):
        kind = "群聊" if req.get("is_group") else "私聊"
        uname = f" (@{req['sender_username']})" if req.get("sender_username") else ""
        title = f" [{req['chat_title']}]" if req.get("chat_title") else ""
        print(
            f"- [{kind}] ID={req.get('target_id', key)}{title} | "
            f"发起人={req.get('sender_name', '?')}{uname} (uid={req.get('sender_id')}) | "
            f"消息={req.get('first_message', '')!r} | 次数={req.get('attempt_count', 1)}"
        )
    return 0


def cmd_list(path: pathlib.Path) -> int:
    data = load_data(path)
    print(f"approved_users: {data['approved_users']}")
    print(f"approved_chats: {data['approved_chats']}")
    print(f"denied_users:   {data['denied_users']}")
    print(f"denied_chats:   {data['denied_chats']}")
    print(f"pending_count:  {len(data['pending'])}")
    return 0


def cmd_allow(path: pathlib.Path, target_id: int, notify: bool) -> int:
    data = load_data(path)
    prev = data["pending"].pop(str(target_id), None)
    is_group = bool(prev.get("is_group")) if isinstance(prev, dict) else (target_id < 0)
    if is_group:
        if target_id not in data["approved_chats"]:
            data["approved_chats"].append(target_id)
        data["denied_chats"] = [x for x in data["denied_chats"] if x != target_id]
    else:
        if target_id not in data["approved_users"]:
            data["approved_users"].append(target_id)
        data["denied_users"] = [x for x in data["denied_users"] if x != target_id]
    save_data(path, data)
    kind = "群聊" if is_group else "用户"
    sent = False
    if notify:
        chat_id = int(prev["chat_id"]) if isinstance(prev, dict) and "chat_id" in prev else target_id
        sent = notify_telegram_chat(
            chat_id, "管理员已经通过你的白名单申请啦，现在可以直接聊天了"
        )
    print(f"ALLOWED {kind} {target_id} (notified_tg={sent})")
    return 0


def cmd_deny(path: pathlib.Path, target_id: int) -> int:
    data = load_data(path)
    prev = data["pending"].pop(str(target_id), None)
    is_group = bool(prev.get("is_group")) if isinstance(prev, dict) else (target_id < 0)
    if is_group:
        if target_id not in data["denied_chats"]:
            data["denied_chats"].append(target_id)
        data["approved_chats"] = [x for x in data["approved_chats"] if x != target_id]
    else:
        if target_id not in data["denied_users"]:
            data["denied_users"].append(target_id)
        data["approved_users"] = [x for x in data["approved_users"] if x != target_id]
    save_data(path, data)
    kind = "群聊" if is_group else "用户"
    print(f"DENIED {kind} {target_id}")
    return 0


def cmd_revoke(path: pathlib.Path, target_id: int) -> int:
    data = load_data(path)
    for k in ("approved_users", "approved_chats", "denied_users", "denied_chats"):
        data[k] = [x for x in data[k] if x != target_id]
    data["pending"].pop(str(target_id), None)
    save_data(path, data)
    print(f"REVOKED {target_id}")
    return 0


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="tg-access-selftest-") as td:
        p = pathlib.Path(td) / "telegram_access.json"
        save_data(
            p,
            {
                "approved_users": [],
                "approved_chats": [],
                "denied_users": [],
                "denied_chats": [],
                "pending": {
                    "4242": {
                        "target_id": 4242,
                        "is_group": False,
                        "chat_id": 4242,
                        "sender_id": 4242,
                        "sender_name": "Tester",
                        "first_message": "hello",
                        "requested_at_unix": 1,
                        "last_seen_unix": 1,
                        "attempt_count": 1,
                    }
                },
            },
        )
        assert cmd_allow(p, 4242, notify=False) == 0
        d = load_data(p)
        assert 4242 in d["approved_users"] and "4242" not in d["pending"]
        assert cmd_deny(p, -100999) == 0
        d = load_data(p)
        assert -100999 in d["denied_chats"]
        assert cmd_revoke(p, 4242) == 0
        d = load_data(p)
        assert 4242 not in d["approved_users"]
    print("TG_ACCESS_SELF_TEST_PASS")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Madoka Telegram whitelist manager")
    parser.add_argument("--state-dir", help="Override MADOKA_STATE_DIR")
    parser.add_argument("--self-test", action="store_true", help="Run self-test")
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("pending", help="List pending requests")
    sub.add_parser("list", help="List approved/denied IDs")

    p_allow = sub.add_parser("allow", help="Approve a Telegram user or group ID")
    p_allow.add_argument("target_id", type=int)
    p_allow.add_argument("--notify", action="store_true", help="Send Telegram welcome notice")

    p_deny = sub.add_parser("deny", help="Deny a Telegram user or group ID")
    p_deny.add_argument("target_id", type=int)

    p_revoke = sub.add_parser("revoke", help="Revoke an approved/denied/pending ID")
    p_revoke.add_argument("target_id", type=int)

    args = parser.parse_args()
    if args.self_test:
        return self_test()

    state_dir = pathlib.Path(args.state_dir).expanduser() if args.state_dir else default_state_dir()
    path = state_dir / "telegram_access.json"

    if args.cmd == "pending":
        return cmd_pending(path)
    if args.cmd == "list":
        return cmd_list(path)
    if args.cmd == "allow":
        return cmd_allow(path, args.target_id, args.notify)
    if args.cmd == "deny":
        return cmd_deny(path, args.target_id)
    if args.cmd == "revoke":
        return cmd_revoke(path, args.target_id)

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
