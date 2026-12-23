"""Run inside the Cirno image with a fake OneBot, never on the real QQ socket."""
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

import websockets

OWNER, BOT = 123456789, 87654321
if "--plugins" in sys.argv:
    import tomllib
    OWNER, = tomllib.loads(Path("/test-owner.toml").read_text())["owner_qq"]


async def run():
    peers, replies = set(), asyncio.Queue()
    async def adapter(ws):
        peers.add(ws)
        try:
            async for line in ws:
                obj = json.loads(line)
                action, args = obj["action"], obj["params"]
                data = {}
                if action == "get_login_info":
                    data = {"nickname": "Cirno", "user_id": BOT}
                if action == "set_input_status" and args.get("user_id") == OWNER:
                    data = {}
                elif action.startswith("send") or action.startswith("set_"):
                    replies.put_nowait((action, args))
                    data = {"message_id": 123}
                await ws.send(json.dumps(dict(status="ok", retcode=0, echo=obj["echo"], data=data)))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)

    async def send(mid, text, uid=OWNER, kind="private", subtype="friend"):
        msg = [{"type":"text", "data":{"text": text}}]
        o = dict(time=int(time.time()), self_id=BOT, post_type="message", message_type=kind,
                 sub_type=subtype, message_id=mid, user_id=uid, raw_message=text,
                 font=0, sender=dict(user_id=uid, nickname="Tester"), message=msg)
        if kind == "group":
            o["group_id"] = 998877
            msg.insert(0, {"type":"at", "data":{"qq":str(BOT)}})
        for ws in list(peers):
            await ws.send(json.dumps(o,ensure_ascii=False))

    async def receive(timeout=6):
        action, params = await asyncio.wait_for(replies.get(), timeout)
        assert action in ("send_private_msg","send_msg") and params.get("user_id") == OWNER, action
        msg = params["message"]
        return msg if isinstance(msg,str) else "".join(
            x["data"]["text"] for x in msg if x["type"]=="text")

    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        for sub in ["workspace","empty","state"]:
            Path(sub).mkdir()
        config = Path("/app/cirno.template.toml").read_text().replace("/app/data", td).replace("/app/persona/", "/app/")
        Path("cirno.toml").write_text(config.replace("123456789",str(OWNER)))
        Path("kovi.plugin.toml").write_bytes(Path("/app/kovi.plugin.toml").read_bytes())
        Path("kovi.conf.toml").write_text("""[config]
main_admin=123456789
admins=[]
debug=false
[server]
host="127.0.0.1"
port=31337
path="/"
all_in_one=true
secure=false
access_token="dummy"
""".replace("123456789",str(OWNER)))
        async with websockets.serve(adapter, "127.0.0.1", 31337, max_size=16*1024*1024):
            proc = await asyncio.create_subprocess_exec("cirno")
            try:
                for _ in range(60):
                    if len(peers)>=2: break
                    await asyncio.sleep(.1)
                print("OneBot sockets",len(peers),flush=True)
                assert peers
                await asyncio.sleep(.6)
                await send(1,"/9",OWNER+1)
                await send(2,"/9",kind="group",subtype="normal")
                await send(3,"/9",subtype="group")
                await send(4,"/9",BOT)
                await asyncio.sleep(1.3)
                assert replies.empty(), "unexpected reply to blocked event"
                await send(5,"/9")
                assert "琪露诺" in await receive()
                print("PASS owner /9, blocked guest, group @, temporary session, self",flush=True)
                if "--plugins" in sys.argv:
                    mid = int(time.time()) - 1000
                    await send(mid, "/skd", OWNER+1)
                    await send(mid+1, "网易状态",kind="group",subtype="normal")
                    await asyncio.sleep(1)
                    assert replies.empty()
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
                    print("PASS private electricity dashboard",len(image["data"]["file"]))
                if "--live-model" in sys.argv:
                    await send(6,"你叫什么？只回答你的中文名字。请记住本轮测试数字是37。")
                    reply = await receive(155)
                    print("persona match", "琪露诺" in reply, "reply length",len(reply),flush=True)
                    assert "琪露诺" in reply
                    await send(7,"刚刚的测试数字加5是多少？只回答阿拉伯数字。")
                    assert "42" in await receive(155)
                    print("PASS Codex reply and context resume",flush=True)
            finally:
                if proc.returncode is None:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), 6)


asyncio.run(run())
