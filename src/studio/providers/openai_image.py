"""第三方 OpenAI Image 中转站生图适配器（支持文生图与参考图编辑）。

核心功能与职责：
- 将横屏/竖屏/方屏比例归一化为 OpenAI Images 标准像素尺寸并调用 `/generations` 或 `/edits`
- 兼容 `b64_json` 与临时下载 URL 返回格式，统一落盘为本地二进制图片字节

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import base64
import re

import httpx

from studio.config import ImageProviderConfig
from studio.providers.base import (
    ImageGenerationRequest,
    ImageGenerationResult,
    ProviderConfigError,
    ProviderError,
    ProviderValidationError,
)

_WXH_RE = re.compile(r"^\d{3,4}x\d{3,4}$")

_ASPECT_RATIO_TO_OPENAI_SIZE: dict[str, str] = {
    "16:9": "1536x1024",
    "21:9": "1536x1024",
    "4:3": "1536x1024",
    "9:16": "1024x1536",
    "3:4": "1024x1536",
    "1:1": "1024x1024",
    "adaptive": "1536x1024",
}


def resolve_openai_image_size(aspect_ratio: str, explicit_size: str | None = None) -> str:
    """Normalize an aspect ratio or explicit size string into OpenAI Image WxH format."""
    if explicit_size:
        clean = explicit_size.strip().lower()
        if not _WXH_RE.match(clean):
            raise ProviderValidationError(
                f"Invalid image size '{explicit_size}'. Expected WxH such as 1536x1024."
            )
        return clean
    return _ASPECT_RATIO_TO_OPENAI_SIZE.get(aspect_ratio.strip(), "1536x1024")


class OpenAIImageRelayProvider:
    """Third-party OpenAI Images API relay adapter (/images/generations & /images/edits)."""

    provider_name = "openai_image_relay"

    def __init__(
        self,
        config: ImageProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.model_name = config.model
        self._transport = transport

    def _ensure_configured(self) -> None:
        if not self.config.is_configured:
            raise ProviderConfigError(
                "第三方 OpenAI Image 中转站未配置完整：请设置 IMAGE_API_BASE_URL 与 IMAGE_API_KEY。"
            )

    def _download_image_url(self, client: httpx.Client, url: str) -> tuple[bytes, str]:
        try:
            resp = client.get(url)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise ProviderError(f"下载生成图片失败: {exc}") from exc
        mime = resp.headers.get("content-type", "image/png").split(";")[0].strip()
        return resp.content, mime or "image/png"

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        self._ensure_configured()
        size = resolve_openai_image_size(request.aspect_ratio, request.size)
        base_url = self.config.base_url.rstrip("/")
        headers = {"Authorization": f"Bearer {self.config.api_key}"}

        try:
            with httpx.Client(
                timeout=self.config.timeout_s,
                transport=self._transport,
            ) as client:
                if not request.reference_images:
                    payload: dict[str, object] = {
                        "model": self.config.model,
                        "prompt": request.prompt,
                        "size": size,
                        "n": 1,
                    }
                    if request.quality:
                        payload["quality"] = request.quality
                    resp = client.post(
                        f"{base_url}/images/generations",
                        json=payload,
                        headers={**headers, "Content-Type": "application/json"},
                    )
                else:
                    files: list[tuple[str, tuple[str, bytes, str]]] = []
                    field_name = "image" if len(request.reference_images) == 1 else "image[]"
                    for ref in request.reference_images:
                        if not ref.file_path.exists():
                            raise ProviderValidationError(
                                f"参考图文件不存在: {ref.file_path.name}"
                            )
                        files.append(
                            (
                                field_name,
                                (
                                    ref.file_path.name,
                                    ref.file_path.read_bytes(),
                                    ref.mime_type,
                                ),
                            )
                        )
                    form_data: dict[str, str] = {
                        "model": self.config.model,
                        "prompt": request.prompt,
                        "size": size,
                        "n": "1",
                    }
                    if request.quality:
                        form_data["quality"] = request.quality
                    resp = client.post(
                        f"{base_url}/images/edits",
                        data=form_data,
                        files=files,
                        headers=headers,
                    )

                if resp.status_code >= 400:
                    snippet = resp.text[:400].replace(self.config.api_key, "***")
                    raise ProviderError(
                        f"OpenAI Image 中转站 HTTP {resp.status_code}: {snippet}"
                    )

                try:
                    body = resp.json()
                except ValueError as exc:
                    raise ProviderError("OpenAI Image 中转站返回了非 JSON 响应。") from exc

                data_items = body.get("data")
                if not isinstance(data_items, list) or not data_items:
                    raise ProviderError("OpenAI Image 响应缺少 data 数组。")
                item = data_items[0]
                if not isinstance(item, dict):
                    raise ProviderError("OpenAI Image 响应 data[0] 格式无效。")

                revised_prompt = (
                    str(item["revised_prompt"]) if item.get("revised_prompt") else None
                )
                if item.get("b64_json"):
                    raw_bytes = base64.b64decode(str(item["b64_json"]))
                    mime = "image/png"
                elif item.get("url"):
                    raw_bytes, mime = self._download_image_url(client, str(item["url"]))
                else:
                    raise ProviderError("OpenAI Image 响应既没有 b64_json 也没有 url。")

                return ImageGenerationResult(
                    provider=self.provider_name,
                    model=self.config.model,
                    image_bytes=raw_bytes,
                    mime_type=mime,
                    revised_prompt=revised_prompt,
                    raw_response=body if isinstance(body, dict) else {},
                )
        except httpx.HTTPError as exc:
            raise ProviderError(f"OpenAI Image 中转站请求网络异常: {exc}") from exc
