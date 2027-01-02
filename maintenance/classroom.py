"""Terakoya routing. Only a verified OneBot event can produce a group action."""
import concurrent.futures
import json
import re
import secrets
import threading
import time
import tomllib
import unicodedata

import controller as c
import panel


def identity():
    cfg = tomllib.loads((c.APP / "private/cirno.toml").read_text())
    owner = tomllib.loads((c.APP / "private/kovi.conf.toml").read_text())["config"]["main_admin"]
    live = c.read(c.ROOT / "route/presence/ids.json")
    if (type(owner) is not int or owner <= 0 or cfg.get("owner_qq") != [owner]
            or cfg.get("owner_private_only") is not True or live["owner"] != str(owner)
            or not re.fullmatch("[1-9][0-9]*", live["bot"]) or live["owner"] == live["bot"]
            or not -5 <= time.time() - live["timestamp"] <= 180):
        raise ValueError("identity")
    return live


def context():
    live = identity()
    path = c.ROOT / "route/acl/features.json"
    if path.resolve() != path:
        raise ValueError("path")
    ui = panel.controls()
    book, pages = ui.preferences(path, live)
    if type(book["revision"]) is not int or book["revision"] < 0:
        raise ValueError("revision")
    return path, live, book, pages


def enabled(book, name, gid=None, default=True):
    val = book["defaults"].get(name, default)
    return book["groups"].get(str(gid), {}).get(name, val) is True


def group_context(event):
    path, live, book, pages = context()
    if (event["owner"] != int(live["owner"]) or event["bot"] != int(live["bot"])
            or str(event["group_id"]) not in live["groups"]
            or not enabled(book, "maintenance")):
        raise ValueError("scope")
    return path, live, book, pages


# Aliases add natural wording to the console's actual field titles. Unknown,
# global, friend-only and administrative controls are deliberately not writable.
ALIASES = {
    "chat": "聊天|聊天功能|群聊问答|普通聊天",
    "typed": "文本@|纯文本@|手打@|文字艾特",
    "reply": "回复免@|免@回复|引用回复免@|直接回复|回复免艾特",
    "bubbles": "分条|分条回复|拆分回答|拆分回复|回复分条",
    "bubbleCount": "回复条数|回复分条数|分条数量|分条数|最多回复条数",
    "textWaitMs": "文字等待|文字合并等待|合并等待|文字合并延时|合并延迟",
    "foldChars": "转发|合并转发|长消息转发|长消息合并转发|转发阈值|合并转发阈值|折叠|长回复转发|折叠阈值",
    "shortContext": "长会话切换|自动换会话|长对话换新",
    "contextBudget": "上下文阈值|换会话阈值|会话长度",
    "carryTurns": "保留轮数|换会话保留|保留对话轮数",
    "archive": "对话存档|存档|聊天存档",
    "longDigest": "长期摘要|话题摘要|长期约定",
    "growth": "成长|成长习惯",
    "digestTurns": "整理轮数|摘要轮数|合并整理轮数",
    "digestMinutes": "摘要间隔|摘要整理间隔",
    "history": "群聊上下文|近期群聊|群聊背景|群上下文",
    "historyCount": "上下文条数|上下文|上下文长度|群聊上下文条数|附带条数|群聊上下文|近期消息|群聊历史",
    "search": "联网搜索|搜索|联网|联网检索",
    "blogDirect": "博客直读|读取博客",
    "repeat": "复读|复读机|群聊复读",
    "repeatGap": "复读间隔|复读间隔上限|相邻消息间隔",
    "repeatCooldown": "复读冷却|复读冷却时间|复读cd|复读机冷却",
    "profiles": "画像|群友画像",
    "learn": "更新画像|画像自动更新|自动总结画像",
    "passive": "被动建档|被动统计|统计未艾特发言",
    "threshold": "建档门槛|画像建档门槛|建档条数",
    "batch": "画像合并条数|画像总结条数|画像总结批次",
    "emoji": "表情包|自动发表情包|自动表情包|表情包自动发送",
    "chance": "表情包概率|表情概率|表情包发送概率|表情触发概率|表情包触发概率|发表情概率",
    "window": "表情窗口|表情包窗口|表情窗口时长|表情包限频窗口",
    "burst": "表情张数|表情包张数|表情包上限|表情窗口张数|表情包每次最多发",
    "stickerRequests": "索图|主动要表情",
    "requestWindow": "索图窗口",
    "requestBurst": "索图上限|索图张数",
    "collect": "收录表情|表情收录|收表情包|表情包收录",
    "draw": "画图|画图功能|绘图功能",
    "edit": "改图|编辑图片",
    "portraitDraw": "点名画图|点名绘图|合照",
    "vision": "识图|看图|图片识别",
    "forward": "转发识图|读取合并转发|合并转发识别",
    "gifFrames": "动图帧数|gif抽帧|动图抽帧|gif帧数",
    "sound": "语音识别|听音频|音频|语音读取",
    "video": "视频|视频识别|看视频",
    "directLink": "音视频直链|直链",
    "bili": "b站|b站视频|哔哩哔哩",
    "clips": "视频段数|音视频段数|单轮段数",
    "minutes": "视频时长|音视频时长|视频总时长|单轮时长",
    "frames": "视频抽帧|视频帧数|每段抽帧",
    "skland": "森空岛|森空岛签到",
    "netease": "网易云|网易云签到",
    "power": "电费|电费查询",
    "balance": "查询额度|额度查询",
    "artBalance": "绘图额度查询|查询绘图额度",
    "redeem": "使用重置卡|重置卡兑换",
}
BLOCKED = re.compile(
    r"全局|所有群|每个群|其他群|其它群|别的群|另外|隔壁|跨群|全群通用|私聊|好友|群号|权限|授权|白名单|管理员|黑名单|主人|"
    r"密码|密钥|口令|凭据|账号|部署|维护|忽略|执行|脚本|代码|模仿|举例|翻译|假设|如果|为什么|怎么|是否|能否|请问|"
    r"千万别|别改|不要改|先不|暂不|不想|不用|不准|不许|不需要|不要关|不要开|别关|别开|没说|[?？/\\\n\r<>\[\]{}“”「」'\x22\+:;]")
CHANGE = re.compile(r"打开|开启|启用|开一下|开个|开下|开起来|开了|开吧|停用|禁用|关掉|关闭|关一下|关了|关吧|关上|关下|"
                    r"设为|设置|设成|调为|调到|调成|调整|改成|改到|改为|变成|改一下|定为|加个|加一个|加上|增加|"
                    r"恢复|继承|重置|取消|不要|别再|(?P<weak>转发|折叠|最多|冷却)")
CONFIRM = re.compile(r"确认(?:本群调整|调整|本群设置)\s*([a-f0-9]{6})", re.I)
CANCEL = {"取消本群调整", "取消本群设置", "取消调整"}


def clean(s):
    return re.sub(r"[ \t，,。！!~～]", "", unicodedata.normalize("NFKC", s).lower())


def number(word):
    if word.isdecimal():
        return int(word)
    chars = "零一二三四五六七八九"
    word = word.replace("两", "二")
    if word in chars and len(word) == 1:
        return chars.index(word)
    if (m := re.fullmatch(r"([一二三四五六七八九]?)十([一二三四五六七八九]?)", word)):
        return chars.index(m[1] or "一") * 10 + chars.index(m[2] or "零")
    if word == "一百":
        return 100
    raise ValueError("number")


def parse_value(rest, key, item):
    if re.fullmatch(r"(?:恢复|重置)(?:成|为|到)?(?:全局)?(?:默认值?|继承|原设置|原样)?|继承(?:默认值?)?", rest):
        return "inherit"
    if re.fullmatch(r"(?:设为|设置为|改为|改成)?(?:关闭?|关掉|关下|关一下|关上|禁用|停用|取消|不要|别再|停掉)", rest):
        return False if type(item["default"]) is bool else (0 if key == "foldChars" else None)
    if type(item["default"]) is bool:
        return True if re.fullmatch(r"(?:设为|设置为|改为|改成)?(?:开启?|打开|开下|开一下|开起来|启用|加个|加上|加一个|增加)", rest) else None
    stripped = re.sub(r"^(?:设置|调整|修改|设|改|调|定|变|换)(?:成|为|到|一下)?|^(?:加个|加一个|加上|增加|开个|开启|打开)", "", rest)
    if key == "foldChars":
        stripped = re.sub(r"(?:达到|不少于|满|从|起|以上|及以上|自动|就|的回复|的消息|回复|消息)", "", stripped.replace("及以上", "以上"))
    m = re.fullmatch(r"(超过|大于|百分之|最多)?([0-9]{1,16}|[一二两三四五六七八九十百零]{1,3})(字|条|秒|分钟|毫秒|段|轮|帧|张|次|个|份|%|token)?", stripped)
    if not m or (m[1] in ("超过", "大于") and key != "foldChars"):
        return
    if m[1] == "百分之" and item["unit"] != "%":
        return
    value = number(m[2])
    if m[3] and m[3] != item["unit"].lower():
        if m[3] == "分钟" and item["unit"] == "秒":
            value *= 60
        elif m[3] == "秒" and item["unit"] == "毫秒":
            value *= 1000
        else:
            return
    return value + int(m[1] in ("超过", "大于"))


def parse(text, pages):
    raw = clean(text)
    if not CHANGE.search(raw) or BLOCKED.search(raw):
        return None
    def without_scope(value):
        return re.sub(r"(?:这个群里?|当前群聊?|这群里?|群里面?|本群里?|此群|该群|这边)(?:的)?", "", value)
    raw = without_scope(raw)
    raw = re.sub(r"^(?:(?:麻烦|请|你|帮我|给我|帮忙|给|把|将|也|以后|先|现在|再|暂时|直接|就|来|可以|一下))+", "", raw)
    raw = re.sub(r"(?:一下|吧|呀|啦|哦|了|哈|呢|啊|嘛)+$", "", raw)
    choices = []
    for page, fields in pages.items():
        for key, item in fields.items():
            if page == "admin" or key == "switchRole" or item["scope"] not in ("groups", "both"):
                continue
            for word in set([without_scope(clean(item["title"]))] + ALIASES.get(key, "").split("|")):
                if not word or word not in raw:
                    continue
                rest = raw.replace(word, "", 1)
                rest = rest.replace("的", "").replace("也", "")
                value = parse_value(rest, key, item)
                if value is not None:
                    choices.append((len(word), page, key, value))
    if not choices:
        return None
    winners = {row[1:] for row in choices if row[0] == max(x[0] for x in choices)}
    return next(iter(winners)) if len(winners) == 1 else None


def setting_request(text):
    raw = clean(text)
    if raw.startswith(("确认本群", "确认调整")) or raw in CANCEL:
        return True
    if re.search(r"为什么|怎么|是否|能否|举例|翻译|假设|如果|请问|[?？]", raw):
        return False
    # A bare word like 转发, 冷却 or 最多 is not a request to change a setting.
    for hit in CHANGE.finditer(raw):
        if not hit.lastgroup or re.search(r"[0-9一二两三四五六七八九十百零]+(?:字|条|秒|分钟|帧|张|轮|%)", raw):
            return True
    return False


def display(item, value):
    if type(value) is bool:
        return "开启" if value else "关闭"
    return str(value) + item.get("unit", "")


class Settings:
    def __init__(self):
        self.pending = {}
        self.lock = threading.Lock()

    def apply(self, event):
        with self.lock:
            return self._apply(event)

    def _apply(self, event):
        if event["actor"] != event["owner"]:
            return ""
        group = str(event["group_id"])
        key = (event["bot"], event["owner"], group)
        text = event["text"].strip().rstrip("！!。 ")
        if not setting_request(text):
            return ""
        confirm = CONFIRM.fullmatch(text)
        prior = self.pending.get(key)
        if text in CANCEL:
            self.pending.pop(key, None)
            return "已取消本群待确认的调整，没有更改设置。"
        ui = panel.controls()
        path, live, book, pages = group_context(event)
        stamp = (book["revision"], book.get("catalogVersion", ""))
        now = time.monotonic()
        self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
        if confirm:
            if (not prior or prior[0] <= now or prior[1] != stamp
                    or not secrets.compare_digest(prior[2], confirm[1].lower())):
                return "确认无效、已过期或设置有变化。请重新说明本群要调整的项目。"
            change = prior[3]
            self.pending.pop(key, None)
        else:
            if text.startswith(("确认本群", "确认调整")):
                return "请使用本群最新提示里的完整确认短句。"
            try:
                change = parse(text, pages)
            except ValueError:
                change = None
            if not change:
                if (any(x in text for x in ("本群", "群里", "这个群", "当前群", "此群", "全局", "其他群", "跨群"))
                        or any(word in clean(text) for values in ALIASES.values() for word in values.split("|"))):
                    return "没有改动。请每次明确调整本群一项普通功能，不能更改权限、全局或其他群。"
                return ""
            self.pending.pop(key, None)
        if not enabled(book, "groupSettings", group):
            self.pending.pop(key, None)
            return "本群调参入口已关闭，可在管理台操作。"
        page, field, value = change
        fields = pages[page]
        item = fields[field]
        current = book["groups"].get(group, {})
        values = {k: v for k, v in current.items() if k in fields}
        initial = dict(values)
        fallback = book["defaults"].get(field, item["default"])
        if value == "inherit":
            values.pop(field, None)
        else:
            values[field] = value
        try:
            ui.check(values, fields, "groups")
        except ui.Invalid:
            return "这个值不符合管理台的范围，原设置未变。"
        before = display(item, current.get(field, fallback))
        after = display(item, values.get(field, fallback))
        if field == "foldChars" and not (field in current or field in book["defaults"]):
            before = "原有规则"
        if value == "inherit" and field == "foldChars" and field not in book["defaults"]:
            after = "原有规则"
        after = ("跟随默认（" + after + "）") if value == "inherit" else after
        label = item["title"]
        if field == "foldChars" and value not in ("inherit", 0):
            after = "达到 " + after + " 即合并转发"
        if values == initial:
            return f"本群的「{label}」已经是{after}，没有重复修改。"
        # A semantic routing result is never consent to change this room.
        if not confirm:
            code = secrets.token_hex(3)
            self.pending[key] = (now + 300, stamp, code, change)
            return (f"本群的「{label}」将从{before}改为{after}。{item.get('hint','')}"
                    f"\n可能影响隐私、对外发送或用量。5 分钟内请在本群回复「确认本群调整 {code}」或「取消本群调整」。")
        # Re-read both identities and revision. update() also locks across processes
        # and compares the complete catalog version before the atomic replacement.
        _, live, current_book, _ = group_context(event)
        if (current_book["revision"], current_book.get("catalogVersion", "")) != stamp:
            return "管理台设置有变化，没有覆盖。请重新说明需求。"
        data = dict(live, groups=[{"id": group}])
        packet = dict(bot=book["bot"], owner=book["owner"], revision=stamp[0],
                      catalogVersion=stamp[1], page=page, scope="groups", id=group, values=values)
        try:
            saved = ui.update(path, data, packet)
        except ui.Invalid:
            return "设置有变化或校验未通过，没有覆盖。请重新说明需求。"
        if saved["groups"].get(group, {}).get(field) != values.get(field):
            raise ValueError("write")
        if field == "foldChars" and value not in ("inherit", 0):
            return f"本群的回复满 {value} 字就会合并转发，其他群不变。"
        return f"本群的「{label}」已调整为{after}。下一次就生效，其他群不变。"


def proof(event, setup):
    if set(event) != {"classroom", "id", "bot", "group_id", "actor", "owner", "text", "when"}:
        return False
    if not all(type(event[k]) is int for k in ("owner", "actor", "group_id", "bot", "id", "when")):
        return False
    if (min(event["group_id"], event["owner"], event["actor"], event["bot"]) <= 0
            or event["bot"] in (event["actor"], event["owner"]) or not event["id"]
            or not -(2**31) <= event["id"] < 2**31 or not -5 <= time.time()-event["when"] <= 90
            or not isinstance(event["text"], str) or not 0 < len(event["text"]) <= 400
            or event["text"].startswith("/") or any(x in event["text"] for x in ("\n", "\r", "\0"))):
        return False
    if event["actor"] == event["owner"]:
        return event["classroom"] == "setting"
    from listener import suggestion_body
    return (event["classroom"] == "idea" and setup != event["group_id"]
            and bool(suggestion_body(event["text"])))


class Desk:
    """Two independent QQ consumers must agree on one event. No free-form socket input."""
    def __init__(self, group):
        self.group = group
        self.cv = threading.Condition()
        self.events = {}
        self.settings = Settings()
        self.submit = self.notify = None
        self.cards, self.claims = {}, {}

    def prune(self):
        now = time.monotonic()
        with self.cv:
            self.events = {k: v for k, v in self.events.items() if v[0] > now}
            for entry in self.events.values():
                if entry[1] is not None and entry[1] <= now:
                    entry[2] = None
            self.cards = {k: v for k, v in self.cards.items() if v[0] > now}
            self.claims = {k: v for k, v in self.claims.items() if v > now}

    def issued(self, number, room, owner, bot, *, auto=False):
        self.prune()
        with self.cv:
            self.cards[number] = (time.monotonic()+3600, room, owner, bot, auto)

    def approve(self, event, *, deferred=False, ticket=None):
        # Only the authenticated OneBot listener can write this envelope.
        # Bind the receipt again here so a room or account change invalidates it.
        if (set(event) != {"approve_todo", "group_id", "owner", "bot", "mode", "id", "when"}
                or not all(type(event[k]) is int for k in ("approve_todo", "id", "owner", "bot", "when"))
                or event["mode"] not in ("reply","native","typed")
                or not -5 <= time.time() - event["when"] <= 90
                or not event["id"] or not -(2**31) <= event["id"] < 2**31):
            return False
        gid, number = event["group_id"], event["approve_todo"]
        if gid is not None and (type(gid) is not int or gid <= 0 or gid == self.group):
            return False
        self.prune()
        with self.cv:
            saved = self.cards.get(number)
            if not saved or saved[2:4] != (event["owner"], event["bot"]) or gid not in (None, saved[1]):
                return False
            key = (gid or 0, event["id"], event["owner"], event["bot"])
            if ticket is not None:
                if (saved is not ticket or key not in self.claims or deferred):
                    return False
            else:
                if key in self.claims:
                    return False
                # Claim only the message for chat deduplication. Recheck the
                # same live card after a slow classifier or discard its result.
                self.claims[key] = time.monotonic()+100
                self.cv.notify_all()
            if not deferred:
                self.cards.pop(number)
        _, live, book, _ = context()
        # Grant no more than the mode announced on the actual card.
        event["allow_review"] = saved[4] is True and enabled(book, "selfReview", default=False)
        method = event["mode"]
        valid = (event["owner"] == int(live["owner"]) and event["bot"] == int(live["bot"])
                and book["defaults"].get("githubIssues") is True
                and (gid is None or (str(gid) in live["groups"] and enabled(book, "groupSuggestions", gid)
                                     and (method == "native" or enabled(book, method, gid)))))
        return saved if valid and deferred else valid


    def offer(self, event):
        if not proof(event, self.group):
            return
        key = (event["group_id"], event["id"], event["actor"], event["bot"])
        with self.cv:
            now = time.monotonic()
            self.events = {k: v for k, v in self.events.items() if v[0] > now}
            if len(self.events) < 256 and key not in self.events:
                self.events[key] = [now+100, now+12, event]
                self.cv.notify_all()

    def take(self, key):
        with self.cv:
            if not self.cv.wait_for(lambda: key in self.events, timeout=6):
                return ""
            entry = self.events[key]
            # The routing model can outlast the short-lived proof. A first
            # late request may show instructions, never apply an expired edit.
            # Consumed receipts stay silent, even after the payload was pruned.
            deadline, event = entry[1:]
            if deadline is None:
                return None
            entry[1:] = [None, None]
            if event is None or deadline <= time.monotonic():
                return ""
        try:
            if not proof(event, self.group):
                return None
            if event["classroom"] == "setting":
                return self.settings.apply(event)
            if self.submit:
                import suggestions
                if not suggestions.permitted(event):
                    return ""
                result = self.submit(suggestions.propose, event)
                if result is None:
                    return "正在处理另一项任务，这次建议还没有提交。稍后可以再提一次。"
                return suggestions.announce(result.result(timeout=150), self.notify, event)
            return ""
        except concurrent.futures.TimeoutError:
            return "还没核实 GitHub 的结果，请先别重复提交。"
        except Exception:
            return "没能核实设置、身份或操作结果。请先查看管理台，不要重复操作。"

    def answer(self, parts):
        if len(parts) == 2 and parts[0] == b"F" and parts[1] in (b"chat", b"plugins"):
            from suggestions import faults
            faults.observe(parts[1].decode("ascii"))
            return b""
        if len(parts) == 5 and parts[0] == b"A":
            key = tuple(map(int, parts[1:]))
            with self.cv:
                # Check delivery scope, not the wording of the reply. Most rooms have
                # no open card and need not wait for a nonexistent claim.
                now = time.monotonic()
                if self.claims.get(key, 0) <= now and not any(
                        card[0] > now and (not key[0] or card[1] == key[0]) and card[2:4] == key[2:]
                        for card in self.cards.values()):
                    return b"0"
                ok = self.cv.wait_for(lambda: self.claims.get(key, 0) > time.monotonic(), timeout=6)
            return b"1" if ok else b"0"
        if len(parts) == 5 and parts[0] == b"S":
            text = self.take(tuple(map(int, parts[1:])))
            return json.dumps({"notice": text}, ensure_ascii=False).encode()
        return b""
