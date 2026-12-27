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
import subprocess
import tempfile
import threading
import unicodedata
import warnings

from PIL import Image

LIMIT = 10 * 1024 * 1024
MANIFEST = "manifest.json"
NAME = re.compile(r"Cirno/[A-Za-z0-9_-]+\.(?:gif|jpg|jpeg|png|webp)")
SOCK = Path("/ipc/catalog.sock")
ADMIN = Path("/emoji-admin/manage.sock")
LABELS = ADMIN.with_name("labels.json")
WRITES = threading.Lock()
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


def naming_preview(im, total, frames):
    """Only pixels leave the decoder. Keep the original file for the later add."""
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
    def inspect_picture(data, frames=None):
        """Apply identical upload and decode limits before naming and writing."""
        check(0<len(data)<=LIMIT)
        with Image.open(io.BytesIO(data),formats=["JPEG","PNG","GIF","WEBP"]) as im:
            ext,mime = {"JPEG":("jpg","image/jpeg"),"PNG":("png","image/png"),
                        "GIF":("gif","image/gif"),"WEBP":("webp","image/webp")}[im.format]
            check(not im.info.get("exif") and not im.info.get("xmp"))
            pixels = total = 0
            for i in range(301):
                try:
                    im.seek(i)
                except EOFError:
                    break
                pixels += im.width*im.height
                check(i<300 and pixels<=64_000_000 and max(im.size)<=4096)
                im.load()
                total += 1
            check(total > 0)
            preview = naming_preview(im, total, frames) if frames is not None else None
        digest = hashlib.sha256(data).hexdigest()
        keys = ("Cirno/cirno-bot-" + digest + "." + ext, "Cirno/cirno-" + digest + "." + ext)
        return keys, mime, preview

    def add(self, title, data):
        validate_meta(title,None)
        keys, mime, _ = self.inspect_picture(data)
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
                keys, _, preview = self.inspect_picture(base64.b64decode(req["image"], validate=True), frames)
            except (ValueError, OSError, TypeError, Image.DecompressionBombWarning, Image.DecompressionBombError):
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
