"""第三方 MiniMax H3 视频中转站适配器及 Fail-Fast 契约前置校验器。

核心功能与职责：
- 在发起付费请求前强制校验 4~15s 时长、模式互斥、`trim_tail_frames` 与参考上限
- 兼容 `v2_content` / `flat_relay` 字段差异及 `data_uri` / `public_url` 媒体传输

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import base64
from collections.abc import Callable

import httpx

from studio.config import VideoProviderConfig
from studio.providers.base import (
    ProviderConfigError,
    ProviderError,
    ProviderValidationError,
    VideoGenerationRequest,
    VideoMediaInput,
    VideoTaskStatus,
    VideoTaskSubmission,
)

VALID_H3_RESOLUTIONS = frozenset({"480P", "768P", "1080P", "2K"})
H3_MAX_REF_IMAGES = 9
H3_MAX_REF_VIDEOS = 3
H3_MAX_REF_AUDIOS = 3
H3_REF_AV_MIN_MS = 2_000
H3_REF_AV_MAX_MS = 15_000
H3_MAX_AUDIO_BYTES = 15 * 1024 * 1024


def validate_video_request(
    request: VideoGenerationRequest,
    *,
    supports_audio_url: bool = True,
) -> list[str]:
    """Fail-Fast validation of MiniMax H3 constraints prior to any paid API call.

    Returns a list of violation descriptions (empty when valid).
    """
    errors: list[str] = []
    if not (4 <= request.duration_s <= 15):
        errors.append(f"MiniMax H3 duration_s 必须在 4~15s 之间，当前为 {request.duration_s}s。")

    if request.resolution not in VALID_H3_RESOLUTIONS:
        errors.append(
            f"Unsupported H3 resolution '{request.resolution}'. "
            f"Allowed: {sorted(VALID_H3_RESOLUTIONS)}."
        )

    fl_inputs = [m for m in request.media_inputs if m.role in ("first_frame", "last_frame")]
    ref_inputs = [
        m
        for m in request.media_inputs
        if m.role in ("reference_image", "reference_video", "reference_audio")
    ]

    if fl_inputs and ref_inputs:
        errors.append("MiniMax H3 禁止混用首尾帧 (first_frame/last_frame) 与全参考 (reference_*)。")

    if request.mode in ("FL2VA", "I2VA") and ref_inputs:
        errors.append(f"模式 {request.mode} 不允许传入 reference_* 全参考素材。")
    if request.mode == "Ref2VA" and fl_inputs:
        errors.append("Ref2VA 模式不允许传入 first_frame/last_frame。")

    has_last_frame = any(m.role == "last_frame" for m in fl_inputs)
    if has_last_frame and request.trim_tail_frames is not None and request.trim_tail_frames > 2:
        errors.append(
            f"带 last_frame 的 FL2VA 镜头要求 trim_tail_frames <= 2，当前为 {request.trim_tail_frames} 帧。"
        )

    ref_images = [m for m in ref_inputs if m.role == "reference_image"]
    ref_videos = [m for m in ref_inputs if m.role == "reference_video"]
    ref_audios = [m for m in ref_inputs if m.role == "reference_audio"]

    if len(ref_images) > H3_MAX_REF_IMAGES:
        errors.append(f"Ref2VA 参考图最多 {H3_MAX_REF_IMAGES} 张，当前 {len(ref_images)} 张。")
    if len(ref_videos) > H3_MAX_REF_VIDEOS:
        errors.append(f"Ref2VA 参考视频最多 {H3_MAX_REF_VIDEOS} 段，当前 {len(ref_videos)} 段。")
    if len(ref_audios) > H3_MAX_REF_AUDIOS:
        errors.append(f"Ref2VA 参考音频最多 {H3_MAX_REF_AUDIOS} 段，当前 {len(ref_audios)} 段。")

    if ref_audios and not supports_audio_url:
        errors.append(
            "当前配置的视频中转站不支持 audio_url（VIDEO_API_SUPPORTS_AUDIO_URL=false）。"
        )

    for item in ref_videos:
        if item.duration_ms is not None and not (
            H3_REF_AV_MIN_MS <= item.duration_ms <= H3_REF_AV_MAX_MS
        ):
            errors.append(
                f"参考视频 '{item.file_path.name}' 时长必须在 2~15s 之间，当前 {item.duration_ms}ms。"
            )

    for item in ref_audios:
        if item.duration_ms is not None and not (
            H3_REF_AV_MIN_MS <= item.duration_ms <= H3_REF_AV_MAX_MS
        ):
            errors.append(
                f"参考音频 '{item.file_path.name}' 时长必须在 2~15s 之间，当前 {item.duration_ms}ms。"
            )
        if item.file_size_bytes is not None and item.file_size_bytes > H3_MAX_AUDIO_BYTES:
            errors.append(
                f"参考音频 '{item.file_path.name}' 超过 15MB 限制（{item.file_size_bytes} bytes）。"
            )

    return errors


def _default_media_resolver(
    media: VideoMediaInput, config: VideoProviderConfig
) -> str:
    if config.media_transport == "public_url":
        if not config.public_base_url.strip():
            raise ProviderConfigError(
                "VIDEO_API_MEDIA_TRANSPORT=public_url 需要设置 STUDIO_PUBLIC_BASE_URL。"
            )
        if not media.asset_id:
            raise ProviderValidationError("public_url 传输模式要求素材具备 asset_id。")
        return f"{config.public_base_url.rstrip('/')}/api/assets/{media.asset_id}/file"

    if not media.file_path.exists():
        raise ProviderValidationError(f"视频生成素材文件不存在: {media.file_path.name}")
    encoded = base64.b64encode(media.file_path.read_bytes()).decode("ascii")
    return f"data:{media.mime_type};base64,{encoded}"


def build_h3_create_payload(
    request: VideoGenerationRequest,
    config: VideoProviderConfig,
    media_url_resolver: Callable[[VideoMediaInput, VideoProviderConfig], str] | None = None,
) -> dict[str, object]:
    """Compile a VideoGenerationRequest into either official v2 content[] or flat_relay JSON."""
    resolver = media_url_resolver or _default_media_resolver
    payload: dict[str, object] = {
        "model": config.model,
        "duration": request.duration_s,
        "resolution": request.resolution,
        config.ratio_field: request.aspect_ratio,
    }
    if request.seed is not None:
        payload["seed"] = request.seed

    if config.payload_format == "v2_content":
        content: list[dict[str, object]] = [{"type": "text", "text": request.prompt}]
        for item in request.media_inputs:
            url_val = resolver(item, config)
            if item.role in ("first_frame", "last_frame", "reference_image"):
                content.append(
                    {
                        "type": "image_url",
                        "role": item.role,
                        "image_url": {"url": url_val},
                    }
                )
            elif item.role == "reference_video":
                content.append(
                    {
                        "type": "video_url",
                        "role": item.role,
                        "video_url": {"url": url_val},
                    }
                )
            elif item.role == "reference_audio":
                content.append(
                    {
                        "type": "audio_url",
                        "role": item.role,
                        "audio_url": {"url": url_val},
                    }
                )
        payload["content"] = content
        return payload

    # flat_relay format
    payload["prompt"] = request.prompt
    ref_img_urls: list[str] = []
    ref_vid_urls: list[str] = []
    ref_aud_urls: list[str] = []
    for item in request.media_inputs:
        url_val = resolver(item, config)
        if item.role == "first_frame":
            payload["image_url"] = url_val
        elif item.role == "last_frame":
            payload["last_image_url"] = url_val
        elif item.role == "reference_image":
            ref_img_urls.append(url_val)
        elif item.role == "reference_video":
            ref_vid_urls.append(url_val)
        elif item.role == "reference_audio":
            ref_aud_urls.append(url_val)

    if ref_img_urls:
        payload["reference_image_urls"] = ref_img_urls
    if ref_vid_urls:
        payload["video_urls"] = ref_vid_urls
    if ref_aud_urls:
        payload["audio_urls"] = ref_aud_urls
    return payload


def _normalize_task_status(raw_status: str) -> str:
    lowered = raw_status.strip().lower()
    if lowered in {"completed", "succeeded", "success", "done"}:
        return "completed"
    if lowered in {"failed", "error", "canceled", "cancelled"}:
        return "failed"
    if lowered in {"generating", "processing", "running", "in_progress"}:
        return "running"
    return "submitted"


def _extract_video_url(body: dict[str, object]) -> str | None:
    content = body.get("content")
    if isinstance(content, dict) and content.get("url"):
        return str(content["url"])
    if isinstance(content, list):
        for entry in content:
            if isinstance(entry, dict):
                if entry.get("url"):
                    return str(entry["url"])
                v_url = entry.get("video_url")
                if isinstance(v_url, dict) and v_url.get("url"):
                    return str(v_url["url"])
    for key in ("video_url", "url", "file_url"):
        if body.get(key):
            return str(body[key])
    data = body.get("data")
    if isinstance(data, dict):
        for key in ("video_url", "url"):
            if data.get(key):
                return str(data[key])
    return None


class MiniMaxH3RelayProvider:
    """Third-party MiniMax H3 video relay adapter supporting v2_content & flat_relay."""

    provider_name = "minimax_h3_relay"

    def __init__(
        self,
        config: VideoProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
        media_url_resolver: Callable[[VideoMediaInput, VideoProviderConfig], str] | None = None,
    ) -> None:
        self.config = config
        self.model_name = config.model
        self._transport = transport
        self._media_url_resolver = media_url_resolver

    def _ensure_configured(self) -> None:
        if not self.config.is_configured:
            raise ProviderConfigError(
                "第三方 MiniMax H3 视频中转站未配置完整：请设置 VIDEO_API_BASE_URL 与 VIDEO_API_KEY。"
            )

    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        violations = validate_video_request(
            request, supports_audio_url=self.config.supports_audio_url
        )
        if violations:
            raise ProviderValidationError(" ".join(violations))
        self._ensure_configured()

        payload = build_h3_create_payload(
            request,
            self.config,
            media_url_resolver=self._media_url_resolver,
        )
        create_path = "/" + self.config.create_path.lstrip("/")
        url = f"{self.config.base_url.rstrip('/')}{create_path}"
        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }

        try:
            with httpx.Client(
                timeout=self.config.timeout_s,
                transport=self._transport,
            ) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"MiniMax H3 提交任务网络异常: {exc}") from exc

        if resp.status_code >= 400:
            snippet = resp.text[:400].replace(self.config.api_key, "***")
            raise ProviderError(f"MiniMax H3 中转站 HTTP {resp.status_code}: {snippet}")

        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError("MiniMax H3 中转站返回了非 JSON 响应。") from exc

        task_id = (
            body.get("task_id")
            or body.get("id")
            or (body.get("data") or {}).get("task_id")
            if isinstance(body, dict)
            else None
        )
        if not task_id:
            raise ProviderError("MiniMax H3 提交响应缺少 task_id。")

        raw_status = str(body.get("status") or "submitted")
        normalized = _normalize_task_status(raw_status)
        return VideoTaskSubmission(
            provider=self.provider_name,
            model=self.config.model,
            remote_task_id=str(task_id),
            status=normalized,  # type: ignore[arg-type]
            raw_request=payload,
            raw_response=body if isinstance(body, dict) else {},
        )

    def query_video_task(self, remote_task_id: str) -> VideoTaskStatus:
        self._ensure_configured()
        query_path = "/" + self.config.query_path_template.format(
            task_id=remote_task_id
        ).lstrip("/")
        url = f"{self.config.base_url.rstrip('/')}{query_path}"
        headers = {"Authorization": f"Bearer {self.config.api_key}"}

        try:
            with httpx.Client(
                timeout=self.config.timeout_s,
                transport=self._transport,
            ) as client:
                resp = client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"MiniMax H3 查询状态网络异常: {exc}") from exc

        if resp.status_code >= 400:
            snippet = resp.text[:400].replace(self.config.api_key, "***")
            raise ProviderError(f"MiniMax H3 查询 HTTP {resp.status_code}: {snippet}")

        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError("MiniMax H3 查询返回了非 JSON 响应。") from exc

        if not isinstance(body, dict):
            raise ProviderError("MiniMax H3 查询响应格式无效。")

        raw_status = str(body.get("status") or "running")
        normalized = _normalize_task_status(raw_status)
        video_url = _extract_video_url(body)
        err_msg = body.get("error") or body.get("error_message") or body.get("message")
        if isinstance(err_msg, dict):
            err_msg = err_msg.get("message") or str(err_msg)

        return VideoTaskStatus(
            remote_task_id=remote_task_id,
            status=normalized,  # type: ignore[arg-type]
            video_url=video_url,
            error_message=str(err_msg) if (normalized == "failed" and err_msg) else None,
            raw_response=body,
        )

    def download_video(self, url: str) -> bytes:
        try:
            with httpx.Client(
                timeout=self.config.timeout_s,
                transport=self._transport,
            ) as client:
                resp = client.get(url)
                resp.raise_for_status()
                return resp.content
        except httpx.HTTPError as exc:
            raise ProviderError(f"下载 MiniMax H3 成片失败: {exc}") from exc
