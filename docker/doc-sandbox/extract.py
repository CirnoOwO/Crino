#!/usr/bin/env python3
"""Isolated in-container document validator & text extractor for madoka-doc-sandbox.

Reads untrusted bytes ONLY from STDIN (zero host filesystem mounts, --network=none,
--read-only, --cap-drop=ALL, uid 65534) and emits a structured JSON result on STDOUT.
"""

from __future__ import annotations

import argparse
import html
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from html.parser import HTMLParser
from typing import Any, Dict, List, Tuple

import defusedxml.ElementTree as SafeET
from charset_normalizer import from_bytes as charset_from_bytes

MAX_INPUT_BYTES = 20 * 1024 * 1024  # 20 MiB hard cap
MAX_AUDIO_DURATION_SECS = 1200.0  # 20 minutes hard cap
MAX_OUTPUT_CHARS = 300_000
MAX_PDF_PAGES = 200
MAX_ZIP_ENTRIES = 2000
MAX_ZIP_SINGLE_UNCOMPRESSED = 32 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED = 80 * 1024 * 1024
MAX_XLSX_SHEETS = 20
MAX_XLSX_ROWS_PER_SHEET = 2000
MAX_XLSX_COLS_PER_ROW = 80

TEXT_EXTS = {
    ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".log", ".xml", ".html", ".htm",
    ".tex", ".bib", ".py", ".rs", ".c", ".h", ".cpp", ".hpp", ".cc",
    ".java", ".js", ".ts", ".tsx", ".jsx", ".go", ".sql", ".css", ".scss",
    ".r", ".m", ".swift", ".kt", ".rb", ".php", ".lua", ".vue", ".svelte",
}
OOXML_EXTS = {".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp", ".epub"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".flac", ".aac", ".opus"}

EXEC_MAGICS = (
    b"\x7fELF",            # Linux ELF
    b"MZ",                 # Windows PE / EXE / DLL
    b"\xfe\xed\xfa\xce",   # Mach-O 32
    b"\xfe\xed\xfa\xcf",   # Mach-O 64
    b"\xce\xfa\xed\xfe",   # Mach-O 32 LE
    b"\xcf\xfa\xed\xfe",   # Mach-O 64 LE
    b"\xca\xfe\xba\xbe",   # Mach-O Fat / Java class
    b"Rar!\x1a\x07",       # RAR
    b"7z\xbc\xaf\x27\x1c", # 7z
    b"\x1f\x8b\x08",       # gzip
)


def _read_stdin_bounded(limit: int) -> bytes:
    buf = bytearray()
    stream = sys.stdin.buffer
    while True:
        chunk = stream.read(65536)
        if not chunk:
            break
        if len(buf) + len(chunk) > limit:
            raise ValueError(f"输入文件超过安全上限 ({limit // (1024 * 1024)} MB)")
        buf.extend(chunk)
    return bytes(buf)


def _clip_text(text: str, limit: int = MAX_OUTPUT_CHARS) -> Tuple[str, bool]:
    # Normalize line endings and strip stray NULs
    cleaned = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    if len(cleaned) <= limit:
        return cleaned, False
    return cleaned[:limit] + f"\n\n[...内容已截断，仅展示前 {limit} 字符...]", True


def _validate_zip_bomb(data: bytes) -> zipfile.ZipFile:
    if not data.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        raise ValueError("文件魔数校验失败：不是有效的 ZIP/Office Open XML 容器")
    zf = zipfile.ZipFile(io.BytesIO(data), "r")
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        zf.close()
        raise ValueError(f"压缩条目过多 ({len(infos)} > {MAX_ZIP_ENTRIES})，疑似异常文档")
    total_uncomp = 0
    for info in infos:
        name = info.filename
        if name.startswith("/") or ".." in name.replace("\\", "/").split("/"):
            zf.close()
            raise ValueError("文档内部包含非法路径穿越条目，已拒绝解析")
        if info.file_size > MAX_ZIP_SINGLE_UNCOMPRESSED:
            zf.close()
            raise ValueError("文档单条目解压体积超限，疑似压缩炸弹")
        total_uncomp += info.file_size
        if total_uncomp > MAX_ZIP_TOTAL_UNCOMPRESSED:
            zf.close()
            raise ValueError("文档总解压体积超过 80MB 上限，疑似压缩炸弹")
        if info.compress_size > 0 and info.file_size > 10 * 1024 * 1024:
            ratio = info.file_size / float(info.compress_size)
            if ratio > 100.0:
                zf.close()
                raise ValueError(f"文档压缩比异常 ({ratio:.1f}x)，疑似压缩炸弹")
    return zf


def _decode_text_bytes(data: bytes) -> Tuple[str, str]:
    if not data:
        return "", "utf-8"
    for magic in EXEC_MAGICS:
        if data.startswith(magic):
            raise ValueError("文件内容为二进制可执行文件或归档格式，已拒绝作为文本读取")
    # Check null byte ratio (allow UTF-16 BOM)
    is_utf16 = data.startswith((b"\xff\xfe", b"\xfe\xff"))
    if not is_utf16:
        sample = data[:8192]
        nul_count = sample.count(b"\x00")
        if nul_count > max(4, len(sample) // 50):
            raise ValueError("文件包含大量二进制空字节，非纯文本内容")
    # Try strict UTF-8 / UTF-8-SIG first
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            pass
    if is_utf16:
        try:
            return data.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    # Common Chinese encoding fast path
    try:
        return data.decode("gb18030"), "gb18030"
    except UnicodeDecodeError:
        pass
    best = charset_from_bytes(data).best()
    if best is not None:
        return str(best), best.encoding or "detected"
    return data.decode("utf-8", errors="replace"), "utf-8-lossy"


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Any]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript"):
            self._skip += 1
        elif t in ("p", "br", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript") and self._skip > 0:
            self._skip -= 1
        elif t in ("p", "div", "tr", "h1", "h2", "h3", "h4", "h5", "h6"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip == 0 and data:
            self._parts.append(data)

    def get_text(self) -> str:
        raw = html.unescape("".join(self._parts))
        return re.sub(r"\n{3,}", "\n\n", raw).strip()


def _extract_pdf(data: bytes) -> Dict[str, Any]:
    if not data.lstrip()[:5].startswith(b"%PDF-"):
        raise ValueError("文件魔数校验失败：不是有效的 PDF 文档")
    from pypdf import PdfReader

    warnings: List[str] = []
    # Quick scan for active/risky PDF objects (informational + security check)
    raw_lower = data[: min(len(data), 4 * 1024 * 1024)].lower()
    if b"/javascript" in raw_lower or b"/js " in raw_lower or b"/js(" in raw_lower:
        warnings.append("检测到 PDF 内含 JavaScript 对象（已隔离解析，仅提取纯文本）")
    if b"/launch" in raw_lower:
        warnings.append("检测到 PDF 内含 /Launch 动作（已隔离解析，仅提取纯文本）")

    reader = PdfReader(io.BytesIO(data), strict=False)
    if reader.is_encrypted:
        try:
            res = reader.decrypt("")
            if not res:
                raise ValueError("PDF 已加密，无法免密读取")
        except Exception as e:
            raise ValueError(f"PDF 已加密，无法免密读取: {e}")

    total_pages = len(reader.pages)
    pages_to_read = min(total_pages, MAX_PDF_PAGES)
    parts: List[str] = []
    total_chars = 0
    truncated = total_pages > MAX_PDF_PAGES

    for idx in range(pages_to_read):
        try:
            page_text = reader.pages[idx].extract_text() or ""
        except Exception as e:
            page_text = f"[第 {idx + 1} 页文本提取异常: {e}]"
        page_text = page_text.strip()
        if page_text:
            block = f"--- 第 {idx + 1} 页 ---\n{page_text}"
            parts.append(block)
            total_chars += len(block)
            if total_chars >= MAX_OUTPUT_CHARS:
                truncated = True
                break

    combined = "\n\n".join(parts)
    clipped, was_clipped = _clip_text(combined, MAX_OUTPUT_CHARS)
    truncated = truncated or was_clipped

    avg_chars = (len(clipped) / pages_to_read) if pages_to_read > 0 else 0.0
    likely_scanned = total_pages > 0 and avg_chars < 40.0
    if likely_scanned:
        warnings.append("提取到的纯文本很少，可能是扫描件或图片版 PDF")

    return {
        "ok": True,
        "kind": "pdf",
        "pages": total_pages,
        "extracted_pages": pages_to_read,
        "likely_scanned": likely_scanned,
        "has_active_content": any("JavaScript" in w or "/Launch" in w for w in warnings),
        "warnings": warnings,
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_docx(data: bytes) -> Dict[str, Any]:
    zf = _validate_zip_bomb(data)
    zf.close()

    from docx import Document
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(io.BytesIO(data))
    parts: List[str] = []

    body = doc.element.body
    for child in body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            txt = p.text.strip()
            if txt:
                style_name = (p.style.name if p.style else "") or ""
                if style_name.startswith("Heading"):
                    parts.append(f"## {txt}")
                else:
                    parts.append(txt)
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows_out: List[str] = []
            for row in tbl.rows:
                cells = [re.sub(r"\s+", " ", c.text.strip()) for c in row.cells]
                if any(cells):
                    rows_out.append(" | ".join(cells))
            if rows_out:
                parts.append("\n".join(rows_out))

    clipped, truncated = _clip_text("\n\n".join(parts), MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "docx",
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_xlsx(data: bytes) -> Dict[str, Any]:
    zf = _validate_zip_bomb(data)
    zf.close()

    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    parts: List[str] = []
    truncated = False
    try:
        sheet_names = wb.sheetnames[:MAX_XLSX_SHEETS]
        if len(wb.sheetnames) > MAX_XLSX_SHEETS:
            truncated = True
        for sname in sheet_names:
            ws = wb[sname]
            rows_out: List[str] = [f"=== 工作表: {sname} ==="]
            row_count = 0
            for row in ws.iter_rows(values_only=True):
                row_count += 1
                if row_count > MAX_XLSX_ROWS_PER_SHEET:
                    rows_out.append(f"[...工作表 {sname} 超过 {MAX_XLSX_ROWS_PER_SHEET} 行，已截断...]")
                    truncated = True
                    break
                vals = ["" if v is None else re.sub(r"\s+", " ", str(v)).strip() for v in row[:MAX_XLSX_COLS_PER_ROW]]
                # Trim trailing empty cells
                while vals and not vals[-1]:
                    vals.pop()
                if vals:
                    rows_out.append("\t".join(vals))
            if len(rows_out) > 1:
                parts.append("\n".join(rows_out))
    finally:
        wb.close()

    clipped, was_clipped = _clip_text("\n\n".join(parts), MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "xlsx",
        "sheets": len(wb.sheetnames),
        "warnings": [],
        "truncated": truncated or was_clipped,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_pptx(data: bytes) -> Dict[str, Any]:
    zf = _validate_zip_bomb(data)
    zf.close()

    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    parts: List[str] = []
    for idx, slide in enumerate(prs.slides, 1):
        slide_lines: List[str] = [f"--- 第 {idx} 页幻灯片 ---"]
        for shape in slide.shapes:
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    t = p.text.strip()
                    if t:
                        slide_lines.append(t)
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [re.sub(r"\s+", " ", c.text.strip()) for c in row.cells]
                    if any(cells):
                        slide_lines.append(" | ".join(cells))
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes = slide.notes_slide.notes_text_frame.text.strip()
            if notes:
                slide_lines.append(f"[备注] {notes}")
        if len(slide_lines) > 1:
            parts.append("\n".join(slide_lines))

    clipped, truncated = _clip_text("\n\n".join(parts), MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "pptx",
        "slides": len(prs.slides),
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_odf_or_epub(data: bytes, ext: str) -> Dict[str, Any]:
    zf = _validate_zip_bomb(data)
    parts: List[str] = []
    try:
        if ext in (".odt", ".ods", ".odp"):
            if "content.xml" not in zf.namelist():
                raise ValueError("ODF 文档缺少 content.xml")
            raw_xml = zf.read("content.xml")
            root = SafeET.fromstring(raw_xml)
            for elem in root.iter():
                if elem.text and elem.text.strip():
                    parts.append(elem.text.strip())
        elif ext == ".epub":
            html_files = sorted(
                n for n in zf.namelist()
                if n.lower().endswith((".xhtml", ".html", ".htm"))
            )[:200]
            for name in html_files:
                raw = zf.read(name)
                txt, _ = _decode_text_bytes(raw)
                parser = _HTMLTextExtractor()
                parser.feed(txt)
                extracted = parser.get_text()
                if extracted:
                    parts.append(extracted)
    finally:
        zf.close()

    clipped, truncated = _clip_text("\n\n".join(parts), MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": ext.lstrip("."),
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_doc(data: bytes) -> Dict[str, Any]:
    # Some .doc files in the wild are actually .docx or .rtf renamed to .doc
    if data.startswith(b"PK\x03\x04"):
        return _extract_docx(data)
    if data.lstrip().startswith(b"{\\rtf"):
        return _extract_rtf(data)
    if not data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        raise ValueError("文件魔数校验失败：不是有效的 Word .doc 文档")

    with tempfile.NamedTemporaryFile(dir="/tmp", suffix=".doc", delete=True) as tf:
        tf.write(data)
        tf.flush()
        proc = subprocess.run(
            ["antiword", "-m", "UTF-8.txt", tf.name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
        )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"旧版 .doc 解析失败: {err or '未知错误'}")
    text = proc.stdout.decode("utf-8", errors="replace")
    clipped, truncated = _clip_text(text, MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "doc",
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_rtf(data: bytes) -> Dict[str, Any]:
    if not data.lstrip().startswith(b"{\\rtf"):
        raise ValueError("文件魔数校验失败：不是有效的 RTF 文档")
    raw, _ = _decode_text_bytes(data)
    # Lightweight RTF control-word stripper
    text = re.sub(r"\\'[0-9a-fA-F]{2}", "", raw)
    text = re.sub(r"\\par\b", "\n", text)
    text = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    clipped, truncated = _clip_text(text, MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "rtf",
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _extract_text(data: bytes, ext: str) -> Dict[str, Any]:
    text, encoding = _decode_text_bytes(data)
    if ext in (".html", ".htm"):
        parser = _HTMLTextExtractor()
        parser.feed(text)
        text = parser.get_text()
    clipped, truncated = _clip_text(text, MAX_OUTPUT_CHARS)
    return {
        "ok": True,
        "kind": "text",
        "encoding": encoding,
        "warnings": [],
        "truncated": truncated,
        "chars": len(clipped),
        "text": clipped,
    }


def _validate_image(data: bytes, ext: str) -> Dict[str, Any]:
    ok = False
    detected = ""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        ok, detected = True, "png"
    elif data.startswith(b"\xff\xd8\xff"):
        ok, detected = True, "jpeg"
    elif data.startswith((b"GIF87a", b"GIF89a")):
        ok, detected = True, "gif"
    elif len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        ok, detected = True, "webp"
    elif data.startswith(b"BM"):
        ok, detected = True, "bmp"
    if not ok:
        raise ValueError(f"图片魔数校验失败（声明扩展名 {ext}）")
    return {
        "ok": True,
        "kind": "image",
        "format": detected,
        "warnings": [],
        "truncated": False,
        "chars": 0,
        "text": "",
    }


_MP3_BITRATES_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MP3_BITRATES_V2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MP3_BITRATES_V1_L2 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384, 0)
_MP3_BITRATES_V1_L1 = (0, 32, 64, 96, 128, 160, 192, 224, 256, 320, 352, 384, 416, 448, 0, 0)
_MP3_BITRATES_V2_L1 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256, 0)
_MP3_SAMPLERATES = {
    3: (44100, 48000, 32000),  # MPEG 1
    2: (22050, 24000, 16000),  # MPEG 2
    0: (11025, 12000, 8000),   # MPEG 2.5
}
_ADTS_SAMPLERATES = (
    96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050, 16000, 12000, 11025, 8000, 7350
)


def _skip_id3v2(data: bytes) -> int:
    if len(data) < 10 or data[:3] != b"ID3":
        return 0
    if data[3] == 0xFF or data[4] == 0xFF:
        return 0
    b6, b7, b8, b9 = data[6], data[7], data[8], data[9]
    if (b6 | b7 | b8 | b9) & 0x80:
        return 0
    tag_size = (b6 << 21) | (b7 << 14) | (b8 << 7) | b9
    footer = 10 if (data[5] & 0x10) else 0
    return min(len(data), 10 + tag_size + footer)


def _parse_mp3_frame_header(data: bytes, pos: int) -> Tuple[int, int, int, int, int, int] | None:
    if pos + 4 > len(data):
        return None
    b0, b1, b2, b3 = data[pos], data[pos + 1], data[pos + 2], data[pos + 3]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return None
    ver = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    br_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    pad = (b2 >> 1) & 0x01
    ch_mode = (b3 >> 6) & 0x03
    if ver == 1 or layer == 0 or br_idx in (0, 15) or sr_idx == 3:
        return None
    sr = _MP3_SAMPLERATES[ver][sr_idx]
    if ver == 3:
        if layer == 1:
            kbps = _MP3_BITRATES_V1_L3[br_idx]
            spf = 1152
            fsize = (144000 * kbps) // sr + pad
        elif layer == 2:
            kbps = _MP3_BITRATES_V1_L2[br_idx]
            spf = 1152
            fsize = (144000 * kbps) // sr + pad
        else:
            kbps = _MP3_BITRATES_V1_L1[br_idx]
            spf = 384
            fsize = ((12000 * kbps) // sr + pad) * 4
    else:
        if layer == 1:
            kbps = _MP3_BITRATES_V2_L3[br_idx]
            spf = 576
            fsize = (72000 * kbps) // sr + pad
        elif layer == 2:
            kbps = _MP3_BITRATES_V2_L3[br_idx]
            spf = 1152
            fsize = (144000 * kbps) // sr + pad
        else:
            kbps = _MP3_BITRATES_V2_L1[br_idx]
            spf = 384
            fsize = ((12000 * kbps) // sr + pad) * 4
    if kbps <= 0 or fsize < 24:
        return None
    return ver, layer, kbps, sr, spf, fsize + (ch_mode * 0)


def _validate_mp3(data: bytes) -> Tuple[str, float | None]:
    has_id3 = data.startswith(b"ID3")
    start = _skip_id3v2(data) if has_id3 else 0
    scan_end = min(len(data) - 4, start + 16384)
    found_pos = -1
    found_hdr = None
    pos = start
    while pos <= scan_end:
        if data[pos] == 0xFF and (data[pos + 1] & 0xE0) == 0xE0:
            hdr = _parse_mp3_frame_header(data, pos)
            if hdr is not None:
                _, _, _, _, _, fsize = hdr
                nxt = pos + fsize
                if nxt + 4 <= len(data):
                    if _parse_mp3_frame_header(data, nxt) is not None:
                        found_pos = pos
                        found_hdr = hdr
                        break
                elif has_id3 or pos == start:
                    found_pos = pos
                    found_hdr = hdr
                    break
        pos += 1
    if found_hdr is None:
        raise ValueError("音频校验失败：未检测到有效的 MP3 帧头")

    ver, layer, kbps, sr, spf, fsize = found_hdr
    ch_mode = (data[found_pos + 3] >> 6) & 0x03
    duration: float | None = None

    # Check Xing / Info VBR header
    if layer == 1:
        if ver == 3:
            side_info = 17 if ch_mode == 3 else 32
        else:
            side_info = 9 if ch_mode == 3 else 17
        xing_off = found_pos + 4 + side_info
        if xing_off + 12 <= len(data) and data[xing_off : xing_off + 4] in (b"Xing", b"Info"):
            flags = int.from_bytes(data[xing_off + 4 : xing_off + 8], "big")
            if flags & 0x1:
                frames = int.from_bytes(data[xing_off + 8 : xing_off + 12], "big")
                if frames > 0:
                    duration = (frames * spf) / float(sr)
        elif found_pos + 36 + 18 <= len(data) and data[found_pos + 36 : found_pos + 40] == b"VBRI":
            frames = int.from_bytes(data[found_pos + 50 : found_pos + 54], "big")
            if frames > 0:
                duration = (frames * spf) / float(sr)

    if duration is None:
        audio_bytes = max(0, len(data) - found_pos)
        if len(data) >= 128 and data[-128:-125] == b"TAG":
            audio_bytes = max(0, audio_bytes - 128)
        if audio_bytes > 0 and kbps > 0:
            duration = (audio_bytes * 8.0) / (kbps * 1000.0)
    return "mp3", duration


def _validate_wav(data: bytes) -> Tuple[str, float | None]:
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("音频校验失败：不是有效的 WAV 文件")
    byte_rate = 0
    data_size = 0
    pos = 12
    chunks = 0
    while pos + 8 <= len(data) and chunks < 128:
        chunks += 1
        cid = data[pos : pos + 4]
        csize = int.from_bytes(data[pos + 4 : pos + 8], "little")
        payload_start = pos + 8
        if cid == b"fmt " and csize >= 16 and payload_start + 16 <= len(data):
            byte_rate = int.from_bytes(data[payload_start + 8 : payload_start + 12], "little")
        elif cid == b"data":
            data_size = csize
        step = csize + (csize & 1)
        if step < 0:
            break
        pos = payload_start + step
    if byte_rate <= 0:
        raise ValueError("音频校验失败：WAV 缺少有效的 fmt 头信息")
    duration = (data_size / float(byte_rate)) if data_size > 0 else None
    return "wav", duration


def _validate_flac(data: bytes) -> Tuple[str, float | None]:
    if len(data) < 42 or data[:4] != b"fLaC":
        raise ValueError("音频校验失败：不是有效的 FLAC 文件")
    block_type = data[4] & 0x7F
    block_len = int.from_bytes(data[5:8], "big")
    if block_type != 0 or block_len < 34 or 8 + 18 > len(data):
        raise ValueError("音频校验失败：FLAC 缺少 STREAMINFO 元数据块")
    raw_info = data[8 + 10 : 8 + 18]
    val = int.from_bytes(raw_info, "big")
    sample_rate = (val >> 44) & 0xFFFFF
    total_samples = val & 0xFFFFFFFFF
    if sample_rate <= 0:
        raise ValueError("音频校验失败：FLAC 采样率无效")
    duration = (total_samples / float(sample_rate)) if total_samples > 0 else None
    return "flac", duration


def _validate_ogg(data: bytes, ext: str) -> Tuple[str, float | None]:
    if len(data) < 36 or data[:4] != b"OggS":
        raise ValueError(f"音频校验失败：不是有效的 Ogg/Opus 文件（{ext}）")
    seg_count = data[26]
    body_start = 27 + seg_count
    if body_start + 8 > len(data):
        raise ValueError("音频校验失败：Ogg 头部不完整")
    header_payload = data[body_start : body_start + 64]
    sample_rate = 0
    pre_skip = 0
    detected = "ogg"
    if header_payload.startswith(b"OpusHead") and len(header_payload) >= 16:
        detected = "opus"
        sample_rate = 48000
        pre_skip = int.from_bytes(header_payload[10:12], "little")
    elif header_payload.startswith(b"\x01vorbis") and len(header_payload) >= 16:
        detected = "ogg"
        sample_rate = int.from_bytes(header_payload[12:16], "little")
    elif header_payload.startswith(b"\x7fFLAC"):
        detected = "ogg"
    else:
        raise ValueError("音频校验失败：Ogg 容器内不是受支持的 Vorbis/Opus/FLAC 音频流")

    duration: float | None = None
    if sample_rate > 0:
        tail_start = max(0, len(data) - 65536)
        last_page = data.rfind(b"OggS", tail_start)
        if last_page >= 0 and last_page + 14 <= len(data):
            granule = int.from_bytes(data[last_page + 6 : last_page + 14], "little", signed=True)
            if granule > pre_skip:
                duration = (granule - pre_skip) / float(sample_rate)
    return detected, duration


def _parse_mvhd_duration(data: bytes, start: int, end: int, depth: int = 0) -> float | None:
    if depth > 4:
        return None
    pos = start
    boxes = 0
    while pos + 8 <= end and boxes < 256:
        boxes += 1
        size = int.from_bytes(data[pos : pos + 4], "big")
        btype = data[pos + 4 : pos + 8]
        hdr_len = 8
        if size == 1:
            if pos + 16 > end:
                break
            size = int.from_bytes(data[pos + 8 : pos + 16], "big")
            hdr_len = 16
        elif size == 0:
            size = end - pos
        if size < hdr_len or pos + size > end:
            break
        body_start = pos + hdr_len
        body_end = pos + size
        if btype == b"mvhd" and body_start + 20 <= body_end:
            version = data[body_start]
            if version == 0 and body_start + 20 <= body_end:
                timescale = int.from_bytes(data[body_start + 12 : body_start + 16], "big")
                dur = int.from_bytes(data[body_start + 16 : body_start + 20], "big")
                if timescale > 0 and dur > 0:
                    return dur / float(timescale)
            elif version == 1 and body_start + 32 <= body_end:
                timescale = int.from_bytes(data[body_start + 20 : body_start + 24], "big")
                dur = int.from_bytes(data[body_start + 24 : body_start + 32], "big")
                if timescale > 0 and dur > 0:
                    return dur / float(timescale)
        elif btype == b"moov":
            found = _parse_mvhd_duration(data, body_start, body_end, depth + 1)
            if found is not None:
                return found
        pos = body_end
    return None


def _validate_m4a(data: bytes) -> Tuple[str, float | None]:
    if len(data) < 16 or data[4:8] != b"ftyp":
        raise ValueError("音频校验失败：不是有效的 M4A/MP4 音频容器")
    duration = _parse_mvhd_duration(data, 0, len(data))
    return "m4a", duration


def _validate_aac(data: bytes) -> Tuple[str, float | None]:
    start = _skip_id3v2(data) if data.startswith(b"ID3") else 0
    if start + 7 > len(data):
        raise ValueError("音频校验失败：AAC 文件过短")
    if data[start : start + 4] == b"ADIF":
        return "aac", None
    if data[start] != 0xFF or (data[start + 1] & 0xF6) != 0xF0:
        raise ValueError("音频校验失败：不是有效的 AAC (ADTS/ADIF) 音频流")
    sr_idx = (data[start + 2] >> 2) & 0x0F
    if sr_idx >= len(_ADTS_SAMPLERATES):
        raise ValueError("音频校验失败：AAC 采样率索引无效")
    sr = _ADTS_SAMPLERATES[sr_idx]
    pos = start
    frames = 0
    while pos + 7 <= len(data) and frames < 200000:
        if data[pos] != 0xFF or (data[pos + 1] & 0xF6) != 0xF0:
            break
        flen = (
            ((data[pos + 3] & 0x03) << 11)
            | (data[pos + 4] << 3)
            | ((data[pos + 5] >> 5) & 0x07)
        )
        if flen < 7 or pos + flen > len(data):
            break
        frames += 1
        pos += flen
    if frames == 0:
        raise ValueError("音频校验失败：未解析到完整的 AAC 帧")
    duration = (frames * 1024.0) / float(sr)
    return "aac", duration


def _validate_audio(data: bytes, ext: str) -> Dict[str, Any]:
    for magic in EXEC_MAGICS:
        if data.startswith(magic):
            raise ValueError("文件头为可执行程序或压缩归档，已拒绝作为音频读取")
    head_stripped = data[:64].lstrip().lower()
    if head_stripped.startswith((b"%pdf-", b"pk\x03\x04", b"pk\x05\x06", b"<!doctype", b"<html", b"<script")):
        raise ValueError("文件头与音频格式不符，已拒绝读取")

    if ext == ".mp3":
        detected, duration = _validate_mp3(data)
    elif ext == ".wav":
        detected, duration = _validate_wav(data)
    elif ext == ".flac":
        detected, duration = _validate_flac(data)
    elif ext in (".ogg", ".opus"):
        detected, duration = _validate_ogg(data, ext)
    elif ext == ".m4a":
        detected, duration = _validate_m4a(data)
    elif ext == ".aac":
        detected, duration = _validate_aac(data)
    else:
        raise ValueError(f"不支持的音频格式: {ext}")

    if duration is not None and duration > MAX_AUDIO_DURATION_SECS:
        mins = int(MAX_AUDIO_DURATION_SECS // 60)
        raise ValueError(
            f"音频时长约 {duration / 60.0:.1f} 分钟，超过单次安全收听上限（{mins} 分钟）"
        )

    return {
        "ok": True,
        "kind": "audio",
        "format": detected,
        "duration_secs": round(duration, 1) if duration is not None else None,
        "warnings": [],
        "truncated": False,
        "chars": 0,
        "text": "",
    }


def main() -> int:
    p = argparse.ArgumentParser(description="Sandboxed document extractor")
    p.add_argument("--ext", required=True, help="Lowercase extension including dot, e.g. .pdf")
    p.add_argument("--name", default="document", help="Display filename (for logs only)")
    args = p.parse_args()

    ext = (args.ext or "").strip().lower()
    if ext and not ext.startswith("."):
        ext = "." + ext

    try:
        data = _read_stdin_bounded(MAX_INPUT_BYTES)
        if not data:
            raise ValueError("文件内容为空")

        if ext == ".pdf":
            result = _extract_pdf(data)
        elif ext == ".docx":
            result = _extract_docx(data)
        elif ext == ".xlsx":
            result = _extract_xlsx(data)
        elif ext == ".pptx":
            result = _extract_pptx(data)
        elif ext == ".doc":
            result = _extract_doc(data)
        elif ext == ".rtf":
            result = _extract_rtf(data)
        elif ext in (".odt", ".ods", ".odp", ".epub"):
            result = _extract_odf_or_epub(data, ext)
        elif ext in TEXT_EXTS:
            result = _extract_text(data, ext)
        elif ext in IMAGE_EXTS:
            result = _validate_image(data, ext)
        elif ext in AUDIO_EXTS:
            result = _validate_audio(data, ext)
        else:
            raise ValueError(f"不支持的文件格式: {ext or '(无扩展名)'}")

        sys.stdout.write(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as e:
        sys.stdout.write(json.dumps({"ok": False, "error": str(e)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
