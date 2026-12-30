import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch, AsyncMock

import controller as c
import daemon
import listener


def message():
    return dict(post_type="message", message_type="private", sub_type="friend",
                self_id=22, user_id=11, sender=dict(user_id=11), time=100,
                message_id=1, message=[dict(type="text",data=dict(text="/维护 状态"))])


def group_message(text="/维护 状态", mention="22"):
    parts = [dict(type="at",data=dict(qq=mention)),dict(type="text",data=dict(text=" "+text))]
    return message() | dict(message_type="group",sub_type="normal",group_id=55,message=parts)


class Maintenance(unittest.TestCase):
    def test_memory_outside_maintenance(self):
        for text in ["查看记忆", "请记住我的偏好", "删除记忆 #2", "开启群共享记忆！", "查看群记忆", "忘记咖啡"]:
            self.assertIsNone(listener.request(group_message(text),11,22,105,55,True))
        for text in ["记住了吗？", "请修改群记忆功能"]:
            self.assertIsNotNone(listener.request(group_message(text),11,22,105,55,True))

    def test_profiles_outside_maintenance(self):
        for t in ["查看画像","更正画像 称呼 小雪","删除画像","画像帮助","/9 我的画像"]:
            e=group_message(t)
            self.assertIsNone(listener.request(e,11,22,105,55,True))
            e["message"].insert(0,dict(type="reply",data=dict(id="3")))
            self.assertIsNone(listener.request(e,11,22,105,55,True))
        self.assertTrue(listener.request(group_message("请改进人物画像系统"),11,22,105,55,True))

    def test_owner_group_gate(self):
        e=group_message()
        self.assertEqual(listener.request(e,11,22,105,55),dict(id=1,group_id=55,text="/维护 状态"))
        self.assertTrue(listener.request(group_message(mention=22),11,22,105,55))
        self.assertIsNone(listener.request(e,11,22,105))
        self.assertIsNone(listener.request(e,11,22,105,56))
        self.assertNotIn("group_id",listener.request(message(),11,22,105,55))
        for invalid in [group_message(mention="all"), group_message(mention=44),
                        e|dict(user_id=33,sender=dict(user_id=33)), e|dict(sender=dict(user_id=44)),
                        e|dict(anonymous={"name":"x"}), e|dict(sub_type="notice"),
                        e|dict(post_type="message_sent"), e|dict(message=e["message"][1:]),
                        e|dict(message=[dict(type="text",data=dict(text="提到 @琪露诺 /维护"))]),
                        e|dict(message=e["message"] + [dict(type="at",data=dict(qq="44"))]),
                        e|dict(message=[dict(type="reply")] + e["message"])]:
            self.assertIsNone(listener.request(invalid,11,22,105,55))

    def test_local_policy(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/"maintenance.toml"
            self.assertIsNone(listener.allowed_group(path))
            for raw in ("0","-1","true",'"55"'):
                path.write_text("group_id = "+raw)
                self.assertIsNone(listener.allowed_group(path))
            path.write_text("group_id = 55")
            self.assertEqual(listener.allowed_group(path),55)

    def test_group_review(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            statefile=root/"state.json"
            (root/"base/src").mkdir(parents=True)
            (root/"base/src/main.rs").write_text("old")
            c.save(statefile,dict(active="base",seen=[],status="空闲"))
            with patch.object(c,"author_check",return_value=None), \
                 patch.multiple(c, STATE=statefile,ROOT=root,RELEASES=root), patch.object(daemon,"STATE",statefile), patch.object(c,"production",return_value="live"), patch.object(c,"generate",return_value=({"src/main.rs":"new"},"diff-text","摘要")), patch.object(c,"verify",return_value=("image","id")), patch.object(c,"deploy") as deploy:
                out=[]
                def send(mid,cmd):
                    req=listener.request(group_message("/维护 "+cmd)|dict(message_id=mid),11,22,105,55)
                    daemon.execute(req,out.append)
                daemon.execute(dict(id=1,text="/维护 修改 私聊任务"),out.append)
                private=c.read(statefile)["pending"]["code"]
                for mid,cmd in enumerate(["状态","差异 1","确认 "+private,"取消"],1):
                    send(mid,cmd)
                    self.assertIn("原会话",out[-1])
                    self.assertNotIn(private,out[-1])
                    self.assertNotIn("diff-text",out[-1])
                deploy.assert_not_called()
                daemon.execute(dict(id=2,text="/维护 取消"),out.append)
                send(5,"修改 群任务")
                p=c.read(statefile)["pending"]
                self.assertEqual(p["group_id"],55)
                self.assertIn(p["code"],out[-1])
                send(6,"状态")
                self.assertIn(p["code"],out[-1])
                send(7,"差异 1")
                self.assertIn("diff-text",out[-1])
                send(8,"确认 bad")
                deploy.assert_not_called()
                send(9,"确认 "+p["code"])
                send(10,"确认 "+p["code"])
                deploy.assert_called_once()
                send(11,"修改 新任务")
                send(12,"取消")
                self.assertNotIn("pending",c.read(statefile))


    def test_gate(self):
        self.assertEqual(listener.request(message(),11,22,105)["text"], "/维护 状态")
        for change in [dict(message_type="group"), dict(group_id=55), dict(user_id=33),
                       dict(sub_type="group"), dict(post_type="message_sent"), dict(time=3),
                       dict(self_id=11), dict(sender=dict(user_id=44)), dict(message="raw"),
                       dict(message=[dict(type="reply")] + message()["message"])]:
            self.assertIsNone(listener.request(message() | change,11,22,105))

    def test_boundaries(self):
        for name in ["/etc/passwd", "../plugins/nc/main.py", "maintenance/controller.py",
                     "deploy/smoke.py", "private/cirno.toml", "plugins/cq/../../foo.py", "Cargo.toml"]:
            with self.assertRaises(c.Failure):
                c.check_edits({name:"old"},[dict(file=name,before="old",after="new")])
        self.assertRaises(c.Failure,c.check_edits,{"src/main.rs":"a a"},
                          [dict(file="src/main.rs",before="a",after="b")])

    def test_review(self):
        with tempfile.TemporaryDirectory() as root:
            statefile=Path(root)/"state.json"
            with patch.multiple(c, STATE=statefile,ROOT=Path(root),RELEASES=Path(root)), \
                 patch.object(daemon,"STATE",statefile), patch.object(c,"production",return_value="live"), \
                 patch.object(c,"generate",return_value=({"src/main.rs":"new"},"diff","摘要")) as gen, \
                 patch.object(c,"author_check",return_value=None), \
                 patch.object(c,"verify",return_value=("image","id")), patch.object(c,"deploy") as deploy:
                (Path(root)/"base/src").mkdir(parents=True)
                (Path(root)/"base/src/main.rs").write_text("old")
                c.save(statefile,dict(active="base",seen=[],status="空闲"))
                out=[]
                def send(mid,text):
                    daemon.execute(dict(id=mid,text="/维护 "+text),out.append)
                send(1,"修改 测试")
                self.assertEqual(gen.call_args.args[1],"测试")
                p=c.read(statefile)["pending"]
                send(2,"差异 1")
                self.assertIn("diff",out[-1])
                send(3,"确认 wrong")
                send(4,"确认 "+p["code"]+" extra")
                deploy.assert_not_called()
                send(5,"确认 "+p["code"])
                send(5,"确认 "+p["code"])
                send(6,"确认 "+p["code"])
                deploy.assert_called_once()
                send(7,"修改 测试")
                state=c.read(statefile)
                state["pending"]["expires"]=1
                c.save(statefile,state)
                send(8,"确认 "+state["pending"]["code"])
                self.assertNotIn("pending",c.read(statefile))
                send(9,"修改 测试")
                send(10,"取消")
                self.assertNotIn("pending",c.read(statefile))
                deploy.assert_called_once()
                with patch.object(c,"verify",side_effect=c.Failure("测试未通过")):
                    send(11,"修改 测试")
                    self.assertNotIn("pending",c.read(statefile))
                    deploy.assert_called_once()

    def test_changed_artifact(self):
        with tempfile.TemporaryDirectory() as root, patch.object(c,"RELEASES",Path(root)), \
                patch.object(c,"production",return_value="live"), patch.object(c,"switch") as switch:
            pending=dict(id="base",hash="before",expires=time.time()+60,production="live")
            (Path(root)/"base").mkdir()
            (Path(root)/"base/injected").write_text("change")
            self.assertRaises(c.Failure,c.deploy,{"pending":pending})
            switch.assert_not_called()

    def test_plugin_paths(self):
        doc="  cirno:\n    image: local/cirno:0.4-maint\n  plugins:\n      - ./addons/runtime:/runtime:ro\n      - ./addons/code:/plugins:ro"
        p=dict(rust=False,plugin=True,id="abcdef")
        doc=c.render(c.render(doc,p),p | dict(id="deadbeef"))
        self.assertEqual(doc.count("deadbeef"),2)
        self.assertNotIn("abcdef",doc)


class Bridge(unittest.IsolatedAsyncioTestCase):
    async def test_only_allowed_group_destination(self):
        ws=AsyncMock()
        ws.recv.return_value=json.dumps(dict(echo="maint-login",retcode=0,data=dict(user_id=22)))
        incoming=asyncio.StreamReader()
        for item in [dict(group_id=56,text="reject"),dict(group_id=55,text="差异和确认码"),"私聊回复"]:
            incoming.feed_data(json.dumps(item).encode()+b"\n")
        incoming.feed_eof()
        async def events():
            for e in [group_message()|dict(group_id=56),group_message(),message()]:
                yield json.dumps(e)
            await asyncio.sleep(.02)
        ws.__aiter__.side_effect=events
        output=[]
        with patch("listener.time.time",return_value=101):
            await listener.serve(ws,11,incoming,55,emit=output.append)
        items=output
        self.assertEqual([ev.get("group_id") for ev in items[1:]], [55,None])
        sent=[json.loads(call.args[0]) for call in ws.send.await_args_list]
        self.assertEqual([i["action"] for i in sent],["get_login_info","send_group_msg","send_private_msg"])
        self.assertEqual(sent[1]["params"]["group_id"],55)
        self.assertEqual(sent[1]["params"]["message"][0]["data"]["text"],"差异和确认码")
        self.assertEqual(sent[2]["params"]["user_id"],11)

    async def test_only_owner(self):
        ws=AsyncMock()
        ws.recv.return_value=json.dumps(dict(echo="maint-login",retcode=0,data=dict(user_id=22)))
        incoming=asyncio.StreamReader()
        incoming.feed_data(json.dumps("确认回复").encode()+b"\n")
        incoming.feed_eof()
        async def events():
            for e in [message()|dict(message_type="group"),message()|dict(user_id=42),message()]:
                yield json.dumps(e)
            await asyncio.sleep(.02)
        ws.__aiter__.side_effect=events
        output=[]
        with patch("listener.time.time",return_value=101):
            await listener.serve(ws,11,incoming,emit=output.append)
        self.assertEqual(len(output),2)
        sent=[json.loads(call.args[0]) for call in ws.send.await_args_list]
        self.assertEqual([i["action"] for i in sent],["get_login_info","send_private_msg"])
        self.assertEqual(sent[1]["params"]["user_id"],11)


if __name__=="__main__":
    unittest.main()
