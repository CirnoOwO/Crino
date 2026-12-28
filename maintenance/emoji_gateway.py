"""Halo catalog gateway. Only the console socket can change local tags or disable bot use."""
import base64
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import socketserver
import struct
import subprocess
import tempfile
import threading
import unicodedata
import warnings
import zlib

from PIL import Image

LIMIT = 10 * 1024 * 1024
MANIFEST = "manifest.json"
NAME = re.compile(r"Cirno/[A-Za-z0-9_-]+\.(?:gif|jpg|jpeg|png|webp)")
SOCK = Path("/ipc/catalog.sock")
ADMIN = Path("/emoji-admin/manage.sock")
LABELS = ADMIN.with_name("labels.json")
WRITES = threading.Lock()
DECODER = threading.Lock()
Image.MAX_IMAGE_PIXELS = 12_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)

# Suggested matching tags stay local. Neither the object key nor an account
# identifier is a cue. The operator can replace the suggestions per picture.
SUGGESTIONS = {
    "打招呼": "挥手|招手|问好",
    "好奇": "探头|偷看|盯着|看看|歪头|瞅瞅",
    "疑惑": "疑惑|迷惑|问号|疑问|挠头|挠挠头|歪头",
    "赞叹": "星星眼|点赞|鼓掌|佩服",
    "得意": "墨镜|得意|骄傲|自信|帅气|耍帅",
    "庆祝": "庆祝|欢呼|跳舞|转圈|开心",
    "围观": "乐子|吃瓜|围观",
    "感谢": "玫瑰|送花|比心|鞠躬",
    "安慰": "玫瑰|抱抱|摸摸|贴贴",
    "晚安": "被窝|被子|睡觉|睡大觉|休憩|打盹",
    "委屈": "流泪|泪汪汪|伤心|委屈|难过",
    "震惊": "惊呼|吓|慌张|呆住|震惊|大叫",
    "收到": "举手|举起小手|敬礼|点头",
    "思考": "沉思|思考|若有所思|推理|侦探",
    "无语": "侧眼|无语|扶额|翻白眼|沉默",
    "生气": "发怒|生气|气到|气鼓鼓",
    "加油": "冲刺|跑起来|加油|必过",
    "冰雪": "冰凉|冻僵|冰雪|雪花|冰晶|冰之妖精",
    "休息": "躺平|休憩|睡大觉",
    "吃饭": "吃饭|干饭|开饭",
    "害羞": "害羞|脸红|捂脸",
    "喝水": "喝水|口渴",
    "钓鱼": "钓鱼|上钩",
    "拍照": "镜头|合照|自拍",
}


def suggested(title):
    return [tag for tag,words in SUGGESTIONS.items()
            if any(word in title for word in words.split("|"))][:12]


class Conflict(Exception):
    pass


def validate_meta(title, tags):
    check(isinstance(title,str) and title==title.strip() and 1<=len(title)<=80)
    check(not any(unicodedata.category(t).startswith("C") or t in "<>" for t in title))
    validate_tags(tags)


def validate_tags(tags):
    if tags is not None:
        check(isinstance(tags,list) and len(tags)<=12)
        for tag in tags:
            check(isinstance(tag,str) and re.fullmatch(r"[\w\u3400-\u9fff!?！？]{1,16}",tag))
        check(len({v.casefold() for v in tags})==len(tags))


def labels():
    try:
        data=json.loads(LABELS.read_bytes())
    except FileNotFoundError:
        return {}
    check(isinstance(data,dict))
    return data


def save_options(path,tags,disabled=False):
    data=labels()
    if tags is None and not disabled:
        data.pop(path,None)
    else:
        data[path]=dict(tags=tags,disabled=disabled)
    with tempfile.NamedTemporaryFile(dir=LABELS.parent,delete=False) as out:
        tmp=Path(out.name)
        out.write(json.dumps(data,ensure_ascii=False).encode())
        out.flush()
        os.fsync(out.fileno())
    try:
        tmp.replace(LABELS)
    finally:
        tmp.unlink(missing_ok=True)


def decorate(item,local):
    path,title=item["path"],item["title"]
    default=suggested(title)
    options=local.get(path,{})
    custom=options.get("tags")
    version=json.dumps([path,title,local.get(path)],ensure_ascii=False).encode()
    return dict(item,tags=default if custom is None else custom,automatic=custom is None,
                disabled=options.get("disabled",False),suggested=default,
                rev=hashlib.sha256(version).hexdigest())


def check(ok):
    if not ok:
        raise ValueError("invalid request or object")


FORMATS = {"JPEG": ("jpg", "image/jpeg"), "PNG": ("png", "image/png"),
           "GIF": ("gif", "image/gif"), "WEBP": ("webp", "image/webp")}


def strip_jpeg(data):
    """Copy the compressed scans unchanged, including progressive JPEGs."""
    out = bytearray(data[:2])
    # Byte stuffing and restart markers belong to the scan, not the header.
    marker = re.compile(rb"\xff(?!\x00|\xff|[\xd0-\xd7])")
    pos = 2
    while pos + 1 < len(data):
        check(data[pos] == 0xff)
        code = data[pos + 1]
        if code == 0xff:
            pos += 1
            continue
        if code == 0xd9:
            out.extend(data[pos:pos+2])
            return bytes(out)
        length = int.from_bytes(data[pos+2:pos+4], "big")
        end = pos + 2 + length
        check(length >= 2 and end <= len(data))
        # Do not copy APP or COM payloads (including thumbnails, IPTC and
        # profiles). Rebuild only standard colour signalling without extras.
        if code == 0xe0 and data[pos+4:end].startswith(b"JFIF\0"):
            out.extend(struct.pack(">HH5sHBHHBB", 0xffe0, 16, b"JFIF\0", 0x0101, 0, 1, 1, 0, 0))
        elif code == 0xee and data[pos+4:end].startswith(b"Adobe"):
            check(length >= 14 and data[pos+15] in (0, 1, 2))
            out.extend(struct.pack(">HH5sHHHB", 0xffee, 14, b"Adobe", 100, 0, 0, data[pos+15]))
        elif code not in range(0xe0, 0xf0) and code != 0xfe:
            check(code in (0xc0, 0xc1, 0xc2, 0xc4, 0xda, 0xdb, 0xdd))
            if code == 0xda:
                match = marker.search(data, end)
                check(match is not None)
                end = match.start()
            out.extend(data[pos:end])
        pos = end
    raise ValueError("incomplete JPEG")


def png_chunks(data):
    pos = 8
    while pos + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, pos)
        end = pos + 12 + length
        check(end <= len(data))
        check(zlib.crc32(data[pos+4:end-4]) == int.from_bytes(data[end-4:end], "big"))
        yield kind, data[pos:end]
        if kind == b"IEND":
            check(length == 0)
            return
        pos = end
    raise ValueError("incomplete PNG")


def strip_png(data):
    # Retain pixel, palette, transparency and animation chunks only. A text
    # chunk may also occur after the image or between animation frames.
    out = bytearray(data[:8])
    for kind, block in png_chunks(data):
        if kind in (b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND", b"acTL", b"fcTL", b"fdAT"):
            out.extend(block)
        else:
            check(kind[0] & 32)  # Never discard an unknown critical chunk.
    return bytes(out)


def strip_gif(data):
    def palette(flags):
        return 3 * (2 << (flags & 7)) if flags & 128 else 0

    def after_blocks(pos):
        while pos < len(data):
            size = data[pos]
            pos += 1 + size
            if not size:
                return pos
        raise ValueError("incomplete GIF")

    check(len(data) >= 13)
    pos = 13 + palette(data[10])
    out = bytearray(data[:pos])
    version = b"GIF87a"
    while pos < len(data):
        start = pos
        if data[pos] == 0x3b:
            out[:6] = version  # A stripped comment alone does not require GIF89a.
            out.append(0x3b)
            return bytes(out)
        if data[pos] == 0x2c:
            check(pos + 11 <= len(data))
            pos = after_blocks(pos + 11 + palette(data[pos+9]))
            out.extend(data[start:pos])
        else:
            check(data[pos] == 0x21 and pos + 2 < len(data))
            pos = after_blocks(pos + 2)
            block = data[start:pos]
            if block[1] == 0xf9:
                check(len(block) == 8 and block[2] == 4)
                version = b"GIF89a"
                out.extend(block)  # disposal, delay, transparency
            elif (len(block) == 19 and block[1] == 0xff and block[2] == 11
                  and block[3:14] in (b"NETSCAPE2.0", b"ANIMEXTS1.0") and block[14:16] == bytes((3,1))):
                version = b"GIF89a"
                out.extend(block)
    raise ValueError("missing GIF trailer")


def strip_webp(data):
    def chunks(pos, stop, nested=False):
        out = bytearray()
        while pos < stop:
            check(pos + 8 <= stop)
            kind, size = struct.unpack_from("<4sI", data, pos)
            start = pos + 8
            end = start + size
            pos = end + (size & 1)
            check(pos <= stop)
            if kind in (b"VP8 ", b"VP8L", b"ALPH"):
                body = data[start:end]
            elif not nested and kind == b"VP8X":
                check(size == 10)
                body = bytes([data[start] & 0x12]) + b"\0\0\0" + data[start+4:end]
            elif not nested and kind == b"ANIM":
                check(size == 6)
                body = data[start:end]
            elif not nested and kind == b"ANMF":
                check(size >= 16)
                body = data[start:start+16] + chunks(start+16, end, True)
            else:
                continue
            out.extend(struct.pack("<4sI", kind, len(body)))
            out.extend(body)
            if len(body) & 1:
                out.append(0)
        return out
    end = 8 + int.from_bytes(data[4:8], "little")
    check(12 <= end <= len(data))
    body = chunks(12, end)
    # A simple still gains an extended header solely to carry metadata.
    # Drop it once no additional chunk needs it, including self-contained VP8L alpha.
    if body[:4] == b"VP8X" and body[18:22] in (b"VP8 ", b"VP8L") and len(body) >= 26:
        size = int.from_bytes(body[22:26], "little")
        if len(body) == 26 + size + (size & 1):
            del body[:18]
    return b"RIFF" + struct.pack("<I", len(body)+4) + b"WEBP" + body


TRANSPOSE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM, 5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def upright_png(im, orientation):
    """Bake orientation into pixels without a second lossy compression.

    Stream composited frames to APNG, retaining timing without keeping a
    second full animation in memory. A separate poster is not a timed frame.
    """
    out = io.BytesIO()
    def chunk(kind, body):
        out.write(struct.pack(">I", len(body)) + kind + body)
        out.write(struct.pack(">I", zlib.crc32(kind + body)))
        check(out.tell() <= LIMIT)

    count = getattr(im, "n_frames", 1)
    check(1 <= count <= 300)
    animated = count > 1
    poster = int(bool(im.info.get("default_image")))
    loop = im.info.get("loop", 0)
    seq = total = 0
    for index in Store.decoded_frames(im):
        total += 1
        with im.convert("RGBA") as rgba:
            frame = rgba.transpose(TRANSPOSE[orientation])
        frame.info.clear()
        buf = io.BytesIO()
        frame.save(buf, "PNG")
        size = frame.size
        frame.close()
        check(buf.tell() <= LIMIT)
        if index == 0:
            out.write(b"\x89PNG\r\n\x1a\n")
            chunk(b"IHDR", struct.pack(">IIBBBBB", *size, 8, 6, 0, 0, 0))
            if animated:
                chunk(b"acTL", struct.pack(">II", count - poster, loop))
        if animated and index >= poster:
            millis = round(im.info.get("duration", 0))
            divisor = math.gcd(millis, 1000)
            check(0 <= millis // divisor <= 0xffff)
            chunk(b"fcTL", struct.pack(">IIIIIHHBB", seq, *size, 0, 0,
                                      millis // divisor, 1000 // divisor, 0, 0))
            seq += 1
        for kind, block in png_chunks(buf.getvalue()):
            if kind == b"IDAT":
                if index == 0:
                    out.write(block)
                else:
                    chunk(b"fdAT", struct.pack(">I", seq) + block[8:-4])
                    seq += 1
    check(total == count)
    chunk(b"IEND", b"")
    return out.getvalue()


def clean_picture(data):
    check(0 < len(data) <= LIMIT)
    with Image.open(io.BytesIO(data), formats=list(FORMATS)) as im:
        fmt = im.format
        check(fmt in FORMATS and max(im.size) <= 4096)
        if fmt == "PNG":
            im.load()  # EXIF may appear after IDAT.
        orientation = im.getexif().get(274, 1)
        if orientation in TRANSPOSE:
            return upright_png(im, orientation)
        check(orientation in (0, 1))
    strip = {"JPEG": strip_jpeg, "PNG": strip_png, "GIF": strip_gif, "WEBP": strip_webp}
    return strip[fmt](data)


def naming_preview(im, total, frames):
    """Build a private, pixel-only preview from the same clean file used for add."""
    count = min(total, frames)
    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    tile = min(384, 1536 // cols) if count > 1 else 1024
    canvas = Image.new("RGB", (tile * cols, tile * rows), "#eeeeee")
    for i in range(count):
        im.seek(round(i * (total - 1) / max(1, count - 1)))
        frame = im.convert("RGBA")
        frame.thumbnail((tile, tile))
        if count == 1:
            canvas = Image.new("RGB", frame.size, "#eeeeee")
            pos = (0, 0)
        else:
            pos = (i % cols * tile + (tile - frame.width) // 2,
                   i // cols * tile + (tile - frame.height) // 2)
        canvas.paste(frame, pos, frame.getchannel("A"))
    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=90)
    return dict(state="preview", sampled=count, total=total,
                image=base64.b64encode(out.getvalue()).decode())


class Store:
    def __init__(self):
        self.url = Path("/config/endpoint").read_text().strip()
        self.base = Path("/config/base").read_text().strip()
        self.auth = json.loads(Path("/config/auth.json").read_text())

    def call(self, key, data=None, condition=None, mime=None):
        check(key == MANIFEST or NAME.fullmatch(key))
        with tempfile.TemporaryDirectory() as td:
            headers = Path(td)/"headers"
            args = ["curl","-q","-sS","--noproxy","*","--max-time","15","--max-filesize",str(LIMIT),
                    "--aws-sigv4","aws:amz:us-east-1:s3","-K","-","-D",str(headers),"-w",r"\n%{http_code}",
                    "-H","x-amz-content-sha256: "+hashlib.sha256(data or b"").hexdigest()]
            if data is not None:
                check(condition and mime)
                body = Path(td)/"object"
                body.write_bytes(data)
                cache = "no-cache" if key==MANIFEST else "public, max-age=31536000, immutable"
                args += ["-X","PUT","--data-binary","@"+str(body),"-H",condition,
                         "-H","Content-Type: "+mime,"-H","Cache-Control: "+cache,"-H","Expect:"]
            args.append(self.url+key)
            config = "user = "+json.dumps(":".join(self.auth))+"\n"
            result = subprocess.run(args,input=config.encode(),capture_output=True,timeout=20,check=True)
            payload, status = result.stdout.rsplit(b"\n",1)
            tag = re.search(r'(?im)^etag:\s*("[a-f0-9-]+")',headers.read_text())
            return int(status),payload,tag[1] if tag else None

    def catalog(self):
        status,body,tag = self.call(MANIFEST)
        check(status==200 and tag and len(body)<=2*1024*1024)
        doc = json.loads(body)
        check(doc["version"]==1 and doc["baseUrl"]==self.base and isinstance(doc["items"],list))
        check(any(x["id"]=="cirno" for x in doc["categories"]))
        return doc,tag

    @staticmethod
    def items(doc):
        return [{"path":item["path"],"title":item["title"]} for item in doc["items"]
                if item.get("category")=="cirno" and NAME.fullmatch(item["path"])]

    @staticmethod
    def decoded_frames(im):
        """Check resource limits before decoding each frame on every pass."""
        try:
            pixels = 0
            for i in range(301):
                try:
                    im.seek(i)
                except EOFError:
                    break
                pixels += im.width*im.height
                check(i<300 and pixels<=64_000_000 and max(im.size)<=4096)
                im.load()
                yield i
        except (EOFError, SyntaxError, struct.error) as exc:
            raise ValueError("invalid frame") from exc

    @staticmethod
    def inspect_picture(data, frames=None):
        """Only revalidated, metadata-free bytes can reach a preview or storage."""
        with DECODER:
            clean = clean_picture(data)
            check(0 < len(clean) <= LIMIT)
            with Image.open(io.BytesIO(clean), formats=list(FORMATS)) as im:
                check(im.format in FORMATS)
                ext, mime = FORMATS[im.format]
                total = 0
                for _ in Store.decoded_frames(im):
                    check(not any(im.info.get(k) for k in ("exif", "xmp", "comment", "icc_profile")))
                    total += 1
                check(total > 0)
                preview = naming_preview(im, total, frames) if frames is not None else None
        # Legacy catalog entries, including disabled ones, may use the old file digest.
        digests = [(hashlib.sha256(clean).hexdigest(), ext)]
        if clean != data:
            # A physically rotated JPEG or WebP now uses the PNG extension.
            original = "jpg" if data.startswith(bytes((0xff, 0xd8))) else "webp" if data[:4] == b"RIFF" else ext
            digests.append((hashlib.sha256(data).hexdigest(), original))
        keys = tuple("Cirno/" + prefix + digest + "." + suffix for digest, suffix in digests
                     for prefix in ("cirno-bot-", "cirno-"))
        return keys, mime, preview, clean

    def add(self, title, data):
        validate_meta(title,None)
        keys, mime, _, data = self.inspect_picture(data)
        path = keys[0]
        item = dict(category="cirno",path=path,title=title)
        for attempt in range(3):
            doc,tag = self.catalog()
            for old in self.items(doc):
                if old["path"] in keys:
                    return dict(added=False,item=old)
            if attempt==0:
                status,_,_ = self.call(path,data,"If-None-Match: *",mime)
                check(status in (200,201,204,412))
                code,stored,_ = self.call(path)
                check(code==200 and stored==data)
            doc["items"].append(item)
            body = json.dumps(doc,ensure_ascii=False,indent=2).encode()
            check(len(body)<=2*1024*1024)
            status,_,_ = self.call(MANIFEST,body,"If-Match: "+tag,"application/json; charset=utf-8")
            if status in (412,409):
                continue
            check(status in (200,201,204) and item in self.catalog()[0]["items"])
            return dict(added=True,item=item)
        raise ValueError("catalog conflict")

    def manage(self,req):
        op=req.get("op")
        if req=={"op":"list"}:
            local=labels()
            return dict(items=[decorate(it,local) for it in self.items(self.catalog()[0])])
        if op=="thumb" and set(req)=={"op","path"}:
            data=self.image(req["path"])
            with Image.open(io.BytesIO(data),formats=["JPEG","PNG","GIF","WEBP"]) as im:
                im.thumbnail((240,240))
                thumb=im.convert("RGBA")
                thumb.info.clear()
                out=io.BytesIO()
                thumb.save(out,format="PNG")
                return dict(image=base64.b64encode(out.getvalue()).decode())
        with WRITES:
            if op=="add" and set(req)=={"op","title","tags","image"}:
                validate_meta(req["title"],req["tags"])
                result=self.add(req["title"],base64.b64decode(req["image"],validate=True))
                if result["added"]:
                    save_options(result["item"]["path"],req["tags"])
                return result
            keys={"op","path","rev"}
            check((op=="edit" and set(req)==keys|{"tags"}) or
                  (op in ("disable","enable") and set(req)==keys))
            path=req["path"]
            check(isinstance(path,str) and NAME.fullmatch(path))
            local=labels()
            matches=[i for i in self.items(self.catalog()[0]) if i["path"]==path]
            if len(matches)!=1 or decorate(matches[0],local)["rev"]!=req["rev"]:
                raise Conflict
            # The only storage mutation supported here is adding a new image.
            # Changes to an existing item stay in the private options file.
            options=local.get(path,{})
            if op=="edit":
                validate_tags(req["tags"])
                save_options(path,req["tags"],options.get("disabled",False))
            else:
                save_options(path,options.get("tags"),disabled=op=="disable")
            return {}

    def image(self,key):
        check(any(it["path"]==key for it in self.items(self.catalog()[0])))
        code,data,_=self.call(key)
        check(code==200 and 0<len(data)<=LIMIT)
        return data

    def handle(self, req):
        if req.get("op") == "prepare" and set(req) == {"op", "image", "frames"}:
            frames = req["frames"]
            check(type(frames) is int and frames > 0)
            try:
                keys, _, preview, _ = self.inspect_picture(base64.b64decode(req["image"], validate=True), frames)
            except (ValueError, OSError, TypeError, SyntaxError, struct.error, Image.DecompressionBombWarning, Image.DecompressionBombError):
                return dict(state="invalid")
            # A disabled or previously published image must not be renamed or re-enabled.
            if any(it["path"] in keys for it in self.items(self.catalog()[0])):
                return dict(state="known")
            return preview
        if req=={"op":"list"}:
            local=labels()
            items=[]
            for it in self.items(self.catalog()[0]):
                info=decorate(it,local)
                if not info["disabled"]:
                    items.append(dict(it,tags=info["tags"],automatic=info["automatic"]))
            return dict(items=items)
        if req.get("op")=="get" and set(req)=={"op","path"}:
            key=req["path"]
            check(not labels().get(key,{}).get("disabled"))
            image=self.image(key)
            check(not labels().get(key,{}).get("disabled"))
            return dict(image=base64.b64encode(image).decode())
        if req.get("op")=="add" and set(req)=={"op","title","image"}:
            with WRITES:
                return self.add(req["title"],base64.b64decode(req["image"],validate=True))
        raise ValueError("unknown operation")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(15)
        try:
            line = self.rfile.readline(15*1024*1024)
            check(line.endswith(b"\n"))
            out = dict(ok=True,**self.server.process(json.loads(line)))
        except Conflict:
            out = dict(ok=False,error="conflict")
        except (ValueError,TypeError):
            out = dict(ok=False,error="invalid")
        except Exception:
            out = dict(ok=False,error="request rejected or storage unavailable")
        try:
            self.wfile.write(json.dumps(out,ensure_ascii=False).encode()+b"\n")
        except OSError:
            pass


if __name__=="__main__":
    os.umask(0o077)
    store = Store()
    store.catalog()
    SOCK.unlink(missing_ok=True)
    ADMIN.unlink(missing_ok=True)
    with socketserver.UnixStreamServer(str(SOCK),Handler) as server, \
         socketserver.UnixStreamServer(str(ADMIN),Handler) as console:
        server.process = store.handle
        console.process = store.manage
        threading.Thread(target=console.serve_forever,daemon=True).start()
        server.serve_forever()
