"""One-way import from two fixed files on the configured GitHub main branch."""
import difflib
import fcntl
import json
import secrets
import tempfile
import time
import tomllib
from pathlib import Path

import controller as c
import publisher as pub

FILES = {"SOUL.md": "examples/SOUL.example.md", "SOUL_LIGHT.md": "examples/SOUL_LIGHT.example.md"}
PLAN = "从本仓库 GitHub main 同步完整和简短人设，先核对内容并生成差异。另行确认部署后才替换线上文件，不回传私有人设。"


def source():
    with (pub.ROOT/"lock").open("a") as lock, tempfile.TemporaryDirectory(dir=pub.ROOT) as temp:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        repo = pub.Repository(Path(temp)/"index")
        head = repo.fetch()
        denied = pub.private_literals()
        files = {}
        for name, path in FILES.items():
            entry = repo.git("ls-tree", head, "--", path).strip().split()
            c.require(len(entry)==4 and entry[:2]==["100644","blob"] and entry[3]==path,
                      "仓库人设文件缺失或类型异常")
            oid = entry[2]
            c.require(0 < int(repo.git("cat-file","-s",oid)) <= 16*1024, "人设文件大小异常")
            value = repo.git("cat-file","blob",oid).replace("\r\n","\n")
            c.require(value.strip() and not any(ord(x)<32 and x not in "\n\t" for x in value),
                      "人设文件包含空白或异常字符")
            pub.screen_unreviewed(value, denied)
            files[name] = value
        return head, files


def local():
    root = c.APP/"private/persona"
    c.require(root.resolve()==root, "人设目录异常")
    out = {}
    for name in FILES:
        file = root/name
        c.require(file.is_file() and not file.is_symlink(), "线上人设文件异常")
        out[name] = file.read_text()
    return out


def verify(values):
    cfg = tomllib.loads((c.APP/"private/cirno.toml").read_text())
    env = json.loads(c.inspect("cirno","{{json .Config.Env}}"))
    c.require(not any(k.startswith(("CIRNO_SOUL_PATH=","CIRNO_SOUL_LIGHT_PATH=")) for k in env),
              "容器另有指定人设，未覆盖")
    for name in FILES:
        path = "/app/persona/"+name
        key = name.removesuffix(".md").lower()+"_path"
        c.require(cfg.get(key)==path and c.run("exec","cirno","cat",path)==values[name].strip(),
                  "容器未读取到预期人设")
    c.health()


def prepare(state, group):
    baseline = c.production()
    before = local()
    verify(before)
    try:
        head, files = source()
    except Exception as exc:
        raise c.Failure("未能读取或校验本仓库人设，请检查 GitHub 连接、文件和隐私规则") from exc
    changed = [name for name in FILES if before[name]!=files[name]]
    if not changed:
        state["status"] = "线上人设与 GitHub main 一致，无需部署。"
        c.save(c.STATE,state)
        return state["status"]
    # Show only public additions, never old private lines or adjacent private context.
    lines = []
    for name in changed:
        lines.append(name)
        old, new = before[name].splitlines(True), files[name].splitlines(True)
        for op,i,j,k,l in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
            if op != "equal":
                lines.append(f"原第 {i+1} 行起移除 {j-i} 行，新增 {l-k} 行")
                lines.extend("+ "+line.rstrip("\n") for line in new[k:l])
    diff = "\n".join(lines)
    c.require(len(diff)<=30000, "人设差异过长")
    state.update(status="人设核验通过，等待确认",pending=dict(kind="persona", id=secrets.token_hex(6),
        group_id=group, code=secrets.token_hex(5), expires=int(time.time())+1800, production=baseline,
        previous=c.digest(before), hash=c.digest(files), commit=head, changed=changed, diff=diff))
    c.save(c.STATE,state)
    return c.describe(state)


def install(values):
    current = local()
    for name in FILES:
        if current[name]!=values[name]:
            c.atomic(c.APP/"private/persona"/name,values[name])
    c.require(local()==values, "人设写入核验失败")
    verify(values)


def recover(journal):
    install(journal["old_persona"])
    c.save(c.STATE,dict(active=journal["active"],seen=journal["seen"],publication=journal.get("publication"),
                        status="人设部署失败，已恢复原人设并通过健康检查"))
    c.JOURNAL.unlink()


def deploy(state):
    pending = state["pending"]
    try:
        head, files = source()
    except Exception as exc:
        raise c.Failure("重新核对人设失败，请重新发起同步") from exc
    before = local()
    c.require(head==pending["commit"] and c.digest(files)==pending["hash"] and
              c.digest(before)==pending["previous"] and c.production()==pending["production"],
              "仓库、配置或线上人设已变化，请重新发起同步")
    verify(before)
    c.require(time.time() <= pending["expires"], "人设确认已过期")
    journal = dict(active=state["active"],seen=state["seen"],publication=state.get("publication"),
                   old_persona=before)
    c.save(c.JOURNAL,journal)
    try:
        install(files)
        c.save(c.STATE,dict(active=state["active"],seen=state["seen"],publication=state.get("publication"),
                            status="人设同步成功，容器挂载与健康检查通过。来源 main "+head[:12]))
        c.JOURNAL.unlink()
    except Exception:
        recover(journal)
