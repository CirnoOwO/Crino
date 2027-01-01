"""Offline regression workflow on deliberately fictional programs."""
from pathlib import Path
import subprocess
import time
import unittest
from unittest.mock import patch

import controller as c
import authoring as a
import reproduction as repro
import privacy_fix
import publisher as pub
import test_progress as progress

SRC=progress.PATH
ORIGINAL="fn count() -> usize { 2 }\nfn main() {}\n"
RUST="fn cirno_regression_count() { assert_eq!(count(), 3); }"
PY=a.PYTHON[0]
PYTHON="def test_count(self):\n    import plugins\n    self.assertEqual(plugins.count(), 3)"
MUTED="not a diagnosis"


def edit(path, before, after):
    return dict(file=path,before=before,after=after)


def reply(*edits,base="baseline"):
    return dict(edits=list(edits),panel=dict(mode="internal",keys=[]),reads=[],summary="修正统计",base=base)


class Counters(unittest.TestCase):
    def test_fixed_buckets_only_and_expiry(self):
        rec=repro.Counters()
        with patch.object(time,"monotonic",return_value=10):
            rec.observe(MUTED)
            self.assertEqual(rec.options(),[repro.LABEL])
            for key,(label,desc) in repro.KINDS.items():
                rec.observe(key)
                self.assertIn(label,rec.options())
                self.assertIn(desc,rec.preview(label))
                self.assertIn("一次",rec.preview(label))
                rec.observe(key)
                self.assertIn("多次",rec.preview(label))
                for _ in range(11):
                    rec.observe(key)
                self.assertEqual(len(rec.events[key]),5)
                self.assertIn("频繁",rec.preview(label))
        with patch.object(time,"monotonic",return_value=10+repro.WINDOW):
            self.assertEqual(rec.options(),[repro.LABEL])
            self.assertRaises(c.Failure,rec.preview,label)
        self.assertNotIn(MUTED,str(vars(rec)))
        self.assertRaises(c.Failure,rec.preview,MUTED)


class Observer(unittest.TestCase):
    def test_shared_clock_has_one_sample_per_event(self):
        import suggestions
        with patch.object(repro,"counters",repro.Counters()) as rec, \
                patch.object(suggestions,"permitted",return_value=False), \
                patch.object(time,"monotonic",side_effect=[4.0,5.0]) as timer:
            events=suggestions.Faults()
            events.observe("plugins")
            events.observe("plugins")
            self.assertEqual(timer.call_count,2)
            self.assertEqual(list(rec.events["plugins"]),[4.0,5.0])
            self.assertFalse(events.due or events.first)


class Case(unittest.TestCase):
    def test_rejects_non_test_code_and_renaming(self):
        for path,body in [(SRC,"fn main() {}"),(SRC,RUST+"\npub fn other() {}"),
                          (SRC,RUST.replace("assert_eq!","println!")),
                          (SRC,"#[ignore]\n"+RUST),(SRC,RUST+" /* unfinished"),
                          (PY,PYTHON+"\nraise RuntimeError()"),(PY,PYTHON.replace("assertEqual","foo")),
                          (PY,"@unittest.skip('skip')\n"+PYTHON),(PY,PYTHON.replace("import plugins","import os")),
                          ("maintenance/controller.py",PYTHON)]:
            with self.subTest(body=body),self.assertRaises(c.RetryDiff):
                repro.Case.parse([edit(path,"",body)],{path},{path:""},())
        self.assertRaises(c.RetryDiff,repro.Case.parse,[edit(SRC,"",RUST)],set(),{SRC:ORIGINAL},())
        with self.assertRaises((pub.Blocked,c.ProtectedEdit)):
            repro.Case.parse([edit(SRC,"",RUST)],{SRC},{SRC:ORIGINAL},("regression_count",))

    def test_rust_verdict_rejects_empty_compiler_error_skip_and_crash(self):
        case=repro.Case.parse([edit(SRC,"",RUST)],{SRC},{SRC:ORIGINAL},())
        def check(rc,status,totals,extra=""):
            out=f"test qq::{case.name} ... {status}\n{extra}\ntest result: {status}. {totals}; extra"
            return repro.classify(case,subprocess.CompletedProcess([],rc,out,MUTED))
        ok="1 passed; 0 failed"
        failed="0 passed; 1 failed"
        self.assertEqual(check(0,"ok",ok),"pass")
        self.assertEqual(check(101,"FAILED",failed,"assertion failed: expected"),"failure")
        self.assertEqual(check(101,"FAILED",failed),"invalid")
        self.assertEqual(check(1,"FAILED",failed,"assertion failed: expected"),"invalid")
        self.assertEqual(check(0,"ignored",ok),"invalid")
        self.assertEqual(check(0,"ok","0 passed; 0 failed"),"invalid")

    def test_python_verdict_requires_one_assertion(self):
        case=repro.Case.parse([edit(PY,"",PYTHON)],{PY},{PY:""},())
        def check(rc,msg):
            return repro.classify(case,subprocess.CompletedProcess([],rc,"",msg))
        result="FAIL: test_count (regression)\nAssertionError: sample\nRan 1 test in 0.1s\nFAILED (failures=1)\n"
        self.assertEqual(check(1,result),"failure")
        self.assertEqual(check(0,"Ran 1 test in 0.1s\nOK\n"),"pass")
        for out in ("Ran 1 test in 0.1s\nOK (skipped=1)\n","Ran 0 tests in 0.1s\nOK\n"):
            self.assertEqual(check(0,out),"invalid")
        for out in (result.replace("AssertionError","TypeError"),result.replace("test_count","test_any")):
            self.assertEqual(check(1,out),"invalid")

    def test_cannot_modify_old_assertions_or_ignore_tests(self):
        code=ORIGINAL+'#[cfg(test)]\nmod tests {\n  #[test]\n  fn old() { let value=3; assert_eq!(value,3); }\n}\n'
        base={SRC:code}
        case=repro.Case.parse([edit(SRC,"",RUST)],{SRC},base,())
        case.check_repair(base,{SRC:code.replace("{ 2 }","{ 3 }")})
        for change in [code.replace("let value=3","let value=4"),
                       code.replace("#[test]","#[ignore]\n  #[test]"),
                       code.replace("#[cfg(test)]","#[cfg(not(test))]")]:
            with self.assertRaises(c.RetryDiff):
                case.check_repair(base,{SRC:change})
        python={PY:"def count(): return 2\ndef test_before(): assert count()==2\n"}
        case=repro.Case.parse([edit(PY,"",PYTHON)],{PY},python,())
        with self.assertRaises(c.RetryDiff):
            case.check_repair(python,{PY:python[PY].replace("==2","==3")})

    def test_python_immutable_bound_case(self):
        data={PY:"def count(): return 2\n"}
        case=repro.Case.parse([edit(PY,"",PYTHON)],{PY},data,())
        tested=case.attach(data,data,())
        self.assertTrue(repro.registered(case.path,tested))
        a.wiring(data,tested)
        self.assertRaises(c.Failure,case.attach,data,data,("updated",))
        self.assertRaises(c.RetryDiff,case.attach,{**tested,case.path:""},data,(),existing=True)
        self.assertRaises(c.RetryDiff,case.check_repair,tested,{**tested,case.path:""})
        self.assertRaises(c.RetryDiff,case.check_repair,tested,{**tested,"extensions/plugin_z.py":""})

    def test_container_prohibits_network_and_no_actual_settings(self):
        for path,code,target in [(SRC,RUST,"cargo"),(PY,PYTHON,"python3")]:
            base={path:ORIGINAL if path==SRC else "def count(): return 2\n"}
            case=repro.Case.parse([edit(path,"",code)],{path},base,())
            folder=self.enterContext(c.tempfile.TemporaryDirectory())
            with patch.object(c,"ROOT",Path(folder)),patch.object(c,"inspect",return_value="mock"), \
                    patch.object(privacy_fix,"policy",return_value=()),patch.object(c,"container",return_value="pass") as run:
                self.assertEqual(repro.run(case,case.attach(base,base,()),c.Work(),before=True),"pass")
                args=run.call_args.args
                self.assertEqual(args[args.index("--network")+1],"none")
                self.assertEqual(args[args.index("--entrypoint")+1],target)
                self.assertFalse(any(x in args for x in ["sh","bash"]))
                self.assertNotIn(code,str(args))
                self.assertTrue(all("private" not in x and "docker.sock" not in x for x in args))
                self.assertEqual(list(Path(folder).iterdir()),[])


class Flow(unittest.TestCase):
    def setUp(self):
        self.job=progress.Progress()
        self.job.setUp()
        self.addCleanup(self.job.doCleanups)
        self.source=c.RELEASES/"base"/SRC
        self.source.write_text(ORIGINAL)
        self.probe=reply(edit(SRC,"",RUST),base="probe")
        self.fix=reply(edit(SRC,"{ 2 }","{ 3 }"))

    def run_flow(self,verdicts,steps):
        with patch.object(c,"ask",side_effect=steps) as ask, \
                patch.object(repro,"run",side_effect=verdicts) as runner:
            self.job.start()
            self.assertEqual(self.source.read_text(),ORIGINAL)
            c.deploy.assert_not_called()
            return c.read(c.STATE),runner,ask

    def test_failure_patch_failure_partial_fix_and_full_verification(self):
        wrong=reply(edit(SRC,"{ 2 }","{ 4 }"))
        second=reply(edit(SRC,"{ 4 }","{ 3 }"),base="candidate")
        state,run,ask=self.run_flow(["failure","failure","pass"],
                                  [progress.read_line(1),self.probe,wrong,second])
        self.assertEqual(run.call_count,3)
        self.assertEqual([x.kwargs["before"] for x in run.call_args_list],[True,False,False])
        for x in run.call_args_list:
            self.assertEqual(x.args[1][SRC].count(RUST),1)
        self.assertIn("同一断言",str(ask.call_args))
        self.assertIn(RUST,state["pending"]["diff"])
        self.assertNotIn("{ 4 }",state["pending"]["diff"])
        self.assertIn("复现",state["pending"]["summary"])
        self.assertEqual(c.verify.call_count,1)
        self.job.author.assert_called_once()

    def test_preflight_before_any_execution(self):
        with patch.object(pub,"preflight",side_effect=pub.Blocked("blocked")):
            state,run,_=self.run_flow([],[progress.read_line(1)]+[self.probe]*3)
        run.assert_not_called()
        self.assertNotIn("pending",state)
        c.verify.assert_not_called()

    def test_new_reads_cannot_reset_repro_limit(self):
        state,run,_=self.run_flow(["invalid","pass","pass"],
                 [progress.read_line(1),self.probe,progress.read_line(2),self.probe,self.probe,self.probe])
        self.assertEqual(run.call_count,3)
        self.assertNotIn("pending",state)
        self.assertIn("未复现",state["status"])
        c.verify.assert_not_called()

    def test_change_or_pause_does_not_restore_case_or_summary(self):
        job=c.Work()
        job.case,job.guidance,job.debug="private-case","private-advice",True
        saved=job.checkpoint("复现","prod",{SRC:ORIGINAL})
        self.assertNotIn("private-",str(saved))
        rebuilt=c.Work(saved=saved["work"])
        self.assertTrue(rebuilt.debug)
        self.assertIsNone(rebuilt.case)
        self.assertFalse(rebuilt.guidance)
        job.additions.append("新要求")
        self.assertFalse(job.checkpoint("新要求","prod",{SRC:ORIGINAL})["work"].get("require_repro"))


class Consent(unittest.TestCase):
    def setUp(self):
        import test_workbench
        self.desk=test_workbench.Desk()
        self.desk.setUp()
        self.addCleanup(self.desk.doCleanups)
        (c.RELEASES/"base"/SRC).write_text(ORIGINAL)
        self.events=self.enterContext(patch.object(repro,"counters",repro.Counters()))
        self.plan=reply(edit(SRC,"",RUST),base="probe")
        self.patch=reply(edit(SRC,"{ 2 }","{ 3 }"))
        self.events.observe("plugins")
        self.owner="local-window"

    def choose(self,name,group=None):
        import dialogue
        if group is None:
            self.desk.start()
        else:
            with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
                self.desk.listener.send("修改提示",group)
        listing=self.desk.send("debugList",principal=self.owner)
        self.assertEqual(listing["paths"],[repro.LABEL,repro.KINDS["plugins"][0]])
        self.assertNotIn("preview",str(self.desk.view()))
        ref=dict(ticket=listing["ticket"],principal=self.owner)
        item=self.desk.send("sourcePreview",**ref,module=name,page="1")
        self.assertEqual(item["preview"],self.events.preview(name))
        view=self.desk.view()
        return dict(op="sourceStart",room=view["room"],revision=view["revision"],permit=item["permit"],**ref)

    def exercise(self,group=None,label=repro.LABEL):
        with patch("source_grant.basis",side_effect=AssertionError("unexpected private code")):
            start=self.choose(label,group)
            note=self.events.preview(label)
            with patch.object(c,"ask",side_effect=[progress.read_line(1),self.patch,self.plan,self.patch]) as ask, \
                    patch.object(repro,"run",side_effect=["failure","pass"]) as run:
                self.assertIn("error",self.desk.hub.handle({**start,"principal":"wrong"}))
                self.assertEqual(self.desk.hub.handle(start),dict(accepted=True))
                self.desk.running[0].result(4)
            self.assertEqual(self.desk.view()["mode"],"pending")
            self.assertEqual(run.call_count,2)
            self.assertIn("须先用 base=probe",str(ask.call_args_list))
            self.assertNotIn(note,str(ask.call_args_list))
            if label!=repro.LABEL:
                self.assertIn(repro.specified(label),ask.call_args_list[0].args[0])
            if label==repro.LABEL:
                self.assertNotIn(repro.KINDS["plugins"][1],str(ask.call_args_list))
            for ref in [note,start["permit"],start["ticket"]]:
                self.assertNotIn(ref,str(c.read(c.STATE))+str(self.desk.out)+(c.APP/"access/private/maintenance.json").read_text())
            self.assertIn("error",self.desk.hub.handle(start))
            c.deploy.assert_not_called()

    def automatic(self,group=None):
        import dialogue
        self.events.observe("health")
        self.events.observe("chat")
        with patch.object(self.events,"candidates",wraps=self.events.candidates) as snapshot:
            if group is None:
                self.desk.start()
            else:
                with patch.object(dialogue,"classify",return_value=dict(intent="propose",plan="修复提示")):
                    self.desk.listener.send("修改提示",group)
            snapshot.assert_not_called()
            self.assertEqual(self.desk.view()["mode"],"draft")
            self.assertIsNone(self.desk.hub.reference)
            with patch.object(c,"ask",side_effect=[progress.read_line(1),self.plan,self.patch]) as ask, \
                    patch.object(repro,"run",side_effect=["failure","pass"]) as runner:
                if group is None:
                    self.desk.send("start")
                else:
                    self.desk.listener.send("同意",group)
            self.assertEqual(self.desk.view()["mode"],"pending")
            snapshot.assert_called_once_with()
        self.assertEqual(runner.call_count,2)
        note=repro.suggested(repro.CASES["health"])
        prompts=[item.args[0] for item in ask.call_args_list]
        self.assertNotIn(note,prompts[0])
        self.assertIn(note,prompts[1])
        for key in repro.KINDS:
            self.assertNotIn(repro.fixed_note(key,0),str(prompts))
            if key!="health":
                self.assertNotIn(repro.suggested(repro.CASES[key]),str(prompts))
        self.assertNotIn(note,str(c.read(c.STATE))+str(self.desk.out)+str(self.desk.view()))
        c.verify.assert_called_once()
        c.deploy.assert_not_called()

    def test_normal_qq_approval_needs_no_second_grant(self):
        self.automatic(55)

    def test_normal_web_approval_needs_no_second_grant(self):
        self.automatic()

    def test_fixed_summaries_scope_expiry_and_restart(self):
        import source_grant
        counters=repro.Counters()
        with patch.object(time,"monotonic",return_value=1):
            for tag in ["chat","plugins","health",MUTED]:
                counters.observe(tag)
            frozen=counters.candidates()
            self.assertEqual(frozen,frozenset(repro.CASES.values()))
            counters.observe("chat")
            self.assertEqual(counters.candidates(),frozen)
        self.assertFalse(repro.Counters().candidates())
        with patch.object(time,"monotonic",return_value=1+repro.WINDOW):
            self.assertFalse(counters.candidates())
        for path,expected in [(a.RUST,"chat"),(SRC,"health"),(PY,"plugins"),
                              ("src/channel/qq/extensions.rs","plugins"),("interfaces/business.md",None)]:
            self.assertEqual(repro.relevant(frozen,path),(repro.suggested(repro.CASES[expected]),) if expected else ())
        self.assertFalse(repro.relevant({"chat":MUTED},a.RUST))
        job=c.Work()
        job.reference_policy=c.digest([])
        job.regressions=frozen.copy()
        job.last_read=[(SRC,0,1)]
        note=source_grant.supplement(job,(),{})
        self.assertTrue(note)
        self.assertNotIn(note,str(job.checkpoint("修复","v1",{SRC:ORIGINAL})))
        self.assertRaises(c.ProtectedEdit,source_grant.check_copy,job,[note.split("。")[0]])
        job.clear_reference()
        self.assertFalse(job.regressions)
        self.assertFalse(source_grant.supplement(job,(),{}))

    def test_priority_has_no_live_metadata_or_operator_input(self):
        for kind,(label,_) in repro.KINDS.items():
            events=repro.Counters()
            choice=repro.specified(label)
            with patch.object(time,"monotonic",return_value=18):
                for n in range(6):
                    events.observe(kind)
                    self.assertEqual(events.candidates(),{repro.CASES[kind]})
                    self.assertNotIn(events.preview(label),choice)
                    self.assertIn(repro.CASES[kind],choice)
                    self.assertFalse(any(frag in choice for frag in repro.BUCKETS))
        self.assertEqual(repro.suggested(MUTED),"")
        self.assertEqual(repro.specified(repro.LABEL),"")
        self.assertRaises(c.Failure,repro.specified,MUTED)

    def test_web_without_fault(self):
        self.exercise()

    def test_qq_with_one_approved_fault(self):
        self.exercise(55,repro.KINDS["plugins"][0])

    def test_supplement_and_category_change_invalidate_preview(self):
        start=self.choose(repro.KINDS["plugins"][0])
        self.events.observe("plugins")
        with patch.object(c,"ask") as ask:
            self.desk.hub.handle(start)
            self.desk.running[0].result(3)
            ask.assert_not_called()
        self.assertEqual(self.desk.view()["mode"],"draft")
        c.verify.assert_not_called()

    def test_changed_draft_and_wrong_channel_cannot_consume(self):
        start=self.choose(repro.LABEL)
        self.assertIn("error",self.desk.hub.handle(dict(start,room="group")))
        state=c.read(c.STATE)
        state["draft"]["plan"]+="，新增条件"
        c.save(c.STATE,state)
        self.assertIn("error",self.desk.hub.handle(start))
        c.verify.assert_not_called()

    def test_regular_start_does_not_attach_events(self):
        self.desk.start()
        with patch.object(c,"ask",side_effect=[progress.read_line(1),self.patch]) as ask, \
                patch.object(repro,"run") as run:
            self.desk.send("start")
        self.assertEqual(self.desk.view()["mode"],"pending")
        self.assertNotIn(repro.KINDS["plugins"][1],str(ask.call_args_list))
        run.assert_not_called()
