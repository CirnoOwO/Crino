import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import persona
import publisher as pub


class Persona(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.path = root/"private/persona"
        self.path.mkdir(parents=True)
        self.before = {"SOUL.md":"private old line\n", "SOUL_LIGHT.md":"light\n"}
        self.after = {"SOUL.md":"new public text\n","SOUL_LIGHT.md":"new light\n"}
        for f,v in self.before.items():
            (self.path/f).write_text(v)
        self.state = dict(active="base",seen=[],publication=dict(done=True,message="previous"))
        for ctx in (patch.multiple(c,APP=root,STATE=root/"state.json",JOURNAL=root/"rollback.json"),
                    patch.object(c,"production",return_value="stable"),
                    patch.object(persona,"source",return_value=("head",self.after)),
                    patch.object(persona,"verify")):
            ctx.start()
            self.addCleanup(ctx.stop)
        c.save(c.STATE,self.state)

    def request(self,group=55):
        result=c.command(self.state,"/维护 同步人设",lambda msg:None,group=group)
        self.assertIn("确认部署",result)
        self.assertEqual(persona.local(),self.before)
        self.assertNotIn("private old",c.STATE.read_text())
        self.assertIn("new public text",self.state["pending"]["diff"])
        return "/维护 确认 "+self.state["pending"]["code"]

    def test_confirm_only_once_in_same_chat(self):
        cmd=self.request()
        def send(text,group):
            return c.command(c.read(c.STATE),text,lambda msg:None,group=group)
        for group in (None,56):
            self.assertIn("原会话",send(cmd,group))
            self.assertNotIn("new public text",send("/维护 差异 1",group))
        self.assertRaises(c.Failure,send,cmd+"x",55)
        self.assertEqual(persona.local(),self.before)
        with patch.object(c,"publish_active") as push:
            self.assertIn("人设同步成功",send(cmd,55))
            push.assert_not_called()
        self.assertRaises(c.Failure,send,cmd,55)
        self.assertEqual(persona.local(),self.after)
        self.assertEqual(c.read(c.STATE)["active"],"base")
        self.assertEqual(c.read(c.STATE)["publication"],self.state["publication"])
        self.assertFalse(c.JOURNAL.exists())

    def test_no_changes(self):
        persona.source.return_value=("head",self.before)
        self.assertIn("一致",persona.prepare(self.state,None))
        self.assertNotIn("pending",self.state)

    def test_drift_blocks(self):
        self.request()
        for candidate in [("changed",self.after),("head",self.before)]:
            persona.source.return_value=candidate
            self.assertRaises(c.Failure,c.deploy,self.state)
        persona.source.return_value=("head",self.after)
        (self.path/"SOUL.md").write_text("manual edit")
        self.assertRaises(c.Failure,c.deploy,self.state)
        self.assertEqual(persona.local()["SOUL.md"],"manual edit")

    def test_rollback_after_failed_verification(self):
        cmd=self.request()
        persona.verify.side_effect=[None,c.Failure("health"),None]
        self.assertIn("已恢复",c.command(self.state,cmd,lambda msg:None,group=55))
        self.assertEqual(persona.local(),self.before)
        self.assertFalse(c.JOURNAL.exists())
        self.assertNotIn("pending",c.read(c.STATE))

    def test_recover_interrupted_install(self):
        c.save(c.JOURNAL,self.state|dict(old_persona=self.before))
        (self.path/"SOUL.md").write_text("partial")
        c.recover()
        self.assertEqual(persona.local(),self.before)
        self.assertFalse(c.JOURNAL.exists())

    def test_no_link(self):
        path=self.path/"SOUL.md"
        path.rename(self.path/"backup")
        path.symlink_to(self.path/"backup")
        self.assertRaises(c.Failure,persona.local)


class Source(unittest.TestCase):
    def test_common_persona_requests(self):
        import dialogue
        with patch.object(c,"ask",return_value=dict(intent="chat",plan="")):
            for text in ["同步一下 GitHub 上的最新人设", "帮我同步我刚修改的琪露诺人设文件", "更新人设", "拉取本仓库人设"]:
                self.assertEqual(dialogue.classify(text,None)["intent"],"persona")
            for text in ["能同步人设吗","不要同步人设","同步人设到别的仓库","更新人设插件"]:
                self.assertEqual(dialogue.classify(text,None)["intent"],"chat")

    def test_fixed_files_only(self):
        with tempfile.TemporaryDirectory() as root, patch.object(pub,"ROOT",Path(root)), \
             patch.object(pub,"private_literals",return_value=["privatevalue"]),patch.object(pub,"Repository") as cls:
            repo=cls.return_value
            repo.fetch.return_value="head"
            def read(command,*args):
                if command=="ls-tree":
                    return "100644 blob abc\t"+args[-1]
                return "8" if args[0]=="-s" else "safe text"
            repo.git.side_effect=read
            self.assertEqual(set(persona.source()[1]),set(persona.FILES))
            for response in [["120000 blob abc\texamples/SOUL.example.md"],
                             ["100644 blob abc\texamples/SOUL.example.md","999"+"99"],
                             ["100644 blob abc\texamples/SOUL.example.md","12","privatevalue"]]:
                repo.git.side_effect=response
                self.assertRaises((c.Failure,pub.Blocked),persona.source)
            repo.push.assert_not_called()

    def test_research_is_separate(self):
        calls=[]
        def answer(prompt,**kwargs):
            calls.append((prompt,kwargs.get("web",False)))
            if len(calls)==1:
                return dict(notes="public info",blocked=False)
            if len(calls)==2:
                return dict(edits=[],reads=[dict(file="src/main.rs",first=1,last=1)])
            return dict(panel=dict(mode="internal",keys=[]),
                edits=[dict(file="src/main.rs",before="local only",after="edited")],summary="ok")
        with patch.object(c,"ask",side_effect=answer):
            c.generate({"src/main.rs":"local only"},"查最新公开接口并调整插件")
        self.assertEqual([web for _,web in calls],[True,False,False])
        self.assertNotIn("src/main.rs",calls[0][0])
        self.assertNotIn("local only",calls[0][0])
        self.assertIn("public info",calls[1][0])

    def test_skip_sensitive_or_unavailable(self):
        with patch.object(c,"ask",return_value=dict(notes="",blocked=True)) as ask:
            self.assertRaises(c.Failure,c.research,"请修改密码")
            ask.assert_not_called()
            self.assertRaises(c.Failure,c.research,"请打开公开链接")
