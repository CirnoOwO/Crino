#!/usr/bin/env python3
"""Active proxy failover and recovery with strict rollback for madoka agy."""

from __future__ import annotations

import argparse
try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]
import json
import os
try:
    import pwd
except ImportError:
    pwd = None  # type: ignore[assignment]
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


def _detect_real_home() -> str:
    env_home = os.environ.get("MADOKA_REAL_HOME", "").strip()
    if env_home:
        return os.path.expanduser(env_home)
    if pwd is not None and hasattr(os, "getuid"):
        try:
            return pwd.getpwuid(os.getuid()).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def _build_portable_path(real_home: str) -> str:
    parts: List[str] = [os.path.join(real_home, ".local", "bin")]
    if os.name != "nt":
        for cand in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
            if os.path.isdir(cand):
                parts.append(cand)
    existing = os.environ.get("PATH", "")
    if existing:
        parts.extend(existing.split(os.pathsep))
    seen = set()
    return os.pathsep.join(p for p in parts if p and not (p in seen or seen.add(p)))


_REAL_HOME = _detect_real_home()
_PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
_STATE_DIR = os.environ.get("MADOKA_STATE_DIR", os.path.join(_REAL_HOME, ".local", "state", "madoka"))

CONTROLLER = os.environ.get("MADOKA_MIHOMO_CONTROLLER", "http://127.0.0.1:9090")
SECRET_FILE = os.environ.get("MADOKA_MIHOMO_SECRET_FILE", os.path.join(_STATE_DIR, "mihomo-secret"))
GROUP_NAME = os.environ.get("MADOKA_PROXY_GROUP", "GoogleAI")
AUTO_SUBGROUP = os.environ.get("MADOKA_PROXY_AUTO_GROUP", "GoogleAI-Auto")
PROVIDER_NAME = os.environ.get("MADOKA_PROXY_PROVIDER", "")
PROXY_URL = os.environ.get("AGY_PROXY_URL", "http://127.0.0.1:7897")
AGY_BIN = os.environ.get("AGY_BIN") or shutil.which("agy") or os.path.join(_REAL_HOME, ".local", "bin", "agy")
GUEST_HOME = os.environ.get("AGY_GUEST_HOME", os.path.join(_PROJECT_ROOT, "guest_home"))
GUEST_SETTINGS = os.path.join(GUEST_HOME, ".gemini", "antigravity-cli", "settings.json")
LOCK_FILE = os.path.join(tempfile.gettempdir(), "agy-net-recover.lock")
STATE_FILE = os.path.join(_STATE_DIR, "net-recover-state.json")
LOG_FILE = os.path.join(_STATE_DIR, "net-recover.log")
DELAY_TEST_URL = "https://www.google.com/generate_204"
PREPROBE_URL = "https://daily-cloudcode-pa.googleapis.com/"
COOLDOWN_SECS = 25.0


class MihomoClient:
    def __init__(self, controller: str = CONTROLLER, secret_file: str = SECRET_FILE) -> None:
        self.controller = controller.rstrip("/")
        self.secret = ""
        if os.path.exists(secret_file):
            with open(secret_file, "r", encoding="utf-8") as f:
                self.secret = f.read().strip()
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _req(self, method: str, path: str, body: Optional[dict] = None, timeout: float = 10.0) -> Any:
        headers: Dict[str, str] = {}
        if self.secret:
            headers["Authorization"] = f"Bearer {self.secret}"
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(f"{self.controller}{path}", data=data, method=method, headers=headers)
        with self.opener.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return json.loads(raw) if raw.strip() else None

    def get_proxy(self, name: str) -> Dict[str, Any]:
        q = urllib.parse.quote(name, safe="")
        return self._req("GET", f"/proxies/{q}", timeout=6.0) or {}

    def select_proxy(self, group: str, target: str) -> None:
        q = urllib.parse.quote(group, safe="")
        self._req("PUT", f"/proxies/{q}", body={"name": target}, timeout=6.0)

    def healthcheck_provider(self, provider: str = PROVIDER_NAME) -> None:
        names: List[str] = []
        if provider:
            names.append(provider)
        else:
            try:
                data = self._req("GET", "/providers/proxies", timeout=6.0) or {}
                for k, v in (data.get("providers") or {}).items():
                    if isinstance(v, dict) and v.get("vehicleType") in ("HTTP", "File"):
                        names.append(str(k))
            except Exception:
                return
        for name in names:
            q = urllib.parse.quote(name, safe="")
            try:
                self._req("GET", f"/providers/proxies/{q}/healthcheck", timeout=15.0)
            except Exception:
                pass

    def group_delay(self, group: str = AUTO_SUBGROUP, timeout_ms: int = 3500) -> Dict[str, int]:
        q = urllib.parse.quote(group, safe="")
        test_url = urllib.parse.quote(DELAY_TEST_URL, safe="")
        try:
            res = self._req("GET", f"/group/{q}/delay?url={test_url}&timeout={timeout_ms}", timeout=max(15.0, timeout_ms / 1000.0 + 10.0))
            if isinstance(res, dict):
                return {str(k): int(v) for k, v in res.items() if isinstance(v, (int, float)) and v > 0}
        except Exception:
            pass
        return {}


def order_candidates(all_members: List[str], delays: Dict[str, int], current_leaf: str) -> List[str]:
    alive = [
        n for n in all_members
        if n != AUTO_SUBGROUP and delays.get(n, 0) > 0
    ]
    alive.sort(key=lambda n: (n == current_leaf, delays[n], n))
    if alive:
        return alive
    # Fallback when group_delay timed out transiently across all nodes:
    # try a few distinct nodes (plus current_leaf last) instead of giving up with 0 attempts.
    others = [n for n in all_members if n != AUTO_SUBGROUP and n != current_leaf]
    fallback = others[:4]
    if current_leaf and current_leaf != AUTO_SUBGROUP:
        fallback.append(current_leaf)
    return fallback


def fast_preprobe(proxy_url: str = PROXY_URL, timeout: float = 4.0) -> Tuple[bool, str]:
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
    )
    req = urllib.request.Request(PREPROBE_URL, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            if resp.status < 500:
                return True, f"http_{resp.status}"
            return False, f"http_{resp.status}"
    except urllib.error.HTTPError as e:
        if e.code < 500:
            return True, f"http_{e.code}"
        return False, f"http_{e.code}"
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def live_agy_probe(proxy_url: str = PROXY_URL, timeout: float = 30.0) -> Tuple[bool, str]:
    env = {
        "PATH": _build_portable_path(_REAL_HOME),
        "HOME": GUEST_HOME,
        "HTTP_PROXY": proxy_url,
        "HTTPS_PROXY": proxy_url,
        "NO_PROXY": "localhost,127.0.0.1,100.64.0.0/10,192.168.0.0/16",
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
    }
    cmd = [
        AGY_BIN,
        "-p",
        "只回复两个字：正常",
        "--output-format",
        "json",
        "--disable-slash-commands",
        "--settings",
        GUEST_SETTINGS,
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=tempfile.gettempdir(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return False, "agy_timeout"
    except Exception as e:
        return False, f"agy_spawn_err: {e}"

    json_line = None
    for line in reversed(proc.stdout.splitlines()):
        if line.lstrip().startswith("{"):
            json_line = line
            break
    if not json_line:
        err = (proc.stderr or proc.stdout or "").strip()[:200]
        return False, f"no_json(rc={proc.returncode}): {err}"
    try:
        parsed = json.loads(json_line)
    except json.JSONDecodeError as e:
        return False, f"json_decode_err: {e}"

    if parsed.get("status") != "SUCCESS":
        msg = str(parsed.get("error") or parsed.get("response") or "unknown")[:200]
        return False, f"status={parsed.get('status')}: {msg}"

    resp_text = str(parsed.get("response") or "").strip()
    if not resp_text:
        return False, "empty_response"
    return True, "ok"


def _append_log(msg: str) -> None:
    os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(LOG_FILE, "a", encoding="utf-8") as f:
        f.write(f"[{ts}] {msg}\n")


def _read_state() -> Optional[Dict[str, Any]]:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def _write_state(payload: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    tmp = f"{STATE_FILE}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, STATE_FILE)


def recover_with_deps(
    client: Any,
    preprobe_fn: Callable[[], Tuple[bool, str]],
    agy_probe_fn: Callable[[], Tuple[bool, str]],
    reason: str = "manual",
    force: bool = False,
    use_state: bool = True,
) -> Tuple[int, Dict[str, Any]]:
    if use_state and not force:
        st = _read_state()
        if st and (time.time() - float(st.get("ts", 0))) < COOLDOWN_SECS:
            ok, detail = preprobe_fn()
            if ok:
                res = {
                    "recovered": True,
                    "skipped_recent_recovery": True,
                    "selected": st.get("selected"),
                    "preprobe": detail,
                }
                _append_log(f"skip cooldown reason={reason!r} selected={st.get('selected')} preprobe={detail}")
                return 0, res

    g_info = client.get_proxy(GROUP_NAME)
    orig_now = str(g_info.get("now") or AUTO_SUBGROUP)
    current_leaf = orig_now
    if orig_now == AUTO_SUBGROUP:
        auto_info = client.get_proxy(AUTO_SUBGROUP)
        current_leaf = str(auto_info.get("now") or orig_now)

    client.healthcheck_provider(PROVIDER_NAME)
    delays = client.group_delay(AUTO_SUBGROUP)
    if not delays:
        delays = client.group_delay(GROUP_NAME)
    if not delays and use_state:
        # Brief transient WAN/provider blip: wait 2.5s and re-measure once with wider timeout.
        time.sleep(2.5)
        delays = client.group_delay(AUTO_SUBGROUP, timeout_ms=5000) or client.group_delay(GROUP_NAME, timeout_ms=5000)

    candidates = order_candidates(list(g_info.get("all") or []), delays, current_leaf)
    attempts: List[Dict[str, Any]] = []

    for candidate in candidates:
        try:
            client.select_proxy(GROUP_NAME, candidate)
        except Exception as e:
            attempts.append({"node": candidate, "delay": delays.get(candidate), "stage": "select", "ok": False, "detail": str(e)})
            continue

        pre_ok, pre_detail = preprobe_fn()
        if not pre_ok:
            attempts.append({"node": candidate, "delay": delays.get(candidate), "stage": "preprobe", "ok": False, "detail": pre_detail})
            continue

        agy_ok, agy_detail = agy_probe_fn()
        if not agy_ok:
            attempts.append({"node": candidate, "delay": delays.get(candidate), "stage": "agy", "ok": False, "detail": agy_detail})
            continue

        attempts.append({"node": candidate, "delay": delays.get(candidate), "stage": "agy", "ok": True, "detail": agy_detail})
        result = {
            "recovered": True,
            "orig_now": orig_now,
            "prev_leaf": current_leaf,
            "selected": candidate,
            "delay_ms": delays.get(candidate),
            "attempts": attempts,
            "ts": time.time(),
            "reason": reason[:200],
        }
        if use_state:
            _write_state(result)
            _append_log(f"RECOVERED reason={reason[:120]!r} orig={orig_now}({current_leaf}) -> {candidate} ({delays.get(candidate)}ms) attempts={len(attempts)}")
        return 0, result

    # Every candidate failed (or none alive): rollback completely to orig_now.
    rollback_err = None
    verified_rollback = False
    try:
        client.select_proxy(GROUP_NAME, orig_now)
        verified_now = str((client.get_proxy(GROUP_NAME) or {}).get("now") or "")
        verified_rollback = verified_now == orig_now
    except Exception as e:
        rollback_err = str(e)

    result = {
        "recovered": False,
        "orig_now": orig_now,
        "prev_leaf": current_leaf,
        "rolled_back_to": orig_now,
        "verified_rollback": verified_rollback,
        "rollback_error": rollback_err,
        "attempts": attempts,
        "reason": reason[:200],
    }
    if use_state:
        _append_log(f"FAILED_ROLLBACK reason={reason[:120]!r} orig={orig_now} verified_rollback={verified_rollback} attempts={len(attempts)}")
    return 1, result


def run_self_test() -> int:
    # 1. Ordering check: dead filtered, GoogleAI-Auto excluded, current_leaf moved to end
    ordered = order_candidates(
        ["GoogleAI-Auto", "JP-1", "SG-1", "US-dead", "KR-1"],
        {"JP-1": 120, "SG-1": 65, "KR-1": 180, "US-dead": 0},
        current_leaf="SG-1",
    )
    assert ordered == ["JP-1", "KR-1", "SG-1"], f"Unexpected order: {ordered}"
    # 1b. Empty delays fallback check: still tries fallback nodes + current_leaf last
    fallback = order_candidates(
        ["GoogleAI-Auto", "JP-1", "SG-1", "KR-1"],
        {},
        current_leaf="SG-1",
    )
    assert fallback == ["JP-1", "KR-1", "SG-1"], f"Unexpected fallback: {fallback}"

    class MockClient:
        def __init__(self, alive_map: Dict[str, int], start_now: str = "GoogleAI-Auto", auto_leaf: str = "SG-1") -> None:
            self.groups = {
                "GoogleAI": {"now": start_now, "all": ["GoogleAI-Auto", "SG-1", "JP-1", "US-1"]},
                "GoogleAI-Auto": {"now": auto_leaf, "all": ["SG-1", "JP-1", "US-1"]},
            }
            self.alive_map = alive_map
            self.select_history: List[str] = []

        def get_proxy(self, name: str) -> Dict[str, Any]:
            return dict(self.groups[name])

        def select_proxy(self, group: str, target: str) -> None:
            self.select_history.append(target)
            self.groups[group]["now"] = target

        def healthcheck_provider(self, _provider: str) -> None:
            pass

        def group_delay(self, group: str) -> Dict[str, int]:
            return dict(self.alive_map) if group == "GoogleAI-Auto" else {}

    # 2. First alive candidate fails agy probe, second succeeds and stops
    c1 = MockClient({"SG-1": 60, "JP-1": 100, "US-1": 150}, start_now="GoogleAI-Auto", auto_leaf="SG-1")
    def pre_ok():
        return True, "http_404"
    def agy_only_us():
        cur = c1.groups["GoogleAI"]["now"]
        return (cur == "US-1", "ok" if cur == "US-1" else "blocked")
    rc1, res1 = recover_with_deps(c1, pre_ok, agy_only_us, reason="t1", force=True, use_state=False)
    assert rc1 == 0 and res1["recovered"] is True
    assert res1["selected"] == "US-1"
    assert c1.select_history == ["JP-1", "US-1"], f"Should skip SG-1 until after JP-1/US-1: {c1.select_history}"

    # 3. All candidates fail -> MUST roll back to original orig_now ("GoogleAI-Auto")
    c2 = MockClient({"SG-1": 60, "JP-1": 100}, start_now="GoogleAI-Auto", auto_leaf="SG-1")
    rc2, res2 = recover_with_deps(c2, pre_ok, lambda: (False, "eof"), reason="t2", force=True, use_state=False)
    assert rc2 == 1 and res2["recovered"] is False
    assert res2["verified_rollback"] is True
    assert c2.groups["GoogleAI"]["now"] == "GoogleAI-Auto"
    assert c2.select_history == ["JP-1", "SG-1", "GoogleAI-Auto"]

    print("AGY_NET_RECOVER_SELF_TEST_PASS")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Active mihomo GoogleAI recovery & rollback for madoka")
    p.add_argument("--reason", default="manual")
    p.add_argument("--force", action="store_true")
    p.add_argument("--self-test", action="store_true")
    args = p.parse_args()

    if args.self_test:
        return run_self_test()

    lock_fd = open(LOCK_FILE, "w", encoding="utf-8")
    try:
        if fcntl is not None:
            fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
        client = MihomoClient()
        code, payload = recover_with_deps(
            client,
            fast_preprobe,
            live_agy_probe,
            reason=args.reason,
            force=args.force,
            use_state=True,
        )
        print(json.dumps(payload, ensure_ascii=False))
        return code
    finally:
        if fcntl is not None:
            try:
                fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        lock_fd.close()


if __name__ == "__main__":
    sys.exit(main())
