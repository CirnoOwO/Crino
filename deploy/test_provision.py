"""Run the installer against temporary templates, with no Docker or real credentials."""
import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import tempfile
import tomllib
import unittest
from unittest.mock import patch

SRC = Path(__file__).resolve().parent


class ProvisionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.home = self.base / "home"
        self.private = self.home / "cirno/private"
        self.deploy = self.base / "deploy"
        self.deploy.mkdir()
        self.bot = self.deploy / "cirno.template.toml"
        self.kovi = self.base / "kovi.conf.example.toml"
        shutil.copyfile(SRC.parent / self.kovi.name, self.kovi)
        for name in ("provision.py", self.bot.name, "compose.yaml", "health.py", "probe.py", "switch.sh"):
            shutil.copyfile(SRC / name, self.deploy / name)
        (self.base / "examples").mkdir()
        for name in ("SOUL", "SOUL_LIGHT"):
            (self.base / "examples" / (name + ".example.md")).write_text("fixture")

    def install(self, admins, value="fixture"):
        ws = dict(host="127.0.0.1", port=3001, role="Universal", path="/",
                  messageFormat="array", accessToken=value)
        (self.base / "onebot_fixture.json").write_text(json.dumps({"networks": {"wsServers": [ws]}}))
        output = io.StringIO()
        mask = os.umask(0o077)
        try:
            with patch.object(Path, "home", return_value=self.home), \
                    patch("subprocess.check_output", return_value=json.dumps(admins).encode()), \
                    patch("sys.argv", ["provision.py", str(self.base)]), \
                    contextlib.redirect_stdout(output):
                runpy.run_path(str(self.deploy / "provision.py"), run_name="__main__")
        finally:
            os.umask(mask)
        self.assertEqual(output.getvalue().strip(), "Created independent owner-only configuration")

    def test_public_templates_have_no_recipients(self):
        config = tomllib.loads((SRC.parent / "cirno.example.toml").read_text(encoding="utf8"))
        self.assertEqual(config["owner_qq"], [])
        self.assertEqual(config["group_context_groups"], [])
        self.assertTrue(config["owner_private_only"])
        self.assertEqual(config["telegram"]["owner_ids"], [])
        self.assertFalse(config["telegram"]["bot_token"])
        self.assertEqual(tomllib.loads(self.bot.read_text(encoding="utf8"))["owner_qq"], [])
        self.assertEqual(tomllib.loads(self.kovi.read_text(encoding="utf8"))["config"]["main_admin"], 0)

    def test_only_expected_fields_change(self):
        # Both the timeout and persona settings contain these digits.
        owner = 15
        fixture = 'fixture "quoted" \\path # 雪\nnext'
        self.install([str(owner)], fixture)
        bot = tomllib.loads(self.bot.read_text(encoding="utf8"))
        bot["owner_qq"] = [owner]
        kovi = tomllib.loads(self.kovi.read_text(encoding="utf8"))
        kovi["config"]["main_admin"] = owner
        kovi["server"]["access_token"] = fixture
        for name, expected in (("cirno.toml", bot), ("kovi.conf.toml", kovi)):
            path = self.private / name
            self.assertEqual(tomllib.loads(path.read_text(encoding="utf8")), expected)
            if os.name == "posix":
                self.assertEqual(path.stat().st_mode & 0o077, 0)
        with self.assertRaisesRegex(SystemExit, "Existing install"):
            self.install([16])
        self.assertEqual(tomllib.loads((self.private / "cirno.toml").read_text(encoding="utf8")), bot)

    def test_ambiguous_or_missing_inputs_stop_before_writes(self):
        for admins in ([], [1, 2], [0], [-1], [True], ["bad"], "7"):
            with self.subTest(admins=admins), self.assertRaises(SystemExit):
                self.install(admins)
        placeholder = tomllib.loads(self.kovi.read_text(encoding="utf8"))["server"]["access_token"]
        for value in (None, "", "  ", 42, placeholder):
            with self.subTest(kind=type(value).__name__), self.assertRaises(SystemExit):
                self.install([11], value)
        self.assertFalse((self.private / "cirno.toml").exists())
        self.assertFalse((self.private / "kovi.conf.toml").exists())

    @unittest.skipUnless(os.name == "posix", "Linux deployment test")
    def test_dangling_private_link_is_never_followed(self):
        self.private.mkdir(parents=True)
        missing = self.base / "missing"
        (self.private / "cirno.toml").symlink_to(missing)
        with self.assertRaisesRegex(SystemExit, "Existing install"):
            self.install([11])
        self.assertFalse(missing.exists())
        self.assertFalse((self.private / "kovi.conf.toml").exists())

    def test_rejects_changed_or_ambiguous_templates(self):
        for path, key, bad in (
            (self.bot, "owner_qq", "someone_else"),
            (self.bot, "owner_qq = []", "owner_qq = [12]"),
            (self.kovi, "main_admin = 0", "main_admin = 12"),
            (self.kovi, "[server]", "[server]\nmain_admin = 0"),
            (self.kovi, "access_token", "missing"),
        ):
            original = path.read_text(encoding="utf8")
            self.assertIn(key, original)
            path.write_text(original.replace(key, bad), encoding="utf8")
            with self.subTest(key=key), self.assertRaisesRegex(SystemExit, "Unexpected template"):
                self.install([11])
            self.assertFalse((self.private / "cirno.toml").exists())
            self.assertFalse((self.private / "kovi.conf.toml").exists())
            path.write_text(original, encoding="utf8")


if __name__ == "__main__":
    unittest.main()
