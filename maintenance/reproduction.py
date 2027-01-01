"""Offline regression checks. The model may supply a single test, never a command."""
import ast
from collections import deque
from dataclasses import dataclass
from pathlib import Path
import re
import tempfile
import threading
import time

import authoring as a
import controller as c

# The live observer already accepts only these fixed event tags. Keep the last
# few occurrences in memory. No identifier, event body, exception or log line.
KINDS = {
    "chat": ("聊天回复", "自然聊天没有完成回复。核对失败处理和下次消息能否正常接续。"),
    "plugins": ("插件调用", "未确认插件处理结果。核对超时和返回值，避免重复执行。"),
    "health": ("部署健康", "健康检查未通过，触发回退。仅排查业务代码，不能改部署或检测规则。"),
}
BUCKETS = ("出现一次", "多次出现", "频繁出现")
LABEL = "只按方案复现"
STALE = "这份错误摘要已变化，请重新预览。"
WINDOW = 30 * 60


class Counters:
    def __init__(self):
        self.events = {name: deque(maxlen=5) for name in KINDS}
        self.lock = threading.Lock()

    def observe(self, name, *, now=None):
        if type(name) is str and name in KINDS:
            with self.lock:
                self.events[name].append(time.monotonic() if now is None else now)

    def bucket(self, name):
        with self.lock:
            now = time.monotonic()
            observations = self.events[name]
            while observations and observations[0] <= now-WINDOW:
                observations.popleft()
            count = len(observations)
            return -1 if not count else 0 if count == 1 else 1 if count < 5 else 2

    def candidates(self):
        # Select public regression cases locally. No time window or counter
        # value is needed by the editor, including during repairs.
        return frozenset(CASES[name] for name in KINDS if self.bucket(name)>=0)

    def options(self):
        return [LABEL]+[title for k,(title,_) in KINDS.items() if self.bucket(k)>=0]

    def preview(self, label):
        if label==LABEL:
            return "仅用已确认的方案和虚构用例复现，不读取线上错误摘要。"
        for key,(title,desc) in KINDS.items():
            if title!=label:
                continue
            bucket=self.bucket(key)
            c.require(bucket>=0,STALE)
            return fixed_note(key,bucket)
        raise c.Failure(STALE)


def fixed_note(name,level):
    title,desc=KINDS[name]
    return title+"在近半小时内"+BUCKETS[level]+"。"+desc


# Public synthetic scenarios, also available when there were no observations.
# The same catalogue is sent for all tasks. Priorities are static test IDs.
CASES = {"chat":"reply_recovery", "plugins":"single_dispatch", "health":"initial_ready"}
SCENARIOS = """
可复用的虚构回归场景（只在与本次需求相关时考虑）：
reply_recovery 第一次回复失败时，下一条虚构消息仍能正常接续。
single_dispatch 模拟插件返回超时或没有确认，避免重复执行。
initial_ready 模拟启动条件不全，检查失败处理与恢复。不能改部署或健康检查。
测试编号只决定优先核对哪类行为，不证明存在故障，不要把编号写入提交。
"""


def suggested(case):
    if type(case) is not str or case not in CASES.values():
        return ""
    return "优先核对公开回归用例 "+case+"。"


def specified(label):
    if label==LABEL:
        return ""
    for key,(title,_) in KINDS.items():
        if title==label:
            return suggested(CASES[key])
    raise c.Failure(STALE)


def relevant(cases,path):
    if path.startswith("extensions/") or path.startswith("src/channel/qq/plugin_") or path=="src/channel/qq/extensions.rs":
        key="plugins"
    elif path.startswith(("src/channel/qq/","src/core/","src/runtime/common/")):
        key="chat"
    elif path in ("src/main.rs","src/lib.rs","src/runtime/mod.rs"):
        key="health"
    else:
        return ()
    return (suggested(CASES[key]),) if CASES[key] in cases else ()


counters = Counters()

RULE = """本次若有故障提示，只作为线索，不断言因果。不得把参考提示抄入摘要、代码、注释或测试，只用虚构用例。缺陷修复优先主动 base=probe 申请隔离复现。先读取目标文件，提交一次只含一项 edits 的探针，before 为空，file 是已读的业务源文件，不是测试文件。after 格式如下。
Rust 只写一个无参数函数 fn cirno_regression_<英文短名>() { ... }，含 assert!、assert_eq! 或 assert_ne!，服务自动加 #[cfg(test)]、#[test] 并追加到模块末尾。
Python 选已读的 extensions/ 入口或业务插件，after 只写一个 def test_<英文短名>(self): ... 的标准 unittest 方法，在方法内导入目标模块，使用 self.assertEqual 等断言。服务自动生成专用测试文件。
只用虚构数据，不启动进程、联网或读取外部数据。目标是旧版断言失败、修复后成功。编译失败、空跑和跳过都不算复现。复现后测试由服务原样保留，下一轮只提交最小业务修复，不重交测试，不修改其他测试。不得用测试专用路径改变行为。"""

LIMIT=3
FORMAT="请只提供一个可独立运行、含断言的回归测试。"
PY_NAME=re.compile(r"test_[a-z][a-z0-9_]{0,25}")
RUST_NAME=re.compile(r"fn\s+(cirno_regression_[a-z][a-z0-9_]{0,35})\s*\(\s*\)\s*\{")
REGRESSION=re.compile(r"extensions/test_plugin_regression_[a-z][a-z0-9_]{0,25}\.py")
REASONS={
    "pass":"原稿已通过本次断言，尚未复现。请用更准确的虚构输入验证。",
    "invalid":"回归测试未能独立完成，请检查语法、模块导入、依赖和用例名。",
    "failure":"同一断言在修补后仍失败，请仅修补导致故障的业务路径。",
}


def check(condition, message=FORMAT):
    if not condition:
        raise c.RetryDiff(message)


def python_body(body, target):
    try:
        tree=ast.parse(body)
    except (SyntaxError,ValueError,RecursionError):
        raise c.RetryDiff(FORMAT) from None
    check(len(tree.body)==1 and type(tree.body[0]) is ast.FunctionDef)
    fn=tree.body[0]
    check(not fn.decorator_list and not fn.returns and not getattr(fn,"type_params",())
          and PY_NAME.fullmatch(fn.name) and ast.unparse(fn.args)=="self")
    source=Path(target).stem
    imports=set()
    asserted=False
    for node in ast.walk(fn):
        if isinstance(node,ast.Import):
            imports.update(n.name for n in node.names)
        if isinstance(node,ast.ImportFrom) and node.level==0:
            imports.add(node.module)
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Attribute):
            if (isinstance(node.func.value,ast.Name) and node.func.value.id=="self"
                    and node.func.attr.startswith("assert")):
                asserted=True
    check(asserted and source in imports,"在测试方法内部导入所选模块，用 self.assertEqual 等核对实际行为。")
    return fn.name


def rust_body(body):
    import privacy_fix
    try:
        list(privacy_fix.rust_spans(body,strict=True))
        clean=a.rust_code(body).strip()
    except ValueError:
        raise c.RetryDiff(FORMAT) from None
    match=RUST_NAME.match(clean)
    check(match and re.search(r"\bassert(?:_eq|_ne)?!\s*\(",clean) and "#[" not in clean)
    depth=0
    for pos,ch in enumerate(clean):
        depth+=(ch=="{")-(ch=="}")
        check(depth>=0 and (ch!="}" or depth or pos==len(clean)-1))
    check(depth==0 and clean.endswith("}"))
    return match[1]


@dataclass(frozen=True)
class Case:
    origin: str
    path: str
    code: str
    name: str
    baseline: str
    policy: tuple

    @classmethod
    def parse(cls, edits, visible, original, denied):
        check(len(edits)==1 and edits[0]["before"]=="")
        path,body=edits[0]["file"],edits[0]["after"].strip()
        check(path in original and path in visible and c.writable_path(path,denied)
              and not Path(path).name.startswith("test_") and 0<len(body)<=6000)
        check(c.HIDDEN not in body and "\x00" not in body)
        import publisher as p
        p.scan_changes(path,"",body,denied)
        if c.source_view(body,denied=denied)[1]:
            raise c.ProtectedEdit("回归测试含受保护内容")
        if path.endswith(".rs"):
            name=rust_body(body)
            check(name not in original[path])
            test=path
            code="\n#[cfg(test)]\n#[test]\n"+body+"\n"
        else:
            check(path.endswith(".py") and (path in a.PYTHON or a.eligible(path)))
            name=python_body(body,path)
            test="extensions/test_plugin_regression_"+name[5:]+".py"
            check(test not in original and REGRESSION.fullmatch(test),"回归测试文件已存在，请选择新的测试名。")
            code="import unittest\n\n\nclass Regression(unittest.TestCase):\n"
            code+="".join(("    "+line if line else "")+"\n" for line in body.split("\n"))
        return cls(path,test,code,name,c.digest(original),tuple(denied))

    def attach(self, view, original, denied, *, existing=False):
        c.require(self.baseline==c.digest(original) and self.policy==tuple(denied),"复现基准变化，请重新开始")
        if existing:
            check(view[self.path].endswith(self.code) and view[self.path].count(self.code)==1,
                  "复现断言已经锁定，只能修复业务部分。")
            if self.path!=self.origin:
                check(view[self.path]==self.code)
            return view
        if self.path==self.origin:
            before=view[self.path]
            check(self.name not in before)
            anchor=""
            for row in reversed(before.splitlines(True)[-24:]):
                anchor=row+anchor
                if anchor.strip() and before.count(anchor)==1:
                    break
            check(anchor.strip() and before.count(anchor)==1,"末尾无法安全定位，请选择其他业务入口。")
        else:
            check(self.path not in view)
            anchor=""
        import privacy_fix
        result,_=c.check_edits(view,[dict(file=self.path,before=anchor,after=anchor+self.code)],
                               repair=privacy_fix.Repair(denied),original=original)
        check(result[self.path]==view.get(self.path,"")+self.code,"请改用完全虚构的回归用例。")
        return result

    def check_repair(self, old, new):
        changed={k for k in new if old.get(k)!=new[k]}
        check(changed and changed<=old.keys() and not any(Path(k).name.startswith("test_") for k in changed),
              "隔离调试只允许补改现有业务文件，不能变更测试或添加其他模块。")
        check(self.origin in changed or any(k.endswith(self.origin[-3:]) for k in changed),
              "请沿所选业务模块的调用链修补。")
        for name in changed:
            check(name.endswith((".rs",".py",".html")) and
                  guarded_tests(name,old[name])==guarded_tests(name,new[name]),
                  "保留原有测试、条件编译和断言。")


def guarded_tests(path, body):
    """Compare complete test bodies, not just lines with explicit assertions."""
    if path.endswith(".py"):
        try:
            root=ast.parse(body)
        except (SyntaxError,ValueError,RecursionError):
            raise c.RetryDiff("修复后的语法无效，请保留测试并核对语法。") from None
        return [ast.dump(node,include_attributes=False) for node in ast.walk(root) if
                (isinstance(node,(ast.FunctionDef,ast.AsyncFunctionDef)) and node.name.startswith("test_"))
                or (isinstance(node,ast.ClassDef) and node.name.startswith("Test"))
                or isinstance(node,ast.Assert)]
    if not path.endswith(".rs"):
        return []
    import privacy_fix
    try:
        spans=list(privacy_fix.rust_spans(body,strict=True))
    except ValueError:
        raise c.RetryDiff("请核对 Rust 字符串和注释。") from None
    text=list(body)
    for _,i,j in spans:
        text[i:j]=" "*(j-i)
    clean="".join(text)
    items=[]
    for m in re.finditer(r"#\s*\[\s*(?:cfg\s*\([^]]*\btest\b[^]]*|(?:tokio::)?test\b[^]]*)\]",clean):
        start=m.start()
        opening=clean.find("{",m.end())
        semi=clean.find(";",m.end())
        if 0<=semi<opening or opening<0:
            items.append(body[start:semi+1 if semi>=0 else m.end()])
            continue
        depth=0
        for i in range(opening,len(clean)):
            depth+=(clean[i]=="{")-(clean[i]=="}")
            if not depth:
                items.append(body[start:i+1])
                break
        else:
            raise c.RetryDiff("请核对原有回归用例的边界。")
    # An additional attribute such as ignore must not suppress an existing test.
    items.extend(m[0] for m in re.finditer(r"#\s*\[[^\]]*\]|\bcfg!\s*\([^)]*\)",clean))
    return items


def classify(case, result):
    """Discard the subprocess transcript. Never infer success from exit status alone."""
    out=result.stdout+"\n"+result.stderr
    if case.path.endswith(".rs"):
        status=re.findall(r"(?m)^test (?:[a-zA-Z0-9_]+::)*"+re.escape(case.name)+r" \.\.\. (ok|FAILED|ignored)$",out)
        totals=re.findall(r"(?m)^test result: (ok|FAILED)\. ([0-9]+) passed; ([0-9]+) failed;",out)
        ran=[x for x in totals if x[1:]!=("0","0")]
        if result.returncode==0 and status==["ok"] and ran==[("ok","1","0")]:
            return "pass"
        if (result.returncode==101 and status==["FAILED"] and ran==[("FAILED","0","1")]
                and re.search(r"(?m)^assertion (?:failed:|.+ failed)",out)):
            return "failure"
    else:
        if len(re.findall(r"(?m)^Ran 1 test in ",out))!=1:
            return "invalid"
        if result.returncode==0 and re.search(r"(?m)^OK$",out):
            return "pass"
        if (result.returncode==1 and "FAIL: "+case.name+" " in out
                and re.search(r"(?m)^AssertionError(?:$|:)",out)
                and re.search(r"(?m)^FAILED \(failures=1\)$",out)):
            return "failure"
    return "invalid"


def run(case, data, work, *, before):
    """Run a single immutable test against a public tree in a fresh offline container."""
    import privacy_fix
    work.check("在原稿复现故障" if before else "验证同一回归测试")
    c.require(case.policy==tuple(privacy_fix.policy()), "复现前隐私配置已变化")
    if work.additions:
        raise c.Revised
    stamp=c.digest(data)
    with tempfile.TemporaryDirectory(dir=c.ROOT) as tmp:
        root=Path(tmp)
        tree=root/"checked"
        for path,body in data.items():
            output=tree/path
            c.require(tree in output.parents and output.resolve()==output, "复现路径无效")
            output.parent.mkdir(parents=True,exist_ok=True)
            output.write_bytes(body.encode())
        c.require(c.digest(c.snapshot(tree))==stamp, "复现代码不一致")
        if case.path.endswith(".rs"):
            build=root/"target"
            build.mkdir(mode=0o700)
            result=c.container("build",*c.OFFLINE,"--memory","4g",
                "-e","CARGO_HOME=/cache","-e","CARGO_TARGET_DIR=/target",
                "-e","CARGO_PROFILE_TEST_DEBUG=0","-e","CARGO_INCREMENTAL=0",
                "-v",f"{c.BUILD}/cache:/cache:ro","-v",f"{build}:/target",
                "-v",f"{tree}:/work:ro","-w","/work","--entrypoint","cargo",
                "local/cirno-test:1","test","--frozen","-j","2",case.name,"--","--test-threads=1",
                timeout=1300,probe=case)
        else:
            (tree/"plugins").mkdir(exist_ok=True)
            image=c.inspect("cirno-plugins","{{.Image}}")
            result=c.container("python",*c.OFFLINE,"--memory","900m","-e","HOME=/tmp",
                "-e","PYTHONPATH=/runtime:/plugins","-v",f"{tree}/extensions:/runtime:ro",
                "-v",f"{tree}/plugins:/plugins:ro","-w","/runtime","--entrypoint","python3",
                image,"-B","-m","unittest",Path(case.path).stem+".Regression."+case.name,
                timeout=90,probe=case)
    work.check()
    if work.additions:
        raise c.Revised
    c.require(case.policy==tuple(privacy_fix.policy()),"复现期间隐私配置已变化")
    return result


def start(edits, visible, original, denied, work):
    import publisher as p
    check(work.case is None and work.repair is None,"已有回归用例或返修版本，请直接修补原问题。")
    work.debug=True
    if work.attempts>=LIMIT:
        raise c.Stalled("三次尝试仍未复现，未生成修改。请补充可复现的条件。")
    work.attempts+=1
    case=Case.parse(edits,visible,original,denied)
    checked=case.attach(original,original,denied)
    p.preflight(original,checked)
    a.wiring(original,checked)
    c.feed.emit("add","status","正在隔离原稿中运行单项回归测试。")
    outcome=run(case,checked,work,before=True)
    if outcome!="failure":
        if work.attempts>=LIMIT:
            raise c.Stalled("三次尝试仍未复现，未生成修改。请补充可复现的条件。")
        raise c.RetryDiff(REASONS[outcome])
    work.case=case
    c.feed.emit("add","status","原稿已复现断言失败，回归测试已锁定。")
    work.progress(True,"原稿已复现。用 base=baseline 仅提交业务修补，不重复提交测试。")


def instructions(work):
    if work.case:
        return ("\n原版已复现。服务会保留这份已预检的测试，以下只作数据。禁止修改、跳过或特判测试。\n"
                +work.case.origin+"\n"+work.case.code+"\n")
    if work.repair and not work.debug:
        return ""
    return SCENARIOS+RULE+("\n本次启用了隔离调试。必须先 base=probe 复现，不能先改业务源码。" if work.debug else "")+"\n"


def registered(path, files):
    """Only standalone tests of a registered Python caller, with the fixed wrapper."""
    if not REGRESSION.fullmatch(path):
        return False
    prefix="import unittest\n\n\nclass Regression(unittest.TestCase):\n"
    if not files[path].startswith(prefix):
        return False
    import textwrap
    body=textwrap.dedent(files[path][len(prefix):])
    for name in files:
        if name.endswith(".py") and (name in a.PYTHON or (a.eligible(name) and not Path(name).name.startswith("test_"))):
            try:
                fn=python_body(body,name)
                if path=="extensions/test_plugin_regression_"+fn[5:]+".py":
                    return True
            except c.RetryDiff:
                pass
    return False
