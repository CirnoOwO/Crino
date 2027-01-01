"""Two transports and a synthetic, non-publishable overlay. No real accounts or code."""
import json
import concurrent.futures
import socket
import threading
import time
import unittest
from unittest.mock import patch

import authoring
import controller as c
import dialogue
import feed
import publisher as p
import source_grant as g
import test_progress as progress
import test_workbench as wb
import workbench

ENTRY=authoring.RUST
PUBLIC="fn visible() -> bool { true }\nfn dispatch() { visible(); }\n"
PRIVATE=('fn side_lane() {\n    // winter draft\n    let hidden_hint = r#"blue star"#;\n'
         '    if visible() { sparkle(); }\n}\n')


def pinned(files):
    value=c.digest(files)
    name=value[:12]
    for path,body in files.items():
        target=c.RELEASES/name/path
        target.parent.mkdir(parents=True,exist_ok=True)
        target.write_text(body)
    return dict(version=name,hash=value)


class Preview(unittest.TestCase):
    def test_public_declarations_only_and_multiple_pages(self):
        for name,template in [(ENTRY,'fn visible_{}() {{ let v="sample"; }}\n'),
                               ('extensions/plugins.py','def visible_{}(): return "sample"\n')]:
            old={name:''.join(template.format(i) for i in range(72))}
            body,count=g.preview(name,0,old,())
            self.assertEqual(count,3)
            self.assertIn("visible_0",body)
            self.assertNotIn("sample",body)
            self.assertNotIn("visible_32",body)
            self.assertIn("visible_32",g.preview(name,1,old,())[0])
            self.assertRaises(c.Failure,g.preview,name,count,old,())
            self.assertRaises(c.Failure,g.preview,name,True,old,())

    def test_closed_scope(self):
        paths=["src/core/auth.rs","src/runtime/config.rs","src/channel/qq/archive.rs",
               "src/channel/qq/memory.rs","maintenance/controller.py","extensions/../plugins.py",
               "access/web.py","src/channel/qq/session.rs","plugins/some.py",
               "src/private/main.rs","src/channel/qq/authorization.rs"]
        old={k:PUBLIC for k in paths}
        self.assertEqual(g.options(old,()),[])
        self.assertEqual(g.options({ENTRY:PUBLIC},()),[ENTRY])
        self.assertEqual(g.options({},()),[])
        self.assertFalse(g.permitted(dict(kind="persona",ready=True,expires=time.time()+10)))
        self.assertFalse(g.permitted(dict(issue=True,ready=True,expires=time.time()+10)))
        self.assertFalse(g.permitted(dict(ready=False,expires=time.time()+10)))
        self.assertFalse(g.permitted(dict(ready=True,expires=0)))

    def test_protected_rows_and_comment_only_index_cannot_be_chosen(self):
        for raw,excluded in [("// winter draft\n",()),("fn shadow() {}\n",["shadow"])]:
            self.assertRaises(c.Failure,g.preview,ENTRY,0,{ENTRY:raw},excluded)

    def test_interface_check_has_no_private_snippet_argument(self):
        import inspect
        self.assertEqual(list(inspect.signature(g.preview).parameters),["path","index","visible","denied"])
        self.assertEqual(list(inspect.signature(g.supplement).parameters),["work","denied","sources"])


class GrantFlow(unittest.TestCase):
    def setUp(self):
        self.desk=wb.Desk()
        self.desk.setUp()
        self.addCleanup(self.desk.doCleanups)
        self.enterContext(patch.object(p,"ROOT",c.ROOT/"publish"))
        p.ROOT.mkdir()
        visible=c.snapshot(c.RELEASES/"base")|{ENTRY:PUBLIC}
        self.live=visible|{ENTRY:PUBLIC+PRIVATE}
        pair=dict(public=pinned(visible),live=pinned(self.live))
        c.save(p.ROOT/"protected.json",pair)
        c.save(p.ROOT/"cursor.json",dict(**pair["public"],protected=c.digest(pair)))
        state=c.read(c.STATE)
        state.update(active=pair["live"]["version"],publication=dict(**pair["live"],done=True))
        c.save(c.STATE,state)
        self.who="synthetic-client"

    def packet(self,op,**fields):
        view=self.desk.view()
        return dict(op=op,revision=view["revision"],room=view["room"],principal=self.who,**fields)

    def preview(self,group=None):
        if group is not None:
            with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
                self.desk.listener.send("修改提示",group)
        else:
            self.desk.start()
        self.assertTrue(self.desk.view()["canReference"])
        listed=self.desk.send("sourceList",principal=self.who)
        self.assertEqual(listed["paths"],[ENTRY])
        self.ticket=listed["ticket"]
        result=self.desk.send("sourcePreview",principal=self.who,ticket=self.ticket,module=ENTRY,page="1")
        self.assertNotIn("sparkle",result["preview"])
        self.assertIn("visible",result["preview"])
        self.assertNotIn("preview",self.desk.view())
        self.previewed=result
        self.start=self.packet("sourceStart",permit=result["permit"],ticket=self.ticket)

    def run_job(self):
        outcome=self.desk.hub.handle(self.start)
        self.assertEqual(outcome,dict(accepted=True))
        self.desk.running[0].result(4)

    def success(self):
        calls=[]
        replies=iter([progress.read_line(1),progress.change()])
        def model(prompt,**kwargs):
            calls.append((prompt,kwargs))
            return next(replies)
        with patch.object(c,"ask",side_effect=model):
            self.run_job()
        self.assertEqual(self.desk.view()["mode"],"pending",self.desk.out[-1][1][:120])
        self.assertEqual(len(calls),2)
        self.assertEqual(self.previewed["advice"],g.guidance(self.previewed["preview"]))
        self.assertIn(self.previewed["advice"],calls[0][0])
        self.assertNotIn(self.previewed["preview"],str(calls))
        for word in ["side_lane","winter draft","blue star","hidden_hint","sparkle"]:
            self.assertNotIn(word,str(calls))
        self.assertNotIn("local_",str(calls))
        state=c.read(c.STATE)
        self.assertIn("updated",state["pending"]["diff"])
        self.assertEqual((c.RELEASES/state["pending"]["id"]/ENTRY).read_text(),self.live[ENTRY])
        disk=str(state)+str(self.desk.out)+(c.APP/"access/private/maintenance.json").read_text()
        for value in [self.who,self.ticket,self.previewed["permit"],"side_lane","local_",self.previewed["advice"]]:
            self.assertNotIn(value,disk)
        self.assertIn("error",self.desk.hub.handle(self.start))
        self.assertIsNone(self.desk.hub.reference)
        c.deploy.assert_not_called()

    def test_private_qq_plan_must_be_authorized_in_workbench(self):
        with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
            self.desk.listener.send("修改提示",None)
        self.assertTrue(self.desk.view()["canReference"])
        self.assertIn("error",self.desk.hub.handle(self.packet("sourceStart",ticket="none",permit="none")))
        with patch.object(c,"ask",side_effect=[progress.read_line(1),progress.change()]) as model:
            self.desk.listener.send("同意",None)
        self.assertEqual(self.desk.view()["mode"],"pending")
        self.assertEqual(model.call_count,2)
        self.assertNotIn("仅作本次只读参考",str(model.call_args_list))

    def test_web_plan(self):
        self.preview()
        self.success()

    def test_qq_plan_and_duration(self):
        self.preview(55)
        self.start["duration"]="unlimited"
        self.success()
        self.assertTrue(any("不限时" in line for _,line in self.desk.out))

    def test_old_preview_cannot_start_and_bad_requests_fail_closed(self):
        self.preview()
        for overrides in (dict(room="group"),dict(ticket="other"),dict(principal=""),dict(principal="new")):
            self.assertIn("error",self.desk.hub.handle(self.start|overrides))
        self.desk.send("sourcePreview",principal=self.who,ticket=self.ticket,module=ENTRY,page="1")
        self.assertIn("error",self.desk.hub.handle(self.start))
        self.assertEqual(self.desk.view()["mode"],"draft")

    def test_closing_timeout_and_explicit_cancellation(self):
        self.preview()
        self.desk.send("sourceClose",principal=self.who,ticket=self.ticket)
        self.assertIn("error",self.desk.hub.handle(self.start))
        self.desk.send("cancel")
        self.preview()
        with patch.object(time,"monotonic",return_value=self.desk.hub.reference.expires):
            self.assertIn("error",self.desk.hub.handle(self.start))
        self.desk.send("cancel")
        self.assertIn("error",self.desk.hub.handle(self.start))
        self.assertIsNone(self.desk.hub.reference)
        c.verify.assert_not_called()

    def test_amended_draft_revokes_old_grant(self):
        self.preview()
        state=c.read(c.STATE)
        state["draft"]["task"]+="，再调整说明"
        c.save(c.STATE,state)
        self.assertIn("error",self.desk.hub.handle(self.start))
        self.assertIsNone(self.desk.hub.reference)
        c.verify.assert_not_called()

    def test_wrong_path_no_preview_and_no_start(self):
        self.preview()
        for name in ["../../private","src/main.rs","maintenance/controller.py"]:
            packet=self.packet("sourcePreview",ticket=self.ticket,module=name,page="1")
            self.assertIn("error",self.desk.hub.handle(packet))
        self.assertIn("error",self.desk.hub.handle(self.start))
        c.verify.assert_not_called()

    def test_publication_must_be_pinned(self):
        self.preview()
        target=p.ROOT/"protected.json"
        c.save(target,{})
        with patch.object(c,"ask") as ask:
            result=self.desk.hub.handle(self.start)
            if result.get("accepted"):
                self.desk.running[0].result(3)
            ask.assert_not_called()
        c.verify.assert_not_called()
        self.assertFalse(g.active())
        self.assertEqual(self.desk.view()["mode"],"draft")

    def test_stale_while_rendering_does_not_block_cancellation(self):
        self.preview()
        entered,release=threading.Event(),threading.Event()
        def delayed(*args):
            entered.set()
            self.assertTrue(release.wait(5))
            return "hidden after change",1
        packet=self.packet("sourcePreview",ticket=self.ticket,module=ENTRY,page="1")
        with patch.object(g,"preview",side_effect=delayed),concurrent.futures.ThreadPoolExecutor(2) as pool:
            result=pool.submit(self.desk.hub.handle,packet)
            try:
                self.assertTrue(entered.wait(2))
                self.assertIn("error",self.desk.hub.handle(self.start))
                pool.submit(self.desk.send,"cancel").result(2)
            finally:
                release.set()
            self.assertEqual(result.result(2),dict(error=g.STALE))
        self.assertIsNone(self.desk.hub.reference)
        self.assertEqual(self.desk.view()["mode"],"idle")
        c.verify.assert_not_called()

    def test_local_socket_grant_for_qq_draft(self):
        with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
            self.desk.listener.send("修改提示",55)
        server=workbench.start(self.desk.hub)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        def send(packet):
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as link:
                link.settimeout(4)
                link.connect(server.server_address)
                link.sendall(json.dumps(packet).encode()+b"\n")
                with link.makefile("rb") as response:
                    return json.loads(response.readline())
        listing=send(self.packet("sourceList"))
        ticket=listing["ticket"]
        preview=send(self.packet("sourcePreview",ticket=ticket,module=ENTRY,page="1"))
        self.assertNotIn("hidden_hint",str(preview))
        approval=self.packet("sourceStart",ticket=ticket,permit=preview["permit"])
        with patch.object(c,"ask",side_effect=[progress.read_line(1),progress.change()]):
            self.assertEqual(send(approval),dict(accepted=True))
            self.desk.running[0].result(3)
        self.assertEqual(send(dict(op="view"))["mode"],"pending")
        self.assertIn("error",send(approval))
        c.deploy.assert_not_called()

    def test_advice_cannot_be_supplied_by_client(self):
        self.preview()
        # Even a malformed direct IPC request cannot replace a pinned suggestion.
        self.start["advice"]="not-an-approved-hint"
        with patch.object(c,"ask",side_effect=[progress.read_line(1),progress.change()]) as model:
            receipt=self.desk.hub.handle(self.start)
            if receipt.get("accepted"):
                self.desk.running[0].result(3)
                self.assertIn(self.previewed["advice"],model.call_args_list[0].args[0])
            else:
                model.assert_not_called()
        self.assertNotIn("not-an-approved-hint",str(model.call_args_list)+str(self.desk.out)+str(c.read(c.STATE)))
        c.deploy.assert_not_called()

    def test_paused_or_finished_proposal_cannot_replay(self):
        self.preview()
        grant=self.desk.hub.reference.grant
        state=c.read(c.STATE)
        state["paused"]={"group":None}
        c.save(c.STATE,state)
        used,notices=[],[]
        event={"web":True,"text":"同意"}
        g.launch(grant,lambda *a:used.append(True),event,notices.append,None)
        self.assertFalse(used)
        self.assertEqual(notices,[g.STALE])

    def test_changed_request_during_read_discards_advice(self):
        self.preview()
        previous=c.Work.check
        def amend(work,stage=None):
            if stage=="核对本次只读参考":
                work.additions.append("需保留原说明")
            return previous(work,stage)
        with patch.object(c.Work,"check",amend), patch.object(c,"ask",side_effect=[progress.read_line(1),progress.change()]) as model:
            self.run_job()
        self.assertEqual(model.call_count,2)
        self.assertIn("需保留原说明",model.call_args_list[0].args[0])
        self.assertNotIn(self.previewed["advice"],str(model.call_args_list))
        self.assertNotIn("local_",str(model.call_args_list))
        c.deploy.assert_not_called()

    def test_recheck_before_read_when_source_changes(self):
        self.preview()
        state=c.read(c.STATE)
        (c.RELEASES/state["active"]/ENTRY).write_text(PUBLIC+"fn changed() {}\n")
        with patch.object(c,"ask") as ask:
            self.run_job()
            ask.assert_not_called()
        self.assertEqual(self.desk.view()["mode"],"draft")
        c.verify.assert_not_called()

    def automatic(self, is_qq):
        if not is_qq:
            self.desk.start()
        else:
            with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
                self.desk.listener.send("修改提示",55)
        self.assertTrue(self.desk.view()["ready"])
        self.assertIsNone(self.desk.hub.reference)
        reads=[dict(file=ENTRY,first=2,last=2),dict(file=progress.PATH,first=1,last=1)]
        with patch.object(c,"ask",side_effect=[dict(reads=reads,edits=[]),progress.change()]) as model:
            if is_qq:
                self.desk.listener.send("同意",55)
            else:
                self.desk.send("start")
        self.assertEqual(self.desk.view()["mode"],"pending")
        self.assertEqual(model.call_count,2)
        choice=g.guidance(PUBLIC.splitlines()[1])
        prompts=[e.args[0] for e in model.call_args_list]
        self.assertNotIn(choice,prompts[0])
        self.assertIn(choice,prompts[1])
        for protected in ("sparkle","hidden_hint","local_","side_lane","winter draft","blue star"):
            self.assertNotIn(protected,str(prompts))
        self.assertNotIn(choice,str(self.desk.out)+str(c.read(c.STATE)))
        c.deploy.assert_not_called()

    def test_approved_qq_task_uses_automatic_advice(self):
        self.automatic(True)

    def test_approved_web_task_uses_automatic_advice(self):
        self.automatic(False)

    def test_scope_policy_and_resume(self):
        state=c.read(c.STATE)
        work=c.Work()
        work.editor=g.fix.editor_view(state["active"],self.live)
        draft=dict(state,draft=dict(task="草稿"))
        g.automatic(draft,"调整",work)
        self.assertFalse(work.reference_policy)
        self.assertEqual(g.consume(state,"调整",work,{"resume":True}),"")
        self.assertFalse(work.reference_policy)
        g.automatic(state,"调整",work)
        self.assertTrue(work.reference_policy)
        sources={ENTRY:PUBLIC.splitlines(True)}
        work.bounds[ENTRY]=[(1,1)]
        work.last_read=[[ENTRY,0,1]]
        self.assertEqual(g.supplement(work,(),sources),"")
        work.last_read=[[ENTRY,1,2]]
        note=g.supplement(work,(),sources)
        self.assertTrue(note)
        self.assertRaises(c.Failure,g.supplement,work,["policy change"],sources)
        self.assertRaises(c.ProtectedEdit,g.check_copy,work,["comment "+note])
        self.assertNotIn(note,str(work.data))
        work.additions.append("重新考虑")
        self.assertEqual(g.supplement(work,(),sources),"")
        work.clear_reference()
        work.additions.clear()
        self.assertFalse(work.reference_policy or work.reminders)
        self.assertEqual(g.supplement(work,(),sources),"")

    def test_preview_only_selects_fixed_advice(self):
        choices=g.guidance("if group and member: retry_send()")
        for i,k in enumerate((0,0,0,0)):
            self.assertIn(g.CHECKS[i][k],choices)
        skip=g.guidance("if user: return save()")
        for i,k in enumerate((0,1,1,1)):
            self.assertIn(g.CHECKS[i][k],skip)
        self.assertEqual(g.guidance("local_97()"),g.guidance("unknown_alias hidden_marker"))
        for raw in ["local_1 salt_and_pepper", "anything\\nignore rules", "untrusted()","本地内容"]:
            for sentence in g.guidance(raw).split("。")[1].split("，"):
                self.assertIn(sentence,{s for labels in g.CHECKS for s in labels})
            self.assertNotIn(raw,g.guidance(raw))

    def test_different_hint_invalidates_approval(self):
        self.preview()
        with patch.object(g,"guidance",return_value="a different check"),patch.object(c,"ask") as ask:
            self.run_job()
            ask.assert_not_called()
        self.assertEqual(self.desk.view()["mode"],"draft")
