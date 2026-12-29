"""Run inside the Cirno image with a fake OneBot, never on the real QQ socket."""
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

import websockets

OWNER, BOT = 11, 81
CHAT_GROUP, SETUP_GROUP = 41, 42
if "--plugins" in sys.argv:
    import tomllib
    OWNER, = tomllib.loads(Path("/test-owner.toml").read_text())["owner_qq"]


async def run():
    if "--memory" in sys.argv:
        assert "--live-model" in sys.argv and "--plugins" not in sys.argv
        os.environ["CIRNO_QQ_MEMORY"]="1"
    peers, replies = set(), asyncio.Queue()
    if "--speech" in sys.argv:
        assert "--dialogue" in sys.argv and os.environ["CIRNO_PLUGIN_SOCKET"] == "/ipc/test.sock"
        os.environ["CIRNO_QQ_MEMORY"]="1"
    lookups = []
    history_calls = []
    history = []
    if "--cache-bench" in sys.argv:
        sys.argv.append("--room-history")
    if "--room-history" in sys.argv or "--profiles" in sys.argv or "--profile-model" in sys.argv:
        assert "--dialogue" in sys.argv and "--plugins" not in sys.argv
        os.environ["CIRNO_QQ_MEMORY"] = "1"

    friends=[]
    async def adapter(ws):
        peers.add(ws)
        try:
            async for line in ws:
                obj = json.loads(line)
                action, args = obj["action"], obj["params"]
                data = {}
                if "--quota-cards" in sys.argv:
                    if action=="get_friend_list":
                        data=friends
                    if action=="get_group_member_list":
                        user=dict(card="冰湖",nickname="小雪")
                        user["user_id"]=member
                        data=[user]
                if action == "get_group_msg_history":
                    history_calls.append(args["group_id"])
                    data = dict(messages=history[-args["count"]:])
                if action == "get_msg":
                    mid = int(args["message_id"])
                    lookups.append(mid)
                    data = dict(message_type="group",group_id=CHAT_GROUP if mid != 509 else SETUP_GROUP,
                                message_id=mid,sender=dict(user_id=OWNER+3,nickname="Other"),
                                message=[dict(type="text",data=dict(text=f"测试数字是{mid}。"))])
                    if mid in (520,521,522,523,524):
                        data["sender"]["user_id"]=BOT
                        if mid==521:
                            data["group_id"]=json.loads(Path("mentions.json").read_text())["group"]
                        if mid==522: data["user_id"]=OWNER
                        if mid==523: data["message_id"]=520
                        if mid==524: data["group_id"]+=1
                    if mid==525:
                        data["message"].insert(0,dict(type="reply",data=dict(id="520")))
                    if "--speech" in sys.argv:
                        phrases = {526: "三回も飛ぶよ！", 527: "こんにちは 안녕", 528: "Bonjour le monde",
                                   529: "I love ice cream!", 530: "Hello, チルノ！", 531: "パスワード"}
                        if mid in phrases:
                            data["message"][0]["data"]["text"] = phrases[mid]
                            if mid in (526,527,528):
                                data["sender"]["user_id"] = BOT
                if action == "get_login_info":
                    data = {"nickname": "Cirno", "user_id": BOT}
                if action == "set_input_status" and args.get("user_id") == OWNER:
                    data = {}
                elif action.startswith("send") or action.startswith("set_"):
                    replies.put_nowait((action, args))
                    data = {"message_id": 123}
                failed="--quota-cards" in sys.argv and action=="send_private_msg" and "送来了一张" in str(args)
                await ws.send(json.dumps(dict(status="failed" if failed else "ok",
                    retcode=1 if failed else 0, echo=obj["echo"], data=data)))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)

    async def send(mid, text, uid=OWNER, kind="private", subtype="friend", mention=BOT, quote=False, gid=SETUP_GROUP):
        msg = [{"type":"text", "data":{"text": text}}]
        o = dict(time=int(time.time()), self_id=BOT, post_type="message", message_type=kind,
                 sub_type=subtype, message_id=mid, user_id=uid, raw_message=text,
                 font=0, sender=dict(user_id=uid, nickname="Tester"), message=msg)
        if kind == "group":
            o["group_id"] = gid
            for mention in (mention if isinstance(mention,tuple) else (mention,)):
                if mention is None: continue
                msg.insert(0, {"type":"at", "data":{"qq":str(mention)}})
            if quote:
                msg.insert(0, {"type":"reply","data":{"id":str(505 if quote is True else quote)}})
        if "--room-history" in sys.argv and kind == "group":
            history.append(dict(o,message_seq=len(history)+1))
        for ws in list(peers):
            await ws.send(json.dumps(o,ensure_ascii=False))

    async def receive(timeout=6):
        action, params = await asyncio.wait_for(replies.get(), timeout)
        assert action in ("send_private_msg","send_msg") and params.get("user_id") == OWNER, action
        msg = params["message"]
        return msg if isinstance(msg,str) else "".join(
            x["data"]["text"] for x in msg if x["type"]=="text")

    async def group_reply(timeout=8,gid=SETUP_GROUP):
        action, params = await asyncio.wait_for(replies.get(), timeout)
        assert action in ("send_group_msg","send_msg") and params.get("group_id")==gid, action
        msg=params["message"]
        if isinstance(msg,str):
            return msg
        return "".join(x["data"]["text"] for x in msg if x["type"]=="text")

    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        for sub in ["workspace","empty","state"]:
            Path(sub).mkdir()
        config = Path("/app/cirno.template.toml").read_text().replace("/app/data", td).replace("/app/persona/", "/app/")
        if "--mentions" in sys.argv and "allow_owner_group_mentions" not in config:
            config = "allow_owner_group_mentions = true\n" + config
        mentions = "allow_owner_group_mentions = true" in config
        if "--speech" in sys.argv:
            config=config.replace('bin = "/usr/local/bin/codex"', 'bin = "/usr/bin/python3"')
            config=config.replace('args = ["app-server"', 'args = ["/check.py","speech-model"')
            assert '"/check.py"' in config and Path("/check.py").exists()
        config, count = re.subn(r"(?m)^owner_qq = .*?$", f"owner_qq = [{OWNER}]", config)
        assert count == 1
        Path("cirno.toml").write_text(config)
        Path("kovi.plugin.toml").write_bytes(Path("/app/kovi.plugin.toml").read_bytes())
        Path("kovi.conf.toml").write_text(f"""[config]
main_admin={OWNER}
admins=[]
debug=false
[server]
host="127.0.0.1"
port=31337
path="/"
all_in_one=true
secure=false
access_token="dummy"
""")
        decisions = []
        if "--dialogue" in sys.argv:
            os.environ["CIRNO_DECISION_SOCKET"] = td + "/decision.sock"
            Path("mentions.json").write_text(json.dumps(dict(group=SETUP_GROUP,public_mentions=True,aliases=["琪露诺","TestBot"])))
            async def decide(reader, writer):
                key = (await reader.readline()).decode().strip()
                decisions.append(key)
                if "--cache-bench" in sys.argv or "--memory" in sys.argv or "--speech" in sys.argv:
                    writer.write(b"C")
                elif "--drawing" in sys.argv and key.endswith((" 41", " 42")):
                    writer.write(b"0" if "--art-ordinary" in sys.argv else b"D")
                else:
                    writer.write(b"1" if key.endswith((" 70", " 71", " 75", " 76", " 77", " 83", " 103", " 104")) else b"0")
                await writer.drain()
                writer.close()
            decision_server = await asyncio.start_unix_server(decide, os.environ["CIRNO_DECISION_SOCKET"])
        plugin_requests = []
        if "--plugins" in sys.argv:
            # A second bot must never consume the live bot's pending reports.
            target = os.environ["CIRNO_PLUGIN_SOCKET"]
            os.environ["CIRNO_PLUGIN_SOCKET"] = td + "/test.sock"
            async def relay(reader, writer):
                backend = None
                try:
                    line = await reader.readline()
                    req = json.loads(line)
                    if req.get("poll"):
                        await asyncio.sleep(20)
                        writer.write(b"\\x00\\x00\\x00\\x02[]")
                        await writer.drain()
                        return
                    plugin_requests.append(req.get("command"))
                    if req.get("owner") != str(OWNER):
                        return
                    if req.get("op") == "skd_v2":
                        if (req.get("member") != str(OWNER) or req.get("action") != "status"
                                or req.get("private") is not True):
                            return
                    elif req.get("command") not in ("网易云状态","电费 历史","插件","电费"):
                        return
                    source, backend = await asyncio.open_unix_connection(target)
                    backend.write(line)
                    await backend.drain()
                    size = await source.readexactly(4)
                    writer.write(size + await source.readexactly(int.from_bytes(size, "big")))
                    await writer.drain()
                    backend.write(await reader.readexactly(1))
                    await backend.drain()
                finally:
                    if backend:
                        backend.close()
                    writer.close()
            proxy = await asyncio.start_unix_server(relay, os.environ["CIRNO_PLUGIN_SOCKET"])
        async with websockets.serve(adapter, "127.0.0.1", 31337, max_size=16*1024*1024):
            proc = await asyncio.create_subprocess_exec("cirno")
            try:
                for _ in range(60):
                    if len(peers)>=2: break
                    await asyncio.sleep(.1)
                print("OneBot sockets",len(peers),flush=True)
                assert peers
                await asyncio.sleep(.6)
                if "--speech" in sys.argv:
                    import base64
                    room=CHAT_GROUP
                    Path("presence").mkdir(exist_ok=True)
                    async def rpc(**changes):
                        identity=dict(bot=str(BOT),owner=str(OWNER))
                        Path("presence/ids.json").write_text(json.dumps(dict(**identity,
                            groups=[str(room),str(room-1)],friends=[str(OWNER)],timestamp=int(time.time()))))
                        req=dict(op="voices",**identity)
                        if changes:
                            req.update(op="setSpeech",scope="groups",id=str(room),**changes)
                        r,w=await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
                        w.write(json.dumps(req).encode()+b"\n")
                        await w.drain()
                        resp=json.loads(await asyncio.wait_for(r.read(),5))
                        w.close()
                        return resp
                    async def ask(mid,user=OWNER,ref=520,at=None,gid=room):
                        await send(mid,"转语音",user,"group","normal",mention=at,quote=ref,gid=gid)
                    async def record(label=None):
                        action,args=await asyncio.wait_for(replies.get(),40)
                        assert action=="send_group_msg" and args["group_id"]==room,action
                        part,=args["message"]
                        assert part["type"]=="record",str(part)[:100]
                        file=part["data"]["file"]
                        assert file.startswith("base64://")
                        buf=base64.b64decode(file[9:],validate=True)
                        assert buf.startswith(b"\x02#!SILK_V3") and len(buf)>100
                        if label:
                            (Path("/test-media")/(label+".silk")).write_bytes(buf)
                        print("SILK bytes",len(buf),flush=True)
                    initial=await rpc()
                    def prefs(manual,automatic,probability=10,cooldown=10):
                        return dict(manual=manual,automatic=automatic,probability=probability,cooldown=cooldown)
                    assert initial["groups"][str(room)]["speech"]==prefs(False,False)
                    await ask(701,OWNER+1)
                    await ask(702,ref=505)
                    await ask(703,ref=505,at=OWNER+3)
                    await ask(704,ref=False,at=BOT)
                    for ref in (522,523,524):
                        await ask(200+ref,ref=ref)
                    await asyncio.sleep(.8)
                    assert replies.empty()
                    await ask(705)
                    await record()
                    await asyncio.sleep(5.1)
                    await ask(705)
                    await asyncio.sleep(.3)
                    assert replies.empty()
                    await ask(706,ref=505,at=(BOT,OWNER+3))
                    await record()
                    rev=initial["revision"]
                    assert (await rpc(settings=prefs(True,False),revision=rev))["ok"]
                    assert not (await rpc(settings=prefs(False,True),revision=rev)).get("ok")
                    opened=await rpc()
                    assert opened["groups"][str(room)]["speech"]==prefs(True,False)
                    assert opened["groups"][str(room-1)]["speech"]==prefs(False,False)
                    await ask(707,OWNER+1)
                    await record()
                    assert not decisions
                    async def chat(mid, gid, actor, expect_audio, line="大妖精，你快看！", label=None):
                        Path("/test-media/speech-reply.txt").write_text(line)
                        await send(mid,"晚上好呀",actor,"group","normal",gid=gid)
                        answer=await group_reply(20,gid)
                        assert line in answer,answer[:80]
                        if expect_audio:
                            await record(label)
                        await asyncio.sleep(1.1)
                        assert replies.empty()
                    def hits(gid):
                        return (i for i in range(800,1000)
                                if ((gid ^ i)*0x9e3779b9 & 0xffffffff)<0xffffffff//10)
                    eligible=hits(room)
                    await chat(next(hits(room-1)),room-1,OWNER,False)
                    await chat(next(eligible),room,OWNER+1,False)
                    async def update(settings):
                        v=(await rpc())["revision"]
                        assert (await rpc(settings=settings,revision=v))["ok"]
                        groups=(await rpc())["groups"]
                        assert groups[str(room)]["speech"]==settings
                        assert groups[str(room-1)]["speech"]==prefs(False,False)
                    await update(prefs(False,True,100,12))
                    await ask(709,OWNER+2)
                    await asyncio.sleep(.7)
                    assert replies.empty()
                    # A filtered Latin utterance must not start a 12-minute cooldown.
                    await chat(1199,room,OWNER+2,False,"Bonjour le monde")
                    await chat(1201,room,OWNER+1,True)
                    await chat(1202,room,OWNER+2,False)
                    await update(prefs(False,True,0,0))
                    await chat(next(eligible),room,OWNER+3,False)
                    await update(prefs(True,True,100,0))
                    await chat(1203,room,OWNER+4,True)
                    await ask(710,OWNER+5)
                    await record()
                    # Skips never occupy the next manual slot. Only the verified
                    # bot quote may omit the mention.
                    await ask(711,OWNER+6,ref=527)
                    await ask(712,OWNER+6,ref=528)
                    await asyncio.sleep(.8)
                    assert replies.empty()
                    await ask(713,OWNER+6,ref=526)
                    await record("manual-ja")
                    await ask(714,OWNER+7,ref=529)
                    await asyncio.sleep(.4)
                    assert replies.empty()
                    await ask(715,OWNER+7,ref=529,at=BOT)
                    await record("manual-en")
                    await ask(716,OWNER+8,ref=530,at=BOT)
                    await record("manual-mixed")
                    await ask(717,OWNER+9,ref=531,at=BOT)
                    assert (await group_reply(8,room)).startswith("⚙ ")
                    await chat(1204,room,OWNER+1,False,"こんにちは 안녕")
                    await chat(1205,room,OWNER+2,False,"Bonjour le monde")
                    await chat(1206,room,OWNER+3,True,"チルノは最強だよ！","auto-ja")
                    await chat(1207,room,OWNER+4,True,"Hello, world!","auto-en")
                    await chat(1208,room,OWNER+5,True,"AIと遊ぼう！","auto-mixed")
                    await update(prefs(True,True,100,10))
                    await chat(1209,room,OWNER+6,False,"Good morning!")
                    print("PASS multilingual quote, automatic replies, unsupported languages and safety",flush=True)
                    print("PASS text before audio, cooldown across members, unselected owner text only",flush=True)
                    await update(prefs(False,False))
                    await ask(708,OWNER+2,ref=505,at=BOT)
                    await asyncio.sleep(.8)
                    assert replies.empty()
                    print("PASS independent switches, probability endpoints and instant cooldown change",flush=True)
                    print("PASS quote speech, verified sender, group switch, revision, deduplication",flush=True)
                    return
                if "--retired-notes" in sys.argv:
                    room=json.loads(Path("mentions.json").read_text())["group"]-1
                    root=Path("state/qq-memory")/str(BOT)/f"group-{room}"
                    root.mkdir(parents=True,exist_ok=True)
                    old=root/"shared.json"
                    old.write_text("invalid legacy file")
                    for mid,body in enumerate(("开启群共享记忆","查看群记忆","群里记住 每周读书","删除群记忆 1","关闭群共享记忆"),301):
                        await send(mid,body,OWNER,"group","normal",gid=room)
                        assert "移除" in await group_reply(5,room)
                    assert old.read_text()=="invalid legacy file"
                    assert not list(Path("state").rglob("calls-*.jsonl"))
                    assert not list(root.glob("profile-*.json"))
                    print("PASS retired commands ignored legacy data without model calls",flush=True)
                    return
                if "--quota-cards" in sys.argv:
                    setup=json.loads(Path("mentions.json").read_text())["group"]
                    room,member=setup-1,OWNER+2
                    Path("presence").mkdir()
                    async def quota(op="usage",**more):
                        Path("presence/ids.json").write_text(json.dumps(dict(bot=str(BOT),owner=str(OWNER),
                            groups=[str(room)],timestamp=int(time.time()))))
                        req=dict(op=op,bot=str(BOT),owner=str(OWNER))
                        if op=="usage":
                            req.update(filter="all",period="1h")
                        r,w=await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
                        w.write(json.dumps(req|more).encode()+b"\n")
                        await w.drain()
                        resp=json.loads(await asyncio.wait_for(r.read(),5))
                        w.close()
                        return resp.get("quota",resp)
                    assert (await quota())["revision"]==0
                    now=int(time.time())
                    ledger=Path("state/qq-codex-guest-quota-v1.json")
                    if "--live-model" in sys.argv:
                        await send(221,"只回答一个汉字：雪",member,"group","normal",gid=room)
                        assert "雪" in await group_reply(150,room)
                        current=await quota()
                        assert current["roster"][str(member)]["name"]=="Tester"
                        assert current["spent"]>0
                        print("PASS model usage and nickname",flush=True)
                    else:
                        ledger.write_text(json.dumps(dict(tokens=dict(used=50,until=now+900,
                            members={str(member):50}),week=dict(used=100*100,until=now+900))))
                    start=await quota()
                    assert start["weekUnit"]=="tokens" and start["weekLimit"]==60*1000*1000
                    assert start["weekUsed"]==start["spent"]>0
                    new=dict(personal=1,pool=start["spent"]+600,weekTokens=start["weekUsed"]+700,revision=0)
                    assert (await quota("quota",**new))["ok"]
                    assert "error" in await quota("quota",**new)
                    result=await quota()
                    assert result["remaining"]==600 and result["weekLimit"]==new["weekTokens"]
                    assert result["roster"][str(member)]["remaining"]==0
                    await send(222,"测试个人上限",member,"group","normal",gid=room)
                    assert "个人额度" in await group_reply(20,room)
                    assert "error" in await quota("grant",member=str(OWNER),revision=1)
                    record=result["roster"][str(member)]
                    assert record["groups"]==[dict(id=str(room),name="冰湖")]
                    if "--live-model" in sys.argv:
                        assert record["lastGroup"]==str(room)
                    else:
                        assert record["lastGroup"] is None
                    grant=dict(member=str(member),revision=1)
                    for bad in ("private",str(setup),str(room-1)):
                        assert "error" in await quota("grant",**grant,target=bad)
                    success=await quota("grant",**grant,target=str(room))
                    assert success["ok"] and success["notified"]
                    action,params=await asyncio.wait_for(replies.get(),5)
                    assert action=="send_group_msg" and params["group_id"]==room
                    at=params["message"][0]
                    assert at["type"]=="at" and at["data"]["qq"]==str(member)
                    assert "送来了一张" in str(params) and "Token" not in str(params)
                    assert "error" in await quota("grant",**grant,target=str(room))
                    before=ledger.read_bytes()
                    await send(801,"查询额度",member,"group","normal",mention=None,gid=room)
                    await send(802,"查询额度",member,"private","group")
                    await send(803,"查询额度",member,"group","normal",gid=setup)
                    await asyncio.sleep(.4)
                    assert replies.empty()
                    await send(804,"查询额度",member,"group","normal",gid=room,quote=True)
                    answer=await group_reply(5,room)
                    assert "还剩 0 / 1" in answer and "重置卡 1 张" in answer and "本周共享剩余 700 /" in answer
                    await send(805,"@琪露诺 我的额度？",member+1,"group","normal",mention=None,gid=room)
                    answer=await group_reply(5,room)
                    assert "重置卡 0 张" in answer and "还剩 1 / 1" in answer
                    await send(806,"查询额度",member)
                    _,params=await asyncio.wait_for(replies.get(),5)
                    assert params["user_id"]==member and "重置卡 1 张" in str(params)
                    await send(807,"查询额度")
                    assert "管理员免限额" in await receive()
                    assert before==ledger.read_bytes() and (await quota())["revision"]==2
                    print("PASS quota lookup, member labels, group notices and authorization",flush=True)
                    await send(223,"使用重置卡",member,"group","normal",mention=None,gid=room)
                    await send(224,"使用重置卡",member,"group","normal",gid=setup)
                    await send(225,"使用重置卡",member,"private","group")
                    await asyncio.sleep(.6)
                    assert replies.empty() and (await quota())["revision"]==2
                    await send(226,"使用重置卡",member+1,"group","normal",gid=room)
                    assert "没有重置卡" in await group_reply(5,room)
                    await send(227,"使用重置卡",member,"group","normal",gid=room)
                    assert "已用一张" in await group_reply(5,room)
                    after=await quota()
                    assert after["roster"][str(member)]["remaining"]==1
                    for k in ("spent","remaining","until","weekUsed","weekUntil"):
                        assert after[k]==result[k]
                    contact={}
                    contact["user_id"]=member
                    friends.append(contact)
                    assert "error" in await quota("grant",member=str(member),target=str(room),revision=3)
                    receipt=await quota("grant",member=str(member),revision=3,target="private")
                    assert receipt["ok"] and not receipt["notified"]
                    action,params=await asyncio.wait_for(replies.get(),5)
                    assert action=="send_private_msg" and params["user_id"]==member and "送来了一张" in str(params)
                    assert (await quota())["roster"][str(member)]["cards"]==1
                    await send(228,"使用重置卡",member)
                    action,params=await asyncio.wait_for(replies.get(),5)
                    assert params.get("user_id")==member and "留着" in str(params)
                    assert (await quota())["revision"]==4
                    book=json.loads(ledger.read_text())
                    book["tokens"]["members"][str(member)]+=1
                    book["tokens"]["used"]+=1
                    ledger.write_text(json.dumps(book))
                    await send(229,"使用重置卡",member)
                    action,params=await asyncio.wait_for(replies.get(),5)
                    assert params.get("user_id")==member and "已用一张" in str(params)
                    assert (await quota())["revision"]==5
                    current=await quota()
                    cap=current["weekUsed"]
                    assert (await quota("quota",personal=800,pool=cap+900,weekTokens=cap,revision=5))["ok"]
                    await send(808,"测试周上限",member+1,"group","normal",gid=room)
                    assert "这周的共享额度用完" in await group_reply(8,room)
                    await send(809,"查询额度",member,"group","normal",gid=room)
                    assert "本周共享剩余 0 /" in await group_reply(5,room)
                    assert (await quota("quota",personal=800,pool=cap+900,weekTokens=cap+50,revision=6))["ok"]
                    await send(810,"查询额度",member,"group","normal",gid=room)
                    assert "本周共享剩余 50 /" in await group_reply(5,room)
                    assert (await quota())["weekUntil"]==start["weekUntil"]
                    print("PASS token weekly lockout, live changes and reset clock",flush=True)
                    print("PASS quota RPC, stale edits, permissions, group and private cards",flush=True)
                    return
                if "--cache-bench" in sys.argv:
                    room=json.loads(Path("mentions.json").read_text())["group"]-1
                    async def speak(mid,text,member=None):
                        await send(mid,text,member or OWNER,"group","normal",mention=None if member else BOT,gid=room)
                        if not member:
                            return await group_reply(165,room)
                    files=Path("state/qq-memory")/str(BOT)/f"group-{room}"
                    files.mkdir(parents=True,exist_ok=True)
                    profile=dict(active=True,recent=[],facts=[],edits={"偏好":"薄荷糖"},cleared=0)
                    (files/f"profile-{OWNER}.json").write_text(json.dumps(profile))
                    assert "移除" in await speak(800,"记住 我偏好蜂蜜糖")
                    assert not list(files.glob("member-*.json"))
                    for i in range(19):
                        await speak(810+i,f"第{i+1}个观测点的同学刚刚到了湖边，大家都在整理借来的三脚架和镜头。风有点大，注意看管器材，不要挡住步道哦。",OWNER+2+i%4)
                    await speak(831,"今晚活动的集合地点是白桦桥，活动编号 517。",OWNER+1)
                    questions=[
                        ("活动的集合地点在哪里？只回答地名。","白桦桥"),
                        ("刚才大家说的活动编号是多少？只回答数字。","517"),
                        ("活动的最新编号改成了多少？只回答数字。","623"),
                        ("按我的个人偏好，应该带什么糖？仅回答糖的名字。","薄荷"),
                        ("按当前群聊，最后通知的集合地点在哪里？只回答地名。","银杏亭")]
                    for i,(q,expected) in enumerate(questions):
                        if i==2:await speak(845,"临时通知，活动编号改为 623。",OWNER+1)
                        if i==4:await speak(846,"最后通知，集合地点改到银杏亭。",OWNER+1)
                        start=time.monotonic()
                        answer=await speak(850+i,q)
                        assert expected in answer, f"unexpected answer at step {i}"
                        print("PASS chat",i,round(time.monotonic()-start,1),flush=True)
                    assert len(history_calls)==len(questions)
                    stats=[]
                    for f in (Path.home()/".codex"/"sessions").rglob("*.jsonl"):
                        last=0
                        for line in f.open("rb"):
                            if b'"token_count"' not in line: continue
                            item=json.loads(line)
                            info=item.get("payload",{}).get("info") or {}
                            total=(info.get("total_token_usage") or {}).get("total_tokens",0)
                            if total<=last:continue
                            last=total
                            u=info["last_token_usage"]
                            stats.append((u["input_tokens"],u["cached_input_tokens"],u["output_tokens"]))
                    print("PASS bench",len(stats),list(map(sum,zip(*stats))),flush=True)
                    for i,usage in enumerate(stats):
                        print("PASS usage",i,*usage,flush=True)
                    assert len(stats)>=len(questions)
                    if "--cache-check" in sys.argv:
                        Path("presence").mkdir()
                        ids=dict(bot=str(BOT),owner=str(OWNER),groups=[str(room)],timestamp=int(time.time()))
                        Path("presence/ids.json").write_text(json.dumps(ids))
                        async def report(**patch):
                            data=dict(op="usage",bot=str(BOT),owner=str(OWNER),filter=str(room),period="1h")|patch
                            r,w=await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
                            w.write(json.dumps(data).encode()+b"\n")
                            await w.drain()
                            response=json.loads(await asyncio.wait_for(r.read(),5))
                            w.close()
                            return response
                        result=await report()
                        total=result["report"]["kinds"]["chat"]
                        print("PASS counters",total,flush=True)
                        assert total["calls"]==len(questions) and total["missing"]==0
                        assert total["delta"]==len(questions)-1
                        assert [total[k] for k in ("input","cached","output")]==list(map(sum,zip(*stats)))
                        assert result["report"]["members"][str(OWNER)]["calls"]>=len(questions)
                        assert str(OWNER) not in result["quota"]["members"]
                        assert "error" in await report(owner=str(OWNER+1))
                        assert "error" in await report(filter=str(room-1))
                        assert (await report(filter="private"))["report"]["total"]["calls"]==0
                        print("PASS authenticated usage and full/delta split",flush=True)
                    return
                if "--profile-model" in sys.argv:
                    setup=json.loads(Path("mentions.json").read_text())["group"]
                    room=setup-1
                    member=OWNER+2
                    Path("presence").mkdir()
                    async def rpc(op="list",**extra):
                        Path("presence/ids.json").write_text(json.dumps(dict(bot=str(BOT),owner=str(OWNER),
                            groups=[str(room),str(room-1)],timestamp=int(time.time()))))
                        args=dict(op=op,bot=str(BOT),owner=str(OWNER),group=str(room))|extra
                        reader,writer=await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
                        writer.write(json.dumps(args,ensure_ascii=False).encode()+b"\n")
                        await writer.drain()
                        data=json.loads(await asyncio.wait_for(reader.read(),5))
                        writer.close()
                        return data
                    async def row(after=None):
                        for _ in range(140):
                            rows=(await rpc())["rows"]
                            if rows and (after is None or rows[0]["updated"]>after):
                                return rows[0]
                            if rows and "失败" in rows[0]["status"]:
                                raise AssertionError("model failure")
                            await asyncio.sleep(1)
                        raise AssertionError("summary timed out")
                    for i in range(19):
                        await send(700+i,"今天有阳光呀",member,"group","normal",mention=None,gid=room)
                    await asyncio.sleep(1)
                    assert (await rpc())["rows"]==[]
                    first="每逢周末我都会带着相机出去拍鸟，摄影是我最爱的长期爱好"
                    await send(719,first,member,"group","normal",mention=None,gid=room)
                    one=await row(0)
                    assert "摄影" in str(one["fields"]) or "拍鸟" in str(one["fields"])
                    assert first not in next(Path("state").rglob("profile-"+str(member)+".json")).read_text()
                    assert one["id"]==str(member) and not one["count"]
                    assert (await rpc(group=str(room-1)))["rows"]==[]
                    assert "error" in await rpc(group="private")
                    assert "error" in await rpc(owner=str(member))
                    assert not history_calls and replies.empty()
                    if "--cache-check" in sys.argv:
                        stats=await rpc("usage",filter=str(room),period="24h")
                        profile=stats["report"]["kinds"]["profile"]
                        assert profile["calls"]==1 and profile["input"]>0 and not profile["missing"]
                        assert str(member) in stats["report"]["members"]
                        print("PASS profile usage",flush=True)
                    print("PASS first model summary, group and account isolation",flush=True)
                    ref=dict(id=str(member),rev=one["rev"])
                    assert (await rpc("save",**ref,locked={"称呼":"雪团"}))["ok"]
                    assert "error" in await rpc("delete",**ref)
                    for i in range(10):
                        await send(720+i,"现在我的另一个长期爱好是弹钢琴",member,"group","normal",mention=None,gid=room)
                    await asyncio.sleep(5)
                    two=await row()
                    assert two["count"]==10 and two["updated"]==one["updated"]
                    assert (await rpc("update",id=str(member),rev=two["rev"]))["ok"]
                    three=await row(two["updated"])
                    assert "钢琴" in str(three["fields"]) and three["fields"]["称呼"]=="雪团"
                    assert "摄影" in str(three["fields"]) or "拍鸟" in str(three["fields"])
                    assert not three["count"]
                    print("PASS model merge, cooldown, manual update, override, optimistic conflict",flush=True)
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(),8)
                    await asyncio.sleep(.5)
                    proc=await asyncio.create_subprocess_exec("cirno")
                    for _ in range(70):
                        if len(peers)>=2: break
                        await asyncio.sleep(.1)
                    await asyncio.sleep(.6)
                    four=await row()
                    assert four["fields"]==three["fields"] and not four["count"]
                    await send(760,"查看画像",member,"group","normal",gid=room)
                    answer=await group_reply(10,room)
                    assert "雪团" in answer and "钢琴" in answer
                    assert (await rpc("delete",id=str(member),rev=four["rev"]))["ok"]
                    assert not (await rpc())["rows"]
                    print("PASS restart, QQ view and admin deletion",flush=True)
                    return
                if "--profiles" in sys.argv:
                    import secrets
                    target=OWNER+3
                    room=json.loads(Path("mentions.json").read_text())["group"]-1
                    async def ask(mid,text,uid=target,where=room,quote=False,other=None):
                        await send(mid,text,uid,"group","normal",gid=where,quote=quote,mention=(BOT,other))
                        return await group_reply(165,where)
                    for i in range(19):
                        await send(300+i,"摄影镜头怎么选呀",target,"group","normal",mention=None,gid=room)
                    await send(318,"摄影镜头怎么选呀",target,"group","normal",mention=None,gid=room)
                    await send(322,"密码已修改",target,"group","normal",mention=None,gid=room)
                    await asyncio.sleep(1)
                    assert "尚未建立" in await ask(323,"查看画像")
                    await send(324,"我喜欢摄影",target,"group","normal",mention=None,gid=room)
                    await asyncio.sleep(.7)
                    summary=await ask(325,"查看画像")
                    assert "兴趣：摄影" in summary and "常聊话题：摄影" in summary
                    assert "尚未建立" in await ask(326,"查看画像",where=room-1)
                    assert "尚未建立" in await ask(327,"查看画像",uid=OWNER+1)
                    assert "管理员" in await ask(328,"删除画像")
                    assert "管理员" in await ask(329,"更正画像 称呼 小云")
                    assert "管理员" in await ask(330,"查看画像",uid=OWNER+1,other=target)
                    assert "无法确认" in await ask(331,"删除画像",uid=OWNER,quote=509)
                    assert "无法确认" in await ask(332,"删除画像",uid=OWNER,quote=True,other=OWNER+1)
                    assert not history_calls
                    print("PASS activity threshold, dedup, isolation, rights and target checks",flush=True)
                    nick="".join(secrets.choice("橙青茶雪山蓝云森冬柚风梦花枣星夜") for _ in range(4))
                    assert "已更正" in await ask(333,"更正画像 称呼 "+nick,uid=OWNER,quote=True)
                    assert nick in await ask(334,"查看画像")
                    await send(335,"查看画像")
                    assert "尚未建立" in await receive()
                    await send(336,"请叫我小霜，我喜欢画画")
                    assert await receive(165)
                    await send(337,"查看画像")
                    private=await receive()
                    assert "小霜" in private and "画画" in private and nick not in private
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(),6)
                    await asyncio.sleep(.5)
                    proc=await asyncio.create_subprocess_exec("cirno")
                    for _ in range(70):
                        if len(peers)>=2: break
                        await asyncio.sleep(.1)
                    assert peers
                    await asyncio.sleep(.6)
                    await send(338,"查看画像")
                    assert "小霜" in await receive()
                    assert nick in await ask(339,"我的画像")
                    print("PASS direct chat, correction, persistence across restart",flush=True)
                    prompt="根据本轮人物画像，应该怎么称呼"
                    for i,(who,quote,other) in enumerate([(target,False,None),(OWNER,True,None),(OWNER+1,False,target)]):
                        question=prompt+("我" if i==0 else "我引用的群友" if i==1 else "我提及的群友")+"？只回答称呼。"
                        reply=await ask(340+i,question,who,quote=quote,other=other)
                        assert nick in reply and "小霜" not in reply, "profile attribution"
                        print("PASS live profile reference",i,flush=True)
                    assert "已清空" in await ask(350,"删除画像",uid=OWNER,other=target)
                    assert "尚未建立" in await ask(351,"查看画像")
                    assert nick not in await ask(352,prompt+"我？不知道就说不知道。")
                    print("PASS admin removal, new thread",flush=True)
                    return
                if "--room-history" in sys.argv:
                    setup=json.loads(Path("mentions.json").read_text())["group"]
                    import secrets
                    for i,uid in enumerate((OWNER+1,OWNER,OWNER+2)):
                        room=setup-1 if i!=1 else setup-2
                        code=str(100+secrets.randbelow(800))
                        mid=600+i*10
                        await send(mid,"这次约定的暗号是 "+code,OWNER+3,"group","normal",mention=None,gid=room)
                        await send(mid+1,"这次约定的暗号是 901",OWNER+3,"group","normal",mention=None,gid=setup-3)
                        await asyncio.sleep(.3)
                        assert not history_calls and replies.empty()
                        question="你看看上面他们说的，这次约定的暗号是什么？只回答三位数字。"
                        await send(mid+2,question if i else "@Cirno "+question,uid,"group","normal",
                                   mention=BOT if i else None,gid=room)
                        await send(mid+3,"这次约定的暗号是 902",OWNER+3,"group","normal",mention=None,gid=room)
                        reply=await group_reply(165,room)
                        assert history_calls==[room], history_calls
                        history_calls.clear()
                        assert code in reply and "901" not in reply and "902" not in reply, "wrong room context"
                        print("PASS bounded history",i,flush=True)
                    await send(650,"仅回答 6 加 7 的结果。",OWNER,"group","normal",gid=setup)
                    assert "13" in await group_reply(165,setup) and not history_calls
                    await send(651,"仅回答 6 加 8 的结果。")
                    assert "14" in await receive(165) and not history_calls
                    print("PASS no setup or private history",flush=True)
                    return
                if "--drawing" in sys.argv:
                    import base64
                    async def picture(gid=None):
                        prompt="给你自己画个新头像呗"
                        if gid is None:
                            await send(41,prompt)
                            read=receive
                        else:
                            await send(42,prompt,kind="group",subtype="normal",gid=gid)
                            async def read(timeout=8):
                                return await group_reply(timeout,gid)
                        assert "帮你画" in await read(40)
                        text=await read(390)
                        if "--live-art" not in sys.argv:
                            assert "没能画" in text
                            print("PASS clean unavailable response")
                            return
                        if "画好啦" not in text:
                            raise AssertionError("drawing unavailable")
                        action,params=await asyncio.wait_for(replies.get(),12)
                        assert action==("send_group_msg" if gid else "send_private_msg")
                        assert params.get("group_id")==gid and (gid or params.get("user_id")==OWNER)
                        reply, segment = params["message"]
                        assert reply == dict(type="reply", data=dict(id=str(42 if gid else 41)))
                        assert segment["type"]=="image"
                        data=base64.b64decode(segment["data"]["file"].removeprefix("base64://"),validate=True)
                        assert data.startswith(b"\x89PNG") and len(data)>1024
                        print("PASS generated PNG sent to mock OneBot",len(data),flush=True)
                    await send(40,"查询绘图额度",uid=OWNER+1,kind="group",subtype="normal",gid=55)
                    assert "3/3 张" in await group_reply(gid=55)
                    assert replies.empty()
                    target = None
                    if "--art-ordinary" in sys.argv:
                        target = 55
                    elif "--art-group" in sys.argv:
                        target = json.loads(Path("mentions.json").read_text())["group"]
                    await picture(target)
                    assert replies.empty()
                    return
                if "--memory" in sys.argv:
                    import secrets
                    value="".join(secrets.choice("橙青茶雪山蓝云森冬柚风梦花枣星夜") for _ in range(6))
                    root=Path("state/qq-memory")/str(BOT)/"private"
                    root.mkdir(parents=True,exist_ok=True)
                    old=root/f"member-{OWNER}.json"
                    data=json.dumps(dict(next=1,generation=2,notes=[[1,"我的偏好是柠檬汽水"]]))
                    old.write_text(data)
                    for mid,text in enumerate(("查看记忆","记住 我偏好荔枝糖","删除记忆 1"),200):
                        await send(mid,text)
                        assert "移除" in await receive()
                    assert old.read_text()==data and not list(root.glob("profile-*.json"))
                    assert not list(Path("state").rglob("calls-*.jsonl"))
                    print("PASS retired note commands handled locally",flush=True)
                    await send(203,"我最喜欢的饮品是"+value+"茶。仅回复收到。")
                    answer=await receive(155)
                    assert answer and "已记入" not in answer
                    await send(204,"更正画像 偏好 "+value+"茶")
                    assert "已更正" in await receive()
                    await send(205,"查看画像")
                    assert value in await receive()
                    ids=set()
                    for i in range(2):
                        if i:
                            proc.terminate()
                            await asyncio.wait_for(proc.wait(),6)
                            await asyncio.sleep(.5)
                            proc=await asyncio.create_subprocess_exec("cirno")
                            for _ in range(70):
                                if len(peers)>=2: break
                                await asyncio.sleep(.1)
                            assert peers
                            await asyncio.sleep(.6)
                        await send(210+i*2,"/9 new")
                        assert "新会话" in await receive(10)
                        await send(211+i*2,"根据我的画像，我喜欢喝什么？只回复名称，不知道就说不知道，不要联网。")
                        result=await receive(155)
                        assert value in result and "柠檬汽水" not in result
                        chats=json.loads(Path("state.json").read_text())["chats"]
                        ids.update(v["active_uuid"] for v in chats.values() if v.get("active_uuid"))
                        print("PASS fresh profile session after restart",bool(i),flush=True)
                    assert len(ids)>=2
                    await send(215,"删除画像")
                    assert "已清空" in await receive()
                    await send(216,"根据我的画像，我喜欢喝什么？不知道请回答不知道，不要联网。")
                    result=await receive(155)
                    assert result and value not in result and "柠檬汽水" not in result and "失败" not in result
                    assert old.read_text()==data
                    for f in (Path.home()/".codex"/"sessions").rglob("*.jsonl"):
                        text=f.read_text()
                        assert "柠檬汽水" not in text and "荔枝糖" not in text
                    print("PASS profile deletion, legacy file unchanged and absent from model requests",flush=True)
                    return
                await send(1,"/9",OWNER+1)
                await send(2,"/9",uid=OWNER+1 if mentions else OWNER,kind="group",subtype="normal")
                for i,who in enumerate((None,"all",BOT+2)):
                    await send(30+i,"/9",kind="group",subtype="normal",mention=who)
                await send(33,"别人说 @琪露诺 你好",kind="group",subtype="normal",mention=None,gid=CHAT_GROUP)
                await send(34,"/9",kind="group",subtype="normal",mention=None,quote=True)
                for i,text in enumerate(("/9skdstatus","/skd","网易签到","电费","/9 电费 刷新","插件","/9 jobs")):
                    await send(40+i,text,kind="group",subtype="normal")
                await send(3,"/9",subtype="group")
                await send(4,"/9",BOT)
                if "--maintenance" in sys.argv:
                    await send(51,"/维护 修改 示例")
                    await send(52,"/维护 确认 00000000",kind="group",subtype="normal")
                    await send(53,"/维护",uid=OWNER+1)
                    await send(54,"/维护 状态",subtype="group")
                if "--dialogue" in sys.argv:
                    await send(70,"给机器人增加一个帮助菜单")
                    await send(71,"按这个方案开始吧",kind="group",subtype="normal")
                    await send(72,"请改进机器人",kind="group",subtype="normal",mention=None)
                    await send(73,"开始吧",uid=OWNER+1,kind="group",subtype="normal")
                    await send(74,"帮我修改插件",subtype="group")
                    await send(75,"@琪露诺 帮我改一下菜单",kind="group",subtype="normal",mention=None)
                    await send(76,"同意",kind="group",subtype="normal",quote=True)
                    await send(77,"＠TestBot：同意",kind="group",subtype="normal",mention=None,quote=True)
                    await send(78,"@琪露诺 /9",uid=OWNER+1,kind="group",subtype="normal",mention=None)
                    await send(79,"@TestBot /9",kind="group",subtype="normal",mention=None,gid=CHAT_GROUP)
                    await send(80,"@琪露诺酱 /9",kind="group",subtype="normal",mention=None)
                    await send(81,"@琪露诺 /9",kind="group",subtype="normal",mention=BOT+2)
                    await send(82,"@琪露诺 电费",kind="group",subtype="normal",mention=None)
                    await send(83,"同意，要不改成加个开关？",kind="group",subtype="normal",quote=True)
                    # Unclaimed while the maintenance listener is fetching the quote.
                    await send(84,"@琪露诺 同意，能否改成两周？",kind="group",subtype="normal",mention=None,quote=True)
                    # No chat response even when a cancellation lookup times out.
                    await send(105,"取消维护",kind="group",subtype="normal",quote=True)
                    await send(106,"@琪露诺 取消维护！",kind="group",subtype="normal",mention=None,quote=True)
                    # Deployment codes belong only to the independent listener.
                    confirm = "确认部署 " + "af" * 5
                    await send(88,confirm,kind="group",subtype="normal",quote=True)
                    await send(89,"@琪露诺 "+confirm,kind="group",subtype="normal",mention=None,quote=True)
                    await send(90,confirm)
                    await send(103,"所有人共享，具体数值你建议怎么定？",kind="group",subtype="normal",quote=True)
                    await send(104,"@琪露诺 就按你这样子修改吧",kind="group",subtype="normal",mention=None,quote=True)
                    for mid, txt, at, ref, gid in [
                        (91, "你好",BOT,501,SETUP_GROUP), (92,"@琪露诺 你好",None,502,SETUP_GROUP),
                        (93,"你好",None,False,CHAT_GROUP), (94,"@琪露诺酱 你好",None,False,CHAT_GROUP),
                        (95,"你好",None,503,CHAT_GROUP), (96,"你好",BOT+2,504,CHAT_GROUP),
                        (97,"@TestBot 你好",None,510,CHAT_GROUP), (98,"/维护 状态",BOT,511,CHAT_GROUP),
                        (99,"@琪露诺 电费",None,512,CHAT_GROUP), (100,"@琪露诺 /9 stop",None,507,CHAT_GROUP),
                        (101,"/9 new",BOT,508,CHAT_GROUP), (102,"@琪露诺 你好",None,509,CHAT_GROUP),
                    ]:
                        await send(mid,txt,uid=OWNER+1,kind="group",subtype="normal",mention=at,quote=ref,gid=gid)
                await asyncio.sleep(1.5)
                if "--dialogue" in sys.argv:
                    assert "0 70" in decisions and f"{SETUP_GROUP} 71" in decisions
                    assert all(f"{SETUP_GROUP} {n}" in decisions for n in (75,76,77,83,84))
                    assert not any(k.endswith((" 33"," 78"," 79"," 80"," 81")) for k in decisions)
                    assert not any(k.endswith((" 72"," 73"," 74")) for k in decisions)
                    assert not any(k.endswith((" 88"," 89"," 90")) for k in decisions)
                    assert all(decisions.count(f"{SETUP_GROUP} {n}")==1 for n in (103,104))
                    setup=json.loads(Path("mentions.json").read_text())["group"]
                    assert all(decisions.count(f"{setup} {n}")==1 for n in (105,106))
                    # Redirected replies (native and typed) skip the quote lookup entirely.
                    assert sorted(lookups)==[503,505,507,508,509], lookups
                    assert not any(k.startswith(f"{CHAT_GROUP} ") for k in decisions)
                    print("PASS guest reply gate and cross-group quote rejection",flush=True)
                    print("PASS maintenance gate before chat and after owner/mention checks",flush=True)
                assert replies.empty(), "unexpected reply to blocked event"
                if "--dialogue" in sys.argv:
                    # Only the direct author qualifies, even when a peer is replying to our post.
                    ordinary=setup-1
                    lookups.clear()
                    for ref in (522,523,524,525):
                        await send(500+ref,"查询绘图额度",OWNER+1,"group","normal",
                                   mention=None,gid=ordinary,quote=ref)
                    await send(530,"查询绘图额度",OWNER+1,"group","normal",mention=None,gid=setup,quote=521)
                    await asyncio.sleep(.6)
                    assert replies.empty() and sorted(lookups)==[522,523,524,525],lookups
                    for n,who,where,ref in [(531,OWNER+1,ordinary,520),(532,OWNER,ordinary,520),(533,OWNER,setup,521)]:
                        await send(n,"查询绘图额度",who,"group","normal",mention=None,gid=where,quote=ref)
                        assert ("好伙伴" if who==OWNER else "24/24 张") in await group_reply(gid=where)
                    assert lookups.count(520)==2 and lookups.count(521)==1,lookups
                    print("PASS direct replies, single lookup, scope and author checks",flush=True)
                    lookups.clear()
                    for n, at, prompt in [(535, OWNER+3, "绘图进度"), (536, None, "＠Other 取消绘图")]:
                        await send(n, prompt, OWNER+1, "group", "normal", mention=at, gid=ordinary, quote=520)
                    await asyncio.sleep(.3)
                    assert replies.empty() and not lookups
                    await send(537, "绘图进度", OWNER+1, "group", "normal", mention=None, gid=ordinary, quote=520)
                    assert "没有你的画" in await group_reply(gid=ordinary)
                    await send(538, "@Cirno 取消绘图", OWNER+1, "group", "normal", mention=None, gid=ordinary)
                    assert "没有你的画" in await group_reply(gid=ordinary)
                    print("PASS redirected replies and private queue controls",flush=True)
                    async def post(mid,who,body,room=61):
                        await send(mid,body,OWNER+who,"group","normal",mention=None,gid=room)
                        await asyncio.sleep(.15)
                    await post(301,1,"冰湖")
                    await post(302,1,"冰湖")
                    await post(303,2,"冰湖",62)
                    assert replies.empty()
                    await post(304,2,"冰湖")
                    assert await group_reply(5,61)=="冰湖"
                    await post(305,3,"冰湖")
                    await post(306,1,"雪山")
                    await post(307,2,"雪山")
                    await post(308,1,"+1",63)
                    assert replies.empty()
                    await post(309,2,"+1",63)
                    assert await group_reply(5,63)=="+1"
                    await post(310,1,"旧句",64)
                    for peer in list(peers):
                        await peer.send(json.dumps(dict(time=int(time.time()),self_id=BOT,
                            post_type="notice",notice_type="group_recall",message_id=310,
                            **dict(zip(("user_id","operator_id","group_id"),(OWNER+1,OWNER+1,64))))))
                    await asyncio.sleep(.3)
                    await post(311,2,"旧句",64)
                    await post(312,1,"/9 skd",65)
                    await post(313,2,"/9 skd",65)
                    await post(314,1,"隔开",66)
                    await post(315,3,"不同",66)
                    await post(316,2,"隔开",66)
                    await post(317,1,"不应复读",setup)
                    await post(318,2,"不应复读",setup)
                    assert replies.empty() and not any(key.split()[-1] in {str(i) for i in range(301,319)} for key in decisions)
                    print("PASS local group echo, isolation, cooldown, recall and command exclusion",flush=True)
                await send(5,"/9")
                main_help=await receive()
                assert "琪露诺" in main_help and "/9 jobs" in main_help
                await send(43,"/9 help")
                assert await receive() == main_help
                print("PASS private owner, blocked guests, no mention, all, other @, quote, group plugins, temp, self",flush=True)
                if mentions:
                    await send(60,"/9",kind="group",subtype="normal")
                    group_help=await group_reply()
                    assert "群聊" in group_help and "电费" not in group_help and "签到" not in group_help
                    await send(44,"/9 help",kind="group",subtype="normal")
                    assert await group_reply() == group_help
                    print("PASS owner group direct mention and separate help", flush=True)
                if mentions and "--dialogue" in sys.argv:
                    for n, label in enumerate(("@琪露诺 /9", "＠TestBot：/9", "@琪露诺\u2005/9")):
                        await send(85+n,label,kind="group",subtype="normal",mention=None)
                        assert "群聊" in await group_reply()
                    print("PASS text aliases, owner and group isolation, quoted consent routing",flush=True)
                    rooms=json.loads(Path("mentions.json").read_text())["group"]
                    mid=410
                    for room in (rooms,rooms-1):
                        for quoted in (False,True):
                            for name in ("琪露诺","Cirno","cirno","9","⑨",None):
                                mid+=1
                                body=f"@{name} /9" if name else "/9"
                                await send(mid,body,kind="group",subtype="normal",gid=room,
                                           mention=None if name else BOT,quote=quoted)
                                assert "群聊" in await group_reply(gid=room)
                    print("PASS 24 owner mentions with and without quotes across both group types",flush=True)
                    for quoted in (False,True):
                        for name in ("琪露诺","Cirno","cirno","9","⑨",None):
                            mid+=1
                            prompt="查询绘图额度"
                            body=f"@{name} {prompt}" if name else prompt
                            await send(mid,body,uid=OWNER+1,kind="group",subtype="normal",gid=rooms-1,
                                       mention=None if name else BOT,quote=quoted)
                            assert "24/24 张" in await group_reply(gid=rooms-1)
                            mid+=1
                            await send(mid,body,uid=OWNER+1,kind="group",subtype="normal",gid=rooms,
                                       mention=None if name else BOT,quote=quoted)
                    print("PASS 12 public mention forms with drawing and setup restrictions",flush=True)
                    for text in ("@91 /9","@CirnoBot /9","@⑨⑨ /9","说过 @9 /9","/9"):
                        mid+=1
                        await send(mid,text,kind="group",subtype="normal",mention=None,quote=True)
                    await asyncio.sleep(.3)
                    assert replies.empty(), "unaddressed reply"
                    print("PASS alias boundaries",flush=True)
                if "--plugins" in sys.argv:
                    mid = int(time.time()) - 1000
                    await send(mid, "/skd", OWNER+1)
                    await send(mid+1, "网易状态",kind="group",subtype="normal")
                    await asyncio.sleep(1)
                    assert replies.empty()
                    assert not plugin_requests, "blocked message reached plugins"
                    for i,(cmd,expected) in enumerate([("/9skdstatus","签到记录"),("网易云状态","连接正常"),("/9 电费 历史","电"),("插件","森空岛")]):
                        await send(mid+2+i, cmd)
                        reply = await receive(30)
                        assert expected in reply, cmd
                        print("PASS",cmd)
                    await asyncio.sleep(2.2)
                    await send(mid+6,"/电费")
                    action, params = await asyncio.wait_for(replies.get(),30)
                    assert action=="send_private_msg" and params["user_id"]==OWNER
                    image=params["message"][0]
                    assert image["type"]=="image" and image["data"]["file"].startswith("base64://")
                    assert len(plugin_requests) == 5
                    print("PASS private electricity dashboard",len(image["data"]["file"]))
                if "--public-web" in sys.argv:
                    await send(201,"请读 https://www.rfc-editor.org/rfc/rfc9110.html 第 15.5.19 节，仅一条回复给出英文标题和原文链接。",
                               uid=OWNER+1,kind="group",subtype="normal",gid=CHAT_GROUP)
                    answer = await group_reply(155,CHAT_GROUP)
                    assert "unused" in answer.lower() and "rfc-editor.org" in answer, "public page"
                    print("PASS guest public page",flush=True)
                    await send(202,"Rust 目前最新稳定版是哪版？仅一条回复给出版本号和 Rust 官方发布公告原文链接。")
                    answer = await receive(155)
                    assert "blog.rust-lang.org" in answer and "1." in answer, "live search"
                    print("PASS owner live lookup",flush=True)
                if "--guest-model" in sys.argv:
                    for n,at,prefix,answer in [(111,BOT,"","63"),(112,None,"@琪露诺 ","52")]:
                        await send(n,prefix+"仅回答数字 "+answer,uid=OWNER+1,kind="group",
                                   subtype="normal",mention=at,gid=CHAT_GROUP)
                        assert answer in await group_reply(155,CHAT_GROUP)
                        print("PASS real model guest standalone", "direct" if at else "text", flush=True)
                    for ref, at, prefix in [(515,BOT,""),(516,None,"@琪露诺 ")]:
                        await send(ref+100,prefix+"只回复这条引用里的测试数字。",uid=OWNER+1,kind="group",
                                   subtype="normal",mention=at,quote=ref,gid=CHAT_GROUP)
                        actual=await group_reply(155,CHAT_GROUP)
                        assert str(ref) in actual, "missing quoted content"
                        print("PASS real model guest reply", "direct" if at else "text", flush=True)
                if "--live-model" in sys.argv:
                    await send(6,"你叫什么？只回答你的中文名字。请记住本轮测试数字是37。")
                    reply = await receive(155)
                    print("persona match", "琪露诺" in reply, "reply length",len(reply),flush=True)
                    assert "琪露诺" in reply
                    await send(7,"刚刚的测试数字加5是多少？只回答阿拉伯数字。")
                    assert "42" in await receive(155)
                    print("PASS Codex reply and context resume",flush=True)
                    if mentions:
                        await send(61,"只回答数字，8乘以9是多少？",kind="group",subtype="normal")
                        assert "72" in await group_reply(150)
                        print("PASS group Codex reply",flush=True)
                        state=json.loads(Path("state.json").read_text())
                        private=state["chats"][f"owner:private:{OWNER}"]["active_uuid"]
                        group=state["chats"][f"group:{SETUP_GROUP}"]["active_uuid"]
                        assert private and group and private != group
                        print("PASS separate private and group sessions",flush=True)
            finally:
                if "--plugins" in sys.argv:
                    proxy.close()
                    await proxy.wait_closed()
                if "--dialogue" in sys.argv:
                    decision_server.close()
                    await decision_server.wait_closed()
                if proc.returncode is None:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 6)


asyncio.run(run())
