"""Read only the bot's current contacts. No messages or send actions."""
import asyncio
import json
import os
from pathlib import Path
import secrets
import time
import tomllib


def ident(value):
    n = int(value)
    if n < 1 or n >= 2**63:
        raise ValueError("invalid identifier")
    return str(n)


def clean(value):
    return "".join(ch for ch in str(value or "") if ch.isprintable()).strip()[:120]


def contacts(login, friends, groups, owner):
    data = dict(bot=ident(login["user_id"]),owner=ident(owner),friends=[],groups=[])
    for item in friends:
        uid = ident(item["user_id"])
        data["friends"].append(dict(id=uid,name=clean(item.get("nickname")) or "未命名好友",
                                    remark=clean(item.get("remark"))))
    for item in groups:
        data["groups"].append(dict(id=ident(item["group_id"]),name=clean(item.get("group_name")) or "未命名群聊"))
    if data["bot"]==data["owner"] or not any(x["id"]==data["owner"] for x in data["friends"]):
        raise ValueError("owner relationship unavailable")
    data["timestamp"]=int(time.time())
    return data


async def load():
    import websockets
    cfg=tomllib.loads(Path("/kovi.toml").read_text())
    results=[]
    async with websockets.connect("ws://127.0.0.1:3001/",open_timeout=4,close_timeout=1,
            extra_headers={"Authorization":"Bearer "+cfg["server"]["access_token"]},
            max_size=8*1024*1024) as ws:
        for action in ("get_login_info","get_friend_list","get_group_list"):
            echo=secrets.token_hex(12)
            await ws.send(json.dumps(dict(action=action,params={},echo=echo)))
            while True:
                obj=json.loads(await ws.recv())
                if obj.get("echo")==echo:
                    if obj.get("retcode")!=0:
                        raise ValueError("directory unavailable")
                    results.append(obj["data"])
                    break
    return contacts(*results,cfg["config"]["main_admin"])


async def main():
    os.umask(0o077)
    lock=asyncio.Lock()
    cache={}
    async def refresh():
        nonlocal cache
        async with lock:
            if 0 <= time.time()-cache.get("timestamp",0)<5:
                return cache
            data=await asyncio.wait_for(load(),12)
            ids=dict(data,friends=[x["id"] for x in data["friends"]],groups=[x["id"] for x in data["groups"]])
            tmp=Path("/presence/ids.tmp")
            tmp.write_text(json.dumps(ids))
            tmp.replace("/presence/ids.json")
            cache=data
            return data

    async def serve(reader,writer):
        try:
            if await asyncio.wait_for(reader.readexactly(1),2)==b"1" or not cache:
                await refresh()
            writer.write(json.dumps(cache,ensure_ascii=False).encode())
            await asyncio.wait_for(writer.drain(),4)
        except Exception:
            pass
        finally:
            writer.close()

    path=Path("/shared/contacts.sock")
    path.unlink(missing_ok=True)
    async with await asyncio.start_unix_server(serve,path=path):
        while True:
            try:
                await refresh()
            except Exception:
                print("Contact refresh unavailable",flush=True)
            await asyncio.sleep(60)


if __name__=="__main__":
    asyncio.run(main())
