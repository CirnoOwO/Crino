import concurrent.futures
import json
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import daemon


class Stack(unittest.TestCase):
    def test_linked_manifest_uses_panel_directory_and_environment(self):
        with tempfile.TemporaryDirectory() as td:
            app, panel = Path(td)/"runtime", Path(td)/"panel"
            app.mkdir()
            panel.mkdir()
            link = app/"compose.yaml"
            manifest = panel/"compose.yaml"
            manifest.write_text("before")
            link.symlink_to(manifest)
            (app/".env").write_text("SAMPLE=stale")
            with patch.multiple(c, APP=app, COMPOSE=link.resolve()), \
                    patch.object(c.subprocess, "run") as call:
                with self.assertRaises(c.Failure):
                    c.run("compose", "config", "-q")
                call.assert_not_called()
                (panel/".env").write_text("SAMPLE=current")
                call.return_value.returncode = 0
                c.run("compose", "config", "-q")
                self.assertEqual(call.call_args.kwargs["cwd"], panel)
                self.assertEqual(call.call_args.args[0], c.DOCKER + [
                    "compose", "--project-directory", str(panel), "--env-file",
                    str(panel/".env"), "-f", str(manifest), "config", "-q"])
                c.atomic(c.COMPOSE, "after")
                self.assertTrue(link.is_symlink())
                self.assertEqual(manifest.read_text(), "after")

    def test_absolute_plugin_paths_remain_under_app(self):
        app = Path("/fixture/cirno.test")
        doc = ("  plugins:\n    volumes:\n"
               f"      - {app}/addons/runtime:/runtime:ro\n"
               f"      - {app}/addons/code:/plugins:ro\n")
        with patch.object(c, "APP", app):
            result = c.render(doc, dict(rust=False, plugin=True, id="abc"))
            result = c.render(result, dict(rust=False, plugin=True, id="def"))
            self.assertIn(f"{app}/maintenance/releases/def/extensions:/runtime:ro", result)
            self.assertIn(f"{app}/maintenance/releases/def/plugins:/plugins:ro", result)
            for invalid in [doc.replace("cirno.test", "cirnoXtest"),
                            doc.replace("/runtime:ro", "/runtime:rw")]:
                with self.assertRaises(c.Failure):
                    c.render(invalid, dict(rust=False, plugin=True, id="abc"))

    def test_only_managed_fields_change(self):
        extra = "  extra:\n    image: local/cirno:sidecar\n    volumes:\n      - ./addons/code:/plugins:ro\n"
        doc = ("services:\n" + extra + "  cirno:\n    image: local/cirno:old\n"
               "  plugins:\n    volumes:\n      - ./addons/code:/plugins:ro\n"
               "      - ./addons/runtime:/runtime:ro\nnetworks:\n  private: {}\n")
        candidate = dict(rust=True, image="local/cirno:next", plugin=True, id="abc")
        new = c.render(doc, candidate)
        self.assertIn(extra, new)
        self.assertIn("  cirno:\n    image: local/cirno:next", new)
        self.assertEqual(new.count("./maintenance/releases/abc/"), 2)
        self.assertTrue(new.endswith("networks:\n  private: {}\n"))
        self.assertEqual(c.render(new, candidate), new)
        self.assertFalse(c.EDITABLE.fullmatch("deploy/compose.yaml"))
        for invalid in (doc + "  plugins:\n", doc.replace("  cirno:", "  another:")):
            with self.assertRaises(c.Failure):
                c.render(invalid, candidate)

    def test_listener_reconnect_and_destination(self):
        def handle(event, reply, decide):
            reply("ok")
        with concurrent.futures.ThreadPoolExecutor(1) as pool, \
                patch.object(daemon, "execute", handle), patch.object(daemon, "teacher_for", return_value=False), \
                patch.object(daemon, "JOURNAL") as journal:
            journal.exists.return_value = False
            running = [pool.submit(lambda: None)]
            running[0].result()
            for group in (12, None):
                client, host = socket.socketpair()
                with client, host:
                    client.settimeout(3)
                    thread = threading.Thread(target=daemon.dispatch, args=(host, pool, running, None))
                    thread.start()
                    try:
                        client.sendall((json.dumps({"group_id": group, "text": "test"}) + "\n").encode())
                        answer = daemon.maintenance_notice("ok", False)
                        self.assertTrue(answer.startswith("⚙ "))
                        received = json.loads(client.recv(1024))
                        if group:
                            self.assertEqual(received.pop("group_id"), group)
                            self.assertEqual(received, {"text": answer})
                        else:
                            self.assertEqual(received, answer)
                        running[0].result(timeout=2)
                    finally:
                        client.shutdown(socket.SHUT_WR)
                        thread.join(3)
                    self.assertFalse(thread.is_alive())
