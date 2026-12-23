"""LAN-only HTTPS console. No OneBot access token and no Docker socket."""
import hashlib
import hmac
import ipaddress
import json
import os
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import socket
import ssl
import threading
import time

ROOT=Path(__file__).resolve().parent
POLICY=Path("/rules/policy.json")
PLUGINS=("skland","netease","power")
SCOPES=("friends","groups")
LOCK=threading.RLock()
SESSIONS={}
ATTEMPTS={}
ASSETS={"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),"/ui.css":("ui.css","text/css")}


class Problem(Exception):
    def __init__(self,status,message):
        self.status=status
        self.message=message


def contacts(force=False):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
        sock.settimeout(16)
        sock.connect("/shared/contacts.sock")
        sock.sendall(b"1" if force else b"0")
        with sock.makefile("rb") as stream:
            data=json.loads(stream.read(4*1024*1024))
    if not 0<=time.time()-data["timestamp"]<180:
        raise Problem(503,"通讯录已过期，请重新刷新")
    return data


def current(data):
    if not POLICY.exists():
        return dict(version=1,revision=0,owner=data["owner"],bot=data["bot"],memory_groups=[],memory_epochs={},
                    plugins={key:dict(friends=[],groups=[]) for key in PLUGINS})
    rules=json.loads(POLICY.read_text())
    if rules["version"]!=1 or rules["owner"]!=data["owner"] or rules["bot"]!=data["bot"]:
        raise Problem(409,"机器人身份已变化，请在服务器核对配置")
    rules.setdefault("memory_groups",[])
    rules.setdefault("memory_epochs",{})
    return rules


def write_policy(old,groups,**updates):
    epochs=old["memory_epochs"].copy()
    revision=old["revision"]+1
    for group in set(old["memory_groups"]) ^ set(groups):
        epochs[group]=revision
    result=dict(old,revision=revision,memory_groups=sorted(set(groups)),memory_epochs=epochs,**updates)
    tmp=POLICY.with_suffix(".new")
    with tmp.open("w") as f:
        json.dump(result,f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(POLICY)
    return result


def toggle(data,request):
    # Only update the requesting group. No plugin grants or message text on this channel.
    group=request["group"]
    if (request["actor"]!=data["owner"] or request["bot"]!=data["bot"]
        or type(request["enabled"]) is not bool or group not in {g["id"] for g in data["groups"]}):
        raise Problem(403,"身份或群聊不匹配")
    with LOCK:
        old=current(data)
        groups=set(old["memory_groups"])
        if request["enabled"]!=(group in groups):
            write_policy(old,groups ^ {group})


def serve_toggles(sock):
    while True:
        conn,_=sock.accept()
        with conn:
            conn.settimeout(3)
            try:
                with conn.makefile("rb") as stream:
                    request=json.loads(stream.readline(512))
                toggle(contacts(True),request)
                conn.sendall(b"1")
            except Exception:
                continue


def start_toggles():
    path=POLICY.parent/"memory.sock"
    path.unlink(missing_ok=True)
    sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
    sock.bind(str(path))
    os.chmod(path,0o600)
    sock.listen(4)
    threading.Thread(target=serve_toggles,args=(sock,),daemon=True).start()


def apply(data,body):
    with LOCK:
        old=current(data)
        if any(body.get(key)!=old[key] for key in ("revision","owner","bot")):
            raise Problem(409,"名单已在其他页面更新，请重新载入")
        plugins=body.get("plugins")
        if not isinstance(plugins,dict) or set(plugins)!=set(PLUGINS):
            raise Problem(400,"插件配置不完整")
        clean={}
        for key,rules in plugins.items():
            if not isinstance(rules,dict) or set(rules)!=set(SCOPES):
                raise Problem(400,"名单格式不正确")
            clean[key]={}
            for scope,values in rules.items():
                valid={x["id"] for x in data[scope]}
                if scope=="friends":
                    valid.discard(data["owner"])
                if not isinstance(values,list) or not all(isinstance(i,str) and i in valid for i in values):
                    raise Problem(400,"仅可勾选当前好友或群聊，请刷新通讯录")
                clean[key][scope]=sorted(set(values))
        groups=body.get("memory_groups",old["memory_groups"])
        valid={g["id"] for g in data["groups"]}
        if not isinstance(groups,list) or not all(isinstance(g,str) and g in valid for g in groups):
            raise Problem(400,"共享记忆只可选择当前群聊，请刷新名单")
        return write_policy(old,groups,plugins=clean)


def login(ip,body,config):
    now=time.monotonic()
    with LOCK:
        attempts=[at for at in ATTEMPTS.get(ip,[]) if now-at<300]
        if len(attempts)>=8:
            raise Problem(429,"尝试过多，请 5 分钟后再试")
        ATTEMPTS[ip]=attempts+[now]
        password=body.get("password")
        if not isinstance(password,str) or len(password)>256:
            raise Problem(400,"请输入密码")
        digest=hashlib.scrypt(password.encode(),salt=bytes.fromhex(config["salt"]),
                              n=2**15,r=8,p=1,maxmem=64*1024*1024)
        if not hmac.compare_digest(digest.hex(),config["hash"]) or body.get("user")!=config["user"]:
            raise Problem(401,"用户名或密码有误")
        ATTEMPTS.pop(ip,None)
        key=secrets.token_urlsafe(32)
        while len(SESSIONS)>=32:
            SESSIONS.pop(next(iter(SESSIONS)))
        SESSIONS[key]=(ip,now+3600)
        return key


class Handler(BaseHTTPRequestHandler):
    server_version="Cirno"
    sys_version=""
    def log_message(self,*args):
        pass

    def reply(self,code,data,mime="application/json",cookie=None):
        if isinstance(data,dict):
            data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if cookie is not None:
            self.send_header("Set-Cookie",f"__Host-cirno={cookie}; Path=/; Max-Age={3600 if cookie else 0}; HttpOnly; Secure; SameSite=Strict")
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self):
        if self.headers.get("Host")!=self.server.authority:
            raise Problem(403,"访问地址不匹配")
        if self.command=="GET" and self.path in ASSETS:
            file,mime=ASSETS[self.path]
            return self.reply(200,(ROOT/file).read_bytes(),mime)
        if self.command!="POST" or self.path not in ("/api/login","/api/logout","/api/data","/api/save"):
            raise Problem(404,"页面不存在")
        if (self.headers.get("Origin")!="https://"+self.server.authority or
            self.headers.get("X-Cirno")!="1" or self.headers.get_content_type()!="application/json"):
            raise Problem(403,"请求来源不匹配")
        size=int(self.headers.get("Content-Length","0"))
        if not 0<size<=256*1024 or "Transfer-Encoding" in self.headers:
            raise Problem(400,"请求大小不正确")
        body=json.loads(self.rfile.read(size))
        if not isinstance(body,dict):
            raise Problem(400,"请求格式错误")
        ip=self.client_address[0]
        if self.path=="/api/login":
            return self.reply(200,{},cookie=login(ip,body,self.server.config))
        session=SimpleCookie(self.headers.get("Cookie","")).get("__Host-cirno")
        key=session.value if session else ""
        with LOCK:
            user,until=SESSIONS.get(key,(None,0))
            if ip!=user or time.monotonic()>=until:
                raise Problem(401,"请先登录")
            if self.path=="/api/logout":
                SESSIONS.pop(key,None)
                return self.reply(200,{},cookie="")
        data=contacts(self.path=="/api/save" or body.get("refresh") is True)
        with LOCK:
            if SESSIONS.get(key)!=(ip,until) or time.monotonic()>=until:
                raise Problem(401,"请重新登录")
            rules=apply(data,body) if self.path=="/api/save" else current(data)
        self.reply(200,dict(directory=data,policy=rules,remaining=max(1,int(until-time.monotonic()))))

    def do_GET(self):
        try:
            self.handle_request()
        except Problem as exc:
            self.reply(exc.status,dict(error=exc.message))
        except Exception:
            self.reply(503,dict(error="暂时无法读取或保存名单，请检查服务后重试"))

    do_POST=do_GET


class Server(ThreadingHTTPServer):
    def verify_request(self,request,client_address):
        return ipaddress.ip_address(client_address[0]) in self.network

    def finish_request(self,request,address):
        request.settimeout(20)
        with self.tls.wrap_socket(request,server_side=True) as secured:
            super().finish_request(secured,address)

    def handle_error(self,*args):
        pass


def start(config,cert,key):
    network=ipaddress.ip_network(config["network"])
    ip=ipaddress.ip_address(config["host"])
    if not ip.is_private or ip.is_unspecified or ip not in network or network.prefixlen<16:
        raise ValueError("private interface required")
    tls=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version=ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(cert,key)
    server=Server((str(ip),config["port"]),Handler)
    server.network,server.tls,server.config=network,tls,config
    server.authority=f"{ip}:{server.server_port}"
    return server


if __name__=="__main__":
    os.umask(0o077)
    start_toggles()
    with start(json.loads(Path("/private/login.json").read_text()),"/private/lan.crt","/private/lan.key") as server:
        server.serve_forever()
