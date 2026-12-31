"""Only this small container sees OneBot. No Docker socket or code checkout."""
import asyncio
import hashlib
import json
import re
import secrets
import time
import tomllib
from pathlib import Path


def allowed_group(path):
    if path.is_file():
        group = tomllib.loads(path.read_text()).get("group_id")
        if type(group) is int and group > 0:
            return group
    return None


PUBLIC_NAMES = ("琪露诺", "Cirno", "9", "⑨", "上白泽慧音", "慧音", "Keine")


def aliases(policy):
    names = set(PUBLIC_NAMES)
    extra = policy.get("text_aliases", [])
    if isinstance(extra, list):
        names.update(s for s in extra if isinstance(s, str) and 1 <= len(s) <= 40
                     and s == s.strip() and not any(x in s for x in ("@", "＠", "\n", "\r")))
    return sorted(names, key=len, reverse=True)


def strip_mention(text, names):
    if text.startswith(("@", "＠")):
        for name in names:
            prefix = text[1:1+len(name)]
            if prefix == name or (name in ("Cirno","Keine") and prefix.isascii() and prefix.lower() == name.lower()):
                rest = text[1+len(name):]
                if not rest or rest[0].isspace() or rest[0] in "，,：:/":
                    return re.sub(r"^[\s，,：:]+", "", rest)
    return None


def consent_note(text):
    """Only an explicit, delimited 同意 can carry an owner note."""
    match = re.fullmatch(r"同意(?:[\s，,。！!：:；;、]+(.*))?", text.strip(), re.S)
    return (match[1] or "").strip() if match else None


def deploy_code(text):
    match = re.fullmatch(r"确认部署\s*([0-9a-fA-F]{10})", text.strip().rstrip("。！!？? "))
    return match[1].lower() if match else None


ASK_AGAIN = "请说明希望修改的功能，重新确认方案后再开工。"
QUESTION_END = "\n补充后我会先向你确认方案。"
PLAN_PREFIX = "我打算这样改：\n"
ADVICE_PREFIX = "我建议这样改：\n"
MISSING_REPLY = "没有收到引用，未开工。请直接回复这条方案。\n"
STALE_REPLY = "原引用无法核对，未开工。请直接回复这条方案。\n"


# Keep reference checks and deployment codes in their original, canonical
# format. Only the final QQ boundary knows about the two presentation styles.
GEAR = "⚙ "
OPEN_RENEW = ("续期不限时", "不限时续期", "续期无限期", "无限期续期", "续期，不限时", "续期，无限期",
              "续期，不限时维护", "续期 不限时", "同意续期不限时", "/维护 续期不限时")
RENEW = ("续期", "维护续期", "续期维护", "同意续期", "续期60分钟", "续期 60 分钟", "/维护 续期") + OPEN_RENEW
def control_phrase(text):
    """Shape only. Only receipts determine which short messages are eligible."""
    return (isinstance(text,str) and 1 < len(text) <= 80 and text.isprintable()
            and not text.startswith(("/", "确认部署","补充：","补充:"))
            and all("\u3400"<=ch<="\u9fff" or ch in " ，,。！!、；;～~：:？?「」『』“”‘’" for ch in text))


CARD_START = re.compile(r"(?:同意|同意开工|开始维护)(?:[，, ]*(不限时|无限期))?[！!。]*")
QUESTION_TAILS = ("\n你补充一下吧，咱整理好方案，先给你过目再动手！",
                  "\n请再补充一下。老师会先把方案交给你确认，再开始修改。")
REVISED = "上个候选已作废，需重新测试。\n"
HEADINGS = (
    (PLAN_PREFIX, "咱打算这么改，看看合不合你心意！\n", "老师把修改方案整理好了，请你过目。\n"),
    (ADVICE_PREFIX, "咱想到个办法，你看这样行不行？\n", "老师建议这样处理。\n"),
    ("等待确认方案\n", "咱还在等你拍板呢！\n", "这份方案还在等你确认，老师先不动手。\n"),
    (MISSING_REPLY, "咱只收到了文字，还没开工哦！点这条消息的「回复」，再跟咱说一遍吧。\n",
     "老师没收到引用，尚未开工。请点这条消息的「回复」，再说一遍。\n"),
    (STALE_REPLY, "刚才那条引用咱没核对上，还没开工。点这条消息的「回复」，再跟咱说一遍吧！\n",
     "老师无法核实刚才的引用，尚未开工。请点这条消息的「回复」，再确认一次。\n"),
    ("已收到，Codex 正在隔离副本中准备修改。", "收到啦！咱让 Codex 在隔离副本里准备修改啦！",
     "收到。老师已安排 Codex 在隔离副本中准备修改。"),
    ("已继续维护。", "咱接着上次的进度继续维护啦！", "老师已从上次的进度继续维护。"),
    ("正在离线测试 ", "咱在做离线测试啦！\n", "老师正在离线测试以下文件。\n"),
    ("维护进度 · ", "咱做到这一步啦！\n", "老师把维护进度列在这里。\n"),
    (REVISED, "上个候选作废啦，咱得重新测试。\n", "上个候选已作废，老师会重新测试。\n"),
)
# The workbench keeps the full acknowledgement. Only its exact QQ rendering
# is one line; later progress and diagnostics still carry their details.
LESSON_START = "寺子屋上课 · 已收到，Codex 正在隔离副本中准备修改。通过测试与独立复核后自动部署。"
LESSON_GREETINGS = ("咱去寺子屋上课啦！功课检查过关，回来再跟你报结果。",
                    "老师带这份作业回寺子屋核对，检查完再告诉你结果。")
OPEN_GREETINGS = ("咱去寺子屋上课啦！这次不限时，功课过关再跟你报结果。",
                  "老师带这份作业回寺子屋了。这次不限时，核对完再告诉你结果。")

# Preserve the whole payload for candidates, diffs, status and diagnostics.
DETAILS = (
    (("维护续期 · ",), "咱还在努力呢，能再给咱一小时吗？", "老师还需要一些时间，请确认是否再给一小时。"),
    (("已续期 ",), "收到啦，咱接着做！", "时间已延长，老师会继续核对。"),
    (("GitHub 待确认",), "咱准备好啦，先看看目标和内容，对了再点头哦！", "老师整理好了，请核对目标和内容后再确认。"),
    (("Issue 已创建。",), "办好啦，咱带你去看看！", "已经办妥，老师把结果放在下面。"),
    (("候选 ", "人设来源 GitHub main "), "咱把候选准备好啦，你先核对，可还没上线哦！", "老师已整理好候选，请先核对差异，再决定是否部署。"),
    (("差异 ",), "咱把这页改动抄来啦！", "请看老师列出的这一页差异。"),
    (("寺子屋自审通过",), "功课检查过关，咱要带着新本事回来啦！", "老师已独立复核完毕，现在核验上线结果。"),
    (("寺子屋待办",), "咱给你带来一道新课题，看看要不要做呀？", "老师整理了一项待办，请看看是否安排。"),
    (("建议已登记",), "咱把这条建议记下来啦！", "老师已将这条建议登记在案。"),
    (("寺子屋上课",), *LESSON_GREETINGS),
    (("寺子屋复核",), "这份作业咱还拿不准，得请你过目啦。", "这份作业需要你再核对一次。"),
    (("已确认 ",), "收到确认啦，咱现在就检查部署！", "老师收到部署确认了，接下来核对运行情况。"),
    (("正在合并", "已合并"), "补充的地方咱记下啦！", "老师已记下补充要求。"),
    (("部署成功",), "咱检查过啦，新版本已经跑起来了！", "老师已核实新版本上线，下面是检查结果。"),
    (("GitHub ", "正在核对本仓库"), "咱来核对仓库这边的情况！", "老师来说明仓库的核对情况。"),
    (("已取消", "维护已取消"), "好，咱停下啦。", "好的，老师已停下这项操作。"),
    (("当前没有", "当前会话没有", "没有待确认"), "咱翻过记录啦。", "老师核对过当前记录了。"),
    (("正在处理维护", "正在生成修改"), "咱还在忙这件事呢！", "老师还在跟进这项任务。"),
    (("方案已过期", "确认码无效", "未能核对", "引用的不是"), "等等，咱得再核对一下！", "先别急，老师需要核对这一步。"),
)
LINES = {
    LESSON_START: LESSON_GREETINGS,
    LESSON_START + "本次不限时。": OPEN_GREETINGS,
    "已取消方案，没有开始修改。": ("好，咱把方案撤掉啦，还没动手！", "老师已取消这份方案，尚未开始修改。"),
    "正在处理维护任务，请等待结果。其他操作未执行。": ("咱还在维护呢，别的操作没执行，等咱忙完吧！", "老师还在处理维护任务。其他操作未执行，请稍候。"),
    "QQ 维护入口已关闭，请在管理台的维护工作台操作。": ("QQ 维护入口关着呢，去管理台的维护工作台找咱吧！", "QQ 维护入口已关闭，请到管理台的维护工作台找老师。"),
    "方案已过期，未开始修改。请重新提出需求。": ("这份方案过期啦，咱还没动手。再跟咱说一遍需求吧！", "方案已过期，老师尚未开始修改。请重新说明需求。"),
    "请在原会话中确认维护方案。": ("回刚才讨论的会话找咱确认方案吧！", "请回到原会话，和老师确认维护方案。"),
    "当前没有暂停的维护任务。": ("咱查过啦，现在没有暂停的维护任务。", "老师查过了，目前没有暂停的维护任务。"),
    "暂时无法判断维护需求，请稍后重试。没有开始修改。": ("咱还没弄清要改什么，暂时没动手。等会儿再跟咱说一次吧！", "老师暂时无法判断维护需求，尚未开始修改。请稍后重试。"),
    "未能核对当前私聊方案，未开始修改。请发「维护状态」后直接引用最新的 ⚙ 方案。": (
        "咱没对上这份方案，还没动手哦！发「维护状态」，再回复咱最新的 ⚙ 方案吧。",
        "老师没有核对到当前方案，尚未开始修改。请发「维护状态」，再回复最新的 ⚙ 方案。"),
    ASK_AGAIN: (
        "咱还没弄清要学什么新本事。用自己的话说一遍吧，咱先拟好方案给你看！",
        "请说说希望修改的功能。老师会先整理方案，等你确认后再动手。"),
    "当前方案已保留，未开始修改。": (
        "咱先把方案留着啦，等你说定了再动手！",
        "老师会保留这份方案，等你明确要开始时再动手。"),
    "还需补充具体需求。": ("咱还想知道具体要改什么。", "老师还需要了解具体需求。"),
}


def maintenance_notice(text, teacher):
    """Decorate a QQ message exactly once. Never rewrite an embedded plan or diff."""
    if not text or text.startswith(GEAR):
        return text
    idx = int(teacher)
    if text.startswith(REVISED):
        return GEAR + HEADINGS[-1][idx + 1] + maintenance_notice(text[len(REVISED):], teacher).removeprefix(GEAR)
    if text.startswith("琪露诺 · 管理员维护\n"):
        title = ("咱的维护指令都在这里啦！", "老师整理了管理员维护指令，请按需使用。")[idx]
        return GEAR + title + "\n" + text.split("\n", 1)[1]
    if text in LINES:
        return GEAR + LINES[text][idx]
    for original, cirno, keine in HEADINGS:
        if text.startswith(original):
            return GEAR + (cirno, keine)[idx] + text[len(original):]
    for starts, cirno, keine in DETAILS:
        if text.startswith(starts):
            return GEAR + (cirno, keine)[idx] + "\n" + text
    if text.endswith(QUESTION_END):
        return GEAR + text.removesuffix(QUESTION_END) + QUESTION_TAILS[idx]
    if "，已暂停（已运行 " in text:
        lead = ("咱先停在这一步啦。", "老师先把进度保留在这里。")
    elif any(word in text for word in ("失败", "无法", "未完成", "中断", "受阻", "超时", "错误", "拦截")):
        lead = ("这一步有点不对劲，咱把原因写在下面啦。", "这一步遇到了问题，老师把情况列在下面。")
    else:
        lead = ("咱提醒你一下哦！", "老师提醒你留意这一点。")
    return GEAR + lead[idx] + "\n" + text


def notice_frame(body):
    """Select only constants. The variable middle stays on this side of the model."""
    plain = body.removeprefix(GEAR)
    for idx in (0, 1):
        # A plan or clarification must remain byte-for-byte quotable, including
        # material that looks like another notice or like a model instruction.
        revised = HEADINGS[-1][idx + 1]
        prefix = revised if plain.startswith(revised) else ""
        part = plain.removeprefix(prefix)
        for original, cirno, keine in HEADINGS[:-1]:
            head = (cirno, keine)[idx]
            if part.startswith(head):
                if original in (PLAN_PREFIX, ADVICE_PREFIX, "等待确认方案\n"):
                    return "请对方先看下面的修改方案，等对方确认再动手", prefix + head, ""
                if original in (MISSING_REPLY, STALE_REPLY):
                    return "尚未开工，请直接回复下面的方案重新确认", prefix + head, ""
                if original in ("正在离线测试 ", "维护进度 · "):
                    return ("正在离线测试，下面是文件" if original.startswith("正在") else "请看下面的维护进度"), prefix + head, ""
                return "简短引出维护状态", "", ""
        for starts, cirno, keine in DETAILS:
            head = (cirno, keine)[idx] + "\n"
            if part.startswith(head) and part[len(head):].startswith(starts):
                if starts[0] == "寺子屋待办":
                    # One visible announcement in this room, whether the
                    # listener ultimately mentions the owner or posts a summary.
                    return "请看看下面这条建议的情况，不替对方决定是否开工", prefix + head, ""
                return (cirno, keine)[idx], prefix + head, ""
        if part.endswith(QUESTION_TAILS[idx]):
            return "还需要补充信息，先问清楚再把方案交给对方确认，不开工", prefix, QUESTION_TAILS[idx]
        # These short messages have no variable payload. Keep the exact
        # wording as the fallback and require the appropriate state verb.
        for key, template in (
            ("已取消方案，没有开始修改。", "方案已取消，还没动手"),
            ("方案已过期，未开始修改。请重新提出需求。", "方案已过期，尚未动手，请重新说明需求"),
            ("请在原会话中确认维护方案。", "请回原会话确认方案"),
            ("当前没有暂停的维护任务。", "目前没有暂停的维护任务"),
            ("当前方案已保留，未开始修改。", "方案先保留，等你确认后才动手"),
            ("还需补充具体需求。", "请补充具体需求"),
        ):
            if plain == LINES[key][idx]:
                return template, LINES[key][idx], ""
        if plain == LINES[ASK_AGAIN][idx]:
            return "请对方说清楚想改什么，先拟方案再请对方确认", plain, ""
        if plain in (LESSON_GREETINGS[idx], OPEN_GREETINGS[idx]):
            return ("去寺子屋上课，检查完再汇报" + ("，本次不限时" if plain == OPEN_GREETINGS[idx] else "")), plain, ""
    # Only replace known, fixed introductory phrases. Never interpolate the
    # rest of a diagnostic, diff, confirmation, suggestion or plan.
    for lead, scene in (
        (("咱的维护指令都在这里啦！", "老师整理了管理员维护指令，请按需使用。"), "请看维护指令用法"),
        (("咱先停在这一步啦。", "老师先把进度保留在这里。"), "请看暂停时的维护进度"),
        (("这一步有点不对劲，咱把原因写在下面啦。", "这一步遇到了问题，老师把情况列在下面。"), "提醒这一步遇到了问题，请看具体情况"),
        (("咱提醒你一下哦！", "老师提醒你留意这一点。"), "请对方留意接下来的维护提示"),
    ):
        for item in lead:
            if plain.startswith(item + "\n"):
                return scene, item + "\n", ""
    return "请对方留意维护状态", "", ""


def styled_notice(body, phrase):
    """Decoration is incapable of changing a receipt, scope or protected payload."""
    if not isinstance(phrase, str) or not re.fullmatch(r"[\u3400-\u9fff，。！？、～：]{4,42}", phrase):
        return body
    _, head, tail = notice_frame(body)
    rest = body.removeprefix(GEAR).removeprefix(head).removesuffix(tail)
    for old in HEADINGS[-1][1:]:
        if head.startswith(old):
            rest = old + rest
    return GEAR + phrase + ("\n" + rest if rest else "")


def canonical_notice(text):
    # No generic stripping of arbitrary first lines. Only accept exact formats
    # emitted here, after validating that the original sender was this bot.
    if not text.startswith(GEAR):
        return text
    body = text[len(GEAR):]
    if body in LESSON_GREETINGS:
        return LESSON_START
    if body in OPEN_GREETINGS:
        return LESSON_START + "本次不限时。"
    for idx in (0, 1):
        revised = HEADINGS[-1][idx + 1]
        part = body.removeprefix(revised)
        for original, cirno, keine in HEADINGS[:-1]:
            prefix = (cirno, keine)[idx]
            if part.startswith(prefix):
                return original + part[len(prefix):]
        for starts, cirno, keine in DETAILS:
            lead = (cirno, keine)[idx] + "\n"
            if part.startswith(lead) and part[len(lead):].startswith(starts):
                return part[len(lead):]
        if part.endswith(QUESTION_TAILS[idx]):
            return part.removesuffix(QUESTION_TAILS[idx]) + QUESTION_END
        if "，已暂停（已运行 " in body:
            raw = body.partition("\n")[2]
            if raw and maintenance_notice(raw, bool(idx)) == text:
                return raw
    return text


def profile_command(text):
    simple=text.removeprefix("/9").strip().rstrip("。！!")
    return simple in {"查看画像","我的画像","查看我的画像","查看人物画像","删除画像","删除我的画像","删除人物画像","画像帮助"} or simple.startswith("更正画像")


def memory_command(text):
    # Match the local QQ commands before sending any text to intent classification.
    simple=text.rstrip("。！？!?")
    if simple in {"开启群共享记忆","打开群共享记忆","开启群记忆","关闭群共享记忆","关闭群记忆",
                  "群共享记忆状态","群记忆状态","查看群记忆","群记忆","查看群共享记忆",
                  "查看记忆","查看我的记忆","我的记忆","记忆列表","长期记忆","查看长期记忆","记忆帮助"}:
        return True
    if simple.startswith(("删除群记忆","忘记群记忆","删除个人记忆","删除记忆","忘记")):
        return True
    for prefix in ("群里记住","记住群约定","请帮我记住","帮我记住","请记住","记住"):
        if simple.startswith(prefix):
            rest=simple[len(prefix):]
            return not (rest.startswith(("了","吗")) or rest.endswith("吗") or text.endswith(("?","？")))
    return False


GITHUB = re.compile(r"/维护[ \t]+github(?:[ \t]+|\Z)", re.I | re.ASCII)


def github_message(event, parts, owner, bot):
    """Only the private friend ingress may construct this envelope. Never forward quote text."""
    if (event.get("message_type") != "private" or event.get("sub_type") != "friend"
            or event.get("group_id") is not None or event.get("anonymous") is not None
            or any(type(x) is not int or x <= 0 for x in (
                owner, bot, event["self_id"], event["user_id"], event["sender"]["user_id"]))):
        return
    quoted = None
    if parts[0].get("type") == "reply":
        data = parts[0].get("data")
        if not isinstance(data, dict):
            return
        value = data.get("id")
        if not re.fullmatch(r"-?[0-9]{1,10}", str(value)) or not -(2**31) <= int(value) < 2**31 or not int(value):
            return
        quoted = int(value)
        parts = parts[1:]
    if not parts or any(part.get("type") != "text" or not isinstance(part.get("data"), dict)
                        or not isinstance(part["data"].get("text"), str) for part in parts):
        return
    raw = "".join(part["data"]["text"] for part in parts).replace("\r\n", "\n").strip()
    match = GITHUB.match(raw)
    if match and len(raw) <= 1800:
        return dict(github=raw[match.end():].strip(), id=event["message_id"], when=event["time"],
                    owner=owner, bot=bot, reply_id=quoted)


def request(event, owner, bot, now, group=None, natural=False, names=PUBLIC_NAMES):
    if (event.get("post_type") != "message"
            or event.get("self_id") != bot or event.get("user_id") != owner or owner == bot
            or event.get("sender", {}).get("user_id") != owner
            or type(event.get("message_id")) is not int or type(event.get("time")) is not int
            or not -5 <= now - event["time"] <= 90):
        return
    parts = event.get("message")
    if not isinstance(parts, list) or not parts or not all(isinstance(part, dict) for part in parts):
        return
    kind = event.get("message_type")
    if kind == "private" and (action := github_message(event, parts, owner, bot)):
        return action
    quote = None
    ats = [s for s in parts if s.get("type") == "at"]
    if ats and (len(ats) != 1 or str(ats[0].get("data", {}).get("qq")) != str(bot)):
        return
    if kind == "group":
        if (not group or type(event.get("group_id")) is not int or event["group_id"] != group
                or event.get("sub_type") != "normal" or event.get("anonymous") is not None):
            return
        replies = [s for s in parts if s.get("type") == "reply"]
        if replies:
            if len(replies) != 1 or not natural:
                return
            ref = replies[0].get("data", {}).get("id")
            if not re.fullmatch(r"-?[0-9]{1,10}", str(ref)):
                return
            quote = int(ref)
            if not -(2**31) <= quote < 2**31:
                return
        first = next((s for s in parts if s.get("type") != "reply" and
                      (s.get("type") != "text" or s["data"]["text"].strip())), None)
        if first and first.get("type") == "text":
            leading = first["data"]["text"].lstrip()
            if leading.startswith(("@", "＠")) and strip_mention(leading, names) is None:
                return
        parts = [s for s in parts if s.get("type") not in ("at", "reply")]
    elif kind != "private" or event.get("sub_type") != "friend" or event.get("group_id") is not None:
        return
    elif any(s.get("type") == "reply" for s in parts):
        # QQ friend replies arrive as a leading reference plus the owner's new text.
        # IDs embedded in a segment never prove who sent the referenced message.
        if (not natural or parts[0].get("type") != "reply" or event.get("anonymous") is not None
                or type(event.get("target_id", bot)) is not int or event.get("target_id", bot) != bot
                or not all(type(x) is int and x > 0 for x in
                           (owner, bot, event["self_id"], event["user_id"], event["sender"]["user_id"]))
                or not event["message_id"] or not -(2**31) <= event["message_id"] < 2**31):
            return
        data = parts[0].get("data")
        ref = data.get("id") if isinstance(data, dict) else None
        if not re.fullmatch(r"-?[0-9]{1,10}", str(ref)):
            return
        quote = int(ref)
        if not -(2**31) <= quote < 2**31 or quote in (0, event["message_id"]):
            return
        parts = [s for s in parts[1:] if s.get("type") != "at"]
    elif ats:
        parts = [s for s in parts if s.get("type") != "at"]
    if any(x.get("type") != "text" or not isinstance(x.get("data"), dict)
           or not isinstance(x["data"].get("text"), str) for x in parts):
        return
    text = "".join(x["data"]["text"] for x in parts).strip()
    body = strip_mention(text, names if kind == "group" else PUBLIC_NAMES)
    if body is not None:
        text = body
    elif kind == "group" and not ats and quote is None:
        return
    if GITHUB.match(text):
        return  # No group, mixed-segment or chat fallback for GitHub operations.
    if text in ("绘图进度", "取消绘图", "存表情包", "添加表情"):
        return
    if kind == "private" and text.startswith(("公开添加表情", "发布表情")):
        return
    if text.startswith("切换人格") or profile_command(text) or ((quote is None or kind == "private") and memory_command(text)):
        return
    if quote is not None:
        # Resolve the reference before any decision. A verified ordinary
        # private message can open a discussion but cannot authorize work.
        # Do not turn a quoted slash command into an unverified explicit command.
        if text.startswith("/") or text=="取消" or (text.startswith("确认部署") and not deploy_code(text)):
            return
    explicit = text == "/维护" or text.startswith("/维护 ")
    if (explicit or natural and text and not text.startswith("/")) and len(text) <= 1800:
        req = {"id": event["message_id"], "text": text}
        if quote is not None:
            req["reply_id"] = quote
            if kind == "private":
                req.update(peer=owner, sent_at=event["time"])
            elif not ats and body is None:
                # This is only a lookup request. It cannot be dispatched on timeout.
                req["require_bot_reply"] = True
        if not explicit:
            req["natural"] = True
        if kind == "group":
            req["group_id"] = group
        return req


# Shared with the Rust consumer via mentions.json. These are only dispatch hints.
# No hint, username, quoted content or client socket can authorize a change.
CLASS_HINTS = {
    "set": ["打开", "开启", "启用", "关", "停用", "禁用", "关闭", "开一下", "开了", "开起来",
            "开个", "开下", "开吧", "设", "改", "调", "加个", "加上", "加一", "增加", "恢复", "继承",
            "重置", "取消", "不要", "别再", "转发", "折叠", "最多", "冷却", "确认本群", "确认调整"],
    "work": ["维护", "改代码", "改源码", "开发", "修复", "排查", "新插件", "写个插件", "漏洞"],
    "scope": ["本群", "群里", "这个群", "这群", "该群", "当前群", "此群", "这边", "确认调整", "取消调整"],
}


def suggestion_body(text):
    """Only the caller can opt in to the public review path."""
    if not isinstance(text, str) or any(c in text for c in ("\n", "\r", "\0")):
        return ""
    command, space, body = text.strip().partition(" ")
    return body.strip() if command == "提建议" and space else ""


def class_request(event, owner, bot, now, group, names=PUBLIC_NAMES):
    """Make a short-lived proof for a separate group-only consumer. Never a job."""
    if event.get("message_type") != "group" or not group:
        return
    gid, actor = event.get("group_id"), event.get("user_id")
    if (not all(type(n) is int and n > 0 for n in
                (owner, bot, actor, gid, event.get("self_id"), event.get("sender", {}).get("user_id")))
            or actor == bot or owner == bot or (gid == group and actor != owner)):
        return
    # Reuse segment validation only. The verified sender is NOT the privileged owner.
    temp = request(event, actor, bot, now, gid, True, names if gid == group else PUBLIC_NAMES)
    if not temp or not temp.get("natural") or not temp["id"] or not -(2**31) <= temp["id"] < 2**31:
        return
    text = temp["text"].lower()
    if (not 1 <= len(text) <= 400 or text.startswith(("/", "同意", "确认部署", "补充", "继续维护"))
            or any(ch in text for ch in ("\n", "\r", "\0"))):
        return
    has = lambda k: any(x in text for x in CLASS_HINTS[k])
    setting = actor == owner and has("set") and (gid != group or (has("scope") and not has("work")))
    if not setting and not (actor != owner and suggestion_body(text)):
        return
    ticket = dict(classroom="setting" if setting else "idea", group_id=gid, id=temp["id"],
                  actor=actor, bot=bot, owner=owner, when=event["time"], text=temp["text"])
    # Rust independently checks typed mentions and direct replies against group policy.
    if temp.get("require_bot_reply"):
        ticket.update(reply_id=temp["reply_id"], require_bot_reply=True)
    return ticket


def quoted_cancel(req):
    return "reply_id" in req and req["text"].strip().rstrip("。！! ") in ("取消维护", "停止维护")


def quoted_resume(req):
    return "reply_id" in req and req["text"].strip().rstrip("。！! ") in RENEW + ("继续维护",)


def time_notice(text):
    return len(text) <= 700 and text.startswith(("维护续期 · ", "维护累计满 "))


def own_reply(data, req, bot):
    """Match the direct get_msg result. Inline author claims are not authoritative."""
    if (not isinstance(data,dict) or data.get("message_type") != "group"
            or not req.get("group_id") or data.get("group_id") != req["group_id"]
            or str(data.get("message_id")) != str(req["reply_id"])
            or type(data.get("time")) is not int):
        return False
    sender = data.get("sender", {})
    if not isinstance(sender,dict):
        return False
    author = sender.get("user_id",data.get("user_id"))
    return str(author)==str(bot) and str(data.get("user_id",author))==str(bot)


# A question alone never authorizes work. A short imperative must follow it.
def notice_plan(body):
    if not body.startswith(GEAR):
        return
    text = canonical_notice(body)
    if text.startswith((PLAN_PREFIX, ADVICE_PREFIX, "等待确认方案\n", MISSING_REPLY, STALE_REPLY)):
        return text.split("\n", 1)[1]
    if text.endswith(QUESTION_END):
        return text.removesuffix(QUESTION_END)


def private_reply(req, data, bot, sent):
    # get_msg may omit self_id. An outgoing message must still identify the
    # actual recipient. An incoming one must be from this very administrator.
    result = {k:req[k] for k in ("natural", "text", "id", "reply_id")}
    result["private_ref"] = "unknown"
    owner = req["peer"]
    if (not isinstance(data, dict) or data.get("message_type") != "private"
            or data.get("sub_type") != "friend" or data.get("group_id") is not None
            or data.get("anonymous") is not None or str(data.get("self_id", bot)) != str(bot)
            or str(data.get("message_id")) != str(req["reply_id"])
            or type(data.get("time")) is not int or not 0 < data["time"] <= req["sent_at"] + 5
            or not isinstance(data.get("sender"), dict)):
        return result
    author = str(data["sender"].get("user_id"))
    if author != str(data.get("user_id")):
        return result
    if author == str(owner) and str(data.get("target_id", bot)) == str(bot):
        result["private_ref"] = "owner"
        return result  # Never open a forwarded bundle or use quoted owner text.
    if author != str(bot) or str(data.get("target_id")) != str(owner):
        return result
    result["private_ref"] = "bot"
    parts = data.get("message")
    if not isinstance(parts, list) or not parts or not all(
            isinstance(x, dict) and x.get("type") == "text" and isinstance(x.get("data"), dict)
            and isinstance(x["data"].get("text"), str) for x in parts):
        return result
    body = "".join(x["data"]["text"] for x in parts)
    if not 0 < len(body) <= 1200:
        return result
    if body.lstrip().startswith("⚙"):
        result["private_ref"] = "notice"
        raw = canonical_notice(body)
        if time_notice(raw) and (quoted_resume(req) or quoted_cancel(req) or control_phrase(req["text"])):
            result["quote"] = dict(time=data["time"], status=raw)
            return result
        if quoted_resume(req) or quoted_cancel(req):
            return result
        plan = notice_plan(body)
        if (sent and sent[0] > time.monotonic() and sent[1] == req["reply_id"]
                and sent[2] == hashlib.sha256(body.encode()).digest()):
            if plan and len(plan) <= 600:
                result.update(private_ref="plan", quote=dict(time=data["time"], plan=plan))
            elif body in QUESTION_BODIES:
                result["private_ref"] = "question"
        return result
    # This is ephemeral input to the local privacy gate. Only a request to
    # adopt an idea can send the filtered text to a non-executing planner.
    if len(body) <= 800 and req["sent_at"] - data["time"] <= 3600:
        result["suggestion"] = body
    return result


def resolve_reply(req, data, bot, sent=None):
    if "approve_todo" in req:
        return verified_card(req, data, bot)
    if "peer" in req:
        return private_reply(req, data, bot, sent)
    if req.get("require_bot_reply") and not own_reply(data,req,bot):
        return None
    result = dict(req)
    result.pop("require_bot_reply",None)
    if "classroom" in result:
        result.pop("reply_id", None)
        return result
    result["quote"] = checked_quote(data,req,bot)
    return result


def checked_quote(data, req, bot):
    """Extract verified maintenance references only. Never classify quoted text."""
    if not own_reply(data,req,bot):
        return None
    parts = data.get("message")
    if not isinstance(parts,list) or not all(s.get("type")=="text" for s in parts):
        return None
    text = canonical_notice("".join(s["data"]["text"] for s in parts))
    if time_notice(text) and (quoted_resume(req) or quoted_cancel(req) or control_phrase(req["text"])):
        return dict(time=data["time"], status=text)
    if quoted_resume(req):
        if len(text) <= 700 and "，已暂停（已运行 " in text:
            return dict(time=data["time"], status=text)
        return None
    cancel = quoted_cancel(req)
    if cancel and len(text) <= 700 and (
            text.startswith(("已收到，Codex 正在隔离副本中准备修改。","已继续维护。","正在离线测试 ","维护进度 · "))
            or "，已暂停（已运行 " in text):
        return dict(time=data["time"], status=text)
    if deploy_code(req.get("text","")) or (cancel and text.startswith(("候选 ","人设来源 GitHub main "))):
        header = re.match(r"(候选|人设来源 GitHub main) ([0-9a-f]{12})(?: · |，)",text)
        footer = re.search(r"\n确认部署 ([0-9a-f]{10})\Z",text.rstrip())
        if header and footer:
            return dict(time=data["time"], candidate=header[2], code=footer[1],
                        persona=header[1]!="候选")
        return None
    if text.endswith(QUESTION_END):
        plan = text.removesuffix(QUESTION_END)
    elif text.startswith((PLAN_PREFIX,ADVICE_PREFIX,"等待确认方案\n")):
        plan = text.split("\n",1)[1].partition("\n回复「同意」开始")[0]
    else:
        return None
    if 0 < len(plan) <= 600:
        return {"time":data["time"], "plan":plan}


QUESTION_BODIES = tuple(maintenance_notice(ASK_AGAIN, flag) for flag in (False, True))


def part_hint(packet):
    # Nothing but a source id and distinct delivery ids. A hint alone cannot
    # cause a lookup, open a conversation or supply content to a model.
    if not isinstance(packet, list) or len(packet) != 2:
        return False
    source, ids = packet
    if not isinstance(ids, list) or not 2 <= len(ids) <= 16:
        return False
    return (all(type(i) is int and i and -(2**31) <= i < 2**31 for i in [source, *ids])
            and source not in ids and len(set(ids)) == len(ids))


def resolve_parts(req, replies, bot, sent, earliest):
    target = req["reply_id"]
    event = resolve_reply(req, replies.get(target), bot, sent)
    if len(replies) == 1 or not event or event.get("private_ref") != "bot":
        return event
    # Only the verified single reply may ever be a plan. A batch is
    # advisory, all or nothing, in delivery order rather than lookup order.
    event.pop("suggestion", None)
    fragments = []
    last = earliest - 5
    for mid, raw in replies.items():
        part = private_reply(dict(req, reply_id=mid), raw, bot, None)
        text = part.get("suggestion")
        if not text or not text.strip() or raw["time"] < last:
            return event
        fragments.append(text.strip())
        last = raw["time"]
    text = "\n".join(fragments)
    if len(text) <= 800:
        event["suggestion"] = text
    return event


class Cards:
    """Route only freshly posted receipts. Approval belongs to the addressed owner."""
    def __init__(self, ws, owner, bot, *, current=None):
        self.ws, self.owner, self.bot = ws, owner, bot
        self.current = current
        self.rooms, self.sent, self.acks, self.lookups = {}, {}, {}, {}
        self.plan_tag = self.plan = None
        self.origins, self.batches = {}, {}
        self.pending_styles, self.styles = {}, {}

    def style(self, echo, group, body, phrase):
        display = styled_notice(body, phrase)
        if display == body or len(display) > 2000:
            return echo, body
        self.prune()
        if echo == "maint-reply":
            echo = "styled-" + secrets.token_hex(12)
        # No second copy of a plan, code, model phrase or user input. The
        # reversible parts come from the constant tables above, never the model.
        _, head, tail = notice_frame(body)
        preserved = next((rev for rev in HEADINGS[-1][1:] if head.startswith(rev)), "")
        self.pending_styles[echo] = (time.monotonic()+30, group,
                                     hashlib.sha256(display.encode()).digest(), head, tail, preserved)
        return echo, display

    def restore_style(self, request, replies):
        self.prune()
        mid = request["reply_id"]
        saved = self.styles.get((request.get("group_id"), mid))
        raw = replies.get(mid)
        if not saved or not isinstance(raw, dict) or not isinstance(raw.get("message"), list):
            return
        parts = raw["message"]
        if not all(isinstance(x,dict) and x.get("type")=="text" and isinstance(x.get("data"),dict)
                   and isinstance(x["data"].get("text"),str) for x in parts):
            return
        body = "".join(x["data"]["text"] for x in parts)
        _, digest, head, tail, preserved = saved
        if hashlib.sha256(body.encode()).digest() != digest:
            replies[mid] = None
            return
        rest = body.partition("\n")[2]
        original = GEAR + head + rest.removeprefix(preserved) + tail
        # resolve_reply still verifies sender, channel, peer, time, id and plan.
        replies[mid] = dict(raw, message=[dict(type="text", data=dict(text=original))])

    def link(self, packet):
        if not part_hint(packet):
            return
        self.prune()
        origin, ids = packet
        record = self.origins.get(origin)
        if not record or any(i in self.batches or i in self.origins for i in ids):
            return
        self.origins.pop(origin)
        batch = (time.monotonic()+3600, record[1], tuple(ids))
        if len(self.batches) + len(ids) <= 512:
            self.batches.update(dict.fromkeys(ids, batch))

    def related(self, req):
        self.prune()
        mid = req["reply_id"]
        if req.get("peer") == self.owner and mid in self.batches:
            _, earliest, ids = self.batches[mid]
            return earliest, ids
        return 0, (mid,)

    def track_plan(self, body):
        if not notice_plan(body) and body not in QUESTION_BODIES:
            return "maint-reply"
        self.prune()
        self.plan = None
        self.plan_tag = "plan-sent-" + secrets.token_hex(12)
        self.acks[self.plan_tag] = (time.monotonic()+30, None, None, hashlib.sha256(body.encode()).digest())
        return self.plan_tag

    def prune(self):
        now = time.monotonic()
        for rows in (self.rooms, self.sent, self.acks, self.origins, self.batches,
                     self.pending_styles, self.styles):
            for key in [k for k, v in rows.items() if v[0] <= now]:
                rows.pop(key, None)

    def remember(self, event):
        self.prune()
        if (event.get("natural") and event.get("group_id") is None
                and not event.get("classroom") and type(event.get("id")) is int):
            self.origins[event["id"]] = (time.monotonic()+120, int(time.time()))
            if len(self.origins)>128:
                self.origins.pop(next(iter(self.origins)))
        if event.get("classroom") == "idea" and len(self.rooms) < 256:
            self.rooms[(event["group_id"], event["id"])] = (time.monotonic()+200,)

    async def send(self, group, text, source_id=None, mention=False, issue=None):
        if self.current is not None and not self.current():
            return
        params = {"group_id": group} if group else {"user_id": self.owner}
        items = []
        if group and source_id is not None:
            items.append(dict(type="reply", data=dict(id=str(source_id))))
        if mention:
            items.append(dict(type="at", data=dict(qq=str(self.owner))))
        items.append(dict(type="text", data=dict(text=text)))
        params["message"] = items
        tag = "maint-reply"
        if issue:
            tag = "todo-sent-" + secrets.token_hex(12)
            self.acks[tag] = (time.monotonic()+30, group, issue, text)
        await self.ws.send(json.dumps(dict(action="send_group_msg" if group else "send_private_msg",
                                           params=params, echo=tag)))

    async def deliver(self, packet):
        if (set(packet) != {"todo", "room", "origin", "direct", "mention", "summary"}
                or type(packet["todo"]) is not int or packet["todo"] <= 0
                or any(not isinstance(packet[k], str) or not packet[k].startswith(GEAR)
                       or len(packet[k]) > 1500 for k in ("direct", "mention", "summary"))):
            return
        self.prune()
        room = packet["room"]
        if room is None and packet["origin"] is None:
            await self.send(None, packet["direct"], issue=packet["todo"])
            return
        if not self.rooms.pop((room, packet["origin"]), None):
            return  # No arbitrary destination, even on reconnect or replay.
        tag = "todo-member-" + secrets.token_hex(12)
        future = asyncio.get_running_loop().create_future()
        self.lookups[tag] = future
        try:
            await self.ws.send(json.dumps(dict(action="get_group_member_list", params=dict(group_id=room), echo=tag)))
            here = await asyncio.wait_for(future, timeout=5)
        except asyncio.TimeoutError:
            here = False
        finally:
            self.lookups.pop(tag, None)
        if here:
            await self.send(room, packet["mention"], packet["origin"], True, packet["todo"])
        else:
            await self.send(room, packet["summary"], packet["origin"])
            await self.send(None, packet["direct"], issue=packet["todo"])

    def ack(self, event, emit):
        tag = event.get("echo")
        if not isinstance(tag, str) or "post_type" in event:
            return False
        info = event.get("data")
        ok = event.get("retcode") == 0 and event.get("status") == "ok"
        if tag in self.lookups:
            future = self.lookups[tag]
            if not future.done():
                future.set_result(ok and isinstance(info, list) and any(
                    isinstance(m, dict) and str(m.get("user_id")) == str(self.owner)
                    for m in info))
            return True
        self.prune()
        styled = self.pending_styles.pop(tag, None)
        if styled:
            mid = info.get("message_id") if isinstance(info, dict) else None
            if ok and type(mid) is int and mid and -(2**31) <= mid < 2**31:
                if len(self.styles) >= 512:
                    self.styles.pop(next(iter(self.styles)))
                self.styles[(styled[1], mid)] = (time.monotonic()+3600, *styled[2:])
            if tag.startswith("styled-"):
                if not ok:
                    emit({"undelivered": True})
                return True
        if tag not in self.acks:
            return False
        _, group, number, text = self.acks.pop(tag)
        mid = info.get("message_id") if isinstance(info, dict) else None
        if ok and type(mid) is int and mid and -(2**31) <= mid < 2**31:
            if number is None:
                if tag == self.plan_tag:
                    self.plan = (time.monotonic()+3600, mid, text)
            else:
                self.sent[(group, mid)] = (time.monotonic()+3600, number, text)
        else:
            emit({"undelivered": True})
        return True

    def answer(self, event, now, names):
        if (event.get("post_type") != "message" or event.get("self_id") != self.bot
                or event.get("user_id") != self.owner or event.get("sender", {}).get("user_id") != self.owner
                or event.get("anonymous") is not None or type(event.get("time")) is not int
                or not -5 <= now-event["time"] <= 90 or type(event.get("message_id")) is not int
                or not event["message_id"] or not -(2**31) <= event["message_id"] < 2**31):
            return
        room = event.get("group_id")
        if (event.get("message_type"), event.get("sub_type")) != (
                ("group", "normal") if type(room) is int and room > 0 else ("private", "friend")):
            return
        parts = event["message"]
        if not isinstance(parts, list) or not parts or parts[0]["type"] != "reply":
            return
        ref = parts[0]["data"]["id"]
        if not re.fullmatch("-?[0-9]{1,10}", str(ref)):
            return
        self.prune()
        slot = (room, int(ref))
        saved = self.sent.get(slot)
        if not saved:
            return
        rest = parts[1:]
        ats = [s["data"]["qq"] for s in rest if s["type"] == "at"]
        if (any(s["type"] not in ("at", "text") for s in rest)
                or len(ats) > 1 or any(str(n) != str(self.bot) for n in ats)):
            return
        text = "".join(s["data"]["text"] for s in rest if s["type"] == "text").strip()
        body = strip_mention(text, names)
        words = (body or text).strip()
        extra = {}
        if match := CARD_START.fullmatch(words):
            self.sent.pop(slot)
            if match[1]:
                extra["duration"] = "unlimited"
        elif control_phrase(words):
            # Keep the reference available if the classifier asks for clarification.
            extra["phrase"] = words
        else:
            return
        mode = "native" if ats else "typed" if body is not None else "reply"
        return dict(approve_todo=saved[1], group_id=room, owner=self.owner, bot=self.bot, mode=mode,
                    id=event["message_id"], when=event["time"], reply_id=int(ref), expected=saved[2], **extra)


def verified_card(req, data, bot):
    if not isinstance(data, dict):
        return
    if req["group_id"]:
        if not own_reply(data, req, bot):
            return
    elif (data.get("message_type") != "private" or data.get("group_id") is not None
          or str(data.get("message_id")) != str(req["reply_id"])
          or str(data.get("sender", {}).get("user_id")) != str(bot)
          or str(data.get("user_id", bot)) != str(bot)
          or str(data.get("target_id", req["owner"])) != str(req["owner"])):
        return
    if (type(data.get("time")) is not int or not -5 <= req["when"] - data["time"] <= 3600
            or not isinstance(data.get("message"), list)):
        return
    body = "".join(p["data"]["text"] for p in data["message"] if p.get("type") == "text")
    if body.strip() == req["expected"].strip():
        return {k:v for k,v in req.items() if k not in ("expected", "reply_id")}


async def serve(ws, owner, stream, group=None, names=PUBLIC_NAMES, *, emit, natural=False, current=None):
    await ws.send(json.dumps(dict(action="get_login_info", params={}, echo="maint-login")))
    async with asyncio.timeout(12):
        while True:
            obj = json.loads(await ws.recv())
            if obj.get("echo") == "maint-login" and obj.get("retcode") == 0:
                bot = obj["data"]["user_id"]
                if type(bot) is not int or bot <= 0 or bot == owner:
                    raise ValueError("login")
                break
    cards = Cards(ws, owner, bot, current=current)
    emit({"ready": True, "group_enabled": bool(group)})

    async def forward():
        while line := await stream.readline():
            reply = json.loads(line)
            echo = "maint-reply"
            if isinstance(reply, dict) and set(reply) == {"parts"}:
                cards.link(reply["parts"])
                continue
            if isinstance(reply, dict) and "todo" in reply:
                await cards.deliver(reply)
                continue
            phrase = None
            if isinstance(reply, dict) and "phrase" in reply:
                phrase = reply.pop("phrase")
                if set(reply) == {"text"}:
                    reply = reply["text"]
            if isinstance(reply, str):
                action, params, text = "send_private_msg", {"user_id": owner}, reply
                echo = cards.track_plan(text)
            elif (isinstance(reply, dict) and set(reply) == {"github_preview", "text"}
                  and re.fullmatch(r"[a-f0-9]{32}", str(reply["github_preview"]))):
                action, params, text = "send_private_msg", {"user_id": owner}, reply["text"]
                echo = "github-preview-" + reply["github_preview"]
            elif isinstance(reply, dict) and group and reply.get("group_id") == group:
                action, params, text = "send_group_msg", {"group_id": group}, reply.get("text")
            else:
                continue
            if isinstance(text, str) and 0 < len(text) <= 2000:
                # Approval and preview replies cannot move to another account or
                # group, even if configuration changed while composing the copy.
                if current is not None and not current():
                    continue
                if phrase:
                    echo, text = cards.style(echo, params.get("group_id"), text, phrase)
                params["message"] = [dict(type="text", data=dict(text=text))]
                await ws.send(json.dumps(dict(action=action, params=params, echo=echo)))

    async def outgoing():
        try:
            await forward()
        finally:
            await ws.close()

    lookups = {}
    def finish(batch):
        for key in batch["keys"]:
            lookups.pop(key, None)
        batch["timer"].cancel()
        cards.restore_style(batch["request"], batch["results"])
        req = resolve_parts(batch["request"], batch["results"], bot, cards.plan, batch["earliest"])
        if req:
            cards.remember(req)
            emit(req)

    task = asyncio.create_task(outgoing())
    try:
        async for line in ws:
            try:
                event = json.loads(line)
                if event.get("echo") == "maint-reply" and event.get("retcode") != 0:
                    emit({"undelivered": True})
                now = time.time()
                tag = event.get("echo")
                if cards.ack(event, emit):
                    continue
                if (isinstance(tag, str) and re.fullmatch(r"github-preview-[a-f0-9]{32}", tag)
                        and "post_type" not in event):
                    info = event.get("data")
                    mid = info.get("message_id") if isinstance(info, dict) else None
                    success = (event.get("retcode") == 0 and event.get("status") == "ok"
                               and type(mid) is int and mid and -(2**31) <= mid < 2**31)
                    emit(dict(github_ack=tag.removeprefix("github-preview-"), id=mid if success else None))
                    if not success:
                        emit({"undelivered": True})
                    continue
                if isinstance(tag,str) and tag in lookups:
                    batch, mid = lookups.pop(tag)
                    valid = event.get("retcode") == 0 and "post_type" not in event
                    batch["results"][mid] = event.get("data") if valid else None
                    if not any(key in lookups for key in batch["keys"]):
                        finish(batch)
                    continue
                else:
                    req = cards.answer(event, now, names) if natural else None
                    if req is None and natural:
                        req = class_request(event, owner, bot, now, group, names)
                    if req is None:
                        req = request(event, owner, bot, now, group, natural, names)
                    if req and "reply_id" in req and "github" not in req:
                        earliest, ids = cards.related(req)
                        batch = dict(request=req, results=dict.fromkeys(ids), keys=[], earliest=earliest)
                        batch["timer"] = asyncio.get_running_loop().call_later(5,finish,batch)
                        for mid in ids:
                            tag = "plan-" + secrets.token_hex(12)
                            batch["keys"].append(tag)
                            lookups[tag] = (batch, mid)
                        for tag, mid in zip(batch["keys"], ids):
                            if tag not in lookups:
                                break
                            await ws.send(json.dumps(dict(action="get_msg", params=dict(message_id=mid), echo=tag)))
                        continue
                if req:
                    cards.remember(req)
                    emit(req)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    finally:
        for batch,_ in lookups.values():
            batch["timer"].cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def same_destination(owner, group, account, policy):
    try:
        admin = tomllib.loads(account.read_text())["config"]["main_admin"]
        return type(admin) is int and admin == owner and policy.is_file() and allowed_group(policy) == group
    except (OSError, ValueError, KeyError, TypeError):
        return False


async def session(ready):
    import websockets
    config = tomllib.loads(Path("/kovi.toml").read_text())
    owner = config["config"]["main_admin"]
    if type(owner) is not int or owner <= 0:
        raise ValueError("admin")
    headers = {"Authorization": "Bearer " + config["server"]["access_token"]}
    path = Path("/maintenance.toml")
    policy = tomllib.loads(path.read_text())
    stream, writer = await asyncio.open_unix_connection("/control/listener.sock")

    def emit(event):
        writer.write((json.dumps(event) + "\n").encode())
        if event.get("ready"):
            ready.touch()

    try:
        async with websockets.connect("ws://127.0.0.1:3001/", extra_headers=headers,
                                      max_size=16*1024*1024, open_timeout=8, close_timeout=2) as ws:
            group = allowed_group(path)
            await serve(ws, owner, stream, group, aliases(policy),
                        emit=emit, natural=policy.get("natural") is True,
                        current=lambda: same_destination(owner, group, Path("/kovi.toml"), path))
    finally:
        writer.close()
        await writer.wait_closed()


async def main():
    ready = Path("/tmp/ready")
    ready.unlink(missing_ok=True)
    while True:
        try:
            await session(ready)
        except Exception as exc:
            # Never log frames, headers, or exception text to Docker.
            print("maintenance reconnect", type(exc).__name__, flush=True)
        finally:
            ready.unlink(missing_ok=True)
        await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
