"""Offline checks for per-feature inheritance, identity and scheduler controls."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import controls
import web


class FeedSettings(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"subscriptions.json"
        self.data=dict(bot="1",owner="2",friends=[dict(id="3")],groups=[dict(id="4")])
        self.who=dict(bot="1",owner="2")
        self.row=dict(name="湖边",kind="rss",address="https://news.invalid/feed",enabled=True,groups=[],friends=[])
        self.calls=[]

    def rpc(self,op,**fields):
        def reader(kind,address,read):
            self.calls.append((kind,read))
            return dict(entries=[]) if read else dict(ok=True)
        return controls.feeds(self.path,self.data,dict(self.who,op=op,**fields),reader)

    def save(self,name="",revision=0,**changes):
        return self.rpc("feedSave",original=name,revision=revision,row=dict(self.row,**changes))

    def test_preview_does_not_persist_and_save_does_not_load(self):
        self.assertEqual(self.rpc("feedList")["rows"],[])
        self.assertEqual(self.rpc("feedPreview",kind="rsshub",address="/bilibili/ranking"),dict(entries=[]))
        self.assertFalse(self.path.exists())
        self.assertEqual(self.save()["rows"],[self.row])
        self.assertEqual(self.calls,[("rsshub",True),("rss",False)])
        if os.name=="posix":
            self.assertEqual(self.path.stat().st_mode&0o077,0)
        self.assertFalse((self.path.parent/"features.json").exists())

    def test_grants_pause_rename_delete_and_stale_edits(self):
        self.save()
        row=self.save("湖边",1,groups=["4"],friends=["3"],enabled=False)["rows"][0]
        self.assertFalse(row["enabled"])
        self.assertEqual(row["groups"],["4"])
        with self.assertRaises(controls.Invalid):
            self.rpc("feedDelete",original="湖边",revision=1)
        self.assertEqual(self.rpc("feedList")["rows"],[row])
        result=self.rpc("feedSave",original="湖边",revision=2,row=dict(self.row,name="冰湖"))
        self.assertEqual(result["rows"][0]["friends"],[])
        self.assertEqual(self.rpc("feedDelete",original="冰湖",revision=3)["rows"],[])

    def test_fail_closed_for_invalid_targets_or_duplicate_names(self):
        self.save()
        before=self.path.read_bytes()
        for change in (dict(groups=["3"]),dict(friends=["4"]),dict(friends=["3","3"]),dict(owner="2"),
                       dict(kind="raw"),dict(address="http://news.invalid"),dict(enabled=1),dict(groups="4")):
            with self.assertRaises(controls.Invalid):
                self.save("湖边",1,**change)
        for title in ("湖边","/route","@管理员","a\nb","https://news.invalid"):
            with self.assertRaises(controls.Invalid):
                self.rpc("feedSave",original="",revision=1,row=dict(self.row,name=title))
        self.assertEqual(before,self.path.read_bytes())
        with self.assertRaises(controls.Invalid):
            self.rpc("feedList",bot="4")
        self.data["bot"]=self.who["bot"]="5"
        with self.assertRaises(controls.Invalid):
            self.rpc("feedList")
        self.assertEqual(before,self.path.read_bytes())

    def test_bad_file_is_preserved(self):
        self.path.write_bytes(b"{")
        with self.assertRaises(controls.Invalid):
            self.save()
        self.assertEqual(self.path.read_bytes(),b"{")


class AccountSettings(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"netease.json"
        self.data=dict(bot="1",owner="2",friends=[dict(id=n) for n in ("2","3","4")])
        self.keys=["a"*24,"b"*24]
        self.roster=[dict(name=name,key=k,main=i==0) for i,(name,k) in enumerate(zip(("春风","雪花"),self.keys))]
        self.get=dict(bot="1",owner="2",plugin="netease",op="getAccounts")
        self.upstream=dict(ok=True,reports=True,ownerNotify=True,accounts=self.roster)
        self.files=patch.object(web,"POLICY",self.path.with_name("policy.json"))
        self.files.start()
        self.addCleanup(self.files.stop)
        self.bridge=patch.object(web,"exchange",return_value=self.upstream)
        self.mock=self.bridge.start()
        self.addCleanup(self.bridge.stop)

    def load(self):
        return web.periodic(self.data,self.get)

    def set(self,view,index,uid,**more):
        payload=dict(self.get,op="setAccount",key=self.keys[index],user=uid,revision=view["revision"])
        payload.update(more)
        return web.periodic(self.data,payload)

    def test_routes_and_unassign(self):
        initial=self.load()
        self.assertFalse(self.path.exists())
        self.assertEqual([r["user"] for r in initial["accounts"]],["",""])
        view=self.set(initial,0,"2")
        old=json.loads(self.path.read_bytes())
        view=self.set(view,1,"3")
        self.assertEqual([r["user"] for r in self.load()["accounts"]],["2","3"])
        self.assertEqual(json.loads(self.path.read_bytes())["routes"][self.keys[0]],old["routes"][self.keys[0]])
        saved=self.path.read_bytes()
        view=self.set(view,1,"3")
        self.assertEqual(self.path.read_bytes(),saved)
        view=self.set(view,0,"")
        self.assertEqual([r["user"] for r in view["accounts"]],["","3"])
        self.assertFalse(web.POLICY.exists())
        self.assertNotIn("春风",self.path.read_text())
        for call in self.mock.call_args_list:
            self.assertEqual(json.loads(call.args[0]),dict(self.get,op="getPeriodic",accounts=True))

    def test_only_valid_friend(self):
        initial=self.load()
        for uid in ["1","9",None,3,["3"]]:
            with self.assertRaises(web.Problem):
                self.set(initial,0,uid)
        for args in (dict(key="c"*24),dict(bot="5"),dict(owner="4"),dict(plugin="power"),dict(extra=True)):
            with self.assertRaises(web.Problem):
                self.set(initial,0,"3",**args)
        self.assertFalse(self.path.exists())

    def test_stale_accounts(self):
        initial=self.load()
        view=self.set(initial,0,"3")
        with self.assertRaises(web.Problem):
            self.set(initial,1,"4")
        self.roster[0]=dict(self.roster[0],key="d"*24)
        with self.assertRaises(web.Problem):
            self.set(view,0,"4")
        fresh=self.load()
        self.assertFalse(fresh["accounts"][0]["user"])
        self.assertTrue(fresh["accounts"][-1]["inactive"])
        with self.assertRaises(web.Problem):
            self.set(fresh,0,"4")
        cleaned=self.set(fresh,0,"")
        self.assertEqual(len(cleaned["accounts"]),2)

    def test_lost_friend_and_bad_file(self):
        view=self.set(self.load(),1,"4")
        self.data["friends"].pop()
        with self.assertRaises(web.Problem):
            self.set(view,1,"4")
        view=self.set(view,1,"")
        self.assertFalse(view["accounts"][1]["user"])
        orig=json.loads(self.path.read_bytes())
        for invalid in (dict(orig,owner="4"),dict(orig,bot="7"),dict(orig,routes={"bad":None}),[]):
            self.path.write_text(json.dumps(invalid))
            raw=self.path.read_bytes()
            with self.assertRaises(web.Problem):
                self.load()
            self.assertEqual(self.path.read_bytes(),raw)

    def test_rejects_unsafe_or_failed_reply(self):
        now=self.load()
        self.roster[0]["unexpected"]=True
        with self.assertRaises(web.Problem):
            self.set(now,0,"3")
        self.roster[0].pop("unexpected")
        self.roster[0]["key"]=self.keys[1]
        with self.assertRaises(web.Problem):
            self.load()
        self.mock.side_effect=TimeoutError()
        with self.assertRaises(web.Problem):
            self.set(now,0,"2")
        self.assertFalse(self.path.exists())

    def test_report_switch_scope(self):
        field=controls.PAGES["netease"]
        controls.check({"neteaseReport":False},field,"friends")
        controls.check({"neteaseReport":False},field,"global")
        with self.assertRaises(controls.Invalid):
            controls.check({"neteaseReport":False},field,"groups")


class FeatureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)/"features.json"
        self.data = dict(bot="1", owner="2", groups=[dict(id="4")], friends=[dict(id="3"),dict(id="4")])
        self.base = dict(bot="1", owner="2", revision=0, page="chat", scope="global", id="", values={})

    def save(self, **fields):
        book = controls.update(self.path, self.data, dict(self.base, **fields))
        self.base["revision"] = book["revision"]
        return book

    def test_school_controls(self):
        fields = controls.PAGES["admin"]
        self.assertFalse(fields["selfReview"]["default"])
        self.assertEqual(fields["issueBudget"]["default"], 0)
        self.assertNotIn("max", fields["issueBudget"])
        self.assertNotIn("max", controls.PAGES["chat"]["foldChars"])
        for key in ("selfReview", "issueBudget", "faultIssues"):
            with self.assertRaises(controls.Invalid):
                self.save(page="admin", scope="groups", id="4", values={key: fields[key]["default"]})
        with self.assertRaises(controls.Invalid):
            self.save(page="admin", values=dict(issueBudget=-1))
        self.save(page="admin", values=dict(selfReview=True, issueBudget=2**16))
        for key in ("groupSettings", "groupSuggestions"):
            with self.assertRaises(controls.Invalid):
                self.save(page="admin", scope="friends", id="3", values={key:False})
        self.save(page="admin", scope="groups", id="4",
                  values=dict(groupSettings=False, groupSuggestions=False))
        book = self.save(scope="groups", id="4", values=dict(foldChars=2**16))
        self.assertEqual(book["defaults"],dict(selfReview=True, issueBudget=2**16))
        self.assertEqual(book["groups"]["4"],dict(groupSettings=False, groupSuggestions=False, foldChars=2**16))
        self.assertEqual(self.save(scope="groups", id="4")["groups"]["4"],
                         dict(groupSettings=False, groupSuggestions=False))

    def test_github_is_opt_in_and_global(self):
        field = "githubIssues"
        item = controls.PAGES["admin"][field]
        self.assertIs(item["default"], False)
        self.assertEqual(item["scope"], "global")
        for scope in ("friends", "groups"):
            with self.assertRaises(controls.Invalid):
                self.save(page="admin", scope=scope, id="4", values={field: True})
        with self.assertRaises(controls.Invalid):
            self.save(page="admin", values={field: 1})
        self.save(page="admin", values={field: True})
        self.assertEqual(controls.read(self.path, self.data)["defaults"], {field: True})
        self.assertEqual(self.save(page="admin", values={})["defaults"], {})

    def test_personal_skland_scope(self):
        flags = ("sklandBind","sklandAuto","sklandReport")
        for key in flags:
            rule=controls.PAGES["skland"][key]
            self.assertTrue(rule["default"])
            self.assertEqual(rule["scope"],"friends")
            with self.assertRaises(controls.Invalid):
                self.save(scope="groups",id="4",page="skland",values={key:False})
        self.save(page="skland",values={"sklandAuto":False})
        local=dict(scope="friends",id="3",page="skland")
        self.save(**local,values={"sklandAuto":True,"sklandBind":False,"sklandReport":False})
        rule=controls.read(self.path,self.data)
        self.assertTrue(rule["friends"]["3"]["sklandAuto"])
        self.assertFalse(rule["friends"]["3"]["sklandBind"])
        self.assertNotIn("3",self.save(**local,values={})["friends"])
        self.assertFalse(controls.read(self.path,self.data)["defaults"]["sklandAuto"])

    def test_intent_content_requires_separate_consent(self):
        field = controls.PAGES["chat"]["intentTextConsent"]
        self.assertIs(field["default"],False)
        self.assertEqual(field["scope"],"global")
        self.assertIn("本轮脱敏文字",field["hint"])
        old=self.save(values={"pluginIntent":True})
        self.assertNotIn("intentTextConsent",old["defaults"])
        for scope in ("friends","groups"):
            with self.assertRaises(controls.Invalid):
                self.save(scope=scope,id="4",values={"intentTextConsent":True})
        book=self.save(values={"intentTextConsent":True,"pluginIntent":False})
        self.assertEqual(book["defaults"],{"intentTextConsent":True,"pluginIntent":False})
        book=self.save(values={"pluginIntent":True})
        self.assertNotIn("intentTextConsent",book["defaults"])

    def test_diary_details_scope_and_inheritance(self):
        field = controls.PAGES["diary"]["diaryDetails"]
        self.assertIs(field["default"], False)
        self.assertEqual(field["scope"], "global")
        for scope in ("groups", "friends"):
            with self.assertRaises(controls.Invalid):
                self.save(page="diary", scope=scope, id="4", values={"diaryDetails": True})
        self.save(page="diary", values={"diaryDetails": True})
        self.assertTrue(controls.read(self.path, self.data)["defaults"]["diaryDetails"])
        self.assertEqual(self.save(page="diary", values={})["defaults"], {})

    def test_notice_switch_is_independent_and_inheritable(self):
        field = controls.PAGES["chat"]["modelNotices"]
        self.assertEqual(field["scope"], "both")
        self.assertIs(field["default"], True)
        for text in ("电费", "网易云", "森空岛", "超时", "由河童工坊代为发送🔧", "不使用聊天人格"):
            self.assertIn(text, field["hint"])
        self.save(values={"modelNotices":False})
        for scope in ("friends","groups"):
            book = self.save(scope=scope,id="4",values={"modelNotices":True})
            self.assertIs(book[scope]["4"]["modelNotices"], True)
            with self.assertRaises(controls.Invalid):
                self.save(scope=scope,id="4",values={"modelNotices":1})
            self.assertNotIn("4", self.save(scope=scope,id="4",values={})[scope])
        self.assertEqual(controls.read(self.path,self.data)["defaults"],{"modelNotices":False})

    def test_plugin_intent_scope(self):
        field = controls.PAGES["chat"]["pluginIntent"]
        self.assertIn("本轮脱敏文字",str(field))
        self.assertIn("明确指令",str(field))
        self.assertIs(field["default"], True)
        self.assertEqual(field["scope"], "both")
        self.save(values={"pluginIntent":False})
        for scope in ("friends","groups"):
            book = self.save(scope=scope,id="4",values={"pluginIntent":True})
            self.assertIs(book[scope]["4"]["pluginIntent"],True)
            with self.assertRaises(controls.Invalid):
                self.save(scope=scope,id="4",values={"pluginIntent":1})
            self.assertNotIn("4",self.save(scope=scope,id="4",values={})[scope])
        self.assertEqual(controls.read(self.path,self.data)["defaults"],{"pluginIntent":False})

    def test_short_conversation_settings(self):
        fields = controls.PAGES["chat"]
        for name, default in dict(textWaitMs=250, contextBudget=60_000, carryTurns=4).items():
            self.assertEqual(fields[name]["default"], default)
            self.assertNotIn("max", fields[name])
        self.assertIs(fields["shortContext"]["default"], True)
        custom = dict(textWaitMs=900, contextBudget=90_000, carryTurns=7)
        self.save(values=custom)
        self.save(scope="friends", id="4", values=dict(shortContext=False))
        self.save(scope="groups", id="4", values=dict(textWaitMs=0, carryTurns=0))
        with self.assertRaises(controls.Invalid):
            self.save(scope="friends", id="4", values=dict(textWaitMs=100))
        for bad in [dict(contextBudget=0),dict(carryTurns=-1),dict(shortContext=1),dict(textWaitMs=False)]:
            with self.assertRaises(controls.Invalid):
                self.save(values=bad)
        book = self.save(scope="groups", id="4")
        self.assertNotIn("4",book["groups"])
        self.assertEqual(book["defaults"], custom)
        self.assertEqual(book["friends"]["4"], dict(shortContext=False))
        self.assertNotIn("global",book["epochs"])
        self.assertEqual(book,controls.read(self.path,self.data))

    def test_quiz_scope_and_inheritance(self):
        self.assertIs(controls.PAGES["search"]["webQuiz"]["default"], False)
        self.save(page="search", values=dict(search=True, webQuiz=True))
        self.save(page="search", scope="friends", id="4", values=dict(webQuiz=False))
        self.save(page="search", scope="groups", id="4", values=dict(search=False))
        saved = controls.read(self.path, self.data)
        self.assertEqual(saved["defaults"], dict(search=True, webQuiz=True))
        self.assertEqual(saved["groups"]["4"], dict(search=False))
        self.assertEqual(saved["friends"]["4"], dict(webQuiz=False))
        with self.assertRaises(controls.Invalid):
            self.save(page="search", values=dict(webQuiz=1))
        self.save(page="search", scope="friends", id="4")
        saved = controls.read(self.path, self.data)
        self.assertNotIn("4", saved["friends"])
        self.assertEqual(saved["defaults"]["webQuiz"], True)

    def test_public_web(self):
        fields = controls.PAGES["search"]
        self.assertIs(fields["webBrowse"]["default"], True)
        self.assertEqual(fields["webIdle"]["default"], 5)
        self.assertIs(fields["webQuizSubmit"]["default"], False)
        self.save(page="search", values=dict(webBrowse=False, webIdle=12, webQuiz=True, webQuizSubmit=False))
        self.save(page="search", scope="groups", id="4", values=dict(webBrowse=True, webIdle=1))
        self.save(page="search", scope="friends", id="4", values=dict(webQuizSubmit=True, webIdle=15))
        saved = controls.read(self.path, self.data)
        self.assertEqual(saved["defaults"]["webIdle"], 12)
        self.assertFalse(saved["defaults"]["webQuizSubmit"])
        self.assertTrue(saved["friends"]["4"]["webQuizSubmit"])
        self.assertEqual(saved["groups"]["4"], dict(webBrowse=True, webIdle=1))
        for value in [False, 0, 16, 2.5]:
            with self.assertRaises(controls.Invalid):
                self.save(page="search", values=dict(webIdle=value))
        for key in ["webBrowse", "webQuizSubmit"]:
            with self.assertRaises(controls.Invalid):
                self.save(page="search", values={key: 1})
        self.save(page="search", scope="groups", id="4")
        self.save(page="search", scope="friends", id="4")
        restored = controls.read(self.path, self.data)
        self.assertEqual(restored["defaults"], saved["defaults"])
        self.assertNotIn("4", restored["groups"])
        self.assertNotIn("4", restored["friends"])

    def test_blog_read_scope(self):
        self.assertIs(controls.PAGES["search"]["blogDirect"]["default"], True)
        self.save(page="search", values=dict(search=True, blogDirect=False))
        self.save(page="search", scope="groups", id="4", values=dict(blogDirect=True))
        self.save(page="search", scope="friends", id="4", values=dict(search=False))
        book = controls.read(self.path, self.data)
        self.assertEqual(book["defaults"], dict(search=True, blogDirect=False))
        self.assertEqual(book["groups"]["4"], dict(blogDirect=True))
        self.assertEqual(book["friends"]["4"], dict(search=False))
        old = book["epochs"]["groups"]["4"]
        inherited = self.save(page="search", scope="groups", id="4")
        self.assertNotIn("4", inherited["groups"])
        self.assertGreater(inherited["epochs"]["groups"]["4"], old)
        with self.assertRaises(controls.Invalid):
            self.save(page="search", values=dict(blogDirect="true"))

    def test_conversation_boundary(self):
        self.assertFalse(controls.read(self.path, self.data)["defaults"])
        self.assertFalse(self.path.exists())
        self.save(values=dict(chat=False, bubbleCount=2))
        self.save(scope="groups", id="4", values=dict(chat=True))
        self.save(scope="friends", id="4", values=dict(bubbleCount=1))
        self.save(scope="groups", id="4", page="media", values=dict(video=False))
        book = self.save(scope="groups", id="4", values={})
        self.assertEqual(book["groups"]["4"], dict(video=False))
        self.assertEqual(book["defaults"], dict(chat=False,bubbleCount=2))
        self.assertEqual(book["friends"]["4"], dict(bubbleCount=1))
        self.assertEqual(book,controls.read(self.path,self.data))
        self.assertEqual(book["epochs"]["groups"],{"4":4})
        self.assertFalse(book["epochs"]["friends"])
        book = self.save(scope="groups", id="4", page="media")
        self.assertNotIn("4",book["groups"])
        self.assertEqual(book["epochs"]["groups"]["4"],6)
        self.assertEqual(self.save(scope="groups", id="4", page="media"),book)

    def test_collect_override(self):
        page = "stickersTab"
        self.assertTrue(controls.PAGES[page]["collect"]["default"])
        local = dict(scope="groups", id="4", page=page)
        self.save(**local, values=dict(collect=True, emoji=False))
        self.save(scope="friends", id="4", page=page, values=dict(collect=False))
        self.save(page=page, values=dict(collect=False))
        book = controls.read(self.path, self.data)
        self.assertEqual(book["groups"]["4"], dict(collect=True, emoji=False))
        self.assertEqual(book["friends"]["4"], dict(collect=False))
        book = self.save(**local, values=dict(emoji=False))
        self.assertEqual(book["groups"]["4"], dict(emoji=False))
        self.assertEqual(book["defaults"], dict(collect=False))
        self.assertEqual(book, controls.read(self.path, self.data))
        with self.assertRaises(controls.Invalid):
            self.save(**local, values=dict(collect=1))

    def test_workshop_global_control_is_independent(self):
        field = controls.PAGES["admin"]["workshopNotes"]
        self.assertEqual(field["scope"], "global")
        self.assertIs(field["default"], True)
        self.save(page="admin", values=dict(maintenance=False, workshopNotes=False))
        self.assertEqual(controls.read(self.path, self.data)["defaults"],
                         dict(maintenance=False, workshopNotes=False))
        for scope in ("friends", "groups"):
            with self.assertRaises(controls.Invalid):
                self.save(page="admin", scope=scope, id="4", values=dict(workshopNotes=True))
        book = self.save(page="admin", values=dict(maintenance=False))
        self.assertEqual(book["defaults"], dict(maintenance=False))
        self.assertNotIn("global", book["epochs"])

    def test_permissions_cannot_be_created(self):
        for change in [dict(owner="3"),dict(bot="2"),dict(revision=True),dict(extra={}),dict(page="bogus"),
                       dict(values=dict(role=True)),dict(values=dict(chat=1)),dict(values=dict(draw=True)),
                       dict(scope="groups",id="3"),dict(scope="friends",id="4",values=dict(typed=True)),
                       dict(page="drawing",scope="groups",id="4",values=dict(queue=1)),
                       dict(page="admin",scope="groups",id="4",values=dict(maintenance=False))]:
            with self.subTest(change=change),self.assertRaises(controls.Invalid):
                self.save(**change)
        self.assertFalse(self.path.exists())

    def test_generated_query_notices_keep_existing_opt_ins(self):
        fields = controls.PAGES["agency"]
        for key in ("agencyWeb", "agencyPublic"):
            self.assertFalse(fields[key]["default"])
            self.assertIn("内置话题", fields[key]["hint"])
            self.assertIn("公开网页", fields[key]["hint"])
            words = fields[key + "Terms"]
            self.assertFalse(words["default"])
            self.assertEqual(words["scope"], fields[key]["scope"])
            for label in ("生成脱敏搜索词", "本地过滤", "独立复核", fields[key]["title"]):
                self.assertIn(label, words["hint"])
        self.assertTrue(fields["agencyPublicTerms"]["groupOnly"])
        self.assertIn("不联网", fields["agencyWebLimit"]["hint"])
        self.assertIn("首次判断", fields["agencyWebLimit"]["hint"])
        usage = Path(controls.__file__).with_name("controls.js").read_text("utf-8")
        self.assertIn("自行生成脱敏搜索词", usage)
        self.assertIn("后续只能从中选用", usage)
        self.assertIn("图片、转发或订阅内容", usage)
        for key in ("agencyWebTerms", "agencyPublicTerms"):
            self.assertIn(fields[key]["title"], usage)
            self.assertIn('"'+key+'"', usage)

    def test_generated_terms_require_separate_admin_settings(self):
        old = self.save(page="agency", scope="groups", id="4", values=dict(agencyPublic=True))
        self.assertNotIn("agencyPublicTerms", old["groups"]["4"])
        book = self.save(page="agency", scope="groups", id="4",
                         values=dict(agencyPublic=True, agencyPublicTerms=True))
        self.assertTrue(book["groups"]["4"]["agencyPublicTerms"])
        self.assertNotEqual(book["epochs"]["agency"], old["epochs"]["agency"])
        self.save(page="agency", scope="groups", id="4", values=dict(agencyPublic=True))
        book = self.save(page="agency", scope="friends", id="3", values=dict(agencyWebTerms=True))
        self.assertNotIn("agencyPublicTerms", book["groups"]["4"])
        self.assertNotIn("agencyWeb", book["friends"]["3"])
        self.assertTrue(book["friends"]["3"]["agencyWebTerms"])

    def test_agency_permissions_and_budgets(self):
        fields = controls.PAGES["agency"]
        for key, item in fields.items():
            with self.subTest(key=key):
                if type(item["default"]) is bool:
                    self.assertIs(item["default"], False)
                elif key != "agencySeconds":
                    self.assertNotIn("max", item)
                    self.save(page="agency", values={key:1 << 16})
                if item["scope"] == "groups":
                    with self.assertRaises(controls.Invalid):
                        self.save(page="agency", scope="friends", id="3", values={key:item["default"]})
        for key in ("agencyPhotos","agencyText","agencyPublic","agencyPublicTerms","agencySources"):
            with self.assertRaises(controls.Invalid):
                self.save(page="agency", values={key:True})
        with self.assertRaises(controls.Invalid):
            self.save(page="agency", scope="groups", id="4", values={"agencyPause":False})
        self.save(page="agency", values=dict(agency=True,agencySteps=7))
        self.save(page="agency", scope="friends", id="3", values=dict(agency=False))
        book=self.save(page="agency", scope="groups", id="4", values=dict(agencyText=True,agencySteps=6))
        self.assertEqual(book["groups"]["4"]["agencySteps"],6)
        self.assertFalse(book["friends"]["3"]["agency"])
        self.assertNotIn("agencyText", book["defaults"])
        self.save(page="agency",scope="groups",id="4")
        book=controls.read(self.path,self.data)
        self.assertEqual(book["defaults"]["agencySteps"],7)
        self.assertNotIn("4",book["groups"])

    def test_inflight_agency_decisions_expire_without_changing_old_settings(self):
        old=self.save(page="ambient",scope="groups",id="4",values=dict(ambient=True,glanceMin=120,glanceMax=240))
        for turn in (True, False, True):
            book=self.save(page="agency",scope="groups",id="4",values=dict(agencyActive=turn))
            self.assertEqual(book["epochs"]["agency"]["groups"]["4"],book["revision"])
            self.assertEqual(book["epochs"]["social"],old["epochs"]["social"])
            self.assertEqual(book["groups"]["4"]["glanceMax"],240)
        book=self.save(page="agency",values=dict(agencyPause=True))
        self.assertEqual(book["epochs"]["agency"]["global"],book["revision"])
        self.assertTrue(book["groups"]["4"]["ambient"])
        self.assertFalse(book["epochs"]["groups"])

    def test_catalog_ranges(self):
        seen = set()
        for page, entries in controls.PAGES.items():
            for key,item in entries.items():
                self.assertNotIn(key, seen)
                seen.add(key)
                if isinstance(item["default"],bool):
                    self.save(page=page,values={key:False})
                    continue
                for n in (item["min"],item["default"],item.get("max", (1 << 53) - 1)):
                    vals = {key: n}
                    # Check each bound in a valid schedule, including overnight sleep.
                    if page == "ambient":
                        if item.get("clock"):
                            wake = (n+1) % (24*60) if key == "sleepAt" else n
                            vals = dict(wakeStart=wake, wakeEnd=wake, sleepAt=n if key == "sleepAt" else (n+1) % (24*60))
                        elif key in ("glanceMin", "glanceMax"):
                            vals = dict(glanceMin=n, glanceMax=n)
                        elif key in ("glanceFew", "glanceMany"):
                            vals = dict(glanceFew=n, glanceMany=n)
                    self.save(page=page,values=vals)
                for n in (item["min"]-1,item.get("max", (1 << 53) - 1)+1,True,1.0,None,"1"):
                    with self.subTest(key=key,n=n),self.assertRaises(controls.Invalid):
                        self.save(page=page,values={key:n})

    def test_group_title_inherits_without_enabling_reactions(self):
        field = controls.PAGES["groupEvents"]["groupTitle"]
        self.assertTrue(field["default"])
        self.assertEqual(field["scope"], "groups")
        with self.assertRaises(controls.Invalid):
            self.save(page="groupEvents", scope="friends", id="3", values={"groupTitle": True})
        def change(**values):
            self.save(page="groupEvents", scope="groups", id="4", values=values)
            return controls.read(self.path, self.data)
        scoped = change(groupTitle=False)
        self.assertEqual(scoped["groups"]["4"], {"groupTitle": False})
        self.assertNotIn("4", change()["groups"])
        self.save(page="groupEvents", values={"groupTitle": False})
        self.assertFalse(controls.read(self.path, self.data)["defaults"]["groupTitle"])
        watch = change(eventWatch=True, eventReply=False)
        override = change(eventWatch=True, eventReply=False, groupTitle=True)
        back = change(eventWatch=True, eventReply=False)
        self.assertEqual(back["groups"]["4"], watch["groups"]["4"])
        self.assertTrue(override["groups"]["4"]["groupTitle"])
        self.assertEqual(back["epochs"]["social"], watch["epochs"]["social"])
        self.assertNotIn("global", back["epochs"])
        self.assertNotIn("4", back["epochs"]["groups"])
        self.assertEqual(back["epochs"]["titles"]["global"], watch["epochs"]["titles"]["global"])
        self.assertGreater(back["epochs"]["titles"]["groups"]["4"], override["epochs"]["titles"]["groups"]["4"])

    def test_essence_inherits_without_restarting_reminders_or_dialogues(self):
        field = controls.PAGES["groupEvents"]["groupEssence"]
        self.assertTrue(field["default"])
        with self.assertRaises(controls.Invalid):
            self.save(page="groupEvents", scope="friends", id="3", values={"groupEssence": True})
        def group(**values):
            self.save(page="groupEvents", scope="groups", id="4", values=dict(eventWatch=True, **values))
            return controls.read(self.path, self.data)
        before = group()
        disabled = group(groupEssence=False)
        self.assertFalse(disabled["groups"]["4"]["groupEssence"])
        self.save(page="groupEvents", values={"groupEssence": False})
        enabled = group(groupEssence=True)
        self.assertTrue(enabled["groups"]["4"]["groupEssence"])
        back = group()
        self.assertNotIn("groupEssence", back["groups"]["4"])
        self.assertFalse(back["defaults"]["groupEssence"])
        self.assertTrue(back["groups"]["4"]["eventWatch"])
        self.assertGreater(back["epochs"]["essence"]["groups"]["4"],
                           enabled["epochs"]["essence"]["groups"]["4"])
        self.assertEqual(before["epochs"]["social"], back["epochs"]["social"])
        self.assertNotIn("titles", back["epochs"])
        self.assertNotIn("4", back["epochs"]["groups"])

    def test_social_requires_each_group_to_opt_in(self):
        for page, key in (("ambient", "ambient"), ("groupEvents", "liftReply"),
                          ("groupEvents", "eventWatch"), ("groupEvents", "eventReply"), ("slang", "slang")):
            self.assertIs(controls.PAGES[page][key]["default"], False)
            for scope, target in (("friends","3"), ("global","")):
                with self.assertRaises(controls.Invalid):
                    self.save(page=page, scope=scope, id=target, values={key: True})
            self.save(page=page, scope="groups", id="4", values={key: True})
            self.assertTrue(controls.read(self.path, self.data)["groups"]["4"][key])
            self.assertNotIn("4", self.save(page=page, scope="groups", id="4")["groups"])

    def test_social_revocation_changes_generation_even_after_reenable(self):
        def alter(target, enabled):
            self.save(page="ambient", scope="groups", id=target, values={"ambient": enabled})
            return controls.read(self.path, self.data)["epochs"]["social"]["groups"][target]
        start = alter("4", True)
        off = alter("4", False)
        back = alter("4", True)
        self.assertLess(start, off)
        self.assertLess(off, back)
        self.assertNotIn("4", controls.read(self.path, self.data)["epochs"]["groups"])

    def test_social_rhythm_effective_boundaries(self):
        fields = controls.PAGES["ambient"]
        self.assertEqual([fields[k]["default"] for k in
                          ("wakeStart","wakeEnd","sleepAt","glanceMin","glanceMax","glanceFew","glanceMany")],
                         [8*60,10*60,23*60,20,60,10,20])
        self.save(page="ambient", scope="groups", id="4",
                  values=dict(ambient=True, sleepAt=1, glanceMany=1<<17, glanceMin=55))
        for change in (dict(wakeEnd=1), dict(glanceFew=21), dict(wakeStart=11*60),
                       dict(sleepAt=9*60), dict(glanceMax=50), dict(wakeEnd=24*60)):
            old = self.path.read_bytes()
            with self.assertRaises(controls.Invalid):
                self.save(page="ambient", values=change)
            self.assertEqual(self.path.read_bytes(), old)
        self.save(page="ambient", scope="groups", id="4", values={})
        self.save(page="ambient", values=dict(glanceMax=50))

    def test_sticker_request_controls(self):
        page = "stickersTab"
        self.assertTrue(controls.PAGES[page]["stickerRequests"]["default"])
        self.save(page=page, values=dict(emoji=False, stickerRequests=True))
        self.save(page=page, scope="groups", id="4",
                  values=dict(stickerRequests=False, emoji=True, requestBurst=3))
        self.save(page=page, scope="friends", id="4", values=dict(requestWindow=10))
        book = controls.read(self.path, self.data)
        self.assertEqual(book["groups"]["4"], dict(stickerRequests=False, emoji=True, requestBurst=3))
        self.assertEqual(book["friends"]["4"], dict(requestWindow=10))
        reset = self.save(page=page, scope="groups", id="4")
        self.assertNotIn("4", reset["groups"])
        self.assertTrue(reset["defaults"]["stickerRequests"])
        self.assertFalse(reset["defaults"]["emoji"])

    def test_admin_dm_switch_does_not_change_group_or_friend_permissions(self):
        page = "voiceTab"
        self.assertTrue(controls.PAGES[page]["switchOwnerDm"]["default"])
        self.assertEqual(controls.PAGES[page]["switchOwnerDm"]["scope"], "global")
        self.save(page=page, scope="groups", id="4", values={"switchRole":False})
        book = self.save(page=page, values={"switchOwnerDm":False})
        self.assertFalse(book["defaults"]["switchOwnerDm"])
        self.assertFalse(book["groups"]["4"]["switchRole"])
        for scope in ("friends", "groups"):
            with self.assertRaises(controls.Invalid):
                self.save(page=page, scope=scope, id="4", values={"switchOwnerDm":True})
        book = self.save(page=page, values={"switchOwnerDm":True})
        self.assertTrue(book["defaults"]["switchOwnerDm"])
        self.assertFalse(book["groups"]["4"]["switchRole"])

    def test_drawing_timers_inherit_and_allow_silent_progress(self):
        fields = controls.PAGES["drawing"]
        for key, default, low in (("drawTimeout",10,1),("drawProgress",2,0)):
            self.assertEqual(fields[key]["default"], default)
            self.assertEqual(fields[key]["min"], low)
            self.assertEqual(fields[key]["scope"], "both")
            self.assertNotIn("max", fields[key])
            for bad in (low - 1, True, 1.5):
                with self.assertRaises(controls.Invalid):
                    self.save(page="drawing", values={key:bad})
        general = dict(drawTimeout=30, drawProgress=7, queue=12)
        self.save(page="drawing", values=general)
        for scope, interval in (("groups",0),("friends",1 << 16)):
            self.save(page="drawing", scope=scope, id="4",
                      values=dict(drawTimeout=1 << 17, drawProgress=interval))
        book = controls.read(self.path, self.data)
        self.assertEqual(book["groups"]["4"]["drawProgress"], 0)
        self.assertEqual(book["friends"]["4"]["drawProgress"], 1 << 16)
        for scope in ("groups","friends"):
            book = self.save(page="drawing", scope=scope, id="4")
            self.assertNotIn("4", book[scope])
            self.assertEqual(book["defaults"], general)

    def test_expandable_settings(self):
        defaults = dict(queue=10, gifFrames=12, clips=2, minutes=20, frames=24,
                        historyCount=20, bubbleCount=3, repeatGap=300, repeatCooldown=10,
                        threshold=20, batch=25, window=60, burst=2, requestWindow=60, requestBurst=2)
        for page, fields in controls.PAGES.items():
            for key, item in fields.items():
                if key not in defaults:
                    continue
                with self.subTest(key=key):
                    self.assertEqual(item["default"], defaults.pop(key))
                    self.assertNotIn("max", item)
                    self.assertEqual(item["min"], 0 if key == "queue" else 1)
                    self.save(page=page, values={key:1 << 16})
                    for scope in ("groups", "friends"):
                        if item["scope"] not in (scope, "both"):
                            continue
                        self.save(page=page, scope=scope, id="4", values={key:1 << 17})
                        read = controls.read(self.path, self.data)
                        self.assertEqual(read[scope]["4"][key], 1 << 17)
                        reset = self.save(page=page, scope=scope, id="4")
                        self.assertNotIn(key, reset[scope].get("4", {}))
                        self.assertEqual(reset["defaults"][key], 1 << 16)
        self.assertFalse(defaults)

    def test_stale_or_failed_write(self):
        book=self.save(values=dict(chat=False))
        with self.assertRaises(controls.Invalid):
            self.save(revision=0,values=dict(chat=True))
        with patch.object(os,"replace",side_effect=OSError),self.assertRaises(OSError):
            self.save(values=dict(chat=True))
        self.assertEqual(controls.read(self.path,self.data),book)
        self.assertEqual(list(self.path.parent.iterdir()),[self.path])

    def test_stale_target_removal_only(self):
        self.save(scope="groups",id="4",values=dict(chat=False))
        self.data["groups"].clear()
        with self.assertRaises(controls.Invalid):
            self.save(scope="groups",id="4",values=dict(chat=True))
        self.assertFalse(self.save(scope="groups",id="4")["groups"])

    def test_foreign_file_preserved(self):
        original=self.save(values=dict(chat=False))
        foreign=copy.deepcopy(original)
        foreign["owner"]="3"
        for data in (foreign,{"version":2},[],dict(original,defaults={"chat":"yes"})):
            body=json.dumps(data)
            self.path.write_text(body)
            with self.assertRaises(controls.Invalid):
                self.save()
            self.assertEqual(self.path.read_text(),body)

    def test_periodic_fields(self):
        get=dict(bot="1",owner="2",plugin="netease",op="getPeriodic")
        post=dict(get,op="setPeriodic",field="auto",enabled=False,revision="a"*24)
        with patch.object(web, "exchange", return_value=dict(ok=True)) as dispatch:
            for body in (get,post,dict(post,field="report")):
                self.assertTrue(web.periodic(self.data,body)["ok"])
                self.assertEqual(json.loads(dispatch.call_args.args[0]),body)
            dispatch.reset_mock()
            for change in (dict(field="args"),dict(enabled=1),dict(revision="x"),dict(owner="3"),
                           dict(plugin="other"),dict(path="untrusted"),dict(op="run")):
                with self.assertRaises(web.Problem):
                    web.periodic(self.data,dict(post,**change))
            dispatch.assert_not_called()


class PluginGuideTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent
        cls.html = (root / "index.html").read_text(encoding="utf-8")
        cls.script = (root / "controls.js").read_text(encoding="utf-8")
        literal = cls.script.split("const guides = ", 1)[1]
        cls.guides = json.JSONDecoder().raw_decode(literal)[0]

    def test_guide_for_every_page(self):
        self.assertEqual(set(self.guides), set(controls.PAGES))
        self.assertEqual(self.html.count('id="featureGuide"'), 1)
        self.assertLess(self.html.index('id="featureGuide"'), self.html.index('id="featureTabs"'))
        for page, (summary, note, *rows) in self.guides.items():
            with self.subTest(page=page):
                self.assertTrue(summary and note and rows)
                self.assertTrue(any(len(row) > 2 for row in rows))
                for action, explanation, *examples in rows:
                    self.assertTrue(action and explanation)
                    for text in [summary, note, action, explanation, *examples]:
                        self.assertEqual(text, text.strip())
                        self.assertTrue(text.isprintable() and text)
                        self.assertNotRegex(text, r"[<>]|https?://|[0-9]{5,}")

    def test_agency_scope_help_and_editor(self):
        self.assertIn("按群", str(self.guides["agency"]).replace("按群聊","按群"))
        for key in controls.PAGES["agency"]:
            self.assertIn(key, self.script)
        self.assertIn("确认本群授权",self.script)
        self.assertIn("全局已暂停",self.script)

    def test_action_examples(self):
        guide = str(self.guides["admin"])
        for example in ("Issue 本项目", "Issue ExamplePrivate", "GitHub 确认", "GitHub 取消", "管理员好友私聊"):
            self.assertIn(example, guide)
        expected = {
            "chat": ["/9 help", "/9 jobs", "/9 model"],
            "voiceTab": ["@琪露诺 切换人格 慧音", "切换人格 琪露诺"],
            "drawing": ["绘图进度", "取消绘图"],
            "portraits": ["查看画像", "画像帮助"],
            "usage": ["查询额度", "查询绘图额度", "使用重置卡"],
            "skland": ["/9 skd"],
            "netease": ["/9 网易记录", "/9 网易状态"],
            "power": ["/9 电费", "/9 电费 刷新"],
            "stickersTab": ["@琪露诺 添加表情", "@琪露诺 发点你的表情包", "来一张开心的表情包"],
            "diary": ["/日记", "私密收藏", "公开", "撤稿"],
            "admin": ["/维护 状态", "/维护 差异 1", "继续维护", "取消维护"],
        }
        for page, commands in expected.items():
            actual = {example for row in self.guides[page][2:] for example in row[2:]}
            self.assertTrue(actual.issuperset(commands), page)
        self.assertIn("私聊", self.guides["diary"][1])
        self.assertIn("管理员", self.guides["admin"][1])
        self.assertIn("群内", self.guides["usage"][1])
        for page in ("skland", "netease", "power"):
            self.assertIn("私发", str(self.guides[page]))
        self.assertNotIn("确认部署 ", str(self.guides["admin"]))

    def test_matches_available_features(self):
        self.assertIn("手动转语音", str(self.guides["voiceTab"]))
        self.assertIn("/9 skd 绑定 08:30", str(self.guides["skland"]))
        self.assertIn("账号分配", str(self.guides["netease"]))
        self.assertIn("仅机器人管理员", str(self.guides["netease"]))
        self.assertIn("好友私聊", str(self.guides["voiceTab"]))


if __name__ == "__main__":
    unittest.main()
