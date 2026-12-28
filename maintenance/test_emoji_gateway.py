"""In-memory storage only. Never contact the real catalog."""
import base64
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageOps
from PIL.PngImagePlugin import PngInfo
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
        stored = self.store.images[result["item"]["path"]]
        self.assertNotIn(b"untrusted filename", stored)
        self.assertEqual(visible(stored), visible(out.getvalue()))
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


MARK = b"mock-hidden-caption"


def encoded(im, fmt, **options):
    output = io.BytesIO()
    im.save(output, fmt, **options)
    return output.getvalue()


def face():
    im = Image.new("RGB", (72, 48), "skyblue")
    im.paste("white", (6, 3, 44, 30))
    im.paste("red", (20, 24, 42, 32))
    return im


def note(orientation=1):
    meta = Image.Exif()
    meta[274] = orientation
    meta[270] = MARK.decode()
    return meta.tobytes()


def visible(data):
    with Image.open(io.BytesIO(data)) as im:
        result = []
        count = getattr(im, "n_frames", 1)
        for i in range(count):
            im.seek(i)
            im.load()
            frame = ImageOps.exif_transpose(im).convert("RGBA")
            result.append((frame.size, frame.tobytes(), im.info.get("duration") if count > 1 else None))
        return result, im.info.get("loop") if count > 1 else None


class Sanitize(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(patch.object(gw, "LABELS", Path(temp.name)/"labels.json"))
        self.store = Storage()

    def prepare(self, data):
        return self.store.handle(dict(op="prepare", image=base64.b64encode(data).decode(), frames=12))

    def add(self, data, *, console=False):
        request = dict(op="add", image=base64.b64encode(data).decode(), title="冰花")
        if console:
            return self.store.manage(dict(request, tags=["冬天"]))
        return self.store.handle(request)

    def roundtrip(self, data, *, console=False):
        plan = self.prepare(data)
        self.assertEqual(plan["state"], "preview")
        self.assertNotIn(MARK, base64.b64decode(plan["image"]))
        before = len(self.store.images)
        reply = self.add(data, console=console)
        self.assertTrue(reply["added"])
        key = reply["item"]["path"]
        clean = self.store.images[key]
        self.assertEqual(len(self.store.images), before + 1)
        self.assertNotIn(MARK, clean)
        self.assertIn(hashlib.sha256(clean).hexdigest(), key)
        self.assertEqual(gw.clean_picture(clean), clean)
        with Image.open(io.BytesIO(clean)) as im:
            self.assertTrue(key.endswith("." + gw.FORMATS[im.format][0]))
            for i in range(getattr(im, "n_frames", 1)):
                im.seek(i)
                im.load()
                self.assertFalse(im.getexif())
                self.assertFalse(set(im.info) & {"exif", "xmp", "comment", "icc_profile"})
        self.assertEqual(self.prepare(clean), {"state":"known"})
        self.assertFalse(self.add(data, console=not console)["added"])
        return clean

    def test_jpeg_scans(self):
        for progressive in (False, True):
            with self.subTest(progressive=progressive):
                raw = encoded(face(), "JPEG", exif=note(), xmp=MARK, comment=MARK,
                              icc_profile=MARK, progressive=progressive)
                iptc = bytes((0xff, 0xed)) + (len(MARK)+2).to_bytes(2,"big") + MARK
                raw = raw[:2] + iptc + raw[2:-2] + iptc + raw[-2:] + MARK
                clean = self.roundtrip(raw)
                self.assertEqual(clean, encoded(face(), "JPEG", progressive=progressive))
                self.assertEqual(visible(clean), visible(raw))

    def test_camera_orientation_and_preview(self):
        for orientation in range(2, 9):
            with self.subTest(orientation=orientation):
                data = encoded(face(), "JPEG", exif=note(orientation))
                before = visible(data)
                plan = self.prepare(data)
                with Image.open(io.BytesIO(base64.b64decode(plan["image"]))) as preview:
                    self.assertEqual(preview.size, before[0][0][0])
                self.assertEqual(visible(self.roundtrip(data)), before)

    def test_png_metadata_and_alpha(self):
        info = PngInfo()
        info.add_text("Title", MARK.decode())
        info.add_text("Comment", MARK.decode(), zip=True)
        info.add_itxt("XML:com.adobe.xmp", MARK.decode())
        info.add(b"vpAg", MARK, after_idat=True)
        im = face().convert("RGBA")
        im.putpixel((2, 3), (9, 5, 6, 0))
        raw = encoded(im, "PNG", pnginfo=info, exif=note(), icc_profile=MARK) + MARK
        clean = self.roundtrip(raw, console=True)
        self.assertEqual(visible(clean), visible(raw))
        self.assertEqual(self.store.manage({"op":"list"})["items"][0]["tags"], ["冬天"])
        self.assertEqual(clean, encoded(im, "PNG"))

    def test_gif_png_webp_preserve_frames(self):
        a = face().convert("RGBA")
        a.paste((0,0,0,0), (0,0,10,20))
        b = a.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        options = dict(save_all=True, append_images=[b, a], duration=[60,130,80], loop=3)
        for kind, attrs in [("GIF", dict(disposal=2, comment=MARK)),
                            ("PNG", dict(exif=note(), disposal=[0,1,0])),
                            ("WEBP", dict(lossless=True, exif=note(), xmp=MARK, icc_profile=MARK))]:
            with self.subTest(kind=kind):
                raw = encoded(a, kind, **attrs, **options)
                self.assertIn(MARK, raw)
                self.assertEqual(self.prepare(raw)["sampled"], 3)
                clean = self.roundtrip(raw + MARK)
                self.assertEqual(visible(clean), visible(raw))

    def test_oriented_animation(self):
        a = face()
        b = a.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        for kind in ("PNG", "WEBP"):
            with self.subTest(kind=kind):
                self.store = Storage()
                raw = encoded(a, kind, save_all=True, append_images=[b], duration=[90, 210],
                              loop=2, lossless=True, exif=note(6))
                clean = self.roundtrip(raw)
                self.assertEqual(visible(clean), visible(raw))

    def test_oriented_webp_still(self):
        raw = encoded(face(), "WEBP", exif=note(6), xmp=MARK)
        clean = self.roundtrip(raw, console=True)
        self.assertEqual(visible(clean), visible(raw))
        with Image.open(io.BytesIO(clean)) as im:
            self.assertEqual((im.size, im.is_animated), ((48, 72), False))

    def test_same_still_with_notes(self):
        for kind in ("PNG", "JPEG", "GIF", "WEBP"):
            with self.subTest(kind=kind):
                original = encoded(face(), kind, lossless=True)
                attrs = dict(comment=MARK) if kind == "GIF" else dict(exif=note())
                tagged = encoded(face(), kind, lossless=True, **attrs)
                self.assertEqual(self.roundtrip(tagged), original)
                self.assertEqual(self.prepare(original), {"state":"known"})
        self.assertEqual(len(self.store.images),4)

    def test_legacy_and_clean_keys(self):
        raw = encoded(face(), "JPEG", exif=note())
        other = encoded(face(), "JPEG", comment=b"another comment")
        self.roundtrip(raw)
        self.assertEqual(self.prepare(other), {"state":"known"})
        self.assertFalse(self.add(other, console=True)["added"])
        self.assertEqual(len(self.store.images), 1)
        old = encoded(face(), "JPEG", comment=MARK)
        key = "Cirno/cirno-" + hashlib.sha256(old).hexdigest()+".jpg"
        self.store.doc["items"][1]["path"] = key
        gw.save_options(key, None, True)
        self.assertEqual(self.prepare(old), {"state":"known"})
        self.assertFalse(self.add(old)["added"])
        self.assertEqual(self.store.handle({"op":"list"})["items"], [])

    def test_oriented_poster_and_old_key(self):
        a = face().convert("RGBA")
        b = a.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        raw = encoded(a, "PNG", save_all=True, append_images=[b, a], default_image=True,
                      duration=[100,220], loop=1, exif=note(8))
        clean = self.roundtrip(raw)
        self.assertEqual(visible(clean), visible(raw))
        jpeg = encoded(face(), "JPEG", exif=note(6))
        key = "Cirno/cirno-" + hashlib.sha256(jpeg).hexdigest()+".jpg"
        self.store.doc["items"][1]["path"] = key
        self.assertEqual(self.prepare(jpeg), {"state":"known"})
        self.assertFalse(self.add(jpeg)["added"])

    def test_post_clean_limits(self):
        data = encoded(face(), "JPEG", exif=note(6))
        with patch.object(gw,"clean_picture",return_value=bytes(len(data)+1)), patch.object(gw,"LIMIT",len(data)):
            self.assertEqual(self.prepare(data), {"state":"invalid"})
            with self.assertRaises(ValueError):
                self.add(data)
        frames = [Image.new("RGB", (2,2), "red" if i % 2 else "green") for i in range(301)]
        gif = encoded(frames[0], "GIF", save_all=True, append_images=frames[1:], duration=80)
        self.assertEqual(self.prepare(gif), {"state":"invalid"})
        with self.assertRaises(ValueError):
            self.add(gif, console=True)
        self.assertEqual(self.store.images,{})

    def test_no_raw_fallback(self):
        data = encoded(face(), "JPEG", exif=note())
        for bad in (data[:-3], encoded(face(), "GIF")[:-1], encoded(face(), "PNG")[:-1],
                    encoded(face(), "WEBP")[:-2], encoded(Image.new("L",(4097,1)), "PNG"),
                    data[:2] + bytes((0xff,0xe1,0,1)) + data[2:]):
            self.assertEqual(self.prepare(bad), {"state":"invalid"})
            with self.assertRaises((ValueError, OSError, SyntaxError)):
                self.add(bad)
        with patch.object(gw, "LIMIT", len(data)-1):
            self.assertEqual(self.prepare(data), {"state":"invalid"})
        with patch.object(gw, "clean_picture", return_value=data):
            self.assertEqual(self.prepare(data), {"state":"invalid"})
            with self.assertRaises(ValueError):
                self.add(data, console=True)
        self.assertEqual((self.store.generation,self.store.images),(1,{}))
