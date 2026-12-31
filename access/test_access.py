import copy
import hashlib
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import directory
import web


class Access(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p=patch.object(web,"POLICY",Path(tmp.name)/"policy.json")
        p.start()
        self.addCleanup(p.stop)
        web.ATTEMPTS.clear()
        web.SESSIONS.clear()
        self.data=directory.contacts({"user_id":1},
            [dict(user_id=2),dict(user_id=3,nickname="A\nB",remark="hello",extra="ignore")],
            [dict(group_id=4,group_name="Group")],2)
        self.body=web.current(self.data)

    def test_maintenance(self):
        import json
        with patch.object(web,"FEED",web.POLICY.parent/"feed.json"):
            with self.assertRaises(web.Problem):
                web.maintenance({"command":"deploy"})
            with self.assertRaises(web.Problem):
                web.maintenance({})
            rows=[dict(kind="read",text="src/main.rs",at=3,raw="drop")]*181
            rows.append(dict(kind="reasoning",text="drop",at=4))
            web.FEED.write_text(json.dumps(dict(phase="model",rounds=2,lines=7,retry=0,
                                                events=rows,prompt="drop")))
            result=web.maintenance({})
            self.assertTrue(result["connected"])
            self.assertNotIn("drop",json.dumps(result))
            self.assertEqual(len(result["events"]),179)
            web.os.utime(web.FEED,(1,1))
            self.assertFalse(web.maintenance({})["connected"])

    def test_web_actions(self):
        salt=secrets.token_bytes(16)
        pw=secrets.token_urlsafe(16)
        config=dict(user="tester",salt=salt.hex(),hash=hashlib.scrypt(pw.encode(),salt=salt,n=2**15,
                    r=8,p=1,maxmem=64*1024*1024).hex())
        ip="local"
        credentials={"user":"tester"}
        credentials["password"]=pw
        key=web.login(ip,credentials,config)
        valid=credentials.copy()
        valid.pop("user")
        invalid=valid.copy()
        invalid["password"]=secrets.token_urlsafe(16)
        payload=dict(op="deploy",revision="base",room="private",candidate="c",review="checked")
        with patch.object(web,"bridge",return_value=dict(accepted=True)) as bridge:
            for update in (invalid,valid|dict(code="bad"),{},dict(op="exec")):
                with self.assertRaises(web.Problem):
                    web.workbench(payload|update,ip,key,config)
            bridge.assert_not_called()
            web.workbench(payload|valid,ip,key,config)
            bridge.assert_called_once_with(payload)
            web.SESSIONS.clear()
            with self.assertRaises(web.Problem):
                web.workbench(payload|valid,ip,key,config)
            self.assertEqual(bridge.call_count,1)

    def test_task_duration(self):
        data = dict(room="group", revision="current")
        with patch.object(web,"bridge",return_value=dict(accepted=True)) as bridge:
            for op in ("say","start","resume"):
                for duration in ("hour","unlimited"):
                    packet = dict(data,op=op,duration=duration)
                    if op=="say":
                        packet["text"]="检查提示"
                    web.submit(packet,None,None,None)
                    bridge.assert_called_with(packet)
            bridge.reset_mock()
            for bad in (dict(op="cancel",duration="unlimited"), dict(op="start",duration=True),
                        dict(op="start",duration="forever"),dict(op="start",unlimited=True),
                        dict(op="deploy",duration="hour"),dict(op="start",duration="hour",allow_review="1")):
                with self.assertRaises(web.Problem):
                    web.submit(data|bad,None,None,None)
            bridge.assert_not_called()

    def test_directory(self):
        self.assertEqual(self.data["friends"][1],dict(id="3",name="AB",remark="hello"))
        for value in (-1,0,2**63,"abc"):
            with self.assertRaises(ValueError):
                directory.ident(value)
        with self.assertRaises(ValueError):
            directory.contacts({"user_id":1},[],[],2)

    def test_no_default_grants(self):
        self.assertFalse(web.POLICY.exists())
        for plugin in web.PLUGINS:
            self.assertEqual(self.body["plugins"][plugin],dict(friends=[],groups=[]))

    def test_save_and_revoke(self):
        self.body["plugins"]["skland"]=dict(friends=["3","3"],groups=["4"])
        updated=web.apply(self.data,self.body)
        self.assertEqual(updated,web.current(self.data))
        self.assertNotIn("hello",web.POLICY.read_text())
        self.assertEqual(updated["plugins"]["skland"],dict(friends=["3"],groups=["4"]))
        self.assertFalse(updated["plugins"]["power"]["groups"])
        updated["plugins"]["skland"]=dict(friends=[],groups=[])
        self.assertEqual(web.apply(self.data,updated)["revision"],2)
        self.assertFalse(web.current(self.data)["plugins"]["skland"]["friends"])

    def test_revision_and_identity(self):
        web.apply(self.data,self.body)
        with self.assertRaises(web.Problem) as stale:
            web.apply(self.data,self.body)
        self.assertEqual(stale.exception.status,409)
        for field in ("owner","bot"):
            with self.assertRaises(web.Problem):
                web.current(dict(self.data,**{field:"7"}))
            body=dict(web.current(self.data),**{field:"7"})
            with self.assertRaises(web.Problem):
                web.apply(self.data,body)

    def test_reject_unlisted_grants(self):
        for field,values in [("friends",["2"]),("friends",["4"]),("groups",["3"]),
                             ("groups",[4]),("groups","4"),("extra",[])]:
            body=copy.deepcopy(self.body)
            body["plugins"]["power"][field]=values
            with self.assertRaises(web.Problem):
                web.apply(self.data,body)
        self.body["plugins"]["other"]={}
        with self.assertRaises(web.Problem):
            web.apply(self.data,self.body)
        self.assertFalse(web.POLICY.exists())

    def test_legacy_policy_preserves_grants(self):
        import json
        self.body["plugins"]["power"]["groups"]=["4"]
        legacy=dict(self.body,memory_groups=["4"],memory_epochs={"4":1})
        web.POLICY.write_text(json.dumps(legacy))
        self.assertEqual(web.current(self.data),self.body)
        saved=web.apply(self.data,self.body)
        self.assertEqual(saved["plugins"],self.body["plugins"])
        self.assertEqual(saved["revision"],1)
        self.assertEqual(set(json.loads(web.POLICY.read_text())),set(self.body))

    def test_retired_fields_cannot_be_saved(self):
        with self.assertRaises(web.Problem):
            web.apply(self.data,dict(self.body,memory_groups=["4"]))
        self.assertFalse(web.POLICY.exists())

    def test_expired(self):
        with patch("web.socket.socket") as socket:
            stream=socket.return_value.__enter__.return_value.makefile.return_value.__enter__.return_value
            stream.read.return_value=b'{"timestamp":1}'
            with self.assertRaises(web.Problem):
                web.contacts()

    def test_profile_scope(self):
        request=dict(group="4",owner="2",bot="1",op="list")
        with patch("web.socket.socket") as socket:
            for bad in [dict(group="private"),dict(group="6"),dict(bot="9"),dict(owner="3"),
                        dict(op="raw"),dict(path="test"),dict(op="save",id="3",rev="v",locked={"未知":"a"}),
                        dict(op="delete",id="../3",rev="v"),dict(op="delete",id="3")]:
                with self.assertRaises(web.Problem):
                    web.profiles(self.data,request|bad)
            socket.assert_not_called()

    def test_profile_ops(self):
        import json
        req=dict(group="4",owner="2",bot="1",op="list")
        with patch("web.socket.socket") as socket:
            conn=socket.return_value.__enter__.return_value
            stream=conn.makefile.return_value.__enter__.return_value
            stream.read.return_value=b'{"rows":[]}'
            self.assertEqual(web.profiles(self.data,req),dict(rows=[]))
            conn.connect.assert_called_once_with("/profiles/admin.sock")
            stream.read.return_value=b'{"ok":true}'
            for op in ("save","delete","update"):
                body=dict(req,op=op,id="3",rev="v")
                if op=="save":
                    body["locked"]={"称呼":"小雪"}
                self.assertTrue(web.profiles(self.data,body)["ok"])
                self.assertEqual(json.loads(conn.sendall.call_args.args[0]),body)
            stream.read.return_value=b'{"error":"conflict"}'
            with self.assertRaises(web.Problem) as stale:
                web.profiles(self.data,body)
            self.assertEqual(stale.exception.status,409)

    def test_profile_title_is_read_only(self):
        req=dict(group="4",owner="2",bot="1",op="list")
        import json
        row=dict(id="3",card="雪花",groupTitle="初雪",fields={},locked={})
        with patch("web.exchange",return_value=dict(rows=[row])) as exchange:
            self.assertEqual(web.profiles(self.data,req),dict(rows=[row]))
            exchange.assert_called_once()
            self.assertEqual(json.loads(exchange.call_args.args[0]),dict(req,profileTitles=True))
            exchange.reset_mock()
            edit=dict(req,op="save",id="3",rev="v",locked={})
            for body in (dict(edit,groupTitle="新月"),dict(edit,locked={"群称号":"新月"}),
                         dict(req,profileTitles=True),dict(req,group="6")):
                with self.assertRaises(web.Problem):
                    web.profiles(self.data,body)
            exchange.assert_not_called()

    def test_profile_list_rechecks_session_after_roster_lookup(self):
        from unittest.mock import Mock
        handler=Mock(path="/api/profiles")
        req=dict(group="4",owner="2",bot="1",op="list")
        guard=Mock(side_effect=[(True,None),(False,None)])
        with patch("web.contacts",return_value=self.data), patch("web.exchange",return_value={"rows":[]}) as rpc:
            with self.assertRaises(web.Problem) as failure:
                web.Handler.authenticated(handler,req,"halo",{},guard,True,None)
            self.assertEqual(failure.exception.status,401)
            rpc.assert_called_once()
            handler.reply.assert_not_called()

    def test_speech_edit(self):
        settings=dict(manual=True,automatic=False,probability=0,cooldown=1440)
        edit=dict(op="setSpeech",scope="groups",id="4",bot="1",owner="2",settings=settings,revision=0)
        with patch.object(web,"exchange",return_value=dict(ok=True,message="已更新")) as send:
            for bad in [dict(bot="2"),dict(owner="3"),dict(enabled=1),dict(id="3"),dict(scope="friends"),
                        dict(extra=1),dict(revision=True),dict(revision=-1)]:
                with self.assertRaises(web.Problem):
                    web.voices(self.data,edit|bad)
            for invalid in [None,{},dict(manual=True),settings|dict(manual=1),settings|dict(automatic=0),
                            settings|dict(extra=True),settings|dict(probability=101),settings|dict(probability=-1),
                            settings|dict(probability=0.5),settings|dict(probability=True),settings|dict(cooldown=1441),
                            settings|dict(cooldown=-1),settings|dict(cooldown=False),settings|dict(cooldown="10")]:
                with self.assertRaises(web.Problem):
                    web.voices(self.data,edit|dict(settings=invalid))
            send.assert_not_called()
            for row in [edit,dict(edit,settings=dict(manual=False,automatic=True,probability=100,cooldown=0))]:
                self.assertTrue(web.voices(self.data,row)["ok"])
                self.assertEqual(web.json.loads(send.call_args.args[0]),row)

    def test_persona_edit(self):
        edit=dict(op="setVoice",scope="friends",id="3",bot="1",owner="2",role="keine",dm=True,revision=0)
        with patch.object(web,"exchange",return_value=dict(ok=True,message="顶号")) as send:
            for bad in [dict(bot="2"),dict(owner="3"),dict(role="root"),dict(dm=1),dict(id="2"),
                        dict(id="4"),dict(scope="groups",id="4"),dict(scope="group"),
                        dict(extra=1),dict(revision=True),dict(revision=-1)]:
                with self.assertRaises(web.Problem):
                    web.voices(self.data,edit|bad)
            send.assert_not_called()
            for row in [edit,dict(edit,dm=False,scope="groups",id="4"),dict(edit,id="2",dm=False)]:
                self.assertEqual(web.voices(self.data,row)["message"],"顶号")
                self.assertEqual(web.json.loads(send.call_args.args[0]),row)

    def test_persona_list(self):
        find=dict(op="voices",bot="1",owner="2")
        with patch.object(web,"exchange",return_value=dict(revision=0,friends={"3":{},"5":{}},groups={})) as send:
            self.assertEqual(web.voices(self.data,find)["friends"],{"3":{}})
            send.return_value={}
            with self.assertRaises(web.Problem):
                web.voices(self.data,find)

    def test_quota_edits(self):
        base=dict(bot="1",owner="2",revision=0)
        edit=dict(base,op="quota",personal=12,pool=90,weekTokens=60*1000*1000)
        with patch.object(web,"exchange",return_value={"ok":True,"revision":1}) as exchange:
            for bad in (dict(personal=True),dict(personal=0),dict(pool=-1),dict(pool=2**53),
                        dict(weekTokens=2**53),dict(weekTokens=0),dict(weekTokens=1.2),dict(weekTokens=True),dict(owner="4"),
                        dict(extra=2),dict(revision=-1),dict(op="exec")):
                with self.assertRaises(web.Problem):
                    web.quota(self.data,edit|bad)
            legacy=edit.copy()
            legacy.pop("weekTokens")
            with self.assertRaises(web.Problem):
                web.quota(self.data,legacy|dict(basis=1500))
            exchange.assert_not_called()
            self.assertTrue(web.quota(self.data,edit)["ok"])
            self.assertEqual(web.json.loads(exchange.call_args.args[0]),edit)
            exchange.return_value={"ok":True,"revision":0}
            with self.assertRaises(web.Problem):
                web.quota(self.data,edit)

    def test_issue_card(self):
        grant=dict(bot="1",owner="2",op="grant",member="3",revision=3,target="private")
        with patch.object(web,"exchange",return_value={"ok":True,"revision":4}) as exchange:
            for member in ("0","1","2","03",None,False,"+3","３"):
                with self.assertRaises(web.Problem):
                    web.quota(self.data,grant|dict(member=member))
            with self.assertRaises(web.Problem):
                web.quota(self.data,grant|dict(count=2))
            exchange.assert_not_called()
            self.assertEqual(web.quota(self.data,grant),dict(ok=True,notified=False))
            self.assertEqual(web.json.loads(exchange.call_args.args[0]),grant)

    def test_notice_route(self):
        grant=dict(bot="1",owner="2",op="grant",member="5",revision=3,target="4")
        with patch.object(web,"exchange",return_value=dict(ok=True,revision=4,notified=True)) as rpc:
            for bad in (dict(target="private"),dict(target="6"),dict(target=None),dict(member="3")):
                with self.assertRaises(web.Problem):
                    web.quota(self.data,grant|bad)
            rpc.assert_not_called()
            self.assertTrue(web.quota(self.data,grant)["notified"])
            rpc.assert_called_once()

    def test_drawing_rules(self):
        req=dict(bot="1",owner="2",op="artLimit",personal=3,total=24,revision=0)
        with patch.object(web,"exchange",return_value=dict(ok=True,revision=1)) as rpc:
            for bad in (dict(owner="3"),dict(personal=0),dict(total=-1),dict(total=1.2),
                        dict(personal=True),dict(total="24"),dict(extra=1),dict(total=9999+1)):
                with self.assertRaises(web.Problem):
                    web.quota(self.data,req|bad)
            rpc.assert_not_called()
            self.assertTrue(web.quota(self.data,req)["ok"])
            self.assertTrue(web.quota(self.data,req|dict(total=0))["ok"])
            rpc.return_value=dict(ok=True,revision=1)
            with self.assertRaises(web.Problem):
                web.quota(self.data,req|dict(revision=1))

    def test_art_report(self):
        query=dict(filter="4",period="1h",bot="1",owner="2")
        caps=dict(personal=3,total=24,revision=0,used=2,until=9)
        data=dict(report={},quota=None,start=1,step=2,now=3,art=dict(caps,sent=["private"]))
        with patch.object(web,"exchange",return_value=data):
            self.assertEqual(web.usage(self.data,query)["art"],caps)

    def test_art_member_cards(self):
        query=dict(filter="all",period="1h",bot="1",owner="2")
        row=dict(used=3,direct=1,rooms={"4":1,"5":1},mid=7,
                 groups=[dict(id="4",name="小雪",other="ignore"),dict(id="5",name="隔离")])
        art=dict(personal=2,total=24,revision=0,used=3,until=9,members={"3":row},
                 groups=["4","5"],sent=["private"])
        response=dict(report={},quota=None,start=1,step=2,now=3,art=art)
        with patch.object(web,"exchange",return_value=response):
            result=web.usage(self.data,query)["art"]
            self.assertEqual(result["groups"],["4"])
            self.assertEqual(result["members"],{"3":dict(used=3,remaining=0,direct=1,
                             rooms={"4":1},names={"4":"小雪"})})
            self.assertNotIn("sent",result)
            row["direct"]=0
            self.assertNotIn("members",web.usage(self.data,query)["art"])

    def test_art_member_empty_day(self):
        art=dict(used=0,personal=3,groups=["4"],members={})
        self.assertEqual(web.art_members(self.data,art),dict(groups=["4"],members={}))
        self.assertEqual(web.art_members(self.data,art|dict(used=1)),{})

    def test_quota_switch(self):
        req=dict(bot="1",owner="2",op="fiveHour",enabled=False,revision=2)
        with patch.object(web,"exchange",return_value=dict(ok=True,revision=3)) as send:
            for bad in [dict(enabled=0),dict(enabled="true"),dict(revision=True),dict(bot="2"),dict(extra=True)]:
                with self.assertRaises(web.Problem):
                    web.quota(self.data,req|bad)
            send.assert_not_called()
            self.assertTrue(web.quota(self.data,req)["ok"])
            self.assertEqual(web.json.loads(send.call_args.args[0]),req)

    def test_weekly_roster(self):
        base=dict(bot="1",owner="2",revision=1)
        add=dict(base,op="weekOnly",source="friends",member="3",enabled=True)
        with patch.object(web,"exchange",return_value=dict(ok=True,revision=2)) as send:
            for bad in [dict(member=x) for x in ("1","2","4","03","-1",3)] + [
                    dict(source="8"),dict(enabled=1),dict(member="1",source="roster"),dict(target="4")]:
                with self.assertRaises(web.Problem):
                    web.quota(self.data,add|bad)
            send.assert_not_called()
            for body in [add,dict(add,source="4",member="5"),dict(add,source="roster",enabled=False)]:
                self.assertTrue(web.quota(self.data,body)["ok"])
                self.assertEqual(web.json.loads(send.call_args.args[0]),body)
            send.return_value=dict(ok=True,revision=4)
            with self.assertRaises(web.Problem):
                web.quota(self.data,add)

    def test_quota_directory(self):
        req=dict(bot="1",owner="2",op="quotaMembers",source="4",revision=1)
        with patch.object(web,"exchange",return_value=dict(items=[],extra="ignore")) as send:
            for bad in [dict(source=4),dict(source="5"),dict(source="friends"),dict(owner="3"),dict(enabled=True)]:
                with self.assertRaises(web.Problem):
                    web.quota(self.data,req|bad)
            send.assert_not_called()
            self.assertEqual(web.quota(self.data,req),dict(items=[]))
            send.return_value={}
            with self.assertRaises(web.Problem):
                web.quota(self.data,req)

    def test_usage_scope(self):
        body=dict(filter="4",period="1h",bot="1",owner="2")
        with patch.object(web,"exchange") as exchange:
            for fields in (dict(owner="3"),dict(bot="2"),dict(filter="5"),dict(period="all"),
                           dict(path="test"),dict(op="delete"),dict(filter=[])):
                with self.assertRaises(web.Problem):
                    web.usage(self.data,body|fields)
            exchange.assert_not_called()

    def test_usage_read(self):
        import json
        result=dict(report={},quota=None,start=1,step=2,now=3)
        with patch.object(web,"exchange",return_value=dict(result,rows=["hidden"])) as exchange:
            for scope,period in zip(("all","4","private","system"),("1h","24h","7d","30d")):
                body=dict(filter=scope,period=period,bot="1",owner="2")
                self.assertEqual(web.usage(self.data,body),result)
                self.assertEqual(json.loads(exchange.call_args.args[0]),dict(body,op="usage"))
            exchange.return_value={"ok":True}
            with self.assertRaises(web.Problem):
                web.usage(self.data,body)

    def test_remember(self):
        config=dict(hash=secrets.token_hex(32))
        key=secrets.token_urlsafe(32)
        with patch.object(web,"DEVICES",web.POLICY.with_name("devices.json")):
            web.change_device(key,config,True)
            self.assertNotIn(key,web.DEVICES.read_text())
            web.SESSIONS.clear()
            self.assertEqual(web.valid_session(key,"local",config),(True,None))
            with self.assertRaises(web.Problem):
                web.valid_session(key+"x","local",config)
            with self.assertRaises(web.Problem):
                web.valid_session(key,"local",dict(hash=secrets.token_hex(32)))
            web.change_device(key,config,False)
            with self.assertRaises(web.Problem):
                web.valid_session(key,"local",config)

    def test_temporary_session(self):
        with patch.object(web,"DEVICES",web.POLICY.with_name("devices.json")):
            key=secrets.token_urlsafe(32)
            config=dict(hash=secrets.token_hex(32))
            web.SESSIONS[key]=("local",time.monotonic()+10)
            self.assertFalse(web.valid_session(key,"local",config)[0])
            with self.assertRaises(web.Problem):
                web.valid_session(key,"elsewhere",config)
            web.SESSIONS.clear()
            with self.assertRaises(web.Problem):
                web.valid_session(key,"local",config)
            self.assertFalse(web.DEVICES.exists())

    def test_login(self):
        salt=secrets.token_bytes(16)
        sample=secrets.token_hex(16)
        digest=hashlib.scrypt(sample.encode(),salt=salt,n=2**15,r=8,p=1,maxmem=64*1024*1024)
        config=dict(user="test",salt=salt.hex(),hash=digest.hex())
        session=web.login("local",dict(user="test",password=sample),config)
        self.assertEqual(web.SESSIONS[session][0],"local")
        self.assertTrue(web.SESSIONS[session][1]>time.monotonic())
        for i in range(9):
            with self.assertRaises(web.Problem) as err:
                web.login("other",dict(user="test",password=""),config)
            self.assertEqual(err.exception.status,401 if i<8 else 429)


if __name__=="__main__":
    unittest.main()
