import concurrent.futures
import json
import socket
import threading
import unittest
from unittest.mock import patch

import controller as c
import daemon


class Stack(unittest.TestCase):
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
                patch.object(daemon, "execute", handle), patch.object(daemon, "JOURNAL") as journal:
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
                        expected = {"group_id": group, "text": "ok"} if group else "ok"
                        self.assertEqual(json.loads(client.recv(1024)), expected)
                        running[0].result(timeout=2)
                    finally:
                        client.shutdown(socket.SHUT_WR)
                        thread.join(3)
                    self.assertFalse(thread.is_alive())
