"""In-memory storage only. Never contact the real catalog."""
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import emoji_gateway as gw


def picture():
    out = io.BytesIO()
    Image.new("RGB", (300, 160), "skyblue").save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


class Storage(gw.Store):
    def __init__(self):
        self.base = "mock"
        self.doc = dict(version=1, baseUrl=self.base, categories=[dict(id="cirno")],
                        items=[dict(path="Other/x.png", category="else", title="别的分类")])
        self.images = {}
        self.generation = 1
        self.conflict = False

    def call(self, key, data=None, condition=None, mime=None):
        etag = f'"{self.generation}"'
        if key == gw.MANIFEST:
            if data is None:
                return 200, json.dumps(self.doc).encode(), etag
            if self.conflict or condition != "If-Match: "+etag:
                return 412, b"", None
            self.doc = json.loads(data)
            self.generation += 1
            return 200, b"", None
        if data is None:
            return 200, self.images[key], None
        assert condition == "If-None-Match: *"
        if key in self.images:
            return 412, b"", None
        self.images[key] = data
        return 201, b"", None


class Catalog(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(gw, "LABELS", Path(temp.name)/"labels.json"))
        self.store = Storage()
        self.upload = dict(op="add", image=picture(), tags=None, title="挥手的小猫")
        self.assertTrue(self.store.manage(self.upload)["added"])

    def row(self):
        return self.store.manage(dict(op="list"))["items"][0]

    def edit(self, **change):
        row = self.row()
        values = dict(op="edit", path=row["path"], rev=row["rev"], tags=None)
        return self.store.manage(dict(values, **change))

    def toggle(self,op):
        row = self.row()
        self.store.manage(dict(op=op, rev=row["rev"], path=row["path"]))

    def test_private_labels(self):
        self.assertIn("打招呼", self.row()["tags"])
        self.edit(tags=["雪团"])
        self.assertEqual(self.store.handle(dict(op="list"))["items"][0]["tags"], ["雪团"])
        self.assertFalse(self.store.manage(dict(self.upload,tags=["替换"]))["added"])
        self.assertEqual(self.row()["tags"], ["雪团"])
        self.assertNotIn("雪团", str(self.store.doc))
        self.assertFalse(self.row()["automatic"])
        self.edit(tags=None)
        self.assertTrue(self.row()["automatic"])
        self.assertEqual(self.store.generation, 2)

    def test_disable_and_restore(self):
        row=self.row()
        before=json.dumps(self.store.doc)
        self.edit(tags=["星光"])
        self.toggle("disable")
        self.assertTrue(self.row()["disabled"])
        self.assertEqual(self.store.handle(dict(op="list"))["items"], [])
        with self.assertRaises(ValueError):
            self.store.handle(dict(op="get", path=row["path"]))
        self.assertIn(row["path"], self.store.images)
        self.assertFalse(self.store.manage(self.upload)["added"])
        self.assertTrue(self.row()["disabled"])
        self.assertTrue(self.store.manage(dict(op="thumb",path=row["path"]))["image"])
        self.toggle("enable")
        self.assertEqual(self.store.handle(dict(op="list"))["items"][0]["tags"], ["星光"])
        self.assertEqual(before,json.dumps(self.store.doc))
        self.assertEqual(self.store.generation, 2)
        with self.assertRaises(ValueError):
            self.edit(title="不能修改公开标题")
        with self.assertRaises(ValueError):
            self.toggle("remove")

    def test_conflict(self):
        old=self.row()
        self.edit(tags=["初雪"])
        with self.assertRaises(gw.Conflict):
            self.edit(rev=old["rev"],tags=["旧页面"])
        old=self.row()
        self.store.doc["items"][1]["title"]="外部改名"
        with self.assertRaises(gw.Conflict):
            self.edit(rev=old["rev"],tags=[])
        self.assertEqual(self.row()["tags"], ["初雪"])

    def test_limited_bot_socket(self):
        row = self.row()
        for op in ("edit", "disable", "enable", "remove", "thumb"):
            with self.assertRaises(ValueError):
                self.store.handle(dict(row, op=op))
        with self.assertRaises(ValueError):
            self.store.handle(self.upload)
        self.assertTrue(self.store.handle(dict(op="get", path=row["path"]))["image"])
        self.assertFalse(self.store.handle(dict(op="add", image=picture(), title="重复"))["added"])

    def test_reject_invalid(self):
        for tags in [["重复","重复"],["带 空格"],["<x>"],[1],{},["a"*17],list("abcdefghijklm")]:
            with self.assertRaises(ValueError):
                self.edit(tags=tags)
        with self.assertRaises(OSError):
            self.store.manage(dict(self.upload,image="YmFk"))
        for path in ("Other/x.png","../x.png","Cirno/../x.png","Cirno/x.png"):
            with self.assertRaises(ValueError):
                self.store.manage(dict(op="thumb", path=path))
            with self.assertRaises((ValueError,gw.Conflict)):
                self.edit(path=path)

    def test_thumbnail(self):
        image = self.store.manage(dict(op="thumb", path=self.row()["path"]))["image"]
        with Image.open(io.BytesIO(base64.b64decode(image))) as im:
            self.assertLessEqual(max(im.size), 240)
            self.assertEqual(im.format, "PNG")

    def test_read_only_preview(self):
        from PIL.PngImagePlugin import PngInfo
        out, meta = io.BytesIO(), PngInfo()
        meta.add_text("Comment", "untrusted filename")
        Image.new("RGBA", (32, 48), "purple").save(out, "PNG", pnginfo=meta)
        raw = base64.b64encode(out.getvalue()).decode()
        request = dict(op="prepare", image=raw, frames=12)
        plan = self.store.handle(request)
        self.assertEqual((plan["state"], plan["total"], plan["sampled"]), ("preview", 1, 1))
        self.assertEqual(set(plan), {"state","total","sampled","image"})
        self.assertEqual((self.store.generation, len(self.store.images)), (2, 1))
        pixels = base64.b64decode(plan["image"])
        self.assertNotIn(b"untrusted filename", pixels)
        with Image.open(io.BytesIO(pixels)) as im:
            self.assertEqual((im.format, im.size), ("JPEG", (32, 48)))
        result = self.store.handle(dict(op="add", image=raw, title="小兔挥手"))
        self.assertTrue(result["added"])
        self.assertEqual(self.store.images[result["item"]["path"]], out.getvalue())
        self.assertEqual(self.store.doc["items"][-1]["title"], "小兔挥手")
        self.assertIn("打招呼", self.store.handle(dict(op="list"))["items"][-1]["tags"])
        self.assertEqual(self.store.handle(request), dict(state="known"))
        self.assertEqual(self.store.generation, 3)

    def test_known_and_disabled(self):
        self.toggle("disable")
        plan = dict(op="prepare", image=picture(), frames=12)
        self.assertEqual(self.store.handle(plan), dict(state="known"))
        self.assertTrue(self.row()["disabled"])
        self.store.doc["items"][1]["path"] = self.row()["path"].replace("cirno-bot-", "cirno-")
        self.assertEqual(self.store.handle(plan), dict(state="known"))
        self.assertEqual(self.store.generation, 2)

    def test_animation_sampling(self):
        out = io.BytesIO()
        frames = [Image.new("RGB", (80, 80), (i*15, 0, 225-i*15)) for i in range(16)]
        frames[0].save(out, "GIF", save_all=True, append_images=frames[1:], duration=80)
        raw = base64.b64encode(out.getvalue()).decode()
        for setting, count in ((1, 1), (2, 2), (12, 12), (24, 16)):
            plan = self.store.handle(dict(op="prepare", image=raw, frames=setting))
            self.assertEqual((plan["sampled"], plan["total"]), (count, 16))
            with Image.open(io.BytesIO(base64.b64decode(plan["image"]))) as im:
                self.assertLessEqual(max(im.size), 1536)
                if setting == 1:
                    self.assertGreater(im.getpixel((40,40))[2], 200)
                if setting == 2:
                    self.assertGreater(im.getpixel((192,192))[2], 200)
                    self.assertGreater(im.getpixel((576,192))[0], 200)
        self.assertEqual(self.store.generation, 2)

    def test_bad_preview(self):
        plan = dict(op="prepare", image="YmFk", frames=1)
        self.assertEqual(self.store.handle(plan), dict(state="invalid"))
        for item in [dict(plan, frames=0),dict(plan, frames=True),dict(plan, frames="2"),
                     dict(plan, path="folder"),dict(plan, title="不用这行")]:
            with self.assertRaises(ValueError):
                self.store.handle(item)
        with self.assertRaises(ValueError):
            self.store.manage(plan)
        self.assertEqual(self.store.generation, 2)
