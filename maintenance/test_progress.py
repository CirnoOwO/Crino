"""Maintenance progress controls never grant deployment rights."""
import tempfile
import threading
import time
import listener
import watch
from test_maintenance import group_message, message
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import daemon
import dialogue as d

PATH="src/main.rs"


def read_line(i):
    return dict(reads=[dict(file=PATH,first=i,last=i)],edits=[])


def change(new="updated"):
    return dict(panel=dict(mode="internal",keys=[]),
                edits=[dict(file=PATH,before="original",after=new)],summary="ok")


class Progress(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("publisher.private_literals", return_value=["小仙草"]))
        self.enterContext(patch.object(d,"intent_permitted",return_value=True))
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        (root/"base/src").mkdir(parents=True)
        (root/"base"/PATH).write_text("original\n"+"".join(f"line {i}\n" for i in range(2,101)))
        state=root/"state.json"
        for ctx in [patch.multiple(c,ROOT=root,APP=root,RELEASES=root,STATE=state,JOURNAL=root/"rollback.json"),
                    patch.multiple(daemon,STATE=state,JOURNAL=root/"rollback.json"),
                    patch.object(c,"production",return_value="baseline"),patch.object(c,"research",return_value=""),
                    patch.object(c,"verify",return_value=("img","id")),patch.object(c,"deploy")]:
            ctx.start()
            self.addCleanup(ctx.stop)
        c.save(c.STATE,dict(active="base",seen=[],status="idle"))
        self.out=[]
        # Progress fixtures replace the writer with dictionaries, without a CLI thread.
        self.author=self.enterContext(patch.object(c,"author_check",return_value=None))
        self.n=0

    def send(self,text,group=55):
        self.n+=1
        event=dict(id=self.n,text=text,group_id=group,natural=not text.startswith("/"))
        daemon.execute(event,self.out.append,(lambda v:v) if event["natural"] else None)

    def start(self):
        self.send("/维护 修改 更新提示语")

    def quoted_notice(self, body, group, *, teacher=False, sender=22, text="续期"):
        when = int(time.time())
        event = group_message(text) if group else message()
        event.update(message_id=7, time=when, message=[dict(type="reply",data=dict(id="5")),
                                                       dict(type="text",data=dict(text=text))])
        ref = dict(event,message_id=5,sender={},target_id=11,
                   message=[dict(type="text",data=dict(text=listener.maintenance_notice(body,teacher)))])
        ref["sender"]["user_id"] = ref["user_id"] = sender
        req = listener.request(event,11,22,when,55,True)
        return listener.resolve_reply(req,ref,22)

    def test_cancel_during_author_check(self):
        def cancel(*args):
            c.ACTIVE_JOB.cancelled=True
        self.author.side_effect=cancel
        with patch.object(c,"ask",side_effect=[read_line(1),change()]):
            self.start()
        self.author.assert_called_once()
        self.assertNotIn("pending",c.read(c.STATE))

    def test_unlimited_watchdog_and_cancel(self):
        work=c.Work(55)
        with patch.object(c,"ACTIVE_JOB",work),patch("controller.time.monotonic",return_value=10) as clock:
            work.start_clock(self.out.append,None,unlimited=True)
            self.addCleanup(work.finish_clock)
            self.assertIsNone(work.timer)
            work.expiry=c.ROOT/"until"
            with patch("controller.time.time",return_value=10) as wall:
                work.guard_container(work.deadline)
                self.assertEqual(int(work.expiry.read_text()),190)
                clock.return_value+=61
                wall.return_value+=61
                self.assertLessEqual(work.step_budget(),15)
                self.assertEqual(int(work.expiry.read_text()),251)
            clock.return_value+=5*c.INTERVAL
            work.check()
            work.warn(None)
            self.assertFalse(work.can_renew())
            self.assertEqual(work.elapsed(),301)
            self.assertIn("不限时", c.busy_control("/维护 状态",55))
            self.assertIn("未延长",c.busy_control("/维护 续期",55))
            self.assertIn("原会话",c.busy_control("/维护 取消",None))
            self.assertIn("取消请求",c.busy_control("/维护 取消",55))
            self.assertEqual(work.step_budget(),0)
            with self.assertRaisesRegex(c.Failure,"取消"):
                work.check()
        self.assertFalse(self.out)

    def test_no_limit_still_stalls(self):
        with patch.object(c,"ask",return_value=read_line(1)):
            self.send("/维护 修改 不限时维护：优化一行文案")
        self.assertIn("不限时",self.out[0])
        self.assertIn("仍受阻",self.out[-1])
        self.assertNotIn("paused",c.read(c.STATE))
        c.verify.assert_not_called()
        c.deploy.assert_not_called()

    def test_quote_keeps_counters(self):
        for group in [55,None]:
            work=c.Work(group)
            with patch.object(c,"ACTIVE_JOB",work),patch("controller.time.monotonic",return_value=10) as clock:
                work.start_clock(self.out.append,None)
                self.addCleanup(work.finish_clock)
                before=work.deadline
                work.replans,work.stale=1,4
                self.assertIn("未延长",c.busy_control("/维护 续期不限时",group))
                clock.return_value+=55*60
                work.warn(before)
                self.assertIn("续期不限时",work.notice)
                def extend(body):
                    return daemon.busy_reply(self.quoted_notice(body,group,teacher=not group,text="无限期续期"),lambda b:b)
                self.assertIn("未续期",extend(work.notice+"已失效"))
                self.assertFalse(work.unlimited)
                work.expiry=c.ROOT/"until"
                with patch.object(c,"atomic",side_effect=OSError):
                    self.assertIn("未续期",extend(work.notice))
                self.assertEqual(work.deadline,before)
                msg=work.notice
                self.assertIn("本次维护不限时",extend(msg))
                self.assertIn("未延长",extend(msg))
                work.warn(before)
                self.assertIsNone(work.notice)
                self.assertLess(int(work.expiry.read_text())-time.time(),200)
                clock.return_value+=4*c.INTERVAL
                work.check()
                self.assertTrue(work.unlimited)
                self.assertEqual((work.replans,work.stale,work.elapsed()),(1,4,295))

    def test_legacy_pause(self):
        def slow(*args,**kw):
            clock.return_value+=c.INTERVAL
            return read_line(1)
        with patch("controller.time.monotonic",return_value=10) as clock,patch.object(c,"ask",side_effect=slow):
            self.start()
        s=c.read(c.STATE)
        self.assertTrue(s["paused"].pop("allow_unlimited"))
        c.save(c.STATE,s)
        self.send("续期不限时")
        self.assertIn("旧任务",self.out[-1])
        self.assertEqual(c.read(c.STATE)["paused"],s["paused"])
        with patch.object(c,"ask",side_effect=[read_line(1),change()]):
            self.send("续期")
        self.assertIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_renew_across_rounds(self):
        notices = []
        def answer(*args, **kwargs):
            work = c.ACTIVE_JOB
            if not notices:
                self.assertEqual(c.INTERVAL, 60*60)
                self.assertEqual(c.REMINDER, 5*60)
                self.assertEqual(work.timer.interval, 55*60)
                self.assertIn("未延长", c.busy_control("/维护 续期",55))
                tick.return_value += 40*60
                notices.append(work.deadline)
                return read_line(1)
            if len(notices) == 1:
                self.assertEqual(work.remaining(), 20*60)
                tick.return_value += 15*60
                work.warn(notices[0])
                work.warn(notices[0])
                notice = work.notice
                self.assertIn("已运行 55 分钟", notice)
                self.assertIn("已读 1 行", notice)
                self.assertEqual(self.out.count(notice), 1)
                self.assertIn("原会话",c.busy_control("/维护 续期",None))
                self.assertIsNone(self.quoted_notice(notice,55,sender=33))
                event = self.quoted_notice(notice,55)
                self.assertIsNone(daemon.busy_reply(event,lambda _:False))
                self.assertIn("未续期",daemon.busy_reply(dict(event,quote=None),lambda x:x))
                self.assertEqual(work.deadline, notices[0])
                self.assertIn("已续期",daemon.busy_reply(event,lambda x:x))
                self.assertIn("未延长",daemon.busy_reply(event,lambda x:x))
                self.assertEqual(work.deadline, notices[0]+60*60)
                self.assertEqual(work.timer.interval, 60*60)
                notices.append(notice)
                tick.return_value += 60*60
                return read_line(2)
            work.warn(notices[0])
            self.assertIsNone(work.notice)
            work.warn(work.deadline)
            self.assertIn("115 分钟",work.notice)
            old = self.quoted_notice(notices[1],55)
            self.assertIn("未续期",daemon.busy_reply(old,lambda x:x))
            self.assertEqual(work.intervals,2)
            self.assertIn("已续期",daemon.busy_reply(self.quoted_notice(work.notice,55,teacher=True),lambda x:x))
            self.assertEqual(work.intervals,3)
            return change()
        with patch("controller.time.monotonic",return_value=10) as tick, patch.object(c,"ask",side_effect=answer):
            self.start()
        self.assertIn("pending",c.read(c.STATE))
        self.assertIsNone(c.ACTIVE_JOB)

    def test_renew_spoken(self):
        job = c.Work()
        text="继续学，学会了再回来"
        matched=dict(action="renew",order="继续学",duration="unlimited",limit="学会了再回来")
        signal=threading.Event()
        def done(result):
            self.out.append(result)
            signal.set()
        with patch.object(c,"ACTIVE_JOB",job),patch.object(c,"ask",return_value=matched) as ask:
            job.start_clock(self.out.append,None)
            self.addCleanup(job.finish_clock)
            job.timer.cancel()
            job.deadline=time.monotonic()+200
            job.warn(job.deadline)
            wrong=self.quoted_notice(job.notice.replace("分钟","分"),None,text=text)
            self.assertIn("没有更改",daemon.busy_reply(wrong,lambda v:v,done))
            ask.assert_not_called()
            event=self.quoted_notice(job.notice,None,teacher=True,text=text)
            with c.JOB_LOCK:
                self.assertIsNone(daemon.busy_reply(event,lambda v:v,done))
            self.assertTrue(signal.wait(3))
            self.assertTrue(job.unlimited)
            self.assertFalse(ask.call_args.kwargs["notice_dir"].exists())
            self.assertIn("已续期",self.out[-1])

    def test_spoken_renewal_without_keywords(self):
        work=c.Work()
        result=threading.Event()
        order,limit="把手上的活接下去吧","不着急"
        vote=dict(action="renew",order=order,duration="unlimited",limit=limit)
        with patch.object(c,"ACTIVE_JOB",work),patch.object(c,"ask",return_value=vote) as model:
            work.start_clock(self.out.append,None)
            self.addCleanup(work.finish_clock)
            work.timer.cancel()
            work.deadline=time.monotonic()+200
            work.warn(work.deadline)
            event=self.quoted_notice(work.notice,None,text=order+"，"+limit)
            with c.JOB_LOCK:
                self.assertIsNone(daemon.busy_reply(event,lambda x:x,lambda _:result.set()))
            self.assertTrue(result.wait(3))
            self.assertTrue(work.unlimited)
            self.assertFalse(model.call_args.kwargs["notice_dir"].exists())

    def test_renew_race(self):
        for manual in ("取消维护","/维护 续期"):
            job=c.Work()
            with patch.object(c,"ACTIVE_JOB",job), patch.object(d,"time_verdict",return_value="unlimited"):
                job.start_clock(self.out.append,None)
                self.addCleanup(job.finish_clock)
                job.timer.cancel()
                job.deadline=time.monotonic()+200
                job.warn(job.deadline)
                threads=[]
                # Pause before the verdict, then deliver a manual decision first.
                with patch("dialogue.threading.Thread") as spawn:
                    spawn.side_effect=lambda *,target,daemon:threads.append(target) or spawn.return_value
                    self.assertIsNone(d.check_renewal("继续学，学会了再回来",None,self.fail,quote=None))
                c.busy_control(manual,None)
                threads[0]()
                self.assertFalse(job.unlimited)
                self.assertEqual(job.cancelled,manual=="取消维护")

    def test_renew_private_quote(self):
        job = c.Work()
        with patch.object(c,"ACTIVE_JOB",job), patch("controller.time.monotonic",return_value=10) as tick:
            job.start_clock(self.out.append,None)
            self.addCleanup(job.finish_clock)
            tick.return_value += 55*60
            job.warn(job.deadline)
            for teacher in (False,True):
                body=listener.maintenance_notice(job.notice,teacher)
                self.assertEqual(body.count("⚙"),1)
                self.assertIn("老师" if teacher else "咱",body)
                self.assertEqual(listener.canonical_notice(body),job.notice)
            wrong = self.quoted_notice(job.notice,None,sender=33)
            self.assertIn("未续期",daemon.busy_reply(wrong,lambda x:x))
            event = self.quoted_notice(job.notice,None,text="同意续期",teacher=True)
            self.assertIn("已续期",daemon.busy_reply(event,lambda x:x))
            self.assertEqual(job.intervals,2)
            job.finish_clock()
            job.warn(None)
            self.assertEqual(len(self.out),1)

    def test_safe_checkpoint(self):
        original=[]
        def slow(*args, **kw):
            job=c.ACTIVE_JOB
            if not original:
                job.data["notes"]="unpublished external input"
                original.append(job)
                return read_line(1)
            job.data.update(feedback="raw failed patch",failures=3)
            job.stale,job.replans=2,1
            tick.return_value += 55*60
            job.warn(job.deadline)
            tick.return_value += 5*60
            self.assertIn("未延长",c.busy_control("/维护 续期",None))
            return change("late untrusted output")
        with patch("controller.time.monotonic",return_value=10) as tick,patch.object(c,"ask",side_effect=slow):
            self.send("/维护 修改 文字调整",None)
        s=c.read(c.STATE)
        self.assertIn("已暂停",self.out[-1])
        self.assertNotIn("pending",s)
        p=s["paused"]
        self.assertEqual((p["work"]["rounds"],p["work"]["failures"],p["intervals"]),(2,3,1))
        self.assertEqual(p["work"]["ranges"],[[PATH,0,1]])
        for data in ("raw failed patch","unpublished external input","late untrusted output"):
            self.assertNotIn(data,str(s))
        self.assertTrue(original[0].timer.finished.is_set())
        c.verify.assert_not_called()
        self.send("续期",55)
        self.assertIn("原会话",self.out[-1])
        self.send("维护状态",None)
        self.assertIn("再给 60 分钟",self.out[-1])
        def fresh(prompt, **kw):
            job=c.ACTIVE_JOB
            self.assertEqual((job.intervals,job.stale,job.replans),(2,2,1))
            self.assertAlmostEqual(job.remaining(),60*60,delta=3)
            self.assertIn("original",prompt)
            self.assertNotIn("raw failed patch",prompt)
            return change()
        event=self.quoted_notice(self.out[-1],None)
        with patch.object(c,"ask",side_effect=fresh):
            daemon.execute(event,self.out.append,lambda x:x)
        self.assertIn("pending",c.read(c.STATE))
        self.assertNotIn("paused",c.read(c.STATE))
        c.verify.assert_called_once()
        c.deploy.assert_not_called()

    def test_pause_during_tests(self):
        def late(*args, **kwargs):
            job=c.ACTIVE_JOB
            tick.return_value += 55*60
            job.warn(job.deadline)
            tick.return_value += 5*60
            return "image","id"
        with patch("controller.time.monotonic",return_value=10) as tick,patch.object(c,"ask",side_effect=[read_line(1),change()]):
            c.verify.side_effect=late
            self.start()
        s=c.read(c.STATE)
        self.assertNotIn("pending",s)
        d1=s["paused"]
        self.assertEqual(d1["work"]["rounds"],2)
        self.assertIn("60 分钟",self.out[-1])
        bad=self.quoted_notice(d1["notice"]+"旧的",55)
        daemon.execute(bad,self.out.append,lambda x:x)
        self.assertIn("未执行",self.out[-1])
        self.assertEqual(c.read(c.STATE)["paused"],d1)
        note=self.quoted_notice(d1["notice"],55,text="停止维护",teacher=True)
        daemon.execute(dict(note,id=8),self.out.append,lambda x:x)
        self.assertNotIn("paused",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_many_rounds(self):
        with patch.object(c,"ask",side_effect=[read_line(i) for i in range(1,31)]+[change()]) as ask:
            self.start()
        self.assertEqual(ask.call_count,31)
        self.assertIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def legacy_pause(self):
        job=c.Work(55)
        job.data.update(rounds=4,ranges=[[PATH,0,1]],recent=[[PATH,0,1]])
        state=c.read(c.STATE)
        state.update(status="已暂停",paused=dict(group=55,task="更新提示语",work=job.data,
                     since=int(time.time()),production="baseline",hash=c.digest(c.snapshot(c.RELEASES/"base"))))
        c.save(c.STATE,state)

    def test_auto_replan(self):
        with patch.object(c,"ask",side_effect=[read_line(1)]*8+[change()]) as ask:
            self.start()
        prompts=[call.args[0] for call in ask.call_args_list]
        self.assertTrue(any("首个阻塞点" in msg for msg in prompts))
        self.assertTrue(any("替代方案" in msg for msg in prompts))
        self.assertNotIn("paused",c.read(c.STATE))
        self.assertIn("pending",c.read(c.STATE))
        monitor=c.read(c.ROOT/"progress.json")
        self.assertEqual((monitor["phase"],monitor["rounds"],monitor["retry"]),("ready",9,2))
        self.assertEqual(set(monitor),{"phase","rounds","lines","retry","updated"})
        c.deploy.assert_not_called()

    def test_watch(self):
        c.save(c.ROOT/"progress.json",dict(phase="rust",rounds=5,lines=20,retry=1))
        c.save(c.STATE,dict(status="正在生成修改",task="private"))
        self.assertIn("轮次 5",watch.line(c.ROOT))
        self.assertNotIn("private",watch.line(c.ROOT))
        self.legacy_pause()
        c.save(c.ROOT/"progress.json",dict(phase="ready",rounds=5))
        self.assertIn("等待管理员确认部署",watch.line(c.ROOT))
        c.save(c.STATE,dict(status="已取消，未部署"))
        self.assertIn("已取消",watch.line(c.ROOT))
        c.save(c.STATE,dict(status="部署成功，健康检查通过"))
        self.assertIn("已上线",watch.line(c.ROOT))

    def test_model_retry(self):
        with patch.object(c,"ask",side_effect=[c.Failure("步骤超时：model")]*4+[read_line(1),change()]):
            self.start()
        self.assertIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_pause_resume_and_scope(self):
        self.legacy_pause()
        saved=c.read(c.STATE)
        self.assertIn("paused",saved)
        self.assertNotIn("pending",saved)
        self.send("维护进度")
        self.assertIn("暂停",self.out[-1])
        for msg in ["继续维护","取消维护","/维护 继续","/维护 取消"]:
            self.send(msg,None)
            self.assertIn("原会话",self.out[-1])
        self.assertEqual(saved["paused"],c.read(c.STATE)["paused"])
        with patch.object(c,"ask",return_value=change()) as ask:
            self.send("继续维护")
        self.assertIn("original",ask.call_args.args[0])
        self.assertIn("pending",c.read(c.STATE))
        self.assertNotIn("paused",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_resume_baseline_check(self):
        self.legacy_pause()
        (c.RELEASES/"base"/PATH).write_text("different")
        self.send("继续维护")
        self.assertIn("变化",self.out[-1])
        self.send("取消维护")
        self.assertNotIn("paused",c.read(c.STATE))

    def test_controls_while_running(self):
        entered,release=threading.Event(),threading.Event()
        def slow(*args,**kw):
            entered.set()
            release.wait(5)
            return read_line(1)
        with patch.object(c,"ask",side_effect=slow) as ask:
            worker=threading.Thread(target=self.start)
            worker.start()
            try:
                self.assertTrue(entered.wait(2))
                event=dict(text="维护进度",group_id=55)
                self.assertIn("第 1 轮",daemon.busy_reply(event,lambda b:b))
                self.assertIsNone(daemon.busy_reply(dict(text="你好"),lambda b:b))
                self.assertIn("原会话",daemon.busy_reply(dict(text="/维护 取消"),None))
                self.assertFalse(c.ACTIVE_JOB.cancelled)
                self.assertIn("取消请求",daemon.busy_reply(event|dict(text="取消维护"),lambda b:b))
            finally:
                release.set()
                worker.join(5)
        ask.assert_called_once()
        self.assertIsNone(c.ACTIVE_JOB)
        self.assertIn("已取消",c.read(c.STATE)["status"])
        c.verify.assert_not_called()

    def test_cancel_progress_reply(self):
        def cancel(*args,**kwargs):
            msg=group_message("取消维护")
            msg["message"].insert(0,dict(type="reply",data=dict(id="7")))
            ev=listener.request(msg,11,22,105,55,True)
            status=daemon.busy_reply(listener.request(group_message("维护进度"),11,22,105,55,True),lambda b:b)
            ref=group_message(status)
            ref["sender"]["user_id"]=ref["user_id"]=22
            ref.update(message_id=7,time=int(time.time()),message=[dict(type="text",data=dict(text=status))])
            quote=listener.checked_quote(ref,ev,22)
            for bad in [None,dict(quote,time=1),dict(quote,status="其他任务")]:
                self.assertIn("未取消",daemon.busy_reply(dict(ev,quote=bad),lambda b:b))
                self.assertFalse(c.ACTIVE_JOB.cancelled)
            self.assertIn("取消请求",daemon.busy_reply(dict(ev,quote=quote),lambda b:b))
            return "img","id"
        c.verify.side_effect=cancel
        with patch.object(c,"ask",side_effect=[read_line(1),change()]):
            self.start()
        self.assertIn("已取消",c.read(c.STATE)["status"])
        self.assertNotIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_busy_reply_controls(self):
        job=c.Work(55)
        ref=dict(time=job.started,status=job.reported("已继续维护。"))
        claimed=[]
        def decide(value):
            claimed.append(value)
            return value
        with patch.object(c,"ACTIVE_JOB",job):
            msg=group_message("继续维护")
            msg["message"].insert(0,dict(type="reply",data=dict(id="7")))
            event=listener.request(msg,11,22,105,55,True)
            event["quote"]=ref
            self.assertIn("正在处理",daemon.busy_reply(event,decide))
            self.assertFalse(job.cancelled)
            event["text"]="停止维护"
            self.assertIn("未取消",daemon.busy_reply(dict(event,quote=None),decide))
            self.assertFalse(job.cancelled)
            self.assertIn("取消请求",daemon.busy_reply(event,decide))
            self.assertTrue(job.cancelled)
        self.assertEqual(claimed,[True]*3)

    def test_cancel_during_test(self):
        def cancel(*args,**kwargs):
            c.busy_control("/维护 取消",55)
            return "img","id"
        c.verify.side_effect=cancel
        with patch.object(c,"ask",side_effect=[read_line(1),change()]):
            self.start()
        self.assertIn("已取消",c.read(c.STATE)["status"])
        self.assertNotIn("pending",c.read(c.STATE))

    def test_test_repair_is_sanitized(self):
        (c.ROOT/"rust.log").write_text("private log text\nerror[E0308]\n --> src/main.rs:2:5")
        c.verify.side_effect=[c.Failure("步骤未通过：rust"),("img","id")]
        with patch.object(c,"ask",side_effect=[read_line(1),change(),change("fixed")]) as ask:
            self.start()
        prompt=ask.call_args.args[0]
        self.assertIn("E0308",prompt)
        self.assertNotIn("private log text",prompt)
        self.assertIn("pending",c.read(c.STATE))
        self.assertEqual(c.verify.call_count,2)
        c.deploy.assert_not_called()

    def test_retry_after_reads(self):
        marker = str(2 ** 26)
        self.enterContext(patch("privacy_fix.policy",return_value=[marker]))
        bad = change('let block_size = ' + marker + ';')
        bad["summary"] = "不可信摘要"
        steps = [read_line(1), bad, read_line(2), bad, read_line(3), bad, change()]
        with patch.object(c,"ask",side_effect=steps) as ask, patch.object(c.feed,"emit") as emit:
            self.start()
        self.assertEqual(ask.call_count, 6)
        for pos in (2, 3, 4, 5):
            message = ask.call_args_list[pos].args[0]
            self.assertIn("候选 src/main.rs 第 1 行", message)
            self.assertIn("受保护的内容", message)
            self.assertIn(f"（{pos//2}/3）", message)
            self.assertIn("不要还原", message)
        state = c.read(c.STATE)
        result = state["status"]
        self.assertTrue(result.startswith("本次维护未完成"))
        self.assertIn("连续 3 份", result)
        self.assertIn("已停止生成", self.out[-1])
        self.assertIn("已有安全配置", self.out[-1])
        self.assertEqual(state["active"], "base")
        self.assertNotIn("pending", state)
        self.assertNotIn("paused", state)
        self.assertEqual(c.read(c.ROOT/"progress.json")["phase"], "failed")
        notices = [x.args[-1] for x in emit.call_args_list if x.args[:2] == ("add", "status")]
        self.assertEqual(sum("未通过隐私预检" in x for x in notices), 3)
        for token in (marker, "不可信摘要"):
            self.assertNotIn(token, str(ask.call_args_list)+str(state)+str(self.out)+str(emit.call_args_list))
        c.verify.assert_not_called()
        c.deploy.assert_not_called()

    def test_privacy_after_test_error(self):
        # A usable, independently validated candidate starts a fresh streak.
        self.enterContext(patch('privacy_fix.policy',return_value=[str(2 ** 27)]))
        bad = change('let block_size = ' + str(2 ** 27) + ';')
        (c.ROOT/"rust.log").write_text("error")
        c.verify.side_effect=[c.Failure("步骤未通过：rust"),("img","id")]
        steps=[read_line(1),bad,bad,change("first"),bad,change("first"),bad,change("fixed")]
        with patch.object(c,"ask",side_effect=steps) as ask:
            self.start()
        self.assertEqual(ask.call_count, len(steps))
        self.assertNotIn("未通过隐私预检",ask.call_args_list[4].args[0])
        self.assertIn("（2/3）",ask.call_args.args[0])
        self.assertEqual(c.verify.call_count,2)
        self.assertIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_terminal_failure(self):
        (c.ROOT/"rust.log").write_text("error")
        c.verify.side_effect=c.Failure("步骤未通过：rust")
        with patch.object(c,"ask",side_effect=[read_line(1)]+[change("fix"+str(i)) for i in range(c.NO_PROGRESS)]):
            self.start()
        self.assertIn("仍受阻",self.out[-1])
        self.assertIn("rust",self.out[-1])
        self.assertNotIn("paused",c.read(c.STATE))
        self.assertNotIn("pending",c.read(c.STATE))
        self.assertEqual(c.read(c.ROOT/"progress.json")["phase"],"failed")
        c.deploy.assert_not_called()

    def test_retry_beyond_three_failures(self):
        (c.ROOT/"rust.log").write_text("error")
        c.verify.side_effect=[c.Failure("步骤未通过：rust")]*4+[("img","id")]
        with patch.object(c,"ask",side_effect=[read_line(1)]+[change("fix"+str(i)) for i in range(5)]):
            self.start()
        self.assertIn("pending",c.read(c.STATE))
        c.deploy.assert_not_called()

    def test_fewer_errors_allow_more_repairs(self):
        attempts = iter([4, 4, 3, 2, 1, 0])
        def verify(*args,**kw):
            n = next(attempts)
            if n:
                (c.ROOT/"rust.log").write_text("error[E0308]\n"*n)
                raise c.Failure("步骤未通过：rust")
            return "img","id"
        c.verify.side_effect=verify
        with patch.object(c,"ask",side_effect=[read_line(1)]+[change(str(i)) for i in range(6)]):
            self.start()
        self.assertIn("pending",c.read(c.STATE))
        self.assertEqual(c.verify.call_count,6)
        c.deploy.assert_not_called()

    def test_new_patch_breaks_stale_read_streak(self):
        (c.ROOT/"rust.log").write_text("error")
        c.verify.side_effect=[c.Failure("步骤未通过：rust"),("img","id")]
        with patch.object(c,"ask",side_effect=[read_line(1)]*3+[change(),read_line(1),change("fixed")]):
            self.start()
        self.assertIn("pending",c.read(c.STATE))

    def test_window_and_new_reads(self):
        job=c.Work()
        lines={PATH:["one\n","two\n","three\n"]}
        with patch.object(c,"READ_SIZE",5),patch.object(c,"WINDOW_SIZE",32):
            job.collect(lines,[dict(file=PATH,first=1,last=3)])
            self.assertEqual(job.seen,{(PATH,0)})
            for i in [1,2,3,3]:
                job.collect(lines,read_line(i)["reads"])
            self.assertLessEqual(len(job.window(lines)),32)
            self.assertEqual(job.stale,2)
