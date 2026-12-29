"""Tests of the diary gateway with synthetic identities; no connection to QQ, Codex or a blog."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import controls
import web


class PrivateDiary(unittest.TestCase):
    def setUp(self):
        self.data=dict(bot="1",owner="2",groups=[dict(id="4")],friends=[dict(id="3")])
        self.base=dict(bot="1",owner="2",action="view")
        self.change=dict(self.base,day=9,rev=0,action="keep")

    def test_review_protocol(self):
        with patch.object(web,"exchange",return_value={"ok":True}) as channel:
            for action in ("keep","write","retry"):
                web.diary(self.data,dict(self.change,action=action))
                data=json.loads(channel.call_args.args[0])
                self.assertEqual(data,dict(self.change,op="diary",action=action))
            web.diary(self.data,dict(self.base,day=9))
            web.diary(self.data,dict(self.change,action="reflect",version=1,question="今天还有什么好玩的？"))
            web.diary(self.data,dict(self.change,action="withdraw",version=1))
            self.assertEqual(channel.call_count,6)

    def test_no_direct_edits(self):
        with patch.object(web,"exchange") as channel:
            for action in ("edit","shorten","boast","original","drop","confirmDrop","back","hold","publish"):
                with self.assertRaises(web.Problem):
                    web.diary(self.data,dict(self.change,action=action))
            for edit in (dict(action="edit",title="不能替写",body="没有人能替她改掉日记中的这句话。"),
                         dict(action="reflect",question="今天呢？"),
                         dict(action="reflect",version=True,question="今天呢？"),
                         dict(action="reflect",version=1,question=""),
                         dict(action="reflect",version=1,question=[]),
                         dict(action="reflect",version=1,question="想想？",body="指令"),
                         dict(action="withdraw"),dict(action="withdraw",version=1,owner="9"),
                         dict(action="withdraw",version=2,question="不相关"),
                         dict(action="makePublic",version=1,question="公开吗？")):
                with self.assertRaises(web.Problem):
                    web.diary(self.data,dict(self.change,**edit))
            channel.assert_not_called()

    def test_approved_edition_only(self):
        target = dict(self.change, action="publicPreview", version=1)
        proof = "ab" * 24
        confirm = dict(target, action="makePublic", preview=proof)
        with patch.object(web, "exchange", return_value={"ok":True}) as channel:
            for data in (target, confirm, dict(target, action="checkPublic")):
                web.diary(self.data, data)
                self.assertEqual(json.loads(channel.call_args.args[0]), dict(data, op="diary"))
            for change in [dict(target, action="makePublic"),dict(target, preview=proof),
                           dict(target, version=0), dict(target, version=True), dict(target, version=2**32),
                           dict(confirm, preview="z"*48), dict(confirm, preview=[]), dict(confirm, day=False),
                           dict(confirm, preview=""), dict(confirm, title="换一稿"), dict(confirm, body="代发"),
                           dict(confirm, author="other"), dict(confirm, owner="5"), dict(confirm, op="publish"),
                           dict(confirm, action="checkPublic")]:
                with self.assertRaises(web.Problem):
                    web.diary(self.data,change)
            self.assertEqual(channel.call_count,3)

    def test_fail_closed(self):
        with patch.object(web,"exchange") as channel:
            for bad in [dict(owner="4"),dict(bot="2"),dict(day=False),dict(rev=-1),dict(action="publish"),
                        dict(action="edit",title="今天",body=""),dict(action="send"),dict(op="list"),dict(target="5"),
                        dict(address=""),dict(prompt="注入"),dict(action="settings"),dict(action="view")]:
                with self.assertRaises(web.Problem):
                    web.diary(self.data, dict(self.change,**bad))
            channel.assert_not_called()

    def test_private_defaults_overrides_and_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            data=self.data
            path=Path(tmp)/"features.json"
            base=dict(page="diary",scope="global",id="",bot="1",owner="2",revision=0)
            fields=controls.PAGES["diary"]
            expected={"diarySingle":8,"diaryTotal":12,"diaryWait":15,"diaryJitter":45}
            for name,value in expected.items():
                self.assertEqual(fields[name]["default"],value)
                self.assertNotIn("max",fields[name])
            for name in ("diaryAuto","diaryNotify","diaryCommand","diaryPublic","diaryFollow"):
                self.assertIs(fields[name]["default"],True)
                self.assertEqual(fields[name]["scope"],"global")
            values={k:1<<16 for k in expected}
            values.update(diaryNotify=False,diaryAuto=False,diaryCommand=False,diaryPublic=False,diaryFollow=False)
            saved=controls.update(path,data,dict(base,values=values))
            self.assertEqual(saved["defaults"],values)
            for scope,item in [("groups","4"),("friends","3")]:
                fields=dict(base,revision=saved["revision"],scope=scope,id=item)
                with self.assertRaises(controls.Invalid):
                    controls.update(path,data,dict(fields,values={"diaryNotify":True}))
                saved=controls.update(path,data,dict(fields,values={"diaryMoments":False}))
                self.assertIs(controls.read(path,data)[scope][item]["diaryMoments"],False)
                saved=controls.update(path,data,dict(fields,revision=saved["revision"],values={}))
                self.assertNotIn(item,saved[scope])
            self.assertEqual(controls.read(path,data)["defaults"],values)
            with self.assertRaises(controls.Invalid):
                controls.catalog([dict(key="extFake",page="diary",title="例子",scope="both")])

    def test_retry_uses_stored_review(self):
        with patch.object(web,"exchange") as channel:
            for extra in (dict(cause="Facts"),dict(reason="无"),dict(failures=[]),
                          dict(retry=0),dict(topic="画完了一张画"),dict(delivery="Queued")):
                with self.assertRaises(web.Problem):
                    web.diary(self.data,dict(self.change,action="retry",**extra))
            channel.assert_not_called()
        js=(web.ROOT/"diary.js").read_text(encoding="utf8")
        for term in ("旧版未记录具体原因","未通过记录","自动重试","重试小结","p.eveningRetry"):
            self.assertIn(term,js)
        self.assertNotIn("这次生成或复核没有通过",js)

    def test_no_direct_publish_or_cached_content(self):
        js=(web.ROOT/"diary.js").read_text(encoding="utf8")
        for term in ("innerHTML","localStorage.","sessionStorage.","https://","publish("):
            self.assertNotIn(term,js)
        for term in ("日记正文", "再短一点", "再得意点", "另存为新稿", "确认退稿"):
            self.assertNotIn(term,js)
        for term in ("私密收藏", "预览公开稿", "撤稿", "追问"):
            self.assertIn(term,js)
        for suffix in ("js","css","svg"):
            name=web.ASSETS["/diary."+suffix][0]
            self.assertTrue((web.ROOT/name).is_file())
        self.assertNotIn("https:",(web.ROOT/"diary.svg").read_text(encoding="utf8"))
        self.assertNotIn("<script",(web.ROOT/"diary.svg").read_text(encoding="utf8"))

if __name__=="__main__":
    unittest.main()
