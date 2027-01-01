"""Bind an operator push to the next verified deployment. Never grants Git access.

The operator uses the host Repository for a reviewed commit, then installs the
normal publication cursor and restarts maintenance. A restart, a new cursor or
a public commit by itself cannot issue a note. No user input selects files.
"""
import hashlib
import secrets
import stat
from datetime import datetime

import controller as c
import publisher as p
import workshop as w


# Runtime files outside the bot snapshot. Never extend EDITABLE or CODE.
WEB = frozenset("app.js controls.css controls.js controls.py directory.py index.html "
                "theme.css theme.js ui.css web.py portal.py".split())
HOST = frozenset(x+".py" for x in (
    "classroom self_review suggestions controller daemon dialogue direct_release feed github_account github_actions listener overlay panel persona "
    "privacy_fix privacy_review publisher workbench workshop workshop_audit authoring source_grant reproduction").split())
GATEWAY = "maintenance/emoji_gateway.py"


def paths():
    return {**{"access/"+x:c.APP/"access"/"code"/x for x in WEB},
            **{"maintenance/"+x:c.HERE/x for x in HOST},
            GATEWAY: c.APP/"private"/"emoji"/"gateway.py"}


def fingerprint(path):
    if path.is_symlink() or path.resolve() != path:
        return "invalid"
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > 2*1024*1024:
        return "invalid"
    return hashlib.sha256(path.read_bytes()).hexdigest()


def installed():
    return {name:fingerprint(path) for name,path in paths().items()}


def matches(ticket, cursor):
    """A direct install may pin distinct live and public source trees."""
    marker = p.ROOT/"protected.json"
    if marker.is_symlink():
        return False
    same = (cursor["version"],cursor["hash"]) == (ticket["version"],ticket["hash"])
    if not cursor.get("protected"):
        return same and not marker.exists()
    pair = c.read(marker)
    if c.digest(pair) != cursor["protected"] or set(pair) != {"live","public"}:
        return False
    if same:
        return True
    return (pair["live"] == dict(version=ticket["version"],hash=ticket["hash"])
            and pair["public"] == dict(version=cursor["version"],hash=cursor["hash"]))


def checkpoint(confirmed=None, *, register_gateway=None, register_console=None):
    """Snapshot digests only. Never read chat data or retain source in receipts."""
    if not (p.ROOT/"workshop.dir").is_file():
        return
    state = c.read(c.STATE)
    ticket = state.get("publication",{})
    if ((ticket.get("done") is not True and not confirmed) or state["active"] != ticket.get("version")
            or c.JOURNAL.exists() or any(state.get(x) for x in ("pending","paused","job"))):
        return
    cursor = c.read(p.ROOT/"cursor.json")
    if (not w.OID.fullmatch(cursor.get("commit","")) or not matches(ticket,cursor)
            or (confirmed and cursor["commit"]!=confirmed)):
        return
    anchor = p.ROOT/"direct-base.json"
    if anchor.is_symlink():
        raise ValueError("invalid baseline path")
    previous = c.read(anchor) if anchor.is_file() else {}
    if (register_gateway is not None or register_console is not None) and previous.get("parent") != cursor["commit"]:
        return
    if previous.get("parent")==cursor["commit"]:
        # The service may already be running the new code before Git acknowledges
        # the change. Keep the previous deployment until the head really advances.
        portal = "access/portal.py"
        if register_console is not None and portal not in previous["installed"]:
            # First install only, under the release locks. Prove absence on both sides
            # while the complete original installation is still in place.
            if (not ticket.get("done") or ticket.get("note",{}).get("status") in ("waiting","retry")
                    or previous.get("base") != ticket["version"] or previous.get("base_hash") != ticket["hash"]):
                return
            baseline = {**previous["installed"],portal:None}
            if (installed()==baseline and not register_console.git("ls-tree",cursor["commit"],"--",portal)
                    and c.read(anchor)==previous and c.read(c.STATE)==state and not c.JOURNAL.exists()
                    and c.read(p.ROOT/"cursor.json")==cursor and installed()==baseline):
                c.save(anchor,dict(previous,installed=baseline))
            return
        if register_gateway is not None and GATEWAY not in previous["installed"]:
            # One-time upgrade under both operator locks, BEFORE replacing any
            # file. Never infer an old digest from a newly installed gateway.
            if (not ticket.get("done") or ticket.get("note",{}).get("status") in ("waiting","retry")
                    or previous.get("base") != ticket["version"] or previous.get("base_hash") != ticket["hash"]):
                return
            observed = installed()
            digest = observed.pop(GATEWAY)
            if not digest or digest == "invalid" or observed != previous["installed"]:
                return
            revision = cursor["commit"]
            entry = register_gateway.git("ls-tree",revision,"--",GATEWAY).split()
            if len(entry)!=4 or not stat.S_ISREG(int(entry[0],8)) or entry[1]!="blob" or entry[3]!=GATEWAY:
                return
            blob = register_gateway.git("cat-file","blob",revision+":"+GATEWAY)
            if (hashlib.sha256(blob.encode()).hexdigest()==digest and c.read(anchor)==previous
                    and c.read(c.STATE)==state and c.read(p.ROOT/"cursor.json")==cursor
                    and not c.JOURNAL.exists() and fingerprint(paths()[GATEWAY])==digest):
                c.save(anchor,dict(previous,installed={**observed,GATEWAY:digest}))
        return
    p.release(ticket["version"],ticket["hash"])
    c.save(anchor,dict(parent=cursor["commit"], base=ticket["version"],
           base_hash=ticket["hash"], installed=installed()))


def before_push(repo, commit):
    """Only the trusted local Git transport calls this before sending a new head."""
    anchor = p.ROOT/"direct-base.json"
    if not w.enabled() or not anchor.is_file() or anchor.is_symlink():
        return
    before = c.read(anchor)
    if (not w.OID.fullmatch(commit) or not w.OID.fullmatch(before["parent"])
            or repo.git("rev-list","--parents","-n","1",commit).split()!=[commit,before["parent"]]):
        return
    if c.read(p.ROOT/"cursor.json").get("commit") not in (before["parent"],commit):
        return
    p.release(before["base"],before["base_hash"])
    marker = p.ROOT/"direct-push.json"
    if marker.is_symlink():
        raise ValueError("invalid receipt path")
    if marker.is_file() and c.read(marker).get("commit")==commit:
        return  # A transport retry must not mint another rewrite allowance.
    c.save(marker,dict(before,commit=commit,key=secrets.token_hex(16),
                       date=datetime.now(w.LOCAL).date().isoformat()))


def adopt():
    """Consume only a matching acknowledged push, under the daemon's single-writer lock."""
    marker = p.ROOT/"direct-push.json"
    if not marker.is_file() or marker.is_symlink() or c.JOURNAL.exists():
        return
    proof = c.read(marker)
    cursor = c.read(p.ROOT/"cursor.json")
    state = c.read(c.STATE)
    ticket = state.get("publication",{})
    sha = proof["commit"]
    if (not w.OID.fullmatch(sha) or cursor.get("commit")!=sha
            or ticket.get("done") is not True or ticket.get("version")!=state["active"]
            or state.get("pending") or state.get("paused") or state.get("job")
            or not matches(ticket,cursor)):
        return
    old_note = ticket.get("note",{})
    if old_note.get("key")==proof["key"]:
        return
    before = c.read(p.ROOT/"direct-base.json")
    if (any(proof.get(k)!=before.get(k) for k in ("parent","base","base_hash","installed"))
            or sha==before["parent"]):
        return
    p.release(ticket["version"],ticket["hash"])
    p.release(cursor["version"],cursor["hash"])
    p.release(proof["base"],proof["base_hash"])
    targets = installed()
    binding = dict(cursor=c.digest(cursor),before=proof["installed"],after=targets)
    note = dict(key=proof["key"],base=proof["base"],base_hash=proof["base_hash"],
                date=proof["date"],status="waiting" if w.enabled() else "disabled",
                direct=c.digest(binding))
    receipt = dict(version=state["active"],key=note["key"],parent=proof["parent"],
                   commit=sha,direct=binding)
    if c.read(c.STATE)!=state or c.read(p.ROOT/"cursor.json")!=cursor or c.JOURNAL.exists():
        return
    # Write receipt first. A crash before state persistence can only repeat adoption.
    c.save(p.ROOT/"note-receipt.json",receipt)
    state["publication"] = dict(ticket,base=note["base"],note=note,
                                message="GitHub main 已同步 "+sha[:12])
    c.save(c.STATE,state)
    return True


def startup():
    """A broken optional receipt must not block the listener or a healthy deployment."""
    changed = False
    try:
        changed = adopt()
        checkpoint()
    except Exception as exc:
        print("Direct workshop checkpoint unavailable",type(exc).__name__,flush=True)
    return changed


def resume():
    """Only run on the existing serialized worker, after both records have landed."""
    if startup():
        # Never allow a delayed receipt to initiate an unconfirmed push.
        state = c.read(c.STATE)
        ticket = state.get("publication",{})
        if ticket.get("done") is True and ticket.get("note",{}).get("direct"):
            c.complete_publication(state)


def poll(pool, running):
    """Check late operator receipts without starting a second maintenance task."""
    marker = p.ROOT/"direct-push.json"
    if not marker.is_file() or marker.is_symlink():
        return
    with c.JOB_LOCK:
        if not running[0].done() or c.JOURNAL.exists():
            return
        state = c.read(c.STATE)
        ticket = state.get("publication",{})
        if (not ticket.get("done") or any(state.get(x) for x in ("pending","paused","job"))):
            return
        proof = c.read(marker)
        if (ticket.get("note",{}).get("key")!=proof["key"]
                and c.read(p.ROOT/"cursor.json").get("commit")==proof["commit"]
                and c.read(p.ROOT/"direct-base.json").get("parent")==proof["parent"]):
            running[0] = pool.submit(resume)


def current(ticket, cursor, receipt):
    if not receipt.get("direct") or not ticket["note"].get("direct"):
        return False
    proof = receipt["direct"]
    if (c.digest(proof)!=ticket["note"]["direct"] or not matches(ticket,cursor)
            or proof["cursor"]!=c.digest(cursor) or proof["after"]!=installed()):
        return False
    p.release(cursor["version"],cursor["hash"])
    p.release(ticket["version"],ticket["hash"])
    return True


def extra(repo, receipt, name):
    """Only use public blobs matching the installed files on both sides.

    A private or missing runtime file is not evidence. Documentation and tests
    can accompany a release, but can never supply the text of a note.
    """
    if name not in paths():
        return None
    pair = []
    for revision,side in (("parent","before"),("commit","after")):
        rev = receipt[revision]
        if name not in receipt["direct"][side]:
            return None
        expected = receipt["direct"][side][name]
        entry = repo.git("ls-tree",rev,"--",name).strip()
        if not entry and expected is None:
            pair.append("")
            continue
        if (not entry or entry.split()[1]!="blob" or not stat.S_ISREG(int(entry.split()[0],8))
                or not expected or expected=="invalid"):
            return None
        source = repo.git("cat-file","blob",rev+":"+name)
        if hashlib.sha256(source.encode()).hexdigest()!=expected:
            return None
        pair.append(source)
    return pair
