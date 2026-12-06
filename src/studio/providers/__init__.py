"""可插拔 AI 服务供应商适配层导出包。

核心功能与职责：
- 导出 `LlmProvider`/`ImageProvider`/`VideoProvider` 抽象协议、异常与请求响应模型
- 导出 MiniMax M4、OpenAI Image、MiniMax H3、ComfyUI 与 FireRed 适配器及冒烟工具

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from studio.providers.base import (
    ImageGenerationRequest,
    ImageGenerationResult,
    ImageProvider,
    LlmChatRequest,
    LlmChatResponse,
    LlmMessage,
    LlmProvider,
    ProviderConfigError,
    ProviderError,
    ProviderValidationError,
    VideoGenerationRequest,
    VideoMediaInput,
    VideoProvider,
    VideoTaskStatus,
    VideoTaskSubmission,
)
from studio.providers.comfyui_video import (
    ComfyUIVideoProvider,
    render_comfyui_workflow,
    resolve_comfyui_dimensions,
)
from studio.providers.lyric_aligner import (
    FireRedAlignArtifacts,
    FireRedHealthInfo,
    FireRedSeparateArtifacts,
    LyricAlignerClient,
    build_firered_auth_headers,
    compute_firered_cache_fingerprint,
    parse_firered_align_lines,
    resolve_firered_url,
)
from studio.providers.minimax_h3 import (
    MiniMaxH3RelayProvider,
    build_h3_create_payload,
    validate_video_request,
)
from studio.providers.minimax_m4 import MiniMaxM4LlmProvider, extract_json_object
from studio.providers.openai_image import (
    OpenAIImageRelayProvider,
    resolve_openai_image_size,
)
from studio.providers.smoke_test import (
    ModelCapabilityCategory,
    ProviderSmokeTestRequest,
    ProviderSmokeTestResult,
    SmokeTestErrorType,
    classify_model_capability,
    run_provider_smoke_test,
)

__all__ = [
    "ComfyUIVideoProvider",
    "FireRedAlignArtifacts",
    "FireRedHealthInfo",
    "FireRedSeparateArtifacts",
    "ImageGenerationRequest",
    "ImageGenerationResult",
    "ImageProvider",
    "LlmChatRequest",
    "LlmChatResponse",
    "LlmMessage",
    "LlmProvider",
    "LyricAlignerClient",
    "MiniMaxH3RelayProvider",
    "MiniMaxM4LlmProvider",
    "ModelCapabilityCategory",
    "OpenAIImageRelayProvider",
    "ProviderConfigError",
    "ProviderError",
    "ProviderSmokeTestRequest",
    "ProviderSmokeTestResult",
    "ProviderValidationError",
    "SmokeTestErrorType",
    "VideoGenerationRequest",
    "VideoMediaInput",
    "VideoProvider",
    "VideoTaskStatus",
    "VideoTaskSubmission",
    "build_firered_auth_headers",
    "build_h3_create_payload",
    "classify_model_capability",
    "compute_firered_cache_fingerprint",
    "extract_json_object",
    "parse_firered_align_lines",
    "render_comfyui_workflow",
    "resolve_comfyui_dimensions",
    "resolve_firered_url",
    "resolve_openai_image_size",
    "run_provider_smoke_test",
    "validate_video_request",
]
