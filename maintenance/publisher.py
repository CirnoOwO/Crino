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
CODE = re.compile(r"(?:src/(?:[A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.rs|extensions/(?:plugins|skland|bridge|server)\.py|plugins/(?:cq|sk|nc)/[A-Za-z0-9_-]+\.(?:py|html))")
HARD_PRIVATE = re.compile(
    r"(?i)(?:真实姓名|身份证号?|家庭地址|收货地址|联系电话|微信号|学号|手机号|QQ号|群号码?|"
    r"个人邮箱|私人邮箱|真实昵称|群昵称|群名片|真实住址|登录账号|个人账号)"
    r"\s*(?:[:=]|是|为)\s*\S|"
    r"(?:确认部署|/维护\s+确认)\s*[0-9a-f]{10}\b|"
    r"""(?:\d["']\s*\+\s*["'](?=\d))"""
)
# Prefer blocking a benign literal over publishing private data. No bypass in QQ.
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
    r"""["'\s]*(?:[:=：]|是)\s*["'\[\d\w]|"""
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


def blocked_at(path, line=None, reason="请在服务器核查源码", *, rule="unknown"):
    location = ("（" + path + (f" 第 {line} 行" if line else "") + "）") if path else ""
    exc = Blocked("隐私检查拦截"+location+"，"+reason)
    exc.path, exc.line, exc.rule = path, line, rule
    return exc


def denied_text(normalized, denied):
    if not denied:
        return False
    folded = normalized.casefold()
    compact = re.sub(r"[\s'\"+._-]", "", folded)
    return any(v in folded or (len(v)>=5 and v in compact) for v in denied)


def scan(text, denied, *, path=None, first=1, lines=None, findings=None,
         plugin_source=None, additions=None, python_facts=None):
    def blocked(line, rule):
        # The maintenance editor works in source coordinates. The publication
        # report instead identifies the exact file and line proposed for Git.
        if additions is not None and path.startswith("plugins/"):
            line = additions.get(line)
        return blocked_at(path, line, rule=rule)

    normalized = unicodedata.normalize("NFKC", text)
    # These checks always inspect the complete unmasked block and cannot be appealed.
    credential = (next(privacy_review.credential_hits(normalized,diff=additions is not None),None)
                  if findings is not None and lines is not None else c.CREDENTIAL.search(normalized))
    hard = (credential or c.SOURCE_SECRET.search(normalized)
            or HARD_PRIVATE.search(normalized))
    if hard or any(unicodedata.category(ch) in {"Cf","Cs"} or ch=="\0" for ch in text) or denied_text(normalized,denied):
        rule = "credential" if credential else "protected"
        raise blocked(first+normalized.count("\n",0,hard.start()) if hard else None, rule)
    for hit in SENSITIVE.finditer(normalized):
        line = first + normalized.count("\n",0,hit.start())
        fact = None
        if findings is not None and lines is not None and (path.endswith((".rs",".py")) or additions):
            offset = normalized.rfind("\n",0,hit.start())+1
            end = normalized.find("\n",hit.start())
            raw = lines[line-1].removesuffix("\n")
            if (raw == normalized[offset:end if end>=0 else None] and raw.isascii()
                    and "\n" not in hit[0] and len(findings)<64):
                start, stop = hit.start()-offset, hit.end()-offset
                if path.endswith(".rs"):
                    fact = privacy_review.evidence(lines,line-1,start,stop)
                elif additions is None and python_facts is not None:
                    fact = python_facts.get((line,start,stop))
                elif plugin_source is not None and line in additions and path.endswith((".py", ".py.patch")):
                    if python_facts is None:
                        python_facts = privacy_review.python_evidence(plugin_source,fixtures=True)
                    # Strip only the leading '+' in the verified addition.
                    fact = python_facts.get((additions[line], start-1, stop-1))
        if not fact:
            # Classify the match only after deciding to reject it. Never return its value.
            value = hit[0]
            if value[:1].isdecimal():
                rule = "number"
            elif "://" in value or "@" in value or "/" in value:
                rule = "network"
            elif len(value) >= 36:
                rule = "opaque"
            else:
                rule = "field"
            raise blocked(line, rule)
        findings.append((path,line,fact))


def plugin_patch(name, original, current):
    if original == current:
        return None
    lines = difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                 "a/"+name, "b/"+name, n=0)
    return "".join(line if line.endswith("\n") else line+"\n\\ No newline at end of file\n"
                   for line in lines)


def checked_patch(name, original, current, denied, findings, *, preview=False):
    """Scan the entire outgoing patch, including deletions and diff metadata."""
    path = "extensions/patches/" + name.removeprefix("plugins/") + ".patch"
    patch = plugin_patch(name, original, current)
    if patch is None:
        return path, None
    lines = patch.splitlines(keepends=True)
    source = current.splitlines(keepends=True)
    added = {}
    row = None
    for number, line in enumerate(lines, 1):
        hunk = re.fullmatch(r"@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@\n", line)
        if hunk:
            row = int(hunk[1])
        elif row is not None and line.startswith("+"):
            # No context (n=0). Headers, removals and newline markers are
            # never eligible, even if identical text exists elsewhere.
            if 0 < row <= len(source) and line[1:].removesuffix("\n") == source[row-1].removesuffix("\n"):
                added[number] = row
            row += 1
    scan(patch, denied, path=name if preview else path, lines=lines,
         findings=findings, plugin_source=current, additions=added)
    return path, patch


def scan_changes(path, prev, content, denied, findings):
    # Scan every replacement line, independent of Git's diff heuristics.
    lines = content.splitlines(keepends=True)
    facts = privacy_review.python_evidence(content,fixtures=False) if path.endswith(".py") else None
    matcher = difflib.SequenceMatcher(None, prev.splitlines(keepends=True), lines, autojunk=False)
    for op, _, _, start, end in matcher.get_opcodes():
        if op in ("replace", "insert"):
            scan("".join(lines[start:end]), denied, path=path, first=start+1,
                 lines=lines,findings=findings,python_facts=facts)


def preflight(old, new):
    """Check new source before testing. Publication independently checks the final release."""
    findings = []
    denied = private_literals() if (c.APP/"private/kovi.conf.toml").is_file() else ()
    initial = None
    for path, content in new.items():
        if content == old[path]:
            continue
        require(CODE.fullmatch(path) and c.EDITABLE.fullmatch(path))
        if path.startswith("plugins/"):
            if initial is None:
                cursor = ROOT/"cursor.json"
                initial = release("initial", c.read(cursor)["initial"]) if cursor.is_file() else old
            checked_patch(path, initial[path], content, denied, findings, preview=True)
        else:
            scan_changes(path,old[path],content,denied,findings)


def plan(initial, old, new, denied):
    """Map the last published release to the successful release, never a directory upload."""
    require(initial.keys() == old.keys() == new.keys())
    files = {}
    findings = []
    for name in sorted(new):
        if new[name] == old[name]:
            continue
        require(CODE.fullmatch(name) and c.EDITABLE.fullmatch(name))
        if name.startswith("plugins/"):
            # Never add a full server-only third-party file or unchanged context.
            prev = plugin_patch(name, initial[name], old[name])
            path, content = checked_patch(name, initial[name], new[name], denied, findings)
        else:
            path, prev, content = name, old[name], new[name]
            scan_changes(path, prev, content, denied, findings)
        files[path] = (prev, content)
    # Do not contact the model if any file in the batch failed a hard check.
    if findings:
        approved, index, reason = privacy_review.assess([fact for _,_,fact in findings])
        if approved is not True:
            location = findings[index][:2] if index is not None else (None, None)
            raise blocked_at(*location, reason=reason)
        print("Privacy review accepted",len(findings),"structural findings",flush=True)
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


class Repository:
    def __init__(self, index):
        self.managed = False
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

    def push(self, commit):
        # Host-initiated pushes must use this same transport. The controller
        # already owns a ticket and independently records its verified parent.
        if not self.managed and (ROOT/"direct-base.json").is_file():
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
                and (not maintenance or self.managed) and (not coauthor or not self.managed),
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
        if before_push:
            before_push(parent, commit)
        if maintenance or coauthor:
            require(author == cirno_author(), "推送前 GitHub 署名配置已变化")
        self.push(commit)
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
        repo.managed = True
        try:
            head = repo.publish(files, before_push=record,
                                maintenance=state["publication"].get("via") == "maintenance")
        finally:
            repo.managed = False
        c.save(ROOT/"cursor.json",dict(cursor,version=state["active"],
                                       hash=state["publication"]["hash"],commit=head))
        if (ROOT/"direct-base.json").is_file():
            try:
                import direct_release
                direct_release.checkpoint(confirmed=head)
            except Exception as exc:
                print("Direct workshop baseline unavailable",type(exc).__name__,flush=True)
        return head[:12]
