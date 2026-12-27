"""Only this small container sees OneBot. No Docker socket or code checkout."""
import asyncio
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


QUESTION_END = "\n补充后我会先向你确认方案。"
PLAN_PREFIX = "我打算这样改：\n"
ADVICE_PREFIX = "我建议这样改：\n"


# Keep reference checks and deployment codes in their original, canonical
# format. Only the final QQ boundary knows about the two presentation styles.
GEAR = "⚙ "
QUESTION_TAILS = ("\n你补充一下吧，咱整理好方案，先给你过目再动手！",
                  "\n请再补充一下。老师会先把方案交给你确认，再开始修改。")
REVISED = "上个候选已作废，需重新测试。\n"
HEADINGS = (
    (PLAN_PREFIX, "咱打算这么改，看看合不合你心意！\n", "老师把修改方案整理好了，请你过目。\n"),
    (ADVICE_PREFIX, "咱想到个办法，你看这样行不行？\n", "老师建议这样处理。\n"),
    ("等待确认方案\n", "咱还在等你拍板呢！\n", "这份方案还在等你确认，老师先不动手。\n"),
    ("已收到，Codex 正在隔离副本中准备修改。", "收到啦！咱让 Codex 在隔离副本里准备修改啦！",
     "收到。老师已安排 Codex 在隔离副本中准备修改。"),
    ("已继续维护。", "咱接着上次的进度继续维护啦！", "老师已从上次的进度继续维护。"),
    ("正在离线测试 ", "咱在做离线测试啦！\n", "老师正在离线测试以下文件。\n"),
    ("维护进度 · ", "咱做到这一步啦！\n", "老师把维护进度列在这里。\n"),
    (REVISED, "上个候选作废啦，咱得重新测试。\n", "上个候选已作废，老师会重新测试。\n"),
)
# Preserve the whole payload for candidates, diffs, status and diagnostics.
DETAILS = (
    (("候选 ", "人设来源 GitHub main "), "咱把候选准备好啦，你先核对，可还没上线哦！", "老师已整理好候选，请先核对差异，再决定是否部署。"),
    (("差异 ",), "咱把这页改动抄来啦！", "请看老师列出的这一页差异。"),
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
    "已取消方案，没有开始修改。": ("好，咱把方案撤掉啦，还没动手！", "老师已取消这份方案，尚未开始修改。"),
    "正在处理维护任务，请等待结果。其他操作未执行。": ("咱还在维护呢，别的操作没执行，等咱忙完吧！", "老师还在处理维护任务。其他操作未执行，请稍候。"),
    "QQ 维护入口已关闭，请在管理台的维护工作台操作。": ("QQ 维护入口关着呢，去管理台的维护工作台找咱吧！", "QQ 维护入口已关闭，请到管理台的维护工作台找老师。"),
    "方案已过期，未开始修改。请重新提出需求。": ("这份方案过期啦，咱还没动手。再跟咱说一遍需求吧！", "方案已过期，老师尚未开始修改。请重新说明需求。"),
    "请在原会话中确认维护方案。": ("回刚才讨论的会话找咱确认方案吧！", "请回到原会话，和老师确认维护方案。"),
    "当前没有暂停的维护任务。": ("咱查过啦，现在没有暂停的维护任务。", "老师查过了，目前没有暂停的维护任务。"),
    "暂时无法判断维护需求，请稍后重试。没有开始修改。": ("咱还没弄清要改什么，暂时没动手。等会儿再跟咱说一次吧！", "老师暂时无法判断维护需求，尚未开始修改。请稍后重试。"),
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


def canonical_notice(text):
    # No generic stripping of arbitrary first lines. Only accept exact formats
    # emitted here, after validating that the original sender was this bot.
    if not text.startswith(GEAR):
        return text
    body = text[len(GEAR):]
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


def request(event, owner, bot, now, group=None, natural=False, names=PUBLIC_NAMES):
    if (event.get("post_type") != "message"
            or event.get("self_id") != bot or event.get("user_id") != owner or owner == bot
            or event.get("sender", {}).get("user_id") != owner
            or type(event.get("message_id")) is not int or type(event.get("time")) is not int
            or not -5 <= now - event["time"] <= 90):
        return
    parts = event.get("message")
    if not isinstance(parts, list) or not parts:
        return
    kind = event.get("message_type")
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
    elif ats:
        parts = [s for s in parts if s.get("type") != "at"]
    if any(x.get("type") != "text" for x in parts):
        return
    text = "".join(x["data"]["text"] for x in parts).strip()
    body = strip_mention(text, names if kind == "group" else PUBLIC_NAMES)
    if body is not None:
        text = body
    elif kind == "group" and not ats and quote is None:
        return
    if text in ("绘图进度", "取消绘图", "存表情包", "添加表情"):
        return
    if kind == "private" and text.startswith(("公开添加表情", "发布表情")):
        return
    if text.startswith("切换人格") or profile_command(text) or (quote is None and memory_command(text)):
        return
    if quote is not None:
        # Quoted answers must first resolve to the bot's active question or plan.
        # Do not turn a quoted slash command into an unverified explicit command.
        if text.startswith("/") or text=="取消" or (text.startswith("确认部署") and not deploy_code(text)):
            return
    explicit = text == "/维护" or text.startswith("/维护 ")
    if (explicit or natural and text and not text.startswith("/")) and len(text) <= 1800:
        req = {"id": event["message_id"], "text": text}
        if quote is not None:
            req["reply_id"] = quote
            if not ats and body is None:
                # This is only a lookup request. It cannot be dispatched on timeout.
                req["require_bot_reply"] = True
        if not explicit:
            req["natural"] = True
        if kind == "group":
            req["group_id"] = group
        return req


def quoted_cancel(req):
    return "reply_id" in req and req["text"].strip().rstrip("。！! ") in ("取消维护", "停止维护")


def quoted_resume(req):
    return "reply_id" in req and req["text"].strip().rstrip("。！! ") == "继续维护"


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


def resolve_reply(req, data, bot):
    if req.get("require_bot_reply") and not own_reply(data,req,bot):
        return None
    result = dict(req)
    result.pop("require_bot_reply",None)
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
    if 0 < len(plan) <= 520:
        return {"time":data["time"], "plan":plan}


async def serve(ws, owner, stream, group=None, names=PUBLIC_NAMES, *, emit, natural=False):
    await ws.send(json.dumps(dict(action="get_login_info", params={}, echo="maint-login")))
    async with asyncio.timeout(12):
        while True:
            obj = json.loads(await ws.recv())
            if obj.get("echo") == "maint-login" and obj.get("retcode") == 0:
                bot = obj["data"]["user_id"]
                if type(bot) is not int or bot <= 0 or bot == owner:
                    raise ValueError("login")
                break
    emit({"ready": True, "group_enabled": bool(group)})

    async def forward():
        while line := await stream.readline():
            reply = json.loads(line)
            if isinstance(reply, str):
                action, params, text = "send_private_msg", {"user_id": owner}, reply
            elif isinstance(reply, dict) and group and reply.get("group_id") == group:
                action, params, text = "send_group_msg", {"group_id": group}, reply.get("text")
            else:
                continue
            if isinstance(text, str) and 0 < len(text) <= 2000:
                params["message"] = [dict(type="text", data=dict(text=text))]
                await ws.send(json.dumps(dict(action=action, params=params, echo="maint-reply")))

    async def outgoing():
        try:
            await forward()
        finally:
            await ws.close()

    lookups = {}
    def expired(tag):
        # Resolve the routing decision even when OneBot never returns get_msg.
        item = lookups.pop(tag,None)
        if item and (req := resolve_reply(item[1],None,bot)):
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
                if isinstance(tag,str) and tag in lookups:
                    timer, req = lookups.pop(tag)
                    timer.cancel()
                    req = resolve_reply(req,event.get("data") if event.get("retcode")==0 else None,bot)
                else:
                    req = request(event, owner, bot, now, group, natural, names)
                    if req and "reply_id" in req:
                        tag = "plan-" + secrets.token_hex(12)
                        lookups[tag] = (asyncio.get_running_loop().call_later(5,expired,tag),req)
                        await ws.send(json.dumps(dict(action="get_msg",params=dict(message_id=req["reply_id"]),echo=tag)))
                        continue
                if req:
                    emit(req)
            except (KeyError, TypeError, ValueError, AttributeError):
                continue
    finally:
        for timer,_ in lookups.values():
            timer.cancel()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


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
            await serve(ws, owner, stream, allowed_group(path), aliases(policy),
                        emit=emit, natural=policy.get("natural") is True)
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
