"""Optional Halo transport for the same management operations. Linux, one call per connection."""
import base64
import json
import os
import socket
import stat
import struct
import threading
from pathlib import Path


ACTIONS = frozenset("shell data save profiles voices usage quota maintenance workbench "
                    "emoji emoji-upload features periodic diary".split())
RESPONSE_LIMIT = 24 * 1024 * 1024


def bundle(web):
    """Inline only the LAN server's existing static asset manifest, never a caller's path."""
    def read(name):
        filename, mime = web.ASSETS[name]
        path = web.ROOT / filename
        if path.is_symlink() or path.parent != web.ROOT or path.stat().st_size > 2 * 1024 * 1024:
            raise ValueError()
        return path.read_bytes(), mime

    def uri(content, mime):
        return "data:" + mime + ";base64," + base64.b64encode(content).decode("ascii")

    html = read("/")[0].decode()
    images = {name: uri(*read(name)) for name, (_, mime) in web.ASSETS.items()
              if mime.startswith("image/")}
    for name, (_, mime) in web.ASSETS.items():
        if mime not in ("text/css", "text/javascript"):
            continue
        content, _ = read(name)
        attr = "href" if mime == "text/css" else "src"
        if mime == "text/css":
            for key, value in images.items():
                content = content.replace(('"' + key + '"').encode(), ('"' + value + '"').encode())
        before = f'{attr}="{name}"'
        if html.count(before) != 1:
            raise ValueError()
        html = html.replace(before, f'{attr}="{uri(content, mime)}"')
    return {"html": html}


def trusted(conn, peer):
    fmt = "3i"
    cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize(fmt))
    return struct.unpack(fmt, cred)[1] == peer


def dispatch(web, config, action, body, guard):
    if action not in ACTIONS:
        raise web.Problem(404, "未知操作")
    if not isinstance(body, dict):
        raise web.Problem(400, "请求格式错误")
    guard()
    if action == "shell":
        if body:
            raise web.Problem(400, "不支持此参数")
        return bundle(web)
    if action == "emoji-upload":
        if not web.UPLOAD_SLOT.acquire(blocking=False):
            raise web.Problem(429, "已有表情正在上传，请稍候")
        try:
            return web.emoji(body, True)
        finally:
            web.UPLOAD_SLOT.release()

    class Call:
        path = "/api/" + action

        @staticmethod
        def reply(code, value, *, session_key=None, remember=False):
            if code != 200 or session_key is not None or not isinstance(value, dict):
                raise ValueError()
            return value

    # Only a request-local guard. No username, cookie, remembered device or LAN session.
    return web.Handler.authenticated(Call(), body, "halo", config, guard, True, None)


def exchange(conn, peer, web, config):
    def guard():
        if not trusted(conn, peer):
            raise web.Problem(403, "连接身份不匹配")
        return True, None

    try:
        conn.settimeout(30)
        guard()
        with conn.makefile("rb") as stream:
            prefix = stream.readline(32)
            if not prefix.endswith(b"\n"):
                raise ValueError()
            action = prefix[:-1].decode("ascii")
            if action not in ACTIONS:
                raise web.Problem(404, "未知操作")
            size, = struct.unpack("!I", stream.read(4))
            if not 0 < size <= (web.UPLOAD_SIZE if action == "emoji-upload" else 256 * 1024):
                raise web.Problem(413, "请求过大")
            raw = stream.read(size)
            if len(raw) != size:
                raise ValueError()
            try:
                body = json.loads(raw.decode())
            except (ValueError, RecursionError):
                raise web.Problem(400, "请求格式错误") from None
        result = dispatch(web, config, action, body, guard)
        payload = json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
        if len(payload) > RESPONSE_LIMIT:
            raise web.Problem(413, "结果过大，请缩小范围后重试")
        status = 200
    except web.Problem as exc:
        status = exc.status
        payload = json.dumps({"error": exc.message}, ensure_ascii=False).encode()
    except Exception:
        status = 503
        payload = b'{"error":"Cirno unavailable"}'
    conn.sendall(struct.pack("!II", status, len(payload)) + payload)


def listen(folder):
    path = folder / "console.sock"
    if folder.is_symlink() or not folder.is_dir() or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077:
        raise ValueError("private socket directory required")
    if path.is_symlink() or (path.exists() and not stat.S_ISSOCK(path.lstat().st_mode)):
        raise ValueError("unsafe socket")
    if path.exists():
        # Remove a socket left by a stopped service, never take over a live listener.
        with socket.socket(socket.AF_UNIX) as probe:
            probe.settimeout(1)
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise ValueError("already serving")
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(12)
        return server
    except Exception:
        server.close()
        raise


def start(web, config, identity, folder=Path("/portal")):
    if not hasattr(socket, "SO_PEERCRED") or identity.is_symlink() or not identity.is_file():
        raise ValueError("missing local identity")
    peer = int(identity.read_text(encoding="ascii").strip())
    if peer not in (0, os.geteuid()):
        raise ValueError("use same service identity or isolated root peer")
    server = listen(folder)
    slots = threading.BoundedSemaphore(12)

    def serve(conn):
        try:
            with conn:
                exchange(conn, peer, web, config)
        except OSError:
            pass
        finally:
            slots.release()

    def accept():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            if not slots.acquire(blocking=False):
                conn.close()
                continue
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    return server
