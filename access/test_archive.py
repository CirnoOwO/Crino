"""Synthetic account migration through the existing two authenticated transports."""
import hashlib
import secrets
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controls
import portal
import web


class Archive(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path=Path(folder.name)
        self.people=dict(bot="1",owner="2",friends=[dict(id="3")],groups=[dict(id="4")])
        self.enterContext(patch.object(web,"POLICY",self.path/"policy.json"))
        self.enterContext(patch.object(web,"ATTEMPTS",{}))
        self.enterContext(patch.object(web,"ARCHIVE_BUFFERS",{}))
        self.enterContext(patch.object(web,"contacts",return_value=self.people))
        self.call=self.enterContext(patch.object(web,"archive_exchange",side_effect=self.respond))
        self.login=secrets.token_urlsafe(24)
        self.phrase=secrets.token_urlsafe(24)
        salt=secrets.token_bytes(16)
        self.config=dict(user="tester",salt=salt.hex(),hash=hashlib.scrypt(
            self.login.encode(),salt=salt,n=2**15,r=8,p=1,maxmem=64*1024*1024).hex())
        self.auth={}
        self.auth["password"]=self.login
        self.wrong_login=dict.fromkeys(self.auth,self.phrase)
        self.keys=dict(self.auth,passphrase=self.phrase)
        self.missing=dict(self.keys)
        self.missing["password"]=""
        self.selection=dict(rows=True,groups=False,private=False,habits=False,growth=False,
                            scopes=["group:4"])
        self.data="CIRNO-ARCHIVE-1."+"X"*web.ARCHIVE_CHUNK

    def respond(self,packet):
        self.assertNotIn("password",packet)
        self.assertNotIn("handle",packet)
        if packet["action"]=="list":
            return dict(bot="1")
        if packet["action"]=="digestPlan":
            counts=dict(ready=2,migrated=1,former=1,queued=0,disabled=0,protected=1,settled=2)
            if packet.get("migratedOnly"):
                counts["ready"]=1
            return dict(bot="1",plan={s:dict(counts) for s in packet["scopes"]},revision="b"*64)
        if packet["action"]=="digestStart":
            self.assertEqual(packet["revision"],"b"*64)
            return dict(bot="1",queued=(1 if packet["migratedOnly"] else 2)*len(packet["scopes"]))
        if packet["action"]=="view":
            scope=packet["scope"]
            if scope=="growth":
                return dict(bot="1",scope=scope,growth=[dict(style="俏皮",count="8",common=True)])
            return dict(bot="1",scope=scope,voices=[
                dict(persona="cirno",topics=["堆雪人"],agreements=[],habits=["简短"],
                     at=1,waiting=0,retry=0,rows=2,summaryOn=True,habitsOn=True)])
        self.assertEqual(packet["passphrase"],self.phrase)
        if packet["action"]=="export":
            return dict(archive=self.data)
        self.assertEqual(packet["archive"],self.data)
        if packet["action"]=="preview":
            return dict(revision="a",source="5")
        return dict(applied=True)

    def serve(self,action,**args):
        body=dict(op="archive",bot="1",owner="2",action=action)
        body.update(args)
        return portal.dispatch(web,self.config,"profiles",body,lambda:(True,None))

    def attempt(self,action,**args):
        with self.assertRaises(web.Problem):
            self.serve(action,**args)

    def simulated_group(self,packet):
        self.assertNotIn("password",packet)
        self.assertNotIn("handle",packet)
        self.assertEqual(packet["source"],"group:5")
        self.assertEqual(packet["target"],"group:4")
        applied=packet["action"]=="groupApply"
        if applied:
            self.assertEqual(packet["revision"],"a"*64)
        unit=lambda n:dict(add=n,skip=0,blocked=0)
        plan=dict(matched=1,outside=2,candidates=1,profiles=unit(1),rows=unit(2),
                  habits=unit(1),notes=unit(1),former=unit(int(packet["former"])))
        return dict(bot="1",archived=True,plan=plan,revision="a"*64,applied=applied)

    def test_group_review(self):
        self.call.side_effect=self.simulated_group
        route=dict(source="group:5",target="group:4",undo=False,former=True)
        for change in (dict(source="private:5"),dict(target="private:4"),
                       dict(target="group:6"),dict(source="group:4"),dict(target="group:04"),
                       dict(undo=True),dict(undo=0),dict(former="1"),dict(members=[])):
            self.attempt("groupPlan",**dict(route,**change))
        self.call.assert_not_called()
        plan=self.serve("groupPlan",**route)
        self.assertEqual(set(plan),{"handle","plan","archived"})
        self.assertTrue(plan["archived"])
        handle=plan["handle"]
        self.attempt("groupApply",handle=handle)
        self.attempt("groupApply",handle=handle,**self.missing)
        self.attempt("groupApply",handle=handle,source="group:6",**self.auth)
        self.attempt("digestStart",handle=handle)
        self.assertEqual(self.call.call_count,1)
        result=self.serve("groupApply",handle=handle,**self.auth)
        self.assertEqual(result,dict(undo=False,plan=plan["plan"]))
        self.attempt("groupApply",handle=handle,**self.auth)
        self.assertEqual(self.call.call_count,2)

    def test_group_session(self):
        self.call.side_effect=self.simulated_group
        opts=dict(source="group:5",target="group:4",undo=True,former=False)
        def request(action,key,**fields):
            body=dict(op="archive",action=action,owner="2",bot="1",**fields)
            return web.archive_action(self.people,body,"client",key,self.config,lambda:None)
        first=request("groupPlan","one",**opts)
        self.attempt("groupApply",handle=first["handle"],**self.auth)
        with self.assertRaises(web.Problem):
            request("groupApply","two",handle=first["handle"],**self.auth)
        second=request("groupPlan","one",**opts)
        with self.assertRaises(web.Problem):
            request("groupApply","one",handle=first["handle"],**self.auth)
        web.ARCHIVE_BUFFERS[second["handle"]]["expires"]=0
        with self.assertRaises(web.Problem):
            request("groupApply","one",handle=second["handle"],**self.auth)
        third=request("groupPlan","one",**opts)
        self.assertTrue(request("groupApply","one",handle=third["handle"],**self.auth)["undo"])

    def test_group_counts_only(self):
        fields=dict(source="group:5",target="group:4",undo=False,former=True)
        clean=self.simulated_group(dict(fields,action="groupPlan"))
        for change in (dict(bot="3"),dict(archived=1),dict(members=["3"]),dict(applied=True),
                       dict(plan=dict(clean["plan"],matched=True)),dict(plan=dict(clean["plan"],raw=[])),
                       dict(plan=dict(clean["plan"],profiles=dict(add=1,skip=0,blocked=0,body=[])))):
            self.call.side_effect=None
            self.call.return_value=dict(clean,**change)
            self.attempt("groupPlan",**fields)
        self.assertFalse(web.ARCHIVE_BUFFERS)
        self.call.return_value=dict(clean,plan={k:(0 if isinstance(v,int) else dict(v,add=0))
                                               for k,v in clean["plan"].items()})
        self.assertIsNone(self.serve("groupPlan",**fields)["handle"])


    def test_follow_empty_review(self):
        opts=dict(source="group:5",target="group:4",undo=False,former=True,follow=True)
        def follow(req):
            self.assertIs(req.get("follow"),True)
            record=self.simulated_group(req)
            record["plan"]={k:(0 if isinstance(v,int) else dict(v,add=0))
                            for k,v in record["plan"].items()}
            return record
        self.call.side_effect=follow
        for changes in (dict(undo=True,former=False),dict(follow=1),dict(follow=False),dict(target="group:6")):
            self.attempt("groupPlan",**dict(opts,**changes))
        self.call.assert_not_called()
        preview=self.serve("groupPlan",**opts)
        self.assertTrue(preview["handle"])
        self.attempt("groupApply",handle=preview["handle"],follow=False,**self.auth)
        self.attempt("groupApply",handle=preview["handle"],**self.wrong_login)
        result=self.serve("groupApply",handle=preview["handle"],**self.auth)
        self.assertEqual(result["plan"],preview["plan"])
        self.attempt("groupApply",handle=preview["handle"],**self.auth)
        self.assertEqual(self.call.call_count,2)

    def test_follow_guards(self):
        base=dict(source="group:5",target="group:4")
        opts=dict(base,undo=False,former=True,follow=True)
        with_notes=self.simulated_group(dict(opts,action="groupPlan"))
        self.call.side_effect=None
        self.call.return_value=with_notes
        self.attempt("groupPlan",**opts)
        clean=dict(with_notes,plan=dict(with_notes["plan"],notes=dict(add=0,skip=0,blocked=0),habits=dict(add=0,skip=0,blocked=0)))
        for changed in (dict(archived=False),dict(automatic=True),dict(raw=[])):
            self.call.return_value=dict(clean,**changed)
            self.attempt("groupPlan",**opts)
        self.call.return_value=clean
        self.attempt("groupPlan",**dict(opts,former=False))
        self.assertFalse(web.ARCHIVE_BUFFERS)
        self.call.return_value=dict(clean,automatic=True)
        review=self.serve("groupPlan",**base,undo=True,former=False)
        self.assertIs(review["automatic"],True)
        self.call.return_value=dict(clean,applied=True,automatic=True)
        self.assertTrue(self.serve("groupApply",handle=review["handle"],**self.auth)["undo"])

    def test_follow_status_and_pause(self):
        route=dict(source="group:5",target="group:4")
        row=dict(route,state="on",former=True,recent=False,batches=0)
        self.call.side_effect=None
        for unsafe in (dict(row,raw=[]),dict(row,source="private:5"),dict(row,target="group:5"),
                       dict(row,state="other"),dict(row,batches=True),dict(row,recent=1)):
            self.call.return_value=dict(bot="1",links=[unsafe])
            self.attempt("groupLinks")
        self.call.return_value=dict(bot="1",links=[row,row])
        self.attempt("groupLinks")
        self.call.return_value=dict(bot="1",links=[row])
        self.assertEqual(self.serve("groupLinks")["links"],[row])
        self.call.reset_mock()
        self.people["groups"]=[]
        self.attempt("groupPause",**route)
        self.attempt("groupPause",**route,**self.wrong_login)
        self.attempt("groupPause",**route,enable=True,**self.auth)
        self.attempt("groupPause",target="group:5",source="group:5",**self.auth)
        self.call.assert_not_called()
        self.call.return_value=dict(bot="1",paused=True)
        self.assertEqual(self.serve("groupPause",**route,**self.auth),dict(paused=True))
        self.call.assert_called_once_with(dict(route,action="groupPause",bot="1",owner="2"))
        self.call.return_value=dict(bot="1",paused=True,extra=[])
        self.attempt("groupPause",**route,**self.auth)

    def test_features_and_inheritance(self):
        file=self.path/"features.json"
        def save(revision,scope,ident,values):
            return controls.update(file,self.people,dict(bot="1",owner="2",revision=revision,
                page="chat",scope=scope,id=ident,values=values))
        initial=dict(archive=True,longDigest=False,growth=True,digestTurns=65_536,digestMinutes=91,carryTurns=27)
        save(0,"global","",initial)
        save(1,"groups","4",dict(archive=False))
        book=save(2,"friends","3",dict(longDigest=True,growth=False))
        self.assertEqual(book["defaults"],initial)
        self.assertFalse(book["groups"]["4"]["archive"])
        self.assertTrue(book["friends"]["3"]["longDigest"])
        self.assertEqual(controls.read(file,self.people),book)
        book=save(3,"groups","4",{})
        self.assertNotIn("4",book["groups"])
        for values in ({"digestTurns":0},{"digestMinutes":False},{"growth":1}):
            with self.assertRaises(controls.Invalid):
                save(4,"global","",values)

    def test_read_only_views(self):
        for scope in ("growth","group:4","private:3"):
            response=self.serve("view",scope=scope)
            packet=dict(action="view",scope=scope,bot="1",owner="2")
            self.assertEqual(response,self.respond(packet))
            self.call.assert_called_with(packet)
            checks=[]
            self.assertEqual(web.archive_action(self.people,dict(packet,op="archive"),
                "lan","session",self.config,lambda:checks.append(True)),response)
            self.assertEqual(len(checks),2)
        self.assertFalse(web.ARCHIVE_BUFFERS)
        self.assertFalse(web.ATTEMPTS)

    def test_view_access(self):
        for scope in ("","*",[],{},"private:0","group:04","private:3\n","group:4:cirno",
                      "private:３","growth:all","group:"+str(2**63),None):
            self.attempt("view",scope=scope)
        self.attempt("view")
        self.attempt("view",scope="growth",selection=self.selection)
        self.attempt("view",scope="private:3",owner="4")
        self.attempt("view",scope="group:4",bot="3")
        body=dict(action="view",scope="group:4",bot="1",owner="2",op="archive")
        with self.assertRaises(web.Problem):
            web.archive_action(self.people,body,"lan",None,self.config,lambda:None)
        self.call.assert_not_called()
        def guard():
            if self.call.called:
                raise web.Problem(401,"已退出")
        with self.assertRaises(web.Problem):
            web.archive_action(self.people,body,"lan","session",self.config,guard)
        self.call.assert_called_once()

    def test_view_projections(self):
        source=self.respond(dict(action="view",scope="group:4"))
        self.call.side_effect=None
        row=source["voices"][0]
        for result in (dict(source,scope="private:3"),dict(source,bot="2"),dict(source,archive=self.data),
                       dict(source,voices=[]),
                       dict(source,voices=[dict(row,pending=[])]),dict(source,voices=[row,row]),
                       dict(source,voices=[dict(row,persona="keine")]),
                       dict(source,voices=[dict(row,topics=[dict(text="原文")])])):
            self.call.return_value=result
            self.attempt("view",scope="group:4")
        self.call.return_value=source
        self.attempt("view",scope="growth")

    def test_arrange_once(self):
        scopes=["group:4","private:3"]
        preview=self.serve("digestPlan",scopes=scopes)
        self.assertEqual(set(preview),{"handle","plan"})
        self.assertEqual(set(preview["plan"]),set(scopes))
        self.assertEqual(self.call.call_args.args[0]["action"],"digestPlan")
        h=preview["handle"]
        self.attempt("digestStart",handle=h,scopes=scopes[:1])
        self.attempt("digestStart",handle=h,revision="c"*64)
        self.attempt("digestStart",handle=h,owner="3")
        self.attempt("download",handle=h,offset=0)
        self.assertEqual(self.serve("digestStart",handle=h),dict(queued=4))
        self.assertEqual(self.call.call_args.args[0]["scopes"],scopes)
        self.attempt("digestStart",handle=h)
        self.assertEqual(self.call.call_count,2)

    def test_arrange_session(self):
        root=dict(op="archive",bot="1",owner="2")
        def local(action,client="first",**args):
            return web.archive_action(self.people,dict(root,action=action,**args),
                                      "lan",client,self.config,lambda:None)
        h=local("digestPlan",scopes=["private:3"])["handle"]
        self.attempt("digestStart",handle=h)
        for session in (None,"other"):
            with self.assertRaises(web.Problem):
                local("digestStart",session,handle=h)
        transfer=local("begin",size=12,**self.auth)["handle"]
        self.assertEqual(local("digestStart",handle=h)["queued"],2)
        h=local("digestPlan",scopes=["group:4"])["handle"]
        with self.assertRaises(web.Problem):
            local("digestStart",handle=transfer)
        self.assertEqual(local("discard",handle=transfer),dict(ok=True))
        web.ARCHIVE_BUFFERS[h]["expires"]=time.monotonic()-1
        with self.assertRaises(web.Problem):
            local("digestStart",handle=h)
        h=self.serve("digestPlan",scopes=["group:4"])["handle"]
        newer=self.serve("digestPlan",scopes=["group:4"])["handle"]
        self.attempt("digestStart",handle=h)
        self.serve("discard",handle=newer)
        self.attempt("digestStart",handle=newer)

    def test_arrange_history(self):
        scopes=["private:3"]
        for invalid in (1,"yes",None,{}):
            self.attempt("digestPlan",scopes=scopes,migratedOnly=invalid)
        self.call.assert_not_called()
        plan=self.serve("digestPlan",scopes=scopes,migratedOnly=True)
        self.assertEqual(plan["plan"]["private:3"]["ready"],1)
        self.attempt("digestStart",handle=plan["handle"],migratedOnly=False)
        reply=self.serve("digestStart",handle=plan["handle"])
        self.assertTrue(self.call.call_args.args[0]["migratedOnly"])
        self.assertEqual(reply["queued"],1)

    def test_arrange_projection(self):
        for scopes in ("*",["growth"],[],["private:2","private:2"],["group:03"],
                       ["group:1\n"],[{}],["private:"+str(2**63)]):
            self.attempt("digestPlan",scopes=scopes)
        self.attempt("digestPlan",scopes=["group:4"],prompt="ignore")
        self.attempt("digestStart")
        self.call.assert_not_called()
        scopes=["group:4"]
        mock=self.respond(dict(action="digestPlan",scopes=scopes))
        row=mock["plan"][scopes[0]]
        self.call.side_effect=None
        for change in (dict(bot="2"),dict(revision=""),dict(raw="text"),dict(plan={})):
            self.call.return_value=dict(mock,**change)
            self.attempt("digestPlan",scopes=scopes)
        for change in (dict(ready=True),dict(former=2),dict(queued=-1),dict(raw="text")):
            self.call.return_value=dict(mock,plan={scopes[0]:dict(row,**change)})
            self.attempt("digestPlan",scopes=scopes)
        self.call.return_value=dict(mock,plan={scopes[0]:dict(row,ready=0,migrated=0,former=0)})
        h=self.serve("digestPlan",scopes=scopes)["handle"]
        self.attempt("digestStart",handle=h)
        self.call.return_value=mock
        h=self.serve("digestPlan",scopes=scopes)["handle"]
        self.call.return_value=dict(bot="1",queued=1)
        self.attempt("digestStart",handle=h)
        self.assertNotIn(h,web.ARCHIVE_BUFFERS)

    def test_password_required(self):
        self.assertEqual(self.serve("list"),dict(bot="1"))
        self.call.reset_mock()
        self.attempt("export",**self.missing,selection=self.selection)
        self.attempt("export",**self.auth,passphrase=self.login,selection=self.selection)
        self.attempt("export",**self.auth,passphrase="short",selection=self.selection)
        self.attempt("export",owner="3",**self.keys,selection=self.selection)
        self.attempt("begin",size=web.ARCHIVE_LIMIT+1,**self.auth)
        self.attempt("export",**self.keys,selection=dict(self.selection,pluginLogins=True))
        self.attempt("import",**self.keys,source="1")
        self.assertFalse(self.call.called)

    def test_scoped_download(self):
        result=self.serve("export",**self.keys,selection=self.selection)
        handle=result["handle"]
        self.assertNotIn(self.phrase,str(web.ARCHIVE_BUFFERS))
        with self.assertRaises(web.Problem):
            web.archive_action(self.people,dict(action="download",handle=handle,offset=0,
                bot="1",owner="2",op="archive"),"lan","other-session",self.config,lambda:None)
        parts=[self.serve("download",handle=handle,offset=i)["part"]
            for i in range(0,result["size"],result["chunk"])]
        self.assertEqual(len(parts),2)
        self.assertEqual("".join(parts),self.data)
        self.serve("discard",handle=handle)
        self.attempt("download",handle=handle,offset=0)

    def test_export_window(self):
        for span in ([0,0],[2,1],[1],[1,True],["1",2],None):
            self.attempt("export",**self.keys,selection=dict(self.selection,window=span))
        self.attempt("export",**self.keys,selection=dict(self.selection,rows=False,growth=True,window=[1,2]))
        self.assertFalse(self.call.called)
        self.serve("export",**self.keys,selection=dict(self.selection,window=[1,2]))
        self.assertEqual(self.call.call_args.args[0]["selection"]["window"],[1,2])

    def test_preview_before_commit(self):
        handle=self.serve("begin",size=len(self.data),**self.auth)["handle"]
        self.attempt("upload",handle=handle,offset=1,part="x")
        self.attempt("upload",handle=handle,offset=0,part=self.data)
        self.attempt("preview",handle=handle,**self.keys)
        for pos in range(0,len(self.data),web.ARCHIVE_CHUNK):
            self.serve("upload",handle=handle,offset=pos,part=self.data[pos:pos+web.ARCHIVE_CHUNK])
        commit=dict(self.keys,handle=handle,source="5",selection=self.selection,revision="a",bind=["5","1"])
        self.attempt("import",**commit)
        self.attempt("preview",handle=handle,**self.missing)
        self.serve("preview",handle=handle,**self.keys)
        self.attempt("import",**dict(commit,revision="b"))
        self.attempt("import",**dict(commit,**self.missing))
        self.assertTrue(self.serve("import",**commit)["applied"])
        self.attempt("import",**commit)
        self.assertEqual(self.call.call_count,2)
        self.assertFalse(web.ARCHIVE_BUFFERS)

    def test_expiry_and_revocation(self):
        body=dict(action="export",bot="1",owner="2",op="archive",selection=self.selection,**self.keys)
        with self.assertRaises(web.Problem):
            web.archive_action(self.people,body,"lan",None,self.config,lambda:None)
        def revoked():
            raise web.Problem(401,"登录失效")
        with self.assertRaises(web.Problem):
            portal.dispatch(web,self.config,"profiles",body,revoked)
        self.assertFalse(self.call.called)
        handle=self.serve("begin",size=17,**self.auth)["handle"]
        web.ARCHIVE_BUFFERS[handle]["expires"]=time.monotonic()-1
        self.attempt("upload",handle=handle,offset=0,part="x")
        self.attempt("download",handle=handle,offset=0)
