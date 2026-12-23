"""Read-only OneBot probe. No outbound QQ messages and no raw data in logs."""
import asyncio
import json
import tomllib
from pathlib import Path
import websockets


async def probe():
    cfg = tomllib.loads(Path("/app/kovi.conf.toml").read_text())
    server = cfg["server"]
    assert server["host"]=="127.0.0.1" and server["port"]==3001
    async with websockets.connect("ws://127.0.0.1:3001/",extra_headers={
        "Authorization": "Bearer "+server["access_token"]
    }, open_timeout=5, close_timeout=2) as ws:
        for action in ("get_login_info","get_status","get_friend_list"):
            await ws.send(json.dumps(dict(action=action,params={},echo=action)))
            async with asyncio.timeout(10):
                async for line in ws:
                    obj = json.loads(line)
                    if obj.get("echo")==action:
                        assert obj["retcode"]==0
                        data = obj["data"]
                        break
                else:
                    raise RuntimeError("disconnected")
            if action=="get_login_info":
                assert int(data["user_id"])>0 and int(data["user_id"])!=cfg["config"]["main_admin"]
            elif action=="get_status":
                print("online", data["online"],"healthy",data["good"])
                assert data["online"] and data["good"]
            else:
                assert any(int(x["user_id"])==cfg["config"]["main_admin"] for x in data)
                print("Administrator is a QQ friend")


asyncio.run(probe())
