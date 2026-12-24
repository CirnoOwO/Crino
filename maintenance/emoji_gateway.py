"""Private Unix socket for reading and appending to the existing Halo emoji catalog."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import re
import socketserver
import subprocess
import tempfile
import unicodedata
import warnings

from PIL import Image

LIMIT = 10 * 1024 * 1024
MANIFEST = "manifest.json"
NAME = re.compile(r"Cirno/[A-Za-z0-9_-]+\.(?:gif|jpg|jpeg|png|webp)")
SOCK = Path("/ipc/catalog.sock")
Image.MAX_IMAGE_PIXELS = 12_000_000
warnings.simplefilter("error", Image.DecompressionBombWarning)


def check(ok):
    if not ok:
        raise ValueError("invalid request or object")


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

    def add(self, title, data):
        check(isinstance(title,str) and title==title.strip() and 1<=len(title)<=80)
        check(not any(unicodedata.category(t).startswith("C") or t in "<>" for t in title))
        check(0<len(data)<=LIMIT)
        with Image.open(io.BytesIO(data),formats=["JPEG","PNG","GIF","WEBP"]) as im:
            ext,mime = {"JPEG":("jpg","image/jpeg"),"PNG":("png","image/png"),
                        "GIF":("gif","image/gif"),"WEBP":("webp","image/webp")}[im.format]
            check(not im.info.get("exif") and not im.info.get("xmp"))
            pixels = 0
            for i in range(301):
                try:
                    im.seek(i)
                except EOFError:
                    break
                pixels += im.width*im.height
                check(i<300 and pixels<=64_000_000 and max(im.size)<=4096)
                im.load()
        digest = hashlib.sha256(data).hexdigest()
        path = "Cirno/cirno-bot-"+digest+"."+ext
        item = dict(category="cirno",path=path,title=title)
        for attempt in range(3):
            doc,tag = self.catalog()
            for old in self.items(doc):
                if old["path"] in (path,"Cirno/cirno-"+digest+"."+ext):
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

    def handle(self, req):
        if req=={"op":"list"}:
            return dict(items=self.items(self.catalog()[0]))
        if req.get("op")=="get" and set(req)=={"op","path"}:
            key = req["path"]
            check(any(it["path"]==key for it in self.items(self.catalog()[0])))
            code,data,_ = self.call(key)
            check(code==200 and 0<len(data)<=LIMIT)
            return dict(image=base64.b64encode(data).decode())
        if req.get("op")=="add" and set(req)=={"op","title","image"}:
            return self.add(req["title"],base64.b64decode(req["image"],validate=True))
        raise ValueError("unknown operation")


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        self.connection.settimeout(15)
        try:
            line = self.rfile.readline(15*1024*1024)
            check(line.endswith(b"\n"))
            out = dict(ok=True,**self.server.store.handle(json.loads(line)))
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
    with socketserver.UnixStreamServer(str(SOCK),Handler) as server:
        server.store = store
        server.serve_forever()
