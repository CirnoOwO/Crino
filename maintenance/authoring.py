"""Permissions for the isolated business-source editor. No user paths are opened here."""
import ast
import re
import tomllib

# One ASCII namespace per runtime. Files added here must travel through the
# same snapshot, tests, projection and publication as the corresponding entry.
ADDON = re.compile(r"(src/channel/qq/|extensions/)((?:test_)?plugin_[a-z][a-z0-9_]{0,47})\.(rs|py)")
GUIDE = "interfaces/business.md"
RULES = """可跨模块读取和修改本次索引里的业务源码。只读接口说明见 interfaces/business.md。不能改鉴权、受信程序、编排、依赖、运行配置或隐私规则。
允许为确有需要的插件新建 src/channel/qq/plugin_<name>.rs 和 extensions/plugin_<name>.py，也可新建同目录 test_plugin_<name> 同语言测试。名称用小写字母开头的小写字母、数字、下划线。先读取对应入口，再以空 before 和完整 after 新建。已有文件必须按原文替换，禁止覆盖、删除、重命名或让模块脱离入口。Rust 在 mod.rs 以 mod 注册，独立测试模块加 #[cfg(test)]。Python 使用入口的顶层 import，独立测试使用 unittest。改动须含测试和相应入口。按原规则将控件声明放在允许的位置。
base 选择 baseline 表示从最初的公开原稿交齐完整修改。只有测试失败后可选 candidate，保留上个通过隐私预检的版本并只补改出错部分。此时 reads 返回该版本，重新核对行号，panel 与 summary 始终针对全部改动。合并冲突时只可改选有唯一定位的可改区，不能根据保护行推测内容。"""

RUST = "src/channel/qq/mod.rs"
PYTHON = ("extensions/plugins.py", "extensions/server.py", "extensions/bridge.py", "extensions/skland.py")
CONTROL = re.compile(r"(?i)(?:^|[/_.-])(?:access|admin|approval|auth(?:entication|orization|z|n)?|config|credential|deploy(?:ment)?|guard|key|login|maintenance|password|permission|policy|privacy|private|sandbox|secret|security|session|token|trusted)s?(?:[/_.-]|$)")


def eligible(name):
    import publisher as p
    match = ADDON.fullmatch(name)
    if not match or p.private_path(name):
        return False
    folder, stem, language = match.groups()
    if (folder == "extensions/") != (language == "py"):
        return False
    return not CONTROL.search(stem)


def parents(name):
    return PYTHON if name.endswith(".py") else (RUST,)


def creation(name, existing, denied=()):
    import publisher as p
    return (eligible(name) and not p.denied_text(name, denied)
            and all(path.casefold()!=name.casefold() for path in existing)
            and any(path in existing for path in parents(name)))


def check_tree(old, current):
    """Only allow monotonic extensions. Cross-check at every release boundary."""
    import publisher as p
    p.require(old.keys() <= current.keys(), "不允许删除或重命名已有文件")
    for name in current.keys()-old.keys():
        p.require(creation(name,old) and current[name].strip() and
                  not any(k!=name and k.casefold()==name.casefold() for k in current),
                  "新文件不在插件命名空间或与已有文件冲突")


def python_imports(body):
    try:
        tree = ast.parse(body)
    except (ValueError, SyntaxError, RecursionError):
        return set()
    names = set()
    for st in tree.body:
        if isinstance(st,ast.Import):
            names.update(a.name for a in st.names)
        elif isinstance(st,ast.ImportFrom) and st.level==0:
            names.add(st.module)
    return names


def rust_code(body):
    """Do not accept module registrations inside comments or sample strings."""
    from privacy_fix import rust_spans
    pieces=[]
    last=0
    for _,start,end in rust_spans(body):
        pieces.append(body[last:start])
        pieces.append(" "+"\n"*body.count("\n",start,end))
        last=end
    return "".join(pieces)+body[last:]


def wiring(old, current):
    """Catch unregistered new modules before the offline compiler runs."""
    import controller as c
    rust=None
    imports=None
    for path in current:
        if not eligible(path) or (path in old and all(old.get(k)==current.get(k) for k in (*parents(path),path))):
            continue
        name = ADDON.fullmatch(path)[2]
        test = name.startswith("test_")
        if test and path.replace("/test_plugin_","/plugin_",1) not in current:
            import reproduction
            if not reproduction.registered(path,current):
                raise c.RetryDiff("独立插件测试须有对应的业务模块。")
        if path.endswith(".rs"):
            if rust is None:
                rust=rust_code(current.get(RUST,""))
            prefix = r"^\s*#\[cfg\(test\)\]\s*" if test else r"^\s*"
            if not re.search(prefix+r"(?:pub(?:\(super\)|\(crate\))?\s+)?mod\s+"+name+r"\s*;\s*$",
                             rust,re.M):
                raise c.RetryDiff("请在 QQ 的 mod.rs 中注册模块，独立测试加 #[cfg(test)]。")
            if not test and re.search(r"^\s*#\[cfg\(test\)\]\s*(?:pub(?:\(super\)|\(crate\))?\s+)?mod\s+"+
                                      name+r"\s*;",rust,re.M):
                raise c.RetryDiff("业务模块需要在正式路径注册，只有测试模块使用 #[cfg(test)]。")
        elif not test:
            if imports is None:
                imports=set().union(*(python_imports(current.get(k,"")) for k in PYTHON))
            if name not in imports:
                raise c.RetryDiff("请从已有 Python 业务入口使用顶层 import 接入新模块。")


def guide(files, sources, denied):
    """Only public names and caller locations; no dependency URLs, literals or config."""
    import publisher as p
    lines = ["业务接口索引（只读）。名称仅用于查找定义，调用前先读取实际实现及鉴权、收发路径。"]
    try:
        deps = tomllib.loads(files.get("Cargo.toml","")).get("dependencies",{})
    except (ValueError, RecursionError):
        deps = {}
    if isinstance(deps,dict):
        names = sorted(k for k in deps if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,50}",k)
                       and not p.private_path(k) and not p.denied_text(k,denied))
        if names:
            lines.append("现有 Rust 依赖名（不可新增依赖）："+" ".join(names))
    for path,rows in sorted(sources.items()):
        defs = []
        for n,line in enumerate(rows,1):
            m = re.match(r"^\s*(?:pub(?:\(\w+\))?\s+)?(?:async\s+)?(?:fn|def|class|struct|enum|trait|mod|type)\s+([a-zA-Z_][a-zA-Z_0-9]*)",line)
            if m and not p.denied_text(m[1],denied):
                defs.append(f"{m[1]} L{n}")
        if defs:
            lines.append(path)
            lines.extend(defs)
    return [s+"\n" for s in lines if not p.denied_text(s,denied)]


def nearby(sources, bounds, path, line):
    """Offer alternative *visible* anchors. Never move an edit on the author's behalf."""
    import controller as c
    rows = sources.get(path,())
    if not rows or not line:
        return ""
    spans = bounds.get(path,[(1,len(rows))])
    choices = []
    text = "".join(rows)
    for a,b in sorted(spans,key=lambda s:max(s[0]-line,line-s[1],0))[:3]:
        center = min(b,max(line,a))
        first,last = max(a,center-3),min(b,center+3)
        block = "".join(rows[first-1:last])
        if block.strip() and len(block)<=1600 and c.HIDDEN not in block and text.count(block)==1:
            choices.append(f"L{first}–{last}\n"+block)
    if not choices:
        return ""
    return "\n附近可重新选取的公开定位片段（只作参考，先核对真实调用关系）：\n"+"\n".join(choices)


def locate(sources, bounds, path, old):
    """Hints for a failed literal replacement. Never echo rejected content."""
    rows=sources.get(path)
    if not rows or not isinstance(old,str):
        return ""
    keys={s.strip() for s in old.splitlines() if 5<=len(s.strip())<=200}
    for n,row in enumerate(rows,1):
        if row.strip() in keys:
            return nearby(sources,bounds,path,n)
    return ""


def anchors(sources, bounds, original, live, path, line, denied, repairing):
    """A projection always reports baseline positions, even after a partial fix."""
    import controller as c
    import overlay
    if not repairing or path not in original or path not in live:
        return bounds,nearby(sources,bounds,path,line)
    before=original[path]
    rows=c.source_view(before,denied=denied)[0].splitlines(True)
    baseline={path:overlay.editable(before,live[path],rows)}
    tip=nearby({path:rows},baseline,path,line)
    if line and sources.get(path):
        for tag,i,j,x,_ in overlay.edits(rows,sources[path]):
            if tag=="equal" and i<=line-1<j:
                replacement=nearby(sources,bounds,path,line+x-i)
                if replacement:
                    tip+="\n在通过预检的返修版中，对应可选位置为："+replacement
                break
    return baseline,tip


def totals(output):
    """Rebuild recognised counters. No subprocess text is logged or echoed."""
    rows=[]
    for line in output[-16000:].splitlines():
        rust=re.fullmatch(r"test result: (ok|FAILED)\. ([0-9]{1,4}) passed; ([0-9]{1,4}) failed; .*",line)
        python=re.fullmatch(r"Ran ([0-9]{1,4}) tests? in ([0-9]{1,4})\.([0-9]{1,4})s",line)
        if rust:
            rows.append(f"test result: {rust[1]}. {int(rust[2])} passed; {int(rust[3])} failed; ")
        if python:
            rows.append(f"Ran {int(python[1])} tests in {int(python[2])}.{python[3]}s")
    return "\n".join(rows[-6:])


def diagnostics(stage, log, result, visible, denied):
    """Logs come from untrusted code. Emit known categories and public coordinates only."""
    import controller as c
    import overlay
    codes = re.findall(r"error\[(E[0-9]{4})\]",log)
    places = []
    mappings = {}
    pattern = r'(?:-->\s+|(?:panicked at )?|File "(?:/runtime/|/)?)([\w/-]+\.(?:rs|py))(?::|", line )([0-9]{1,7})\b'
    for path,n in re.findall(pattern,log):
        if path not in visible and path.endswith(".py"):
            path = "extensions/"+path
        if path not in visible or path not in result or not c.writer_path(path,denied):
            continue
        i = int(n)-1
        if path not in mappings:
            rows=c.source_view(visible[path],denied=denied)[0].splitlines(True)
            live=result[path].splitlines(True)
            eq=[(a,b,x-a) for op,a,b,x,_ in overlay.edits(live,visible[path].splitlines(True)) if op=="equal"]
            mappings[path]=rows,eq
        rows,eq = mappings[path]
        j = next((i+off for start,end,off in eq if start<=i<end),None)
        if j is not None and 0<=j<len(rows) and not rows[j].startswith(c.HIDDEN):
            place = f"{path}:{j+1}"
            if place not in places:
                places.append(place)
        if len(places)>=12:
            break
    advice = {
        "E0308":"核对参数及返回类型", "E0277":"核对类型约束", "E0425":"核对名称和可见范围",
        "E0432":"核对模块导入", "E0599":"核对接口及所需 trait", "E0382":"检查所有权移动",
        "E0502":"缩小冲突借用的范围", "E0061":"检查调用参数数量",
        "SyntaxError":"检查语法", "TypeError":"核对参数类型", "NameError":"核对名称",
        "ModuleNotFoundError":"核对模块注册和已有依赖", "KeyError":"核对字段与缺省值",
        "AssertionError":"核对预期和实际行为，不得放宽断言", "FAILED":"检查失败测试的行为约束"
    }
    hints = [message for tag,message in advice.items() if tag in log]
    generic = {"smoke":"核对实际收发、授权和模拟 QQ 的响应", "plugins":"检查插件加载、路由及测试",
               "rust":"检查编译或单元测试"}
    return len(codes),f"{stage} 测试失败。诊断编号和位置 {sorted(set(codes))[:12]} {places}。"+(
        "；".join(hints[:5]) or generic[stage])+"。"
