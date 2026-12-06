"""音乐 MV 音频三阶段流水线子包（Stage 1 预处理 / Stage 2 时间轴 / Stage 3 分镜）。

核心功能与职责：
- 统一导出音频准入评估与转码（`preprocess_audio`、`evaluate_admission`）
- 统一导出时间戳提取、歌词解析与 H3 `17n+5` 帧网格分镜规划核心接口及契约模型

关联功能文档：
- features/01-audio-preprocess.md
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
"""

from studio.audio.extractors import (
    build_lyric_gaps,
    extract_audio_timeline,
    refine_lyric_boundaries_with_audio,
)
from studio.audio.h3_grid import (
    H3_FPS,
    H3_GRID_OFFSET,
    H3_GRID_STEP,
    H3_MAX_DURATION_S,
    H3_MIN_DURATION_S,
    build_h3_duration_table,
    compute_h3_duration_spec,
    frames_24fps_to_ms,
    ms_to_frames_24fps,
    reconcile_segment_frames,
    select_h3_duration_for_frames,
)
from studio.audio.lyrics_io import (
    load_lyrics_file,
    parse_lrc,
    parse_plain_lyrics,
    parse_srt,
)
from studio.audio.planner import plan_storyboard
from studio.audio.preprocess import (
    evaluate_admission,
    preprocess_audio,
    probe_audio_file,
    transcode_to_standard_mp3,
)
from studio.audio.schemas import (
    AudioAdmissionPolicy,
    AudioTimeline,
    BeatEvent,
    CheckSeverity,
    EnergyCurve,
    GapKind,
    GapSegment,
    H3DurationSpec,
    H3RoundingMode,
    LyricLine,
    LyricWord,
    PacingHint,
    PlannerConfig,
    PreprocessedAudio,
    PreprocessResult,
    RawAudioProbe,
    SectionSegment,
    ShotMode,
    ShotPlanItem,
    StoryboardPlan,
    TrackMetadata,
    ValidationIssue,
)

__all__ = [
    "AudioAdmissionPolicy",
    "AudioTimeline",
    "BeatEvent",
    "CheckSeverity",
    "EnergyCurve",
    "GapKind",
    "GapSegment",
    "H3DurationSpec",
    "H3RoundingMode",
    "H3_FPS",
    "H3_GRID_OFFSET",
    "H3_GRID_STEP",
    "H3_MAX_DURATION_S",
    "H3_MIN_DURATION_S",
    "LyricLine",
    "LyricWord",
    "PacingHint",
    "PlannerConfig",
    "PreprocessResult",
    "PreprocessedAudio",
    "RawAudioProbe",
    "SectionSegment",
    "ShotMode",
    "ShotPlanItem",
    "StoryboardPlan",
    "TrackMetadata",
    "ValidationIssue",
    "build_h3_duration_table",
    "build_lyric_gaps",
    "compute_h3_duration_spec",
    "evaluate_admission",
    "extract_audio_timeline",
    "frames_24fps_to_ms",
    "load_lyrics_file",
    "ms_to_frames_24fps",
    "parse_lrc",
    "parse_plain_lyrics",
    "parse_srt",
    "plan_storyboard",
    "preprocess_audio",
    "probe_audio_file",
    "reconcile_segment_frames",
    "refine_lyric_boundaries_with_audio",
    "select_h3_duration_for_frames",
    "transcode_to_standard_mp3",
]
