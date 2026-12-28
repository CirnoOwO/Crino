"""Isolated OneBot and journal sockets with synthetic data. Run only in an offline candidate."""
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import websockets

BOT, OWNER = 81, 11

async def check():
    assert sys.argv[1:] == ["--offline"]
    peers = set()
    mailbox = {}
    events = asyncio.Queue()
    calls = []
    now = lambda: int(time.time())
    def identity():
        data = dict(bot=str(BOT),owner=str(OWNER))
        Path("presence/ids.json").write_text(json.dumps(dict(**data, friends=[str(OWNER)],groups=[],timestamp=now())))
        return data

    async def service(ws):
        peers.add(ws)
        try:
            async for line in ws:
                call = json.loads(line)
                op, args = call["action"], call["params"]
                data = {}
                if op == "get_login_info":
                    data = dict(user_id=BOT, nickname="Ice")
                elif op == "get_msg":
                    data = mailbox.get(int(args["message_id"]), {})
                elif op.startswith("send"):
                    calls.append(op)
                    assert op in ("send_private_msg","send_msg") and args.get("user_id") == OWNER and not args.get("group_id")
                    idx = 30 + len(calls)
                    content = args["message"]
                    assert isinstance(content,list) and all(item["type"]=="text" for item in content)
                    mailbox[idx] = dict(message_id=idx,message_type="private",target_id=OWNER,
                        sender=dict(user_id=BOT),message=content)
                    events.put_nowait((idx,"".join(p["data"]["text"] for p in content)))
                    if "稿" in mailbox[idx]["message"][0]["data"]["text"]:
                        await asyncio.sleep(.34)  # client sees it ahead of the receipt
                    data = {"message_id":idx}
                await ws.send(json.dumps(dict(status="ok",retcode=0,data=data,echo=call["echo"])))
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            peers.discard(ws)

    async def msg(mid,text,quote=None):
        parts = [dict(type="text",data=dict(text=text))]
        if quote is not None:
            parts.insert(0,dict(type="reply",data=dict(id=str(quote))))
        event = dict(time=now(),self_id=BOT,post_type="message",message_type="private",sub_type="friend",
                     message_id=mid,user_id=OWNER,raw_message=text,message=parts,font=0,
                     sender=dict(user_id=OWNER,nickname="Tester"))
        for peer in list(peers):
            await peer.send(json.dumps(event,ensure_ascii=False))

    async def rpc(action="view",page=None,**extras):
        req = dict(op="diary",**identity(),action=action)
        if page:
            req.update(day=page["day"],rev=page["rev"])
        req.update(extras)
        r,w = await asyncio.open_unix_connection("state/profile-ipc/admin.sock")
        w.write(json.dumps(req).encode()+b"\n")
        await w.drain()
        data = json.loads(await asyncio.wait_for(r.read(),8))
        w.close()
        return data

    async def start():
        proc = await asyncio.create_subprocess_exec("cirno",stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
        for _ in range(90):
            if len(peers)>=2 and Path("state/profile-ipc/admin.sock").is_socket():
                await asyncio.sleep(.45)
                return proc
            assert proc.returncode is None
            await asyncio.sleep(.1)
        raise RuntimeError("candidate offline")

    async def stop(proc):
        if proc.returncode is None:
            proc.terminate()
            await asyncio.wait_for(proc.wait(),8)
        await asyncio.sleep(.4)

    with tempfile.TemporaryDirectory() as tmp:
        os.chdir(tmp)
        os.environ["CIRNO_QQ_MEMORY"]="1"
        os.environ["CIRNO_DECISION_SOCKET"]=tmp+"/decision.sock"
        os.environ.pop("CIRNO_PLUGIN_SOCKET",None)
        for d in ("presence","state","empty","workspace","acl"):
            Path(d).mkdir()
        identity()
        config = Path("/app/cirno.template.toml").read_text().replace("/app/data",tmp).replace("/app/persona/","/app/")
        config, n = re.subn("(?m)^owner_qq = .*?$",f"owner_qq = [{OWNER}]",config)
        assert n==1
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
access_token=""
""")
        # Legacy book: no publication field. Never submit merely on opening or restarting.
        date = (now() + 8 * 3600) // 86400
        draft = dict(title="雪地里的圆圈", body="咱在雪地里绕了一大圈，结果又看见了自己的脚印。")
        revised = dict(title="脚印", body="这次咱画下了每一个脚印，终于知道刚才走了多远啦。")
        original = dict(counts=[0]*7, scheduled=None, job=None, attempts=0, retry=0, failed=None,
                        reason="不公开的理由", summary="不公开的小结", decided=True, topic=None,
                        draft=draft, first=draft, version=1, rev=1, status="Review", delivery="Verified", refs=[])
        book = dict(schema=1, me=BOT, owner=OWNER, opened=date, pages={str(date-k):original for k in range(4)})
        Path("state/qq-private-diary.json").write_text(json.dumps(book))
        path = tmp + "/journal.sock"
        os.environ["CIRNO_JOURNAL_SOCKET"] = path
        requests = []
        answers = []
        async def fake_blog(r, w):
            req = json.loads(await r.read())
            requests.append(req)
            assert set(req)=={"op","day","version","title","body"}
            assert req["op"] in ("publish","check")
            assert {name:req[name] for name in draft} == (revised if req["day"]==str(date) else draft)
            answer = answers.pop(0)
            w.write((answer+"\n").encode())
            await w.drain()
            w.close()

        def policy(rev, enabled=True):
            Path("acl/features.json").write_text(json.dumps(dict(version=1,bot=str(BOT),revision=rev,
                defaults=dict(diaryPublic=enabled,diaryAuto=False),friends={},groups={},epochs={})))
        policy(1)
        async def say(idx, text, ref=None):
            await msg(idx, text, ref)
            mid, result = await asyncio.wait_for(events.get(), 7)
            assert result.startswith("⚙ ") and result.count("⚙")==1
            return mid, result

        async def preview(p):
            result = await rpc("publicPreview",p,version=p["version"])
            assert result["page"] == p and result["publicEnabled"] and len(result["preview"])==48
            return result["preview"]

        async def post(p, proof):
            return await rpc("makePublic",p,version=p["version"],preview=proof)

        async with await asyncio.start_unix_server(fake_blog,path), websockets.serve(service,"127.0.0.1",31337):
            proc=await start()
            try:
                current=await rpc()
                p=current["page"]
                assert p["publication"]=="Private" and current["publicEnabled"] and not requests and not calls
                assert "error" in await rpc("publicPreview",p,version=1,owner="4")
                assert "error" in await rpc("publicPreview",p,version=1,body="改了")
                assert "error" in await post(p,"aa"*24)
                assert "error" in await rpc("checkPublic",p,version=1)
                assert "error" in await rpc("publish",p)
                old,letter=await say(1,"/日记")
                assert "确认公开" in letter and draft["body"] in letter
                await say(2,"确认公开")
                await say(3,"确认公开",89)
                await say(4,"同意",old)
                saved=(await rpc())["page"]
                assert saved["status"]=="Saved" and saved["publication"]=="Private" and not requests
                outdated=await preview(saved)
                changed=(await rpc("edit",saved,**revised))["page"]
                assert changed["version"]==2
                assert "error" in await post(changed,outdated)
                assert "error" in await post(saved,outdated)
                _,result=await say(5,"确认公开",old)
                assert "最新稿" in result
                latest,letter=await say(6,"/日记")
                assert revised["body"] in letter
                await say(7,"确认公开。",latest)
                await say(8,"通过",latest)
                mailbox[latest]["target_id"]=4
                await say(9,"确认公开",latest)
                mailbox[latest]["target_id"]=OWNER
                part=mailbox[latest]["message"][0]["data"]
                original_text=part["text"]
                part["text"]=original_text+"！"
                await say(10,"确认公开",latest)
                part["text"]=original_text
                p=(await rpc())["page"]
                assert p["status"]=="Saved" and not requests
                print("PASS private choices, owner, message, exact draft and version",flush=True)
                policy(2,False)
                assert not (await rpc())["publicEnabled"]
                await say(11,"确认公开",latest)
                assert "error" in await rpc("publicPreview",p,version=2)
                assert not requests
                policy(3)
                proof=await preview(p)
                answers.append("published")
                _,result=await say(12,"确认公开",latest)
                assert "博客瞬间" in result
                assert "error" in await post(p,proof)
                assert (await rpc())["page"]["publication"]=="Published"
                await say(13,"确认公开",latest)
                assert len(requests)==1 and requests[-1]==dict(op="publish",day=str(date),version="2",**revised)
                _, readback=await say(14,"/日记")
                assert revised["body"] in readback and "确认公开" not in readback and "博客瞬间" in readback
                print("PASS switch, QQ approval and cross-channel duplicate suppression",flush=True)

                prior=(await rpc(day=date-1))["page"]
                proof=await preview(prior)
                assert (await rpc(day=date-1))["preview"] is None
                assert "error" in await post(prior,"aa"*24)
                answers.append("uncertain")
                assert "error" in await post(prior,proof)
                blocked=(await rpc(day=date-1))["page"]
                assert blocked["publication"]=="Checking" and len(requests)==2
                assert "error" in await rpc("edit",blocked,**revised)
                assert "error" in await post(blocked,proof)
                await stop(proc)
                proc=await start()
                assert (await rpc(day=date-1))["page"]==blocked and len(requests)==2
                answers.append("published")
                done=await rpc("checkPublic",blocked,version=1)
                assert done["page"]["publication"]=="Published" and requests[-1]["op"]=="check"
                assert "error" in await rpc("drop",done["page"])
                next_page=(await rpc(day=date-2))["page"]
                answers.append("published")
                ok=await post(next_page,await preview(next_page))
                assert ok["page"]["publication"]=="Published" and ok["preview"] is None
                last=(await rpc(day=date-3))["page"]
                answers.extend(["uncertain","absent"])
                assert "error" in await post(last,await preview(last))
                waiting=(await rpc(day=date-3))["page"]
                absent=await rpc("checkPublic",waiting,version=1)
                assert absent["page"]["publication"]=="Private"
                assert [j["op"] for j in requests]==["publish","publish","check","publish","publish","check"]
                assert not answers and not list(Path("state/qq-memory").rglob("*.json"))
                print("PASS web approval, restart, read-only checks and no automatic resend", flush=True)
            finally:
                await stop(proc)

if __name__ == "__main__":
    asyncio.run(check())
