#!/usr/bin/env python3
"""Manage Madoka's annotated sticker/meme library and sync compact catalog to memory/stickers.md."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List

_MADOKA_HOME = Path(os.environ.get("MADOKA_HOME", str(Path.home() / ".madoka")))
DEFAULT_STICKERS_DIR = Path(
    os.environ.get("MADOKA_STICKERS_DIR", str(_MADOKA_HOME / "stickers"))
)
DEFAULT_CATALOG_PATH = Path(
    os.environ.get(
        "MADOKA_STICKERS_CATALOG",
        str(_MADOKA_HOME / "memory" / "stickers.md"),
    )
)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
ALLOWED_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}


def manifest_path(stickers_dir: Path) -> Path:
    return stickers_dir / "manifest.json"


def load_manifest(stickers_dir: Path) -> Dict[str, Any]:
    mp = manifest_path(stickers_dir)
    if not mp.exists():
        return {"version": 1, "stickers": []}
    with mp.open("r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("stickers"), list):
        raise ValueError(f"Invalid manifest structure: {mp}")
    return data


def save_manifest(stickers_dir: Path, data: Dict[str, Any]) -> None:
    stickers_dir.mkdir(parents=True, exist_ok=True)
    mp = manifest_path(stickers_dir)
    tmp = mp.with_suffix(".json.tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    tmp.replace(mp)


def render_catalog_md(data: Dict[str, Any]) -> str:
    stickers: List[Dict[str, Any]] = data.get("stickers", [])
    lines = [
        "# 表情包目录（发送语法：[sticker:ID]）",
        "保持低频克制：大多数回复只发纯文字即可，只有在情绪特别契合、接梗或需要一点画面感时才偶尔挑一张用 `[sticker:ID]` 单独作为一个气泡发（配合 `[[split]]`），不要连续几轮都发。",
        "",
    ]
    for item in stickers:
        sid = str(item.get("id", "")).strip()
        emotions = [str(e).strip() for e in (item.get("emotions") or []) if str(e).strip()]
        caption = str(item.get("caption", "")).strip()
        scene = str(item.get("scene", "")).strip()
        emo_str = "/".join(emotions) if emotions else "通用"
        desc = caption
        if scene:
            desc = f"{caption}（适用：{scene}）" if caption else f"适用：{scene}"
        lines.append(f"- `{sid}`（{emo_str}）：{desc}")
    lines.append("")
    return "\n".join(lines)


def sync_catalog(stickers_dir: Path, catalog_path: Path) -> int:
    data = load_manifest(stickers_dir)
    md = render_catalog_md(data)
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = catalog_path.with_suffix(".md.tmp")
    tmp.write_text(md, encoding="utf-8")
    tmp.replace(catalog_path)
    return len(data.get("stickers", []))


def normalize_image(src: Path, dst: Path, max_dim: int) -> None:
    ext = src.suffix.lower()
    if ext == ".gif":
        shutil.copy2(src, dst)
        return
    if max_dim > 0:
        # 1) macOS native sips (zero extra dependencies)
        if shutil.which("sips"):
            fmt = "jpeg" if ext in (".jpg", ".jpeg") else "png"
            cmd = [
                "sips",
                "-Z",
                str(max_dim),
                "--setProperty",
                "format",
                fmt,
                str(src),
                "--out",
                str(dst),
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                return
        # 2) Cross-platform Pillow
        try:
            from PIL import Image  # type: ignore

            with Image.open(src) as img:
                img.thumbnail((max_dim, max_dim))
                if dst.suffix.lower() in (".jpg", ".jpeg") and img.mode not in ("RGB", "L"):
                    img = img.convert("RGB")
                img.save(dst)
                if dst.exists() and dst.stat().st_size > 0:
                    return
        except Exception:
            pass
        # 3) Cross-platform ImageMagick
        im_bin = shutil.which("magick") or shutil.which("convert")
        if im_bin:
            cmd = [im_bin, str(src), "-resize", f"{max_dim}x{max_dim}>", str(dst)]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                return
        # 4) Cross-platform ffmpeg
        ff_bin = shutil.which("ffmpeg")
        if ff_bin:
            vf = f"scale='min({max_dim},iw)':'min({max_dim},ih)':force_original_aspect_ratio=decrease"
            cmd = [ff_bin, "-y", "-loglevel", "error", "-i", str(src), "-vf", vf, "-frames:v", "1", str(dst)]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                return
    shutil.copy2(src, dst)


def cmd_add(args: argparse.Namespace) -> None:
    sid = args.id.strip().lower()
    if not ID_RE.match(sid):
        raise SystemExit(f"Invalid sticker id {sid!r}: must match {ID_RE.pattern}")
    src = Path(args.image).expanduser().resolve()
    if not src.is_file():
        raise SystemExit(f"Image not found: {src}")
    ext = src.suffix.lower()
    if ext not in ALLOWED_EXTS:
        raise SystemExit(f"Unsupported image extension {ext!r}; allowed: {sorted(ALLOWED_EXTS)}")

    out_ext = ".gif" if ext == ".gif" else (".jpg" if ext in (".jpg", ".jpeg") else ".png")
    filename = f"{sid}{out_ext}"
    stickers_dir = Path(args.dir)
    stickers_dir.mkdir(parents=True, exist_ok=True)
    dst = stickers_dir / filename

    normalize_image(src, dst, args.resize)

    emotions = [
        e.strip()
        for e in re.split(r"[,，/|、]+", args.emotions or "")
        if e.strip()
    ]
    entry = {
        "id": sid,
        "file": filename,
        "emotions": emotions,
        "scene": (args.scene or "").strip(),
        "caption": (args.caption or "").strip(),
        "source": (args.source or "curated").strip(),
    }

    data = load_manifest(stickers_dir)
    stickers = [s for s in data.get("stickers", []) if str(s.get("id", "")).lower() != sid]
    stickers.append(entry)
    data["stickers"] = stickers
    save_manifest(stickers_dir, data)
    count = sync_catalog(stickers_dir, Path(args.catalog))
    size_kb = dst.stat().st_size / 1024.0
    print(f"Added sticker '{sid}' -> {dst} ({size_kb:.1f} KB); catalog synced ({count} total).")


def cmd_remove(args: argparse.Namespace) -> None:
    sid = args.id.strip().lower()
    stickers_dir = Path(args.dir)
    data = load_manifest(stickers_dir)
    kept = []
    removed = None
    for s in data.get("stickers", []):
        if str(s.get("id", "")).lower() == sid:
            removed = s
        else:
            kept.append(s)
    if removed is None:
        raise SystemExit(f"Sticker not found: {sid}")
    data["stickers"] = kept
    save_manifest(stickers_dir, data)
    f = stickers_dir / str(removed.get("file", ""))
    if f.is_file() and f.parent.resolve() == stickers_dir.resolve():
        f.unlink()
    count = sync_catalog(stickers_dir, Path(args.catalog))
    print(f"Removed sticker '{sid}'; catalog synced ({count} total).")


def cmd_list(args: argparse.Namespace) -> None:
    stickers_dir = Path(args.dir)
    data = load_manifest(stickers_dir)
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    stickers = data.get("stickers", [])
    if not stickers:
        print("(no stickers registered)")
        return
    for s in stickers:
        fp = stickers_dir / str(s.get("file", ""))
        size_kb = fp.stat().st_size / 1024.0 if fp.is_file() else -1.0
        emos = "/".join(s.get("emotions") or [])
        print(f"- {s['id']} ({s['file']}, {size_kb:.1f} KB) [{emos}] {s.get('caption', '')}")


def cmd_sync(args: argparse.Namespace) -> None:
    count = sync_catalog(Path(args.dir), Path(args.catalog))
    print(f"Synced {count} stickers to {args.catalog}")


def cmd_validate(args: argparse.Namespace) -> None:
    stickers_dir = Path(args.dir)
    data = load_manifest(stickers_dir)
    seen = set()
    errors = []
    for s in data.get("stickers", []):
        sid = str(s.get("id", "")).strip()
        fname = str(s.get("file", "")).strip()
        if not ID_RE.match(sid):
            errors.append(f"invalid id: {sid!r}")
        if sid in seen:
            errors.append(f"duplicate id: {sid!r}")
        seen.add(sid)
        if "/" in fname or "\\" in fname or ".." in fname:
            errors.append(f"unsafe filename for {sid}: {fname!r}")
            continue
        fp = stickers_dir / fname
        if not fp.is_file():
            errors.append(f"missing file for {sid}: {fp}")
        elif fp.stat().st_size > 5 * 1024 * 1024:
            errors.append(f"file too large (>5MB) for {sid}: {fp}")
    if errors:
        for e in errors:
            sys.stderr.write(f"ERROR: {e}\n")
        sys.exit(1)
    print(f"OK: {len(seen)} stickers validated in {stickers_dir}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Manage Madoka's annotated sticker library")
    p.add_argument("--dir", default=str(DEFAULT_STICKERS_DIR))
    p.add_argument("--catalog", default=str(DEFAULT_CATALOG_PATH))
    sub = p.add_subparsers(dest="cmd", required=True)

    pa = sub.add_parser("add", help="Add or update a sticker with annotations")
    pa.add_argument("id", help="Sticker ID ([a-z0-9_-]+)")
    pa.add_argument("image", help="Source image path (png/jpg/gif/webp)")
    pa.add_argument("--emotions", required=True, help="Comma-separated emotion tags")
    pa.add_argument("--scene", default="", help="When to use this sticker")
    pa.add_argument("--caption", required=True, help="Concise visual description of the sticker")
    pa.add_argument("--source", default="curated", help="Origin/source note")
    pa.add_argument("--resize", type=int, default=360, help="Max width/height for static images (0 to skip)")
    pa.set_defaults(func=cmd_add)

    pr = sub.add_parser("remove", help="Remove a sticker by ID")
    pr.add_argument("id")
    pr.set_defaults(func=cmd_remove)

    pl = sub.add_parser("list", help="List all stickers")
    pl.add_argument("--json", action="store_true")
    pl.set_defaults(func=cmd_list)

    ps = sub.add_parser("sync", help="Regenerate memory/stickers.md from manifest.json")
    ps.set_defaults(func=cmd_sync)

    pv = sub.add_parser("validate", help="Validate manifest and image files")
    pv.set_defaults(func=cmd_validate)

    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
