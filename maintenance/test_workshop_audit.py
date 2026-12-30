"""The audit can explain a refusal, but can never grant publication."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import controller as c
import listener
import test_workshop as fixture
import workshop as w
import workshop_audit as a


class History(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.day=date.today().isoformat()
        self.commit="b"*40

    def trace(self):
        t=a.Trail()
        t.bind(self.root,self.commit,self.day)
        return t

    def test_only_closed_codes_in_browser(self):
        t=self.trace()
        t.record("arbitrary text")
        t.save("private")
        self.assertNotIn("arbitrary text",t.path.read_text())
        self.assertNotIn("arbitrary text",str(a.recent(self.root)))
        self.assertEqual(t.path.stat().st_mode & 0o077,0)
        self.assertEqual(t.path.parent.stat().st_mode & 0o077,0)
        for key,value in (("status","untrusted"),("steps",[["first","local",["untrusted"]]]),
                          ("date","untrusted"),("steps",[["untrusted","local",["failure"]]]),
                          ("steps",[[{},None,[]]]),("extra","untrusted")):
            doc=json.loads(t.path.read_text())
            t.path.write_text(json.dumps({**doc,key:value}))
            self.assertEqual(a.recent(self.root),[])
            self.assertFalse(self.trace().available)
            t.path.write_text(json.dumps(doc))

    def test_refuse_file_symlink(self):
        t=self.trace()
        other=self.root/"unrelated"
        other.write_text("untouched")
        t.path.symlink_to(other)
        t.record("invalid")
        self.assertFalse(t.available)
        self.assertEqual(other.read_text(),"untouched")
        self.assertEqual(a.recent(self.root),[])

    def test_reject_linked_root(self):
        (self.root/"workshop-audit").symlink_to(self.root)
        t=self.trace()
        self.assertFalse(t.available)
        t.record("failure")
        self.assertEqual(a.recent(self.root),[])
        self.assertEqual(list(self.root.glob("*.json")),[])

    def test_history_survives_new_run(self):
        for idx in range(22):
            self.commit=f"{idx:040x}"
            t=self.trace()
            t.phase="first"
            t.record("title_length")
            t.save("retry")
            again=self.trace()
            again.phase="rewrite"
            again.gate="review"
            again.record("approved")
            again.save("posted")
        shown=a.recent(self.root)
        self.assertEqual(len(shown),20)
        self.assertEqual(len(list(t.path.parent.glob("*.json"))),22)
        for row in shown:
            self.assertEqual(row["status"],"已发布")
            self.assertEqual([s["phase"]for s in row["steps"]],["首稿","重写稿"])

    def test_workbench_size_and_retries(self):
        codes = ["privacy_both_identity", "facts_body_parameter", "focus_both_minor",
                 "scope_title_activation"]
        for idx in range(12):
            self.commit=f"{idx:040x}"
            t=self.trace()
            t.phase,t.gate="first","review"
            t.record(*codes)
            t.phase="rewrite"
            t.record("facts_body_effect")
            t.gate="proof"
            for _ in range(15):
                t.record("remote")
                t.record("timeout")
            self.assertEqual(t.steps[:2], [["first","review",codes],
                                           ["rewrite","review",["facts_body_effect"]]])
            a._write(t.path,dict(date=self.day,status="private",
                                 steps=[["first","review",codes]]*24))
        rows=a.recent(self.root)
        self.assertTrue(0<len(rows)<12)
        self.assertEqual(len(rows[0]["steps"]),24)
        self.assertLessEqual(len(json.dumps(rows,ensure_ascii=False).encode()),a.VIEW_BYTES)
        self.assertEqual(len(list(t.path.parent.glob("*.json"))),12)

    def test_all_model_failures_explained(self):
        self.assertFalse(w.review_issues(w.APPROVAL))
        for axis, prop in w.VERDICT["properties"].items():
            self.assertEqual(prop["enum"][0],w.APPROVAL[axis])
            for err in prop["enum"][1:]:
                self.assertIn(axis+"_"+err,a.ISSUES)
                self.assertEqual(w.review_issues(dict(w.APPROVAL,**{axis:err})),(axis+"_"+err,))
        for value in ("invented",False,["safe"],None):
            self.assertEqual(w.review_issues(dict(w.APPROVAL,privacy=value)),("verdict",))
        self.assertEqual(w.review_issues(dict(w.APPROVAL,notes="free text")),("verdict",))


class Report(unittest.TestCase):
    def setUp(self):
        f=self.f=fixture.Delivery()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.draft=dict(label="雪球上天了",text="新雪球落下来还会打滚。")

    def latest(self):
        view=a.recent(self.f.root)
        self.assertEqual(len(view),1)
        row=view[0]
        self.assertEqual(row["commit"],self.f.repo.fetch()[:12])
        return row

    def test_rounds_and_qq_summary(self):
        f=self.f
        f.ask.side_effect=[self.draft,dict(w.APPROVAL,scope="title_product",focus="body_minor"),
                           fixture.COPY,dict(w.APPROVAL,facts="body_parameter",scope="both_permission")]
        result=c.publish_active()
        self.assertIn("未通过事实核对",result)
        self.assertFalse(f.files())
        row=self.latest()
        first,second=row["steps"]
        self.assertIn("标题",str(first))
        self.assertIn("配套细节",str(first))
        self.assertIn("生效条件",str(second))
        self.assertIn("适用对象",str(second))
        self.assertNotIn("生效条件",result)
        self.assertNotIn(self.draft["text"],str(f.ask.call_args_list[2:]))
        self.assertNotIn("title_product",f.ask.call_args_list[2].args[0])
        for private in [self.draft["text"],fixture.COPY["text"]]:
            for where in [str(row),c.STATE.read_text(),(f.root/"note-receipt.json").read_text(),
                          next((f.root/"workshop-audit").glob("*.json")).read_text()]:
                self.assertNotIn(private,where)
        for teacher in [True,False]:
            notice=listener.maintenance_notice(c.deployment_status(c.read(c.STATE)),teacher)
            self.assertIn("未通过事实核对",notice)
            self.assertEqual(notice.count("⚙"),1)
            self.assertNotIn("body_parameter",notice)
        c.publish_active()
        self.assertEqual(f.ask.call_count,4)
        self.assertEqual(self.latest(),row)

    def test_local_guard_before_reviewer(self):
        f=self.f
        w.p.private_literals.return_value=["雪团"]
        bad=dict(self.draft,label="昵称叫雪团")
        f.ask.side_effect=[bad,fixture.COPY,w.APPROVAL]
        self.assertIn("已写入",c.publish_active())
        first,second=self.latest()["steps"]
        self.assertIn("敏感",str(first))
        self.assertEqual(first["stage"],"本地检查")
        self.assertTrue(second["passed"])
        self.assertNotIn(bad["label"],str(f.ask.call_args_list))
        self.assertEqual(len(f.files()),1)

    def test_storage_failure_is_safe(self):
        f=self.f
        f.ask.side_effect=[self.draft,dict(w.APPROVAL,facts="body_story")]
        with patch.object(a,"_write",side_effect=OSError("private text")):
            self.assertIn("未通过事实",c.publish_active())
        self.assertFalse(f.files())
        self.assertTrue(c.read(c.STATE)["publication"]["note"]["audit_missing"])
        self.assertNotIn("private text",c.STATE.read_text())
        c.publish_active()
        self.assertEqual(f.ask.call_count,2)

    def test_keep_reason_after_timeout(self):
        f=self.f
        f.ask.side_effect=[self.draft,dict(w.APPROVAL,privacy="body_quote"),TimeoutError("not logged")]
        self.assertIn("手记未确认",c.publish_active())
        self.assertIn("重写中断",c.publish_active())
        row=self.latest()
        self.assertIn("私人消息",str(row))
        self.assertIn("超时",str(row))
        self.assertNotIn("not logged",str(row))
        self.assertEqual(f.ask.call_count,3)
        self.assertFalse(f.files())

    def test_no_free_text_in_log(self):
        f=self.f
        f.ask.side_effect=[self.draft,dict(w.APPROVAL,details="unfiltered words")]
        self.assertIn("未通过审核格式",c.publish_active())
        self.assertNotIn("unfiltered words",str(self.latest()))
        self.assertFalse(f.files())
