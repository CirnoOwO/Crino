"""Local checklists for approved work. Never read snippets from private files.

Only a published interface index is available in the optional workbench picker.
The automatic route consumes the very same filtered public rows as the editor.
"""
import contextvars
import re
import secrets
import time
from dataclasses import dataclass

import authoring
import controller as c
import privacy_fix as fix
import publisher as p

_LIVE = contextvars.ContextVar("review_window", default=None)
LIFETIME = 180
PAGE = 32
STALE = "方案、授权或源码已变化，请重新核对。未授权读取。"
DENIED = "没有可用的公开接口，仍可按普通方式开工。"
# Do not include operational code even if an old snapshot happens to carry it.
BUSINESS = re.compile(r"(?:src/(?:channel/qq/(?:mod|extensions|titles|forward|wording|plugin_[a-z][a-z0-9_]*)|core/(?:commands|group_join|reply)|runtime/common/media)\.rs|extensions/(?:plugins|skland|server|bridge|plugin_[a-z][a-z0-9_]*)\.py)")
EXCLUDE = re.compile(r"(?i)(?:^|[/_.-])(?:quota|endpoint|transcript|archive|memory|database|profile|diary|log|history|backup|state)s?(?:[/_.-]|$)")
LEXEME = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
DEFINITION = re.compile(r"^\s*(?:pub(?:\(\w+\))?\s+)?(?:async\s+)?"
                        r"(fn|def|class|struct|trait|enum|mod)\s+([A-Za-z_][A-Za-z0-9_]{0,63})\b")


def permitted(draft):
    return bool(draft and draft.get("ready") is True and not draft.get("kind") and "issue" not in draft
                and draft.get("expires",0)>time.time())


def business(name, denied):
    return bool(BUSINESS.fullmatch(name) and not EXCLUDE.search(name)
                and not authoring.CONTROL.search(name) and c.writer_path(name,denied))


def options(visible, denied):
    return sorted(k for k in visible if business(k,denied))


def preview(path, index, visible, denied):
    """The verified public index exposes names, never lines, literals or code bodies."""
    c.require(path in options(visible,denied) and type(index) is int and index>=0,STALE)
    rows=c.source_view(visible[path],denied=denied)[0].splitlines()
    names=[]
    for n,line in enumerate(rows,1):
        definition=DEFINITION.match(line)
        if not definition or line.startswith(c.HIDDEN) or p.denied_text(definition[2],denied):
            continue
        names.append(f"L{n}  {definition[1]}  {definition[2]}")
    start=index*PAGE
    c.require(start<len(names),DENIED)
    item="\n".join(names[start:start+PAGE])
    try:
        p.screen_unreviewed(item,denied)
    except p.Blocked:
        raise c.Failure(DENIED) from None
    return item,(len(names)+PAGE-1)//PAGE


def basis(state):
    # The cursor and anchor must agree on the published tree. Do not select
    # any source from a live overlay, the task, or a browser-supplied path.
    ticket=state.get("publication") or {}
    active=state.get("active")
    c.require(ticket.get("done") is True and ticket.get("version")==active and
              re.fullmatch("[a-f0-9]{12}",str(active)),STALE)
    index=p.ROOT/"cursor.json"
    marker=p.ROOT/"protected.json"
    c.require(index.is_file() and index.resolve()==index and marker.is_file() and marker.resolve()==marker,DENIED)
    cursor=c.read(index)
    pair=c.read(marker)
    c.require(c.digest(pair)==cursor.get("protected") and set(pair)=={"live","public"},STALE)
    current=active,ticket["hash"]
    public=cursor["version"],cursor["hash"]
    if current!=public:
        c.require(current==(pair["live"]["version"],pair["live"]["hash"])
                  and public==(pair["public"]["version"],pair["public"]["hash"]),STALE)
    return p.release(*public),fix.policy()


@dataclass(frozen=True)
class Grant:
    plan: str
    revision: str
    path: str
    index: int
    seal: str
    deadline: float
    debug: bool = False


def stamp(state):
    draft=state.get("draft")
    c.require(permitted(draft) and not any(state.get(k) for k in ("pending","paused","job")),STALE)
    return c.digest([state["active"],draft,state.get("publication")])


def seal(path,index,body,visible,denied):
    return c.digest([path,index,body,guidance(body),c.digest(visible),sorted(denied)])


class Review:
    """Owner-only unguessable handles. No plaintext, model credentials or excerpts retained."""
    def __init__(self,state,revision,principal,*,debug=False):
        self.debug=debug
        c.require(bool(principal),STALE)
        self.principal=principal
        self.plan=stamp(state)
        self.revision=revision
        self.token=secrets.token_urlsafe(24)
        self.expires=time.monotonic()+LIFETIME
        self.approval=self.grant=None

    def check(self,state,revision,packet):
        c.require(time.monotonic()<self.expires and self.plan==stamp(state) and self.revision==revision
                  and self.token==packet.get("ticket") and self.principal==packet.get("principal"),STALE)

    def list(self,state):
        if self.debug:
            from reproduction import counters
            paths=counters.options()
        else:
            paths=options(*basis(state))
        c.require(paths,DENIED)
        left=int(self.expires-time.monotonic())
        c.require(left>0,STALE)
        return dict(paths=paths,ticket=self.token,seconds=left)

    def view(self,state,packet):
        self.grant=self.approval=None
        path=packet.get("module","")
        page=packet.get("page","")
        c.require(isinstance(path,str) and isinstance(page,str) and re.fullmatch("[1-9][0-9]{0,5}",page),STALE)
        if self.debug:
            from reproduction import counters
            c.require(page=="1",STALE)
            note=counters.preview(path)
            self.check(state,self.revision,packet)
            self.grant=Grant(self.plan,self.revision,path,0,debug_seal(note),self.expires,True)
            self.approval=secrets.token_urlsafe(24)
            return dict(preview=note,page=1,pages=1,module=path,permit=self.approval)
        i=int(page)-1
        views=basis(state)
        body,count=preview(path,i,*views)
        self.check(state,self.revision,packet)
        self.grant=Grant(self.plan,self.revision,path,i,seal(path,i,body,*views),self.expires)
        self.approval=secrets.token_urlsafe(24)
        return dict(preview=body,advice=guidance(body),page=i+1,pages=count,module=path,permit=self.approval)

    def take(self,packet):
        grant=self.grant
        self.grant=None
        c.require(grant and self.approval==packet.get("permit") and time.monotonic()<grant.deadline,STALE)
        return grant


def debug_seal(note):
    return c.digest(["debug",note,sorted(fix.policy())])


def verify_debug(grant):
    from reproduction import counters,specified
    # The owner-only preview is never a model input, not even after approval.
    c.require(grant.debug and grant.index==0
              and grant.seal==debug_seal(counters.preview(grant.path)),STALE)
    check=specified(grant.path)
    try:
        p.screen_unreviewed(check,fix.policy())
    except p.Blocked:
        raise c.Failure(STALE) from None
    return check


def launch(grant, execute, event, send, decide):
    if grant is None:
        return execute(event,send,decide)
    try:
        state=c.read(c.STATE)
        c.require(event.get("web") is True and event["text"]=="同意" and grant.plan==stamp(state)
                  and grant.deadline>time.monotonic() and event.get("group_id")==state["draft"].get("group"),STALE)
        # Revalidate before consuming the proposal. A changed file, policy,
        # projection or receipt must leave the original proposal intact.
        if grant.debug:
            verify_debug(grant)
        else:
            ticket=state["publication"]
            c.require(c.digest(c.snapshot(c.RELEASES/state["active"]))==ticket["hash"],STALE)
            views=basis(state)
            c.require(grant.seal==seal(grant.path,grant.index,preview(grant.path,grant.index,*views)[0],*views),STALE)
        c.require(time.monotonic()<grant.deadline and stamp(c.read(c.STATE))==grant.plan,STALE)
    except (p.Blocked,c.Failure,OSError,KeyError,ValueError,TypeError):
        send(STALE)
        return
    # Never forward a capability as part of an event or a serialized QQ message.
    draft=state["draft"]
    task=draft["task"]+"\n方案："+draft["plan"]
    ctx=_LIVE.set((grant,task,draft.get("group"),state["active"],draft["plan"]))
    try:
        return execute(event,send,decide)
    finally:
        _LIVE.reset(ctx)


# These are checks for public contracts. No option describes a private implementation.
# Only the static sentences may cross the model boundary. Never interpolate a
# path, source token, count, location, control-flow string or free-form summary.
CHECKS=(
    ("校验已有分支的执行顺序", "保持现有调用顺序"),
    ("核对成员与会话隔离", "核对调用者范围", "核对会话范围", "保持原有作用域"),
    ("避免重复通知", "避免重复写入", "保留原有副作用边界"),
    ("核对重试和退出条件", "保留原有失败分支", "核对不可用时的行为"),
)


def guidance(body):
    # Public words and syntax select fixed checks. Unknowns use generic advice.
    words={w.lower() for w in LEXEME.findall(body) if not w.startswith("local_")}
    parts={p for w in words for p in w.split("_")}
    actor=bool(parts & {"actor","sender","member","friend","user"})
    room=bool(parts & {"room","channel","group","session"})
    selections=(
        0 if words & {"if","match","try","while","for"} else 1,
        0 if actor and room else 1 if actor else 2 if room else 3,
        0 if parts & {"send","notify","reply","dispatch","report"} else
        1 if parts & {"write","store","save","insert","update"} else 2,
        0 if parts & {"retry","backoff"} else
        1 if words & {"err","return","except","break","continue"} else 2,
    )
    return "仅作本次只读参考，不授权新操作。"+"，".join(
        options[i] for options,i in zip(CHECKS,selections,strict=True))+"。"


def active():
    return _LIVE.get() is not None


def automatic(state, task, work):
    """Called strictly after an authorized start, never by planning or chat."""
    if work.additions or c.JOURNAL.exists() or any(state.get(k) for k in ("draft","pending","paused")):
        return
    denied=fix.policy()
    if fix.sensitive(task,denied) or c.source_view(task,denied=denied)[1]:
        return
    visible=work.editor
    if visible is None:
        return
    try:
        p.screen_unreviewed(task,denied)
    except p.Blocked:
        return
    from reproduction import counters
    work.reference_policy=c.digest(sorted(denied))
    work.regressions=counters.candidates()


def supplement(work, denied, sources):
    """Use fixed reminders at the existing read-only edges of the public editor."""
    if not work.reference_policy or work.additions:
        return ""
    c.require(work.reference_policy==c.digest(sorted(denied)),STALE)
    from reproduction import relevant
    for path,first,last in work.last_read:
        for sentence in relevant(work.regressions,path):
            try:
                p.screen_unreviewed(sentence,denied)
            except p.Blocked:
                continue
            work.reminders.add(sentence)
        if (path not in sources or path not in work.bounds or not business(path,denied)
                or any(a<=first+1 and last<=b for a,b in work.bounds[path])):
            continue
        # Read only the already authorized, displayed public range.
        public="".join(x for x in sources[path][first:last] if not x.startswith(c.HIDDEN))
        if public.strip():
            work.reminders.add(guidance(public))
    return "\n".join(sorted(work.reminders))


def check_copy(work, parts):
    # Prevent an exact echo of guidance in summaries, tests and deployment diffs.
    fixed=work.reminders|{work.guidance}
    if any(phrase in item for note in fixed for phrase in note.split("。")
           if len(phrase)>=8 for item in parts):
        raise c.ProtectedEdit("只读参考不能出现在交付内容中")


def consume(state, task, work, resume):
    item=_LIVE.get()
    if item is None:
        if not resume:
            automatic(state,task,work)
        return ""
    _LIVE.set(None)
    grant,expected,group,active,plan=item
    c.require(not resume and group==work.group and task==expected and active==state["active"]
              and time.monotonic()<grant.deadline,STALE)
    denied=fix.policy()
    c.require(not fix.sensitive(task,denied) and not c.source_view(task,denied=denied)[1],STALE)
    try:
        p.screen_unreviewed(plan,denied)
    except p.Blocked:
        raise c.Failure(STALE) from None
    if grant.debug:
        check=verify_debug(grant)
        work.check("核对本次调试授权")
        if work.additions:
            return ""
        work.debug=True
        return check
    views=(work.editor,denied)
    body,_=preview(grant.path,grant.index,*views)
    c.require(grant.seal==seal(grant.path,grant.index,body,*views) and time.monotonic()<grant.deadline,STALE)
    work.check("核对本次只读参考")
    c.require(time.monotonic()<grant.deadline and fix.policy()==denied,STALE)
    # Recompute from the pinned snapshot. Never trust text supplied by a client.
    return "" if work.additions else guidance(body)
