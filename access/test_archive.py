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
