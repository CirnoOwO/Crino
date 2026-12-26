"""Offline integration test. Use isolated containers with a shared empty /test-media.
Mount this script as /check.py in both containers. Start 'decoder' in the plugin image
with the candidate server mounted at /runtime/server.py. Run 'chat' in the bot image.
Use the bundled test template and no account mounts. Both containers run offline.
"""
import asyncio
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import tempfile

ROOT = Path("/test-media")
SOCKET = ROOT / "plugins.sock"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def mock_model():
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
            hashes = [digest(Path(p).read_bytes()) for p in paths]
            text = next(item["text"] for item in inputs if item["type"] == "text")
            (ROOT / "prompt.txt").write_text(text)
            kind = "motion" if "动图共" in text else "still" if "附件 1" in text else "missing"
            (ROOT / "turn.json").write_text(json.dumps([kind, hashes, paths]))
            for method, params in [
                ("item/agentMessage/delta", dict(itemId="m1", delta="识图验证完成")),
                ("turn/completed", dict(turn=dict(id="t1", status="completed"))),
            ]:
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
    bot, room = 201, 301
    host, port = "localhost", 8765
    def inline(name):
        return "base64://" + base64.b64encode((ROOT/name).read_bytes()).decode()
    forward_reads = []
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
                    else:
                        raise AssertionError(mid)
                    data=dict(message_type="group", message_id=mid, sender=dict(nickname="Author"),
                              message=parts)
                    if mid==54:
                        data["message_type"]="private"
                    else:
                        data["group_id"]=gid
                    data["sender"]["user_id"]=uid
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
        owner, = tomllib.loads(cfg)["owner_qq"]
        member, author = 401, 402
        assert owner not in (bot, member, author)
        if not live:
            cfg=cfg.replace('bin = "/usr/local/bin/codex"','bin = "/usr/bin/python3"')
            cfg=cfg.replace('args = ["app-server"', 'args = ["/check.py","model"')
            assert '"/check.py"' in cfg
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
        async with await asyncio.start_unix_server(decision,td+"/decision.sock"), websockets.serve(onebot,host,port):
            proc=await asyncio.create_subprocess_exec("cirno")
            try:
                for _ in range(60):
                    if len(peers)>=2: break
                    await asyncio.sleep(.1)
                assert peers
                await asyncio.sleep(.6)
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
    if sys.argv[1]=="model":
        mock_model()
    elif sys.argv[1]=="decoder":
        asyncio.run(decoder())
    else:
        try:
            asyncio.run(chat())
        finally:
            (ROOT/"done").touch()
