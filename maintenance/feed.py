"""A bounded, one-way projection of maintenance events for the LAN console."""
import json
import os
import re
import subprocess
import threading
import time

import watch

sink = None
LIMIT = 180


def emit(method, *args):
    # Monitoring must never change a maintenance or rollback result.
    if sink is not None:
        try:
            getattr(sink, method)(*args)
        except Exception:
            pass


def start(app, state):
    global sink
    sink = Feed(app / "access" / "private" / "maintenance.json")
    emit("restore", state)

    def heartbeat():
        while True:
            time.sleep(10)
            emit("tick")
    threading.Thread(target=heartbeat, daemon=True).start()


def execute(argv, *, budget=None, **options):
    """Keep a single child and its partial output across approved extensions."""
    if budget is None:
        return subprocess.run(argv, **options)
    timeout = options.pop("timeout")
    hard_stop = time.monotonic() + timeout if timeout is not None else None
    data = options.pop("input", None)
    if data is not None:
        options["stdin"] = subprocess.PIPE
    if options.pop("capture_output", False):
        options.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if budget() <= 0:
        raise subprocess.TimeoutExpired(argv, 0)
    with subprocess.Popen(argv, **options) as child:
        try:
            while True:
                left = budget()
                if hard_stop is not None:
                    left = min(left, hard_stop - time.monotonic())
                if left <= 0:
                    raise subprocess.TimeoutExpired(argv, timeout or 0)
                try:
                    stdout, stderr = child.communicate(data, timeout=left)
                except subprocess.TimeoutExpired:
                    # communicate retains the bytes and offset. Never send stdin twice.
                    data = None
                    continue
                return subprocess.CompletedProcess(argv, child.returncode, stdout, stderr)
        except BaseException:
            child.kill()
            raise


def capture(argv, mode, **options):
    """Drain JSONL as it arrives. Keep the original stdout for the schema parser."""
    chunks = []
    read_fd, write_fd = os.pipe()

    def drain():
        with os.fdopen(read_fd, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                chunks.append(line)
                emit("event", mode, line)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        result = execute(argv, stdout=write_fd, stderr=subprocess.PIPE, **options)
    except BaseException:
        os.close(write_fd)
        # A child of sudo may retain stdout until container cleanup.
        reader.join(timeout=1)
        raise
    os.close(write_fd)
    reader.join()
    result.stdout = "".join(chunks)
    return result


class Feed:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.observed = None
        self.reset()

    def reset(self):
        self.expires = 0
        self.data = dict(phase="idle", rounds=0, lines=0, retry=0, events=[])

    def restore(self, state):
        old = watch.read(self.path)
        if old.get("phase") in watch.LABELS and isinstance(old.get("events"), list):
            self.data = old
        self.state(state)
        self.write()

    def write(self):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def tick(self):
        with self.lock:
            if self.expires and self.expires <= time.time():
                self.expires = 0
                self.add("status", "候选已过期，未部署", "idle")
            elif self.path.exists():
                self.path.touch()
            else:
                self.write()

    def add(self, kind, text, phase=None):
        with self.lock:
            if phase:
                self.data["phase"] = phase
            rows = self.data["events"]
            if rows and (rows[-1]["kind"], rows[-1]["text"]) == (kind, text):
                return
            rows.append(dict(at=int(time.time()), kind=kind, text=text))
            del rows[:-LIMIT]
            self.write()

    def conversation(self):
        with self.lock:
            self.reset()
            self.write()

    def stage(self, phase, rounds, lines, retry):
        with self.lock:
            if phase == "start":
                discussion = [r for r in self.data["events"] if r["kind"] in ("web","onebot","assistant")]
                self.reset()
                self.data["events"] = discussion[-32:]
            self.data.update(rounds=rounds, lines=lines, retry=retry)
            title = watch.LABELS[phase]
            if phase == "model":
                title = f"第 {rounds} 轮 · {title}"
            self.add("status", title, phase)

    def state(self, state):
        status = state.get("status", "")
        pending = state.get("pending")
        with self.lock:
            publication = state.get("publication") or {}
            note = publication.get("note", {}).get("status")
            marker = (status, (pending or {}).get("id"), publication.get("message"), publication.get("done"), note)
            if self.observed == marker:
                return
            self.observed = marker
            self.expires = (pending or {}).get("expires", 0)
            if state.get("draft"):
                return
            if pending:
                phase = "ready" if self.expires > time.time() else "idle"
            elif status == "确认已消费，等待部署结果":
                phase = "deploy"
            elif "已自动回滚" in status or status.startswith("已回滚"):
                return self.add("error", "已自动回滚", "failed")
            elif status.startswith("部署成功"):
                ticket = state.get("publication") or {}
                message = watch.LABELS["online"]
                if ticket:
                    message += " · GitHub " + ("已同步" if ticket.get("done") else
                        "等待同步" if ticket.get("message") == "GitHub 等待同步" else "同步未确认")
                    if ticket.get("done") and note:
                        import workshop
                        message += " · " + workshop.status_text(ticket["note"])
                return self.add("status", message, "online")
            elif status.startswith("已取消"):
                phase = "cancel"
            elif status.startswith("候选已过期"):
                phase = "idle"
            elif status.startswith(("上次任务已中断", "部署前检查失败", "本次维护未完成")):
                phase = "failed"
            else:
                return
            self.add("status", watch.LABELS[phase], phase)

    def safe(self, text):
        import publisher
        if not isinstance(text, str) or not text.strip() or len(text) > 1600:
            return False
        if re.search(r"确认码|确认部署|凭据|口令|密码|密钥|[a-fA-F0-9]{10,}|[<>{}]", text) or any(ord(ch)<32 and ch!="\n" for ch in text):
            return False
        try:
            publisher.screen_unreviewed(text, publisher.private_literals())
        except Exception:
            return False
        return True

    def files(self, kind, paths, location=""):
        import controller
        valid = [p for p in paths if controller.EDITABLE.fullmatch(p)]
        label = "、".join(valid)
        if label and self.safe(label):
            self.add(kind, label + location)

    def event(self, mode, line):
        # Explicit allowlist. Never relay reasoning, tool arguments, patches,
        # raw stderr, privacy verdicts, research notes or chat classification.
        mode, previous = mode if isinstance(mode, tuple) else (mode, None)
        e = json.loads(line)
        tag = e.get("type")
        if tag == "turn.started":
            import controller
            start = f"codex exec --model gpt-6.3-astra --effort {controller.EDIT_EFFORT} --json"
            self.add("cli", {"maintenance":start + (" · 续接本次维护" if previous else ""),
                "research":"codex exec --effort low --json · 资料检索",
                "privacy":"codex exec --model gpt-6.3-astra --effort medium --json · 隐私复核"}[mode])
        elif tag == "turn.completed":
            import controller
            _, stats = controller.read_cli_events(line)
            stats = controller.turn_usage(stats, previous)
            if stats:
                self.add("usage", "输入 {input:,}  ·  缓存 {cached:,}  ·  输出 {output:,} Token".format(**stats))
        elif tag in ("turn.failed", "error"):
            self.add("error", "Codex CLI 返回错误")
        elif tag == "item.completed" and mode == "maintenance":
            item = e["item"]
            if item["type"] != "agent_message":
                return
            try:
                parsed = json.loads(item["text"])
            except ValueError:
                # Partial or free-form responses may contain unreviewed code.
                return
            # Only relay read-only progress now. The controller releases the
            # final summary after checking the complete patch.
            if isinstance(parsed,dict) and parsed.get("reads") and parsed.get("edits")==[]:
                self.answer(parsed.get("summary"))

    def answer(self, summary):
        if summary:
            self.add("answer", summary.strip() if self.safe(summary) else "这段输出已由隐私检查隐藏")

    def test(self, name, result):
        labels = dict(rust="Rust", plugins="插件", image="镜像构建", smoke="模拟 QQ")
        if name not in labels:
            return
        for line in (result.stdout + "\n" + result.stderr).splitlines():
            if re.fullmatch(r"test result: (?:ok|FAILED)\. \d{1,4} passed; \d{1,4} failed; .*", line):
                self.add("test", "; ".join(line.split("; ")[:2]))
            elif re.fullmatch(r"Ran \d{1,4} tests? in \d{1,4}\.\d{1,4}s", line):
                self.add("test", line)
        self.add("error" if result.returncode else "test",
                 labels[name] + ("未通过" if result.returncode else "通过"))
