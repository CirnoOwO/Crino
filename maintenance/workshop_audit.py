"""Closed-vocabulary workshop decisions. Never archive a draft, prompt or model prose."""
from datetime import date
import json
import os
from pathlib import Path
import re
import stat
import tempfile


RECORD_BYTES = 16 * 1024
# Share the existing workbench response with the deployment and conversation.
VIEW_BYTES = 64 * 1024
PARTS = {"title": "标题", "body": "正文", "both": "标题和正文"}
PHASES = {"check": "发布前", "first": "首稿", "rewrite": "重写稿", "original": "原审核",
          "editor": "指定补稿", "send": "发布"}
GATES = {"proof": "回执", "source": "取材", "local": "本地检查", "author": "写稿",
         "review": "独立复核", "publish": "写入"}
RESULTS = {"waiting": "审核中", "posted": "已发布", "private": "未通过", "retry": "待重试",
           "interrupted": "重写中断", "skipped": "已跳过", "disabled": "已关闭"}

# An axis has exactly one passing value. Every other value is a refusal.
# Categories, locations and messages are fixed here, never supplied as prose.
GROUNDS = {
    "privacy": ("隐私检查", {
        "identity": "可能识别出个人或群聊",
        "quote": "疑似引用私人消息或独特原话",
        "internal": "涉及非公开配置、内部位置或访问资料",
        "source": "直接复述代码或内部指令",
        "unknown": "无法确认不含隐私",
    }),
    "facts": ("事实核对", {
        "evidence": "描述的行为缺少公开增量支持",
        "parameter": "数量、时长、默认值或生效条件缺少依据",
        "effect": "把设计意图写成已验证的效果",
        "story": "增加了没有依据的经历或对话",
        "reversed": "把移除的旧行为写成了新功能",
        "unknown": "现有证据不足以核实说法",
    }),
    "focus": ("选题检查", {
        "minor": "只写了配套细节，遗漏主要功能",
        "vague": "没有说明使用者能做什么或解决了什么问题",
        "unknown": "无法确认是否突出主要变化",
    }),
    "scope": ("归属检查", {
        "product": "把改动归给了错误的功能或页面",
        "permission": "适用对象或权限范围与证据不符",
        "activation": "把接口支持写成已安装、启用或对外开放",
        "unknown": "无法确认功能归属或适用范围",
    }),
}
# Old reviewer outputs, if seen during an upgrade, remain rejections.
OLD = {
    "privacy": {"private": "可能涉及隐私", "uncertain": "隐私风险无法排除"},
    "facts": {"unsupported": "说法缺少证据", "uncertain": "事实无法核实"},
    "focus": {"minor": "没有突出主要变化", "uncertain": "无法确认主次"},
    "scope": {"misplaced": "功能归属有误", "uncertain": "无法确认功能归属"},
}
ISSUES = {
    "legacy": ("审核", "旧版未记录具体拒绝原因"),
    "approved": ("审核", "隐私、事实、选题和功能归属均通过"),
    "invalid": ("格式检查", "返回字段或类型不符合要求"),
    "verdict": ("审核格式检查", "复核结果缺项或包含未约定的值"),
    "draft": ("写稿检查", "没有生成可供核验的稿件"),
    "conflict": ("发布前检查", "目标记录已存在且无法安全核实，未覆盖"),
    "binding": ("回执检查", "发布回执与当前版本或公开提交不一致"),
    "remote": ("公开性检查", "暂时无法确认公开分支仍指向本次提交"),
    "changed": ("发布前检查", "核验期间版本、权限或隐私配置发生变化"),
    "empty": ("取材检查", "没有与上线内容一致的可公开增量"),
    "selection": ("取材检查", "分段选材无效或缺少主功能证据"),
    "page": ("归属检查", "把其他功能变化写成了工房访客页面变化"),
    "portal": ("选题检查", "没有说明管理台与博客后台的衔接"),
    "notes": ("选题检查", "没有说明制作手记本身的变化"),
    "interrupted": ("重写检查", "重写已经开始，无法安全重复执行"),
    "timeout": ("执行检查", "该步骤超时"),
    "failure": ("执行检查", "该步骤未完成，请检查相应服务"),
}
LOCAL = {
    "length": ("篇幅检查", "超出字数要求"),
    "whitespace": ("格式检查", "含有首尾空白"),
    "characters": ("格式检查", "出现不允许的字符、数字或标点"),
    "words": ("用词检查", "缺少中文或使用未允许的外文词"),
    "unsafe": ("隐私检查", "触发本地敏感内容规则"),
    "denied": ("隐私检查", "触发发布隐私规则"),
}
for part, where in PARTS.items():
    for key, (category, message) in LOCAL.items():
        ISSUES[part+"_"+key] = category, where+message
for axis, (category, reasons) in GROUNDS.items():
    for key, message in OLD[axis].items():
        ISSUES[axis+"_"+key] = category, message
    for part, where in PARTS.items():
        for key, message in reasons.items():
            ISSUES[axis+"_"+part+"_"+key] = category, where+" · "+message


def choices(axis):
    return [part+"_"+key for part in PARTS for key in GROUNDS[axis][1]]


def short(code):
    if type(code) is str and code in ISSUES and code not in ("approved", "legacy"):
        return ISSUES[code][0]
    return ""


def _directory(root, create=False):
    path = root/"workshop-audit"
    if create:
        path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or path.resolve(strict=True) != path):
        raise ValueError("invalid review directory")
    return path


def _validate(doc):
    if (type(doc) is not dict or doc.keys() != {"date", "status", "steps"}
            or doc["status"] not in RESULTS or date.fromisoformat(doc["date"]).isoformat() != doc["date"]
            or type(doc["steps"]) is not list or len(doc["steps"]) > 24):
        raise ValueError("invalid audit")
    for row in doc["steps"]:
        if type(row) is not list or len(row) != 3:
            raise ValueError("invalid review row")
        phase, gate, codes = row
        if (phase not in PHASES or gate not in GATES or type(codes) is not list or not 1 <= len(codes) <= 4
                or any(type(code) is not str or code not in ISSUES for code in codes)):
            raise ValueError("invalid decision")
    return doc


def _read(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or info.st_nlink != 1 or info.st_size > RECORD_BYTES):
        raise ValueError("invalid audit file")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as f:
        if not os.path.samestat(info, os.fstat(f.fileno())):
            raise ValueError("audit replaced")
        return _validate(json.loads(f.read(RECORD_BYTES+1)))


def _write(path, doc):
    data = json.dumps(_validate(doc), separators=(",", ":")).encode()
    if path.exists() or path.is_symlink():
        _read(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".audit-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
    finally:
        Path(name).unlink(missing_ok=True)


class Trail:
    """One writer under the existing release lock. An audit is never an approval."""

    def __init__(self):
        self.path = None
        self.day = None
        self.steps = []
        self.phase, self.gate = "check", "proof"
        self.cause = ""
        self.available = True

    def bind(self, root, commit, day):
        if not re.fullmatch("[a-f0-9]{40}", commit) or date.fromisoformat(day).isoformat() != day:
            raise ValueError("invalid review key")
        self.day = day
        try:
            path = _directory(root, True)/(commit+".json")
            if path.exists() or path.is_symlink():
                old = _read(path)
                if old["date"] != day:
                    raise ValueError("commit date changed")
                self.steps = old["steps"]
            self.path = path
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            self.available = False

    def record(self, *codes):
        if not codes or len(codes) > 4 or any(type(k) is not str or k not in ISSUES for k in codes):
            codes = ("invalid",)
        self.cause = "" if codes == ("approved",) else codes[0]
        step = [self.phase, self.gate, list(codes)]
        if not self.steps or self.steps[-1] != step:
            self.steps.append(step)
            # Drop transient retries first, keeping the original refusal and latest result.
            if len(self.steps) > 24:
                transient = {"timeout", "failure", "remote", "changed"}
                index = next((i for i, row in enumerate(self.steps[:-1])
                              if set(row[2]) <= transient), 1)
                del self.steps[index]
        self.save("waiting")

    def save(self, status):
        if self.path is None:
            return
        try:
            _write(self.path, dict(date=self.day, status=status, steps=self.steps))
            self.available = True
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            self.available = False


def recent(root):
    """Return only labels derived from known codes, never arbitrary on-disk text."""
    try:
        paths = [(path.lstat().st_mtime_ns, path) for path in _directory(root).glob("*.json")
                 if re.fullmatch(r"[a-f0-9]{40}\.json", path.name)]
    except (OSError, ValueError):
        return []
    rows = []
    left = VIEW_BYTES - 2
    for _, path in sorted(paths, reverse=True)[:20]:
        try:
            doc = _read(path)
            steps = []
            for phase, gate, codes in doc["steps"]:
                steps.append(dict(phase=PHASES[phase], stage=GATES[gate],
                                  reasons=[" · ".join(ISSUES[code]) for code in codes],
                                  passed=codes == ["approved"]))
            if steps:
                row = dict(commit=path.stem[:12], date=doc["date"],
                           status=RESULTS[doc["status"]], steps=steps)
                left -= len(json.dumps(row, ensure_ascii=False).encode()) + 2
                if left < 0:
                    break
                rows.append(row)
        except (OSError, ValueError, TypeError, KeyError, RecursionError):
            continue
    return rows
