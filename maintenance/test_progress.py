"""Maintenance progress controls never grant deployment rights."""
import tempfile
import threading
import time
import listener
import watch
from test_maintenance import group_message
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
        self.n=0

    def send(self,text,group=55):
        self.n+=1
        event=dict(id=self.n,text=text,group_id=group,natural=not text.startswith("/"))
        daemon.execute(event,self.out.append,(lambda v:v) if event["natural"] else None)

    def start(self):
        self.send("/维护 修改 更新提示语")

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
