"""Run the actual candidate and one-use confirmation path with dummy service calls."""
import concurrent.futures
import shutil
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

import controller as c
import daemon
import listener
import panel
import publisher as p
import self_review as sr
import suggestions
import test_classroom as tc
import workbench


BEFORE={"src/label.rs":'pub const LABEL: &str = "队列中";\n'}
AFTER={"src/label.rs":'pub const LABEL: &str = "正在排队";\n'}
TASK="把排队状态提示从队列中改为正在排队"
YES={k:True for k in sr.VERDICTS}


def write(release,files):
    for name,text in files.items():
        path=c.RELEASES/release/name
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(text)


def setup(case):
    case.enterContext(patch.object(c,"RELEASES",c.ROOT/"releases"))
    case.enterContext(patch.object(c,"COMPOSE",c.ROOT/"compose.test"))
    c.COMPOSE.write_text("old")
    for release in ("initial",case.state["active"]):
        write(release, BEFORE)
    cursor=dict(initial=c.digest(BEFORE),version=case.state["active"],hash=c.digest(BEFORE))
    c.save(p.ROOT/"cursor.json",cursor)
    case.enterContext(patch.object(shutil,"disk_usage",return_value=SimpleNamespace(free=2**32)))
    case.apis={}
    for name,value in (("production","same"),("verify",("image","id")),("inspect","id"),
                       ("track_candidate",None),("run","id"),("health",None),("render","new"),
                       ("switch",None),("retain_images",None),("publish_active",None),
                       ("author_check",None),("workshop_ticket",{}),("generate",(AFTER,"clean patch","修改提示"))):
        case.apis[name]=case.enterContext(patch.object(c,name,return_value=value))
    case.enterContext(patch.object(c.panel,"transition",return_value=None))
    case.enterContext(patch.object(c,"ACTIVE_JOB",None))
    case.enterContext(patch.object(workbench.feed,"sink",Mock()))
    case.enterContext(patch.object(workbench,"record"))
    case.enterContext(patch.object(suggestions.faults,"observe"))
    case.sent=[]


class Autonomy(tc.School):
    def setUp(self):
        super().setUp()
        setup(self)
        self.ask.side_effect=None
        self.ask.return_value=YES.copy()

    def explicit(self, text=TASK, group=None):
        item=dict(id=1,text="/维护 修改 "+text)
        if group:
            item.update(group_id=group)
        daemon.execute(item,self.sent.append)
        return c.read(c.STATE)

    def manual(self,state):
        self.assertIn("pending",state)
        self.assertEqual(state["active"],self.state["active"])
        self.apis["switch"].assert_not_called()
        self.apis["publish_active"].assert_not_called()

    def test_owner_review_and_commit_once(self):
        def review(prompt,**options):
            self.apis["verify"].assert_called_once()
            self.apis["switch"].assert_not_called()
            self.assertTrue(options["privacy_review"])
            self.assertIn(TASK,prompt)
            self.assertIn('正在排队',prompt)
            self.assertEqual(prompt.count(panel.NOTICES), 1)
            self.assertIn("correct 与 tested", prompt)
            return YES
        self.ask.side_effect=review
        state=self.explicit(group=55)
        self.assertNotEqual(state["active"],self.state["active"],self.sent)
        self.assertNotIn("pending",state)
        self.assertFalse(c.JOURNAL.exists())
        self.apis["switch"].assert_called_once_with("new",["cirno"])
        self.apis["publish_active"].assert_called_once()
        self.assertTrue(any("寺子屋自审通过" in n for n in self.sent))
        self.assertIsNone(sr.begin(state,None,None))
        self.explicit(group=55)
        self.apis["switch"].assert_called_once()

    def test_unlimited_does_not_skip_review(self):
        self.state["draft"]=dict(group=None,task=TASK,plan=TASK,ready=True,expires=int(time.time())+100)
        c.save(c.STATE,self.state)
        self.ask.return_value=dict(YES,privacy=False)
        daemon.execute(dict(id=1,text="同意，不限时",natural=True),self.sent.append,lambda b:b)
        self.manual(c.read(c.STATE))
        self.apis["verify"].assert_called_once()
        self.ask.assert_called_once()
        self.assertIn("本次不限时",self.sent[0])
        self.assertNotIn("不限时",self.ask.call_args.args[0])
        for teacher in (False,True):
            shown=listener.maintenance_notice(self.sent[0],teacher)
            self.assertEqual(shown.count("⚙"),1)
            self.assertNotIn("\n",shown)
            self.assertIn("不限时",shown)
            self.assertIn("老师" if teacher else "咱",shown)
            self.assertEqual(listener.canonical_notice(shown),self.sent[0])

    def test_lesson_greeting(self):
        self.explicit()
        start = self.sent[0]
        review = next(n for n in self.sent if "隔离测试已通过" in n)
        self.assertIn("通过测试与独立复核后自动部署",start)
        for teacher, line in (
            (False, "⚙ 咱去寺子屋上课啦！功课检查过关，回来再跟你报结果。"),
            (True, "⚙ 老师带这份作业回寺子屋核对，检查完再告诉你结果。"),
        ):
            self.assertEqual(listener.maintenance_notice(start,teacher),line)
            self.assertEqual(listener.maintenance_notice(line,teacher),line)
            self.assertEqual(listener.canonical_notice(line),start)
            self.assertEqual(listener.canonical_notice(line+"\n"+start),start)
            self.assertIsNone(listener.notice_plan(line))
            for detail in (review, "寺子屋上课 · 测试失败，缺少依赖。", start+"\n附加说明"):
                shown = listener.maintenance_notice(detail,teacher)
                self.assertTrue(shown.endswith("\n"+detail))
                self.assertEqual(listener.canonical_notice(shown),detail)

    def test_web_approval_without_password(self):
        self.features(maintenance=False)
        self.state["draft"]=dict(group=None,task=TASK,plan=TASK,ready=True,expires=int(time.time())+100)
        c.save(c.STATE,self.state)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            running=[pool.submit(lambda:None)]
            running[0].result()
            hub=workbench.Hub(pool,running,daemon.execute,Mock(),55)
            hub.attach(Mock())
            view=hub.handle(dict(op="view"))
            self.assertTrue(view["selfReview"])
            res=hub.handle(dict(op="start",revision=view["revision"],room="private"))
            self.assertEqual(res,dict(accepted=True))
            running[0].result()
            self.apis["switch"].assert_called_once()

    def test_start_pins_deploy_mode(self):
        self.features(selfReview=False)
        self.state["draft"]=dict(group=None,task=TASK,plan=TASK,ready=True,expires=int(time.time())+100)
        c.save(c.STATE,self.state)
        with concurrent.futures.ThreadPoolExecutor(1) as pool:
            running=[pool.submit(lambda:None)]
            running[0].result()
            hub=workbench.Hub(pool,running,daemon.execute,Mock(),55)
            hub.attach(Mock())
            old=hub.handle(dict(op="view"))
            self.assertFalse(old["selfReview"])
            self.features(2)
            res=hub.handle(dict(op="start",revision=old["revision"],room="private"))
            self.assertIn("error",res)
            self.assertNotEqual(old["revision"],hub.handle(dict(op="view"))["revision"])
            self.apis["switch"].assert_not_called()
        for event in (dict(web=True), dict(web=True,allow_review=False), dict(allow_review=False)):
            with sr.authorized(dict(event,text="同意",natural=True)):
                self.assertFalse(sr.begin(self.state,None,None))

    def test_rollback_keeps_todo(self):
        self.apis["switch"].side_effect=[c.DeployStep("模拟故障"), None]
        todo=seed()
        daemon.execute(dict(id=1,text="/维护 修改 "+todo,from_todo=9),self.sent.append)
        state=c.read(c.STATE)
        self.assertEqual(state["active"],self.state["active"])
        self.assertEqual(self.apis["switch"].call_count,2,self.sent)
        self.assertEqual(suggestions.select(9),todo)
        self.assertNotIn("pending",state)
        self.apis["publish_active"].assert_not_called()

    def test_healthy_deploy_finishes_todo(self):
        todo=seed()
        daemon.execute(dict(id=1,text="/维护 修改 "+todo,from_todo=9),self.sent.append)
        self.apis["switch"].assert_called_once()
        self.assertFalse(suggestions.todos())
        self.assertFalse(self.writes)

    def test_explicit_consent_only(self):
        for message in ("给我增加一个功能","同意吗","如何修改","同意，先不部署","好","按你的意思看看"):
            with sr.authorized(dict(text=message,natural=True)):
                self.assertIsNone(sr.begin(self.state,None,None))
        with sr.authorized(dict(text="同意",natural=True)):
            self.assertTrue(sr.begin(self.state,None,None))
            self.assertIsNone(sr.begin(self.state,55,None))
            self.assertIsNone(sr.begin(self.state,None,dict(old=True)))
        self.assertIsNone(sr.begin(self.state,None,None))

    def test_manual_fallback_never_replays(self):
        self.features(selfReview=False)
        state=self.explicit()
        self.manual(state)
        self.ask.assert_not_called()
        self.features(2)
        self.assertIsNone(sr.begin(state,None,None))
        c.command(state,"/维护 确认 "+state["pending"]["code"],self.sent.append)
        self.apis["switch"].assert_called_once()

    def test_invalid_room_denied(self):
        self.manual(self.explicit(group=3))
        self.ask.assert_not_called()

    def test_model_disagrees_or_unavailable(self):
        self.ask.side_effect=TimeoutError()
        self.manual(self.explicit())

    def test_review_must_be_strict(self):
        with sr.authorized(dict(text="同意",natural=True)):
            key=sr.begin(self.state,None,None)
            self.assertTrue(key)
            for bad in ({},dict(YES,correct=False),dict(YES,privacy=1),dict(YES,tool=True),None):
                self.ask.return_value=bad
                self.assertIsNone(sr.inspect(key,self.state,TASK,None,BEFORE,AFTER,True))
            self.assertEqual(self.ask.call_count,5)

    def test_risk_excluded_before_review(self):
        with sr.authorized(dict(text="同意",natural=True)):
            key=sr.begin(self.state,None,None)
            for text in ("is_admin(user)","std::process::Command", "owner_qq", "secret",
                         "std::fs::write", "allowlist", "send_group_msg()"):
                changed={"src/label.rs":"// "+text+"\n"}
                if text=="secret":
                    c.APP.joinpath("private/publish-deny.txt").write_text(text)
                self.assertIsNone(sr.inspect(key,self.state,TASK,None,BEFORE,changed,True))
            self.ask.assert_not_called()
        self.manual(self.explicit("修改权限校验"))
        self.ask.assert_not_called()

    def test_authentication_terms_are_reviewed_in_context(self):
        with sr.authorized(dict(text="同意",natural=True)):
            key=sr.begin(self.state,None,None)
            code="let token = config.access_token; // 对密码框提示 "+ "https"+"://example.invalid/help\n"
            changed={"src/label.rs":code}
            self.ask.return_value=dict(YES,safe=False)
            self.assertFalse(sr.inspect(key,self.state,TASK,None,BEFORE,changed,True))
            self.ask.assert_called_once()
            self.assertIn("config.access_token",self.ask.call_args.args[0])

    def test_tests_fail_before_review(self):
        self.apis["verify"].side_effect=c.Failure("已拒绝此次测试")
        self.assertNotIn("pending",self.explicit())
        self.apis["author_check"].assert_not_called()
        self.ask.assert_not_called()
        self.apis["switch"].assert_not_called()

    def test_redo_requires_new_tests(self):
        order=[]
        rejected = "fictional first attempt"
        self.apis["generate"].side_effect = [
            ({"src/label.rs":rejected},"draft","first"),
            (AFTER,"tested diff","second")]
        def verify(tree, rust, **kw):
            order.append((tree/"src/label.rs").read_text())
            return "image","id"
        def author(thread,diff,summary,denied):
            order.append(diff)
            return "public_scope" if diff=="draft" else None
        self.apis["verify"].side_effect=verify
        self.apis["author_check"].side_effect=author
        self.ask.side_effect=lambda *a,**kw:order.append("independent") or YES
        self.assertNotEqual(self.explicit()["active"],self.state["active"],self.sent)
        self.assertEqual(order,[rejected,"draft",AFTER["src/label.rs"],"tested diff","independent"])
        self.assertNotIn(rejected,str(self.ask.call_args)+str(self.sent))
        self.apis["publish_active"].assert_called_once()

    def test_author_veto_is_bounded(self):
        self.apis["author_check"].return_value="correct_audience"
        state=self.explicit()
        self.assertNotIn("pending",state)
        self.assertEqual(self.apis["verify"].call_count,c.PRIVACY_LIMIT)
        self.ask.assert_not_called()
        self.apis["switch"].assert_not_called()
        self.apis["publish_active"].assert_not_called()

    def test_author_change_rejected(self):
        def tamper(*args):
            c.APP.joinpath("private/publish-deny.txt").write_text("fixture-change")
        self.apis["author_check"].side_effect=tamper
        self.assertNotIn("pending",self.explicit())
        self.apis["switch"].assert_not_called()

    def test_book_changes_during_review(self):
        def change(*args,**kw):
            self.features(2)
            return YES
        self.ask.side_effect=change
        self.manual(self.explicit())

    def test_stale_review_rejected(self):
        with sr.authorized(dict(text="同意",natural=True)):
            key=sr.begin(self.state,None,None)
            seal=sr.inspect(key,self.state,TASK,None,BEFORE,AFTER,True)
            self.assertTrue(seal)
            version="b"*12
            write(version,AFTER)
            state=dict(self.state,pending=dict(id=version,hash=c.digest(AFTER),
                                             expires=int(time.time())+90,requirement=TASK))
            c.save(c.STATE,state)
            self.assertTrue(sr.valid(seal,state))
            write(version,BEFORE)
            self.assertFalse(sr.valid(seal,state))
            write(version,AFTER)
            self.assertTrue(sr.valid(seal,state))
            c.save(p.ROOT/"cursor.json",{})
            self.assertFalse(sr.valid(seal,state))

    def test_supplement_retests(self):
        def test(*a,**kwargs):
            if self.apis["verify"].call_count==1:
                kwargs["work"].additions.append("再加一个提示")
            return "image","id"
        self.apis["verify"].side_effect=test
        self.manual(self.explicit())
        self.assertEqual(self.apis["verify"].call_count,2)
        self.ask.assert_not_called()


def seed():
    import hashlib
    title=suggestions.render(*tc.TOPIC)[0]
    key=hashlib.sha256(title.encode()).hexdigest()
    c.save(suggestions.ledger()[0],{key:dict(topic=tc.TOPIC[0],feature=tc.TOPIC[1],
                                             status="posted",day=suggestions.day(),number=9)})
    return suggestions.select(9)
