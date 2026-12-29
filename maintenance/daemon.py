"""One job at a time. The listener keeps working across bot restarts."""
import concurrent.futures
import fcntl
from functools import partial
import json
import os
import socket
import struct
import threading
import dialogue
import feed
import workbench
import time
import tomllib
from pathlib import Path
from listener import maintenance_notice

from controller import (JOB_LOCK, JOURNAL, ROOT, STATE, Failure,
                        busy_control, command, complete_publication, production, publish_active, read, recover, run, save)


def execute(event, reply, decide=None):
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
            def reserve(taken):
                if decide(taken):
                    mark()
                    return True
                return False
            result = dialogue.route(state,event,reply,reserve)
            if not result and event.get("web"):
                workbench.record("web", event["text"])
                result = "我没识别到维护需求。请说明要修改的功能或补充条件。"
        else:
            mark()
            result = command(state, event["text"], reply, group=group)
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


def busy_reply(event, decide):
    text = event["text"].strip().rstrip("。！!？? ")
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
    # Keep ordinary chat and drawing available. Never release a confirmation
    # code, a quoted operation or an explicit control to the chat model.
    text = event["text"].strip().rstrip("。！!？? ")
    return (not event.get("natural") or text.startswith(("/维护", "确认部署", "查看差异", "补充：", "补充:"))
            or text in dialogue.PROGRESS + dialogue.STOP + dialogue.RESUME
            or "维护" in text or (event.get("quote") and dialogue.approved(text))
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


def dispatch(conn, pool, running, decisions, hub=None):
    lock = threading.Lock()
    with conn.makefile("r", encoding="utf8") as events:
        def respond(text, *, group):
            try:
                with lock:
                    # Keep canonical status, diffs and the web feed intact. Reserve
                    # the listener's remaining space for the presentation layer.
                    message = maintenance_notice(text[:1800], teacher_for(group))
                    if group:
                        payload = {"text": message}
                        payload["group_id"] = group
                    else:
                        payload = message
                    conn.sendall((json.dumps(payload) + "\n").encode())
            except (ValueError, OSError):
                feed.emit("add","error","QQ 连接已断开，回复未送达")
                print("reply lost, check status", flush=True)

        for line in events:
            event = json.loads(line)
            if event.get("ready"):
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
            if event.get("natural"):
                decide = decisions.begin(event) if decisions else None
                if not decide:
                    continue
            if not qq_maintenance():
                claimed = disabled_request(event)
                if (not decide or decide(claimed)) and claimed:
                    send("QQ 维护入口已关闭，请在管理台的维护工作台操作。")
                continue
            with JOB_LOCK:
                if not running[0].done() or JOURNAL.exists() and decide:
                    message = busy_reply(event,decide)
                    if message:
                        workbench.record("assistant", message)
                        send(message)
                elif JOURNAL.exists():
                    send("正在恢复上个版本，暂时锁定维护。")
                    running[0] = pool.submit(restore, send)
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
        hub = workbench.Hub(pool, running, execute, restore, decisions.group if decisions else None)
        workbench.start(hub)

        def watch_publication():
            while True:
                time.sleep(10)
                try:
                    direct_release.poll(pool,running)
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
