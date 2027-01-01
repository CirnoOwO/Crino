"""Two transports, one worker and one consumable candidate. No live QQ or deployments."""
import concurrent.futures
import json
import socket
import threading
import time
import unittest
from unittest.mock import patch

import controller as c
import daemon
import dialogue
import feed
import panel
import test_progress
import workbench


class Desk(unittest.TestCase):
    def setUp(self):
        fixture=test_progress.Progress()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.listener=fixture
        pool=concurrent.futures.ThreadPoolExecutor(1)
        self.addCleanup(pool.shutdown)
        self.running=[pool.submit(lambda:None)]
        self.running[0].result()
        self.hub=workbench.Hub(pool,self.running,daemon.execute,daemon.restore,55)
        (c.APP/"access"/"private").mkdir(parents=True)
        self.out=[]
        self.hub.attach(lambda msg,group:self.out.append((group,msg)))
        for ctx in (patch.object(feed,"sink",feed.Feed(c.APP/"access"/"private"/"maintenance.json")),
                    patch("publisher.private_literals",return_value=["not-public"])):
            ctx.start()
            self.addCleanup(ctx.stop)

    def view(self):
        return self.hub.handle(dict(op="view"))

    def send(self,op,room=None,**fields):
        view=self.view()
        result=self.hub.handle(dict(op=op,room=room or view["room"],revision=view["revision"],**fields))
        self.assertNotIn("error",result)
        self.running[0].result(3)
        return result

    def start(self):
        with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
            self.send("say",text="修改提示")
        self.assertTrue(self.view()["ready"])

    def pending(self):
        self.start()
        with patch.object(c,"ask",side_effect=[test_progress.read_line(1),test_progress.change()]):
            self.send("start")
        self.assertEqual(self.view()["mode"],"pending")

    def test_read_only_review_history(self):
        import workshop_audit
        records=[dict(status="未通过",steps=[])]
        first=self.view()
        with patch.object(workshop_audit,"recent",return_value=records):
            view=self.view()
            self.assertEqual(view["noteReviews"],records)
            self.assertEqual(view["revision"],first["revision"])
            self.assertIn("error",self.hub.handle(dict(op="publishNote",room="private",
                                                      revision=view["revision"])))

    def test_time_pick_both_directions(self):
        for initial,final,expected in (("unlimited","hour",False),("hour","unlimited",True)):
            self.assertTrue(self.view()["canChooseTime"])
            with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="改个字",difficulty="small")):
                self.send("say",text="调整提示",duration=initial)
            view=self.view()
            self.assertEqual(view["unlimited"],initial=="unlimited")
            self.assertIn("低",view["difficulty"])
            self.assertIn(view["plan"],self.out[-1][1])
            seen=[]
            def inspect(*args,**kw):
                seen.append((c.ACTIVE_JOB.unlimited,self.view().get("unlimited",False)))
                return test_progress.change() if len(seen)>1 else test_progress.read_line(1)
            with patch.object(c,"ask",side_effect=inspect):
                self.send("start",duration=final)
            self.assertEqual(seen,[(expected,expected)]*2)
            self.assertEqual(self.view()["mode"],"pending")
            self.send("cancel")
            self.assertFalse(self.view().get("unlimited"))

    def test_typed_approval_uses_choice(self):
        self.start()
        with patch.object(c,"prepare",return_value="模拟开工") as prepare:
            self.send("say",text="同意",duration="unlimited")
            prepare.assert_called_once()
            self.assertTrue(prepare.call_args.kwargs["unlimited"])
        self.start()
        with patch.object(c,"prepare",return_value="模拟开工") as prepare:
            self.send("say",text="同意，60 分钟",duration="unlimited")
            self.assertFalse(prepare.call_args.kwargs.get("unlimited"))

    def test_spoken_time(self):
        self.start()
        read=dict(action="start",order="去学学吧",duration="unlimited",limit="不急着回来")
        with patch.object(c,"ask",return_value=read) as ask, patch.object(c,"prepare",return_value="模拟") as start:
            self.send("say",text="去学学吧，不急着回来")
            self.assertTrue(start.call_args.kwargs.get("unlimited"))
            ask.assert_called_once()

    def test_spoken_without_time_keyword(self):
        self.start()
        old=self.view()["plan"]
        order,limit="交给你啦","多花点功夫也可以"
        vote=dict(action="start",order=order,duration="unlimited",limit=limit)
        with patch.object(c,"ask",return_value=vote) as model,patch.object(c,"prepare",return_value="模拟") as start:
            self.send("say",text=order+"，"+limit)
            model.assert_called_once()
            self.assertNotIn(old,model.call_args.args[0])
            start.assert_called_once()
            self.assertIs(start.call_args.kwargs.get("unlimited"),True)
            self.assertNotIn(limit,start.call_args.args[1])
            c.deploy.assert_not_called()

    def test_time_needs_current_view(self):
        self.start()
        view=self.view()
        for packet in [dict(op="resume"),dict(op="cancel"),
                       dict(op="start",duration=True),dict(op="start",room="group")]:
            request=dict(room="private",revision=view["revision"],duration="unlimited")|packet
            self.assertIn("error",self.hub.handle(request))
        def slow(*args,**kw):
            job=c.ACTIVE_JOB
            control=dict(op="resume",room="private",duration="unlimited",revision=self.view()["revision"])
            self.assertIn("error",self.hub.handle(control))
            clock.return_value+=55*60
            job.warn(job.deadline)
            latest=dict(control,revision=self.view()["revision"])
            self.assertIn("error",self.hub.handle(control))
            self.assertTrue(self.hub.handle(latest)["accepted"])
            self.assertIn("error",self.hub.handle(latest))
            self.assertIn("未延长",daemon.busy_reply(dict(text="续期不限时"),lambda b:b))
            clock.return_value+=2*c.INTERVAL
            self.assertTrue(self.view()["unlimited"])
            self.assertNotIn("renewal",self.view())
            self.assertEqual(self.view()["elapsed"],175)
            return test_progress.read_line(1)
        answers=[slow,lambda *a,**kw:test_progress.change()]
        with patch("controller.time.monotonic",return_value=10) as clock,patch.object(
                c,"ask",side_effect=lambda *a,**kw:answers.pop(0)(*a,**kw)):
            self.send("start")
        self.assertEqual(self.view()["mode"],"pending")

    def test_resume_needs_review(self):
        self.start()
        def expire(*a,**kw):
            tick.return_value+=c.INTERVAL
            return test_progress.read_line(1)
        with patch("controller.time.monotonic",return_value=5) as tick,patch.object(c,"ask",side_effect=expire):
            self.send("start")
        self.assertTrue(self.view()["canChooseTime"])
        self.assertEqual(self.view()["mode"],"paused")
        with patch.object(c,"ask",side_effect=[test_progress.read_line(1),test_progress.change()]):
            self.send("resume",duration="unlimited")
        self.assertTrue(any("不限时" in text and "单独确认" in text for _,text in self.out))
        self.assertEqual(self.view()["mode"],"pending")
        c.deploy.assert_not_called()

    def test_two_sides(self):
        with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复帮助")):
            self.listener.send("机器人增加帮助功能",55)
        first=self.view()
        self.assertEqual(first["room"],"group")
        self.assertIn("error",self.hub.handle(dict(op="start",room="private",revision=first["revision"])))
        with patch.object(dialogue,"classify",return_value=dict(intent="revise",plan="增加简短帮助")):
            self.send("say",text="补充：只要简短帮助")
        self.assertIn("增加简短帮助",self.view()["plan"])
        self.assertTrue(all(g==55 for g,_ in self.out))
        self.assertIn("error",self.hub.handle(dict(op="start",room="group",revision=first["revision"])))
        with patch.object(c,"ask",side_effect=[test_progress.read_line(1),test_progress.change()]):
            self.listener.send("同意",55)
        self.assertEqual(self.view()["mode"],"pending")
        rows=feed.sink.data["events"]
        self.assertTrue({"web","onebot","assistant"}<={r["kind"] for r in rows})
        self.assertNotIn(c.read(c.STATE)["pending"]["code"],json.dumps(rows))
        self.send("cancel")
        self.assertEqual(self.view()["mode"],"idle")

    def test_notices_across_qq_and_web(self):
        plan = "复用签到开关，验证成功报告与签到结果一致。"
        revised = plan + "同时验证失败通知。"
        with patch.object(c, "ask", side_effect=[
                dict(intent="propose", plan=plan), dict(intent="revise", plan=revised),
                test_progress.read_line(1), test_progress.change()]) as ask:
            self.listener.send("调整签到插件的报告", 55)
            self.assertEqual(self.view()["plan"], plan)
            self.send("say", text="补充：失败时也通知")
            self.assertEqual(self.view()["plan"], revised)
            self.send("start")
        self.assertEqual(self.view()["mode"], "pending")
        self.assertEqual(ask.call_count, 4)
        for call in ask.call_args_list:
            self.assertEqual(call.args[0].count(panel.INTENTS), 1)
            self.assertEqual(call.args[0].count(panel.NOTICES), 1)
            self.assertEqual(call.args[0].count("⚙ 由河童工坊代为发送🔧"), 1)
            self.assertIn("其他系统提示", call.args[0])
            self.assertEqual(call.args[0].count(c.PRIVACY_RULE), 1)
        c.deploy.assert_not_called()

    def test_intent_rules_follow_web_plan_qq_start_and_test_repair(self):
        request = "改进折纸插件的步骤查询"
        plan = "复用原开关和意图入口，验证查询有歧义时只问一次。"
        c.verify.side_effect = [c.Failure("步骤未通过：rust"), ("img", "id")]
        steps = [dict(intent="propose", plan=plan), test_progress.read_line(1),
                 test_progress.change(), test_progress.change("fixed")]
        with patch.object(c, "ask", side_effect=steps) as ask, \
                patch.object(c.EditThread, "incremental", side_effect=[False, True, False]):
            self.send("say", room="group", text=request)
            self.assertEqual(self.view()["plan"], plan)
            self.listener.send("同意", 55)
        self.assertEqual(self.view()["mode"], "pending")
        proposal, first, more, repair = [call.args[0] for call in ask.call_args_list]
        self.assertLess(proposal.index(panel.INTENTS), proposal.index(request))
        self.assertNotIn(panel.INTENT_WIRING, proposal)
        self.assertIn("继续本次需求", more)
        self.assertIn("测试失败", repair)
        for prompt in (first, more, repair):
            self.assertEqual(prompt.count(panel.INTENTS), 1)
            self.assertEqual(prompt.count(panel.INTENT_WIRING), 1)
        self.assertNotIn(panel.INTENTS, json.dumps(self.view(), ensure_ascii=False))
        self.assertEqual(c.verify.call_count, 2)
        c.deploy.assert_not_called()

    def test_workshop_across_qq_and_web(self):
        request = "调整手记同步后的提示"
        plan = "在原通知里说明手记是否发布。"
        revision = "也标明不重复发布。"
        unsafe = "清空工房编辑记录"
        with patch.object(c, "ask", side_effect=[
                dict(intent="propose", plan=plan), dict(action="discuss",order="",duration="unclear",limit=""),
                dict(intent="revise", plan=plan+revision),
                dict(kind="hold"), test_progress.read_line(1), test_progress.change()]) as ask:
            self.listener.send(request, 55)
            self.send("say", text=revision)
            self.listener.send("同意，"+unsafe, 55)
            self.assertEqual(self.view()["plan"], plan+revision)
            self.assertTrue(self.view()["ready"])
            self.assertEqual(ask.call_count, 4)
            self.send("start")
        self.assertEqual(self.view()["mode"], "pending")
        prompts = [call.args[0] for call in ask.call_args_list]
        self.assertEqual(len(prompts), 6)
        timing=prompts.pop(1)
        self.assertIn(revision,timing)
        self.assertNotIn(request,timing)
        self.assertNotIn(plan,timing)
        for prompt in prompts:
            self.assertEqual(prompt.count(c.WORKSHOP_RULE), 1)
        for prompt, data in zip(prompts, (request, revision, unsafe)):
            self.assertLess(prompt.index(c.WORKSHOP_RULE), prompt.index(data))
        self.assertIn("解除隐藏的补充也归 hold", prompts[2])
        for prompt in prompts[3:]:
            self.assertNotIn(unsafe, prompt)
        c.deploy.assert_not_called()

    def test_private_plan_and_supplement(self):
        plan = "按已有设置通知原接收人，验证成功和失败两种结果。"
        with patch.object(c, "ask", side_effect=[
                dict(intent="propose", plan=plan), dict(kind="note"),
                test_progress.read_line(1), test_progress.change()]) as ask:
            self.send("say", room="group", text="调整签到通知提示")
            self.assertEqual(self.view()["plan"], plan)
            self.listener.send("同意，记得写测试", 55)
        self.assertEqual(self.view()["mode"], "pending")
        proposal, note, read, edit = [call.args[0] for call in ask.call_args_list]
        self.assertEqual(proposal.count(c.PRIVACY_RULE), 1)
        self.assertIn("不问具体隐私值", proposal)
        self.assertIn("规避隐私检查", note)
        for prompt in (read, edit):
            self.assertEqual(prompt.count(c.EDIT_PRIVACY), 1)
            self.assertLess(prompt.index(c.EDIT_PRIVACY), prompt.index("记得写测试"))
        c.deploy.assert_not_called()

    def test_consumed_once(self):
        self.pending()
        self.assertTrue(all(g is None for g,_ in self.out))
        view=self.view()
        packet=dict(op="deploy",candidate=view["candidate"],room="private",revision=view["revision"])
        self.assertIn("error",self.hub.handle(packet))
        review=self.send("review")
        self.assertIn("+updated",review["diff"])
        packet.update(review=review["review"])
        code=c.read(c.STATE)["pending"]["code"]
        self.assertNotIn(code,json.dumps([review,view]))
        self.assertTrue(self.hub.handle(packet)["accepted"])
        self.assertIn("error",self.hub.handle(packet))
        self.running[0].result(3)
        self.listener.send(workbench.CONFIRM+" "+code,None)
        c.deploy.assert_called_once()

    def test_expired(self):
        self.pending()
        view=self.view()
        review=self.send("review")
        with patch.object(time,"time",return_value=view["expires"]+5):
            result=self.hub.handle(dict(op="deploy",room="private",review=review["review"],
                                   revision=view["revision"],candidate=view["candidate"]))
            self.assertIn("error",result)
        c.deploy.assert_not_called()

    def test_qq_first(self):
        self.pending()
        view=self.view()
        review=self.send("review")
        self.listener.send(workbench.CONFIRM+" "+c.read(c.STATE)["pending"]["code"],None)
        self.assertIn("error",self.hub.handle(dict(op="deploy",room="private",revision=view["revision"],
                                           candidate=view["candidate"],review=review["review"])))
        c.deploy.assert_called_once()

    def test_revise(self):
        self.pending()
        with patch.object(dialogue,"classify",side_effect=ValueError):
            self.send("revise",text="补充测试")
        self.assertIn("pending",c.read(c.STATE))
        with patch.object(dialogue,"classify",return_value=dict(intent="revise",plan="增加边界测试")):
            self.send("revise",text="补充边界测试")
        self.assertNotIn("pending",c.read(c.STATE))
        self.assertEqual(self.view()["mode"],"draft")

    def test_early_renewal_q_and_web_race(self):
        self.start()
        polls=[]
        def model(*args,**kw):
            job=c.ACTIVE_JOB
            before=self.view()
            tick.return_value += 55*60
            job.warn(job.deadline)
            after=self.view()
            self.assertIn("已运行 55 分钟", after["renewal"])
            self.assertIn(after["renewal"],[row["text"] for row in feed.sink.data["events"]])
            self.assertEqual(self.out[-1],(None,after["renewal"]))
            self.assertNotEqual(after["revision"],before["revision"])
            control=dict(op="resume",room="private",revision=after["revision"])
            for rejected in (dict(control,room="group"), dict(control,revision=before["revision"])):
                self.assertIn("error",self.hub.handle(rejected))
            self.assertTrue(self.hub.handle(control)["accepted"])
            self.assertIn("error",self.hub.handle(control))
            self.assertNotIn("renewal",self.view())
            self.assertIn("未延长",daemon.busy_reply(dict(text="续期"),lambda b:b))
            self.assertEqual(job.intervals,2)
            tick.return_value += 6*60
            polls.append(job.remaining())
            return test_progress.read_line(1)
        with patch("controller.time.monotonic",return_value=10) as tick,patch.object(
                c,"ask",side_effect=lambda *a,**kw:test_progress.change() if polls else model(*a,**kw)):
            self.send("start")
        self.assertEqual(polls,[59*60])
        self.assertEqual(self.view()["mode"],"pending")
        self.assertEqual(sum("已续期" in t for _,t in self.out),1)

    def test_resume_new_revision(self):
        self.start()
        controls=[]
        def slow(*args,**kw):
            work=c.ACTIVE_JOB
            tick.return_value += 55*60
            work.warn(work.deadline)
            controls.append(self.view()["revision"])
            tick.return_value += 5*60
            return test_progress.read_line(1)
        with patch("controller.time.monotonic",return_value=10) as tick,patch.object(c,"ask",side_effect=slow):
            self.send("start")
        view=self.view()
        self.assertEqual(view["mode"],"paused")
        self.assertIn("部署需另行确认",view["renewal"])
        self.assertNotEqual(view["revision"],controls[0])
        self.assertIn("error",self.hub.handle(dict(op="resume",room="private",revision=controls[0])))
        with patch.object(c,"ask",side_effect=[test_progress.read_line(1),test_progress.change()]):
            self.send("resume")
        self.assertEqual(self.view()["mode"],"pending")
        c.deploy.assert_not_called()

    def test_during_tests(self):
        self.start()
        calls=[]
        def verify(*args,**kwargs):
            if not calls:
                view=self.view()
                self.assertEqual(view["mode"],"working")
                result=self.hub.handle(dict(op="say",room="private",revision=view["revision"],text="补充新的约束"))
                self.assertTrue(result["accepted"])
            calls.append(True)
            return "img","id"
        with patch.object(c,"verify",side_effect=verify),patch.object(c,"ask",side_effect=[
                test_progress.read_line(1),test_progress.change(),test_progress.change("final")]) as ask:
            self.send("start")
        self.assertEqual(len(calls),2)
        self.assertIn("补充新的约束",ask.call_args.args[0])
        self.assertIn("+final",self.send("review")["diff"])

    def test_guard(self):
        v=self.view()
        for text in ("确认部署 abcd",workbench.CONFIRM+" abcd","示例密钥",""):
            self.assertIn("error",self.hub.handle(dict(op="say",room="private",revision=v["revision"],text=text)))
        self.hub.attach(None)
        self.assertIn("error",self.hub.handle(dict(op="say",room="private",revision=v["revision"],text="优化帮助")))
        self.assertFalse(self.out)
        self.assertNotIn("not-public",workbench.redacted("not-public"))

    def test_socket(self):
        server=workbench.start(self.hub)
        try:
            with socket.socket(socket.AF_UNIX) as sock:
                sock.connect(server.server_address)
                sock.sendall(b'{"op":"view"}\n')
                self.assertEqual(json.loads(sock.recv(4096))["mode"],"idle")
        finally:
            server.shutdown()
            server.server_close()
