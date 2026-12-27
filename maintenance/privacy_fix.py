"""Candidate-only repairs. Never modify the active release or a committed snapshot."""
import ast
import bisect
import io
import re
import tokenize
import unicodedata

import controller as c
import privacy_review as review
import publisher as p


def policy():
    return p.private_literals() if (c.APP/"private/kovi.conf.toml").is_file() else ()


def sensitive(text, denied):
    try:
        p.scan(text,denied)
    except p.Blocked:
        return True
    return False


def protected_rows(text, denied):
    """Hide existing identifiable data in reads, adjacent diff lines and test feedback."""
    for i,line in enumerate(text.splitlines()):
        clean=unicodedata.normalize("NFKC",line)
        if clean.strip()==review.FINGERPRINT and not p.denied_text(clean,denied):
            continue
        if (p.HARD_PRIVATE.search(clean) or re.search(
                r"""(?ix)[\w.+-]+@[\w.-]+\.\w+|(?:\d[ ._-]*){7,}|["']\d{5,}"""
                r"""|(?:user_id|group_id|owner_qq|qq|account|username|email|phone|"""
                r"""群号|房间号|寝室号|学号|昵称|真实姓名|家庭地址|手机号|住址|账号|帐号)"""
                r"""["'\s]*(?:[:=：]|是)\s*(?:["'](?!\d{1,2}["'])|\[?\d{3})""",clean)
                or any(unicodedata.category(ch) in {"Cf","Cs"} for ch in line)
                or p.denied_text(clean,denied)):
            yield i


def rust_spans(source):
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
                    return
                depth+=1 if part[0]=="/*" else -1
                pos=part.end()
            yield "block",start,pos
        elif match[1] is not None:
            delim='"'+match[1]
            end=source.find(delim,pos)
            if end<0:
                return
            pos=end+len(delim)
            yield "literal",start,pos
        elif match[0]=='"':
            while True:
                item=quoted.search(source,pos)
                if item is None:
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
                    if (not isinstance(key,ast.Constant) or key.value not in review.ID_KEYS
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
                raise p.blocked_at(path,line)
            self.aliases[digits]=choice
            self.reserved.add(choice)
        return raw.replace(digits,self.aliases[digits])

    def clean(self,path,before,old,new):
        """Substitute only complete, changed spans inside a proposed replacement."""
        if not sensitive(new,self.denied) and not re.search(r"\d{3,}",new):
            return new
        start=before.index(old)
        stop=start+len(new)
        source=before[:start]+new+before[start+len(old):]
        if not path.endswith((".rs",".py")) or re.search(r"[\r\v\f\x1c-\x1e\x85\u2028\u2029]",source):
            return new
        # Do not scrub just a header, footer or one line of a credential block.
        if re.search(r"(?i)-----\s*(?:BEGIN|END)\b",new) or "\0" in new:
            raise p.blocked_at(path,source.count("\n",0,start)+1)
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
            if not start<=a<b<=stop or not sensitive(source[a:b],self.denied):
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
        elif path.startswith("plugins/"):
            ids=python_ids(source,starts,rows)
        else:
            ids=()
        for a,b in ids:
            if start<=a<b<=stop:
                replacements.append((a,b,self.sample(source[a:b],path,bisect.bisect_right(starts,a))))
        boundary=stop
        for a,b,value in sorted(replacements,reverse=True):
            if b>boundary:
                raise p.blocked_at(path,source.count("\n",0,a)+1)
            new=new[:a-start]+value+new[b-start:]
            boundary=a
            self.count+=1
        return new
