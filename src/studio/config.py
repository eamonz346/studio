"""全系统运行时配置管理、多供应商覆盖持久化、就绪状态报告与日志脱敏模块。

核心功能与职责：
- 从 `.env` 加载 LLM、生图、MiniMax H3 视频、ComfyUI 与 FireRed 歌词对齐服务配置
- 支持 `provider_config.json` 热覆盖读写、API Key 脱敏展示及空字符串保留/显式清空
- 内置兼容 MiniMax H3 17n+5 帧网格的默认 ComfyUI 工作流 JSON 模板与就绪度汇总

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field

from studio.audio.schemas import H3RoundingMode

PROVIDER_CONFIG_FILENAME = "provider_config.json"

VideoPayloadFormat = Literal["v2_content", "flat_relay"]
VideoMediaTransport = Literal["data_uri", "public_url"]
VideoRatioField = Literal["ratio", "aspect_ratio"]
ComfyUIAuthMode = Literal["auto", "basic", "login_form", "multi_user"]
LyricPuncBackend = Literal["funasr", "firered", "none"]

DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON = json.dumps(
    {
        "11": {
            "class_type": "CLIPLoader",
            "inputs": {
                "clip_name": "MiniMax-H3/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
                "device": "default",
                "type": "minimax",
            },
        },
        "12": {
            "class_type": "VAELoader",
            "inputs": {
                "vae_name": "MiniMax-H3/minimax_h3_video_vae_fp16.safetensors",
            },
        },
        "14": {
            "class_type": "UNETLoader",
            "inputs": {
                "unet_name": "{{model}}",
                "weight_dtype": "default",
            },
        },
        "16": {
            "class_type": "MiniMaxH3MemoryEfficientSageAttentionPatch",
            "inputs": {"model": ["14", 0]},
        },
        "19": {
            "class_type": "ModelAttentionBackend",
            "inputs": {
                "attention": "pytorch attention",
                "model": ["16", 0],
            },
        },
        "18": {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {
                "lora_name": "MiniMax_h3/lightx2v/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
                "model": ["19", 0],
                "strength_model": 1.0,
            },
        },
        "21": {
            "class_type": "LoadImage",
            "inputs": {
                "image": "{{first_frame}}",
                "upload": "image",
            },
        },
        "1": {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": ["21", 0],
                "megapixels": 0.4,
                "resolution_steps": 32,
                "upscale_method": "nearest-exact",
            },
        },
        "22": {
            "class_type": "LoadImage",
            "inputs": {
                "image": "{{last_frame}}",
                "upload": "image",
            },
        },
        "22_scale": {
            "class_type": "ImageScaleToTotalPixels",
            "inputs": {
                "image": ["22", 0],
                "megapixels": 0.4,
                "resolution_steps": 32,
                "upscale_method": "nearest-exact",
            },
        },
        "17": {
            "class_type": "MiniMaxH3ImageToVideo",
            "inputs": {
                "clip": ["11", 0],
                "vae": ["12", 0],
                "prompt": "{{prompt}}",
                "width": "{{width}}",
                "height": "{{height}}",
                "length": "{{h3_frame_count}}",
                "first_frame": ["1", 0],
                "last_frame": ["22_scale", 0],
            },
        },
        "7": {
            "class_type": "BasicGuider",
            "inputs": {
                "model": ["18", 0],
                "conditioning": ["17", 0],
            },
        },
        "8": {
            "class_type": "RandomNoise",
            "inputs": {"noise_seed": "{{seed}}"},
        },
        "5": {
            "class_type": "KSamplerSelect",
            "inputs": {"sampler_name": "res_multistep"},
        },
        "15": {
            "class_type": "BasicScheduler",
            "inputs": {
                "model": ["18", 0],
                "scheduler": "simple",
                "steps": 8,
                "denoise": 1.0,
            },
        },
        "6": {
            "class_type": "SamplerCustomAdvanced",
            "inputs": {
                "noise": ["8", 0],
                "guider": ["7", 0],
                "sampler": ["5", 0],
                "sigmas": ["15", 0],
                "latent_image": ["17", 1],
            },
        },
        "4": {
            "class_type": "VAEDecode",
            "inputs": {
                "samples": ["6", 0],
                "vae": ["12", 0],
            },
        },
        "9": {
            "class_type": "CreateVideo",
            "inputs": {
                "images": ["4", 0],
                "fps": "{{fps}}",
                "bit_depth": 8,
            },
        },
        "27": {
            "class_type": "SaveVideo",
            "inputs": {
                "video": ["9", 0],
                "filename_prefix": "video/MiniMax_H3_studio",
                "format": "auto",
                "codec": "h264",
                "codec.encoding": "auto",
            },
        },
    },
    ensure_ascii=False,
    indent=2,
)


def get_provider_config_path(workspace_dir: Path) -> Path:
    """Return path to workspace-local persisted provider configuration JSON."""
    return workspace_dir / PROVIDER_CONFIG_FILENAME


def mask_api_key(api_key: str) -> str:
    """Mask an API key for safe display in API responses and UI."""
    clean = api_key.strip()
    if not clean:
        return ""
    if len(clean) <= 8:
        return "****"
    return f"{clean[:3]}***{clean[-4:]}"


class LlmProviderConfig(BaseModel):
    """Configuration for MiniMax M4 OpenAI-compatible LLM endpoint."""

    base_url: str = "https://api.minimax.io/v1"
    api_key: str = ""
    model: str = "MiniMax-M4"
    reasoning_effort: str | None = None
    timeout_s: float = Field(default=120.0, gt=0.0)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url.strip() and self.api_key.strip() and self.model.strip())


class ImageProviderConfig(BaseModel):
    """Configuration for third-party OpenAI Image relay endpoint."""

    base_url: str = ""
    api_key: str = ""
    model: str = "gpt-image-1"
    timeout_s: float = Field(default=120.0, gt=0.0)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url.strip() and self.api_key.strip() and self.model.strip())


class VideoProviderConfig(BaseModel):
    """Configuration for third-party MiniMax H3 video relay endpoint."""

    base_url: str = ""
    api_key: str = ""
    model: str = "MiniMax-H3"
    payload_format: VideoPayloadFormat = "v2_content"
    create_path: str = "/v2/video_generation"
    query_path_template: str = "/v2/query/video_generation/{task_id}"
    ratio_field: VideoRatioField = "ratio"
    supports_audio_url: bool = True
    rounding_mode: H3RoundingMode = "ceil"
    default_resolution: str = "480P"
    media_transport: VideoMediaTransport = "data_uri"
    public_base_url: str = ""
    timeout_s: float = Field(default=120.0, gt=0.0)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url.strip() and self.api_key.strip() and self.model.strip())


class ComfyUIProviderConfig(BaseModel):
    """Configuration for remote ComfyUI server protected by username/password login."""

    base_url: str = ""
    auth_mode: ComfyUIAuthMode = "auto"
    username: str = ""
    password: str = ""
    login_path: str = "/login"
    model: str = ""
    default_resolution: str = "480P"
    default_fps: int = Field(default=24, ge=1, le=120)
    workflow_template_json: str = DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON
    timeout_s: float = Field(default=120.0, gt=0.0)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url.strip() and self.username.strip() and self.password.strip())


class LyricAlignerProviderConfig(BaseModel):
    """Configuration for remote Lyric Aligner FireRed v0.2.0 microservice."""

    base_url: str = ""
    api_key: str = ""
    uvr_model: str = "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
    asr_backend: str = "firered2"
    punc_backend: LyricPuncBackend = "funasr"
    language: str = "auto"
    device: str = "cuda"
    correct_with_ref: bool = True
    poll_interval_s: float = Field(default=2.0, gt=0.1, le=30.0)
    timeout_s: float = Field(default=600.0, gt=0.0)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url.strip())


class StudioSettings(BaseModel):
    """Top-level Studio backend runtime configuration."""

    workspace_dir: Path = Path("workspace")
    db_path: Path = Path("workspace/studio.db")
    llm: LlmProviderConfig = Field(default_factory=LlmProviderConfig)
    image: ImageProviderConfig = Field(default_factory=ImageProviderConfig)
    video: VideoProviderConfig = Field(default_factory=VideoProviderConfig)
    comfyui: ComfyUIProviderConfig = Field(default_factory=ComfyUIProviderConfig)
    lyric_aligner: LyricAlignerProviderConfig = Field(default_factory=LyricAlignerProviderConfig)


class ProviderStatusItem(BaseModel):
    """Public non-secret provider readiness summary."""

    provider_id: str
    display_name: str
    configured: bool
    model: str
    base_url_configured: bool
    extra: dict[str, str | bool] = Field(default_factory=dict)


class ProvidersStatusResponse(BaseModel):
    """Status inventory of LLM, Image, MiniMax H3 Video, ComfyUI Video, and FireRed providers."""

    llm: ProviderStatusItem
    image: ProviderStatusItem
    video: ProviderStatusItem
    comfyui: ProviderStatusItem
    lyric_aligner: ProviderStatusItem


class LlmProviderPublicConfig(BaseModel):
    """Public non-secret view of LLM provider settings."""

    base_url: str
    model: str
    reasoning_effort: str | None = None
    timeout_s: float
    api_key_set: bool
    api_key_masked: str


class ImageProviderPublicConfig(BaseModel):
    """Public non-secret view of Image provider settings."""

    base_url: str
    model: str
    timeout_s: float
    api_key_set: bool
    api_key_masked: str


class VideoProviderPublicConfig(BaseModel):
    """Public non-secret view of Video provider settings."""

    base_url: str
    model: str
    payload_format: VideoPayloadFormat
    create_path: str
    query_path_template: str
    ratio_field: VideoRatioField
    supports_audio_url: bool
    rounding_mode: H3RoundingMode
    default_resolution: str
    media_transport: VideoMediaTransport
    public_base_url: str
    timeout_s: float
    api_key_set: bool
    api_key_masked: str


class ComfyUIProviderPublicConfig(BaseModel):
    """Public non-secret view of remote ComfyUI provider settings."""

    base_url: str
    auth_mode: ComfyUIAuthMode
    username: str
    password_set: bool
    password_masked: str
    login_path: str
    model: str
    default_resolution: str
    default_fps: int
    workflow_template_json: str
    timeout_s: float


class LyricAlignerProviderPublicConfig(BaseModel):
    """Public non-secret view of remote Lyric Aligner FireRed settings."""

    base_url: str
    uvr_model: str
    asr_backend: str
    punc_backend: LyricPuncBackend
    language: str
    device: str
    correct_with_ref: bool
    poll_interval_s: float
    timeout_s: float
    api_key_set: bool
    api_key_masked: str


class ProvidersConfigPublicResponse(BaseModel):
    """Sanitized provider configuration returned to frontend UI."""

    llm: LlmProviderPublicConfig
    image: ImageProviderPublicConfig
    video: VideoProviderPublicConfig
    comfyui: ComfyUIProviderPublicConfig
    lyric_aligner: LyricAlignerProviderPublicConfig
    storage_file: str


class LlmProviderConfigUpdate(BaseModel):
    """Partial/full update payload for MiniMax M4 LLM settings."""

    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    model: str | None = None
    reasoning_effort: str | None = None
    timeout_s: float | None = Field(default=None, gt=0.0)


class ImageProviderConfigUpdate(BaseModel):
    """Partial/full update payload for OpenAI Image relay settings."""

    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    model: str | None = None
    timeout_s: float | None = Field(default=None, gt=0.0)


class VideoProviderConfigUpdate(BaseModel):
    """Partial/full update payload for MiniMax H3 video relay settings."""

    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    model: str | None = None
    payload_format: VideoPayloadFormat | None = None
    create_path: str | None = None
    query_path_template: str | None = None
    ratio_field: VideoRatioField | None = None
    supports_audio_url: bool | None = None
    rounding_mode: H3RoundingMode | None = None
    default_resolution: str | None = None
    media_transport: VideoMediaTransport | None = None
    public_base_url: str | None = None
    timeout_s: float | None = Field(default=None, gt=0.0)


class ComfyUIProviderConfigUpdate(BaseModel):
    """Partial/full update payload for remote ComfyUI settings."""

    base_url: str | None = None
    auth_mode: ComfyUIAuthMode | None = None
    username: str | None = None
    password: str | None = None
    clear_password: bool = False
    login_path: str | None = None
    model: str | None = None
    default_resolution: str | None = None
    default_fps: int | None = Field(default=None, ge=1, le=120)
    workflow_template_json: str | None = None
    timeout_s: float | None = Field(default=None, gt=0.0)


class LyricAlignerProviderConfigUpdate(BaseModel):
    """Partial/full update payload for remote Lyric Aligner FireRed settings."""

    base_url: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    uvr_model: str | None = None
    asr_backend: str | None = None
    punc_backend: LyricPuncBackend | None = None
    language: str | None = None
    device: str | None = None
    correct_with_ref: bool | None = None
    poll_interval_s: float | None = Field(default=None, gt=0.1, le=30.0)
    timeout_s: float | None = Field(default=None, gt=0.0)


class ProvidersConfigUpdateRequest(BaseModel):
    """Payload to update one or more AI provider configurations from the UI."""

    llm: LlmProviderConfigUpdate | None = None
    image: ImageProviderConfigUpdate | None = None
    video: VideoProviderConfigUpdate | None = None
    comfyui: ComfyUIProviderConfigUpdate | None = None
    lyric_aligner: LyricAlignerProviderConfigUpdate | None = None


class ProvidersConfigSaveResponse(BaseModel):
    """Response returned after saving and hot-reloading provider configurations."""

    config: ProvidersConfigPublicResponse
    status: ProvidersStatusResponse


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_float(raw: str | None, default: float) -> float:
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        return default
    return value if value > 0.0 else default


def load_settings(workspace_dir: Path | None = None) -> StudioSettings:
    """Load Studio settings from environment variables (.env loaded non-destructively)."""
    load_dotenv(override=False)

    resolved_workspace = (
        workspace_dir
        if workspace_dir is not None
        else Path(os.environ.get("STUDIO_WORKSPACE_DIR", "workspace"))
    )
    raw_db_path = os.environ.get("STUDIO_DB_PATH", "").strip()
    resolved_db_path = Path(raw_db_path) if raw_db_path else resolved_workspace / "studio.db"

    reasoning_effort_raw = os.environ.get("MINIMAX_LLM_REASONING_EFFORT", "").strip()
    payload_format_raw = os.environ.get("VIDEO_API_PAYLOAD_FORMAT", "v2_content").strip()
    payload_format: VideoPayloadFormat = (
        "flat_relay" if payload_format_raw == "flat_relay" else "v2_content"
    )
    ratio_field_raw = os.environ.get("VIDEO_API_RATIO_FIELD", "ratio").strip()
    ratio_field: VideoRatioField = "aspect_ratio" if ratio_field_raw == "aspect_ratio" else "ratio"
    rounding_raw = os.environ.get("VIDEO_API_ROUNDING_MODE", "ceil").strip()
    rounding_mode: H3RoundingMode = "round" if rounding_raw == "round" else "ceil"
    transport_raw = os.environ.get("VIDEO_API_MEDIA_TRANSPORT", "data_uri").strip()
    media_transport: VideoMediaTransport = (
        "public_url" if transport_raw == "public_url" else "data_uri"
    )

    comfy_auth_raw = os.environ.get("COMFYUI_AUTH_MODE", "auto").strip()
    comfy_auth: ComfyUIAuthMode = (
        comfy_auth_raw
        if comfy_auth_raw in ("auto", "basic", "login_form", "multi_user")
        else "auto"
    )  # type: ignore[assignment]
    try:
        comfy_fps = max(1, min(120, int(os.environ.get("COMFYUI_DEFAULT_FPS", "24").strip() or "24")))
    except ValueError:
        comfy_fps = 24

    punc_raw = os.environ.get("LYRIC_ALIGNER_PUNC_BACKEND", "funasr").strip().lower()
    lyric_punc_backend: LyricPuncBackend = (
        punc_raw if punc_raw in ("funasr", "firered", "none") else "funasr"
    )  # type: ignore[assignment]
    lyric_poll_interval = min(
        30.0,
        max(0.2, _parse_float(os.environ.get("LYRIC_ALIGNER_POLL_INTERVAL_S"), 2.0)),
    )

    settings = StudioSettings(
        workspace_dir=resolved_workspace,
        db_path=resolved_db_path,
        llm=LlmProviderConfig(
            base_url=os.environ.get("MINIMAX_LLM_BASE_URL", "https://api.minimax.io/v1").strip(),
            api_key=os.environ.get("MINIMAX_LLM_API_KEY", "").strip(),
            model=os.environ.get("MINIMAX_LLM_MODEL", "MiniMax-M4").strip() or "MiniMax-M4",
            reasoning_effort=reasoning_effort_raw or None,
            timeout_s=_parse_float(os.environ.get("MINIMAX_LLM_TIMEOUT_S"), 120.0),
        ),
        image=ImageProviderConfig(
            base_url=os.environ.get("IMAGE_API_BASE_URL", "").strip(),
            api_key=os.environ.get("IMAGE_API_KEY", "").strip(),
            model=os.environ.get("IMAGE_API_MODEL", "gpt-image-1").strip() or "gpt-image-1",
            timeout_s=_parse_float(os.environ.get("IMAGE_API_TIMEOUT_S"), 120.0),
        ),
        video=VideoProviderConfig(
            base_url=os.environ.get("VIDEO_API_BASE_URL", "").strip(),
            api_key=os.environ.get("VIDEO_API_KEY", "").strip(),
            model=os.environ.get("VIDEO_API_MODEL", "MiniMax-H3").strip() or "MiniMax-H3",
            payload_format=payload_format,
            create_path=(
                os.environ.get("VIDEO_API_CREATE_PATH", "/v2/video_generation").strip()
                or "/v2/video_generation"
            ),
            query_path_template=(
                os.environ.get(
                    "VIDEO_API_QUERY_PATH_TEMPLATE",
                    "/v2/query/video_generation/{task_id}",
                ).strip()
                or "/v2/query/video_generation/{task_id}"
            ),
            ratio_field=ratio_field,
            supports_audio_url=_parse_bool(
                os.environ.get("VIDEO_API_SUPPORTS_AUDIO_URL"), True
            ),
            rounding_mode=rounding_mode,
            default_resolution=(
                os.environ.get("VIDEO_API_DEFAULT_RESOLUTION", "480P").strip() or "480P"
            ),
            media_transport=media_transport,
            public_base_url=os.environ.get("STUDIO_PUBLIC_BASE_URL", "").strip(),
            timeout_s=_parse_float(os.environ.get("VIDEO_API_TIMEOUT_S"), 120.0),
        ),
        comfyui=ComfyUIProviderConfig(
            base_url=os.environ.get("COMFYUI_BASE_URL", "").strip(),
            auth_mode=comfy_auth,
            username=os.environ.get("COMFYUI_USERNAME", "").strip(),
            password=os.environ.get("COMFYUI_PASSWORD", "").strip(),
            login_path=(
                os.environ.get("COMFYUI_LOGIN_PATH", "/login").strip() or "/login"
            ),
            model=os.environ.get("COMFYUI_MODEL", "").strip(),
            default_resolution=(
                os.environ.get("COMFYUI_DEFAULT_RESOLUTION", "480P").strip() or "480P"
            ),
            default_fps=comfy_fps,
            timeout_s=_parse_float(os.environ.get("COMFYUI_TIMEOUT_S"), 120.0),
        ),
        lyric_aligner=LyricAlignerProviderConfig(
            base_url=os.environ.get("LYRIC_ALIGNER_BASE_URL", "").strip(),
            api_key=os.environ.get("LYRIC_ALIGNER_API_KEY", "").strip(),
            uvr_model=(
                os.environ.get(
                    "LYRIC_ALIGNER_UVR_MODEL",
                    "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
                ).strip()
                or "model_bs_roformer_ep_317_sdr_12.9755.ckpt"
            ),
            asr_backend=os.environ.get("LYRIC_ALIGNER_ASR_BACKEND", "firered2").strip() or "firered2",
            punc_backend=lyric_punc_backend,
            language=os.environ.get("LYRIC_ALIGNER_LANGUAGE", "auto").strip() or "auto",
            device=os.environ.get("LYRIC_ALIGNER_DEVICE", "cuda").strip() or "cuda",
            correct_with_ref=_parse_bool(
                os.environ.get("LYRIC_ALIGNER_CORRECT_WITH_REF"), True
            ),
            poll_interval_s=lyric_poll_interval,
            timeout_s=_parse_float(os.environ.get("LYRIC_ALIGNER_TIMEOUT_S"), 600.0),
        ),
    )

    overrides = load_provider_overrides(resolved_workspace)
    if overrides:
        settings = _merge_provider_overrides(settings, overrides)
    return settings


def _resolve_updated_api_key(
    current_key: str,
    new_key: str | None,
    clear_api_key: bool,
) -> str:
    if clear_api_key:
        return ""
    if new_key is not None and new_key.strip():
        return new_key.strip()
    return current_key


def _merge_provider_overrides(
    settings: StudioSettings,
    overrides: dict[str, dict[str, object]],
) -> StudioSettings:
    llm_raw = overrides.get("llm")
    image_raw = overrides.get("image")
    video_raw = overrides.get("video")
    comfy_raw = overrides.get("comfyui")
    lyric_raw = overrides.get("lyric_aligner")
    update_req = ProvidersConfigUpdateRequest(
        llm=LlmProviderConfigUpdate.model_validate(llm_raw) if isinstance(llm_raw, dict) else None,
        image=(
            ImageProviderConfigUpdate.model_validate(image_raw)
            if isinstance(image_raw, dict)
            else None
        ),
        video=(
            VideoProviderConfigUpdate.model_validate(video_raw)
            if isinstance(video_raw, dict)
            else None
        ),
        comfyui=(
            ComfyUIProviderConfigUpdate.model_validate(comfy_raw)
            if isinstance(comfy_raw, dict)
            else None
        ),
        lyric_aligner=(
            LyricAlignerProviderConfigUpdate.model_validate(lyric_raw)
            if isinstance(lyric_raw, dict)
            else None
        ),
    )
    return apply_provider_update(settings, update_req)


def load_provider_overrides(workspace_dir: Path) -> dict[str, dict[str, object]]:
    """Load persisted provider config overrides from workspace/provider_config.json."""
    config_path = get_provider_config_path(workspace_dir)
    if not config_path.exists():
        return {}
    try:
        raw = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    result: dict[str, dict[str, object]] = {}
    for key in ("llm", "image", "video", "comfyui", "lyric_aligner"):
        val = raw.get(key)
        if isinstance(val, dict):
            result[key] = val
    return result


def save_provider_overrides(workspace_dir: Path, settings: StudioSettings) -> Path:
    """Atomically write provider configurations to workspace/provider_config.json."""
    workspace_dir.mkdir(parents=True, exist_ok=True)
    config_path = get_provider_config_path(workspace_dir)
    payload = {
        "llm": settings.llm.model_dump(),
        "image": settings.image.model_dump(),
        "video": settings.video.model_dump(),
        "comfyui": settings.comfyui.model_dump(),
        "lyric_aligner": settings.lyric_aligner.model_dump(),
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".provider_cfg_",
        suffix=".tmp",
        dir=str(workspace_dir),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(serialized)
        tmp_path.replace(config_path)
        try:
            os.chmod(config_path, 0o600)
        except OSError:
            pass
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return config_path


def apply_provider_update(
    settings: StudioSettings,
    update: ProvidersConfigUpdateRequest,
) -> StudioSettings:
    """Return updated StudioSettings while preserving existing API keys unless replaced/cleared."""
    llm_cfg = settings.llm
    if update.llm is not None:
        u = update.llm
        llm_cfg = LlmProviderConfig(
            base_url=u.base_url.strip() if u.base_url is not None else llm_cfg.base_url,
            api_key=_resolve_updated_api_key(llm_cfg.api_key, u.api_key, u.clear_api_key),
            model=(u.model.strip() or llm_cfg.model) if u.model is not None else llm_cfg.model,
            reasoning_effort=(
                (u.reasoning_effort.strip() or None)
                if u.reasoning_effort is not None
                else llm_cfg.reasoning_effort
            ),
            timeout_s=u.timeout_s if u.timeout_s is not None else llm_cfg.timeout_s,
        )

    image_cfg = settings.image
    if update.image is not None:
        u_img = update.image
        image_cfg = ImageProviderConfig(
            base_url=u_img.base_url.strip() if u_img.base_url is not None else image_cfg.base_url,
            api_key=_resolve_updated_api_key(
                image_cfg.api_key, u_img.api_key, u_img.clear_api_key
            ),
            model=(
                (u_img.model.strip() or image_cfg.model)
                if u_img.model is not None
                else image_cfg.model
            ),
            timeout_s=u_img.timeout_s if u_img.timeout_s is not None else image_cfg.timeout_s,
        )

    video_cfg = settings.video
    if update.video is not None:
        u_vid = update.video
        video_cfg = VideoProviderConfig(
            base_url=u_vid.base_url.strip() if u_vid.base_url is not None else video_cfg.base_url,
            api_key=_resolve_updated_api_key(
                video_cfg.api_key, u_vid.api_key, u_vid.clear_api_key
            ),
            model=(
                (u_vid.model.strip() or video_cfg.model)
                if u_vid.model is not None
                else video_cfg.model
            ),
            payload_format=(
                u_vid.payload_format
                if u_vid.payload_format is not None
                else video_cfg.payload_format
            ),
            create_path=(
                ("/" + u_vid.create_path.strip().lstrip("/"))
                if u_vid.create_path is not None and u_vid.create_path.strip()
                else video_cfg.create_path
            ),
            query_path_template=(
                ("/" + u_vid.query_path_template.strip().lstrip("/"))
                if u_vid.query_path_template is not None and u_vid.query_path_template.strip()
                else video_cfg.query_path_template
            ),
            ratio_field=(
                u_vid.ratio_field if u_vid.ratio_field is not None else video_cfg.ratio_field
            ),
            supports_audio_url=(
                u_vid.supports_audio_url
                if u_vid.supports_audio_url is not None
                else video_cfg.supports_audio_url
            ),
            rounding_mode=(
                u_vid.rounding_mode
                if u_vid.rounding_mode is not None
                else video_cfg.rounding_mode
            ),
            default_resolution=(
                (u_vid.default_resolution.strip() or video_cfg.default_resolution)
                if u_vid.default_resolution is not None
                else video_cfg.default_resolution
            ),
            media_transport=(
                u_vid.media_transport
                if u_vid.media_transport is not None
                else video_cfg.media_transport
            ),
            public_base_url=(
                u_vid.public_base_url.strip()
                if u_vid.public_base_url is not None
                else video_cfg.public_base_url
            ),
            timeout_s=u_vid.timeout_s if u_vid.timeout_s is not None else video_cfg.timeout_s,
        )

    comfyui_cfg = settings.comfyui
    if update.comfyui is not None:
        u_comfy = update.comfyui
        comfyui_cfg = ComfyUIProviderConfig(
            base_url=(
                u_comfy.base_url.strip()
                if u_comfy.base_url is not None
                else comfyui_cfg.base_url
            ),
            auth_mode=(
                u_comfy.auth_mode if u_comfy.auth_mode is not None else comfyui_cfg.auth_mode
            ),
            username=(
                u_comfy.username.strip()
                if u_comfy.username is not None
                else comfyui_cfg.username
            ),
            password=_resolve_updated_api_key(
                comfyui_cfg.password, u_comfy.password, u_comfy.clear_password
            ),
            login_path=(
                ("/" + u_comfy.login_path.strip().lstrip("/"))
                if u_comfy.login_path is not None and u_comfy.login_path.strip()
                else comfyui_cfg.login_path
            ),
            model=(u_comfy.model.strip() if u_comfy.model is not None else comfyui_cfg.model),
            default_resolution=(
                (u_comfy.default_resolution.strip() or comfyui_cfg.default_resolution)
                if u_comfy.default_resolution is not None
                else comfyui_cfg.default_resolution
            ),
            default_fps=(
                u_comfy.default_fps
                if u_comfy.default_fps is not None
                else comfyui_cfg.default_fps
            ),
            workflow_template_json=(
                u_comfy.workflow_template_json
                if u_comfy.workflow_template_json is not None
                else comfyui_cfg.workflow_template_json
            ),
            timeout_s=(
                u_comfy.timeout_s if u_comfy.timeout_s is not None else comfyui_cfg.timeout_s
            ),
        )

    lyric_cfg = settings.lyric_aligner
    if update.lyric_aligner is not None:
        u_lyric = update.lyric_aligner
        lyric_cfg = LyricAlignerProviderConfig(
            base_url=(
                u_lyric.base_url.strip()
                if u_lyric.base_url is not None
                else lyric_cfg.base_url
            ),
            api_key=_resolve_updated_api_key(
                lyric_cfg.api_key, u_lyric.api_key, u_lyric.clear_api_key
            ),
            uvr_model=(
                (u_lyric.uvr_model.strip() or lyric_cfg.uvr_model)
                if u_lyric.uvr_model is not None
                else lyric_cfg.uvr_model
            ),
            asr_backend=(
                (u_lyric.asr_backend.strip() or lyric_cfg.asr_backend)
                if u_lyric.asr_backend is not None
                else lyric_cfg.asr_backend
            ),
            punc_backend=(
                u_lyric.punc_backend
                if u_lyric.punc_backend is not None
                else lyric_cfg.punc_backend
            ),
            language=(
                (u_lyric.language.strip() or lyric_cfg.language)
                if u_lyric.language is not None
                else lyric_cfg.language
            ),
            device=(
                (u_lyric.device.strip() or lyric_cfg.device)
                if u_lyric.device is not None
                else lyric_cfg.device
            ),
            correct_with_ref=(
                u_lyric.correct_with_ref
                if u_lyric.correct_with_ref is not None
                else lyric_cfg.correct_with_ref
            ),
            poll_interval_s=(
                u_lyric.poll_interval_s
                if u_lyric.poll_interval_s is not None
                else lyric_cfg.poll_interval_s
            ),
            timeout_s=(
                u_lyric.timeout_s if u_lyric.timeout_s is not None else lyric_cfg.timeout_s
            ),
        )

    return StudioSettings(
        workspace_dir=settings.workspace_dir,
        db_path=settings.db_path,
        llm=llm_cfg,
        image=image_cfg,
        video=video_cfg,
        comfyui=comfyui_cfg,
        lyric_aligner=lyric_cfg,
    )


def build_providers_public_config(
    settings: StudioSettings,
) -> ProvidersConfigPublicResponse:
    """Build sanitized provider configuration response with masked API keys."""
    return ProvidersConfigPublicResponse(
        llm=LlmProviderPublicConfig(
            base_url=settings.llm.base_url,
            model=settings.llm.model,
            reasoning_effort=settings.llm.reasoning_effort,
            timeout_s=settings.llm.timeout_s,
            api_key_set=bool(settings.llm.api_key.strip()),
            api_key_masked=mask_api_key(settings.llm.api_key),
        ),
        image=ImageProviderPublicConfig(
            base_url=settings.image.base_url,
            model=settings.image.model,
            timeout_s=settings.image.timeout_s,
            api_key_set=bool(settings.image.api_key.strip()),
            api_key_masked=mask_api_key(settings.image.api_key),
        ),
        video=VideoProviderPublicConfig(
            base_url=settings.video.base_url,
            model=settings.video.model,
            payload_format=settings.video.payload_format,
            create_path=settings.video.create_path,
            query_path_template=settings.video.query_path_template,
            ratio_field=settings.video.ratio_field,
            supports_audio_url=settings.video.supports_audio_url,
            rounding_mode=settings.video.rounding_mode,
            default_resolution=settings.video.default_resolution,
            media_transport=settings.video.media_transport,
            public_base_url=settings.video.public_base_url,
            timeout_s=settings.video.timeout_s,
            api_key_set=bool(settings.video.api_key.strip()),
            api_key_masked=mask_api_key(settings.video.api_key),
        ),
        comfyui=ComfyUIProviderPublicConfig(
            base_url=settings.comfyui.base_url,
            auth_mode=settings.comfyui.auth_mode,
            username=settings.comfyui.username,
            password_set=bool(settings.comfyui.password.strip()),
            password_masked=mask_api_key(settings.comfyui.password),
            login_path=settings.comfyui.login_path,
            model=settings.comfyui.model,
            default_resolution=settings.comfyui.default_resolution,
            default_fps=settings.comfyui.default_fps,
            workflow_template_json=settings.comfyui.workflow_template_json,
            timeout_s=settings.comfyui.timeout_s,
        ),
        lyric_aligner=LyricAlignerProviderPublicConfig(
            base_url=settings.lyric_aligner.base_url,
            uvr_model=settings.lyric_aligner.uvr_model,
            asr_backend=settings.lyric_aligner.asr_backend,
            punc_backend=settings.lyric_aligner.punc_backend,
            language=settings.lyric_aligner.language,
            device=settings.lyric_aligner.device,
            correct_with_ref=settings.lyric_aligner.correct_with_ref,
            poll_interval_s=settings.lyric_aligner.poll_interval_s,
            timeout_s=settings.lyric_aligner.timeout_s,
            api_key_set=bool(settings.lyric_aligner.api_key.strip()),
            api_key_masked=mask_api_key(settings.lyric_aligner.api_key),
        ),
        storage_file=get_provider_config_path(settings.workspace_dir).as_posix(),
    )


def build_providers_status(settings: StudioSettings) -> ProvidersStatusResponse:
    """Build non-secret provider readiness payload for UI and health checks."""
    return ProvidersStatusResponse(
        llm=ProviderStatusItem(
            provider_id="minimax_m4",
            display_name="MiniMax M4 LLM",
            configured=settings.llm.is_configured,
            model=settings.llm.model,
            base_url_configured=bool(settings.llm.base_url.strip()),
            extra={"reasoning_effort": settings.llm.reasoning_effort or "default"},
        ),
        image=ProviderStatusItem(
            provider_id="openai_image_relay",
            display_name="OpenAI Image Relay",
            configured=settings.image.is_configured,
            model=settings.image.model,
            base_url_configured=bool(settings.image.base_url.strip()),
            extra={},
        ),
        video=ProviderStatusItem(
            provider_id="minimax_h3_relay",
            display_name="MiniMax H3 Video Relay",
            configured=settings.video.is_configured,
            model=settings.video.model,
            base_url_configured=bool(settings.video.base_url.strip()),
            extra={
                "payload_format": settings.video.payload_format,
                "supports_audio_url": settings.video.supports_audio_url,
                "rounding_mode": settings.video.rounding_mode,
                "default_resolution": settings.video.default_resolution,
                "media_transport": settings.video.media_transport,
            },
        ),
        comfyui=ProviderStatusItem(
            provider_id="comfyui",
            display_name="ComfyUI Remote Video",
            configured=settings.comfyui.is_configured,
            model=settings.comfyui.model or "(workflow)",
            base_url_configured=bool(settings.comfyui.base_url.strip()),
            extra={
                "auth_mode": settings.comfyui.auth_mode,
                "default_resolution": settings.comfyui.default_resolution,
                "default_fps": str(settings.comfyui.default_fps),
            },
        ),
        lyric_aligner=ProviderStatusItem(
            provider_id="lyric_aligner_firered",
            display_name="Lyric Aligner FireRed",
            configured=settings.lyric_aligner.is_configured,
            model=f"{settings.lyric_aligner.asr_backend} + BS-Roformer",
            base_url_configured=bool(settings.lyric_aligner.base_url.strip()),
            extra={
                "uvr_model": settings.lyric_aligner.uvr_model,
                "asr_backend": settings.lyric_aligner.asr_backend,
                "punc_backend": settings.lyric_aligner.punc_backend,
                "language": settings.lyric_aligner.language,
                "correct_with_ref": settings.lyric_aligner.correct_with_ref,
            },
        ),
    )


_SENSITIVE_HEADER_KEYS = frozenset({"authorization", "x-api-key", "api-key", "cookie"})
_SENSITIVE_PAYLOAD_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "authorization",
        "token",
        "secret",
        "b64_json",
        "password",
        "passwd",
        "cookie",
        "set-cookie",
    }
)


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    """Return a copy of HTTP headers with sensitive authorization values masked."""
    masked: dict[str, str] = {}
    for key, value in headers.items():
        if key.lower() in _SENSITIVE_HEADER_KEYS:
            masked[key] = "***REDACTED***"
        else:
            masked[key] = value
    return masked


def sanitize_payload_for_storage(payload: object) -> object:
    """Strip secrets and large base64 data URIs before writing payloads to SQLite or logs."""
    if isinstance(payload, dict):
        cleaned: dict[str, object] = {}
        for key, value in payload.items():
            key_str = str(key)
            if key_str.lower() in _SENSITIVE_PAYLOAD_KEYS:
                cleaned[key_str] = "<redacted>"
            else:
                cleaned[key_str] = sanitize_payload_for_storage(value)
        return cleaned
    if isinstance(payload, list):
        return [sanitize_payload_for_storage(item) for item in payload]
    if isinstance(payload, str):
        if payload.startswith("data:") and ";base64," in payload:
            prefix = payload.split(";base64,", 1)[0]
            return f"{prefix};base64,<omitted:{len(payload)}chars>"
        if len(payload) > 8000:
            return f"{payload[:2000]}...<truncated:{len(payload)}chars>"
        return payload
    return payload
