import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c


class Diagnostics(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        paths = patch.multiple(c, STATE=root/"state", JOURNAL=root/"journal",
                               COMPOSE=root/"compose")
        paths.start()
        self.addCleanup(paths.stop)

    def test_preflight_keeps_live_version_and_consumes_confirmation(self):
        for i, label in enumerate(("双连接", "网关", "Codex", "插件")):
            with self.subTest(label=label):
                pending = dict(id="new", code="sample", expires=time.time()+60)
                state = dict(active="old", seen=[], pending=pending)
                def preflight(_):
                    c.health()
                with patch.object(c, "deploy", side_effect=preflight), \
                     patch.object(c, "run", side_effect=[None]*i+[c.Failure("private detail")]):
                    reply = c.command(state, "/维护 确认 sample", lambda _: None)
                self.assertIn(label, reply)
                self.assertIn("未切换版本，仍运行 old", reply)
                self.assertNotIn("private detail", reply)
                self.assertNotIn("pending", c.read(c.STATE))
                self.assertFalse(c.JOURNAL.exists())
                self.assertEqual(c.read(c.STATE)["status"], reply)

    def test_timeout_is_distinct(self):
        with patch.object(c, "run", side_effect=subprocess.TimeoutExpired("private", 1)):
            with self.assertRaisesRegex(c.DeployStep, "双连接检查超时"):
                c.health()

    def test_panel_edit_during_health_check_aborts_without_rollback(self):
        c.COMPOSE.write_text("before")
        pending = dict(id="abc", expires=time.time()+60, production="before",
                       hash=c.digest({}), image="test", image_id="id", rust=True, plugin=False)
        with patch.object(c, "production", side_effect=c.COMPOSE.read_text), \
                patch.object(c, "snapshot", return_value={}), patch.object(c, "run", return_value="id"), \
                patch.object(c, "health", side_effect=lambda: c.COMPOSE.write_text("panel edit")), \
                patch.object(c, "switch") as switch:
            with self.assertRaisesRegex(c.Failure, "需重测"):
                c.deploy(dict(pending=pending))
            switch.assert_not_called()
            self.assertFalse(c.JOURNAL.exists())
            self.assertEqual(c.COMPOSE.read_text(), "panel edit")

    def test_retry_preserves_final_diagnostic(self):
        with patch.object(c, "run"), patch.object(c.time, "sleep"), \
             patch.object(c, "health", side_effect=[c.DeployStep("first")]*7+[c.DeployStep("last")]):
            with self.assertRaisesRegex(c.DeployStep, "last"):
                c.switch("test", ["cirno"])

    def test_failed_switch_and_recovery(self):
        c.COMPOSE.write_text("previous")
        pending = dict(id="new", expires=time.time()+60, production="current", hash=c.digest({}),
                       image="test", image_id="id", rust=True, plugin=False)
        state = dict(active="old", seen=[], pending=pending)
        with patch.object(c, "production", return_value="current"), patch.object(c, "snapshot", return_value={}), \
             patch.object(c, "run", return_value="id"), patch.object(c, "render", return_value="new"), \
             patch.object(c, "health"), patch.object(c, "publish_active") as publish, \
             patch.object(c, "switch", side_effect=[c.DeployStep("插件检查未通过"), c.Failure("retry"), None]):
            with self.assertRaises(c.Failure):
                c.deploy(state)
            self.assertTrue(c.JOURNAL.exists())
            c.recover()
            self.assertFalse(c.JOURNAL.exists())
            self.assertIn("插件检查未通过。已自动回滚至 old", c.read(c.STATE)["status"])
            publish.assert_not_called()
