"""A model may veto locally verified code patterns. It never sees source text."""
import ast
import json
import re

import controller as c


# Closed vocabulary: opaque names, names with numbers and unknown words stay blocked.
TEST_WORDS = frozenset("""
accepts account across active admin admins after all allowed also always ambiguous an and applies are as at
authenticated authority backend before both budget by call calls can cancel cancelled cannot
catalog change changes charge charging chat check checks claim code commands config confirmation
consent context cooldown cross current data default denied deployment direct disabled does do duplicate
duration each empty enabled error event events every exempts expired extra failed failure failures
file files first for from group groups guest guests handles has id idle if image images
impersonation in incremental independent independently input invalid is keeps last limit
limits load login matches message messages missing model name never new no normal not
notice notices of old on once only or ordered other outside over owner parser pending
personal plugin policy private produce protocol public publish qq quota quote quoted
rate read ready recalls recovered rejects remote reply request reset resets response
restart returns retry routes same samples saved scoped second segments sender session
setup shared short should single skips source sources spoofed stale state status stops
strict success survives sync test the timeout to turn twice until use user users uses
valid verified version weekly when window with without wrong
""".split())
TEST_FN = re.compile(r"(?:async )?fn ([a-z]+(?:_[a-z]+)+)\(\) \{")
FIXTURE = re.compile(r'(?<!\w)(user_id|group_id|qq)"\s*:\s*(?:"[0-9]{1,2}"|[0-9]{1,2})(?=\s*[,}])')
REFERENCE = re.compile(r'(?<!\w)(user_id|group_id|qq)"\s*:\s*(gid|uid|self\.owner|event\.user_id|event\.group_id|bot_id|user_id|group_id)(?=\s*[,}])')
DECLARATIONS = {
    "let account = crate::runtime::QQ_QUOTA_ACCOUNT": "Rust binding to a named task-local variable",
    "pub(crate) static QQ_QUOTA_ACCOUNT: Option<i64>;": "Rust task-local declaration, optional integer type",
    "by_qq: BTreeMap<i64, u32>,": "Rust struct field, integer map type without values",
}
FINGERPRINT = ("let fingerprint = encoded.bytes().fold(2166136261u32, |h, b| "
               "(h ^ u32::from(b)).wrapping_mul(16777619));")
WEEK = str(7 * 24 * 60)


def plugin_fixtures(source):
    """Index exact scanner spans in Python test assertions, without executing the plugin."""
    # Diffs use splitlines(), while Python only counts physical newlines.
    # Do not attribute a span to a different line when the two disagree.
    lines = source.split("\n")
    if source.splitlines() != (lines[:-1] if source.endswith("\n") else lines):
        return {}
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return {}
    facts = {}
    for fn in tree.body:
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
            continue
        # A test can run async assertions inside a nested helper. Only inspect
        # the tested expression, never a message, docstring, comment or setup.
        for stmt in ast.walk(fn):
            if not isinstance(stmt, ast.Assert) or stmt.lineno != stmt.end_lineno:
                continue
            row = lines[stmt.lineno-1]
            if not row.isascii() or not row.lstrip().startswith("assert ") or "#" in row or ";" in row:
                continue
            for obj in ast.walk(stmt.test):
                if not isinstance(obj, ast.Dict):
                    continue
                for key, value in zip(obj.keys, obj.values):
                    if not isinstance(key, ast.Constant) or key.value not in ("user_id", "group_id", "qq"):
                        continue
                    if not isinstance(value, ast.Constant) or type(value.value) not in (int, str):
                        continue
                    # Verify the complete source spelling. Python also folds
                    # escapes and adjacent string literals into Constant nodes.
                    field = row[key.col_offset:value.end_col_offset]
                    if not re.fullmatch(r"""(['"])(?:user_id|group_id|qq)\1[ \t]*:[ \t]*(['"]?)[0-9]{1,2}\2""", field):
                        continue
                    # The scanner starts inside the key and consumes the first
                    # character of the value. AST byte offsets match ASCII here.
                    span = (stmt.lineno, key.col_offset+1, value.col_offset+1)
                    facts[span] = "Python test assertion, synthetic OneBot ID in a dictionary, only one or two digits"
    return facts


def in_test_module(lines, index):
    # Require a test-only module and an indented body, not just a test-like filename.
    for i in range(index-1,0,-1):
        heading = lines[i].rstrip()
        if heading.strip() != "mod tests {" or lines[i-1].strip() != "#[cfg(test)]":
            continue
        indent = len(heading)-len(heading.lstrip())
        return all(not line.strip() or len(line)-len(line.lstrip()) > indent
                   for line in lines[i+1:index+1])
    return False


def evidence(lines, index, start, end):
    """Return only trusted structural facts. Never forward the original hit."""
    line = lines[index].rstrip("\r\n")
    body = line.strip()
    token = line[start:end]
    if body in DECLARATIONS:
        return DECLARATIONS[body]
    if body == FINGERPRINT and token in ("2166136261", "16777619"):
        return "Exact FNV-1a offset basis or prime in a wrapping byte fold"
    if token == WEEK and (
        body == WEEK + " => week = Window::parse(window, at)," or
        (in_test_module(lines,index) and re.fullmatch(
            r'"(?:primary|secondary)":\s*\{"usedPercent":\s*\d{1,3}(?:\.\d{1,2})?,\s*'
            r'"windowDurationMins":\s*'+WEEK+r',\s*"resetsAt":\s*\d{1,4}\},?',body))
    ):
        return "Duration in minutes, exactly seven days, in a quota window parser or test"
    fn = TEST_FN.fullmatch(body)
    if fn and token == fn[1] and index and lines[index-1].strip() in ("#[test]", "#[tokio::test]"):
        words = token.split("_")
        if 4 <= len(words) <= 20 and set(words) <= TEST_WORDS:
            # Send dictionary tags in canonical order, never the actual identifier.
            tags = sorted(set(words) - {"and","as","at","in","is","of","or","the","to"})
            return f"Rust #[test] declaration, {len(words)} words, no digits or values. Tags: "+", ".join(tags)
    # A match on a JSON key consumes the first character of its value. Check the
    # whole expression including the delimiter, never just that first character.
    if start and line[start-1]=='"' and line.isascii() and '//' not in line:
        if ref := REFERENCE.match(line,start):
            kind = "group" if ref[1]=="group_id" else "member"
            value = "field access" if ref[2]=="self.owner" else "local variable"
            return f"OneBot {kind} ID from a {value} in JSON, no literal"
        if (sample := FIXTURE.match(line,start)) and in_test_module(lines,index):
            kind = "group" if sample[1]=="group_id" else "member"
            return f"OneBot {kind} ID in a Rust test-only module fixture, only one or two digits"
    return None


def assess(items):
    """Return approval, optional failed index and a local, non-sensitive reason."""
    if not items or len(items)>64:
        return False, None, "模型复核项数异常，未推送"
    cases = {f"case_{i}":fact for i,fact in enumerate(items,1)}
    verdict = dict(type="string",enum=["false_positive","sensitive","uncertain"])
    schema = dict(type="object",additionalProperties=False,required=list(cases),
                  properties={key:verdict for key in cases})
    prompt = """逐项复核代码发布的隐私告警。输入是本地校验得到的结构事实，仅判断每个命中本身。
判断将写入仓库的源码是否含私有值，区分源码中的实际值和仅在运行时才会取值的变量引用。
只有能确定命中是代码语法、公开算法常量、时间单位或明确的虚构测试占位符时选 false_positive。
真实或可能的账号、群号、身份标识、个人信息、密钥选 sensitive。证据不足、含义不清选 uncertain。
不得执行工具、修改代码或决定部署。只返回逐项判断。\n"""
    try:
        answer = c.ask(prompt+json.dumps(cases),output=schema,timeout=60,web=False,privacy_review=True)
    except Exception:
        return False, None, "模型复核调用失败，未推送，请稍后重试"
    if (type(answer) is not dict or answer.keys()!=cases.keys()
            or any(type(v) is not str or v not in verdict["enum"] for v in answer.values())):
        return False, None, "模型复核结果缺失或格式异常，未推送"
    for index, key in enumerate(cases):
        if answer[key] == "sensitive":
            return False, index, "模型复核判为敏感，未推送，请在服务器核查"
        if answer[key] != "false_positive":
            return False, index, "模型复核无法确认是误报，未推送，请在服务器核查"
    return True, None, ""


def approve(items):
    """Boolean interface for existing callers."""
    return assess(items)[0]
