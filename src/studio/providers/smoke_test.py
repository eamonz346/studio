"""五大外部 AI 服务的非破坏性冒烟测试、结构化错误归类与模型发现模块。

核心功能与职责：
- 支持 `connectivity`（零费用连通与 `/models` 探活）和 `live_generate` 实测两种模式
- 对 URL/DNS/TLS/鉴权/超时错误进行结构化归类并按能力标签自动分类已发现模型

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

from contextlib import closing
import io
import math
from pathlib import Path
import struct
import tempfile
import time
from typing import Literal
from urllib.parse import urlparse
import wave

import httpx
from pydantic import BaseModel, Field

from studio.config import (
    ProvidersConfigUpdateRequest,
    StudioSettings,
    apply_provider_update,
)
from studio.db.media_probe import probe_image_bytes
from studio.providers.base import (
    ImageGenerationRequest,
    LlmChatRequest,
    LlmMessage,
    ProviderError,
    ProviderValidationError,
    VideoGenerationRequest,
)
from studio.providers.comfyui_video import (
    create_authenticated_comfyui_client,
    render_comfyui_workflow,
)
from studio.providers.lyric_aligner import (
    LyricAlignerClient,
    build_firered_auth_headers,
    resolve_firered_url,
)
from studio.providers.minimax_h3 import MiniMaxH3RelayProvider, validate_video_request
from studio.providers.minimax_m4 import MiniMaxM4LlmProvider
from studio.providers.openai_image import OpenAIImageRelayProvider

SmokeTestTarget = Literal["llm", "image", "video", "comfyui", "lyric_aligner"]
SmokeTestMode = Literal["connectivity", "live_generate"]
ModelCapabilityCategory = Literal["audio", "video", "image", "other"]

_AUDIO_MODEL_KEYWORDS = (
    "whisper",
    "asr",
    "stt",
    "tts",
    "audio",
    "speech",
    "music",
    "vocal",
    "suno",
    "udio",
    "transcrib",
    "funasr",
    "sensevoice",
    "cosyvoice",
    "demucs",
    "fish",
    "voice",
    "align",
    "bark",
    "eleven",
)
_VIDEO_MODEL_KEYWORDS = (
    "h3",
    "video",
    "kling",
    "veo",
    "sora",
    "runway",
    "wan",
    "hailuo",
    "vidu",
    "luma",
    "seedance",
    "pika",
    "cogvideo",
    "hunyuan-video",
    "mochi",
)
_IMAGE_MODEL_KEYWORDS = (
    "image",
    "flux",
    "dall",
    "midjourney",
    "ideogram",
    "recraft",
    "imagen",
    "sdxl",
    "sd3",
    "stable-diffusion",
    "kolors",
    "seedream",
)


def classify_model_capability(model_id: str) -> ModelCapabilityCategory:
    """Classify a discovered model ID into audio / video / image / other."""
    lowered = model_id.strip().lower()
    if any(tok in lowered for tok in _AUDIO_MODEL_KEYWORDS):
        return "audio"
    if any(tok in lowered for tok in _VIDEO_MODEL_KEYWORDS):
        return "video"
    if any(tok in lowered for tok in _IMAGE_MODEL_KEYWORDS):
        return "image"
    return "other"
SmokeTestErrorType = Literal[
    "MISSING_CONFIG",
    "INVALID_URL",
    "DNS_ERROR",
    "CONNECTION_REFUSED",
    "SSL_ERROR",
    "TIMEOUT",
    "AUTH_ERROR",
    "RATE_LIMITED",
    "ENDPOINT_NOT_FOUND",
    "MODEL_NOT_FOUND",
    "VALIDATION_ERROR",
    "SERVER_ERROR",
    "INVALID_RESPONSE",
    "UNKNOWN_ERROR",
]

ERROR_TYPE_LABELS: dict[SmokeTestErrorType, str] = {
    "MISSING_CONFIG": "配置缺失",
    "INVALID_URL": "URL 格式无效",
    "DNS_ERROR": "域名解析失败",
    "CONNECTION_REFUSED": "连接被拒绝 / 网络不可达",
    "SSL_ERROR": "TLS / SSL 证书错误",
    "TIMEOUT": "请求超时",
    "AUTH_ERROR": "鉴权失败 (API Key 无效)",
    "RATE_LIMITED": "触发限流 / 配额不足",
    "ENDPOINT_NOT_FOUND": "接口路径不存在 (404/405)",
    "MODEL_NOT_FOUND": "模型不存在或无权限",
    "VALIDATION_ERROR": "请求参数校验失败",
    "SERVER_ERROR": "上游服务端异常 (5xx)",
    "INVALID_RESPONSE": "上游返回非预期格式",
    "UNKNOWN_ERROR": "未知请求错误",
}


class ProviderSmokeTestRequest(BaseModel):
    """Request payload for running a provider smoke test (with optional unsaved form overrides)."""

    target: SmokeTestTarget
    mode: SmokeTestMode = "connectivity"
    override: ProvidersConfigUpdateRequest | None = None


class ProviderSmokeTestResult(BaseModel):
    """Structured diagnostic result returned from a provider smoke test."""

    target: SmokeTestTarget
    mode: SmokeTestMode
    ok: bool
    latency_ms: int = Field(ge=0)
    provider: str
    model: str
    http_status: int | None = None
    error_type: SmokeTestErrorType | None = None
    error_label: str | None = None
    suggestion: str | None = None
    summary: str
    available_models: list[str] = Field(default_factory=list)
    details: dict[str, str | int | bool] = Field(default_factory=dict)


def _redact_secret(text: str, secret: str) -> str:
    clean = secret.strip()
    if not clean:
        return text
    return text.replace(clean, "***REDACTED***")


def _elapsed_ms(started: float) -> int:
    return max(0, int((time.perf_counter() - started) * 1000))


def _make_error_result(
    *,
    target: SmokeTestTarget,
    mode: SmokeTestMode,
    started: float,
    provider: str,
    model: str,
    error_type: SmokeTestErrorType,
    summary: str,
    suggestion: str,
    http_status: int | None = None,
    details: dict[str, str | int | bool] | None = None,
) -> ProviderSmokeTestResult:
    return ProviderSmokeTestResult(
        target=target,
        mode=mode,
        ok=False,
        latency_ms=_elapsed_ms(started),
        provider=provider,
        model=model,
        http_status=http_status,
        error_type=error_type,
        error_label=ERROR_TYPE_LABELS[error_type],
        suggestion=suggestion,
        summary=summary,
        details=details or {},
    )


def _validate_base_url_and_key(
    base_url: str, api_key: str
) -> tuple[SmokeTestErrorType, str, str] | None:
    clean_url = base_url.strip()
    clean_key = api_key.strip()
    if not clean_url or not clean_key:
        return (
            "MISSING_CONFIG",
            "缺少必填配置：请填写 Base URL 与 API Key。",
            "请先在上方填写有效的 Base URL 与 API Key，再执行冒烟测试。",
        )
    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return (
            "INVALID_URL",
            f"Base URL 格式无效：'{clean_url}'。",
            "请以 http:// 或 https:// 开头并包含完整域名（例如 https://api.minimax.io/v1）。",
        )
    return None


def _classify_httpx_exception(
    exc: Exception, secret: str
) -> tuple[SmokeTestErrorType, str, str]:
    msg = _redact_secret(str(exc), secret)
    lowered = msg.lower()
    if isinstance(exc, httpx.TimeoutException) or "timed out" in lowered or "timeout" in lowered:
        return (
            "TIMEOUT",
            f"请求超时：{msg}",
            "请检查中转站网络延迟、代理设置或适当调大超时秒数。",
        )
    if isinstance(exc, httpx.InvalidURL) or "invalid url" in lowered:
        return (
            "INVALID_URL",
            f"请求 URL 无效：{msg}",
            "请检查 Base URL 是否包含多余空格或非法字符。",
        )
    if any(
        tok in lowered
        for tok in ("getaddrinfo", "name or service not known", "nodename", "temporary failure in name")
    ):
        return (
            "DNS_ERROR",
            f"域名解析失败：{msg}",
            "请核对 Base URL 域名拼写是否正确，或本机 DNS 是否可解析该域名。",
        )
    if any(tok in lowered for tok in ("ssl", "tls", "certificate", "cert")):
        return (
            "SSL_ERROR",
            f"TLS/SSL 握手或证书校验失败：{msg}",
            "请确认中转站 HTTPS 证书有效，或检查系统时间与代理 HTTPS 拦截设置。",
        )
    return (
        "CONNECTION_REFUSED",
        f"无法连接到目标地址：{msg}",
        "请确认 Base URL 端口正确、服务已启动且网络/防火墙允许访问。",
    )


def _classify_http_status(
    status_code: int,
    body_text: str,
    secret: str,
    *,
    context: str,
) -> tuple[SmokeTestErrorType, str, str]:
    snippet = _redact_secret(body_text.strip()[:220], secret)
    lowered = snippet.lower()

    if status_code in (401, 403):
        return (
            "AUTH_ERROR",
            f"鉴权失败 (HTTP {status_code})：{snippet or 'API Key 无效或权限不足'}",
            "请检查 API Key 是否复制完整、未过期，并确认中转站账户权限或额度正常。",
        )
    if status_code == 429:
        return (
            "RATE_LIMITED",
            f"触发限流或配额不足 (HTTP 429)：{snippet or 'Too Many Requests'}",
            "请稍后重试，或检查中转站账号并发/余额限制。",
        )
    if status_code in (404, 405):
        if "model" in lowered and ("not found" in lowered or "does not exist" in lowered):
            return (
                "MODEL_NOT_FOUND",
                f"模型不可用 (HTTP {status_code})：{snippet}",
                "请在模型下拉框中切换该中转站支持的模型 ID。",
            )
        return (
            "ENDPOINT_NOT_FOUND",
            f"接口路径不存在或方法不支持 (HTTP {status_code} @ {context})：{snippet}",
            "请检查 Base URL 是否需要/不需要末尾的 /v1，或核对中转站接口路径配置。",
        )
    if status_code in (400, 422):
        if "model" in lowered:
            return (
                "MODEL_NOT_FOUND",
                f"模型参数被拒绝 (HTTP {status_code})：{snippet}",
                "请检查当前选择的模型名称是否受该中转站支持。",
            )
        return (
            "VALIDATION_ERROR",
            f"请求参数被拒绝 (HTTP {status_code})：{snippet}",
            "请检查中转站协议格式、比例字段或分辨率参数是否与服务端要求一致。",
        )
    if status_code >= 500:
        return (
            "SERVER_ERROR",
            f"上游服务端返回错误 (HTTP {status_code})：{snippet or 'Internal Server Error'}",
            "上游中转站或模型服务暂时异常，请稍后重试。",
        )
    return (
        "UNKNOWN_ERROR",
        f"请求返回异常状态 (HTTP {status_code})：{snippet}",
        "请根据返回详情检查中转站接口文档。",
    )


def _extract_model_ids(resp: httpx.Response) -> tuple[list[str], bool]:
    """Parse OpenAI-compatible /models JSON response. Returns (models, is_valid_json)."""
    try:
        body = resp.json()
    except ValueError:
        return [], False
    if not isinstance(body, dict):
        return [], False

    raw_items = body.get("data")
    if not isinstance(raw_items, list):
        raw_items = body.get("models")
    if not isinstance(raw_items, list):
        return [], True

    ids: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        mid: str | None = None
        if isinstance(item, dict):
            raw_id = item.get("id") or item.get("name") or item.get("model")
            if raw_id:
                mid = str(raw_id).strip()
        elif isinstance(item, str) and item.strip():
            mid = item.strip()
        if mid and mid not in seen:
            seen.add(mid)
            ids.append(mid)
    return ids, True


def _probe_models_endpoint(
    base_url: str,
    api_key: str,
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> tuple[httpx.Response | None, list[str], tuple[SmokeTestErrorType, str, str] | None]:
    url = f"{base_url.rstrip('/')}/models"
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(timeout=min(timeout_s, 20.0), transport=transport) as client:
            resp = client.get(url, headers=headers)
    except httpx.HTTPError as exc:
        return None, [], _classify_httpx_exception(exc, api_key)

    if resp.status_code == 200:
        models, valid_json = _extract_model_ids(resp)
        if not valid_json:
            return (
                resp,
                [],
                (
                    "INVALID_RESPONSE",
                    "GET /models 返回 200 但响应不是合法 JSON（可能命中了网页或登录重定向页）。",
                    "请检查 Base URL 是否填写了网页控制台地址而非 API 根路径。",
                ),
            )
        return resp, models, None

    return resp, [], _classify_http_status(resp.status_code, resp.text, api_key, context="/models")


def _smoke_test_llm(
    settings: StudioSettings,
    mode: SmokeTestMode,
    transport: httpx.BaseTransport | None,
) -> ProviderSmokeTestResult:
    started = time.perf_counter()
    cfg = settings.llm
    pre_err = _validate_base_url_and_key(cfg.base_url, cfg.api_key)
    if pre_err is not None:
        err_type, summary, suggestion = pre_err
        return _make_error_result(
            target="llm",
            mode=mode,
            started=started,
            provider="minimax_m4",
            model=cfg.model,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    if mode == "connectivity":
        resp, models, probe_err = _probe_models_endpoint(
            cfg.base_url, cfg.api_key, cfg.timeout_s, transport
        )
        if probe_err is None:
            discovered = models or [cfg.model]
            return ProviderSmokeTestResult(
                target="llm",
                mode=mode,
                ok=True,
                latency_ms=_elapsed_ms(started),
                provider="minimax_m4",
                model=cfg.model,
                http_status=200,
                summary=(
                    f"LLM 接口连通且鉴权通过（发现 {len(models)} 个可用模型），可进入第 2 步选择模型与参数。"
                    if models
                    else "LLM 接口连通且鉴权通过，可进入第 2 步确认模型与参数。"
                ),
                available_models=discovered,
                details={"models_count": len(models)},
            )

        # If /models is not exposed (404/405), fall back to a minimal chat/completions probe
        if probe_err[0] != "ENDPOINT_NOT_FOUND":
            suggestion = probe_err[2]
            if probe_err[0] == "AUTH_ERROR":
                suggestion = (
                    "若使用 MiniMax M Plan，请确认所选区域（中国区 api.minimaxi.com/v1 与 "
                    "全球区 api.minimax.io/v1 账号不互通）与 API Key 归属一致。"
                )
            return _make_error_result(
                target="llm",
                mode=mode,
                started=started,
                provider="minimax_m4",
                model=cfg.model,
                http_status=resp.status_code if resp is not None else None,
                error_type=probe_err[0],
                summary=probe_err[1],
                suggestion=suggestion,
            )

    # live_generate OR connectivity fallback when /models returns 404/405
    chat_url = f"{cfg.base_url.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {cfg.api_key}",
        "Content-Type": "application/json",
    }
    payload: dict[str, object] = {
        "model": cfg.model or "MiniMax-M4",
        "messages": [{"role": "user", "content": "Reply with exactly OK."}],
        "temperature": 0.0,
        "max_tokens": 16,
    }
    if cfg.reasoning_effort:
        payload["reasoning_effort"] = cfg.reasoning_effort

    try:
        with httpx.Client(timeout=min(cfg.timeout_s, 30.0), transport=transport) as client:
            chat_resp = client.post(chat_url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.api_key)
        return _make_error_result(
            target="llm",
            mode=mode,
            started=started,
            provider="minimax_m4",
            model=cfg.model,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    if chat_resp.status_code >= 400:
        err_type, summary, suggestion = _classify_http_status(
            chat_resp.status_code,
            chat_resp.text,
            cfg.api_key,
            context="/chat/completions",
        )
        if err_type == "AUTH_ERROR":
            suggestion = (
                "若使用 MiniMax M Plan，请确认所选区域（中国区 api.minimaxi.com/v1 与 "
                "全球区 api.minimax.io/v1 账号不互通）与 API Key 归属一致。"
            )
        return _make_error_result(
            target="llm",
            mode=mode,
            started=started,
            provider="minimax_m4",
            model=cfg.model,
            http_status=chat_resp.status_code,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    try:
        body = chat_resp.json()
    except ValueError:
        return _make_error_result(
            target="llm",
            mode=mode,
            started=started,
            provider="minimax_m4",
            model=cfg.model,
            http_status=chat_resp.status_code,
            error_type="INVALID_RESPONSE",
            summary="/chat/completions 返回非 JSON 内容。",
            suggestion="请确认 Base URL 指向 OpenAI 兼容接口路径（如 https://api.minimax.io/v1）。",
        )

    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return _make_error_result(
            target="llm",
            mode=mode,
            started=started,
            provider="minimax_m4",
            model=cfg.model,
            http_status=chat_resp.status_code,
            error_type="INVALID_RESPONSE",
            summary="LLM 响应缺少 choices 字段。",
            suggestion="请核对服务端是否兼容 OpenAI Chat Completions 响应格式。",
        )

    msg_obj = choices[0].get("message")
    reply_text = (
        str(msg_obj.get("content") or "") if isinstance(msg_obj, dict) else ""
    )
    resp_model = str(body.get("model") or cfg.model)
    preview = reply_text.strip().replace("\n", " ")[:80]

    return ProviderSmokeTestResult(
        target="llm",
        mode=mode,
        ok=True,
        latency_ms=_elapsed_ms(started),
        provider="minimax_m4",
        model=resp_model,
        http_status=200,
        summary=f"MiniMax M4 冒烟通过，模型 {resp_model} 正常响应。",
        available_models=[resp_model] if resp_model else [cfg.model],
        details={
            "reply_preview": preview or "(empty)",
            "has_reasoning": isinstance(msg_obj, dict)
            and msg_obj.get("reasoning_content") is not None,
        },
    )


def _smoke_test_image(
    settings: StudioSettings,
    mode: SmokeTestMode,
    transport: httpx.BaseTransport | None,
) -> ProviderSmokeTestResult:
    started = time.perf_counter()
    cfg = settings.image
    pre_err = _validate_base_url_and_key(cfg.base_url, cfg.api_key)
    if pre_err is not None:
        err_type, summary, suggestion = pre_err
        return _make_error_result(
            target="image",
            mode=mode,
            started=started,
            provider="openai_image_relay",
            model=cfg.model,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    if mode == "connectivity":
        resp, models, probe_err = _probe_models_endpoint(
            cfg.base_url, cfg.api_key, cfg.timeout_s, transport
        )
        if probe_err is not None:
            return _make_error_result(
                target="image",
                mode=mode,
                started=started,
                provider="openai_image_relay",
                model=cfg.model,
                http_status=resp.status_code if resp is not None else None,
                error_type=probe_err[0],
                summary=probe_err[1],
                suggestion=probe_err[2],
            )

        model_found = cfg.model in models if models else False
        return ProviderSmokeTestResult(
            target="image",
            mode=mode,
            ok=True,
            latency_ms=_elapsed_ms(started),
            provider="openai_image_relay",
            model=cfg.model,
            http_status=200,
            summary=(
                f"OpenAI Image 中转站连通且鉴权通过（发现 {len(models)} 个模型，未产生生图费用），可进入第 2 步选择模型。"
                if models
                else "OpenAI Image 中转站 /models 连通且鉴权通过（未产生生图费用），可进入第 2 步配置。"
            ),
            available_models=models,
            details={
                "models_count": len(models),
                "model_found": model_found,
            },
        )

    # live_generate: billable 1 test image (not saved to SQLite asset library)
    capped_cfg = cfg.model_copy(update={"timeout_s": min(cfg.timeout_s, 60.0)})
    provider = OpenAIImageRelayProvider(capped_cfg, transport=transport)
    try:
        result = provider.generate(
            ImageGenerationRequest(
                prompt="minimalist neon gradient stage backdrop, no text",
                aspect_ratio="1:1",
                size="1024x1024",
            )
        )
    except ProviderError as exc:
        raw_msg = _redact_secret(str(exc), cfg.api_key)
        lowered = raw_msg.lower()
        err_type: SmokeTestErrorType = "UNKNOWN_ERROR"
        if "401" in lowered or "403" in lowered:
            err_type = "AUTH_ERROR"
        elif "429" in lowered:
            err_type = "RATE_LIMITED"
        elif "404" in lowered or "405" in lowered:
            err_type = "MODEL_NOT_FOUND" if "model" in lowered else "ENDPOINT_NOT_FOUND"
        elif "400" in lowered or "422" in lowered:
            err_type = "MODEL_NOT_FOUND" if "model" in lowered else "VALIDATION_ERROR"
        elif "500" in lowered or "502" in lowered or "503" in lowered:
            err_type = "SERVER_ERROR"
        elif "timeout" in lowered or "网络异常" in lowered:
            err_type = "CONNECTION_REFUSED"
        return _make_error_result(
            target="image",
            mode=mode,
            started=started,
            provider=provider.provider_name,
            model=cfg.model,
            error_type=err_type,
            summary=raw_msg,
            suggestion="请核对中转站生图模型名称、接口路径 (/images/generations) 与账户余额。",
        )

    width, height, _ratio = probe_image_bytes(result.image_bytes)
    details: dict[str, str | int | bool] = {
        "bytes": len(result.image_bytes),
        "mime_type": result.mime_type,
    }
    if width is not None and height is not None:
        details["width"] = width
        details["height"] = height

    size_label = f"{width}x{height}" if width and height else f"{len(result.image_bytes)} bytes"
    return ProviderSmokeTestResult(
        target="image",
        mode=mode,
        ok=True,
        latency_ms=_elapsed_ms(started),
        provider=provider.provider_name,
        model=result.model,
        http_status=200,
        summary=f"真实出图冒烟成功，已收到图片 ({size_label}，未污染本地资产库)。",
        details=details,
    )


def _smoke_test_video(
    settings: StudioSettings,
    mode: SmokeTestMode,
    transport: httpx.BaseTransport | None,
) -> ProviderSmokeTestResult:
    started = time.perf_counter()
    cfg = settings.video
    pre_err = _validate_base_url_and_key(cfg.base_url, cfg.api_key)
    if pre_err is not None:
        err_type, summary, suggestion = pre_err
        return _make_error_result(
            target="video",
            mode=mode,
            started=started,
            provider="minimax_h3_relay",
            model=cfg.model,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    probe_req = VideoGenerationRequest(
        mode="I2VA",
        prompt="smoke test neon stage pulse",
        duration_s=4,
        resolution=cfg.default_resolution,
        aspect_ratio="16:9",
    )
    violations = validate_video_request(
        probe_req, supports_audio_url=cfg.supports_audio_url
    )
    if violations:
        return _make_error_result(
            target="video",
            mode=mode,
            started=started,
            provider="minimax_h3_relay",
            model=cfg.model,
            error_type="VALIDATION_ERROR",
            summary=" ".join(violations),
            suggestion="请调整默认分辨率或其他视频参数后重试。",
        )

    if mode == "connectivity":
        headers = {"Authorization": f"Bearer {cfg.api_key}"}
        base = cfg.base_url.rstrip("/")
        probe_urls = [f"{base}/models", f"{base}/v2/query/video_generation"]
        last_status: int | None = None
        last_err: tuple[SmokeTestErrorType, str, str] | None = None

        try:
            with httpx.Client(timeout=min(cfg.timeout_s, 20.0), transport=transport) as client:
                for probe_url in probe_urls:
                    resp = client.get(probe_url, headers=headers)
                    last_status = resp.status_code
                    if resp.status_code == 200:
                        models, valid_json = _extract_model_ids(resp)
                        if not valid_json:
                            last_err = (
                                "INVALID_RESPONSE",
                                f"GET {probe_url.removeprefix(base) or '/'} 返回 200 但响应非 JSON。",
                                "请检查 Base URL 是否填写为网页地址而非 API 地址。",
                            )
                            break
                        counts = {"audio": 0, "video": 0, "image": 0, "other": 0}
                        for mid in models:
                            counts[classify_model_capability(mid)] += 1
                        summary = (
                            f"其他模型接口连通且鉴权通过（发现 {len(models)} 个可用模型，"
                            f"其中音频处理 {counts['audio']} 个、视频 {counts['video']} 个），可进入第 2 步查看并筛选可用模型。"
                            if models
                            else "其他模型接口连通且鉴权通过（未产生调用费用），可进入第 2 步配置。"
                        )
                        return ProviderSmokeTestResult(
                            target="video",
                            mode=mode,
                            ok=True,
                            latency_ms=_elapsed_ms(started),
                            provider="minimax_h3_relay",
                            model=cfg.model,
                            http_status=200,
                            summary=summary,
                            available_models=models,
                            details={
                                "probe_path": probe_url.removeprefix(base) or "/",
                                "models_count": len(models),
                                "audio_models_count": counts["audio"],
                                "video_models_count": counts["video"],
                                "image_models_count": counts["image"],
                                "other_models_count": counts["other"],
                            },
                        )

                    classified = _classify_http_status(
                        resp.status_code,
                        resp.text,
                        cfg.api_key,
                        context=probe_url.removeprefix(base) or "/",
                    )
                    last_err = classified
                    if resp.status_code not in (404, 405):
                        break
        except httpx.HTTPError as exc:
            err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.api_key)
            return _make_error_result(
                target="video",
                mode=mode,
                started=started,
                provider="minimax_h3_relay",
                model=cfg.model,
                error_type=err_type,
                summary=summary,
                suggestion=suggestion,
            )

        assert last_err is not None
        return _make_error_result(
            target="video",
            mode=mode,
            started=started,
            provider="minimax_h3_relay",
            model=cfg.model,
            http_status=last_status,
            error_type=last_err[0],
            summary=last_err[1],
            suggestion=last_err[2],
        )

    # live_generate: submit minimal 4s / 480P task and verify query_path_template works
    capped_cfg = cfg.model_copy(update={"timeout_s": min(cfg.timeout_s, 30.0)})
    provider = MiniMaxH3RelayProvider(capped_cfg, transport=transport)
    try:
        submission = provider.submit_video(probe_req)
        task_status = provider.query_video_task(submission.remote_task_id)
    except ProviderError as exc:
        raw_msg = _redact_secret(str(exc), cfg.api_key)
        lowered = raw_msg.lower()
        err_type = "UNKNOWN_ERROR"
        if "401" in lowered or "403" in lowered:
            err_type = "AUTH_ERROR"
        elif "429" in lowered:
            err_type = "RATE_LIMITED"
        elif "404" in lowered or "405" in lowered:
            err_type = "ENDPOINT_NOT_FOUND"
        elif "400" in lowered or "422" in lowered:
            err_type = "VALIDATION_ERROR"
        elif "500" in lowered or "502" in lowered or "503" in lowered:
            err_type = "SERVER_ERROR"
        elif "网络异常" in lowered or "timeout" in lowered:
            err_type = "CONNECTION_REFUSED"
        return _make_error_result(
            target="video",
            mode=mode,
            started=started,
            provider=provider.provider_name,
            model=cfg.model,
            error_type=err_type,
            summary=raw_msg,
            suggestion="请核对 MiniMax H3 中转站的请求体格式 (v2_content/flat_relay) 与创建/查询路径。",
        )

    return ProviderSmokeTestResult(
        target="video",
        mode=mode,
        ok=True,
        latency_ms=_elapsed_ms(started),
        provider=provider.provider_name,
        model=cfg.model,
        http_status=200,
        summary=(
            f"MiniMax H3 实测任务已提交并成功查询（task_id={submission.remote_task_id}, "
            f"status={task_status.status}）。"
        ),
        details={
            "remote_task_id": submission.remote_task_id,
            "task_status": task_status.status,
            "payload_format": cfg.payload_format,
            "create_path": cfg.create_path,
        },
    )


def _smoke_test_comfyui(
    settings: StudioSettings,
    mode: SmokeTestMode,
    transport: httpx.BaseTransport | None,
) -> ProviderSmokeTestResult:
    started = time.perf_counter()
    cfg = settings.comfyui
    if not cfg.base_url.strip() or not cfg.username.strip() or not cfg.password.strip():
        return _make_error_result(
            target="comfyui",
            mode=mode,
            started=started,
            provider="comfyui",
            model=cfg.model or "ComfyUI-Workflow",
            error_type="MISSING_CONFIG",
            summary="ComfyUI 配置不完整：请填写 Base URL、登录账号与密码。",
            suggestion="请在第 1 步中填写远程 ComfyUI 地址、账号与密码后再执行冒烟测试。",
        )

    parsed = urlparse(cfg.base_url.strip())
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return _make_error_result(
            target="comfyui",
            mode=mode,
            started=started,
            provider="comfyui",
            model=cfg.model or "ComfyUI-Workflow",
            error_type="INVALID_URL",
            summary=f"ComfyUI Base URL 格式无效：'{cfg.base_url.strip()}'。",
            suggestion="请以 http:// 或 https:// 开头填写完整的 ComfyUI 服务地址（如 http://host:8188）。",
        )

    base = cfg.base_url.rstrip("/")
    try:
        client, auth_used = create_authenticated_comfyui_client(
            cfg,
            transport=transport,
            timeout_s=min(cfg.timeout_s, 20.0),
        )
    except ProviderError as exc:
        msg = _redact_secret(str(exc), cfg.password)
        err_type: SmokeTestErrorType = (
            "AUTH_ERROR" if ("401" in msg or "403" in msg or "登录失败" in msg) else "ENDPOINT_NOT_FOUND"
        )
        return _make_error_result(
            target="comfyui",
            mode=mode,
            started=started,
            provider="comfyui",
            model=cfg.model or "ComfyUI-Workflow",
            error_type=err_type,
            summary=msg,
            suggestion="请核对 ComfyUI 账号密码、鉴权模式（Basic / 登录页）或登录路径 (/login)。",
        )
    except httpx.HTTPError as exc:
        err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.password)
        return _make_error_result(
            target="comfyui",
            mode=mode,
            started=started,
            provider="comfyui",
            model=cfg.model or "ComfyUI-Workflow",
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    with closing(client):
        if mode == "connectivity":
            try:
                stats_resp = client.get(f"{base}/system_stats")
            except httpx.HTTPError as exc:
                err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.password)
                return _make_error_result(
                    target="comfyui",
                    mode=mode,
                    started=started,
                    provider="comfyui",
                    model=cfg.model or "ComfyUI-Workflow",
                    error_type=err_type,
                    summary=summary,
                    suggestion=suggestion,
                )

            if stats_resp.status_code >= 400:
                err_type, summary, suggestion = _classify_http_status(
                    stats_resp.status_code,
                    stats_resp.text,
                    cfg.password,
                    context="/system_stats",
                )
                return _make_error_result(
                    target="comfyui",
                    mode=mode,
                    started=started,
                    provider="comfyui",
                    model=cfg.model or "ComfyUI-Workflow",
                    http_status=stats_resp.status_code,
                    error_type=err_type,
                    summary=summary,
                    suggestion=suggestion,
                )

            try:
                stats_body = stats_resp.json()
            except ValueError:
                return _make_error_result(
                    target="comfyui",
                    mode=mode,
                    started=started,
                    provider="comfyui",
                    model=cfg.model or "ComfyUI-Workflow",
                    http_status=stats_resp.status_code,
                    error_type="INVALID_RESPONSE",
                    summary="GET /system_stats 返回了非 JSON 响应（可能被拦截到登录 HTML 页）。",
                    suggestion="请切换「鉴权方式」为 login_form 或检查登录路径 (/login)。",
                )

            if not isinstance(stats_body, dict) or (
                "system" not in stats_body and "devices" not in stats_body
            ):
                return _make_error_result(
                    target="comfyui",
                    mode=mode,
                    started=started,
                    provider="comfyui",
                    model=cfg.model or "ComfyUI-Workflow",
                    http_status=stats_resp.status_code,
                    error_type="INVALID_RESPONSE",
                    summary="目标服务响应格式不是 ComfyUI /system_stats。",
                    suggestion="请确认 Base URL 指向远程 ComfyUI 服务端。",
                )

            sys_info = stats_body.get("system") if isinstance(stats_body.get("system"), dict) else {}
            devices = stats_body.get("devices") if isinstance(stats_body.get("devices"), list) else []
            gpu_name = (
                str(devices[0].get("name") or "")
                if devices and isinstance(devices[0], dict)
                else ""
            )

            discovered_models: list[str] = []
            seen_models: set[str] = set()
            for model_ep in ("/models/diffusion_models", "/models/checkpoints"):
                try:
                    m_resp = client.get(f"{base}{model_ep}")
                    if m_resp.status_code == 200:
                        m_json = m_resp.json()
                        if isinstance(m_json, list):
                            for entry in m_json:
                                name = str(entry).strip()
                                if name and name not in seen_models:
                                    seen_models.add(name)
                                    discovered_models.append(name)
                except (httpx.HTTPError, ValueError):
                    continue

            details: dict[str, str | int | bool] = {
                "auth_strategy": auth_used,
                "comfyui_version": str(sys_info.get("comfyui_version") or "unknown"),
            }
            if gpu_name:
                details["gpu"] = gpu_name

            return ProviderSmokeTestResult(
                target="comfyui",
                mode=mode,
                ok=True,
                latency_ms=_elapsed_ms(started),
                provider="comfyui",
                model=cfg.model or (discovered_models[0] if discovered_models else "ComfyUI-Workflow"),
                http_status=200,
                summary=(
                    f"ComfyUI 登录与连通验证通过（方式: {auth_used}，发现 {len(discovered_models)} 个模型），可进入第 2 步配置工作流。"
                    if discovered_models
                    else f"ComfyUI 登录与连通验证通过（方式: {auth_used}），可进入第 2 步配置工作流。"
                ),
                available_models=discovered_models,
                details=details,
            )

        # mode == "live_generate": zero-cost workflow JSON + /object_info node verification
        try:
            rendered = render_comfyui_workflow(
                cfg.workflow_template_json,
                {
                    "prompt": "smoke test",
                    "duration_s": 4,
                    "fps": cfg.default_fps,
                    "frame_count": 4 * cfg.default_fps,
                    "width": 832,
                    "height": 480,
                    "seed": 42,
                    "model": cfg.model or "model.safetensors",
                    "first_frame": "frame.png",
                    "last_frame": "frame_last.png",
                },
            )
        except ProviderValidationError as exc:
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                error_type="VALIDATION_ERROR",
                summary=str(exc),
                suggestion="请检查 ComfyUI API 工作流 JSON 模板格式（需使用 ComfyUI「导出 API 格式」的 JSON）。",
            )

        node_classes: list[str] = []
        for node in rendered.values():
            if isinstance(node, dict) and node.get("class_type"):
                cls_name = str(node["class_type"])
                if cls_name not in node_classes:
                    node_classes.append(cls_name)

        try:
            obj_resp = client.get(f"{base}/object_info")
        except httpx.HTTPError as exc:
            err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.password)
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                error_type=err_type,
                summary=summary,
                suggestion=suggestion,
            )

        if obj_resp.status_code >= 400:
            err_type, summary, suggestion = _classify_http_status(
                obj_resp.status_code,
                obj_resp.text,
                cfg.password,
                context="/object_info",
            )
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                http_status=obj_resp.status_code,
                error_type=err_type,
                summary=summary,
                suggestion=suggestion,
            )

        try:
            obj_body = obj_resp.json()
        except ValueError:
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                http_status=obj_resp.status_code,
                error_type="INVALID_RESPONSE",
                summary="/object_info 返回了非 JSON 内容。",
                suggestion="请确认远程 ComfyUI 服务运行正常。",
            )

        if not isinstance(obj_body, dict):
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                http_status=obj_resp.status_code,
                error_type="INVALID_RESPONSE",
                summary="/object_info 响应结构无效。",
                suggestion="请检查远程 ComfyUI 版本或接口状态。",
            )

        missing_nodes = [cls for cls in node_classes if cls not in obj_body]
        if missing_nodes:
            return _make_error_result(
                target="comfyui",
                mode=mode,
                started=started,
                provider="comfyui",
                model=cfg.model or "ComfyUI-Workflow",
                http_status=200,
                error_type="VALIDATION_ERROR",
                summary=f"远程 ComfyUI 缺少工作流所需节点：{', '.join(missing_nodes)}",
                suggestion="请在远程 ComfyUI 安装对应自定义节点，或修改下方工作流 JSON 模板以匹配服务器已装节点。",
                details={"missing_nodes": ", ".join(missing_nodes)},
            )

        return ProviderSmokeTestResult(
            target="comfyui",
            mode=mode,
            ok=True,
            latency_ms=_elapsed_ms(started),
            provider="comfyui",
            model=cfg.model or "ComfyUI-Workflow",
            http_status=200,
            summary=f"ComfyUI 工作流校验通过：全部 {len(node_classes)} 个节点均已在远程服务器安装就绪。",
            details={
                "verified_nodes": len(node_classes),
                "server_total_nodes": len(obj_body),
            },
        )


def _build_tiny_test_wav_bytes(duration_s: int = 2, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    total_frames = duration_s * sample_rate
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(total_frames):
            val = int(10000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _smoke_test_lyric_aligner(
    settings: StudioSettings,
    mode: SmokeTestMode,
    transport: httpx.BaseTransport | None,
) -> ProviderSmokeTestResult:
    started = time.perf_counter()
    cfg = settings.lyric_aligner
    clean_base = cfg.base_url.strip()
    model_label = f"{cfg.asr_backend} + BS-Roformer"

    if not clean_base:
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            error_type="MISSING_CONFIG",
            summary="缺少必填配置：请填写 Lyric Aligner FireRed 服务 Base URL。",
            suggestion="请填写微服务地址（例如 http://127.0.0.1:8088），然后重新执行冒烟测试。",
        )

    parsed = urlparse(clean_base)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            error_type="INVALID_URL",
            summary=f"Base URL 格式无效：'{clean_base}'。",
            suggestion="请以 http:// 或 https:// 开头并包含主机与端口（例如 http://127.0.0.1:8088）。",
        )

    is_loopback = (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}
    health_url = resolve_firered_url(clean_base, "/v1/health")

    try:
        with httpx.Client(
            timeout=min(float(cfg.timeout_s), 20.0),
            transport=transport,
            trust_env=not is_loopback,
        ) as client:
            health_resp = client.get(health_url)
    except httpx.HTTPError as exc:
        err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.api_key)
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    if health_resp.status_code >= 400:
        err_type, summary, suggestion = _classify_http_status(
            health_resp.status_code,
            health_resp.text,
            cfg.api_key,
            context="/v1/health",
        )
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=health_resp.status_code,
            error_type=err_type,
            summary=summary,
            suggestion=suggestion,
        )

    try:
        health_body = health_resp.json()
    except ValueError:
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=health_resp.status_code,
            error_type="INVALID_RESPONSE",
            summary="/v1/health 返回了非 JSON 响应。",
            suggestion="请确认填写的是 Lyric Aligner FireRed 服务地址且端口正确（默认 8088）。",
        )

    if not isinstance(health_body, dict) or not bool(health_body.get("ok")):
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=health_resp.status_code,
            error_type="INVALID_RESPONSE",
            summary=f"/v1/health 状态异常：ok={health_body.get('ok') if isinstance(health_body, dict) else 'invalid'}。",
            suggestion="请检查远端 Lyric Aligner FireRed 服务健康状态。",
        )

    service = str(health_body.get("service") or "lyric-aligner-firered")
    version = str(health_body.get("version") or "")
    auth_required = bool(health_body.get("auth_required", False))
    endpoints_raw = health_body.get("endpoints")
    endpoints = endpoints_raw if isinstance(endpoints_raw, dict) else {}

    if auth_required and not cfg.api_key.strip():
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=401,
            error_type="AUTH_ERROR",
            summary="服务端已开启 LYRIC_API_KEY 鉴权，请填写 API Key。",
            suggestion="请在上方填入与服务端 LYRIC_API_KEY 一致的密钥后重新测试。",
        )

    if auth_required or cfg.api_key.strip():
        probe_url = resolve_firered_url(clean_base, "/v1/align/__studio_auth_probe__")
        auth_headers = build_firered_auth_headers(cfg.api_key)
        try:
            with httpx.Client(
                timeout=min(float(cfg.timeout_s), 20.0),
                transport=transport,
                trust_env=not is_loopback,
            ) as client:
                auth_resp = client.get(probe_url, headers=auth_headers)
        except httpx.HTTPError as exc:
            err_type, summary, suggestion = _classify_httpx_exception(exc, cfg.api_key)
            return _make_error_result(
                target="lyric_aligner",
                mode=mode,
                started=started,
                provider="lyric_aligner_firered",
                model=model_label,
                error_type=err_type,
                summary=summary,
                suggestion=suggestion,
            )

        if auth_resp.status_code in (401, 403):
            return _make_error_result(
                target="lyric_aligner",
                mode=mode,
                started=started,
                provider="lyric_aligner_firered",
                model=model_label,
                http_status=auth_resp.status_code,
                error_type="AUTH_ERROR",
                summary=f"API Key 校验失败 (HTTP {auth_resp.status_code})，请核对 LYRIC_API_KEY。",
                suggestion="请检查填写的 API Key 是否与服务端环境变量 LYRIC_API_KEY 一致。",
            )
        if auth_resp.status_code >= 500:
            err_type, summary, suggestion = _classify_http_status(
                auth_resp.status_code,
                auth_resp.text,
                cfg.api_key,
                context="/v1/align/__studio_auth_probe__",
            )
            return _make_error_result(
                target="lyric_aligner",
                mode=mode,
                started=started,
                provider="lyric_aligner_firered",
                model=model_label,
                http_status=auth_resp.status_code,
                error_type=err_type,
                summary=summary,
                suggestion=suggestion,
            )

    discovered_models: list[str] = []
    for candidate in (
        cfg.uvr_model,
        "model_bs_roformer_ep_317_sdr_12.9755.ckpt",
        "firered2",
        "funasr",
    ):
        clean_item = candidate.strip()
        if clean_item and clean_item not in discovered_models:
            discovered_models.append(clean_item)

    if mode == "connectivity":
        return ProviderSmokeTestResult(
            target="lyric_aligner",
            mode=mode,
            ok=True,
            latency_ms=_elapsed_ms(started),
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=200,
            summary=(
                f"Lyric Aligner FireRed 连通与鉴权通过 ({service} v{version or '?'})："
                f"{'需鉴权 (Key 有效)' if auth_required else '免鉴权模式'}。"
            ),
            available_models=discovered_models,
            details={
                "service": service,
                "version": version or "unknown",
                "auth_required": auth_required,
                "separate": str(endpoints.get("separate", "POST /v1/separate")),
                "align": str(endpoints.get("align", "POST /v1/align")),
            },
        )

    try:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            test_wav = tmp_path / "smoke_test.wav"
            test_wav.write_bytes(_build_tiny_test_wav_bytes(duration_s=2))
            client = LyricAlignerClient(cfg, transport=transport)
            artifacts = client.align(
                test_wav,
                tmp_path / "work",
                duration_ms=2000,
                song_title="studio_smoke_test",
            )
        return ProviderSmokeTestResult(
            target="lyric_aligner",
            mode=mode,
            ok=True,
            latency_ms=_elapsed_ms(started),
            provider="lyric_aligner_firered",
            model=model_label,
            http_status=200,
            summary=f"全链路实测通过（job_id={artifacts.job_id}，识别 {len(artifacts.lines)} 行）。",
            available_models=discovered_models,
            details={
                "job_id": artifacts.job_id,
                "line_count": len(artifacts.lines),
                "has_vocals": artifacts.vocals_path is not None,
                "has_instrumental": artifacts.instrumental_path is not None,
            },
        )
    except Exception as exc:
        msg = _redact_secret(str(exc), cfg.api_key)
        return _make_error_result(
            target="lyric_aligner",
            mode=mode,
            started=started,
            provider="lyric_aligner_firered",
            model=model_label,
            error_type="SERVER_ERROR" if isinstance(exc, ProviderError) else "UNKNOWN_ERROR",
            summary=f"全链路实测失败：{msg}",
            suggestion="请确认远端 FireRed 服务 GPU / UVR / ASR 模型已就绪，或调大超时秒数。",
        )


def run_provider_smoke_test(
    settings: StudioSettings,
    request: ProviderSmokeTestRequest,
    *,
    transport: httpx.BaseTransport | None = None,
) -> ProviderSmokeTestResult:
    """Run a non-destructive smoke test against LLM, Image, MiniMax H3, ComfyUI, or FireRed."""
    effective_settings = (
        apply_provider_update(settings, request.override)
        if request.override is not None
        else settings
    )

    if request.target == "llm":
        return _smoke_test_llm(effective_settings, request.mode, transport)
    if request.target == "image":
        return _smoke_test_image(effective_settings, request.mode, transport)
    if request.target == "comfyui":
        return _smoke_test_comfyui(effective_settings, request.mode, transport)
    if request.target == "lyric_aligner":
        return _smoke_test_lyric_aligner(effective_settings, request.mode, transport)
    return _smoke_test_video(effective_settings, request.mode, transport)
