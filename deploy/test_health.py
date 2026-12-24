"""Use synthetic proc entries to prove that only Cirno's own sockets count."""
import tempfile
import unittest
from pathlib import Path

from unittest.mock import patch
from health import connection_count, gateway_ready, start


class Connections(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.binary = self.root / "cirno"
        self.binary.touch()
        (self.root / "net").mkdir()
        self.tcp = self.root / "net/tcp"
        self.rows = ["header", "0: local 0100007F:0BB9 01 x x x x x 1",
                     "1: local 0100007F:0BB9 01 x x x x x 2"]
        self.tcp.write_text("\n".join(self.rows))

    def test_gateway_must_listen_on_expected_loopback(self):
        self.assertFalse(gateway_ready(self.root))
        for address in ("0100007F:0BBB", "00000000:0BB9", "0100007F:0BB9"):
            self.tcp.write_text("header\n1: " + address + " remote 0A\n")
            self.assertEqual(gateway_ready(self.root), address == "0100007F:0BB9")

    def test_wait_for_gateway_only_when_starting(self):
        with patch("health.gateway_ready", side_effect=[False, True]) as ready, \
                patch("health.time.sleep") as sleep, patch("health.os.execvp") as execute:
            start([])
            execute.assert_called_once_with("cirno", ["cirno"])
            sleep.assert_called_once_with(1)
            start(["--check"])
            self.assertEqual(ready.call_count, 2)
            execute.assert_called_with("cirno", ["cirno", "--check"])

    def process(self, pid, comm, binary):
        proc = self.root / str(pid)
        (proc / "fd").mkdir(parents=True)
        (proc / "comm").write_text(comm)
        (proc / "exe").symlink_to(binary)
        for n in (1, 2):
            (proc / "fd" / str(n)).symlink_to(f"socket:[{n}]")

    def test_before_and_after_restart(self):
        self.process(7, "cirno", self.binary)
        self.assertEqual(connection_count(self.root, self.binary), 2)
        (self.root / "7/comm").write_text("exe")
        self.assertEqual(connection_count(self.root, self.binary), 2)

    def test_foreign_and_missing_processes(self):
        other = self.root / "other"
        other.touch()
        self.process(8, "exe", other)
        self.process(9, "cirno", other)
        self.process(7, "exe", self.root / "gone")
        self.assertEqual(connection_count(self.root, self.binary), 0)

    def test_distinct_established_connections_only(self):
        self.process(7, "exe", self.binary)
        for bad in (self.rows[1], self.rows[2].replace(" 01 ", " 08 "),
                    self.rows[2].replace("0BB9", "0BBB"), "bad"):
            self.tcp.write_text("\n".join(self.rows[:2]+[bad]))
            self.assertEqual(connection_count(self.root, self.binary), 1)
