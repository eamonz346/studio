"""AI 供应商抽象协议（Protocol）、统一请求响应契约与分层异常体系。

核心功能与职责：
- 定义 `LlmProvider`、`ImageProvider`、`VideoProvider` 标准化接口，隔离厂商差异
- 定义 `ProviderError`、`ProviderConfigError`、`ProviderValidationError` 分级错误类型

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, Field


class ProviderError(RuntimeError):
    """Base error raised by external AI model provider adapters."""


class ProviderConfigError(ProviderError):
    """Raised when required provider URL, model, or API key is missing."""


class ProviderValidationError(ProviderError):
    """Raised on Fail-Fast pre-flight validation errors before any paid API call."""


class LlmMessage(BaseModel):
    """Single chat message passed to an OpenAI-compatible LLM endpoint."""

    role: Literal["system", "user", "assistant"]
    content: str


class LlmChatRequest(BaseModel):
    """LLM chat completion request."""

    messages: list[LlmMessage]
    temperature: float = Field(default=0.4, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    json_mode: bool = False
    reasoning_effort: str | None = None
    stream: bool = False


class LlmChatResponse(BaseModel):
    """LLM chat completion response."""

    model: str
    content: str
    reasoning_content: str | None = None
    raw_response: dict[str, object] = Field(default_factory=dict)


class LlmStreamDelta(BaseModel):
    """Single incremental text delta yielded while streaming an LLM completion."""

    channel: Literal["content", "reasoning"]
    text: str


class ImageReferenceInput(BaseModel):
    """Local reference image file passed to OpenAI Image edits endpoint."""

    asset_id: str | None = None
    file_path: Path
    mime_type: str = "image/png"


class ImageGenerationRequest(BaseModel):
    """Normalized OpenAI Image generation/edit request."""

    prompt: str = Field(min_length=1)
    aspect_ratio: str = "16:9"
    size: str | None = None
    quality: str | None = None
    reference_images: list[ImageReferenceInput] = Field(default_factory=list)


class ImageGenerationResult(BaseModel):
    """Image generation output bytes and metadata."""

    provider: str
    model: str
    image_bytes: bytes
    mime_type: str = "image/png"
    revised_prompt: str | None = None
    raw_response: dict[str, object] = Field(default_factory=dict)


VideoMediaRole = Literal[
    "first_frame",
    "last_frame",
    "reference_image",
    "reference_video",
    "reference_audio",
]


class VideoMediaInput(BaseModel):
    """Single multimodal input bound to a MiniMax H3 video generation request."""

    role: VideoMediaRole
    asset_id: str | None = None
    file_path: Path
    mime_type: str
    duration_ms: int | None = None
    file_size_bytes: int | None = None


class VideoGenerationRequest(BaseModel):
    """Normalized MiniMax H3 video generation request."""

    mode: Literal["FL2VA", "I2VA", "Ref2VA"]
    prompt: str = Field(min_length=1)
    duration_s: int = Field(ge=4, le=15)
    resolution: str = "480P"
    aspect_ratio: str = "16:9"
    seed: int | None = None
    trim_tail_frames: int | None = Field(default=None, ge=0)
    media_inputs: list[VideoMediaInput] = Field(default_factory=list)


class VideoTaskSubmission(BaseModel):
    """Result returned immediately after submitting an async H3 task."""

    provider: str
    model: str
    remote_task_id: str
    status: Literal["submitted", "running", "completed", "failed"] = "submitted"
    raw_request: dict[str, object] = Field(default_factory=dict)
    raw_response: dict[str, object] = Field(default_factory=dict)


class VideoTaskStatus(BaseModel):
    """Normalized polling status for an async MiniMax H3 video task."""

    remote_task_id: str
    status: Literal["submitted", "running", "completed", "failed"]
    video_url: str | None = None
    error_message: str | None = None
    raw_response: dict[str, object] = Field(default_factory=dict)


class LlmProvider(Protocol):
    """Abstract interface for LLM preprocessing & script writing."""

    provider_name: str
    model_name: str

    def chat(self, request: LlmChatRequest) -> LlmChatResponse:
        ...


class ImageProvider(Protocol):
    """Abstract interface for third-party OpenAI Image relay."""

    provider_name: str
    model_name: str

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        ...


class VideoProvider(Protocol):
    """Abstract interface for third-party MiniMax H3 video relay."""

    provider_name: str
    model_name: str

    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        ...

    def query_video_task(self, remote_task_id: str) -> VideoTaskStatus:
        ...

    def download_video(self, url: str) -> bytes:
        ...
