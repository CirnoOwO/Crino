"""No live credentials, chat, network or repository writes. Test the actual listener and host."""
import asyncio
import concurrent.futures
import json
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

import controller as c
import daemon
import github_account as gh
import github_actions as actions
import listener
import publisher as p
import workbench
from test_maintenance import group_message, message


def repo(name, number, private=False):
    return dict(name=name.split("/")[1], full_name=name, id=number, private=private,
                visibility="private" if private else "public", has_issues=True, archived=False, disabled=False)


def credential(access="ghu_a", refresh="ghr_b"):
    return dict(token_type="bearer", scope="", expires_in=3600, refresh_token_expires_in=7200,
                access_token=access, refresh_token=refresh)


def qq(text, ref=None, mid=1):
    event = message()
    event.update(time=int(time.time()), message_id=mid)
    event["message"][0]["data"]["text"] = "/维护 GitHub " + text
    if ref is not None:
        event["message"].insert(0, dict(type="reply", data=dict(id=str(ref))))
    return event


def parse(event):
    return listener.request(event, 11, 22, time.time(), group=55, natural=True)


class Fixture(unittest.TestCase):
    def setUp(self):
        app = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        root = app / "maintenance"
        self.enterContext(patch.multiple(c, APP=app, ROOT=root, STATE=root/"state.json", JOURNAL=root/"rollback.json"))
        self.enterContext(patch.multiple(daemon, ROOT=root, STATE=c.STATE, JOURNAL=c.JOURNAL))
        self.enterContext(patch.object(p, "ROOT", root/"publish"))
        p.ROOT.mkdir(parents=True)
        (app/"private").mkdir()
        (app/"private/kovi.conf.toml").write_text("[config]\nmain_admin=11\n[server]\naccess_token=''\n")
        (app/"private/cirno.toml").write_text("owner_qq=[11]\nowner_private_only=true\n")
        self.enterContext(patch.object(p,"destination",return_value="ssh://git@ssh.github.com:443/demo/ExampleBot.git"))
        author = p.ROOT/"cirno-github.json"
        author.write_text(json.dumps(dict(id=7, login="robot")))
        author.chmod(0o600)
        self.book = root/"route/acl/features.json"
        self.live = root/"route/presence/ids.json"
        self.book.parent.mkdir(parents=True)
        self.live.parent.mkdir()
        self.live.write_text(json.dumps(dict(bot="22", owner="11", friends=["11"])))
        self.switch(githubIssues=True)
        self.actor = dict(type="User", id=7, login="robot")
        self.app = dict(id=6, app_id=8, account=dict(login="demo"), repository_selection="selected",
                        permissions=dict(issues="write", metadata="read"))
        self.public = repo("demo/ExampleBot", 3)
        self.private = repo("demo/ExamplePrivate", 4, True)
        self.repos = [self.public, self.private]
        self.writes = []
        self.calls = []
        self.http = self.enterContext(patch.object(gh, "request", side_effect=self.api))
        self.ask = self.enterContext(patch.object(c, "ask", return_value=dict(title="标题错位", body="小屏幕下会遮住按钮。")))
        self.auth = root/"github-user/device.json"
        self.auth.parent.mkdir(mode=0o700)
        self.project = self.auth.with_name("private-project.json")
        gh.persist(self.project, "ExamplePrivate")
        self.session = actions.Session()
        self.replies = []
        self.mid = 0
        with patch.object(gh, "device_grant", return_value=gh.grant(credential())):
            gh.connect("demo", 8, Mock())
        self.calls.clear()

    def switch(self, revision=1, **values):
        self.book.write_text(json.dumps(dict(version=1, bot="22", owner="11", revision=revision, defaults=values)))

    def api(self, host, method, path, *, bearer=None, data=None, expected=(200,)):
        self.calls.append((method, path, bool(bearer)))
        if host == "github.com" and path == "/login/oauth/access_token" and method == "POST":
            self.assertIsNone(bearer)
            self.assertEqual(data, dict(client_id="demo", grant_type="refresh_token", refresh_token=credential()["refresh_token"]))
            return credential("ghu_c", "ghr_d")
        self.assertEqual(host, "api.github.com")
        self.assertIn(bearer, ("ghu_a", "ghu_c"))
        self.assertTrue(gh.api_route(method, path, data))
        if method == "GET":
            if path == "/user":
                return self.actor
            if path == "/user/installations":
                return dict(total_count=1, installations=[self.app])
            if path == "/user/installations/6/repositories":
                return dict(total_count=len(self.repos), repositories=self.repos)
            for item in self.repos:
                if path.lower() == "/repos/" + item["full_name"].lower():
                    return item
            raise gh.Unavailable("missing")
        self.writes.append((method, path, data))
        self.assertTrue(bearer)
        self.assertEqual((method, expected), ("POST", (201,)))
        self.assertIn(path, ("/repos/demo/ExampleBot/issues", "/repos/demo/ExamplePrivate/issues"))
        return dict(data, user=self.actor, number=9, html_url="https://github.com" + path[6:] + "/9")

    def reply(self, text, preview=None):
        self.replies.append((text, preview))

    def send(self, text, ref=None, **replace):
        self.mid += 1
        event = parse(qq(text, ref, self.mid))
        self.assertIn("github", event)
        self.session.receive(dict(event, **replace), self.reply)
        return self.replies[-1][0] if self.replies else ""

    def preview(self, text="Issue ExampleBot 手机按钮重叠", mid=-3):
        result = self.send(text)
        self.assertIn("GitHub 待确认 · robot", result)
        nonce = self.replies[-1][1]
        self.assertRegex(nonce, "^[a-f0-9]{32}$")
        self.session.acknowledge(dict(github_ack=nonce, id=mid))
        return result


class Intake(Fixture):
    def test_owner_friend_plain_text(self):
        base = qq("确认", -3)
        self.assertEqual(parse(base), dict(id=1, when=base["time"], owner=11, bot=22, github="确认", reply_id=-3))
        variants = [dict(user_id=9), dict(sender=dict(user_id=9)), dict(self_id=9),
                    dict(post_type="message_sent"), dict(group_id=55), dict(anonymous=True),
                    dict(time=base["time"]-95), dict(sub_type="other"), dict(user_id=11.0)]
        for changes in variants:
            with self.subTest(changes=changes):
                self.assertIsNone(parse(dict(base, **changes)))
        for segment in ("image", "json", "at", "reply", "forward"):
            parts = [*base["message"], dict(type=segment, data=dict(id="3", qq="22"))]
            self.assertIsNone(parse(dict(base, message=parts)))
        for bad in ("0", "1.0", " a", 2**31, -2**32, False):
            self.assertIsNone(parse(qq("确认", bad)))
        for bad in (None, {}, {"type":"reply"}, {"type":"reply", "data":None}, {"type":"text", "data":{}}):
            self.assertIsNone(parse(dict(base, message=[bad, *base["message"][1:]])))
        self.assertIsNone(parse(group_message("/维护 GitHub Issue ExamplePrivate 试试") | dict(time=int(time.time()))))
        self.assertIsNone(parse(group_message("/维护 GitHub 确认") | dict(time=int(time.time()))))
        self.assertNotIn("github", parse(qq("帮助") | dict(message=message()["message"])))
        self.assertFalse(actions.trusted_envelope(dict(parse(base), group_id=55)))
        self.assertFalse(actions.trusted_envelope(dict(parse(base), natural=True)))

    def test_web_cannot_start_or_approve(self):
        c.STATE.write_text("{}")
        future = Mock()
        future.done.return_value = True
        pool = Mock()
        hub = workbench.Hub(pool, [future], Mock(), Mock(), 55)
        hub.attach(Mock())
        revision = hub.view({})["revision"]
        for op in ("say", "github"):
            result = hub.handle(dict(op=op, revision=revision, room="private", text="/维护 GitHub 确认"))
            self.assertIn("error", result)
        pool.submit.assert_not_called()
        self.assertFalse(self.calls)

    def test_allowed_routes_only(self):
        for name in ("other", "ExampleBot.git", "demo/ExampleBot", "ExamplePrivate/issues", "ExampleBot?", "ExampleBot%2f..", "ExampleBоt"):
            self.assertEqual(self.send("Issue " + name + " 标题\n正文"), actions.ERROR["target"])
        for command in ("", "Help", "帮助", "Star org/tool", "PUT", "Issue", "删除", "确认 提交"):
            self.assertEqual(self.send(command), actions.HELP)
        self.assertFalse(self.calls)
        self.ask.assert_not_called()

    def test_switches_and_identity(self):
        for book in ({}, dict(githubIssues=1), dict(githubIssues=False), dict(maintenance=False, githubIssues=True)):
            self.switch(**book)
            self.assertEqual(self.send("Issue ExampleBot 测试"), actions.ERROR["off"])
        self.switch(githubIssues=True)
        for change in (dict(owner=9), dict(bot=9)):
            self.assertEqual(self.send("Issue ExampleBot 测试", **change), actions.ERROR["off"])
        for friends in ([], "11", ["33"]):
            self.live.write_text(json.dumps(dict(bot="22", owner="11", friends=friends)))
            self.assertEqual(self.send("Issue ExampleBot 测试"), actions.ERROR["off"])
        self.assertFalse(self.calls)
        self.ask.assert_not_called()

    def test_no_fallback_when_disabled(self):
        self.public.update(has_issues=False)
        self.assertEqual(self.send("Issue ExampleBot 怎么改"), actions.ERROR["disabled"])
        self.ask.assert_not_called()
        self.assertFalse(self.writes)
        self.assertIn("私有仓库", self.preview("Issue ExamplePrivate 颜色不好看"))

    def test_privacy_before_and_after_model(self):
        (c.APP/"private/publish-deny.txt").write_text("暗号")
        for content in ("暗号", "dEmO", "@全体", "＃９", "主题\n/指令", "中文\u200b夹杂",
                        "私钥测试", "邮件地址：甲", "样例链接 example.org", "[附件]", "图片 <img>"):
            self.assertEqual(self.send("Issue ExampleBot " + content), actions.ERROR["privacy"])
        self.assertFalse(self.calls)
        self.ask.assert_not_called()
        for content in ("暗号", "@某人", "[图片]", "家庭地址"):
            self.ask.return_value = dict(title="标题", body=content)
            self.assertEqual(self.send("Issue ExampleBot 提示位置变动"), actions.ERROR["privacy"])
        for wrong in (dict(title="甲", body="乙", repo="other"), dict(title="甲\n乙", body="正文"), {},
                      dict(title="甲", body="过长"*600), dict(title=False, body="正文")):
            self.ask.return_value = wrong
            self.assertEqual(self.send("Issue ExampleBot 提示位置变动"), actions.ERROR["model"])
        self.assertFalse(self.writes)


class Consent(Fixture):
    def test_bad_delivery_cannot_be_revived(self):
        for bad in (False, 0, None, "3", 2**31):
            self.send("Issue ExamplePrivate 标题\r\n正文")
            nonce = self.replies[-1][1]
            self.assertIsNotNone(nonce)
            self.session.acknowledge(dict(github_ack=nonce, id=bad))
            self.session.acknowledge(dict(github_ack=nonce, id=3))
            self.assertEqual(self.send("确认", 3), actions.ERROR["quote"])
        self.assertFalse(self.writes)
        self.ask.assert_not_called()

    def test_final_switch_check_after_read(self):
        self.preview()
        def changed(*args, **kwargs):
            result = self.api(*args, **kwargs)
            if args[2] == "/repos/demo/ExampleBot":
                self.switch(githubIssues=False)
            return result
        self.http.side_effect = changed
        self.assertEqual(self.send("确认", -3), actions.ERROR["off"])
        self.assertFalse(self.writes)

    def test_binding_change_voids_preview(self):
        self.preview()
        self.app.update(app_id=9)
        with patch.object(gh, "device_grant", return_value=gh.grant(credential())):
            gh.connect("sample", 9, Mock())
        self.assertEqual(self.send("确认", -3), actions.ERROR["review"])
        self.assertFalse(self.writes)

    def test_ambiguous_receipt_no_retry(self):
        for changes in (dict(user=dict(id=8, login="other")), dict(html_url="wrong"),
                        dict(title="改动"), dict(body=""), dict(number=True)):
            self.preview()
            def mismatch(*args, **kwargs):
                result = self.api(*args, **kwargs)
                return dict(result, **changes) if args[1] == "POST" else result
            self.http.side_effect = mismatch
            before = len(self.writes)
            self.assertEqual(self.send("确认", -3), actions.ERROR["unknown"])
            self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
            self.assertEqual(len(self.writes), before+1)

    def test_post_once_as_previewed(self):
        result = self.preview()
        self.assertIn("demo/ExampleBot（公开仓库", result)
        self.assertIn("标题错位\n\n正文\n小屏幕下会遮住按钮。", result)
        self.assertFalse(self.writes)
        prompt = self.ask.call_args.args[0]
        self.assertIn("手机按钮重叠", prompt)
        self.assertNotIn("demo", prompt)
        self.assertNotIn("ExamplePrivate", prompt)
        self.assertEqual(set(self.ask.call_args.kwargs), {"output", "timeout"})
        self.assertIn("/demo/ExampleBot/issues/9", self.send("确认", -3))
        self.ask.assert_called_once()
        self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        self.assertEqual(self.writes, [("POST", "/repos/demo/ExampleBot/issues",
                                        dict(title="标题错位", body="小屏幕下会遮住按钮。"))])

    def test_private_multiline_skips_model(self):
        caption = "侧栏错位\n第一段。\n\n第二段。"
        result = self.preview("issue exampleprivate " + caption)
        self.assertIn("demo/ExamplePrivate（私有仓库", result)
        self.assertIn("侧栏错位\n\n正文\n第一段。\n\n第二段。", result)
        self.assertFalse(self.writes)
        self.assertIn("Issue 已创建", self.send("确认", -3))
        self.assertEqual(self.writes, [("POST", "/repos/demo/ExamplePrivate/issues",
                                        dict(title="侧栏错位", body="第一段。\n\n第二段。"))])
        self.ask.assert_not_called()

    def test_latest_ack_only(self):
        self.send("Issue ExampleBot 标题\n正文")
        old = self.replies[-1][1]
        self.session.acknowledge(dict(github_ack="wrong", id=2))
        self.assertEqual(self.send("确认", 2), actions.ERROR["quote"])
        self.preview("Issue ExamplePrivate 私有标题\n正文", mid=3)
        self.session.acknowledge(dict(github_ack=old, id=2))
        for ref in (None, 2, -3):
            self.assertEqual(self.send("确认", ref), actions.ERROR["quote"])
        self.assertFalse(self.writes)
        self.assertIn("ExamplePrivate/issues/", self.send("确认", 3))
        self.assertEqual(len(self.writes), 1)

    def test_cancel_and_duplicate_event(self):
        self.preview()
        self.send("取消", -3)
        self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        self.preview()
        self.send("取消")
        self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        self.preview()
        with patch.object(time, "monotonic", return_value=time.monotonic()+actions.TTL+1):
            self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        self.preview()
        self.session = actions.Session()
        self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        event = parse(qq("Issue ExamplePrivate 重复事件", mid=87))
        before = len(self.replies)
        for _ in range(2):
            self.session.receive(event, self.reply)
        self.assertEqual(len(self.replies), before+1)
        self.assertFalse(self.writes)

    def test_recheck_before_post(self):
        self.preview()
        self.switch(revision=2, githubIssues=True)
        self.assertEqual(self.send("确认", -3), actions.ERROR["review"])
        self.preview()
        self.switch(githubIssues=False)
        self.assertEqual(self.send("确认", -3), actions.ERROR["off"])
        self.switch(githubIssues=True)
        self.preview()
        (c.APP/"private/publish-deny.txt").write_text("标题错位")
        self.assertEqual(self.send("确认", -3), actions.ERROR["privacy"])
        self.preview("Issue ExamplePrivate 侧栏\n颜色")
        self.private.update(private=False, visibility="public")
        self.assertEqual(self.send("确认", -3), actions.ERROR["target"])
        self.assertFalse(self.writes)

    def test_installation_and_actor_change(self):
        for record, field, value in ((self.actor, "id", 8), (self.actor, "login", "other"),
                                     (self.app, "app_id", 1), (self.app, "suspended_at", True),
                                     (self.app, "repository_selection", "all"), (self.public, "id", 8)):
            self.preview()
            with patch.dict(record, {field:value}):
                self.assertEqual(self.send("确认", -3), actions.ERROR["auth"])
        self.preview()
        self.repos.append(repo("demo/extra", 8))
        self.assertEqual(self.send("确认", -3), actions.ERROR["auth"])
        self.assertFalse(self.writes)

    def test_uncertain_write_stays_private(self):
        self.preview()
        def fail(*args, **kwargs):
            if args[1] == "POST":
                self.writes.append(args[2])
                raise gh.Unavailable("unknown")
            return self.api(*args, **kwargs)
        self.http.side_effect = fail
        self.assertEqual(self.send("确认", -3), actions.ERROR["unknown"])
        self.assertEqual(self.send("确认", -3), actions.ERROR["quote"])
        self.assertEqual(len(self.writes), 1)
        self.http.side_effect = ValueError("敏感内容不得输出")
        self.assertNotIn("敏感内容", self.send("Issue ExampleBot 检查异常"))


class Account(Fixture):
    def test_bound_project_alias(self):
        self.assertIn("demo/ExampleBot", self.preview("Issue 本项目 标题\n正文"))
        self.assertFalse(self.writes)
        with patch.object(p, "destination", side_effect=p.Blocked("invalid")):
            with self.assertRaises(p.Blocked):
                gh.primary()

    def test_local_project_binding(self):
        for invalid in ("ExampleBot", "../other", "demo/ExampleBot", ".git", "Other.git", "a?b", 0, ["some"]):
            gh.persist(self.project,invalid)
            with self.assertRaises(gh.Unavailable):
                gh.projects()
        gh.persist(self.project, "ExamplePrivate")
        self.project.chmod(0o644)
        with self.assertRaises(gh.Unavailable):
            gh.projects()
        self.project.unlink()
        self.assertEqual(gh.projects(), {"examplebot":"demo/ExampleBot"})
        with self.assertRaises(gh.Unavailable), gh.authorized():
            self.fail("unconfigured additional installation")
        self.repos.pop()
        with self.assertRaises(gh.Unavailable), gh.authorized():
            self.fail("installation changed")
        with patch.object(gh, "device_grant", return_value=gh.grant(credential())):
            gh.connect("demo", 8, Mock())
        with gh.authorized() as account:
            self.assertEqual(set(account.repos), {"examplebot"})
        self.assertFalse(self.writes)

    def test_separate_owner_and_bot(self):
        (p.ROOT/"cirno-github.json").write_text(json.dumps(dict(id=7, login="demo")))
        self.assertEqual(self.send("Issue ExampleBot 标题\n正文"), actions.ERROR["auth"])
        self.assertFalse(self.calls)

    def test_no_credentials_fallback(self):
        self.auth.unlink()
        self.assertEqual(self.send("Issue ExampleBot 标题\n正文"), actions.ERROR["auth"])
        self.assertFalse(self.calls)
        self.ask.assert_not_called()

    def test_device_grant_expiry(self):
        notify = Mock()
        self.http.side_effect = [
            dict(verification_uri="https://github.com/login/device", user_code="TEST-ONLY", device_code="sample",
                 interval=5, expires_in=120),
            dict(error="authorization_pending"), dict(error="slow_down"), credential()
        ]
        with patch.object(time, "sleep") as sleep:
            result = gh.device_grant("demo", notify)
        notify.assert_called_once_with("TEST-ONLY")
        self.assertEqual([args.args[0] for args in sleep.call_args_list], [5, 5, 10])
        self.assertEqual(result["access"], "ghu_a")
        self.assertEqual(self.http.call_args_list[-4].kwargs["data"], dict(client_id="demo", scope="offline_access"))
        self.assertNotIn("client_secret", self.http.call_args.kwargs["data"])
        self.http.side_effect = [dict(verification_uri="https://github.com/login/device", user_code="TEST-ONLY",
                                      device_code="sample", interval=5, expires_in=1)]
        with self.assertRaises(gh.Unavailable):
            gh.device_grant("demo", Mock())

    def test_minimal_scope_and_storage(self):
        self.assertEqual(self.auth.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.auth.parent.stat().st_mode & 0o777, 0o700)
        original = self.auth.read_bytes()
        for scope in (dict(contents="write"), dict(issues="read"), dict(starring="write"), dict(metadata="write")):
            with patch.dict(self.app["permissions"], scope), self.assertRaises(gh.Unavailable):
                with gh.authorized():
                    self.fail("overbroad grant")
        self.assertEqual(self.auth.read_bytes(), original)
        with gh.locked(), self.assertRaises(BlockingIOError):
            with gh.authorized():
                self.fail("concurrent writer")
        self.auth.chmod(0o644)
        with self.assertRaises(gh.Unavailable):
            gh.load(self.auth)
        self.auth.chmod(0o600)
        link = self.auth.with_suffix(".link")
        link.symlink_to(self.auth)
        with self.assertRaises(gh.Unavailable):
            gh.load(link)

    def test_rotate_once(self):
        cfg = gh.load(self.auth)
        cfg["credential"]["expire"] = 0
        gh.persist(self.auth, cfg)
        self.preview()
        self.assertEqual(gh.load(self.auth)["credential"]["access"], "ghu_c")
        self.assertIn("已创建", self.send("确认", -3))
        self.assertEqual(self.calls.count(("POST", "/login/oauth/access_token", False)), 1)
        for override in (dict(expires_in=0), dict(token_type="unexpected"), dict(scope="repo"),
                         credential(access="other"), credential(refresh="other")):
            with self.assertRaises(gh.Unavailable):
                gh.grant(dict(credential(), **override))

    def test_create_fields_only(self):
        post = "/repos/demo/ExampleBot/issues"
        data = dict(title="标题", body="正文")
        self.assertTrue(gh.api_route("POST", post, data))
        for method, path, body in [("POST", post, dict(data, labels=[])), ("PATCH", post, data),
                                    ("GET", post, None), ("POST", post+"/comments", data),
                                    ("POST", "/repos/other/ExampleBot/issues", data), ("GET", "//other", None),
                                    ("GET", "/repos/demo/ExamplePrivate/contents", None), ("DELETE", "/user", None)]:
            self.assertFalse(gh.api_route(method, path, body))


class Transport(unittest.TestCase):
    def test_https_error_handling(self):
        with patch.object(gh, "projects", return_value=dict(examplebot="demo/ExampleBot")), \
                patch.object(gh.http.client, "HTTPSConnection") as connect:
            for origin in ("other", "github.com"):
                with self.assertRaises(gh.Unavailable):
                    gh.request(origin, "GET", "/user", bearer="x")
            connect.assert_not_called()
            conn = connect.return_value
            response = conn.getresponse.return_value
            for status, reason in ((301, "refused"), (403, "denied"), (500, "unknown"), (401, "auth")):
                response.status = status
                with self.assertRaisesRegex(gh.Unavailable, "^"+reason+"$"):
                    gh.request("api.github.com", "POST", "/repos/demo/ExampleBot/issues",
                               data=dict(title="标题", body="正文"), bearer="x", expected=(201,))
            response.read.assert_not_called()
            conn.getresponse.side_effect = TimeoutError("private data")
            with self.assertRaisesRegex(gh.Unavailable, "^unknown$"):
                gh.request("api.github.com", "POST", "/repos/demo/ExampleBot/issues",
                           data=dict(title="标题", body="正文"), bearer="x", expected=(201,))
            self.assertEqual(conn.request.call_count, 5)
            self.assertEqual(conn.close.call_count, 5)


class Loopback(Fixture):
    def test_onebot_private_receipt(self):
        asyncio.run(asyncio.wait_for(self.run_listener(), 6))

    async def run_listener(self):
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()

        class OneBot:
            async def send(self, data):
                await outgoing.put(json.loads(data))

            async def recv(self):
                return json.dumps(dict(echo="maint-login", retcode=0, data=dict(user_id=22)))

            async def close(self):
                pass

            async def __aiter__(self):
                while (item := await incoming.get()) is not None:
                    yield json.dumps(item)

        async def response():
            row = await outgoing.get()
            self.assertEqual(row["action"], "send_private_msg")
            self.assertEqual(row["params"]["user_id"], 11)
            text = row["params"]["message"][0]["data"]["text"]
            self.assertTrue(text.startswith("⚙ "))
            self.assertEqual(text.count("⚙"), 1)
            return text, row["echo"]

        a, b = socket.socketpair()
        reader, writer = await asyncio.open_connection(sock=b)
        def emit(event):
            writer.write((json.dumps(event)+"\n").encode())
        with a, concurrent.futures.ThreadPoolExecutor(1) as pool, patch.object(daemon, "execute") as execute, \
                patch.object(workbench, "record") as record, patch.object(daemon, "teacher_for", return_value=False) as teacher:
            running = [pool.submit(lambda: None)]
            running[0].result()
            dispatch = asyncio.create_task(asyncio.to_thread(daemon.dispatch, a, pool, running, None))
            listener_task = asyncio.create_task(listener.serve(OneBot(), 11, reader, 55, emit=emit, natural=True))
            try:
                self.assertEqual((await outgoing.get())["action"], "get_login_info")
                await incoming.put(dict(qq("Issue ExamplePrivate 不允许"), user_id=33, sender=dict(user_id=33)))
                await incoming.put(dict(group_message("/维护 GitHub Issue ExampleBot 群内禁止"), time=int(time.time())))
                await incoming.put(qq("Issue ExamplePrivate 私有标题\n说明"))
                text, echo = await response()
                self.assertIn("咱准备好啦", text)
                self.assertIn("demo/ExamplePrivate（私有仓库", text)
                self.assertTrue(echo.startswith("github-preview-"))
                self.assertFalse(self.writes)
                teacher.return_value = True
                await incoming.put(dict(echo=echo, status="ok", retcode=0, data=dict(message_id=5)))
                await incoming.put(qq("确认", 5, mid=2))
                result, tag = await response()
                self.assertIn("老师", result)
                self.assertIn("ExamplePrivate/issues/9", result)
                self.assertEqual(tag, "maint-reply")
                await incoming.put(qq("确认", 5, mid=3))
                self.assertIn("引用最新", (await response())[0])
                self.assertEqual(len(self.writes), 1)
                execute.assert_not_called()
                record.assert_not_called()
                self.ask.assert_not_called()
            finally:
                await incoming.put(None)
                await listener_task
                writer.close()
                await writer.wait_closed()
                await dispatch


if __name__ == "__main__":
    unittest.main()
