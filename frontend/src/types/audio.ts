/**
 * Stage 1-3 音频预处理、时间轴提取与 MiniMax H3 分镜规划前端 TypeScript 类型定义。
 *
 * 核心功能与职责：
 * - 与后端 Pydantic 契约严格对齐，定义准入校验结果、节拍/乐段/词级歌词与能量曲线类型
 * - 定义 `PlannerConfig`、`ShotPlanItem`、`StoryboardPlan` 与音频预览源枚举
 *
 * 关联功能文档：
 * - features/01-audio-preprocess.md
 * - features/02-timeline-and-lyric-alignment.md
 * - features/03-h3-storyboard-planner.md
 */

export type CheckSeverity = "reject" | "warn";
export type H3RoundingMode = "ceil" | "round";
export type ShotMode = "FL2VA" | "I2VA" | "Ref2VA";
export type PacingHint = "slow" | "medium" | "fast_cut";
export type ExtractorPreset = "auto" | "fast_builtin" | "linux_gpu_full" | "remote_firered";
export type AudioPreviewSource = "mix" | "vocals" | "instrumental";
export type GapKind = "breath" | "short_gap" | "intro" | "interlude" | "outro";

export interface ValidationIssue {
  readonly code: string;
  readonly severity: CheckSeverity;
  readonly message: string;
  readonly suggestion: string;
  readonly actual: string | null;
  readonly limit: string | null;
}

export interface RawAudioProbe {
  readonly source_path: string;
  readonly file_size_bytes: number;
  readonly container_format: string;
  readonly has_audio_stream: boolean;
  readonly has_video_stream: boolean;
  readonly codec_name: string | null;
  readonly is_lossless_codec: boolean;
  readonly duration_ms: number;
  readonly sample_rate_hz: number;
  readonly channels: number;
  readonly bitrate_bps: number | null;
  readonly integrated_lufs: number | null;
  readonly peak_dbfs: number | null;
  readonly true_peak_dbtp: number | null;
  readonly silence_ratio: number | null;
}

export interface PreprocessedAudio {
  readonly track_id: string;
  readonly source_path: string;
  readonly mp3_path: string;
  readonly sha256: string;
  readonly duration_ms: number;
  readonly sample_rate_hz: number;
  readonly channels: number;
  readonly bitrate_kbps: number;
  readonly encoder_delay_ms: number;
}

export interface PreprocessResult {
  readonly schema_version: string;
  readonly accepted: boolean;
  readonly issues: readonly ValidationIssue[];
  readonly probe: RawAudioProbe | null;
  readonly audio: PreprocessedAudio | null;
}

export interface TrackMetadata {
  readonly track_id: string;
  readonly file_path: string;
  readonly sha256: string;
  readonly duration_ms: number;
  readonly sample_rate_hz: number;
  readonly channels: number;
  readonly bpm: number;
  readonly time_signature: string;
}

export interface BeatEvent {
  readonly time_ms: number;
  readonly beat_index: number;
  readonly bar_index: number;
  readonly is_downbeat: boolean;
  readonly strength: number;
}

export interface SectionSegment {
  readonly section_id: string;
  readonly label: string;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly avg_energy: number;
}

export interface LyricWord {
  readonly word: string;
  readonly start_ms: number;
  readonly end_ms: number;
}

export interface LyricLine {
  readonly line_id: string;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly text: string;
  readonly has_vocal: boolean;
  readonly confidence: number;
  readonly words: readonly LyricWord[];
  readonly translated_text?: string | null;
  readonly translation_lang?: string | null;
  readonly markup_text?: string | null;
}

export interface EnergyCurve {
  readonly hop_ms: number;
  readonly rms_normalized: readonly number[];
  readonly peak_times_ms: readonly number[];
}

export interface GapSegment {
  readonly gap_id: string;
  readonly kind: GapKind;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly duration_ms: number;
  readonly standalone: boolean;
}

export interface AudioTimeline {
  readonly schema_version: string;
  readonly track_meta: TrackMetadata;
  readonly beats: readonly BeatEvent[];
  readonly sections: readonly SectionSegment[];
  readonly lyrics: readonly LyricLine[];
  readonly gaps: readonly GapSegment[];
  readonly energy_curve: EnergyCurve;
  readonly extractor_meta: Readonly<Record<string, string>>;
}

export interface PlannerConfig {
  readonly rounding_mode: H3RoundingMode;
  readonly min_shot_ms: number;
  readonly max_shot_ms: number;
  readonly beat_snap_tolerance_ms: number;
  readonly max_fl2va_trim_frames: number;
}

export interface ShotPlanItem {
  readonly shot_id: string;
  readonly index: number;
  readonly music_start_ms: number;
  readonly music_end_ms: number;
  readonly target_duration_ms: number;
  readonly target_frames_24fps: number;
  readonly h3_request_duration_s: number;
  readonly h3_actual_frames: number;
  readonly h3_actual_duration_ms: number;
  readonly trim_tail_frames: number;
  readonly audio_slice_start_ms: number;
  readonly audio_slice_end_ms: number;
  readonly recommended_mode: ShotMode;
  readonly anchor_type: string;
  readonly section_label: string;
  readonly lyric_line_ids: readonly string[];
  readonly lyric_text: string;
  readonly beat_offsets_ms: readonly number[];
  readonly avg_energy: number;
  readonly pacing_hint: PacingHint;
  readonly warnings: readonly string[];
}

export interface StoryboardPlan {
  readonly schema_version: string;
  readonly track_id: string;
  readonly rounding_mode: H3RoundingMode;
  readonly total_duration_ms: number;
  readonly total_target_frames_24fps: number;
  readonly total_h3_generated_frames: number;
  readonly total_trim_tail_frames: number;
  readonly shots: readonly ShotPlanItem[];
}

export interface HealthResponse {
  readonly status: string;
  readonly ffmpeg_available: boolean;
  readonly ffprobe_available: boolean;
  readonly ml_backends: Readonly<Record<string, boolean>>;
}

export interface TrackSummary {
  readonly track_id: string;
  readonly duration_ms: number;
  readonly sample_rate_hz: number;
  readonly bitrate_kbps: number;
  readonly has_timeline: boolean;
  readonly has_storyboard: boolean;
  readonly updated_at: string;
}

export interface TrackStateResponse {
  readonly track_id: string;
  readonly preprocess: PreprocessResult | null;
  readonly timeline: AudioTimeline | null;
  readonly storyboard: StoryboardPlan | null;
  readonly saved_lyrics_filename: string | null;
  readonly has_vocals?: boolean;
  readonly has_instrumental?: boolean;
}
