"""Offline integration test. Use isolated containers with a shared empty /test-media.
Mount this script as /check.py in both containers. Start 'decoder' in the plugin image
with the candidate server mounted at /runtime/server.py. Run 'chat' in the bot image.
Use the bundled test template and no account mounts. Both containers run offline.
For chat --av, prepare the shared directory with test_media_worker.py --fixtures
before running the two containers. Never use real messages for these tests.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import re
from pathlib import Path
import secrets
import struct
import sys
import tempfile

ROOT = Path("/test-media")
SOCKET = ROOT / "plugins.sock"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def mock_model(speech=False):
    """Check real turn/start attachments, not just the human-readable prompt."""
    for line in sys.stdin:
        msg = json.loads(line)
        method = msg.get("method")
        if "id" not in msg:
            continue
        result = {}
        if method == "account/rateLimits/read":
            import time
            week = dict(usedPercent=1, windowDurationMins=7*24*60, resetsAt=int(time.time())+9000)
            result = dict(rateLimits=dict(primary=week))
        if method == "initialize":
            result = {"userAgent": "offline-test"}
        if method in ("thread/start", "thread/resume"):
            result = {"thread": {"id": "fixture"}}
        if method == "turn/start":
            result = {"turn": {"id": "t1"}}
        print(json.dumps(dict(id=msg["id"], result=result, jsonrpc="2.0")), flush=True)
        if method == "turn/start":
            inputs = msg["params"]["input"]
            paths = [item["path"] for item in inputs if item["type"] == "localImage"]
            sounds = [item["path"] for item in inputs if item["type"] == "localAudio"]
            if sounds or (ROOT / "av-test").exists():
                assert all(Path(p).read_bytes().startswith((b"RIFF",b"ID3")) for p in sounds)
                (ROOT / "sound.json").write_text(json.dumps(sounds))
            hashes = [digest(Path(p).read_bytes()) for p in paths]
            text = next(item["text"] for item in inputs if item["type"] == "text")
            (ROOT / "prompt.txt").write_text(text)
            mode="off" if "web_search='disabled'" in sys.argv else (
                "on" if "web_search='live'" in sys.argv else "none")
            (ROOT / "search.txt").write_text(mode)
            kind = "motion" if "动图共" in text else "still" if "附件 1" in text else "missing"
            if not speech:
                (ROOT / "turn.json").write_text(json.dumps([kind, hashes, paths]))
            answer="大妖精，你快看！" if speech else "识图验证完成"
            if speech and (ROOT / "speech-reply.txt").is_file():
                answer=(ROOT / "speech-reply.txt").read_text()
            if (ROOT/"silent-turn").exists():
                continue  # Accept the turn but deliberately send no more events.
            if (ROOT/"with-usage").exists():
                tokens=dict(inputTokens=24,outputTokens=6,cachedInputTokens=0,
                            reasoningOutputTokens=0,totalTokens=30)
                params=dict(threadId="fixture",turnId="t1",tokenUsage=dict(total=tokens,last=tokens))
                print(json.dumps(dict(jsonrpc="2.0",method="thread/tokenUsage/updated",
                                      params=params)), flush=True)
            for method, params in [
                ("item/agentMessage/delta", dict(itemId="m1", delta=answer)),
                ("turn/completed", dict(turn=dict(id="t1", status="completed"))),
            ]:
                if method == "item/agentMessage/delta" and (ROOT/"split-check").exists():
                    params["delta"] = "甲[[split]]乙[[split]]丙[[split]]丁"
                print(json.dumps(dict(jsonrpc="2.0", method=method, params=params)), flush=True)


async def decoder():
    import importlib.util
    from types import SimpleNamespace
    from PIL import Image
    sys.modules["bridge"] = SimpleNamespace(CONFIG={}, OWNER="dummy", OUTBOX=None, Plain=str)
    sys.modules["plugins"] = SimpleNamespace(Plugins=None)
    spec = importlib.util.spec_from_file_location("preview_server", "/runtime/server.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    colors = [(240, 10, 10), (10, 240, 10), (10, 10, 240), (240, 240, 10)]
    frames = [Image.new("RGB", (64, 64), c) for c in colors]
    frames[0].save(ROOT / "still.png")
    frames[0].save(ROOT / "motion.gif", save_all=True, append_images=frames[1:], duration=120, loop=0)
    # Odd frame count, distinct colors, and non-integral sampling step.
    ramp = [(240-i*10, 16, 10+i*10) for i in range(24)]
    sweep = [Image.new("RGB", (128, 128), c) for c in ramp]
    sweep[0].save(ROOT / "long.gif", save_all=True, append_images=sweep[1:], duration=90, loop=0)
    expected = {}
    for file in ("motion.gif", "still.png", "long.gif"):
        out = server.render_preview((ROOT / file).read_bytes())
        total, sampled, size = struct.unpack(">III", out[:12])
        assert (total, sampled) == {"motion.gif": (4, 4), "still.png": (1, 1), "long.gif": (24, 12)}[file]
        assert size == len(out)-12
        jpeg = Image.open(io.BytesIO(out[12:]))
        if total == 4:
            for i, ref in enumerate(colors):
                pixel = jpeg.getpixel((i%3*384+192, i//3*384+192))
                assert all(abs(a-b)<8 for a,b in zip(pixel, ref)), pixel
        if total == len(ramp):
            assert jpeg.size == (4*384, 3*384)
            for i in range(12):
                pixel = jpeg.getpixel((i%4*384+192, i//4*384+192))
                ref = ramp[round(i*23/11)]
                assert all(abs(a-b)<8 for a,b in zip(pixel, ref)), (i, pixel)
        expected[file] = digest(out[12:])
    (ROOT / "expected.json").write_text(json.dumps(expected))
    async with await asyncio.start_unix_server(lambda r,w: server.serve(None,r,w), path=SOCKET,limit=32*1024):
        print("PASS GIF frame order and static image",flush=True)
        for _ in range(3600):
            if (ROOT/"done").exists():
                return
            await asyncio.sleep(.1)
        raise TimeoutError


async def chat():
    import websockets
    import time
    import tomllib
    peers, replies, lookups = set(), asyncio.Queue(), []
    # These IDs belong only to the mock adapter.
    bot, room = 2, 6
    host, port = "localhost", 8765
    def inline(name):
        return "base64://" + base64.b64encode((ROOT/name).read_bytes()).decode()
    forward_reads, records, rosters = [], [], []
    history = []
    live = "--live-model" in sys.argv
    def pic(name):
        return dict(type="image", data=dict(file=name))
    def ref(mid):
        return dict(type="reply", data=dict(id=str(mid)))
    def merged(**kw):
        return dict(type="forward", data=kw)
    def words(text):
        return dict(type="text", data=dict(text=text))
    def nodes(key):
        if key=="outer":
            return [dict(message=[words("图册"), pic(inline("still.png")), merged(id="inner")])]
        if key=="inner":
            return [dict(type="node", data=dict(content=[pic("fixture-long.gif"), merged(id="outer")]))]
        if key=="mixed":
            return [dict(content=[pic("bad"),pic("fixture.gif"),pic(inline("still.png"))])]
        raise AssertionError("unexpected forward lookup")
    async def onebot(ws, *unused):
        peers.add(ws)
        try:
            async for line in ws:
                obj=json.loads(line)
                action, args = obj["action"],obj["params"]
                data={}
                if action=="get_login_info":
                    data["user_id"] = bot
                    data["nickname"] = "Cirno"
                elif action=="get_group_msg_history":
                    data=dict(messages=[])
                    if (ROOT/"window-check").exists():
                        end = int(args.get("message_seq", 180))
                        data["messages"] = history[max(0, end-100):end]
                elif action=="get_group_member_list":
                    assert args["group_id"]==room
                    rosters.append(room)
                    data=[]
                    for who,card in [(member,"雪"),(author,"羊"),(author+1,"猫")]:
                        row=dict(card=card)
                        row["user_id"],row["group_id"]=who,room
                        data.append(row)
                elif action=="get_msg":
                    mid=int(args["message_id"])
                    lookups.append(mid)
                    uid, gid = author, room
                    if mid in (41,42,43,44):
                        file = {41:"fixture.gif",42:inline("still.png"),43:"blocked",44:"bad"}[mid]
                        parts=[pic(file)]
                        if mid==43: gid+=1
                    elif mid==46:
                        parts=[merged(id="outer")]
                    elif mid==47:
                        uid,parts=bot,[ref(146),words("收到了。")]
                    elif mid==146:
                        uid,parts=member,[ref(46),mention(bot),words("描述第一张。")]
                    elif mid==54:
                        parts=[merged(id="blocked")]
                    elif mid==55:
                        gid,parts=room+1,[merged(id="blocked")]
                    elif mid==56:
                        uid,parts=bot,[ref(55),words("上一条")]
                    elif mid in (71,72,73,74,75,76,77):
                        parts=[voice()]
                        if mid==72: gid+=1
                        if mid==73: uid,parts=bot,[ref(71),words("收到。")]
                        if mid==74: parts=[words(test_url)]
                        if mid==75: parts=[movie()]
                        if mid==76: parts=[dict(type="record", data=dict(file="/tmp/untrusted"))]
                    else:
                        raise AssertionError(mid)
                    data=dict(message_type="group", message_id=mid, sender=dict(nickname="Author"),
                              message=parts)
                    if mid in (54,77):
                        data["message_type"]="private"
                    else:
                        data["group_id"]=gid
                    data["sender"]["user_id"]=uid
                elif action=="get_record":
                    if args["file"]=="delayed.silk":
                        records.append("delayed")
                        continue  # No response. Exercise the actual OneBot timeout.
                    assert args["file"]=="demo.silk" and args["out_format"]=="wav"
                    records.append("record")
                    data=dict(base64=inline("sample.wav"))
                elif action=="get_forward_msg":
                    key=args.get("id") or args["message_id"]
                    forward_reads.append(key)
                    data=dict(messages=nodes(key))
                elif action=="get_image":
                    files={"fixture.gif":"motion.gif", "fixture-long.gif":"long.gif"}
                    key=args["file"]
                    assert key in (*files, "bad")
                    data=dict(file=inline(files[key]) if key!="bad" else "base64://R0lGODlh")
                elif action in ("send_msg","send_group_msg","send_private_msg"):
                    replies.put_nowait(args)
                    data={"message_id":47}
                await ws.send(json.dumps(dict(status="ok",retcode=0,echo=obj["echo"],data=data)))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)
    async def decision(r,w):
        await r.readline()
        w.write(b"C")
        await w.drain()
        w.close()
    def mention(who):
        data = {}
        data["qq"] = str(who)
        return dict(type="at",data=data)

    many = ["still.png"]*10 + ["motion.gif","still.png","long.gif"]
    test_url = "https" + "://media.invalid/demo.mp3?part=private-marker"

    def voice():
        return dict(type="record",data=dict(file="demo.silk"))

    def movie(name="sample.mp4"):
        return dict(type="video",data=dict(file=inline(name)))

    async def portrait_case():
        # Two distinct people, a repeated address, and no implicit third person.
        parts=[mention(bot),words("请帮我给"),mention(author),words("和"),mention(author+1),
               words("画张雪地合照。"),mention(author),words("戴红围巾站左边，另一位戴蓝围巾站右边。")]
        event=dict(time=int(time.time()),post_type="message",message_type="group",sub_type="normal",
                   self_id=bot,sender=dict(nickname="Tester"),font=0,message_id=381,
                   message=parts,raw_message="")
        event["sender"]["user_id"]=event["user_id"]=member
        event["group_id"]=room
        for ws in list(peers):
            await ws.send(json.dumps(event))
        for idx in range(3):
            reply = await asyncio.wait_for(replies.get(),400 if idx else 65)
            assert reply.get("group_id")==room
            msg=reply["message"]
            assert msg[0]["type"]=="reply" and int(msg[0]["data"]["id"])==381
            if idx < 2:
                assert ["帮你画","画好啦"][idx] in msg[1]["data"]["text"]
                continue
            assert msg[1]["type"]=="image"
            image=base64.b64decode(msg[1]["data"]["file"].removeprefix("base64://"),validate=True)
            assert image.startswith(bytes.fromhex("89 50 4E 47")) and len(image)>1024
            (ROOT/"demo-portrait.png").write_bytes(image)
        await asyncio.sleep(.5)
        ledger=json.loads(Path("state/qq-art-day.json").read_text())
        assert ledger["sent"]==[dict(uid=member,room=room,mid=381)]
        assert rosters==[room] and replies.empty()
        print("PASS ordered group portrait, one roster, PNG, one charge",len(image),flush=True)

    async def control_cases():
        """Exercise reload in a running bot with no real accounts, URLs or models."""
        assert not live
        (ROOT/"av-test").touch()
        (ROOT/"with-usage").touch()
        Path("acl").mkdir(exist_ok=True)
        app=Path("acl/features.json")
        rev=0
        def settings(shared, local=None, dm=None):
            nonlocal rev
            rev+=1
            doc=dict(version=1,bot=str(bot),owner=str(owner),revision=rev,defaults=shared,
                     groups={str(room):local or {}},friends={str(member):dm or {}},
                     epochs=dict(groups={},friends={},**{"global":rev}))
            tmp=app.with_suffix(".new")
            tmp.write_text(json.dumps(doc))
            tmp.replace(app)
        seq=600
        at=mention(bot)
        async def emit(parts, sender=member, dm=False, quiet=False):
            nonlocal seq
            seq+=1
            records.clear();forward_reads.clear();lookups.clear()
            for item in ("turn.json","sound.json","prompt.txt","search.txt"):
                (ROOT/item).unlink(missing_ok=True)
            event=dict(time=int(time.time()),self_id=bot,post_type="message",message_id=seq,
                       message_type="private" if dm else "group",sub_type="friend" if dm else "normal",
                       font=0,raw_message="",message=parts,sender=dict(nickname="Tester"))
            event["user_id"]=event["sender"]["user_id"]=sender
            if not dm:
                event["group_id"]=room
                if (ROOT/"window-check").exists():
                    history[:] = [dict(event, message_id=i, message_seq=i, time=event["time"]-5,
                                       message=[words(f"早先的发言{i}。")]) for i in range(1, 181)]
            for ws in list(peers):
                await ws.send(json.dumps(event))
            if quiet:
                await asyncio.sleep(.95)
                assert replies.empty() and not (ROOT/"turn.json").exists(),seq
                return
            answer=await asyncio.wait_for(replies.get(),12)
            assert "message" in answer,seq
            await asyncio.sleep(.15)
            return str(answer["message"])

        if "--notices" in sys.argv:
            settings(dict(draw=True,profiles=True))
            def notice(line, role, word):
                voice=role in line or (role=="咱" and "⑨" in line)
                assert line.count("⚙ ")==1 and voice and word in line,(seq,line[:180])
                assert ("老师" if role=="咱" else "咱") not in line,(seq,line[:180])
            for role in ["咱","老师"]:
                if role=="老师":
                    switched=await emit([at,words("切换人格 慧音")],sender=owner)
                    assert "⚙ 顶号" in switched and "上白泽慧音" in switched
                for cmd, part in [("查看画像","画像"),("查询额度","重置卡"),("使用重置卡","重置卡"),
                                  ("查询绘图额度","张"),("绘图进度","没有"),("取消绘图","没有")]:
                    notice(await emit([at,words(cmd)]),role,part)
                    assert not (ROOT/"turn.json").exists()
                mine=await emit([words("查询额度")],dm=True)
                notice(mine,"咱","重置卡")
                admin=await emit([at,words("查看画像"),mention(member)],sender=owner)
                notice(admin,role,"画像")
                denied=await emit([at,words("查看画像"),mention(author)])
                notice(denied,role,"只能")
                answer=await emit([at,words("你好")])
                assert "⚙" not in answer and "识图验证完成" in answer
                (ROOT/"silent-turn").touch()
                error=await emit([at,words("聊聊下雪的日子")])
                (ROOT/"silent-turn").unlink()
                notice(error,role,"2 秒")
                assert "超时" in error and "Codex" not in error
            switched=await emit([at,words("切换人格 琪露诺")],sender=owner)
            assert "⚙ 顶号" in switched and "最强的⑨" in switched, switched[:120]
            await emit([words("冰湖")],quiet=True)
            repeated=await emit([words("冰湖")],sender=author)
            assert "冰湖" in repeated and "⚙" not in repeated
            assert replies.empty()
            print("PASS role-aware notices, room/DM, access, timeout, plain chat and echo",flush=True)
            return

        settings(dict(chat=False,profiles=False))
        await emit([at,words("你好")],quiet=True)
        await emit([words("你好")],dm=True,quiet=True)
        settings(dict(chat=False,profiles=False),dict(chat=True,typed=False,reply=False))
        await emit([words("@琪露诺 你好")],quiet=True)
        await emit([ref(47),words("你好")],quiet=True)
        assert "识图验证完成" in await emit([at,words("你好")])
        await emit([words("你好")],dm=True,quiet=True)
        print("PASS scope, typed address, explicit mention and direct reply",flush=True)

        settings(dict(chat=False,profiles=False),dm=dict(chat=True,search=False))
        assert "识图验证完成" in await emit([words("你好")],dm=True)
        assert (ROOT/"search.txt").read_text()=="off"
        await emit([at,words("你好")],quiet=True)
        settings(dict(profiles=False))
        await emit([words("@琪露诺 你好")])
        assert (ROOT/"search.txt").read_text()=="on"
        print("PASS friend-only override, disabled lookup and restore",flush=True)

        settings(dict(vision=False,forward=False,profiles=False))
        await emit([at,words("请看图片"),pic("fixture.gif"),merged(id="outer")])
        assert not forward_reads and not json.loads((ROOT/"turn.json").read_text())[1]
        settings(dict(gifFrames=2,profiles=False))
        await emit([at,words("请看图片"),pic("fixture-long.gif")])
        assert "选取2帧" in (ROOT/"prompt.txt").read_text()
        print("PASS no forward expansion, no vision and two-frame GIF",flush=True)
        settings(dict(gifFrames=2,profiles=False),dict(gifFrames=18))
        await emit([at,words("请看图片"),pic("fixture-long.gif")])
        assert "选取18帧" in (ROOT/"prompt.txt").read_text()
        print("PASS larger GIF selection in this group",flush=True)

        settings(dict(sound=False,video=False,bili=False,directLink=False,profiles=False))
        for item in [voice(),movie(),words(test_url),words("https"+"://b23.tv/demo")]:
            answer=await emit([at,item,words(" 听听这段")])
            assert "未开启" in answer and not (ROOT/"turn.json").exists() and not records,seq
        print("PASS all media inputs blocked before reading or calling a model",flush=True)

        settings(dict(clips=1,frames=1,profiles=False))
        await emit([at,movie(),voice(),words("请看看视频")])
        note=(ROOT/"prompt.txt").read_text()
        assert "抽取1帧" in note and "仅处理第一段" in note and not records
        settings(dict(minutes=1,profiles=False))
        clip=dict(type="file",data=dict(name="long.mp3",file=inline("long.mp3")))
        await emit([at,clip,words("听听这段")])
        assert "仅读取开头约60秒" in (ROOT/"prompt.txt").read_text()
        print("PASS clipped to one segment, one frame and one minute",flush=True)

        settings(dict(clips=1,frames=1,minutes=1,profiles=False),dict(clips=4,frames=31,minutes=21))
        await emit([at,voice(),voice(),voice(),movie("long.webm"),words("请看看视频")])
        note = (ROOT/"prompt.txt").read_text()
        assert "抽取31帧" in note and "第4段" in note
        assert len(json.loads((ROOT/"sound.json").read_text())) == 3
        assert len(json.loads((ROOT/"turn.json").read_text())[1]) == 6
        await emit([at,clip,words("听听这段")])
        note = (ROOT/"prompt.txt").read_text()
        assert "1205." in note and "仅读取开头" not in note
        print("PASS four clips, three tracks, six sheets and expanded time",flush=True)

        settings(dict(profiles=False,historyCount=110,bubbleCount=4))
        for marker in ("split-check","window-check"):
            (ROOT/marker).touch()
        first = await emit([at,words("来聊天吧")])
        note = (ROOT/"prompt.txt").read_text()
        assert note.count("早先的发言") == 110 and "早先的发言70。" not in note
        assert "全轮最多 4 条" in note and "甲" in first
        for expected in ("乙","丙","丁"):
            assert expected in str((await asyncio.wait_for(replies.get(),6))["message"])
        for marker in ("split-check","window-check"):
            (ROOT/marker).unlink()
        print("PASS paged history and four natural replies",flush=True)

        settings(dict(draw=False,profiles=False))
        await emit([at,words("请帮我画一张蓝色的冰山")],quiet=True)
        settings(dict(edit=False,profiles=False))
        await emit([at,pic("fixture.gif"),words("请把这张图改成蓝色")],quiet=True)
        settings(dict(portraitDraw=False,profiles=False))
        await emit([at,words("给"),mention(author),words("画张头像")],quiet=True)
        assert not rosters
        print("PASS disabled generation, editing and portrait requests",flush=True)

        settings(dict(balance=False,artBalance=False,redeem=False,profiles=False))
        await emit([at,words("查询额度")],quiet=True)
        await emit([at,words("使用重置卡")],quiet=True)
        await emit([at,words("查询绘图额度")],quiet=True)
        settings(dict(profiles=False,chat=False))
        assert "额度" in await emit([at,words("查询额度")])
        assert "张" in await emit([at,words("查询绘图额度")])
        settings(dict(repeat=False,profiles=False))
        await emit([words("小冰花")],quiet=True)
        await emit([words("小冰花")],sender=author,quiet=True)
        settings(dict(repeat=True,profiles=False))
        await emit([words("小冰花")],quiet=True)
        assert "小冰花" in await emit([words("小冰花")],sender=author)
        print("PASS standalone commands, quota, redeem and repeat",flush=True)

    async def av_cases():
        (ROOT / "av-test").touch()
        at, other, ask = mention(bot), mention(author), words("听听这段说了什么")
        check = words("说出画面开始和最后的颜色，以及原声里有什么动物。请只回答一行。")
        compare = words("分别说说第一段和第二段录音里提到了什么，按顺序只回一行。")
        fruit = dict(type="record",data=dict(file=inline("fruit.wav")))
        card = dict(type="json",data=dict(data=json.dumps(dict(meta=dict(
            detail_1=dict(qqdocurl="https"+"://b23.tv/testOnly"))))))
        # id, segments, sender, private, expected audio and video sheets, calls
        cases = [
            (1, [at,voice()], member, False, 1,0,1),
            (2, [voice()], member, False, None,0,0),
            (3, [ref(71),ask], member, False, None,0,0),
            (4, [ref(71),other,at,ask], member, False, 1,0,1),
            (5, [ref(72),at,ask], member, False, None,0,0),
            (6, [ref(73),ask], member, False, 1,0,1),
            (7, [ref(73),other,ask], member, False, None,0,0),
            (8, [voice()], member, True, 1,0,1),
            (9, [voice()], author, True, None,0,0),
            (10,[ref(77),ask], member, True, None,0,0),
            (11,[ref(75),at,check], member, False, 1,2,0),
            (12,[at,movie("silent.webm"),check], member, False, 0,2,0),
            (13,[at,voice(),movie(),voice(),ask], member, False, 2,2,1),
            (14,[at,dict(type="record",data=dict(file=inline("sample.silk")))], member, False, 1,0,0),
            (15,[at,voice(),words("对比这两段"),ref(74)], member, False, 1,0,1),
            (16,[ref(75),other,words("@Cirno 这段视频说的是什么")], member, False, 1,2,0),
            (17,[at,voice()], member, False, 0,0,0),
            (18,[at,voice(),fruit,compare], member+20, False, 2,0,1),
            (19,[at,ref(76),ask], member+21, False, 0,0,0),
            (20,[at,card,words("讲了什么？")], member+22, False, 0,0,0),
            (21,[at,words("去听 "+test_url)], member+23, False, 0,0,0),
            (22,[at,movie(),check], member+24, False, 1,2,0),
            (23,[at,dict(type="file",data=dict(name="demo.wav",file=inline("sample.wav")))], member+25, False, 1,0,0),
            (24,[ref(71),other,words("@Cirno 听听这段")], member+26, False, 1,0,1),
        ]
        if live:
            cases = [cases[10],cases[17]]
        else:
            long_clip = dict(type="file",data=dict(name="long.mp3",file=inline("long.mp3")))
            def blob(raw):
                return dict(type="record",data=dict(base64=base64.b64encode(raw).decode()))
            large = blob(b"\x02#!SILK_V3"+bytes(2*1024*1024))
            bad = blob(b"broken media, private-marker")
            delayed = dict(type="record",data=dict(file="delayed.silk"))
            cases.extend([
                (25,[at,long_clip,voice(),ask],member+27,False,1,0,0),
                (26,[at,voice(),long_clip,ask],member+28,False,2,0,1),
                (27,[at,large,ask],member+29,False,0,0,0),
                (28,[at,bad,ask],member+30,False,0,0,0),
                (29,[at,delayed,ask],member+31,False,0,0,1),
                (30,[at,large,bad,ask],member+32,False,0,0,0),
                (31,[at,large,ask],member+33,False,0,0,0),
                (32,[at,bad,ask],member+34,False,0,0,0),
                (33,[at,delayed,ask],member+35,False,0,0,1),
                (34,[at,voice(),bad,ask],member+36,False,1,0,1),
            ])
        for n,parts,uid,dm,tracks,pages,count in cases:
            # The mock model has no usage report, so four synthetic calls
            # exhaust the first member. Verify the gate and use fresh speakers.
            if 11 <= n <= 16:
                uid += n
            if n==31:
                setting=book/"voices.json"
                config=json.loads(setting.read_text())
                config["groups"][str(room)]=dict(role="keine",dm=False,epoch=2,last=None)
                setting.write_text(json.dumps(config))
            records.clear()
            for key in ("turn.json", "sound.json", "prompt.txt"):
                (ROOT/key).unlink(missing_ok=True)
            e=dict(time=int(time.time()),post_type="message",message_type="private" if dm else "group",
                   sub_type="friend" if dm else "normal",self_id=bot,sender=dict(nickname="Tester"),
                   font=0,message_id=300+n,message=parts,raw_message="")
            e["sender"]["user_id"]=e["user_id"]=uid
            if not dm: e["group_id"]=room
            for ws in list(peers):
                await ws.send(json.dumps(e))
            if tracks is None:
                await asyncio.sleep(1.6)
                assert not records and replies.empty() and not (ROOT/"turn.json").exists(), n
                print("PASS AV ignored",n,flush=True)
                continue
            result=await asyncio.wait_for(replies.get(),100 if live else 25)
            assert len(records)==count,n
            assert result.get("user_id" if dm else "group_id")== (member if dm else room)
            if n==17:
                assert "额度" in str(result["message"]) and not (ROOT/"turn.json").exists()
                print("PASS quota gates media before get_record",flush=True)
                continue
            if n in (19,20,21):
                assert "没能读到" in str(result["message"]) and not (ROOT/"turn.json").exists(),n
                print("PASS no false claim on unavailable AV",n,flush=True)
                continue
            if 27 <= n <= 33:
                text = "".join(s["data"]["text"] for s in result["message"] if s["type"]=="text")
                assert not (ROOT/"turn.json").exists() and "private-marker" not in text,n
                assert text.startswith("⚙ ") and text.count("⚙ ") == 1
                assert ("老师" if n>=31 else "咱") in text,(n,text)
                for word,expected in (("太大",(27,30,31)),("格式",(28,30,32)),("超时",(29,33))):
                    assert (word in text)==(n in expected),(n,text)
                if n==30: assert "第1段" in text and "第2段" in text
                print("PASS separate error and voice",n,flush=True)
                continue
            if live:
                body="".join(s["data"]["text"] for s in result["message"] if s["type"]=="text")
                print("Synthetic AV reply",body[:125],flush=True)
                if n==11:
                    assert "红" in body and "蓝" in body and "猫" in body
                else:
                    assert "猫" in body and "苹果" in body and body.index("猫") < body.index("苹果")
                continue
            assert (ROOT/"turn.json").exists(), (n,[s["data"].get("text","")[:65] for s in result["message"]])
            _,hashes,paths=json.loads((ROOT/"turn.json").read_text())
            sounds=json.loads((ROOT/"sound.json").read_text())
            note=(ROOT/"prompt.txt").read_text()
            assert len(sounds)==tracks and len(hashes)==pages, (n,len(sounds),len(hashes))
            assert all(k not in note for k in ["base64://","demo.silk","private-marker"])
            if n==12: assert "无音轨" in note
            if n==13: assert "仅处理前两段" in note and "仅处理前两段" in str(result["message"])
            if n==15: assert "未能读取" in note and "引用消息的音视频链接" in note
            if n==34:
                reply = str(result["message"])
                if "第2段" not in reply: reply += str((await asyncio.wait_for(replies.get(),5))["message"])
                assert "第2段" in reply and "老师" in reply and "格式" in reply and "private-marker" not in reply
            if n in (25,26):
                reply = "".join(s["data"]["text"] for s in result["message"] if s["type"]=="text")
                duration = float(re.search("仅读取开头约([0-9]+)秒",reply)[1])
                assert sounds[-1].endswith(".mp3") and "仅读取开头" in note
                if n==25:
                    assert duration==1200 and "第二段未读" in reply
                else:
                    elapsed = float(re.search("语音读取([0-9.]+)秒",note)[1])
                    assert 1199 <= elapsed+duration <= 1200.1
                    assert duration<1200 and sounds[0].endswith(".wav")
            await asyncio.sleep(.25)
            assert not any(Path(p).exists() for p in sounds+paths)
            print("PASS AV inputs + cleanup",n,tracks,pages,flush=True)

    async def send(mid):
        question="请按顺序描述色块的变化。"
        if mid==46:
            question="这份合并转发的第一张静态图片是什么颜色？只回答这个颜色。"
        if mid==47:
            question="你描述一下里面那张动图，开始和结束分别是什么颜色？"
        parts=[ref(mid),mention(author),mention(bot),words(question)]
        if mid==45:
            parts=parts[2:]+[pic(inline("still.png"))]
        if mid in (47, 54, 56):
            parts=[ref(mid), words(question)]
        if mid==48:
            seq=[pic(inline(n)) for n in many[1:]]
            parts=[mention(bot), words(question), pic(inline(many[0])),
                   merged(content=[dict(message=seq)])]
        if mid==49:
            xml='<msg serviceID="35" action="viewMultiMsg" m_resid="mixed"/>'
            parts=[mention(bot), words(question), dict(type="xml",data=dict(data=xml))]
        if mid==50:
            parts=[ref(46),words(question)]
        if mid in (51,52,53):
            parts=[merged(id="outer")]
        if mid==57:
            # No flash media, no local paths, no parsing references out of text.
            seq=[dict(type="image", data=dict(type="flash", file=inline("still.png"))),
                 pic("/tmp/no-local-images"), words("[图片]"), pic(inline("still.png"))]
            parts=[mention(bot),words(question),merged(content=[dict(message=seq)])]
        event=dict(time=int(time.time()),post_type="message",message_type="group",sub_type="normal",
                   self_id=bot,sender=dict(nickname="Tester"),
                   font=0,message_id=100+mid,message=parts,raw_message=question)
        if mid in (52,53,54):
            event.update(message_type="private",sub_type="friend")
        else:
            event["group_id"]=room
        speaker = member if mid in (46,47,52,54) else author if mid==53 else member+mid
        event["user_id"]=event["sender"]["user_id"]=speaker
        for ws in list(peers):
            await ws.send(json.dumps(event))
    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        for sub in ("workspace","empty","state"):
            Path(sub).mkdir()
        cfg=Path("/app/cirno.template.toml").read_text().replace("/app/data",td).replace("/app/persona/","/app/")
        owner, member, author = 1, 11, 4
        cfg, count = re.subn(r"(?m)^owner_qq = .*?$", f"owner_qq = [{owner}]", cfg)
        assert count == 1 and tomllib.loads(cfg)["owner_qq"] == [owner]
        if not live:
            cfg=cfg.replace('bin = "/usr/local/bin/codex"','bin = "/usr/bin/python3"')
            cfg=cfg.replace('args = ["app-server"', 'args = ["/check.py","model"')
            assert '"/check.py"' in cfg
            if "--notices" in sys.argv:
                os.environ["CIRNO_STREAM_IDLE_TIMEOUT_SECS"]="2"
            if "--controls" in sys.argv:
                # Only the offline fake process sees this option.
                cfg=cfg.replace("web_search='disabled'", "web_search='live'")
                assert "web_search='live'" in cfg
        directory=Path("presence")
        directory.mkdir()
        (directory/"ids.json").write_text(json.dumps(dict(bot=str(bot),owner=str(owner),
            timestamp=int(time.time()),friends=[str(member), str(author)],groups=[str(room)])))
        book=Path("state/qq-memory")/str(bot)
        book.mkdir(parents=True)
        choice=dict(role="cirno",dm=True,epoch=1,last=None)
        (book/"voices.json").write_text(json.dumps(dict(admin=owner,revision=1,
            friends={str(member):choice},groups={})))
        if "allow_owner_group_mentions" not in cfg:
            cfg = "allow_owner_group_mentions = true\n"+cfg
        Path("cirno.toml").write_text(cfg)
        Path("kovi.plugin.toml").write_bytes(Path("/app/kovi.plugin.toml").read_bytes())
        Path("kovi.conf.toml").write_text(
            f'[config]\nmain_admin={owner}\nadmins=[]\ndebug=false\n'
            f'[server]\nhost="{host}"\nport={port}\npath="/"\nall_in_one=true\nsecure=false\n'
            f'access_token={json.dumps(secrets.token_hex(16))}\n')
        Path("mentions.json").write_text(json.dumps(dict(group=room+1,public_mentions=True,aliases=["TestBot"])))
        os.environ.update(CIRNO_DECISION_SOCKET=td+"/decision.sock",CIRNO_PLUGIN_SOCKET=str(SOCKET),CIRNO_QQ_MEMORY="1")
        expected=json.loads((ROOT/"expected.json").read_text())
        # A 10 MiB drawing also has base64 and OneBot JSON overhead.
        async with await asyncio.start_unix_server(decision,td+"/decision.sock"), websockets.serve(
                onebot,host,port,max_size=16*1024*1024):
            proc=await asyncio.create_subprocess_exec("cirno")
            try:
                for _ in range(60):
                    if len(peers)>=2: break
                    await asyncio.sleep(.1)
                assert peers
                await asyncio.sleep(.6)
                if "--controls" in sys.argv or "--notices" in sys.argv:
                    await control_cases()
                    return
                if "--av" in sys.argv:
                    await av_cases()
                    return
                if "--portrait" in sys.argv:
                    await portrait_case()
                    return
                nested=["still.png","long.gif"]
                cases=[(46,"motion",nested),(47,"motion",nested)]
                if not live:
                    cases += [(41,"motion",["motion.gif"]),(42,"still",["still.png"]),
                              (44,"missing",[]),(45,"still",["still.png"]),(43,None,[]),
                              (48,"motion",many),(49,"motion",["motion.gif","still.png"]),
                              (50,None,[]),(51,None,[]),(52,"motion",nested),(53,None,[]),
                              (54,None,[]),(55,None,[]),(56,"missing",[]),(57,"still",["still.png"])]
                for mid,kind,files in cases:
                    turn=ROOT/"turn.json"
                    turn.unlink(missing_ok=True)
                    lookups.clear()
                    forward_reads.clear()
                    await send(mid)
                    if kind is None:
                        await asyncio.sleep(2)
                        assert not forward_reads and not turn.exists() and replies.empty(),mid
                        if mid in (43,54,55):
                            assert mid in lookups
                        print("PASS ignored or rejected",mid,flush=True)
                        continue
                    args=await asyncio.wait_for(replies.get(),100 if live else 25)
                    if mid==52:
                        assert args.get("user_id")==member and not args.get("group_id")
                    else:
                        assert args.get("group_id")==room
                    if mid in (46,47,52):
                        assert forward_reads==["outer","inner"], (mid,forward_reads)
                    if mid==47:
                        assert lookups==[47,146,46],lookups
                    if live:
                        body="".join(s["data"]["text"] for s in args["message"] if s["type"]=="text")
                        print("Synthetic vision reply",mid,body[:180],flush=True)
                        assert "红" in body and (mid==46 or "蓝" in body),mid
                        continue
                    assert turn.exists(), (mid, str(args.get("message"))[:170])
                    label,hashes,paths=json.loads(turn.read_text())
                    text=(ROOT/"prompt.txt").read_text()
                    assert label==kind and hashes==[expected[f] for f in files],(mid,label,len(hashes))
                    assert "base64://" not in text and "fixture-long.gif" not in text
                    if mid in (46,47,52):
                        assert "图册" in text and "转发图 2" in text and "动图共24帧，按播放顺序选取12帧" in text
                    if mid==49:
                        assert "转发图 1" in text and "读取失败" in text and "转发图 2" in text
                    if mid==57:
                        assert "2 张图片读取失败" in text and "转发图 3" in text
                    await asyncio.sleep(.35)
                    assert not any(Path(p).exists() for p in paths)
                    print("PASS model inputs + temporary cleanup",mid,label,len(hashes),flush=True)
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    await proc.wait()


if __name__=="__main__":
    if sys.argv[1]=="speech-model":
        mock_model(speech=True)
    elif sys.argv[1]=="model":
        mock_model()
    elif sys.argv[1]=="decoder":
        asyncio.run(decoder())
    else:
        try:
            asyncio.run(chat())
        finally:
            (ROOT/"done").touch()
