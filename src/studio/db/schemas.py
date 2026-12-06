"""SQLite 媒体资产、标签同义词、剧本与生成账本 Pydantic v2 数据契约。

核心功能与职责：
- 定义 `MediaAssetRecord`、`TagRecord`、`TagAliasRecord` 与创建/更新请求模型
- 定义 `MvScriptRecord`、`ShotPromptRecord`、`GenerationJobRecord` 及批量队列模型

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

MediaType = Literal["image", "video", "audio"]
AssetOrigin = Literal["imported", "generated", "derived"]
AssetRole = Literal[
    "character",
    "scene",
    "style",
    "prop",
    "costume",
    "keyframe_first",
    "keyframe_last",
    "shot_video",
    "full_mv",
    "reference_video",
    "reference_audio",
    "general",
]
TagCategory = Literal[
    "character",
    "scene",
    "style",
    "action",
    "lighting",
    "costume",
    "general",
]
MvCategory = Literal["performance", "narrative", "scenery", "experimental"]
PerformanceSubtype = Literal["singing", "dancing", "singing_and_dancing"]
JobType = Literal[
    "llm_script", "llm_prompt_match", "image_generate", "video_generate", "mv_assemble"
]
JobStatus = Literal["pending", "submitted", "running", "completed", "failed"]
BatchQueueScope = Literal["images_only", "videos_only", "images_and_videos"]
BatchQueueStatus = Literal[
    "pending", "running", "paused", "completed", "completed_with_errors", "cancelled"
]
BatchTaskKind = Literal["image_first", "image_last", "video", "mv_assemble"]
BatchTaskStatus = Literal[
    "queued",
    "waiting_dependency",
    "running",
    "polling",
    "completed",
    "failed",
    "skipped",
    "cancelled",
]


class TagAliasRecord(BaseModel):
    """Synonym or alias mapped to a canonical tag."""

    alias_id: str
    tag_id: str
    alias_name: str
    normalized_alias: str


class TagRecord(BaseModel):
    """Canonical tag with its synonym aliases for asset matching."""

    tag_id: str
    canonical_name: str
    category: TagCategory = "general"
    description: str = ""
    aliases: list[TagAliasRecord] = Field(default_factory=list)
    created_at: str


class TagCreateRequest(BaseModel):
    """Payload to create a canonical tag with optional initial aliases."""

    canonical_name: str = Field(min_length=1, max_length=64)
    category: TagCategory = "general"
    description: str = Field(default="", max_length=300)
    aliases: list[str] = Field(default_factory=list)


class TagAliasCreateRequest(BaseModel):
    """Payload to add a synonym alias to an existing canonical tag."""

    alias_name: str = Field(min_length=1, max_length=64)


class MediaAssetRecord(BaseModel):
    """Persisted media asset (imported reference or AI-generated image/video/audio)."""

    asset_id: str
    media_type: MediaType
    origin: AssetOrigin
    role: AssetRole = "general"
    title: str
    description: str = ""
    file_path: str
    file_url: str
    mime_type: str
    sha256: str
    file_size_bytes: int = Field(ge=0)
    width: int | None = None
    height: int | None = None
    aspect_ratio: str | None = None
    duration_ms: int | None = None
    fps: float | None = None
    frame_count: int | None = None
    track_id: str | None = None
    shot_id: str | None = None
    provider: str | None = None
    model: str | None = None
    prompt_used: str | None = None
    source_asset_ids: list[str] = Field(default_factory=list)
    tags: list[TagRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str


class MediaAssetUpdateRequest(BaseModel):
    """Partial update payload for a stored media asset."""

    title: str | None = Field(default=None, min_length=1, max_length=160)
    description: str | None = Field(default=None, max_length=1000)
    role: AssetRole | None = None
    tag_ids: list[str] | None = None
    tag_names: list[str] | None = None


class GenerationJobRecord(BaseModel):
    """Audit ledger entry for LLM, Image, and Video generation jobs."""

    job_id: str
    job_type: JobType
    provider: str
    model: str
    status: JobStatus
    track_id: str | None = None
    shot_id: str | None = None
    script_id: str | None = None
    remote_task_id: str | None = None
    request_payload: dict[str, object] = Field(default_factory=dict)
    response_payload: dict[str, object] = Field(default_factory=dict)
    output_asset_id: str | None = None
    error_message: str | None = None
    created_at: str
    updated_at: str
    completed_at: str | None = None


class ShotPromptRecord(BaseModel):
    """Persisted shot-level prompt, Studio IR, matched references, and selected outputs."""

    shot_prompt_id: str
    script_id: str
    track_id: str
    shot_id: str
    shot_index: int = Field(ge=1)
    shot_mode: str
    performance_focus: str = ""
    performance_action: str = ""
    camera_direction: str = ""
    lighting_mood: str = ""
    image_prompt_first: str = ""
    image_prompt_last: str = ""
    studio_ir: dict[str, object] = Field(default_factory=dict)
    video_prompt_compiled: str = ""
    matched_assets: list[dict[str, object]] = Field(default_factory=list)
    selected_first_frame_asset_id: str | None = None
    selected_last_frame_asset_id: str | None = None
    selected_video_asset_id: str | None = None
    created_at: str
    updated_at: str


class ShotPromptUpdateRequest(BaseModel):
    """Partial update payload for user edits on a shot prompt."""

    shot_mode: str | None = None
    performance_focus: str | None = None
    performance_action: str | None = None
    camera_direction: str | None = None
    lighting_mood: str | None = None
    image_prompt_first: str | None = None
    image_prompt_last: str | None = None
    studio_ir: dict[str, object] | None = None
    video_prompt_compiled: str | None = None
    matched_assets: list[dict[str, object]] | None = None
    selected_first_frame_asset_id: str | None = None
    selected_last_frame_asset_id: str | None = None
    selected_video_asset_id: str | None = None


class MvScriptRecord(BaseModel):
    """Persisted MV script & visual bible generated for a track."""

    script_id: str
    track_id: str
    mv_category: MvCategory
    performance_subtype: PerformanceSubtype | None = None
    creative_brief: str = ""
    visual_bible: dict[str, object] = Field(default_factory=dict)
    script_summary: dict[str, object] = Field(default_factory=dict)
    llm_model: str
    shots: list[ShotPromptRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str


class BatchQueueItemRecord(BaseModel):
    """Single image or video execution task inside a persisted BatchQueue."""

    item_id: str
    queue_id: str
    position: int = Field(ge=0)
    shot_prompt_id: str
    shot_id: str
    shot_index: int = Field(ge=1)
    task_kind: BatchTaskKind
    depends_on_item_ids: list[str] = Field(default_factory=list)
    status: BatchTaskStatus
    job_id: str | None = None
    output_asset_id: str | None = None
    error_message: str | None = None
    attempts: int = Field(default=0, ge=0)
    created_at: str
    updated_at: str
    completed_at: str | None = None


class BatchQueueRecord(BaseModel):
    """Persisted one-click batch generation queue with ordered dependency items."""

    queue_id: str
    script_id: str
    track_id: str
    scope: BatchQueueScope
    video_engine: str
    resolution: str
    aspect_ratio: str
    auto_slice_track_audio: bool
    auto_assemble_mv: bool = False
    skip_existing: bool
    image_concurrency: int = Field(ge=1, le=4)
    video_concurrency: int = Field(ge=1, le=3)
    status: BatchQueueStatus
    total_items: int = 0
    pending_count: int = 0
    running_count: int = 0
    completed_count: int = 0
    failed_count: int = 0
    skipped_count: int = 0
    cancelled_count: int = 0
    created_at: str
    updated_at: str
    completed_at: str | None = None
    items: list[BatchQueueItemRecord] = Field(default_factory=list)
