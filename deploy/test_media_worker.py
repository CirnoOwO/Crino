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
    ff("-f","lavfi","-i","anullsrc=r=16k:cl=mono","-t","605","-b:a","32k","long.mp3")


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
                   b"sound", b"frames"]
        with patch.object(worker,"public_get",side_effect=answers) as get:
            self.assertEqual(worker.bili_media(link("b23.tv","/abc")), (b"frames",b"sound"))
            self.assertIn("cid=7", get.call_args_list[2].args[0])
            self.assertNotIn("tracking",str(get.call_args_list))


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

    def test_invalid(self):
        for data in [b"#EXTM3U", b"<html>", b"ffconcat version 1.0", b""]:
            self.assertRaises(ValueError,worker.inspect_media,1,3,data)
        self.assertRaises(ValueError,worker.inspect_media,1,601,b"RIFF")
        self.assertRaises(ValueError,worker.inspect_media,4,1,b"unsupported")


if __name__=="__main__":
    if len(sys.argv)==3 and sys.argv[1]=="--fixtures":
        make_files(sys.argv[2])
    else:
        unittest.main()
