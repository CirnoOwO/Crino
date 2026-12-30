"""Run with unittest. Fixtures are local, synthetic and never contact OneBot."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

if __package__:
    from . import configure as c
else:
    import configure as c


def stack():
    return dict(CIRNO_OWNER_QQ="7", CIRNO_ONEBOT_TOKEN_FILE="one",
                CIRNO_QQ_IMAGE="example/qq:local", CIRNO_QQ_STATE="/fixture/qq",
                CIRNO_UI_ADDRESS="10.2.3.4", CIRNO_EMOJI_NETWORK="catalog",
                CIRNO_QQ_NETWORK="qq", CIRNO_EGRESS_NETWORK="egress", CIRNO_UI_NETWORK="ui",
                CIRNO_LOGIN_VOLUME="session", CIRNO_CONFIG_VOLUME="settings")


def options():
    return dict(COMPOSE_PROFILES="qq-web", CIRNO_QQ_WEB_LISTEN="127.0.0.1",
                CIRNO_QQ_WEB_PORT="8123", CIRNO_QQ_WEB_TARGET_PORT="8124",
                CIRNO_QQ_WEB_ALLOWED="127.0.0.1", CIRNO_PORTAL_UID="1000",
                CIRNO_PORTAL_DIR="/fixture/.cirno-console/ipc",
                CIRNO_JOURNAL_DIR="/fixture/.cirno-journal/ipc")


class Configuration(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.env = self.root/".env"
        self.out = self.root/"new"
        self.word = 'fixture#part "\\suffix'
        self.make("one", self.word + "\n")

    def make(self, name, body):
        path = self.root/name
        path.write_text(body if isinstance(body, str) else json.dumps(body), encoding="utf8")
        path.chmod(0o600)
        return path

    def write(self, **values):
        self.make(".env", "".join(f"{key}={json.dumps(v)}\n" for key, v in values.items()))

    def cli(self, action="render", *more):
        output = io.StringIO()
        args = [action, "--env-file", str(self.env), *more]
        if action == "render":
            args.extend(["--out", str(self.out)])
        with contextlib.redirect_stderr(output), contextlib.redirect_stdout(output):
            rc = c.main(args)
        self.assertNotIn(self.word, output.getvalue())
        return rc, output.getvalue()

    def test_example_is_complete_and_inert(self):
        self.assertEqual(self.cli("init")[0], 0)
        expected = set(c.COMPOSE) | c.BASE | c.COMPONENTS | c.NATIVE
        self.assertEqual(c.dotfile.read(self.env, expected), {})
        self.assertEqual(set(re.findall(r"^(\w+)=$", self.env.read_text("utf8"), re.M)), expected)
        compose = (c.DEPLOY/"compose.yaml").read_text("utf8")
        self.assertEqual(set(re.findall(r"\$\{(\w+)", compose)), set(c.COMPOSE)-{"COMPOSE_PROFILES"})
        self.assertEqual(self.cli("check")[0], 2)
        self.write(**stack())
        saved = self.env.read_bytes()
        self.assertEqual(self.cli("init")[0], 2)
        self.assertEqual(saved, self.env.read_bytes())

    def test_no_execution_leaks_or_process_override(self):
        self.write(**stack(), CIRNO_OWNER_NAME="风 # $HOME $(exit) 雪", CODEX_MODEL="mock-model")
        with patch.dict(os.environ, CIRNO_OWNER_QQ="6", CODEX_MODEL="other"):
            self.assertEqual(self.cli("check")[0], 0)
            self.assertFalse(self.out.exists())
            self.assertEqual(self.cli()[0], 0)
        bot = tomllib.loads((self.out/"private/cirno.toml").read_text("utf8"))
        self.assertEqual(bot["owner_name"], "风 # $HOME $(exit) 雪")
        self.assertEqual(bot["owner_qq"], [7])
        self.assertEqual(bot["codex"]["model"], "mock-model")
        conf = tomllib.loads((self.out/"private/kovi.conf.toml").read_text("utf8"))
        self.assertEqual(conf["server"]["access_token"], self.word)
        self.assertEqual(conf["config"]["main_admin"], 7)
        self.assertEqual(c.dotfile.read(self.out/".env", set(c.COMPOSE)), {k:stack()[k] for k in c.STACK})
        self.assertEqual((self.out/"compose.yaml").read_text("utf8"), (c.DEPLOY/"compose.yaml").read_text("utf8"))
        self.assertEqual(self.cli()[0], 2)
        for f in self.out.rglob("*"):
            if os.name == "posix":
                self.assertEqual(f.stat().st_mode & 0o777, 0o700 if f.is_dir() else 0o600)
            if f.is_file() and f.name != "kovi.conf.toml":
                self.assertNotIn(self.word, f.read_text("utf8"))

    def test_malformed_entry_never_echoed(self):
        for bad in ("ACFUN_SITE=not-visible", "UNKNOWN_FIELD=not-visible", "CIRNO_OWNER_QQ=7\nCIRNO_OWNER_QQ=not-visible",
                    "CIRNO_OWNER_NAME='not-visible", "CIRNO_OWNER_NAME=$(not-visible)",
                    'CIRNO_OWNER_NAME="not-visible\\n"', 'CIRNO_OWNER_NAME="not-visible" # tail'):
            self.make(".env", bad)
            rc, log = self.cli()
            self.assertEqual(rc, 2)
            self.assertNotIn("not-visible", log)
            self.assertFalse(self.out.exists())

    def test_network_and_device_paths_rejected_before_io(self):
        bad = (r"\\host.invalid\share\test", "//host.invalid/share/test",
               r"\\?\UNC\host.invalid\share", r"\\.\pipe\fixture")
        with patch.object(c.dotfile.os, "lstat", side_effect=AssertionError), \
                patch.object(Path, "resolve", side_effect=AssertionError):
            for name in bad:
                with self.subTest(name=name), self.assertRaises(c.Invalid):
                    c.dotfile.private_text(name)
                with self.assertRaises(c.Invalid):
                    c.dotfile.save(Path(name), {"sample": ""}, self.root)
            with patch.object(c.dotfile, "_drive_type", return_value=4):
                for name in (r"Z:\fixture", r"Z:relative", r"Z:\a:stream", r"Z:\nul", *bad):
                    with self.assertRaises(c.Invalid):
                        c.dotfile._local_windows(name)

    def test_directory_redirect_rejected_before_descending(self):
        from types import SimpleNamespace
        meta = SimpleNamespace(st_file_attributes=c.dotfile.stat.FILE_ATTRIBUTE_REPARSE_POINT)
        with patch.object(c.dotfile, "_drive_type", return_value=3), \
                patch.object(c.dotfile.os, "lstat", return_value=meta) as probe:
            with self.assertRaises(c.Invalid):
                c.dotfile._local_windows(r"Z:\junction\secret-file")
            probe.assert_called_once_with(r"Z:\junction")

    def test_private_template_and_rollback(self):
        template = self.make(".env.example", "CIRNO_OWNER_QQ=\n")
        with self.assertRaises(c.Invalid):
            c.dotfile.init(self.root/"tracked.txt", template)
        self.make(".env.example", "CIRNO_OWNER_QQ=7\n")
        with self.assertRaises(c.Invalid):
            c.dotfile.init(self.env, template)
        self.assertFalse(self.env.exists())
        with self.assertRaises(c.Invalid):
            c.dotfile.save(self.out, {"file": self.word}, self.root)
        preview = self.root/".local"/"case"
        with self.assertRaises(c.Invalid):
            c.dotfile.save(preview, {"private/file": self.word, "../x": ""}, self.root)
        self.assertFalse(preview.exists())
        self.assertFalse((preview.parent/"x").exists())

    def test_linked_inputs_inside_source_tree_must_be_private(self):
        self.write(**stack())
        (self.root/".local").mkdir()
        self.make(".local/one", self.word)
        with patch.object(c, "ROOT", self.root):
            with self.assertRaises(c.Invalid):
                c.Settings(self.env).secret("CIRNO_ONEBOT_TOKEN_FILE")
            self.write(**dict(stack(), CIRNO_ONEBOT_TOKEN_FILE=".local/one"))
            self.assertEqual(c.Settings(self.env).secret("CIRNO_ONEBOT_TOKEN_FILE"), self.word)

    def test_legacy_files_keep_unrelated_values_and_admin(self):
        self.write(**stack())
        first = c.Settings(self.env).build()
        self.make("kovi", first["private/kovi.conf.toml"])
        self.make("bot", first["private/cirno.toml"] + '\n[extra]\nlabel="自定义"\n')
        data = stack()
        del data["CIRNO_ONEBOT_TOKEN_FILE"]
        del data["CIRNO_OWNER_QQ"]
        self.write(**data, CIRNO_KOVI_FILE="kovi", CIRNO_BOT_FILE="bot", CIRNO_TIMEOUT_SECS="400")
        new = c.Settings(self.env).build()
        bot = tomllib.loads(new["private/cirno.toml"])
        self.assertEqual(bot["extra"]["label"], "自定义")
        self.assertEqual(bot["timeout_secs"], 400)
        self.assertEqual(new["private/kovi.conf.toml"], first["private/kovi.conf.toml"])
        self.write(**stack(), CIRNO_KOVI_FILE="kovi", CIRNO_BOT_FILE="bot")
        self.assertEqual(self.cli("check")[0], 0)
        self.write(**dict(stack(), CIRNO_OWNER_QQ="8"), CIRNO_KOVI_FILE="kovi")
        self.assertEqual(self.cli()[0], 2)

    def test_maintenance_and_publisher(self):
        self.write(**stack(), CIRNO_MAINT_GROUP_ID="9", CIRNO_MAINT_NATURAL="true",
                   CIRNO_MAINT_ALIASES='["冰"]', CIRNO_SERVICE_USER="runner", CIRNO_SERVICE_HOME="/srv/bot",
                   CIRNO_GITHUB_OWNER="example-org", CIRNO_GITHUB_PROJECT="public-fixture",
                   CIRNO_COAUTHOR_ID="8", CIRNO_COAUTHOR_LOGIN="example-bot",
                   CIRNO_PRIVATE_PROJECT="private-fixture", CIRNO_WORKSHOP_DIR="/fixture/workshop-cirno")
        output = c.Settings(self.env).build()
        self.assertEqual(tomllib.loads(output["private/maintenance.toml"]),
                         dict(group_id=9, natural=True, text_aliases=["冰"]))
        self.assertIn("User=runner", output["maintenance/cirno-maint.service"])
        self.assertEqual(json.loads(output["maintenance/publish/cirno-github.json"])["id"], 8)
        self.assertEqual(output["maintenance/publish/remote"], "ssh://git@ssh.github.com:443/example-org/public-fixture.git\n")
        self.assertNotIn("public-fixture", output[".env"])
        self.assertNotIn("private-fixture", output[".env"])
        self.assertFalse(any("receipt" in k or "cursor" in k for k in output))

    def test_publication_requires_distinct_configured_targets(self):
        for binding in (dict(CIRNO_GITHUB_OWNER="example-org"),
                        dict(CIRNO_GITHUB_PROJECT="public-fixture"),
                        dict(CIRNO_PRIVATE_PROJECT="private-fixture"),
                        dict(CIRNO_GITHUB_OWNER="example-org", CIRNO_GITHUB_PROJECT="../elsewhere"),
                        dict(CIRNO_GITHUB_OWNER="example-org", CIRNO_GITHUB_PROJECT="fixture.git"),
                        dict(CIRNO_GITHUB_OWNER="example-org", CIRNO_GITHUB_PROJECT="fixture",
                             CIRNO_PRIVATE_PROJECT="FIXTURE")):
            with self.subTest(binding=binding), self.assertRaises(c.Invalid):
                self.write(**stack(), **binding)
                c.Settings(self.env).build()

    def test_plugin_owner_and_recipient(self):
        self.make("sk", dict(auto_sign_enabled=False, auto_sign_hour=8, auto_sign_delay=0))
        self.make("nc", dict(admin_qqs=["7"]))
        self.make("cq", dict(enable_private=True, allowed_groups=[]))
        self.write(**stack(), CIRNO_PLATFORM="mock", CIRNO_SKLAND_FILE="sk", CIRNO_NETEASE_FILE="nc",
                   CIRNO_POWER_FILE="cq", CIRNO_BLOG_HOST="blog.example.invalid")
        data = c.Settings(self.env).build()
        doc = json.loads(data["addons/settings/config.json"])
        self.assertEqual(doc["owner"], "7")
        self.assertEqual(doc["nc"]["admin_qqs"], ["7"])
        self.assertIn("addons/settings/public-blog.json", data)
        self.make("combined", doc)
        self.write(**stack(), CIRNO_PLUGINS_FILE="combined")
        self.assertEqual(c.Settings(self.env).build()["addons/settings/config.json"], c.encode(doc))
        for changed in (dict(owner="8"), dict(owner=7), dict(nc=dict(admin_qqs=[7])),
                        dict(nc=dict(admin_qqs=["7", "8"])),
                        dict(sk=dict(doc["sk"], auto_sign_hour=1.5)),
                        dict(sk=dict(doc["sk"], auto_sign_delay=True)),
                        dict(cq=dict(enable_private=True, allowed_groups=[9]))):
            self.make("combined", dict(doc, **changed))
            self.assertEqual(self.cli()[0], 2)

    def test_access_and_emoji_separation(self):
        self.make("auth", ["mock", self.word])
        self.write(**stack(), CIRNO_WEB_HOST="10.0.0.2", CIRNO_WEB_PORT="8443", CIRNO_WEB_NETWORK="10.0.0.0/24",
                   CIRNO_WEB_USER="mock", CIRNO_WEB_PASSWORD_FILE="one", CIRNO_EMOJI_ENDPOINT="http://store/demo/",
                   CIRNO_EMOJI_BASE="https://static.example.invalid/demo/", CIRNO_EMOJI_AUTH_FILE="auth")
        generated = c.Settings(self.env).build()
        stored = json.loads(generated["access/private/login.json"])
        self.assertEqual(stored["hash"], hashlib.scrypt(self.word.encode(), salt=bytes.fromhex(stored["salt"]),
                         n=2**15, r=8, p=1, maxmem=64*1024*1024).hex())
        self.assertEqual(json.loads(generated["private/emoji/auth.json"])[1], self.word)
        self.assertNotIn(self.word, generated["access/private/login.json"])
        self.make("login", stored)
        self.write(**stack(), CIRNO_WEB_LOGIN_FILE="login", CIRNO_WEB_PORT="8421")
        self.assertEqual(json.loads(c.Settings(self.env).build()["access/private/login.json"]), dict(stored,port=8421))

    def test_compose_profile_and_private_mounts(self):
        self.make("acl", (c.ROOT/"kovi.plugin.example.toml").read_text("utf8"))
        self.write(**stack(), **options(), CIRNO_KOVI_PLUGIN_FILE="acl")
        data = c.Settings(self.env).build()
        self.assertIn("private/kovi.plugin.toml", data)
        self.assertIn("COMPOSE_PROFILES='qq-web'", data[".env"])
        self.assertNotIn("# - $", data["compose.yaml"])
        self.assertEqual(data["access/private/portal.uid"], "1000\n")

    def test_no_partial_result_on_bad_input(self):
        for more in (dict(CIRNO_OWNER_QQ="0"), dict(CIRNO_SERVICE_USER="root", CIRNO_SERVICE_HOME="/root"),
                     dict(CIRNO_PLUGIN_IMAGE="image #comment"), dict(CIRNO_EMOJI_BASE="http://localhost"),
                     dict(CIRNO_QQ_STATE="/"), dict(CIRNO_QQ_STATE="/test/../somewhere"),
                     dict(CIRNO_WEB_HOST="8.8.8.8"), dict(CIRNO_MAINT_ALIASES='["@admin"]'),
                     dict(CIRNO_ONEBOT_TOKEN_FILE="missing"), dict(CIRNO_UI_ADDRESS="0.0.0.0"),
                     dict(CIRNO_WORKSHOP_DIR="/wrong"), dict(COMPOSE_PROFILES="qq-web"),
                     dict(CIRNO_PORTAL_DIR="/foo", CIRNO_PORTAL_UID="0"),
                     dict(options(), CIRNO_QQ_WEB_ALLOWED="0.0.0.0/0")):
            self.write(**dict(stack(), **more))
            self.assertEqual(self.cli()[0], 2, list(more))
            self.assertFalse(self.out.exists())

    def test_telegram_only_without_qq_and_dual_channel(self):
        tg = dict(CIRNO_CHANNEL_BACKEND="telegram", TELEGRAM_BOT_TOKEN_FILE="one",
                  CIRNO_TG_OWNER_IDS="7,8", CIRNO_MODEL_BACKEND="claude_api", ANTHROPIC_API_KEY_FILE="one")
        self.write(**tg)
        files = c.Settings(self.env, native=True).build()
        self.assertEqual(set(files), {"cirno.toml"})
        result = tomllib.loads(files["cirno.toml"])
        self.assertEqual(result["telegram"]["owner_ids"], [7,8])
        self.assertEqual(result["telegram"]["bot_token"], self.word)
        self.assertIs(result["telegram"]["allow_all"], False)
        self.assertEqual(result["claude"]["api_key"], self.word)
        self.assertEqual(self.cli("check", "--standalone")[0], 0)
        self.assertEqual(self.cli("check")[0], 2)
        for overrides in (dict(CIRNO_CHANNEL_BACKEND="both"), dict(CIRNO_TG_OWNER_IDS="7,7"),
                          dict(CIRNO_TG_OWNER_IDS="0"), dict(CIRNO_TG_OWNER_IDS=""), dict(CIRNO_MODEL_BACKEND="bad"),
                          dict(ANTHROPIC_API_KEY_FILE=""), dict(TELEGRAM_BOT_TOKEN_FILE="")):
            self.write(**dict(tg, **overrides))
            self.assertEqual(self.cli("check", "--standalone")[0], 2)
        self.write(**dict(tg, CIRNO_CHANNEL_BACKEND="both", CIRNO_OWNER_QQ="7", CIRNO_ONEBOT_TOKEN_FILE="one"))
        self.assertIn("kovi.conf.toml", c.Settings(self.env, native=True).build())

    def test_no_implicit_second_channel(self):
        self.write(**stack())
        first = c.Settings(self.env).build()
        self.make("base", first["private/cirno.toml"] + "\n[telegram]\nenabled = true\n")
        self.write(**stack(), CIRNO_BOT_FILE="base")
        self.assertEqual(self.cli()[0], 2)
        self.assertFalse(self.out.exists())

    def test_standalone_and_legacy_readers(self):
        self.write(CIRNO_OWNER_QQ="7", CIRNO_ONEBOT_TOKEN_FILE="one", OPENAI_API_KEY_FILE="one",
                   OPENAI_MODEL="mock", CIRNO_TELEGRAM_ENABLED="false")
        self.assertEqual(self.cli("render", "--standalone")[0], 0)
        self.assertEqual({p.name for p in self.out.iterdir()}, {"cirno.toml", "kovi.conf.toml", "kovi.plugin.toml"})
        self.assertEqual(tomllib.loads((self.out/"cirno.toml").read_text("utf8"))["openai"]["api_key"], self.word)
        scripts = c.ROOT/"scripts/channels/qq"
        with patch.dict(os.environ, KOVI_CONF_PATH=str(self.out/"kovi.conf.toml")), \
                patch.object(sys, "path", [str(scripts), *sys.path]):
            import onebot_config
            for parser in (tomllib, None):
                with patch.object(onebot_config, "tomllib", parser):
                    self.assertEqual(runpy.run_path(str(scripts/"qq.py"))["load_onebot_conf"]()[1], self.word)
                    row = runpy.run_path(str(scripts/"qqscope"))["_load_kovi_onebot_conf"]()
                    self.assertEqual((row["main_admin"], row["access_token"]), (7, self.word))
        for file in ("reincarnate.sh", "reincarnate-worker.sh"):
            raw = (c.ROOT/"scripts/core"/file).read_text("utf8")
            code = raw.split("read_kovi_conf() {",1)[1].split("<<'PY'\n",1)[1].split("\nPY\n",1)[0]
            rows = subprocess.check_output([sys.executable, "-I", "-B", "-", str(scripts),
                       str(self.out/"kovi.conf.toml")], input=code.encode()).decode().splitlines()
            self.assertEqual(rows, ["7", "127.0.0.1", "3001", self.word])

    @unittest.skipUnless(os.name == "posix", "POSIX file ownership")
    def test_private_files_and_links(self):
        self.write(**stack())
        self.env.chmod(0o644)
        self.assertEqual(self.cli()[0], 2)
        self.env.chmod(0o600)
        (self.root/"alias").symlink_to(self.root/"one")
        self.write(**dict(stack(), CIRNO_ONEBOT_TOKEN_FILE="alias"))
        self.assertEqual(self.cli()[0], 2)
        self.write(**stack())
        os.link(self.root/"one", self.root/"hard")
        self.assertEqual(self.cli()[0], 2)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
