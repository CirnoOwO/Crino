"""Synthetic sites only. No direct Internet access, even during setup."""

import asyncio
from pathlib import Path
import unittest
from urllib.parse import urlunsplit

from playwright.async_api import async_playwright
import worker

ROOT = Path(__file__).resolve().parent.parent
HOST = "quiz.invalid"


def url(path="/demo", host=HOST):
    return urlunsplit(("https", host, path, "", ""))


def broker():
    path = ROOT / "extensions/server.py"
    ns = {"__name__": "public_reader", "__file__": str(path)}
    exec(compile(path.read_text("utf-8").split("from bridge import")[0], str(path), "exec"), ns)
    return ns


CLIENT = broker()
PICK = """<fieldset><legend>第一题，选一个季节</legend>
<label><input type="radio" name="season">冬天</label>
<label><input type="radio" name="season">夏天</label></fieldset>"""
WRITE = """<label>第二题，取个名字<textarea></textarea></label>"""
END = """<button onclick="document.body.innerHTML='不应触发'">提交答卷</button>"""


def story():
    return {
        "/demo": """<script src="/quiz.js"></script>
<button id="go" onclick="begin()">开始测试</button><link href="/two" rel="next">""",
        "/quiz.js": """function begin(){
  setTimeout(()=>document.body.innerHTML='%s<button type="button" onclick="advance()">下一页</button>',350);
}
function advance(){if(document.querySelector("input").checked)location.assign("/two")}""" % PICK.replace("\n", ""),
        "/two": """<div id="paper">
<label>喜欢的天气<select><option value="">请选择</option><option>有雾</option><option>晴朗</option></select></label>
<fieldset><legend>多选，同伴</legend>
<label><input type="checkbox" name="a">小鸟</label>
<label><input type="checkbox" name="b">松鼠</label>
<label><input type="checkbox" name="c">兔子</label></fieldset>
<button onclick="third()">下一题</button></div><script>
function third(){
 if(document.querySelector('select').selectedIndex===2 &&
    Array.from(document.querySelectorAll('input'),e=>e.checked).join()==='true,false,true')
 document.getElementById('paper').innerHTML='%s<button onclick="end()">下一题</button>'
}
function end(){
 if (document.querySelector('textarea').value==='冰晶') document.body.innerHTML='<button>查看结果</button>'
}
</script>""" % WRITE,
    }


def load(pages, requests):
    def fetch(link, limit, quiz_type):
        assert link.startswith(url("/"))
        requests.append((link, quiz_type))
        body = pages.get(link[len(url("")):])
        if not body:
            raise ValueError
        assert len(body.encode()) <= limit
        return body.encode()

    return CLIENT["quiz_snapshot"](url(), fetch)


class PacketTests(unittest.IsolatedAsyncioTestCase):
    async def test_reader_rejects(self):
        # Executed before any imports of live settings, even on error.
        with self.assertRaises(ValueError):
            await CLIENT["quiz_packet"](url("/login"))

    async def test_reader_stops(self):
        from unittest.mock import AsyncMock, Mock, patch
        proc = Mock(returncode=None, wait=AsyncMock(), communicate=AsyncMock(side_effect=TimeoutError))
        with patch.object(asyncio, "create_subprocess_exec", return_value=proc) as spawned:
            with self.assertRaises(TimeoutError):
                await CLIENT["quiz_packet"](url())
        self.assertEqual({}, spawned.call_args.kwargs["env"])
        self.assertNotIn(url(), str(spawned.call_args))
        proc.kill.assert_called_once()
        proc.wait.assert_awaited_once()


class BrokerTests(unittest.TestCase):
    def test_public_targets(self):
        f = CLIENT["quiz_address"]
        for s in [url("/api/save"), url("/submit"), url("/%6cogin"), url("/demo?key=private"),
                  url("/a/../b"), url("/quiz#x"), url("/", "localhost"),
                  url("/", "a.internal"), url("/", "@quiz.invalid"),
                  url("/", "quiz.invalid:444"), url().replace("https:", "http:")]:
            with self.assertRaises(ValueError):
                f(s)
        self.assertEqual(f(url("/demo?page=2")), url("/demo?page=2"))
        with self.assertRaises(ValueError):
            f(url("/", "outsider.invalid"), HOST)
        import ipaddress
        for special in [ipaddress.ip_address(1), ipaddress.ip_address("::1"),
                        ipaddress.ip_network("fc00::/7").network_address]:
            self.assertFalse(CLIENT["public_ip"](str(special)))

    def test_static_assets_and_next(self):
        links = []
        load({"/demo": """<a href="/vote">下一页</a><a href="/other">查看</a>
<link href="/quiz.css" rel="stylesheet"><script src="//foreign.invalid/run.js"></script>
<a href="/more" download>下一题</a><a href="/next">下一题</a>
<a href="/demo">下一页</a><img src="/pixel"><form action="/write"></form>""",
              "/quiz.css": "body{color:navy}", "/next": PICK}, links)
        self.assertEqual(links, [(url(), "html"), (url("/quiz.css"), "css"), (url("/next"), "html")])

    def test_answer_types(self):
        one = {"kind": "one", "options": ["a", "b"]}
        for values in [[True], [3], [-1], ["x"], [], [1, 2], [[0]], [0]]:
            self.assertFalse(worker.valid(one, values))
        self.assertTrue(worker.valid(one, [2]))
        self.assertFalse(worker.valid({"kind": "text"}, ["<script>"]))


class BrowserTests(unittest.IsolatedAsyncioTestCase):
    async def play(self, pages, replies):
        requests, events = [], []
        snapshot = load(pages, requests)
        before = requests[:]
        answers = iter(replies)

        async def exchange(event):
            events.append(event)
            if "questions" in event:
                return next(answers)

        async with async_playwright() as pw:
            try:
                reason = await worker.render(pw, snapshot, exchange)
            except worker.Stop as exc:
                reason = str(exc)
        self.assertEqual(before, requests)
        return reason, [e["questions"] for e in events if "questions" in e], events.count({"applied": True})

    async def test_delayed_multi_page_quiz(self):
        status, qs, done = await self.play(story(), [[[1]], [[2], [1, 3]], [["冰晶"]]])
        self.assertEqual((status, done), ("done", 3))
        self.assertEqual([q["kind"] for page in qs for q in page], ["one", "select", "many", "text"])
        self.assertEqual(qs[0][0]["title"], "第一题，选一个季节")
        self.assertEqual(qs[-1][0]["title"], "第二题，取个名字")

    async def test_never_click_submit(self):
        self.assertEqual((await self.play({"/demo": PICK+END}, [[[2]]]))[::2], ("done", 1))

    async def test_auto_upload_is_blocked(self):
        body = PICK+"""<script>document.onchange=()=>fetch('/save',{method:'POST',body:'example'})</script>"""+END
        self.assertEqual((await self.play({"/demo": body}, [[[1]]]))[::2], ("network", 1))

    async def test_no_login_or_contact(self):
        body = PICK+'<label>联系方式<input type="email"></label>'+END
        self.assertEqual(await self.play({"/demo": body}, []), ("unsafe", [], 0))

    async def test_no_network_navigation(self):
        for nav in ['<a href="//other.invalid/test">下一页</a>', '<form><button>下一步</button></form>']:
            self.assertEqual((await self.play({"/demo": PICK+nav}, [[[1]]]))[::2], ("network", 1))

    async def test_malformed_answer_fails_closed(self):
        self.assertEqual((await self.play({"/demo": PICK+END}, [[[7]]]))[::2], ("invalid", 0))

    async def test_repeat_never_calls_model_twice(self):
        body = PICK+"<button onclick='void(0)'>下一题</button>"
        self.assertEqual((await self.play({"/demo": body}, [[[2]]]))[::2], ("repeat", 1))

    async def test_unrelated_controls(self):
        body = "<button onclick='document.body.innerHTML=\"<h2>测试完成</h2>\"'>立即购买</button>"
        self.assertEqual((await self.play({"/demo": body}, []))[::2], ("unsupported", 0))


if __name__ == "__main__":
    unittest.main()
