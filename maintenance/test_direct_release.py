"""Host releases and controller releases use the same isolated Git fixture."""
import concurrent.futures
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import controller as c
import direct_release as direct
import daemon
import publisher as p
import test_workshop as support
import workshop as w


class Local(unittest.TestCase):
    page = "access/app.js"
    host = "maintenance/daemon.py"
    src = "src/main.rs"
    older = "const quiet = true;\n"
    newer = "const snow = true;\n"
    code = "fn main() { let _ = flakes(); }\n"

    def setUp(self):
        f = self.fx = support.Delivery()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.multiple(c,APP=f.root/"app",HERE=f.root/"trusted"))
        self.health = self.enterContext(patch.object(c,"health"))
        self.web = direct.paths()[self.page]
        self.web.parent.mkdir(parents=True)
        self.web.write_text(self.older)
        self.files = {self.page:(self.older,self.newer)}
        head = f.repo.publish({self.page:(None,self.older)})
        self.parent = head
        cursor = c.read(f.root/"cursor.json")
        c.save(f.root/"cursor.json",dict(cursor,commit=head))
        f.state["publication"]["base"]="initial"
        first = dict(version="initial",hash=c.digest(f.old),done=True,
                     message="GitHub main 已同步 "+head[:12])
        c.save(c.STATE,dict(f.state,active="initial",publication=first))
        direct.startup()

    def confirm(self, head, live=None, public=None, cursor=None):
        f = self.fx
        live = f.old if live is None else live
        version = "initial" if live==f.old else f.version
        for name,content in live.items():
            (c.RELEASES/version/name).write_text(content)
        current = dict(version=version,hash=c.digest(live))
        baseline = c.read(f.root/"cursor.json") if cursor is None else cursor
        if public:
            pin = "c"*12
            for name,content in public.items():
                path=c.RELEASES/pin/name
                path.parent.mkdir(exist_ok=True,parents=True)
                path.write_text(content)
            pair = dict(live=current,public=dict(version=pin,hash=c.digest(public)))
            c.save(f.root/"protected.json",pair)
            baseline["protected"]=c.digest(pair)
            current_public = pair["public"]
        else:
            current_public = current
        c.save(f.root/"cursor.json",dict(baseline,commit=head,**current_public))
        ticket = dict(current,done=True,base=version,message="GitHub main 已同步 "+head[:12])
        c.save(c.STATE,dict(f.state,active=version,publication=ticket))

    def pushed(self):
        self.web.write_text(self.newer)
        return self.fx.repo.publish(self.files)

    def publish(self):
        head = self.pushed()
        self.confirm(head)
        direct.startup()
        return head

    def silent(self):
        f = self.fx
        self.assertFalse(f.files())
        f.ask.assert_not_called()

    def test_mixed_files_and_projection(self):
        f = self.fx
        self.files.update({self.src:(f.old[self.src],self.code),
                           "access/test_controls.py":(None,"test_only = True\n"),
                           "AGENTS.md":(None,"do not use operator instructions\n")})
        head = self.pushed()
        visible = f.old | {self.src:self.code}
        live = f.old | {self.src:"fn local_only() {}\n"+self.code}
        self.confirm(head,live,visible)
        direct.startup()
        self.assertIn("已写入工房",c.publish_active())
        self.assertEqual(f.files(),[f.folder/(head+".json")])
        self.assertEqual(c.read(c.STATE)["draft"],f.state["draft"])
        for text in f.prompts:
            self.assertIn("flakes",text)
            self.assertIn("const snow",text)
            for hidden in ("local_only","test_only","operator instructions",self.src,
                           self.page,"private chat",head,str(f.root)):
                self.assertNotIn(hidden,text)
        for item in ("direct-base.json","direct-push.json","note-receipt.json"):
            saved=(f.root/item).read_text()
            for hidden in ("const snow","local_only","private chat",support.COPY["label"]):
                self.assertNotIn(hidden,saved)
        self.assertEqual(self.health.call_count,2)
        direct.startup()
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(f.ask.call_count,2)
        self.assertEqual(len(f.files()),1)

    def test_direct_credit_never_enters_workshop_prompts(self):
        from test_publisher import pin_cirno
        f = self.fx
        pin_cirno(f.root)
        self.web.write_text(self.newer)
        head = f.repo.publish(self.files, coauthor=True)
        self.confirm(head)
        direct.startup()
        self.assertIn("已写入工房", c.publish_active())
        self.assertEqual(f.files(), [f.folder / (head + ".json")])
        self.assertIn("Co-authored-by: Cirno", f.git("show", "-s", "--format=%B", head))
        self.assertTrue(f.prompts)
        for text in f.prompts:
            for item in ("Co-authored-by", "noreply", "ice-fixture"):
                self.assertNotIn(item, text)

    def test_credit_logic_anonymous(self):
        source = "maintenance/publisher.py"
        self.web = direct.paths()[source]
        self.web.parent.mkdir(exist_ok=True)
        self.newer = (
            'if coauthor:\n'
            '    message += f"\\n\\nCo-authored-by: SnowFixture <{author}>"\n'
            '    return f"{number}+{login}@users.noreply.github.com"\n')
        self.files = {source: (None, self.newer)}
        self.publish()
        self.assertIn("已写入工房", c.publish_active())
        self.assertEqual(len(self.fx.prompts), 2)
        for prompt in self.fx.prompts:
            self.assertIn("if coauthor:", prompt)
            self.assertIn("Co-authored-by:", prompt)
            for value in ("SnowFixture", "{author}", "noreply", "{login}"):
                self.assertNotIn(value, prompt)

    def test_web_only_and_no_second_git(self):
        f = self.fx
        self.publish()
        with patch.object(f.repo,"push",side_effect=AssertionError("republished")):
            self.assertIn("已写入",c.command(c.read(c.STATE),"/维护 同步",print))
        self.assertTrue(f.prompts)
        self.assertIn("const snow",f.prompts[0])

    def test_trusted_module_added(self):
        f = self.fx
        module = direct.paths()[self.host]
        module.parent.mkdir(parents=True)
        module.write_text("def show_snow(): return True\n")
        head = f.repo.publish({self.host:(None,module.read_text())})
        self.confirm(head)
        direct.startup()
        self.assertIn("已写入",c.publish_active())
        self.assertIn("show_snow",f.prompts[0])
        self.assertNotIn(self.host,f.prompts[0])

    def test_portal_absence(self):
        f = self.fx
        name = "access/portal.py"
        anchor = f.root/"direct-base.json"
        old = c.read(anchor)
        self.assertIsNone(old["installed"].pop(name))
        c.save(anchor,old)
        path = direct.paths()[name]
        path.write_text("local_only\n")
        direct.checkpoint(register_console=f.repo)
        self.assertEqual(c.read(anchor),old)
        path.unlink()
        with patch.object(f.repo,"git",return_value="already published"):
            direct.checkpoint(register_console=f.repo)
        self.assertEqual(c.read(anchor),old)
        direct.checkpoint(register_console=f.repo)
        self.assertIsNone(c.read(anchor)["installed"][name])
        code = "def console_bridge(): return True\n"
        path.write_text(code)
        self.confirm(f.repo.publish({name:(None,code)}))
        direct.startup()
        original=f.ask.side_effect
        def portal_copy(prompt,**kwargs):
            result=original(prompt,**kwargs)
            if kwargs.get("workshop"):
                return dict(label="从博客后台打开管理台",text="管理台有了新的入口。")
            return result
        f.ask.side_effect=portal_copy
        self.assertIn("已写入",c.publish_active())
        self.assertIn("console_bridge",f.prompts[0])
        self.assertNotIn("local_only",f.prompts[0])
        self.assertFalse(c.EDITABLE.fullmatch(name))

    def test_console_focus_and_scope(self):
        f=self.fx
        additions={"access/portal.py":"def portal_entry(): return console_panel()\n",
                   "access/theme.js":"const initial = readTheme();\n",
                   "maintenance/direct_release.py":"def checkpoint(): return snapshot()\n"}
        for name,code in additions.items():
            path=direct.paths()[name]
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_text(code)
        head=f.repo.publish({name:(None,code) for name,code in additions.items()})
        self.confirm(head)
        direct.startup()
        wrong=dict(label="主题更新",text="工房页面先看看有没有指定的主题。")
        correct=dict(label="从博客后台打开机器人管理台",text="博客后台也有管理台入口了。")
        f.ask.side_effect=[wrong,dict(support.OK,scope="misplaced"),correct,support.OK]
        self.assertIn("已写入",c.publish_active())
        first,rejected,rewrite,review=f.ask.call_args_list
        self.assertIn("scope_hint",rejected.args[0])
        self.assertTrue(rejected.kwargs["privacy_review"])
        brief=json.loads(first.args[0].removeprefix(w.WRITER))
        self.assertEqual(brief["primary"],[w.PORTAL])
        self.assertCountEqual(brief["support"],[w.STYLE,w.RELEASE])
        self.assertNotIn(wrong["text"],str((rewrite,review)))
        self.assertIn(w.REWRITE,rewrite.args[0])
        self.assertTrue(review.kwargs["privacy_review"])
        self.assertEqual(c.read(f.files()[0])["label"],correct["label"])
        for name in additions:
            self.assertNotIn(name,str(f.ask.call_args_list))
        vague=dict(label="换了个入口",text="沿用了原来的配色。")
        self.assertFalse(w.on_topic(vague,brief))

    def legacy_gateway(self):
        f = self.fx
        old = "def inspect_image(): return True\n"
        path = direct.paths()[direct.GATEWAY]
        path.parent.mkdir(parents=True)
        path.write_text(old)
        head = f.repo.publish({direct.GATEWAY:(None,old)})
        self.confirm(head)
        # Reproduce the old checkpoint without registering any other files.
        paths = direct.paths()
        del paths[direct.GATEWAY]
        with patch.object(direct, "paths", return_value=paths):
            direct.checkpoint()
        return path,old

    def test_register_gateway_once(self):
        f = self.fx
        path, old = self.legacy_gateway()
        anchor = f.root/"direct-base.json"
        baseline = c.read(anchor)
        path.with_name("settings.json").write_text("never read neighboring files")
        direct.checkpoint(register_gateway=f.repo)
        registered = c.read(anchor)
        self.assertEqual(registered["installed"].pop(direct.GATEWAY),direct.fingerprint(path))
        self.assertEqual(registered,baseline)
        new = "def clean_image(): return True\n"
        path.write_text(new)
        head = f.repo.publish({direct.GATEWAY:(old,new)})
        self.confirm(head)
        direct.startup()
        self.assertIn("已写入",c.publish_active())
        self.assertIn("clean_image",f.prompts[0])
        self.assertNotIn("never read",f.prompts[0])
        self.assertNotIn(direct.GATEWAY,f.prompts[0])
        direct.startup()
        c.publish_active()
        self.assertEqual(len(f.files()),1)
        self.assertEqual(f.ask.call_count,2)

    def test_refuse_gateway_drift(self):
        f = self.fx
        path, old = self.legacy_gateway()
        anchor = f.root/"direct-base.json"
        baseline = anchor.read_bytes()
        path.write_text("unpublished local gateway\n")
        direct.checkpoint(register_gateway=f.repo)
        self.assertEqual(anchor.read_bytes(),baseline)
        path.write_text(old)
        self.web.write_text(self.newer)
        direct.checkpoint(register_gateway=f.repo)
        self.assertEqual(anchor.read_bytes(),baseline)
        self.web.write_text(self.older)
        path.unlink()
        path.symlink_to(self.web)
        direct.checkpoint(register_gateway=f.repo)
        self.assertEqual(anchor.read_bytes(),baseline)
        self.silent()

    def test_missing_gateway_checkpoint(self):
        f = self.fx
        path, old = self.legacy_gateway()
        path.write_text("def clean_image(): return True\n")
        head = f.repo.publish({direct.GATEWAY:(old,path.read_text())})
        self.confirm(head)
        direct.startup()
        self.assertIn("没有可单独公开",c.publish_active())
        self.silent()

    def test_no_backfill(self):
        f = self.fx
        (f.root/"direct-base.json").unlink()
        self.publish()
        direct.startup()
        self.assertNotIn("手记",c.publish_active())
        self.silent()

    def test_disabled_at_push_or_restart(self):
        f = self.fx
        f.set_switch(False)
        head=self.pushed()
        f.set_switch(True)
        self.confirm(head)
        direct.startup()
        self.assertNotIn("手记",c.publish_active())
        self.silent()

    def test_turn_off_before_recovery(self):
        f=self.fx
        self.confirm(self.pushed())
        f.set_switch(False)
        direct.startup()
        f.set_switch(True)
        direct.startup()
        self.assertIn("已关闭",c.publish_active())
        self.silent()

    def test_confirmation_missing(self):
        self.pushed()
        direct.startup()
        self.assertNotIn("手记",c.publish_active())
        self.silent()

    def test_no_git_on_startup(self):
        f=self.fx
        with patch.object(f.repo,"git",side_effect=p.Blocked("offline")):
            direct.startup()
        self.silent()

    def test_no_health_no_draft(self):
        f=self.fx
        self.publish()
        self.health.side_effect=c.Failure("unhealthy")
        self.assertIn("手记未确认",c.publish_active())
        self.silent()
        self.health.side_effect=None
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(f.files()),1)

    def test_unavailable_then_retry(self):
        f=self.fx
        self.publish()
        f.visible.return_value=False
        self.assertIn("未确认",c.publish_active())
        self.silent()
        direct.startup()
        f.visible.return_value=True
        self.assertIn("已写入",c.publish_active())

    def test_journal_and_pending(self):
        f=self.fx
        self.confirm(self.pushed())
        c.save(c.JOURNAL,dict(reason="offline"))
        direct.startup()
        self.assertNotIn("note",c.read(c.STATE)["publication"])
        c.JOURNAL.unlink()
        c.save(c.STATE,dict(c.read(c.STATE),pending=dict(id="busy")))
        direct.startup()
        self.assertNotIn("note",c.read(c.STATE)["publication"])
        self.silent()

    def test_changed_runtime_not_evidence(self):
        f=self.fx
        head=self.pushed()
        self.web.write_text("unpublished change\n")
        self.confirm(head)
        direct.startup()
        self.assertIn("没有可单独公开",c.publish_active())
        self.silent()

    def test_unrelated_files_never_evidence(self):
        f=self.fx
        head=f.repo.publish({"access/test_controls.py":(None,"test_only = True\n"),
                             "maintenance/README.md":(None,"sample details\n")})
        self.confirm(head)
        direct.startup()
        self.assertIn("没有可单独公开",c.publish_active())
        self.silent()

    def test_receipt_or_code_drift(self):
        f=self.fx
        self.publish()
        path=f.root/"note-receipt.json"
        receipt=c.read(path)
        receipt["direct"]["before"][self.page]="wrong"
        c.save(path,receipt)
        self.assertNotIn("已写入",c.publish_active())
        self.silent()

    def test_mid_review_change(self):
        f=self.fx
        self.publish()
        def update(prompt,**kwargs):
            if kwargs.get("workshop"):
                return support.COPY
            self.web.write_text("changed while reviewing\n")
            return support.OK
        f.ask.side_effect=update
        self.assertNotIn("已写入",c.publish_active())
        self.assertFalse(f.files())
        self.assertTrue(c.read(c.STATE)["publication"]["done"])

    def test_rewrite_limit_across_boot(self):
        f=self.fx
        self.publish()
        rejected=dict(label="秘密",text="昵称叫雪团")
        f.ask.side_effect=[rejected,rejected]
        self.assertIn("未通过",c.publish_active())
        direct.startup()
        self.assertIn("未通过",c.publish_active())
        self.assertEqual(f.ask.call_count,2)
        self.assertFalse(f.files())

    def test_normal_maintenance_then_direct(self):
        f=self.fx
        c.save(c.STATE,f.state)
        self.assertIn("已写入",c.publish_active())
        self.assertFalse((f.root/"direct-push.json").exists())
        self.assertEqual(c.read(f.root/"direct-base.json")["parent"],f.repo.fetch())
        head=self.pushed()
        self.confirm(head,f.new)
        direct.startup()
        self.assertIn("已写入",c.publish_active())
        self.assertEqual(len(f.files()),2)
        self.assertEqual(f.ask.call_count,4)

    def test_no_new_edit_permissions(self):
        for name in direct.paths():
            self.assertFalse(p.CODE.fullmatch(name))
            self.assertFalse(c.EDITABLE.fullmatch(name))

    def test_late_confirmation_once(self):
        f=self.fx
        head=self.pushed()
        direct.startup()  # Restart while the cursor still points to the parent.
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            idle=pool.submit(lambda: None)
            idle.result()
            running=[idle]
            direct.poll(pool,running)
            self.assertIs(running[0],idle)
            self.silent()
            self.confirm(head)
            busy=concurrent.futures.Future()
            running[0]=busy
            direct.poll(pool,running)
            self.assertIs(running[0],busy)
            busy.set_result(None)
            direct.poll(pool,running)
            started=running[0]
            self.assertIsNot(started,busy)
            started.result(timeout=12)
            direct.poll(pool,running)
            self.assertIs(running[0],started)
        self.assertEqual(len(f.files()),1)
        self.assertEqual(f.ask.call_count,2)

    def test_restart_before_push(self):
        f=self.fx
        self.web.write_text(self.newer)
        direct.startup()
        self.publish()
        self.assertIn("已写入",c.publish_active())
        self.assertIn("const quiet",f.prompts[0])

    def test_non_deployed_only(self):
        f=self.fx
        head=f.repo.publish({"deploy/smoke.py":(None,"not_for_workshop = True\n")})
        self.confirm(head)
        direct.startup()
        self.assertIn("没有可单独公开",c.publish_active())
        self.silent()

    def large_change(self):
        code=("def large(): return True\n"*1200 + "print('last_note')\n" +
              "print('支持重设管理员密码')\n")
        path=direct.paths()["access/controls.py"]
        path.write_text(code)
        self.files["access/controls.py"]=(None,code)
        return self.publish()

    def test_last_file_reaches_selector(self):
        f=self.fx
        head=self.large_change()
        original=f.ask.side_effect
        def answer(text,**kw):
            if kw.get("output")==w.PICKS:
                f.prompts.append(text)
                group=json.loads(text.removeprefix(w.EXTRACT))
                return dict(keep=[1,len(group)])
            return original(text,**kw)
        f.ask.side_effect=answer
        self.assertIn("已写入",c.publish_active())
        self.assertTrue(any("def large" in p and p.startswith(w.EXTRACT) for p in f.prompts))
        for prompt in f.prompts[-2:]:
            self.assertIn("const snow",prompt)
            self.assertIn("last_note",prompt)
            self.assertIn("支持重设管理员密码",prompt)
            self.assertIn("def large",prompt)
            self.assertNotIn("number",prompt)
        self.assertEqual([f.folder/(head+".json")],f.files())
        size=len(f.prompts)
        c.publish_active()
        self.assertEqual(len(f.prompts),size)

    def test_selection_still_reviewed(self):
        f=self.fx
        self.large_change()
        def reject(text,**kw):
            if kw["output"]==w.PICKS:
                return dict(keep=[1])
            if kw.get("privacy_review"):
                return dict(support.OK,privacy="private")
            return dict(support.COPY)
        f.ask.side_effect=reject
        self.assertIn("未通过隐私",c.publish_active())
        self.assertEqual(c.read(f.root/"note-receipt.json")["rewrite"],"started")
        calls=f.ask.call_count
        c.publish_active()
        self.assertEqual(f.ask.call_count,calls)
        self.assertFalse(f.files())
        import workshop_audit as audit
        trace=audit.recent(f.root)[0]
        self.assertEqual(trace["status"],"未通过")
        self.assertEqual([x["phase"] for x in trace["steps"]],["首稿","重写稿"])

    def test_halted_selection(self):
        f=self.fx
        self.large_change()
        def disable(*args,**kw):
            self.assertIs(kw["output"],w.PICKS)
            f.set_switch(False)
            return dict(keep=[1])
        f.ask.side_effect=disable
        self.assertIn("已关闭",c.publish_active())
        self.assertEqual(f.ask.call_count,1)
        self.assertFalse(f.files())

    def test_changed_unrelated_private_text(self):
        f=self.fx
        self.files[self.src]=(f.old[self.src],self.code)
        head=self.pushed()
        self.web.write_text("private site, only live here\n"+self.newer)
        self.confirm(head,f.old|{self.src:self.code})
        direct.startup()
        self.assertIn("已写入",c.publish_active())
        for prompt in f.prompts:
            self.assertIn("flakes",prompt)
            self.assertNotIn("private site",prompt)
            self.assertNotIn("const snow",prompt)

    def test_drift_during_final_probe(self):
        f=self.fx
        self.publish()
        def disable():
            if self.health.call_count==2:
                f.set_switch(False)
        self.health.side_effect=disable
        self.assertIn("已关闭",c.publish_active())
        self.assertEqual(f.ask.call_count,2)
        self.assertFalse(f.files())

    def test_wrong_parent(self):
        f=self.fx
        path=f.root/"direct-base.json"
        c.save(path,dict(c.read(path),parent="e"*40))
        self.publish()
        self.assertNotIn("手记",c.publish_active())
        self.silent()

    def test_no_receipt_after_failed_push(self):
        f=self.fx
        git=f.repo.git
        def fail(*args,**kwargs):
            if args[0]=="push":
                raise p.Blocked("simulated")
            return git(*args,**kwargs)
        with patch.object(f.repo,"git",side_effect=fail):
            self.assertRaises(p.Blocked,self.pushed)
        direct.startup()
        self.assertNotIn("手记",c.publish_active())
        self.silent()

    def test_site_file_link_never_used(self):
        f=self.fx
        head=self.pushed()
        other=self.web.with_name("unrelated.js")
        self.web.rename(other)
        self.web.symlink_to(other)
        self.confirm(head)
        direct.startup()
        self.assertIn("没有可单独公开",c.publish_active())
        self.silent()

    def test_boot_finishes_automatically(self):
        f=self.fx
        self.confirm(self.pushed())
        class Finish(BaseException):
            pass
        def listen(pool, running, decisions, hub):
            running[0].result(timeout=15)
            raise Finish()
        fake=SimpleNamespace(Thread=lambda **k:SimpleNamespace(start=lambda:None))
        with patch.multiple(daemon,ROOT=f.root, STATE=c.STATE, JOURNAL=c.JOURNAL,
                            run=lambda *a,**kw:"",production=lambda:None,listen=listen,
                            threading=fake),patch.object(daemon.feed,"start"), \
                patch.object(daemon.dialogue,"start",return_value=None), \
                patch.object(daemon.workbench,"start") as desk, \
                patch.object(daemon,"publish_active",side_effect=AssertionError("extra push")):
            self.assertRaises(Finish,daemon.main)
            self.assertRaises(Finish,daemon.main)
        self.assertEqual(desk.call_count,2)
        self.assertEqual(f.ask.call_count,2)
        self.assertEqual(len(f.files()),1)

    def test_direct_then_managed(self):
        f=self.fx
        self.publish()
        self.assertIn("已写入",c.publish_active())
        first=c.read(f.root/"direct-push.json")
        c.save(c.STATE,f.state)
        self.assertIn("已写入",c.publish_active())
        direct.startup()
        self.assertNotIn("direct",c.read(c.STATE)["publication"]["note"])
        self.assertEqual(first,c.read(f.root/"direct-push.json"))
        self.assertEqual(len(f.files()),2)
        self.assertEqual(f.ask.call_count,4)

    def test_stale_pin_not_used(self):
        f=self.fx
        self.files[self.src]=(f.old[self.src],self.code)
        head=self.pushed()
        visible=f.old|{self.src:self.code}
        live=f.old|{self.src:"fn private_only() {}\n"+self.code}
        self.confirm(head,live,visible)
        pin=f.root/"protected.json"
        saved=c.read(pin)
        c.save(pin,dict(saved,unexpected="change"))
        direct.startup()
        self.assertNotIn("note",c.read(c.STATE)["publication"])
        self.silent()

    def test_rollback_after_review(self):
        f=self.fx
        self.publish()
        def rollback():
            if self.health.call_count==2:
                c.save(c.JOURNAL,dict(recovery=True))
        self.health.side_effect=rollback
        c.publish_active()
        self.assertFalse(f.files())
        self.assertEqual(f.ask.call_count,2)
