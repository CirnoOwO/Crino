"""Publish reviewed code only, using a private bare repository and a fixed remote."""
import difflib
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import tempfile
import tomllib
import unicodedata

import controller as c
import privacy_review

REMOTE = None  # tests supply an isolated local destination
REF = "refs/heads/main"
ROOT = c.ROOT / "publish"
CODE = re.compile(r"(?:src/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.rs|extensions/(?:plugins|skland|bridge|server|(?:test_)?plugin_[a-z][a-z0-9_]{0,47})\.py|plugins/(?:cq|sk|nc)/[A-Za-z0-9_-]+\.(?:py|html))")
# These two coarse filters are for unreviewed user input and operational logs.
HARD_PRIVATE = re.compile(
    r"(?i)(?:真实姓名|身份证号?|家庭地址|收货地址|联系电话|微信号|学号|手机号|QQ号|群号码?|"
    r"个人邮箱|私人邮箱|真实昵称|群昵称|群名片|真实住址|登录账号|个人账号)"
    r"\s*(?:[:=]|是|为)\s*\S|"
    r"(?:确认部署|/维护\s+确认)\s*[0-9a-f]{10}\b|"
    r"""(?:\d["']\s*\+\s*["'](?=\d))"""
)
SENSITIVE = re.compile(
    r"(?ix)"
    r"\d{5,}|(?:\d[ ._-]*){7,}|(?:\d{1,3}\.){3}\d{1,3}|"
    r"(?:https?|wss?|ssh|ftp)://|[\w.+-]+@[\w.-]+\.\w+|"
    r"(?:/home/|/users/|[a-z]:[\\/]users[\\/]|\.ssh/|\.codex/|/private/)|"
    r"(?:bearer|basic)\s+\S+|BEGIN[\s\w]*PRIVATE\ KEY|ssh-(?:ed25519|rsa)\s|"
    r"(?:sk-|gh[pousr]_|github_pat_|AKIA|AIza|xox[baprs]-)[\w-]{6,}|"
    r"[A-Za-z0-9+/=_-]{36,}|(?:\\(?:x[\da-f]{2}|u[\da-f]{4})){2,}|"
    r"(?:password|passwd|token|secret|cookie|authorization|credentials?|api[_-]?key|"
    r"session(?:[_-]?id)?|user(?:name|_id)|group_id|owner_qq|qq|account|email|phone|"
    r"群号|房间号?|宿舍号?|寝室号?|学号|姓名|手机号?|邮件地址|住址|账号|帐号|密钥|口令|密码)"
    r"""["'\s]*(?:[:=：]|是(?!否))\s*["'\[\d\w]|"""
    r"(?:/维护\s+确认|/skdlogin)\s+\S+"
)


class Blocked(Exception):
    pass


def require(condition, message="版本或路径核验失败"):
    if not condition:
        raise Blocked(message)


def private_literals():
    private = c.APP / "private"
    kovi = tomllib.loads((private/"kovi.conf.toml").read_text())
    values = [str(kovi["config"]["main_admin"]), kovi["server"]["access_token"], str(Path.home())]
    values.extend([Path.home().name, destination().split("/")[-2]])
    policy = private/"maintenance.toml"
    if policy.exists():
        settings = tomllib.loads(policy.read_text())
        if settings.get("group_id"):
            values.append(str(settings["group_id"]))
        values.extend(settings.get("text_aliases",[]))
    extra = private/"publish-deny.txt"
    if extra.exists():
        values.extend(extra.read_text().splitlines())
    return [unicodedata.normalize("NFKC",s.strip()).casefold() for s in values if s.strip()]


# Only this closed vocabulary may cross the rejected-candidate boundary. Never
# attach the literal, a fragment, a digest of a secret, or an exception message.
DIAGNOSTICS = {
    "no_personal_data": ("写码自查发现身份风险", "移除可识别的资料、称呼和原话，重新核对示例及日志。"),
    "no_secrets": ("写码自查发现凭据风险", "使用已有配置，移除凭据、内部地址和路径。"),
    "correct_audience": ("写码自查未确认接收范围", "追溯取值、存储、回显和接收方，保持原有权限。"),
    "public_scope": ("写码自查未确认公开范围", "只保留本次可公开的修改，不包含私有实现和环境信息。"),
    "protected": ("受保护的内容", "只引用已有安全配置或事件字段，不写入真实资料。"),
    "credential": ("疑似凭据或认证字段", "保留认证校验，引用已有配置，不在代码或测试中写入凭据。"),
    "identity": ("疑似个人标识", "不要写入联系方式、收件人或可识别的个人信息。"),
    "invisible": ("隐藏字符或无效文本", "检查新增文本的编码和不可见字符。"),
    "number": ("较长数字或疑似编号", "确认数值用途。测试只用一两位虚构编号，时间量使用有单位的标准写法。"),
    "network": ("网址或网络地址", "不要写入实际地址。沿用已验证的来源、协议与安全校验。"),
    "path": ("本机路径", "复用配置目录，不写真实路径。"),
    "opaque": ("长标识符或不透明字符串", "使用简明的技术命名。不要把私有内容写入标识符。"),
    "field": ("敏感字段或取值来源不明", "核对类型与来源，仅引用经过验证的字段。"),
    "limit": ("结构复核项数超出范围", "检查不必要的重复修改，保留完整功能与测试。"),
    "diff": ("完整差异含疑似凭据", "核对修改边界与相邻上下文，不还原保护行。"),
    "unknown": ("无法确认内容安全", "核对取值来源，无法证明安全就停止。"),
}


def blocked_at(path, line=None, reason="请在服务器核查源码", *, rule="unknown", origin="候选"):
    location = ("（" + path + (f" 第 {line} 行" if line else "") + "）") if path else ""
    key = rule if rule in DIAGNOSTICS else "unknown"
    label = " · "+DIAGNOSTICS[key][0] if key!="unknown" else ""
    exc = Blocked("隐私检查拦截"+location+label+"，"+reason)
    exc.path, exc.line, exc.rule = path, line, key
    exc.origin = origin
    return exc


def normalized_text(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text)
                   if unicodedata.category(ch) != "Cf")


def denied_text(text, denied):
    if not denied:
        return False
    folded = normalized_text(text).casefold()
    compact = re.sub(r"[\s'\"+._-]", "", folded)
    for value in denied:
        key = normalized_text(value).casefold()
        simple = re.sub(r"[\s'\"+._-]", "", key)
        if (key and key in folded) or (len(simple) >= 5 and simple in compact):
            return True
    return False


# These complete statements are recognized only in the administrator's code
# preview. Never carve exceptions out of chat, log lines or mixed statements.
TECHNICAL_ROW = re.compile(
    r"[ +\-]?[ \t]*(?:let[ \t]+)?(?:"
    r"(?:timeout|interval|delay|window|cooldown)_(?:ms|secs|seconds|minutes)"
    r"[ \t]*=[ \t]*[0-9]{1,9}|"
    r"(?:group_id|user_id|owner_qq|qq|account)[ \t]*=[ \t]*"
    r"(?:event|sender|config|settings|ctx)\.(?:group_id|user_id|qq|owner_qq|account)|"
    r"""(?:docs?|help)_url[ \t]*=[ \t]*(["'])https://example\.(?:org|com|net)/(?:help|docs?)/?\1"""
    r")[ \t]*;?[ \t]*"
)


def screen_unreviewed(text, denied, *, code_preview=False):
    """Conservative masking for unreviewed chat, notifications and progress logs only."""
    scan(text, denied)
    if code_preview and TECHNICAL_ROW.fullmatch(text):
        return
    value = unicodedata.normalize("NFKC",text)
    if (c.CREDENTIAL.search(value) or HARD_PRIVATE.search(value) or SENSITIVE.search(value)
            or any(unicodedata.category(ch) in {"Cf","Cs"} for ch in value)):
        raise Blocked("未审核内容已隐藏")


def scan(text, denied, *, path=None, first=1, additions=None):
    """Local exclusions only. This function can never authorize publication."""
    def blocked(line, rule):
        if additions is not None and path and path.startswith("plugins/"):
            if line not in additions:
                return blocked_at(path,line,rule=rule,origin="累计补丁")
            line = additions[line]
        return blocked_at(path, line, rule=rule)

    normalized = normalized_text(text)
    credential = next(privacy_review.credential_hits(normalized), None)
    if credential:
        raise blocked(first+normalized.count("\n",0,credential.start()),"credential")
    if "\0" in text:
        raise blocked(first+text.count("\n",0,text.index("\0")),"invisible")
    if denied_text(normalized,denied):
        # Do not guess a source line for a value split across rows.
        line = next((first+i for i,row in enumerate(normalized.split("\n")) if denied_text(row,denied)),None)
        raise blocked(line,"protected")


def plugin_patch(name, original, current):
    if original == current:
        return None
    lines = difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                 "a/"+name, "b/"+name, n=0)
    return "".join(line if line.endswith("\n") else line+"\n\\ No newline at end of file\n"
                   for line in lines)


def checked_patch(name, original, current, denied, *, preview=False):
    """Scan the entire outgoing patch, including deletions and diff metadata."""
    path = "extensions/patches/" + name.removeprefix("plugins/") + ".patch"
    patch = plugin_patch(name, original, current)
    if patch is None:
        return path, None
    lines = patch.splitlines(keepends=True)
    added, positions = {}, {}
    # Zero-context output can contain just the value of a multi-line secret.
    # Check both complete inputs before looking at the exported patch rows.
    source = {"-":original.splitlines(True), "+":current.splitlines(True)}
    visible = {sign:c.source_view(text,denied=denied)[0].splitlines(True)
               for sign,text in (("-",original), ("+",current))}
    for number, line in enumerate(lines, 1):
        hunk = re.fullmatch(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@\n", line)
        if hunk:
            positions = {"-":int(hunk[1]), "+":int(hunk[2])}
        elif positions and line[0] in positions:
            sign = line[0]
            row = positions[sign]
            require(0 < row <= len(source[sign]) and
                    line[1:].removesuffix("\n") == source[sign][row-1].removesuffix("\n"))
            if sign == "+":
                added[number] = row
            if visible[sign][row-1] != source[sign][row-1]:
                rule = "credential" if next(privacy_review.credential_hits(normalized_text(line[1:])), None) else "protected"
                if preview and sign == "+":
                    raise blocked_at(name,row,rule=rule)
                raise blocked_at(name if preview else path,number,rule=rule,origin="累计补丁")
            positions[sign] += 1
    scan(patch, denied, path=name if preview else path, additions=added)
    return path, patch


def scan_changes(path, prev, content, denied):
    # Scan every replacement line, independent of Git's diff heuristics.
    lines = content.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, prev.splitlines(keepends=True), lines, autojunk=False)
    for op, _, _, start, end in matcher.get_opcodes():
        if op in ("replace", "insert"):
            scan("".join(lines[start:end]), denied, path=path, first=start+1)


def preflight(old, new):
    """Check new source before testing. Publication independently checks the final release."""
    c.authoring.check_tree(old,new)
    denied = private_literals() if (c.APP/"private/kovi.conf.toml").is_file() else ()
    initial = None
    for path, content in new.items():
        if content == old.get(path):
            continue
        require(CODE.fullmatch(path) and c.writable_path(path,denied))
        if path.startswith("plugins/"):
            if initial is None:
                cursor = ROOT/"cursor.json"
                initial = release("initial", c.read(cursor)["initial"]) if cursor.is_file() else old
            checked_patch(path, initial[path], content, denied, preview=True)
        else:
            scan_changes(path,old.get(path,""),content,denied)


def plan(initial, old, new, denied):
    """Map the last published release to the successful release, never a directory upload."""
    c.authoring.check_tree(initial,old)
    c.authoring.check_tree(old,new)
    files = {}
    for name in sorted(new):
        if new[name] == old.get(name):
            continue
        require(CODE.fullmatch(name) and c.writable_path(name,denied))
        if name.startswith("plugins/"):
            # Never add a full server-only third-party file or unchanged context.
            prev = plugin_patch(name, initial[name], old[name])
            path, content = checked_patch(name, initial[name], new[name], denied)
        else:
            path, prev, content = name, old.get(name), new[name]
            scan_changes(path, prev or "", content, denied)
        files[path] = (prev, content)
    # The sole publication verdict is bound to the final Git commit by push().
    return files


def destination():
    url = (ROOT/"remote").read_text().strip()
    require(re.fullmatch(r"ssh://git@ssh\.github\.com:443/[A-Za-z0-9-]+/Crino\.git", url),
            "请核查本机 GitHub 目标")
    return url


def cirno_author():
    """The operator pins a public GitHub identity here. No login or token is needed."""
    path = ROOT / "cirno-github.json"
    invalid = "请检查服务器上的 GitHub 署名配置"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise Blocked(invalid) from None
    try:
        with os.fdopen(fd, "rb") as handle:
            info = os.fstat(handle.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and stat.S_IMODE(info.st_mode) == 0o600 and info.st_nlink == 1
                    and info.st_size <= 512, invalid)
            account = json.loads(handle.read(513))
    except (OSError, ValueError):
        raise Blocked(invalid) from None
    require(isinstance(account, dict) and set(account) == {"id", "login"}, invalid)
    number, login = account["id"], account["login"]
    require(type(number) is int and 0 < number < 2**63
            and isinstance(login, str) and len(login) <= 39
            and re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", login), invalid)
    return f"{number}+{login}@users.noreply.github.com"


def private_path(name):
    return (any(part in ("", ".", "..", "private", ".git", ".local") or part.startswith(".env")
                for part in name.lower().split("/"))
            or re.search(r"(?i)(?:^|[./_-])(?:diary|speech|secrets?|credentials|env)(?:[./_-]|$)|\.(pem|key)$",name) is not None)


def empty_template(text):
    """Only the tracked root example can contain comments and empty declarations."""
    return all(not line or line.startswith("#") or re.fullmatch(
        r"(?:(?:CIRNO|OPENAI|ANTHROPIC|TELEGRAM|CODEX)_[A-Z0-9_]+|COMPOSE_PROFILES)=", line
    ) for line in text.split("\n"))


def review_view(name, text, denied):
    """Remove diff prefixes on both sides before masking serialized patches."""
    visible = c.source_view(text,denied=denied)[0].splitlines(True)
    if not name.lower().endswith((".patch",".diff")):
        return visible
    rows = text.splitlines(True)
    for side in ("+", "-"):
        indexes = [i for i,line in enumerate(rows) if line.startswith((side," "))]
        source = [rows[i][1:] or "\n" for i in indexes]
        shadow = c.source_view("".join(source),denied=denied)[0].splitlines(True)
        require(len(shadow)==len(source))
        for i,original,masked in zip(indexes,source,shadow):
            if original!=masked:
                visible[i] = c.HIDDEN + "\n"
    return visible


def review_rows(name, before, after, denied):
    """Review only the actual public delta. Never read the server work tree."""
    scan(name,denied)
    if private_path(name):
        # The existing tracked scanner contains "secret" in its name. Only let
        # edits of this public source file enter normal content and model review.
        # Neither special case grants the maintenance writer access to the path.
        header = '#!/usr/bin/env python3\n"""Pre-commit / pre-reincarnation leak scanner'
        scanner = name == "scripts/core/secret-guard.py" and all(
            source.startswith(header) for source in (before, after))
        template = name == ".env.example" and empty_template(before) and empty_template(after)
        require(template or scanner, "私有路径或已填写的环境模板不能发布")
    require("\0" not in before+after, "无法审核二进制文件")
    old, new = before.splitlines(True), after.splitlines(True)
    left, right = (review_view(name,text,denied) for text in (before,after))
    require(len(left)==len(old) and len(right)==len(new))
    rows = []
    groups = difflib.SequenceMatcher(None,old,new,autojunk=False).get_grouped_opcodes(2)
    for op,a,b,x,y in (step for group in groups for step in group):
        if op=="equal":
            # These lines already exist in the public parent. Never add local
            # worktree context or unmask an existing protected value.
            rows.extend((name,i+1,"上下文",left[i]) for i in range(a,b))
            continue
        rows.extend((name,i+1,"-",left[i]) for i in range(a,b))
        # Include every new row, even if it contains an unfamiliar number, URL,
        # identifier or account-related term. A protected addition must not pass
        # review under a placeholder.
        scan("".join(new[x:y]), denied, path=name, first=x+1)
        for i in range(x,y):
            if right[i] != new[i]:
                raise blocked_at(name,i+1,rule="protected")
            rows.append((name,i+1,"+",right[i]))
    return rows or [(name,0,"文件变更","")]


def review_commit(repo, commit):
    """Bind the privacy decision to the exact single-parent object about to leave this host."""
    require(re.fullmatch(r"[a-f0-9]{40}",commit))
    link = repo.git("rev-list","--parents","-n","1",commit).split()
    require(len(link)==2 and link[0]==commit, "仅审核当前分支上的单次变更")
    parent = link[1]
    denied = private_literals()
    # Check approved authors locally. No Git account or mailbox goes into a prompt.
    author, mail, committer, address = repo.git(
        "show","-s","--format=%an%x00%ae%x00%cn%x00%ce",commit).rstrip("\n").split("\0")
    require((committer,address)==(repo.env["GIT_COMMITTER_NAME"],repo.env["GIT_COMMITTER_EMAIL"])
            and ((author,mail)==(committer,address) or (author=="Cirno" and mail==cirno_author())),
            "提交署名不符合当前隐私设置")
    message = repo.git("show","-s","--format=%B",commit).strip()
    if "\n\nCo-authored-by: Cirno <" in message:
        who = cirno_author()
        require(who and message.endswith(f"\n\nCo-authored-by: Cirno <{who}>"))
        message = message.rsplit("\n\n",1)[0]
    scan(message,denied)
    rows = [("提交说明",0,"+",message)]
    entries = repo.git("diff-tree","--no-commit-id","--no-renames","--no-abbrev",
                       "-r","--raw","-z",parent,commit).split("\0")
    require(len(entries)>=3 and not entries[-1] and len(entries)%2==1)
    for i in range(0,len(entries)-1,2):
        old_mode, mode, first, last, op = entries[i].removeprefix(":").split()
        name = entries[i+1]
        require(op in ("A","D","M") and all(not bits or (
            stat.S_ISREG(bits) and stat.S_IMODE(bits) in (0o644,0o755)
        ) for bits in (int(old_mode,8),int(mode,8))))
        before = None if op=="A" else repo.git("cat-file","blob",first)
        after = None if op=="D" else repo.git("cat-file","blob",last)
        if repo.managed is not None:
            require(repo.managed.get(name)==(before,after), "待审核的提交与已核验的公开差异不一致")
        rows.extend(review_rows(name,before or "",after or "",denied))
    try:
        require(privacy_review.check_release(rows) is True, "GitHub 公开差异未通过模型隐私复核，未推送")
    except privacy_review.ReviewFailure as exc:
        raise Blocked(f"GitHub 公开差异未通过模型隐私复核，{exc}，未推送") from None
    require(private_literals()==denied and repo.git("ls-remote","--exit-code",repo.remote,REF).split()==[parent,REF],
            "复核期间远端或隐私配置已变化，未推送")
    return parent, denied


class Repository:
    def __init__(self, index):
        self.managed = None
        self.remote = REMOTE or destination()
        self.env = dict(PATH="/usr/bin:/bin", HOME=str(ROOT), LANG="C.UTF-8", TZ="UTC",
                        GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0",
                        GIT_INDEX_FILE=str(index), GIT_ALLOW_PROTOCOL="ssh",
                        GIT_AUTHOR_NAME="Cirno Maintainers", GIT_COMMITTER_NAME="Cirno Maintainers",
                        GIT_AUTHOR_EMAIL="noreply@cirno.invalid", GIT_COMMITTER_EMAIL="noreply@cirno.invalid",
                        GIT_SSH_COMMAND=shlex.join(["ssh","-F","/dev/null","-oBatchMode=yes",
                            "-oIdentitiesOnly=yes","-oStrictHostKeyChecking=yes","-oHostKeyAlgorithms=ssh-ed25519",
                            "-oUserKnownHostsFile="+str(ROOT/"known_hosts"),"-oConnectTimeout=10",
                            "-i",str(ROOT/"id_ed25519")]))

    def git(self, *args, data=b"", author=None):
        # Change only this one commit's author. Never mutate the committer,
        # global Git configuration, SSH identity or a subsequent operation.
        env = self.env
        if author is not None:
            require(args[0] == "commit-tree" and author == cirno_author(), "GitHub 署名配置已变化")
            env = dict(env, GIT_AUTHOR_NAME="Cirno", GIT_AUTHOR_EMAIL=author)
        result = subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","push.followTags=false",*args],
            cwd=ROOT/"git", env=env, input=data, capture_output=True, timeout=60)
        require(result.returncode == 0, "Git 操作失败，请检查连接、权限和远端分支")
        return result.stdout.decode("utf8")

    def fetch(self):
        self.git("fetch","--no-tags","--no-recurse-submodules",self.remote,REF)
        return self.git("rev-parse","FETCH_HEAD").strip()

    def push(self, commit, *, before_send=None):
        parent, denied = review_commit(self,commit)
        if before_send:
            before_send(parent,commit)
        require(private_literals()==denied, "推送前隐私配置已变化")
        # Host-initiated pushes must use this same transport. The controller
        # already owns a ticket and independently records its verified parent.
        if self.managed is None and (ROOT/"direct-base.json").is_file():
            try:
                import direct_release
                direct_release.before_push(self,commit)
            except Exception as exc:
                print("Direct workshop receipt unavailable",type(exc).__name__,flush=True)
        self.git("push",self.remote,commit+":"+REF)
        head = self.git("ls-remote","--exit-code",self.remote,REF).split()
        require(head == [commit, REF], "远端写入结果待核对")

    def publish(self, files, *, before_push=None, maintenance=False, coauthor=False):
        require(type(maintenance) is bool and type(coauthor) is bool
                and (not maintenance or self.managed is not None) and (not coauthor or self.managed is None),
                "请核对本次提交的署名来源")
        author = cirno_author() if maintenance or coauthor else None
        require(not coauthor or author, "请先配置 GitHub 共同署名")
        parent = self.fetch()
        self.git("read-tree",parent)
        changed = []
        for path, (before, after) in files.items():
            entry = self.git("ls-tree",parent,"--",path).strip()
            mode = "100644"
            actual = None
            if entry:
                mode, kind, oid, filename = entry.split()
                require(kind=="blob" and filename==path and mode in ("100644","100755"))
                actual = self.git("cat-file","blob",oid)
            if actual == after:
                continue  # Previous push succeeded but its acknowledgement was lost.
            require(actual == before, "远端同一文件已变动，未覆盖")
            if after is None:
                self.git("update-index","--index-info",data=("0 "+"0"*len(parent)+"\t"+path+"\n").encode())
            else:
                blob = self.git("hash-object","-w","--stdin",data=after.encode()).strip()
                self.git("update-index","--add","--cacheinfo",mode,blob,path)
            changed.append(path)
        if not changed:
            return parent
        tree = self.git("write-tree").strip()
        paths = self.git("diff-tree","--no-commit-id","--no-renames","-r","--name-only",parent,tree).splitlines()
        require(sorted(paths)==sorted(changed))
        message = "feat: sync reviewed and deployed Cirno code"
        if coauthor:
            message += f"\n\nCo-authored-by: Cirno <{author}>"
        commit = self.git("commit-tree",tree,"-p",parent,"-m",message,
                          author=author if maintenance else None).strip()
        def checked(base, sha):
            require((base,sha)==(parent,commit))
            if before_push:
                before_push(base,sha)
            if maintenance or coauthor:
                require(author == cirno_author(), "推送前 GitHub 署名配置已变化")
        self.push(commit,before_send=checked)
        return commit


def release(name, expected):
    require(name=="initial" or re.fullmatch("[0-9a-f]{12}",name))
    root = c.RELEASES/name
    require(root.is_dir() and not root.is_symlink())
    files = c.snapshot(root)
    require(c.digest(files)==expected, "发布源和测试版本不一致")
    return files


def publish(state):
    require(not c.JOURNAL.exists() and not state.get("pending"))
    require(state["active"] == state["publication"]["version"])
    with (ROOT/"lock").open("a") as lock, tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cursor = c.read(ROOT/"cursor.json")
        initial = release("initial",cursor["initial"])
        previous = release(cursor["version"],cursor["hash"])
        current = release(state["active"],state["publication"]["hash"])
        denied = private_literals()
        import overlay
        previous,current = overlay.views(cursor,state["publication"],previous,current)
        files = plan(initial, previous, current, denied)
        # A slow review cannot authorize another release or a changed privacy policy.
        latest = c.read(c.STATE)
        require(not c.JOURNAL.exists() and not latest.get("pending")
                and latest["active"]==state["active"]
                and latest["publication"]["version"]==latest["active"]
                and (latest["publication"]==state["publication"] or
                     (not files and latest["publication"].get("done") is True
                      and latest["publication"]["hash"]==state["publication"]["hash"]
                      and cursor["version"]==latest["active"]))
                and (not cursor.get("protected") or c.digest(c.read(ROOT/"protected.json"))==cursor["protected"])
                and c.read(ROOT/"cursor.json")==cursor and private_literals()==denied,
                "复核期间版本或隐私配置有变化，未推送")
        release(state["active"],state["publication"]["hash"])
        def record(parent, sha):
            # Fetching and preparing the tree can take time. Recheck immediately
            # before handing the new commit to the authenticated transport.
            live = c.read(c.STATE)
            require(not c.JOURNAL.exists() and not live.get("pending")
                    and live["active"] == state["active"] and live["publication"] == state["publication"]
                    and c.read(ROOT/"cursor.json")==cursor and private_literals()==denied
                    and (not cursor.get("protected") or c.digest(c.read(ROOT/"protected.json"))==cursor["protected"]),
                    "推送前版本或隐私配置有变化，未推送")
            release(state["active"],state["publication"]["hash"])
            if state["publication"].get("note"):
                try:
                    import workshop
                    workshop.remember(state["publication"], parent, sha)
                except Exception:
                    # The optional note must never prevent a reviewed code push.
                    print("Workshop receipt unavailable", flush=True)
        repo = Repository(Path(tmp)/"index")
        repo.managed = files.copy()
        try:
            head = repo.publish(files, before_push=record,
                                maintenance=state["publication"].get("via") == "maintenance")
        finally:
            repo.managed = None
        c.save(ROOT/"cursor.json",dict(cursor,version=state["active"],
                                       hash=state["publication"]["hash"],commit=head))
        if (ROOT/"direct-base.json").is_file():
            try:
                import direct_release
                direct_release.checkpoint(confirmed=head)
            except Exception as exc:
                print("Direct workshop baseline unavailable",type(exc).__name__,flush=True)
        return head[:12]
