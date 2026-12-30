"""No external services. Exercise the real renderer and the runtime handoff."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

if __package__:
    from . import config_reload as live, live_settings as fs
    from .test_configure import stack, options
else:
    import config_reload as live
    import live_settings as fs
    from test_configure import stack, options


class Reload(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.app = Path(work.name).resolve()
        self.source = self.app / "private/.env"
        self.folder = self.app / "maintenance/reload"
        self.folder.mkdir(mode=0o700, parents=True)
        self.host = SimpleNamespace(APP=self.app, ROOT=self.folder.parent,
                                    compose_env=lambda: self.app / live.PANEL, run=Mock())
        self.site = live.Installation(self.host, lambda doc: sorted(doc["text_aliases"]))
        self.site.probe = Mock()
        self.values = dict(stack(), **options(), CIRNO_TIMEOUT_SECS="150", CODEX_MODEL="fixture",
                           CIRNO_MAINT_ALIASES='["Mock"]', CIRNO_MAINT_GROUP_ID="3",
                           CIRNO_MAINT_NATURAL="true", CIRNO_BLOG_HOST="read.example",
                           CIRNO_WEB_PORT="8021", CIRNO_WEB_LOGIN_FILE="login-source")
        self.write(self.source.parent/"one", "local fixture value")
        self.write(self.source.parent/"login-source", fs.encode(dict(
            user="fixture", salt="a"*32, hash="b"*128, host="10.2.3.4", port=8021, network="10.2.3.0/24")))
        self.edit()
        for name, text in live.cfg.Settings(self.source).build().items():
            self.write(self.app/name, text)
        self.write(self.app/live.NAMES, fs.encode(dict(group=3, aliases=["Mock"], extra=True)))
        self.tx = fs.Transaction(self.site, self.folder)
        self.assertEqual(self.tx.enroll(), "ready")

    def write(self, path, value):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fs.replace(path, value)

    def edit(self, **opts):
        self.write(self.source, "".join(k+"="+json.dumps(v)+"\n" for k, v in dict(self.values, **opts).items()))
        return fs.stamp(self.source)

    def services(self):
        return [c.args[-1] for c in self.host.run.call_args_list if c.args[:2] in
                (("compose", "restart"), ("compose", "up"))]

    def test_scope_and_bind_refresh(self):
        token = self.edit(CIRNO_TIMEOUT_SECS="151", CODEX_MODEL="next", CIRNO_DEBOUNCE_MAX_MS="0")
        self.assertEqual(self.tx.update(token), "applied")
        self.assertEqual(self.services(), ["cirno"])
        self.assertIn("--no-deps", self.host.run.call_args.args)
        self.assertIn("--force-recreate", self.host.run.call_args.args)
        bot = live.decode(live.BOT, (self.app/live.BOT).read_text("utf8"))
        self.assertEqual((bot["timeout_secs"], bot["codex"]["model"]), (151, "next"))
        self.assertEqual(self.tx.update(token), "unchanged")
        self.assertEqual(self.services(), ["cirno"])

    def test_lazy_reader_no_restart(self):
        self.assertEqual(self.tx.update(self.edit(CIRNO_BLOG_HOST="other.example")), "applied")
        self.host.run.assert_not_called()
        self.assertEqual(json.loads((self.app/live.BLOG).read_bytes())["host"], "other.example")

    def test_combined_port_and_listener(self):
        token = self.edit(CIRNO_WEB_PORT="8022", CIRNO_QQ_WEB_PORT="8023", CIRNO_MAINT_ALIASES='["New"]')
        self.assertEqual(self.tx.update(token), "applied")
        self.assertEqual(self.services(), ["maint-listener", "qq-web", "web"])
        self.assertEqual(self.host.run.call_args.args, ("compose", "restart", "--no-deps", "web"))
        route = json.loads((self.app/live.NAMES).read_bytes())
        self.assertEqual(route, dict(aliases=["New"], group=3, extra=True))
        self.assertNotIn("login-source", (self.app/live.PANEL).read_text("utf8"))
        self.assertEqual(json.loads((self.app/live.WEB).read_bytes())["port"], 8022)

    def test_unfinished_and_unknown_or_duplicate(self):
        for suffix in ("", "NEW_VAR=one\n", "CIRNO_TIMEOUT_SECS=21\n"):
            self.edit()
            self.write(self.source, self.source.read_text("utf8")+suffix if suffix else "")
            self.assertIn(self.tx.update(fs.stamp(self.source)), ("invalid", "migration_required"))
        self.assertEqual(self.tx.update(self.edit(CIRNO_TIMEOUT_SECS="nope")), "invalid")
        self.assertEqual(self.tx.update(self.edit(CIRNO_WEB_PORT="0")), "invalid")
        self.host.run.assert_not_called()

    def test_policy_blocks_before_following_a_new_path(self):
        for opts in (dict(CIRNO_QQ_IMAGE="other:tag"), dict(CIRNO_BOT_FILE="absent"),
                     dict(CIRNO_OWNER_QQ="6"), dict(CIRNO_MAINT_NATURAL="false"),
                     dict(CIRNO_LOGIN_VOLUME="another"), dict(CIRNO_WEB_PORT="")):
            with patch.object(live.cfg.Settings, "build", side_effect=AssertionError) as build:
                self.assertEqual(self.tx.update(self.edit(**opts, CIRNO_TIMEOUT_SECS="211")), "migration_required")
                build.assert_not_called()
        self.host.run.assert_not_called()
        self.assertFalse(any("absent" in f.read_text("utf8") for f in self.folder.iterdir()))

    def test_queue_and_noop(self):
        queue = self.app/"data/state/qq-art-queue.json"
        self.write(queue, "[{}]")
        token = self.edit(CIRNO_TIMEOUT_SECS="168")
        self.assertEqual(self.tx.update(token), "busy")
        self.host.run.assert_not_called()
        self.write(queue, "[]")
        self.assertEqual(self.tx.update(token), "applied")
        self.assertEqual(self.services(), ["cirno"])

    def test_debounce_rename_and_old_token(self):
        quiet = fs.Quiet()
        first = self.edit(CIRNO_TIMEOUT_SECS="211")
        self.assertFalse(quiet.ready(first, 2))
        last = self.edit(CIRNO_TIMEOUT_SECS="212")
        self.assertFalse(quiet.ready(last, 3))
        self.assertFalse(quiet.ready(last, 4))
        self.assertTrue(quiet.ready(last, 5))
        self.assertEqual(self.tx.update(first), "retry")
        self.assertEqual(self.tx.update(last), "applied")
        quiet.done = last
        self.assertFalse(quiet.ready(last, 10))
        self.assertEqual(self.services(), ["cirno"])

    def test_health_failure_restores_both_and_hides_diagnostics(self):
        before = {x: (self.app/x).read_bytes() for x in (live.BOT, live.BLOG)}
        self.site.probe.side_effect = [ValueError("sensitive fixture")]*10+[None]
        with patch.object(live.time, "sleep"):
            result = self.tx.update(self.edit(CIRNO_TIMEOUT_SECS="221", CIRNO_BLOG_HOST="trial.example"))
        self.assertEqual(result, "rolled_back")
        self.assertEqual(self.services(), ["cirno", "cirno"])
        self.assertFalse(self.tx.journal.exists())
        for name, raw in before.items():
            self.assertEqual((self.app/name).read_bytes(), raw)
        for f in self.folder.iterdir():
            for marker in ("sensitive fixture", "trial.example", "local fixture value"):
                self.assertNotIn(marker, f.read_text("utf8"))

    def test_crash_before_commit_recovers(self):
        path = self.app/live.WEB
        old = path.read_bytes()
        token = self.edit(CIRNO_WEB_PORT="8050")
        self.site.probe.side_effect = SystemExit
        with self.assertRaises(SystemExit):
            self.tx.update(token)
        self.assertTrue(self.tx.journal.exists())
        self.site.probe.side_effect = None
        self.assertEqual(self.tx.update(token), "retry")
        self.assertEqual(path.read_bytes(), old)
        self.assertFalse(self.tx.journal.exists())

    def test_interrupted_commit_is_not_applied_twice(self):
        original = Path.unlink
        def stop(path, **opts):
            if path == self.tx.journal:
                raise SystemExit
            return original(path, **opts)
        token = self.edit(CIRNO_WEB_PORT="8010")
        with patch.object(Path, "unlink", stop), self.assertRaises(SystemExit):
            self.tx.update(token)
        self.assertEqual(self.tx.update(token), "retry")
        self.assertEqual(self.tx.update(token), "unchanged")
        self.assertEqual(self.services(), ["web"])

    def test_server_edited_data_not_clobbered(self):
        path = self.app/live.WEB
        value = json.loads(path.read_bytes())
        value["user"] = "new-login"
        self.write(path, fs.encode(value))
        self.assertEqual(self.tx.update(self.edit(CIRNO_WEB_PORT="8111")), "invalid")
        self.assertEqual(json.loads(path.read_bytes()), value)
        self.host.run.assert_not_called()

    @unittest.skipUnless(os.name == "posix", "host permissions and locks")
    def test_unsafe_source_and_pending_maintenance(self):
        import fcntl
        lock = self.folder.parent/"publish/lock"
        self.write(lock, "")
        self.host.JOURNAL, self.host.STATE = self.app/"journal", self.app/"state"
        self.host.ACTIVE_JOB = None
        self.host.read = Mock(return_value={"paused": {"fixture": True}})
        token = self.edit(CIRNO_WEB_PORT="8050")
        self.assertEqual(live.locked_apply(self.tx, token), "busy")
        self.host.read.return_value = {}
        with lock.open() as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            self.assertEqual(live.locked_apply(self.tx, token), "busy")
        self.source.chmod(0o644)
        self.assertEqual(live.locked_apply(self.tx, fs.stamp(self.source)), "invalid")
        self.source.chmod(0o600)
        alias = self.app/"alias"
        self.source.rename(alias)
        self.source.symlink_to(alias)
        self.assertEqual(self.tx.update(fs.stamp(self.source)), "invalid")
        self.host.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
