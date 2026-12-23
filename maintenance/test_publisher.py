"""Exercise a real, temporary Git remote without GitHub, QQ, or production data."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import publisher as p


class Privacy(unittest.TestCase):
    def test_block_location_only(self):
        name = "src/main.rs"
        old = {name:"first\n"}
        sentinel = "42"*5
        with self.assertRaises(p.Blocked) as caught:
            p.plan(old,old,{name:"first\nsecond\n"+sentinel+"\n"},[])
        msg = str(caught.exception)
        self.assertIn("src/main.rs 第 3 行",msg)
        self.assertNotIn(sentinel,msg)
        state = dict(status="部署成功",publication=dict(done=False,message=msg))
        self.assertNotIn("重试",c.deployment_status(state))

    def test_private_inputs(self):
        for sample in ["group_id = 100" + "001", "owner_qq = [99]", "u@sample.invalid",
                       "密码：示例", "token = 'example'", "sk-"+"x"*30, 'session_id="x"',
                       "http://localhost/example", "139" + "1234" + "5678",
                       "群号 １２３４５６", "q\u200bq", "private-name", "key="+"a"*60]:
            with self.subTest(case=sample[:2]):
                self.assertRaises(p.Blocked,p.scan,sample,["private-name"])
        p.scan('print("查询历史记录")\n',[])

    def test_no_config_export(self):
        for name in ["private/maintenance.toml","state.json","plugins/cq/metadata.yaml",
                     "maintenance/controller.py","src/../main.rs","extensions/migrate.py"]:
            old={name:"old"}
            self.assertRaises(p.Blocked,p.plan,old,old,{name:"new"},[])
        self.assertRaises(p.Blocked,p.plan,{},{},{"src/new.rs":"new"},[])

    def test_only_patch_for_import(self):
        name="plugins/cq/main.py"
        old={name:"unchanged confidential\nold\n"}
        new={name:"unchanged confidential\nnew\n"}
        diff=p.plan(old,old,new,["confidential"])["extensions/patches/cq/main.py.patch"][1]
        self.assertNotIn("confidential",diff)
        self.assertIn("-old\n+new\n",diff)
        self.assertRaises(p.Blocked,p.plan,old,old,{name:"secret = 'x'\n"},[])


class Sync(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=root=Path(tmp.name)
        for obj,kwargs in [(p,dict(ROOT=root,REMOTE=str(root/"remote"))),
                           (c,dict(RELEASES=root/"releases",STATE=root/"state.json",
                                   JOURNAL=root/"rollback.json",COMPOSE=root/"compose.yaml"))]:
            ctx=patch.multiple(obj,**kwargs)
            ctx.start()
            self.addCleanup(ctx.stop)
        ctx=patch.object(p,"private_literals",return_value=["private-fixture"])
        ctx.start()
        self.addCleanup(ctx.stop)
        self.repo=p.Repository(root/"index")
        self.repo.env["GIT_ALLOW_PROTOCOL"]="file"
        ctx=patch.object(p,"Repository",return_value=self.repo)
        ctx.start()
        self.addCleanup(ctx.stop)
        for dest in ("git","remote"):
            subprocess.run(["git","init","-q","--bare",root/dest],check=True)
        self.git=self.repo.git
        self.old={"src/main.rs":"fn main() {}\n","extensions/plugins.py":"x = 0\n",
                  "plugins/cq/main.py":"unchanged\nold\n"}
        for name,content in self.old.items():
            if not name.startswith("plugins/"):
                blob=self.git("hash-object","-w","--stdin",data=content.encode()).strip()
                self.git("update-index","--add","--cacheinfo","100644",blob,name)
        self.start=self.git("commit-tree",self.git("write-tree").strip(),"-m","base").strip()
        self.repo.push(self.start)
        self.version="abcdef"*2
        self.new={"src/main.rs":"fn main() { return; }\n","extensions/plugins.py":"x = 1\n",
                  "plugins/cq/main.py":"unchanged\nnew\n"}
        for version,files in [("initial",self.old),(self.version,self.new)]:
            for name,content in files.items():
                file=c.RELEASES/version/name
                file.parent.mkdir(parents=True,exist_ok=True)
                file.write_text(content)
        c.save(root/"cursor.json",dict(version="initial",initial=c.digest(self.old),hash=c.digest(self.old)))
        self.state=dict(active=self.version,seen=[],status="部署成功",publication=dict(
            version=self.version,hash=c.digest(self.new),message="GitHub 等待同步",done=False))
        c.save(c.STATE,self.state)

    def test_push_and_retry(self):
        with patch.object(self.repo,"push",side_effect=p.Blocked("模拟网络失败")):
            self.assertIn("未确认",c.publish_active())
        self.assertEqual(self.start,self.repo.fetch())
        self.assertIn("已同步",c.command(c.read(c.STATE),"/维护 同步",print))
        head=self.repo.fetch()
        self.assertNotEqual(head,self.start)
        self.assertEqual(self.git("show",head+":extensions/plugins.py"),"x = 1\n")
        diff=self.git("show",head+":extensions/patches/cq/main.py.patch")
        self.assertNotIn("unchanged",diff)
        self.assertEqual(self.git("ls-tree","-r",head,"plugins"),"")
        self.assertEqual(self.git("show","-s","--format=%ae",head).strip(),"noreply@cirno.invalid")
        self.assertEqual(p.publish(self.state),head[:12])
        self.assertEqual(self.repo.fetch(),head)
        # Reverting private plugin changes removes only the cumulative patch.
        files=p.plan(self.old,self.new,self.old,[])
        reverted=self.repo.publish(files)
        self.assertEqual(self.git("diff",self.start,reverted),"")

    def test_conflict(self):
        newer=self.repo.publish({"src/main.rs":(self.old["src/main.rs"],"independent change\n")})
        self.assertIn("未覆盖",c.publish_active())
        self.assertEqual(self.repo.fetch(),newer)

    def test_tamper_and_privacy(self):
        self.new["src/main.rs"]="private-fixture\n"
        (c.RELEASES/self.version/"src/main.rs").write_text(self.new["src/main.rs"])
        self.assertIn("不一致",c.publish_active())
        self.state["publication"]["hash"]=c.digest(self.new)
        c.save(c.STATE,self.state)
        self.assertIn("隐私检查",c.publish_active())
        self.assertEqual(self.start,self.repo.fetch())

    def test_failed_and_successful_deployment(self):
        c.COMPOSE.write_text("fixture")
        pending=dict(id=self.version,expires=time.time()+600,hash=c.digest(self.new),image="test",
                     image_id="checked",production="unchanged",rust=True,plugin=True)
        state=dict(active="initial",pending=pending,seen=[])
        with patch.object(c,"production",return_value="unchanged"), patch.object(c,"health"), \
             patch.object(c,"inspect",return_value="checked"), patch.object(c,"run",return_value="checked"), \
             patch.object(c,"render",return_value="new"):
            with patch.object(c,"switch",side_effect=[c.Failure("test failure"),None]):
                c.deploy(state)
                self.assertEqual(c.read(c.STATE)["active"],"initial")
                self.assertEqual(self.start,self.repo.fetch())
                self.assertRaises(c.Failure,c.publish_active)
            with patch.object(c,"switch"):
                c.deploy(state)
                self.assertFalse(c.JOURNAL.exists())
                self.assertTrue(c.read(c.STATE)["publication"]["done"])
                self.assertNotEqual(self.start,self.repo.fetch())


if __name__=="__main__":
    unittest.main()
