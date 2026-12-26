"""Private Unix socket RPC. No access to QQ credentials, Codex or arbitrary targets."""
import asyncio
import json
import logging
import os
import signal
import struct
import sys
import time
from pathlib import Path

# This mode exits before loading plugin settings, accounts or command handlers.
def render_preview(raw):
    import io
    from PIL import Image, ImageOps
    with Image.open(io.BytesIO(raw), formats=("PNG", "JPEG", "GIF", "WEBP")) as image:
        pixels = image.width * image.height
        if not 0 < pixels <= 16 * 1024**2:
            raise ValueError
        if not getattr(image, "is_animated", False):
            image.thumbnail((1920, 1920))
            frame = ImageOps.exif_transpose(image).convert("RGBA")
            canvas = Image.new("RGB", frame.size, "white")
            canvas.paste(frame, mask=frame.getchannel("A"))
            total = sampled = 1
        else:
            # Bound cumulative decoding work, including GIF disposal and transparency.
            total = 0
            for i in range(401):
                try:
                    image.seek(i)
                except EOFError:
                    break
                total += 1
                if total > 400 or image.width * image.height * total > 80 * 1024**2:
                    raise ValueError
            sampled = min(total, 12 if image.format == "GIF" else 9)
            cols = 4 if sampled > 9 else min(sampled, 3)
            tile = 384
            canvas = Image.new("RGB", (cols*tile, ((sampled+cols-1)//cols)*tile), "#dddddd")
            for i in range(sampled):
                image.seek(round(i*(total-1)/max(1, sampled-1)))
                frame = image.convert("RGBA")
                frame.thumbnail((tile-4, tile-4))
                box = Image.new("RGB", (tile-2, tile-2), "white")
                box.paste(frame, ((tile-2-frame.width)//2, (tile-2-frame.height)//2), frame.getchannel("A"))
                canvas.paste(box, (i%cols*tile+1, i//cols*tile+1))
        out = io.BytesIO()
        canvas.save(out, format="JPEG", quality=91, subsampling=0)
        payload = out.getvalue()
        if len(payload) > 8*1024*1024:
            raise ValueError
        return struct.pack(">III", total, sampled, len(payload)) + payload


if __name__ == "__main__" and sys.argv[1:] == ["--image-preview"]:
    import resource
    resource.setrlimit(resource.RLIMIT_AS, (384*1024**2,)*2)
    resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
    sys.stdout.buffer.write(render_preview(sys.stdin.buffer.read(8*1024**2+1)))
    sys.exit(0)


PREVIEW_SLOT = asyncio.Semaphore(1)


async def send_preview(reader, writer):
    size, = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 2))
    if not 0 < size <= 8*1024**2 or PREVIEW_SLOT.locked():
        return
    async with PREVIEW_SLOT:
        raw = await asyncio.wait_for(reader.readexactly(size), 3)
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-B", __file__, "--image-preview",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, env={}, cwd="/tmp")
        try:
            payload, _ = await asyncio.wait_for(proc.communicate(raw), 5)
            if proc.returncode == 0 and 12 < len(payload) <= 8*1024**2+12:
                writer.write(payload)
                await asyncio.wait_for(writer.drain(), 2)
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()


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
        line=await asyncio.wait_for(reader.readline(),5)
        if line == b"image-preview-v1\n":
            await send_preview(reader,writer)
            return
        req=json.loads(line)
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
