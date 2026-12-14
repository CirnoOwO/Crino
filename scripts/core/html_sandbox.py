#!/usr/bin/env python3
"""Reusable hardened offline HTML-to-PNG rendering sandbox for madoka.

Runs untrusted HTML/CSS/JS rendering inside an ephemeral, network-disabled,
read-only, rootless Docker container (`madoka-html-sandbox:v1`) with zero host
bind mounts. HTML payload is streamed over STDIN and rendered PNG bytes return
over STDOUT.
"""

from __future__ import annotations

import argparse
import base64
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
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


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


def _build_portable_path() -> str:
    parts: List[str] = []
    if os.name != "nt":
        for cand in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
            if os.path.isdir(cand):
                parts.append(cand)
    existing = os.environ.get("PATH", "")
    if existing:
        parts.extend(existing.split(os.pathsep))
    seen = set()
    out = []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return os.pathsep.join(out)


REAL_HOME = _detect_real_home()
DOCKER_BIN = os.environ.get("MADOKA_DOCKER_BIN", "").strip()


def _detect_docker_host() -> str:
    explicit = (
        os.environ.get("MADOKA_HTML_SANDBOX_DOCKER_HOST")
        or os.environ.get("MADOKA_SANDBOX_DOCKER_HOST")
        or os.environ.get("DOCKER_HOST")
        or ""
    ).strip()
    if explicit:
        return explicit
    if os.name == "nt":
        return ""
    candidates = [
        os.path.join(REAL_HOME, ".colima", "snowluma", "docker.sock"),
        os.path.join(REAL_HOME, ".colima", "default", "docker.sock"),
        os.path.join(REAL_HOME, ".orbstack", "run", "docker.sock"),
        os.path.join(REAL_HOME, ".rd", "docker.sock"),
        os.path.join(REAL_HOME, ".docker", "run", "docker.sock"),
    ]
    if hasattr(os, "getuid"):
        candidates.append(f"/run/user/{os.getuid()}/docker.sock")
    candidates.append("/var/run/docker.sock")
    for candidate in candidates:
        if os.path.exists(candidate):
            return f"unix://{candidate}"
    return "unix:///var/run/docker.sock"


DOCKER_HOST = _detect_docker_host()
HTML_SANDBOX_IMAGE = os.environ.get("MADOKA_HTML_SANDBOX_IMAGE", "madoka-html-sandbox:v1")
MAX_HTML_BYTES = 512 * 1024
MAX_PNG_BYTES = 10 * 1024 * 1024
MIN_DIM = 200
MAX_WIDTH = 2400
MAX_HEIGHT = 3600
SANDBOX_TIMEOUT_SECS = 28


class HtmlSandboxError(RuntimeError):
    """Raised when HTML rendering violates policy or fails in the container."""


def _find_docker() -> str:
    if DOCKER_BIN and os.path.isfile(DOCKER_BIN):
        return DOCKER_BIN
    found = shutil.which("docker", path=_build_portable_path())
    if not found:
        raise HtmlSandboxError("未找到 docker 命令，HTML 沙箱渲染不可用")
    return found


def _docker_env() -> Dict[str, str]:
    env = dict(os.environ)
    env["PATH"] = _build_portable_path()
    if DOCKER_HOST:
        env["DOCKER_HOST"] = DOCKER_HOST
    return env


def render_html_to_png(
    html: str,
    out_path: str,
    *,
    width: int = 1080,
    height: int = 0,
    scale: int = 2,
    selector: str = "",
    wait_ms: int = 300,
    timeout: int = SANDBOX_TIMEOUT_SECS,
) -> Dict[str, Any]:
    if not isinstance(html, str) or not html.strip():
        raise HtmlSandboxError("HTML 内容为空")
    html_bytes = html.encode("utf-8")
    if len(html_bytes) > MAX_HTML_BYTES:
        raise HtmlSandboxError(f"HTML 超过大小上限（{len(html_bytes)} > {MAX_HTML_BYTES} 字节）")
    if not (MIN_DIM <= width <= MAX_WIDTH):
        raise HtmlSandboxError(f"width 需在 {MIN_DIM}..{MAX_WIDTH} 之间（收到 {width}）")
    if height != 0 and not (MIN_DIM <= height <= MAX_HEIGHT):
        raise HtmlSandboxError(f"height 需为 0（自适应）或 {MIN_DIM}..{MAX_HEIGHT}（收到 {height}）")
    if scale not in (1, 2):
        raise HtmlSandboxError(f"scale 仅支持 1 或 2（收到 {scale}）")
    wait_ms = max(0, min(3000, int(wait_ms)))
    selector = (selector or "").strip()[:120]

    payload = json.dumps(
        {
            "html": html,
            "width": width,
            "height": height,
            "scale": scale,
            "selector": selector,
            "wait_ms": wait_ms,
        },
        ensure_ascii=False,
    ).encode("utf-8")

    docker = _find_docker()
    cname = f"madoka-html-{uuid.uuid4().hex[:12]}"
    cmd = [
        docker,
        "run",
        "--rm",
        "-i",
        "--name",
        cname,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user",
        "65534:65534",
        "--memory=768m",
        "--memory-swap=768m",
        "--cpus=1.5",
        "--pids-limit=256",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,size=128m",
        "--tmpfs",
        "/dev/shm:rw,noexec,nosuid,size=128m",
        HTML_SANDBOX_IMAGE,
    ]

    try:
        proc = subprocess.run(
            cmd,
            input=payload,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_docker_env(),
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        subprocess.run(
            [docker, "rm", "-f", cname],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=_docker_env(),
            timeout=5,
            check=False,
        )
        raise HtmlSandboxError(f"HTML 隔离沙箱渲染超时（>{timeout}s），已强制终止容器")

    stdout_text = proc.stdout.decode("utf-8", errors="replace").strip()
    stderr_text = proc.stderr.decode("utf-8", errors="replace").strip()
    if not stdout_text:
        raise HtmlSandboxError(f"HTML 隔离沙箱无返回（exit={proc.returncode}）：{stderr_text[:300]}")

    last_line = stdout_text.splitlines()[-1]
    try:
        res = json.loads(last_line)
    except json.JSONDecodeError as exc:
        raise HtmlSandboxError(f"HTML 隔离沙箱输出解析失败：{exc} | {last_line[:200]}")

    if not res.get("ok"):
        raise HtmlSandboxError(str(res.get("error") or stderr_text or "HTML 沙箱渲染失败"))

    png_b64 = res.get("png_b64") or ""
    try:
        png_bytes = base64.b64decode(png_b64)
    except Exception as exc:
        raise HtmlSandboxError(f"PNG base64 解码失败：{exc}")
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HtmlSandboxError("沙箱返回了无效的 PNG 数据头")
    if len(png_bytes) > MAX_PNG_BYTES:
        raise HtmlSandboxError(f"生成图片过大（{len(png_bytes)} > {MAX_PNG_BYTES} 字节）")

    dest = Path(out_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_suffix(dest.suffix + f".tmp.{os.getpid()}")
    try:
        tmp_dest.write_bytes(png_bytes)
        os.replace(tmp_dest, dest)
    finally:
        if tmp_dest.exists():
            try:
                tmp_dest.unlink()
            except OSError:
                pass

    return {
        "ok": True,
        "path": str(dest.resolve()),
        "width": int(res.get("width") or width),
        "height": int(res.get("height") or height),
        "pixel_width": int(res.get("pixel_width") or 0),
        "pixel_height": int(res.get("pixel_height") or 0),
        "scale": int(res.get("scale") or scale),
        "bytes": len(png_bytes),
    }


def self_test() -> int:
    with tempfile.TemporaryDirectory(prefix="madoka-html-selftest-") as td:
        # 1. Valid Chinese + CSS + SVG grain card with auto-height
        sample_html = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<style>
  :root { --bg: #f6f3ec; --ink: #1b1a17; --accent: #c84b31; }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    width: 800px;
    background: var(--bg);
    color: var(--ink);
    font-family: "Noto Sans CJK SC", "DejaVu Sans", sans-serif;
    padding: 56px;
  }
  .meta { font-family: "DejaVu Sans Mono", monospace; font-size: 13px; letter-spacing: 0.16em; opacity: 0.6; }
  h1 { font-family: "Noto Serif CJK SC", serif; font-size: 46px; line-height: 1.15; margin-top: 18px; letter-spacing: -0.02em; }
  .rule { height: 2px; width: 64px; background: var(--accent); margin: 24px 0; }
  p { font-size: 18px; line-height: 1.7; max-width: 560px; }
</style>
</head>
<body>
  <div class="meta">ISOLATED SANDBOX · NO 01</div>
  <h1>断网沙箱中文渲染自检</h1>
  <div class="rule"></div>
  <p>思源黑体与思源宋体离线渲染测试，支持自适应高度与 2x 高清输出。</p>
</body>
</html>"""
        out1 = os.path.join(td, "card.png")
        r1 = render_html_to_png(sample_html, out1, width=800, height=0, scale=2)
        assert r1["ok"] and r1["bytes"] > 5000, f"unexpected render result: {r1}"
        assert r1["pixel_width"] == 1600, f"expected 1600px width: {r1}"
        assert 200 <= r1["height"] <= 1200, f"unexpected auto height: {r1}"

        # 2. Invalid oversized dimensions rejected before Docker
        try:
            render_html_to_png(sample_html, os.path.join(td, "bad.png"), width=5000)
            raise AssertionError("width=5000 should be rejected")
        except HtmlSandboxError:
            pass

        # 3. Oversized HTML rejected before Docker
        try:
            render_html_to_png("a" * (MAX_HTML_BYTES + 10), os.path.join(td, "big.png"))
            raise AssertionError("oversized HTML should be rejected")
        except HtmlSandboxError:
            pass

    print("html_sandbox self-test OK:", json.dumps(r1, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Render HTML to PNG inside an isolated offline Docker sandbox.")
    parser.add_argument("--self-test", action="store_true", help="Run built-in sandbox self-test")
    parser.add_argument("--html-file", help="Path to UTF-8 HTML file")
    parser.add_argument("--stdin", action="store_true", help="Read raw HTML from STDIN")
    parser.add_argument("--out", help="Output PNG path")
    parser.add_argument("--width", type=int, default=1080, help="Viewport width in CSS px (200..2400)")
    parser.add_argument("--height", type=int, default=0, help="Viewport height in CSS px (0=auto, 200..3600)")
    parser.add_argument("--scale", type=int, default=2, choices=(1, 2), help="Device scale factor (1 or 2)")
    parser.add_argument("--selector", default="", help="Optional CSS selector to capture")
    parser.add_argument("--wait-ms", type=int, default=300, help="Extra settle delay in ms (0..3000)")
    args = parser.parse_args()

    if args.self_test:
        return self_test()

    if not args.out:
        parser.error("--out is required unless --self-test is set")

    if args.stdin:
        html = sys.stdin.read()
    elif args.html_file:
        p = Path(args.html_file)
        if not p.is_file():
            sys.stderr.write(f"HTML file not found: {args.html_file}\n")
            return 2
        html = p.read_text(encoding="utf-8")
    else:
        parser.error("either --html-file or --stdin is required")

    try:
        info = render_html_to_png(
            html,
            args.out,
            width=args.width,
            height=args.height,
            scale=args.scale,
            selector=args.selector,
            wait_ms=args.wait_ms,
        )
    except HtmlSandboxError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1

    print(json.dumps(info, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
