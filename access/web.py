"""LAN-only HTTPS console. No OneBot access token and no Docker socket."""
import hashlib
import hmac
import ipaddress
import json
import os
import re
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import secrets
import socket
import ssl
import threading
import controls
import time

ROOT=Path(__file__).resolve().parent
POLICY=Path("/rules/policy.json")
PLUGINS=("skland","netease","power")
SCOPES=("friends","groups")
LOCK=threading.RLock()
SESSIONS={}
ATTEMPTS={}
ASSETS={"/controls.js":("controls.js","text/javascript"),"/controls.css":("controls.css","text/css"),"/":("index.html","text/html"),"/app.js":("app.js","text/javascript"),"/ui.css":("ui.css","text/css")}
ASSETS.update({"/theme.js":("theme.js","text/javascript"),"/theme.css":("theme.css","text/css")})
ASSETS.update({"/diary.js":("diary.js","text/javascript"),"/diary.css":("diary.css","text/css"),
               "/diary.svg":("diary.svg","image/svg+xml")})


class Problem(Exception):
    def __init__(self,status,message):
        self.status=status
        self.message=message


FEED=Path("/private") / "maintenance.json"


BRIDGE=FEED.with_name("workbench.sock")
REFERENCE_KEY=secrets.token_bytes(32)


def bridge(packet):
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(30 if packet.get("op") in ("sourceList","sourcePreview") else 5)
            sock.connect(str(BRIDGE))
            sock.sendall(json.dumps(packet,ensure_ascii=False).encode()+b"\n")
            with sock.makefile("rb") as stream:
                result=json.loads(stream.readline(256*1024))
        if not isinstance(result,dict):
            raise ValueError()
        return result
    except (OSError,ValueError):
        raise Problem(503,"维护连接中断，请先核对任务状态再操作")


def workbench(body,ip,key,config):
    return submit(body,ip,config,lambda:valid_session(key,ip,config),key)


def submit(body,ip,config,recheck,key=None):
    fields={"review":set(),"start":set(),"cancel":set(),"resume":set(),"say":{"text"},
            "revise":{"text"},"deploy":{"password","candidate","review"},
            "debugList":{"password"},"sourceList":{"password"},"sourcePreview":{"ticket","module","page"},
            "sourceStart":{"ticket","permit"},"sourceClose":{"ticket"}}
    op=body.get("op")
    for private_op in ("sourceList","debugList","sourcePreview","sourceStart","sourceClose"):
        fields[private_op].add("windowId")
    if "duration" in body:
        if op not in ("say","start","resume","sourceStart") or body["duration"] not in ("hour","unlimited"):
            raise Problem(400,"时限参数有误")
        fields[op].add("duration")
    if (not isinstance(op,str) or op not in fields or
            set(body)!=fields[op]|{"op","room","revision"} or
            any(not isinstance(v,str) or len(v)>1200 for v in body.values())):
        raise Problem(400,"维护操作参数有误")
    packet=body.copy()
    private=op.startswith("source") or op=="debugList"
    if private:
        window=packet.pop("windowId")
        if not re.fullmatch(r"[a-f0-9]{48}",window):
            raise Problem(400,"请重新打开本次预览")
    if op in ("deploy","sourceList","debugList"):
        confirmation=packet.pop("password")
        with LOCK:
            verify_password(ip,config["user"],confirmation,config,403)
            recheck()
    if private:
        if not key and ip!="halo":
            raise Problem(401,"请重新登录")
        session=recheck()
        # The owner-only Halo bridge has no LAN cookie. Bind both transports
        # to this dialog instance as well as the short-lived one-use permit.
        principal=("lan:"+key if key else "halo")+":"+window
        packet["principal"]=hmac.new(REFERENCE_KEY,principal.encode(),hashlib.sha256).hexdigest()
    result=bridge(packet)
    if private and recheck()!=session:
        raise Problem(401,"登录状态已变化，请重新核对")
    if result.get("error"):
        raise Problem(409,result["error"])
    return result


def maintenance(body):
    if body:
        raise Problem(400,"只支持读取维护进度")
    try:
        with FEED.open("rb") as f:
            updated=os.fstat(f.fileno()).st_mtime
            data=json.loads(f.read(512*1024))
        rows=[]
        for row in data["events"][-180:]:
            kind=row["kind"]
            if kind in ("web","onebot","assistant","cli","answer","test","read","edit","status","error","usage"):
                rows.append(dict(at=int(row["at"]),kind=kind,text=str(row["text"])[:1600]))
        phase=data["phase"]
        if phase not in ("idle","start","model","privacy","repair","retry","check","plugins",
                         "rust","smoke","ready","cancel","failed","deploy","online"):
            phase="idle"
        return dict(phase=phase,connected=time.time()-updated<35,events=rows,
                    **{key:int(data[key]) for key in ("rounds","lines","retry")})
    except (OSError,ValueError,TypeError,KeyError,OverflowError):
        raise Problem(503,"维护进度暂不可用")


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
        return dict(version=1,revision=0,owner=data["owner"],bot=data["bot"],
                    plugins={key:dict(friends=[],groups=[]) for key in PLUGINS})
    rules=json.loads(POLICY.read_text())
    if rules["version"]!=1 or rules["owner"]!=data["owner"] or rules["bot"]!=data["bot"]:
        raise Problem(409,"机器人身份已变化，请在服务器核对配置")
    return {key:rules[key] for key in ("version","revision","bot","owner","plugins")}


def write_policy(old,plugins):
    result=dict(old,revision=old["revision"]+1,plugins=plugins)
    tmp=POLICY.with_suffix(".new")
    with tmp.open("w") as f:
        json.dump(result,f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(POLICY)
    return result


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
        if set(body)-{"version","revision","owner","bot","plugins"}:
            raise Problem(400,"页面版本已更新，请刷新后再保存")
        return write_policy(old,clean)


# The HTTPS and Halo transports use the same authenticated profiles route.
# Staging holds only ciphertext. No raw questions, passphrases or CLI state.
ARCHIVE_LIMIT=48*1024*1024
ARCHIVE_CHUNK=128*1024
ARCHIVE_LOCK=threading.Lock()
ARCHIVE_BUFFERS={}


def archive_exchange(packet):
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(20)
            conn.connect("/profiles/dialogue.sock")
            conn.sendall(json.dumps(packet,ensure_ascii=False,separators=(",",":")).encode()+b"\n")
            with conn.makefile("rb") as stream:
                response=json.loads(stream.read(ARCHIVE_LIMIT+1024*1024))
        if not isinstance(response,dict):
            raise ValueError()
    except (OSError,ValueError,RecursionError):
        raise Problem(503,"本地档案服务无响应，请刷新后核对结果")
    if "error" in response:
        raise Problem(409,str(response["error"]))
    return response


def archive_drop(handle):
    with ARCHIVE_LOCK:
        ARCHIVE_BUFFERS.pop(handle,None)


def archive_slot(client,direction,size,content=b""):
    def same_pool(slot):
        def pool(kind):
            return kind if kind in ("digest","group") else "file"
        return pool(slot["direction"])==pool(direction)
    for ticket,slot in list(ARCHIVE_BUFFERS.items()):
        if (slot["client"]==client and same_pool(slot)) or slot["expires"]<=time.monotonic():
            del ARCHIVE_BUFFERS[ticket]
    if sum(same_pool(slot) for slot in ARCHIVE_BUFFERS.values())>=2:
        raise Problem(429,"正在处理其他档案，请稍后重试")
    handle=secrets.token_urlsafe(32)
    ARCHIVE_BUFFERS[handle]=dict(client=client,direction=direction,expires=time.monotonic()+600,
                                  size=size,content=bytearray(content),review=None)
    timer=threading.Timer(600,archive_drop,args=(handle,))
    timer.daemon=True
    timer.start()
    return dict(handle=handle,size=size,chunk=ARCHIVE_CHUNK)


def archive_scope(scope):
    match=isinstance(scope,str) and re.fullmatch(r"(?:group|private):([1-9][0-9]{0,18})",scope)
    return bool(match and int(match[1])<2**63)


def digest_plan(client,packet,scopes,guard,migrated_only):
    if (not isinstance(scopes,list) or not scopes or not all(archive_scope(s) for s in scopes)
        or len(set(scopes))!=len(scopes) or type(migrated_only) is not bool):
        raise Problem(400,"请选择要整理的会话")
    result=archive_exchange(dict(packet,scopes=scopes,migratedOnly=migrated_only))
    guard()
    plan=result.get("plan")
    revision=result.get("revision")
    if (result.get("bot")!=packet["bot"] or set(result)!={"bot","plan","revision"}
        or not isinstance(plan,dict) or set(plan)!=set(scopes)
        or not isinstance(revision,str) or not re.fullmatch("[0-9a-f]{64}",revision)):
        raise Problem(409,"无法核对整理范围，请重新预览")
    for row in plan.values():
        if (not isinstance(row,dict)
            or set(row)!={"ready","migrated","former","queued","disabled","protected","settled"}
            or not all(type(n) is int and n>=0 for n in row.values())
            or not row["former"]<=row["migrated"]<=row["ready"]
            or (migrated_only and row["migrated"]!=row["ready"])):
            raise Problem(409,"无法核对整理数量，请重新预览")
    total=sum(row["ready"] for row in plan.values())
    # A preview is owned by the logged-in client. Never accept scope changes
    # or model input from a subsequent confirmation request.
    handle=archive_slot(client,"digest",total)["handle"]
    ARCHIVE_BUFFERS[handle]["review"]=dict(scopes=list(scopes),revision=revision,migratedOnly=migrated_only)
    return dict(handle=handle,plan=plan)


def archive_view(packet,scope,guard):
    """Only one summary projection per request. Never proxy raw storage fields."""
    if scope!="growth" and not archive_scope(scope):
        raise Problem(400,"请选择一个群聊或私聊")
    result=archive_exchange(dict(packet,scope=scope))
    guard()
    kind="growth" if scope=="growth" else "voices"
    if (set(result)!={"bot","scope",kind} or result["bot"]!=packet["bot"]
        or result["scope"]!=scope or not isinstance(result[kind],list)
        or (kind=="voices" and not result[kind])):
        raise Problem(409,"档案来源已变化，请刷新")
    seen=set()
    for item in result[kind]:
        if kind=="growth":
            valid=(isinstance(item,dict) and set(item)=={"style","count","common"}
                   and type(item["common"]) is bool and isinstance(item["count"],str)
                   and re.fullmatch("[1-9][0-9]*",item["count"]) and isinstance(item["style"],str))
        else:
            valid=(isinstance(item,dict) and set(item)=={"persona","topics","agreements","habits",
                   "rows","at","waiting","retry","summaryOn","habitsOn"}
                   and item["persona"] in ("cirno","keine") and item["persona"] not in seen
                   and all(type(item[k]) is int and item[k]>=0 for k in ("rows","at","waiting","retry"))
                   and all(type(item[k]) is bool for k in ("summaryOn","habitsOn"))
                   and all(isinstance(item[k],list) and all(isinstance(v,str) for v in item[k])
                           for k in ("topics","agreements","habits"))
                   and (item["persona"]=="cirno" or not (item["habits"] or item["habitsOn"])))
            if valid:
                seen.add(item["persona"])
        if not valid:
            raise Problem(409,"无法核对档案内容，请刷新")
    return result



def follow_pair(source,target):
    return (all(archive_scope(s) and s.startswith("group:") for s in (source,target))
            and source!=target)


def group_links(packet,guard):
    result=archive_exchange(packet)
    guard()
    bad=Problem(409,"无法核实自动补档设置，请刷新后重试")
    if (not isinstance(result,dict) or set(result)!={"bot","links"}
        or result["bot"]!=packet["bot"] or not isinstance(result["links"],list)):
        raise bad
    seen=set()
    for link in result["links"]:
        if (not isinstance(link,dict)
            or set(link)!={"source","target","state","former","batches","recent"}
            or not follow_pair(link["source"],link["target"])
            or link["state"] not in ("off","on","paused")
            or any(type(link[k]) is not bool for k in ("former","recent"))
            or type(link["batches"]) is not int or not 0<=link["batches"]<2**53):
            raise bad
        pair=(link["source"],link["target"])
        if pair in seen:
            raise bad
        seen.add(pair)
    return result


def group_pause(packet,body,guard):
    # Pausing does not release any data, even if the target has left.
    if not follow_pair(body["source"],body["target"]):
        raise Problem(400,"请核对来源群和目标群")
    result=archive_exchange(dict(packet,source=body["source"],target=body["target"]))
    guard()
    if result!={"bot":packet["bot"],"paused":True} or result["paused"] is not True:
        raise Problem(409,"无法核对暂停结果，请刷新档案")
    return dict(paused=True)


def group_preview(data,client,packet,body,guard):
    source,target=body["source"],body["target"]
    follow="follow" in body
    if (not follow_pair(source,target)
        or not any("group:"+g["id"]==target for g in data["groups"])
        or (follow and (body["follow"] is not True or body["undo"]))
        or type(body["undo"]) is not bool or type(body["former"]) is not bool
        or (body["undo"] and body["former"])):
        raise Problem(400,"请选择不同的来源群和当前目标群")
    selection=dict(source=source,target=target,undo=body["undo"],former=body["former"])
    if follow:
        selection["follow"]=True
    result=archive_exchange(dict(packet,**selection))
    guard()
    total=verify_group_result(packet,result,False,selection)
    handle=None
    if total or follow:
        handle=archive_slot(client,"group",total)["handle"]
        ARCHIVE_BUFFERS[handle]["review"]=dict(selection=selection,result=result)
    reply=dict(handle=handle,plan=result["plan"],archived=result["archived"])
    if result.get("automatic"):
        reply["automatic"]=True
    return reply


def verify_group_result(packet,result,applied,selection):
    # Counts only. Never forward rosters, fingerprints or message contents.
    bad=Problem(409,"无法核对群档案数量，请刷新后检查")
    required={"bot","archived","applied","plan","revision"}
    if selection["undo"] and isinstance(result,dict) and result.get("automatic") is True:
        required.add("automatic")
    if (not isinstance(result,dict) or set(result)!=required
        or result["bot"]!=packet["bot"] or type(result["archived"]) is not bool
        or result["applied"] is not applied or not isinstance(result["revision"],str)
        or not re.fullmatch("[0-9a-f]{64}",result["revision"])):
        raise bad
    plan=result["plan"]
    fields={"profiles","notes","habits","rows","former"}
    meta={"matched","outside","candidates"}
    if not isinstance(plan,dict) or set(plan)!=fields|meta:
        raise bad
    def count(n):
        return type(n) is int and 0<=n<2**53
    for k in fields:
        item=plan[k]
        if (not isinstance(item,dict) or set(item)!={"add","skip","blocked"}
            or not all(count(n) for n in item.values())):
            raise bad
    if (not all(count(plan[k]) for k in meta)
        or plan["candidates"]>plan["profiles"]["add"]):
        raise bad
    if selection.get("follow") or result.get("automatic"):
        if (selection.get("follow") and not result["archived"]
            or any(any(plan[k].values()) for k in ("notes","habits"))
            or not selection["former"] and selection.get("follow") and plan["former"]["add"]):
            raise bad
    return sum(plan[k]["add"] for k in fields)


def apply_group(data,packet,handle,slot,guard):
    if (slot["direction"]!="group" or not slot["review"]
        or not slot["size"] and not slot["review"]["selection"].get("follow")):
        raise Problem(409,"请重新预览跨群复制")
    approved=slot["review"]["selection"]
    expected=slot["review"]["result"]
    if not any("group:"+g["id"]==approved["target"] for g in data["groups"]):
        raise Problem(409,"目标群已变化，请刷新通讯录")
    guard()
    del ARCHIVE_BUFFERS[handle]
    result=archive_exchange(dict(packet,**approved,revision=expected["revision"]))
    guard()
    verify_group_result(packet,result,True,approved)
    if result!=dict(expected,applied=True):
        raise Problem(409,"请刷新档案后核对本次操作")
    return dict(plan=result["plan"],undo=approved["undo"])


def archive_action(data,body,ip,key,config,guard):
    fields={"list":set(),"view":{"scope"},"export":{"password","passphrase","selection"},
            "groupPlan":{"source","target","undo","former"},"groupApply":{"handle","password"},
            "digestPlan":{"scopes"},"digestStart":{"handle"},
            "begin":{"password","size"},"upload":{"handle","offset","part"},
            "download":{"handle","offset"},"discard":{"handle"},
            "preview":{"handle","password","passphrase"},
            "import":{"handle","password","passphrase","source","revision","selection","bind"}}
    action=body.get("action")
    fields["groupLinks"]=set()
    fields["groupPause"]={"source","target","password"}
    if action=="groupPlan" and "follow" in body:
        fields[action].add("follow")
    if action=="digestPlan" and "migratedOnly" in body:
        fields[action].add("migratedOnly")
    if not isinstance(action,str) or action not in fields or set(body)!=fields[action]|{"op","bot","owner","action"}:
        raise Problem(400,"不支持的档案操作")
    if body["bot"]!=data["bot"] or body["owner"]!=data["owner"]:
        raise Problem(409,"登录身份已变化，请刷新")
    if not key and ip!="halo":
        raise Problem(401,"请重新登录")
    client=(ip,hashlib.sha256((key or "halo").encode()).digest(),data["bot"],data["owner"])
    if not ARCHIVE_LOCK.acquire(blocking=False):
        raise Problem(429,"本机档案正在处理，请稍后重试")
    try:
        guard()
        if "password" in fields[action]:
            verify_password(ip,config["user"],body["password"],config,403)
        packet=dict(action=action,bot=data["bot"],owner=data["owner"])
        if "passphrase" in fields[action]:
            phrase=body["passphrase"]
            if (not isinstance(phrase,str) or len(phrase.strip())<12 or len(phrase.encode())>512
                or phrase==body["password"]):
                raise Problem(400,"档案口令至少 12 个字符，最多 512 字节，请与管理台密码分开")
            packet["passphrase"]=phrase
        if "selection" in fields[action]:
            s=body["selection"]
            kinds={"rows","groups","private","growth","habits"}
            if (not isinstance(s,dict) or set(s)-{"window"}!=kinds|{"scopes"} or not isinstance(s["scopes"],list)
                or any(type(s[k]) is not bool for k in kinds) or not any(s[k] for k in kinds)
                or any(not isinstance(k,str) or len(k)>32 for k in s["scopes"])
                or (not s["scopes"] and not s["growth"])):
                raise Problem(400,"请重新选择会话和档案类型")
            if "window" in s:
                span=s["window"]
                if (action!="export" or not s["rows"] or not isinstance(span,list) or len(span)!=2
                     or not all(type(t) is int and 0<=t<2**53 for t in span) or span[0]>=span[1]):
                    raise Problem(400,"请核对导出问答的起止日期")
            packet["selection"]=s
        if action=="list":
            return archive_exchange(packet)
        if action=="view":
            return archive_view(packet,body["scope"],guard)
        if action=="groupLinks":
            return group_links(packet,guard)
        if action=="groupPause":
            return group_pause(packet,body,guard)
        if action=="groupPlan":
            return group_preview(data,client,packet,body,guard)
        if action=="digestPlan":
            return digest_plan(client,packet,body["scopes"],guard,body.get("migratedOnly",False))
        if action=="export":
            output=archive_exchange(packet)["archive"].encode("ascii")
            if not output.startswith(b"CIRNO-ARCHIVE-1.") or len(output)>ARCHIVE_LIMIT:
                raise Problem(409,"请缩小单次导出范围")
            guard()
            return archive_slot(client,"download",len(output),output)
        if action=="begin":
            size=body["size"]
            if type(size) is not int or not 0<size<=ARCHIVE_LIMIT:
                raise Problem(413,"请选择不超过 48 MiB 的加密档案")
            return archive_slot(client,"upload",size)
        handle=body.get("handle")
        slot=ARCHIVE_BUFFERS.get(handle) if isinstance(handle,str) else None
        if not slot or slot["client"]!=client or slot["expires"]<=time.monotonic():
            if action=="groupApply":
                raise Problem(409,"跨群预览已失效，请重新预览")
            if action=="digestStart":
                raise Problem(409,"整理预览已失效，请重新预览")
            raise Problem(409,"临时档案已失效，请重新选择文件")
        if action=="discard":
            del ARCHIVE_BUFFERS[handle]
            return dict(ok=True)
        if action=="groupApply":
            return apply_group(data,packet,handle,slot,guard)
        if action=="digestStart":
            if slot["direction"]!="digest" or not slot["review"] or not slot["size"]:
                raise Problem(409,"没有可提交的整理记录，请重新预览")
            del ARCHIVE_BUFFERS[handle]
            result=archive_exchange(dict(packet,**slot["review"]))
            guard()
            if (set(result)!={"bot","queued"} or result["bot"]!=packet["bot"]
                or type(result["queued"]) is not int or result["queued"]!=slot["size"]):
                raise Problem(409,"无法确认排队结果，请刷新档案核对")
            return dict(queued=result["queued"])
        if slot["direction"]!=("download" if action=="download" else "upload"):
            raise Problem(400,"传输方向错误")
        chunk=slot["content"]
        if action in ("upload","download"):
            offset=body["offset"]
            if type(offset) is not int or not 0<=offset<slot["size"]:
                raise Problem(400,"档案分段位置错误")
            if action=="download":
                return dict(part=chunk[offset:offset+ARCHIVE_CHUNK].decode("ascii"))
            part=body["part"]
            if (not isinstance(part,str) or not part.isascii() or not part.isprintable() or
                not 0<len(part)<=min(slot["size"]-offset,ARCHIVE_CHUNK) or offset!=len(chunk)):
                raise Problem(400,"档案分段不连续或格式错误")
            chunk.extend(part.encode("ascii"))
            return dict(received=len(chunk))
        if len(chunk)!=slot["size"]:
            raise Problem(409,"文件未传完整")
        packet["archive"]=chunk.decode("ascii")
        if action=="preview":
            slot["review"]=None
            result=archive_exchange(packet)
            guard()
            slot["review"]=(result["source"],result["revision"])
            return result
        if slot["review"]!=(body["source"],body["revision"]):
            raise Problem(409,"请先预览本次导入")
        packet.update({k:body[k] for k in ("revision","source","bind")})
        guard()
        del ARCHIVE_BUFFERS[handle]
        return archive_exchange(packet)
    finally:
        ARCHIVE_LOCK.release()


def profiles(data,body):
    group=body.get("group")
    op=body.get("op")
    if body.get("bot")!=data["bot"] or body.get("owner")!=data["owner"]:
        raise Problem(409,"登录身份已变化，请重新登录")
    if not isinstance(group,str) or group not in {g["id"] for g in data["groups"]}:
        raise Problem(403,"只能管理当前群聊的画像")
    needed={"op","group","bot","owner"}
    if op not in ("list","update","save","delete"):
        raise Problem(400,"未知操作")
    if op!="list":
        needed.update(("id","rev"))
        uid=body.get("id")
        if (not isinstance(uid,str) or len(uid)>19 or not uid.isascii() or not uid.isdecimal()
            or uid.startswith("0") or uid==data["bot"] or not isinstance(body.get("rev"),str)):
            raise Problem(400,"无效的成员或画像版本")
    if op=="save":
        needed.add("locked")
        edits=body.get("locked")
        if not isinstance(edits,dict) or any(
                k not in ("称呼","兴趣","偏好","常聊话题","互动风格")
                or not isinstance(v,str) or not 1<=len(v.strip())<=24 for k,v in edits.items()):
            raise Problem(400,"请检查更正字段，限制为 24 字")
    # Only the authenticated console list requests titles. Do not accept this flag
    # from clients or add it to edits, profile summaries or archive requests.
    if set(body)!=needed:
        raise Problem(400,"画像请求格式不正确")
    request=dict(body,profileTitles=True) if op=="list" else body
    packet=json.dumps(request,ensure_ascii=False).encode()+b"\n"
    if len(packet)>3072:
        raise Problem(400,"画像请求格式不正确")
    response=exchange(packet)
    if op=="list":
        return dict(rows=response["rows"])
    if response.get("ok") is not True:
        raise Problem(503,"暂时无法核对画像操作结果，请刷新")
    return dict(ok=True)


def exchange(packet):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
        conn.settimeout(10)
        conn.connect("/profiles/admin.sock")
        conn.sendall(packet)
        with conn.makefile("rb") as stream:
            response=json.loads(stream.read(8*1024*1024))
    if "error" in response:
        raise Problem(409,str(response["error"]))
    return response


def diary(data, body):
    # The bot resolves the stored edition. The browser never supplies text to publish.
    if body.get("bot") != data["bot"] or body.get("owner") != data["owner"]:
        raise Problem(409, "登录身份已变化，请刷新")
    action = body.get("action")
    keys = {"bot", "owner", "action"}
    if action == "view":
        if "day" in body:
            keys.add("day")
    elif action in ("publicPreview", "makePublic", "checkPublic", "withdraw", "reflect"):
        keys.update(("day", "rev", "version"))
        version = body.get("version")
        if type(version) is not int or not 0 < version < 2**32:
            raise Problem(400, "稿次无效，请重新预览")
        if action == "makePublic":
            keys.add("preview")
            ticket = body.get("preview")
            if not isinstance(ticket, str) or len(ticket) != 48 or any(ch not in "0123456789abcdef" for ch in ticket):
                raise Problem(400, "请重新预览当前稿件")
        if action == "reflect":
            keys.add("question")
            question = body.get("question")
            if (not isinstance(question, str) or not question.strip() or len(question) > 180
                    or not question.isprintable()):
                raise Problem(400, "请用一句简短的问题追问当天的事")
    elif action in ("write", "retry", "keep"):
        keys.update(("day", "rev"))
    else:
        raise Problem(400, "不支持的日记操作")
    if set(body) != keys or any(type(body[k]) is not int or not 0 <= body[k] < 2**53
                               for k in ("day","rev") if k in keys):
        raise Problem(400, "日期或稿次无效，请刷新")
    packet = json.dumps(dict(body,op="diary"),ensure_ascii=False).encode()+b"\n"
    if len(packet) >= 4096:
        raise Problem(400, "这页内容太长")
    result = exchange(packet)
    if result.get("ok") is not True:
        raise Problem(503, "日记本暂时打不开")
    return result


def account_key(v):
    return isinstance(v,str) and len(v)==24 and v.isascii() and all(c.isdigit() or c in "abcdef" for c in v)


def nc_routes(path,data):
    empty=dict(version=1,revision=0,bot=data["bot"],owner=data["owner"],routes={})
    if not path.exists() and not path.is_symlink():
        return empty
    try:
        if not path.is_file() or path.is_symlink() or path.stat().st_size>1024*1024:
            raise ValueError
        cfg=json.loads(path.read_bytes())
        if (not isinstance(cfg,dict) or set(cfg)!=set(empty)
                or any(cfg[k]!=empty[k] for k in ("bot","owner","version"))
                or type(cfg["version"]) is not int or type(cfg["revision"]) is not int or cfg["revision"]<1
                or not isinstance(cfg["routes"],dict)):
            raise ValueError
        for tag,entry in cfg["routes"].items():
            if (not account_key(tag) or not isinstance(entry,dict) or set(entry)!={"user","since"}
                    or type(entry["since"]) is not int or entry["since"]<=0
                    or not isinstance(entry["user"],str) or not entry["user"].isascii()
                    or not entry["user"].isdecimal() or entry["user"].startswith("0")
                    or int(entry["user"])>=2**63 or entry["user"]==data["bot"]):
                raise ValueError
        return cfg
    except (ValueError, OSError):
        raise Problem(409,"无法核对原账号分配，已停止读写，请检查服务配置") from None


def nc_accounts(data,body):
    # Request the current roster directly. No client-supplied account names,
    # paths or service requests, and no writes to the upstream account store.
    if (body.get("plugin")!="netease" or body.get("owner")!=data["owner"]
            or body.get("bot")!=data["bot"]):
        raise Problem(409,"机器人身份已变化，请刷新")
    fields={"bot","owner","plugin","op"}
    save=body.get("op")=="setAccount"
    friends={i["id"] for i in data["friends"] if i["id"]!=data["bot"]}
    if save:
        fields.update(("key","user","revision"))
        key,user=body.get("key"),body.get("user")
        if (not account_key(key) or not account_key(body.get("revision"))
                or not isinstance(user,str) or (user and user not in friends)):
            raise Problem(400,"请选择当前 QQ 好友或取消分配")
    if set(body)!=fields or body.get("op") not in ("setAccount","getAccounts"):
        raise Problem(400,"不支持的账号操作")
    req=dict(op="getPeriodic",plugin="netease",bot=data["bot"],owner=data["owner"],accounts=True)
    try:
        reply=exchange(json.dumps(req).encode()+b"\n")
    except (OSError,ValueError,Problem):
        raise Problem(503,"暂时无法读取网易云账号，请稍后刷新。分配未修改。") from None
    if (not isinstance(reply,dict) or reply.get("ok") is not True or not isinstance(reply.get("accounts"),list)
            or type(reply.get("reports")) is not bool or type(reply.get("ownerNotify")) is not bool):
        raise Problem(503,"暂时无法确认网易云账号，请稍后刷新")
    roster=reply["accounts"]
    active=set()
    for item in roster:
        if (not isinstance(item,dict) or set(item)!={"name","key","main"}
                or type(item["main"]) is not bool or not isinstance(item["name"],str)
                or not 0<len(item["name"])<=48 or not item["name"].isprintable()):
            raise Problem(409,"网易云账号信息不完整，请刷新")
        tag=item["key"]
        if tag is not None:
            if not account_key(tag) or tag in active:
                raise Problem(409,"网易云账号信息不一致，请刷新")
            active.add(tag)

    def revision(book):
        return hashlib.sha256(json.dumps([book,roster],sort_keys=True).encode()).hexdigest()[:24]

    path=POLICY.with_name("netease.json")
    with LOCK:
        book=nc_routes(path,data)
        routes=book["routes"]
        if save:
            if body["revision"]!=revision(book):
                raise Problem(409,"账号或分配已变化，请刷新后重选")
            if user and key not in active or not user and key not in routes:
                raise Problem(409,"账号已失效，请刷新")
            if user!=routes.get(key,{}).get("user"):
                if user:
                    routes[key]=dict(user=user,since=int(time.time()*1000))
                else:
                    del routes[key]
                book["revision"]+=1
                try:
                    controls.write(path,book)
                except (controls.Invalid,OSError):
                    raise Problem(503,"保存失败，请刷新后核对原分配") from None
        items=[]
        for item in roster:
            route=routes.get(item["key"])
            items.append(dict(item,user=route["user"] if route else "",inactive=False))
        for lost,route in routes.items():
            if lost not in active:
                items.append(dict(key=lost, name="原账号待核验", main=False,user=route["user"],inactive=True))
        return dict(ok=True,revision=revision(book),accounts=items,
                    reports=reply["reports"],ownerNotify=reply["ownerNotify"])


def feed_probe(kind,address,read):
    # This dedicated socket serves only public-feed validation and text previews.
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as conn:
            conn.settimeout(16 if read else 3)
            conn.connect("/feed-ipc/preview.sock")
            conn.sendall(json.dumps(dict(kind=kind,address=address,read=read)).encode()+b"\n")
            with conn.makefile("rb") as stream:
                reply=json.loads(stream.readline(8192))
        if not isinstance(reply,dict):
            raise ValueError
    except (ValueError,OSError,AttributeError):
        raise Problem(503,"暂时联系不上订阅读取器，请稍后再试")
    if reply.get("error")=="address":
        raise Problem(400,"地址不可用，请使用公开 HTTPS 订阅源或支持的 RSSHub 路由，勿带凭据")
    if reply.get("error")=="busy":
        raise Problem(503,"订阅读取器繁忙，请稍后再试")
    if not read and reply=={"ok":True}:
        return reply
    if read and isinstance(reply.get("entries"),list) and len(reply["entries"])<=3 and all(
            isinstance(e,dict) and set(e)=={"title","summary"}
            and all(isinstance(x,str) for x in e.values()) for e in reply["entries"]):
        return dict(entries=reply["entries"])
    raise Problem(502,"未读到有效订阅，请检查来源、网络或站点访问限制")


def periodic(data,body):
    if body.get("op") in ("getAccounts","setAccount"):
        return nc_accounts(data,body)
    if body.get("bot")!=data["bot"] or body.get("owner")!=data["owner"]:
        raise Problem(409,"身份已经变化，请刷新")
    keys={"op","bot","owner","plugin"}
    if body.get("plugin") not in PLUGINS:
        raise Problem(400,"请选择有效插件")
    if body.get("op")=="setPeriodic":
        keys.update(("field","enabled","revision"))
        rev=body.get("revision")
        if (type(body.get("enabled")) is not bool or body.get("field") not in ("auto","report")
                or not isinstance(rev,str) or len(rev)!=24 or any(not ("0" <= c <= "9" or "a" <= c <= "f") for c in rev)):
            raise Problem(400,"请检查任务设置")
    elif body.get("op")!="getPeriodic":
        raise Problem(400,"不支持的操作")
    if set(body)!=keys:
        raise Problem(400,"任务字段不正确")
    result=exchange(json.dumps(body).encode()+b"\n")
    if not result.get("ok"):
        raise Problem(503,"未确认任务状态，请刷新核对")
    return result


def voices(data,body):
    if body.get("bot")!=data["bot"] or body.get("owner")!=data["owner"]:
        raise Problem(409,"登录身份已变化，请刷新名单")
    fields={"op","bot","owner"}
    edit=body.get("op") in ("setVoice","setSpeech")
    if body.get("op")=="setSpeech":
        fields.update(("scope","id","settings","revision"))
        if (body.get("scope")!="groups" or not isinstance(body.get("id"),str)
                or body["id"] not in {x["id"] for x in data["groups"]}):
            raise Problem(403,"只能为当前群聊设置转语音")
        s=body.get("settings")
        if (type(body.get("revision")) is not int or not 0<=body["revision"]<2**53
                or not isinstance(s,dict) or set(s)!={"manual","automatic","probability","cooldown"}
                or type(s["manual"]) is not bool or type(s["automatic"]) is not bool
                or type(s["probability"]) is not int or not 0<=s["probability"]<=100
                or type(s["cooldown"]) is not int or not 0<=s["cooldown"]<=1440):
            raise Problem(400,"请核对语音设置，概率为 0–100%，冷却为 0–1440 分钟，均须填写整数")
    elif edit:
        fields.update(("scope","id","role","dm","revision"))
        scope=body.get("scope")
        target=body.get("id")
        if (scope not in ("groups","friends") or not isinstance(target,str)
                or target not in {x["id"] for x in data[scope]}
                or scope=="friends" and target==data["bot"]):
            raise Problem(403,"只能设置当前好友和群聊")
        if (body.get("role") not in ("cirno","keine") or type(body.get("dm")) is not bool
                or body["dm"] and (scope!="friends" or target==data["owner"])
                or type(body.get("revision")) is not int or not 0<=body["revision"]<2**53):
            raise Problem(400,"请核对人格与私聊问答设置")
    if set(body)!=fields or body["op"] not in ("voices","setVoice","setSpeech"):
        raise Problem(400,"人格设置格式不正确")
    try:
        reply=exchange(json.dumps(body).encode()+b"\n")
    except (OSError,ValueError):
        raise Problem(503,"未收到人格设置结果，请刷新后核对")
    if edit and reply.get("ok") is True:
        return dict(ok=True,message=reply.get("message","已更新"))
    if not edit and type(reply.get("revision")) is int and all(
            isinstance(reply.get(k),dict) for k in ("groups","friends")):
        return dict(revision=reply["revision"],**{
            k:{x["id"]:reply[k][x["id"]] for x in data[k] if x["id"] in reply[k]}
            for k in ("groups","friends")})
    raise Problem(503,"暂时无法核实人格设置")


def quota(data,body):
    if body.get("bot")!=data["bot"] or body.get("owner")!=data["owner"]:
        raise Problem(409,"机器人身份已变化，请刷新")
    op=body.get("op")
    common={"bot","owner","op","revision"}
    def integer(key,low=1,high=2**53-1):
        return type(body.get(key)) is int and low<=body[key]<=high
    if not integer("revision",0):
        raise Problem(400,"请刷新额度后再试")
    if op in ("weekOnly","grant"):
        member=body.get("member")
        if (not isinstance(member,str) or not member.isascii() or not member.isdecimal()
                or len(member)>19 or not 0<int(member)<2**63 or str(int(member))!=member
                or member in (data["bot"],data["owner"])):
            raise Problem(400,"请重新选择普通成员")
        friend=any(x["id"]==member for x in data["friends"])
    if op in ("weekOnly","fiveHour") and type(body.get("enabled")) is not bool:
        raise Problem(400,"请确认开关状态")
    if op=="quota":
        if (set(body)!=common|{"pool","personal","weekTokens"} or not integer("pool")
                or not integer("personal") or not integer("weekTokens")):
            raise Problem(400,"三项额度均需填写正整数 Token，请刷新后重试")
    elif op=="artLimit":
        if (set(body)!=common|{"personal","total"} or not integer("personal",1,9999)
                or not integer("total",0,9999)):
            raise Problem(400,"请检查每人和全体每日绘图张数。全体填 0 可暂停绘图。")
    elif op=="fiveHour":
        if set(body)!=common|{"enabled"}:
            raise Problem(400,"开关请求格式不正确")
    elif op in ("quotaMembers","weekOnly"):
        source=body.get("source")
        group=isinstance(source,str) and any(g["id"]==source for g in data["groups"])
        if op=="quotaMembers":
            if set(body)!=common|{"source"} or not group:
                raise Problem(400,"请选择当前群聊")
        elif (set(body)!=common|{"source","member","enabled"}
                or (source!="roster" and not group and not (source=="friends" and friend))):
            raise Problem(400,"请从当前名单、好友或群成员中选择")
    elif op=="grant":
        target=body.get("target")
        if (target!="private" if friend else target not in [g["id"] for g in data["groups"]]):
            raise Problem(409,"请刷新名单后核对通知对象")
        if set(body)!=common|{"member","target"}:
            raise Problem(400,"请重新选择普通成员")
    else:
        raise Problem(400,"未知额度操作")
    try:
        response=exchange(json.dumps(body).encode()+b"\n")
    except (OSError,ValueError):
        raise Problem(503,"未收到额度操作结果，请先刷新核对")
    if op=="quotaMembers":
        if not isinstance(response.get("items"),list):
            raise Problem(503,"无法取得群成员，请刷新后再试")
        return dict(items=response["items"])
    if response.get("ok") is not True or response.get("revision")!=body["revision"]+1:
        raise Problem(409,"额度操作结果未确认，请先刷新")
    if op=="grant":
        if response.get("silent") is True:
            return dict(ok=True,notified=False,silent=True)
        return dict(ok=True,notified=response.get("notified") is True)
    return dict(ok=True)


def art_members(data,art):
    """Whitelist aggregate counts and current group cards for the signed-in console."""
    members,groups=art.get("members"),art.get("groups")
    if not isinstance(members,dict) or not isinstance(groups,list):
        return {}
    current={g["id"] for g in data["groups"]}
    allowed={g for g in groups if isinstance(g,str) and g in current}
    rows={}
    for uid,m in members.items():
        if (not isinstance(uid,str) or not uid.isascii() or not uid.isdecimal() or uid.startswith("0")
                or len(uid)>19 or uid in (data["owner"],data["bot"]) or not isinstance(m,dict)):
            return {}
        used,direct,rooms=m.get("used"),m.get("direct"),m.get("rooms")
        if (type(used) is not int or used<1 or type(direct) is not int or direct<0
                or not isinstance(rooms,dict) or any(type(n) is not int or n<=0 for n in rooms.values())
                or sum(rooms.values())+direct!=used or not isinstance(m.get("groups"),list)):
            return {}
        names={}
        for entry in m["groups"]:
            if (isinstance(entry,dict) and isinstance(entry.get("id"),str)
                    and entry["id"] in allowed and isinstance(entry.get("name"),str)):
                names[entry["id"]]=entry["name"][:80]
        rows[uid]=dict(used=used,remaining=max(0,art["personal"]-used),direct=direct,
                       rooms={k:n for k,n in rooms.items() if k in allowed},names=names)
    if sum(row["used"] for row in rows.values())!=art["used"]:
        return {}
    return dict(members=rows,groups=sorted(allowed))


def usage(data,body):
    if set(body)!={"bot","owner","filter","period"} or body["period"] not in ("1h","24h","7d","30d"):
        raise Problem(400,"用量查询格式不正确")
    if body["bot"]!=data["bot"] or body["owner"]!=data["owner"]:
        raise Problem(409,"机器人身份已变化，请刷新")
    scope=body["filter"]
    if not isinstance(scope,str) or (scope not in ("all","private","system")
                                      and scope not in {g["id"] for g in data["groups"]}):
        raise Problem(403,"无法查看此范围的用量")
    packet=json.dumps(dict(body,op="usage")).encode()+b"\n"
    result=exchange(packet)
    if not isinstance(result.get("report"),dict):
        raise Problem(503,"用量统计暂时不可用")
    out={k:result[k] for k in ("report","quota","start","step","now")}
    art=result.get("art")
    keys=("personal","total","used","revision","until")
    if isinstance(art,dict) and all(type(art.get(k)) is int and art[k]>=0 for k in keys):
        out["art"]={k:art[k] for k in keys}
        out["art"].update(art_members(data,art))
    return out


def verify_password(ip,user,password,config,status):
    now=time.monotonic()
    with LOCK:
        attempts=[at for at in ATTEMPTS.get(ip,[]) if now-at<300]
        if len(attempts)>=8:
            raise Problem(429,"尝试过多，请 5 分钟后再试")
        ATTEMPTS[ip]=attempts+[now]
        if not isinstance(password,str) or len(password)>256:
            raise Problem(400,"请输入密码")
        digest=hashlib.scrypt(password.encode(),salt=bytes.fromhex(config["salt"]),
                              n=2**15,r=8,p=1,maxmem=64*1024*1024)
        if not hmac.compare_digest(digest.hex(),config["hash"]) or user!=config["user"]:
            raise Problem(status,"用户名或密码有误")
        ATTEMPTS.pop(ip,None)


def login(ip,body,config):
    verify_password(ip,body.get("user"),body.get("password"),config,401)
    now=time.monotonic()
    with LOCK:
        key=secrets.token_urlsafe(32)
        while len(SESSIONS)>=32:
            SESSIONS.pop(next(iter(SESSIONS)))
        SESSIONS[key]=(ip,now+3600)
        return key


DEVICES=Path("/sessions/devices.json")
# Browser retention is renewed only on authenticated HTTPS requests.
REMEMBER_AGE=365*24*60*60


def device_id(key,config):
    if not key or len(key)>128 or not key.isascii():
        return None
    return hmac.new(bytes.fromhex(config["hash"]),key.encode(),hashlib.sha256).hexdigest()


def devices():
    if not DEVICES.exists():
        return []
    data=json.loads(DEVICES.read_text())
    if not isinstance(data,list) or any(not isinstance(i,str) or len(i)!=64 for i in data):
        raise Problem(503,"无法读取设备登录记录")
    return data


def change_device(key,config,enable):
    digest=device_id(key,config)
    if digest is None:
        return
    with LOCK:
        data=devices()
        if (digest in data)==enable:
            return
        if enable:
            data.append(digest)
        else:
            data.remove(digest)
        temp=DEVICES.with_suffix(".new")
        with temp.open("w") as f:
            if hasattr(os,"fchmod"):
                os.fchmod(f.fileno(),0o600)
            json.dump(data,f)
            f.flush()
            os.fsync(f.fileno())
        temp.replace(DEVICES)


def valid_session(key,ip,config):
    with LOCK:
        user,until=SESSIONS.get(key,(None,0))
        if user==ip and time.monotonic()<until:
            return False,until
        digest=device_id(key,config)
        if digest and digest in devices():
            return True,None
        raise Problem(401,"请先登录")


EMOJI_SOCKET=Path("/emoji-admin/manage.sock")
UPLOAD_SIZE=15*1024*1024
UPLOAD_SLOT=threading.BoundedSemaphore(1)


def emoji(body,upload):
    """Only the authenticated console may call the gateway's admin socket."""
    op=body.get("op")
    allowed=("add",) if upload else ("list","thumb","edit","disable","enable")
    if op not in allowed:
        raise Problem(400,"表情操作无效")
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
            sock.settimeout(90 if upload else 30)
            sock.connect(str(EMOJI_SOCKET))
            sock.sendall(json.dumps(body,ensure_ascii=False).encode()+b"\n")
            with sock.makefile("rb") as stream:
                line=stream.readline(4*1024*1024)
                if not line.endswith(b"\n"):
                    raise ValueError
                data=json.loads(line)
        if data.get("ok") is not True:
            if data.get("error")=="conflict":
                raise Problem(409,"表情已变动，请刷新后重试")
            if data.get("error")=="invalid":
                raise Problem(400,"请检查名称、标签或图片格式、尺寸与元数据")
            raise Problem(503,"表情库暂不可用，请先刷新核对结果")
        return data
    except (OSError,ValueError,AttributeError) as exc:
        raise Problem(503,"无法确认操作结果，请刷新表情库后核对") from exc


class Handler(BaseHTTPRequestHandler):
    server_version="Cirno"
    sys_version=""
    def log_message(self,*args):
        pass

    def reply(self,code,data,mime="application/json",session_key=None,remember=False):
        if isinstance(data,dict):
            data=json.dumps(data,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; img-src 'self' blob: data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
        if session_key is not None:
            self.send_header("Set-Cookie",f"__Host-cirno={session_key}; Path=/; Max-Age={(REMEMBER_AGE if remember else 3600) if session_key else 0}; HttpOnly; Secure; SameSite=Strict")
        self.end_headers()
        self.wfile.write(data)

    def handle_request(self):
        if self.headers.get("Host")!=self.server.authority:
            raise Problem(403,"访问地址不匹配")
        if self.command=="GET" and self.path in ASSETS:
            file,mime=ASSETS[self.path]
            return self.reply(200,(ROOT/file).read_bytes(),mime)
        if self.command!="POST" or self.path not in ("/api/login","/api/logout","/api/data","/api/save","/api/profiles","/api/voices","/api/usage","/api/quota","/api/maintenance","/api/workbench","/api/emoji","/api/emoji-upload","/api/features","/api/periodic","/api/diary"):
            raise Problem(404,"页面不存在")
        if (self.headers.get("Origin")!="https://"+self.server.authority or
            self.headers.get("X-Cirno")!="1" or self.headers.get_content_type()!="application/json"):
            raise Problem(403,"请求来源不匹配")
        size=int(self.headers.get("Content-Length","0"))
        upload=self.path=="/api/emoji-upload"
        if not 0<size<=(UPLOAD_SIZE if upload else 256*1024) or "Transfer-Encoding" in self.headers:
            raise Problem(400,"请求大小不正确")
        ip=self.client_address[0]
        session=SimpleCookie(self.headers.get("Cookie","")).get("__Host-cirno")
        key=session.value if session else ""
        config=self.server.config
        if upload:
            with LOCK:
                valid_session(key,ip,config)
            if not UPLOAD_SLOT.acquire(blocking=False):
                raise Problem(429,"已有表情正在上传，请稍候")
            try:
                body=self.read_json(size)
                with LOCK:
                    valid_session(key,ip,config)
                return self.reply(200,emoji(body,True))
            finally:
                UPLOAD_SLOT.release()
        body=self.read_json(size)
        if self.path=="/api/login":
            remember=body.get("remember") is True
            new=login(ip,body,config)
            with LOCK:
                if remember:
                    SESSIONS.pop(new,None)
                    change_device(new,config,True)
                SESSIONS.pop(key,None)
                change_device(key,config,False)
            return self.reply(200,{},session_key=new,remember=remember)
        with LOCK:
            remember,until=valid_session(key,ip,config)
            if self.path=="/api/logout":
                if remember:
                    change_device(key,config,False)
                SESSIONS.pop(key,None)
                return self.reply(200,{},session_key="")
        return self.authenticated(body,ip,config,lambda:valid_session(key,ip,config),remember,until,key)

    def authenticated(self,body,ip,config,recheck,remember,until,key=None):
        """Shared operations. Each transport supplies its own authenticated request guard."""
        if self.path=="/api/emoji":
            return self.reply(200,emoji(body,False))
        if self.path=="/api/maintenance":
            data=maintenance(body)
            try:
                data["desk"]=bridge(dict(op="view"))
            except Problem:
                data["desk"]=None
            return self.reply(200,data)
        if self.path=="/api/workbench":
            return self.reply(200,submit(body,ip,config,recheck,key))
        data=contacts(self.path in ("/api/save","/api/features") or body.get("op") in ("setPeriodic","setAccount") or body.get("refresh") is True)
        if self.path=="/api/features" and body.get("op") in controls.FEED_OPS:
            try:
                with LOCK:
                    if recheck()!=(remember,until):
                        raise Problem(401,"请重新登录")
                    if body["op"]!="feedPreview":
                        return self.reply(200,controls.feeds(POLICY.with_name("subscriptions.json"),data,body,feed_probe))
                result=controls.feeds(POLICY.with_name("subscriptions.json"),data,body,feed_probe)
                with LOCK:
                    if recheck()!=(remember,until):
                        raise Problem(401,"请重新登录")
                return self.reply(200,result)
            except controls.Invalid as exc:
                raise Problem(exc.status,str(exc))
        with LOCK:
            if recheck()!=(remember,until):
                raise Problem(401,"请重新登录")
            rules=apply(data,body) if self.path=="/api/save" else current(data)
            if self.path=="/api/features":
                try:
                    result=controls.update(POLICY.with_name("features.json"),data,body)
                except controls.Invalid as exc:
                    raise Problem(exc.status,str(exc))
                return self.reply(200,result)
        if self.path=="/api/diary":
            result=diary(data,body)
        elif self.path=="/api/periodic":
            result=periodic(data,body)
        elif self.path=="/api/profiles":
            def ensure_current():
                with LOCK:
                    if recheck()!=(remember,until):
                        raise Problem(401,"请重新登录")
            if body.get("op")=="archive":
                result=archive_action(data,body,ip,key,config,ensure_current)
            else:
                result=profiles(data,body)
                if body.get("op")=="list":
                    # Revalidate the LAN session or Halo peer after the roster lookup.
                    ensure_current()
        elif self.path=="/api/voices":
            result=voices(data,body)
        elif self.path=="/api/quota":
            result=quota(data,body)
        elif self.path=="/api/usage":
            result=usage(data,body)
        else:
            try:
                settings,catalog=controls.preferences(POLICY.with_name("features.json"),data)
            except controls.Invalid:
                # Keep the workbench reachable if a preference file needs repair.
                settings,catalog=None,controls.PAGES
            result=dict(directory=data,policy=rules,remember=remember,settings=settings,catalog=catalog,
                        remaining=None if remember else max(1,int(until-time.monotonic())))
        return self.reply(200,result,session_key=key if remember else None,remember=remember)

    def read_json(self,size):
        self.body_started=True
        try:
            body=json.loads(self.rfile.read(size))
            if isinstance(body,dict):
                return body
        except (ValueError,RecursionError):
            pass
        raise Problem(400,"请求格式错误")

    def do_GET(self):
        try:
            self.handle_request()
        except Problem as exc:
            # A small unread POST in a separate TLS record can reset the
            # connection before the browser receives the rejection.
            if self.command=="POST" and not getattr(self,"body_started",False):
                try:
                    size=int(self.headers.get("Content-Length","0"))
                    if 0<size<=16*1024 and "Transfer-Encoding" not in self.headers:
                        self.connection.settimeout(1)
                        self.rfile.read(size)
                except (OSError,ValueError):
                    pass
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
    with start(json.loads(Path("/private/login.json").read_text()),"/private/lan.crt","/private/lan.key") as server:
        if FEED.with_name("portal.uid").exists():
            import sys
            try:
                import portal
                portal.start(sys.modules[__name__],server.config,FEED.with_name("portal.uid"))
            except Exception:
                # An unavailable optional bridge must not take the LAN console down.
                print("Halo console transport unavailable",file=sys.stderr)
        server.serve_forever()
