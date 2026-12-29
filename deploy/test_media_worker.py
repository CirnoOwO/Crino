"""Offline tests for the plugin image. No credentials, QQ connection or web access."""
import importlib.util
import io
import ipaddress
import json
import socket
import struct
import subprocess
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlunsplit

sys.modules["bridge"] = types.SimpleNamespace(CONFIG={}, OWNER="test", OUTBOX=None, Plain=str)
sys.modules["plugins"] = types.SimpleNamespace(Plugins=None)
spec = importlib.util.spec_from_file_location("input_worker", "/runtime/server.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)


def make_files(root):
    """Generate silent fixtures. Use separately synthesized speech for a live model check."""
    import pysilk
    root = Path(root)
    root.mkdir(exist_ok=True)
    pcm = bytes(24 * 1000 * 2 * 10)
    with wave.open(str(root/"sample.wav"),"wb") as w:
        w.setparams((1, 2, 24 * 1000, 0, "NONE", "NONE"))
        w.writeframes(pcm)
    (root/"fruit.wav").write_bytes((root/"sample.wav").read_bytes())
    silk = io.BytesIO()
    pysilk.encode(io.BytesIO(pcm), silk, 24*1000, 24*1000, tencent=True)
    (root/"sample.silk").write_bytes(silk.getvalue())

    def ff(*args):
        subprocess.run(["ffmpeg", "-y", "-v","error","-threads","1","-filter_threads","1",
                        *args], cwd=root, check=True, timeout=20)

    ff("-i","sample.wav","-b:a","96k","sample.mp3")
    ff("-f","lavfi","-i","color=red:s=256x192:r=12:d=5","-f","lavfi","-i","color=blue:s=256x192:r=12:d=5",
       "-i","sample.wav","-filter_complex","[0:v][1:v]concat=n=2:v=1:a=0[v]",
       "-map","[v]","-map","2:a","-c:v","libx264","-pix_fmt","yuv420p","-c:a","aac","sample.mp4")
    ff("-i","sample.mp4","-an","silent.webm")
    ff("-f","lavfi","-i","color=green:s=80x60:r=2:d=35","-an","long.webm")
    ff("-f","lavfi","-i","anullsrc=r=16k:cl=stereo","-t","1205","-b:a","32k","long.mp3")


def link(host="unit.invalid", path="/file.mp4", query=""):
    return urlunsplit(("https",host,path,query,""))


class Transport(unittest.TestCase):
    def test_reject_targets(self):
        for domain in ["localhost","x.local","host.internal","usr@invalid","host:3000","test.invalid."]:
            with self.assertRaises(ValueError):
                worker.media_url(link(domain))
        for ip in ["::","::1","fe80::1","febf::1","fc00::1","ff02::1","::ffff:7f00:1",
                   "64:ff9b::1","2002:7f00:1::", bytes([10,0,0,4]),bytes([127,0,0,1])]:
            self.assertFalse(worker.public_ip(str(ipaddress.ip_address(ip))))
        self.assertFalse(worker.media_host("bilibili.com.evil.invalid",("bilibili.com",)))
        self.assertFalse(worker.media_host("notqq.com",("qq.com",)))
        self.assertRaises(ValueError,worker.media_url,link("unit.invalid"),("qq.com",))

    def test_mixed_dns_fails_closed(self):
        rows = [(socket.AF_INET6, socket.SOCK_STREAM, 0, "", (addr,443,0,0))
                for addr in ("2606:4700:4700::1111","::1")]
        with patch("socket.getaddrinfo",return_value=rows), patch("socket.socket") as connect:
            self.assertRaises(ValueError,worker.public_get,link(),200)
            connect.assert_not_called()

    def test_redirect_rechecked(self):
        rows = [(socket.AF_INET6,socket.SOCK_STREAM,0,"",("2606:4700:4700::1111",443,0,0))]
        response = Mock(status=302)
        response.getheader.return_value = link("localhost")
        with (patch("socket.getaddrinfo",return_value=rows) as dns, patch("socket.socket"),
              patch("ssl.create_default_context"), patch("http.client.HTTPSConnection") as conn):
            conn.return_value.getresponse.return_value.__enter__.return_value=response
            self.assertRaises(ValueError,worker.public_get,link(),2)
            self.assertEqual(dns.call_count,1)
            self.assertFalse(conn.return_value.auto_open)

    def test_denied_page(self):
        page = link("www.bilibili.com","/video/BV"+"a"*10)
        for blocked in [{"code":-1},{"code":0,"data":{"rights":{"pay":1}}}]:
            with patch.object(worker,"public_get",return_value=json.dumps(blocked).encode()) as request:
                self.assertRaises(ValueError,worker.bili_media,page)
                self.assertEqual(request.call_count,1)

    def test_short_link_part_and_sound(self):
        page = link("www.bilibili.com","/video/BV"+"a"*10,"p=2&tracking=test")
        self.assertEqual(worker.bili_parts(page),("BV"+"a"*10,2))
        track = dict(baseUrl=link("media.bilivideo.com"),bandwidth=4)
        answers = [page, json.dumps(dict(code=0,data=dict(pages=[dict(cid=7,page=2)]))),
                   json.dumps(dict(code=0,data=dict(dash=dict(video=[track],audio=[track])))),
                   b"frames", b"sound"]
        with patch.object(worker,"public_get",side_effect=answers) as get:
            self.assertEqual(worker.bili_media(link("b23.tv","/abc")), (b"frames",b"sound",False))
            self.assertIn("cid=7", get.call_args_list[2].args[0])
            self.assertNotIn("tracking",str(get.call_args_list))


class PublicBlog(unittest.TestCase):
    def setUp(self):
        self.cfg = worker.blog_config(dict(host="blog.example.org", author="sprite",
                                           label="小雪", tag="小雪日记"))
        from datetime import date
        self.key = "cirno-diary-" + date(2030, 1, 2).isoformat()

    def moment(self, body, day="02", writer="小雪", tag="小雪日记", kind="cirno-diary-"):
        stamp = f"2030-01-{day}"
        return (f'<article><div class="truncate font-bold">{writer}</div>'
                f'<time datetime="{stamp}T09:10:00Z"></time>'
                f'<div class="moment-feed-content"><p>{body}</p><a class="tag">其他标签</a></div>'
                f'<a href="/moments?tag={tag}">标签</a>'
                f'<button class="moment-upvote-btn" data-moment="{kind}{stamp}"></button>'
                '<div class="comments">评论不属于日记</div></article>')

    def visit(self, page, routes):
        raw = ("<main>" + page + "</main>").encode()
        with patch.object(worker, "public_get", return_value=raw) as get:
            return worker.blog_read(self.cfg, routes), get

    def test_links_only_site(self):
        cfg = worker.blog_config({"host": self.cfg["host"]})
        with patch.object(worker, "public_get") as get:
            self.assertEqual(worker.blog_read(cfg, ["latest"]), {"error": "links_only"})
            self.assertRaises(ValueError, worker.blog_route, cfg, "latest")
            self.assertRaises(ValueError, worker.blog_read, self.cfg, ["latest", "/moments"])
            self.assertRaises(ValueError, worker.blog_config, dict(cfg, author="sprite"))
            get.assert_not_called()
            get.return_value = ("<main>" + self.moment("看雪") + "</main>").encode()
            result = worker.blog_read(cfg, ["/moments/" + self.key])
            self.assertEqual(result["items"][0]["text"], "看雪")
            self.assertTrue(get.call_args.kwargs["visitor"])

    def test_latest_published_diary(self):
        page = (self.moment("别的作者", "06", writer="小雨") + self.moment("普通动态", "05", tag="随想")
                + self.moment("别的记录", "04", kind="memo-") + self.moment("新鲜事")
                + self.moment("较早的日记", "01"))
        result, get = self.visit(page, ["latest"])
        self.assertEqual([i["text"] for i in result["items"]], ["新鲜事"])
        entry = result["items"][0]
        self.assertEqual(entry["source"], link(self.cfg["host"], "/moments/" + self.key))
        self.assertIn("owner=sprite&tag=", get.call_args.args[0])
        self.assertEqual(get.call_args.kwargs, {"visitor": True})
        reversed_page = self.moment("较早的日记", "01") + self.moment("新鲜事")
        reversed_result, _ = self.visit(reversed_page, ["latest"])
        self.assertEqual(reversed_result["items"], result["items"])
        self.assertFalse(result["partial"])
        self.assertEqual(self.visit(self.moment("别人的日记", writer="小雨"), ["latest"])[0], {"error":"empty"})

    def test_link_detail_dedup_and_hidden(self):
        page = self.moment('雪人<br>戴帽子<script>脚本</script><span inert>忽略</span>'
                           '<i hidden>不可见</i><span style="display: none">隐藏</span><span style="visibility:hidden">忽略</span>')
        route = "/moments?owner=sprite&language=zh-CN"
        result, get = self.visit(page, [route, route, "/moments/" + self.key])
        self.assertEqual(get.call_count, 2)
        self.assertEqual([i["text"] for i in result["items"]], ["雪人\n戴帽子"])
        self.assertEqual(self.visit(page, ["/moments/gone"])[0], {"error":"empty"})
        self.assertEqual(self.visit("<article>暂无内容</article>", [route])[0], {"error":"empty"})

    def test_public_article(self):
        page = ('<article><div id="post-container" data-ak-visibility="PUBLIC" data-ak-slug="snow">'
                '<h1>雪山</h1><div id="content" class="markdown-content"><p>下雪啦！</p>'
                '<nav>导航</nav><halo-comment>留言</halo-comment><form>填写</form></div></div></article>')
        route = "/archives/snow"
        result, _ = self.visit(page, [route])
        self.assertEqual(result["items"], [dict(title="雪山", text="下雪啦！", source=link(self.cfg["host"],route))])
        self.assertEqual(self.visit(page.replace("PUBLIC", "PRIVATE"), [route])[0], {"error":"empty"})
        self.assertEqual(self.visit(page, ["/archives/other"])[0], {"error":"empty"})

    def test_only_configured_visitor_pages(self):
        blocked = ["/console", "//else.invalid/moments", "/moments/../console", "/moments/%2fconsole",
                   "/apis/notes", "/moments?draft=1", "/moments?owner=x&owner=y", "/archives/snow?preview=1",
                   "/moments?tag=a#b", "/moments?language=bad%0Avalue", "/moments?next=somewhere"]
        for page in blocked:
            result, get = self.visit("", ["/moments",page])
            self.assertEqual(result, {"error":"denied"}, page)
            get.assert_not_called()
        for host in ["localhost", "x.local", "x.internal", "x.invalid:81", "a/b", "bad host"]:
            self.assertRaises(ValueError, worker.blog_config, dict(self.cfg, host=host))
        self.assertRaises(ValueError, worker.blog_config, dict(self.cfg, unexpected=True))

    def test_no_redirect_or_non_html(self):
        rows = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("test.invalid",443))]
        for status, mime in [(302,"text/html"),(200,"application/json")]:
            headers = {"Location": link(self.cfg["host"], "/moments"), "Content-Type": mime}
            response = Mock(status=status)
            response.getheader.side_effect = headers.get
            with (patch("socket.getaddrinfo",return_value=rows) as dns, patch("socket.socket"),
                  patch.object(worker, "public_ip", return_value=True), patch("ssl.create_default_context"), patch("http.client.HTTPSConnection") as conn):
                conn.return_value.getresponse.return_value.__enter__.return_value = response
                self.assertRaises(ValueError,worker.blog_read,self.cfg,["/moments"])
                self.assertEqual(dns.call_count, 1)
                response.read.assert_not_called()
                sent = conn.return_value.request.call_args.kwargs["headers"]
                self.assertEqual(set(sent), {"User-Agent","Accept","Accept-Encoding","Connection","Cache-Control"})

    def test_truncation_is_explicit(self):
        result, _ = self.visit(self.moment("花"*worker.BLOG_TEXT_BUDGET), ["/moments"])
        self.assertTrue(result["partial"])
        self.assertLess(len(result["items"][0]["text"]), worker.BLOG_TEXT_BUDGET)


class Decode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.tmp.name)
        make_files(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def check_media(self, file, seconds=60, via_link=False):
        raw=(self.root/file).read_bytes()
        with patch.object(worker,"public_get",return_value=raw) as get:
            packet=worker.inspect_media(3 if via_link else 1, seconds, link().encode() if via_link else raw)
            self.assertEqual(get.called,via_link)
        size,=struct.unpack(">I",packet[:4])
        header=json.loads(packet[4:4+size])
        body=packet[4+size:]
        self.assertEqual(len(body),header["audio"]+sum(header["sheets"]))
        if header["audio"]:
            with wave.open(io.BytesIO(body[:header["audio"]])) as stream:
                self.assertLessEqual(stream.getnframes(),stream.getframerate()*seconds)
        return header,body[header["audio"]:]

    def test_voice_and_link(self):
        for fmt in ["silk","mp3","wav"]:
            meta,_=self.check_media("sample."+fmt,via_link=fmt=="mp3")
            self.assertFalse(meta["times"])
            self.assertGreater(meta["audio"],128)

    def test_sound_and_time_order(self):
        from PIL import Image
        meta,raw=self.check_media("sample.mp4",via_link=True)
        self.assertGreater(meta["audio"],128)
        self.assertEqual(meta["times"],list(range(10)))
        self.assertEqual(len(meta["sheets"]),2)
        first=Image.open(io.BytesIO(raw[:meta["sheets"][0]]))
        last=Image.open(io.BytesIO(raw[meta["sheets"][0]:]))
        self.assertGreater(first.getpixel((240,150))[0],200)
        self.assertGreater(last.getpixel((240,150))[2],200)

    def test_frame_setting(self):
        for count in (1, 3):
            with patch.object(worker, "VIDEO_SAMPLES", count):
                meta, _ = self.check_media("sample.mp4")
            self.assertEqual(len(meta["times"]), count)
            self.assertEqual(meta["times"][0], 0)
            self.assertGreater(meta["audio"], 128)
            self.assertEqual(meta["seconds"], 10)
        meta, _ = self.check_media("sample.mp4")
        self.assertEqual(len(meta["times"]), 10)

    def test_clip_and_cap(self):
        meta,_=self.check_media("long.webm",30)
        self.assertEqual(len(meta["times"]),24)
        self.assertAlmostEqual(meta["times"][-1],29,delta=0.2)
        self.assertTrue(meta["clipped"])
        self.assertEqual(meta["audio"],0)
        meta,_=self.check_media("sample.mp4",3)
        self.assertEqual(meta["seconds"],3)
        self.assertTrue(meta["clipped"])

    def test_ten_minute_audio_budget(self):
        packet = worker.inspect_media(1,600,(self.root/"long.mp3").read_bytes())
        size, = struct.unpack(">I",packet[:4])
        meta = json.loads(packet[4:4+size])
        audio = packet[4+size:]
        self.assertTrue(meta["clipped"])
        self.assertEqual(meta["seconds"],600)
        self.assertEqual(meta["audio"],len(audio))
        self.assertFalse(meta["times"])
        # Allow encoder priming and padding, but not the final five seconds.
        self.assertAlmostEqual(len(audio)/(12*1000),600,delta=0.2)
        self.assertTrue(audio.startswith(b"ID3"))

    def test_twenty_minute_audio(self):
        raw=(self.root/"long.mp3").read_bytes()
        for seconds, kbps in [(843,64),(1200,48)]:
            packet=worker.inspect_media(1,seconds,raw)
            size,=struct.unpack(">I",packet[:4])
            header=json.loads(packet[4:4+size])
            self.assertEqual(header["seconds"],seconds)
            self.assertTrue(header["clipped"])
            self.assertLessEqual(header["audio"],8*worker.MIB)
            duration = header["audio"] / (125 * kbps)
            self.assertAlmostEqual(duration,seconds,delta=.35)
            if seconds == 1200:
                self.assertLess(duration,seconds)
                # Verify actual playback length too, including MP3 padding.
                pcm = subprocess.run(["ffmpeg","-v","error","-f","mp3","-i","pipe:0",
                                      "-ac","1","-ar","8000","-f","s16le","pipe:1"],
                                     input=packet[4+size:],capture_output=True,check=True,timeout=20).stdout
                self.assertTrue(seconds-0.4 < len(pcm)/(2*8000) <= seconds)

    def test_half_hour_fits_audio_budget(self):
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi",
                              "-i", "anullsrc=r=16k:cl=stereo", "-t", "1805", "-b:a", "32k",
                              "-f", "mp3", "pipe:1"], check=True, timeout=25, capture_output=True).stdout
        packet = worker.inspect_media(1, 30 * 60, raw)
        size, = struct.unpack(">I", packet[:4])
        header = json.loads(packet[4:4+size])
        self.assertEqual(header["seconds"], 1800)
        self.assertLessEqual(header["audio"], 8 * worker.MIB)
        self.assertAlmostEqual(header["audio"] / (32 * 125), 1800, delta=1)

    def test_larger_time_and_frames(self):
        packet = worker.inspect_media(1, 21 * 60, (self.root/"long.mp3").read_bytes())
        size, = struct.unpack(">I", packet[:4])
        header = json.loads(packet[4:4+size])
        self.assertGreater(header["seconds"], 20 * 60)
        self.assertFalse(header["clipped"])
        self.assertLessEqual(header["audio"], 8 * worker.MIB)
        with patch.object(worker, "VIDEO_SAMPLES", 31):
            packet = worker.inspect_media(1, 60, (self.root/"long.webm").read_bytes())
        size, = struct.unpack(">I", packet[:4])
        meta = json.loads(packet[4:4+size])
        images = packet[4+size:]
        self.assertEqual(len(meta["times"]), 31)
        self.assertEqual(len(meta["sheets"]), 6)
        self.assertGreater(meta["times"][-1], 33)
        self.assertTrue(images)

    def test_invalid(self):
        for data in [b"#EXTM3U", b"<html>", b"ffconcat version 1.0", b""]:
            self.assertRaises(ValueError,worker.inspect_media,1,3,data)
        self.assertRaises(ValueError, worker.inspect_media, 1, 0, b"RIFF")
        self.assertRaises(ValueError,worker.inspect_media,4,1,b"unsupported")


class MediaErrors(unittest.TestCase):
    def assert_error(self, packet, reason):
        self.assertEqual(struct.unpack(">I",packet[:4])[0],len(packet)-4)
        self.assertEqual(json.loads(packet[4:]),dict(error=reason))

    def test_safe_error_types(self):
        for exc,reason in [(TimeoutError("private"),"timeout"),
                           (subprocess.TimeoutExpired("sensitive",1),"timeout"),
                           (worker.MediaTooLarge("data"),"size"),
                           (subprocess.CalledProcessError(1,"hidden"),"format"),
                           (PermissionError("forbidden"),"unavailable")]:
            with patch.object(worker,"inspect_media",side_effect=exc):
                self.assert_error(worker.media_response(1,30,b"testing"),reason)
        self.assert_error(worker.media_response(1,30,b"broken media"),"format")
        with patch.object(worker,"MEDIA_BYTES",4):
            self.assert_error(worker.media_response(1,20,b"oversized"),"size")


class Segments(unittest.TestCase):
    def api(self, tracks, seconds=843):
        return [json.dumps(dict(code=0,data=dict(pages=[dict(cid=8,page=1)]))),
                json.dumps(dict(code=0,data=dict(timelength=seconds*1000,dash=dict(video=tracks))))]

    def test_smaller_stream_wins(self):
        page=link("www.bilibili.com","/video/BV"+"b"*10)
        large=dict(baseUrl=link("a.bilivideo.com"),bandwidth=540*1000,codecs="avc1",height=360)
        small=dict(baseUrl=link("b.bilivideo.com"),bandwidth=285*1000,codecs="hvc1",height=360)
        with patch.object(worker,"public_get",side_effect=self.api([large,small])+[b"v"]) as get:
            self.assertEqual(worker.bili_media(page),(b"v",None,False))
            self.assertEqual(get.call_args.args[0],small["baseUrl"])

    def test_retry_on_actual_size_only(self):
        page=link("www.bilibili.com","/video/BV"+"a"*10)
        tracks=[dict(baseUrl=link(f"{x}.bilivideo.com"),bandwidth=x) for x in (1,2)]
        with patch.object(worker,"public_get",side_effect=self.api(tracks)+[worker.MediaTooLarge(),b"v"]) as get:
            self.assertEqual(worker.bili_media(page)[0],b"v")
            self.assertEqual(get.call_args.args[0],tracks[1]["baseUrl"])
        with patch.object(worker,"public_get",side_effect=self.api(tracks)+[worker.MediaTooLarge()]*2):
            self.assertRaises(worker.MediaTooLarge,worker.bili_media,page)
        with patch.object(worker,"public_get",side_effect=self.api(tracks)+[TimeoutError()]):
            self.assertRaises(TimeoutError,worker.bili_media,page)

    def index(self, version=0):
        offsets=struct.pack(">QQ" if version else ">II",0,0)
        refs=b"".join(struct.pack(">III",size,10,0) for size in (12,17,20))
        payload=struct.pack(">III",version<<24,1,1)+offsets+struct.pack(">HH",0,3)+refs
        return struct.pack(">I4s",8+len(payload),b"sidx")+payload

    def test_only_complete_segments(self):
        for version in (0,1):
            index=self.index(version)
            start=16
            offset=len(index)+start
            track=dict(baseUrl=link("a.bilivideo.com"),SegmentBase=dict(indexRange=f"{start}-{offset-1}"))
            self.assertEqual(worker.segment_end(index,start,10,1024),offset+12)
            self.assertRaises(worker.MediaTooLarge,worker.segment_end,index,start,11,offset+12)
            with patch.object(worker,"public_get",side_effect=[bytes(start)+index,bytes(29)]) as get:
                raw=worker.bili_track(track,"page",1024,11)
                self.assertEqual(len(raw),offset+29)
                self.assertEqual([c.kwargs["span"] for c in get.call_args_list],[(0,offset),(offset,offset+29)])

    def test_corrupt_or_nested_index(self):
        good=self.index()
        nested=bytearray(good)
        nested[32]=128
        for bad in [good[:-1],bytes(16),nested,good[:16]+bytes(4)+good[20:]]:
            self.assertRaises(worker.NoRange,worker.segment_end,bad,5,12,1024)

    def test_validate_ranges(self):
        rows=[(socket.AF_INET6,socket.SOCK_STREAM,0,"",("2606:4700:4700::1111",443,0,0))]
        res=Mock(status=206,length=8)
        res.read.return_value=bytes(8)
        with (patch("socket.getaddrinfo",return_value=rows),patch("socket.socket"),
              patch("ssl.create_default_context"),patch("http.client.HTTPSConnection") as conn):
            conn.return_value.getresponse.return_value.__enter__.return_value=res
            for extent in ("bytes 0-7/99","bytes 1-8/99"):
                res.getheader.side_effect=lambda k,d=None: extent if k=="Content-Range" else d
                if extent.startswith("bytes 0"):
                    self.assertEqual(worker.public_get(link(),12,span=(0,8)),bytes(8))
                    self.assertEqual(conn.return_value.request.call_args.kwargs["headers"]["Range"],"bytes=0-7")
                else:
                    self.assertRaises(worker.NoRange,worker.public_get,link(),12,span=(0,8))
            res.status=200
            self.assertRaises(worker.NoRange,worker.public_get,link(),12,span=(0,8))
            self.assertRaises(worker.MediaTooLarge,worker.public_get,link(),12,span=(0,13))


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixtures":
        make_files(sys.argv[2])
    else:
        unittest.main()
