"""Reapply only subsequent, disjoint edits onto a verified public source."""
from collections import Counter
import difflib
import controller as c
import publisher as p

CONFLICT = "公开版本与保留源码的变更重叠，未推送"


def edits(a, b):
    return difflib.SequenceMatcher(None,a,b,autojunk=False).get_opcodes()


class Conflict(p.Blocked):
    """Location is in align's input, never necessarily in the editor's view."""
    def __init__(self, position, reason):
        super().__init__(CONFLICT)
        self.position, self.reason = position, reason
        self.file = None


def editable(view, deployed, rows):
    """Only editor coordinates. Context uniqueness still needs the actual diff."""
    if view==deployed:
        allowed = range(len(rows))
    else:
        old, other = view.splitlines(True), deployed.splitlines(True)

        def interior(a, b):
            for op,i,j,k,l in edits(a,b):
                if op=="equal":
                    # Leave an unchanged anchor on either side, except at a shared edge.
                    for n in range(i+int(i>0 or k>0),j-int(j<len(a) or l<len(b))):
                        yield n,n+k-i

        # Repeated lines may map to different occurrences in the two directions.
        reverse = dict(interior(other,old))
        allowed = (n for n,m in interior(old,other) if reverse.get(m)==n)
    result = []
    for n in allowed:
        if rows[n].startswith(c.HIDDEN):
            continue
        if result and result[-1][1]==n:
            result[-1][1] = n+1
        else:
            result.append([n+1,n+1])
    return result


def changed(before,after):
    return Counter((sign,line) for op,i,j,k,l in edits(before,after) if op!="equal"
                   for sign,lines in (("-",before[i:j]),("+",after[k:l])) for line in lines)


def align(visible, deployed, incoming):
    """Never give Git any original private context. Refuse ambiguous or edited boundaries."""
    if incoming == deployed:
        return visible
    if visible == deployed:
        return incoming
    pub,old,new=(s.splitlines(keepends=True) for s in (visible,deployed,incoming))
    ranges = edits(old,pub)
    keep = [(i,j,k,l) for op,i,j,k,l in ranges if op=="equal"]
    private = {line.strip() for op,i,j,_,_ in ranges if op!="equal"
               for line in old[i:j] if len(line.strip())>=6 and line.strip() not in ("return;","return None")}
    patches = []
    for op,a,b,x,y in edits(old,new):
        if op=="equal":
            continue
        # At least one unchanged anchor on either side of an edit (or a real file edge).
        offsets = [(i,j,k-i) for i,j,k,l in keep
                   if (i<a or i==a==k==0) and (b<j or b==j==len(old) and l==len(pub))]
        if len(offsets)!=1:
            raise Conflict(a, "boundary")
        start,end,offset = offsets[0]
        left,right = max(start,a-6),min(end,b+6)
        anchor = "".join(old[left:right])
        if not (anchor and visible.count(anchor)==deployed.count(anchor)==1
                and "".join(pub[left+offset:right+offset])==anchor):
            raise Conflict(a, "anchor")
        overlap = {s.strip() for s in new[x:y] if s.strip() in private}
        if overlap:
            # A common syntax line may also occur in a differing block. Still
            # reject it, but distinguish it only if all hits already occur in
            # unchanged source on both sides. Never identify private-only lines.
            shared = {s.strip() for i,j,_,_ in keep for s in old[i:j]}
            p.require(overlap <= shared,CONFLICT)
            raise Conflict(a,"shared")
        patches.append((a+offset,b+offset,new[x:y]))
    result = list(pub)
    for i,j,replacement in reversed(patches):
        result[i:j]=replacement
    p.require(changed(pub,result)==changed(old,new),CONFLICT)
    return "".join(result)


def project(public, live, incoming):
    p.require(public.keys()==live.keys(),CONFLICT)
    c.authoring.check_tree(live,incoming)
    files=dict(incoming)
    hidden=set()
    for name in sorted(live):
        if public[name]==live[name]:
            continue
        p.require(p.CODE.fullmatch(name) and not name.startswith("plugins/"),CONFLICT)
        try:
            files[name]=align(public[name],live[name],incoming[name])
        except Conflict as exc:
            exc.file = name
            raise
        hidden.update(s.strip() for s in set(live[name].splitlines())-set(public[name].splitlines())
                      if len(s.strip())>=12)
    # A moved or copied private line must not become a new public line in another file.
    for source in public.values():
        hidden.difference_update(s.strip() for s in source.splitlines())
    for name in incoming:
        if incoming[name]!=live.get(name):
            before=Counter(s.strip() for s in live.get(name,"").splitlines())
            after=Counter(s.strip() for s in incoming[name].splitlines())
            p.require(hidden.isdisjoint(after-before),CONFLICT)
    return files


def views(cursor, ticket, previous, current):
    """Pin both reviewed snapshots; an unrelated active release can never replace this pair."""
    marker = p.ROOT/"protected.json"
    pin = cursor.get("protected")
    if not pin:
        p.require(not marker.exists() and not marker.is_symlink(), CONFLICT)
        p.require(not ticket.get("base") or ticket["base"]==cursor["version"]
                  or ticket["version"]==cursor["version"],
                  "部署起点与公开基准不同，需先核实未公开改动")
        return previous,current
    p.require(marker.is_file() and not marker.is_symlink(),CONFLICT)
    pair=c.read(marker)
    p.require(c.digest(pair)==pin and set(pair)=={"public","live"},CONFLICT)
    public,live = (p.release(pair[k]["version"],pair[k]["hash"]) for k in ("public","live"))
    p.require(any(live.get(k)!=v for k,v in public.items()),CONFLICT)
    first=cursor["version"]==pair["public"]["version"]
    source=pair["live"]["version"] if first else cursor["version"]
    p.require(ticket.get("base")==source or ticket["version"]==cursor["version"],CONFLICT)
    before=public if first else project(public,live,previous)
    after=project(public,live,current)
    for name in public:
        if live[name]!=public[name] and before[name]!=after[name]:
            # Re-check the projected patch for this particular deployment, not just since setup.
            p.require(align(before[name], live[name] if first else previous[name], current[name])
                      ==after[name],CONFLICT)
    return before,after
