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
            kind = "motion" if "动图共4帧" in text else "still" if "附件 1" in text else "missing"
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
    expected = {}
    for file in ("motion.gif", "still.png"):
        out = server.render_preview((ROOT / file).read_bytes())
        total, sampled, size = struct.unpack(">III", out[:12])
        assert total == sampled == (4 if file.endswith(".gif") else 1) and size == len(out)-12
        jpeg = Image.open(io.BytesIO(out[12:]))
        if total == 4:
            for i, ref in enumerate(colors):
                pixel = jpeg.getpixel((i%3*384+192, i//3*384+192))
                assert all(abs(a-b)<8 for a,b in zip(pixel, ref)), pixel
        expected[file] = digest(out[12:])
    (ROOT / "expected.json").write_text(json.dumps(expected))
    async with await asyncio.start_unix_server(lambda r,w: server.serve(None,r,w), path=SOCKET,limit=32*1024):
        print("PASS GIF frame order and static image",flush=True)
        for _ in range(1200):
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
                    file = {41:"fixture.gif",42:inline("still.png"),43:"blocked",44:"bad"}[mid]
                    data=dict(message_type="group",message_id=mid,
                              sender=dict(nickname="Author"),
                              message=[dict(type="image",data=dict(file=file))])
                    data["group_id"] = room + (mid == 43)
                    data["sender"]["user_id"] = author
                elif action=="get_image":
                    assert args["file"] in ("fixture.gif","bad")
                    data=dict(file=inline("motion.gif") if args["file"]=="fixture.gif" else "base64://R0lGODlh")
                elif action in ("send_msg","send_group_msg"):
                    replies.put_nowait(args)
                    data={"message_id":123}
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

    async def send(mid):
        question="请按顺序描述色块的变化。"
        parts=[dict(type="reply",data=dict(id=str(mid))),mention(author),
               mention(bot),dict(type="text",data=dict(text=question))]
        if mid==45:
            parts=parts[2:]+[dict(type="image",data=dict(file=inline("still.png")))]
        event=dict(time=int(time.time()),post_type="message",message_type="group",sub_type="normal",
                   self_id=bot,sender=dict(nickname="Tester"),
                   font=0,message_id=100+mid,message=parts,raw_message=question)
        event["group_id"] = room
        event["user_id"] = event["sender"]["user_id"] = member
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
        cfg=cfg.replace('bin = "/usr/local/bin/codex"','bin = "/usr/bin/python3"')
        cfg=cfg.replace('args = ["app-server"', 'args = ["/check.py","model"')
        assert '"/check.py"' in cfg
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
                for mid,kind,files in [(41,"motion",["motion.gif"]),(42,"still",["still.png"]),
                                       (44,"missing",[]),(45,"still",["still.png"]),(43,None,[])]:
                    turn=ROOT/"turn.json"
                    turn.unlink(missing_ok=True)
                    await send(mid)
                    if kind is None:
                        await asyncio.sleep(3)
                        assert mid in lookups and not turn.exists() and replies.empty()
                        print("PASS rejected cross-group quote",flush=True)
                        continue
                    args=await asyncio.wait_for(replies.get(),22)
                    assert args.get("group_id") == room and turn.exists()
                    label,hashes,paths=json.loads(turn.read_text())
                    assert label==kind and hashes==[expected[f] for f in files],(mid,label,hashes)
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
