"""Exercise declarations without starting real bots, deployments or publication."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import controller as c
import dialogue
import panel

PATH = panel.ROUTES[0]
BASE = {PATH: 'fn handle() {\n    if !features::get(event).on("chat") { return; }\n}\n'}
ROW = dict(key="extSnow", page="chat", title="扔雪球", scope="both")
GAP = dict(key="extSnowGap", page="chat", title="雪球间隔", scope="groups",
           min=1, default=10, unit="秒")
ACTION = 'if features::get(event).on("extSnow") { play(); }'
REPORT = dict(mode="extend", keys=["extSnow"])


def marker(row):
    return "// @panel " + json.dumps(row, ensure_ascii=False) + "\n"


def new_files(code=ACTION, rows=(ROW,)):
    return {PATH: BASE[PATH] + "".join(marker(row) for row in rows) + code + "\n"}


class MaintenancePanel(unittest.TestCase):
    def test_shared_rules_and_summary(self):
        self.assertIn("管理台", dialogue.PROMPT)
        self.assertIn("复用", dialogue.PROMPT)
        self.assertIn("panel", c.schema()["required"])
        for text in (panel.instruction(BASE), panel.RULE):
            self.assertIn("修补", text)
            self.assertIn(panel.PARAMETERS, text)
        self.assertIn(panel.PARAMETERS, dialogue.PROMPT)
        self.assertIn('count("extSnowGap",20,1)', panel.instruction(BASE))
        self.assertIn("chat=自然聊天", panel.instruction(BASE))
        self.assertIn("新增扔雪球", panel.review(BASE, new_files(), REPORT, "添加游戏插件"))
        self.assertIn("沿用自然聊天", panel.review(BASE, BASE, dict(mode="reuse", keys=["chat"]), "修复聊天"))
        self.assertEqual("", panel.review(BASE, BASE, dict(mode="internal", keys=[]), "修复编译"))
        self.assertFalse(c.EDITABLE.fullmatch("access/controls.py"))
        self.assertFalse(c.EDITABLE.fullmatch("maintenance/panel.py"))

    def test_shared_intent_contract(self):
        for prompt in (dialogue.PROMPT, panel.instruction(BASE), panel.RULE):
            self.assertEqual(prompt.count(panel.INTENTS), 1)
            for rule in ("接入统一意图识别和追问", "明确指令沿用原入口", "同一次模型判断",
                         "表达偏好按当前人格聊天", "设置只提示用法", "只有明确要求开发或修复",
                         "最多追问一次", "两分钟内私聊下一句", "本人再次 @ 或直接回复这条追问",
                         "机器人、会话、发言人和人格", "换话题独立判断", "未执行，请完整描述",
                         "选项或简短附和不授权", "不替代开工或部署确认", "不增设聊天入口"):
                self.assertIn(rule, panel.INTENTS)
        self.assertNotIn(panel.INTENT_WIRING, dialogue.PROMPT)
        self.assertNotIn(panel.INTENTS, dialogue.TIME_PROMPT)

    def test_editor_keeps_intent_safeguards_for_reuse_and_new_controls(self):
        for files in (BASE, new_files()):
            for prompt in (panel.instruction(files), panel.RULE):
                self.assertEqual(prompt.count(panel.INTENT_WIRING), 1)
        for rule in ("routes!", "Answer::consistent", "Focus", "Turn", "clarify",
                     "intentTextConsent", "pluginIntent", "本轮脱敏文字", "固定选项", "匿名计量",
                     "追问状态仅存进程内", "送达回执", "不继承旧请求", "只接受约定标签",
                     "参数和收件人由程序核验", "不得猜测执行", "无重复触发"):
            self.assertIn(rule, panel.INTENT_WIRING)

    def test_plugin_notice_guidance(self):
        for term in ("⚙ ", "当前人格", "琪露诺", "慧音", "最终接收群或私聊",
                     "操作提示", "错误", "主动通知", "查询结果", "定时报告",
                     "自然聊天", "复读原文", "图片本身", "只加一次"):
            self.assertIn(term, panel.NOTICES)
        full = panel.instruction(BASE)
        for prompt in (dialogue.PROMPT, full, panel.RULE):
            self.assertEqual(prompt.count(panel.NOTICES), 1)
        for helper in ("send_as", "Tone::target", "plugin_payload"):
            self.assertIn(helper, full)

    def test_both_delivery_paths_reach_planning_editing_and_resume(self):
        for stage, prompt in (("plan", dialogue.PROMPT), ("edit", panel.instruction(BASE)),
                              ("resume", panel.RULE)):
            with self.subTest(stage=stage):
                self.assertEqual(prompt.count("⚙ 由河童工坊代为发送🔧"), 1)
                for term in ("新增功能性插件", "独立工具", "本地中性正文", "不调用提示生成模型",
                             "其他系统提示", "维护", "模型生成系统提示", "逐条", "超时",
                             "当前人格", "固定场景模板", "实际数据由程序填回"):
                    self.assertIn(term, prompt)

    def test_full_edit_has_local_and_persona_senders(self):
        prompt = panel.instruction(BASE)
        for entry in ("workshop_reply", "plugin_payload", "send_as", "notices::Target"):
            self.assertIn(entry, prompt)
        self.assertIn("禁止把聊天、方案、账单、报错原文", prompt)
        self.assertIn("不得再套人格提示", prompt)

    def test_invalid_controls(self):
        cases = [
            (BASE, None), (BASE, dict(mode="internal", keys=[])), (BASE, dict(mode="reuse", keys=[])),
            (BASE, dict(mode="reuse", keys=["unknown"])), (BASE, dict(mode="reuse", keys=["bubbleCount"])),
            (new_files(rows=[]), REPORT), (new_files(code=""), REPORT),
            (new_files(code="// " + ACTION), REPORT),
            (new_files(code="#[test]\nfn unused() {\n    " + ACTION + "\n}"), REPORT),
            (new_files(rows=[ROW, ROW]), REPORT), (new_files(), dict(mode="reuse", keys=["chat"])),
            (new_files(rows=[dict(ROW, title="自然聊天")]), REPORT),
            (new_files(code="features::get(event).on(\"badName\");", rows=[]), REPORT),
            (new_files(code='// @panel {"title":"x","title":"y"}'), REPORT),
            (new_files(code="// @panel {"), REPORT),
            ({"extensions/server.py": marker(ROW)}, REPORT),
        ]
        for i, (files, report) in enumerate(cases):
            with self.subTest(case=i), self.assertRaises(panel.Invalid):
                panel.review(BASE, files, report, "新增扔雪球插件")

    def test_numbers_and_existing_settings(self):
        lines = ACTION + '\nlet gap = features::get(event).count("extSnowGap", 10, 1);'
        after = new_files(lines, [ROW, GAP])
        keys = dict(mode="extend", keys=["extSnow", "extSnowGap"])
        self.assertIn("新增雪球间隔", panel.review(BASE, after, keys, "增加间隔"))
        for wrong in [lines.replace("10", "11"), lines.replace("1);", "2);"),
                      lines.replace("count", "num").replace("1);", "1, 80);"),
                      lines.replace("1);", "1).min(80);"), lines.replace("1);", "1).clamp(1,80);"),
                      lines + 'features::get(event).count("extMissing",10,1);',
                      lines + 'features::get(event).num("extSnowGap",10,1,80);']:
            with self.subTest(wrong=wrong), self.assertRaises(panel.Invalid):
                panel.review(BASE, new_files(wrong, [ROW, GAP]), keys, "调整参数")
        for updated in [BASE, new_files(), new_files(lines, [ROW, dict(GAP, scope="both")])]:
            with self.assertRaises(panel.Invalid):
                panel.review(after, updated, dict(mode="reuse", keys=["extSnow"]), "修改消息")

    def test_exception_bounds_and_legacy(self):
        keys = dict(mode="extend", keys=["extSnow", "extSnowGap"])
        for row in [dict(GAP, unit="%", min=0, max=100),
                    dict(GAP, title="下载超时", max=80, limit="resource", hint="减少下载占用")]:
            call = 'features::get(event).num("extSnowGap",10,%d,%d);' % (row["min"], row["max"])
            panel.review(BASE, new_files(ACTION + call, [ROW, row]), keys, "补充控件")
            for wrong in [call.replace("num", "count"), call.replace(str(row["max"]), "50")]:
                with self.assertRaises(panel.Invalid):
                    panel.review(BASE, new_files(ACTION + wrong, [ROW, row]), keys, "补充控件")
        old = dict(GAP, max=80)
        legacy = new_files(ACTION + 'features::get(event).num("extSnowGap",10,1,80);', [ROW, old])
        with self.assertRaisesRegex(panel.Invalid, "省略 max"):
            panel.review(BASE, legacy, keys, "新增雪球游戏")
        panel.review(legacy, legacy, dict(mode="reuse", keys=keys["keys"]), "修复雪球游戏")
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            with self.assertRaisesRegex(panel.Invalid, "省略 max"):
                panel.transition(legacy, folder)
            with patch.object(c, "ROOT", folder):
                acl = folder / "route/acl"
                acl.mkdir(parents=True)
                c.install_catalog([ROW, old])
                self.assertIsNone(panel.transition(legacy, acl))

    def test_unbounded_install_and_recheck(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(c, "ROOT", Path(temp)):
            folder = Path(temp) / "route/acl"
            folder.mkdir(parents=True)
            source = new_files(ACTION + 'features::get(event).count("extSnowGap",10,1);', [ROW, GAP])
            change = panel.transition(source, folder)
            self.assertEqual(change, dict(previous=[], entries=[ROW, GAP]))
            c.install_catalog(change["entries"])
            self.assertIsNone(panel.transition(source, folder))
            c.install_catalog(change["previous"])
            self.assertIsNone(panel.transition(BASE, folder))

    def test_editor_repair(self):
        read = dict(reads=[dict(file=PATH, first=1, last=3)], edits=[])
        def edit(text):
            return dict(panel=REPORT, edits=[dict(file=PATH, before=BASE[PATH], after=text)], summary="游戏")
        seq = [read, edit(new_files(code="")[PATH]), edit(new_files()[PATH])]
        with patch.object(c, "research", return_value=""), patch.object(c, "ask", side_effect=seq) as ask, \
                patch("publisher.preflight") as privacy:
            result, _, summary = c.generate(BASE, "新增扔雪球插件")
        self.assertIn("管理台检查未通过", ask.call_args.args[0])
        self.assertIn("新增扔雪球", summary)
        privacy.assert_called_once_with(BASE, result)

    def test_blocked_request(self):
        blocked = dict(edits=[], reads=[], panel=dict(mode="blocked", keys=[]))
        with patch.object(c, "research", return_value=""), patch.object(c, "ask", return_value=blocked), \
                self.assertRaisesRegex(c.Failure, "无法完整接入管理台"):
            c.generate(BASE, "新增需要独立接口的插件")

    def test_install_and_rollback(self):
        ui = panel.controls()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            directory = root / "route/acl"
            directory.mkdir(parents=True)
            registry = directory / ui.REGISTRY
            (root / "compose").write_text("old")
            state = dict(active="old", seen=[], pending=dict(id="next", production="prod", image="fake",
                         image_id="id", expires=time.time()+600, hash=c.digest(new_files()), rust=True, plugin=False))
            transitions = []
            def switch(compose, services):
                transitions.append(compose)
                if compose == "new":
                    self.assertFalse(registry.exists())
            with patch.multiple(c, ROOT=root, STATE=root/"state", JOURNAL=root/"journal",
                                COMPOSE=root/"compose", RELEASES=root), \
                    patch.object(c, "production", return_value="prod"), patch.object(c, "run", return_value="id"), \
                    patch.object(c, "snapshot", return_value=new_files()), patch.object(c, "health"), \
                    patch.object(c, "render", return_value="new"), patch.object(c, "switch", side_effect=switch), \
                    patch.object(c, "retain_images"), patch.object(c, "publish_active") as publish:
                c.deploy(state)
                self.assertEqual(c.read(registry), [ROW])
                self.assertEqual(c.read(c.STATE)["active"], "next")
                self.assertFalse(c.JOURNAL.exists())
                publish.assert_called_once()
                self.assertIsNone(panel.transition(new_files(), directory))
                with self.assertRaises(panel.Invalid):
                    panel.transition(BASE, directory)
                c.save(c.JOURNAL, dict(compose="old", services=["cirno"], active="old", seen=[],
                                       panel=dict(previous=[], entries=[ROW])))
                c.recover()
                self.assertEqual(c.read(registry), [])
                self.assertEqual(c.read(c.STATE)["active"], "old")
                self.assertEqual(transitions, ["new", "old"])
