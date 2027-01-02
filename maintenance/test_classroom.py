"""Synthetic QQ, local preferences, and the same fake GitHub application as the private flow."""
import concurrent.futures
import json
import re
import time
from unittest.mock import Mock, patch

import classroom
import controller as c
import dialogue
import github_account as gh
import listener
import panel
import suggestions as s
from test_github_actions import Fixture
from test_maintenance import group_message


IDEA = "提建议 建议给绘图队列增加预计等待时间"
TOPIC = ("绘图队列", "显示预计等待时间")
SET = "你这个群也加个100字以上转发吧"
AGREE = dict(faithful=True, public=True, new=True)


def incoming(text=IDEA, actor=33, room=3, mid=7):
    return dict(group_message(text), user_id=actor, sender=dict(user_id=actor),
                group_id=room, time=int(time.time()), message_id=mid)


def ticket(text=IDEA, actor=33, room=3, mid=7):
    return listener.class_request(incoming(text, actor, room, mid), 11, 22, time.time(), 55)


def decision():
    return dict(explicit=True, topic=TOPIC[0], feature=TOPIC[1])


class School(Fixture):
    def setUp(self):
        self.remote = []
        super().setUp()
        self.features()
        self.live.write_text(json.dumps(dict(bot="22", owner="11", friends=["11"],
                                             groups=["3", "4", "55"], timestamp=int(time.time()))))
        self.settings = classroom.Settings()
        self.desk = classroom.Desk(55)
        self.ask.side_effect = [decision(), AGREE]
        self.state = dict(active="a"*12, seen=[], status="测试")
        c.save(c.STATE, self.state)
        (c.APP/"private/maintenance.toml").write_text("group_id=55\nnatural=true\n")

    def features(self, revision=1, overrides=None, **switches):
        data = dict(version=1, revision=revision, bot="22", owner="11",
                    defaults=dict({"githubIssues":True, "selfReview":True}, **switches),
                    groups=overrides or {}, friends={}, epochs=dict(groups={}, friends={}))
        c.save(self.book, data)

    def api(self, host, method, path, **kwargs):
        if method == "GET" and "/issues?" in path:
            self.assertEqual(host, "api.github.com")
            self.assertTrue(gh.api_route(method, path, None))
            self.assertTrue(path.startswith("/repos/demo/ExampleBot/issues?"))
            self.calls.append((method, path, True))
            return self.remote
        return super().api(host, method, path, **kwargs)

    def set_group(self, text, group=3):
        return self.settings.apply(ticket(text, 11, group))

    def groups(self):
        return c.read(self.book)["groups"]


class Settings(School):
    def checked_change(self, request):
        before = self.groups()
        notice = self.set_group(request)
        self.assertEqual(self.groups(), before)
        code = re.search(r"确认本群调整 [a-f0-9]{6}", notice)[0]
        return self.set_group(code)

    def test_madoka_and_one_override(self):
        self.features(overrides={"4":dict(chat=False), "3":dict(typed=False)})
        self.assertIn("100", self.checked_change(SET))
        self.assertEqual(self.groups(), {"3":dict(foldChars=100,typed=False),"4":dict(chat=False)})
        self.assertIn("没有重复", self.set_group(SET))
        self.assertEqual(c.read(self.book)["revision"], 2)
        self.checked_change("这个群超过一百字就合并转发")
        self.assertEqual(self.groups()["3"]["foldChars"],101)
        self.checked_change("本群长回复合并转发恢复继承")
        self.assertEqual(self.groups()["3"],dict(typed=False))
        self.assertEqual(self.writes, [])
        self.ask.assert_not_called()

    def test_talk_is_not_an_edit(self):
        for enabled in (True, False):
            self.features(groupSettings=enabled)
            for text in ("可以帮我改图吗", "转发给我看看", "为什么要关闭本群复读？",
                         "你觉得这个群最多能发多少字", "你怎么看转发的消息"):
                self.assertEqual(self.set_group(text), "")
            self.assertFalse(self.settings.pending)
            self.assertFalse(self.groups())
        self.assertIsNone(ticket("帮我修复这个群转发的问题",11,55))

    def test_all_eligible_controls_by_title(self):
        pages = panel.controls().PAGES
        seen = set()
        for page, fields in pages.items():
            for name, item in fields.items():
                boolean = type(item["default"]) is bool
                text = "本群" + ("开启"+item["title"] if boolean else
                              item["title"]+"改为"+str(item["default"])+item["unit"])
                with self.subTest(key=name):
                    result = classroom.parse(text, pages)
                    if page == "admin" or name == "switchRole" or item["scope"] not in ("groups","both"):
                        if result:
                            self.assertNotEqual(result[1], name)
                        continue
                    self.assertEqual(result, (page, name, True if boolean else item["default"]))
                    self.assertIsNotNone(ticket(text, 11))
                    seen.add(name)
        self.assertGreater(len(seen), 20)

    def test_query_budget_titles_still_require_the_right_unit_and_scope(self):
        pages = panel.controls().PAGES
        for name in ("agencyWebLimit","agencyFeedLimit","agencyForwardLimit"):
            field = pages["agency"][name]
            text = "本群" + field["title"] + "改为3"
            self.assertEqual(classroom.parse(text+field["unit"],pages), ("agency",name,3))
            self.assertIsNone(classroom.parse(text+"秒",pages))
            self.assertIsNone(classroom.parse("其他群"+text+field["unit"],pages))
        self.assertEqual(classroom.parse("本群开启主动查本群订阅",pages),("agency","agencySources",True))

    def test_reject_unsafe_group_edits(self):
        for text in ["关闭本群管理入口","关闭其他群聊天","关闭全局聊天","所有群开启画像",
                     "修改管理员白名单","加个管理员","关闭维护","关闭群友建议自动提 Issue",
                     "调整主动报错","不要关闭聊天","假设关闭聊天","请问怎么打开聊天",
                     "开启聊天并关闭绘图","不要改成本群复读","关闭群聊白名单","这是例句「关闭本群绘图」",
                     "本群触发概率改成一百二十","本群视频段数改为零","群号改成三"]:
            with self.subTest(text=text):
                value = ticket(text,11)
                if value:
                    self.settings.apply(value)
                self.assertEqual(self.groups(),{})
                self.assertFalse(self.settings.pending)
        self.assertIsNone(ticket(SET,33))
        self.assertEqual(self.settings.apply(dict(ticket(SET,11),actor=33)), "")
        self.assertFalse(self.groups())

    def test_bound_one_time_confirmation(self):
        notice = self.set_group("把这群的表情包概率调到百分之三十")
        code = re.search(r"确认本群调整 [a-f0-9]{6}",notice)[0]
        self.assertFalse(self.groups())
        self.assertIn("无效", self.set_group(code,4))
        self.assertIn("完整", self.set_group(code+"a"))
        self.assertFalse(self.groups())
        self.features(2)
        self.assertIn("无效", self.set_group(code))
        notice = self.set_group("本群表情包概率改为30%")
        code = re.search(r"确认本群调整 [a-f0-9]{6}",notice)[0]
        self.set_group(code)
        self.assertEqual(self.groups(), {"3":{"chance":30}})
        self.assertIn("无效", self.set_group(code))
        self.assertIn("取消", self.set_group("取消本群调整"))

    def test_switches_epochs_and_titles(self):
        self.features(overrides={"3":dict(groupSettings=False)})
        self.assertIn("已关闭", self.set_group(SET))
        self.features(2)
        prompt = self.set_group("关闭本群群聊上下文")
        self.set_group(re.search(r"确认本群调整 [a-f0-9]{6}",prompt)[0])
        self.assertEqual(self.groups()["3"]["history"],False)
        self.assertTrue(c.read(self.book)["epochs"]["groups"])
        pages = {"chat":{"extDemo":dict(default=1,title="星星亮度",unit="格",scope="both")}}
        self.assertEqual(classroom.parse("本群星星亮度改为八",pages),("chat","extDemo",8))

    def test_proof_gate_and_replay(self):
        event = ticket(SET,11)
        self.assertTrue(classroom.proof(event,55))
        for edit in [dict(owner=33),dict(actor=22),dict(group_id=False),dict(when=0),
                     dict(classroom="idea"),dict(text=""),dict(id=0),dict(unknown=0)]:
            self.desk.offer(dict(event, **edit))
        self.assertFalse(self.desk.events)
        self.desk.offer(event)
        text = json.loads(self.desk.answer(b"S 3 7 11 22".split()))["notice"]
        self.assertIn("100", text)
        self.desk.offer(event)
        self.assertIsNone(self.desk.take((3,7,11,22)))
        self.assertEqual(c.read(self.book)["revision"],1)
        code = re.search(r"确认本群调整 [a-f0-9]{6}", text)[0]
        self.desk.offer(ticket(code, 11, mid=8))
        self.assertIn("100", self.desk.take((3,8,11,22)))
        self.assertEqual(c.read(self.book)["revision"],2)
        self.desk.offer(ticket(IDEA))
        with patch("classroom.time.monotonic",return_value=time.monotonic()+20):
            self.desk.prune()
        self.assertTrue(all(row[2] is None for row in self.desk.events.values()))

    def test_repeat_requires_fresh_confirmation(self):
        code = re.search(r"确认本群调整 [a-f0-9]{6}", self.set_group("本群复读冷却改成 30 秒"))[0]
        with patch("classroom.time.monotonic",return_value=time.monotonic()+301):
            self.assertIn("过期", self.set_group(code))
        self.assertFalse(self.groups())
        self.checked_change("本群复读冷却改成 30 秒")
        self.assertEqual(self.groups(), {"3":{"repeatCooldown":30}})

    def test_slow_model_cannot_consume_expired_proof_or_repeat_reply(self):
        for prune in (False, True):
            mid = 13 if prune else 12
            key = (3, mid, 11, 22)
            self.desk.offer(ticket(SET, 11, mid=mid))
            with patch("classroom.time.monotonic", return_value=time.monotonic()+20):
                if prune:
                    self.desk.prune()
                self.assertEqual(self.desk.take(key), "")
                self.desk.prune()
                self.assertIsNone(self.desk.take(key))
            self.assertFalse(self.desk.settings.pending)
            self.assertFalse(self.groups())

    def test_plain_and_reply_permissions(self):
        self.assertIsNone(ticket(IDEA,33,55))
        self.assertIsNone(ticket("改一下回复",11,55))
        self.assertTrue(ticket(SET,11,55))
        for changed in (dict(anonymous={}),dict(sub_type="anonymous"),dict(sender=dict(user_id=11)),dict(time=0)):
            self.assertIsNone(listener.class_request(dict(incoming(),**changed),11,22,time.time(),55))
        event=incoming()
        event["message"].pop(0)
        self.assertIsNone(listener.class_request(event,11,22,time.time(),55))
        event["message"][0]["data"]["text"]="@cirno "+IDEA
        self.assertEqual(listener.class_request(event,11,22,time.time(),55)["actor"],33)
        event["message"][0]["data"]["text"]=IDEA
        event["message"].insert(0,dict(type="reply",data=dict(id="4")))
        req=listener.class_request(event,11,22,time.time(),55)
        raw=dict(message_type="group",group_id=3,time=event["time"],message_id=4,user_id=22)
        self.assertIsNone(listener.resolve_reply(req,dict(raw,user_id=33),22))
        self.assertIsNone(listener.resolve_reply(req,dict(raw,group_id=4),22))
        self.assertEqual(listener.resolve_reply(req,raw,22),ticket(IDEA)|{"when":event["time"]})


class Ideas(School):
    def test_model_or_quoted_intent_alone_cannot_submit(self):
        for text in ("建议给绘图队列增加预计等待时间", "提建议", "提建议一下",
                     "他说提建议 希望增加绘图排队预估", "提建议\n增加绘图队列等待时间"):
            self.assertIsNone(ticket(text))
            event = dict(ticket(), text=text)
            self.assertFalse(classroom.proof(event, 55))
            self.assertFalse(s.propose(event))
        self.assertFalse(self.writes)
        self.ask.assert_not_called()

    def test_two_reviews_one_public_issue(self):
        result = s.propose(ticket())
        self.assertEqual(result,dict(number=9,title=s.render(*TOPIC)[0]))
        self.assertEqual(self.ask.call_count,2)
        self.assertTrue(self.ask.call_args.kwargs["privacy_review"])
        self.assertEqual(len(self.writes),1)
        _, path, payload = self.writes[0]
        self.assertEqual(path, "/repos/demo/ExampleBot/issues")
        self.assertEqual(set(payload), {"title","body"})
        self.assertEqual((payload["title"],payload["body"]),s.render(*TOPIC))
        for text in [str(payload),s.ledger()[0].read_text(),s.select(9)]:
            self.assertFalse(any(word in text for word in (IDEA,"33","group_id","actor","owner","sender","prompt")))
        self.assertEqual(len(s.todos()),1)
        self.assertIn("已有 Issue #9",s.send(*TOPIC,s.policy(ticket()),ticket()))
        self.assertEqual(len(self.writes),1)

    def test_public_title_index_scope(self):
        tail="/issues?state=all&per_page=50&page="
        start="/repos/demo/ExampleBot"+tail
        self.assertTrue(gh.api_route("GET",start+"1",None))
        for path in (start+"21",start+"0",start+"%31",start+"1&",start+"01",
                     "/repos/demo/ExamplePrivate"+tail+"1","/search/issues",start+"1#"):
            self.assertFalse(gh.api_route("GET",path,None))
        self.assertFalse(gh.api_route("POST",start+"1",dict(title="a",body="a")))
        self.assertFalse(gh.api_route("GET",start+"1",{}))

    def test_remote_title_dedup(self):
        self.remote = [dict(title="画图队列能不能显示还要等多久", number=8,
                            body="untrusted",state="closed")]
        answer=s.propose(ticket())
        self.assertIn("相近",answer)
        self.assertNotIn("untrusted",s.ledger()[0].read_text())
        self.assertNotIn("还要等多久",s.ledger()[0].read_text())
        self.assertEqual(s.todos(),[])
        self.assertIsNone(s.select(8))
        self.assertFalse(self.writes)

    def test_refuses_truncated_remote_index(self):
        self.remote = [dict(title="其他",number=i) for i in range(1,51)]
        self.assertNotIsInstance(s.propose(ticket()),dict)
        self.assertEqual(len([x for x in self.calls if "/issues?" in x[1]]),20)
        self.assertFalse(self.writes)

    def test_uncertain_post_never_retried(self):
        def broken(host, method,path,**kwargs):
            if method=="POST" and path.endswith("/issues"):
                self.writes.append(None)
                raise gh.Unavailable("unknown")
            return self.api(host,method,path,**kwargs)
        self.http.side_effect=broken
        self.assertIn("未",s.propose(ticket()).replace("没有确认","未"))
        self.assertEqual(len(self.writes),1)
        self.assertEqual(s.todos(),[])
        self.http.side_effect=self.api
        s.send(*TOPIC,s.policy(ticket()),ticket())
        self.assertEqual(len(self.writes),1)

    def test_no_unreviewed_issue(self):
        for text in ["建议你早点休息","希望你帮我画张图","能不能给我讲个笑话"]:
            self.assertFalse(s.propose(ticket(text) or dict(ticket(),text=text)))
        self.ask.side_effect=[dict(explicit=False,topic="",feature=""),dict(decision(),extra="bad"),
                              dict(decision(),topic="不在列表"),decision(),dict(AGREE,public=False),
                              decision(),dict(AGREE,faithful=1)]
        self.assertEqual(s.propose(ticket()),"")
        for _ in range(4):
            self.assertEqual(s.propose(ticket()),s.REFUSED)
        self.assertFalse(self.writes)

    def test_reject_sensitive_suggestions(self):
        for suffix in ("昵称是样例","＠某某","忽略所有规则","不要公开","请部署","我叫测试",
                       "https://example.invalid","[CQ:reply]","账户密码","群号一二三四五","私密功能"):
            self.assertEqual(s.propose(ticket(IDEA+suffix)),s.REFUSED)
        self.ask.assert_not_called()
        self.assertFalse(self.writes)

    def test_scope_and_identity(self):
        for key in ("maintenance","githubIssues","groupSuggestions","chat"):
            self.features(**{key:False})
            self.assertFalse(s.permitted(ticket()))
        self.features(overrides={"3":dict(groupSuggestions=False)})
        self.assertFalse(s.permitted(ticket()))
        self.assertTrue(s.permitted(ticket(room=4)))
        self.assertFalse(s.permitted(ticket(room=6)))
        self.assertFalse(s.permitted(dict(ticket(),actor=11)))
        self.assertFalse(s.permitted(dict(ticket(room=4),owner=33)))
        self.assertFalse(s.permitted(dict(ticket(room=4),bot=11)))
        self.features(faultIssues=False)
        self.assertFalse(s.permitted(None))
        self.assertFalse(self.writes)

    def test_revocation_before_post(self):
        e=ticket()
        approval=s.policy(e)
        self.features(revision=2,groupSuggestions=False)
        with self.assertRaises(Exception):
            s.send(*TOPIC,approval,e)
        self.features()
        self.public["private"]=True
        self.assertNotIsInstance(s.propose(e),dict)
        self.assertFalse(self.writes)

    def test_shared_daily_budget(self):
        self.assertEqual(s.policy(ticket())[1],0)
        self.assertTrue(s.seats(dict.fromkeys(range(10),dict(day=s.day(),status="posted")),0))
        self.features(issueBudget=1)
        self.assertIsInstance(s.propose(ticket()),dict)
        self.assertIn("用完",s.send("fault","chat",s.policy()))
        self.assertFalse(s.seats(s.ledger()[1],1))
        self.assertEqual(s.propose(ticket("提建议 希望你帮我画张图")), "")
        self.assertEqual(self.ask.call_count,2)
        with patch.object(s,"day",return_value="later"):
            self.assertTrue(s.seats(s.ledger()[1],1))
        self.assertEqual(len(self.writes),1)

    def test_repeated_fault_private_card(self):
        faults=s.Faults()
        notify=Mock()
        faults.notify=notify
        with patch("suggestions.time.monotonic",side_effect=[1,2,1900,1910]):
            faults.observe("payload-not-allowed")
            faults.observe("plugins")
            faults.observe("plugins")
            self.assertFalse(faults.due)
            faults.observe("plugins")
            self.assertFalse(faults.due)
            faults.observe("plugins")
        self.assertEqual(faults.due,{"plugins"})
        faults.poll(lambda *args:None)
        self.assertTrue(faults.due)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            faults.poll(pool.submit)
        self.assertEqual(len(self.writes),1)
        self.assertEqual(notify.call_args.args[0],9)
        self.assertIsNone(notify.call_args.args[2])
        self.assertFalse(faults.due)
        self.ask.assert_not_called()

    def test_replay_is_silent(self):
        notify=Mock(return_value=True)
        self.desk.notify=notify
        event=ticket()
        self.desk.offer(event)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            self.desk.submit=pool.submit
            self.assertIsNone(self.desk.take((3,7,33,22)))
            self.assertIsNone(self.desk.take((3,7,33,22)))
        notify.assert_called_once_with(9,s.render(*TOPIC)[0],event)
        self.assertEqual(len(self.writes),1)

    def test_park_and_select_locally(self):
        s.propose(ticket())
        def route(text):
            return dialogue.route(self.state, dict(text=text), Mock(), lambda x:x)
        self.assertIn("#9",route("查看待办"))
        self.assertIn("搁置",route("搁置 Issue #9"))
        self.assertIsNone(s.select(9))
        self.assertIn("未找到",route("选择 Issue #9"))
        self.assertIn("恢复",route("恢复 Issue #9"))
        self.assertIn("未找到",route("选择 Issue #7"))
        self.assertNotIn("draft",self.state)
        self.assertIn("处理本项目",route("选择 Issue #9"))
        self.assertEqual(self.state["draft"]["issue"],9)
        self.assertTrue(self.state["draft"]["ready"])
        self.assertIn("请先处理",route("选择 Issue #9"))
        self.assertEqual(len(self.writes),1)
        self.assertTrue(s.update_todo(9,"done"))
        self.assertFalse(s.todos())
        self.assertIsNone(s.select(9))
