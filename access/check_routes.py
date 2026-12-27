"""Run only in the candidate image with --network none. Both peers are fake."""
import asyncio
import json
import os
from pathlib import Path
import re
import tempfile
import time

import websockets

OWNER, BOT, FRIEND, GROUP, SETUP = 11, 22, 33, 44, 55


async def run():
    peers, calls, sends = set(), [], []

    async def onebot(ws):
        peers.add(ws)
        try:
            async for line in ws:
                obj=json.loads(line)
                action=obj["action"]
                data={}
                if action=="get_login_info":
                    data=dict(user_id=BOT,nickname="Cirno")
                elif action.startswith("send"):
                    sends.append((action,obj["params"]))
                    data=dict(message_id=1)
                await ws.send(json.dumps(dict(status="ok",retcode=0,echo=obj["echo"],data=data)))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)

    observed=[]
    scheduled,acks=asyncio.Queue(),asyncio.Queue()
    async def plugin(reader,writer):
        try:
            req=json.loads(await reader.readline())
            if req.get("poll"):
                report=await scheduled.get()
                result=json.dumps(report).encode()
                writer.write(len(result).to_bytes(4,"big")+result)
                await writer.drain()
                acks.put_nowait(await reader.readexactly(1))
                return
            if req.get("op")=="getPeriodic":
                observed.append(req)
                result=json.dumps(dict(ok=True,auto=True,report=True)).encode()
                writer.write(len(result).to_bytes(4,"big")+result)
                await writer.drain()
                return
            calls.append(req)
            result=json.dumps([dict(text="fixture")]).encode()
            writer.write(len(result).to_bytes(4,"big")+result)
            await writer.drain()
            await reader.readexactly(1)
        finally:
            writer.close()

    mid=0
    async def check(text,allowed,actor=FRIEND,gid=GROUP,at=False,sub=None,mismatch=False):
        nonlocal mid
        mid+=1
        n=len(calls)
        assert len(sends)==n
        msg=[dict(type="text",data=dict(text=text))]
        if at:
            msg.insert(0,dict(type="at",data=dict(qq=str(BOT))))
        event=dict(time=int(time.time()),self_id=BOT,post_type="message",message_id=mid,
                   message_type="group" if gid else "private",sub_type=sub or ("normal" if gid else "friend"),
                   font=0,user_id=actor,raw_message=text,message=msg,
                   sender=dict(user_id=actor+int(mismatch),nickname="Test"))
        if gid:
            event["group_id"]=gid
        for ws in list(peers):
            await ws.send(json.dumps(event))
        for _ in range(80 if allowed else 8):
            await asyncio.sleep(.05)
            if len(sends)>n:
                break
        assert len(calls)==len(sends)==n+int(allowed), (mid,text,len(calls),len(sends),n)
        if allowed:
            assert calls[-1]["owner"]==str(OWNER) and calls[-1]["id"]==mid
            action,args=sends[-1]
            assert action=="send_private_msg" and args["user_id"]==actor and "group_id" not in args
            report=args["message"][0]["data"]["text"]
            assert report.count("⚙ ") == 1 and report.startswith("⚙ ") and report.endswith("\nfixture")
            assert ("老师" if actor == FRIEND else "咱") in report

    with tempfile.TemporaryDirectory() as td:
        os.chdir(td)
        for sub in ("workspace","empty","state","acl","presence"):
            Path(sub).mkdir()
        config=Path("/app/cirno.template.toml").read_text().replace("/app/data",td).replace("/app/persona/","/app/")
        Path("cirno.toml").write_text(re.sub(r"owner_qq = .*",f"owner_qq = [{OWNER}]",config))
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
        os.environ["CIRNO_QQ_MEMORY"]="1"
        os.environ["CIRNO_DECISION_SOCKET"]=td+"/decision.sock"
        os.environ["CIRNO_PLUGIN_SOCKET"]=td+"/plugin.sock"
        Path("mentions.json").write_text(json.dumps(dict(group=SETUP,public_mentions=True,aliases=["琪露诺"])))
        ids=dict(bot=str(BOT),owner=str(OWNER))
        live=dict(ids,friends=[str(OWNER),str(FRIEND),"66"],groups=[str(GROUP),str(SETUP),"77"],timestamp=int(time.time()))
        grant=dict(friends=[str(FRIEND)],groups=[str(GROUP),str(SETUP)])
        rules=dict(ids,version=1,plugins=dict(skland=grant,netease=dict(grant,groups=[]),power=grant))
        policy=Path("acl/policy.json")
        roster=Path("presence/ids.json")
        roster.write_text(json.dumps(live))
        # A group command delivers in private. Its confirmation must follow
        # the recipient's role even if ordinary DM chat is disabled.
        directory=Path("state/qq-memory")/str(BOT)
        directory.mkdir(parents=True)
        teacher=dict(role="keine",dm=False,epoch=1)
        roles=dict(admin=OWNER,revision=1,friends={str(FRIEND):teacher},groups={str(SETUP):teacher})
        (directory/"voices.json").write_text(json.dumps(roles))
        async with await asyncio.start_unix_server(plugin,td+"/plugin.sock"), websockets.serve(onebot,"127.0.0.1",31337):
            proc=await asyncio.create_subprocess_exec("cirno")
            try:
                for _ in range(60):
                    if len(peers)>=2:
                        break
                    await asyncio.sleep(.1)
                assert peers
                await asyncio.sleep(.6)
                await check("/9 skd",False)
                policy.write_text(json.dumps(rules))
                await check("/9 skd",True)
                await check("/9 电费",True,at=True)
                await check("@琪露诺 /9 电费",True)
                await check("/9 skd",True,actor=OWNER)
                await check("/9 网易云签到",True,gid=None)
                await check("/9 网易云签到",False)
                await check("/9 skd",False,gid=77)
                await check("/9 skd",False,actor=OWNER,gid=77)
                await check("/9 skd",False,actor=66)
                await check("/9 skd",False,gid=SETUP)
                await check("/9 skd",False,sub="group",gid=None)
                await check("/9 skd",False,mismatch=True)
                await check("/9 电费 绑定",False)
                await check("/9 skdlogout",False,gid=None)
                await check("电费",False)
                roster.write_text(json.dumps(dict(live,timestamp=1)))
                await check("/9 电费",False)
                roster.write_text(json.dumps(live))
                rules["plugins"]["skland"]={}
                policy.write_text(json.dumps(rules))
                await check("/9 skd",False)
                await check("/9 电费",True)
                await check("/9 skdstatus",True,gid=None,actor=OWNER)
                await asyncio.sleep(.3)
                assert len(sends)==len(calls)==7

                def configure(defaults, local=None):
                    cfg=dict(ids,version=1,revision=1,epochs={},groups={},friends={},defaults=defaults)
                    if local:
                        cfg["groups"][str(GROUP)]=local
                    path=Path("acl/new")
                    path.write_text(json.dumps(cfg))
                    path.replace("acl/features.json")
                configure(dict(power=False,netease=False,skland=False))
                await check("/9 电费",False)
                await check("/9 skd",False,gid=None,actor=OWNER)
                await check("/9 网易云签到",False,gid=None)
                configure(dict(power=False),dict(power=True,netease=True))
                await check("/9 电费",True)
                await check("/9 电费",False,gid=None)
                await check("/9 电费",False,actor=66)
                await check("/9 网易云签到",False)
                configure({},dict(power=False))
                await check("/9 电费",False,at=True)
                await check("/9 电费",True,gid=None)
                configure({})
                await check("/9 电费",True)
                Path("acl/features.json").write_text("{")
                await check("/9 电费",False)
                configure({})
                print("PASS",mid,"routing cases")

                async def query(**changes):
                    packet=dict(ids,op="getPeriodic",plugin="netease")
                    packet.update(changes)
                    reader,writer=await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
                    try:
                        writer.write(json.dumps(packet).encode()+b"\n")
                        await writer.drain()
                        return json.loads(await asyncio.wait_for(reader.read(),3))
                    finally:
                        writer.close()

                assert (await query())["ok"]
                assert "error" in await query(owner=str(FRIEND))
                assert "error" in await query(bot="9")
                assert "error" in await query(plugin="other")
                assert len(observed)==1
                print("PASS periodic socket identity and plugin scope")

                async def deliver(parts):
                    start=len(sends)
                    scheduled.put_nowait(parts)
                    assert await asyncio.wait_for(acks.get(),6)==b"1"
                    actual=sends[start:]
                    assert all(action=="send_private_msg" for action,_ in actual)
                    return [(data["user_id"],data["message"]) for _,data in actual]

                for role,report in [("咱","森空岛签到完成，奖励 2 份。"),("老师","网易签到失败，登录已失效。")]:
                    if role=="老师":
                        roles["revision"]+=1
                        roles["friends"]={str(OWNER):teacher}
                        (directory/"voices.json").write_text(json.dumps(roles))
                    [(who,parts)]=await deliver([dict(text=report)])
                    assert who==OWNER and len(parts)==1
                    text=parts[0]["data"]["text"]
                    assert text.startswith("⚙ ") and role in text and text.endswith(report)

                picture=dict(image="YWJj")
                [(who,parts)]=await deliver([picture])
                assert who==OWNER and len(parts)==1 and parts[0]["type"]=="image"
                untouched=parts[0]
                notices=await deliver([dict(power_low_v1=True),picture])
                assert len(notices)==2 and {who for who,_ in notices}=={OWNER,FRIEND}
                for who,(image,message) in notices:
                    assert image==untouched and message["type"]=="text"
                    text=message["data"]["text"]
                    assert text.startswith("⚙ ") and "不足10元" in text
                    assert ("老师" if who==OWNER else "咱们") in text
                print("PASS scheduled results, live role change, power warnings and image-only delivery")
            finally:
                if proc.returncode is None:
                    proc.terminate()
                await proc.wait()


if __name__=="__main__":
    asyncio.run(run())
