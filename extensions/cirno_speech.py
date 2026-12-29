"""Offline Cirno speech. Adapted HTS Voice Mei (MMDAgent Project Team,
Nagoya Institute of Technology, CC BY 3.0), with kana and WORLD processing.
The host serializes synthesis; keep the engine local and never log the input.
"""
from dataclasses import dataclass
from functools import lru_cache
import io
import re
import unicodedata
import numpy as np
import pyworld as pw
import pyopenjtalk as jt
import pysilk
from pypinyin import lazy_pinyin

# Each row is a Pinyin initial, followed by final:kana pairs.
TABLE = """
_ a:アー ai:アイ an:アン ang:アン ao:アオ e:ウー ei:エー en:エン eng:オン er:アル o:オー ou:オウ
b a:バー ai:バイ an:バン ang:バン ao:バオ ei:ベイ en:ベン eng:ボン i:ビー ian:ビェン iao:ビャオ ie:ビェ in:ビン ing:ビン o:ボー u:ブー
p a:パー ai:パイ an:パン ang:パン ao:パオ ei:ペイ en:ペン eng:ポン i:ピー ian:ピェン iao:ピャオ ie:ピェ in:ピン ing:ピン o:ポー ou:ポウ u:プー
m a:マー ai:マイ an:マン ang:マン ao:マオ e:マ ei:メイ en:メン eng:モン i:ミー ian:ミェン iao:ミャオ ie:ミェ in:ミン ing:ミン iu:ミウ o:モー ou:モウ u:ムー
f a:ファー an:ファン ang:ファン ei:フェイ en:フェン eng:フォン o:フォー ou:フォウ u:フー
d a:ダー ai:ダイ an:ダン ang:ダン ao:ダオ e:ダ ei:デイ en:デン eng:ドン i:ディー ia:ディア ian:ディェン iao:ディアオ ie:ディエ ing:ディン iu:ディウ ong:ドン ou:ドウ u:ドゥー uan:ドゥアン ui:ドゥイ un:ドゥン uo:ドゥオ
t a:ター ai:タイ an:タン ang:タン ao:タオ e:タ eng:トン i:ティー ian:ティェン iao:ティアオ ie:ティエ ing:ティン ong:トン ou:トウ u:トゥー uan:トゥアン ui:トゥイ un:トゥン uo:トゥオ
n a:ナー ai:ナイ an:ナン ang:ナン ao:ナオ e:ナ ei:ネイ en:ネン eng:ノン i:ニー ia:ニャ ian:ニェン iang:ニャン iao:ニャオ ie:ニェ in:ニン ing:ニン iu:ニウ ong:ノン ou:ノウ u:ヌー uan:ヌアン un:ヌン uo:ヌオ v:ニュー ve:ニュエ ue:ニュエ
l a:ラー ai:ライ an:ラン ang:ラン ao:ラオ e:ラ ei:レイ en:レン eng:ロン i:リー ia:リャ ian:リェン iang:リャン iao:リャオ ie:リェ in:リン ing:リン iu:リウ o:ロ ong:ロン ou:ロウ u:ルー uan:ルアン un:ルン uo:ルオ v:リュ ve:リュエ ue:リュエ
g a:ガー ai:ガイ an:ガン ang:ガン ao:ガオ e:ガ ei:ゲイ en:ゲン eng:ゴン ong:ゴン ou:ゴウ u:グー ua:グァ uai:グァイ uan:グァン uang:グァン ui:グイ un:グン uo:グオ
k a:カー ai:カイ an:カン ang:カン ao:カオ e:カ ei:ケイ en:ケン eng:コン ong:コン ou:コウ u:クー ua:クァ uai:クァイ uan:クァン uang:クァン ui:クイ un:クン uo:クオ
h a:ハー ai:ハイ an:ハン ang:ハン ao:ハオ e:ハ ei:ヘイ en:ヘン eng:ホン ong:ホン ou:ホウ u:フー ua:ホワ uai:ホワイ uan:ホワン uang:ホワン ui:ホイ un:フン uo:フオ
j i:ジー ia:ジャ ian:ジェン iang:ジャン iao:ジャオ ie:ジェ in:ジン ing:ジン iong:ジョン iu:ジウ u:ジュー uan:ジュエン ue:ジュエ un:ジュン
q i:チー ia:チャ ian:チェン iang:チャン iao:チャオ ie:チェ in:チン ing:チン iong:チョン iu:チウ u:チュー uan:チュエン ue:チュエ un:チュン
x i:シー ia:シャー ian:シェン iang:シャン iao:シアオ ie:シェ in:シン ing:シン iong:ション iu:シウ u:シュー uan:シュエン ue:シュエ un:シュン
zh a:ジャ ai:ジャイ an:ジャン ang:ジャン ao:ジャオ e:ジャ ei:ジェイ en:ジェン eng:ジョン i:ジー ong:ジョン ou:ジョウ u:ジュ ua:ジュア uai:ジュアイ uan:ジュアン uang:ジュアン ui:ジュイ un:ジュン uo:ジュオ
ch a:チャ ai:チャイ an:チャン ang:チャン ao:チャオ e:チャ en:チェン eng:チェン i:チー ong:チョン ou:チョウ u:チュー ua:チュア uai:チュアイ uan:チュアン uang:チュアン ui:チュイ un:チュン uo:チュオ
sh a:シャ ai:シャイ an:シャン ang:シャン ao:シャオ e:シャ ei:シェイ en:シェン eng:ション i:シー ou:ショウ u:シュー ua:シュア uai:シュアイ uan:シュアン uang:シュアン ui:シュイ un:シュン uo:シュオ
r an:ラン ang:ラン ao:ラオ e:ラ en:レン eng:ロン i:リー ong:ロン ou:ロウ u:ルー uan:ルアン ui:ルイ un:ルン uo:ルオ
z a:ザー ai:ザイ an:ザン ang:ザン ao:ザオ e:ザ ei:ゼイ en:ツェン eng:ゾン i:ズー ong:ゾン ou:ゾウ u:ズー uan:ズアン ui:ズイ un:ズン uo:ズオ
c a:ツァ ai:ツァイ an:ツァン ang:ツァン ao:ツァオ e:ツァ en:ツェン eng:ツォン i:ツー ong:ツォン ou:ツォウ u:ツー uan:ツアン ui:ツイ un:ツン uo:ツオ
s a:サー ai:サイ an:サン ang:サン ao:サオ e:サ en:セン eng:ソン i:スー ong:ソン ou:ソウ u:スー uan:スアン ui:スイ un:スン uo:スオ
y a:ヤー an:イェン ang:ヤン ao:ヤオ e:イェ i:イー in:イン ing:イン o:ヨー ong:ヨン ou:ヨウ u:ユー uan:ユエン ue:ユエ un:ユン
w a:ワー ai:ワイ an:ワン ang:ワン ei:ウェイ en:ウェン eng:ウォン o:ウォ u:ウー
"""
KANA = {"m":"ムー","n":"ウン","ng":"ウン","hm":"フム","hng":"フン","yo":"ヨー",
        "dia":"ディア","rua":"ルア","fiao":"フィアオ"}
for row in TABLE.strip().splitlines():
    initial, *pairs = row.split()
    for pair in pairs:
        final, kana = pair.split(":")
        KANA[initial.lstrip("_")+final] = kana

# Keep a voiced nucleus in short particles and distinguish 等 (deng) from 冻 (dong).
KANA.update(deng="デン", de="ダァ", le="ラァ", ge="ガァ", me="マァ", ne="ナァ")

LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz",
    "エー ビー シー ディー イー エフ ジー エイチ アイ ジェイ ケイ エル エム エヌ オー ピー キュー アール エス ティー ユー ブイ ダブリュー エックス ワイ ゼット".split(), strict=True))
DIGITS = str.maketrans("0123456789", "零一二三四五六七八九")


class NotForSpeech(ValueError):
    """Skip the whole utterance. Do not read a fragment or log the input."""


HAN = "一-鿿々〇〆"
KANA_CHARS = "ぁ-ゖゝゞァ-ヺヽヾ"
READABLE = HAN + KANA_CHARS + "ーA-Za-z0-9"
CLAUSE = re.compile(rf"([{READABLE}]+(?:[ '-]+[{READABLE}]+)*)([^{READABLE}]*)")
LATIN = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)*")
KATAKANA = re.compile("[ァ-ヴー]+")
HAS_KANA = re.compile(rf"[{KANA_CHARS}]").search
HAS_HAN = re.compile(rf"[{HAN}]").search
# Names, interjections and conventional readings which generic loanword
# dictionaries miss. Pronounce words, spell out genuine initialisms only.
NAMES = {
    "cirno": "チルノ", "keine": "ケイネ", "gensokyo": "ゲンソウキョウ",
    "touhou": "トウホウ", "chatgpt": "チャットジーピーティー", "openai": "オープンエーアイ",
    "github": "ギットハブ", "youtube": "ユーチューブ", "bilibili": "ビリビリ",
    "minecraft": "マインクラフト", "wifi": "ワイファイ", "ok": "オーケー", "tokyo": "トウキョウ",
    "kawaii": "カワイイ", "konnichiwa": "コンニチワ", "baka": "バカ", "bakabaka": "バカバカ",
}
READINGS = {
    "i": "アイ", "a": "ア", "so": "ソー", "to": "トゥー", "love": "ラブ",
    "everyone": "エブリワン", "everybody": "エブリバディ", "strongest": "ストロンゲスト",
    "strong": "ストロング", "snow": "スノー", "game": "ゲーム", "over": "オーバー",
    "birthday": "バースデー", "coffee": "コーヒー", "strawberry": "ストロベリー",
    "snowman": "スノーマン", "gamer": "ゲーマー", "cake": "ケーキ", "see": "シー",
    "i'm": "アイム", "let's": "レッツ", "you're": "ユア", "it's": "イッツ",
    "don't": "ドント", "can't": "キャント", "bye": "バイ", "hey": "ヘイ",
}
INITIALS = frozenset("ai api cpu css dna gpu gpt html it pc pdf qq qr tts ui usb vr".split())
# Some short foreign greetings are also listed as names or loanwords.
OTHER = frozenset(
    "bonjour bonsoir hola gracias merci ciao adios guten danke salut hallo obrigado "
    "buongiorno namaste salve amore aloha".split())


@lru_cache(maxsize=1)
def _loanwords():
    from sudachipy import dictionary
    return dictionary.Dictionary().tokenizer()


def english_word(word):
    import alkana
    key = word.lower()
    if key in OTHER:
        raise NotForSpeech()
    if key in NAMES:
        return NAMES[key]
    if key in INITIALS and (key != "it" or word == "IT"):
        return "".join(LETTERS[c] for c in key)
    if key in READINGS:
        return READINGS[key]
    if key.endswith("'s") and len(key) > 2:
        stem = english_word(word[:-2])
        return stem + ("ズ" if stem[-1] in "アイウエオーノン" else "ス")
    reading = alkana.get_kana(key)
    if reading and KATAKANA.fullmatch(reading):
        return reading
    # Only a whole dictionary entry counts. Unknown Latin text must never
    # become a long stream of letter names.
    tokens = _loanwords().tokenize(word)
    if len(tokens) == 1 and not tokens[0].is_oov():
        reading = tokens[0].reading_form()
        if KATAKANA.fullmatch(reading):
            return reading
    if len(key) == 1 or (word.isupper() and len(key) <= 4 and not re.search("[aeiou']", key)):
        return "".join(LETTERS[c] for c in key)
    raise NotForSpeech()


def english_readings(text):
    words = LATIN.findall(text)
    if not words:
        return {}
    readings = {word: english_word(word) for word in dict.fromkeys(words)}
    # An English-to-kana dictionary also contains e.g. French names. For
    # phrases, reject strong contrary language evidence before synthesis.
    context = [w.lower() for w in words if w.lower() not in NAMES and w.lower() not in INITIALS]
    if len(context) > 1:
        from py3langid import rank
        phrase = " ".join(context)
        scores = rank(phrase)
        if (scores[0][1] - dict(scores)["en"] > 6
                or re.match(r"(?:le|les|la|je|yo soy|tu es|ich bin)\b", phrase)):
            raise NotForSpeech()
    return readings


@dataclass
class Japanese:
    nodes: list


def japanese_blocks(text):
    # Analyse the original phrase first: particles, counters, vowel length
    # and pitch accents depend on neighbouring words. Split only for DSP.
    nodes, count = [], 0
    for node in jt.run_frontend(text, use_vanilla=True):
        size = node["mora_size"]
        if size <= 0 or not re.fullmatch("[ァ-ヴー’]+", node["pron"]):
            raise NotForSpeech()
        if nodes and (count + size > 32 or (count >= 20 and not node["chain_flag"])):
            yield Japanese(nodes), count
            nodes, count = [], 0
        if size > 48:
            raise ValueError("phrase too long")
        nodes.append(node)
        count += size
    if not nodes:
        raise NotForSpeech()
    yield Japanese(nodes), count


def chinese_blocks(text):
    syllables = []
    for unit in re.findall(rf"[{HAN}]+|[ァ-ヴー]+", text.translate(DIGITS)):
        if KATAKANA.fullmatch(unit):
            syllables.append(unit)
            continue
        for py in lazy_pinyin(unit):
            if py not in KANA:
                raise ValueError("unknown reading")
            syllables.append(KANA[py])
    block = []
    for unit in syllables:
        if block and (len(block) == 14 or sum(map(len, block)) + len(unit) > 40):
            yield block, len(block)
            block = []
        block.append(unit)
    if block:
        yield block, len(block)


def read_clause(words, readings, japanese_context):
    spoken = LATIN.sub(lambda m: readings[m[0]], words).replace("-", " ").replace("'", " ")
    spoken = spoken.replace("サンク ユー", "サンキュー")
    # Do not turn a Chinese clause into Japanese just because it includes
    # converted English. A Japanese sentence may have bare kanji after a comma.
    if HAS_KANA(words) or (LATIN.search(words) and not HAS_HAN(words)):
        return list(japanese_blocks(spoken.replace("琪露诺", "チルノ")))
    if japanese_context and not re.search("[你吗呢们这咱说请听读语呀啊啦吧]", words):
        try:
            return list(japanese_blocks(spoken.replace("琪露诺", "チルノ")))
        except NotForSpeech:
            # No kana here: simplified Han unsupported by the Japanese
            # dictionary is still readable by the original Chinese engine.
            pass
    return list(chinese_blocks(spoken))


def phrases(text):
    if not isinstance(text, str) or not 1 <= len(text) <= 80:
        raise ValueError("length")
    text = unicodedata.normalize("NFKC", text).replace("’", "'")
    if (any((ch.isalpha() or ch.isdecimal()) and not re.fullmatch(rf"[{READABLE}]", ch)
            for ch in text) or re.search(r"[\u0300-\u036f]", text)):
        raise NotForSpeech()
    if ("@" in text or sum(ch.isdecimal() for ch in text) >= 6
            or re.search(r"(?i)https?:|www\.|[a-z]\.[a-z]|password|secret|token|bearer|cookie|sk-", text)):
        raise NotForSpeech()
    text = re.sub(r"(?i)(?<![a-z])wi-fi(?![a-z])", "WiFi", text)
    readings = english_readings(text)
    parts = []
    total = 0
    for sentence in re.findall(r"[^。.!?]+[。.!?]*", text):
        japanese_context = bool(HAS_KANA(sentence))
        for words, marks in CLAUSE.findall(sentence):
            chunks = read_clause(words, readings, japanese_context)
            for i, (block, n) in enumerate(chunks):
                total += n if isinstance(block, Japanese) else sum(map(len, block))
                parts.append((block, n, marks if i == len(chunks)-1 else ""))
    if not parts or len(parts)>20 or total>200:
        raise ValueError("phrase count")
    return parts


def pitch(x):
    f,t=pw.dio(x,24000,f0_floor=98,f0_ceil=680,frame_period=5.0)
    return pw.stonemask(x,f,t,24000),t

def vocal(x,h,fall,speed):
    f,t=pitch(x)
    sp=pw.cheaptrick(x,f,t,24000)
    ap=pw.d4c(x,f,t,24000)
    hz=np.linspace(0,12000,sp.shape[1])
    src=np.interp(hz,[0,500,1100,1850,3400,4600,6000,9500,12000],[0,482,990,1600,2850,3910,5510,9100,12000])
    v=f>0
    sp[v]=np.exp([np.interp(src,hz,np.log(row+1e-15)) for row in sp[v]])
    if not v.any(): return x
    last=t[v][-1]
    tilt=np.clip((t-last+.185)/.185,0,1)
    target=h+12*t/last+.31*(np.clip(f,175,435)-290)-fall*tilt*tilt*(3-2*tilt)
    target+=21*np.sin(np.pi*t/last)**2
    f[v]=target[v]
    eq=np.interp(hz,[0,220,330,480,565,760,950,1500,2500,3350,4050,4650,5080,6100,7300,9800,12000],[-18,-4,5,7,7,-1,-3,-6,-7,-5,-4,3,1,-4,-8,-14,-18])
    sp*=10**(eq/10)
    sp[~v]*=10**(np.interp(hz,[0,1400,2800,4400,6700,9700],[0,2,3,-1,3,1])/10)
    sp[~v]*=.86
    baseband=np.exp(-0.5*((hz[None,:]-f[v,None])/150)**2)
    sp[v]+=baseband*np.mean(sp[v,:145],axis=1)[:,None]*.72
    ap[v]=np.maximum(ap[v],np.interp(hz,[0,1000,3000,5500,9000,12000],[.018,.04,.115,.32,.66,1]))
    y=pw.synthesize(f,sp,ap,24000,frame_period=5/speed)
    y*=0.115/max(np.std(y), 1e-6)
    y[:160]*=np.linspace(0,1,160)
    y[-160:]*=np.linspace(1,0,160)
    return y

def level(y):
    energy=np.sqrt(np.convolve(y*y,np.hanning(1800)/900,'same')+0.0008)
    y=y*np.clip((.118/energy)**0.5,.43,2.1)
    return y*.86/max(np.max(np.abs(y)), 1e-6)


def runs(block):
    # Joint kana conversion can fuse adjacent vowel nuclei (吃一 -> ch i i i i).
    # Let OpenJTalk connect consonants, including repeats like 快快快.
    # Nasal endings already separate vowels except in repeats like 嗯嗯.
    start = 0
    for i in range(1,len(block)):
        prev, cur = block[i-1], block[i]
        if cur[0] in "アイウエオ" and (not prev.endswith("ン") or prev == cur):
            yield "".join(block[start:i])
            start = i
    yield "".join(block[start:])


def articulate(block, speed):
    """V3: join vowel runs with a 5 ms crossfade, then shape the whole phrase."""
    joined = np.empty(0)
    if isinstance(block, Japanese):
        audio = (jt.synthesize(jt.make_label(block.nodes), speed=speed),)
    else:
        if len(block) > 1 and len(set(block)) == 1:
            speed *= .91 if block[0] == "ウン" else .88
        elif len(block) >= 2 and block[0] == block[1]:
            speed = max(speed, .87)
        audio = (jt.tts(kana, speed=speed, use_vanilla=True) for kana in runs(block))
    for x, sr in audio:
        if sr != 48000:
            raise ValueError("unexpected sample rate")
        x = np.convolve(x,[.0625,.25,.375,.25,.0625],"same")[::2]/32768
        idx = np.flatnonzero(np.abs(x)>.001)
        if not idx.size:
            raise ValueError("silent")
        x = x[idx[0]:idx[-1]+1]
        if joined.size:
            overlap = min(24*5, joined.size, x.size)
            ramp = np.sin(np.linspace(0, np.pi/2, overlap))**2
            blend = joined[-overlap:]*(1-ramp) + x[:overlap]*ramp
            joined = np.concatenate((joined[:-overlap], blend, x[overlap:]))
        else:
            joined = x
    return np.pad(joined, (24*31, 24*37))


def render(text):
    parts = phrases(text)
    chunks = [np.zeros(1560)]
    for i,(block,n,mark) in enumerate(parts):
        if "?" in mark:
            h,fall,speed = (503,-25,.88) if n==1 else (491,-9,.90)
        elif i == len(parts)-1 and "!" in mark and n<=6:
            h,fall,speed = 514,60,.78
        elif n==1:
            h,fall,speed = 516,16,.89
        elif n<=4:
            h,fall,speed = (508,52,.92) if "!" in mark else (509,26,1.)
        else:
            h,fall,speed = 493,89,.92
        x = articulate(block,speed)
        chunks.append(vocal(x,h,fall,1))
        pause = 148 if any(c in mark for c in "。.!?") else 30
        if n==1 and "?" in mark:
            pause = 47
        chunks.append(np.zeros(24*pause))
    chunks.append(np.zeros(2400))
    y = level(np.concatenate(chunks))
    if not np.isfinite(y).all() or len(y)>24000*45 or np.max(np.abs(y)) < 0.01:
        raise ValueError("audio")
    return np.pad((y*32767).astype("<i2"),(0,-len(y)%480)).tobytes()


def synthesize(text):
    out = io.BytesIO()
    pysilk.encode(io.BytesIO(render(text)), out, 24000, 24000, tencent=True)
    data = out.getvalue()
    if not data.startswith(b"\x02#!SILK_V3"):
        raise ValueError("invalid SILK")
    return data
