"""Per-conversation feature preferences. These never grant chat or admin access."""
import json
import os
import tempfile


class Invalid(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def flag(title, hint="", scope="both"):
    return dict(title=title, hint=hint, scope=scope, default=True)


def number(title, unit, default, low, high, hint="", scope="both"):
    return dict(title=title, unit=unit, default=default, min=low, max=high, hint=hint, scope=scope)


# Scope limits are enforced on the server even when a client hides a field.
PAGES = {
    "chat": {
        "chat": flag("自然聊天", "关闭后不回答普通提问。独立插件和管理指令仍按各自的开关处理。"),
        "typed": flag("文字 @", "群里手打机器人名字也能唤起聊天，原生 @ 不受影响。", "groups"),
        "reply": flag("直接回复免 @", "只接受直接回复机器人的消息。引用群友时仍需 @。", "groups"),
        "bubbles": flag("日常回复分条", "只拆分适合的短对话，讲题、列表和代码保持完整。"),
        "bubbleCount": number("最多回复", "条", 3, 1, 3),
    },
    "history": {
        "history": flag("读取近期群聊", "仅在普通群提问时附上同群经过过滤的近期文字。", "groups"),
        "historyCount": number("最多附带", "条", 20, 1, 20, "修改后使用新聊天会话，旧记录不删除。", "groups"),
    },
    "search": {
        "search": flag("聊天联网检索", "允许聊天模型搜索和读取公开网页。音视频直链、维护检索另行处理。"),
    },
    "voiceTab": {
        "switchRole": flag("允许群内切换人格", "仅机器人管理员可操作，管理台始终可切换。", "groups"),
    },
    "repeat": {
        "repeat": flag("自动复读", "连续两位不同成员发送同一句安全纯文字后跟读一次。", "groups"),
        "repeatGap": number("相邻消息间隔上限", "秒", 300, 1, 600, scope="groups"),
        "repeatCooldown": number("每群冷却", "秒", 10, 1, 3600, scope="groups"),
    },
    "portraits": {
        "profiles": flag("人物画像", "关闭后不采集、不自动总结，也不向聊天或绘图提供画像。保留已有资料，管理台仍可管理。"),
        "learn": flag("自动更新画像", "关闭后仅使用已有画像。"),
        "passive": flag("统计未 @ 的有效文字", "关闭后只从直接与机器人聊天的内容更新。", "groups"),
        "threshold": number("七天内建档门槛", "条", 20, 1, 80, "直接聊天仍可首次建档。", "groups"),
        "batch": number("合并总结条数", "条", 25, 1, 32, "低频发言仍会在等待一小时后合并总结。"),
    },
    "stickersTab": {
        "emoji": flag("自动发表情", "只在琪露诺人格的日常聊天中抽取，慧音不发。"),
        "chance": number("触发概率", "%", 25, 0, 100, "抽中且匹配成功才会发送。"),
        "window": number("滚动时间窗口", "秒", 60, 1, 3600),
        "burst": number("窗口内最多发送", "张", 2, 1, 10, "每个群、每个私聊分别限频。"),
        "collect": flag("QQ 添加表情", "仅管理员可提交，图片会同步至公开博客。管理台仍可管理图库。"),
    },
    "drawing": {
        "draw": flag("绘图", "关闭后停止接收本会话的新订单。已有订单仍可查进度和取消。"),
        "edit": flag("允许改图", "可使用本轮或同一会话引用的原图。"),
        "portraitDraw": flag("点名绘图与合照", "仅依据本群成员的匿名特征构图。", "groups"),
        "queue": number("全局最多等待", "单", 10, 0, 10, "不含正在生成的一单。每人仍限一单，调低不清空旧队列。", "global"),
        "priority": flag("管理员优先排队", "只影响新入队的管理员订单，正在生成的订单不会中断。", "global"),
    },
    "vision": {
        "vision": flag("聊天识图", "控制普通聊天对图片的读取。改图、收表情由各自的开关控制。"),
        "forward": flag("展开合并转发", "包含嵌套转发的文字与图片。"),
        "gifFrames": number("动图最多抽取", "帧", 12, 1, 12, "填 1 只看首帧。"),
    },
    "media": {
        "sound": flag("语音与音频文件", "处理直接发送或同会话引用的语音、音频文件。"),
        "video": flag("视频文件", "包含本轮视频和同会话引用的视频及原声。"),
        "directLink": flag("公开音视频直链", "访问公开媒体地址，沿用原有网络和大小限制。"),
        "bili": flag("哔哩哔哩视频", "含公开链接、短链和分享卡片。"),
        "clips": number("单轮最多读取", "段", 2, 1, 2),
        "minutes": number("单轮合计时长", "分钟", 20, 1, 20, "按发送顺序使用。超出时会说明实际读取范围。"),
        "frames": number("每段视频抽帧", "帧", 24, 1, 24),
    },
    "skland": {"skland": flag("森空岛指令", "只控制指令，不改变绑定、定时任务和报告。")},
    "netease": {"netease": flag("网易云指令", "只控制指令，不改变绑定、定时任务和报告。")},
    "power": {"power": flag("电费指令", "只控制指令，不改变绑定、定时采集和低余额提醒。")},
    "usage": {
        "balance": flag("QQ 查询额度", "只允许成员查看自己的剩余额度及卡数。"),
        "artBalance": flag("QQ 查询绘图额度", "控制成员查询自己今日绘图余额的入口，不影响画图时的限额检查。"),
        "redeem": flag("QQ 使用重置卡", "只控制兑换入口，关闭不影响已持有的卡片。"),
        "cardNotice": flag("发卡时通知", "好友只私聊，非好友只在已核对的共同群通知。", "global"),
    },
    "admin": {
        "friendNotice": flag("好友申请通知", "关闭后不再私发新申请，未处理的旧申请仍可在有效期内处理。", "global"),
        "restart": flag("QQ 重启指令", "仅限原有管理员。关闭后不影响宿主机管理。", "global"),
        "maintenance": flag("QQ 维护入口", "同时控制设置群与管理员私聊。关闭后请在网页工作台发起、补充和确认，已有任务不中止。", "global"),
    },
}

# Only changes to the context or tool boundary rotate a model conversation.
ISOLATE = {"history", "historyCount", "profiles", "search", "forward", "vision",
           "sound", "video", "bili", "directLink"}


def fields():
    return {k: v for page in PAGES.values() for k, v in page.items()}


def check(items, schema, scope):
    if not isinstance(items, dict):
        raise Invalid("无效的设置格式")
    for key, value in items.items():
        field = schema.get(key)
        if not field or scope != "global" and field["scope"] not in ("both", scope):
            raise Invalid("此设置不适用于所选范围")
        if type(value) is not type(field["default"]):
            raise Invalid("请填写有效的开关或整数")
        if type(value) is int and not field["min"] <= value <= field["max"]:
            raise Invalid("请检查数值范围")


def read(path, data):
    if not path.exists():
        return dict(version=1, revision=0, bot=data["bot"], owner=data["owner"], defaults={},
                    groups={}, friends={}, epochs=dict(groups={}, friends={}))
    try:
        book = json.loads(path.read_bytes())
        if (book["version"] != 1 or type(book["revision"]) is not int
                or book["bot"] != data["bot"] or book["owner"] != data["owner"]):
            raise Invalid("机器人身份或配置版本已变化，请先核对", 409)
        schema = fields()
        check(book["defaults"], schema, "global")
        for scope in ("groups", "friends"):
            for row in book[scope].values():
                check(row, schema, scope)
            if not isinstance(book["epochs"][scope], dict):
                raise ValueError
        return book
    except (ValueError, TypeError, AttributeError, KeyError, OSError) as exc:
        raise Invalid("设置文件不可用，未覆盖原文件", 503) from exc


def write(path, book):
    raw = json.dumps(book, separators=(",", ":")).encode()
    if len(raw) > 1024 * 1024:
        raise Invalid("单独设置过多，请先清理不再使用的规则")
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = type(path)(f.name)
        try:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def update(path, data, body):
    book = read(path, data)
    if (body.get("bot") != book["bot"] or body.get("owner") != book["owner"]
            or type(body.get("revision")) is not int or body["revision"] != book["revision"]):
        raise Invalid("设置已更新，请重新加载后再修改", 409)
    if set(body) != {"bot", "owner", "revision", "scope", "id", "page", "values"}:
        raise Invalid("请求字段不完整")
    page, scope, target = (body[k] for k in ("page", "scope", "id"))
    if not isinstance(page, str) or page not in PAGES or scope not in ("global", "groups", "friends"):
        raise Invalid("请选择有效功能和范围")
    if not isinstance(target, str):
        raise Invalid("请选择有效对象")
    if scope == "global":
        if target:
            raise Invalid("全局设置不指定对象")
        old = book["defaults"]
    else:
        if target not in {r["id"] for r in data[scope]} and not (
                body["values"] == {} and target in book[scope]):
            raise Invalid("只能为当前好友或群聊设置，请刷新名单", 403)
        old = book[scope].get(target, {})
    schema, values = PAGES[page], body["values"]
    check(values, schema, scope)
    after = {k: v for k, v in old.items() if k not in schema}
    after.update(values)
    if old == after:
        return book
    book["revision"] += 1
    if scope == "global":
        book["defaults"] = after
    elif after:
        book[scope][target] = after
    else:
        book[scope].pop(target, None)
    if any(old.get(k) != after.get(k) for k in ISOLATE):
        if scope == "global":
            book["epochs"]["global"] = book["revision"]
        else:
            book["epochs"][scope][target] = book["revision"]
    write(path, book)
    return book
