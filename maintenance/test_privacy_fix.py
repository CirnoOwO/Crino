"""Synthetic cases for the untrusted edit -> reviewed candidate -> public Git boundary."""
from contextlib import redirect_stdout
import ast
import io
import json
import re
import unittest
from unittest.mock import patch

import controller as c
import privacy_fix as fix
import publisher as p
import test_progress
import test_workshop

RS = "src/main.rs"
PY = "extensions/plugins.py"
PLUGIN = "plugins/cq/main.py"
ID = "42"*4
OTHER = "31"*4
SECRET = "fixture_"+"x"*16
ALIAS = "local-example-alias"
SAFE = "fn run() {}\n"


def single(path, old, new):
    return dict(file=path,before=old,after=new)


def changes(*edits, summary="调整完成"):
    return dict(edits=list(edits),summary=summary,panel=dict(mode="internal",keys=[]))


def fixture(value, other):
    return ('#[cfg(test)]\nmod tests {\n    #[test]\n    fn handles_event() {\n'
            '        let data = json!({"user_id":"'+value+'","group_id":'+other+'});\n'
            '        msg.push_at("'+value+'");\n    }\n}\n')


def clean(path, text, *, old="old", denied=()):
    repair=fix.Repair(denied)
    source={path:old}
    out,diff=c.check_edits(source,[single(path,old,text)],repair=repair)
    p.preflight(source,out)
    return out[path],diff,repair.count


class Repair(unittest.TestCase):
    def test_plain_and_trailing_comments(self):
        for path,code,marker in ((RS,'fn run() {}','//'),(PY,'x = "中文"','#')):
            text=f"{marker} 群号：{ID}\n{code}  {marker} {ALIAS}\n{marker} 这行保留\n"
            out,diff,n=clean(path,text,denied=[ALIAS])
            self.assertEqual(n,2)
            self.assertIn(code+"  "+marker+" [已脱敏]",out)
            self.assertIn(marker+" 这行保留",out)
            for s in (ALIAS,ID):
                self.assertNotIn(s,out+diff)
            self.assertIn("-old\n",diff)

    def test_credentials_in_comment_clean_before_hard_check(self):
        for path,code,marker in ((RS,SAFE,'//'),(PY,'x = 1\n','#')):
            out,diff,n=clean(path,code+marker+' api_key = "'+SECRET+'"\n')
            self.assertEqual(n,1)
            self.assertNotIn(SECRET,diff+out)
            self.assertTrue(out.startswith(code))

    def test_literal_is_not_a_comment(self):
        for path,code in [
            (RS,'let x = "// 群号：'+ID+'";'),
            (RS,'let x = r##"test\n// '+ID+'\n"##;'),
            (RS,'/** documentation /* ok */\n// '+ID+'\n*/'),
            (RS,'// @panel {"title":"'+ID+'"}'),
            (RS,'/// 群号：'+ID),
            (PY,'body = """note\n# '+ID+'\n"""'),
            (PY,'body = "# '+ID+'"'),
            (PY,'# type: '+ID),
            (PY,'# -----BEGIN '+'PRIVATE KEY-----\n# next\n# -----END '+'PRIVATE KEY-----\n')]:
            with self.subTest(path=path),self.assertRaises(p.Blocked):
                clean(path,code)

    def test_block_comment_is_one_replacement(self):
        block='/* example /* nested */\n// '+ID+'\n'+ALIAS+'\n*/'
        out,diff,n=clean(RS,SAFE+block+'\n',denied=[ALIAS])
        self.assertEqual(n,1)
        self.assertEqual(out,SAFE+'/* [已脱敏]\n\n\n */\n')
        self.assertNotIn(ALIAS,out+diff)
        self.assertNotIn(ID,out+diff)

    def test_test_module_decoys_do_not_authorize_business_rewrites(self):
        line='    fn real() { let d = json!({"user_id":"'+ID+'"}); }\n'
        for fake in ('/*\n#[cfg(test)]\nmod tests {\n    */\n',
                     'const S: &str = r#"\n#[cfg(test)]\nmod tests {\n    "#;\n',
                     '#[cfg(test)]\nmod tests {\n    }\n'):
            with self.assertRaises(p.Blocked):
                clean(RS,fake+line)

    def test_unchanged_context_is_never_rewritten(self):
        original="// "+ALIAS+"\nold\n// 联系 "+"n"+"@example.invalid\n"
        out,diff=c.check_edits({RS:original},[single(RS,"old","fn run() {}")],repair=fix.Repair([ALIAS]))
        self.assertEqual(out[RS],original.replace("old","fn run() {}"))
        self.assertEqual(diff.count(c.HIDDEN),2)
        self.assertNotIn(ALIAS,diff)
        self.assertNotIn("example.invalid",diff)
        with self.assertRaises(c.ProtectedEdit):
            c.check_edits({RS:original},[single(RS,ALIAS,"ok")],repair=fix.Repair([ALIAS]))

    def test_rust_sample_correlations_and_types(self):
        out,diff,n=clean(RS,fixture(ID,OTHER),denied=[ID,OTHER])
        self.assertEqual(n,3)
        self.assertNotIn(ID,out+diff)
        self.assertNotIn(OTHER,out+diff)
        ids=json.loads(re.search(r"json!\((.*)\);",out)[1])
        self.assertIs(type(ids["group_id"]),int)
        self.assertIs(type(ids["user_id"]),str)
        self.assertNotEqual(str(ids["group_id"]),ids["user_id"])
        self.assertIn('push_at("'+ids["user_id"]+'")',out)
        self.assertLessEqual(len(ids["user_id"]),2)
        self.assertIn("+        let data",diff)

    def test_plugin_assertions_and_types(self):
        text='def test_filter():\n    assert check({"group_id":'+ID+',"qq":"'+ID+'"})\n'
        out,diff,n=clean(PLUGIN,text)
        self.assertNotIn(ID,diff+out)
        self.assertEqual(n,2)
        node=ast.parse(out).body[0].body[0].test.args[0]
        result=ast.literal_eval(node)
        self.assertEqual(str(result["group_id"]),result["qq"])
        self.assertLessEqual(len(result["qq"]),2)

    def test_only_eligible_fixtures(self):
        for path,code in (
                (RS,fixture(ID,OTHER).replace("#[cfg(test)]","")),
                (RS,'let v = json!({"group_id":'+ID+'});'),
                (RS,'let x = r#"'+fixture(ID,OTHER)+'"#;'),
                (PLUGIN,'def run():\n    assert ok({"user_id":"'+ID+'"})'),
                (PLUGIN,'def test_data():\n    assert ok({"group_id":int("'+ID+'")})'),
                (PY,'def run():\n    return {"user_id":'+ID+'}')):
            with self.subTest(path=path),self.assertRaises(p.Blocked):
                clean(path,code)

    def test_business_repair_starts_over_without_raw_input(self):
        for unsafe,valid in (
            ('let group_id = '+ID+';','let group_id = event.group_id;'),
            ('let token = "'+SECRET+'";','let token = config.access_token;')):
            stream=io.StringIO()
            steps=[dict(reads=[dict(file=RS,first=1,last=2)],edits=[]),
                   changes(single(RS,"old",unsafe)),changes(single(RS,"old",valid))]
            with patch.object(c,"research",return_value=""), patch.object(c,"ask",side_effect=steps) as ask, \
                    redirect_stdout(stream):
                out,diff,summary=c.generate({RS:"old"},"修正已有回复")
            self.assertEqual(ask.call_count,3)
            self.assertEqual(out[RS],valid)
            self.assertIn("已有配置",ask.call_args.args[0])
            self.assertIn("已重新生成",summary)
            self.assertIn("候选 src/main.rs 第 1 行",ask.call_args.args[0])
            for item in (ID,SECRET,unsafe):
                self.assertNotIn(item,str(ask.call_args_list)+diff+stream.getvalue()+summary)
            self.assertIn("+"+valid,diff)

    def test_unsafe_proposal_stalls_before_tests(self):
        bad=changes(single(RS,"old",'let token = "'+SECRET+'";'))
        steps=[dict(reads=[dict(file=RS,first=1,last=1)],edits=[])]+[bad]*c.NO_PROGRESS
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=steps) as ask, \
                patch.object(c,"verify") as verify, self.assertRaises(c.Stalled) as err:
            c.generate({RS:"old"},"修正已有回复")
        verify.assert_not_called()
        self.assertNotIn(SECRET,str(ask.call_args_list)+str(err.exception))

    def test_summary_context_and_logs(self):
        old="// "+ALIAS+"\nold\n"
        steps=[dict(reads=[dict(file=RS,first=1,last=2)],edits=[]),
               changes(single(RS,"old","fn run() {} // "+ID),summary=ALIAS+" "+ID)]
        stream=io.StringIO()
        with patch.object(c,"research",return_value=""),patch.object(fix,"policy",return_value=[ALIAS]), \
                patch.object(c,"ask",side_effect=steps) as ask,redirect_stdout(stream):
            out,diff,summary=c.generate({RS:old},"修正已有回复")
        self.assertIn("已在测试前脱敏 1 处",summary)
        self.assertIn("摘要已隐藏",summary)
        self.assertIn(ALIAS,out[RS])
        for s in (ID,ALIAS):
            self.assertNotIn(s,str(ask.call_args_list)+diff+summary+stream.getvalue())


class DiffRetries(unittest.TestCase):
    def test_size_boundary(self):
        src={RS:"old"}
        def sized(n):
            return c.check_edits(src,[single(RS,"old","。"*n)],repair=fix.Repair(()))
        overhead=len(sized(1)[1])-1
        self.assertEqual(len(sized(c.MAX_DIFF-overhead)[1]),c.MAX_DIFF)
        with self.assertRaisesRegex(c.RetryDiff,"完整差异超过"):
            sized(c.MAX_DIFF-overhead+1)
        self.assertEqual(src[RS],"old")

    def test_empty_and_large_recover(self):
        one=single(RS,"old","old")
        oversized=changes(single(RS,"old","待丢弃"+"。"*c.MAX_DIFF))
        for first,why in (
            (dict(edits=[],reads=[]),"差异为空"),
            (changes(one),"差异为空"),
            (changes(single(RS,"old","tmp"),single(RS,"tmp","old")),"差异为空"),
            (changes(*([one]*(c.MAX_EDITS+1))),"替换数量超过"),
            (oversized,"完整差异超过")):
            work=c.Work()
            first["summary"]="不要回传的摘要"
            steps=[test_progress.read_line(1),first,changes(single(RS,"old",SAFE))]
            with self.subTest(reason=why),patch.object(c,"research",return_value=""), \
                    patch.object(c,"ask",side_effect=steps) as ask:
                out,diff,summary=c.generate({RS:"old"},"调整原功能",work=work)
                retry=ask.call_args.args[0]
                self.assertIn(why,retry)
                self.assertIn("old",retry)
                self.assertNotIn("待丢弃",retry+diff+summary)
                self.assertNotIn(first["summary"],retry+diff+summary)
                self.assertNotIn("隐私预检后",summary)
                self.assertEqual(out[RS],SAFE)
                self.assertEqual((work.stale,work.data["rounds"]),(1,3))
                self.assertNotIn("privacy_repair",work.data)

    def test_final_scan_restarts(self):
        # The deletion marker joins an eleven-letter identifier. The per-edit
        # scan passes but the actual unified diff trips the stricter scanner.
        src={RS:"let token =\nold_palette();\nold\n"}
        first=single(RS,"old_palette","discarded")
        with self.assertRaisesRegex(p.Blocked,"隐私检查拦截"):
            c.check_edits(src,[first],repair=fix.Repair(()))
        with self.assertRaisesRegex(c.Failure,"差异含疑似敏感"):
            c.check_edits(src,[first])
        steps=[dict(reads=[dict(file=RS,first=1,last=3)],edits=[]),
               changes(first,summary="不可信摘要"),changes(single(RS,"\nold\n","\nupdated\n"))]
        with patch.object(c,"research",return_value=""),patch.object(c,"ask",side_effect=steps) as ask:
            out,diff,summary=c.generate(src,"调整已有功能")
        retry=ask.call_args.args[0]
        self.assertIn("隐私预检",retry)
        self.assertIn("不要还原",retry)
        self.assertIn("已重新生成",summary)
        self.assertNotIn("discarded",retry+diff+summary)
        self.assertNotIn("不可信摘要",retry+diff+summary)
        self.assertEqual(out[RS],src[RS].replace("\nold\n","\nupdated\n"))

    def test_stall_reasons_and_safety(self):
        for why,bad in (("差异为空",changes(single(RS,"old","old"))),
                        ("完整差异超过",changes(single(RS,"old","。"*c.MAX_DIFF))),
                        ("未通过隐私预检",changes(single(RS,"old",'let key = "'+ALIAS+'";')))):
            steps=[test_progress.read_line(1)]+[bad]*c.NO_PROGRESS
            work=c.Work()
            with self.subTest(reason=why),patch.object(c,"research",return_value=""), \
                    patch.object(fix,"policy",return_value=[ALIAS]),patch.object(c,"ask",side_effect=steps) as ask, \
                    patch.object(c,"verify") as verify,patch.object(c,"deploy") as deploy, \
                    self.assertRaisesRegex(c.Stalled,why) as error:
                c.generate({RS:"old"},"调整已有功能",work=work)
            if why == "未通过隐私预检":
                self.assertEqual(ask.call_count, 4)
                self.assertIsInstance(error.exception, c.PrivacyStalled)
                self.assertEqual(work.replans, 0)
            else:
                self.assertEqual(ask.call_count,c.NO_PROGRESS+1)
                self.assertEqual(work.replans,2)
            self.assertNotIn(ALIAS,str(ask.call_args_list)+str(error.exception))
            verify.assert_not_called()
            deploy.assert_not_called()

    def test_resume_privacy_count(self):
        source = {RS:"old\nsecond\n"}
        work = c.Work()
        work.collect({RS:["old\n"]}, [dict(file=RS, first=1, last=1)])
        for step in (1, 2):
            work.privacy_reject(c.privacy_mark(source, RS, step, "field"))
        work.additions.append("补充要求")
        snap = work.checkpoint("调整已有功能", "base", source)
        kept = json.loads(json.dumps(snap["work"]))
        self.assertEqual(len(kept["privacy_hits"]), 2)
        job = c.Work(saved=kept)
        candidate = changes(single(RS,"old",'let key = "'+ALIAS+'";'))
        with patch.object(c,"research",return_value=""), patch.object(fix,"policy",return_value=[ALIAS]), \
                patch.object(c,"ask",side_effect=[test_progress.read_line(2),candidate]) as ask, \
                self.assertRaises(c.PrivacyStalled):
            c.generate(source, "调整已有功能", work=job)
        self.assertEqual(ask.call_count, 2)
        self.assertIn("（2/3）", ask.call_args.args[0])
        self.assertNotIn(ALIAS,str(ask.call_args_list)+str(job.data))
        self.assertEqual(len(snap["work"]["privacy_hits"]),2)

    def test_original_rules_still_apply(self):
        from urllib.parse import urlunsplit
        for value, rule in (
                (str(10**5), "number"),
                (urlunsplit(("https", "unit.invalid", "", "", "")), "network"),
                ("name_" * 9, "opaque"),
                (" = ".join(("session", "info")), "field")):
            with self.subTest(rule=rule), self.assertRaises(p.Blocked) as err:
                p.scan("good\n" + value, (), path=RS)
            hit = err.exception
            self.assertEqual((hit.path, hit.line, hit.rule), (RS, 2, rule))
            self.assertNotIn(value, str(hit))
        p.scan("import playwright", (), path=PY)

    def test_feedback_is_closed(self):
        m = c.privacy_mark({RS}, ALIAS, ALIAS, ALIAS, ALIAS)
        self.assertNotIn(ALIAS, str(m))
        self.assertNotIn(ALIAS, c.privacy_hint(m, 1))
        old = dict(rounds=1, ranges=[], recent=[], failed="", failures=0, feedback="")
        self.assertFalse(c.Work(saved=dict(old)).privacy_reminder())
        extra = dict(path=ALIAS, line=True, rule=[ALIAS], reason=ALIAS, origin=ALIAS)
        work = c.Work(saved=dict(old, privacy_hits=[extra]))
        self.assertNotIn(ALIAS, work.privacy_reminder()+str(work.checkpoint("ok","b",{})))
        self.assertIn("无法确认内容安全",work.privacy_reminder())
        with self.assertRaises(c.Failure):
            c.Work(saved=dict(old, privacy_hits=[extra]*3))

    def test_mixed_rejections(self):
        bad = changes(single(RS,"old",c.HIDDEN))
        empty = changes(single(RS,"old","old"))
        unsafe = changes(single(RS,"old",'let key = "'+ALIAS+'";'))
        steps = [test_progress.read_line(1),bad,empty,unsafe,test_progress.read_line(2),bad]
        with patch.object(c,"research",return_value=""), patch.object(fix,"policy",return_value=[ALIAS]), \
                patch.object(c,"ask",side_effect=steps) as ask, self.assertRaises(c.PrivacyStalled):
            c.generate({RS:"old\nsecond\n"}, "调整已有功能")
        self.assertEqual(ask.call_count,len(steps))
        self.assertNotIn(ALIAS,str(ask.call_args_list))
        self.assertIn("（1/3）",ask.call_args_list[3].args[0])
        self.assertIn("（2/3）",ask.call_args_list[-1].args[0])

    def test_policy_change_aborts_retry(self):
        policy=[]
        def attempts():
            yield test_progress.read_line(1)
            policy.append(ALIAS)
            yield changes(single(RS,"old","old"))
        with patch.object(c,"research",return_value=""),patch.object(fix,"policy",side_effect=lambda:list(policy)), \
                patch.object(c,"ask",side_effect=attempts()) as ask, \
                self.assertRaisesRegex(c.Failure,"隐私配置已变化"):
            c.generate({RS:"old"},"调整已有功能")
        self.assertEqual(ask.call_count,2)


class Candidate(unittest.TestCase):
    def test_final_diff_is_tested_before_approval(self):
        fx=test_progress.Progress()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        before=c.snapshot(c.RELEASES/"base")
        tested=[]
        def verify(tree,rust,*,work):
            candidate=c.snapshot(tree)
            self.assertNotIn(ID,candidate[RS])
            self.assertIn("fn run() {} // [已脱敏]",candidate[RS])
            tested.append(candidate)
            return "img","id"
        steps=[test_progress.read_line(1),test_progress.change('fn run() {} // 群号：'+ID)]
        with patch.object(c,"verify",side_effect=verify),patch.object(c,"ask",side_effect=steps):
            fx.start()
        state=c.read(c.STATE)
        self.assertEqual(state["active"],"base")
        self.assertEqual(c.snapshot(c.RELEASES/"base"),before)
        pending=state["pending"]
        self.assertEqual(tested,[c.snapshot(c.RELEASES/pending["id"])])
        self.assertEqual(pending["hash"],c.digest(tested[0]))
        self.assertIn("+fn run() {} // [已脱敏]",pending["diff"])
        self.assertIn("脱敏 1 处",pending["summary"])
        self.assertNotIn(ID,str(fx.out)+str(pending["diff"]))
        c.deploy.assert_not_called()

    def test_corrected_plugin_patch_and_public_note_have_no_raw_value(self):
        fx=test_workshop.Delivery()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        next_text=fx.old[PLUGIN]+'def test_command():\n    assert msg({"user_id":"'+ID+'"})\n'
        repair=fix.Repair([])
        out,diff=c.check_edits(fx.old,[single(PLUGIN,fx.old[PLUGIN],next_text),
               single(RS,fx.old[RS],fx.old[RS]+SAFE)],repair=repair)
        p.preflight(fx.old,out)
        for name,body in out.items():
            (c.RELEASES/fx.version/name).write_text(body)
        fx.state["publication"]["hash"]=c.digest(out)
        c.save(c.STATE,fx.state)
        fx.ask.side_effect=[{"case_1":"false_positive"},test_workshop.COPY,test_workshop.OK]
        self.assertIn("已写入工房",c.publish_active())
        head=fx.repo.fetch()
        patch_body=fx.git("show",head+":extensions/patches/cq/main.py.patch")
        self.assertEqual(patch_body,p.plugin_patch(PLUGIN,fx.old[PLUGIN],out[PLUGIN]))
        self.assertNotIn(ID,str(fx.ask.call_args_list)+diff+patch_body+fx.files()[0].read_text())
        self.assertNotIn("user_id",fx.ask.call_args_list[0].args[0])
        self.assertEqual(fx.git("show",head+":"+RS),out[RS])
        self.assertIn("已写入工房",c.publish_active())
        self.assertEqual(len(fx.files()),1)


class Evidence(unittest.TestCase):
    def test_structural_not_source(self):
        samples=[
            (RS,"    pub(crate) group_id: Option<i64>,\n"),
            (RS,"let group_id = event.group_id;\n"),
            (RS,"let token = config.access_token;\n"),
            (RS,"    user_id: peer_user_id,\n"),
            (RS,"    if age > Duration::from_secs("+str(24*3600)+") {}\n"),
            (RS,"#[test]\nfn group_messages_ignore_duplicate_image_requests() {\n}\n"),
            (PY,"user_id = event.user_id\n"),
            (PY,"token = self.config.access_token\n"),
            (PLUGIN,'payload = {"group_id": gid}\n'),
            (PLUGIN,"args(group_id=message.group_id)\n"),
            (PLUGIN,"group_id: int\n")]
        for path,text in samples:
            with self.subTest(path=path,code=text),patch.object(c,"ask",return_value={"case_1":"false_positive"}) as ask:
                out,_,_=clean(path,text)
                self.assertEqual(out,text)
                self.assertIn(text,p.plan({path:""},{path:""},{path:text},[])[
                    "extensions/patches/cq/main.py.patch" if path==PLUGIN else path][1])
                ask.assert_called_once()
                self.assertNotIn(text.strip(),ask.call_args.args[0])
                self.assertNotIn("config.access_token",ask.call_args.args[0])

    def test_never_accept_lookalikes(self):
        for path,source in (
            (RS,'pub user_id: Option<i64>, // '+ID),
            (RS,'let user_id = event.user_id + 1;'),
            (RS,'let token = "config.access_token";'),
            (RS,'let token = config.access_token_other;'),
            (RS,'let token = config.access_token; // pasted'),
            (RS,'let group_id = '+ID+';'),
            (PY,'token = config.access_token or "fallback"'),
            (PY,'token = "config.access_token"'),
            (PY,'user_id = event.user_id_other'),
            (PY,'user_id = int("'+ID+'")'),
            (PLUGIN,'payload = {"group_id": "gid"}'),
            (PLUGIN,'payload = {"group_id": gid + 1}'),
            (PLUGIN,'returner = "group_id = gid"')):
            with self.subTest(path=path),patch.object(c,"ask") as ask:
                self.assertRaises(p.Blocked,p.plan,{path:""},{path:""},{path:source},[])
                ask.assert_not_called()

    def test_private_denylist_is_absolute(self):
        with patch.object(c,"ask") as ask:
            self.assertRaises(p.Blocked,p.plan,{RS:""},{RS:""},{RS:"let token = config.access_token;\n"},["config"])
            self.assertRaises(p.Blocked,p.scan,"token = config.access_token",[])
            ask.assert_not_called()
