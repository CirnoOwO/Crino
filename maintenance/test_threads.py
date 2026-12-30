"""Synthetic edit sessions. No Docker, account or external service required."""
import json
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import controller as c
import feed
import panel

FILE = "src/main.rs"
PROJECT = {FILE: "original\nother\nlast\n"}


def read(n):
    return dict(reads=[dict(file=FILE, first=n, last=n)], edits=[], summary="")


def change(before="original"):
    return dict(panel=dict(mode="internal",keys=[]),
                edits=[dict(file=FILE, before=before, after="updated")], reads=[], summary="ok")


def events(tid, reply, n):
    usage = dict(input_tokens=n*100, cached_input_tokens=(n-1)*80, output_tokens=n*3)
    return "\n".join(json.dumps(x) for x in [
        dict(type="thread.started", thread_id=tid),
        dict(type="turn.started"),
        dict(type="item.completed", item=dict(type="agent_message", text=json.dumps(reply))),
        dict(type="turn.completed", usage=usage),
    ])


class Threads(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.calls = []
        self.started = []
        self.closed = []
        self.rows = []
        self.answers = []
        self.active = {}
        for ctx in [patch.multiple(c, ROOT=root, APP=root),
                    patch.object(c, "research", return_value=""),
                    patch.object(c, "run", side_effect=self.docker),
                    patch.object(c, "log_usage", side_effect=lambda *a: self.rows.append(a))]:
            ctx.start()
            self.addCleanup(ctx.stop)

    def docker(self, action, *args, **kw):
        if action == "run":
            name = args[args.index("--name")+1]
            self.assertNotIn(name, self.started)
            self.started.append(name)
            self.assertIn("--read-only", args)
            self.assertIn("--rm", args)
            self.assertIn("sleep", args)
            self.assertGreater(int(args[-1]), c.REUSE_FOR + 60*60)
            self.assertTrue(all(args[i+1].endswith(":ro") for i,v in enumerate(args) if v=="-v"))
            self.assertIn(f"{c.ROOT}/author-check.json:/author-check:ro",args)
            self.assertEqual(c.read(c.ROOT/"author-check.json"),c.AUTHOR_SCHEMA)
            self.active[name] = [str(uuid.uuid4()), 0]
            return "ready"
        if action == "rm":
            self.closed.append(args[-1])
            self.active.pop(args[-1])
            return ""
        self.assertEqual(action, "exec")
        name = args[1]
        tid, count = self.active[name]
        self.assertIn("read-only", args)
        self.assertIn("--output-schema", args)
        self.assertNotIn("--last", args)
        self.assertNotIn("--ephemeral", args)
        self.assertEqual(args[args.index("--model")+1], "gpt-6.3-astra")
        self.assertEqual(args[args.index("--effort")+1], "persistent")
        self.assertEqual(kw["timeout"], 60*60)
        self.assertEqual(args[args.index("--web-search")+1], "disabled")
        disabled = {args[i+1] for i,v in enumerate(args) if v=="--disable"}
        self.assertTrue({"apps","image_generation","shell_tool","unified_exec"} <= disabled)
        if count:
            self.assertEqual(args[-3:], ("resume", tid, "-"))
            self.assertTrue({"multi_agent","memories"} <= disabled)
        else:
            self.assertNotIn("resume", args)
            self.assertIn("--no-read-memories", args)
            self.assertIn("--no-subagents", args)
        if args[args.index("--output-schema")+1]=="/author-check":
            self.assertGreater(count,0)
            self.assertIsNone(kw["follow"])
            self.assertTrue(kw["stdin"].startswith(c.AUTHOR_PROMPT))
        self.active[name][1] += 1
        self.calls.append(kw["stdin"])
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return answer(tid)
        return events(tid, answer, count+1)

    def test_author_resumes_final_edit(self):
        allow = dict.fromkeys(c.AUTHOR_FIELDS,True)
        for reply in (allow,dict(allow,no_personal_data=False),dict(allow,no_secrets=1),
                      dict(allow,extra=True),{},None,lambda tid:events(str(uuid.uuid4()),allow,3)):
            thread = c.EditThread()
            self.answers = [read(1),change(),reply]
            try:
                result, diff, summary = c.generate(PROJECT,"fix",work=c.Work(),thread=thread)
                self.assertIn("+updated",diff)
                if reply==allow and type(reply.get("no_secrets")) is bool:
                    self.assertIsNone(c.author_check(thread,diff,summary,()))
                elif type(reply) is dict and reply.get("no_personal_data") is False:
                    self.assertEqual(c.author_check(thread,diff,summary,()),"no_personal_data")
                else:
                    self.assertRaises(c.Failure,c.author_check,thread,diff,summary,())
                visible=json.loads(self.calls[-1].removeprefix(c.AUTHOR_PROMPT))
                self.assertEqual(visible,dict(diff=diff,summary=summary))
            finally:
                thread.close()
            self.assertEqual(self.started,self.closed)
            self.assertRaises(c.Failure,c.author_check,thread,diff,summary,())

    def test_incremental_and_isolated(self):
        for plan in ("first task", "other task"):
            self.answers = [read(1), read(2), change()]
            result, _, _ = c.generate(PROJECT, plan)
            self.assertEqual(result[FILE], "updated\nother\nlast\n")
            a,b,d = self.calls[-3:]
            self.assertIn(plan, a)
            self.assertIn("original", b)
            self.assertNotIn(plan, b)
            self.assertNotIn("original", d)
            self.assertIn("other", d)
            self.assertEqual(self.started, self.closed)
            self.assertEqual([x[-1]["input"] for x in self.rows[-3:]], [100]*3)
            self.assertEqual([x[-1]["cached"] for x in self.rows[-3:]], [0,80,80])
            self.assertEqual([x[-1]["output"] for x in self.rows[-3:]], [3]*3)
        self.assertEqual(len(self.started), 2)

    def test_fresh_retry_after_loss(self):
        for failure in (subprocess.TimeoutExpired(["codex"], 1), c.Failure("failure"),
                        lambda tid: events(str(uuid.uuid4()), change(), 2),
                        lambda tid: events(tid, change(), 2).splitlines()[0]):
            self.answers = [read(1), failure, change()]
            c.generate(PROJECT, "restart")
            self.assertIn("original", self.calls[-1])
            self.assertIn("restart", self.calls[-1])
            self.assertEqual(self.started, self.closed)
            self.assertFalse(self.answers)

    def test_notices_on_resume_and_retry(self):
        self.answers = [read(1), read(2), c.Failure("failure"), change()]
        c.generate(PROJECT, "修复签到插件的成功和失败提示")
        self.assertEqual(len(self.started), 2)
        self.assertEqual(len(self.calls), 4)
        for prompt in self.calls:
            self.assertEqual(prompt.count(panel.NOTICES), 1)
        self.assertNotIn(panel.INSTRUCTIONS, self.calls[1])
        self.assertIn(panel.INSTRUCTIONS, self.calls[-1])

    def test_workshop_on_resume_and_retry(self):
        task = "调整工房手记的同步结果提示"
        self.answers = [read(1), read(2), c.Failure("failure"), change()]
        c.generate(PROJECT, task)
        self.assertEqual(len(self.started), 2)
        self.assertEqual(len(self.calls), 4)
        for prompt, data in zip(self.calls, (task, "original", "other", task)):
            self.assertEqual(prompt.count(c.WORKSHOP_RULE), 1)
            self.assertLess(prompt.index(c.WORKSHOP_RULE), prompt.index(data))
        for term in ("重试不覆盖", "稳定标识", "发布回执", "标题、正文、日期及隐藏状态",
                     "恢复原稿不解除隐藏", "恢复显示不丢改稿", "升级、迁移和回退",
                     "无法保证时停止", "无权修改工房插件"):
            self.assertIn(term, c.WORKSHOP_RULE)

    def test_privacy_before_first_edit(self):
        task = "回复触发这次操作的成员"
        self.answers = [read(1), read(2), change()]
        c.generate(PROJECT, task)
        self.assertEqual(len(self.started), 1)
        for prompt in self.calls:
            self.assertEqual(prompt.count(c.EDIT_PRIVACY), 1)
            for term in ("已校验的事件字段", "接收范围", "一到两位虚构编号", "push_at",
                         "占位值", "完整差异", "日志和摘要", "保护行", "不提交 edits"):
                self.assertIn(term, prompt)
        first, second, third = self.calls
        self.assertLess(first.index(c.EDIT_PRIVACY), first.index(task))
        self.assertIn("移植插件的累计补丁", first)
        self.assertLess(second.index(c.EDIT_PRIVACY), second.index("original"))
        self.assertLess(third.index(c.EDIT_PRIVACY), third.index("other"))
        self.assertNotIn(task, second)

    def test_privacy_on_fresh_retry(self):
        marker = "fictional-recipient"
        rejected, fixed = change(), change()
        rejected["edits"][0]["after"] = 'reply("' + marker + '");'
        fixed["edits"][0]["after"] = "reply(event.user_id);"
        self.answers = [read(1), rejected, fixed]
        with patch("privacy_fix.policy", return_value=[marker]):
            result, diff, summary = c.generate(PROJECT, "修正回复目标")
        self.assertEqual(len(self.started), 2)
        self.assertEqual(self.closed, self.started)
        self.assertIn("event.user_id", result[FILE])
        self.assertIn("隐私预检", self.calls[-1])
        self.assertIn("不要还原", self.calls[-1])
        self.assertIn("已重新生成", summary)
        for prompt in self.calls:
            self.assertEqual(prompt.count(c.EDIT_PRIVACY), 1)
        self.assertNotIn(marker, "".join(self.calls) + diff + summary)

    def test_edit_budget(self):
        with patch.object(c.time,"monotonic",return_value=0) as tick:
            thread=c.EditThread()
            self.addCleanup(thread.close)
            self.answers=[read(1)]
            c.ask("start",thread=thread)
            tick.return_value=c.REUSE_FOR-1
            self.assertTrue(thread.incremental())
            self.assertGreater(c.EDIT_LIFETIME-tick.return_value,c.EDIT_TIMEOUT)
            tick.return_value=c.REUSE_FOR
            self.assertFalse(thread.incremental())
            self.assertEqual(self.closed,self.started)
        self.assertEqual(self.rows[-1][1:3],("gpt-6.3-astra","persistent"))

    def test_new_context_after_rejection(self):
        noop,large=change(),change()
        noop["edits"][0]["after"]="original"
        large["edits"][0]["after"]="large-draft"+"。"*c.MAX_DIFF
        for refused in (noop,dict(edits=[],reads=[],summary="skipped"),large):
            self.answers=[read(1),refused,change()]
            before=len(self.started)
            c.generate(PROJECT,"recheck")
            self.assertEqual(len(self.started),before+2)
            self.assertEqual(self.started,self.closed)
            self.assertIn("recheck",self.calls[-1])
            self.assertNotIn("large-draft",self.calls[-1])
            self.assertNotIn("skipped",self.calls[-1])

    def test_restart_at_budget(self):
        with patch.object(c, "WINDOW_SIZE", 60):
            self.answers = [read(1), change()]
            c.generate(PROJECT, "small window")
        self.assertEqual(len(self.started), 2)
        self.assertIn("original", self.calls[-1])
        self.assertIn("small window", self.calls[-1])

    def test_rejected_patch_not_retained(self):
        self.answers = [read(1), change("invalid position"), change()]
        c.generate(PROJECT, "retry")
        self.assertEqual(len(self.closed), 2)
        self.assertNotIn("invalid position", self.calls[-1])
        self.assertIn("original", self.calls[-1])

    def test_cancel_or_revision(self):
        for cancel in (True, False):
            work = c.Work()
            def respond(tid):
                if cancel:
                    work.cancelled = True
                else:
                    work.additions.append("supplement")
                return events(tid, read(1), 1)
            self.answers = [respond]
            with self.assertRaises(c.Failure if cancel else c.Revised):
                c.generate(PROJECT, "stop", work=work)
            self.assertEqual(self.started, self.closed)
            self.assertNotIn("thread", json.dumps(work.data))

    def test_scope_and_usage(self):
        with self.assertRaises(c.Failure):
            c.ask("no", output=c.schema(), thread=c.EditThread())
        self.assertFalse(self.started)
        prev = dict(input=100, cached=0, output=3)
        for total in (None, dict(input=90, cached=0, output=5), dict(input=120, cached=30, output=7)):
            self.assertIsNone(c.turn_usage(total, prev))
        view = feed.Feed(c.ROOT/"view.json")
        tid = str(uuid.uuid4())
        for row in events(tid, read(1), 2).splitlines():
            view.event(("maintenance", prev), row)
        projected = (c.ROOT/"view.json").read_text()
        self.assertIn("--effort persistent", projected)
        self.assertIn("输入 100", projected)
        self.assertIn("缓存 80", projected)
        self.assertNotIn(tid, projected)
        self.assertNotIn(FILE, projected)
