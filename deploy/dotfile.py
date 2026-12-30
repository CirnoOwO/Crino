"""Small literal-only dotenv reader and write-once output for offline provisioning."""
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat


class Invalid(ValueError):
    """Only field names and fixed messages belong in this exception."""


def require(ok, message):
    if not ok:
        raise Invalid(message)


def _drive_type(root):
    import ctypes
    return ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))


def _local_windows(path):
    # Do not resolve, stat, create or even probe an untrusted share or device.
    value = PureWindowsPath(path)
    message = "请选择本地磁盘上的普通路径"
    require(value.is_absolute() and re.fullmatch(r"[a-zA-Z]:", value.drive), message)
    for part in value.parts[1:]:
        require(part != ".." and not part.endswith((" ", ".")) and ":" not in part
                and not PureWindowsPath(part).is_reserved(), message)
    require(_drive_type(value.anchor) in (2, 3, 6), message)
    # Walk one component at a time. A junction can otherwise redirect a
    # subsequent stat or resolve into a network location.
    here = value.anchor
    for part in value.parts[1:]:
        here = str(PureWindowsPath(here, part))
        try:
            meta = os.lstat(here)
        except FileNotFoundError:
            break
        require(not meta.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT, message)


def local(path, parent=None):
    raw = os.fspath(path)
    require(raw and not raw.replace("\\", "/").startswith("//") and "\0" not in raw,
            "不接受网络共享或设备路径")
    path = Path(path)
    if os.name == "nt":
        require(path.is_absolute() or not path.anchor, "不能使用未完整限定的盘符或根路径")
    if not path.is_absolute():
        path = (parent if parent is not None else Path.cwd()) / path
    if os.name == "nt":
        _local_windows(path)
    return path


def private_text(path):
    """Reject links, shared private files, devices and oversized input."""
    path = local(path)
    require(path.resolve() == path and path.is_file(), "请检查私有文件，不能使用链接")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as f:
        meta = os.fstat(fd)
        require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1, "私有文件必须是独立普通文件")
        if os.name == "posix":
            require(meta.st_uid == os.geteuid() and not meta.st_mode & 0o077, "私有文件须归当前用户且仅本人可读写")
        data = f.read(1024 * 1024 + 1)
    require(len(data) <= 1024 * 1024 and b"\0" not in data, "私有文件过大或格式错误")
    return data.decode("utf-8-sig")


def read(path, keys):
    """No shell, implicit environment, interpolation, inline comments or unknown keys."""
    raw = private_text(path)
    values = {}
    for no, row in enumerate(raw.splitlines(), 1):
        row = row.strip()
        if not row or row.startswith("#"):
            continue
        key, sep, v = row.partition("=")
        error = f".env 第 {no} 行的名称、引号或内容无效，或重复赋值"
        require(sep and key in keys and key not in values, error)
        v = v.strip()
        if v.startswith('"'):
            try:
                v = json.loads(v)
            except ValueError:
                raise Invalid(error) from None
        elif v.startswith("'"):
            require(len(v) >= 2 and v.endswith("'") and "'" not in v[1:-1], error)
            v = v[1:-1]
        else:
            require(not re.search(r"""[\s#'"$]""", v), error)
        require(isinstance(v, str) and (not v or v.isprintable()), error)
        values[key] = v
    return {k: v for k, v in values.items() if v}


def write_new(path, text):
    path = local(path)
    require(path.parent.resolve() == path.absolute().parent, "输出目录不能使用链接")
    with open(path, "x", encoding="utf-8", newline="\n",
              opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
        f.write(text)


def init(path, example):
    path = local(path)
    root = local(example).resolve().parent
    require(path.name.lower() != ".env.example", "不能写入示例模板")
    if path.is_relative_to(root) and not path.is_relative_to(root / ".local"):
        require(re.fullmatch(r"\.env(?:\.[a-zA-Z0-9_-]+)?", path.name),
                "仓库内请用 .env、.env.名称 或 .local 下的文件")
    template = example.read_text(encoding="utf-8")
    require(all(not line or line.startswith("#") or re.fullmatch(r"[A-Z][A-Z0-9_]*=", line)
                for line in template.splitlines()), "示例模板必须只含注释和空声明")
    write_new(path, template)


def save(folder, files, root):
    """Create a new private tree, never merge into a deployment or follow links."""
    folder = local(folder)
    require(folder.resolve() == folder and not folder.is_symlink(), "输出目录不能使用链接或相对跳转")
    if folder.is_relative_to(root):
        require(folder.is_relative_to(root / ".local"), "仓库内只能输出到 .local 下")
    require(files, "没有需要生成的文件")
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        for name, text in files.items():
            require(not Path(name).anchor and ".." not in Path(name).parts, "输出文件名无效")
            target = local(name, folder)
            require(target.is_relative_to(folder) and target != folder, "输出文件名无效")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            write_new(target, text)
    except BaseException:
        shutil.rmtree(folder)
        raise
