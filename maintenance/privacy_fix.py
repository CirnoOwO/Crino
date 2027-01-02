"""Candidate-only repairs. Never modify the active release or a committed snapshot."""
import ast
import bisect
import io
import re
import tokenize

import controller as c
import privacy_review as review
import publisher as p


def policy():
    return p.private_literals() if (c.APP/"private/kovi.conf.toml").is_file() else ()


def editor_view(active, files):
    """Never disclose a server-only overlay, even in indexes or test feedback."""
    import overlay
    marker, index = p.ROOT/"protected.json", p.ROOT/"cursor.json"
    try:
        p.require(not index.is_symlink() and not marker.is_symlink())
        cursor = c.read(index) if index.is_file() else {}
        if not cursor.get("protected"):
            p.require(not marker.exists())
            return files
        previous = p.release(cursor["version"],cursor["hash"])
        before, visible = overlay.views(cursor,dict(base=active,version="untested"),previous,files)
        p.require(before==visible and files.keys()==visible.keys())
        return visible
    except (p.Blocked,OSError,KeyError,TypeError,ValueError) as exc:
        raise c.Failure("无法核实维护源码与公开基准，未提交给写码模型") from exc


class MergeConflict(p.Blocked):
    """Only public positions and a fixed reason may reach a maintenance client."""
    def __init__(self, path, line, reason):
        super().__init__("源码合并冲突")
        self.path, self.line, self.reason = path, line, reason


def restore_private(files, visible, revised, denied):
    """The reviewed patch must map both ways, or no candidate can be tested."""
    if files is visible or files==visible:
        return revised
    import overlay
    restored = None
    try:
        restored = overlay.project(files,visible,revised)
        replay = overlay.project(visible,files,restored)
        p.require(replay==revised)
        for path in files:
            if files[path]!=visible[path] and files[path]!=restored[path]:
                p.require(c.source_view(files[path],denied=denied)[1] ==
                          c.source_view(restored[path],denied=denied)[1])
        return restored
    except overlay.Conflict as exc:
        path = exc.file
        if path in visible and c.writer_path(path,denied) and revised[path]!=visible[path]:
            original = visible[path].splitlines(True)
            if restored is None:
                # An insertion immediately after EOF points at the last visible line.
                line = min(exc.position+1,len(original))
                raise MergeConflict(path,line or None,exc.reason) from None
            # Never report a line number or even a line count from deployed source.
            starts = [i for op,i,_,_,_ in overlay.edits(original,revised[path].splitlines(True))
                      if op!="equal"]
            for op,i,j,k,_ in overlay.edits(original,files[path].splitlines(True)):
                n = i + exc.position - k
                if op=="equal" and i<=n<j and n in starts:
                    raise MergeConflict(path,n+1,exc.reason) from None
            if starts:
                raise MergeConflict(path,min(starts[0]+1,len(original)) or None,"replay") from None
        raise p.blocked_at(None,rule="protected") from None
    except p.Blocked:
        raise p.blocked_at(None,rule="protected") from None


def sensitive(text, denied):
    try:
        p.scan(text,denied)
    except p.Blocked:
        return True
    return False


def protected_rows(text, denied):
    """Map a known value or normalized credential to every row it occupies."""
    normalized = p.normalized_text(text)
    if normalized != text:
        for hit in review.credential_hits(normalized):
            first = normalized.count("\n", 0, hit.start())
            yield from range(first, first + hit[0].count("\n") + 1)
    if not denied or not p.denied_text(normalized, denied):
        return
    # Preserve row numbers even if a known value was split across source lines.
    segments = normalized.casefold().splitlines(keepends=True)
    for compact in (False, True):
        def form(s):
            return re.sub(r"[\s'\"+._-]", "", s) if compact else s
        flat = "".join(form(row) for row in segments)
        ends, pos = [], 0
        for row in segments:
            pos += len(form(row))
            ends.append(pos)
        for item in denied:
            key = form(p.normalized_text(item).casefold())
            if not key or (compact and len(key)<5):
                continue
            pos = flat.find(key)
            while pos >= 0:
                yield from range(bisect.bisect_right(ends,pos),
                                 bisect.bisect_left(ends,pos+len(key))+1)
                pos = flat.find(key,pos+1)


def boundary_block(path, candidate, expected, updated, denied):
    """Find the first changed masking decision in full candidate coordinates.

    Previous hidden lines may precede or follow it. Matching their text or
    reporting the start of a potentially huge replacement is misleading.
    """
    a,b = expected.splitlines(True),updated.splitlines(True)
    pos = next((i for i,(x,y) in enumerate(zip(a,b)) if x!=y),None)
    rows = candidate.splitlines(True)
    if (pos is None or len(a)!=len(b) or len(rows)!=len(b) or not b[pos].startswith(c.HIDDEN)
            or any(not line.endswith("\n") for line in rows[:pos])):
        return p.blocked_at(path,rule="protected")
    row = p.normalized_text(rows[pos])
    key = "credential" if next(review.credential_hits(row), None) else "protected"
    return p.blocked_at(path,pos+1,rule=key)


def diff_block(diff, offset, paths):
    """Map a rejected unified diff's first hit, including context and deletions."""
    row = diff.count("\n",0,offset)+1
    path = old = new = None
    lines = diff.split("\n")
    for i, line in enumerate(lines[:row]):
        if (line.startswith("--- ") and i+1<len(lines) and lines[i+1].startswith("+++ ")
                and lines[i+1][4:] in paths and line[4:] in ("/dev/null",lines[i+1][4:])):
            path, old, new = lines[i+1][4:], None, None
        elif match := re.fullmatch(r"@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@",line):
            old,new = map(int,match.groups())
        elif path and new is not None and line.startswith((" ","-","+")):
            if i+1==row:
                deleted = line.startswith("-")
                return p.blocked_at(path,old if deleted else new,rule="diff",
                                    origin="原稿" if deleted else "候选")
            old += not line.startswith("+")
            new += not line.startswith("-")
    return p.blocked_at(None, row, rule="diff", origin="差异")


def rust_spans(source, *, strict=False):
    """Find comment boundaries without treating strings or nested blocks as code."""
    pos=0
    token=re.compile(r"""//|/\*|(?:br|cr|r)(#*)"|"|'(?:\\.|[^'\\\n])'""")
    block=re.compile(r"/\*|\*/")
    quoted=re.compile(r'\\[\s\S]|"')
    while match:=token.search(source,pos):
        start,pos=match.span()
        if match[0]=="//":
            end=source.find("\n",pos)
            pos=end if end!=-1 else len(source)
            yield "comment",start,pos
        elif match[0]=="/*":
            depth=1
            while depth:
                part=block.search(source,pos)
                if not part:
                    if strict:
                        raise ValueError("incomplete comment")
                    return
                depth+=1 if part[0]=="/*" else -1
                pos=part.end()
            yield "block",start,pos
        elif match[1] is not None:
            delim='"'+match[1]
            end=source.find(delim,pos)
            if end<0:
                if strict:
                    raise ValueError("incomplete raw string")
                return
            pos=end+len(delim)
            yield "literal",start,pos
        elif match[0]=='"':
            while True:
                item=quoted.search(source,pos)
                if item is None:
                    if strict:
                        raise ValueError("incomplete literal")
                    return
                pos=item.end()
                if item[0]=='"':
                    yield "string",start,pos
                    break
        else:
            yield "literal",start,pos


def python_comments(source, starts):
    try:
        parsed=list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError,IndentationError,SyntaxError):
        return
    if any(t.type==tokenize.ERRORTOKEN for t in parsed):
        return
    for token in parsed:
        if token.type==tokenize.COMMENT:
            first,col=token.start
            yield "comment", starts[first-1]+col, starts[first-1]+token.end[1]


def python_ids(source, starts, rows):
    """Only plain literals in test assertions. Never rewrite the expression under test."""
    try:
        tree=ast.parse(source)
    except (SyntaxError,ValueError,RecursionError):
        return
    for fn in tree.body:
        if not isinstance(fn,(ast.FunctionDef,ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
            continue
        for stmt in ast.walk(fn):
            if not isinstance(stmt,ast.Assert) or stmt.lineno!=stmt.end_lineno:
                continue
            row=rows[stmt.lineno-1]
            if not row.isascii() or not row.lstrip().startswith("assert ") or ";" in row:
                continue
            for obj in ast.walk(stmt.test):
                if not isinstance(obj,ast.Dict):
                    continue
                for key,val in zip(obj.keys,obj.values):
                    if (not isinstance(key,ast.Constant) or key.value not in ("user_id","group_id","qq")
                            or not isinstance(val,ast.Constant) or type(val.value) not in (str,int)):
                        continue
                    field=row[key.col_offset:val.end_col_offset]
                    if re.fullmatch(r"""(['"])(?:user_id|group_id|qq)\1[ \t]*:[ \t]*(['"]?)[0-9]{3,20}\2""",field):
                        start=starts[stmt.lineno-1]
                        yield start+val.col_offset,start+val.end_col_offset


def rust_test_rows(source,spans):
    """Require a real test-only module and a balanced block, not just its spelling."""
    code=list(source)
    for _,a,b in spans:
        code[a:b]=["\n" if ch=="\n" else " " for ch in source[a:b]]
    lines="".join(code).split("\n")
    eligible=set()
    depth=0
    test_depth=None
    for i,row in enumerate(lines):
        if test_depth is not None and depth>=test_depth and "}" not in row.lstrip()[:1]:
            eligible.add(i)
        if i and row.strip()=="mod tests {" and lines[i-1].strip()=="#[cfg(test)]":
            test_depth=depth+1
        for ch in re.findall(r"[{}]",row):
            depth+=1 if ch=="{" else -1
            if depth<0:
                return set()
            if test_depth is not None and depth<test_depth:
                test_depth=None
                eligible.discard(i)
    return eligible if not depth else set()


def rust_ids(rows,starts,strings,eligible):
    field=re.compile(r'"(?:user_id|group_id|qq)"\s*:\s*(?P<id>"?[0-9]{3,20}"?)(?=\s*[,}])')
    at=re.compile(r'\.push_at\(\s*(?P<id>"[0-9]{3,20}")\s*\)')
    for i in sorted(eligible):
        row=rows[i]
        if not re.search(r"[0-9]{3}",row):
            continue
        for pattern in (field,at):
            for match in pattern.finditer(row):
                offset=starts[i]
                # Match only a real string token, not a raw string, comment or snippet.
                if pattern is field and offset+match.start() not in strings:
                    continue
                a,b=match.span("id")
                if row[a]=='"' and strings.get(offset+a)!=offset+b:
                    continue
                if row[a]!='"' and row[b-1]=='"':
                    continue
                yield offset+a,offset+b


class Repair:
    def __init__(self,denied):
        self.denied=denied
        self.count=0
        self.aliases={}
        self.reserved=set()

    def sample(self,raw,path,line):
        digits=raw.strip("'\"")
        if digits not in self.aliases:
            choice=next((str(n) for n in range(99,0,-1)
                         if str(n) not in self.reserved and not sensitive(str(n),self.denied)),None)
            if not choice:
                raise p.blocked_at(path,line,rule="identity")
            self.aliases[digits]=choice
            self.reserved.add(choice)
        return raw.replace(digits,self.aliases[digits])

    def clean(self,path,before,old,new):
        """Substitute only complete, changed spans inside a proposed replacement."""
        header = review.PRIVATE_KEY.search(new) or re.search(r"\0",new)
        # A labelled identity in an ordinary comment may not be registered.
        # Keep unrelated numbers, code literals and clearly fictional tests intact.
        if not header and not sensitive(new,self.denied) and not p.HARD_PRIVATE.search(p.normalized_text(new)):
            return new
        start=before.index(old)
        stop=start+len(new)
        source=before[:start]+new+before[start+len(old):]
        if not path.endswith((".rs",".py")) or re.search(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]",source):
            return new
        # Do not scrub just a header, footer or one line of a credential block.
        if header:
            key = "invisible" if header[0]=="\0" else "credential"
            raise p.blocked_at(path,source.count("\n",0,start+header.start())+1,rule=key)
        rows=source.split("\n")
        starts=[0]+[m.end() for m in re.finditer("\n",source)]
        rust=path.endswith(".rs")
        spans=list(rust_spans(source) if rust else python_comments(source,starts))
        strings={}
        replacements=[]
        for kind,a,b in spans:
            if kind=="string":
                strings[a]=b
                continue
            if kind=="literal":
                continue
            if not start<=a<b<=stop or not (sensitive(source[a:b],self.denied)
                                           or p.HARD_PRIVATE.search(p.normalized_text(source[a:b]))):
                continue
            if kind=="block":
                if not source.startswith(("/**","/*!"),a):
                    replacements.append((a,b,"/* [已脱敏]"+"\n"*source.count("\n",a,b)+" */"))
                continue
            if re.match(r"//(?:[/!]|\s*@panel\b)|#(?:!|.*coding[:=]|\s*(?:type:|noqa|fmt:))",source[a:b],re.I):
                continue
            replacements.append((a,b,("//" if rust else "#")+" [已脱敏]"))
        self.reserved.update(re.findall(r"(?<![0-9])\d{1,2}(?![0-9])",source))
        if rust:
            ids=rust_ids(rows,starts,strings,rust_test_rows(source,spans))
        elif path.startswith(("plugins/","extensions/test_plugin_")):
            ids=python_ids(source,starts,rows)
        else:
            ids=()
        for a,b in ids:
            if start<=a<b<=stop and p.denied_text(source[a:b],self.denied):
                replacements.append((a,b,self.sample(source[a:b],path,bisect.bisect_right(starts,a))))
        boundary=stop
        for a,b,value in sorted(replacements,reverse=True):
            if b>boundary:
                raise p.blocked_at(path,source.count("\n",0,a)+1,rule="protected")
            new=new[:a-start]+value+new[b-start:]
            boundary=a
            self.count+=1
        return new
