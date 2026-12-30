"""Synthetic visitor, RSS and quiz sites. Run in an isolated browser image."""
import json
import asyncio
import unittest
from secrets import token_hex
from urllib.parse import urlencode, urlsplit

import visitor
from test_worker import CLIENT, url, HOST
from worker import Result, Stop

Turn = CLIENT["WebTurn"]


def task(op="open", **opts):
    data = dict(op=op, key="a"*32, binding="f"*32, url=url() if op in ("open","quiz") else "",
                paper="auto", count=0, submit=op=="quiz", shot=False, source=False, rss=False, query="", idle=5)
    data.update(opts)
    return data


class VisitorLimits(unittest.TestCase):
    def test_no_private_targets_or_redirects(self):
        check = CLIENT["web_address"]
        self.assertEqual(check(url("/read?page=2"), HOST), url("/read?page=2"))
        for path in ("/login","/checkout","/account","/profile","/oauth/approve","/api/upload",
                     "/api/%64elete","/%252Fadmin","/feed?key=value","/post?" + urlencode({"token":token_hex(6)}),
                     "/private","/page?act=send","/api/quiz/submit","/path?sort=ok&sort=bad",
                     "/a?q=%20","/a?q=%40me","/dash?redirect=next","/vote","/link?file=x"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                check(url(path))
        with self.assertRaises(ValueError):
            check(url("/feed", "other.invalid"), HOST)
        with self.assertRaises(ValueError):
            check(url("/form"), HOST, "grade")
        for ip in ("::1","::","::ffff:7f00:1"):
            self.assertFalse(CLIENT["public_ip"](ip))

    def test_immutable_authority(self):
        for opts in [task(submit=True),task(count=1),task(paper="A"),task("resume",url=url()),
                     task("quiz",query="test"),task("quiz",count=True),task(key="test"),
                     task(idle=0),task(idle=16),task(key="b"*32,extra="invalid")]:
            with self.assertRaises(ValueError):
                Turn(opts)

    def test_background_reads_and_public_feed_parameters(self):
        check = CLIENT["web_address"]
        for path in ("/api/action", "/api/rpc", "/subscribe", "/api/quiz/answer",
                     "/api/track.json", "/items/update", "/posts/delete", "/topics/checkout"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                check(url(path), HOST, "data")
        for path in ("/api/articles?page=2", "/api/search?q=ice", "/assets/bundle.json"):
            self.assertEqual(check(url(path), HOST, "data"), url(path))
        self.assertEqual(check(url("/rss?format=json&limit=5")), url("/rss?format=json&limit=5"))

    def test_feeds_are_inert(self):
        reader = CLIENT["feed_page"]
        for source in (
                '<rss><channel><title>雪</title><item><title>融化</title><description><![CDATA[<b>太阳</b>'
                '<script>bad()</script><iframe src="x"></iframe>]]></description><link>/more</link></item></channel></rss>',
                '<feed xmlns="urn:atom"><title>雪</title><entry><title>融化</title><summary>太阳</summary>'
                '<link href="/more" rel="alternate"/></entry></feed>',
                json.dumps(dict(version="jsonfeed.org/version/1",title="雪",
                                items=[dict(title="融化",content_text="太阳",url="/more")]))):
            body = reader(source.encode(), url()).decode()
            self.assertTrue("太阳" in body and "融化" in body and url("/more") in body)
            for text in ["<script", "<iframe", "bad()"]:
                self.assertNotIn(text, body)
        for danger in [b"<!DOCTYPE rss><rss/>",b"<html/>",b"<feed><!ENTITY test/></feed>",b"{}"]:
            with self.assertRaises(ValueError):
                reader(danger, url())

    def test_only_approved_fields(self):
        for opts in [task(),task("quiz",submit=False),task("quiz",paper="A")]:
            turn = Turn(opts)
            fields = dict(name="Cirno",paper="A",answers=[["A"]])
            mime = CLIENT["WEB_JSON"]
            with self.assertRaises(ValueError):
                turn.stage(mime, json.dumps(fields))
            turn.applied = [([1],"index")]
            if not opts["submit"]:
                with self.assertRaises(ValueError):
                    turn.stage(mime, json.dumps(fields))
                continue
            self.assertEqual(turn.stage(mime, json.dumps(fields))[0], "finish")
            for update in [dict(email="x"),dict(paper="B"),dict(name="guest"),dict(answers=[["B"]]),
                           dict(answers=[[True]]),dict(action="publish"),dict(answers=[["x"]])]:
                with self.assertRaises(ValueError):
                    turn.stage(mime, json.dumps({**fields,**update}))
            with self.assertRaises(ValueError):
                turn.stage(mime, '{"answers":[["A"]],"name":"guest","name":"Cirno"}')
            form = CLIENT["WEB_FORM"]
            for raw in ["name=Cirno&q1=B","name=Cirno&other=A","name=Cirno&name=Cirno&q1=A"]:
                with self.assertRaises(ValueError):
                    turn.stage(form, raw)
            self.assertEqual(turn.stage(form,"nickname=Cirno&q1=A")[0],"finish")


class NamedFeeds(unittest.IsolatedAsyncioTestCase):
    async def test_named_route_is_not_a_general_url(self):
        valid = CLIENT["feed_target"]
        for path in ("/bilibili/user/dynamic/7", "/bilibili/user/video/8", "/bilibili/hot-search",
                     "/github/issue/demo/sample", "/v2ex/topics/hot", "/hackernews"):
            self.assertEqual(valid("rsshub", path), path)
        for path in ("//other.invalid", "/rsshub/transform/html/other.invalid", "/bilibili/ranking?a=b",
                     "/bilibili/../other", "/github/issue/../me", "/bilibili/user/video/%2f", "/bilibili/ranking#x"):
            with self.assertRaises(ValueError):
                valid("rsshub", path)
        for address in ("http://demo.invalid/r", "https://localhost/feed", "https://demo.invalid/feed?key=x",
                        "https://x@demo.invalid/feed", "https://host.local/feed", "https://rsshub:1200"):
            with self.assertRaises(ValueError):
                valid("rss", address)
        packet = dict(kind="rsshub", address="/bilibili/hot-search", read=False)
        self.assertEqual(await CLIENT["feed_packet"](json.dumps(packet)), {"ok": True})
        with self.assertRaises(ValueError):
            await CLIENT["feed_packet"](json.dumps(dict(packet, extra="no")))

    def test_only_first_three_safe_entries_and_no_links(self):
        import html
        feed = url("/feed")
        nasty = html.escape("<script>bad</script><b>snow</b> " + feed + " [CQ:at,qq=all]")
        xml = "<rss><channel><title>secret source</title>" + "".join(
            f"<item><title>{i}</title><link>{feed}</link><description>{nasty}</description></item>"
            for i in range(6)) + "</channel></rss>"
        out = CLIENT["feed_page"](xml.encode(), feed, digest=True)
        self.assertEqual(out, {"entries": [{"title":str(i), "summary":"snow"} for i in range(3)]})
        self.assertEqual(CLIENT["feed_page"](b"<feed/>", feed, digest=True), {"entries":[]})
        with self.assertRaises(ValueError):
            CLIENT["feed_page"](b"<html><p>Not a feed</p></html>", feed, digest=True)

    def test_sensitive_summary_never_leaves_reader(self):
        feed = "<feed><entry><title>初雪</title><summary>群号</summary></entry>" \
               "<entry><title>令牌 token</title></entry><entry><title>回信＠演示</title></entry></feed>"
        rows = CLIENT["feed_page"](feed.encode(), url(), digest=True)
        self.assertEqual(rows, {"entries":[{"title":"初雪","summary":""}]})

    def test_reader_pins_local_service_and_checks_redirect(self):
        from unittest.mock import patch
        raw=b"<rss><channel><item><title>ice</title></item></channel></rss>"
        with patch("http.client.HTTPConnection") as connect:
            reply=connect.return_value.getresponse.return_value.__enter__.return_value
            reply.status=200
            reply.getheader.return_value="identity"
            reply.read.return_value=raw
            out=CLIENT["subscription_digest"]("rsshub","/v2ex/topics/hot")
            self.assertEqual(out["entries"][0]["title"],"ice")
            connect.assert_called_once_with("rsshub",1200,timeout=10)
            self.assertEqual(connect.return_value.request.call_args.args, ("GET","/v2ex/topics/hot"))
            reply.status=302
            with self.assertRaises(ValueError):
                CLIENT["subscription_digest"]("rsshub","/v2ex/topics/hot")
        with patch.dict(CLIENT,public_get=lambda *a,**k:("redirect",url("/feed","elsewhere.invalid").encode())):
            with self.assertRaises(ValueError):
                CLIENT["subscription_digest"]("rss",url("/feed"))


class BrokerWire(unittest.IsolatedAsyncioTestCase):
    async def test_only_selected_url_reaches_broker_and_no_urls_reach_model(self):
        tab = Turn(task())
        async def choose(event):
            self.assertEqual(set(event), {"view"})
            self.assertNotIn("https:", json.dumps(event))
            return 1
        link = {"follow": url("/new")}
        with self.assertRaises(ValueError):
            await tab.decide(link, choose)
        view = {"controls":[{"label":"推荐文章","kind":"link"}]}
        with self.assertRaises(ValueError):
            await tab.decide({"view":view,"targets":[link["follow"]]},choose)
        await tab.decide({"view":view}, choose)
        await tab.decide(link, choose)
        self.assertEqual(tab.link,link["follow"])
        with self.assertRaises(ValueError):
            await tab.decide(link, choose)

    async def test_never_resend_uncertain_write(self):
        seen = []
        async def gate(stage):
            seen.append(stage)
        async def stalled(*_):
            raise TimeoutError
        t = Turn(task("quiz",paper="A"),stalled)
        t.applied = [([2],"index")]
        msg = dict(url=url("/quiz"),kind="grade",mime=CLIENT["WEB_JSON"],
                   body=json.dumps(dict(paper="A",name="Cirno",answers=[["B"]])))
        with self.assertRaises(TimeoutError):
            await t.resource(msg,gate)
        with self.assertRaises(ValueError):
            await t.resource(msg,gate)
        self.assertEqual(seen,["finish"])

    async def test_endless_sequence(self):
        requests = []
        initial, renewed, unrelated = (token_hex(6) for _ in range(3))
        async def respond(_url, _kind, _max, pair):
            body = json.loads(pair[1])
            n = len(requests)
            obj = dict(id="endless", token=initial, answered=n,question={})
            if n == 1:
                obj = dict(turn={**obj,"token":renewed})
            if n == 2:
                obj = dict(standing=None)
            requests.append(body["action"])
            return CLIENT["WEB_JSON"],json.dumps(obj).encode()
        async def gate(_):
            pass
        t = Turn(task("quiz",paper="endless",count=1),respond)
        async def post(action, **rest):
            body = json.dumps(dict(action=action,paper="endless",**rest))
            await t.resource(dict(url=url("/api/quiz"),kind="grade",mime=CLIENT["WEB_JSON"],body=body),gate)
        await post("start")
        with self.assertRaises(ValueError):
            await post("start")
        with self.assertRaises(ValueError):
            await post("finish",name="Cirno",token=initial)
        t.applied = [([2],"index")]
        with self.assertRaises(ValueError):
            await post("answer",token=unrelated,answer=["B"])
        await post("answer",token=initial,answer=["B"])
        with self.assertRaises(ValueError):
            await post("finish",name="Cirno",token=initial)
        await post("finish",name="Cirno",token=renewed)
        with self.assertRaises(ValueError):
            await post("finish",name="Cirno",token=renewed)
        self.assertTrue(t.graded)
        self.assertEqual(requests, ["start","answer","finish"])


class OfflineTab(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.requests = []
        self.choices = []
        self.pages = {}
        self.read = []
        self.grades = []
        self.picks = []
        CLIENT["WEB_TABS"].clear()

    async def asyncTearDown(self):
        await visitor.shutdown()

    async def serve(self, raw, kind, size, body):
        self.requests.append((raw, kind,body))
        u = urlsplit(raw)
        value = self.pages.get(u.path + ("?" + u.query if u.query else ""))
        if not value:
            raise ValueError
        if isinstance(value, tuple):
            return value
        return "text/html",value.encode()

    async def run_tab(self, opts):
        state = Turn(opts,self.serve)
        async def gate(stage):
            self.grades.append(stage)
        async def decide(e,reply=True):
            if "view" in e:
                v = e["view"]
                self.read.append(v)
                if self.choices:
                    name = self.choices.pop(0)
                    return next(i for i,c in enumerate(v["controls"],1)
                                if c["kind"] == name or c["label"] == name)
                return 0
            if "modes" in e:
                return "B" if opts["paper"]=="auto" else opts["paper"]
            if "questions" in e:
                return self.picks.pop(0)
        async def broker(e):
            if "resource" in e:
                try:
                    return await state.resource(e["resource"],gate)
                except ValueError:
                    return "blocked", b""
            return await state.decide(e,decide)
        result = await visitor.visit(opts,broker)
        state.keep()
        return result

    async def test_plain_text_stops_before_private_view(self):
        self.pages = {"/demo": "<main><p data-private>内部文字</p></main>"}
        with self.assertRaisesRegex(Stop, "unsafe"):
            await self.run_tab(task())
        self.assertFalse(self.read)

    async def test_prefilled_search_fields_are_never_in_screenshots(self):
        masks = []
        for word in ("winter", "spring"):
            self.pages = {"/demo":f'<main>公开页面<input type="search" name="q" value="{word}"></main>'}
            result = await self.run_tab(task(shot=True))
            masks.append(result.png)
            self.assertNotIn(word,json.dumps(self.read[-1]))
        self.assertEqual(*masks)
        self.pages = {"/demo":'<main>公开页面<input type="search" value="私钥"></main>'}
        with self.assertRaisesRegex(Stop, "unsafe"):
            await self.run_tab(task(shot=True))

    async def test_score_rejects_private_indicator(self):
        import exam
        self.pages = {"/demo":'<main><span class="quiz-stamp graded">3分</span></main>'}
        await self.run_tab(task())
        tab = visitor.TABS[task()["key"]][0]
        await tab.freeze(False)
        await tab.page.evaluate("document.querySelector('main').setAttribute('data-private','')")
        with self.assertRaisesRegex(Stop, "unsafe"):
            await exam.score_view(tab)

    async def test_recipient_cannot_change_with_search(self):
        host = url("/search", "elsewhere.invalid")
        self.pages = {"/demo": f'<main>找文章<form action="{host}"><input type=search name=q></form></main>'}
        await self.run_tab(task(query="snow"))
        self.assertNotIn("search", [c["kind"] for c in self.read[0]["controls"]])
        t = Turn(task("resume"), self.serve)
        t.link = host
        with self.assertRaises(ValueError):
            await t.resource(dict(kind="document",url=host),None)
        self.assertEqual([r[0] for r in self.requests], [url()])

    async def test_tab_binding_on_resume_close_and_replacement(self):
        self.pages = {"/demo":"<main>初雪</main>"}
        await self.run_tab(task())
        for op in ("open","resume","close"):
            other = task(op, binding="e"*32)
            with self.assertRaises(ValueError):
                Turn(other)
            with self.assertRaisesRegex(Stop, "expired"):
                await visitor.visit(other, None)
        await self.run_tab(task("resume"))
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.read[-1]["text"],"初雪")

    async def test_read_screenshot_search_filter_click_next_close(self):
        self.pages = {
            "/demo":'<main><h1>冰湖小报</h1><form action="/search"><input type=search name=q></form></main>',
            "/search?q=snow":"""<main>站内搜索结果<select aria-label="筛选" onchange="document.querySelector('p').innerText='已筛选'">
            <option>全部</option><option>冬季</option></select><p>未选择</p>
            <button type="button" onclick="this.innerText='点开了'">打开介绍</button>
            <a href="/p2" rel=next>下一页</a></main>""",
            "/p2":"<main><h1>第二页</h1><p>冰雕大赛</p></main>"}
        self.choices = ["search","filter","button","next"]
        result = await self.run_tab(task(query="snow",shot=True))
        self.assertIsInstance(result, Result)
        self.assertTrue(result.png.startswith(b"\x89PNG"))
        self.assertIn("已筛选",self.read[2]["text"])
        self.assertIn("点开了",self.read[3]["text"])
        self.assertIn("冰雕大赛",self.read[-1]["text"])
        self.assertEqual(await self.run_tab(task("resume")),"read")
        self.assertIn("第二页",self.read[-1]["text"])
        self.assertEqual(await self.run_tab(task("close")),"closed")
        with self.assertRaisesRegex(Stop,"expired"):
            await self.run_tab(task("resume"))
        self.assertEqual(len(self.requests),3)
        self.assertTrue(all(x[2] is None for x in self.requests))

    async def test_tabs_separate_and_expire(self):
        self.pages = {"/demo":"<main>旧的页面</main>","/other":"<main>不同的页面</main>"}
        await self.run_tab(task())
        await self.run_tab(task(key="b"*32,url=url("/other")))
        await self.run_tab(task("resume"))
        self.assertIn("旧的页面",self.read[-1]["text"])
        with self.assertRaisesRegex(Stop,"expired"):
            await self.run_tab(task("resume",key="c"*32))
        key="b"*32
        tab,_=visitor.TABS[key]
        visitor.TABS[key] = (tab, 0)
        with self.assertRaisesRegex(Stop,"expired"):
            await self.run_tab(task("resume",key=key))

    async def test_explicit_rss_open_article(self):
        data = '<rss><channel><title>冰湖</title><item><title>雪人</title><link>' + url("/story","stories.invalid") + '</link></item></channel></rss>'
        self.pages = {"/demo":'<main>新闻</main><link rel=alternate type="application/rss+xml" href="/feed">',
                      "/feed":("feed",CLIENT["feed_page"](data.encode(),url("/feed"))),"/story":"<main>故事</main>"}
        self.choices = ["link"]
        await self.run_tab(task(rss=True))
        self.assertIn("雪人", self.read[-1]["text"])
        self.assertEqual(self.read[-1]["headlines"], ["雪人"])
        self.choices = ["雪人"]
        await self.run_tab(task("resume"))
        self.assertEqual(self.read[-1]["text"],"故事")
        self.assertNotIn("headlines", self.read[-1])
        self.assertEqual(self.requests[-1][0],url("/story","stories.invalid"))

    async def test_public_markup_not_script_body(self):
        self.pages = {"/demo":'<main><h1>公开内容</h1><script>const privateField="hidden"</script><input type=hidden value=hidden>'
                      '<a href="/other">入口</a></main>'}
        await self.run_tab(task(source=True))
        text=self.read[-1]["text"]
        self.assertIn("公开页面结构",text)
        self.assertNotIn("hidden",text)
        self.assertNotIn("privateField",text)

    async def test_normal_pages_cannot_write(self):
        self.pages = {"/demo":"""<main>另一个页面<a href="/delete">移除此页</a>
        <form method=post action="/quiz"><button>看看</button></form><button onclick="fetch('/quiz',{method:'POST',body:'no'})">详细</button></main>"""}
        self.choices = ["详细"]
        with self.assertRaisesRegex(Stop,"readonly"):
            await self.run_tab(task())
        self.assertNotIn("看看",[c["label"] for c in self.read[0]["controls"]])
        self.assertFalse(any(body for _,_,body in self.requests))

    async def test_no_asset_fetch_after_answers(self):
        turn = Turn(task("quiz"), self.serve)
        self.pages = {"/demo": '<a href="/extra" rel="next">下一页</a>'}
        await turn.resource(dict(url=url(),kind="document"),None)
        self.requests.clear()
        turn.answering = True
        for kind, path in (("data","/search?q=ice"),("script","/theme.js"),("image","/ice.png"),
                           ("stylesheet","/ice.css"),("document","/extra")):
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                await turn.resource(dict(kind=kind,url=url(path)), None)
        self.assertFalse(self.requests)

    async def test_article_frame_and_offscreen_contacts(self):
        self.pages = {"/demo":'<main><p>正文</p><iframe src="/not-opened"></iframe></main>'
                      '<footer style="margin-top:900px">群号仅内部可见</footer>'}
        result = await self.run_tab(task(shot=True))
        self.assertIsInstance(result, Result)
        self.assertEqual([r[0] for r in self.requests], [url()])
        self.assertIn("正文",self.read[-1]["text"])
        self.choices = ["down"]
        with self.assertRaisesRegex(Stop,"unsafe"):
            await self.run_tab(task("resume",shot=True))

    async def test_no_hidden_markup_or_script_urls_in_outline(self):
        self.pages = {"/demo":'<main><section><h2>测试</h2><form><input type=search>'
                      '<input type=hidden value="omitvalue"></form></section></main>'
                      '<script src="/demo.js?lang=omitvalue"></script>'}
        await self.run_tab(task(source=True))
        data = self.read[-1]["text"]
        self.assertIn("section h2 form", data)
        self.assertIn("form get search", data)
        self.assertNotIn("omitvalue", data)
        self.assertNotIn("hidden", data)

    async def test_password_field_denied(self):
        self.pages = {"/demo":"<main>提供信息<input type=password></main>"}
        with self.assertRaisesRegex(Stop,"unsafe"):
            await self.run_tab(task(shot=True))
        self.assertFalse(self.read)

    async def test_no_cross_site_callback(self):
        self.pages = {"/demo":'<main>完成</main><script>fetch("'+url("/echo","else.invalid")+'")</script>'}
        await self.run_tab(task())
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.read[0]["text"],"完成")


    async def test_signed_quiz_and_optional_local_mode(self):
        self.pages = {"/demo":"""<main><h1>雪人趣味测验</h1>
        <form method="post" action="/quiz">
        <fieldset><legend>哪个季节适合堆雪人？</legend>
        <label><input type=radio name=q1 value=A>清秋</label>
        <label><input type=radio name=q1 value=B>寒冬</label></fieldset>
        <label>昵称<input type=text name=nickname></label><button type=submit>交卷</button></form></main>""",
        "/quiz":"<main><h1>测验结果</h1><p>雪人</p></main>"}
        self.picks = [[[2]],[[2]]]
        with self.assertRaisesRegex(Stop,"submit"):
            await self.run_tab(task("quiz",submit=False))
        self.assertEqual(len(self.requests),1)
        result = await self.run_tab(task("quiz"))
        self.assertEqual(result.title,"雪人")
        self.assertEqual(result.png,b"")
        self.assertEqual(self.requests[-1][2],(CLIENT["WEB_FORM"],"q1=B&nickname=Cirno"))
        self.assertEqual(self.grades,["finish"])

    async def test_no_endless_without_number(self):
        self.pages = {"/demo":"<main><button>无尽模式</button></main>"}
        with self.assertRaisesRegex(Stop,"count"):
            await self.run_tab(task("quiz",paper="endless"))
        self.assertEqual(len(self.requests),1)
        self.assertFalse(self.grades)

    async def test_no_unconfirmed_paper_fallback(self):
        self.pages = {"/demo":"<main><button>A 卷</button></main>"}
        with self.assertRaisesRegex(Stop,"paper"):
            await self.run_tab(task("quiz",paper="B"))
        self.assertFalse(self.grades)

    async def test_async_bootstrap_before_mode_detection(self):
        self.pages = {"/demo":'<main><button disabled>无尽模式</button><script async src="/quiz.js"></script></main>',
                      "/quiz.js":("application/javascript",b"document.querySelector('button').disabled=false")}
        serve = self.serve
        async def delayed(raw, kind, size, body):
            if kind == "script":
                await asyncio.sleep(3)
            return await serve(raw, kind, size, body)
        self.serve = delayed
        with self.assertRaisesRegex(Stop,"count"):
            await self.run_tab(task("quiz",paper="endless"))
        self.assertFalse(self.grades)


if __name__ == "__main__":
    unittest.main()
