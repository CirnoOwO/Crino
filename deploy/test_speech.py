"""Run only in an isolated plugin container with a disposable /ipc directory."""
import asyncio
import io
from pathlib import Path
import resource
import statistics
import sys
import time
import types
import wave


async def serve():
    sys.path.insert(0, "/runtime")
    sys.modules["bridge"] = types.SimpleNamespace(CONFIG={}, OWNER="dummy", OUTBOX=asyncio.Queue(), Plain=str)
    sys.modules["plugins"] = types.SimpleNamespace(Plugins=None)
    import server
    async with await asyncio.start_unix_server(
            lambda r,w: server.serve(None,r,w), path="/ipc/test.sock"):
        for _ in range(900):
            if Path("/ipc/stop").exists():
                break
            await asyncio.sleep(.1)


def articulation():
    import cirno_speech as engine
    import numpy as np
    import pysilk
    for text, expected in [("嗯",1), ("嗯嗯",2), ("吃一口",2), ("可爱",2), ("等等我",1),
                            ("啊啊啊",3), ("冰淇淋",1), ("快快快",1), ("我把湖面冻成溜冰场啦",1)]:
        block, count, _ = engine.phrases(text)[0]
        runs = list(engine.runs(block))
        assert len(runs) == expected and count == len(text) and "".join(runs) == "".join(block)
        pcm = io.BytesIO()
        pysilk.decode(io.BytesIO(engine.synthesize(text)), pcm, 24000)
        x = np.frombuffer(pcm.getvalue(), "<i2").astype(float)
        assert np.isfinite(x).all() and np.std(x) > 100, text
        if text == "嗯嗯":
            # Require two pronounced sections with a quiet pocket in between.
            frames = x.reshape(-1,240)
            loud = np.flatnonzero(np.std(frames, axis=1) > 500)
            assert len(loud) > 10 and np.max(np.diff(loud)) >= 3
    print("PASS syllable boundaries and decoded SILK energy")


def languages():
    import cirno_speech as engine
    import numpy as np
    import pysilk
    from unittest.mock import patch

    def reading(text):
        return "".join("".join(n["pron"] for n in part.nodes)
                       if isinstance(part, engine.Japanese) else "".join(part)
                       for part, _, _ in engine.phrases(text)).replace("’", "")

    for text, expected in (
        ("こんにちは、世界！", "コンニチワセカイ"),
        ("三回も飛ぶよ！", "サンカイモトブヨ"),
        ("チルノは最強だよ", "チルノワサイキョーダヨ"),
        ("もう4回だよ", "モーヨンカイダヨ"),
        ("はろー", "ハロー"), ("ﾊﾛｰ", "ハロー"),
        ("Hello world!", "ハローワールド"),
        ("Ｈｅｌｌｏ Cirno", "ハローチルノ"),
        ("Thank you!", "サンキュー"),
        ("Cirno’s snowman", "チルノズスノーマン"),
        ("Hello from Tokyo!", "ハローフロムトーキョー"),
        ("Wi-Fi", "ワイファイ"),
        ("Kawaii!", "カワイー"),
        ("琪露诺です！", "チルノデス"),
        ("AIとChatGPT", "エーアイトチャットジーピーティー"),
        ("Let's go!", "レッツゴー"),
        ("你好，チルノ！", "ニーハオチルノ"),
        ("来点ice cream吧！", "ライディェンアイスクリームバー"),
    ):
        assert reading(text) == expected, (text, reading(text))
    assert reading("今天天气真好，おはよう！") == reading("今天天气真好") + reading("おはよう！")
    assert reading("大家好！こんにちは") == reading("大家好") + reading("こんにちは")
    with patch.object(engine, "articulate", side_effect=AssertionError("partial audio")):
        for index, text in enumerate(("안녕하세요", "こんにちは 안녕", "Hello мир", "Привет", "Bonjour le monde",
                     "Guten Tag", "Hola amigos", "こんにちは。ไม่มี", "مرحبا", "你好 café",
                     "안녕 Hello", "le chat", "yo soy", "Buenos dias", "ich liebe dich", "Merci beaucoup",
                     "大家好！qzxxunknown", "Ｃｏｏｋｉｅ", "ＨＴＴＰＳ：／／example.invalid")):
            try:
                engine.synthesize(text)
            except engine.NotForSpeech:
                pass
            except AssertionError as exc:
                raise AssertionError(f"partial audio in test {index}") from exc
            else:
                raise AssertionError("expected whole-utterance rejection")
    print("PASS offline pronunciation and no partial speech", flush=True)
    for label, text in (
        ("ja", "チルノは元気だよ！三回も飛ぶよ！"),
        ("mixed", "Good morning! 今日も元気に、Let's go!"),
        ("english", "Hello, world! I am Cirno, the strongest ice fairy!"),
        ("zh", "大妖精，你快看！我把湖面冻成溜冰场啦！"),
    ):
        start = time.perf_counter()
        buf = engine.synthesize(text)
        assert buf.startswith(b"\x02#!SILK_V3") and len(buf) <= 256*1024
        pcm = io.BytesIO()
        pysilk.decode(io.BytesIO(buf), pcm, 24000)
        x = np.frombuffer(pcm.getvalue(), "<i2").astype(float)
        assert np.isfinite(x).all() and 2.0 < len(x)/24000 < 20
        for section in np.array_split(x, 4):
            assert np.std(section) > 100
        with wave.open(f"/ipc/{label}.wav","wb") as f:
            f.setparams((1,2,24000,0,"NONE","NONE"))
            f.writeframes(pcm.getvalue())
        print("PASS",label,"decoded_sec",round(len(x)/24000,2),
              "synthesis_sec",round(time.perf_counter()-start,2), "peak_MiB",
              round(resource.getrusage(0).ru_maxrss/1024,1),flush=True)


def bench():
    start = time.perf_counter()
    import cirno_speech as engine
    import pysilk
    short = "大妖精，你快看！"
    demo = "大妖精，你快看！我把湖面冻成溜冰场啦！诶？你问我怎么停下来？快，快接住我呀！"
    for label, text, runs in [("cold", short, 1), ("short", short, 5), ("demo", demo, 3),
                              ("long", (demo*3)[:80], 2)]:
        times = []
        for i in range(runs):
            if label != "cold":
                start = time.perf_counter()
            buf = engine.synthesize(text)
            times.append(time.perf_counter()-start)
            pcm = io.BytesIO()
            pysilk.decode(io.BytesIO(buf), pcm, 24000)
            decoded = pcm.getvalue()
            assert len(decoded) > 960 and any(decoded)
            if label == "demo" and i == 0:
                with wave.open("/ipc/preview.wav","wb") as f:
                    f.setparams((1,2,24000,0,"NONE","NONE"))
                    f.writeframes(decoded)
        duration = len(decoded)/48000
        print(label,len(text),"sec",duration,"bytes",len(buf),"times",*[round(t,3) for t in times],
              "median",round(statistics.median(times),3),"peak_MiB",round(resource.getrusage(0).ru_maxrss/1024,1),flush=True)


if __name__ == "__main__":
    if "--serve" in sys.argv:
        asyncio.run(serve())
    elif "--articulation" in sys.argv:
        articulation()
    elif "--languages" in sys.argv:
        languages()
    else:
        bench()
