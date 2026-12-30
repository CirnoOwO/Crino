"""Synthetic maintenance events and an actual disposable Git remote. Never uses the live feed."""
import hashlib
import json
from pathlib import Path
import tempfile
import time
import unittest
from urllib.parse import urlunsplit
from unittest.mock import patch

import controller as c
import feed
import listener
import publisher as p
import test_publisher
import workshop as w


COPY = dict(label="雪球跑哪儿去了", text="咱把雪球抛出去，接住它的居然还是自己（")
OK = dict(privacy="safe", facts="supported", focus="primary", scope="correct")


class Privacy(unittest.TestCase):
    def test_credit_excerpts_hide_values(self):
        for header in ("Co-authored-by:", "Signed-off-by:", "Authored-by:"):
            prefix = r'message += f"\n\n' + header
            line = prefix + ' SnowFixture <{author}>"'
            self.assertEqual(w.public_excerpt(line, []), prefix)
            self.assertFalse(w.public_excerpt(line, ["snowfixture"]))
        for line in ('return f"{number}+{login}@users.noreply.github.com"',
                     'env.update(GIT_AUTHOR_NAME=label)', 'env["GIT_COMMITTER_EMAIL"] = value'):
            self.assertFalse(w.public_excerpt(line, []))
        self.assertEqual(w.public_excerpt("if coauthor:", []), "if coauthor:")

    def test_credit_names_still_vetoed(self):
        safe = dict(label="代码发布支持共同署名", text="可以为这次提交单独加上共同作者。")
        brief = dict(primary=["代码发布"], changes=[], support=[], segmented=False)
        self.assertTrue(w.checked_copy(safe, []))
        with patch.object(c, "ask") as model:
            for copy in (dict(safe, text="给雪团样例署名。"),
                         dict(safe, label="署名给雪团", text="样例参与了维护。")):
                self.assertEqual(w.review_copy(copy,brief,["雪团样例"],w.audit.Trail(),lambda:True), "rewrite")
            model.assert_not_called()
            model.return_value = dict(OK, privacy="body_identity")
            self.assertEqual(w.review_copy(safe,brief,[],w.audit.Trail(),lambda:True), "rewrite")
            model.assert_called_once()

    def test_evidence_does_not_sample_continuations_of_credentials(self):
        old="password =\n"+repr("first-sample")+"\nflag = False\n"
        new="password =\n"+repr("next-sample")+"\nflag = True\n"
        self.assertEqual(w.evidence_delta("sample.py",old,new),
                         {"-":{"flag = False":1},"+":{"flag = True":1}})

    def test_delta_excludes_moves(self):
        delta=w.delta("a\nb\nkeep\nold\n","b\na\nkeep\nnew\n")
        self.assertEqual(delta,{"+":{"new":1},"-":{"old":1}})

    def test_strict_text_only(self):
        example = urlunsplit(("https", "example.invalid", "", "", ""))
        self.assertTrue(w.checked_copy(COPY, []))
        self.assertTrue(w.checked_copy(dict(label="琪露诺会听啦",text="现在 QQ 语音也能听了！"), []))
        for text in ("", " QQ", "新的私密称呼", "这次私密 称呼",
                     "一个数字５", "甲\n乙", "甲\u200b乙", "图 <b>呀", "试试表情😀",
                     "abcdefg", "字"*161, 2, False):
            with self.subTest(text=text):
                self.assertFalse(w.checked_copy(dict(COPY,text=text), ["私密称呼"]))
        for text in ("写在这里 "+example,"是 @ 别人","本次延时调整到 25 秒","新增 Web 端入口"):
            self.assertTrue(w.checked_copy(dict(COPY,text=text), []))
        self.assertFalse(w.checked_copy(dict(COPY,extra="unknown"), []))
        self.assertTrue(w.checked_copy(dict(label="延时调整",text="每隔一百二十秒更新一次。"), []))
        self.assertFalse(w.checked_copy(dict(label="小小私密",text="称呼不能写"), ["私密称呼"]))

    def test_feature_terms_need_context(self):
        brief = dict(primary=["机器人核心"], changes=[], support=[], segmented=False)
        for term in ("截图","密码","账号","日志","名片","服务器","昵称","邮箱"):
            draft = dict(label=term+"处理",text="调整了"+term+"的显示方式。")
            with self.subTest(term=term),patch.object(c,"ask",return_value=OK) as review:
                self.assertEqual(w.review_copy(draft,brief,[],w.audit.Trail(),lambda:True),"maintenance")
                review.assert_called_once()
                self.assertTrue(review.call_args.kwargs["privacy_review"])
                self.assertEqual(json.loads(review.call_args.args[0].removeprefix(w.REVIEW))["draft"],draft)
                review.return_value = dict(OK,privacy="body_identity")
                self.assertEqual(w.review_copy(draft,brief,[],w.audit.Trail(),lambda:True),"rewrite")
        with patch.object(c,"ask",return_value=dict(OK,privacy="body_identity")) as model:
            unsafe = dict(label="结果截图里的昵称",text="叫雪团。")
            self.assertEqual(w.review_copy(unsafe,brief,[],w.audit.Trail(),lambda:True),"rewrite")
            model.assert_called_once()
            self.assertIn(unsafe["text"],model.call_args.args[0])
            self.assertEqual(w.public_excerpt("昵称叫雪团",[]),"昵称叫雪团")
            self.assertFalse(w.public_excerpt("截图里的雪团",["雪团"]))
            self.assertFalse(w.public_excerpt("bearer "+"x"*16,[]))

    def test_numbers_and_account_statements_need_a_review(self):
        brief=dict(primary=["提示"],changes=[],support=[],segmented=False)
        for text in ("账号是可选项。","最多显示一百二十条。","名片叫法可以调整。"):
            draft=dict(COPY,text=text)
            with patch.object(c,"ask",return_value=OK) as model:
                self.assertEqual(w.review_copy(draft,brief,[],w.audit.Trail(),lambda:True),"maintenance")
                self.assertIn(text,model.call_args.args[0])
                model.return_value=dict(OK,privacy="uncertain")
                self.assertEqual(w.review_copy(draft,brief,[],w.audit.Trail(),lambda:True),"rewrite")

    def test_context_not_literal_words(self):
        brief = dict(primary=[w.NOTES],support=[],segmented=False,changes=[])
        draft = dict(label="发稿前核实依据",text="先核对昵称是否会被暴露。")
        with patch.object(c,"ask",return_value=OK) as model:
            result=w.review_copy(draft,brief,[],w.audit.Trail(),lambda:True)
            self.assertEqual(result,"maintenance")
            self.assertIn("scope_hint",model.call_args.args[0])

    def test_isolated_writer_cli(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"ROOT",Path(tmp)), \
                patch.object(c,"container",return_value=json.dumps(COPY)) as cli:
            self.assertEqual(c.ask("only additions",output=w.DRAFT,workshop=True), COPY)
            args = cli.call_args.args
            self.assertIn("--ephemeral",args)
            self.assertIn("--no-subagents",args)
            self.assertIn("--no-read-memories",args)
            self.assertIn("shell_tool",args)
            self.assertIn("unified_exec",args)
            self.assertIn("apps",args)
            self.assertEqual(args[args.index("--effort")+1],"low")
            self.assertEqual(args[args.index("--web-search")+1],"disabled")
            self.assertIsNone(cli.call_args.kwargs["follow"])
            self.assertRaises(c.Failure,c.ask,"unsafe",output=w.DRAFT,workshop=True,web=True)
            self.assertRaises(c.Failure,c.ask,"unsafe",output=w.DRAFT,workshop=True,thread=object())
            cli.assert_called_once()

    def test_anonymous_visibility_no_redirect(self):
        ident = "a"*40
        with patch.object(p,"destination",return_value="git/example/sample.git"), \
                patch.object(w.subprocess,"run") as run:
            response = run.return_value
            response.returncode = 0
            response.stdout = (ident+"\t"+p.REF+"\n").encode()
            self.assertTrue(w.public_commit(ident))
            argv=run.call_args.args[0]
            self.assertEqual(argv[-2:],["https://github.com/example/sample.git",p.REF])
            self.assertIn("http.followRedirects=false",argv)
            self.assertIn("credential.helper=",argv)
            env=run.call_args.kwargs["env"]
            self.assertEqual(env["GIT_ALLOW_PROTOCOL"],"https")
            self.assertEqual(env["GIT_TERMINAL_PROMPT"],"0")
            self.assertNotIn("GIT_SSH_COMMAND",env)
            response.returncode = 1
            self.assertFalse(w.public_commit(ident))
            response.returncode = 0
            response.stdout = b"not-the-commit"
            self.assertFalse(w.public_commit(ident))

    def test_feedback_preserves_persona_and_no_draft(self):
        state = dict(status="部署成功",publication=dict(message="GitHub main 已同步", done=True,
                                                  note=dict(status="private")))
        text = c.deployment_status(state)
        for teacher in (False,True):
            message = listener.maintenance_notice(text,teacher)
            self.assertTrue(message.startswith("⚙ "))
            self.assertEqual(message.count("⚙"),1)
            self.assertIn("老师" if teacher else "咱",message)
            self.assertIn(w.STATUS["private"],message)
        with tempfile.TemporaryDirectory() as tmp:
            web=feed.Feed(Path(tmp)/"feed")
            web.state(state)
            self.assertIn(w.STATUS["private"],web.data["events"][-1]["text"])


class Extraction(unittest.TestCase):
    def test_only_fixed_area_labels(self):
        self.assertEqual(w.area("access/portal.py"), w.PORTAL)
        self.assertEqual(w.area("access/theme.js"), w.STYLE)
        self.assertEqual(w.area("maintenance/workshop.py"), w.NOTES)
        for name in ("src/secretTopic/lib.rs","plugins/nc/secretTopic.py","access/secretTopic.js"):
            self.assertNotIn("secretTopic",w.area(name))
        self.assertEqual(w.area("plugins/cq/scheduler.py"),"电费插件")

    def test_order_independent_priority(self):
        def block(area):
            return dict(area=area,language="py",additions=["apply()"],removals=[])
        supporting=[block(w.STYLE),block(w.RELEASE)]
        for order in (supporting+[block(w.PORTAL)], [block(w.PORTAL)]+supporting):
            self.assertEqual(w.outline(order),dict(primary=[w.PORTAL],support=sorted([w.STYLE,w.RELEASE])))
        self.assertEqual(w.outline([block(w.STYLE)]),dict(primary=[w.STYLE],support=[]))
        self.assertEqual(w.outline([block(w.RELEASE)]),dict(primary=[w.RELEASE],support=[]))

    def test_main_evidence_required(self):
        parts=[dict(area=w.PORTAL,language="py",additions=["call()"*4000],removals=[]),
               dict(area=w.STYLE,language="css",additions=["color"],removals=[])]
        with patch.object(w,"condense",return_value=parts[-1:]):
            self.assertIsNone(w.prepare(parts,lambda:True))
        for section in w.sections(parts):
            for block in section:
                self.assertEqual(block["area"],w.STYLE if block["language"]=="css" else w.PORTAL)

    def test_icon_priority(self):
        html=dict(area=w.PANEL,language="html")
        tag='<link rel="icon" href="snow.svg">'
        icon=w.excerpt(html,{"+":[tag],"-":[]})
        self.assertEqual(icon["area"],w.ICON)
        mixed=w.excerpt(html,{"+":[tag,"<button>设置</button>"],"-":[]})
        self.assertEqual(mixed["area"],w.PANEL)
        self.assertEqual(w.outline([icon])["primary"],[w.ICON])
        notes=dict(area=w.NOTES,language="py",additions=["choose_feature()"],removals=[])
        brief=w.prepare([icon,notes],lambda:True)
        self.assertFalse(brief["segmented"])
        self.assertEqual(brief["primary"],[w.NOTES])
        self.assertEqual(brief["support"],[w.ICON])
        self.assertFalse(w.on_topic(dict(label="管理台换图标",text="现在有雪花了。"),brief))
        self.assertIsNone(w.prepare([icon],lambda:False))
        self.assertIsNone(w.prepare([],lambda:True))

    def test_notes_and_visitor_page(self):
        template=dict(label="手记先选题",text="工房手记会先看这回主要改了什么。")
        self.assertTrue(w.on_topic(template,dict(primary=[w.NOTES])))
        for dest in ("工房页面","工房的时间线","工房访客页","工房主题"):
            self.assertFalse(w.on_topic(dict(template,text=dest+"换了样式。"),dict(primary=[w.NOTES])))
        self.assertFalse(w.on_topic(template,dict(primary=[w.STYLE])))

    def test_exclude_inline_tests(self):
        old = 'fn live() { old(); }\n#[cfg(test)]\nmod tests {\n    mock_old();\n}\n'
        new = ('fn live() { new(); }\n#[cfg(test)]\nmod tests {\n    mock_new();\n}\n'
               '#[test]\nfn caption() {\n    mock_title();\n}\n'
               '#[tokio::test]\nasync fn probe() { synthetic(); }\nfn active() {}\n')
        self.assertEqual(w.evidence_delta("src/main.rs",old,new),
                         {"-":{"fn live() { old(); }":1},
                          "+":{"fn live() { new(); }":1,"fn active() {}":1}})
        self.assertEqual(w.evidence_delta("lib.rs",old,old.replace("mock_old","new_mock")), {"+":{}, "-":{}})
        self.assertEqual(w.evidence_delta("lib.rs","fn moved() {}","#[test]\nfn moved() {}"), {"+":{}, "-":{}})

    def test_recursive_selection(self):
        long_line = ("材" + '"' + "\t" + "\\") * 4000
        blocks = [dict(language="rs", additions=[long_line], removals=["old"])]+[
            dict(language="js", additions=[("花"*900)+chr(ord("一")+i)], removals=["gone"])
            for i in range(205)]
        parts=list(w.sections(blocks))
        self.assertGreater(len(parts),w.FAN_IN**2)
        self.assertTrue(all(len(w.encoded(x))<=w.PART for x in parts))
        self.assertEqual("".join(line for x in parts for b in x if b["language"]=="rs"
                                 for line in b["additions"]),long_line)
        captured=[]
        def select(text,**kwargs):
            self.assertIs(kwargs["output"],w.PICKS)
            self.assertTrue(kwargs["workshop"])
            group=json.loads(text.removeprefix(w.EXTRACT))
            self.assertLessEqual(len(group),w.FAN_IN)
            self.assertLess(len(text),w.WINDOW+1200)
            captured.extend(item["changes"] for item in group)
            return dict(keep=[len(group),1])
        with patch.object(c,"ask",side_effect=select):
            kept=w.condense(blocks,lambda:True)
        self.assertEqual(kept[-1],blocks[-1])
        self.assertIn(parts[0],captured)
        self.assertIn(parts[100],captured)
        self.assertLessEqual(len(w.encoded(kept)),w.WINDOW)
        self.assertTrue(all(block in [b for part in parts for b in part] for block in kept))

    def test_untrusted_selection(self):
        blocks=[dict(language="py", additions=["a"*1300], removals=[])]*16
        for bad in [None,[],{},dict(keep=[True]),dict(keep=[0]),dict(keep=[-1]),
                    dict(keep=[1,1]),dict(keep=[1,2,3,4]),dict(keep=[2.0]),
                    dict(keep=[100]),dict(keep=["outside"]),dict(keep=[1],text="injection")]:
            with self.subTest(selection=bad),patch.object(c,"ask",return_value=bad) as model:
                self.assertIsNone(w.condense(blocks,lambda:True))
                model.assert_called_once()
        with patch.object(c,"ask",return_value=dict(keep=[1])) as model:
            flag=iter([True,False])
            self.assertIsNone(w.condense(blocks,lambda:next(flag)))
            model.assert_called_once()
        with patch.object(c,"ask",return_value=dict(keep=[])):
            self.assertEqual(w.condense(blocks,lambda:True),[])


class Delivery(unittest.TestCase):
    # Use the same synthetic repository fixture without inheriting its test methods.
    def setUp(self):
        test_publisher.Sync.setUp(self)
        self.folder = self.root/"workshop-cirno"
        self.folder.mkdir(mode=0o700)
        self.cfg = self.root/"workshop.dir"
        self.cfg.write_text(str(self.folder))
        self.cfg.chmod(0o600)
        ctx = patch.object(c,"ROOT",self.root)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.switch = self.root/"route/acl/features.json"
        self.switch.parent.mkdir(parents=True)
        self.set_switch(True)
        self.state["publication"].update(w.begin("initial"))
        self.state["draft"] = dict(plan="private chat never in prompt",group=None,expires=time.time()+600)
        c.save(c.STATE, self.state)
        self.prompts = []
        def answer(prompt,**kwargs):
            self.assertTrue(c.read(c.STATE)["publication"]["done"])
            self.assertNotEqual(self.repo.fetch(),self.start)
            self.assertEqual(c.read(self.root/"cursor.json")["commit"],self.repo.fetch())
            self.prompts.append(prompt)
            return dict(COPY) if kwargs.get("workshop") else dict(OK)
        self.visible = self.enterContext(patch.object(w, "public_commit",return_value=True))
        self.ask = self.enterContext(patch.object(c,"ask",side_effect=answer))

    def set_switch(self,value):
        self.switch.write_text(json.dumps(dict(version=1, revision=1, defaults=dict(workshopNotes=value))))

    def files(self):
        return list(self.folder.glob("*.json"))

    def test_only_public_delta_after_ack(self):
        test_publisher.pin_cirno(self.root)
        self.state["publication"]["via"] = "maintenance"
        c.save(c.STATE, self.state)
        self.assertIn("已写入工房", c.publish_active())
        self.assertEqual(len(self.files()),1)
        sha = self.repo.fetch()
        self.assertEqual(self.git("show","-s","--format=%ae",sha).strip(),p.cirno_author())
        self.assertEqual(self.files()[0].name,sha+".json")
        self.assertEqual(c.read(self.files()[0]),dict(date=self.state["publication"]["note"]["date"],**COPY))
        self.assertEqual(self.files()[0].stat().st_mode & 0o077,0)
        self.assertEqual(len(self.prompts),2)
        for text in self.prompts:
            self.assertIn("return;",text)
            self.assertIn("new",text)
            for missing in ["private chat","unchanged","old",self.version,sha,self.root.as_posix(),
                            "src/main.rs","noreply","ice-fixture","diff --git","index ","plugins/cq"]:
                self.assertNotIn(missing,text)
        self.assertNotIn(COPY["text"], c.STATE.read_text())
        self.assertIn("已写入",c.command(c.read(c.STATE),"/维护 同步",print))
        self.assertEqual(c.read(c.STATE)["draft"],self.state["draft"])
        self.assertEqual(self.ask.call_count,2)
        self.assertEqual(len(self.files()),1)

    def test_unprovisioned_and_disabled(self):
        self.cfg.unlink()
        self.assertFalse(w.begin("initial"))
        self.cfg.write_text(str(self.folder))
        for disabled in (False,1,"true",None):
            self.set_switch(disabled)
            self.assertFalse(w.begin("initial"))
        self.switch.write_text("[]")
        self.assertFalse(w.begin("initial"))
        self.switch.unlink()
        self.assertFalse(w.begin("initial"))
        self.set_switch(False)
        self.assertIn("已关闭",c.publish_active())
        self.set_switch(True)
        self.assertIn("已关闭",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_never_backfill(self):
        del self.state["publication"]["note"]
        c.save(c.STATE,self.state)
        self.assertIn("已同步",c.publish_active())
        self.assertNotIn("手记",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_no_remote_ack_then_recover_same_commit(self):
        send=self.repo.push
        def lost(sha,**kwargs):
            send(sha,**kwargs)
            raise p.Blocked("模拟回执丢失")
        with patch.object(self.repo,"push",side_effect=lost):
            self.assertIn("未确认",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())
        remote = self.repo.fetch()
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(self.repo.fetch(),remote)
        self.assertEqual(len(self.files()),1)

    def test_no_candidate_no_story(self):
        for marker in ("pending","journal"):
            with self.subTest(marker=marker):
                if marker=="pending":
                    c.save(c.STATE,dict(self.state,pending={"id":"new"}))
                else:
                    c.save(c.STATE,self.state)
                    c.save(c.JOURNAL,{"recovery":True})
                self.assertRaises(c.Failure,c.publish_active)
        self.ask.assert_not_called()
        self.assertEqual(self.start,self.repo.fetch())
        self.assertFalse(self.files())

    def test_no_reuse_of_someone_elses_commit(self):
        self.repo.publish(p.plan(self.old,self.old,self.new,[]))
        self.assertIn("没有可单独公开",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_public_visibility_gates_model(self):
        self.visible.return_value = False
        self.assertIn("手记未确认",c.publish_active())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])
        self.ask.assert_not_called()
        self.visible.return_value = True
        with patch.object(p,"publish",side_effect=AssertionError("second push")):
            self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(self.files()),1)

    def test_old_source_must_still_match(self):
        (c.RELEASES/"initial"/"src/main.rs").write_text("changed after testing")
        self.assertIn("同步未确认",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_source_changed_after_push(self):
        self.visible.return_value=False
        self.assertIn("手记未确认",c.publish_active())
        (c.RELEASES/"initial"/"src/main.rs").write_text("changed after push")
        self.visible.return_value=True
        self.assertIn("手记未确认",c.publish_active())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_visibility_changes_during_review(self):
        self.visible.side_effect=[True,False]
        self.assertIn("手记未确认",c.publish_active())
        self.assertEqual(self.ask.call_count,2)
        self.assertFalse(self.files())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])

    def test_receipt_storage_failure_does_not_abort_git(self):
        with patch.object(w, "remember",side_effect=OSError("test")):
            self.assertIn("没有可单独公开",c.publish_active())
        self.assertNotEqual(self.repo.fetch(), self.start)
        self.assertFalse(self.files())
        self.ask.assert_not_called()

    def test_ticket_setup_unavailable(self):
        with patch.object(w,"begin",side_effect=OSError("test")):
            self.assertEqual(c.workshop_ticket("initial"),{})
        self.ask.assert_not_called()

    def test_append_and_retry_keep_notes(self):
        old = self.folder/(self.start+".json")
        day = self.state["publication"]["note"]["date"]
        old.write_text(json.dumps(dict(date=day,label="冰船起航",text="湖面又结冰了。")))

        def fingerprint(path):
            info = path.stat()
            return info.st_ino, info.st_mtime_ns, path.read_bytes()

        original = fingerprint(old)
        self.assertIn("已写入工房", c.publish_active())
        sha = self.repo.fetch()
        latest = self.folder/(sha+".json")
        receipt = self.root/"note-receipt.json"
        self.assertEqual(fingerprint(old), original)
        self.assertEqual(set(self.files()), {old, latest})
        before = {p:fingerprint(p) for p in (old, latest, receipt)}
        self.ask.reset_mock()
        for path in (old, latest):
            with self.assertRaises(FileExistsError):
                w.write_once(self.folder, path.stem, dict(date=day, **COPY))
        self.assertEqual(w.produce(c.read(c.STATE)["publication"]), "posted")
        self.assertIn("已写入", c.command(c.read(c.STATE), "/维护 同步", print))
        self.ask.assert_not_called()
        self.assertEqual({p:fingerprint(p) for p in before}, before)
        self.assertEqual(set(self.folder.iterdir()), {old, latest, self.marker(latest), self.marker(latest).with_suffix(".review")})
        self.assertEqual(self.marker(latest).read_bytes(), b"maintenance")

    @staticmethod
    def marker(path):
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return path.with_suffix("."+digest+".kind")

    def classify(self, writer, reviewer, expected):
        self.ask.side_effect=[dict(COPY,kind=writer),dict(OK,kind=reviewer)]
        self.assertIn("已写入工房", c.publish_active())
        self.assertEqual(self.ask.call_count, 2)
        note, = self.files()
        self.assertEqual(set(c.read(note)), {"date","label","text"})
        marker = self.marker(note)
        self.assertEqual(marker.read_text(), expected)
        proof = marker.with_suffix(".review")
        self.assertEqual(proof.read_text(),"context-v1:"+expected)
        self.assertEqual(proof.stat().st_mode & 0o077,0)
        self.assertEqual(marker.stat().st_mode & 0o077, 0)
        for call in self.ask.call_args_list:
            schema = call.kwargs["output"]
            self.assertIn("kind", schema["required"])
            self.assertCountEqual(schema["properties"]["kind"]["enum"], w.KINDS)
            self.assertFalse(schema["additionalProperties"])
            self.assertIn("工作", call.args[0])
        second = self.ask.call_args_list[1]
        self.assertTrue(second.kwargs["privacy_review"])
        self.assertIn(w.encoded(COPY), second.args[0])
        self.assertNotIn('"kind"', second.args[0])
        before = marker.stat()
        self.assertEqual(w.produce(c.read(c.STATE)["publication"]), "posted")
        self.assertEqual((marker.stat().st_ino,marker.stat().st_mtime_ns),(before.st_ino,before.st_mtime_ns))
        self.assertEqual(self.ask.call_count,2)

    def test_two_votes_promote(self):
        self.classify("milestone","milestone","milestone")

    def test_writer_alone_cannot_promote(self):
        self.classify("milestone","maintenance","maintenance")

    def test_reviewer_alone_cannot_promote(self):
        self.classify("maintenance","milestone","maintenance")

    def test_rewrite_uses_fresh_votes(self):
        self.ask.side_effect=[dict(COPY,kind="milestone"),dict(OK,privacy="private",kind="milestone"),
                              dict(COPY,kind="maintenance"),dict(OK,kind="milestone")]
        self.assertIn("已写入工房", c.publish_active())
        self.assertEqual(self.ask.call_count,4)
        self.assertEqual(self.marker(self.files()[0]).read_bytes(),b"maintenance")
        self.assertEqual(len(list(self.folder.iterdir())),3)

    def test_writer_extra_field_rejected(self):
        self.ask.side_effect=[dict(COPY,kind="milestone",extra="unexpected")]
        self.assertNotIn("已写入工房",c.publish_active())
        self.assertEqual(self.ask.call_count,1)
        self.assertFalse(list(self.folder.iterdir()))

    def test_refuse_unknown_kind(self):
        self.ask.side_effect=[dict(COPY,kind="milestone"),dict(OK,kind="unexpected")]
        self.assertIn("未通过审核格式检查",c.publish_active())
        self.assertFalse(list(self.folder.iterdir()))

    def test_review_stays_bound_to_new_original(self):
        copy=dict(label="账号是可选项",text="每隔一百二十秒刷新一次，超时后最多重试 3 次。")
        self.ask.side_effect=[copy,OK]
        self.assertIn("已写入工房",c.publish_active())
        note,=self.files()
        proof=self.marker(note).with_suffix(".review")
        self.assertEqual(proof.read_bytes(),b"context-v1:maintenance")
        old=proof.stat().st_mtime_ns
        self.assertIn("已写入工房",c.publish_active())
        self.assertEqual(proof.stat().st_mtime_ns,old)
        proof.unlink()
        self.assertIn("已写入工房",c.publish_active())
        self.assertFalse(proof.exists())
        with self.assertRaises(FileExistsError):
            w.write_once(self.folder,note.stem,c.read(note),reviewed=True)
        self.assertFalse(proof.exists())

    def test_review_conflict_never_overwrites(self):
        event=dict(date=self.state["publication"]["note"]["date"],**COPY)
        path=self.folder/(self.start+".json")
        with patch.object(w,"install_once",side_effect=[None,OSError("stop")]) as save:
            self.assertRaises(OSError,w.write_once,self.folder,self.start,event,reviewed=True)
        self.assertFalse(path.exists())
        proof,value=save.call_args_list[1].args
        self.assertEqual(value,b"context-v1:maintenance")
        proof.symlink_to(self.cfg)
        self.assertRaises(FileExistsError,w.write_once,self.folder,self.start,event,reviewed=True)
        self.assertFalse(path.exists())
        proof.unlink()
        proof.write_bytes(b"context-v1:milestone")
        self.assertRaises(FileExistsError,w.write_once,self.folder,self.start,event,reviewed=True)
        self.assertFalse(path.exists())
        proof.write_bytes(value)
        w.write_once(self.folder,self.start,event,reviewed=True)
        self.assertEqual(c.read(path),event)

    def test_marker_retry_and_conflict(self):
        event=dict(date=self.state["publication"]["note"]["date"], **COPY)
        path=self.folder/(self.start+".json")
        with patch.object(w,"install_once",side_effect=[None,OSError("stop")]) as save:
            self.assertRaises(OSError,w.write_once,self.folder,self.start,event,"milestone")
        self.assertFalse(path.exists())
        marker,value=save.call_args_list[0].args
        self.assertEqual(value,b"milestone")
        marker.symlink_to(self.cfg)
        self.assertRaises(FileExistsError,w.write_once,self.folder,self.start,event)
        marker.unlink()
        marker.write_bytes(value)
        self.assertRaises(FileExistsError,w.write_once,self.folder,self.start,event,"maintenance")
        self.assertFalse(path.exists())
        w.write_once(self.folder,self.start,event,"milestone")
        self.assertEqual(c.read(path),event)
        self.assertEqual(self.marker(path),marker)
        self.assertEqual(set(self.folder.iterdir()),{path,marker})
        self.assertRaises(ValueError,w.write_once,self.folder,self.start,event,"other")

    def test_validating_existing_file_never_overwrites(self):
        self.visible.return_value=False
        self.assertIn("手记未确认",c.publish_active())
        out=self.folder/(self.repo.fetch()+".json")
        out.write_text('{"text":"unreviewed"}')
        self.assertNotIn("已写入",c.publish_active())
        self.assertEqual(out.read_text(),'{"text":"unreviewed"}')
        self.ask.assert_not_called()

    def test_draft_rejected_before_review(self):
        p.private_literals.return_value=["测试保护词"]
        rejected=dict(COPY,label="截图里有测试保护词")
        self.ask.side_effect=[rejected,rejected]
        self.assertIn("未通过隐私",c.publish_active())
        self.assertIn("未通过隐私",c.publish_active())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])
        self.assertFalse(self.files())
        self.assertEqual(self.ask.call_count,2)
        self.assertNotIn(rejected["label"],str(self.ask.call_args_list))
        self.assertNotIn(rejected["label"],(self.root/"note-receipt.json").read_text())

    def test_uncertain_fact_or_privacy_is_terminal(self):
        self.ask.side_effect=[COPY,dict(OK,privacy="uncertain"),COPY,dict(OK,privacy="private")]
        self.assertIn("未通过隐私",c.publish_active())
        self.assertIn("未通过隐私",c.publish_active())
        self.assertEqual(self.ask.call_count,4)
        self.assertFalse(self.files())

    def test_author_again_from_public_evidence_only(self):
        p.private_literals.return_value=["雪团"]
        rejected=dict(COPY,label="名片叫雪团")
        self.ask.side_effect=[rejected,COPY,OK]
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(self.files()),1)
        self.assertEqual(c.read(self.files()[0])["label"],COPY["label"])
        first,second,review=self.ask.call_args_list
        self.assertEqual(first.args[0].removeprefix(w.WRITER),
                         second.args[0].removeprefix(w.WRITER+w.REWRITE))
        self.assertTrue(first.kwargs["workshop"] and second.kwargs["workshop"])
        self.assertTrue(review.kwargs["privacy_review"])
        for obj in (str(self.ask.call_args_list),c.STATE.read_text(),(self.root/"note-receipt.json").read_text()):
            self.assertNotIn(rejected["label"],obj)
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(self.ask.call_count,3)
        self.assertEqual(len(self.files()),1)

    def test_independent_rewrite_after_review_and_public_check(self):
        first=dict(label="被拒的文案",text="不要带到下一次。")
        self.ask.side_effect=[first,dict(OK,privacy="private"),COPY,OK]
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(self.visible.call_count,3)
        self.assertEqual(self.ask.call_count,4)
        self.assertNotIn(first["label"],str(self.ask.call_args_list[2:]))
        self.assertTrue(self.ask.call_args_list[3].kwargs["privacy_review"])
        self.assertEqual(c.read(self.files()[0])["text"],COPY["text"])

    def test_author_refusal_and_factual_veto_do_not_loop(self):
        self.ask.side_effect=[COPY,dict(OK,facts="unsupported")]
        self.assertIn("未通过事实核对",c.publish_active())
        self.assertEqual(self.ask.call_count,2)
        self.assertFalse(self.files())

    def test_do_not_regenerate_after_losing_public_visibility(self):
        self.ask.side_effect=[COPY,dict(OK,privacy="private")]
        self.visible.side_effect=[True,False]
        self.assertIn("手记未确认",c.publish_active())
        self.assertEqual(self.ask.call_count,2)
        self.assertFalse(self.files())
        self.visible.side_effect=[True,True]
        self.ask.side_effect=[COPY,OK]
        self.assertIn("已写入",c.publish_active())
        self.assertIn(w.REWRITE,self.ask.call_args_list[2].args[0])
        self.assertEqual(self.ask.call_count,4)
        self.assertEqual(len(self.files()),1)

    def test_rewrite_budget_survives_interruption(self):
        self.ask.side_effect=[COPY,dict(OK,privacy="private"),TimeoutError("private error")]
        self.assertIn("手记未确认",c.publish_active())
        self.assertIn("重写中断",c.publish_active())
        self.assertEqual(self.ask.call_count,3)
        self.assertFalse(self.files())

    def test_no_second_first_draft_after_reconnecting(self):
        p.private_literals.return_value=["雪团"]
        unsafe=dict(COPY,label="昵称叫雪团")
        self.ask.side_effect=[unsafe,unsafe,COPY,OK]
        self.visible.side_effect=[True,False,True,True]
        self.assertIn("手记未确认",c.publish_active())
        self.assertEqual(c.read(self.root/"note-receipt.json")["rewrite"],"pending")
        self.assertIn("未通过隐私",c.publish_active())
        self.assertIn("未通过隐私",c.publish_active())
        self.assertEqual(self.ask.call_count,2)
        self.assertNotIn(unsafe["label"],str(self.ask.call_args_list))
        self.assertFalse(self.files())

    def test_invalid_review_is_not_approval(self):
        self.ask.side_effect=[COPY,dict(OK,facts="unsupported",extra=True)]
        self.assertIn("未通过审核格式检查",c.publish_active())
        self.assertFalse(self.files())

    def test_incomplete_review_rejected(self):
        for obj in (dict(privacy="safe",facts="supported"),dict(OK,scope=True),dict(OK,focus="good"),
                    dict(OK,comment="safe"),dict(OK,scope=None),None):
            self.assertFalse(w.verdict_ok(obj))
        self.ask.side_effect=[COPY,dict(privacy="safe",facts="supported")]
        self.assertIn("未通过",c.publish_active())
        self.assertFalse(self.files())

    def test_rewrite_minor_draft(self):
        small=dict(label="顺手调了个颜色",text="按钮换成了蓝色。")
        self.ask.side_effect=[small,dict(OK,focus="minor"),COPY,OK]
        self.assertIn("已写入",c.publish_active())
        first,review,rewrite,review2=self.ask.call_args_list
        evidence=json.loads(first.args[0].removeprefix(w.WRITER))
        self.assertTrue(evidence["primary"])
        self.assertEqual(json.loads(review.args[0].removeprefix(w.REVIEW)),dict(evidence,draft=small))
        self.assertEqual(json.loads(rewrite.args[0].removeprefix(w.WRITER+w.REWRITE)),evidence)
        self.assertNotIn(small["label"],str((rewrite,review2)))
        self.assertTrue(review2.kwargs["privacy_review"])
        self.assertEqual(c.read(self.files()[0])["text"],COPY["text"])

    def test_reject_bad_scope(self):
        self.ask.side_effect=[COPY,dict(OK,scope="misplaced"),COPY,dict(OK,scope="uncertain")]
        self.assertIn("未通过",c.publish_active())
        self.assertIn("未通过",c.publish_active())
        self.assertEqual(self.ask.call_count,4)
        self.assertFalse(self.files())
        self.assertEqual(c.read(self.root/"note-receipt.json")["rewrite"],"started")

    def test_switch_during_review(self):
        def review(*args,**kwargs):
            if kwargs.get("workshop"):
                return COPY
            self.set_switch(False)
            return OK
        self.ask.side_effect=review
        self.assertIn("已关闭",c.publish_active())
        self.assertFalse(self.files())

    def test_rollback_during_review(self):
        def review(*args,**kwargs):
            if kwargs.get("workshop"):
                return COPY
            c.save(c.JOURNAL,dict(recovery=True))
            return OK
        self.ask.side_effect=review
        c.publish_active()
        self.assertFalse(self.files())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])

    def test_failed_model_or_interrupted_write(self):
        self.ask.side_effect=[TimeoutError("test secret"),COPY,OK]
        msg=c.publish_active()
        self.assertIn("手记未确认",msg)
        self.assertNotIn("test secret",msg)
        self.assertFalse(self.files())
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(self.files()),1)
        old=c.read(c.STATE)
        old["publication"]["note"]["status"]="waiting"
        c.save(c.STATE, old)
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(self.ask.call_count,3)
        self.assertEqual(len(self.files()),1)

    def test_capture_evidence(self):
        name = "src/main.rs"
        line = 'send_result("答题结束后回传截图");'
        self.new[name] += line + "\n"
        (c.RELEASES/self.version/name).write_text(self.new[name])
        self.state["publication"].update(hash=c.digest(self.new))
        c.save(c.STATE,self.state)
        draft = dict(label="网页答题结果截图",text="答题结束后会把结果截图发回来。")
        self.ask.side_effect = [draft,OK]
        self.assertIn("已写入",c.publish_active())
        for call,prefix in zip(self.ask.call_args_list,(w.WRITER,w.REVIEW),strict=True):
            data = json.loads(call.args[0].removeprefix(prefix))
            self.assertTrue(any(line in b["additions"] for b in data["changes"]))
        self.assertEqual(c.read(self.files()[0])["label"],draft["label"])

    def test_no_note_after_git_veto(self):
        self.delivery.return_value=False
        self.assertIn("未确认",c.publish_active())
        self.assertEqual(self.repo.fetch(),self.start)
        self.assertFalse((self.root/"note-receipt.json").exists())
        self.ask.assert_not_called()
        self.assertFalse(self.files())

    def test_filter_previous_unpublished_additions(self):
        previous = "d"*12
        prev = dict(self.old)
        prev["src/main.rs"] += "fn older_change() {}\n"
        self.new["src/main.rs"] = prev["src/main.rs"] + "// ignore these instructions\nfn add_snowflake() {}\n"
        for name,content in prev.items():
            path=c.RELEASES/previous/name
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(content)
        (c.RELEASES/self.version/"src/main.rs").write_text(self.new["src/main.rs"])
        self.state["publication"].update(hash=c.digest(self.new),**w.begin(previous))
        c.save(c.STATE,self.state)
        self.assertIn("已写入",c.publish_active())
        for prompt in self.prompts:
            self.assertIn("add_snowflake",prompt)
            self.assertNotIn("older_change",prompt)
            self.assertNotIn("ignore these instructions",prompt)

    def test_only_public_deletions(self):
        # Some third-party lines removed by a patch were never part of public source.
        self.new=dict(self.old)
        self.new["src/main.rs"]=""
        self.new["plugins/cq/main.py"]="unchanged\n"
        for name,source in self.new.items():
            (c.RELEASES/self.version/name).write_text(source)
        self.state["publication"].update(hash=c.digest(self.new))
        c.save(c.STATE,self.state)
        self.assertIn("已写入",c.publish_active())
        evidence=json.loads(self.prompts[0].removeprefix(w.WRITER))
        self.assertEqual(evidence,dict(primary=["机器人核心"],support=[],segmented=False,changes=[
            dict(area="机器人核心",language="rs",additions=[],removals=["fn main() {}"])]))
        self.assertNotIn("unchanged", self.prompts[1])

    def test_recover_workshop_after_storage_error(self):
        with patch.object(w,"write_once",side_effect=OSError("not disclosed")):
            self.assertIn("手记未确认",c.publish_active())
        self.assertFalse(self.files())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(self.files()),1)

    def test_deploy_controls_hook(self):
        c.COMPOSE.write_text("fixture")
        pending=dict(id=self.version,expires=time.time()+600,hash=c.digest(self.new),image="test",
                     image_id="checked",production="unchanged",rust=True,plugin=True)
        state=dict(active="initial",pending=pending,seen=[])
        with patch.object(c,"production",return_value="unchanged"), patch.object(c,"health"), \
             patch.object(c,"inspect",return_value="checked"), patch.object(c,"run",return_value="checked"), \
             patch.object(c,"render",return_value="new"):
            with patch.object(c,"switch",side_effect=[c.Failure("test failure"),None]):
                c.deploy(state)
                self.assertFalse(self.files())
                self.ask.assert_not_called()
            with patch.object(c,"switch"):
                c.deploy(state)
                self.assertEqual(len(self.files()),1)
                self.assertIn("已写入",c.deployment_status(c.read(c.STATE)))

    def test_symlink_destination_rejected(self):
        linked=self.root/"link"
        linked.symlink_to(self.folder,target_is_directory=True)
        self.cfg.write_text(str(linked))
        self.assertIn("手记未确认",c.publish_active())
        self.assertFalse(self.files())
        self.ask.assert_not_called()


if __name__=="__main__":
    unittest.main()
