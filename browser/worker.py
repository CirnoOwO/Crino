"""Offline Chromium. Legacy snapshots and capability-limited visitor turns."""

import asyncio
import json
import os
import re
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urldefrag

from playwright.async_api import Error, TimeoutError as BrowserTimeout, async_playwright

SOCKET = Path("/quiz/worker.sock")
DOM = Path(__file__).with_name("dom.js").read_text("utf-8")
SLOT = asyncio.Lock()
TYPES = {"html": "text/html", "css": "text/css", "js": "text/javascript", "json": "application/json"}
LINE_LIMIT = 24 * 1024
INPUT_LIMIT = 12 * 1024 * 1024
SHOT_LIMIT = 2 * 1024 * 1024


@dataclass(frozen=True)
class Result:
    title: str
    png: bytes


class Stop(Exception):
    pass


def valid(q, values):
    if not isinstance(values, list) or not values:
        return False
    if q["kind"] in ("text", "blanks"):
        return (len(values) == (1 if q["kind"] == "text" else len(q["options"]))
                and all(isinstance(v, str) and re.fullmatch(r"[\w \u3000，。！？、：；“”‘’（）…—,.!?'’-]{1,80}", v)
                        and v.strip() for v in values))
    return (all(type(n) is int and 1 <= n <= len(q["options"]) for n in values)
            and len(values) == len(set(values)) and
            (len(values) == len(q["options"]) if q["kind"] == "match" else len(values) == 1 or q["kind"] == "many"))


async def prop(item, *keys):
    for k in keys:
        item = await item.get_property(str(k))
    return item


async def apply(items, questions, answers):
    if (not isinstance(answers, list) or len(answers) != len(questions)
            or not all(valid(q, a) for q, a in zip(questions, answers))):
        raise Stop("invalid")
    for pos, (q, choices) in enumerate(zip(questions, answers)):
        record = await prop(items, "records", pos)
        target = (await prop(record, "targets", 0)).as_element()
        if q["kind"] in ("text", "blanks"):
            for i, value in enumerate(choices):
                target = (await prop(record, "targets", i)).as_element()
                await target.fill(value)
                if await target.input_value() != value:
                    raise Stop("invalid")
        elif q["kind"] == "match":
            for i, pair in enumerate(choices):
                left = (await prop(record, "targets", i)).as_element()
                right = (await prop(record, "inputs", pair-1)).as_element()
                await left.click()
                await right.click()
                if await left.get_attribute("data-linked") == "false":
                    raise Stop("invalid")
        elif q["kind"] == "select":
            index = await (await prop(record, "indices", choices[0]-1)).json_value()
            await target.select_option(index=index)
            if await target.evaluate("e => e.selectedIndex") != index:
                raise Stop("invalid")
        else:
            chosen = [c - 1 for c in choices]
            for i in range(len(q["options"])):
                if q["kind"] == "one" and i not in chosen:
                    continue
                el = (await prop(record, "inputs", i)).as_element()
                target = (await prop(record, "targets", i)).as_element()
                checked = "e => e.matches('input') ? e.checked : e.getAttribute('aria-checked') === 'true'"
                if await el.evaluate(checked) != (i in chosen):
                    await target.click()
                    # Auto-advance may remove a control. Do not click it twice.
                    if (await el.evaluate("e => e.isConnected && e.matches('input')") and
                            await el.evaluate(checked) != (i in chosen)):
                        raise Stop("invalid")


async def snapshot(page, old, state, wait=4.0):
    deadline = time.monotonic() + wait
    while True:
        if state["denied"]:
            raise Stop("network")
        try:
            refs = await page.evaluate_handle(DOM)
            view = await (await prop(refs, "view")).json_value()
        except Error:
            if page.is_closed() or time.monotonic() >= deadline:
                raise Stop("unsupported")
            await asyncio.sleep(.1)
            continue
        if view.get("stop"):
            raise Stop("unsafe")
        qs = view.get("questions")
        if not isinstance(qs, list) or len(json.dumps(qs, ensure_ascii=False).encode()) > LINE_LIMIT - 128:
            raise Stop("size")
        if view["result"] or ((qs or view["start"] or view["reveal"] or view["finish"]) and qs != old):
            return refs, view
        if time.monotonic() >= deadline:
            return refs, view
        await refs.dispose()
        await asyncio.sleep(.12)


async def public_viewport(page):
    """Never include form values or editable regions in a QQ screenshot."""
    private = page.locator("[data-private]:visible,input[type=password]:visible,"
                           "input[type=email]:visible,input[type=tel]:visible,"
                           "input[autocomplete=one-time-code]:visible,input[type=file]:visible")
    if await private.count():
        raise Stop("unsafe")
    mask = page.locator("input:visible,textarea:visible,select:visible,"
                        "[contenteditable]:visible,[role=textbox]:visible,"
                        "[role=searchbox]:visible,[data-private]:visible,iframe:visible")
    png = await page.screenshot(type="png", animations="disabled", timeout=3600,
                                mask=[mask], mask_color="#283545")
    if await private.count():
        raise Stop("unsafe")
    return png


async def capture(page, state, refs, view):
    """One viewport of the actual result. Never return a question or an interim frame."""
    if view["sensitive"]:
        raise Stop("unsafe")
    title = view["result"]
    try:
        focus = (await prop(refs, "focus")).as_element()
        await focus.scroll_into_view_if_needed()
        await asyncio.sleep(.32)
        # Wait for delayed scoring, and discard if the page changes during capture.
        for step in ("before", "after"):
            check, latest = await snapshot(page, None, state, .35)
            if latest["sensitive"]:
                raise Stop("unsafe")
            if latest["result"] != title or latest["questions"] != view["questions"]:
                raise Stop("changed")
            label = (await prop(check, "focus")).as_element()
            box = await label.bounding_box()
            await check.dispose()
            if not box or box["width"] <= 0 or box["height"] <= 0 or not (
                    box["x"] < 1280 and box["x"] + box["width"] > 0 and
                    0 <= box["y"] and box["y"] + box["height"] <= 720):
                raise Stop("screenshot")
            if step == "before":
                png = await public_viewport(page)
        if state["denied"]:
            raise Stop("network")
        if not png or len(png) > SHOT_LIMIT:
            raise Stop("screenshot")
        return Result(title, png)
    except Error:
        raise Stop("network" if state["denied"] else "screenshot")


async def conclude(page, state, refs, view, prior):
    # A reveal is distinct from a submit. Never click twice, even on a
    # slow transition. All navigation stays inside the prefetched bundle.
    def ready(current):
        # Some tests append the result below the last question. A pre-existing
        # sample score on that page is not this run's result.
        return (current["result"] and current["result"] != prior["result"]
                and (not current["questions"] or current["questions"] == prior["questions"]))

    if ready(view):
        return await capture(page, state, refs, view)
    if view["finish"] or (view["reveal"] and not view["canReveal"]):
        return "submit"
    if not view["canReveal"]:
        return "unconfirmed"
    await (await prop(refs, "show")).as_element().click()
    await refs.dispose()
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        await asyncio.sleep(.12)
        refs, view = await snapshot(page, None, state, .4)
        if ready(view):
            return await capture(page, state, refs, view)
        if view["finish"]:
            return "submit"
        await refs.dispose()
    return "unconfirmed"


async def interact(page, state, exchange):
    seen = set()
    started = False
    previous = None
    check = None
    while True:
        refs, view = await snapshot(page, previous, state)
        questions = view["questions"]
        if not questions:
            if not seen and not started and view["start"]:
                started = True
                previous = []
                await (await prop(refs, "begin")).as_element().click()
                await refs.dispose()
                continue
            if seen:
                return await conclude(page, state, refs, view, check)
            raise Stop("unsupported")
        sig = json.dumps(questions, ensure_ascii=False, sort_keys=True)
        if sig in seen:
            raise Stop("repeat")
        seen.add(sig)
        answers = await exchange({"questions": questions})
        if state["denied"]:
            raise Stop("network")
        # Re-check what the model saw. Dynamic pages can replace text and
        # reorder controls while the model is choosing.
        await refs.dispose()
        refs, check = await snapshot(page, None, state, .7)
        if check["questions"] != questions:
            raise Stop("changed")
        await apply(refs, questions, answers)
        await refs.dispose()
        await exchange({"applied": True})
        previous = questions
        await asyncio.sleep(.24)
        refs, after = await snapshot(page, None, state, 1.5)
        if after["questions"] and after["questions"] != previous:
            await refs.dispose()
            continue
        if after["result"] and after["result"] != check["result"]:
            return await conclude(page, state, refs, after, check)
        if after["next"]:
            if not after["canNext"]:
                raise Stop("network")
            await (await prop(refs, "nav")).as_element().click()
            await refs.dispose()
            continue
        if after["finish"] or after["reveal"]:
            return await conclude(page, state, refs, after, check)
        # Some single-question pages advance automatically after a delay.
        more, after = await snapshot(page, previous, state, 1.7)
        if after["questions"] and after["questions"] != previous:
            await more.dispose()
            continue
        return await conclude(page, state, more, after, check)


async def render(playwright, bundle, exchange):
    state = {"denied": False}
    files = bundle["files"]
    start = bundle["start"]
    if not start.startswith("https:") or files[start][0] != "html":
        raise Stop("invalid")
    async with await playwright.chromium.launch(chromium_sandbox=True, timeout=8000) as browser:
        context = await browser.new_context(offline=True, accept_downloads=False, service_workers="block",
                                            locale="zh-CN", viewport={"width": 1280, "height": 720})
        context.set_default_timeout(2300)
        page = await context.new_page()

        def blocked(*_):
            state["denied"] = True

        async def route(req):
            item = req.request
            url, _ = urldefrag(item.url)
            kind, text = files.get(url, (None, None))
            allowed = {"document": ("html",), "script": ("js",), "stylesheet": ("css",),
                       "fetch": ("json",), "xhr": ("json",)}
            target = item.resource_type
            if (item.method == "GET" and kind and kind in allowed.get(target, ())
                    and item.frame == page.main_frame):
                await req.fulfill(status=200, content_type=TYPES[kind]+"; charset=utf-8", body=text,
                                  headers={"Content-Security-Policy": "form-action 'none'; frame-src 'none'; "
                                           "object-src 'none'; worker-src 'none'; base-uri 'none'"})
                return
            if target in ("document", "xhr", "fetch", "eventsource", "websocket", "ping") or item.method != "GET":
                blocked()
            await req.abort()

        async def socket_route(ws):
            blocked()
            await ws.close()

        page.on("popup", blocked)
        page.on("download", blocked)
        page.on("dialog", lambda dialog: asyncio.create_task(dialog.dismiss()))
        await context.route("**/*", route)
        await context.route_web_socket("**/*", socket_route)
        await page.goto(start, wait_until="domcontentloaded", timeout=6000)
        try:
            return await interact(page, state, exchange)
        except Error:
            if state["denied"]:
                raise Stop("network")
            raise


async def serve(reader, writer):
    lock = asyncio.Lock()

    async def transfer(event):
        writer.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")).encode() + b"\n")
        await writer.drain()
        if "resource" in event:
            size, = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 22))
            if not 0 < size <= 2 * 1024 * 1024 + 128:
                raise Stop("size")
            mime, raw = (await asyncio.wait_for(reader.readexactly(size), 5)).split(b"\n", 1)
            return mime.decode("ascii"), raw
        if "questions" in event or "view" in event or "modes" in event:
            return json.loads(await asyncio.wait_for(reader.readline(), 46))

    async def exchange(event):
        async with lock:
            return await transfer(event)

    async def run():
        size, = struct.unpack(">I", await asyncio.wait_for(reader.readexactly(4), 26))
        if size == 0:
            return "ready"
        if size > INPUT_LIMIT:
            return "size"
        data = json.loads(await asyncio.wait_for(reader.readexactly(size), 3))
        # A disconnected caller can finish before its Chromium has closed.
        # Give teardown a moment, without queuing another active run.
        try:
            async with asyncio.timeout(1.5):
                await SLOT.acquire()
        except TimeoutError:
            return "busy"
        try:
            if set(data) == {"web"}:
                from visitor import visit
                return await visit(data["web"], exchange)
            async with async_playwright() as pw:
                return await render(pw, data, exchange)
        finally:
            SLOT.release()

    try:
        try:
            reason = await asyncio.wait_for(run(), 238)
        except Stop as exc:
            reason = str(exc)
        except (TimeoutError, BrowserTimeout):
            reason = "timeout"
        except Exception:
            reason = "unsupported"
        if isinstance(reason, Result) and not reason.png:
            await exchange({"grade_text": reason.title})
        elif isinstance(reason, Result):
            # The final header is followed by exactly one bounded binary PNG.
            await exchange({"result": {"title": reason.title, "size": len(reason.png)}})
            writer.write(reason.png)
            await writer.drain()
        else:
            await exchange({"end": reason})
    except (OSError, ValueError):
        pass
    finally:
        writer.close()


async def main():
    if "--health" in sys.argv:
        r, w = await asyncio.open_unix_connection(SOCKET)
        w.write(struct.pack(">I", 0))
        await w.drain()
        if json.loads(await asyncio.wait_for(r.readline(), 2)) != {"end": "ready"}:
            raise SystemExit(1)
        w.close()
        return
    os.umask(0o077)
    SOCKET.unlink(missing_ok=True)
    async with await asyncio.start_unix_server(serve, path=SOCKET, limit=LINE_LIMIT) as server:
        await server.serve_forever()


if __name__ == "__main__":
    # Share one protocol module with the visitor helpers when run as a script.
    sys.modules["worker"] = sys.modules[__name__]
    asyncio.run(main())
