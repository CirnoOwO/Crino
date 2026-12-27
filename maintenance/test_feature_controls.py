"""QQ switches never disable the authenticated web workbench."""
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

import daemon
import dialogue


class Ingress(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        home=Path(folder.name)
        ctx=patch.object(daemon,"ROOT",home)
        ctx.start()
        self.addCleanup(ctx.stop)
        self.path=home/"route"/"acl"/"features.json"
        self.path.parent.mkdir(parents=True)

    def test_default_and_invalid(self):
        self.assertTrue(daemon.qq_maintenance())
        for switch in (True,False,"on",0):
            self.path.write_text(json.dumps(dict(version=1,revision=1,defaults=dict(maintenance=switch))))
            self.assertIs(daemon.qq_maintenance(),switch is True)
        self.path.write_text("{")
        self.assertFalse(daemon.qq_maintenance())

    def test_disabled_routes(self):
        self.path.write_text(json.dumps(dict(version=1,revision=1,defaults=dict(maintenance=False))))
        room=55
        decisions=dialogue.Decisions(room)
        a,b=socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        rows=[
            dict(id=1,natural=True,text="今天真冷。"),
            dict(id=2,natural=True,text="好"),
            dict(id=3,natural=True,text="帮我画画"),
            dict(id=4,natural=True,text="继续维护",reply_id=9),
            dict(id=5,natural=True,text="确认部署 测试"),
            dict(id=6,text="/维护 取消"),
            dict(id=7,natural=True,text="停止维护",reply_id=8),
        ]
        rows[-1]["group_id"]=room
        b.sendall(b"".join((json.dumps(d)+"\n").encode() for d in rows))
        b.shutdown(socket.SHUT_WR)
        pool=Mock()
        daemon.dispatch(a,pool,[],decisions)
        pool.submit.assert_not_called()
        for i in (1,2,3):
            self.assertFalse(decisions.claimed((0,i)))
        for i in (4,5):
            self.assertTrue(decisions.claimed((0,i)))
        self.assertTrue(decisions.claimed((room,7)))
        a.shutdown(socket.SHUT_WR)
        lines=b.recv(4096).splitlines()
        self.assertEqual(len(lines),4)
        self.assertNotIn("测试",str([json.loads(x) for x in lines]))

    def test_web_route_remains(self):
        self.path.write_text(json.dumps(dict(version=1,revision=1,defaults=dict(maintenance=False))))
        event=dict(id=1,web=True,text="/维护 状态")
        reply=Mock()
        with (patch.object(daemon,"command",return_value="done") as command,
              patch.object(daemon,"read",return_value=dict(seen=[])),
              patch.object(daemon,"save"),patch("workbench.record")):
            daemon.execute(event,reply)
        command.assert_called_once()
        reply.assert_called_once_with("done")
