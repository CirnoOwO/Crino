"""Local dotenv transaction. No shells, secrets in status, or changes to the input."""
import contextlib
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

if __package__:
    from . import dotfile
else:
    import dotfile


def private_dir(folder):
    if (not folder.is_dir() or folder.resolve() != folder or
            (os.name == "posix" and (folder.stat().st_uid != os.geteuid()
                                     or folder.stat().st_mode & 0o077))):
        raise PermissionError


def fsync_dir(folder):
    if os.name == "posix":
        fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def replace(path, value):
    """Atomic on the target filesystem, including after power loss."""
    if path.is_symlink() or path.parent.resolve() != path.parent:
        raise PermissionError
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".applying-")
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(value.encode())
            out.flush()
            os.fsync(out)
        os.replace(name, path)
        fsync_dir(path.parent)
    finally:
        Path(name).unlink(missing_ok=True)


def encode(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=False, sort_keys=True) + "\n"


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def stamp(path):
    try:
        info = path.lstat()
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
                info.st_mode, info.st_nlink)
    except OSError:
        return None


class Quiet:
    """Observe stable saves, including editor renames and chmod after a save."""
    def __init__(self):
        self.last = object()
        self.since = 0
        self.done = object()

    def ready(self, token, now, interval=2):
        if self.last != token:
            self.last, self.since = token, now
            return False
        return self.done != token and now - self.since >= interval


@contextlib.contextmanager
def exclusive(folder):
    private_dir(folder)
    if os.name != "posix":  # fixture tests only
        yield
        return
    import fcntl
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class Transaction:
    """Site supplies a fixed set of targets, validators and scoped health checks."""
    def __init__(self, site, folder):
        self.site = site
        self.folder = folder
        self.current = folder / "applied.json"
        self.journal = folder / "pending.json"
        self.status = folder / "status.json"

    def record(self, code, keys=(), actions=()):
        info = {"status": code, "fields": sorted(keys), "services": sorted(actions)}
        if self.status.exists() and not self.status.is_symlink():
            try:
                prev = json.loads(dotfile.private_text(self.status))
                if all(prev.get(k) == v for k, v in info.items()):
                    return code
            except (OSError, ValueError, AttributeError):
                pass
        replace(self.status, encode(dict(info, time=int(time.time()))))
        return code

    def enroll(self):
        """One-time explicit activation. Never silently trust the first observed edit."""
        with exclusive(self.folder):
            if self.current.exists() or self.journal.exists():
                raise FileExistsError
            token = stamp(self.site.source)
            snapshot, values = self.site.load()
            self.site.plan(values, None)
            if stamp(self.site.source) != token:
                raise ValueError
            replace(self.current, encode(snapshot))
            return self.record("ready")

    def recover(self):
        data = json.loads(dotfile.private_text(self.journal))
        files = data["files"]
        # A committed transaction only needs its temporary rollback copy removed.
        if json.loads(dotfile.private_text(self.current)) != data["next"]:
            for name, (before, after) in files.items():
                actual = dotfile.private_text(self.site.path(name))
                if actual not in (before, after):
                    raise ValueError
            for name, (before, after) in files.items():
                path = self.site.path(name)
                if dotfile.private_text(path) == after:
                    replace(path, before)
            self.site.activate(files, rollback=True, attempted=set(data["attempted"]))
            result = "rolled_back"
        else:
            result = "applied"
        self.journal.unlink()
        fsync_dir(self.folder)
        return self.record(result, data["fields"], self.site.actions(files))

    def update(self, expected):
        with exclusive(self.folder):
            if self.journal.exists():
                try:
                    self.recover()
                except Exception:
                    return self.record("recovery_required")
                return "retry"
            try:
                return self._update(expected)
            except Exception:
                if not self.journal.exists():
                    return self.record("invalid")
                try:
                    return self.recover()
                except Exception:
                    return self.record("recovery_required")

    def _update(self, expected):
        if expected != stamp(self.site.source):
            return "retry"
        old = json.loads(dotfile.private_text(self.current))
        new, values = self.site.load()
        fields = {k for k in old.keys() | new.keys() if old.get(k) != new.get(k)}
        if old.keys() - new.keys() or not fields <= self.site.automatic:
            return self.record("migration_required", fields)
        if not fields:
            return self.record("unchanged")
        files = self.site.plan(values, fields)
        if expected != stamp(self.site.source):
            return "retry"
        actions = self.site.actions(files)
        if self.site.busy(actions):
            return self.record("busy", fields, actions)
        if files:
            intent = dict(files=files, next=new, fields=sorted(fields), attempted=[])
            data = encode(intent)
            if len(data.encode()) + 1024 > 1024 * 1024:
                raise ValueError
            replace(self.journal, data)

            def attempting(service):
                if service not in actions:
                    raise ValueError
                intent["attempted"].append(service)
                replace(self.journal, encode(intent))

            for name, (before, after) in files.items():
                path = self.site.path(name)
                if dotfile.private_text(path) != before:
                    raise ValueError
                replace(path, after)
            self.site.activate(files, rollback=False, attempting=attempting)
            if any(dotfile.private_text(self.site.path(k)) != pair[1] for k, pair in files.items()):
                raise ValueError
        replace(self.current, encode(new))
        if files:
            self.journal.unlink()
            fsync_dir(self.folder)
        return self.record("applied", fields, actions)
