#!/usr/bin/env python3
"""Cross-platform animated image & video contact-sheet extractor for Madoka.

Works on Linux, macOS, and Windows using Pillow and/or ffmpeg/ffprobe, matching
the exact JSON output schemas of extract_anim_frames.swift & extract_video_frames.swift.

Usage:
  extract_media_frames.py anim  <input_image> <output_png> [max_frames]
  extract_media_frames.py video <input_video> <output_png> [max_frames]
  extract_media_frames.py --self-test
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def pick_indices(total: int, max_frames: int) -> List[int]:
    if total <= 0:
        return []
    n = min(total, max(1, max_frames))
    if n == 1:
        return [0]
    if n == total:
        return list(range(total))
    out: List[int] = []
    for i in range(n):
        idx = int(round(i * (total - 1) / (n - 1)))
        if not out or out[-1] != idx:
            out.append(idx)
    return out


def compute_sample_times(duration: float, max_frames: int) -> List[float]:
    if duration <= 0.05:
        return [0.0]
    if duration < 1.5:
        target = min(max_frames, 4)
    elif duration < 4.0:
        target = min(max_frames, 6)
    else:
        target = max_frames
    n = max(1, target)
    if n == 1:
        return [duration * 0.5]
    start = duration * 0.03
    end = duration * 0.97
    span = max(0.0, end - start)
    return [start + span * i / (n - 1) for i in range(n)]


def format_timestamp(secs: float) -> str:
    clamped = max(0.0, secs)
    total_tenths = int(round(clamped * 10.0))
    mins = total_tenths // 600
    rem = total_tenths % 600
    whole = rem // 10
    tenths = rem % 10
    return f"{mins:02d}:{whole:02d}.{tenths}"


def _compose_grid_pillow(
    frames: List[Tuple[str, Any]],
    output_path: str,
    max_cell_edge: int = 380,
) -> bool:
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except ImportError:
        return False

    if not frames:
        return False

    n = len(frames)
    cols = n if n <= 3 else (2 if n <= 4 else 3)
    rows = int(math.ceil(n / cols))

    first_w, first_h = frames[0][1].size
    scale = min(1.0, max_cell_edge / max(first_w, first_h, 1))
    cell_w = max(120, int(round(first_w * scale)))
    cell_h = max(120, int(round(first_h * scale)))
    gap = 8
    pad = 8

    total_w = pad * 2 + cols * cell_w + (cols - 1) * gap
    total_h = pad * 2 + rows * cell_h + (rows - 1) * gap

    canvas = Image.new("RGB", (total_w, total_h), (245, 245, 247))
    draw = ImageDraw.Draw(canvas, "RGBA")

    for i, (label, img) in enumerate(frames):
        r = i // cols
        c = i % cols
        x0 = pad + c * (cell_w + gap)
        y0 = pad + r * (cell_h + gap)
        draw.rectangle([x0, y0, x0 + cell_w, y0 + cell_h], fill=(255, 255, 255, 255))

        rgba = img.convert("RGBA")
        iw, ih = rgba.size
        fit = min(cell_w / max(iw, 1), cell_h / max(ih, 1))
        dw = max(1, int(round(iw * fit)))
        dh = max(1, int(round(ih * fit)))
        resized = rgba.resize((dw, dh), Image.Resampling.LANCZOS if hasattr(Image, "Resampling") else Image.LANCZOS)
        dx = x0 + (cell_w - dw) // 2
        dy = y0 + (cell_h - dh) // 2
        canvas.paste(resized, (dx, dy), resized)

        if label:
            bx = x0 + 6
            by = y0 + 6
            bbox = draw.textbbox((bx + 5, by + 3), label)
            draw.rounded_rectangle(
                [bx, by, bbox[2] + 5, bbox[3] + 3],
                radius=4,
                fill=(22, 22, 26, 195),
            )
            draw.text((bx + 5, by + 3), label, fill=(255, 255, 255, 255))

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="PNG")
    return os.path.isfile(output_path) and os.path.getsize(output_path) > 0


def extract_anim(input_path: str, output_path: str, max_frames: int = 6) -> Dict[str, Any]:
    if not os.path.isfile(input_path):
        return {"animated": False, "frame_count": 0, "sampled_indices": [], "grid_path": None}

    # Path 1: Pillow (handles GIF / WebP / APNG cleanly across all OSes)
    try:
        from PIL import Image  # type: ignore

        with Image.open(input_path) as im:
            n_frames = int(getattr(im, "n_frames", 1) or 1)
            if n_frames <= 1:
                return {"animated": False, "frame_count": n_frames, "sampled_indices": [], "grid_path": None}
            indices = pick_indices(n_frames, max_frames)
            frames = []
            for idx in indices:
                try:
                    im.seek(idx)
                    frames.append((f"#{idx + 1}/{n_frames}", im.convert("RGBA").copy()))
                except EOFError:
                    break
            if len(frames) <= 1:
                return {"animated": False, "frame_count": n_frames, "sampled_indices": [], "grid_path": None}
            if _compose_grid_pillow(frames, output_path):
                return {
                    "animated": True,
                    "frame_count": n_frames,
                    "sampled_indices": [idx for idx in indices[: len(frames)]],
                    "grid_path": output_path,
                }
    except Exception:
        pass

    # Path 2: ffmpeg fallback if Pillow is unavailable
    ff_bin = shutil.which("ffmpeg")
    fp_bin = shutil.which("ffprobe")
    if ff_bin and fp_bin:
        try:
            probe = subprocess.run(
                [
                    fp_bin,
                    "-v",
                    "error",
                    "-count_frames",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=nb_read_frames",
                    "-of",
                    "default=nokey=1:noprint_wrappers=1",
                    input_path,
                ],
                capture_output=True,
                text=True,
                timeout=8.0,
            )
            total = int((probe.stdout or "0").strip() or "0")
            if total <= 1:
                return {"animated": False, "frame_count": total, "sampled_indices": [], "grid_path": None}
            indices = pick_indices(total, max_frames)
            n = len(indices)
            cols = n if n <= 3 else (2 if n <= 4 else 3)
            rows = int(math.ceil(n / cols))
            expr = "+".join(f"eq(n\\,{idx})" for idx in indices)
            vf = f"select='{expr}',scale=380:380:force_original_aspect_ratio=decrease,tile={cols}x{rows}:padding=8:margin=8:color=0xf5f5f7"
            res = subprocess.run(
                [ff_bin, "-y", "-loglevel", "error", "-i", input_path, "-vf", vf, "-vsync", "vfr", "-frames:v", "1", output_path],
                capture_output=True,
                text=True,
                timeout=12.0,
            )
            if res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0:
                return {
                    "animated": True,
                    "frame_count": total,
                    "sampled_indices": indices,
                    "grid_path": output_path,
                }
        except Exception:
            pass

    return {"animated": False, "frame_count": 0, "sampled_indices": [], "grid_path": None}


def _probe_video(ffprobe_bin: str, video_path: str) -> Optional[Tuple[float, int, int]]:
    res = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height,duration:format=duration",
            "-of",
            "json",
            video_path,
        ],
        capture_output=True,
        text=True,
        timeout=10.0,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return None
    data = json.loads(res.stdout)
    streams = data.get("streams") or []
    if not streams:
        return None
    st = streams[0]
    width = int(st.get("width") or 0)
    height = int(st.get("height") or 0)
    dur_raw = st.get("duration") or (data.get("format") or {}).get("duration") or 0
    try:
        duration = float(dur_raw)
    except (TypeError, ValueError):
        duration = 0.0
    if not math.isfinite(duration) or duration < 0:
        duration = 0.0
    return duration, width, height


def _probe_has_audio(ffprobe_bin: str, video_path: str) -> bool:
    try:
        res = subprocess.run(
            [
                ffprobe_bin,
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "default=nokey=1:noprint_wrappers=1",
                video_path,
            ],
            capture_output=True,
            text=True,
            timeout=8.0,
        )
        return res.returncode == 0 and bool((res.stdout or "").strip())
    except Exception:
        return False


def _extract_video_audio_ffmpeg(
    ff_bin: str,
    fp_bin: str,
    video_path: str,
    duration: float,
    audio_out: Optional[str],
    max_audio_secs: float,
    max_audio_bytes: int,
) -> Dict[str, Any]:
    has_audio = _probe_has_audio(fp_bin, video_path)
    out: Dict[str, Any] = {
        "has_audio": has_audio,
        "audio_path": None,
        "audio_duration_secs": None,
        "audio_bytes": None,
        "audio_skipped_reason": None,
    }
    if not has_audio or not audio_out:
        return out
    if max_audio_secs > 0 and duration > max_audio_secs:
        out["audio_skipped_reason"] = "duration_exceeded"
        return out
    try:
        Path(audio_out).parent.mkdir(parents=True, exist_ok=True)
        if os.path.exists(audio_out):
            os.unlink(audio_out)
        cmd = [
            ff_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            video_path,
            "-vn",
            "-map",
            "0:a:0",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-movflags",
            "+faststart",
            audio_out,
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=25.0)
        if res.returncode != 0 or not os.path.isfile(audio_out):
            if os.path.exists(audio_out):
                os.unlink(audio_out)
            out["audio_skipped_reason"] = "export_failed"
            return out
        fsize = os.path.getsize(audio_out)
        if fsize <= 0:
            os.unlink(audio_out)
            out["audio_skipped_reason"] = "empty_audio"
            return out
        if max_audio_bytes > 0 and fsize > max_audio_bytes:
            os.unlink(audio_out)
            out["audio_skipped_reason"] = "size_exceeded"
            return out
        out["audio_path"] = audio_out
        out["audio_duration_secs"] = round(duration, 2) if duration > 0 else None
        out["audio_bytes"] = fsize
        return out
    except subprocess.TimeoutExpired:
        try:
            if os.path.exists(audio_out):
                os.unlink(audio_out)
        except OSError:
            pass
        out["audio_skipped_reason"] = "export_timeout"
        return out
    except Exception:
        try:
            if os.path.exists(audio_out):
                os.unlink(audio_out)
        except OSError:
            pass
        out["audio_skipped_reason"] = "export_failed"
        return out


def extract_video(
    input_path: str,
    output_path: str,
    max_frames: int = 9,
    audio_out: Optional[str] = None,
    max_audio_secs: float = 600.0,
    max_audio_bytes: int = 20 * 1024 * 1024,
) -> Dict[str, Any]:
    def err_payload(msg: str) -> Dict[str, Any]:
        return {
            "ok": False,
            "duration_secs": 0.0,
            "width": 0,
            "height": 0,
            "sampled_frames": 0,
            "timestamps": [],
            "grid_path": None,
            "has_audio": False,
            "audio_path": None,
            "audio_duration_secs": None,
            "audio_bytes": None,
            "audio_skipped_reason": None,
            "error": msg,
        }

    if not os.path.isfile(input_path):
        return err_payload("Input video does not exist")

    ff_bin = shutil.which("ffmpeg")
    fp_bin = shutil.which("ffprobe")
    if not ff_bin or not fp_bin:
        return err_payload("ffmpeg/ffprobe not found in PATH")

    max_frames = max(1, min(12, int(max_frames)))
    probed = _probe_video(fp_bin, input_path)
    if probed is None:
        return err_payload("No video track found or ffprobe failed")
    duration, width, height = probed
    effective_dur = min(duration, 1800.0)
    sample_times = compute_sample_times(effective_dur, max_frames)

    with tempfile.TemporaryDirectory(prefix="madoka-vframes-") as tmpdir:
        extracted: List[Tuple[float, str]] = []
        for idx, t in enumerate(sample_times):
            frame_file = os.path.join(tmpdir, f"f_{idx:02d}.png")
            res = subprocess.run(
                [
                    ff_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-ss",
                    f"{t:.3f}",
                    "-i",
                    input_path,
                    "-frames:v",
                    "1",
                    "-vf",
                    "scale='min(640,iw)':'min(640,ih)':force_original_aspect_ratio=decrease",
                    frame_file,
                ],
                capture_output=True,
                text=True,
                timeout=12.0,
            )
            if res.returncode == 0 and os.path.isfile(frame_file) and os.path.getsize(frame_file) > 0:
                extracted.append((t, frame_file))

        if not extracted:
            return err_payload("Failed to extract any video frames")

        # Try Pillow first for crisp timestamp badges
        composed = False
        try:
            from PIL import Image  # type: ignore

            pil_frames = []
            for t, fp in extracted:
                with Image.open(fp) as im:
                    pil_frames.append((format_timestamp(t), im.convert("RGBA").copy()))
            composed = _compose_grid_pillow(pil_frames, output_path, max_cell_edge=420)
        except Exception:
            composed = False

        # Fallback: stitch with ffmpeg tile filter when Pillow is absent
        if not composed:
            n = len(extracted)
            cols = n if n <= 3 else (2 if n <= 4 else 3)
            rows = int(math.ceil(n / cols))
            seq_dir = os.path.join(tmpdir, "seq")
            os.makedirs(seq_dir, exist_ok=True)
            for idx, (_, fp) in enumerate(extracted):
                shutil.copy2(fp, os.path.join(seq_dir, f"img_{idx:02d}.png"))
            vf = f"scale=420:420:force_original_aspect_ratio=decrease,pad=420:420:(ow-iw)/2:(oh-ih)/2:color=0xffffff,tile={cols}x{rows}:padding=8:margin=8:color=0xf5f5f7"
            res = subprocess.run(
                [
                    ff_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-framerate",
                    "1",
                    "-i",
                    os.path.join(seq_dir, "img_%02d.png"),
                    "-vf",
                    vf,
                    "-frames:v",
                    "1",
                    output_path,
                ],
                capture_output=True,
                text=True,
                timeout=12.0,
            )
            composed = res.returncode == 0 and os.path.isfile(output_path) and os.path.getsize(output_path) > 0

        if not composed:
            return err_payload("Failed to stitch video contact sheet")

        audio_info = _extract_video_audio_ffmpeg(
            ff_bin,
            fp_bin,
            input_path,
            duration,
            audio_out=audio_out,
            max_audio_secs=max_audio_secs,
            max_audio_bytes=max_audio_bytes,
        )

        return {
            "ok": True,
            "duration_secs": round(duration, 2),
            "width": width,
            "height": height,
            "sampled_frames": len(extracted),
            "timestamps": [round(t, 2) for t, _ in extracted],
            "grid_path": output_path,
            "has_audio": audio_info["has_audio"],
            "audio_path": audio_info["audio_path"],
            "audio_duration_secs": audio_info["audio_duration_secs"],
            "audio_bytes": audio_info["audio_bytes"],
            "audio_skipped_reason": audio_info["audio_skipped_reason"],
            "error": None,
        }


def run_self_test() -> int:
    assert pick_indices(10, 4) == [0, 3, 6, 9]
    assert pick_indices(3, 6) == [0, 1, 2]
    assert format_timestamp(65.44) == "01:05.4"
    times = compute_sample_times(10.0, 5)
    assert len(times) == 5 and times[0] < times[-1]

    # End-to-end GIF test if Pillow is available
    try:
        from PIL import Image  # type: ignore

        with tempfile.TemporaryDirectory(prefix="madoka-media-test-") as td:
            gif_path = os.path.join(td, "anim.gif")
            out_png = os.path.join(td, "grid.png")
            colors = [(240, 80, 80), (80, 200, 120), (80, 120, 240), (240, 200, 80)]
            imgs = [Image.new("RGB", (64, 64), c) for c in colors]
            imgs[0].save(gif_path, save_all=True, append_images=imgs[1:], duration=100, loop=0)
            info = extract_anim(gif_path, out_png, max_frames=4)
            assert info["animated"] is True
            assert info["frame_count"] == 4
            assert info["grid_path"] == out_png and os.path.isfile(out_png)
    except ImportError:
        pass

    print("EXTRACT_MEDIA_FRAMES_SELF_TEST_PASS")
    return 0


def main() -> int:
    if len(sys.argv) >= 2 and sys.argv[1] == "--self-test":
        return run_self_test()
    if len(sys.argv) < 4 or sys.argv[1] not in ("anim", "video"):
        sys.stderr.write(
            "Usage: extract_media_frames.py <anim|video> <input> <output_png> [max_frames]\n"
        )
        return 2

    mode = sys.argv[1]
    inp = sys.argv[2]
    out = sys.argv[3]
    if mode == "anim":
        max_f = int(sys.argv[4]) if len(sys.argv) >= 5 else 6
        payload = extract_anim(inp, out, max_f)
        print(json.dumps(payload, ensure_ascii=False))
        return 0
    max_f = 9
    audio_out: Optional[str] = None
    max_audio_secs = 600.0
    max_audio_bytes = 20 * 1024 * 1024
    idx = 4
    if idx < len(sys.argv) and not sys.argv[idx].startswith("--"):
        max_f = int(sys.argv[idx])
        idx += 1
    while idx < len(sys.argv):
        flag = sys.argv[idx]
        if flag == "--audio-out" and idx + 1 < len(sys.argv):
            audio_out = sys.argv[idx + 1]
            idx += 2
        elif flag == "--max-audio-secs" and idx + 1 < len(sys.argv):
            max_audio_secs = max(0.0, float(sys.argv[idx + 1]))
            idx += 2
        elif flag == "--max-audio-bytes" and idx + 1 < len(sys.argv):
            max_audio_bytes = max(0, int(sys.argv[idx + 1]))
            idx += 2
        else:
            idx += 1
    payload = extract_video(
        inp,
        out,
        max_f,
        audio_out=audio_out,
        max_audio_secs=max_audio_secs,
        max_audio_bytes=max_audio_bytes,
    )
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
