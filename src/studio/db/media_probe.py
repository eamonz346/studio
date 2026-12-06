"""本地媒体文件元数据探测工具（SHA256、Pillow 图像探测、FFprobe 音视频探针）。

核心功能与职责：
- 计算文件 SHA256 指纹用于素材去重，并将宽高像素化简为标准纵横比字符串
- 解析图片尺寸及音视频流毫秒时长、分辨率、分数帧率与总帧数元数据

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import shutil
import subprocess
from pathlib import Path

from PIL import Image, UnidentifiedImageError


def compute_sha256(data: bytes) -> str:
    """Compute lowercase hexadecimal SHA256 digest for raw bytes."""
    return hashlib.sha256(data).hexdigest()


def simplify_aspect_ratio(width: int, height: int) -> str:
    """Compute canonical simplified aspect ratio string (snapping common presets)."""
    if width <= 0 or height <= 0:
        return "16:9"
    ratio = width / height
    known_presets = (
        ("21:9", 21 / 9),
        ("16:9", 16 / 9),
        ("4:3", 4 / 3),
        ("1:1", 1.0),
        ("3:4", 3 / 4),
        ("9:16", 9 / 16),
    )
    for label, target in known_presets:
        if abs(ratio - target) <= 0.04:
            return label
    divisor = math.gcd(width, height)
    return f"{width // divisor}:{height // divisor}"


def probe_image_bytes(data: bytes) -> tuple[int | None, int | None, str | None]:
    """Return (width, height, aspect_ratio) from encoded image bytes using Pillow."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            width, height = img.size
            if width <= 0 or height <= 0:
                return None, None, None
            return width, height, simplify_aspect_ratio(width, height)
    except (UnidentifiedImageError, OSError, ValueError):
        return None, None, None


def _parse_fps_fraction(raw: str | None) -> float | None:
    if not raw or raw in {"0/0", "0"}:
        return None
    if "/" in raw:
        num_s, den_s = raw.split("/", 1)
        try:
            num = float(num_s)
            den = float(den_s)
        except ValueError:
            return None
        if den <= 0.0:
            return None
        return round(num / den, 4)
    try:
        val = float(raw)
    except ValueError:
        return None
    return round(val, 4) if val > 0.0 else None


def probe_av_file(
    path: Path,
) -> tuple[int | None, int | None, str | None, int | None, float | None, int | None]:
    """Probe video/audio file via ffprobe.

    Returns (width, height, aspect_ratio, duration_ms, fps, frame_count).
    Gracefully returns Nones if ffprobe is absent or bytes are non-media fixtures.
    """
    if shutil.which("ffprobe") is None or not path.exists():
        return None, None, None, None, None, None

    argv = [
        "ffprobe",
        "-v",
        "quiet",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(
        argv,
        capture_output=True,
        text=True,
        shell=False,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return None, None, None, None, None, None

    try:
        parsed = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, None, None, None, None, None

    streams = parsed.get("streams") or []
    fmt = parsed.get("format") or {}

    video_stream: dict[str, object] | None = None
    audio_stream: dict[str, object] | None = None
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        codec_type = stream.get("codec_type")
        if codec_type == "video" and video_stream is None:
            video_stream = stream
        elif codec_type == "audio" and audio_stream is None:
            audio_stream = stream

    width: int | None = None
    height: int | None = None
    aspect_ratio: str | None = None
    fps: float | None = None
    frame_count: int | None = None
    duration_ms: int | None = None

    if video_stream is not None:
        raw_w = video_stream.get("width")
        raw_h = video_stream.get("height")
        if isinstance(raw_w, int) and isinstance(raw_h, int) and raw_w > 0 and raw_h > 0:
            width = raw_w
            height = raw_h
            aspect_ratio = simplify_aspect_ratio(width, height)
        fps = _parse_fps_fraction(
            str(video_stream.get("avg_frame_rate") or video_stream.get("r_frame_rate") or "")
        )
        raw_nb_frames = video_stream.get("nb_frames")
        if raw_nb_frames is not None:
            try:
                parsed_frames = int(str(raw_nb_frames))
                if parsed_frames > 0:
                    frame_count = parsed_frames
            except ValueError:
                pass

    raw_duration = (
        fmt.get("duration")
        or (video_stream or {}).get("duration")
        or (audio_stream or {}).get("duration")
    )
    if raw_duration is not None:
        try:
            dur_s = float(str(raw_duration))
            if dur_s > 0.0:
                duration_ms = round(dur_s * 1000.0)
        except ValueError:
            pass

    if frame_count is None and duration_ms is not None and fps is not None and fps > 0:
        frame_count = round((duration_ms / 1000.0) * fps)

    return width, height, aspect_ratio, duration_ms, fps, frame_count
