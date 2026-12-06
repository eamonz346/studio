"""Stage 5-7 AI 编剧、提示词优化、生图/生视频、批量队列与 MV 合成 Pydantic v2 契约。

核心功能与职责：
- 定义 `PerformanceVisualBible`、`StudioIr`、`ScriptStreamEvent`（SSE 事件联合类型）
- 定义单镜生图/生视频、DAG 批量队列创建与 Stage 7 就绪/合成/导出包请求响应模型

关联功能文档：
- features/06-mv-script-writer-and-prompt-compiler.md
- features/07-image-video-generation-service.md
- features/08-batch-generation-queue.md
- features/09-mv-assembly-and-export.md
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from studio.audio.schemas import ShotMode
from studio.db.schemas import (
    AssetRole,
    BatchQueueScope,
    GenerationJobRecord,
    MediaAssetRecord,
    MvCategory,
    MvScriptRecord,
    PerformanceSubtype,
    ShotPromptRecord,
)
from studio.subtitles.schemas import SubtitleRenderMode, SubtitleStyleConfig

VisualRetention = Literal[
    "fully_preserved",
    "partially_preserved",
    "attribute_transfer",
    "weak_reference",
]
AudioRetention = Literal[
    "fully_copy",
    "partially_copy",
    "reference",
    "weak_reference",
]


class PerformanceVisualBible(BaseModel):
    """Consistent visual style, performer, wardrobe, and stage setup across a Performance MV."""

    visual_style: str = "Cinematic 35mm film aesthetic, crisp stage contrast, shallow depth of field"
    performer_profile: str = ""
    wardrobe_and_styling: str = ""
    stage_environment: str = ""
    lighting_palette: str = ""
    camera_language: str = ""


class MatchedReferenceBinding(BaseModel):
    """Reference asset bound to a shot with explicit placeholder (<Picture N>, etc.)."""

    asset_id: str
    media_type: Literal["image", "video", "audio"]
    placeholder: str
    subject_tag: str = ""
    role_hint: str = ""
    retention: str = "fully_preserved"
    reason: str = ""


class StudioIrSegment(BaseModel):
    """Time-sliced shot beat inside Studio IR."""

    start_s: float = Field(ge=0.0)
    end_s: float = Field(gt=0.0)
    description: str
    dialogue_language: str | None = None
    dialogue_text: str | None = None
    speaker_tag: str = "(S1)"


class StudioIr(BaseModel):
    """Open-source structured intermediate representation compiled into MiniMax H3 Prompt."""

    mode: ShotMode = "Ref2VA"
    master_visual_style: str = ""
    summary: str = ""
    segments: list[StudioIrSegment] = Field(default_factory=list)
    bindings: list[MatchedReferenceBinding] = Field(default_factory=list)
    overall_soundscape: str = "Clean live stage ambience matching the performance."
    non_diegetic_music: str = "N/A"


class ScriptGenerateRequest(BaseModel):
    """Request to generate a Performance MV script & shot prompts using MiniMax M4."""

    track_id: str
    mv_category: MvCategory = "performance"
    performance_subtype: PerformanceSubtype = "singing_and_dancing"
    creative_brief: str = Field(default="", max_length=2000)
    preferred_asset_ids: list[str] = Field(default_factory=list)
    aspect_ratio: str = "16:9"


class PromptOptimizeRequest(BaseModel):
    """Request to optimize a raw prompt & match reference assets via MiniMax M4."""

    raw_prompt: str = Field(min_length=1, max_length=4000)
    shot_mode: ShotMode = "Ref2VA"
    target_purpose: Literal["image", "video", "both"] = "both"
    duration_s: int = Field(default=8, ge=4, le=15)
    mv_category: MvCategory = "performance"
    performance_subtype: PerformanceSubtype = "singing_and_dancing"
    lyric_text: str = ""
    candidate_asset_ids: list[str] = Field(default_factory=list)
    shot_prompt_id: str | None = None


class PromptOptimizeResult(BaseModel):
    """Optimized image/video prompts, matched reference bindings, and Studio IR."""

    optimized_image_prompt: str
    studio_ir: StudioIr
    video_prompt_compiled: str
    matched_bindings: list[MatchedReferenceBinding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    updated_shot_prompt: ShotPromptRecord | None = None


class ImageGenerateApiRequest(BaseModel):
    """Request to generate an image via third-party OpenAI Image relay and save to SQLite."""

    prompt: str = Field(min_length=1, max_length=4000)
    aspect_ratio: str = "16:9"
    size: str | None = None
    quality: str | None = None
    reference_asset_ids: list[str] = Field(default_factory=list)
    title: str | None = None
    role: AssetRole = "keyframe_first"
    track_id: str | None = None
    shot_id: str | None = None
    shot_prompt_id: str | None = None
    bind_slot: Literal["none", "first_frame", "last_frame"] = "none"
    tag_names: list[str] = Field(default_factory=list)


class ImageGenerateApiResponse(BaseModel):
    """Response returned after image generation and SQLite persistence."""

    job: GenerationJobRecord
    asset: MediaAssetRecord
    updated_shot_prompt: ShotPromptRecord | None = None


VideoEngine = Literal["minimax_h3_relay", "comfyui"]


class VideoGenerateApiRequest(BaseModel):
    """Request to submit a video job via MiniMax H3 relay or remote ComfyUI."""

    video_engine: VideoEngine = "minimax_h3_relay"
    track_id: str | None = None
    shot_id: str | None = None
    shot_prompt_id: str | None = None
    mode: ShotMode = "Ref2VA"
    prompt: str = Field(min_length=1, max_length=8000)
    duration_s: int = Field(default=8, ge=4, le=15)
    resolution: str = "480P"
    aspect_ratio: str = "16:9"
    seed: int | None = None
    trim_tail_frames: int | None = Field(default=None, ge=0)
    first_frame_asset_id: str | None = None
    last_frame_asset_id: str | None = None
    reference_asset_ids: list[str] = Field(default_factory=list)
    auto_slice_track_audio: bool = False
    audio_slice_start_ms: int | None = Field(default=None, ge=0)
    audio_slice_end_ms: int | None = Field(default=None, gt=0)


class VideoGenerateApiResponse(BaseModel):
    """Response after submitting or polling a MiniMax H3 video generation job."""

    job: GenerationJobRecord
    asset: MediaAssetRecord | None = None
    updated_shot_prompt: ShotPromptRecord | None = None


class ScriptGenerateResponse(BaseModel):
    """Response containing persisted MV script and its audit job."""

    script: MvScriptRecord
    job: GenerationJobRecord


class BatchQueueCreateRequest(BaseModel):
    """Request to enqueue a one-click batch generation queue from an existing MV script."""

    script_id: str
    scope: BatchQueueScope = "images_and_videos"
    video_engine: VideoEngine = "comfyui"
    resolution: str = "480P"
    aspect_ratio: str = "16:9"
    auto_slice_track_audio: bool = True
    auto_assemble_mv: bool = False
    skip_existing: bool = True
    image_concurrency: int = Field(default=2, ge=1, le=4)
    video_concurrency: int = Field(default=1, ge=1, le=3)


OutputResolutionPreset = Literal["native", "720p", "1080p"]
AudioSourceMode = Literal["original", "standardized_mp3"]


class MvAssemblyClipSpec(BaseModel):
    """Frame-exact assembly instruction for a single MV shot clip."""

    shot_id: str
    shot_index: int
    asset_id: str
    file_path: str
    music_start_ms: int
    music_end_ms: int
    target_frames: int
    source_frames: int
    trim_tail_frames: int
    pad_tail_frames: int
    width: int | None = None
    height: int | None = None


class MvAssemblyPlan(BaseModel):
    """Deterministic full-MV cut, pad, and stitch plan aligned to the 24fps H3 grid."""

    script_id: str
    track_id: str
    fps: int = 24
    output_width: int
    output_height: int
    total_shots: int
    ready_shots: int
    total_target_frames: int
    total_source_frames: int
    total_trimmed_frames: int
    expected_duration_ms: int
    missing_shot_ids: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    clips: list[MvAssemblyClipSpec] = Field(default_factory=list)


class MvAssemblyReadiness(BaseModel):
    """Pre-flight readiness report for assembling a full MV from an existing script."""

    ready: bool
    script_id: str
    track_id: str
    audio_available: bool
    original_audio_available: bool
    lyrics_available: bool
    total_lyrics_count: int = 0
    translated_lyrics_count: int = 0
    cached_master_available: bool = False
    plan: MvAssemblyPlan


class MvAssembleRequest(BaseModel):
    """Request to trim, stitch, and overlay lossless/original track audio into a full MV."""

    script_id: str
    output_resolution: OutputResolutionPreset = "native"
    audio_source: AudioSourceMode = "original"
    burn_lyrics: bool = False
    subtitle_config: SubtitleStyleConfig | None = None
    use_master_cache: bool = True
    title: str | None = None


class MvAssembleResponse(BaseModel):
    """Response returned after full MV assembly, FFmpeg muxing, and SQLite indexing."""

    job: GenerationJobRecord
    asset: MediaAssetRecord
    plan: MvAssemblyPlan
    audio_source_used: AudioSourceMode
    burned_lyrics: bool
    subtitle_mode_used: SubtitleRenderMode = "none"
    used_master_cache: bool = False


ScriptStreamStage = Literal["visual_bible", "shot_batch", "single_pass", "saving"]


class ShotDraftPreview(BaseModel):
    """Incremental compiled shot preview emitted before the full script is persisted."""

    shot_id: str
    shot_index: int
    shot_mode: str
    performance_focus: str
    performance_action: str
    camera_direction: str
    lighting_mood: str
    image_prompt_first: str
    image_prompt_last: str
    studio_ir: StudioIr
    video_prompt_compiled: str
    matched_assets: list[MatchedReferenceBinding] = Field(default_factory=list)


class ScriptStreamStartedEvent(BaseModel):
    """Initial SSE event announcing a script generation session."""

    type: Literal["started"] = "started"
    job_id: str
    track_id: str
    total_shots: int
    total_batches: int
    mode: Literal["single", "chunked"]
    model: str


class ScriptStreamStageEvent(BaseModel):
    """Progress transition event for Visual Bible, batch writing, or saving."""

    type: Literal["stage"] = "stage"
    stage: ScriptStreamStage
    label: str
    step_index: int
    total_steps: int
    batch_index: int = 0
    total_batches: int = 1
    shot_range: list[int] = Field(default_factory=list)
    attempt: int = 1


class ScriptStreamDeltaEvent(BaseModel):
    """Incremental LLM reasoning/content token delta event."""

    type: Literal["delta"] = "delta"
    stage: ScriptStreamStage
    batch_index: int = 0
    channel: Literal["content", "reasoning"]
    text: str


class ScriptStreamRetryEvent(BaseModel):
    """Retry notification when an LLM batch call or JSON extraction retries."""

    type: Literal["retry"] = "retry"
    stage: ScriptStreamStage
    batch_index: int = 0
    attempt: int
    max_attempts: int
    reason: str


class ScriptStreamVisualBibleEvent(BaseModel):
    """Visual Bible + Script Summary emitted as soon as Phase 1 finishes."""

    type: Literal["visual_bible"] = "visual_bible"
    visual_bible: PerformanceVisualBible
    script_summary: dict[str, object] = Field(default_factory=dict)
    model: str


class ScriptStreamShotsBatchEvent(BaseModel):
    """Batch of compiled shot previews emitted after each LLM batch."""

    type: Literal["shots_batch"] = "shots_batch"
    batch_index: int
    total_batches: int
    completed_shots: int
    total_shots: int
    shots: list[ShotDraftPreview]


class ScriptStreamCompletedEvent(BaseModel):
    """Terminal SSE event containing persisted MvScriptRecord and completed job."""

    type: Literal["completed"] = "completed"
    script: MvScriptRecord
    job: GenerationJobRecord


class ScriptStreamErrorEvent(BaseModel):
    """Terminal SSE event emitted when generation fails."""

    type: Literal["error"] = "error"
    message: str
    job_id: str | None = None


ScriptStreamEvent = (
    ScriptStreamStartedEvent
    | ScriptStreamStageEvent
    | ScriptStreamDeltaEvent
    | ScriptStreamRetryEvent
    | ScriptStreamVisualBibleEvent
    | ScriptStreamShotsBatchEvent
    | ScriptStreamCompletedEvent
    | ScriptStreamErrorEvent
)
