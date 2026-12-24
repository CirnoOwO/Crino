"""Publish reviewed code only, using a private bare repository and a fixed remote."""
import difflib
import fcntl
from pathlib import Path
import re
import shlex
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
    r"(?i)(?:真实姓名|身份证号?|家庭地址|收货地址|联系电话|微信号|学号|手机号|QQ号|群号码?)"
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


def blocked_at(path, line=None, reason="请在服务器核查源码"):
    location = ("（" + path + (f" 第 {line} 行" if line else "") + "）") if path else ""
    return Blocked("隐私检查拦截"+location+"，"+reason)


def scan(text, denied, *, path=None, first=1, lines=None, findings=None):
    normalized = unicodedata.normalize("NFKC", text)
    compact = re.sub(r"[\s'\"+._-]", "", normalized.casefold())
    # These checks always inspect the complete unmasked block and cannot be appealed.
    hard = (c.CREDENTIAL.search(normalized) or c.SOURCE_SECRET.search(normalized)
            or HARD_PRIVATE.search(normalized))
    if hard or any(unicodedata.category(ch) in {"Cf","Cs"} or ch=="\0" for ch in text) or any(
            v in normalized.casefold() or (len(v)>=5 and v in compact) for v in denied):
        raise blocked_at(path,first+normalized.count("\n",0,hard.start()) if hard else None)
    for hit in SENSITIVE.finditer(normalized):
        line = first + normalized.count("\n",0,hit.start())
        fact = None
        if findings is not None and lines is not None and path.endswith(".rs"):
            offset = normalized.rfind("\n",0,hit.start())+1
            end = normalized.find("\n",hit.start())
            raw = lines[line-1].removesuffix("\n")
            if (raw == normalized[offset:end if end>=0 else None] and raw.isascii()
                    and "\n" not in hit[0] and len(findings)<64):
                fact = privacy_review.evidence(lines,line-1,hit.start()-offset,hit.end()-offset)
        if not fact:
            raise blocked_at(path,line)
        findings.append((path,line,fact))


def plugin_patch(name, original, current):
    if original == current:
        return None
    lines = difflib.unified_diff(original.splitlines(True), current.splitlines(True),
                                 "a/"+name, "b/"+name, n=0)
    return "".join(line if line.endswith("\n") else line+"\n\\ No newline at end of file\n"
                   for line in lines)


def scan_changes(path, prev, content, denied, findings):
    # Scan every replacement line, independent of Git's diff heuristics.
    lines = content.splitlines(keepends=True)
    matcher = difflib.SequenceMatcher(None, prev.splitlines(keepends=True), lines, autojunk=False)
    for op, _, _, start, end in matcher.get_opcodes():
        if op in ("replace", "insert"):
            scan("".join(lines[start:end]), denied, path=path, first=start+1,
                 lines=lines,findings=findings)


def preflight(old, new):
    """Check new source before testing. Publication independently checks the final release."""
    findings = []
    denied = private_literals() if (c.APP/"private/kovi.conf.toml").is_file() else ()
    for path, content in new.items():
        if content != old[path] and path.endswith(".rs"):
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
            path = "extensions/patches/" + name.removeprefix("plugins/") + ".patch"
            prev = plugin_patch(name, initial[name], old[name])
            content = plugin_patch(name, initial[name], new[name])
            if content is not None:
                scan(content, denied, path=path)
        else:
            path, prev, content = name, old[name], new[name]
            scan_changes(path, prev, content, denied, findings)
        files[path] = (prev, content)
    # Do not contact the model if any file in the batch failed a hard check.
    if findings:
        if not privacy_review.approve([fact for _,_,fact in findings]):
            raise blocked_at(*findings[0][:2],reason="模型复核未全部通过，未推送，请在服务器核查")
        print("Privacy review accepted",len(findings),"structural findings",flush=True)
    return files


def destination():
    url = (ROOT/"remote").read_text().strip()
    require(re.fullmatch(r"ssh://git@ssh\.github\.com:443/[A-Za-z0-9-]+/Crino\.git", url),
            "请核查本机 GitHub 目标")
    return url


class Repository:
    def __init__(self, index):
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

    def git(self, *args, data=b""):
        result = subprocess.run(["git","-c","core.hooksPath=/dev/null","-c","push.followTags=false",*args],
            cwd=ROOT/"git", env=self.env, input=data, capture_output=True, timeout=60)
        require(result.returncode == 0, "Git 操作失败，请检查连接、权限和远端分支")
        return result.stdout.decode("utf8")

    def fetch(self):
        self.git("fetch","--no-tags","--no-recurse-submodules",self.remote,REF)
        return self.git("rev-parse","FETCH_HEAD").strip()

    def push(self, commit):
        self.git("push",self.remote,commit+":"+REF)
        head = self.git("ls-remote","--exit-code",self.remote,REF).split()
        require(head == [commit, REF], "远端写入结果待核对")

    def publish(self, files):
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
        commit = self.git("commit-tree",tree,"-p",parent,"-m",
                          "feat: sync reviewed and deployed Cirno code").strip()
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
        files = plan(initial, previous, current, denied)
        # A slow review cannot authorize another release or a changed privacy policy.
        latest = c.read(c.STATE)
        require(not c.JOURNAL.exists() and not latest.get("pending")
                and latest["active"]==state["active"]
                and latest["publication"]["version"]==latest["active"]
                and latest["publication"]["hash"]==state["publication"]["hash"]
                and c.read(ROOT/"cursor.json")==cursor and private_literals()==denied,
                "复核期间版本或隐私配置有变化，未推送")
        release(state["active"],state["publication"]["hash"])
        head = Repository(Path(tmp)/"index").publish(files)
        c.save(ROOT/"cursor.json",dict(initial=cursor["initial"],version=state["active"],
                                       hash=state["publication"]["hash"],commit=head))
        return head[:12]
