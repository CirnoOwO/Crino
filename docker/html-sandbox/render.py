#!/usr/bin/env python3
"""Isolated offline HTML-to-PNG renderer running inside madoka-html-sandbox:v1.

Reads a JSON payload from STDIN:
  {
    "html": "<!doctype html>...",
    "width": 1080,
    "height": 0,          # 0 = auto-fit content height (clamped to 200..3600)
    "scale": 2,           # 1 or 2 (deviceScaleFactor)
    "selector": "",       # optional CSS selector to capture exact element bounds
    "wait_ms": 300        # optional extra settle delay (0..3000)
  }

Writes a single JSON response to STDOUT:
  {"ok": true, "png_b64": "...", "width": 1080, "height": 1350, "scale": 2, "bytes": 123456}
or on error:
  {"ok": false, "error": "..."}

Security posture:
- Container runs with --network=none --read-only --cap-drop=ALL --user 65534:65534
- Zero host mounts; all temporary files live in ephemeral tmpfs /tmp
- Chromium talks strictly over anonymous OS pipes (--remote-debugging-pipe), no TCP ports
"""

from __future__ import annotations

import base64
import json
import os
import select
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict, Optional

MAX_PAYLOAD_BYTES = 768 * 1024
MAX_HTML_BYTES = 512 * 1024
MAX_PNG_BYTES = 10 * 1024 * 1024
MIN_DIM = 200
MAX_WIDTH = 2400
MAX_HEIGHT = 3600
CDP_TIMEOUT_SECS = 16.0


def _fail(msg: str) -> int:
    sys.stdout.write(json.dumps({"ok": False, "error": msg}, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 1


def _find_chromium() -> Optional[str]:
    for direct in ("/usr/lib/chromium/chromium", "/usr/lib/chromium/chrome"):
        if os.path.isfile(direct) and os.access(direct, os.X_OK):
            return direct
    for name in ("chromium-browser", "chromium", "google-chrome"):
        path = shutil.which(name)
        if path:
            return path
    return None


class CdpPipe:
    """Minimal zero-dependency Chrome DevTools Protocol client over --remote-debugging-pipe (FD 3/4)."""

    def __init__(self, write_fd: int, read_fd: int) -> None:
        self._wfd = write_fd
        self._rfd = read_fd
        self._buf = bytearray()
        self._next_id = 1

    def send(self, method: str, params: Optional[Dict[str, Any]] = None, session_id: Optional[str] = None) -> int:
        msg_id = self._next_id
        self._next_id += 1
        payload: Dict[str, Any] = {"id": msg_id, "method": method}
        if params:
            payload["params"] = params
        if session_id:
            payload["sessionId"] = session_id
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8") + b"\x00"
        view = memoryview(raw)
        sent = 0
        while sent < len(raw):
            n = os.write(self._wfd, view[sent:])
            if n <= 0:
                raise RuntimeError("CDP pipe closed while writing")
            sent += n
        return msg_id

    def _read_message(self, deadline: float) -> Dict[str, Any]:
        while True:
            nul = self._buf.find(b"\x00")
            if nul != -1:
                raw = bytes(self._buf[:nul])
                del self._buf[: nul + 1]
                if raw:
                    return json.loads(raw.decode("utf-8"))
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("CDP response timed out")
            ready, _, _ = select.select([self._rfd], [], [], min(remaining, 0.5))
            if not ready:
                continue
            chunk = os.read(self._rfd, 65536)
            if not chunk:
                raise RuntimeError("CDP pipe closed unexpectedly")
            self._buf.extend(chunk)

    def call(
        self,
        method: str,
        params: Optional[Dict[str, Any]] = None,
        session_id: Optional[str] = None,
        timeout: float = CDP_TIMEOUT_SECS,
    ) -> Dict[str, Any]:
        msg_id = self.send(method, params=params, session_id=session_id)
        deadline = time.monotonic() + timeout
        while True:
            msg = self._read_message(deadline)
            if msg.get("id") == msg_id:
                if "error" in msg:
                    err = msg["error"]
                    raise RuntimeError(f"CDP {method} error: {err.get('message', err)}")
                return msg.get("result") or {}

    def wait_event(self, event_name: str, session_id: Optional[str] = None, timeout: float = 10.0) -> Dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            msg = self._read_message(deadline)
            if msg.get("method") == event_name and (session_id is None or msg.get("sessionId") == session_id):
                return msg.get("params") or {}

    def close(self) -> None:
        for fd in (self._wfd, self._rfd):
            try:
                os.close(fd)
            except OSError:
                pass


def render_html(
    html: str,
    width: int,
    height: int,
    scale: int,
    selector: str,
    wait_ms: int,
) -> Dict[str, Any]:
    chromium = _find_chromium()
    if not chromium:
        raise RuntimeError("chromium binary not found inside sandbox")

    work_dir = tempfile.mkdtemp(prefix="html-", dir="/tmp")
    html_path = os.path.join(work_dir, "index.html")
    profile_dir = os.path.join(work_dir, "profile")
    os.makedirs(profile_dir, exist_ok=True)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)

    # Create anonymous pipes mapped to child FD 3 (read by Chrome) and FD 4 (written by Chrome)
    c2p_r, c2p_w = os.pipe()
    p2c_r, p2c_w = os.pipe()

    def _setup_child_fds() -> None:
        # Safely map p2c_r -> 3, c2p_w -> 4 without clobbering, and keep only 0..4 inheritable
        import fcntl

        tr = fcntl.fcntl(p2c_r, fcntl.F_DUPFD, 10)
        tw = fcntl.fcntl(c2p_w, fcntl.F_DUPFD, 11)
        os.dup2(tr, 3)
        os.dup2(tw, 4)
        os.set_inheritable(3, True)
        os.set_inheritable(4, True)
        os.closerange(5, 1024)

    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "HOME": work_dir,
        "XDG_CONFIG_HOME": work_dir,
        "XDG_CACHE_HOME": work_dir,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }

    init_height = height if height > 0 else MIN_DIM
    cmd = [
        chromium,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--disable-extensions",
        "--disable-background-networking",
        "--disable-sync",
        "--disable-translate",
        "--disable-default-apps",
        "--no-first-run",
        "--hide-scrollbars",
        "--mute-audio",
        f"--user-data-dir={profile_dir}",
        f"--window-size={width},{init_height}",
        "--remote-debugging-pipe",
        "about:blank",
    ]

    proc = None
    cdp: Optional[CdpPipe] = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            close_fds=False,
            preexec_fn=_setup_child_fds,
        )
        os.close(p2c_r)
        os.close(c2p_w)
        cdp = CdpPipe(p2c_w, c2p_r)

        created = cdp.call("Target.createTarget", {"url": "about:blank"})
        target_id = created["targetId"]
        attached = cdp.call("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        sid = attached["sessionId"]

        cdp.call("Page.enable", session_id=sid)
        cdp.call(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": width,
                "height": init_height,
                "deviceScaleFactor": scale,
                "mobile": False,
            },
            session_id=sid,
        )
        cdp.call("Page.navigate", {"url": f"file://{html_path}"}, session_id=sid)
        cdp.wait_event("Page.loadEventFired", session_id=sid, timeout=10.0)

        # Wait for fonts + animation frames
        cdp.call(
            "Runtime.evaluate",
            {
                "expression": (
                    "(async () => {"
                    "  if (document.fonts && document.fonts.ready) { await document.fonts.ready; }"
                    "  await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));"
                    f" if ({wait_ms} > 0) await new Promise(r => setTimeout(r, {wait_ms}));"
                    "  return true;"
                    "})()"
                ),
                "awaitPromise": True,
                "returnByValue": True,
            },
            session_id=sid,
        )

        clip: Optional[Dict[str, Any]] = None
        final_w = width
        final_h = height

        if selector:
            eval_res = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": (
                        f"(() => {{"
                        f"  const el = document.querySelector({json.dumps(selector)});"
                        f"  if (!el) return null;"
                        f"  const r = el.getBoundingClientRect();"
                        f"  return {{x: Math.max(0, r.left), y: Math.max(0, r.top), w: Math.ceil(r.width), h: Math.ceil(r.height)}};"
                        f"}})()"
                    ),
                    "returnByValue": True,
                },
                session_id=sid,
            )
            rect = (eval_res.get("result") or {}).get("value")
            if not isinstance(rect, dict) or rect.get("w", 0) < 10 or rect.get("h", 0) < 10:
                raise RuntimeError(f"selector not found or empty: {selector}")
            cw = max(MIN_DIM, min(MAX_WIDTH, int(rect["w"])))
            ch = max(MIN_DIM, min(MAX_HEIGHT, int(rect["h"])))
            need_w = max(width, int(rect["x"]) + cw)
            need_h = max(init_height, int(rect["y"]) + ch)
            cdp.call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": min(MAX_WIDTH, need_w),
                    "height": min(MAX_HEIGHT, need_h),
                    "deviceScaleFactor": scale,
                    "mobile": False,
                },
                session_id=sid,
            )
            clip = {"x": float(rect["x"]), "y": float(rect["y"]), "width": float(cw), "height": float(ch), "scale": 1}
            final_w, final_h = cw, ch
        elif height == 0:
            eval_res = cdp.call(
                "Runtime.evaluate",
                {
                    "expression": (
                        "(() => {"
                        "  const b = document.body;"
                        "  if (!b) return 900;"
                        "  const rect = b.getBoundingClientRect();"
                        "  const h = Math.max("
                        "    b.scrollHeight || 0,"
                        "    b.offsetHeight || 0,"
                        "    rect ? rect.height : 0"
                        "  );"
                        "  return Math.ceil(h);"
                        "})()"
                    ),
                    "returnByValue": True,
                },
                session_id=sid,
            )
            measured = int((eval_res.get("result") or {}).get("value") or 900)
            final_h = max(MIN_DIM, min(MAX_HEIGHT, measured))
            cdp.call(
                "Emulation.setDeviceMetricsOverride",
                {
                    "width": width,
                    "height": final_h,
                    "deviceScaleFactor": scale,
                    "mobile": False,
                },
                session_id=sid,
            )
            clip = {"x": 0.0, "y": 0.0, "width": float(width), "height": float(final_h), "scale": 1}
        else:
            clip = {"x": 0.0, "y": 0.0, "width": float(width), "height": float(height), "scale": 1}

        shot_params: Dict[str, Any] = {"format": "png", "fromSurface": True}
        if clip:
            shot_params["clip"] = clip
        shot = cdp.call("Page.captureScreenshot", shot_params, session_id=sid)
        png_b64 = shot.get("data") or ""
        if not png_b64:
            raise RuntimeError("empty screenshot data returned by Chromium")
        raw_png = base64.b64decode(png_b64)
        if not raw_png.startswith(b"\x89PNG\r\n\x1a\n"):
            raise RuntimeError("invalid PNG output from Chromium")
        if len(raw_png) > MAX_PNG_BYTES:
            raise RuntimeError(f"rendered PNG exceeds limit ({len(raw_png)} > {MAX_PNG_BYTES})")

        return {
            "ok": True,
            "png_b64": png_b64,
            "width": final_w,
            "height": final_h,
            "pixel_width": final_w * scale,
            "pixel_height": final_h * scale,
            "scale": scale,
            "bytes": len(raw_png),
        }
    finally:
        if cdp is not None:
            try:
                cdp.send("Browser.close")
            except Exception:
                pass
            cdp.close()
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        shutil.rmtree(work_dir, ignore_errors=True)


def main() -> int:
    raw = sys.stdin.buffer.read(MAX_PAYLOAD_BYTES + 1)
    if len(raw) > MAX_PAYLOAD_BYTES:
        return _fail(f"input payload exceeds {MAX_PAYLOAD_BYTES} bytes")
    if not raw.strip():
        return _fail("empty input payload")
    try:
        req = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        return _fail(f"invalid JSON input: {exc}")

    if not isinstance(req, dict):
        return _fail("JSON payload must be an object")

    html = req.get("html")
    if not isinstance(html, str) or not html.strip():
        return _fail("missing non-empty 'html' string")
    if len(html.encode("utf-8")) > MAX_HTML_BYTES:
        return _fail(f"html exceeds {MAX_HTML_BYTES} bytes")

    try:
        width = int(req.get("width", 1080))
        height = int(req.get("height", 0))
        scale = int(req.get("scale", 2))
        wait_ms = int(req.get("wait_ms", 300))
    except (TypeError, ValueError):
        return _fail("width/height/scale/wait_ms must be integers")

    if not (MIN_DIM <= width <= MAX_WIDTH):
        return _fail(f"width must be between {MIN_DIM} and {MAX_WIDTH}")
    if height != 0 and not (MIN_DIM <= height <= MAX_HEIGHT):
        return _fail(f"height must be 0 (auto) or between {MIN_DIM} and {MAX_HEIGHT}")
    if scale not in (1, 2):
        return _fail("scale must be 1 or 2")
    wait_ms = max(0, min(3000, wait_ms))
    selector = str(req.get("selector") or "").strip()[:120]

    try:
        res = render_html(html, width=width, height=height, scale=scale, selector=selector, wait_ms=wait_ms)
    except Exception as exc:
        return _fail(str(exc))

    sys.stdout.write(json.dumps(res, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
