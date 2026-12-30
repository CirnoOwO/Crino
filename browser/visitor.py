"""Anonymous document sessions. Chromium stays off network for its entire lifetime."""

import asyncio
import json
import re
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

from playwright.async_api import Error, TimeoutError as BrowserTimeout, async_playwright

from worker import LINE_LIMIT, SHOT_LIMIT, Result, Stop, prop, public_viewport

READER = Path(__file__).with_name("reader.js").read_text("utf-8")
# Each open tab has a renderer. Bound resident processes within the container.
MAX_TABS = 3
TABS = OrderedDict()
ENGINE = None
BROWSER = None
POLICY = {"Content-Security-Policy": "form-action 'self'; frame-src 'none'; object-src 'none'; "
          "worker-src 'none'; base-uri 'none'; media-src 'none'; manifest-src 'none'",
          "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff",
          "Permissions-Policy": "geolocation=(), camera=(), microphone=(), payment=()"}


async def engine():
    global ENGINE, BROWSER
    if ENGINE is None:
        ENGINE = await async_playwright().start()
    if BROWSER is None or not BROWSER.is_connected():
        TABS.clear()
        BROWSER = await ENGINE.chromium.launch(chromium_sandbox=True, timeout=8000)
    return BROWSER


async def forget(key, expected=None):
    live = TABS.get(key)
    if live is None or expected is not None and expected != live:
        return
    TABS.pop(key)
    tab = live[0]
    tab.exchange = None
    if tab.timer:
        tab.timer.cancel()
    try:
        await tab.context.close()
    except Error:
        pass


async def shutdown():
    global ENGINE, BROWSER
    for key in list(TABS):
        await forget(key)
    if BROWSER is not None:
        await BROWSER.close()
        BROWSER = None
    if ENGINE is not None:
        await ENGINE.stop()
        ENGINE = None


class Tab:
    def __init__(self, context, page, cdp):
        self.context, self.page, self.cdp = context, page, cdp
        self.exchange = None
        self.timer = None
        self.grade = False
        self.binding = None
        self.search_origin = None
        self.wrote = False
        self.allow_document = False
        self.active = False
        self.problem = ""
        self.loss = ""
        self.cache = {}
        self.count = 0
        self.revision = 0
        self.feed = False
        self.wait = asyncio.Event()

    @classmethod
    async def create(cls):
        browser = await engine()
        ctx = await browser.new_context(offline=True, accept_downloads=False, service_workers="block",
                                        locale="zh-CN", viewport={"width": 1280, "height": 720})
        ctx.set_default_timeout(2800)
        try:
            page = await ctx.new_page()
            tab = cls(ctx, page, await ctx.new_cdp_session(page))
            await ctx.route("**/*", tab.route)
            await ctx.route_web_socket("**/*", tab.deny_socket)
            page.on("popup", tab.popup)
            page.on("download", lambda _: tab.block())
            page.on("dialog", lambda d: asyncio.create_task(d.dismiss()))
            return tab
        except BaseException:
            await ctx.close()
            raise

    async def freeze(self, idle):
        self.active = not idle
        if idle:
            self.exchange = None
            self.cache.clear()
        await self.cdp.send("Page.setWebLifecycleState", {"state": "frozen" if idle else "active"})

    def block(self):
        self.problem = "unsafe"

    async def popup(self, other):
        self.block()
        await other.close()

    async def deny_socket(self, ws):
        await ws.close()

    async def route(self, route):
        # Responses are fully supplied here. No continue_(), route.fetch() or
        # fallback to the browser network stack, even when a worker disappears.
        try:
            await self._route(route)
        except (ValueError, OSError, EOFError, Error, TimeoutError, Stop):
            self.loss = "network"
            try:
                await route.abort()
            except Error:
                pass

    async def _route(self, route):
        req = route.request
        target = req.resource_type
        method = req.method
        url, _ = urldefrag(req.url)
        broker = self.exchange
        if (not broker or not self.active or len(url) > 2048 or req.frame != self.page.main_frame
                or not url.startswith("https://") or "prefetch" in req.headers.get("purpose", "")
                or "next-router-prefetch" in req.headers or "_rsc=" in url):
            return await route.abort()
        message = {"url": url}
        if method == "POST" and target in ("fetch", "xhr", "document") and self.grade:
            # The gesture grants at most one attempt, never blanket permission.
            self.grade = False
            content_type = req.headers.get("content-type", "").split(";")[0].lower()
            if not req.post_data or len(req.post_data.encode()) > 16 * 1024:
                self.block()
                return await route.abort()
            message.update(kind="grade", mime=content_type, body=req.post_data)
        elif method == "GET" and target in ("document", "script", "stylesheet", "image", "xhr", "fetch"):
            if target == "document" and not self.allow_document:
                self.block()
                return await route.abort()
            message["kind"] = "data" if target in ("fetch", "xhr") else target
        else:
            if method not in ("GET", "HEAD", "OPTIONS") and target in ("document", "fetch", "xhr"):
                self.problem = "readonly"
            return await route.abort()
        kind = message["kind"]
        cache = kind in ("script", "stylesheet", "image")
        key = (url, kind)
        if cache and key in self.cache:
            mime, raw = self.cache[key]
        else:
            self.count += 1
            if self.count > 96:
                self.loss = "size"
                return await route.abort()
            mime, raw = await broker({"resource": message})
            if self.exchange != broker or not self.active:
                return await route.abort()
            if not raw:
                reason = mime if mime in ("timeout", "size") else "network"
                if kind in ("grade", "document"):
                    self.problem = reason
                elif kind in ("script", "data"):
                    self.loss = reason
                return await route.abort()
            if mime == "redirect":
                return await route.fulfill(status=302, headers={**POLICY, "Location": raw.decode()})
            if cache:
                self.cache[key] = mime, raw
        if kind == "document":
            self.revision += 1
            self.feed = mime == "feed"
        if mime == "feed":
            mime = "text/html"
        if not mime.startswith("image/"):
            mime += "; charset=utf-8"
        await route.fulfill(status=200, content_type=mime, body=raw, headers=POLICY)
        if kind == "grade":
            self.wrote = True
            self.wait.set()

    def check(self):
        if self.problem:
            raise Stop(self.problem)
        if self.page.is_closed() or self.page.url != "about:blank" and not self.page.url.startswith("https://"):
            raise Stop("unsafe")

    async def check_screen(self):
        # Whole-document innerText joins unrelated counters outside the viewport.
        # Scan the rendered lines that can actually be included in the PNG.
        if await self.page.evaluate(r"""() => {
          const seen = new Map(), nodes = document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);
          let n, count=0;
          while ((n=nodes.nextNode())) {
            if (++count>24000) return true;
            const e=n.parentElement;
            if (!e || !n.nodeValue.trim() || e.closest("script,style,template,noscript") ||
                !e.checkVisibility({opacityProperty:true,visibilityProperty:true})) continue;
            const r=document.createRange(); r.selectNodeContents(n);
            const b=r.getBoundingClientRect();
            if (!b.width || b.top>=innerHeight || b.bottom<=0 || b.left>=innerWidth || b.right<=0) continue;
            const line = Math.round(b.top/4);
            seen.set(line,(seen.get(line)||'') + " " + n.nodeValue.trim());
          }
          return Array.from(seen.values()).some(s => /(?:\d[ -]*){7}|[\w.+-]+@[\w.-]+|私钥|聊天记录|群号|密码|手机号|验证码|授权码|口令|访问令牌|Bearer\s|passw(?:or)?d|[a-z0-9_-]{36,}|\[CQ:/i.test(s));
        }"""):
            raise Stop("unsafe")

    async def go(self, url):
        self.allow_document = True
        try:
            # DOMContentLoaded can precede async bundles by several seconds.
            # Wait for the initial load before inspecting disabled quiz controls.
            await self.page.goto(url, wait_until="load", timeout=26000)
            await self.settle()
        finally:
            self.allow_document = False
            self.check()

    async def settle(self):
        self.check()
        try:
            await self.page.wait_for_load_state("domcontentloaded", timeout=13000)
            await self.page.wait_for_load_state("networkidle", timeout=2300)
        except BrowserTimeout:
            pass
        await asyncio.sleep(.28)
        self.check()

    async def press(self, el):
        self.allow_document = True
        try:
            await el.click(timeout=5000)
            await self.settle()
        finally:
            self.allow_document = False
            self.check()

    async def submit(self, el):
        self.check()
        self.wait.clear()
        self.wrote = False
        self.grade = True
        self.allow_document = True
        try:
            await el.click(timeout=17000)
            for _ in range(150):
                self.check()
                if self.wait.is_set():
                    await self.settle()
                    return
                await asyncio.sleep(.1)
            raise Stop("unconfirmed")
        finally:
            self.grade = False
            self.allow_document = False
            self.check()


async def read(tab, opts):
    tab.check()
    refs = await tab.page.evaluate_handle(READER, {"source":opts["source"], "rss":opts["rss"],
                                                    "search":bool(opts["query"])})
    record = await refs.evaluate("""r => r && {view:r.view,targets:r.targets,unsafe:r.unsafe,critical:r.critical}""")
    if not record or record["critical"] or record["unsafe"]:
        raise Stop("unsafe")
    view = record["view"]
    if tab.feed:
        view["text"] = "公开订阅源\n" + view["text"]
        # This DOM is generated by the inert feed renderer only. Do not read
        # arbitrary link labels as titles, or include entries past this page.
        heads = await tab.page.locator("main > article > h2").evaluate_all(
            "es=>es.filter(e=>e.getBoundingClientRect().bottom>0).slice(0,3).map(e=>e.innerText.trim())")
        if heads and all(h and len(h) <= 160 and h in view["text"].splitlines() for h in heads):
            view["headlines"] = heads
    # Budget by encoded byte length. Preserve the top controls while trimming.
    def length():
        return len(json.dumps(view, ensure_ascii=False, separators=(",", ":")).encode())
    while length() > LINE_LIMIT - 128:
        view["truncated"] = True
        if len(view["text"]) > 1600:
            view["text"] = view["text"][:-480]
            view.pop("headlines", None)
        elif view["controls"]:
            view["controls"].pop()
            record["targets"].pop()
        else:
            raise Stop("size")
    if not view["text"] and not view["controls"]:
        raise Stop(tab.loss or "unsupported")
    return refs, record


async def act(tab, refs, record, n, opts):
    handle = await prop(refs, "handles", n)
    element = (await prop(handle, "el")).as_element()
    kind = record["view"]["controls"][n]["kind"]
    dest = record["targets"][n]
    if kind in ("down", "up"):
        await tab.page.evaluate("d => scrollBy(0,d * innerHeight*.87)", 1 if kind == "down" else -1)
        await asyncio.sleep(.25)
        return
    if dest:
        # Follow the checked public destination, never an anchor's JS handler.
        if kind == "link":
            await tab.exchange({"follow": dest})
        await tab.go(dest)
        return
    if not element or not await element.is_visible() or not await element.is_enabled():
        raise Stop("changed")
    if kind == "search" and opts["query"]:
        # The caller supplied the phrase for this document's site only. Check
        # again immediately before filling, including a changed form action.
        if (not tab.search_origin or origin(tab.page.url) != tab.search_origin
                or not await element.evaluate("""e => !e.form || (e.form.method === 'get' &&
                    new URL(e.form.action || location.href).origin === location.origin)""")):
            raise Stop("unsafe")
        await element.fill(opts["query"])
        tab.allow_document = True
        try:
            await element.press("Enter", timeout=15000)
            await tab.settle()
        finally:
            tab.allow_document = False
            tab.check()
    elif kind == "filter" and await element.evaluate("e=>e.localName==='select'"):
        index = await (await prop(handle, "idx")).json_value()
        await element.select_option(index=index)
        await tab.settle()
    elif kind in ("next", "previous", "button", "filter"):
        await tab.press(element)
    else:
        raise Stop("unsafe")


def origin(url):
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.netloc.lower() != parts.hostname:
        raise Stop("unsafe")
    return parts.hostname


async def browse(tab, opts):
    tab.search_origin = origin(tab.page.url) if opts["query"] else None
    visited = set()
    for _ in range(7):
        refs, state = await read(tab, opts)
        if tab.search_origin and origin(tab.page.url) != tab.search_origin:
            raise Stop("unsafe")
        v = state["view"]
        # The model chooses an index from visible labels. All URLs remain in
        # the isolated renderer until a specific link has been selected.
        answer = await tab.exchange({"view": v})
        tab.check()
        if type(answer) is not int or not 0 <= answer <= len(v["controls"]):
            raise Stop("invalid")
        if answer == 0:
            await refs.dispose()
            if not opts["shot"]:
                return "read"
            before, check = await read(tab, opts)
            if check["unsafe"] or check["view"] != v:
                raise Stop("changed")
            await tab.check_screen()
            png = await public_viewport(tab.page)
            await tab.check_screen()
            after, check = await read(tab, opts)
            await before.dispose()
            await after.dispose()
            if check["unsafe"] or check["view"] != v or not 0 < len(png) <= SHOT_LIMIT:
                raise Stop("screenshot")
            return Result("网页截图", png)
        key = (tab.page.url, v["text"], answer)
        if key in visited:
            raise Stop("repeat")
        visited.add(key)
        idx = answer-1
        fresh, latest = await read(tab, opts)
        if (state != latest or not await refs.evaluate(
                "(r,[other,i])=>r.handles[i].el===other.handles[i].el && r.handles[i].idx===other.handles[i].idx",
                [fresh, idx])):
            raise Stop("changed")
        try:
            await act(tab, refs, state, idx, opts)
        finally:
            await refs.dispose()
            await fresh.dispose()
        tab.check()
    raise Stop("size")


async def visit(opts, exchange):
    key = opts["key"]
    op = opts["op"]
    # Both values are random, minted by the QQ process. Only a live event
    # with the original bot, room, sender and persona can recover the pair.
    binding = opts["binding"]
    if (not re.fullmatch("[a-f0-9]{32}", binding) or key == binding or
            (key in TABS and TABS[key][0].binding != binding)):
        raise Stop("expired")
    if op == "close":
        await forget(key)
        return "closed"
    if op == "resume":
        slot = TABS.pop(key, None)
        if not slot:
            raise Stop("expired")
        tab, expiry = slot
        tab.timer.cancel()
        if expiry <= time.monotonic() or tab.page.is_closed():
            await tab.context.close()
            raise Stop("expired")
    else:
        await forget(key)
        while len(TABS) >= MAX_TABS:
            await forget(next(iter(TABS)))
        tab = await Tab.create()
        tab.binding = binding
    keep = False
    try:
        tab.exchange = exchange
        tab.count = 0
        tab.problem = tab.loss = ""
        await tab.freeze(False)
        if op != "resume":
            await tab.go(opts["url"])
        if op == "quiz":
            from exam import exam
            return await exam(tab, opts)
        result = await browse(tab, opts)
        await tab.freeze(True)
        seconds = opts["idle"] * 60
        entry = tab, time.monotonic()+seconds
        TABS[key] = entry
        tab.timer = asyncio.get_running_loop().call_later(
            seconds, lambda: asyncio.create_task(forget(key, entry)))
        keep = True
        return result
    except Error:
        tab.check()
        raise Stop("timeout" if tab.loss == "timeout" else "unavailable")
    finally:
        if not keep:
            tab.exchange = None
            await tab.context.close()
