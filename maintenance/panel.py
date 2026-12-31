"""Data-only integration between maintenance candidates and the trusted console."""
import importlib.util
import json
import re
from functools import lru_cache
from pathlib import Path


class Invalid(Exception):
    """Only fixed diagnostics from this module may go back to the editor."""


@lru_cache(maxsize=1)
def controls():
    # Load the operator-installed validator, never Python from a release tree.
    here = Path(__file__).resolve().parent
    root = here.parents[1] / "access/code" if here.name == "trusted" else here.parent / "access"
    spec = importlib.util.spec_from_file_location("_trusted_controls", root / "controls.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


ROUTES = ("src/channel/qq/mod.rs", "src/channel/qq/extensions.rs")
PARAMETERS = ("新增可调参数只标默认值和单位，保留必要下限，不设固定上限。"
              "仅概率（0～100%）和必要的资源保护例外，资源上限须说明原因。")
NOTICES = ("新增或调整插件时，QQ 系统提示（操作提示、错误、主动通知、查询结果、定时报告）"
           "必须以「⚙ 」开头且只加一次，按发送时最终接收群或私聊的当前人格（琪露诺或慧音）措辞。"
           "自然聊天、复读原文和图片本身不加，混合消息只标提示部分。")
RULE = ("插件必须接入管理台。先查重，重叠功能合并或修补，复用原入口和控件，禁止重复菜单、命令或定时任务。"
        + PARAMETERS + NOTICES)
INSTRUCTIONS = """独立新功能需可单独关停并能调整必要参数，指令、自动任务和报告分开。沿用原有权限和额度。
复用现有提示入口。同会话短句用 send_as(event, 琪露诺文案, 慧音文案).await，带数据用 Tone::event(event).details 配合 send_notice(...).await。主动或延迟发送用 Tone::target 按目标取人格，经 notices::Target 生成短句，群转私按收件人私聊。签到和电费的 Python 插件返回原始结果，由 Rust 的 plugin_payload 统一处理。
不要手拼标记、写死人格或为插件另调模型。使用统一发送入口按接收方的「模型生成系统提示」设置逐条现写，超时或校验失败使用原提示。只给模型当前人格和固定场景模板，禁止传聊天、方案、账单、报错原文或任何动态数据。森空岛、网易云签到与电费插件的全部通知例外，统一使用一个 ⚙ 和「由河童工坊代为发送🔧」，本地拼接中性文案，不使用聊天人格或提示生成模型。保留命令、确认码、差异、金额和可公开的错误原因，继续脱敏。测试两个人格的成功与失败提示、标记不重复，涉及转发或延迟时验证接收方和切换人格后的结果。
最终有 edits 时 panel.mode 必选 internal（仅内部改动）、reuse（复用原控件）或 extend（补充控件），panel.keys 列出相关键名。
读取阶段用 internal 和空列表。需要超出授权的管理台能力时用 blocked 并留空 edits，禁止留下不能管理的新功能。
已有开关沿用现有调用。新控件只在 src/channel/qq/mod.rs 或 extensions.rs 的正式代码旁各写一行纯 JSON 注释，例如
// @panel {"page":"chat","key":"extSnowball","title":"扔雪球","scope":"both"}
// @panel {"page":"chat","key":"extSnowGap","title":"雪球冷却","scope":"both","unit":"秒","min":1,"default":20}
键名以 ext 加大写字母开头，只用英文字母。标题 2 到 24 字，可选 hint 简述用途。范围 both、groups、friends 或 global。
绑定真实入口，直接用 features::get(event).on("extSnowball") 控制执行（默认开）。整数取非负值。
普通参数省略 max，直接用 features::get(event).count("extSnowGap",20,1) 读数。禁止在执行时另加固定截断或超出默认值就回退。
仅例外使用 num(键名,默认值,下限,上限)。概率声明 "unit":"%","min":0,"max":100。必要的下载大小、解码内存或超时保护才可另设 max，须加 "limit":"resource" 并在 hint 说明原因。普通冷却或数量不要设上限。
不可改管理台、现有声明的键或范围。验证开关、继承、覆盖、高于默认值仍生效、例外边界和无重复触发。摘要说明管理台入口。
现有页面和控件如下，admin 页只可沿用原开关。
"""


def unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise Invalid("管理台声明中有重复字段")
    return row


def declared(files):
    rows = []
    for path, text in files.items():
        if "@panel" not in text:
            continue
        for line in text.splitlines():
            if not re.match(r"^\s*//\s*@panel\b", line):
                continue
            if path not in ROUTES or len(line) > 512:
                raise Invalid("请在 QQ 路由的正式源码中逐行声明简短控件")
            try:
                rows.append(json.loads(line.split("@panel", 1)[1], object_pairs_hook=unique))
            except (ValueError, RecursionError) as exc:
                raise Invalid("管理台声明需要单行 JSON 对象") from exc
    return rows


def catalog(rows, *, previous=()):
    ui = controls()
    try:
        return ui.catalog(rows, previous=previous)
    except ui.Invalid as exc:
        raise Invalid(str(exc)) from exc


def instruction(files):
    rows = declared(files)
    pages = catalog(rows, previous=rows)
    index = [page + " " + "、".join(k + "=" + v["title"] for k, v in entries.items())
             for page, entries in pages.items()]
    return RULE + "\n" + INSTRUCTIONS + "\n".join(index) + "\n"


def compatible(old, new):
    by_key = {row["key"]: row for row in new}
    for row in old:
        updated = by_key.get(row["key"], {})
        if any(row.get(k) != updated.get(k) for k in ("key", "page", "scope", "unit", "min", "max", "limit")):
            raise Invalid("不得移除原控件或改变其页、范围、类型或边界，需保留已保存的设置")


def bindings(files, pages, rows):
    # The declaration is UI data only. Require a matching literal feature read
    # outside comments and tests, with the same integer defaults and bounds.
    code = "\n".join(files.get(path, "") for path in ROUTES)
    code = re.sub(r"(?ms)^([ \t]*)#\[(?:cfg\(test\)|(?:tokio::)?test)\]\s*"
                  r"(?:pub\s+)?(?:async\s+)?(?:mod|fn)\s+[^\n{]*\{.*?^\1\}", "", code)
    code = re.sub(r"//[^\n]*|/\*.*?\*/", "", code, flags=re.S)
    names = set(re.findall(r'\.\s*(?:on|count|num)\s*\(\s*"([A-Za-z][A-Za-z0-9_]*)"', code))
    if names - controls().fields(pages).keys():
        raise Invalid("存在未注册的管理台读值，请复用已有键或补全对应声明")
    code = re.sub(r"\s+", "", code)
    for row in rows:
        name = row["key"]
        call = 'on("' + name + '")'
        if "unit" in row:
            method = "num" if "max" in row else "count"
            args = [str(row[k]) for k in ("default", "min", "max") if k in row]
            call = method + '("' + name + '",' + ",".join(args) + ")"
        if "unit" in row and "max" not in row and re.search(
                re.escape(call) + r"\.(?:min\(\d[\d_]*|clamp\(\d[\d_]*,\d[\d_]*)\)", code):
            raise Invalid("普通参数不可在读取后按固定上限截断")
        reads = re.findall(r'\.(?:on|count|num)\("' + name + r'"[^)]*\)', code)
        if any(read != "." + call for read in reads) or not re.search(
                r"features::(?:get|at)\([^;{}]*?\)\." + re.escape(call), code):
            raise Invalid("新增控件必须在正式 QQ 入口直接读取，键名、默认值和边界须与声明一致")


def review(before, after, report, task):
    if not isinstance(report, dict) or set(report) != {"mode", "keys"}:
        raise Invalid("请在 panel 字段中说明管理台接入方式和控件")
    previous, rows = declared(before), declared(after)
    pages = catalog(rows, previous=previous)
    compatible(previous, rows)
    bindings(after, pages, rows)
    mode, keys = report.get("mode"), report.get("keys")
    if (mode not in ("internal", "reuse", "extend") or not isinstance(keys, list)
            or not all(isinstance(k, str) for k in keys) or len(keys) != len(set(keys))):
        raise Invalid("请说明管理台接入方式和实际使用的控件")
    controls_by_key = controls().fields(pages)
    added = {r["key"] for r in rows} - {r["key"] for r in previous}
    if (set(keys) - controls_by_key.keys() or not added.issubset(keys)
            or bool(added) != (mode == "extend")):
        raise Invalid("管理台接入说明与控件声明不符，请核对后重新提交")
    if mode == "internal":
        if keys or re.search(r"(?:新增|添加|增设|加一个|接入|开发|做一个)[^。！？\n]{0,40}(?:插件|功能|指令)", task):
            raise Invalid("新增插件必须提供管理台开关，已有同类功能请复用")
        return ""
    if not any(type(controls_by_key[k]["default"]) is bool for k in keys):
        raise Invalid("请明确列出实际控制该功能的开关")
    labels = [("新增" if key in added else "沿用") + controls_by_key[key]["title"] for key in keys]
    return "管理台 · " + "、".join(labels)[:160] + "\n"


def transition(files, directory):
    """Prepare a reversible manifest, without modifying any live setting."""
    if not any(path in files for path in ROUTES):
        return None
    ui = controls()
    source = directory / ui.REGISTRY
    try:
        old = json.loads(source.read_bytes()) if source.exists() else []
        catalog(old, previous=old)
    except (OSError, ValueError, RecursionError) as exc:
        raise Invalid("无法核对已部署的管理台目录") from exc
    rows = declared(files)
    pages = catalog(rows, previous=old)
    compatible(old, rows)
    bindings(files, pages, rows)
    if rows != old:
        return dict(previous=old, entries=rows)
    return None
