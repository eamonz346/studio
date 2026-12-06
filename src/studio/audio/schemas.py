"""音乐 MV 音频三阶段流水线 Pydantic v2 数据契约定义。

核心功能与职责：
- 定义 Stage 1 `AudioAdmissionPolicy`、`RawAudioProbe`、`PreprocessResult` 校验模型
- 定义 Stage 2 `AudioTimeline`（节拍、乐段、词句级歌词、能量曲线、间奏空档）契约
- 定义 Stage 3 `H3DurationSpec`、`PlannerConfig`、`ShotPlanItem`、`StoryboardPlan` 契约

关联功能文档：
- features/01-audio-preprocess.md
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator

CheckSeverity = Literal["reject", "warn"]
H3RoundingMode = Literal["ceil", "round"]
ShotMode = Literal["FL2VA", "I2VA", "Ref2VA"]
PacingHint = Literal["slow", "medium", "fast_cut"]
GapKind = Literal["breath", "short_gap", "intro", "interlude", "outro"]


class ValidationIssue(BaseModel):
    """Structured validation diagnostic returned to the caller/UI."""

    code: str
    severity: CheckSeverity
    message: str
    suggestion: str
    actual: str | None = None
    limit: str | None = None


class AudioAdmissionPolicy(BaseModel):
    """Configurable admission and MP3 standardization rules for Stage 1."""

    allow_video_container: bool = False
    max_file_size_bytes: int = 150 * 1024 * 1024
    min_duration_ms: int = 4_000
    max_duration_ms: int = 600_000
    min_sample_rate_hz: int = 16_000
    recommended_sample_rate_hz: int = 44_100
    min_lossy_bitrate_bps: int = 64_000
    min_integrated_lufs: float = -55.0
    min_peak_dbfs: float = -45.0
    max_silence_ratio: float = 0.85
    max_true_peak_dbtp: float = 1.0
    target_sample_rate_hz: int = 44_100
    target_channels: int = 2
    target_cbr_bitrate_kbps: int = 192


class RawAudioProbe(BaseModel):
    """Probed media & acoustic properties of a candidate audio file."""

    source_path: str
    file_size_bytes: int
    container_format: str
    has_audio_stream: bool
    has_video_stream: bool
    codec_name: str | None = None
    is_lossless_codec: bool = False
    duration_ms: int = 0
    sample_rate_hz: int = 0
    channels: int = 0
    bitrate_bps: int | None = None
    integrated_lufs: float | None = None
    peak_dbfs: float | None = None
    true_peak_dbtp: float | None = None
    silence_ratio: float | None = None


class PreprocessedAudio(BaseModel):
    """Standardized CBR MP3 produced by Stage 1 preprocessing."""

    track_id: str
    source_path: str
    mp3_path: str
    sha256: str
    duration_ms: int
    sample_rate_hz: int
    channels: int
    bitrate_kbps: int
    encoder_delay_ms: int = 0


class PreprocessResult(BaseModel):
    """Output contract of Stage 1 audio preprocessing."""

    schema_version: str = "1.0"
    accepted: bool
    issues: list[ValidationIssue] = Field(default_factory=list)
    probe: RawAudioProbe | None = None
    audio: PreprocessedAudio | None = None


class H3DurationSpec(BaseModel):
    """Exact frame-grid specification for a requested MiniMax H3 duration."""

    request_duration_s: int = Field(ge=4, le=15)
    rounding_mode: H3RoundingMode
    block_n: int = Field(ge=0)
    actual_frames: int = Field(ge=5)
    actual_duration_ms: int = Field(gt=0)
    excess_frames: int


class TrackMetadata(BaseModel):
    """Audio metadata anchored to the standardized CBR MP3."""

    track_id: str
    file_path: str
    sha256: str
    duration_ms: int = Field(ge=1)
    sample_rate_hz: int = Field(ge=8_000)
    channels: int = Field(ge=1)
    bpm: float = Field(gt=0.0)
    time_signature: str = "4/4"


class BeatEvent(BaseModel):
    """Single beat or downbeat event in integer milliseconds."""

    time_ms: int = Field(ge=0)
    beat_index: int = Field(ge=1)
    bar_index: int = Field(ge=1)
    is_downbeat: bool = False
    strength: float = Field(default=0.5, ge=0.0, le=1.0)


class SectionSegment(BaseModel):
    """Macro musical section (intro, verse, chorus, bridge, outro, etc.)."""

    section_id: str
    label: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    avg_energy: float = Field(default=0.5, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> SectionSegment:
        if self.end_ms <= self.start_ms:
            raise ValueError("SectionSegment.end_ms must be greater than start_ms")
        return self


class LyricWord(BaseModel):
    """Word or character-level timestamp inside a lyric line."""

    word: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def _validate_bounds(self) -> LyricWord:
        if self.end_ms < self.start_ms:
            raise ValueError("LyricWord.end_ms must be >= start_ms")
        return self


class LyricLine(BaseModel):
    """Sentence-level lyric entry with optional word-level timings."""

    line_id: str
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    text: str
    has_vocal: bool = True
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    words: list[LyricWord] = Field(default_factory=list)
    translated_text: str | None = None
    translation_lang: str | None = None
    markup_text: str | None = None

    @model_validator(mode="after")
    def _validate_bounds(self) -> LyricLine:
        if self.end_ms < self.start_ms:
            raise ValueError("LyricLine.end_ms must be >= start_ms")
        return self


class EnergyCurve(BaseModel):
    """Normalized RMS energy envelope sampled at fixed hop_ms intervals."""

    hop_ms: int = Field(default=50, ge=10)
    rms_normalized: list[float] = Field(default_factory=list)
    peak_times_ms: list[int] = Field(default_factory=list)


class GapSegment(BaseModel):
    """Explicit non-vocal / inter-lyric gap interval classified into 3 tiers."""

    gap_id: str
    kind: GapKind
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    duration_ms: int = Field(ge=1)
    standalone: bool

    @model_validator(mode="after")
    def _validate_bounds(self) -> GapSegment:
        if self.end_ms <= self.start_ms:
            raise ValueError("GapSegment.end_ms must be greater than start_ms")
        return self


class AudioTimeline(BaseModel):
    """Canonical Stage 2 timeline output consumed by Stage 3 & UI."""

    schema_version: str = "1.0"
    track_meta: TrackMetadata
    beats: list[BeatEvent] = Field(default_factory=list)
    sections: list[SectionSegment] = Field(default_factory=list)
    lyrics: list[LyricLine] = Field(default_factory=list)
    gaps: list[GapSegment] = Field(default_factory=list)
    energy_curve: EnergyCurve = Field(default_factory=EnergyCurve)
    extractor_meta: dict[str, str] = Field(default_factory=dict)


class PlannerConfig(BaseModel):
    """Configuration for Stage 3 MiniMax H3 17n+5 DP storyboard planning."""

    rounding_mode: H3RoundingMode = "ceil"
    min_shot_ms: int = Field(default=4_000, ge=4_000, le=15_000)
    max_shot_ms: int = Field(default=15_000, ge=4_000, le=15_083)
    beat_snap_tolerance_ms: int = Field(default=180, ge=0, le=500)
    max_fl2va_trim_frames: int = Field(default=2, ge=0, le=16)
    waste_frame_weight: float = Field(default=1.4, ge=0.0)
    lyric_split_penalty: float = Field(default=35.0, ge=0.0)
    anchor_bonus_weight: float = Field(default=3.0, ge=0.0)
    pacing_weight: float = Field(default=1.2, ge=0.0)


class ShotPlanItem(BaseModel):
    """Single MV shot aligned to both musical grid and H3 17n+5 frame grid."""

    shot_id: str
    index: int = Field(ge=1)
    music_start_ms: int = Field(ge=0)
    music_end_ms: int = Field(gt=0)
    target_duration_ms: int = Field(gt=0)
    target_frames_24fps: int = Field(ge=1)
    h3_request_duration_s: int = Field(ge=4, le=15)
    h3_actual_frames: int = Field(ge=5)
    h3_actual_duration_ms: int = Field(gt=0)
    trim_tail_frames: int = Field(ge=0)
    audio_slice_start_ms: int = Field(ge=0)
    audio_slice_end_ms: int = Field(gt=0)
    recommended_mode: ShotMode
    anchor_type: str
    section_label: str
    lyric_line_ids: list[str] = Field(default_factory=list)
    lyric_text: str = ""
    beat_offsets_ms: list[int] = Field(default_factory=list)
    avg_energy: float = Field(default=0.5, ge=0.0, le=1.0)
    pacing_hint: PacingHint = "medium"
    warnings: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_shot(self) -> ShotPlanItem:
        if self.music_end_ms <= self.music_start_ms:
            raise ValueError("music_end_ms must be greater than music_start_ms")
        if self.h3_actual_frames < self.target_frames_24fps:
            raise ValueError("h3_actual_frames must cover target_frames_24fps")
        return self


class StoryboardPlan(BaseModel):
    """Stage 3 complete MV storyboard plan aligned to MiniMax H3 17n+5 grid."""

    schema_version: str = "1.0"
    track_id: str
    rounding_mode: H3RoundingMode
    total_duration_ms: int = Field(ge=1)
    total_target_frames_24fps: int = Field(ge=1)
    total_h3_generated_frames: int = Field(ge=5)
    total_trim_tail_frames: int = Field(ge=0)
    shots: list[ShotPlanItem] = Field(default_factory=list)
