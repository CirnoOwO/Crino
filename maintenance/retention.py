"""Idle-only Cirno maintenance housekeeping. No compiler quota or global prune."""
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

import controller as c

DAY = 86400
CACHE = 1 << 30
KEEP = 10
VERSION = re.compile(r"[a-f0-9]{12}")
TEMP = re.compile(r"tmp[a-z0-9_]{8}")
SOURCE = {"src", "extensions", "plugins", "Cargo.lock", "Cargo.toml"}
_last = None
_retry = 0


def ledger():
    path = c.STATE.with_name("retention-candidates.json")
    if path.is_symlink():
        raise ValueError("invalid ledger")
    data = c.read(path) if path.exists() else {}
    for key, entry in data.items():
        if not VERSION.fullmatch(key) or not isinstance(entry["after"], int):
            raise ValueError("invalid candidate")
        if "image" in entry and not c.managed_image(["local/cirno:maint-"+key,entry["image"]]):
            raise ValueError("invalid image")
    return path, data


def record(version, image=None, expires=None, committed=False):
    if not VERSION.fullmatch(version):
        raise ValueError("invalid version")
    path, data = ledger()
    if committed:
        if data.pop(version, None) is None:
            return
    else:
        entry = data.setdefault(version, {})
        entry["after"] = max(entry.get("after",0), (expires or int(time.time())) + DAY)
        if image is not None:
            if image != "local/cirno:maint-"+version:
                raise ValueError("wrong image")
            ident = c.run("image","inspect","-f","{{.Id}}",image,timeout=5)
            if not c.managed_image([image,ident]):
                raise ValueError("invalid identity")
            entry["image"] = ident
    c.save(path, data)


def busy(state, now):
    return (c.ACTIVE_JOB is not None or c.JOURNAL.exists() or c.JOURNAL.is_symlink()
            or any(state.get(k) for k in ("paused","job"))
            or (state.get("pending") and now <= state["pending"]["expires"] + DAY)
            or (state.get("publication") and not state["publication"].get("done")))


def mounts():
    ids = c.run("ps","-aq","--no-trunc",timeout=6).split()
    if not ids:
        raise ValueError("empty inventory")
    rows = c.run("inspect","--type","container","-f","{{json .Mounts}}",*ids,timeout=10).splitlines()
    if len(rows)!=len(ids):
        raise ValueError("incomplete inventory")
    paths = {Path(m["Source"]).resolve() for row in rows for m in json.loads(row) if m.get("Source")}
    services = json.loads(c.run("compose","config","--format","json",timeout=10))["services"]
    for service in services.values():
        for m in service.get("volumes",[]):
            if m["type"]=="bind":
                paths.add(Path(m["source"]).resolve())
    # A bind mount can be on the same device. st_dev alone cannot detect it.
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        target = Path(re.sub(r"\\([0-7]{3})",lambda m:chr(int(m[1],8)),line.split()[4]))
        if target.is_relative_to(c.ROOT):
            paths.add(target)
    return paths


def pinned(state, history):
    pub = c.ROOT / "publish"
    cursor = c.read(pub/"cursor.json")
    if cursor.get("protected") and c.digest(c.read(pub/"protected.json")) != cursor["protected"]:
        raise ValueError("unverified baseline")
    keep = {state["active"]}
    for obj in (state, cursor, *(c.read(pub/f) for f in (
            "protected.json","direct-base.json","direct-push.json","note-receipt.json")
            if (pub/f).exists())):
        keep.update(re.findall(r'"([a-f0-9]{12})"',json.dumps(obj)))
    for tag, _ in history["stable"]:
        keep.add(tag[-12:])
    # Retain versions needed by manual recovery packages. Do not walk their data.
    backups = c.ROOT/"operator-backups"
    folders = [p for p in c.ROOT.iterdir() if p.name.startswith(("before-","backup-"))]
    if backups.is_dir() and not backups.is_symlink():
        folders.extend(backups.iterdir())
    for folder in folders:
        if folder.is_symlink() or not folder.is_dir():
            continue
        for path in [folder/"state.json", *folder.glob("compose*.yaml")]:
            if not path.is_symlink() and path.is_file():
                keep.update(x.decode() for x in re.findall(
                    rb'(?:releases/|maint-|"(?:active|version|base)"\s*:\s*")([a-f0-9]{12})\b',
                    path.read_bytes()))
    return keep


def usage(path, bound):
    if path.resolve()!=path or any(path.is_relative_to(p) or p.is_relative_to(path) for p in bound):
        return None
    size = latest = 0
    todo = [path]
    links = {}
    while todo:
        node = todo.pop()
        st = node.lstat()
        if st.st_uid!=os.getuid() or not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            return None
        if stat.S_ISDIR(st.st_mode):
            todo.extend(node.iterdir())
        elif st.st_nlink!=1:
            # Cargo may hard-link the binary in deps/ to its final name.
            key = (st.st_dev, st.st_ino, st.st_nlink)
            links[key] = links.get(key,0)+1
            if links[key]>1:
                continue
        size += st.st_blocks*512
        latest = max(latest, st.st_mtime)
    if any(count!=key[2] for key,count in links.items()):
        return None
    return size, latest


def plan(keep, candidates, bound, now, report):
    roots = [p for p in c.RELEASES.iterdir() if VERSION.fullmatch(p.name)
             and not p.is_symlink() and p.is_dir()]
    roots.sort(key=lambda p:(p.stat().st_mtime_ns,p.name), reverse=True)
    newest = [p.name for p in roots if p.name not in candidates
              and not any(child.is_symlink() for child in p.iterdir())][:KEEP]
    for path in roots:
        if path.name in keep or path.name in newest:
            continue
        if now < candidates.get(path.name,{}).get("after",0):
            continue
        if {p.name for p in path.iterdir()} == SOURCE:
            yield "snapshots", path, DAY
    for parent in (c.ROOT,c.RELEASES):
        for path in parent.iterdir():
            if TEMP.fullmatch(path.name) and not path.is_symlink() and path.is_dir():
                names = {p.name for p in path.iterdir()}
                if not names or (parent==c.ROOT and names=={"cirno"}) or (
                        parent==c.RELEASES and all(VERSION.fullmatch(x) for x in names)):
                    yield "temporary", path, 3*DAY
    # Disposable cargo products from isolated validation workspaces only.
    for path in c.ROOT.iterdir():
        if re.fullmatch(r"(?:public-reader|dialogue)-[0-9a-f]{4}",path.name) and not path.is_symlink():
            if (path/"target/debug").is_dir():
                yield "temporary", path/"target/debug", 3*DAY
    cache = c.ROOT/"target/debug"
    if cache.is_dir():
        info = usage(cache,bound)
        if info is not None:
            report["cache_bytes"] = info[0]
            if info[0] > CACHE:
                yield "cache", cache, 0


def sweep(*, dry_run=True):
    now = time.time()
    state = c.read(c.STATE)
    if busy(state,now):
        return {"skipped":"busy"}
    if state.get("pending"):
        if dry_run:
            return {"skipped":"expired pending"}
        c.expire_pending(state)
    # Do not compete with a direct operator deployment.
    with (c.ROOT/"publish/lock").open("r") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        return collect(state, now, dry_run)


def collect(state, now, dry_run):
    path, data = ledger()
    original = dict(data)
    version = state["active"]
    hpath = c.ROOT/"image-history.json"
    history = c.read(hpath)
    stable = history["stable"]
    if (not stable or not all(c.managed_image(x) for x in stable+history["retired"])
            or c.live_image()!=stable[0] or not (c.RELEASES/version).is_dir()):
        return {"skipped":"unverified"}
    manifest = c.COMPOSE.read_bytes()
    bound = mounts()
    keep = pinned(state,history)
    for mount in bound:
        if mount.is_relative_to(c.RELEASES) and mount!=c.RELEASES:
            keep.add(mount.relative_to(c.RELEASES).parts[0])
    for key in [version,*(pair[0][-12:] for pair in stable)]:
        data.pop(key,None)
    report = dict(snapshots=0,temporary=0,cache=0,images=0,bytes=0)
    work = list(plan(keep,data,bound,now,report))
    if work and not dry_run:
        bound |= mounts()
    for kind, folder, age in work:
        info = usage(folder,bound)
        if info is None or now-info[1] < age:
            continue
        if not dry_run:
            if c.JOURNAL.exists() or c.read(c.STATE)!=state or c.COMPOSE.read_bytes()!=manifest:
                raise RuntimeError("changed deployment")
            if not shutil.rmtree.avoids_symlink_attacks or folder.resolve()!=folder:
                raise RuntimeError("unsafe removal")
            shutil.rmtree(folder)
        report[kind] += 1
        report["bytes"] += info[0]
    # Use the controller's immutable-ID, alias, Compose and container checks.
    # Only images explicitly recorded at build time can enter the candidate queue.
    due = {k:v for k,v in data.items() if k not in keep and v["after"]<=now}
    pairs = [["local/cirno:maint-"+k,v["image"]] for k,v in due.items() if "image" in v]
    retired = [x for x in history["retired"] if x[0][-12:] not in keep]
    queue = dict(stable=stable, retired=retired+pairs)
    if queue["retired"]:
        report["images"] = len(c.cleanup_images(queue,version,dry_run=dry_run))
    if not dry_run:
        history["retired"] = [x for x in history["retired"] if x not in retired or x in queue["retired"]]
        if c.read(hpath)!=history:
            c.save(hpath,history)
        deferred = {x[0][-12:] for x in queue["retired"]}
        for key in due:
            if key not in deferred and not (c.RELEASES/key).exists():
                data.pop(key)
        if data!=original:
            c.save(path,data)
    return report


def scheduled(key):
    global _last, _retry
    try:
        report = sweep(dry_run=False)
        if "skipped" not in report:
            _last = key
        print("Cirno retention", json.dumps(report), flush=True)
    except Exception as exc:
        print("Cirno retention deferred",type(exc).__name__,flush=True)
    finally:
        _retry = time.monotonic()+300 if _last!=key else 0


def poll(pool,running):
    if time.monotonic()<_retry:
        return
    with c.JOB_LOCK:
        if not running[0].done():
            return
        state = c.read(c.STATE)
        now = time.time()
        if busy(state,now):
            return
        # 04:00 China Standard Time, including missed runs after a restart.
        key = (int((now+4*3600)//DAY),state["active"],state.get("publication",{}).get("note",{}).get("key"))
        if key!=_last:
            running[0] = pool.submit(scheduled,key)
