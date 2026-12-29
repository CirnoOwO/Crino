#!/usr/bin/env python3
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

# In an isolated test container mount this same executable read-only as /test-bin/codex.
# Resolve only the fixture. A production CLI must never receive a test call.
if Path(sys.argv[0]).name == "codex":
    assert sys.argv[1]=="exec" and os.environ["DIARY_MOCK"]=="offline"
    text = sys.stdin.read()
    assert all(s not in text for s in ["仅限本地的问句","不公开的理由","不公开的小结"])
    schema = json.loads(Path(sys.argv[sys.argv.index("--output-schema")+1]).read_text())
    keys = set(schema["required"])
    assert not schema["additionalProperties"] and keys==set(schema["properties"])
    if keys == {"summary","reason","topic"}:
        assert "画完了一张画" in text
        reply = dict(summary="今天画画了。",reason="咱想写写画画。",topic="画完了一张画")
    elif keys == {"title","body"}:
        assert "画完了一张画" in text and "蓝兔子" not in text
        if "上次有无依据的细节" in text:
            reply = dict(title="小得意",body="咱今天画完了一张画，心里可得意啦。")
        else:
            reply = dict(title="蓝兔子",body="咱画了一只蹦蹦跳跳的蓝兔子，耳朵比树还高。")
    elif keys == {"answer","addition"}:
        extra = "咱还画了张合照，\n\n得数数人齐了没有！" if "画合照的经历" in text else ""
        reply = dict(answer="咱想起来了。",addition=extra)
    else:
        assert keys == {"verdict","reason"} and "verdict" in text
        assert "事实不符" in schema["properties"]["reason"]["enum"]
        reply = dict(verdict="拒绝",reason="事实不符") if "蓝兔子" in text else dict(verdict="通过",reason="无")
    print(json.dumps(dict(type="item.completed",item=dict(type="agent_message",text=json.dumps(reply)))))
    sys.exit(0)

BOT, OWNER = 81, 11

async def check():
    assert sys.argv[1:] in (["--offline"],["--retry"])
    peers = set()
    mailbox = {}
    events = asyncio.Queue()
    calls = []
    now = lambda: int(time.time())
    def identity():
        data = dict(bot=str(BOT),owner=str(OWNER))
        temp=Path("presence/temp")
        temp.write_text(json.dumps(dict(**data, friends=[str(OWNER)],groups=[],timestamp=now())))
        temp.replace("presence/ids.json")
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
        os.environ["CODEX_HOME"] = tmp + "/empty"
        os.environ["DIARY_MOCK"] = "offline"
        os.environ["PATH"] = "/test-bin:" + os.environ["PATH"]
        import shutil
        cli = Path("/test-bin/codex")
        assert shutil.which("codex")==str(cli) and cli.read_bytes()==Path(__file__).read_bytes()
        Path("empty/auth.json").write_text("{}")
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
        revised = dict(title=draft["title"], body=draft["body"]+"咱还画了张合照，得数数人齐了没有！")
        original = dict(counts=[0,0,0,1,0,0,0], scheduled=None, job=None, attempts=0, retry=0, failed=None,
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
            assert req["op"] in ("publish","check","withdraw")
            assert {name:req[name] for name in draft} == (revised if req["day"]==str(date) else draft)
            answer = answers.pop(0)
            w.write((answer+"\n").encode())
            await w.drain()
            w.close()

        def policy(rev, enabled=True, follow=True):
            Path("acl/features.json").write_text(json.dumps(dict(version=1,bot=str(BOT),revision=rev,
                defaults=dict(diaryPublic=enabled,diaryAuto=False,diaryFollow=follow),friends={},groups={},epochs={})))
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
            if sys.argv[1:] == ["--retry"]:
                # A pre-upgrade page has a stale scheduled time and no diagnostic history.
                journal=Path("state/qq-private-diary.json")
                legacy=dict(original,counts=[0,1,0,0,0,0,0],scheduled=now()-900,attempts=2,
                            failed="Spark",decided=False,summary="",reason="",draft=None,first=None,
                            version=0,status="Empty",delivery="None")
                journal.write_text(json.dumps(dict(book,pages={str(date):legacy})))
                proc=await start()
                try:
                    p=(await rpc())["page"]
                    assert p["failed"]=="Spark" and p["eveningRetry"] and not p["failures"]
                    assert not p["scheduled"] and not p["retry"] and not calls
                    assert "error" not in await rpc("retry",p)
                    assert "error" in await rpc("retry",p)
                    for _ in range(140):
                        current=(await rpc())["page"]
                        if current["retry"]:
                            break
                        await asyncio.sleep(.15)
                    assert current["busy"] and current["retry"] and not calls and not requests
                    prior,failed=current["failures"]
                    assert prior["reason"]=="旧版未记录具体原因" and not prior["at"]
                    assert failed["step"]=="独立复核" and failed["attempt"]==1
                    assert "当天活动" in failed["reason"] and set(failed)=={"at","attempt","step","reason"}
                    assert "蓝兔子" not in json.dumps(json.loads(journal.read_text()),ensure_ascii=False)
                finally:
                    await stop(proc)
                # Advance the synthetic retry deadline only, then exercise recovery on restart.
                stored=json.loads(journal.read_text())
                stored["pages"][str(date)]["retry"]=now()-1
                journal.write_text(json.dumps(stored))
                proc=await start()
                try:
                    _,letter=await asyncio.wait_for(events.get(),22)
                    assert "小得意" in letter and "蓝兔子" not in letter and "心里可得意" in letter
                    for _ in range(60):
                        done=(await rpc())["page"]
                        if done["delivery"]=="Verified":
                            break
                        await asyncio.sleep(.15)
                    assert done["delivery"]=="Verified" and done["publication"]=="Private"
                    assert done["status"]=="Review" and done["version"]==1 and done["failures"]==[prior,failed]
                    assert not done["retry"] and not done["eveningRetry"] and not done["failed"]
                    assert "error" in await rpc("retry",done)
                finally:
                    await stop(proc)
                proc=await start()
                try:
                    await asyncio.sleep(2)
                    assert (await rpc())["page"]==done and len(calls)==1 and events.empty() and not requests
                finally:
                    await stop(proc)
                print("Legacy retry, independent review, restart and one verified private delivery passed")
                return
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
                assert "「公开」" in letter and "私密收藏" in letter and draft["body"] in letter
                await say(2,"公开")
                await say(3,"公开",89)
                await say(4,"私密收藏",old)
                saved=(await rpc())["page"]
                assert saved["status"]=="Saved" and saved["publication"]=="Private" and not requests
                outdated=await preview(saved)
                assert "error" in await rpc("edit",saved,**revised)
                for action in ("shorten","boast","original","hold","drop","back","confirmDrop"):
                    assert "error" in await rpc(action,saved)
                await say(15,"再短一点",old)
                assert (await rpc())["page"]==saved
                policy(4,True,False)
                assert "error" in await rpc("reflect",saved,version=1,question="今天有什么好玩的？")
                await say(16,"今天还有什么好玩的？",old)
                assert (await rpc())["page"]==saved and not requests
                policy(5)
                async def idle():
                    for _ in range(100):
                        p=(await rpc())["page"]
                        if not p["busy"]:
                            assert not p["failed"], p["failed"]
                            return p
                        await asyncio.sleep(.1)
                    raise AssertionError("diary stuck")
                assert "error" in await rpc("reflect",saved,version=1,question="把标题改成我的好吗？")
                assert (await rpc("reflect",saved,version=1,question="仅限本地的问句，今天还有什么好玩的？"))["ok"]
                unchanged=await idle()
                assert unchanged["status"]=="Saved" and unchanged["draft"]==draft and unchanged["answer"] and events.empty()
                assert "仅限本地的问句" not in Path("state/qq-private-diary.json").read_text()
                await say(17,"今天画合照时有什么好玩的？",old)
                _,answer=await asyncio.wait_for(events.get(),7)
                assert "咱想起来了" in answer
                preview_id,letter=await asyncio.wait_for(events.get(),7)
                assert revised["body"] in letter and "私密收藏" in letter
                changed=await idle()
                assert changed["version"]==2 and changed["status"]=="Review" and changed["initial"]==draft
                assert changed["draft"]==revised and not requests
                assert "error" in await post(changed,outdated)
                assert "error" in await post(saved,outdated)
                _,result=await say(5,"公开",old)
                assert "最新稿" in result
                latest,letter=await say(6,"/日记")
                assert revised["body"] in letter and "第2稿" in letter
                await say(7,"公开。",latest)
                await say(8,"通过",latest)
                mailbox[latest]["target_id"]=4
                await say(9,"公开",latest)
                mailbox[latest]["target_id"]=OWNER
                part=mailbox[latest]["message"][0]["data"]
                original_text=part["text"]
                part["text"]=original_text+"！"
                await say(10,"公开",latest)
                part["text"]=original_text
                p=(await rpc())["page"]
                assert p["status"]=="Saved" and not requests
                print("PASS compact addendum, unchanged draft, owner, message, exact edition and no editing",flush=True)
                policy(2,False)
                assert not (await rpc())["publicEnabled"]
                await say(11,"确认公开",latest)
                assert "error" in await rpc("publicPreview",p,version=2)
                assert not requests
                policy(3)
                proof=await preview(p)
                answers.append("published")
                _,result=await say(12,"公开",latest)
                assert "博客瞬间" in result
                assert "error" in await post(p,proof)
                assert (await rpc())["page"]["publication"]=="Published"
                await say(13,"确认公开",latest)
                assert len(requests)==1 and requests[-1]==dict(op="publish",day=str(date),version="2",**revised)
                published, readback=await say(14,"/日记")
                assert revised["body"] in readback and "确认公开" not in readback and "博客瞬间" in readback
                # The phone sees text before send_private_msg returns its receipt. Only references
                # committed before this forced restart should remain actionable after it.
                for _ in range(100):
                    saved_book=json.loads(Path("state/qq-private-diary.json").read_text())
                    if [published,2] in saved_book["pages"][str(date)]["refs"]:
                        break
                    await asyncio.sleep(.04)
                else:
                    raise AssertionError("Missing verified copy")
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
                answers.append("withdrawn")
                await say(20,"撤稿",89)
                await say(21,"撤稿吧",published)
                assert len(requests)==6
                await say(18,"撤稿",published)
                hidden=(await rpc())["page"]
                assert hidden["publication"]=="Withdrawn" and hidden["status"]=="Saved"
                assert hidden["draft"]==revised and requests[-1]==dict(op="withdraw",day=str(date),version="2",**revised)
                await say(19,"公开",latest)
                assert "error" in await rpc("publicPreview",hidden,version=2)
                assert len(requests)==7
                answers.append("uncertain")
                assert "error" in await rpc("withdraw",done["page"],version=1)
                pending=(await rpc(day=date-1))["page"]
                assert pending["publication"]=="Withdrawing" and requests[-1]["op"]=="withdraw"
                await stop(proc)
                proc=await start()
                assert "error" in await rpc("withdraw",pending,version=1)
                assert len(requests)==8
                answers.append("withdrawn")
                hidden=(await rpc("checkPublic",pending,version=1))["page"]
                assert requests[-1]["op"]=="check" and hidden["publication"]=="Withdrawn"
                private=(await rpc("withdraw",absent["page"],version=1))["page"]
                assert private["status"]=="Saved" and private["draft"]==draft and len(requests)==9
                assert not events.qsize()
                print("PASS verified withdrawal, stale replay, private retention and read-only recovery",flush=True)
                assert not answers and not list(Path("state/qq-memory").rglob("*.json"))
                print("PASS web approval, restart, read-only checks and no automatic resend", flush=True)
            finally:
                await stop(proc)

if __name__ == "__main__":
    asyncio.run(check())
