"""Temporary catalogs and synthetic contacts only."""
import json
import tempfile
import unittest
from pathlib import Path

import controls
import web


class PanelCatalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "features.json"
        self.file = self.path.with_name(controls.REGISTRY)
        self.data = dict(bot="1", owner="2", groups=[dict(id="3")], friends=[dict(id="3")])
        self.switch = dict(page="chat", key="extSnow", title="雪球游戏", scope="both")
        self.gap = dict(page="chat", key="extSnowGap", title="雪球间隔", scope="groups",
                        unit="秒", min=1, default=15)
        self.install(self.switch, self.gap)

    def install(self, *items):
        self.file.write_text(json.dumps(items), encoding="utf8")
        self.book, self.pages = controls.preferences(self.path, self.data)

    def change(self, scope="global", **values):
        self.book = controls.update(self.path, self.data, dict(
            bot="1", owner="2", page="chat", revision=self.book["revision"],
            catalogVersion=self.book.get("catalogVersion", ""),
            scope=scope, id="" if scope == "global" else "3", values=values))

    def test_global_override_and_restore(self):
        self.assertNotIn("extSnow", controls.PAGES["chat"])
        self.assertIs(self.pages["chat"]["extSnow"]["default"], True)
        self.change(chat=False, extSnow=False, extSnowGap=12)
        self.change("groups", extSnow=True, extSnowGap=1)
        self.change("friends", extSnow=False)
        book, pages = controls.preferences(self.path, self.data)
        self.assertEqual(self.book, book)
        self.assertEqual(self.pages, pages)
        self.assertEqual(book["groups"]["3"], dict(extSnow=True, extSnowGap=1))
        self.assertEqual(book["friends"]["3"], dict(extSnow=False))
        self.change("groups")
        stored = json.loads(self.path.read_bytes())
        self.assertNotIn("catalogVersion", stored)
        self.assertNotIn("3", stored["groups"])
        self.assertFalse(stored["defaults"]["extSnow"])
        self.assertFalse(stored["defaults"]["chat"])

    def test_scope_type_and_limits(self):
        for scope, values in [
                ("groups", dict(extSnow=1)), ("groups", dict(extSnowGap=False)),
                ("friends", dict(extSnowGap=30)), ("global", dict(extSnowGap=0)),
                ("global", dict(extSnowGap=1 << 53)), ("global", dict(extSnowGap=1.5)),
                ("global", dict(extOther=True)),
                ("global", dict(maintenance=False))]:
            with self.subTest(values=values), self.assertRaises(controls.Invalid):
                self.change(scope, **values)
        self.assertFalse(self.path.exists())

    def test_count_round_trip(self):
        large = 1 << 16
        self.assertNotIn("max", self.pages["chat"]["extSnowGap"])
        self.assertEqual(controls.catalog([dict(self.gap, default=large)])["chat"]["extSnowGap"]["default"], large)
        self.change(extSnowGap=large)
        self.change("groups", extSnowGap=controls.MAX_SAFE_INTEGER)
        self.install(self.switch, self.gap)
        self.assertEqual(self.book["groups"]["3"]["extSnowGap"], controls.MAX_SAFE_INTEGER)
        self.install(self.switch)
        self.change(extSnow=False)
        self.install(self.switch, self.gap)
        self.assertEqual(self.book["groups"]["3"]["extSnowGap"], controls.MAX_SAFE_INTEGER)
        self.change("groups")
        self.assertNotIn("3", self.book["groups"])
        self.assertEqual(self.book["defaults"]["extSnowGap"], large)

    def test_bounded_exceptions(self):
        chance = dict(self.gap, key="extChance", title="雪球概率", min=0, unit="%", max=100)
        timeout = dict(self.gap, key="extTimeout", title="下载超时", max=60,
                       limit="resource", hint="避免长时间占用下载线程")
        controls.catalog([chance, timeout])
        self.install(chance, timeout)
        self.change(extChance=100, extTimeout=60)
        self.change("groups", extChance=0, extTimeout=1)
        for bad in [dict(extChance=101), dict(extChance=-1), dict(extTimeout=61), dict(extTimeout=0)]:
            with self.subTest(bad=bad), self.assertRaises(controls.Invalid):
                self.change(**bad)
        for row in [dict(self.gap, max=90), dict(self.gap, max=None), dict(self.gap, max=True),
                    dict(self.gap, default=1 << 53), dict(self.gap, limit="resource"),
                    dict(self.gap, unit="%"), dict(chance, min=1), dict(chance, max=101),
                    dict(chance, limit="resource", hint="占用"), dict(timeout, hint=""),
                    dict(timeout, hint="。。。"), dict(timeout, limit="business"),
                    dict(timeout, max=1 << 53), dict(timeout, default=61)]:
            with self.subTest(row=row), self.assertRaises(controls.Invalid):
                controls.catalog([row])

    def test_legacy_bounds(self):
        self.install(dict(self.gap, max=90))
        self.change(extSnowGap=90)
        with self.assertRaises(controls.Invalid):
            self.change(extSnowGap=91)
        self.assertEqual(controls.read(self.path, self.data)["defaults"]["extSnowGap"], 90)

    def test_bad_declarations(self):
        for override in [
                dict(key="chat"), dict(key="__proto__"), dict(key="extSnow", page="admin"),
                dict(page="other"), dict(scope="all"), dict(default=True), dict(hint="<b>"),
                dict(title="自 然聊天"), dict(title="雪球游戏", action="run"), dict(title=["x"]),
                dict(default=1, min=False, max=2, unit="秒"), dict(default=4, min=1, max=3, unit="秒")]:
            with self.subTest(override=override), self.assertRaises(controls.Invalid):
                controls.catalog([dict(self.switch, **override)])
        for override in [dict(key="extOther"), dict(title="别的游戏")]:
            with self.assertRaises(controls.Invalid):
                controls.catalog([self.switch, dict(self.switch, **override)])
        self.assertNotIn("extSnow", controls.fields())

    def test_stale_browser_and_rollback(self):
        self.change(extSnow=False)
        original = self.path.read_bytes()
        self.file.write_text("[]", encoding="utf8")
        with self.assertRaises(controls.Invalid) as error:
            self.change(chat=False)
        self.assertEqual(error.exception.status, 409)
        self.assertEqual(original, self.path.read_bytes())
        self.install()
        self.assertNotIn("extSnow", self.pages["chat"])
        with self.assertRaises(controls.Invalid):
            self.change(extSnow=True)
        self.change(chat=False)
        self.install(self.switch, self.gap)
        self.assertFalse(self.book["defaults"]["extSnow"])

    def test_damaged_manifest(self):
        self.change(extSnow=False)
        original = self.path.read_bytes()
        for bad in [b"{}", b"not json", b"[" * 3000, b" " * (controls.REGISTRY_LIMIT + 1)]:
            self.file.write_bytes(bad)
            with self.assertRaises(controls.Invalid):
                self.change(chat=False)
        self.assertEqual(original, self.path.read_bytes())

    def test_theme_bootstraps_before_styles(self):
        page = (web.ROOT / "index.html").read_text(encoding="utf8")
        self.assertLess(page.index("/theme.js"), page.index("/ui.css"))
        self.assertGreater(page.index("/theme.css"), page.index("/controls.css"))
        self.assertEqual(page.count('class="themePicker"'), 2)
        for url, mime in [("/theme.js", "text/javascript"), ("/theme.css", "text/css")]:
            filename, kind = web.ASSETS[url]
            self.assertEqual(kind, mime)
            self.assertTrue((web.ROOT / filename).is_file())
