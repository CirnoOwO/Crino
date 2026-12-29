"""Only approved maintenance output crosses the read-only web boundary."""
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import feed
from test_progress import change, read_line
import test_progress


class Console(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "maintenance.json"
        self.view = feed.Feed(self.path)
        for ctx in (patch.object(feed, "sink", self.view),
                    patch("publisher.private_literals", return_value=["hidden-owner"])):
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_live(self):
        seen = threading.Event()
        original = self.view.event

        def handle(mode, row):
            original(mode, row)
            seen.set()

        self.view.event = handle
        # The child must see the projection before it can finish.
        child = """import json,sys,time,pathlib
print(json.dumps({"type":"turn.started"}),flush=True)
for _ in range(100):
    if pathlib.Path(sys.argv[1]).exists():break
    time.sleep(.01)
else:sys.exit(2)
print(sys.stdin.read())
"""
        result = feed.capture([sys.executable, "-c", child, str(self.path)], "maintenance",
                              text=True, input="secret-stdin", timeout=4)
        self.assertTrue(seen.is_set())
        self.assertEqual(result.returncode, 0)
        self.assertIn("secret-stdin", result.stdout)
        self.assertNotIn("secret-stdin", self.path.read_text())
        self.assertIn("codex exec", self.path.read_text())
        with self.assertRaises(subprocess.TimeoutExpired):
            feed.capture([sys.executable, "-c", "import time;time.sleep(1)"], "maintenance",
                         text=True, timeout=.1)

    def test_renew_live_stdin(self):
        # The first wait expires. The same invocation then gets the new allowance.
        allowance=iter([.1,.1,4])
        program = ("import sys,time; data=sys.stdin.read(); print('first',flush=True); "
                   "time.sleep(.25); print('second',len(data))")
        result=feed.capture([sys.executable,"-c",program],"maintenance",
                            input="hello",text=True,timeout=None,budget=lambda:next(allowance))
        self.assertEqual(result.stdout,"first\nsecond 5\n")
        with self.assertRaises(subprocess.TimeoutExpired):
            feed.execute([sys.executable,"-c","import time;time.sleep(4)"],
                         text=True,capture_output=True,timeout=.1,budget=lambda:5)
        with self.assertRaises(subprocess.TimeoutExpired),patch("subprocess.Popen") as spawn:
            feed.execute(["unused"],timeout=None,budget=lambda:0)
        spawn.assert_not_called()

    def test_filter(self):
        def event(kind, value, mode="maintenance"):
            item = dict(type=kind, text=json.dumps(dict(summary=value, reads=["drop"], edits=[])))
            feed.emit("event", mode, json.dumps(dict(type="item.completed", item=item)))
        for kind in ("reasoning", "command_execution", "file_change"):
            event(kind, "drop")
        for value in ("hidden-owner", "确认部署 abcd", "不要显示密码", "<script>drop"):
            event("agent_message", value)
        for mode in ("privacy", "research", "intent"):
            event("agent_message", "drop", mode)
        event("agent_message", "已修复重复显示")
        self.assertEqual([e["text"] for e in c.read(self.path)["events"]],
                         ["这段输出已由隐私检查隐藏", "已修复重复显示"])

    def test_checked_summary_only(self):
        case=test_progress.Progress()
        case.setUp()
        self.addCleanup(case.doCleanups)
        refused=dict(change("original"),summary="候选草稿")
        huge=dict(change("。"*c.MAX_DIFF),summary="未完成的大改动")
        accepted=dict(change(),summary="检查后的新版本")
        for answer in (refused,huge,accepted):
            data=dict(type="agent_message",text=json.dumps(answer))
            self.view.event("maintenance",json.dumps(dict(type="item.completed",item=data)))
        self.assertFalse(self.view.data["events"])
        with patch.object(c,"ask",side_effect=[read_line(1),refused,huge,accepted]):
            case.start()
        view=c.read(self.path)
        text=str(view["events"])
        self.assertNotIn("候选草稿",text)
        self.assertNotIn("未完成的大改动",text)
        self.assertIn("差异为空",text)
        self.assertIn("完整差异超过",text)
        self.assertEqual(text.count("检查后的新版本"),1)
        self.assertEqual(view["phase"],"ready")
        c.verify.assert_called_once()
        c.deploy.assert_not_called()

    def test_sequence(self):
        case = test_progress.Progress()
        case.setUp()
        self.addCleanup(case.doCleanups)
        with patch.object(c, "ask", side_effect=[read_line(1), change()]):
            case.start()
        data = c.read(self.path)
        self.assertEqual(data["phase"], "ready")
        self.assertEqual(data["rounds"], 2)
        self.assertEqual(data["lines"], 1)
        self.assertIn("src/main.rs  L1–1", str(data))
        self.assertIn("edit", str(data))
        self.assertNotIn(c.read(c.STATE)["pending"]["code"], str(data))
        case.send("/维护 取消")
        self.assertEqual(c.read(self.path)["phase"], "cancel")

    def test_recovery(self):
        self.view.stage("start", 0, 0, 0)
        self.view.state(dict(status="确认已消费，等待部署结果"))
        self.assertEqual(c.read(self.path)["phase"], "deploy")
        self.view.state(dict(status="drop。已自动回滚至 secret"))
        self.assertNotIn("secret", self.path.read_text())
        self.view.state(dict(status="部署成功", publication=dict(done=True)))
        self.view.state(dict(status="部署成功", publication=dict(done=True)))
        self.assertEqual(len(c.read(self.path)["events"]), 4)
        other = feed.Feed(self.path)
        other.restore(dict(status="部署成功", publication=dict(done=True)))
        self.assertEqual(other.data, self.view.data)
        other.stage("start", 0, 0, 0)
        self.assertEqual(len(other.data["events"]), 1)

    def test_limit(self):
        with patch.object(feed, "LIMIT", 2):
            for i in range(4):
                self.view.stage("model", i, 0, 0)
        self.assertEqual(len(c.read(self.path)["events"]), 2)
        self.view.state(dict(pending=dict(expires=1)))
        self.view.tick()
        self.assertEqual(c.read(self.path)["phase"], "idle")
        self.view.path = self.path / "unwritable"
        feed.emit("stage", "ready", 1, 1, 1)
