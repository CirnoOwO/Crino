#!/usr/bin/env python3
"""Reusable hardened document inspection & extraction sandbox for madoka.

Runs untrusted document parsing inside an ephemeral, network-disabled, read-only,
rootless Docker container (`madoka-doc-sandbox:v1`) on the existing `colima-snowluma`
VM, streaming bytes over STDIN with zero host bind mounts.

Intended to be reused across:
- Group file reading (`qqscope files` / `qqscope file-get`, `qqcli file-get`)
- Future chat-attached document / PDF reading
"""

from __future__ import annotations

import argparse
import json
import os
try:
    import pwd
except ImportError:
    pwd = None  # type: ignore[assignment]
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
from typing import Any, Dict, List, Optional, Tuple


def _detect_real_home() -> str:
    env_home = os.environ.get("MADOKA_REAL_HOME", "").strip()
    if env_home:
        return os.path.expanduser(env_home)
    if pwd is not None and hasattr(os, "getuid"):
        try:
            return pwd.getpwuid(os.getuid()).pw_dir
        except KeyError:
            pass
    return os.path.expanduser("~")


def _build_portable_path() -> str:
    parts: List[str] = []
    if os.name != "nt":
        for cand in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"):
            if os.path.isdir(cand):
                parts.append(cand)
    existing = os.environ.get("PATH", "")
    if existing:
        parts.extend(existing.split(os.pathsep))
    seen = set()
    out = []
    for p in parts:
        if p and p not in seen:
            seen.add(p)
            out.append(p)
    return os.pathsep.join(out)


REAL_HOME = _detect_real_home()
DOCKER_BIN = os.environ.get("MADOKA_DOCKER_BIN", "").strip()


def _detect_docker_host() -> str:
    explicit = (os.environ.get("MADOKA_SANDBOX_DOCKER_HOST") or os.environ.get("DOCKER_HOST") or "").strip()
    if explicit:
        return explicit
    if os.name == "nt":
        return ""
    candidates = [
        os.path.join(REAL_HOME, ".colima", "snowluma", "docker.sock"),
        os.path.join(REAL_HOME, ".colima", "default", "docker.sock"),
        os.path.join(REAL_HOME, ".orbstack", "run", "docker.sock"),
        os.path.join(REAL_HOME, ".rd", "docker.sock"),
        os.path.join(REAL_HOME, ".docker", "run", "docker.sock"),
    ]
    if hasattr(os, "getuid"):
        candidates.append(f"/run/user/{os.getuid()}/docker.sock")
    candidates.append("/var/run/docker.sock")
    for candidate in candidates:
        if os.path.exists(candidate):
            return f"unix://{candidate}"
    return "unix:///var/run/docker.sock"


COLIMA_DOCKER_HOST = _detect_docker_host()
SANDBOX_IMAGE = os.environ.get("MADOKA_SANDBOX_IMAGE", "madoka-doc-sandbox:v1")
MAX_DOC_BYTES = 20 * 1024 * 1024  # 20 MiB hard cap
SANDBOX_TIMEOUT_SECS = 35

PDF_EXTS = {".pdf"}
OFFICE_EXTS = {".docx", ".xlsx", ".pptx", ".doc", ".rtf", ".odt", ".ods", ".odp", ".epub"}
TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".log", ".xml", ".html", ".htm",
    ".tex", ".bib", ".py", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc",
    ".java", ".js", ".ts", ".tsx", ".jsx", ".go", ".sql", ".css", ".scss",
    ".r", ".m", ".swift", ".kt", ".rb", ".php", ".lua", ".vue", ".svelte",
}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}
SUPPORTED_EXTS = PDF_EXTS | OFFICE_EXTS | TEXT_EXTS | IMAGE_EXTS | AUDIO_EXTS

EXEC_MAGICS = (
    b"\x7fELF",
    b"MZ",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"Rar!\x1a\x07",
    b"7z\xbc\xaf\x27\x1c",
    b"\x1f\x8b\x08",
)


class SandboxError(RuntimeError):
    """Raised when a file violates policy or fails sandboxed extraction."""


def classify_extension(filename: str) -> Tuple[bool, str, str]:
    """Return (is_supported, lowercase_ext, category)."""
    base = os.path.basename((filename or "").strip())
    if "." not in base:
        return False, "", "unsupported"
    ext = "." + base.rsplit(".", 1)[1].lower()
    if ext in PDF_EXTS:
        return True, ext, "pdf"
    if ext in OFFICE_EXTS:
        return True, ext, "office"
    if ext in TEXT_EXTS:
        return True, ext, "text"
    if ext in IMAGE_EXTS:
        return True, ext, "image"
    if ext in AUDIO_EXTS:
        return True, ext, "audio"
    return False, ext, "unsupported"


def sanitize_stem(filename: str, fallback: str = "document") -> str:
    base = os.path.basename((filename or "").strip())
    stem = base.rsplit(".", 1)[0] if "." in base else base
    stem = re.sub(r"[\x00-\x1f\x7f/\\:*?\"<>|]+", "_", stem)
    stem = re.sub(r"\s+", "_", stem).strip("._ ")
    if not stem:
        stem = fallback
    if len(stem) > 64:
        stem = stem[:64].rstrip("._ ") or fallback
    return stem


def _preflight_magic_check(path: str, ext: str, category: str) -> None:
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError as e:
        raise SandboxError(f"读取待检文件失败: {e}") from e

    if not head:
        raise SandboxError("文件内容为空")

    if category == "pdf":
        if not head.lstrip()[:5].startswith(b"%PDF-"):
            raise SandboxError("文件头校验失败：不是有效的 PDF 文件")
    elif ext in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"):
        if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
            raise SandboxError(f"文件头校验失败：不是有效的 {ext} 文档")
    elif ext == ".doc":
        if not (
            head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")
            or head.startswith(b"PK\x03\x04")
            or head.lstrip().startswith(b"{\\rtf")
        ):
            raise SandboxError("文件头校验失败：不是有效的 .doc 文档")
    elif ext == ".rtf":
        if not head.lstrip().startswith(b"{\\rtf"):
            raise SandboxError("文件头校验失败：不是有效的 RTF 文档")
    elif category == "image":
        ok = (
            head.startswith(b"\x89PNG\r\n\x1a\n")
            or head.startswith(b"\xff\xd8\xff")
            or head.startswith((b"GIF87a", b"GIF89a"))
            or (len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP")
            or head.startswith(b"BM")
        )
        if not ok:
            raise SandboxError(f"图片魔数校验失败（声明扩展名 {ext}）")
    elif category == "audio":
        for magic in EXEC_MAGICS:
            if head.startswith(magic):
                raise SandboxError("文件头为可执行程序或压缩归档，已拒绝作为音频读取")
        if ext == ".wav":
            ok = len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE"
        elif ext == ".flac":
            ok = head.startswith(b"fLaC")
        elif ext in (".ogg", ".opus"):
            ok = head.startswith(b"OggS")
        elif ext == ".m4a":
            ok = len(head) >= 12 and head[4:8] == b"ftyp"
        elif ext == ".aac":
            ok = (
                head.startswith((b"ID3", b"ADIF"))
                or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0)
            )
        elif ext == ".mp3":
            ok = (
                head.startswith(b"ID3")
                or (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0)
                or head.startswith(b"\x00\x00")
            )
        else:
            ok = False
        if not ok:
            raise SandboxError(f"音频魔数校验失败（声明扩展名 {ext}）")
    elif category == "text":
        for magic in EXEC_MAGICS:
            if head.startswith(magic):
                raise SandboxError("文件头为可执行程序或压缩归档，已拒绝作为纯文本解析")


def _docker_bin() -> str:
    if DOCKER_BIN and os.path.isfile(DOCKER_BIN) and os.access(DOCKER_BIN, os.X_OK):
        return DOCKER_BIN
    found = shutil.which("docker")
    if found:
        return found
    for fallback in ("/opt/homebrew/bin/docker", "/usr/local/bin/docker", "/usr/bin/docker"):
        if os.path.isfile(fallback) and os.access(fallback, os.X_OK):
            return fallback
    raise SandboxError("未找到 docker CLI，无法启动隔离文档沙箱")


def _docker_env() -> Dict[str, str]:
    env = {
        "PATH": _build_portable_path(),
        "HOME": REAL_HOME,
        "LANG": "en_US.UTF-8",
        "LC_ALL": "en_US.UTF-8",
    }
    if COLIMA_DOCKER_HOST:
        env["DOCKER_HOST"] = COLIMA_DOCKER_HOST
    return env


def _kill_container_best_effort(docker_bin: str, cname: str) -> None:
    try:
        subprocess.run(
            [docker_bin, "rm", "-f", cname],
            env=_docker_env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


def _run_container_extractor(raw_path: str, ext: str, safe_name: str) -> Dict[str, Any]:
    docker_bin = _docker_bin()
    cname = f"madoka-doc-{os.getpid()}-{uuid.uuid4().hex[:8]}"
    cmd = [
        docker_bin,
        "run",
        "--rm",
        "-i",
        "--name",
        cname,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--pids-limit=32",
        "--memory=256m",
        "--memory-swap=256m",
        "--cpus=1.0",
        "--user=65534:65534",
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev,size=32m",
        SANDBOX_IMAGE,
        "--ext",
        ext,
        "--name",
        safe_name,
    ]
    try:
        with open(raw_path, "rb") as fin:
            proc = subprocess.run(
                cmd,
                stdin=fin,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_docker_env(),
                timeout=SANDBOX_TIMEOUT_SECS,
            )
    except subprocess.TimeoutExpired as e:
        _kill_container_best_effort(docker_bin, cname)
        raise SandboxError(f"文档沙箱解析超时（>{SANDBOX_TIMEOUT_SECS}秒），已强制终止容器") from e
    except OSError as e:
        raise SandboxError(f"启动文档沙箱容器失败: {e}") from e

    stdout_txt = (proc.stdout or b"").decode("utf-8", errors="replace").strip()
    stderr_txt = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
    if not stdout_txt:
        raise SandboxError(f"文档沙箱容器异常退出 (code={proc.returncode}): {stderr_txt[:240]}")

    try:
        payload = json.loads(stdout_txt)
    except json.JSONDecodeError as e:
        raise SandboxError(f"解析文档沙箱输出失败: {stderr_txt[:200] or stdout_txt[:200]}") from e

    if not isinstance(payload, dict) or not payload.get("ok"):
        err = str((payload or {}).get("error") or stderr_txt or "沙箱解析失败")
        raise SandboxError(err)
    return payload


def _safe_unlink(path: str) -> None:
    try:
        if path and os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


def inspect_and_extract(
    raw_path: str,
    out_dir: str,
    display_name: str,
    *,
    max_bytes: int = MAX_DOC_BYTES,
    keep_pdf_if_safe: bool = True,
    delete_raw: bool = True,
) -> Dict[str, Any]:
    """Validate and extract a downloaded file inside the isolated Docker sandbox.

    Writes read-only (0o444) sanitized artifacts into `out_dir` and deletes `raw_path`
    when `delete_raw=True` (except validated safe PDFs/images kept for multimodal read_file).
    """
    if not raw_path or not os.path.isfile(raw_path):
        raise SandboxError("待解析文件不存在")

    size = os.path.getsize(raw_path)
    if size <= 0:
        if delete_raw:
            _safe_unlink(raw_path)
        raise SandboxError("文件为空")
    if size > max_bytes:
        if delete_raw:
            _safe_unlink(raw_path)
        raise SandboxError(
            f"文件体积超过上限（{size / (1024 * 1024):.2f} MB > {max_bytes // (1024 * 1024)} MB）"
        )

    supported, ext, category = classify_extension(display_name or raw_path)
    if not supported:
        if delete_raw:
            _safe_unlink(raw_path)
        raise SandboxError(
            f"不支持安全解析的文件格式：{ext or '(无扩展名)'}（支持 PDF / Office 文档 docx·xlsx·pptx·doc·rtf·odt·epub / 常见纯文本与代码 / 常见图片 / 常见音频 mp3·m4a·wav·ogg·flac·aac·opus）"
        )

    try:
        _preflight_magic_check(raw_path, ext, category)
        os.makedirs(out_dir, mode=0o755, exist_ok=True)
        safe_stem = sanitize_stem(display_name or raw_path)
        result = _run_container_extractor(raw_path, ext, f"{safe_stem}{ext}")
    except Exception:
        if delete_raw:
            _safe_unlink(raw_path)
        raise

    out_dir_real = os.path.realpath(out_dir)
    warnings: List[str] = [str(w) for w in (result.get("warnings") or []) if str(w).strip()]

    if category == "image":
        final_img = os.path.join(out_dir, f"{safe_stem}{ext}")
        if os.path.realpath(raw_path) != os.path.realpath(final_img):
            shutil.move(raw_path, final_img) if delete_raw else shutil.copy2(raw_path, final_img)
        if not os.path.realpath(final_img).startswith(out_dir_real + os.sep):
            raise SandboxError("输出路径越界")
        os.chmod(final_img, 0o444)
        return {
            "ok": True,
            "kind": "image",
            "format": str(result.get("format") or ext.lstrip(".")),
            "path": final_img,
            "bytes": os.path.getsize(final_img),
            "warnings": warnings,
        }

    if category == "audio":
        final_audio = os.path.join(out_dir, f"{safe_stem}{ext}")
        if os.path.realpath(raw_path) != os.path.realpath(final_audio):
            shutil.move(raw_path, final_audio) if delete_raw else shutil.copy2(raw_path, final_audio)
        if not os.path.realpath(final_audio).startswith(out_dir_real + os.sep):
            raise SandboxError("输出路径越界")
        os.chmod(final_audio, 0o444)
        return {
            "ok": True,
            "kind": "audio",
            "format": str(result.get("format") or ext.lstrip(".")),
            "duration_secs": result.get("duration_secs"),
            "path": final_audio,
            "bytes": os.path.getsize(final_audio),
            "warnings": warnings,
        }

    # Build clean UTF-8 extracted text artifact
    header_lines = [
        f"# 文件名: {os.path.basename(display_name or raw_path)}",
        f"# 格式: {result.get('kind', ext.lstrip('.'))} | 原始大小: {size} bytes",
    ]
    if result.get("pages") is not None:
        header_lines.append(
            f"# 页数: {result.get('pages')} (已提取 {result.get('extracted_pages', result.get('pages'))} 页)"
        )
    if result.get("sheets") is not None:
        header_lines.append(f"# 工作表数: {result.get('sheets')}")
    if result.get("slides") is not None:
        header_lines.append(f"# 幻灯片页数: {result.get('slides')}")
    if warnings:
        header_lines.append("# 安全/解析提示: " + "；".join(warnings))
    header_lines.append("")

    body_text = str(result.get("text") or "")
    txt_path = os.path.join(out_dir, f"{safe_stem}.extracted.txt")
    if not os.path.realpath(os.path.dirname(txt_path)).startswith(out_dir_real):
        raise SandboxError("输出路径越界")
    with open(txt_path, "w", encoding="utf-8") as fw:
        fw.write("\n".join(header_lines))
        fw.write(body_text)
        if body_text and not body_text.endswith("\n"):
            fw.write("\n")
    os.chmod(txt_path, 0o444)

    kept_pdf_path: Optional[str] = None
    if category == "pdf":
        has_active = bool(result.get("has_active_content"))
        if keep_pdf_if_safe and not has_active:
            final_pdf = os.path.join(out_dir, f"{safe_stem}.pdf")
            if os.path.realpath(raw_path) != os.path.realpath(final_pdf):
                shutil.move(raw_path, final_pdf) if delete_raw else shutil.copy2(raw_path, final_pdf)
            os.chmod(final_pdf, 0o444)
            kept_pdf_path = final_pdf
        elif delete_raw:
            _safe_unlink(raw_path)
    elif delete_raw:
        _safe_unlink(raw_path)

    return {
        "ok": True,
        "kind": str(result.get("kind") or category),
        "text_path": txt_path,
        "pdf_path": kept_pdf_path,
        "pages": result.get("pages"),
        "sheets": result.get("sheets"),
        "slides": result.get("slides"),
        "likely_scanned": bool(result.get("likely_scanned", False)),
        "truncated": bool(result.get("truncated", False)),
        "chars": int(result.get("chars") or len(body_text)),
        "bytes": size,
        "warnings": warnings,
    }


def run_self_test() -> int:
    import zipfile

    # 1. Classification allowlist & rejection
    assert classify_extension("report.PDF") == (True, ".pdf", "pdf")
    assert classify_extension("大事记.docx") == (True, ".docx", "office")
    assert classify_extension("notes.md") == (True, ".md", "text")
    assert classify_extension("pic.png") == (True, ".png", "image")
    assert classify_extension("song.MP3") == (True, ".mp3", "audio")
    assert classify_extension("voice.m4a") == (True, ".m4a", "audio")
    for bad in ("setup.exe", "run.sh", "pkg.dmg", "archive.zip", "movie.mp4", "noext"):
        ok, _, _ = classify_extension(bad)
        assert not ok, f"Expected {bad} to be rejected"

    tmp = tempfile.mkdtemp(prefix="madoka-doc-sandbox-test-")
    try:
        # 2. Fake exe renamed to .txt must fail
        fake_txt = os.path.join(tmp, "fake.txt")
        with open(fake_txt, "wb") as f:
            f.write(b"MZ\x90\x00\x03\x00\x00\x00fake pe binary")
        try:
            inspect_and_extract(fake_txt, os.path.join(tmp, "out1"), "fake.txt", delete_raw=True)
            raise AssertionError("Expected fake PE .txt to be rejected")
        except SandboxError:
            assert not os.path.exists(fake_txt), "Rejected raw file must be deleted"

        # 3. Valid GB18030 Chinese text extracted cleanly via Docker container
        gbk_path = os.path.join(tmp, "gbk_note.txt")
        with open(gbk_path, "wb") as f:
            f.write("文档沙箱中文编码测试 2026".encode("gb18030"))
        res_txt = inspect_and_extract(gbk_path, os.path.join(tmp, "out2"), "gbk_note.txt", delete_raw=True)
        assert res_txt["ok"] and res_txt["kind"] == "text"
        assert not os.path.exists(gbk_path), "Raw text file should be unlinked after sandbox extraction"
        with open(res_txt["text_path"], "r", encoding="utf-8") as f:
            content = f.read()
        assert "文档沙箱中文编码测试 2026" in content

        # 4. Path-traversal ZIP disguised as .docx must be rejected inside container
        evil_docx = os.path.join(tmp, "evil.docx")
        with zipfile.ZipFile(evil_docx, "w") as zf:
            zf.writestr("../../etc/passwd", "root:x:0:0")
        try:
            inspect_and_extract(evil_docx, os.path.join(tmp, "out3"), "evil.docx", delete_raw=True)
            raise AssertionError("Expected path-traversal docx to be rejected")
        except SandboxError as e:
            assert "路径穿越" in str(e)
            assert not os.path.exists(evil_docx)

        # 5. Fake executable renamed to .mp3 must be rejected & deleted
        fake_mp3 = os.path.join(tmp, "fake.mp3")
        with open(fake_mp3, "wb") as f:
            f.write(b"\x7fELF\x02\x01\x01\x00fake elf binary")
        try:
            inspect_and_extract(fake_mp3, os.path.join(tmp, "out4"), "fake.mp3", delete_raw=True)
            raise AssertionError("Expected fake ELF .mp3 to be rejected")
        except SandboxError:
            assert not os.path.exists(fake_mp3)

        # 6. Valid minimal WAV passes container validation with exact duration
        import struct
        sample_rate = 8000
        num_samples = 8000  # 1.0 sec
        pcm = b"\x00\x00" * num_samples
        wav_bytes = (
            b"RIFF"
            + struct.pack("<I", 36 + len(pcm))
            + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, sample_rate, sample_rate * 2, 2, 16)
            + b"data"
            + struct.pack("<I", len(pcm))
            + pcm
        )
        ok_wav = os.path.join(tmp, "tone.wav")
        with open(ok_wav, "wb") as f:
            f.write(wav_bytes)
        res_wav = inspect_and_extract(ok_wav, os.path.join(tmp, "out5"), "tone.wav", delete_raw=True)
        assert res_wav["ok"] and res_wav["kind"] == "audio" and res_wav["format"] == "wav"
        assert res_wav["duration_secs"] == 1.0
        assert os.path.isfile(res_wav["path"]) and not os.path.exists(ok_wav)

        # 7. Over-duration WAV (>20 min) must be rejected inside container
        long_wav_bytes = (
            b"RIFF"
            + struct.pack("<I", 36 + 16)
            + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, 8000, 16000, 2, 16)
            + b"data"
            + struct.pack("<I", 16000 * 1500)  # claims 25 min
            + (b"\x00" * 16)
        )
        long_wav = os.path.join(tmp, "long.wav")
        with open(long_wav, "wb") as f:
            f.write(long_wav_bytes)
        try:
            inspect_and_extract(long_wav, os.path.join(tmp, "out6"), "long.wav", delete_raw=True)
            raise AssertionError("Expected over-duration WAV to be rejected")
        except SandboxError as e:
            assert "上限" in str(e)
            assert not os.path.exists(long_wav)

        print("doc_sandbox self-test OK")
        return 0
    finally:
        # Make read-only extracted files removable
        for root, dirs, files in os.walk(tmp):
            for d in dirs:
                try:
                    os.chmod(os.path.join(root, d), 0o755)
                except OSError:
                    pass
            for fn in files:
                try:
                    os.chmod(os.path.join(root, fn), 0o644)
                except OSError:
                    pass
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    p = argparse.ArgumentParser(description="Hardened document sandbox wrapper")
    p.add_argument("--self-test", action="store_true")
    p.add_argument("--input", help="Input file path")
    p.add_argument("--out", help="Output directory")
    p.add_argument("--name", default="", help="Original display filename")
    p.add_argument("--max-bytes", type=int, default=MAX_DOC_BYTES)
    p.add_argument("--keep-raw", action="store_true")
    p.add_argument("--no-keep-pdf", action="store_true")
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    if args.self_test:
        return run_self_test()

    if not args.input or not args.out:
        p.error("需要提供 --input 与 --out（或 --self-test）")

    try:
        res = inspect_and_extract(
            args.input,
            args.out,
            args.name or os.path.basename(args.input),
            max_bytes=max(1, args.max_bytes),
            keep_pdf_if_safe=not args.no_keep_pdf,
            delete_raw=not args.keep_raw,
        )
    except SandboxError as e:
        if args.json:
            print(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        else:
            sys.stderr.write(f"沙箱校验/解析失败: {e}\n")
        return 1

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        if res.get("text_path"):
            print(f"EXTRACTED_TEXT: {res['text_path']} ({res.get('chars', 0)} chars)")
        if res.get("pdf_path"):
            print(f"SAFE_PDF: {res['pdf_path']}")
        if res.get("kind") == "audio" and res.get("path"):
            print(f"SAFE_AUDIO: {res['path']} (format={res.get('format')}, duration={res.get('duration_secs')}s)")
        elif res.get("path"):
            print(f"SAFE_IMAGE: {res['path']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
