"""Private Unix socket RPC. No access to QQ credentials, Codex or arbitrary targets."""
import asyncio
import json
import logging
import os
import signal
import struct
import time
from pathlib import Path

from bridge import CONFIG, OWNER, OUTBOX, Plain
from plugins import Plugins

SOCKET=Path("/ipc/plugins.sock")
SEEN={}
os.umask(0o077)
logging.disable(logging.INFO)


async def respond(reader, writer, parts):
    payload=json.dumps(parts,ensure_ascii=False).encode()
    if len(payload)>16*1024*1024:
        payload=json.dumps([Plain("图片过大，请改用 电费 详情。")]).encode()
    writer.write(struct.pack(">I",len(payload))+payload)
    await writer.drain()
    return await asyncio.wait_for(reader.readexactly(1),40)==b"1"


async def serve(app,reader,writer):
    pending=None
    try:
        req=json.loads(await asyncio.wait_for(reader.readline(),5))
        if req.get("owner")!=OWNER:
            return
        if req.get("poll") is True:
            try:
                parts,pending=await asyncio.wait_for(OUTBOX.get(),15)
                if pending.done():
                    return
            except asyncio.TimeoutError:
                parts=[]
        else:
            cmd=req.get("command","")
            mid=req.get("id")
            if not isinstance(mid,int) or not isinstance(cmd,str) or len(cmd)>4096:
                return
            now=time.monotonic()
            for key in list(SEEN):
                if SEEN[key]<now:
                    del SEEN[key]
            if mid in SEEN:
                parts=[]
            else:
                SEEN[mid]=now+900
                try:
                    parts=await asyncio.wait_for(app.command(cmd,mid),125)
                except Exception as exc:
                    print("command error",type(exc).__name__,flush=True)
                    parts=[Plain("这次没能确认结果，先查状态再试吧。")]
        ok=await respond(reader,writer,parts)
        if pending and not pending.done():
            pending.set_result(ok)
    except (OSError,ValueError,asyncio.TimeoutError,asyncio.IncompleteReadError):
        pass
    finally:
        if pending and not pending.done():
            pending.set_result(False)
        writer.close()


async def main():
    stop=asyncio.Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig,stop.set)
    app=Plugins()
    try:
        await app.start()
        SOCKET.unlink(missing_ok=True)
        async with await asyncio.start_unix_server(
                lambda r,w: serve(app,r,w),path=SOCKET,limit=32768):
            print("Cirno plugins ready",flush=True)
            while not stop.is_set():
                jobs=[app.nc.task,app.cq.task,app.sk_task]
                if any(task is not None and task.done() for task in jobs):
                    raise RuntimeError("plugin job stopped")
                Path("/ipc/heartbeat").touch()
                try:
                    await asyncio.wait_for(stop.wait(),10)
                except asyncio.TimeoutError:
                    pass
    finally:
        SOCKET.unlink(missing_ok=True)
        await app.close()


if __name__=="__main__":
    asyncio.run(main())
