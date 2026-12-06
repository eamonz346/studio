"""MiniMax M4 LLM 供应商适配器（基于 OpenAI 兼容 Chat Completions 协议）。

核心功能与职责：
- 实现同步补全与 SSE 增量流式响应解析（支持正文与思维链 `reasoning_content`）
- 提供容错 JSON 对象抽取函数 `extract_json_object`，服务编剧、优化与字幕翻译

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import re

import httpx

from studio.config import LlmProviderConfig
from studio.providers.base import (
    LlmChatRequest,
    LlmChatResponse,
    LlmStreamDelta,
    ProviderConfigError,
    ProviderError,
)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_UNCLOSED_THINK_TAG_RE = re.compile(r"<think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def extract_json_object(text: str) -> dict[str, object]:
    """Extract a JSON object from LLM text, stripping <think> tags and code fences."""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    cleaned = _UNCLOSED_THINK_TAG_RE.sub("", cleaned).strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match is not None:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end > start:
        candidate = cleaned[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as first_exc:
            decoder = json.JSONDecoder()
            search_idx = start
            while search_idx != -1:
                try:
                    decoded, _ = decoder.raw_decode(cleaned, search_idx)
                    if isinstance(decoded, dict):
                        return decoded
                except json.JSONDecodeError:
                    pass
                search_idx = cleaned.find("{", search_idx + 1)
            raise ProviderError(f"LLM returned invalid JSON object: {first_exc}") from first_exc

    raise ProviderError("LLM response did not contain a valid JSON object.")


class MiniMaxM4LlmProvider:
    """MiniMax M4 provider calling POST {base_url}/chat/completions."""

    provider_name = "minimax_m4"

    def __init__(
        self,
        config: LlmProviderConfig,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.config = config
        self.model_name = config.model
        self._transport = transport

    def _ensure_configured(self) -> None:
        if not self.config.is_configured:
            raise ProviderConfigError(
                "MiniMax M4 LLM 未配置完整：请设置环境变量 MINIMAX_LLM_BASE_URL 与 MINIMAX_LLM_API_KEY。"
            )

    def _build_chat_request_parts(
        self, request: LlmChatRequest
    ) -> tuple[str, dict[str, object], dict[str, str], httpx.Timeout]:
        url = f"{self.config.base_url.rstrip('/')}/chat/completions"
        payload: dict[str, object] = {
            "model": self.config.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            payload["max_tokens"] = request.max_tokens
        if request.json_mode:
            payload["response_format"] = {"type": "json_object"}
        effort = request.reasoning_effort or self.config.reasoning_effort
        if effort:
            payload["reasoning_effort"] = effort
        if request.stream:
            payload["stream"] = True

        headers = {
            "Authorization": f"Bearer {self.config.api_key}",
            "Content-Type": "application/json",
        }
        timeout = httpx.Timeout(
            connect=15.0,
            read=max(self.config.timeout_s, 120.0),
            write=30.0,
            pool=15.0,
        )
        return url, payload, headers, timeout

    def chat(self, request: LlmChatRequest) -> LlmChatResponse:
        self._ensure_configured()
        url, payload, headers, timeout = self._build_chat_request_parts(request)

        if request.stream:
            return self._chat_stream(url=url, payload=payload, headers=headers, timeout=timeout, request=request)

        try:
            with httpx.Client(
                timeout=timeout,
                transport=self._transport,
            ) as client:
                resp = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise ProviderError(f"MiniMax M4 请求网络异常: {exc}") from exc

        if resp.status_code >= 400:
            snippet = resp.text[:400].replace(self.config.api_key, "***")
            raise ProviderError(
                f"MiniMax M4 HTTP {resp.status_code}: {snippet}"
            )

        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError("MiniMax M4 返回了非 JSON 响应。") from exc

        return self._parse_non_stream_body(body)

    def _parse_non_stream_body(self, body: object) -> LlmChatResponse:
        if not isinstance(body, dict):
            raise ProviderError("MiniMax M4 返回了非 JSON 对象响应。")
        choices = body.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ProviderError("MiniMax M4 响应缺少 choices 字段。")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if not isinstance(message, dict):
            raise ProviderError("MiniMax M4 响应 choices[0].message 格式无效。")

        content = str(message.get("content") or "")
        reasoning = (
            str(message["reasoning_content"])
            if message.get("reasoning_content") is not None
            else None
        )
        return LlmChatResponse(
            model=str(body.get("model") or self.config.model),
            content=content,
            reasoning_content=reasoning,
            raw_response=body,
        )

    def iter_chat(
        self, request: LlmChatRequest
    ) -> Iterator[LlmStreamDelta | LlmChatResponse]:
        """Stream incremental reasoning/content deltas followed by the final LlmChatResponse."""
        self._ensure_configured()
        stream_req = request.model_copy(update={"stream": True})
        url, payload, headers, timeout = self._build_chat_request_parts(stream_req)

        content_parts: list[str] = []
        reasoning_parts: list[str] = []
        model_name = self.config.model
        chunk_count = 0

        try:
            with (
                httpx.Client(timeout=timeout, transport=self._transport) as client,
                client.stream("POST", url, json=payload, headers=headers) as resp,
            ):
                if resp.status_code >= 400:
                    resp.read()
                    snippet = resp.text[:400].replace(self.config.api_key, "***")
                    raise ProviderError(f"MiniMax M4 HTTP {resp.status_code}: {snippet}")

                content_type = resp.headers.get("content-type", "").lower()
                if "application/json" in content_type and "text/event-stream" not in content_type:
                    resp.read()
                    try:
                        parsed_resp = self._parse_non_stream_body(resp.json())
                    except ValueError as exc:
                        raise ProviderError("MiniMax M4 返回了非 JSON 响应。") from exc
                    if parsed_resp.reasoning_content:
                        yield LlmStreamDelta(
                            channel="reasoning", text=parsed_resp.reasoning_content
                        )
                    if parsed_resp.content:
                        yield LlmStreamDelta(channel="content", text=parsed_resp.content)
                    yield parsed_resp
                    return

                raw_lines: list[str] = []
                saw_sse_data = False
                for raw_line in resp.iter_lines():
                    line = raw_line.strip()
                    if not line or line.startswith(":"):
                        continue
                    if not saw_sse_data and line.startswith("{"):
                        raw_lines.append(raw_line)
                        continue
                    if raw_lines and not line.startswith("data:"):
                        raw_lines.append(raw_line)
                        continue
                    if not line.startswith("data:"):
                        continue

                    saw_sse_data = True
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break

                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(f"MiniMax M4 SSE 分片 JSON 无效: {exc}") from exc

                    if not isinstance(chunk, dict):
                        continue
                    if "error" in chunk and chunk["error"] is not None:
                        err_text = str(chunk["error"]).replace(self.config.api_key, "***")
                        raise ProviderError(f"MiniMax M4 流式响应错误: {err_text[:400]}")

                    chunk_count += 1
                    if chunk.get("model"):
                        model_name = str(chunk["model"])
                    choices = chunk.get("choices")
                    if not isinstance(choices, list) or not choices:
                        continue
                    first_choice = choices[0]
                    if not isinstance(first_choice, dict):
                        continue
                    delta = first_choice.get("delta")
                    if isinstance(delta, dict):
                        delta_reasoning = delta.get("reasoning_content")
                        if delta_reasoning:
                            reasoning_text = str(delta_reasoning)
                            reasoning_parts.append(reasoning_text)
                            yield LlmStreamDelta(channel="reasoning", text=reasoning_text)
                        delta_content = delta.get("content")
                        if delta_content:
                            content_text = str(delta_content)
                            content_parts.append(content_text)
                            yield LlmStreamDelta(channel="content", text=content_text)
                    elif not content_parts and isinstance(first_choice.get("message"), dict):
                        msg_content = first_choice["message"].get("content")
                        if msg_content:
                            content_text = str(msg_content)
                            content_parts.append(content_text)
                            yield LlmStreamDelta(channel="content", text=content_text)

                if raw_lines and not saw_sse_data:
                    try:
                        body = json.loads("\n".join(raw_lines))
                    except ValueError as exc:
                        raise ProviderError("MiniMax M4 返回了非 JSON 响应。") from exc
                    parsed_resp = self._parse_non_stream_body(body)
                    if parsed_resp.reasoning_content:
                        yield LlmStreamDelta(
                            channel="reasoning", text=parsed_resp.reasoning_content
                        )
                    if parsed_resp.content:
                        yield LlmStreamDelta(channel="content", text=parsed_resp.content)
                    yield parsed_resp
                    return
        except httpx.HTTPError as exc:
            raise ProviderError(f"MiniMax M4 请求网络异常: {exc}") from exc

        if chunk_count == 0 and not content_parts:
            raise ProviderError("MiniMax M4 流式响应为空。")

        yield LlmChatResponse(
            model=model_name,
            content="".join(content_parts),
            reasoning_content="".join(reasoning_parts) or None,
            raw_response={"streamed": True, "chunk_count": chunk_count},
        )

    def _chat_stream(
        self,
        *,
        url: str,
        payload: dict[str, object],
        headers: dict[str, str],
        timeout: httpx.Timeout,
        request: LlmChatRequest | None = None,
    ) -> LlmChatResponse:
        del url, payload, headers, timeout
        if request is None:
            raise ProviderError("MiniMax M4 流式请求参数缺失。")
        final_response: LlmChatResponse | None = None
        for item in self.iter_chat(request):
            if isinstance(item, LlmChatResponse):
                final_response = item
        if final_response is None:
            raise ProviderError("MiniMax M4 流式响应未返回完成结果。")
        return final_response
