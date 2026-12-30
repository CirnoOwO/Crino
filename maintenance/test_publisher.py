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


check_release = review.check_release
SAFE_REVIEW = dict.fromkeys(review.RELEASE_CHECKS,"safe")


TEST_SOURCE = "#[test]\nfn rejects_ambiguous_commands_from_groups() {\n}\n"
TEST_JSON = """#[cfg(test)]
mod tests {
    #[test]
    fn event() {
        let v = json!({"user_id":1,"group_id":3,"qq":"2"});
    }
}
"""


def fixture(value="'2'", key="user_id"):
    return ("def test_filter():\n"
            "    async def exercise():\n"
            f"        assert not check({{**row, {key!r}: {value}}})\n")


class PluginReview(unittest.TestCase):
    name = "plugins/cq/scheduler.py"
    path = "extensions/patches/cq/scheduler.py.patch"

    def plan(self, content, *, before="", name=None, denied=()):
        original = {name or self.name: before}
        return p.plan(original, original, {name or self.name: content}, denied)

    def test_only_structural_facts(self):
        source = fixture() + fixture("13", "group_id").splitlines(True)[-1]
        source += fixture('"7"', "qq").splitlines(True)[-1].rstrip()
        with patch.object(c, "ask", return_value={f"case_{i}": "false_positive" for i in range(1,4)}) as ask:
            diff = self.plan(source)[self.path][1]
        self.assertEqual(diff, p.plugin_patch(self.name, "", source))
        self.assertIn("No newline at end of file", diff)
        ask.assert_called_once()
        prompt = ask.call_args.args[0]
        self.assertEqual(prompt.count("Python test assertion"), 3)
        self.assertTrue(ask.call_args.kwargs["privacy_review"])
        for marker in ("exercise", "test_filter", "scheduler", "row,", "user_id", "group_id", "13", self.path):
            self.assertNotIn(marker, prompt)

    def test_no_similar_looking_values(self):
        with patch.object(c, "ask") as ask:
            for value in ("'123'", "1_2", "v", "str(2)", "2 + 1", "2.5", "True", "f'2'",
                          "'2x'", "'2' '3'", r"'\x32'", "'２'", "'2' * 3", "'2' + suffix"):
                with self.subTest(value=value):
                    self.assertRaises(p.Blocked, self.plan, fixture(value))
            for key in ("account", "owner_qq", "token", "customer_user_id"):
                self.assertRaises(p.Blocked, self.plan, fixture(key=key))
            for source in (fixture().replace("test_filter", "filter"),
                           fixture().replace("assert not", "return"),
                           fixture().replace("assert not", "assert True,"),
                           fixture().replace("assert not", "# assert not"),
                           fixture().replace("assert not", "assert not ("),
                           fixture().replace("check(", "check(  # "),
                           "'''\n" + fixture() + "'''\n",
                           "note = 'split\u2028lines'\n" + fixture(),
                           fixture().replace("assert not", "assert not\n"),
                           fixture().replace("'2'", "'2'\u200b")):
                self.assertRaises(p.Blocked, self.plan, source)
            self.assertRaises(p.Blocked, self.plan, fixture(), name="plugins/cq/main.html")
            self.assertRaises(p.Blocked, self.plan, fixture(), name="extensions/plugins.py")
            self.assertRaises(p.Blocked, self.plan, fixture(), denied=["exercise"])
            self.assertRaises(p.Blocked, self.plan, fixture()*65)
            ask.assert_not_called()

    def test_hunks_and_deletions(self):
        before = "first = 1\n# unchanged private marker\n" + fixture().rsplit("        assert",1)[0] + "        pass\n"
        after = "first = 2\n# unchanged private marker\n" + fixture()
        with patch.object(c, "ask", return_value={"case_1":"false_positive"}) as ask:
            diff = self.plan(after, before=before, denied=["private marker"])[self.path][1]
            self.assertNotIn("private marker", diff)
            self.assertEqual(diff.count("@@ "), 2)
            ask.assert_called_once()
            ask.reset_mock()
            # The removed test line would disclose original server-only code.
            self.assertRaises(p.Blocked, self.plan, before, before=after)
            # An identical line outside the assertion must not inherit its proof.
            self.assertRaises(p.Blocked, self.plan, after + "\ndef run():\n" + fixture().splitlines(True)[-1])
            ask.assert_not_called()

    def test_review_is_all_or_nothing(self):
        before = {self.name:"", "src/test.rs":"", "plugins/sk/api.py":""}
        both = before | {self.name:fixture(), "src/test.rs":TEST_SOURCE}
        with patch.object(c, "ask", return_value={"case_1":"false_positive","case_2":"uncertain"}) as ask:
            self.assertRaises(p.Blocked, p.plan, before, before, both | {"plugins/sk/api.py":fixture("'123'")}, [])
            ask.assert_not_called()
            with self.assertRaises(p.Blocked) as err:
                p.plan(before, before, both, [])
            self.assertIn("src/test.rs 第 2 行", str(err.exception))
            self.assertNotIn(self.path, str(err.exception))
            self.assertIn("无法确认", str(err.exception))
            self.assertNotIn("user_id", str(err.exception))
            ask.assert_called_once()
            ask.return_value = {"case_2":"false_positive","case_1":"sensitive"}
            with self.assertRaises(p.Blocked) as err:
                p.plan(before, before, both, [])
            self.assertIn(self.path + " 第 6 行", str(err.exception))
            self.assertIn("判为敏感", str(err.exception))
            ask.return_value = {"case_1":"false_positive","case_2":"false_positive"}
            self.assertEqual(set(p.plan(before, before, both, [])), {self.path, "src/test.rs"})

    def test_bad_reply_has_no_location(self):
        with patch.object(c,"ask") as ask:
            for answer in ({}, {"case_1":"invalid"}, {"case_1":["false_positive"]}):
                ask.return_value = answer
                with self.assertRaises(p.Blocked) as err:
                    self.plan(fixture())
                self.assertIn("格式异常", str(err.exception))
                self.assertNotIn(self.path, str(err.exception))
            ask.side_effect = TimeoutError("private")
            with self.assertRaises(p.Blocked) as err:
                self.plan(fixture())
            self.assertIn("调用失败", str(err.exception))
            self.assertNotIn("private", str(err.exception))
            self.assertNotIn(self.path, str(err.exception))

    def test_preview_source_positions(self):
        before = {self.name: "pass\n"}
        with tempfile.TemporaryDirectory() as folder, patch.object(p,"ROOT",Path(folder)), \
                patch.object(c,"APP",Path(folder)), patch.object(c, "ask") as ask:
            p.preflight(before, {self.name:fixture()})
            with self.assertRaises(p.Blocked) as err:
                p.preflight(before, {self.name:fixture("'123'")})
            self.assertIn(self.name+" 第 3 行", str(err.exception))
            self.assertRaises(p.Blocked, p.preflight, {"extensions/plugins.py":""},
                              {"extensions/plugins.py":fixture()})
            ask.assert_not_called()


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
        # Zeroes exercise long and separated digits without representing a subscriber.
        digits = "0" * 11
        for sample in ["group_id = 41", "owner_qq = [99]", "u@sample.invalid",
                       "密码：示例", "token = 'example'", "sk-"+"x"*30, 'session_id="x"',
                       "http://localhost/example", digits, " ".join(digits),
                       "群号 " + "０" * 6, "q\u200bq", "private-name", "key="+"a"*60]:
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


def pin_cirno(root, **update):
    binding = root / "cirno-github.json"
    c.save(binding, {"login": "ice-fixture", "id": 9, **update})
    binding.chmod(0o600)
    return binding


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
        # Seed only this disposable remote. The production transport requires
        # a single new child of an existing public parent.
        subprocess.run(["git","-C",root/"remote","fetch","-q",root/"git",self.start+":"+p.REF],check=True)
        self.delivery = self.enterContext(patch.object(review,"check_release",return_value=True))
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

    def test_review_actual_public_diff(self):
        self.delivery.side_effect = check_release
        with patch.object(c,"ask",return_value=SAFE_REVIEW) as model:
            self.assertIn("已同步",c.publish_active())
            model.assert_called_once()
            prompt = model.call_args.args[0]
            self.assertIn("fn main() { return; }",prompt)
            self.assertIn("extensions/patches/cq/main.py.patch",prompt)
            self.assertNotIn("unchanged",prompt)
            self.assertNotIn("noreply",prompt)
            self.assertTrue(model.call_args.kwargs["privacy_review"])
            self.assertFalse(model.call_args.kwargs["web"])
            self.assertNotEqual(self.start,self.repo.fetch())
            self.assertEqual(p.publish(self.state),self.repo.fetch()[:12])
            model.assert_called_once()

    def test_veto_stops_sync(self):
        self.delivery.side_effect = check_release
        change = {"src/main.rs": (self.old["src/main.rs"],self.new["src/main.rs"])}
        for response in (None, {}, dict(SAFE_REVIEW,extra="safe"), dict(SAFE_REVIEW,identity="sensitive"),
                         dict(SAFE_REVIEW,data_flow="uncertain"), dict(SAFE_REVIEW,identity=True),TimeoutError()):
            with self.subTest(response=response),patch.object(c,"ask",side_effect=[response]) as model:
                self.assertRaises(p.Blocked,self.repo.publish,change)
                model.assert_called_once()
                self.assertEqual(self.repo.fetch(),self.start)
        with patch.object(c,"ask",return_value=dict(SAFE_REVIEW,private_material="sensitive")):
            result = c.publish_active()
            self.assertIn("未确认",result)
            self.assertIn("私有内容存在风险",result)
            self.assertEqual(self.repo.fetch(),self.start)
            self.assertFalse(c.read(c.STATE)["publication"]["done"])

    def test_filter_before_release(self):
        for path,content in (("docs/note.md","private-fixture"),("src/entry.rs","9"*9),
                             ("private/config.toml","test"),(".env","test"),("sample.bin","\0")):
            with self.subTest(path=path):
                self.assertRaises(p.Blocked,self.repo.publish,{path:(None,content)})
                self.delivery.assert_not_called()
                self.assertEqual(self.repo.fetch(),self.start)
        rows=p.review_rows("demo.txt","private-fixture\n","replaced\n",["private-fixture"])
        self.assertIn(c.HIDDEN,str(rows))
        self.assertNotIn("private-fixture",str(rows))

    def test_policy_change_after_model(self):
        def changed(rows):
            p.private_literals.return_value = ["changed"]
            return True
        self.delivery.side_effect=changed
        change = {"src/main.rs": (self.old["src/main.rs"],self.new["src/main.rs"])}
        self.assertRaises(p.Blocked,self.repo.publish,change)
        self.assertEqual(self.repo.fetch(),self.start)

    def test_check_all_parts(self):
        rows=[("notes",i,"+","雪"*40+str(i)) for i in range(6)]
        with patch.object(review,"RELEASE_WINDOW",120),patch.object(c,"ask",return_value=SAFE_REVIEW) as ask:
            self.assertTrue(check_release(rows))
            self.assertGreater(ask.call_count,1)
            for row in rows:
                self.assertTrue(any(row[-1] in call.args[0] for call in ask.call_args_list))
            ask.side_effect=[SAFE_REVIEW,dict(SAFE_REVIEW,identity="uncertain")]
            self.assertRaisesRegex(review.ReviewFailure,"身份资料无法确认",check_release,rows)
            self.assertFalse(check_release([]))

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

    def test_maintenance_credit_survives_retry_and_preserves_transport(self):
        pin_cirno(self.root)
        original = self.repo.env.copy()
        self.state["publication"].update(via="maintenance", base="initial")
        c.save(c.STATE, self.state)
        with patch.object(self.repo, "push", side_effect=p.Blocked("offline")):
            self.assertIn("未确认", c.publish_active())
        self.assertEqual(self.repo.fetch(), self.start)
        self.assertIn("已同步", c.command(c.read(c.STATE), "/维护 同步", print))
        head = self.repo.fetch()
        self.assertEqual(self.git("show", "-s", "--format=%an%n%ae", head).splitlines(),
                         ["Cirno", "9+ice-fixture@users.noreply.github.com"])
        self.assertEqual(self.git("show", "-s", "--format=%cn%n%ce", head),
                         self.git("show", "-s", "--format=%cn%n%ce", self.start))
        self.assertNotIn("Co-authored-by", self.git("show", "-s", "--format=%B", head))
        self.assertEqual(self.repo.env, original)
        self.assertEqual(p.publish(self.state), head[:12])
        self.assertEqual(self.repo.fetch(), head)
        self.assertEqual(self.git("rev-parse", head+"^").strip(), self.start)

    def test_manual_credit_is_explicit_and_per_commit(self):
        change = {"src/main.rs": (self.old["src/main.rs"], self.new["src/main.rs"])}
        self.assertRaises(p.Blocked, self.repo.publish, change, coauthor=True)
        pin_cirno(self.root)
        self.assertRaises(p.Blocked, self.repo.publish, change, maintenance=True)
        self.assertRaises(p.Blocked, self.repo.publish, change, coauthor="yes")
        head = self.repo.publish(change, coauthor=True)
        self.assertEqual(self.git("show", "-s", "--format=%(trailers:key=Co-authored-by)", head).strip(),
                         "Co-authored-by: Cirno <9+ice-fixture@users.noreply.github.com>")
        self.assertEqual(self.repo.publish(change, coauthor=True), head)
        other = self.repo.publish({"src/main.rs": tuple(reversed(change["src/main.rs"]))})
        self.assertNotIn("Co-authored-by", self.git("show", "-s", "--format=%B", other))
        for rev in (head, other):
            self.assertEqual(self.git("show", "-s", "--format=%an%n%ae%n%cn%n%ce", rev),
                             self.git("show", "-s", "--format=%an%n%ae%n%cn%n%ce", self.start))

    def test_no_retroactive_credit_or_message_injection(self):
        pin_cirno(self.root)
        self.state["publication"]["summary"] = "via=maintenance"
        c.save(c.STATE, self.state)
        self.assertIn("已同步", c.publish_active())
        self.assertEqual(self.git("show", "-s", "--format=%ae", self.repo.fetch()),
                         self.git("show", "-s", "--format=%ae", self.start))

    def test_new_maintenance_without_binding_keeps_project_author(self):
        self.state["publication"].update(via="maintenance", base="initial")
        c.save(c.STATE, self.state)
        self.assertIn("已同步", c.publish_active())
        self.assertEqual(self.git("show", "-s", "--format=%an%n%ae", self.repo.fetch()),
                         self.git("show", "-s", "--format=%an%n%ae", self.start))

    def test_invalid_pin_only_blocks_attributed_commit(self):
        self.state["publication"].update(via="maintenance", base="initial")
        c.save(c.STATE, self.state)
        pin_cirno(self.root, login="bad/fixture")
        msg = c.publish_active()
        self.assertIn("署名配置", msg)
        self.assertNotIn("bad/fixture", msg)
        self.assertFalse(c.read(c.STATE)["publication"]["done"])
        self.assertEqual(self.start, self.repo.fetch())
        pin_cirno(self.root)
        self.assertIn("已同步", c.publish_active())
        self.assertEqual(self.git("show", "-s", "--format=%ae", self.repo.fetch()).strip(),
                         p.cirno_author())

    def test_binding_rejects_unsafe_data_and_paths(self):
        for kw in ({"id":True},{"id":0},{"id":"9"},{"login":"a--b"},{"login":"-ice"},
                   {"login":"ice-"},{"login":"x"*40},{"login":"ice\nTrailer: example"},
                   {"login":"ice@"},{"login":"雪"},{"email":"extra"}):
            pin_cirno(self.root, **kw)
            self.assertRaises(p.Blocked, p.cirno_author)
        path = pin_cirno(self.root)
        path.chmod(0o640)
        self.assertRaises(p.Blocked, p.cirno_author)
        path.chmod(0o600)
        private = self.root / "other"
        path.replace(private)
        path.symlink_to(private)
        self.assertRaises(p.Blocked, p.cirno_author)
        path.unlink()
        path.hardlink_to(private)
        self.assertRaises(p.Blocked, p.cirno_author)
        path.unlink()
        path.write_text("{")
        path.chmod(0o600)
        self.assertRaises(p.Blocked, p.cirno_author)
        self.assertEqual(self.repo.fetch(), self.start)

    def test_changed_binding_stops_publication(self):
        pin_cirno(self.root)
        files = {"src/main.rs": (self.old["src/main.rs"], self.new["src/main.rs"])}
        def changed(*_):
            pin_cirno(self.root, id=8)
        with self.assertRaisesRegex(p.Blocked, "已变化"):
            self.repo.publish(files, coauthor=True, before_push=changed)
        self.assertEqual(self.start, self.repo.fetch())

    def test_conflict(self):
        newer=self.repo.publish({"src/main.rs":(self.old["src/main.rs"],"independent change\n")})
        self.assertIn("未覆盖",c.publish_active())
        self.assertEqual(self.repo.fetch(),newer)

    def test_cumulative_patch_retry(self):
        key = "plugins/cq/main.py"
        self.new[key] = self.old[key] + fixture()
        (c.RELEASES/self.version/key).write_text(self.new[key])
        self.state["publication"]["hash"] = c.digest(self.new)
        c.save(c.STATE, self.state)
        with patch.object(c, "ask", side_effect=TimeoutError()) as ask:
            p.preflight(self.old, self.new)
            ask.assert_not_called()
            self.assertIn("模型复核", c.publish_active())
            self.assertEqual(self.start, self.repo.fetch())
            ask.side_effect = None
            ask.return_value = {"case_1":"false_positive"}
            self.assertIn("已同步", c.publish_active())
            self.assertEqual(ask.call_count, 2)
            head = self.repo.fetch()
            path = "extensions/patches/cq/main.py.patch"
            diff = self.git("show", head+":"+path)
            self.assertEqual(diff, p.plugin_patch(key, self.old[key], self.new[key]))
            self.assertNotIn("unchanged", diff)
            self.assertEqual(self.git("ls-tree", "-r", head, "plugins"), "")
            p.preflight(self.new, self.old)
            self.assertNotEqual(self.repo.publish(p.plan(self.old,self.new,self.old,[])), head)
            self.assertEqual(self.git("diff", self.start, self.repo.fetch()), "")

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
        pin_cirno(self.root)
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
                self.assertEqual(c.read(c.STATE)["publication"]["via"], "maintenance")
                self.assertEqual(self.git("show", "-s", "--format=%ae", self.repo.fetch()).strip(),
                                 p.cirno_author())
                self.assertNotEqual(self.start,self.repo.fetch())


if __name__=="__main__":
    unittest.main()
