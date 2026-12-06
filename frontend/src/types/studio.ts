/**
 * Stage 4-7 资产库、供应商、编剧流、生成队列、字幕与 MV 合成前端 TypeScript 类型定义。
 *
 * 核心功能与职责：
 * - 定义素材记录、标签/同义词、供应商配置与冒烟测试、表演类剧本与 SSE 事件联合类型
 * - 定义生成任务、DAG 批量队列、动态字幕预设/字体/叠层及 MV 导出结果模型
 *
 * 关联功能文档：
 * - features/04-asset-library-and-sqlite-ledger.md
 * - features/05-provider-config-and-adapters.md
 * - features/06-mv-script-writer-and-prompt-compiler.md
 * - features/07-image-video-generation-service.md
 * - features/08-batch-generation-queue.md
 * - features/09-mv-assembly-and-export.md
 * - features/10-dynamic-subtitles-fonts-and-overlays.md
 */

import type { AudioTimeline, H3RoundingMode, LyricLine, ShotMode } from "./audio";

export type MediaType = "image" | "video" | "audio";
export type AssetOrigin = "imported" | "generated" | "derived";
export type AssetRole =
  | "character"
  | "scene"
  | "style"
  | "prop"
  | "costume"
  | "keyframe_first"
  | "keyframe_last"
  | "shot_video"
  | "full_mv"
  | "reference_video"
  | "reference_audio"
  | "general";
export type TagCategory =
  | "character"
  | "scene"
  | "style"
  | "action"
  | "lighting"
  | "costume"
  | "general";
export type MvCategory = "performance" | "narrative" | "scenery" | "experimental";
export type PerformanceSubtype = "singing" | "dancing" | "singing_and_dancing";
export type JobType =
  | "llm_script"
  | "llm_prompt_match"
  | "image_generate"
  | "video_generate"
  | "mv_assemble";
export type JobStatus = "pending" | "submitted" | "running" | "completed" | "failed";

export interface TagAliasRecord {
  readonly alias_id: string;
  readonly tag_id: string;
  readonly alias_name: string;
  readonly normalized_alias: string;
}

export interface TagRecord {
  readonly tag_id: string;
  readonly canonical_name: string;
  readonly category: TagCategory;
  readonly description: string;
  readonly aliases: readonly TagAliasRecord[];
  readonly created_at: string;
}

export interface MediaAssetRecord {
  readonly asset_id: string;
  readonly media_type: MediaType;
  readonly origin: AssetOrigin;
  readonly role: AssetRole;
  readonly title: string;
  readonly description: string;
  readonly file_path: string;
  readonly file_url: string;
  readonly mime_type: string;
  readonly sha256: string;
  readonly file_size_bytes: number;
  readonly width: number | null;
  readonly height: number | null;
  readonly aspect_ratio: string | null;
  readonly duration_ms: number | null;
  readonly fps: number | null;
  readonly frame_count: number | null;
  readonly track_id: string | null;
  readonly shot_id: string | null;
  readonly provider: string | null;
  readonly model: string | null;
  readonly prompt_used: string | null;
  readonly source_asset_ids: readonly string[];
  readonly tags: readonly TagRecord[];
  readonly created_at: string;
  readonly updated_at: string;
}

export interface ProviderStatusItem {
  readonly provider_id: string;
  readonly display_name: string;
  readonly configured: boolean;
  readonly model: string;
  readonly base_url_configured: boolean;
  readonly extra: Readonly<Record<string, string | boolean>>;
}

export interface ProvidersStatusResponse {
  readonly llm: ProviderStatusItem;
  readonly image: ProviderStatusItem;
  readonly video: ProviderStatusItem;
  readonly comfyui: ProviderStatusItem;
  readonly lyric_aligner: ProviderStatusItem;
}

export interface MvCategorySpec {
  readonly category: MvCategory;
  readonly label_zh: string;
  readonly description: string;
  readonly implemented: boolean;
  readonly subtypes: readonly PerformanceSubtype[];
}

export interface MatchedReferenceBinding {
  readonly asset_id: string;
  readonly media_type: MediaType;
  readonly placeholder: string;
  readonly subject_tag: string;
  readonly role_hint: string;
  readonly retention: string;
  readonly reason: string;
}

export interface StudioIrSegment {
  readonly start_s: number;
  readonly end_s: number;
  readonly description: string;
  readonly dialogue_language: string | null;
  readonly dialogue_text: string | null;
  readonly speaker_tag: string;
}

export interface StudioIr {
  readonly mode: ShotMode;
  readonly master_visual_style: string;
  readonly summary: string;
  readonly segments: readonly StudioIrSegment[];
  readonly bindings: readonly MatchedReferenceBinding[];
  readonly overall_soundscape: string;
  readonly non_diegetic_music: string;
}

export interface PerformanceVisualBible {
  readonly visual_style?: string;
  readonly performer_profile?: string;
  readonly wardrobe_and_styling?: string;
  readonly stage_environment?: string;
  readonly lighting_palette?: string;
  readonly camera_language?: string;
}

export interface ShotPromptRecord {
  readonly shot_prompt_id: string;
  readonly script_id: string;
  readonly track_id: string;
  readonly shot_id: string;
  readonly shot_index: number;
  readonly shot_mode: string;
  readonly performance_focus: string;
  readonly performance_action: string;
  readonly camera_direction: string;
  readonly lighting_mood: string;
  readonly image_prompt_first: string;
  readonly image_prompt_last: string;
  readonly studio_ir: StudioIr;
  readonly video_prompt_compiled: string;
  readonly matched_assets: readonly MatchedReferenceBinding[];
  readonly selected_first_frame_asset_id: string | null;
  readonly selected_last_frame_asset_id: string | null;
  readonly selected_video_asset_id: string | null;
  readonly created_at: string;
  readonly updated_at: string;
}

export interface MvScriptRecord {
  readonly script_id: string;
  readonly track_id: string;
  readonly mv_category: MvCategory;
  readonly performance_subtype: PerformanceSubtype | null;
  readonly creative_brief: string;
  readonly visual_bible: PerformanceVisualBible;
  readonly script_summary: Readonly<Record<string, unknown>>;
  readonly llm_model: string;
  readonly shots: readonly ShotPromptRecord[];
  readonly created_at: string;
  readonly updated_at: string;
}

export interface GenerationJobRecord {
  readonly job_id: string;
  readonly job_type: JobType;
  readonly provider: string;
  readonly model: string;
  readonly status: JobStatus;
  readonly track_id: string | null;
  readonly shot_id: string | null;
  readonly script_id: string | null;
  readonly remote_task_id: string | null;
  readonly request_payload: Readonly<Record<string, unknown>>;
  readonly response_payload: Readonly<Record<string, unknown>>;
  readonly output_asset_id: string | null;
  readonly error_message: string | null;
  readonly created_at: string;
  readonly updated_at: string;
  readonly completed_at: string | null;
}

export interface ScriptGenerateResponse {
  readonly script: MvScriptRecord;
  readonly job: GenerationJobRecord;
}

export type ScriptStreamStage = "visual_bible" | "shot_batch" | "single_pass" | "saving";

export interface ShotDraftPreview {
  readonly shot_id: string;
  readonly shot_index: number;
  readonly shot_mode: string;
  readonly performance_focus: string;
  readonly performance_action: string;
  readonly camera_direction: string;
  readonly lighting_mood: string;
  readonly image_prompt_first: string;
  readonly image_prompt_last: string;
  readonly studio_ir: StudioIr;
  readonly video_prompt_compiled: string;
  readonly matched_assets: readonly MatchedReferenceBinding[];
}

export interface ScriptStreamStartedEvent {
  readonly type: "started";
  readonly job_id: string;
  readonly track_id: string;
  readonly total_shots: number;
  readonly total_batches: number;
  readonly mode: "single" | "chunked";
  readonly model: string;
}

export interface ScriptStreamStageEvent {
  readonly type: "stage";
  readonly stage: ScriptStreamStage;
  readonly label: string;
  readonly step_index: number;
  readonly total_steps: number;
  readonly batch_index: number;
  readonly total_batches: number;
  readonly shot_range: readonly number[];
  readonly attempt: number;
}

export interface ScriptStreamDeltaEvent {
  readonly type: "delta";
  readonly stage: ScriptStreamStage;
  readonly batch_index: number;
  readonly channel: "content" | "reasoning";
  readonly text: string;
}

export interface ScriptStreamRetryEvent {
  readonly type: "retry";
  readonly stage: ScriptStreamStage;
  readonly batch_index: number;
  readonly attempt: number;
  readonly max_attempts: number;
  readonly reason: string;
}

export interface ScriptStreamVisualBibleEvent {
  readonly type: "visual_bible";
  readonly visual_bible: PerformanceVisualBible;
  readonly script_summary: Readonly<Record<string, unknown>>;
  readonly model: string;
}

export interface ScriptStreamShotsBatchEvent {
  readonly type: "shots_batch";
  readonly batch_index: number;
  readonly total_batches: number;
  readonly completed_shots: number;
  readonly total_shots: number;
  readonly shots: readonly ShotDraftPreview[];
}

export interface ScriptStreamCompletedEvent {
  readonly type: "completed";
  readonly script: MvScriptRecord;
  readonly job: GenerationJobRecord;
}

export interface ScriptStreamErrorEvent {
  readonly type: "error";
  readonly message: string;
  readonly job_id: string | null;
}

export type ScriptStreamEvent =
  | ScriptStreamStartedEvent
  | ScriptStreamStageEvent
  | ScriptStreamDeltaEvent
  | ScriptStreamRetryEvent
  | ScriptStreamVisualBibleEvent
  | ScriptStreamShotsBatchEvent
  | ScriptStreamCompletedEvent
  | ScriptStreamErrorEvent;

export interface ScriptStreamLogEntry {
  readonly id: string;
  readonly text: string;
  readonly severity: "info" | "success" | "warning" | "error";
}

export interface ScriptStreamState {
  readonly status: "idle" | "streaming" | "completed" | "cancelled" | "error";
  readonly jobId: string | null;
  readonly model: string;
  readonly mode: "single" | "chunked";
  readonly stage: ScriptStreamStage | null;
  readonly stageLabel: string;
  readonly stepIndex: number;
  readonly totalSteps: number;
  readonly batchIndex: number;
  readonly totalBatches: number;
  readonly completedShots: number;
  readonly totalShots: number;
  readonly activeChannel: "content" | "reasoning";
  readonly contentText: string;
  readonly reasoningText: string;
  readonly visualBible: PerformanceVisualBible | null;
  readonly scriptSummary: Readonly<Record<string, unknown>> | null;
  readonly previewShots: readonly ShotDraftPreview[];
  readonly logs: readonly ScriptStreamLogEntry[];
  readonly startedAtMs: number | null;
  readonly finishedAtMs: number | null;
}

export type BatchQueueScope = "images_only" | "videos_only" | "images_and_videos";
export type BatchQueueStatus =
  | "pending"
  | "running"
  | "paused"
  | "completed"
  | "completed_with_errors"
  | "cancelled";
export type BatchTaskKind = "image_first" | "image_last" | "video" | "mv_assemble";
export type BatchTaskStatus =
  | "queued"
  | "waiting_dependency"
  | "running"
  | "polling"
  | "completed"
  | "failed"
  | "skipped"
  | "cancelled";

export interface BatchQueueItemRecord {
  readonly item_id: string;
  readonly queue_id: string;
  readonly position: number;
  readonly shot_prompt_id: string;
  readonly shot_id: string;
  readonly shot_index: number;
  readonly task_kind: BatchTaskKind;
  readonly depends_on_item_ids: readonly string[];
  readonly status: BatchTaskStatus;
  readonly job_id: string | null;
  readonly output_asset_id: string | null;
  readonly error_message: string | null;
  readonly attempts: number;
  readonly created_at: string;
  readonly updated_at: string;
  readonly completed_at: string | null;
}

export interface BatchQueueRecord {
  readonly queue_id: string;
  readonly script_id: string;
  readonly track_id: string;
  readonly scope: BatchQueueScope;
  readonly video_engine: VideoEngine | string;
  readonly resolution: string;
  readonly aspect_ratio: string;
  readonly auto_slice_track_audio: boolean;
  readonly auto_assemble_mv: boolean;
  readonly skip_existing: boolean;
  readonly image_concurrency: number;
  readonly video_concurrency: number;
  readonly status: BatchQueueStatus;
  readonly total_items: number;
  readonly pending_count: number;
  readonly running_count: number;
  readonly completed_count: number;
  readonly failed_count: number;
  readonly skipped_count: number;
  readonly cancelled_count: number;
  readonly created_at: string;
  readonly updated_at: string;
  readonly completed_at: string | null;
  readonly items: readonly BatchQueueItemRecord[];
}

export interface BatchQueueCreateRequest {
  readonly script_id: string;
  readonly scope: BatchQueueScope;
  readonly video_engine: VideoEngine;
  readonly resolution: string;
  readonly aspect_ratio: string;
  readonly auto_slice_track_audio: boolean;
  readonly auto_assemble_mv?: boolean;
  readonly skip_existing: boolean;
  readonly image_concurrency: number;
  readonly video_concurrency: number;
}

export type OutputResolutionPreset = "native" | "720p" | "1080p";
export type AudioSourceMode = "original" | "standardized_mp3";

export interface MvAssemblyClipSpec {
  readonly shot_id: string;
  readonly shot_index: number;
  readonly asset_id: string;
  readonly file_path: string;
  readonly music_start_ms: number;
  readonly music_end_ms: number;
  readonly target_frames: number;
  readonly source_frames: number;
  readonly trim_tail_frames: number;
  readonly pad_tail_frames: number;
  readonly width: number | null;
  readonly height: number | null;
}

export interface MvAssemblyPlan {
  readonly script_id: string;
  readonly track_id: string;
  readonly fps: number;
  readonly output_width: number;
  readonly output_height: number;
  readonly total_shots: number;
  readonly ready_shots: number;
  readonly total_target_frames: number;
  readonly total_source_frames: number;
  readonly total_trimmed_frames: number;
  readonly expected_duration_ms: number;
  readonly missing_shot_ids: readonly string[];
  readonly warnings: readonly string[];
  readonly clips: readonly MvAssemblyClipSpec[];
}

export type SubtitleRenderMode =
  | "none"
  | "ass_burn_in"
  | "external_overlay"
  | "custom_glyph_overlay";

export type SubtitlePresetId =
  | "cinema_minimal"
  | "pop_karaoke"
  | "stage_chorus_boost"
  | "kinetic_punch"
  | "editorial_vertical"
  | "ink_calligraphy";

export type SubtitlePosition = "bottom" | "lower_third" | "center" | "top";
export type SubtitleExportFormat = "lrc" | "lrc_word" | "srt" | "ass";
export type ExternalOverlayKind = "png_zip" | "alpha_video" | "black_screen_video";

export interface SubtitleStyleConfig {
  readonly render_mode: SubtitleRenderMode;
  readonly preset: SubtitlePresetId;
  readonly font_id: string;
  readonly font_size_scale: number;
  readonly position: SubtitlePosition;
  readonly safe_margin_ratio?: number | null;
  readonly primary_color: string;
  readonly highlight_color: string;
  readonly outline_color: string;
  readonly box_opacity: number;
  readonly offset_ms: number;
  readonly enable_karaoke: boolean;
  readonly enable_chorus_boost: boolean;
  readonly enable_beat_pulse: boolean;
  readonly enable_intro_card: boolean;
  readonly intro_title: string;
  readonly intro_subtitle: string;
  readonly show_translation: boolean;
  readonly translation_scale: number;
  readonly translation_color: string;
  readonly max_line_units?: number | null;
  readonly overlay_id?: string | null;
  readonly overlay_source_fps: number;
  readonly custom_glyph_font_id?: string | null;
}

export interface SubtitlePresetSpec {
  readonly preset_id: SubtitlePresetId;
  readonly label_zh: string;
  readonly description: string;
  readonly recommended_font_id: string;
  readonly default_primary_color: string;
  readonly default_highlight_color: string;
  readonly default_outline_color: string;
  readonly default_box_opacity: number;
  readonly default_position: SubtitlePosition;
  readonly uses_karaoke: boolean;
  readonly uses_chorus_boost: boolean;
  readonly uses_beat_pulse: boolean;
}

export interface FontRecord {
  readonly font_id: string;
  readonly display_name: string;
  readonly family_name: string;
  readonly kind: "builtin" | "custom" | "generated_glyph";
  readonly license_name: string;
  readonly filename: string;
  readonly file_url: string;
  readonly available: boolean;
  readonly file_size_bytes: number;
  readonly description: string;
}

export interface SubtitleOverlayRecord {
  readonly overlay_id: string;
  readonly track_id: string;
  readonly title: string;
  readonly kind: ExternalOverlayKind;
  readonly filename: string;
  readonly file_size_bytes: number;
  readonly frame_count: number | null;
  readonly width: number | null;
  readonly height: number | null;
  readonly fps: number | null;
  readonly created_at: string;
}

export interface LyricLinePatch {
  readonly line_id: string;
  readonly start_ms: number;
  readonly end_ms: number;
  readonly text: string;
  readonly markup_text?: string | null;
  readonly translated_text?: string | null;
  readonly translation_lang?: string | null;
}

export interface LyricTranslateRequest {
  readonly target_lang: string;
  readonly overwrite_existing?: boolean;
  readonly song_context?: string;
}

export interface LyricTranslateResponse {
  readonly track_id: string;
  readonly target_lang: string;
  readonly translated_count: number;
  readonly skipped_count: number;
  readonly warnings: readonly string[];
  readonly lyrics: readonly LyricLine[];
}

export interface MvAssemblyReadiness {
  readonly ready: boolean;
  readonly script_id: string;
  readonly track_id: string;
  readonly audio_available: boolean;
  readonly original_audio_available: boolean;
  readonly lyrics_available: boolean;
  readonly total_lyrics_count?: number;
  readonly translated_lyrics_count?: number;
  readonly cached_master_available?: boolean;
  readonly plan: MvAssemblyPlan;
}

export interface MvAssembleRequest {
  readonly script_id: string;
  readonly output_resolution?: OutputResolutionPreset;
  readonly audio_source?: AudioSourceMode;
  readonly burn_lyrics?: boolean;
  readonly subtitle_config?: SubtitleStyleConfig | null;
  readonly use_master_cache?: boolean;
  readonly title?: string | null;
}

export interface MvAssembleResponse {
  readonly job: GenerationJobRecord;
  readonly asset: MediaAssetRecord;
  readonly plan: MvAssemblyPlan;
  readonly audio_source_used: AudioSourceMode;
  readonly burned_lyrics: boolean;
  readonly subtitle_mode_used?: SubtitleRenderMode;
  readonly used_master_cache?: boolean;
}

export type _UnusedAudioTimelineImportGuard = AudioTimeline;

export interface PromptOptimizeResult {
  readonly optimized_image_prompt: string;
  readonly studio_ir: StudioIr;
  readonly video_prompt_compiled: string;
  readonly matched_bindings: readonly MatchedReferenceBinding[];
  readonly warnings: readonly string[];
  readonly updated_shot_prompt: ShotPromptRecord | null;
}

export interface ImageGenerateApiResponse {
  readonly job: GenerationJobRecord;
  readonly asset: MediaAssetRecord;
  readonly updated_shot_prompt: ShotPromptRecord | null;
}

export interface VideoGenerateApiResponse {
  readonly job: GenerationJobRecord;
  readonly asset: MediaAssetRecord | null;
  readonly updated_shot_prompt: ShotPromptRecord | null;
}

export type VideoPayloadFormat = "v2_content" | "flat_relay";
export type VideoRatioField = "ratio" | "aspect_ratio";
export type VideoMediaTransport = "data_uri" | "public_url";

export interface LlmProviderPublicConfig {
  readonly base_url: string;
  readonly model: string;
  readonly reasoning_effort: string | null;
  readonly timeout_s: number;
  readonly api_key_set: boolean;
  readonly api_key_masked: string;
}

export interface ImageProviderPublicConfig {
  readonly base_url: string;
  readonly model: string;
  readonly timeout_s: number;
  readonly api_key_set: boolean;
  readonly api_key_masked: string;
}

export interface VideoProviderPublicConfig {
  readonly base_url: string;
  readonly model: string;
  readonly payload_format: VideoPayloadFormat;
  readonly create_path: string;
  readonly query_path_template: string;
  readonly ratio_field: VideoRatioField;
  readonly supports_audio_url: boolean;
  readonly rounding_mode: H3RoundingMode;
  readonly default_resolution: string;
  readonly media_transport: VideoMediaTransport;
  readonly public_base_url: string;
  readonly timeout_s: number;
  readonly api_key_set: boolean;
  readonly api_key_masked: string;
}

export type ComfyUIAuthMode = "auto" | "basic" | "login_form" | "multi_user";
export type VideoEngine = "minimax_h3_relay" | "comfyui";
export type LyricPuncBackend = "funasr" | "firered" | "none";

export interface ComfyUIProviderPublicConfig {
  readonly base_url: string;
  readonly auth_mode: ComfyUIAuthMode;
  readonly username: string;
  readonly password_set: boolean;
  readonly password_masked: string;
  readonly login_path: string;
  readonly model: string;
  readonly default_resolution: string;
  readonly default_fps: number;
  readonly workflow_template_json: string;
  readonly timeout_s: number;
}

export interface LyricAlignerProviderPublicConfig {
  readonly base_url: string;
  readonly uvr_model: string;
  readonly asr_backend: string;
  readonly punc_backend: LyricPuncBackend;
  readonly language: string;
  readonly device: string;
  readonly correct_with_ref: boolean;
  readonly poll_interval_s: number;
  readonly timeout_s: number;
  readonly api_key_set: boolean;
  readonly api_key_masked: string;
}

export interface ProvidersConfigPublicResponse {
  readonly llm: LlmProviderPublicConfig;
  readonly image: ImageProviderPublicConfig;
  readonly video: VideoProviderPublicConfig;
  readonly comfyui: ComfyUIProviderPublicConfig;
  readonly lyric_aligner: LyricAlignerProviderPublicConfig;
  readonly storage_file: string;
}

export interface LlmProviderConfigUpdate {
  readonly base_url?: string;
  readonly api_key?: string;
  readonly clear_api_key?: boolean;
  readonly model?: string;
  readonly reasoning_effort?: string;
  readonly timeout_s?: number;
}

export interface ImageProviderConfigUpdate {
  readonly base_url?: string;
  readonly api_key?: string;
  readonly clear_api_key?: boolean;
  readonly model?: string;
  readonly timeout_s?: number;
}

export interface VideoProviderConfigUpdate {
  readonly base_url?: string;
  readonly api_key?: string;
  readonly clear_api_key?: boolean;
  readonly model?: string;
  readonly payload_format?: VideoPayloadFormat;
  readonly create_path?: string;
  readonly query_path_template?: string;
  readonly ratio_field?: VideoRatioField;
  readonly supports_audio_url?: boolean;
  readonly rounding_mode?: H3RoundingMode;
  readonly default_resolution?: string;
  readonly media_transport?: VideoMediaTransport;
  readonly public_base_url?: string;
  readonly timeout_s?: number;
}

export interface ComfyUIProviderConfigUpdate {
  readonly base_url?: string;
  readonly auth_mode?: ComfyUIAuthMode;
  readonly username?: string;
  readonly password?: string;
  readonly clear_password?: boolean;
  readonly login_path?: string;
  readonly model?: string;
  readonly default_resolution?: string;
  readonly default_fps?: number;
  readonly workflow_template_json?: string;
  readonly timeout_s?: number;
}

export interface LyricAlignerProviderConfigUpdate {
  readonly base_url?: string;
  readonly api_key?: string;
  readonly clear_api_key?: boolean;
  readonly uvr_model?: string;
  readonly asr_backend?: string;
  readonly punc_backend?: LyricPuncBackend;
  readonly language?: string;
  readonly device?: string;
  readonly correct_with_ref?: boolean;
  readonly poll_interval_s?: number;
  readonly timeout_s?: number;
}

export interface ProvidersConfigUpdateRequest {
  readonly llm?: LlmProviderConfigUpdate;
  readonly image?: ImageProviderConfigUpdate;
  readonly video?: VideoProviderConfigUpdate;
  readonly comfyui?: ComfyUIProviderConfigUpdate;
  readonly lyric_aligner?: LyricAlignerProviderConfigUpdate;
}

export interface ProvidersConfigSaveResponse {
  readonly config: ProvidersConfigPublicResponse;
  readonly status: ProvidersStatusResponse;
}

export type SmokeTestTarget = "llm" | "image" | "video" | "comfyui" | "lyric_aligner";
export type SmokeTestMode = "connectivity" | "live_generate";
export type SmokeTestErrorType =
  | "MISSING_CONFIG"
  | "INVALID_URL"
  | "DNS_ERROR"
  | "CONNECTION_REFUSED"
  | "SSL_ERROR"
  | "TIMEOUT"
  | "AUTH_ERROR"
  | "RATE_LIMITED"
  | "ENDPOINT_NOT_FOUND"
  | "MODEL_NOT_FOUND"
  | "VALIDATION_ERROR"
  | "SERVER_ERROR"
  | "INVALID_RESPONSE"
  | "UNKNOWN_ERROR";

export interface ProviderSmokeTestRequest {
  readonly target: SmokeTestTarget;
  readonly mode: SmokeTestMode;
  readonly override?: ProvidersConfigUpdateRequest;
}

export interface ProviderSmokeTestResult {
  readonly target: SmokeTestTarget;
  readonly mode: SmokeTestMode;
  readonly ok: boolean;
  readonly latency_ms: number;
  readonly provider: string;
  readonly model: string;
  readonly http_status: number | null;
  readonly error_type: SmokeTestErrorType | null;
  readonly error_label: string | null;
  readonly suggestion: string | null;
  readonly summary: string;
  readonly available_models: readonly string[];
  readonly details: Readonly<Record<string, string | number | boolean>>;
}
