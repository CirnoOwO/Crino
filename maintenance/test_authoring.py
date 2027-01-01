"""Synthetic editor, compiler outcomes and a throw-away release."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import authoring as a
import controller as c
import overlay
import privacy_fix as fix
import publisher as p
import test_progress as progress

ENTRY=a.RUST
PLUGIN="src/channel/qq/plugin_ice.rs"
ADD="extensions/plugin_ice.py"
TEST="extensions/test_plugin_ice.py"
PY=a.PYTHON[0]
BASE={ENTRY:"mod existing;\nfn receive() {}\n",PY:"import math\n", "Cargo.toml":'[dependencies]\nserde="x"\n'}
CODE="pub fn frost() -> bool { true }\n"


def edit(file,before,after):
    return dict(file=file,before=before,after=after)


def answer(*edits,base="baseline"):
    return dict(edits=list(edits),base=base,panel=dict(mode="internal",keys=[]),summary="调整已有处理")


def read(file=ENTRY):
    return dict(edits=[],reads=[dict(file=file,first=1,last=8)])


class Modules(unittest.TestCase):
    def test_new_modules_project_and_publish(self):
        old={**BASE,ENTRY:"fn legacy_only() {}\n"+BASE[ENTRY]}
        # Use the shared last line with anchors away from the differing section.
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=[
            read(),read(PY),read(a.GUIDE),
            answer(edit(ENTRY,"fn receive()", "mod plugin_ice;\nfn receive()"),
                   edit(PLUGIN,"",CODE),edit(PY,"import math","import math\nimport plugin_ice"),
                   edit(ADD,"","def run(): return True\n"),
                   edit(TEST,"","import unittest\nimport plugin_ice\nclass Ice(unittest.TestCase):\n"
                                "    def test_ice(self): self.assertTrue(plugin_ice.run())\n"))
        ]) as model:
            w=c.Work()
            w.editor=BASE
            result,diff,_=c.generate(old,"调整已有处理",work=w)
        self.assertEqual(result[PLUGIN],CODE)
        self.assertIn("--- /dev/null\n+++ "+PLUGIN,diff)
        self.assertIn("fn legacy_only",result[ENTRY])
        self.assertNotIn("legacy_only",str(model.call_args_list)+diff)
        self.assertIn("serde",model.call_args.args[0])
        self.assertNotIn('serde="x"',model.call_args.args[0])
        now=overlay.project(BASE,old,result)
        self.assertEqual(overlay.project(old,BASE,now),result)
        changes=p.plan(BASE,BASE,now,())
        self.assertEqual(changes[PLUGIN],(None,CODE))
        self.assertEqual(changes[ADD],(None,result[ADD]))
        self.assertEqual(changes[TEST],(None,result[TEST]))
        again={**now,PLUGIN:CODE.replace("true","false")}
        self.assertEqual(p.plan(BASE,now,again,()),{PLUGIN:(CODE,again[PLUGIN])})
        with self.assertRaises(p.Blocked):
            p.plan(BASE,now,BASE,())
        with self.assertRaises(p.Blocked):
            overlay.project(BASE,old,{**result,ADD:"fn legacy_only() {}\n"})

    def test_namespace_restrictions(self):
        for path in ("src/channel/qq/../plugin_x.rs","src/plugin_x.rs","src/channel/qq/plugin_private.rs",
                     "extensions/plugin_secret.py","extensions/plugin_a.pyc","extensions/plugin_name.rs",
                     "plugins/sk/plugin_x.py","maintenance/plugin_demo.py","access/plugin_ice.py",
                     "extensions/requests.py","extensions/Plugin_sun.py","src/channel/qq/plugin_auth.rs",
                     "src/channel/qq/plugin_.rs", "extensions//plugin_x.py", "extensions/plugin_x.py\n"):
            with self.subTest(path=path):
                with self.assertRaises(c.Failure):
                    c.check_edits(BASE,[edit(path,"","new")])
                with self.assertRaises(p.Blocked):
                    p.plan(BASE,BASE,{**BASE,path:"anything"},())
        self.assertFalse(a.creation(ADD,{**BASE,ADD.upper():"existing"}))
        self.assertFalse(a.creation(ADD,BASE,["ice"]))
        for file in [ADD,ENTRY]:
            with self.assertRaises(c.Failure):
                c.check_edits({**BASE,ADD:"previous"},[edit(file,"","overwrite")])
        with self.assertRaises(p.Blocked):
            c.check_edits(BASE,[edit(ADD,"","target = 'unsafe'")],repair=fix.Repair(["unsafe"]))
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",return_value=answer(edit(PLUGIN,"",CODE))):
            with self.assertRaises(c.Failure):
                c.generate(BASE,"修复提示")

    def test_no_orphaned_modules(self):
        for file in [PLUGIN,ADD,TEST,"src/channel/qq/test_plugin_ice.rs"]:
            with self.subTest(file=file),self.assertRaises(c.RetryDiff):
                a.wiring(BASE,{**BASE,file:"pass"})
        with self.assertRaises(c.RetryDiff):
            a.wiring(BASE,{**BASE,ADD:"pass",PY:"# import plugin_ice"})
        for dummy in ('/*\nmod plugin_ice;\n*/', 'const SAMPLE: &str = r#"\nmod plugin_ice;\n"#;',
                      '#[cfg(test)]\nmod plugin_ice;'):
            with self.subTest(dummy=dummy),self.assertRaises(c.RetryDiff):
                a.wiring(BASE,{**BASE,PLUGIN:CODE,ENTRY:dummy})
        a.wiring(BASE,{**BASE,PLUGIN:CODE,"src/channel/qq/test_plugin_ice.rs":"#[test] fn works() {}",
                       ENTRY:"mod plugin_ice;\n#[cfg(test)]\nmod test_plugin_ice;\n"})

    def test_controls_and_authorization_are_read_only(self):
        for path in ["src/core/config.rs","src/permissions.rs","src/channel/qq/access.rs",
                     "src/runtime/endpoint/approvals.rs","src/secrets.rs","maintenance/controller.py",
                     "access/controls.py","deploy/compose.yaml","src/channel/qq/authorization.rs"]:
            with self.subTest(path=path),self.assertRaises(c.Failure):
                c.check_edits({path:"original"},[edit(path,"original","changed")])
            with self.assertRaises(p.Blocked):
                p.plan({path:"original"},{path:"original"},{path:"changed"},())

    def test_conflicting_partial_repair_has_only_confirmed_public_positions(self):
        path=progress.PATH
        before={path:"top\none\npublic\nthree\nend\n"}
        live={path:"top\none\nconcealed_line\nextra\nthree\nend\n"}
        prior={path:before[path].replace("top","new top\nmore")}
        staged=fix.restore_private(live,before,prior,())
        work=c.Work()
        work.editor=before
        work.repair=(prior,staged,c.digest(staged),())
        steps=[read(path),answer(edit(path,"three","discarded"),base="candidate"),
               answer(edit(path,"end","done"),base="candidate")]
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=steps) as model:
            result,diff,summary=c.generate(live,"修正已有结果",work=work)
        last=model.call_args.args[0]
        self.assertIn("附近可改 L1、L5",last)
        self.assertIn("返修版",last)
        self.assertNotIn("concealed_line",last+diff)
        self.assertNotIn("discarded",last+diff)
        self.assertIn("合并冲突",summary)
        self.assertIn("局部返修",summary)
        self.assertIn("new top\nmore",result[path])
        self.assertIn("done",result[path])
        self.assertIn("concealed_line",result[path])

    def test_ambiguous_text_only_shows_real_editor_context(self):
        old="fn repeat() {}\nfn begin() {}\nfn repeat() {}\n"
        steps=[read(),answer(edit(ENTRY,"fn repeat() {}","never_reuse")),
               answer(edit(ENTRY,"fn begin() {}","fn begin() { return; }"))]
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=steps) as model:
            result,diff,_=c.generate({ENTRY:old},"修正现有逻辑")
        self.assertIn("公开定位片段",model.call_args.args[0])
        self.assertNotIn("never_reuse",str(model.call_args_list)+diff)
        self.assertIn("return;",result[ENTRY])

    def test_guide_is_not_an_edit_target(self):
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=[
            read(a.GUIDE),answer(edit(a.GUIDE,"业务","private"))]):
            with self.assertRaises(c.Failure):
                c.generate(BASE,"调整提示")

    def test_repair_from_unreviewed_base_is_impossible(self):
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=[
            read(),answer(edit(ENTRY,"receive","ok"),base="candidate")]):
            with self.assertRaises(c.Failure):
                c.generate(BASE,"更新提示")

    def test_untrusted_test_output_never_reaches_disk_or_workbench(self):
        hidden="fictional untrusted output"
        job=c.Work()
        view={ENTRY:"fn run() {}\n"}
        job.submitted=(view,view,c.digest(view),())
        with tempfile.TemporaryDirectory() as tmp, patch.object(c,"ROOT",Path(tmp)), \
                patch.object(c,"ACTIVE_JOB",job), patch.object(c.feed,"emit") as emit, \
                patch.object(c.feed,"execute") as execute:
            out="test result: FAILED. 2 passed; 1 failed; "+hidden+"\nRan 3 tests in 0.1s\n"
            execute.return_value=c.subprocess.CompletedProcess([],1,out,
                    hidden+f"\nerror[E0308]\n --> {ENTRY}:1:2\n")
            with self.assertRaises(c.Failure):
                c.run("run","synthetic",log="rust")
            self.assertNotIn(hidden,str(emit.call_args_list)+str(job.diagnostic))
            self.assertIn("E0308",str(job.diagnostic))
            self.assertIn("2 passed",emit.call_args.args[-1].stdout)
            self.assertEqual((Path(tmp)/"rust.log").read_text(),"failed")
            execute.return_value=c.subprocess.CompletedProcess([],0,hidden,hidden)
            self.assertEqual(c.run("run","synthetic",log="plugins"),"")
            self.assertEqual((Path(tmp)/"plugins.log").read_text(),"passed")
            self.assertIsNone(job.diagnostic)

    def test_hidden_diagnostics_are_not_passed_through(self):
        view={ENTRY:"fn shared() {}\nfn other() {}\n"}
        files={ENTRY:"fn hidden() {}\n"+view[ENTRY]}
        log=f"error[E0308]\n --> {ENTRY}:1:2\n --> {ENTRY}:3:2\nprivate user text\n"
        count,note=a.diagnostics("rust",log,files,view,())
        self.assertEqual(count,1)
        self.assertIn("类型",note)
        self.assertNotIn("private user",note)
        self.assertIn(ENTRY+":2",note)
        self.assertNotIn(ENTRY+":1",note)
        self.assertNotIn(ENTRY+":3",note)

    def test_retry_context_only_from_shared_source(self):
        rows=["fn good() {}\n",c.HIDDEN+"\n","fn other() {}\n"]
        block=a.nearby({ENTRY:rows},{ENTRY:[[1,1],[3,3]]},ENTRY,2)
        self.assertIn("good",block)
        self.assertIn("other",block)
        self.assertNotIn(c.HIDDEN,block)
        self.assertFalse(a.nearby({ENTRY:rows},{ENTRY:[]},ENTRY,2))


class Repair(unittest.TestCase):
    def setUp(self):
        self.case=progress.Progress()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        (c.ROOT/"rust.log").write_text("not for any model\nerror[E0308]\n --> src/main.rs:2:3\n")

    def test_real_workflow_only_patches_failed_part(self):
        c.verify.side_effect=[c.Failure("步骤未通过：rust"), ("image","id")]
        pth=progress.PATH
        edits=[progress.read_line(1),
               answer(edit(pth,"original","first fixed"),edit(pth,"line 2\n","second broken\n")),
               progress.read_line(2),answer(edit(pth,"second broken","second fixed"),base="candidate")]
        with patch.object(c,"ask",side_effect=edits) as model:
            self.case.start()
        prompt=model.call_args.args[0]
        self.assertIn("base=candidate",prompt)
        self.assertIn("second broken",prompt)
        self.assertNotIn("not for any model",prompt)
        pending=c.read(c.STATE)["pending"]
        self.assertIn("+first fixed",pending["diff"])
        self.assertIn("+second fixed",pending["diff"])
        self.assertNotIn("second broken",pending["diff"])
        self.assertTrue((c.RELEASES/pending["id"]/pth).read_text().startswith("first fixed\nsecond fixed\n"))
        self.assertEqual(c.verify.call_count,2)
        self.assertIn("局部返修",pending["summary"])
        self.assertEqual(self.case.author.call_args.args[1],pending["diff"])
        c.deploy.assert_not_called()

    def test_privacy_rejection_cannot_poison_the_checkpoint(self):
        c.verify.side_effect=[c.Failure("步骤未通过：rust"), ("image","id")]
        pth=progress.PATH
        value="synthetic"+"_guard"
        steps=[progress.read_line(1),progress.change("safe interim"),
               answer(edit(pth,"safe interim",value),base="candidate"),
               answer(edit(pth,"safe interim","safe final"),base="candidate")]
        with patch.object(fix,"policy",return_value=[value]),patch.object(c,"ask",side_effect=steps) as model:
            self.case.start()
        self.assertNotIn(value,model.call_args.args[0])
        self.assertNotIn(value,str(c.read(c.STATE)))
        self.assertIn("safe final",c.read(c.STATE)["pending"]["diff"])
        self.assertEqual(c.verify.call_count,2)

    def test_no_intermediate_on_disk_or_resume(self):
        work=c.Work()
        work.guidance="temporary reference"
        work.repair=work.submitted=({"src/main.rs":"temporary body"}, {}, "snapshot", ())
        checkpoint=work.checkpoint("demo","synthetic",BASE)
        self.assertNotIn("temporary",str(checkpoint))
        resumed=c.Work(saved=checkpoint["work"])
        self.assertIsNone(resumed.repair)
        self.assertIsNone(resumed.submitted)
        self.assertEqual(resumed.guidance,"")
