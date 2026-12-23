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

    def test_expired(self):
        with patch("web.socket.socket") as socket:
            stream=socket.return_value.__enter__.return_value.makefile.return_value.__enter__.return_value
            stream.read.return_value=b'{"timestamp":1}'
            with self.assertRaises(web.Problem):
                web.contacts()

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
