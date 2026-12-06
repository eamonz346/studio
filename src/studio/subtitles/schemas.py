"""音乐驱动动态字幕、字体库与透明叠层引擎 Pydantic v2 数据契约。

核心功能与职责：
- 定义 `SubtitleStyleConfig`、`SubtitlePresetSpec`、`FontRecord` 与 `SubtitleOverlayRecord`
- 定义逐句歌词编辑补丁、批量翻译请求响应与 ASS 预览接口模型

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from studio.audio.schemas import LyricLine

SubtitleRenderMode = Literal[
    "none",
    "ass_burn_in",
    "external_overlay",
    "custom_glyph_overlay",
]

SubtitlePresetId = Literal[
    "cinema_minimal",
    "pop_karaoke",
    "stage_chorus_boost",
    "kinetic_punch",
    "editorial_vertical",
    "ink_calligraphy",
]

SubtitlePosition = Literal["bottom", "lower_third", "center", "top"]
SubtitleExportFormat = Literal["lrc", "lrc_word", "srt", "ass"]
ExternalOverlayKind = Literal["png_zip", "alpha_video", "black_screen_video"]


class SubtitleStyleConfig(BaseModel):
    """Complete styling, bilingual, timing, and overlay configuration for Stage 7."""

    render_mode: SubtitleRenderMode = "ass_burn_in"
    preset: SubtitlePresetId = "stage_chorus_boost"
    font_id: str = "noto_sans_sc"
    font_size_scale: float = Field(default=1.0, ge=0.6, le=1.8)
    position: SubtitlePosition = "bottom"
    safe_margin_ratio: float | None = Field(default=None, ge=0.02, le=0.35)
    primary_color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    highlight_color: str = Field(default="#FFD54F", pattern=r"^#[0-9A-Fa-f]{6}$")
    outline_color: str = Field(default="#121218", pattern=r"^#[0-9A-Fa-f]{6}$")
    box_opacity: float = Field(default=0.0, ge=0.0, le=0.9)
    offset_ms: int = Field(default=-60, ge=-500, le=500)
    enable_karaoke: bool = True
    enable_chorus_boost: bool = True
    enable_beat_pulse: bool = True
    enable_intro_card: bool = False
    intro_title: str = Field(default="", max_length=120)
    intro_subtitle: str = Field(default="", max_length=120)
    show_translation: bool = False
    translation_scale: float = Field(default=0.62, ge=0.45, le=0.9)
    translation_color: str = Field(default="#E2E8F0", pattern=r"^#[0-9A-Fa-f]{6}$")
    max_line_units: float | None = Field(default=None, ge=6.0, le=40.0)
    overlay_id: str | None = None
    overlay_source_fps: float = Field(default=24.0, ge=1.0, le=120.0)
    custom_glyph_font_id: str | None = None


class SubtitlePresetSpec(BaseModel):
    """UI and compiler metadata for a built-in dynamic subtitle preset."""

    preset_id: SubtitlePresetId
    label_zh: str
    description: str
    recommended_font_id: str
    default_primary_color: str
    default_highlight_color: str
    default_outline_color: str
    default_box_opacity: float = 0.0
    default_position: SubtitlePosition = "bottom"
    uses_karaoke: bool = True
    uses_chorus_boost: bool = True
    uses_beat_pulse: bool = True


class FontRecord(BaseModel):
    """Registered built-in, custom vector, or future generated glyph font."""

    font_id: str
    display_name: str
    family_name: str
    kind: Literal["builtin", "custom", "generated_glyph"]
    license_name: str
    filename: str
    file_url: str
    available: bool
    file_size_bytes: int = Field(default=0, ge=0)
    description: str = ""


class SubtitleOverlayRecord(BaseModel):
    """Uploaded external transparent / alpha / screen-blend lyric overlay package."""

    overlay_id: str
    track_id: str
    title: str
    kind: ExternalOverlayKind
    filename: str
    file_size_bytes: int = Field(ge=0)
    frame_count: int | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    created_at: str


class LyricLinePatch(BaseModel):
    """Single edited lyric line submitted from the lyric review/tap-sync dialog."""

    line_id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str
    markup_text: str | None = None
    translated_text: str | None = None
    translation_lang: str | None = None


class LyricsUpdateRequest(BaseModel):
    """Batch update of timed lyrics saved back to `{track_id}.timeline.json`."""

    lines: list[LyricLinePatch] = Field(default_factory=list)


class LyricTranslateRequest(BaseModel):
    """On-demand bilingual lyric translation request (never invoked automatically)."""

    target_lang: str = Field(default="en", min_length=2, max_length=32)
    overwrite_existing: bool = False
    song_context: str = Field(default="", max_length=400)


class LyricTranslateResponse(BaseModel):
    """Result of on-demand bilingual lyric translation."""

    track_id: str
    target_lang: str
    translated_count: int = Field(ge=0)
    skipped_count: int = Field(ge=0)
    warnings: list[str] = Field(default_factory=list)
    lyrics: list[LyricLine] = Field(default_factory=list)


class SubtitleAssPreviewRequest(BaseModel):
    """Request to compile an ASS preview string and inspect resolved font/warnings."""

    width: int = Field(default=1280, ge=320, le=3840)
    height: int = Field(default=720, ge=320, le=3840)
    song_title: str | None = None
    config: SubtitleStyleConfig = Field(default_factory=SubtitleStyleConfig)


class SubtitleAssPreviewResponse(BaseModel):
    """Compiled ASS script preview with resolved font metadata."""

    ass_content: str
    resolved_font_id: str
    resolved_font_family: str
    warnings: list[str] = Field(default_factory=list)
