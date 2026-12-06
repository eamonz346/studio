"""外部透明 PNG ZIP 序列与 Alpha/黑底叠层视频存储及安全解压准备模块。

核心功能与职责：
- 管理曲目级透明字幕叠层资产的上传校验、类型识别、元数据持久化与删除
- 安全校验 ZIP 路径与大小上限，忽略隐藏系统文件并按自然序导出连续 PNG 序列目录

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import json
import re
import shutil
import uuid
import zipfile
from datetime import UTC, datetime
from pathlib import Path

from studio.db.media_probe import probe_av_file
from studio.subtitles.schemas import ExternalOverlayKind, SubtitleOverlayRecord

_MAX_OVERLAY_UPLOAD_BYTES = 500 * 1024 * 1024
_MAX_ZIP_EXTRACT_BYTES = 500 * 1024 * 1024
_MAX_ZIP_FILES = 20_000
_NAT_SORT_RE = re.compile(r"(\d+)")


def natural_sort_key(text: str) -> tuple[object, ...]:
    """Natural sort key so `frame_2.png` always sorts before `frame_10.png`."""
    parts = _NAT_SORT_RE.split(text)
    return tuple(int(p) if p.isdigit() else p.lower() for p in parts)


def get_track_overlays_dir(workspace_dir: Path, track_id: str) -> Path:
    return workspace_dir / "tracks" / track_id / "overlays"


def detect_overlay_kind(filename: str, override_kind: ExternalOverlayKind | None = None) -> ExternalOverlayKind:
    if override_kind is not None:
        return override_kind
    ext = Path(filename).suffix.lower()
    if ext == ".zip":
        return "png_zip"
    if ext in (".webm", ".mov"):
        return "alpha_video"
    if ext in (".mp4", ".mkv"):
        return "black_screen_video"
    raise ValueError("外部透明层仅支持 .zip（PNG序列）或 .webm / .mov / .mp4 视频文件。")


def list_track_overlays(workspace_dir: Path, track_id: str) -> list[SubtitleOverlayRecord]:
    root = get_track_overlays_dir(workspace_dir, track_id)
    if not root.is_dir():
        return []
    records: list[SubtitleOverlayRecord] = []
    for meta_path in root.glob("*/meta.json"):
        try:
            records.append(SubtitleOverlayRecord.model_validate_json(meta_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    records.sort(key=lambda r: r.created_at, reverse=True)
    return records


def get_track_overlay(
    workspace_dir: Path, track_id: str, overlay_id: str
) -> tuple[SubtitleOverlayRecord, Path] | None:
    overlay_dir = get_track_overlays_dir(workspace_dir, track_id) / overlay_id
    meta_path = overlay_dir / "meta.json"
    if not meta_path.is_file():
        return None
    record = SubtitleOverlayRecord.model_validate_json(meta_path.read_text(encoding="utf-8"))
    source_path = overlay_dir / record.filename
    if not source_path.is_file():
        return None
    return record, source_path


def delete_track_overlay(workspace_dir: Path, track_id: str, overlay_id: str) -> bool:
    overlay_dir = get_track_overlays_dir(workspace_dir, track_id) / overlay_id
    if not overlay_dir.is_dir():
        return False
    shutil.rmtree(overlay_dir, ignore_errors=True)
    return True


def _inspect_zip_png_entries(zip_path: Path) -> list[zipfile.ZipInfo]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        infos = [
            info
            for info in zf.infolist()
            if not info.is_dir()
            and not Path(info.filename).name.startswith(".")
            and "__MACOSX" not in Path(info.filename).parts
            and info.filename.lower().endswith(".png")
        ]
        if len(infos) > _MAX_ZIP_FILES:
            raise ValueError(f"ZIP 内文件数量过多（>{_MAX_ZIP_FILES}）。")
        total_uncompressed = sum(max(0, info.file_size) for info in infos)
        if total_uncompressed > _MAX_ZIP_EXTRACT_BYTES:
            raise ValueError("ZIP 解压总大小超过 500 MB 限制。")
        return infos


def prepare_png_zip_sequence(zip_path: Path, extract_dir: Path) -> tuple[Path, int]:
    """Safely extract a transparent PNG sequence ZIP (JIZURA `front/` compatible) into `frame_%06d.png`."""
    extract_dir.mkdir(parents=True, exist_ok=True)
    resolved_root = extract_dir.resolve()

    with zipfile.ZipFile(zip_path, "r") as zf:
        valid_infos = _inspect_zip_png_entries(zip_path)
        if not valid_infos:
            raise ValueError("ZIP 包内未找到有效的 PNG 图像序列。")

        # Group by parent directory inside ZIP; prioritize `front/` directory (JIZURA standard).
        by_dir: dict[str, list[zipfile.ZipInfo]] = {}
        for info in valid_infos:
            rel_path = Path(info.filename)
            if rel_path.is_absolute() or ".." in rel_path.parts:
                raise ValueError(f"检测到非法 ZIP 路径（Zip Slip 防护）：{info.filename}")
            parent_key = "/".join(rel_path.parent.parts).lower()
            by_dir.setdefault(parent_key, []).append(info)

        front_keys = [k for k in by_dir if k == "front" or k.endswith("/front")]
        if front_keys:
            selected_key = sorted(front_keys, key=lambda k: len(by_dir[k]), reverse=True)[0]
        else:
            selected_key = sorted(by_dir.keys(), key=lambda k: len(by_dir[k]), reverse=True)[0]

        selected_infos = sorted(
            by_dir[selected_key],
            key=lambda info: natural_sort_key(Path(info.filename).name),
        )

        seq_dir = extract_dir / "seq"
        seq_dir.mkdir(parents=True, exist_ok=True)
        for idx, info in enumerate(selected_infos, start=1):
            dest = (seq_dir / f"frame_{idx:06d}.png").resolve()
            if not dest.is_relative_to(resolved_root):
                raise ValueError("非法的解压目标路径。")
            with zf.open(info, "r") as src, dest.open("wb") as out:
                shutil.copyfileobj(src, out, length=256 * 1024)

    return seq_dir, len(selected_infos)


def save_track_overlay(
    workspace_dir: Path,
    *,
    track_id: str,
    filename: str,
    data: bytes,
    title: str | None = None,
    kind_override: ExternalOverlayKind | None = None,
    fps_hint: float | None = None,
) -> SubtitleOverlayRecord:
    """Validate and save an uploaded external transparent/alpha/screen-blend lyric overlay."""
    if not data or len(data) > _MAX_OVERLAY_UPLOAD_BYTES:
        raise ValueError("透明层文件体积必须在 1 字节到 500 MB 之间。")

    clean_name = Path(filename or "overlay.bin").name
    kind = detect_overlay_kind(clean_name, kind_override)

    overlay_id = f"ov_{uuid.uuid4().hex[:10]}"
    overlay_dir = get_track_overlays_dir(workspace_dir, track_id) / overlay_id
    overlay_dir.mkdir(parents=True, exist_ok=True)
    stored_name = f"source{Path(clean_name).suffix.lower()}"
    source_path = overlay_dir / stored_name
    source_path.write_bytes(data)

    frame_count: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = fps_hint

    try:
        if kind == "png_zip":
            infos = _inspect_zip_png_entries(source_path)
            if not infos:
                raise ValueError("ZIP 包内未找到 PNG 帧文件。")
            frame_count = len(infos)
            fps = fps or 24.0
        else:
            width, height, _ratio, _dur_ms, probed_fps, frame_count = probe_av_file(source_path)
            fps = fps or probed_fps or 24.0
    except Exception:
        shutil.rmtree(overlay_dir, ignore_errors=True)
        raise

    record = SubtitleOverlayRecord(
        overlay_id=overlay_id,
        track_id=track_id,
        title=(title or "").strip() or Path(clean_name).stem,
        kind=kind,
        filename=stored_name,
        file_size_bytes=len(data),
        frame_count=frame_count,
        width=width,
        height=height,
        fps=fps,
        created_at=datetime.now(UTC).isoformat(),
    )
    (overlay_dir / "meta.json").write_text(record.model_dump_json(indent=2), encoding="utf-8")
    return record
