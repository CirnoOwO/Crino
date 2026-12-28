import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import secrets
import socket
import struct
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import unquote
from xml.etree import ElementTree

import portal
import web


class Portal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(patch.object(web, "POLICY", self.root / "policy.json"))
        self.enterContext(patch.object(web, "ATTEMPTS", {}))
        self.enterContext(patch.object(web, "SESSIONS", {}))
        self.people = dict(bot="1", owner="2", friends=[dict(id="2"),dict(id="3")],
                           groups=[dict(id="4")])
        self.book = self.enterContext(patch.object(web,"contacts",return_value=self.people))
        self.config = {}
        self.guard = lambda:(True,None)

    def call(self, action, body):
        return portal.dispatch(web, self.config, action, body, self.guard)

    def test_inline_icon_on_both_pages(self):
        class Icons(HTMLParser):
            def handle_starttag(self, tag, attrs):
                if tag == "link" and dict(attrs).get("rel") == "icon":
                    links.append(dict(attrs))

        standalone = (web.ROOT / web.ASSETS["/"][0]).read_text(encoding="utf8")
        for html in (standalone, self.call("shell", {})["html"]):
            links = []
            Icons().feed(html.split("</head>", 1)[0])
            self.assertEqual(len(links), 1)
            link = links[0]
            self.assertEqual(link["type"], "image/svg+xml")
            self.assertEqual(link["sizes"], "any")
            mime, payload = link["href"].split(",", 1)
            self.assertEqual(mime, "data:image/svg+xml")
            svg = ElementTree.fromstring(unquote(payload))
            self.assertEqual(svg.tag.rsplit("}", 1)[-1], "svg")
            self.assertEqual(svg.get("viewBox"), "0 0 32 32")
            self.assertTrue(svg.findall("{*}path"))
            for element in svg.iter():
                self.assertIn(element.tag.rsplit("}", 1)[-1],
                              ("svg", "defs", "linearGradient", "stop", "rect", "path"))
                self.assertFalse(any("href" in k or k.lower().startswith("on") for k in element.attrib))
        self.book.assert_not_called()

    def test_no_login_cookie_or_filename(self):
        for action in ("login","logout","shell/..","/api/data","console.sock","config",""):
            with self.assertRaises(web.Problem):
                self.call(action,{})
        for invalid in ({"path":"web.py"},[],None):
            with self.assertRaises(web.Problem):
                self.call("shell",invalid)
        html = self.call("shell",{})["html"]
        self.assertIn("data:text/javascript;base64,",html)
        self.assertNotIn('src="/',html)
        self.assertNotIn('href="/',html)
        self.assertFalse(web.SESSIONS)
        self.book.assert_not_called()

    def test_same_policy_and_revision(self):
        data = self.call("data",{})
        initial = data["policy"]
        self.assertEqual(data["directory"], self.people)
        self.assertTrue(data["remember"])
        self.assertIsNone(data["remaining"])
        edit = {key:initial[key] for key in ("revision","bot","owner","plugins")}
        edit["plugins"]["skland"]["friends"] = ["3"]
        updated = self.call("save",edit)
        self.assertEqual(updated["policy"],web.current(self.people))
        self.assertEqual(updated["policy"]["revision"],initial["revision"]+1)
        with self.assertRaises(web.Problem) as conflict:
            self.call("save",edit)
        self.assertEqual(conflict.exception.status,409)
        self.assertFalse(web.SESSIONS)

    def test_guard_rechecked_before_save(self):
        rules = self.call("data",{})["policy"]
        edit = {key:rules[key] for key in ("revision","bot","owner","plugins")}
        checks = iter([(True,None),(False,1)])
        self.guard = lambda:next(checks)
        with self.assertRaises(web.Problem):
            self.call("save",edit)
        self.assertFalse(web.POLICY.exists())

    def test_password_before_deploy(self):
        salt = secrets.token_bytes(16)
        pw = secrets.token_urlsafe(16)
        self.config = dict(salt=salt.hex(), hash=hashlib.scrypt(pw.encode(), salt=salt, n=2**15,
                           r=8,p=1,maxmem=64*1024*1024).hex())
        self.config["user"] = "operator"
        task = dict(op="deploy",revision="open",room="private",candidate="sun",review="seen")
        with patch.object(web,"bridge",return_value={"accepted":True}) as bridge:
            attempt = task.copy()
            attempt["password"] = secrets.token_urlsafe(16)
            for value in (task,attempt,task|{"op":"exec"}):
                with self.assertRaises(web.Problem):
                    self.call("workbench",value)
            bridge.assert_not_called()
            attempt["password"] = pw
            self.assertTrue(self.call("workbench",attempt)["accepted"])
            bridge.assert_called_once_with(task)
        self.assertFalse(web.SESSIONS)

    def test_upload_gate(self):
        with patch.object(web,"emoji",return_value={"ok":True}) as gallery:
            with web.UPLOAD_SLOT, self.assertRaises(web.Problem) as busy:
                self.call("emoji-upload",{})
            self.assertEqual(busy.exception.status,429)
            gallery.assert_not_called()
            self.assertTrue(self.call("emoji-upload",{"op":"add"})["ok"])
            gallery.assert_called_once_with({"op":"add"},True)

    @unittest.skipUnless(hasattr(socket,"SO_PEERCRED"),"Linux peer check")
    def test_wire(self):
        def call(prefix, raw, size=None, peer=None):
            a,b = socket.socketpair()
            with a,b:
                a.sendall(prefix+b"\n"+struct.pack("!I",len(raw) if size is None else size)+raw)
                a.shutdown(socket.SHUT_WR)
                portal.exchange(b,os.geteuid() if peer is None else peer,web,self.config)
                with a.makefile("rb") as src:
                    code,n = struct.unpack("!II",src.read(8))
                    return code,json.loads(src.read(n))
        self.assertEqual(call(b"data",b"{}",peer=os.geteuid()+1)[0],403)
        self.assertEqual(call(b"data",b"{}",size=256*1024+1)[0],413)
        self.assertEqual(call(b"data",b"[]")[0],400)
        self.assertEqual(call(b"data",b"{?")[0],400)
        self.assertEqual(call(b"login",b"{}")[0],404)
        self.book.assert_not_called()
        status,payload = call(b"data",b"{}")
        self.assertEqual((status,payload["directory"]),(200,self.people))
        self.assertFalse(web.SESSIONS)

    @unittest.skipUnless(hasattr(socket,"SO_PEERCRED"),"Linux socket filesystem")
    def test_socket_lifecycle(self):
        folder = self.root / "ipc"
        folder.mkdir(mode=0o700)
        path = folder / "console.sock"
        path.write_text("keep")
        with self.assertRaises(ValueError):
            portal.listen(folder)
        self.assertEqual(path.read_text(),"keep")
        path.unlink()
        path.symlink_to(folder / "missing")
        with self.assertRaises(ValueError):
            portal.listen(folder)
        path.unlink()
        with portal.listen(folder):
            self.assertEqual(path.stat().st_mode & 0o777,0o600)
            with self.assertRaises(ValueError):
                portal.listen(folder)
        with portal.listen(folder):
            self.assertTrue(path.is_socket())
        folder.chmod(0o755)
        with self.assertRaises(ValueError):
            portal.listen(folder)
