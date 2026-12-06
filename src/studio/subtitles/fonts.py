"""开源内置字体注册表、自定义 TTF/OTF 上传槽位与 AI 艺术字序列渲染钩子。

核心功能与职责：
- 登记 5 款清单化内置 `SIL OFL 1.1` 中文字体并提供 SFNT 魔数校验的自定义字体上传
- 维护 `CustomGlyphFontRenderer` 扩展槽位并支持通过 `stage_fonts_dir` 挂载给 FFmpeg

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import json
import os
import re
import shutil
import struct
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from studio.subtitles.schemas import FontRecord, SubtitleStyleConfig

_VALID_SFNT_MAGICS = (b"\x00\x01\x00\x00", b"OTTO", b"true", b"typ1")
_MAX_CUSTOM_FONT_BYTES = 30 * 1024 * 1024
_SAFE_FONT_EXTS = {".ttf", ".otf"}


@dataclass(frozen=True, slots=True)
class BuiltinFontSpec:
    font_id: str
    display_name: str
    fallback_family: str
    filename: str
    license_name: str
    description: str


BUILTIN_FONT_SPECS: tuple[BuiltinFontSpec, ...] = (
    BuiltinFontSpec(
        font_id="noto_sans_sc",
        display_name="思源黑体 Bold (Noto Sans SC)",
        fallback_family="Noto Sans SC",
        filename="NotoSansSC-Bold.otf",
        license_name="SIL OFL 1.1",
        description="现代流行与舞台表演主力无衬线字体，高清晰高对比。",
    ),
    BuiltinFontSpec(
        font_id="noto_serif_sc",
        display_name="思源宋体 SemiBold (Noto Serif SC)",
        fallback_family="Noto Serif SC",
        filename="NotoSerifSC-SemiBold.otf",
        license_name="SIL OFL 1.1",
        description="电影感衬线字体，适合抒情慢歌、叙事与文艺排版。",
    ),
    BuiltinFontSpec(
        font_id="lxgw_wenkai",
        display_name="霞鹜文楷 (LXGW WenKai)",
        fallback_family="LXGW WenKai",
        filename="LXGWWenKai-Medium.ttf",
        license_name="SIL OFL 1.1",
        description="温润手写楷体，适合民谣、校园与柔和叙事氛围。",
    ),
    BuiltinFontSpec(
        font_id="smiley_sans",
        display_name="得意黑 (Smiley Sans Oblique)",
        fallback_family="Smiley Sans",
        filename="SmileySans-Oblique.ttf",
        license_name="SIL OFL 1.1",
        description="潮流窄斜黑体，海报张力强，适合副歌爆发与快歌卡点。",
    ),
    BuiltinFontSpec(
        font_id="ma_shan_zheng",
        display_name="马善政毛笔楷书 (Ma Shan Zheng)",
        fallback_family="Ma Shan Zheng",
        filename="MaShanZheng-Regular.ttf",
        license_name="SIL OFL 1.1",
        description="毛笔书法楷体，适合国风、大字情绪冲击与片头题字。",
    ),
)

_BUILTIN_MAP: dict[str, BuiltinFontSpec] = {spec.font_id: spec for spec in BUILTIN_FONT_SPECS}


class CustomGlyphFontRenderer(Protocol):
    """Extension slot for future AI-generated artistic/brush glyph image fonts.

    Implementations receive an `AudioTimeline` and `SubtitleStyleConfig`, render
    24fps transparent RGBA PNG frames (`frame_%06d.png`) into `output_dir`, and
    return `output_dir` for FFmpeg `overlay` compositing in Stage 7.
    """

    renderer_id: str
    display_name: str

    def render_overlay_sequence(
        self,
        *,
        timeline: object,
        config: SubtitleStyleConfig,
        width: int,
        height: int,
        fps: int,
        output_dir: Path,
    ) -> Path:
        ...


_GLYPH_RENDERERS: dict[str, CustomGlyphFontRenderer] = {}


def register_glyph_renderer(renderer: CustomGlyphFontRenderer) -> None:
    """Register a custom generated-glyph font renderer slot."""
    _GLYPH_RENDERERS[renderer.renderer_id] = renderer


def get_glyph_renderer(renderer_id: str) -> CustomGlyphFontRenderer | None:
    """Lookup a registered generated-glyph font renderer."""
    return _GLYPH_RENDERERS.get(renderer_id)


def list_glyph_renderers() -> list[FontRecord]:
    """Expose registered generated-glyph font renderers alongside vector fonts."""
    return [
        FontRecord(
            font_id=renderer.renderer_id,
            display_name=renderer.display_name,
            family_name=renderer.renderer_id,
            kind="generated_glyph",
            license_name="Studio Generated",
            filename="",
            file_url="",
            available=True,
            file_size_bytes=0,
            description="后期自研生成艺术字渲染器插槽",
        )
        for renderer in _GLYPH_RENDERERS.values()
    ]


def get_builtin_fonts_dir() -> Path:
    """Resolve the built-in fonts directory portably across Windows and Linux."""
    env_dir = os.environ.get("STUDIO_BUILTIN_FONTS_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path(__file__).resolve().parents[3] / "assets" / "fonts" / "builtin"


def get_custom_fonts_dir(workspace_dir: Path) -> Path:
    return workspace_dir / "fonts" / "custom"


def is_valid_sfnt_bytes(data: bytes) -> bool:
    return len(data) >= 12 and data[:4] in _VALID_SFNT_MAGICS


def parse_font_family_name(font_path: Path) -> str | None:
    """Parse OpenType/TrueType `name` table to extract the real font family name for libass."""
    try:
        data = font_path.read_bytes()
    except OSError:
        return None
    if not is_valid_sfnt_bytes(data):
        return None

    num_tables = struct.unpack_from(">H", data, 4)[0]
    name_offset = 0
    name_length = 0
    for idx in range(num_tables):
        rec_off = 12 + idx * 16
        if rec_off + 16 > len(data):
            break
        tag = data[rec_off : rec_off + 4]
        if tag == b"name":
            name_offset, name_length = struct.unpack_from(">II", data, rec_off + 8)
            break

    if name_offset <= 0 or name_offset + 6 > len(data):
        return None

    count, string_offset = struct.unpack_from(">HH", data, name_offset + 2)
    storage_base = name_offset + string_offset
    candidates: list[tuple[int, str]] = []

    for idx in range(count):
        rec_off = name_offset + 6 + idx * 12
        if rec_off + 12 > len(data) or rec_off + 12 > name_offset + name_length:
            break
        platform_id, _encoding_id, language_id, name_id, length, str_off = struct.unpack_from(
            ">HHHHHH", data, rec_off
        )
        if name_id not in (1, 16) or length <= 0:
            continue
        start = storage_base + str_off
        end = start + length
        if end > len(data):
            continue
        raw = data[start:end]
        decoded: str | None = None
        if platform_id in (0, 3):
            try:
                decoded = raw.decode("utf-16-be").strip("\x00 ").strip()
            except UnicodeDecodeError:
                decoded = None
        elif platform_id == 1:
            try:
                decoded = raw.decode("mac_roman").strip("\x00 ").strip()
            except UnicodeDecodeError:
                decoded = None

        if not decoded:
            continue
        # Prefer Typographic Family (16) over legacy Family (1), and English/US (0x0409) over others.
        priority = (0 if name_id == 16 else 10) + (0 if language_id in (0x0409, 0) else 2)
        if platform_id == 3:
            priority -= 1
        candidates.append((priority, decoded))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def _builtin_record(spec: BuiltinFontSpec) -> FontRecord:
    path = get_builtin_fonts_dir() / spec.filename
    available = path.is_file() and path.stat().st_size > 1024
    family = parse_font_family_name(path) if available else None
    return FontRecord(
        font_id=spec.font_id,
        display_name=spec.display_name,
        family_name=family or spec.fallback_family,
        kind="builtin",
        license_name=spec.license_name,
        filename=spec.filename,
        file_url=f"/api/subtitles/fonts/{spec.font_id}/file",
        available=available,
        file_size_bytes=path.stat().st_size if available else 0,
        description=spec.description,
    )


def _custom_font_records(workspace_dir: Path) -> list[FontRecord]:
    custom_dir = get_custom_fonts_dir(workspace_dir)
    if not custom_dir.is_dir():
        return []
    records: list[FontRecord] = []
    for meta_path in sorted(custom_dir.glob("*.meta.json")):
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        font_id = str(meta.get("font_id") or "").strip()
        filename = str(meta.get("filename") or "").strip()
        if not font_id or not filename:
            continue
        font_path = custom_dir / filename
        if not font_path.is_file():
            continue
        family = str(meta.get("family_name") or "").strip() or (
            parse_font_family_name(font_path) or font_path.stem
        )
        records.append(
            FontRecord(
                font_id=font_id,
                display_name=str(meta.get("display_name") or family),
                family_name=family,
                kind="custom",
                license_name=str(meta.get("license_name") or "Custom / User Provided"),
                filename=filename,
                file_url=f"/api/subtitles/fonts/{font_id}/file",
                available=True,
                file_size_bytes=font_path.stat().st_size,
                description=str(meta.get("description") or "自定义上传字体"),
            )
        )
    return records


def list_fonts(workspace_dir: Path | None = None) -> list[FontRecord]:
    """List all 5 built-in open-source fonts, uploaded custom fonts, and glyph renderers."""
    records = [_builtin_record(spec) for spec in BUILTIN_FONT_SPECS]
    if workspace_dir is not None:
        records.extend(_custom_font_records(workspace_dir))
    records.extend(list_glyph_renderers())
    return records


def get_font_file_path(workspace_dir: Path | None, font_id: str) -> tuple[FontRecord, Path] | None:
    """Resolve a vector font's `(FontRecord, file_path)` if it exists on disk."""
    if font_id in _BUILTIN_MAP:
        spec = _BUILTIN_MAP[font_id]
        path = get_builtin_fonts_dir() / spec.filename
        if path.is_file():
            return _builtin_record(spec), path
        return None

    if workspace_dir is not None:
        for rec in _custom_font_records(workspace_dir):
            if rec.font_id == font_id:
                path = get_custom_fonts_dir(workspace_dir) / rec.filename
                if path.is_file():
                    return rec, path
    return None


def resolve_font(
    workspace_dir: Path | None,
    requested_font_id: str,
) -> tuple[FontRecord, Path | None, list[str]]:
    """Resolve requested font_id with graceful fallback to an available built-in font."""
    warnings: list[str] = []
    direct = get_font_file_path(workspace_dir, requested_font_id)
    if direct is not None:
        return direct[0], direct[1], warnings

    for spec in BUILTIN_FONT_SPECS:
        fallback = get_font_file_path(workspace_dir, spec.font_id)
        if fallback is not None:
            warnings.append(
                f"未找到字体 '{requested_font_id}'，已自动回退到内置字体 '{fallback[0].display_name}'。"
            )
            return fallback[0], fallback[1], warnings

    warnings.append(
        f"未找到可用字体文件（请求 '{requested_font_id}'），将使用系统默认字体回退渲染。"
    )
    fallback_spec = _BUILTIN_MAP.get(requested_font_id, BUILTIN_FONT_SPECS[0])
    return _builtin_record(fallback_spec), None, warnings


def register_custom_font(
    workspace_dir: Path,
    *,
    filename: str,
    data: bytes,
    display_name: str | None = None,
    license_name: str = "Custom / User Provided",
) -> FontRecord:
    """Validate and persist a custom `.ttf` or `.otf` font under `workspace/fonts/custom`."""
    clean_name = Path(filename).name
    ext = Path(clean_name).suffix.lower()
    if ext not in _SAFE_FONT_EXTS:
        raise ValueError("仅支持上传 .ttf 或 .otf 格式矢量字体文件。")
    if len(data) == 0 or len(data) > _MAX_CUSTOM_FONT_BYTES:
        raise ValueError("字体文件大小必须在 1 字节至 30 MB 之间。")
    if not is_valid_sfnt_bytes(data):
        raise ValueError("上传文件不是有效的 OpenType / TrueType (SFNT) 字体。")

    custom_dir = get_custom_fonts_dir(workspace_dir)
    custom_dir.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", Path(clean_name).stem).strip("_")[:24] or "font"
    font_id = f"custom_{slug}_{uuid.uuid4().hex[:8]}"
    stored_filename = f"{font_id}{ext}"
    font_path = custom_dir / stored_filename
    font_path.write_bytes(data)

    family = parse_font_family_name(font_path) or Path(clean_name).stem
    resolved_display = (display_name or "").strip() or family
    meta = {
        "font_id": font_id,
        "display_name": resolved_display,
        "family_name": family,
        "license_name": license_name,
        "filename": stored_filename,
        "description": f"用户上传自定义字体 ({clean_name})",
    }
    (custom_dir / f"{font_id}.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return FontRecord(
        font_id=font_id,
        display_name=resolved_display,
        family_name=family,
        kind="custom",
        license_name=license_name,
        filename=stored_filename,
        file_url=f"/api/subtitles/fonts/{font_id}/file",
        available=True,
        file_size_bytes=len(data),
        description=meta["description"],
    )


def stage_fonts_dir(
    workspace_dir: Path | None,
    requested_font_id: str,
    dest_dir: Path,
) -> tuple[FontRecord, list[str]]:
    """Copy resolved font (plus default fallback) into `dest_dir` for relative `fontsdir=fonts`."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    resolved_record, resolved_path, warnings = resolve_font(workspace_dir, requested_font_id)
    if resolved_path is not None and resolved_path.is_file():
        shutil.copy2(resolved_path, dest_dir / resolved_path.name)

    # Also copy primary built-in sans fallback if different, so libass handles missing glyphs smoothly.
    primary_builtin = get_font_file_path(workspace_dir, "noto_sans_sc")
    if primary_builtin is not None:
        target = dest_dir / primary_builtin[1].name
        if not target.exists():
            shutil.copy2(primary_builtin[1], target)

    return resolved_record, warnings
