"""Offline owner, intent, scoped proposal and separate deployment checks."""
import json
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import listener
import daemon
import dialogue as d
from test_maintenance import group_message, message


class Dialogue(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        state=root/"state.json"
        (root/"base/src").mkdir(parents=True)
        (root/"base/src/main.rs").write_text("old")
        for ctx in [patch.multiple(c,ROOT=root,APP=root,RELEASES=root,STATE=state,JOURNAL=root/"rollback.json"),
                    patch.multiple(daemon,STATE=state,JOURNAL=root/"rollback.json"),
                    patch.object(c,"production",return_value="live"),patch.object(c,"verify",return_value=("img","id"))]:
            ctx.start()
            self.addCleanup(ctx.stop)
        c.save(state,dict(active="base",seen=[],status="空闲"))
        self.router=d.Decisions(55)
        self.index=0
        self.replies=[]
        self.ask=self.mock(d,"classify",dict(intent="propose",plan="给电费插件加七天趋势。"))
        self.generate=self.mock(c,"generate",({"src/main.rs":"new"},"diff-text","完成"))
        self.deploy=self.mock(c,"deploy",None)

    def mock(self,obj,name,result):
        ctx=patch.object(obj,name,return_value=result)
        self.addCleanup(ctx.stop)
        return ctx.start()

    def send(self,text,group=55):
        self.index+=1
        msg=group_message(text) if group else message()|dict(message=[dict(type="text",data=dict(text=text))])
        req=listener.request(msg|dict(message_id=self.index),11,22,105,55,natural=True)
        self.assertTrue(req["natural"])
        daemon.execute(req,self.replies.append,self.router.begin(req))
        return self.router.claimed((group or 0,self.index))

    def test_authority(self):
        e=group_message("给机器人改一下帮助菜单")
        for bad in [e|dict(message=e["message"][1:]),e|dict(user_id=33,sender=dict(user_id=33)),
                    e|dict(group_id=99),e|dict(sub_type="anonymous"),group_message(mention="all"),
                    group_message(mention=88),e|dict(message=[dict(type="reply")]+e["message"]),
                    e|dict(post_type="message_sent"),message()|dict(sub_type="group")]:
            self.assertIsNone(listener.request(bad,11,22,105,55,natural=True))
        self.assertIsNone(listener.request(e,11,22,105,55))
        self.assertTrue(listener.request(e,11,22,105,55,True)["natural"])

    def test_two_confirmations(self):
        self.assertTrue(self.send("帮我给电费插件加个趋势图"))
        self.generate.assert_not_called()
        self.assertTrue(self.send("同意"))
        self.generate.assert_called_once()
        code=c.read(c.STATE)["pending"]["code"]
        self.assertTrue(self.send("同意"))
        self.assertTrue(self.send("确认部署 0000000000" if code!="0000000000" else "确认部署 1111111111"))
        self.assertTrue(self.send("确认部署 "+code,None))
        self.deploy.assert_not_called()
        self.assertTrue(self.send("查看差异 1"))
        self.assertIn("diff-text",self.replies[-1])
        self.assertTrue(self.send("确认部署 "+code))
        self.assertTrue(self.send("确认部署 "+code))
        self.deploy.assert_called_once()
        self.ask.assert_called_once()

    def test_amendment(self):
        self.send("给电费加个图表",None)
        self.ask.return_value=dict(intent="revise",plan="电费图表改为两周")
        self.send("改成最近两周",None)
        self.assertIn("给电费加个图表",self.generate.call_args.args[1])
        self.assertIn("改成最近两周",self.generate.call_args.args[1])
        self.deploy.assert_not_called()
        self.assertTrue(self.send("取消维护",None))
        self.assertNotIn("pending",c.read(c.STATE))

    def test_clarification(self):
        self.ask.return_value=dict(intent="clarify",plan="想调整哪一项？")
        self.send("帮我改一下机器人")
        self.send("同意")
        self.ask.return_value=dict(intent="revise",plan="增加图表")
        self.send("电费增加图表")
        self.send("改成两周可以吗？")
        self.send("先不要开始，再加上均值")
        self.generate.assert_not_called()
        self.send("取消维护")
        self.assertNotIn("draft",c.read(c.STATE))

    def test_expired_and_cross_chat(self):
        self.send("增加图表")
        self.ask.return_value=dict(intent="chat",plan="")
        self.assertFalse(self.send("同意",None))
        state=c.read(c.STATE)
        state["draft"]["expires"]=0
        c.save(c.STATE,state)
        self.send("同意")
        self.assertNotIn("draft",c.read(c.STATE))
        self.generate.assert_not_called()

    def test_normal_and_plugin(self):
        self.ask.return_value=dict(intent="chat",plan="")
        self.assertFalse(self.send("帮我解释一下相对论"))
        for line in ("早呀","你好","电费","网易云状态","森空岛签到","电费 历史 7","电费绑定 示例","skdlogin 示例"):
            self.assertFalse(self.send(line,None))
        self.ask.assert_called_once()
        self.assertEqual([],self.replies)
        self.assertEqual([],c.read(c.STATE)["seen"])

    def test_model_cannot_grant_consent(self):
        self.send("给电费加图表")
        self.ask.return_value=dict(intent="deploy",plan="同意")
        self.send("只聊聊部署")
        self.ask.side_effect=TimeoutError()
        self.send("修改意见等一等")
        self.generate.assert_not_called()
        self.deploy.assert_not_called()

    def test_unix_decision_is_read_only(self):
        (c.APP/"private").mkdir()
        (c.APP/"private/maintenance.toml").write_text("natural = true\ngroup_id = 55\n")
        routing=d.start()
        for mid,taken in [(40,True),(41,False)]:
            req=dict(group_id=55,id=mid)
            finish=routing.begin(req)
            self.assertIsNone(routing.begin(req))
            finish(taken)
            with socket.socket(socket.AF_UNIX) as sock:
                sock.settimeout(3)
                sock.connect(str(c.ROOT/"route/decision.sock"))
                sock.sendall(f"55 {mid}\n".encode())
                self.assertEqual(sock.recv(1),b"1" if taken else b"0")
        self.assertFalse(routing.claimed((99,40)))
        self.assertEqual(c.read(c.STATE)["seen"],[])


if __name__=="__main__":
    unittest.main()
