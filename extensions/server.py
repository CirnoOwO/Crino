"""Private Unix socket RPC. Media workers receive no QQ or model credentials."""
import asyncio
import json
import logging
import os
import signal
import struct
import sys
import time
from pathlib import Path

# This mode exits before loading plugin settings, accounts or command handlers.
def render_preview(raw):
    import io
    import math
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
        pixels = image.width * image.height
        if not 0 < pixels <= 16 * 1024**2:
            raise ValueError
        if not getattr(image, "is_animated", False):
            image.thumbnail((1920, 1920))
            frame = ImageOps.exif_transpose(image).convert("RGBA")
            canvas = Image.new("RGB", frame.size, "white")
            canvas.paste(frame, mask=frame.getchannel("A"))
            total = sampled = 1
        else:
            # Bound cumulative decoding work, including GIF disposal and transparency.
            total = 0
            for i in range(401):
                try:
                    image.seek(i)
                except EOFError:
                    break
                total += 1
                if total > 400 or image.width * image.height * total > 80 * 1024**2:
                    raise ValueError
            frames = int(os.environ.get("CIRNO_GIF_FRAMES", "12"))
            sampled = min(total, max(1, frames))
            cols = min(sampled, max(3, math.ceil(math.sqrt(sampled))))
            rows = math.ceil(sampled / cols)
            # Let a larger selection share a bounded canvas.
            tile = min(384, 2048 // max(cols, rows))
            canvas = Image.new("RGB", (cols * tile, rows * tile), "#dddddd")
            for i in range(sampled):
                image.seek(round(i*(total-1)/max(1, sampled-1)))
                frame = image.convert("RGBA")
                frame.thumbnail((tile-4, tile-4))
                box = Image.new("RGB", (tile-2, tile-2), "white")
                box.paste(frame, ((tile-2-frame.width)//2, (tile-2-frame.height)//2), frame.getchannel("A"))
                canvas.paste(box, (i%cols*tile+1, i//cols*tile+1))
        out = io.BytesIO()
        canvas.save(out, format="JPEG", quality=91, subsampling=0)
        payload = out.getvalue()
        if len(payload) > 8*1024*1024:
            raise ValueError
        return struct.pack(">III", total, sampled, len(payload)) + payload


if __name__ == "__main__" and sys.argv[1:] == ["--image-preview"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (384*1024**2,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    sys.stdout.buffer.write(render_preview(sys.stdin.buffer.read(8*1024**2+1)))
    sys.exit(0)


# One short-lived worker per source, before importing any private plugin modules.
# The decoder only receives an anonymous, seekable descriptor. It cannot open
# embedded links or filenames, and never sees a URL as an ffmpeg argument.
MIB = 1024 * 1024
MEDIA_BYTES = 32 * MIB
MEDIA_SECONDS = 20 * 60
VIDEO_SAMPLES = max(1, int(os.environ.get("CIRNO_VIDEO_FRAMES", "24")))
MEDIA_TIMEOUT = 92


class MediaTooLarge(ValueError):
    """The selected input cannot fit the bounded decoder."""


class MediaFormat(ValueError):
    """The bytes are not a supported, decodable audio or video file."""


class NoRange(ValueError):
    """A CDN did not return the requested span of a public DASH track."""


def media_host(host, suffixes):
    return any(host == suffix or host.endswith("." + suffix) for suffix in suffixes)


def public_ip(value):
    import ipaddress
    ip = ipaddress.ip_address(value)
    if (not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_unspecified
            or ip.is_loopback or ip.is_link_local or "%" in value):
        return False
    if ip.version == 6:
        # Reject mapped, translated, tunneled and scoped addresses even when
        # the host resolver considers the IPv6 prefix routable.
        return (ip in ipaddress.ip_network("2000::/3")
                and not ip.is_site_local and ip.sixtofour is None
                and ip.teredo is None and ip not in ipaddress.ip_network("2001::/23"))
    return not ip.is_private


def media_url(raw, domains=()):
    from urllib.parse import urlsplit
    if not raw or len(raw) > 4096 or "\\" in raw or any(ord(c) < 33 for c in raw):
        raise ValueError
    u = urlsplit(raw)
    host = u.hostname or ""
    if (u.scheme not in ("http", "https") or u.username is not None or not host
            or u.port not in (None, 443 if u.scheme == "https" else 80)
            or not host.isascii() or "%" in host or host.endswith(".")
            or media_host(host, ("local", "localhost", "internal", "home.arpa"))
            or (domains and not media_host(host, domains))):
        raise ValueError
    return u


def public_get(raw, limit, domains=(), *, referer=None, short=False, span=None, visitor=False,
               quiz_type=None, web_kind=None, answer=None):
    """Pin connections to checked numeric addresses and validate every hop."""
    import http.client
    import re
    import socket
    import ssl
    from urllib.parse import quote, urljoin
    for _ in range(5):
        u = media_url(raw, domains)
        host = u.hostname
        if short and media_host(host, ("bilibili.com",)):
            return raw
        port = 443 if u.scheme == "https" else 80
        addresses = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        if not addresses or not all(public_ip(a[4][0]) for a in addresses):
            raise ValueError
        headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36",
                   "Accept": "*/*", "Accept-Encoding": "identity", "Connection": "close"}
        if visitor:
            headers.update({"Accept": "text/html", "Cache-Control": "no-cache"})
        if referer:
            headers["Referer"] = referer
        body = None
        if answer is not None:
            if web_kind != "grade" or u.scheme != "https":
                raise ValueError
            mime, body = answer
            headers.update({"Origin": "https://" + host, "Content-Type": mime,
                            "Accept": "application/json, text/html"})
        if span is not None:
            start, stop = span
            if not 0 <= start < stop <= limit:
                raise MediaTooLarge
            headers["Range"] = f"bytes={start}-{stop-1}"
        # Never let a failed or closed socket re-resolve the hostname.
        cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
        conn = cls(host, port, timeout=7)
        conn.auto_open = False
        timed_out = False
        try:
            for family, kind, proto, _, addr in sorted(addresses, key=lambda a: a[0] != socket.AF_INET)[:3]:
                sock = socket.socket(family, kind, proto)
                try:
                    sock.settimeout(7)
                    sock.connect(addr)
                    if u.scheme == "https":
                        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
                    conn.sock = sock
                    break
                except OSError as exc:
                    timed_out |= isinstance(exc, TimeoutError)
                    sock.close()
            if conn.sock is None:
                if timed_out:
                    raise TimeoutError
                raise OSError
            target = quote(u.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if u.query:
                target += "?" + quote(u.query, safe="/?%:@!$&'()*+,;=-._~")
            if body is None:
                conn.request("GET", target, headers=headers)
            else:
                conn.request("POST", target, body=body, headers=headers)
            with conn.getresponse() as r:
                if r.status in (301, 302, 303, 307, 308) and r.getheader("Location"):
                    if web_kind:
                        if body is not None:
                            raise ValueError
                        guard = "document" if web_kind == "subscription" else web_kind
                        return "redirect", web_address(urljoin(raw, r.getheader("Location")), host, guard).encode()
                    if visitor or quiz_type:
                        raise ValueError
                    new = urljoin(raw, r.getheader("Location"))
                    if u.scheme == "https" and media_url(new, domains).scheme != "https":
                        raise ValueError
                    raw = new
                    continue
                if r.status in (408, 504):
                    raise TimeoutError
                if r.status == 413:
                    raise MediaTooLarge
                if short or r.getheader("Content-Encoding", "identity").lower() != "identity":
                    raise ValueError
                if span is not None:
                    if r.status in (200, 416):
                        raise NoRange
                    if r.status != 206:
                        raise ValueError
                    match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", r.getheader("Content-Range", ""))
                    if not match or (int(match[1]), int(match[2])+1) != span or int(match[3]) < stop:
                        raise NoRange
                    if r.length is not None and r.length != stop-start:
                        raise NoRange
                    data = r.read(stop-start+1)
                    if len(data) != stop-start:
                        raise NoRange
                    return data
                if quiz_type:
                    kind = r.getheader("Content-Type", "").split(";")[0].strip().lower()
                    if kind not in QUIZ_MIME[quiz_type]:
                            raise ValueError
                if visitor and r.getheader("Content-Type", "").split(";", 1)[0].strip().lower() != "text/html":
                    raise ValueError
                if r.status != 200:
                    raise ValueError
                if r.length is not None and r.length > limit:
                    raise MediaTooLarge
                data = r.read(limit + 1)
                if len(data) > limit:
                    raise MediaTooLarge
                if data:
                    if web_kind:
                        mime = r.getheader("Content-Type", "").split(";")[0].strip().lower()
                        return public_content(mime, data, web_kind, raw)
                    return data
                raise MediaFormat
        finally:
            conn.close()
    raise ValueError


# Legacy snapshot protocol. It cannot request more resources or opt into submission.
QUIZ_SOCKET = Path("/quiz/worker.sock")
QUIZ_SLOTS = asyncio.Semaphore(1)
QUIZ_BYTES = 6 * 1024 * 1024
QUIZ_SHOT = 2 * 1024 * 1024
QUIZ_MIME = {"html": ("text/html",), "js": ("text/javascript", "application/javascript"),
             "css": ("text/css",), "json": ("application/json",)}


def quiz_address(raw, origin=None, kind="html"):
    import re
    from urllib.parse import parse_qsl, unquote, urlunsplit
    u = media_url(raw)
    if (u.scheme != "https" or (origin and u.hostname != origin)
            or not re.fullmatch(r"[a-z0-9.-]+", u.hostname)
            or u.fragment or len(raw) > 2048):
        raise ValueError
    path = unquote(u.path, errors="strict")
    if (any(c in path for c in ("%", "\\", "?", "#", ";", "@", ":"))
            or any(c in (".", "..") for c in path.split("/"))
            or any(not c.isprintable() for c in path)
            or re.search(r"(?i)(?:^|[./_-])(?:auth|oauth|sign[-_]?in|login|logout|verify|reset|"
                         r"purchase|payment|checkout|order|invite|delete|confirm|submit|upload|"
                         r"send|vote|register|admin|console|account|preview|private|api)(?:[./_-]|$)", path)):
        raise ValueError
    if kind != "html" and not path.lower().endswith(("."+kind, ".mjs" if kind == "js" else "."+kind)):
        raise ValueError
    if u.query:
        values = parse_qsl(u.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
        for key, value in values:
            if key in ("page", "p", "step", "id") and re.fullmatch(r"[0-9]{1,4}", value):
                continue
            if key in ("lang", "language", "v") and re.fullmatch(r"[\w.-]{1,16}", value):
                continue
            raise ValueError
    return urlunsplit((u.scheme, u.hostname, u.path or "/", u.query, ""))


def quiz_links(html):
    from html.parser import HTMLParser

    class Links(HTMLParser):
        def __init__(self):
            super().__init__()
            self.links = []
            self.anchor = None

        def add(self, kind, raw):
            if raw and len(self.links) < 48:
                self.links.append((kind, raw))

        def handle_starttag(self, tag, attrs):
            a = dict(attrs)
            rel = (a.get("rel") or "").lower().split()
            if tag == "script":
                self.add("js", a.get("src"))
            if tag == "link":
                if "stylesheet" in rel:
                    self.add("css", a.get("href"))
                elif "modulepreload" in rel:
                    self.add("js", a.get("href"))
                elif "preload" in rel and a.get("as") == "fetch":
                    self.add("json", a.get("href"))
                elif "next" in rel:
                    self.add("html", a.get("href"))
            if tag == "a" and a.get("href") and "download" not in a:
                self.anchor = [a["href"], ""]

        def handle_data(self, data):
            if self.anchor:
                self.anchor[1] += data[:48]

        def handle_endtag(self, tag):
            if tag == "a" and self.anchor:
                href, label = self.anchor
                self.anchor = None
                if "".join(label.lower().split()) in (
                        "下一题", "下一页", "下一步", "开始测试", "开始答题",
                        "next", "nextpage", "nextquestion", "startquiz",
                        "查看结果", "显示结果", "查看报告", "查看测试结果",
                        "seeresults", "showresults", "viewresults"):
                    self.add("html", href)

    parser = Links()
    parser.feed(html)
    parser.close()
    return parser.links


def quiz_snapshot(raw, fetch=public_get):
    from urllib.parse import urljoin
    first = quiz_address(raw)
    host = media_url(first).hostname
    start = time.monotonic()
    remaining = QUIZ_BYTES
    items = {}
    seen = set()
    todo = [("html", first)]
    while todo and len(seen) < 48 and remaining > 0:
        kind, url = todo.pop(0)
        if url in seen:
            continue
        seen.add(url)
        if time.monotonic() - start > 18:
            raise TimeoutError
        try:
            text = fetch(url, min(remaining, 2 * 1024 * 1024), quiz_type=kind)
            remaining -= len(text)
            body = text.decode("utf-8-sig")
            if kind == "html":
                for subkind, ref in quiz_links(body):
                    try:
                        link = quiz_address(urljoin(url, ref), host, subkind)
                    except ValueError:
                        continue
                    if link not in seen and len(todo) < 48:
                        todo.append((subkind, link))
            items[url] = [kind, body]
        except (ValueError, OSError):
            if url == first:
                raise
    return {"start": first, "files": items}


if __name__ == "__main__" and sys.argv[1:] == ["--public-quiz"]:
    # Keep DNS, slow responses and HTML parsing inside a bounded process.
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (224*MIB,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (5, 6))
    try:
        url = json.loads(sys.stdin.buffer.read(24*1024))
        data = json.dumps(quiz_snapshot(url), ensure_ascii=False, separators=(",", ":")).encode()
        if len(data) > 2 * QUIZ_BYTES:
            raise MediaTooLarge
    except MediaTooLarge:
        sys.exit(3)
    except TimeoutError:
        sys.exit(4)
    except Exception:
        sys.exit(2)
    sys.stdout.buffer.write(data)
    sys.exit(0)


async def quiz_packet(raw):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", __file__, "--public-quiz", env={}, cwd="/tmp",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(22):
            data, _ = await proc.communicate(json.dumps(raw).encode())
        if proc.returncode == 3:
            raise MediaTooLarge
        if proc.returncode == 4:
            raise TimeoutError
        if proc.returncode or not (0 < len(data) <= 2 * QUIZ_BYTES):
            raise ValueError
        return data
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def quiz_line(reader, timeout):
    line = await asyncio.wait_for(reader.readline(), timeout)
    if not line or len(line) > 24 * 1024 or not line.endswith(b"\n"):
        raise ValueError
    return line


def quiz_image(data):
    """Only accept a single browser viewport. No paths, redirects or attachments."""
    import io
    import zlib
    from PIL import Image
    if not data.endswith(b"\0\0\0\0IEND" + struct.pack(">I", zlib.crc32(b"IEND"))):
        return False
    if not data.startswith(b"\x89PNG\r\n\x1a\n") or data[16:24] != struct.pack(">II", 1280, 720):
        return False
    try:
        source = io.BytesIO(data)
        with Image.open(source, formats=("PNG",)) as im:
            if im.size != (1280, 720) or im.mode not in ("RGB", "RGBA") or im.is_animated:
                return False
            im.verify()
            if source.tell() + 4 != len(data):
                return False
        with Image.open(io.BytesIO(data), formats=("PNG",)) as im:
            im.load()
            return not im.text
    except (ValueError, SyntaxError, OSError, zlib.error, Image.DecompressionBombError):
        return False


async def relay_result(meta, incoming, writer):
    if not isinstance(meta, dict) or set(meta) != {"title", "size"}:
        raise ValueError
    title, size = meta["title"], meta["size"]
    if not (isinstance(title, str) and 0 < len(title) <= 80 and title.isprintable()
            and type(size) is int and 0 < size <= QUIZ_SHOT):
        raise ValueError
    data = await asyncio.wait_for(incoming.readexactly(size), 4)
    if not await asyncio.to_thread(quiz_image, data):
        writer.write(b'{"end":"screenshot"}\n')
    else:
        writer.write(json.dumps({"result": meta}).encode() + b"\n")
        writer.write(data)
    await writer.drain()


async def quiz_exchange(reader, writer):
    raw = json.loads(await quiz_line(reader, 4))
    if not isinstance(raw, str):
        raise ValueError
    # Bound even stalled resolvers and responses. No later request is
    # accepted from the renderer. A validated screenshot terminates the exchange.
    incoming, outgoing = await asyncio.open_unix_connection(QUIZ_SOCKET)
    try:
        data = await quiz_packet(raw)
        outgoing.write(struct.pack(">I", len(data)) + data)
        await outgoing.drain()
        while True:
            line = await quiz_line(incoming, 22)
            event = json.loads(line)
            if isinstance(event, dict) and set(event) == {"result"}:
                return await relay_result(event["result"], incoming, writer)
            if not isinstance(event, dict) or set(event) not in ({"end"}, {"applied"}, {"questions"}):
                raise ValueError
            writer.write(line)
            await writer.drain()
            if "end" in event:
                return
            if "questions" in event:
                outgoing.write(await quiz_line(reader, 48))
                await outgoing.drain()
    finally:
        outgoing.close()


async def send_quiz(reader, writer):
    try:
        async with asyncio.timeout(.35):
            await QUIZ_SLOTS.acquire()
    except TimeoutError:
        status = "busy"
    else:
        try:
            await asyncio.wait_for(quiz_exchange(reader, writer), 240)
            return
        except TimeoutError:
            status = "timeout"
        except MediaTooLarge:
            status = "size"
        except ValueError:
            status = "unavailable"
        except Exception:
            status = "offline"
        finally:
            QUIZ_SLOTS.release()
    writer.write(json.dumps({"end": status}).encode() + b"\n")
    await writer.drain()


# Anonymous web reader. The renderer has no network interface. Every connection
# is independently pinned by public_get in a disposable, empty-environment
# child. Never forward a browser's cookies, headers, referrer or arbitrary body.
WEB_TABS = {}
WEB_BUDGET = 14 * MIB
WEB_RESOURCE = 2 * MIB
WEB_QUERIES = ("q", "query", "search", "keyword", "keywords", "s", "wd", "term", "text")
WEB_RESOURCE_TYPES = ("document", "script", "stylesheet", "data", "image")
WEB_JSON = "application/json"
WEB_FORM = "application/x-www-form-urlencoded"


def web_address(raw, origin=None, kind="document"):
    import re
    from urllib.parse import parse_qsl, unquote, urlunsplit
    u = media_url(raw)
    if (u.scheme != "https" or not re.fullmatch(r"[a-z0-9.-]+", u.hostname)
            or (origin and u.hostname != origin) or u.fragment or len(raw) > 2048
            or u.netloc.lower() not in (u.hostname, u.hostname + ":443")
            or kind not in (*WEB_RESOURCE_TYPES, "grade")):
        raise ValueError
    path = unquote(u.path or "/", errors="strict")
    if (any(c in path for c in ("%", "\\", "?", "#", ";", "@", ":"))
            or any(c in (".", "..") for c in path.split("/"))
            or any(not c.isprintable() for c in path)
            or re.search(r"(?i)(?:^|[./_-])(?:auth|authorize|oauth|sso|sign[-_]?(?:in|out|up)|log[-_]?(?:in|out)|"
                         r"verify|reset|purchase|pay(?:ment)?|cart|checkout|orders?|invite|delete|create|remove|"
                         r"unsubscribe|subscribe|follow|like|star|redeem|activate|confirm|upload|edit|save|send|"
                         r"vote|register|admin|console|account|profile|preview|private|secret|settings|dashboard|"
                         r"callback|webhook|credentials?|download|session|tokens?|password|authorize|graphql)(?:[./_-]|$)", path)
            or re.search(r"(?i)\.(?:mp[34]|m4a|aac|flac|wav|ogg|m3u8|zip|exe|dmg|pdf|docx?|xlsx?)$", path)):
        raise ValueError
    if kind == "grade":
        # Only dedicated quiz endpoints, no query, proxy or arbitrary form target.
        if (u.query or not re.fullmatch(
                r"/(?:[\w-]+/)*(?:(?:quiz|trivia|fun-test|quiz-submit|submit-quiz)(?:/(?:submit|grade|answer|finish|result))?)/?",
                path, re.I | re.ASCII)):
            raise ValueError
    elif re.search(r"(?i)(?:^|[./_-])(?:finish|submit|answer|add|post[-_]?(?:new|comment)|mutate|update|"
                   r"comment[-_]?(?:add|reply)|action|join|publish|invite|donate|check[-_]?in|unfollow|"
                   r"unlike|dispatch|destroy|toggle|cancel|approve|reject|accept|commit|refund|execute|"
                   r"start[-_]?(?:job|task)|revoke|reply|buy|sign|bind|unblock|dismiss|discard)(?:[./_-]|$)", path):
        raise ValueError
    if kind in ("script", "stylesheet", "image"):
        valid = {"script": (".js", ".mjs"), "stylesheet": (".css",),
                 "image": (".png", ".jpeg", ".jpg", ".webp", ".gif", ".avif")}
        if not path.lower().endswith(valid[kind]):
            raise ValueError
    if kind == "data":
        # Page-initiated fetch/XHR has no user gesture. Restrict it to recognizable
        # public data paths, never a generic RPC endpoint or tracking request.
        if (re.search(r"(?i)(?:^|[./_-])(?:analytics|tracking|track|telemetry|stats|collect|beacon|report|metrics|logs?|ping|music)(?:[./_-]|$)", path)
                or not re.search(r"(?i)\.json$|/(?:list|index|search|filter|data|docs?|feeds?|public|contents?|"
                                 r"posts?|articles?|items?|entries|results?|questions?|quiz|topics?|categories|tags?|products?|pages?)(?:/[\w.-]+)*/?$", path)):
            raise ValueError
    seen = set()
    for name, value in parse_qsl(u.query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=12):
        key = name.lower()
        if key in seen or not re.fullmatch(r"[a-z][\w-]{0,28}", key, re.ASCII):
            raise ValueError
        seen.add(key)
        if key in WEB_QUERIES:
            if not public_term(value):
                raise ValueError
        elif key in ("page", "p", "id", "step", "start", "offset", "limit", "size", "per_page", "year", "month", "count"):
            if not re.fullmatch(r"[0-9]{1,10}", value):
                raise ValueError
        elif key in ("lang", "language", "locale", "v", "ver", "version", "type", "format", "sort", "order",
                     "filter", "tag", "category", "cat", "topic", "tab", "section", "view", "from", "theme",
                     "series", "date", "mode", "dir", "owner", "path", "branch"):
            if not re.fullmatch(r"[\w .,+-]{1,64}", value):
                raise ValueError
        else:
            raise ValueError
    return urlunsplit(("https", u.hostname, u.path or "/", u.query, ""))


def public_term(text):
    import re
    return (isinstance(text, str) and text == text.strip() and bool(text)
            and bool(re.fullmatch(r"[\w .,+#'‘’“”《》、·-]{1,80}", text))
            and not re.search(r"(?i)(?:\d[ -]*){7}|[a-z\d_-]{32}|密码|口令|验证码|私钥|密钥|账号|群号|"
                              r"access[_ -]?key|bearer|secret|password|cookie|token|sk-", text))


def feed_page(data, url, *, digest=False):
    """Convert public RSS/Atom (including RSSHub) or JSON Feed into inert text and links."""
    import html
    import re
    import xml.etree.ElementTree as XML
    from html.parser import HTMLParser
    from urllib.parse import urljoin, urldefrag

    class Text(HTMLParser):
        def __init__(self):
            super().__init__()
            self.parts = []
            self.skip = 0

        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style", "iframe", "form", "object"):
                self.skip += 1

        def handle_endtag(self, tag):
            if tag in ("script", "style", "iframe", "form", "object") and self.skip:
                self.skip -= 1

        def handle_data(self, chunk):
            if not self.skip:
                self.parts.append(chunk)

    def plain(s, n):
        if not isinstance(s, str):
            return ""
        t = Text()
        t.feed(s[:16384])
        t.close()
        return html.escape(" ".join(" ".join(t.parts).split())[:n])

    body = data.decode("utf-8-sig")
    items = []
    if body.lstrip().startswith("{"):
        obj = json.loads(body)
        if not (isinstance(obj, dict) and isinstance(obj.get("items"), list)
                and "jsonfeed.org/version/" in str(obj.get("version", ""))):
            raise ValueError
        title = obj.get("title")
        for e in obj["items"][:100]:
            if isinstance(e, dict):
                items.append((e.get("title"), e.get("url"), e.get("date_published"),
                              e.get("summary") or e.get("content_text") or e.get("content_html")))
    else:
        if re.search(r"<!\s*(?:DOCTYPE|ENTITY)|\x00", body, re.I):
            raise ValueError
        doc = XML.fromstring(body)
        local = lambda e: e.tag.rsplit("}", 1)[-1].lower()
        if local(doc) not in ("feed", "rss", "rdf"):
            raise ValueError

        def find(el, *labels):
            for k in labels:
                for child in el:
                    if local(child) == k:
                        if k == "link" and child.get("rel", "alternate") not in ("alternate", ""):
                            continue
                        return child.get("href") if k == "link" and child.get("href") else "".join(child.itertext())
            return ""

        channel = next((x for x in doc if local(x) == "channel"), doc)
        title = find(channel, "title")
        for e in (doc if local(doc) == "rdf" else channel):
            if local(e) in ("entry", "item"):
                items.append((find(e, "title"), find(e, "link"), find(e, "pubdate", "published", "updated"),
                              find(e, "description", "summary", "content", "encoded")))
                if len(items) >= 100:
                    break
    if digest:
        # A named subscription is a text-only capability. Neither source,
        # navigation links nor markup go into QQ, the browser or a model.
        import unicodedata

        def snippet(text, size):
            clean = unicodedata.normalize("NFKC", html.unescape(plain(text, 1024)))
            clean = "".join(c for c in clean if not unicodedata.category(c).startswith("C"))
            clean = re.sub(re.escape(url), "", clean, flags=re.I)
            clean = re.sub(r"(?i)(?:\b[a-z][\w+.-]*:)?//\S+|\bwww\.\S+|\[cq:[^\]]*\]", "", clean)
            clean = " ".join(clean.replace("⚙", "").split())
            # Drop a whole field containing contact details, even when the
            # sensitive portion would be beyond the preview cutoff.
            if re.search(r"(?i)(?:\d[ -]*){7}|@|密码|口令|验证码|密钥|私钥|凭据|群号|手机号|"
                         r"聊天记录|bearer|token|secret|password|cookie|access[ _-]?key|sk-|"
                         r"[a-z0-9_-]{31,}|[<>\\]|://|www\.", clean):
                return ""
            return clean[:size].rstrip() + ("…" if len(clean) > size else "")

        entries = []
        for name, _, date, desc in items:
            text, note = snippet(name, 100), snippet(desc, 120)
            if text or note:
                entries.append(dict(title=text or note, summary=note if text and note != text else ""))
            if len(entries) == 3:
                break
        return dict(entries=entries)
    caption = plain(title, 150) or "公开订阅"
    out = [f"<!doctype html><meta charset=utf-8><title>{caption}</title>",
           "<style>body{font:18px/1.65 sans-serif;max-width:52em;margin:2em auto}article{border-top:1px solid #ddd}a{color:#1457ba}h2{margin-bottom:0}</style>",
           f"<main><h1>{caption}</h1><p>公开订阅 · 按源顺序，最多展示前 100 项</p>"]
    for name, link, date, desc in items:
        label = plain(name, 160) or "无标题"
        if isinstance(link, str) and link:
            try:
                href = web_address(urldefrag(urljoin(url, link.strip()))[0])
                label = f'<a href="{html.escape(href, quote=True)}">{label}</a>'
            except ValueError:
                pass
        out.append(f"<article><h2>{label}</h2><time>{plain(date, 50)}</time><p>{plain(desc, 640)}</p></article>")
    if not items:
        out.append("<p>当前没有公开条目。</p>")
    return "".join(out + ["</main>"]).encode()


def public_content(mime, data, kind, url):
    if kind == "subscription":
        return "digest", json.dumps(feed_page(data, url, digest=True), ensure_ascii=False).encode()
    if kind == "document" and mime in (
            "application/rss+xml", "application/atom+xml", "text/xml", "application/xml",
            "application/feed+json", WEB_JSON):
        return "feed", feed_page(data, url)
    accepted = {"document": ("text/html", "application/xhtml+xml", "text/plain"),
                "data": (WEB_JSON, "text/plain", "text/html", "text/x-component"),
                "script": QUIZ_MIME["js"], "stylesheet": QUIZ_MIME["css"],
                "image": ("image/png", "image/jpeg", "image/webp", "image/gif", "image/avif"),
                "grade": ("text/html", WEB_JSON)}
    if mime not in accepted[kind]:
        raise ValueError
    if kind != "image":
        data.decode("utf-8-sig")
    return mime, data


def feed_target(kind, address):
    """Only fixed-origin RSSHub routes. Never accept transform, proxy or user-defined hosts."""
    import re
    if not isinstance(address, str) or not 0 < len(address) <= 2048:
        raise ValueError
    if kind == "rss":
        url = web_address(address)
        host = media_url(url).hostname
        if "." not in host or host.replace(".", "").isdigit():
            raise ValueError
        return url
    if kind == "rsshub" and re.fullmatch(
            r"/(?:bilibili/(?:user/(?:article|dynamic|video)/[1-9][0-9]*|bangumi/media/[1-9][0-9]*|"
            r"ranking(?:/[0-9]+)?|hot-search)|v2ex/(?:topics/(?:latest|hot)|tab/[a-z]+)|"
            r"github/(?:issue|pull)/[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_][A-Za-z0-9._-]*|"
            r"hackernews(?:/(?:best|newest|ask|show|jobs))?)", address):
        return address
    raise ValueError


def subscription_digest(kind, address):
    import http.client
    target = feed_target(kind, address)
    if kind == "rsshub":
        conn = http.client.HTTPConnection("rsshub", 1200, timeout=10)
        try:
            conn.request("GET", target, headers={"Accept-Encoding": "identity", "Connection": "close"})
            with conn.getresponse() as response:
                if response.status != 200 or response.getheader("Content-Encoding", "identity") != "identity":
                    raise ValueError
                raw = response.read(WEB_RESOURCE + 1)
                if len(raw) > WEB_RESOURCE:
                    raise MediaTooLarge
                return feed_page(raw, target, digest=True)
        finally:
            conn.close()
    for _ in range(5):
        mime, data = public_get(target, WEB_RESOURCE, web_kind="subscription")
        if mime == "digest":
            return json.loads(data)
        if mime != "redirect":
            raise ValueError
        target = web_address(data.decode(), media_url(target).hostname)
    raise ValueError


if __name__ == "__main__" and sys.argv[1:] == ["--subscription"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (224 * MIB,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
    try:
        target = json.loads(sys.stdin.buffer.read(16384))
        digest = subscription_digest(**target)
        sys.stdout.buffer.write(json.dumps(digest, ensure_ascii=False).encode())
    except Exception:
        sys.exit(2)
    sys.exit(0)


FEED_PREVIEW = Path("/feed-ipc/preview.sock")
FEED_READER = Path("/ipc/public-feed.sock")
FEED_SLOTS = asyncio.Semaphore(3)


async def feed_packet(line):
    packet = json.loads(line)
    if not isinstance(packet, dict) or set(packet) != {"kind", "address", "read"} or type(packet["read"]) is not bool:
        raise ValueError
    target = dict(kind=packet["kind"], address=packet["address"])
    try:
        feed_target(**target)
    except ValueError:
        return {"error": "address"}
    if not packet["read"]:
        return {"ok": True}
    if FEED_SLOTS.locked():
        return {"error": "busy"}
    async with FEED_SLOTS:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", __file__, "--subscription", env={}, cwd="/tmp",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            data, _ = await asyncio.wait_for(proc.communicate(json.dumps(target).encode()), 13)
            if proc.returncode or not 0 < len(data) <= 8192:
                return {"error": "unavailable"}
            return json.loads(data)
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()


async def serve_feed(reader, writer):
    """Stateless public URL reader. No access to the subscription book.

    Only the core bot can mount the private read endpoint as a client. It
    resolves names and validates the audience in named_feed before and after
    fetching. The other endpoint is reserved for authenticated admin previews.
    Neither accepts a subscriber name, QQ account or delivery destination.
    """
    try:
        try:
            import socket
            sock = writer.get_extra_info("socket")
            if (sock is None or sock.family != socket.AF_UNIX or
                    struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))[1] != os.getuid()):
                raise ValueError
            line = await asyncio.wait_for(reader.readline(), 3)
            if len(line) > 16384:
                raise ValueError
            result = await feed_packet(line)
        except Exception:
            result = {"error": "unavailable"}
        writer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")
        await asyncio.wait_for(writer.drain(), 2)
    finally:
        writer.close()


if __name__ == "__main__" and sys.argv[1:] == ["--web-request"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (224 * MIB,) * 2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
    try:
        url, kind, budget, body = json.loads(sys.stdin.buffer.read(48 * 1024))
        answer = None if body is None else (body[0], body[1].encode())
        mime, raw = public_get(web_address(url, kind=kind), min(WEB_RESOURCE, budget), web_kind=kind, answer=answer)
        if len(raw) > min(WEB_RESOURCE, budget):
            raise MediaTooLarge
    except MediaTooLarge:
        sys.exit(3)
    except TimeoutError:
        sys.exit(4)
    except Exception:
        sys.exit(2)
    sys.stdout.buffer.write(mime.encode() + b"\n" + raw)
    sys.exit(0)


async def web_fetch(url, kind, limit, answer):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-B", __file__, "--web-request", env={}, cwd="/tmp",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        async with asyncio.timeout(12):
            packet = json.dumps([url, kind, limit, answer], ensure_ascii=False).encode()
            if len(packet) > 48 * 1024:
                raise ValueError
            data, _ = await proc.communicate(packet)
        if proc.returncode == 3:
            raise MediaTooLarge
        if proc.returncode == 4:
            raise TimeoutError
        typ, sep, body = data.partition(b"\n")
        if proc.returncode or not sep or not 0 < len(body) <= min(limit, WEB_RESOURCE):
            raise ValueError
        return typ.decode(), body
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


def web_options(data):
    import re
    if not isinstance(data, dict) or set(data) != {
            "op", "key", "binding", "url", "paper", "count", "submit", "shot", "source", "rss", "query", "idle"}:
        raise ValueError
    if (data["op"] not in ("open", "resume", "close", "quiz")
            or not re.fullmatch("[a-f0-9]{32}", data["key"])
            or not re.fullmatch("[a-f0-9]{32}", data["binding"]) or data["key"] == data["binding"]
            or data["paper"] not in ("auto", "A", "B", "endless")
            or type(data["count"]) is not int or not 0 <= data["count"] < 2**63
            or type(data["idle"]) is not int or not 1 <= data["idle"] <= 15
            or not all(type(data[k]) is bool for k in ("submit", "shot", "source", "rss"))
            or (data["query"] != "" and not public_term(data["query"]))):
        raise ValueError
    if data["op"] == "quiz":
        if data["query"] or data["source"] or data["rss"]:
            raise ValueError
    elif data["submit"] or data["paper"] != "auto" or data["count"]:
        raise ValueError
    if data["op"] in ("open", "quiz"):
        data["url"] = web_address(data["url"])
    elif data["url"] != "":
        raise ValueError
    return data


def quiz_values(questions, picked):
    """Derive wire values only from the choices accepted by the QQ process."""
    import re
    if not isinstance(picked, list) or not questions or len(questions) != len(picked):
        raise ValueError
    result = []
    for question, row in zip(questions, picked):
        kind = question["kind"]
        n = len(question["options"])
        if not isinstance(row, list) or not row:
            raise ValueError
        if kind in ("text", "blanks"):
            if (len(row) != (1 if kind == "text" else n)
                    or not all(isinstance(x, str) and re.fullmatch(r"[\w ，。！？、：；“”‘’（）…—,.!?'’-]{1,80}", x)
                               and x.strip() and not re.search(r"(?:\d[ -]*){7}|密码|口令|验证码", x) for x in row)):
                raise ValueError
            result.append((row, "literal"))
        else:
            if (kind not in ("one", "many", "select", "match")
                    or not all(type(i) is int and 1 <= i <= n for i in row)
                    or len(set(row)) != len(row)
                    or (kind == "match" and len(row) != n)
                    or (kind in ("one", "select") and len(row) != 1)):
                raise ValueError
            result.append((sorted(row) if kind == "many" else row, "index"))
    return result


def approved_rows(rows, values):
    if not isinstance(rows, list) or len(rows) != len(values):
        return False
    for row, (items, kind) in zip(rows, values):
        actual = row if isinstance(row, list) else [row]
        variants = [items]
        if kind == "index":
            variants.append([str(n) for n in items])
            if max(items) <= 26:
                variants.append([chr(64+n) for n in items])
        if not any(actual == v and all(type(x) is type(y) for x, y in zip(actual, v)) for v in variants):
            return False
    return True


def strict_json(raw):
    def unique(pairs):
        d = dict(pairs)
        if len(d) != len(pairs):
            raise ValueError
        return d
    return json.loads(raw, object_pairs_hook=unique)


class WebTurn:
    """One turn. GETs do not confer write permission. Commit gates are single use."""

    def __init__(self, options, fetch=web_fetch):
        self.opts = web_options(options)
        self.fetch = fetch
        self.quiz = options["op"] == "quiz"
        self.mode = options["paper"]
        self.count = options["count"]
        self.key = options["key"]
        self.host = media_url(options["url"]).hostname if options["url"] else None
        self.link = None
        self.keywords = {options["query"]} if options["query"] else set()
        self.questions = None
        self.pending = None
        self.applied = []
        self.chosen = False
        self.attempted = False
        self.finish = False
        self.graded = False
        self.turns = 0
        self.series = None
        self.ticket = None
        self.post_url = None
        self.answering = False
        self.requests = 0
        self.remaining = WEB_BUDGET
        self.awaiting_link = False
        self.done = False
        self.queries(options["url"])
        self.binding = options["binding"]
        for k, (_, expiry, _, _) in list(WEB_TABS.items()):
            if expiry <= time.monotonic():
                WEB_TABS.pop(k, None)
        if self.key in WEB_TABS and WEB_TABS[self.key][3] != self.binding:
            raise ValueError
        if options["op"] == "resume" and self.key in WEB_TABS:
            self.host, _, old_queries, _ = WEB_TABS.pop(self.key)
            self.keywords.update(old_queries)
        else:
            WEB_TABS.pop(self.key, None)

    def queries(self, url):
        from urllib.parse import parse_qsl
        if url:
            self.keywords.update(v for k, v in parse_qsl(media_url(url).query) if k.lower() in WEB_QUERIES)

    def keep(self):
        if self.host and self.done and not self.quiz:
            while len(WEB_TABS) >= 8:
                WEB_TABS.pop(next(iter(WEB_TABS)))
            WEB_TABS[self.key] = (self.host, time.monotonic() + self.opts["idle"] * 60,
                                  tuple(sorted(self.keywords)[-16:]), self.binding)

    def stage(self, mime, text):
        """Reject extra fields. Re-encode validated input instead of forwarding request bytes."""
        import re
        from urllib.parse import parse_qsl, urlencode
        if (not self.quiz or not self.opts["submit"] or self.finish or self.attempted
                or self.pending is not None or not isinstance(text, str) or len(text) > 12288):
            raise ValueError
        if mime == WEB_FORM and self.mode != "endless":
            fields = parse_qsl(text, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=128)
            obj = dict(fields)
            if len(obj) != len(fields) or not self.applied:
                raise ValueError
            names = set(obj) & {"name", "nickname", "nick"}
            if len(names) != 1 or obj[names.pop()] != "Cirno":
                raise ValueError
            keys = [k for k in obj if k not in ("name", "nickname", "nick")]
            if (not all(re.fullmatch(r"(?:q|answer|question)[_-]?\d{1,4}", k, re.I) for k in keys)
                    or not approved_rows([obj[k] for k in keys], self.applied)):
                raise ValueError
            return "finish", urlencode(fields)
        if mime != WEB_JSON:
            raise ValueError
        obj = strict_json(text)
        if not isinstance(obj, dict):
            raise ValueError
        action = obj.get("action", "finish")
        paper = obj.get("paper")
        if self.mode == "endless":
            if not self.count or not isinstance(paper, str) or not re.fullmatch(
                    r"endless(?:[-_][a-z0-9]{1,16}){0,14}", paper):
                raise ValueError
            if action == "start":
                if self.series or self.applied or set(obj) != {"paper", "action"}:
                    raise ValueError
            elif self.series != paper or self.ticket is None or obj.get("token") != self.ticket:
                raise ValueError
            elif action == "answer":
                if (set(obj) != {"paper", "action", "answer", "token"}
                        or self.turns >= self.count or len(self.applied) != self.turns + 1
                        or not approved_rows([obj["answer"]], self.applied[-1:])):
                    raise ValueError
            elif action == "finish":
                if (set(obj) != {"paper", "action", "name", "token"} or obj["name"] != "Cirno"
                        or self.turns != self.count or len(self.applied) != self.count):
                    raise ValueError
            else:
                raise ValueError
        else:
            name = "nickname" if "nickname" in obj else "name"
            fields = {name, "answers"}
            if (set(obj) not in (fields, fields | {"paper"}) or obj.get(name) != "Cirno"
                    or not self.applied or not approved_rows(obj["answers"], self.applied)
                    or ("paper" in obj and (self.mode not in ("A", "B") or paper != self.mode))):
                raise ValueError
        return action, json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    def receipt(self, stage, body, mime, data):
        import re
        obj = strict_json(data) if mime == WEB_JSON else None
        if stage == "finish":
            self.finish = True
            if isinstance(obj, dict) and not obj.get("error") and obj.get("success") is not False:
                if self.mode == "endless":
                    self.graded = ("standing" in obj or obj.get("answered") == self.turns or obj.get("success") is True)
                else:
                    self.graded = any(type(obj.get(k)) in (int, float) for k in ("score", "points")) or obj.get("success") is True
            # HTML forms need a visible new result too.
            return
        if not isinstance(obj, dict):
            raise ValueError
        turn = obj if stage == "start" else obj.get("turn")
        index = self.turns + int(stage == "answer")
        if (not isinstance(turn, dict) or turn.get("id") != strict_json(body)["paper"]
                or not isinstance(turn.get("token"), str) or not re.fullmatch(r"[\w.~-]{1,6144}", turn["token"], re.ASCII)
                or turn.get("answered") != index or not isinstance(turn.get("question"), dict)):
            raise ValueError
        self.turns, self.series, self.ticket = index, turn["id"], turn["token"]
        self.attempted = False

    async def resource(self, req, gate):
        from urllib.parse import parse_qsl
        if not self.host or self.done and self.quiz or self.requests >= 96 or self.remaining <= 0:
            raise MediaTooLarge
        self.requests += 1
        kind = req["kind"]
        answer = None
        if kind == "grade":
            if set(req) != {"kind", "url", "mime", "body"}:
                raise ValueError
            url = web_address(req["url"], self.host, kind)
            if self.post_url and url != self.post_url:
                raise ValueError
            stage, body = self.stage(req["mime"], req["body"])
            self.post_url = url
            self.attempted = True
            await gate(stage)
            answer = (req["mime"], body)
        else:
            if kind not in WEB_RESOURCE_TYPES or set(req) != {"kind", "url"}:
                raise ValueError
            url = web_address(req["url"], kind=kind)
            if kind == "document" and self.link and url == self.link:
                next_host = media_url(url).hostname
                if next_host != self.host and (self.quiz or self.keywords or self.opts["query"]):
                    raise ValueError
                self.host, self.link = next_host, None
                self.queries(url)
            if media_url(url).hostname != self.host:
                raise ValueError
            if any(k.lower() in WEB_QUERIES and v not in self.keywords for k, v in parse_qsl(media_url(url).query)):
                raise ValueError
            # Even choosing between two preloaded links could signal an
            # answer. After the first question only the grade channel may exit.
            if self.quiz and self.answering:
                raise ValueError
        mime, data = await self.fetch(url, kind, self.remaining, answer)
        self.remaining -= len(data)
        if kind == "grade":
            self.receipt(stage, body, mime, data)
        return mime, data

    async def decide(self, event, ask):
        if self.done or self.finish:
            raise ValueError
        if not self.quiz:
            if self.awaiting_link and set(event) == {"follow"}:
                self.awaiting_link = False
                self.link = web_address(event["follow"])
                return None
            if self.awaiting_link or set(event) != {"view"}:
                raise ValueError
            view = event["view"]
            if (not isinstance(view, dict) or not isinstance(view.get("controls"), list)
                    or not set(view) <= {"title","text","controls","truncated","source","headlines"}
                    or any(set(c) != {"kind","label"} for c in view["controls"])):
                raise ValueError
            reply = await ask({"view": view})
            if type(reply) is not int or not 0 <= reply <= len(view["controls"]):
                raise ValueError
            self.done = reply == 0
            self.link = None
            self.awaiting_link = bool(reply and view["controls"][reply - 1]["kind"] == "link")
            return reply
        if set(event) == {"modes"} and not self.chosen and not self.answering:
            modes = event["modes"]
            if not isinstance(modes, list) or not modes or any(m not in ("A", "B", "endless") for m in modes):
                raise ValueError
            mode = await ask(event)
            if mode not in modes or self.mode not in ("auto", mode):
                raise ValueError
            self.mode, self.chosen = mode, True
            return mode
        if set(event) == {"questions"} and self.pending is None:
            if (self.mode == "endless" and (not self.series or self.turns >= self.count
                    or len(event["questions"]) != 1 or self.turns != len(self.applied))):
                raise ValueError
            self.answering = True
            picked = await ask(event)
            self.pending = quiz_values(event["questions"], picked)
            return picked
        if event == {"applied": True} and self.pending is not None:
            self.applied.extend(self.pending)
            self.pending = None
            await ask(event, False)
            return None
        raise ValueError


async def web_exchange(reader, writer, fetch=web_fetch):
    opts = json.loads(await quiz_line(reader, 4))
    turn = WebTurn(opts, fetch)

    async def notify(value, reply=True):
        line = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        if len(line) >= 24 * 1024:
            raise MediaTooLarge
        writer.write(line)
        await writer.drain()
        if reply:
            return json.loads(await quiz_line(reader, 46))

    async def gate(stage):
        # Validate the exact same-site destination and progress against the
        # active QQ turn without forwarding a ticket or any user text.
        if await notify({"authorize": {"stage": stage, "url":turn.post_url,
                                       "answers":len(turn.applied)}}) is not True:
            raise ValueError

    if opts["op"] == "resume" and not turn.host:
        return await notify({"end": "expired"}, False)
    incoming, outgoing = await asyncio.open_unix_connection(QUIZ_SOCKET, limit=100 * 1024)
    try:
        body = json.dumps({"web": opts}, ensure_ascii=False, separators=(",", ":")).encode()
        outgoing.write(struct.pack(">I", len(body)) + body)
        await outgoing.drain()
        while True:
            line = await asyncio.wait_for(incoming.readline(), 32)
            if not line or len(line) > 96 * 1024:
                raise ValueError
            event = json.loads(line)
            if not isinstance(event, dict):
                raise ValueError
            if set(event) == {"resource"}:
                req = event["resource"]
                try:
                    mime, raw = await turn.resource(req, gate)
                except MediaTooLarge:
                    mime, raw = "size", b""
                except TimeoutError:
                    mime, raw = "timeout", b""
                except (KeyError, ValueError, IndexError, TypeError, OSError):
                    mime, raw = "blocked", b""
                else:
                    if req["kind"] == "grade":
                        state = ("graded" if turn.graded else "sent") if turn.finish else (
                            "progress" if turn.turns else "started")
                        await notify({"receipt": state}, False)
                data = mime.encode() + b"\n" + raw
                outgoing.write(struct.pack(">I", len(data)) + data)
            elif set(event) == {"grade_text"}:
                if (not turn.quiz or opts["shot"] or not turn.applied or turn.pending is not None
                        or not isinstance(event["grade_text"], str) or not 0 < len(event["grade_text"]) <= 80):
                    raise ValueError
                return await notify(event, False)
            elif set(event) == {"result"}:
                if not opts["shot"] or await notify({"capture":turn.binding}) is not True:
                    raise ValueError
                if turn.quiz:
                    if not turn.applied or turn.pending is not None:
                        raise ValueError
                elif not turn.done:
                    raise ValueError
                await relay_result(event["result"], incoming, writer)
                turn.keep()
                return
            elif set(event) == {"end"}:
                if event["end"] == "read" and turn.done:
                    turn.keep()
                return await notify(event, False)
            else:
                response = await turn.decide(event, notify)
                if response is not None:
                    outgoing.write(json.dumps(response, ensure_ascii=False).encode() + b"\n")
            await outgoing.drain()
    finally:
        outgoing.close()


async def send_web(reader, writer):
    try:
        async with asyncio.timeout(.5):
            await QUIZ_SLOTS.acquire()
    except TimeoutError:
        status = "busy"
    else:
        try:
            await asyncio.wait_for(web_exchange(reader, writer), 240)
            return
        except TimeoutError:
            status = "timeout"
        except MediaTooLarge:
            status = "size"
        except (ValueError, TypeError, KeyError):
            status = "unavailable"
        except Exception:
            status = "offline"
        finally:
            QUIZ_SLOTS.release()
    writer.write(json.dumps({"end": status}).encode() + b"\n")
    await writer.drain()


# This short-lived reader has no logged-in client, no write API and no journal socket.
BLOG_FILE = Path("/settings/public-blog.json")
BLOG_SLOTS = asyncio.Semaphore(3)
BLOG_TEXT_BUDGET = 12 * 1024  # Bound untrusted text added to a single model input.


def blog_config(values):
    import re
    if not isinstance(values, dict) or set(values) not in ({"host"}, {"host", "author", "tag", "label"}):
        raise ValueError
    if not all(isinstance(v, str) and v.isprintable() and v == v.strip() and v for v in values.values()):
        raise ValueError
    host = values["host"]
    if (len(host) > 253 or not re.fullmatch(
            r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or media_host(host, ("local", "localhost", "internal", "home.arpa"))
            or ("author" in values and (
                not re.fullmatch(r"[\w-]{1,64}", values["author"], re.ASCII)
                or max(len(values["tag"]), len(values["label"])) > 80))):
        raise ValueError
    return values


def blog_route(config, route):
    """Rebuild a same-site visitor URL from known fields. No previews or signed links."""
    import re
    from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit
    if route == "latest":
        if "author" not in config:
            raise ValueError
        route = "/moments?" + urlencode({"owner": config["author"], "tag": config["tag"]})
    if (not isinstance(route, str) or not route.startswith("/") or route.startswith("//")
            or len(route) > 2048 or "\\" in route or "#" in route
            or any(not ch.isprintable() or ch.isspace() for ch in route)):
        raise ValueError
    u = urlsplit(route)
    path = unquote(u.path.removesuffix("/"), errors="strict")
    if u.scheme or u.netloc or not re.fullmatch(r"/(?:moments|(?:archives|moments)/[\w-]{1,240})", path):
        raise ValueError
    query = {}
    for key, value in parse_qsl(u.query, keep_blank_values=True, strict_parsing=True, errors="strict", max_num_fields=4):
        if key in query or not value:
            raise ValueError
        if key == "language" and re.fullmatch(r"[a-zA-Z]{2,3}(?:-[a-zA-Z]{2,8})?", value):
            pass
        elif path != "/moments":
            raise ValueError
        elif key == "owner" and re.fullmatch(r"[\w-]{1,64}", value, re.ASCII):
            pass
        elif key == "tag" and re.fullmatch(r"[\w \-]{1,80}", value):
            pass
        elif key == "page" and re.fullmatch(r"[1-9][0-9]{0,3}", value, re.ASCII):
            pass
        else:
            raise ValueError
        query[key] = value
    return path, urlunsplit(("https", config["host"], quote(path), urlencode(query), ""))


def blog_items(config, path, payload, latest=False):
    """Read only rendered public article bodies, never page chrome or comments."""
    import re
    from datetime import datetime
    from html.parser import HTMLParser
    from urllib.parse import parse_qs, quote, urlsplit, urlunsplit

    class Reader(HTMLParser):
        voids = set("area base br col embed hr img input link meta param source track wbr".split())
        ignore = set("script style nav aside footer template noscript form button iframe svg object canvas audio video textarea".split())
        blocks = set("p div br hr section pre blockquote li h1 h2 h3 h4 h5 h6 tr figcaption".split())

        def __init__(self):
            super().__init__()
            self.stack = []
            self.opened = None
            self.items = []
            self.post = path.startswith("/archives/")

        def handle_starttag(self, tag, attrs):
            d = dict(attrs)
            names = (d.get("class") or "").split()
            parent = self.stack[-1][1] if self.stack else ""
            scope = parent
            article = self.opened
            style = "".join((d.get("style") or "").lower().split())
            if parent == "skip":
                pass
            elif ("hidden" in d or d.get("aria-hidden") == "true" or "inert" in d
                  or d.get("id") in ("comment", "comments") or any(n in names for n in ("hidden", "comments", "comment", "comment-list"))
                  or "display:none" in style or "visibility:hidden" in style):
                scope = "skip"
            elif tag == "main" and not parent:
                scope = "main"
            elif tag == "article" and parent == "main" and article is None:
                self.opened = dict(parts=[], title=[], author=[], tags=set(), key="", stamp="", body=False)
                scope = "article"
            elif (tag == "button" and parent == "article" and article is not None
                  and "moment-upvote-btn" in names):
                article["key"] = d.get("data-moment") or ""
                scope = "skip"
            elif tag in self.ignore or tag.startswith("halo-comment"):
                scope = "skip"
            elif article is not None:
                if parent == "article" and self.post and d.get("id") == "post-container":
                    scope = "post" if (d.get("data-ak-visibility") == "PUBLIC"
                                       and d.get("data-ak-slug") == path.split("/")[-1]) else "skip"
                elif parent == "post" and tag == "h1":
                    scope = "title"
                elif parent == "article" and not self.post and tag == "time" and not article["body"]:
                    article["stamp"] = d.get("datetime") or ""
                elif (parent == "article" and not self.post and not article["body"]
                      and tag in ("div", "h1") and {"truncate", "font-bold"}.issubset(names)):
                    scope = "author"
                elif ((parent == "post" and d.get("id") == "content" and "markdown-content" in names)
                      or (parent == "article" and not self.post and "moment-feed-content" in names)):
                    if article["body"]:
                        raise ValueError
                    article["body"] = True
                    scope = "body"
                elif tag == "a" and not self.post and "tag" in names and parent == "body":
                    scope = "skip"
                elif tag == "a" and not self.post and parent == "article" and article["body"]:
                    target = urlsplit(d.get("href") or "")
                    if target.path == "/moments" and not target.netloc:
                        article["tags"].update(parse_qs(target.query, max_num_fields=4).get("tag", []))
                if parent == "body" and tag in self.blocks:
                    article["parts"].append("\n")
            if tag not in self.voids:
                if len(self.stack) >= 200:
                    raise ValueError
                self.stack.append((tag, scope))

        def handle_endtag(self, tag):
            for i in range(len(self.stack)-1, -1, -1):
                if self.stack[i][0] == tag:
                    scope = self.stack[i][1]
                    if tag == "article" and self.opened is not None and scope == "article":
                        self.items.append(self.opened)
                        self.opened = None
                    elif self.opened and scope == "body" and tag in self.blocks:
                        self.opened["parts"].append("\n")
                    del self.stack[i:]
                    break

        def handle_data(self, data):
            if self.opened and self.stack:
                field = {"body": "parts", "title": "title", "author": "author"}.get(self.stack[-1][1])
                if field:
                    self.opened[field].append(data)

    reader = Reader()
    reader.feed(payload.decode("utf-8"))
    reader.close()
    found = []
    for item in reader.items:
        text = "\n".join(line for raw in "".join(item["parts"]).splitlines()
                         if (line := " ".join(raw.split())))
        if not item["body"] or not text:
            continue
        if reader.post:
            title = " ".join("".join(item["title"]).split())
            if not title:
                continue
            found.append(dict(title=title[:200], text=text, path=path))
            continue
        key = item["key"]
        if not re.fullmatch(r"[\w-]{1,240}", key) or path not in ("/moments", "/moments/" + key):
            continue
        if latest and (config["tag"] not in item["tags"]
                       or "".join(item["author"]).strip() != config["label"]
                       or not re.fullmatch(r"cirno-diary-\d{4}-\d{2}-\d{2}", key)):
            continue
        try:
            when = datetime.fromisoformat(item["stamp"].replace("Z", "+00:00"))
            if not when.tzinfo:
                continue
        except ValueError:
            continue
        found.append(dict(text=text, path="/moments/" + key, published=when.isoformat()))
    if latest and found:
        found = [max(found, key=lambda x: datetime.fromisoformat(x["published"]))]
    for row in found:
        row["source"] = urlunsplit(("https", config["host"], quote(row.pop("path")), "", ""))
    return found


def blog_read(config, routes):
    if not isinstance(routes, list) or not routes or "latest" in routes and routes != ["latest"]:
        raise ValueError
    if routes == ["latest"] and "author" not in config:
        return {"error": "links_only"}
    limit = BLOG_TEXT_BUDGET
    seen, rows = set(), []
    partial = False
    # Validate the complete batch before making the first network request.
    try:
        paths = dict.fromkeys(blog_route(config, route) for route in routes)
    except ValueError:
        return {"error": "denied"}
    for path, url in paths:
        if limit <= 0:
            partial = True
            break
        raw = public_get(url, 2*MIB, (config["host"],), visitor=True)
        items = blog_items(config, path, raw, routes == ["latest"])
        if not items:
            return {"error": "empty"}
        for item in items:
            if item["source"] in seen:
                continue
            seen.add(item["source"])
            overhead = len(item["source"]) + len(item.get("title", "")) + 120
            if limit <= overhead:
                partial = True
                break
            limit -= overhead
            partial |= len(item["text"]) > limit
            item["text"] = item["text"][:limit]
            limit -= len(item["text"])
            rows.append(item)
    return {"items": rows, "partial": partial} if rows else {"error": "empty"}


if __name__ == "__main__" and sys.argv[1:] == ["--public-blog"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (192*MIB,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (4, 5))
    try:
        profile, sources = json.loads(sys.stdin.buffer.read(24*1024))
        response = blog_read(blog_config(profile), sources)
    except TimeoutError:
        response = {"error": "timeout"}
    except Exception:
        response = {"error": "unavailable"}
    sys.stdout.buffer.write(json.dumps(response, ensure_ascii=False).encode())
    sys.exit(0)


async def send_blog(reader, writer):
    # Handshake: the bot can discard foreign links before sending any request.
    # No request text, user identifiers or history enter the reader.
    if not BLOG_FILE.is_file() or BLOG_FILE.is_symlink() or BLOG_FILE.stat().st_size > 2048:
        return
    cfg = blog_config(json.loads(BLOG_FILE.read_bytes()))
    writer.write(cfg["host"].encode("ascii") + b"\n")
    await writer.drain()
    line = await asyncio.wait_for(reader.readline(), 2)
    if not line or len(line) > 16*1024:
        return
    routes = json.loads(line)
    try:
        async with asyncio.timeout(10):
            async with BLOG_SLOTS:
                proc = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", "-B", __file__, "--public-blog",
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL, env={}, cwd="/tmp")
                try:
                    profile = cfg if routes == ["latest"] else {"host": cfg["host"]}
                    payload = json.dumps([profile, routes], ensure_ascii=False).encode()
                    result, _ = await proc.communicate(payload)
                    if proc.returncode or not 1 <= len(result) <= 64*1024:
                        raise ValueError
                finally:
                    if proc.returncode is None:
                        proc.kill()
                        await proc.wait()
    except TimeoutError:
        result = b'{"error":"timeout"}'
    except (OSError, ValueError):
        result = b'{"error":"unavailable"}'
    writer.write(struct.pack(">I", len(result)) + result)
    await asyncio.wait_for(writer.drain(), 2)


def bili_parts(raw):
    """Only public video pages. Discard share tracking and preserve the part."""
    from urllib.parse import parse_qs
    import re
    sites = ("bilibili.com", "b23.tv")
    u = media_url(raw, sites)
    if media_host(u.hostname, ("b23.tv",)):
        if not re.fullmatch(r"/[A-Za-z0-9_-]{3,40}/?", u.path):
            raise ValueError
        raw = public_get(u._replace(scheme="https", query="", fragment="").geturl(),
                         0, sites, short=True)
        u = media_url(raw, ("bilibili.com",))
    match = re.fullmatch(r"/video/(BV[A-Za-z0-9]{10}|av[0-9]{1,16})/?", u.path, re.I)
    part = parse_qs(u.query).get("p", ["1"])[0]
    if not match or not part.isdecimal() or not 1 <= int(part) <= 9999:
        raise ValueError
    return match[1], int(part)


def segment_end(index, start, seconds, limit):
    """Return an exclusive byte offset ending on a complete ISO BMFF fragment."""
    if len(index) < 32 or index[4:8] != b"sidx" or index[8] not in (0, 1):
        raise NoRange
    if int.from_bytes(index[:4], "big") != len(index):
        raise NoRange
    scale = int.from_bytes(index[16:20], "big")
    # Version 1 uses two 64-bit fields for earliest time and first offset.
    width = 8 if index[8] else 4
    pos = 20 + 2 * width
    offset = start + len(index) + int.from_bytes(index[pos-width:pos], "big")
    count = int.from_bytes(index[pos+2:pos+4], "big")
    pos += 4
    if not scale or not count or pos + count * 12 != len(index):
        raise NoRange
    elapsed = 0
    for size, duration, _ in struct.iter_unpack(">III", index[pos:]):
        # Reject hierarchical references. Never follow untrusted offsets to
        # other resources or fetch arbitrary ranges beyond the byte budget.
        if not 0 < size < (1 << 31) or not duration:
            raise NoRange
        offset += size
        if offset > limit:
            raise MediaTooLarge
        elapsed += duration
        if elapsed >= seconds * scale:
            return offset
    raise NoRange


def bili_track(track, page, limit, seconds=None):
    import re
    url = track.get("baseUrl") or track.get("base_url") or track.get("url")
    if not url or track.get("drm_tech_type"):
        raise ValueError
    hosts = ("bilivideo.com", "bilivideo.cn", "bilibili.com")
    base = track.get("SegmentBase") or track.get("segment_base") or {}
    extent = base.get("indexRange") or base.get("index_range") or ""
    if seconds is not None and re.fullmatch(r"[0-9]{1,7}-[0-9]{1,7}", extent):
        start, last = map(int, extent.split("-"))
        head = last + 1
        if 0 < start < head <= 256 * 1024:
            try:
                data = public_get(url, limit, hosts, referer=page, span=(0, head))
                end = segment_end(data[start:], start, seconds, limit)
                return data + public_get(url, limit, hosts, referer=page, span=(head, end))
            except NoRange:
                # Some mirrors only serve complete objects. The same limit applies.
                pass
    return public_get(url, limit, hosts, referer=page)


def bili_media(raw, budget=MEDIA_SECONDS):
    from urllib.parse import urlencode, urlunsplit
    code, part = bili_parts(raw)
    page = urlunsplit(("https", "www.bilibili.com", "/video/" + code, urlencode({"p":part}), ""))

    def api(path, args):
        url = urlunsplit(("https", "api.bilibili.com", "/x/" + path, urlencode(args), ""))
        info = json.loads(public_get(url, 2 * MIB, ("api.bilibili.com",), referer=page))
        if info.get("code") != 0 or not isinstance(info.get("data"), dict):
            raise ValueError
        return info["data"]

    ident = {"aid": code[2:]} if code.lower().startswith("av") else {"bvid": "BV" + code[2:]}
    meta = api("web-interface/view", ident)
    rights = meta.get("rights") or {}
    if (meta.get("state", 0) != 0 or meta.get("is_chargeable_season")
            or meta.get("redirect_url") or meta.get("is_upower_exclusive")
            or any(rights.get(key) for key in ("pay", "is_stein_gate", "is_ogv", "is_cooperation_pay"))
            or meta.get("tid") in (3, 28, 31, 30, 59, 193, 29, 130)):
        raise ValueError
    cid = next(int(p["cid"]) for p in meta["pages"] if p["page"] == part)
    play = api("player/playurl", dict(ident, cid=cid, qn=16, fnval=16, fourk=0))
    if any(play.get(k) for k in ("is_preview", "is_drm", "need_vip", "need_login")):
        raise ValueError

    duration = float(play.get("timelength") or 0) / 1000
    prefix = budget if duration > budget else None
    if play.get("durl") and len(play["durl"]) == 1:
        return bili_track(play["durl"][0], page, MEDIA_BYTES), None, bool(prefix)
    dash = play["dash"]
    if not duration and float(dash.get("duration") or 0) > budget:
        prefix = budget

    def smallest(tracks, limit):
        # Codec preference must not hide a smaller usable stream. Bandwidth
        # is only a hint, so retry other encodings on an actual size error.
        options = sorted((v for v in tracks if not v.get("drm_tech_type")), key=lambda v: (
            int(v.get("height") or 0) > 480,
            int(v.get("bandwidth") or 0) or float("inf"),
            not v.get("codecs", "").startswith("avc")))
        if not options:
            raise ValueError
        for track in options[:4]:
            try:
                return bili_track(track, page, limit, prefix)
            except MediaTooLarge:
                continue
        raise MediaTooLarge

    video = smallest(dash.get("video") or [], MEDIA_BYTES)
    audio = smallest(dash["audio"], MEDIA_BYTES // 2) if dash.get("audio") else None
    return video, audio, bool(prefix)


def media_format(raw):
    # Reject playlists, archives, subtitles, documents and external manifests.
    if raw.startswith(b"RIFF") and raw[8:12] == b"WAVE":
        return "wav"
    if raw.startswith(bytes.fromhex("1A 45 DF A3")):
        return "matroska"
    if raw[4:8] == b"ftyp":
        return "mov"
    for sig, kind in ((b"OggS", "ogg"), (b"fLaC", "flac"), (b"#!AMR", "amr"),
                      (b"ID3", "mp3"), (b"FLV", "flv")):
        if raw.startswith(sig):
            return kind
    if len(raw) > 8 and raw[0] == 255 and raw[1] & 224 == 224:
        return "aac" if raw[1] & 6 == 0 else "mp3"
    raise ValueError


def video_batches(cmd, fd, block):
    """Stream one contact sheet at a time under the existing decoder deadline."""
    import selectors
    import subprocess
    deadline = time.monotonic() + 44
    with subprocess.Popen(cmd, pass_fds=(fd,), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as proc, selectors.DefaultSelector() as selector:
        try:
            selector.register(proc.stdout, selectors.EVENT_READ)
            buf = bytearray()
            while True:
                left = deadline - time.monotonic()
                if left <= 0 or not selector.select(left):
                    raise TimeoutError
                chunk = os.read(proc.stdout.fileno(), min(block - len(buf), 64 * 1024))
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) == block:
                    yield bytes(buf)
                    buf.clear()
            if proc.wait(timeout=max(0, deadline - time.monotonic())):
                raise subprocess.CalledProcessError(proc.returncode, cmd)
            if buf:
                yield bytes(buf)
        finally:
            if proc.poll() is None:
                proc.kill()


def media_tracks(raw, budget, sound_only=False):
    import io
    import math
    import subprocess
    import tempfile
    from PIL import Image, ImageDraw
    if len(raw) > MEDIA_BYTES:
        raise MediaTooLarge
    if not budget or not raw:
        raise MediaFormat
    if raw.startswith((b"\x02#!SILK_V3", b"#!SILK_V3")):
        import pysilk
        import wave
        if len(raw) > 2 * MIB:
            raise MediaTooLarge
        pcm, wav = io.BytesIO(), io.BytesIO()
        pysilk.decode(io.BytesIO(raw), pcm, 24 * 1000)
        with wave.open(wav, "wb") as w:
            w.setparams((1, 2, 24 * 1000, 0, "NONE", "NONE"))
            w.writeframes(pcm.getvalue())
        raw = wav.getvalue()
    kind = media_format(raw)
    audio, sheets, times = b"", [], []
    with tempfile.TemporaryFile() as f:
        f.write(raw)
        fd = f.fileno()

        def run(tool, *options, block=0):
            f.seek(0)
            cmd = [tool, "-v", "error", "-threads", "1", "-protocol_whitelist", "fd",
                   "-f", kind, "-fd", str(fd), "-i", "fd:", *options]
            if block:
                return video_batches(cmd, fd, block)
            return subprocess.run(cmd, pass_fds=(fd,), stdin=subprocess.DEVNULL, check=True,
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=44).stdout

        info = json.loads(run("ffprobe", "-show_entries",
                              "format=duration:stream=codec_type,width,height,duration,channels:stream_disposition=attached_pic",
                              "-of", "json"))
        tracks = info.get("streams", [])
        if len(tracks) > 12:
            raise ValueError
        track = next((t for t in tracks if t.get("codec_type") == "audio"), None)
        pictures = [t for t in tracks if t.get("codec_type") == "video"
                    and not t.get("disposition", {}).get("attached_pic")]
        if not pictures and not track:
            raise ValueError
        full = float(info.get("format", {}).get("duration") or
                     max((float(s.get("duration") or 0) for s in tracks), default=0))
        if not math.isfinite(full) or full < 0:
            raise ValueError
        span = min(full or budget, budget)
        if pictures and not sound_only:
            if any(not 0 < int(t["width"]) * int(t["height"]) <= 9 * MIB for t in pictures):
                raise MediaTooLarge
            n = min(VIDEO_SAMPLES, max(1, math.ceil(span)))
            # Include the ending of long clips rather than skipping the last
            # sampling interval. Frame times are approximate, not seek points.
            last = max(1, round((span - min(1, span/n)) * 1000))
            step = last / ((n - 1) * 1000) if n > 1 else span
            rate = 1 / step
            width, height = 480, 336
            size = width * height * 3
            filters = (f"setpts=PTS-STARTPTS,trim=duration={span:.5f},"
                       f"fps={rate:.9f}:start_time=0:round=up,"
                       f"scale={width}:{height}:force_original_aspect_ratio=1,"
                       f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1")
            batches = run("ffmpeg", "-filter_threads", "1", "-map", "0:V:0", "-an",
                          "-vf", filters, "-frames:v", str(n), "-threads", "1",
                          "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1", block=6 * size)
            sheet_bytes = 0
            for frames in batches:
                cells, extra = divmod(len(frames), size)
                start = len(times)
                if extra or not cells or start + cells > n:
                    raise MediaFormat
                cols = min(3, cells)
                sheet = Image.new("RGB", (width * cols, (height + 20) * math.ceil(cells / cols)))
                draw = ImageDraw.Draw(sheet)
                for k in range(cells):
                    index = start + k
                    at = round(index * step, 1)
                    times.append(at)
                    x, y = k % cols * width, k // cols * (height + 20)
                    frame = Image.frombytes("RGB", (width, height), frames[k*size:(k+1)*size])
                    sheet.paste(frame, (x, y))
                    draw.text((x+6, y+height+2), f"{int(at//60):02d}:{at%60:04.1f}", fill="white")
                out = io.BytesIO()
                sheet.save(out, format="JPEG", quality=88)
                sheet_bytes += out.tell()
                if sheet_bytes > 16 * MIB:
                    raise MediaTooLarge
                sheets.append(out.getvalue())
            if not times:
                raise MediaFormat
        if track:
            channels = 1 if track.get("channels") == 1 else 2
            rate = 24 * 1000
            opts = ["-map", "0:a:0", "-map_metadata", "-1", "-vn", "-sn", "-dn",
                    "-ar", str(rate), "-ac", str(channels)]
            # Short voice notes need no additional lossy compression. Leave
            # headroom for multiple clips and a contact sheet in the same turn.
            if full and span * channels <= 150:
                import wave
                pcm = run("ffmpeg", *opts, "-t", str(span), "-f", "s16le", "pipe:1")
                buf = io.BytesIO()
                with wave.open(buf, "wb") as w:
                    w.setparams((channels, 2, rate, 0, "NONE", "NONE"))
                    w.writeframes(pcm)
                audio = buf.getvalue()
            else:
                # Keep current quality for existing settings. For longer
                # sources, fit a supported rate to the same audio byte budget.
                kbps = 96 if span <= 600 else 64 if span <= 900 else 48
                if full and (span + 1) * kbps * 125 > 8 * MIB:
                    kbps = next((rate_k for rate_k in (40, 32, 24, 16, 8)
                                 if (span + 1) * rate_k * 125 <= 8 * MIB), None)
                    if kbps is None:
                        raise MediaTooLarge
                # MP3 encoder delay/padding can push exactly 20 minutes over
                # the model's limit. Keep the whole source interval, including
                # its tail. A 0.025% clock adjustment leaves room for padding
                # on both tracks even when two clips share the allowance.
                clock = rate + 6 if span >= 590 else rate
                if clock != rate:
                    opts.extend(["-filter_threads", "1", "-af",
                                 f"atrim=duration={span},aresample={rate},asetrate={clock},aresample={rate}"])
                audio = run("ffmpeg", *opts, "-t", str(span), "-codec:a", "libmp3lame",
                            "-b:a", f"{kbps}k", "-fs", str(8 * MIB + 1), "-f", "mp3", "pipe:1")
                if not full:
                    span = min(span, len(audio) / (kbps * 125) * clock / rate)
            if len(audio) > 8 * MIB:
                raise MediaTooLarge
            if len(audio) < 128:
                raise MediaFormat
        return audio, sheets, times, span, (not full or full > budget + 0.05)


def inspect_media(mode, budget, payload):
    if type(budget) is not int or budget < 1:
        raise ValueError
    extra = None
    shortened = False
    if mode == 1:
        raw = payload
    elif mode in (2, 3):
        link = payload.decode()
        host = media_url(link).hostname
        if mode == 2:
            raw = public_get(link, MEDIA_BYTES, ("qq.com", "qpic.cn", "gtimg.cn", "qlogo.cn"))
        elif media_host(host, ("b23.tv", "bilibili.com")):
            raw, extra, shortened = bili_media(link, budget)
        else:
            raw = public_get(link, MEDIA_BYTES)
    else:
        raise ValueError
    try:
        audio, sheets, times, span, clipped = media_tracks(raw, budget)
        if extra:
            audio, _, _, length, partial = media_tracks(extra, budget, True)
            if not audio:
                raise MediaFormat
            span, clipped = max(length, span), partial or clipped
    except (MediaTooLarge, TimeoutError, OSError, MemoryError):
        raise
    except (ValueError, RuntimeError, KeyError, OverflowError) as exc:
        raise MediaFormat from exc
    meta = json.dumps(dict(seconds=span, clipped=clipped or shortened, times=times, audio=len(audio),
                           sheets=[len(img) for img in sheets]), allow_nan=False).encode()
    if 4 + len(meta) + len(audio) + sum(map(len, sheets)) > 16 * MIB:
        raise MediaTooLarge
    return struct.pack(">I", len(meta)) + meta + audio + b"".join(sheets)


def media_error(reason):
    # Never pass through a URL, a decoder message or any data from the input.
    assert reason in ("timeout", "size", "format", "unavailable", "service")
    header = json.dumps({"error": reason}).encode()
    return struct.pack(">I", len(header)) + header


def media_response(mode, budget, payload):
    import subprocess
    try:
        return inspect_media(mode, budget, payload)
    except (TimeoutError, subprocess.TimeoutExpired):
        return media_error("timeout")
    except (MediaTooLarge, MemoryError):
        return media_error("size")
    except subprocess.CalledProcessError as exc:
        return media_error("timeout" if exc.returncode == -signal.SIGXCPU else "format")
    except MediaFormat:
        return media_error("format")
    except FileNotFoundError:
        return media_error("service")
    except (OSError, ValueError, LookupError, TypeError, StopIteration):
        return media_error("unavailable")
    except Exception:
        return media_error("service")


if __name__ == "__main__" and sys.argv[1:] == ["--media-input"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (560*MIB,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (46, 48))
    resource.setrlimit(resource.RLIMIT_FSIZE, (MEDIA_BYTES,)*2)
    header = sys.stdin.buffer.read(12)
    mode, seconds, size = struct.unpack(">III", header)
    if not 0 < size <= (MEDIA_BYTES if mode == 1 else 4096):
        raise ValueError
    raw = sys.stdin.buffer.read(size)
    if len(raw) != size:
        raise ValueError
    sys.stdout.buffer.write(media_response(mode, seconds, raw))
    sys.exit(0)


MEDIA_SLOT = asyncio.Semaphore(1)


async def send_media(reader, writer, frames=24):
    header = await asyncio.wait_for(reader.readexactly(12), 3)
    mode, seconds, size = struct.unpack(">III", header)
    if (mode not in (1, 2, 3) or seconds < 1
            or not 0 < size <= (MEDIA_BYTES if mode == 1 else 4096)):
        return
    async with MEDIA_SLOT:
        body = await asyncio.wait_for(reader.readexactly(size), 6)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", __file__, "--media-input",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={"OPENBLAS_NUM_THREADS":"1", "CIRNO_VIDEO_FRAMES":str(frames)},
            cwd="/tmp", process_group=0)
        try:
            data, _ = await asyncio.wait_for(proc.communicate(header + body), MEDIA_TIMEOUT)
            if proc.returncode == -signal.SIGXCPU:
                data = media_error("timeout")
            elif proc.returncode != 0 or not 4 < len(data) <= 16*MIB:
                data = media_error("service")
            writer.write(data)
            await asyncio.wait_for(writer.drain(), 6)
        finally:
            if proc.returncode is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await proc.wait()


PREVIEW_SLOT = asyncio.Semaphore(1)
SPEECH_SLOT = asyncio.Lock()


async def send_speech(text, writer):
    # Keep model loading and DSP off the sign-in and reports event loop.
    # Only the local plugin socket can reach this operation. It has no QQ target.
    if SPEECH_SLOT.locked() or not isinstance(text, str) or not 0 < len(text) <= 80:
        return
    async with SPEECH_SLOT:
        try:
            def render():
                from cirno_speech import NotForSpeech, synthesize
                try:
                    return synthesize(text)
                except NotForSpeech:
                    return None
            audio = await asyncio.to_thread(render)
        except Exception as exc:
            print("speech error", type(exc).__name__, flush=True)
            return
        # Zero length is a deliberate skip, distinct from a broken connection.
        if audio is None:
            writer.write(struct.pack(">I", 0))
            await asyncio.wait_for(writer.drain(), 3)
            return
        if not 12 <= len(audio) <= 256 * 1024:
            return
        writer.write(struct.pack(">I", len(audio)) + audio)
        await asyncio.wait_for(writer.drain(), 3)


async def send_preview(reader, writer, frames=12):
    size, = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 2))
    if not 0 < size <= 8*1024**2 or PREVIEW_SLOT.locked():
        return
    async with PREVIEW_SLOT:
        raw = await asyncio.wait_for(reader.readexactly(size), 3)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", __file__, "--image-preview",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={"CIRNO_GIF_FRAMES":str(frames)}, cwd="/tmp")
        try:
            payload, _ = await asyncio.wait_for(proc.communicate(raw), 5)
            if proc.returncode == 0 and 12 < len(payload) <= 8*1024**2+12:
                writer.write(payload)
                await asyncio.wait_for(writer.drain(), 2)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


from bridge import CONFIG, OWNER, OUTBOX, Plain
from plugins import Plugins

SOCKET=Path("/ipc/plugins.sock")
SEEN={}
os.umask(0o077)
logging.disable(logging.INFO)


async def respond(reader, writer, parts):
    payload=json.dumps(parts,ensure_ascii=False).encode()
    if len(payload)>16*1024*1024:
        payload=json.dumps([Plain("图片过大，请改用 电费 详情。")]).encode()
    writer.write(struct.pack(">I",len(payload))+payload)
    await writer.drain()
    return await asyncio.wait_for(reader.readexactly(1),40)==b"1"


async def serve(app,reader,writer):
    pending=None
    try:
        line=await asyncio.wait_for(reader.readline(),5)
        if line == b"public-quiz-v1\n":
            await send_quiz(reader, writer)
            return
        if line == b"public-web-v2\n":
            await send_web(reader, writer)
            return
        if line == b"public-blog-v1\n":
            await send_blog(reader, writer)
            return
        if line in (b"image-preview-v2\n", b"media-input-v2\n"):
            frames = int.from_bytes(await asyncio.wait_for(reader.readexactly(4), 3), "big")
            if frames < 1:
                return
        else:
            frames = None
        if line in (b"image-preview-v1\n", b"image-preview-v2\n"):
            await send_preview(reader,writer,frames or 12)
            return
        if line in (b"media-input-v1\n", b"media-input-v2\n"):
            try:
                await asyncio.wait_for(send_media(reader,writer,frames or 24), MEDIA_TIMEOUT + 12)
            except asyncio.TimeoutError:
                if not writer.is_closing():
                    writer.write(media_error("timeout"))
                    await asyncio.wait_for(writer.drain(), 2)
            return
        req=json.loads(line)
        if isinstance(req, dict) and set(req) == {"speech_v1"}:
            await send_speech(req["speech_v1"], writer)
            return
        if req.get("owner")!=OWNER:
            return
        if req.get("op") in ("getPeriodic","setPeriodic"):
            try:
                result = await asyncio.wait_for(app.periodic(req), 5)
            except Exception:
                result = {"error":"读取或修改计划失败，请刷新后确认状态"}
            data = json.dumps(result,ensure_ascii=False).encode()
            writer.write(struct.pack(">I",len(data))+data)
            await writer.drain()
            return
        if req.get("op") == "nc_read_v1":
            import re
            keys = req.get("keys")
            member = req.get("member")
            if (set(req) != {"op", "owner", "member", "id", "keys", "history"}
                    or type(req["id"]) is not int or type(req["history"]) is not bool
                    or not isinstance(member, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", member)
                    or int(member) >= 2**63 or member == OWNER or not isinstance(keys, list) or not keys
                    or not all(isinstance(k, str) and re.fullmatch(r"[a-f0-9]{24}", k) for k in keys)):
                return
            now = time.monotonic()
            for marker in list(SEEN):
                if SEEN[marker] < now:
                    del SEEN[marker]
            marker = ("nc_read_v1", member, req["id"])
            if marker in SEEN:
                await respond(reader, writer, [])
                return
            SEEN[marker] = now + 900
            try:
                records = await asyncio.wait_for(app.nc.browse(keys, req["history"]), 15)
                parts = [{"nc_view_v1": records}]
            except Exception:
                parts = [{"nc_view_v1": None}]
            await respond(reader, writer, parts)
            return
        if req.get("op") == "skd_v2":
            try:
                key, _, _ = app.sk.parse(req)
            except (ValueError, KeyError, TypeError):
                return
            now = time.monotonic()
            for pending_key in list(SEEN):
                if SEEN[pending_key] < now:
                    del SEEN[pending_key]
            marker = ("skd_v2", key, req["id"])
            if marker in SEEN:
                await respond(reader, writer, [])
                return
            SEEN[marker] = now + 900
            async def personal_reply(parts):
                return await respond(reader, writer, parts)
            try:
                await asyncio.wait_for(app.sk.answer(req, personal_reply), 132)
            except Exception:
                print("Personal sign-in request unavailable", flush=True)
            return
        if req.get("poll") is True:
            try:
                parts,pending=await asyncio.wait_for(OUTBOX.get(),15)
                # A restarted bot leaves its previous long poll open on the server.
                # Put back an undelivered entry only before writing any bytes.
                if reader.at_eof() or writer.is_closing():
                    if not pending.done():
                        OUTBOX.put_nowait((parts,pending))
                    pending=None
                    return
                if pending.done():
                    return
            except asyncio.TimeoutError:
                parts=[]
        else:
            cmd=req.get("command","")
            mid=req.get("id")
            if not isinstance(mid,int) or not isinstance(cmd,str) or len(cmd)>4096:
                return
            # Never serve a whole batch to an old client without a verified actor.
            if cmd.strip().lstrip("/").strip().startswith("网易") and (
                    set(req) != {"op", "owner", "member", "command", "id"}
                    or req.get("op") != "nc_admin_v1" or req.get("member") != OWNER):
                return
            # An old bot has no authenticated member in its request. Avoid even a
            # status read on the legacy shared channel during a two-service update.
            if cmd.strip().lstrip("/").strip().lower().startswith(("skd", "森空岛")):
                return
            now=time.monotonic()
            for key in list(SEEN):
                if SEEN[key]<now:
                    del SEEN[key]
            if mid in SEEN:
                parts=[]
            else:
                SEEN[mid]=now+900
                try:
                    parts=await asyncio.wait_for(app.command(cmd,mid),125)
                except Exception as exc:
                    print("command error",type(exc).__name__,flush=True)
                    parts=[Plain("这次没能确认结果，先查状态再试吧。")]
        ok=await respond(reader,writer,parts)
        if pending and not pending.done():
            pending.set_result(ok)
    except (OSError,ValueError,asyncio.TimeoutError,asyncio.IncompleteReadError):
        pass
    finally:
        if pending and not pending.done():
            pending.set_result(False)
        writer.close()


async def main():
    stop=asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    app=Plugins()
    preview=None
    feed_reader=None
    try:
        await app.start()
        FEED_READER.unlink(missing_ok=True)
        feed_reader=await asyncio.start_unix_server(serve_feed,path=FEED_READER,limit=16384)
        FEED_READER.chmod(0o600)
        if FEED_PREVIEW.parent.is_dir():
            FEED_PREVIEW.unlink(missing_ok=True)
            preview=await asyncio.start_unix_server(serve_feed,path=FEED_PREVIEW,limit=16384)
            FEED_PREVIEW.chmod(0o600)
        SOCKET.unlink(missing_ok=True)
        async with await asyncio.start_unix_server(
                lambda r,w: serve(app,r,w),path=SOCKET,limit=32768):
            print("Cirno plugins ready",flush=True)
            while not stop.is_set():
                jobs=[app.nc.task,app.cq.task,app.sk_task]
                if any(task is not None and task.done() for task in jobs):
                    raise RuntimeError("plugin job stopped")
                Path("/ipc/heartbeat").touch()
                try:
                    await asyncio.wait_for(stop.wait(),10)
                except asyncio.TimeoutError:
                    pass
    finally:
        SOCKET.unlink(missing_ok=True)
        if feed_reader is not None:
            feed_reader.close()
            await feed_reader.wait_closed()
            FEED_READER.unlink(missing_ok=True)
        if preview is not None:
            preview.close()
            await preview.wait_closed()
            FEED_PREVIEW.unlink(missing_ok=True)
        await app.close()


if __name__=="__main__":
    asyncio.run(main())
