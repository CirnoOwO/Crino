"""One job at a time. The listener keeps working across bot restarts."""
import concurrent.futures
import fcntl
from functools import partial
import json
import os
import tempfile
import socket
import sys
import struct
import threading
import dialogue
import feed
import github_actions
import self_review
import workbench
import time
import tomllib
from pathlib import Path
from listener import maintenance_notice, notice_frame, styled_notice

from controller import (DIFFICULTY, JOB_LOCK, JOURNAL, ROOT, STATE, Failure,
                        busy_control, command, complete_publication, production, publish_active, read, recover, run, save)


def execute(event, reply, decide=None, discussion=None):
    state = read(STATE)
    group = event.get("group_id")
    key = f"group:{group}:{event['id']}" if group else event["id"]
    if key in state["seen"]:
        if decide:
            decide(True)
        return

    raw_reply = reply

    def reply(message):
        workbench.record("assistant", message)
        raw_reply(message)

    def mark():
        if not any(state.get(k) for k in ("draft","pending","paused")) and (
                (event.get("natural") and event["text"] not in dialogue.PROGRESS)
                or event["text"].startswith("/维护 修改 ")):
            feed.emit("conversation")
        workbench.record("web" if event.get("web") else "onebot", event["text"])
        state["seen"] = (state["seen"] + [key])[-256:]
        save(STATE, state)

    try:
        if event.get("web") and event.get("revise"):
            mark()
            result = dialogue.revise_candidate(state, event)
        elif event.get("natural"):
            routed_draw = False
            def reserve(taken):
                nonlocal routed_draw
                routed_draw = taken == "draw"
                if decide(taken):
                    mark()
                    return True
                return False
            draft = state.get("draft")
            # Only the independent listener knows which messages are controls.
            # A plugin vote can release ordinary text or abstain. The trusted
            # controller still has to classify proposals and verify all actions.
            screened = False
            if hasattr(decide, "screen"):
                vote = decide.screen()
                if vote in (b"P", b"H"):
                    decide(False)
                    if discussion is not None and vote != b"H":
                        discussion.clear()
                    return
                screened = vote == b"N"
                if screened:
                    safe = dialogue.screened_request(event)
                    if not safe:
                        if decide(True):
                            reply("请去掉敏感内容，用一句话描述要改的功能。未生成方案。")
                        return
                    event = safe
            order = dialogue.plan_order(event, draft)
            if order == "hold":
                if reserve(True):
                    reply(dialogue.TIME_HOLD if event.get("reply_id") or event.get("web") else
                          "请直接引用当前方案确认开工。未开始修改。")
                return
            discussing = order == "discuss"
            request = dict(event,text=order) if order and not discussing else event
            # Check the exact same approval as before. A time choice alone
            # must never become a start or an authorization to deploy.
            approval, _ = dialogue.approval_terms(request["text"].strip())
            control = dict(request, text=approval)
            with self_review.authorized(control, draft):
                result = dialogue.route(state,request,reply,reserve,discussing=discussing,
                                        discussion=discussion, screened=screened)
            if discussion is not None:
                if routed_draw or screened:
                    discussion.clear()
                else:
                    discussion.observe(event, result, state)
            if not result and event.get("web"):
                workbench.record("web", event["text"])
                result = "我没识别到维护需求。请说明要修改的功能或补充条件。"
        else:
            mark()
            with self_review.authorized(event):
                raw = event["text"]
                if event.get("from_todo") and event.get("duration") == "unlimited" and raw.startswith("/维护 修改 "):
                    result = command(state, raw, reply, group=group, unlimited=True)
                elif raw.startswith("/维护 修改 ") and not event.get("from_todo") and (
                        first := dialogue.FIRST_TIME.fullmatch(raw[7:].strip())):
                    result = command(state, "/维护 修改 "+first[1].strip(), reply, group=group, unlimited=True)
                else:
                    result = command(state, raw, reply, group=group)
    except Exception as exc:
        if JOURNAL.exists():
            reason = read(JOURNAL).get("failure", "部署未完成")
            reply(reason+"。自动回滚尚未通过检查，维护已锁定，后台将重试。")
            return
        state = read(STATE)
        result = str(exc) if isinstance(exc, Failure) else "处理失败，请检查维护服务"
        if not state.get("pending") and not state.get("paused"):
            state["status"] = result + "。未部署。"
            save(STATE, state)
    finally:
        if decide:
            decide(False)
    if result:
        reply(result)


def busy_reply(event, decide, send=None):
    text = event["text"].strip().rstrip("。！!？? ")
    quote = (event.get("quote") or {}) if "reply_id" in event else None
    clock_notice = (quote or {}).get("status","").startswith("维护续期 · ")
    if (event["text"].strip().rstrip("。！! ") in dialogue.RENEW
            or clock_notice and (dialogue.quoted_resume(event) or dialogue.quoted_cancel(event))):
        if decide and not decide(True):
            return
        action = "取消维护" if dialogue.quoted_cancel(event) else dialogue.renewal_action(event["text"])
        return busy_control(action,event.get("group_id"),quote=quote) or "当前没有等待续期的维护任务。"
    if clock_notice and dialogue.control_phrase(event["text"]):
        if decide and not decide(True):
            return
        if not send:
            return dialogue.RENEW_HOLD
        def report(result):
            workbench.record("assistant",result)
            send(result)
        return dialogue.check_renewal(event["text"],event.get("group_id"),report,quote=quote)
    if (decide and dialogue.reserved_turn(event) and not dialogue.quoted_cancel(event)
            and not text.startswith(("补充：","补充:"))):
        if decide(True):
            return "正在处理维护任务，请等待结果。其他操作未执行。"
        return
    if decide and (hasattr(decide, 'screen') or dialogue.plugin_turn(event)):
        # Share only the release/claim decision. No maintenance context,
        # user text or draft is copied into the chat channel.
        return dialogue.unclaimed(event, decide)
    if decide and "private_ref" in event:
        if (event["private_ref"]=="plan" or dialogue.private_action(event["text"]) or dialogue.WORK_HINT.search(text)
                or dialogue.CHANGE.search(text) or dialogue.REQUEST.search(text)):
            if decide(True):
                return "正在处理维护任务，请等待结果。其他操作未执行。"
        else:
            decide(False)
        return
    if decide and text.startswith(("补充：","补充:")) and decide(True):
        return workbench.supplement(text[3:].strip(),event.get("group_id"),"onebot")
    control = text in dialogue.PROGRESS + dialogue.STOP + ("/维护 状态","/维护 取消")
    if decide:
        if not (control or dialogue.quoted_resume(event) or dialogue.CHANGE.search(text) or text.startswith("确认部署")
                or dialogue.approved(text)):
            decide(False)
            return None
        if not decide(True):
            return None
    if dialogue.quoted_cancel(event):
        answer = busy_control(text,event.get("group_id"),quote=event.get("quote") or {})
        return answer or "当前步骤无法取消，未执行操作。请稍后查看维护状态。"
    if control and "reply_id" not in event:
        answer = busy_control(text,event.get("group_id"))
        if answer:
            return answer
    return "正在处理维护任务，请等待结果。其他操作未执行。"


def listen(pool, running, decisions, hub):
    # Never put this channel inside route/ (visible to the chat process).
    directory = ROOT / "control"
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != os.getuid():
        raise PermissionError("control")
    directory.chmod(0o700)
    path = directory / "listener.sock"
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(1)
        try:
            while True:
                conn, _ = server.accept()
                with conn:
                    peer = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
                    if struct.unpack("3i", peer)[1] != os.getuid():
                        continue
                    try:
                        dispatch(conn, pool, running, decisions, hub)
                    finally:
                        if decisions:
                            decisions.bind_delivery(None)
                        hub.attach(None)
        finally:
            path.unlink(missing_ok=True)


def qq_maintenance():
    """Only the OneBot ingress is optional. The console still verifies each request."""
    path = ROOT / "route" / "acl" / "features.json"
    try:
        doc = json.loads(path.read_bytes())
        return (doc["version"] == 1 and isinstance(doc["revision"], int)
                and doc["defaults"].get("maintenance", True) is True)
    except FileNotFoundError:
        return True
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RecursionError):
        return False


def disabled_request(event):
    if dialogue.reserved_turn(event):
        return True
    if dialogue.plugin_turn(event):
        return False
    # Keep ordinary chat and drawing available. Never release a confirmation
    # code, a quoted operation or an explicit control to the chat model.
    text, choice = dialogue.approval_terms(event["text"].strip().rstrip("。！!？? "))
    if choice:
        return True
    return (not event.get("natural") or text.startswith(("/维护", "确认部署", "查看差异", "补充：", "补充:"))
            or text in dialogue.PROGRESS + dialogue.STOP + dialogue.RESUME + dialogue.RENEW
            or "维护" in text or (event.get("quote") and dialogue.approved(text))
            or ("private_ref" in event and (event["private_ref"]=="plan" or dialogue.private_action(event["text"])
                or dialogue.WORK_HINT.search(text) or dialogue.CHANGE.search(text) or dialogue.REQUEST.search(text)))
            or dialogue.quoted_cancel(event) or dialogue.quoted_resume(event))


def teacher_for(group):
    """Read just the destination's style. Never use it to grant access."""
    try:
        live = read(ROOT / "route/presence/ids.json")
        bot, admin = int(live["bot"]), int(live["owner"])
        app = ROOT.parent
        cfg = tomllib.loads((app / "private/cirno.toml").read_text())
        if min(bot, admin) <= 0 or cfg.get("owner_qq") != [admin]:
            return False
        state = Path(cfg["state_dir"]).relative_to("/app/data")
        folder = app / "data" / state / "qq-memory" / str(bot)
        path = folder / "voices.json"
        if ".." in state.parts or path.resolve() != path:
            return False
        book = read(path)
        if book.get("admin") != admin:
            return False
        recipients = book["groups" if group else "friends"]
        return recipients.get(str(group or admin), {}).get("role") == "keine"
    except (AttributeError, KeyError, TypeError, ValueError, OSError, RuntimeError, OverflowError):
        return False


def model_notices(group):
    try:
        import classroom
        _, live, book, _ = classroom.context()
        dest = str(group or live["owner"])
        if group and dest not in live["groups"]:
            return False
        scoped = book["groups" if group else "friends"].get(dest, {})
        return scoped.get("modelNotices", book["defaults"].get("modelNotices", True)) is True
    except Exception:
        return False


WORDING = dict(type="object", additionalProperties=False, required=["line"],
               properties={"line": {"type":"string"}})


def fresh_line(original, teacher, remaining):
    import controller
    # notice_frame returns constants as its first element, never the body.
    scene, _, tail = notice_frame(original)
    who = "上白泽慧音，温和清楚，只自称老师，禁用咱和咱们" if teacher else "琪露诺，自称咱，活泼直率"
    required = ["老师" if teacher else "咱"]
    if "方案" in scene:
        required.append("方案")
    if tail:
        required.extend(["补充", "确认"])
    for word in ("不限时", "取消", "过期", "重新", "原会话", "保留", "没有", "暂停", "补充", "确认"):
        if word in scene and word not in required:
            required.append(word)
    if "直接回复" in scene:
        required.append("回复")
    prompt = ("为机器人写一句自然的中文系统提示。只返回带 line 的 JSON。"
              "用指定的自称，换个说法，保留原意。只用汉字和中文标点，十二到三十六字。"
              "只写引导语，不写齿轮、编号、命令、具体细节，不增加事实、承诺或操作结果。\n"
              f"人格：{who}\n场景与参考：{scene}\n必须逐字包含这些词：" + "、".join(required))
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="wording-") as tmp:
        result = controller.ask(prompt, output=WORDING, timeout=remaining, notice_dir=Path(tmp))
    if not isinstance(result, dict) or set(result) != {"line"}:
        return
    line = result["line"]
    if (styled_notice(original, line) == original or any(token not in line for token in required)
            or any(x in line for x in ("咱" if teacher else "老师", "慧音", "琪露诺", "密码", "口令",
                                        "验证码", "管理员", "授权", "权限", "发送", "回复同意", "已确认",
                                        "已开始", "已通过", "成功", "已部署", "上线", "执行", "完成了",
                                        "删除", "无需", "不用确认", "直接开工", "立刻开工", "已经开工"))):
        return
    if any(word in line and word not in scene for word in
           ("不限时", "过期", "取消", "暂停", "开工了", "已开工", "已动手", "未通过", "已提交")):
        return
    if any(word in scene for word in ("没动手", "尚未动手", "不开工", "尚未开工")) and not any(
            word in line for word in ("尚未", "没", "未动手", "不开工", "不动手", "未开工")):
        return
    if "直接回复" in scene and not ("回复" in line and ("没" in line or "未" in line)):
        return
    return line


def qq_copy(text, group, deadline):
    teacher = teacher_for(group)
    original = maintenance_notice(text, teacher)
    phrase = None
    if model_notices(group):
        try:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                phrase = fresh_line(original, teacher, remaining)
        except Exception:
            pass  # Fail back to the local wording, never include CLI diagnostics.
        current = teacher_for(group)
        if teacher != current or time.monotonic() > deadline or not model_notices(group):
            return maintenance_notice(text, current), None
    return original, phrase


def prepare_notice(writers, text, group):
    """Generate out of order, then collect in delivery order within one budget."""
    deadline = time.monotonic() + 10
    result = writers.submit(qq_copy, text, group, deadline)

    def collect():
        try:
            old, phrase = result.result(timeout=max(0, deadline - time.monotonic()))
        except Exception:
            result.cancel()
            old, phrase = None, None
        # Another reply may have been slow. Always look up the recipient
        # again at delivery, even for text rendered while the switch was off.
        local = maintenance_notice(text, teacher_for(group))
        if (old != local or not phrase or time.monotonic() > deadline
                or not model_notices(group)):
            return local, None
        return local, phrase

    return collect


def card_authorized(owner, bot, room, auto):
    """A queued public issue notice must still belong to this owner and this room."""
    import classroom
    try:
        _, live, book, _ = classroom.context()
        if (not qq_maintenance() or int(live["owner"]) != owner or int(live["bot"]) != bot
                or book["defaults"].get("githubIssues") is not True
                or classroom.enabled(book, "selfReview", default=False) != auto):
            return False
        if room is None:
            return classroom.enabled(book, "faultIssues")
        return str(room) in live["groups"] and classroom.enabled(book, "groupSuggestions", room)
    except Exception:
        return False


def dispatch(conn, pool, running, decisions, hub=None):
    lock = threading.Lock()
    github = github_actions.Session()
    discussion = dialogue.Discussion()
    # Keep slow model calls out of the reader, job lock and socket lock.
    with (conn.makefile("r", encoding="utf8") as events,
          concurrent.futures.ThreadPoolExecutor(3) as writers,
          concurrent.futures.ThreadPoolExecutor(1) as outbox):
        def deliver(collect, group, preview, enabled):
            try:
                message, phrase = collect()
                # Never redirect a queued message. The listener has a second
                # recipient check on its original, authenticated QQ connection.
                if enabled != qq_maintenance():
                    return
                if group is not None and (preview is not None or type(group) is not int or group <= 0):
                    return
                with lock:
                    payload = {"text": message}
                    if group:
                        payload["group_id"] = group
                    elif preview is not None:
                        payload["github_preview"] = preview
                    if phrase:
                        payload["phrase"] = phrase
                    elif len(payload) == 1:
                        payload = message
                    conn.sendall((json.dumps(payload) + "\n").encode())
            except (ValueError, OSError):
                feed.emit("add","error","QQ 连接已断开，回复未送达")
                print("reply lost, check status", flush=True)

        def respond(text, *, group, preview=None):
            try:
                enabled = qq_maintenance()
                pending = prepare_notice(writers, text[:1800], group)
                outbox.submit(deliver, pending, group, preview, enabled)
            except RuntimeError:
                feed.emit("add","error","QQ 连接已断开，回复未送达")

        def link_parts(packet):
            if qq_maintenance():
                with lock:
                    conn.sendall((json.dumps({"parts": packet}) + "\n").encode())

        def send_card(number, title, event=None):
            import classroom
            _, live, book, _ = classroom.context()
            owner, bot = int(live["owner"]), int(live["bot"])
            if not (decisions and qq_maintenance() and book["defaults"].get("githubIssues") is True):
                return False
            room = origin = None
            if event:
                room, origin = event["group_id"], event["id"]
                if (owner != event["owner"] or bot != event["bot"] or room == decisions.group
                        or str(room) not in live["groups"] or not classroom.enabled(book, "groupSuggestions", room)):
                    return False
            elif not classroom.enabled(book, "faultIssues"):
                return False
            auto = classroom.enabled(book, "selfReview", default=False)
            note = ("同意后将测试，通过独立复核可自动上线。" if auto
                    else "测试后仍需确认部署。")
            level = dialogue.issue_level(title)
            advice = "建议" if level in ("external","cross") else "也可"
            request = (f"寺子屋待办 · 公开 Issue #{number}\n{title}\n"
                       f"预估难度{DIFFICULTY[level]}。1 小时内仅机器人管理员可直接引用这条待办"
                       f"回复「同意」开工（默认 60 分钟），{advice}回复「同意，不限时」。"
                       + note + "进度发往管理员私聊和工作台。")
            summary = f"建议已登记 · 公开 Issue #{number}\n{title}\n已转交管理员选择是否开工。"
            direct_copy = prepare_notice(writers, request, None)
            room_copy = prepare_notice(writers, request, room) if room else None

            def post():
                direct = styled_notice(*direct_copy())
                packet = dict(todo=number, room=room, origin=origin, direct=direct,
                              mention=direct, summary=direct)
                if room_copy:
                    # The listener chooses exactly one of the two room variants
                    # after verifying membership. Neither has the owner's tone.
                    local, phrase = room_copy()
                    packet["mention"] = styled_notice(local, phrase)
                    packet["summary"] = styled_notice(maintenance_notice(summary, local == maintenance_notice(request, True)), phrase)
                if (room is not None and room == decisions.group) or not card_authorized(owner, bot, room, auto):
                    return
                decisions.desk.issued(number, room, owner, bot, auto=auto)
                with lock:
                    conn.sendall((json.dumps(packet) + "\n").encode())
            outbox.submit(post)
            return True

        def confirm_card(event, ticket, words, requirement, item, answer):
            """Runs on the serialized worker. Do not block incoming cancellations or hold JOB_LOCK."""
            try:
                verdict = dialogue.time_verdict(words, "待办卡", event.get("group_id"))
                if verdict not in ("normal","unlimited"):
                    return answer(dialogue.TIME_HOLD)
                import suggestions
                state = read(STATE)
                if (not qq_maintenance() or JOURNAL.exists() or state.get("paused")
                        or any((state.get(k) or {}).get("expires",0)>time.time() for k in ("draft","pending"))
                        or suggestions.select(item["from_todo"])!=requirement
                        or not decisions.desk.approve(event,ticket=ticket)):
                    return answer("没能再次核对这条待办，未开工。请在工作台确认。")
                item["allow_review"] &= event["allow_review"]
                if verdict=="unlimited":
                    item["duration"]="unlimited"
            except Exception:
                return answer("这条待办没有完成确认，请先核对工作台。")
            execute(item,answer)

        def approve_card(event):
            import suggestions
            answer = partial(respond, group=None)
            try:
                event = dict(event)
                if "duration" in event and (event["duration"]!="unlimited" or "phrase" in event):
                    return
                if "phrase" in event and (not isinstance(event["phrase"],str) or not dialogue.control_phrase(event["phrase"])):
                    return
                duration, words = event.pop("duration",None), event.pop("phrase",None)
                original = dict(event)
                ticket = decisions and decisions.desk.approve(event, deferred=bool(words))
                if not ticket:
                    return
                with JOB_LOCK:
                    if not qq_maintenance():
                        return answer("QQ 维护入口已关闭，没有开始维护。")
                    if JOURNAL.exists() or not running[0].done():
                        return answer("当前维护正忙。待办已保留，稍后请在工作台选择。")
                    state = read(STATE)
                    if state.get("paused") or any((state.get(k) or {}).get("expires", 0) > time.time()
                                                  for k in ("draft", "pending")):
                        return answer("请先处理已有任务，再从工作台选择待办。")
                    number = event["approve_todo"]
                    requirement = suggestions.select(number)
                    if not requirement:
                        return answer("这条待办已失效或已处理，没有开工。请核对工作台。")
                    # The private task only receives our verified, locally rendered template.
                    # Do not route the original room, message contents or quoted payload.
                    item = dict(id=f"todo:{number}:{event['id']}", from_todo=number,
                                allow_review=event["allow_review"], text="/维护 修改 " + requirement)
                    if words:
                        running[0] = pool.submit(confirm_card, original, ticket, words, requirement, item, answer)
                    else:
                        if duration:
                            item["duration"] = duration
                        running[0] = pool.submit(execute, item, answer)
                    running[0].add_done_callback(lambda _: restore(answer) if JOURNAL.exists() else None)
            except Exception:
                answer("这条待办没有完成确认，请先核对工作台。")

        for line in events:
            event = json.loads(line)
            # Only the private listener socket feeds this gate. Do not pass requests or
            # drafts to the maintenance dialogue, web hub, persistent ledger or chat.
            if "approve_todo" in event:
                # Reserve the same friend reply once, before any slow work.
                # Only the existing card checks below can authorize the todo.
                if decisions and event.get("group_id") is None:
                    finish = decisions.begin({"id":event["id"]})
                    if finish:
                        finish(True)
                if event.get("group_id") is None:
                    discussion.clear()
                approve_card(event)
                continue
            if "classroom" in event:
                if decisions:
                    decisions.desk.offer(event)
                    # A scoped setting in the setup room is never also a coding request.
                    if event.get("group_id") == decisions.group and event.get("classroom") == "setting":
                        finish = decisions.begin(event)
                        if finish:
                            finish("chat")
                continue
            if "github_ack" in event:
                github.acknowledge(event)
                continue
            if "github" in event:
                if not github_actions.trusted_envelope(event):
                    continue
                discussion.clear()
                answer = partial(respond, group=None)
                with JOB_LOCK:
                    if not qq_maintenance():
                        answer("QQ 维护入口已关闭，无法执行 GitHub 操作。")
                    elif not running[0].done() or JOURNAL.exists():
                        answer("维护服务正在处理任务，GitHub 操作未执行。请稍后重试。")
                    else:
                        running[0] = pool.submit(github.receive, event, answer)
                continue
            if event.get("ready"):
                if decisions:
                    from suggestions import faults
                    decisions.desk.notify = faults.notify = send_card
                    decisions.bind_delivery(link_parts)
                if hub:
                    hub.attach(respond)
                print("OneBot verified, private maintenance online", flush=True)
                if event.get("group_enabled"):
                    print("Owner mention maintenance enabled", flush=True)
                continue
            if event.get("undelivered"):
                feed.emit("add","error","QQ 未确认送达，请在原会话查看状态")
                print("maintenance send not acknowledged", flush=True)
                continue
            # Bind this request's destination even if another chat sends a command while it runs.
            send = partial(respond, group=event.get("group_id"))
            decide = None
            if event.get("group_id") is None and not event.get("natural"):
                discussion.clear()
            if event.get("natural"):
                decide = decisions.begin(event) if decisions else None
                if not decide:
                    continue
            if not qq_maintenance():
                discussion.clear()
                claimed = not hasattr(decide, 'screen') and disabled_request(event)
                if (not decide or decide(claimed)) and claimed:
                    send("QQ 维护入口已关闭，请在管理台的维护工作台操作。")
                continue
            with JOB_LOCK:
                if not running[0].done() or JOURNAL.exists() and decide:
                    message = busy_reply(event,decide,send)
                    if message:
                        workbench.record("assistant", message)
                        send(message)
                elif JOURNAL.exists():
                    send("正在恢复上个版本，暂时锁定维护。")
                    running[0] = pool.submit(restore, send)
                else:
                    if event.get("group_id") is None and decide:
                        running[0] = pool.submit(execute, event, send, decide, discussion)
                    else:
                        running[0] = pool.submit(execute, event, send, decide)
                    running[0].add_done_callback(lambda _, reply=send: restore(reply) if JOURNAL.exists() else None)


def restore(reply):
    while JOURNAL.exists():
        try:
            recover()
            reply(read(STATE)["status"])
        except Exception:
            print("recovery incomplete; retry in 30s", flush=True)
            time.sleep(30)


def start_config_reload(submit):
    # An optional private .env is watched on the host. Coalesce editor saves,
    # validate the generated settings, then apply only changed files and
    # services. Hot readers need no restart. Failed checks restore old files.
    folder = ROOT / "reload"
    if not folder.exists():
        return
    try:
        import controller
        from listener import aliases
        operator = ROOT / "operator"
        for path in (ROOT, folder, operator, operator / "deploy"):
            if (not path.is_dir() or path.resolve() != path or path.stat().st_uid != os.getuid()
                    or path.stat().st_mode & 0o077):
                raise PermissionError
        sys.path.insert(0, str(operator))
        try:
            from deploy import config_reload
            if Path(config_reload.__file__).resolve() != operator / "deploy/config_reload.py":
                raise PermissionError
        finally:
            sys.path.pop(0)
        config_reload.start(controller, aliases, submit)
    except Exception:
        print("Cirno config reload unavailable", flush=True)


def main():
    with (ROOT / "lock").open("a") as lock, concurrent.futures.ThreadPoolExecutor(1) as pool:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for name in ("model", "build", "python", "smoke"):
            try:
                run("rm", "-f", "cirno-maint-" + name, timeout=20)
            except Failure:
                pass
        restore(lambda _: None)
        import direct_release
        direct_release.startup()
        state = read(STATE)
        dialogue.restore_draft(state)
        if state["status"] in ("正在生成修改", "确认已消费，等待部署结果"):
            state["status"] = "上次任务已中断，请重新提交"
            save(STATE, state)
        ticket = state.get("publication")
        resume = bool(ticket and not state.get("pending") and ticket.get("done") is True
                      and ticket.get("note",{}).get("status")=="waiting")
        if ticket and not state.get("pending") and not ticket["done"] and ticket["message"]=="GitHub 等待同步":
            publish_active()
            state = read(STATE)
        feed.start(ROOT.parent, state)
        decisions = dialogue.start()
        # Keep both control sockets available while the same single worker
        # finishes a confirmed publication. No QQ message is sent on startup.
        running = [pool.submit(complete_publication,state) if resume else pool.submit(lambda: None)]
        def submit_side_task(fn, *args):
            # c.ask shares an isolated CLI slot with maintenance. Never run both.
            with JOB_LOCK:
                if JOURNAL.exists() or not running[0].done():
                    return None
                running[0] = pool.submit(fn, *args)
                return running[0]

        if decisions:
            decisions.desk.submit = submit_side_task
        hub = workbench.Hub(pool, running, execute, restore, decisions.group if decisions else None)
        workbench.start(hub)
        start_config_reload(submit_side_task)

        def watch_publication():
            while True:
                time.sleep(10)
                try:
                    direct_release.poll(pool,running)
                    from suggestions import faults
                    if decisions:
                        decisions.desk.prune()
                        faults.poll(submit_side_task)
                except Exception as exc:
                    print("Workshop receipt check unavailable",type(exc).__name__,flush=True)
                try:
                    import retention
                    retention.poll(pool, running)
                except Exception as exc:
                    print("Cirno retention deferred", type(exc).__name__, flush=True)

        threading.Thread(target=watch_publication,daemon=True).start()
        while True:
            try:
                if running[0].done():
                    production()
                listen(pool, running, decisions, hub)
            except Exception as exc:
                print("listener interrupted", type(exc).__name__, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
