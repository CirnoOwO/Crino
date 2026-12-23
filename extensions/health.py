import asyncio
from pathlib import Path
import time
import json
import struct


async def check():
    if time.time()-Path("/ipc/heartbeat").stat().st_mtime>35:
        return False
    owner=json.loads(Path("/settings/config.json").read_text())["owner"]
    r,w=await asyncio.open_unix_connection("/ipc/plugins.sock")
    w.write(json.dumps({"owner":owner,"id":time.time_ns(),"command":"插件"}).encode()+b"\n")
    size=struct.unpack(">I",await r.readexactly(4))[0]
    parts=json.loads(await r.readexactly(size))
    w.write(b"1")
    await w.drain()
    w.close()
    return "森空岛" in parts[0]["text"]

if not asyncio.run(check()):
    raise SystemExit(1)
