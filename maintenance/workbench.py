"""Authenticated admin console bridge. Only fixed maintenance actions enter the QQ worker."""
import json
import os
import secrets
import socket
import socketserver
import struct
import threading
import time

import controller as c
import dialogue
import feed
import source_grant

CONFIRM = "/维护 确认"


def record(kind, text):
    if not feed.sink:
        return
    if text.startswith(("确认部署", "/维护 确认")):
        text = "确认部署"
    if text.startswith(("候选 ", "人设来源 GitHub main", "差异 ")):
        return  # Separate, authenticated candidate review. Never log confirmation codes.
    if not feed.sink.safe(text):
        text = "已隐藏可能含敏感信息的消息"
    feed.emit("add", kind, text)


def supplement(text, group, source):
    with c.JOB_LOCK:
        work = c.ACTIVE_JOB
        if not work or work.cancelled or work.group != group:
            return "请在原会话补充正在运行的任务。"
        if (not text or len(text)>1200 or dialogue.is_private(text) or
                sum(map(len, work.additions))+len(text)>3000 or len(work.additions)>=8):
            return "未接收补充，请检查长度、隐私或等待当前步骤完成。"
        work.additions.append(text)
        record(source, text)
        return "已接收补充。当前步骤结束后会合并要求，重新生成并测试。"


def redacted(diff):
    import publisher
    denied = publisher.private_literals()
    lines = []
    for line in c.source_view(diff, denied=denied)[0].splitlines():
        try:
            publisher.screen_unreviewed(line, denied, code_preview=True)
            lines.append(line)
        except publisher.Blocked:
            lines.append("[隐私检查已隐藏此行]")
    return "\n".join(lines)


class Hub:
    def __init__(self, pool, running, execute, restore, group):
        self.pool, self.running = pool, running
        self.execute, self.restore = execute, restore
        self.group = group
        self.send = self.last = self.reviewed = None
        self.reference = None
        self.reading = None
        self.revision = secrets.token_urlsafe(18)

    def attach(self, send):
        with c.JOB_LOCK:
            self.send = send

    def view(self, state):
        work = c.ACTIVE_JOB
        draft, pending = state.get("draft"), state.get("pending")
        now = time.time()
        group = None
        item = {}
        if c.JOURNAL.exists():
            mode = "locked"
        elif work:
            group = work.group
            mode = "busy" if work.cancelled else "working"
            if work.unlimited:
                item.update(unlimited=True, elapsed=work.elapsed())
            if work.can_renew():
                item.update(renewal=work.notice, expires=int(now + work.remaining()), canChooseTime=work.allow_unlimited)
        elif not self.running[0].done():
            mode = "busy"
        elif pending and pending["expires"]>now:
            mode, group = "pending", pending.get("group_id")
            item.update(candidate=pending["id"], expires=pending["expires"],
                        revisable=bool(pending.get("requirement")))
        elif draft and draft["expires"]>now:
            mode, group = "draft", draft["group"]
            safe = feed.sink.safe(draft["plan"])
            item.update(plan=draft["plan"] if safe else "方案已隐藏，请在 QQ 核对",
                        ready=draft["ready"], expires=draft["expires"], unlimited=draft.get("unlimited") is True,
                        canChooseTime=draft.get("kind") != "persona" and draft["ready"])
            item["canReference"] = bool(safe and source_grant.permitted(draft))
            if safe and draft.get("difficulty") in c.DIFFICULTY and draft["ready"]:
                item["difficulty"] = c.DIFFICULTY[draft["difficulty"]]
                item["suggestUnlimited"] = draft["difficulty"] in ("cross","external","migration")
        elif state.get("paused"):
            mode, group = "paused", state["paused"]["group"]
            if state["paused"].get("intervals"):
                item["renewal"] = c.describe(state)
                item["canChooseTime"] = state["paused"].get("allow_unlimited") is True
        else:
            mode = "idle"
            item["canChooseTime"] = True
        if group is not None and group != self.group:
            mode, item = "locked", {}
        # The start button must describe the same deployment mode the worker receives.
        try:
            import classroom
            auto = classroom.enabled(classroom.context()[2], "selfReview", default=False)
        except Exception:
            auto = False
        signature = (mode, group, draft, pending, state.get("active"), work, auto,
                     item.get("renewal"), item.get("unlimited"), (state.get("paused") or {}).get("since"))
        if signature != self.last:
            self.last, self.reviewed = signature, None
            self.reference = None
            self.revision = secrets.token_urlsafe(18)
        return dict(mode=mode, revision=self.revision, online=bool(self.send), selfReview=auto,
                    room="group" if group else "private", allowGroup=bool(self.group), **item)

    def reply(self, group, text):
        # Resolve the listener at send time, including after a QQ reconnect.
        send = self.send
        if send:
            send(text, group=group)
        else:
            feed.emit("add", "error", "QQ 连接已断开，请重连后查看维护状态")

    def preview(self,packet):
        # Snapshot comparison may be slow. Do not prevent a QQ cancellation,
        # progress polling or a plan change while checking the projection.
        initial=packet["op"] in ("sourceList","debugList")
        with c.JOB_LOCK:
            state=c.read(c.STATE)
            view=self.view(state)
            if (self.reading or not self.send or view["mode"]!="draft" or not view.get("canReference")
                    or not packet.get("principal") or packet.get("room")!=view["room"]
                    or packet.get("revision")!=self.revision):
                return dict(error=source_grant.STALE)
            try:
                if initial:
                    self.reference=source_grant.Review(state,self.revision,packet["principal"],
                                                       debug=packet["op"]=="debugList")
                probe=self.reference
                c.require(probe,source_grant.STALE)
                if not initial:
                    probe.check(state,self.revision,packet)
                    probe.grant=probe.approval=None
                self.reading=probe
            except c.Failure:
                return dict(error=source_grant.STALE)
        try:
            response=probe.list(state) if initial else probe.view(state,packet)
            with c.JOB_LOCK:
                latest=c.read(c.STATE)
                view=self.view(latest)
                c.require(self.reference is probe and self.send and view.get("canReference"),source_grant.STALE)
                probe.check(latest,self.revision,dict(packet,ticket=probe.token))
                return response
        except Exception as exc:
            with c.JOB_LOCK:
                probe.grant=probe.approval=None
                if initial and self.reference is probe:
                    self.reference=None
            return dict(error=(source_grant.DENIED if isinstance(exc,c.Failure)
                               and str(exc)==source_grant.DENIED else source_grant.STALE))
        finally:
            with c.JOB_LOCK:
                self.reading=None

    def handle(self, packet):
        if packet.get("op") in ("sourceList","debugList","sourcePreview"):
            return self.preview(packet)
        with c.JOB_LOCK:
            state = c.read(c.STATE)
            view = self.view(state)
            op = packet.get("op")
            if op == "view":
                import publisher
                import workshop_audit
                view["noteReviews"] = workshop_audit.recent(publisher.ROOT)
                try:
                    import suggestions
                    view["todos"] = suggestions.todos()
                except Exception:
                    view["todoUnavailable"] = True
                last_note = (state.get("publication") or {}).get("note") or {}
                if last_note.get("audit_missing"):
                    view["noteReviewUnavailable"] = True
                return view
            if packet.get("revision") != self.revision:
                return dict(error="任务已变化，请核对最新状态后再操作")
            mode = view["mode"]
            if op == "review" and mode == "pending":
                pending = state["pending"]
                self.reviewed = self.reviewed or secrets.token_urlsafe(20)
                return dict(candidate=pending["id"], diff=redacted(pending["diff"]),
                            review=self.reviewed, expires=pending["expires"])
            if not self.send:
                return dict(error="QQ 维护连接暂不可用，未执行操作")
            room = packet.get("room")
            if room not in ("private","group") or (room=="group" and not self.group):
                return dict(error="请选择可用的会话")
            if mode!="idle" and view["room"] != room:
                return dict(error="请在原会话操作")
            group = self.group if room=="group" else None
            duration = packet.get("duration")
            text = packet.get("text", "")
            grant = None
            if op in ("sourceStart","sourceClose"):
                if mode!="draft" or not view.get("canReference") or not packet.get("principal"):
                    return dict(error=source_grant.STALE)
                try:
                    c.require(self.reference,source_grant.STALE)
                    self.reference.check(state,self.revision,packet)
                    if op=="sourceClose":
                        self.reference=None
                        return dict(closed=True)
                    c.require(self.reading is None,source_grant.STALE)
                    check,self.reference=self.reference,None
                    grant=check.take(packet)
                    op="start"
                except Exception as exc:
                    return dict(error=(source_grant.DENIED if isinstance(exc,c.Failure)
                                       and str(exc)==source_grant.DENIED else source_grant.STALE))
            if op in ("say", "revise"):
                if not isinstance(text, str) or not 0<len(text.strip())<=1200:
                    return dict(error="请输入不超过 1200 字的需求")
                text = text.strip()
                if (text.startswith(("/", "确认部署")) or dialogue.is_private(text)
                        or any(ord(ch)<32 and ch!="\n" for ch in text)):
                    return dict(error="请用自然语言描述需求，勿填写凭据、确认码或指令")
            if op=="say" and text.rstrip("。！! ") in dialogue.RENEW:
                op = "resume"
                if not view.get("renewal"):
                    return dict(error="当前没有等待续期的维护任务")
                if "duration" not in packet:
                    duration = "unlimited" if text.rstrip("。！! ") in dialogue.OPEN_RENEW else "hour"
            if "duration" in packet and (
                    duration not in ("hour", "unlimited") or not view.get("canChooseTime")
                    or not (op=="say" and mode in ("idle","draft") or op=="start" and mode=="draft"
                            or op=="resume" and view.get("renewal"))):
                return dict(error="此操作不能选择时限，请核对当前任务")
            if op=="resume" and duration=="unlimited" and not view.get("canChooseTime"):
                return dict(error="旧任务仍按每次 60 分钟续期")
            renew = "/维护 续期不限时" if duration=="unlimited" else "/维护 续期"
            if mode=="working" and op in ("say","cancel","resume"):
                if op=="resume":
                    if not view.get("renewal"):
                        return dict(error="当前不在续期时段")
                    result = c.busy_control(renew, group)
                elif op=="say" and view.get("renewal") and dialogue.control_phrase(text):
                    def heard(result):
                        record("assistant",result)
                        self.reply(group,result)
                    result = dialogue.check_renewal(text, group, heard, quote=None,
                                                    supplement=lambda: supplement(text, group, "web"))
                    if not result:
                        self.revision = secrets.token_urlsafe(18)
                        return dict(accepted=True)
                elif op=="say":
                    result = supplement(text, group, "web")
                else:
                    result = c.busy_control("取消维护", group)
                self.revision = secrets.token_urlsafe(18)
                record("assistant", result)
                self.reply(group, result)
                return dict(accepted=True)
            if mode in ("busy","locked","working"):
                return dict(error="该步骤暂时不能操作，请稍后再试")
            natural = False
            revise = False
            if op=="deploy" and mode=="pending":
                if (not self.reviewed or packet.get("review")!=self.reviewed
                        or packet.get("candidate")!=view["candidate"]):
                    return dict(error="请重新核对本次候选差异")
                text = " ".join((CONFIRM, state["pending"]["code"]))
            elif op=="revise" and mode=="pending" and view["revisable"]:
                revise = True
            elif op=="cancel" and mode in ("draft","paused","pending"):
                text = "/维护 取消"
            elif op=="say" and mode=="paused" and view.get("renewal") and dialogue.control_phrase(text):
                natural = True
            elif op=="resume" and mode=="paused":
                text = renew if view.get("renewal") else "/维护 继续"
            elif op=="start" and mode=="draft" and view["ready"]:
                text, natural = "同意", True
            elif op=="say" and mode in ("idle","draft"):
                natural = True
            else:
                return dict(error="操作与当前进度不匹配")
            event = {"id":"web-"+secrets.token_hex(12), "text":text,
                     "web":True, "natural":natural, "revise":revise, "allow_review":view["selfReview"] and grant is None}
            if natural and duration and (mode=="idle" or dialogue.approved(text)
                    or dialogue.control_phrase(text) or dialogue.consent_note(text) is not None):
                event["duration"] = duration
            if group:
                event["group_id"] = group
            self.revision, self.reviewed, self.reference = secrets.token_urlsafe(18), None, None
            send = lambda msg: self.reply(group, msg)
            self.running[0] = self.pool.submit(source_grant.launch, grant, self.execute, event, send,
                                               (lambda v:v is True) if natural else None)
            self.running[0].add_done_callback(lambda _: self.restore(send) if c.JOURNAL.exists() else None)
            return dict(accepted=True)


def start(hub):
    path = c.APP / "access" / "private" / "workbench.sock"
    if path.exists() and not path.is_socket():
        raise PermissionError("workbench")
    path.unlink(missing_ok=True)

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            peer = self.request.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,struct.calcsize("3i"))
            if struct.unpack("3i",peer)[1]!=os.getuid():
                return
            self.request.settimeout(4)
            try:
                line = self.rfile.readline(16*1024)
                if not line.endswith(b"\n"):
                    return
                answer = hub.handle(json.loads(line))
                self.wfile.write(json.dumps(answer,ensure_ascii=False).encode()+b"\n")
            except Exception:
                return

    server = socketserver.ThreadingUnixStreamServer(str(path),Handler)
    server.daemon_threads=True
    path.chmod(0o600)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    return server
