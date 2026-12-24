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
import time

from controller import (JOURNAL, ROOT, STATE, Failure,
                        busy_control, command, production, publish_active, read, recover, run, save)


def execute(event, reply, decide=None):
    state = read(STATE)
    group = event.get("group_id")
    key = f"group:{group}:{event['id']}" if group else event["id"]
    if key in state["seen"]:
        if decide:
            decide(True)
        return

    def mark():
        state["seen"] = (state["seen"] + [key])[-256:]
        save(STATE, state)

    try:
        if event.get("natural"):
            def reserve(taken):
                if decide(taken):
                    mark()
                    return True
                return False
            result = dialogue.route(state,event,reply,reserve)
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


def listen(pool, running, decisions):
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
                    dispatch(conn, pool, running, decisions)
        finally:
            path.unlink(missing_ok=True)


def dispatch(conn, pool, running, decisions):
    lock = threading.Lock()
    with conn.makefile("r", encoding="utf8") as events:
        def respond(text, *, group):
            try:
                with lock:
                    payload = {"group_id": group, "text": text[:1800]} if group else text[:1800]
                    conn.sendall((json.dumps(payload) + "\n").encode())
            except (ValueError, OSError):
                print("reply lost, check status", flush=True)

        for line in events:
            event = json.loads(line)
            if event.get("ready"):
                print("OneBot verified, private maintenance online", flush=True)
                if event.get("group_enabled"):
                    print("Owner mention maintenance enabled", flush=True)
                continue
            if event.get("undelivered"):
                print("maintenance send not acknowledged", flush=True)
                continue
            # Bind this request's destination even if another chat sends a command while it runs.
            send = partial(respond, group=event.get("group_id"))
            decide = None
            if event.get("natural"):
                decide = decisions.begin(event) if decisions else None
                if not decide:
                    continue
            if not running[0].done() or JOURNAL.exists() and decide:
                message = busy_reply(event,decide)
                if message:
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
        state = read(STATE)
        if state["status"] in ("正在生成修改", "确认已消费，等待部署结果"):
            state["status"] = "上次任务已中断，请重新提交"
            save(STATE, state)
        ticket = state.get("publication")
        if ticket and not ticket["done"] and not state.get("pending") and ticket["message"] == "GitHub 等待同步":
            publish_active()
        feed.start(ROOT.parent, read(STATE))
        decisions = dialogue.start()
        running = [pool.submit(lambda: None)]
        while True:
            try:
                if running[0].done():
                    production()
                listen(pool, running, decisions)
            except Exception as exc:
                print("listener interrupted", type(exc).__name__, flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
