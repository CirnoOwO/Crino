"""Exercise a real, temporary Git remote without GitHub, QQ, or production data."""
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import publisher as p
import privacy_review as review


TEST_SOURCE = "#[test]\nfn rejects_ambiguous_commands_from_groups() {\n}\n"
TEST_JSON = """#[cfg(test)]
mod tests {
    #[test]
    fn event() {
        let v = json!({"user_id":1,"group_id":3,"qq":"2"});
    }
}
"""


class Review(unittest.TestCase):
    def test_review_model(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"ROOT",Path(tmp)), \
                patch.object(c,"container",return_value='{"case_1":"false_positive"}') as cli:
            self.assertTrue(review.approve(["Rust test declaration"]))
            args=cli.call_args.args
            self.assertEqual(args[args.index("--model")+1],"gpt-6.3-astra")
            self.assertEqual(args[args.index("--effort")+1],"medium")
            self.assertEqual(args[args.index("--web-search")+1],"disabled")
            self.assertEqual(cli.call_args.kwargs["timeout"],60)
            self.assertRaises(c.Failure,c.ask,"test",privacy_review=True,web=True,output=c.schema())
            self.assertRaises(c.Failure,c.ask,"test",privacy_review=True)
            cli.assert_called_once()

    def check(self,source,denied=()):
        old={"src/example.rs":""}
        return p.plan(old,old,{"src/example.rs":source},denied)

    def test_structural_facts_only(self):
        marker="unrelated source content"
        source=TEST_SOURCE+TEST_JSON+"// "+marker+"\n"
        source+='let obj = json!({"group_id":gid,"user_id":self.owner});\n'
        source+=review.FINGERPRINT+"\n"+review.WEEK+" => week = Window::parse(window, at),\n"
        source+="\n".join(review.DECLARATIONS)+"\n"
        with patch.object(c,"ask",return_value={f"case_{n}":"false_positive" for n in range(1,13)}) as ask:
            self.assertEqual(self.check(source)["src/example.rs"][1],source)
        ask.assert_called_once()
        prompt=ask.call_args.args[0]
        for value in (marker,TEST_SOURCE.splitlines()[1],"gid","self.owner","user_id","src/example.rs",
                      "QQ_QUOTA_ACCOUNT",review.WEEK,"json!","#[cfg"):
            self.assertNotIn(value,prompt)
        self.assertIs(ask.call_args.kwargs["web"],False)
        self.assertFalse(ask.call_args.kwargs["output"]["additionalProperties"])

    def test_event_fields(self):
        source='let v = json!({"user_id":event.user_id,"group_id":event.group_id});\n'
        with patch.object(c,"ask",return_value={"case_1":"false_positive","case_2":"false_positive"}) as ask:
            self.check(source)
            self.assertNotIn("event.",ask.call_args.args[0])
            ask.reset_mock()
            for bad in ("event.user_id_other","event.user_id + 1","12"*4):
                self.assertRaises(p.Blocked,self.check,source.replace("event.user_id",bad))
            ask.assert_not_called()

    def test_cooldown_name(self):
        name="_".join(("cooldown","and","duplicate","events","are","group","scoped"))
        source="#[test]\nfn "+name+"() {\n}\n"
        with patch.object(c,"ask",return_value={"case_1":"false_positive"}) as ask:
            self.check(source)
            ask.assert_called_once()
            self.assertNotIn(name,ask.call_args.args[0])
            ask.reset_mock()
            self.assertRaises(p.Blocked,self.check,source.replace("events","opaque"))
            self.assertRaises(p.Blocked,self.check,source+'msg.push_at("'+"42"*3+'");')
            ask.assert_not_called()

    def test_mixed_batch_never_leaves_host(self):
        old={"src/a.rs":"","src/z.rs":""}
        with patch.object(c,"ask") as ask:
            for bad in ['"qq":'+"12"*4,'group_id = 45','let account = "example";',
                        '"user_id":"uid"', 'let token = "'+'x'*16+'";','密码：示例',
                        'QQ：'+"２"*8,"u"+"@sample.invalid","test\u200bvalue","name-on-deny-list",
                        "确认部署 "+"ab"*5,'家庭地址：示例','"42" + "42" + "42"',
                        "let url = "+"https"+"://sample.invalid;",'/* 私有测试 */\x00']:
                with self.subTest(case=bad[:3]):
                    self.assertRaises(p.Blocked,p.plan,old,old,{"src/a.rs":TEST_SOURCE,
                                      "src/z.rs":bad},["name-on-deny-list"])
            self.assertRaises(p.Blocked,self.check,TEST_SOURCE,["ambiguous"])
            self.assertRaises(p.Blocked,self.check,TEST_JSON,["user_id"])
            self.assertRaises(p.Blocked,self.check,TEST_SOURCE+"// token = '"+'x'*16+"'")
            ask.assert_not_called()

    def test_unsafe_lookalikes(self):
        with patch.object(c,"ask") as ask:
            for value in [TEST_SOURCE.replace("#[test]","// #[test]"),
                          TEST_SOURCE.replace("rejects","mysteryvalue"),
                          TEST_SOURCE.replace("rejects","rejects1"),
                          TEST_JSON.replace("#[cfg(test)]",""),
                          TEST_JSON.replace('"2"','"123"'),
                          TEST_JSON.replace('"2"','"2a"'),
                          TEST_JSON.replace('"2"', '2_1'),
                          '"user_id":uid_other,', '"user_id":uid.to_string(),',
                          'let owner = '+review.WEEK+';',
                          review.FINGERPRINT.replace("encoded","user"),
                          'let test = "'+"a"*42+'";']:
                self.assertRaises(p.Blocked,self.check,value)
            self.assertRaises(p.Blocked,p.scan,TEST_SOURCE,[])
            self.assertRaises(p.Blocked,p.plan,{"extensions/plugins.py":""},{"extensions/plugins.py":""},
                              {"extensions/plugins.py":TEST_SOURCE},[])
            ask.assert_not_called()

    def test_incomplete_or_unsafe_verdicts(self):
        with patch.object(c,"ask") as ask:
            for value in [None,True,[],{},{"case_1":"false_positive"},
                          {"case_1":"false_positive","case_2":"uncertain"},
                          {"case_1":"sensitive","case_2":"false_positive"},
                          {"case_1":"false_positive","case_2":"false_positive","extra":"false_positive"}]:
                ask.return_value=value
                self.assertRaises(p.Blocked,self.check,TEST_SOURCE*2)
            ask.side_effect=TimeoutError("private diagnostic")
            with self.assertRaises(p.Blocked) as caught:
                self.check(TEST_SOURCE)
            self.assertIn("模型复核",str(caught.exception))
            self.assertNotIn("private diagnostic",str(caught.exception))
            self.assertNotIn("rejects",str(caught.exception))

    def test_clean_source_needs_no_model(self):
        with patch.object(c,"ask") as ask:
            self.check("fn run() {}\n")
            ask.assert_not_called()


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

    def prepare_review(self):
        self.new["src/main.rs"]=TEST_SOURCE
        (c.RELEASES/self.version/"src/main.rs").write_text(TEST_SOURCE)
        self.state["publication"]["hash"]=c.digest(self.new)
        c.save(c.STATE,self.state)

    def test_review_retry_with_real_git(self):
        self.prepare_review()
        with patch.object(c,"ask",return_value={"case_1":"uncertain"}) as ask:
            self.assertIn("模型复核",c.publish_active())
            self.assertEqual(self.repo.fetch(),self.start)
            self.assertFalse(c.read(c.STATE)["publication"]["done"])
            ask.return_value={"case_1":"false_positive"}
            self.assertIn("已同步",c.publish_active())
            self.assertEqual(ask.call_count,2)
        self.assertEqual(self.git("show",self.repo.fetch()+":src/main.rs"),TEST_SOURCE)
        self.assertTrue(c.read(c.STATE)["publication"]["done"])

    def test_recheck_after_model(self):
        self.prepare_review()
        def changed(*args,**kwargs):
            (c.RELEASES/self.version/"src/main.rs").write_text("different")
            return {"case_1":"false_positive"}
        with patch.object(c,"ask",side_effect=changed):
            self.assertIn("不一致",c.publish_active())
        self.assertEqual(self.repo.fetch(),self.start)

    def test_review_cannot_replace_new_release(self):
        self.prepare_review()
        def changed(*args,**kwargs):
            c.save(c.STATE,dict(active="next",publication=None))
            return {"case_1":"false_positive"}
        with patch.object(c,"ask",side_effect=changed):
            self.assertRaises(c.Failure,c.publish_active)
        self.assertEqual(self.repo.fetch(),self.start)
        self.assertEqual(c.read(c.STATE)["active"],"next")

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
