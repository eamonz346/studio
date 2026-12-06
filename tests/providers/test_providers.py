"""MiniMax M4、OpenAI Image 与 MiniMax H3 供应商适配器单元测试。

核心功能与职责：
- 验证 M4 同步与 SSE 流式解析及容错 JSON 提取行为
- 验证 OpenAI Image 尺寸映射与 H3 4~15s/模式互斥/参考上限 Fail-Fast 校验

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from PIL import Image

from studio.config import ImageProviderConfig, LlmProviderConfig, VideoProviderConfig
from studio.providers.base import (
    ImageGenerationRequest,
    ImageReferenceInput,
    LlmChatRequest,
    LlmChatResponse,
    LlmMessage,
    LlmStreamDelta,
    ProviderValidationError,
    VideoGenerationRequest,
    VideoMediaInput,
)
from studio.providers.minimax_h3 import MiniMaxH3RelayProvider, validate_video_request
from studio.providers.minimax_m4 import MiniMaxM4LlmProvider, extract_json_object
from studio.providers.openai_image import OpenAIImageRelayProvider, resolve_openai_image_size


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(10, 200, 150)).save(buf, format="PNG")
    return buf.getvalue()


class TestProviders(unittest.TestCase):
    def test_minimax_m4_extracts_json_after_think_block(self) -> None:
        raw = "<think>reasoning step</think>\n```json\n{\"ok\": true, \"count\": 2}\n```"
        parsed = extract_json_object(raw)
        self.assertEqual(parsed["ok"], True)
        self.assertEqual(parsed["count"], 2)

        def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers.get("Authorization"), "Bearer test-llm-key")
            body = json.loads(request.content.decode("utf-8"))
            self.assertEqual(body["model"], "MiniMax-M4")
            return httpx.Response(
                200,
                json={
                    "model": "MiniMax-M4",
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "{\"hello\": \"world\"}",
                                "reasoning_content": "thought",
                            }
                        }
                    ],
                },
            )

        provider = MiniMaxM4LlmProvider(
            LlmProviderConfig(base_url="https://api.minimax.io/v1", api_key="test-llm-key"),
            transport=httpx.MockTransport(handler),
        )
        resp = provider.chat(
            LlmChatRequest(messages=[LlmMessage(role="user", content="hi")], json_mode=True)
        )
        self.assertEqual(resp.model, "MiniMax-M4")
        self.assertEqual(extract_json_object(resp.content)["hello"], "world")

    def test_openai_image_relay_generations_and_edits(self) -> None:
        self.assertEqual(resolve_openai_image_size("16:9"), "1536x1024")
        self.assertEqual(resolve_openai_image_size("9:16"), "1024x1536")
        self.assertEqual(resolve_openai_image_size("1:1"), "1024x1024")

        png = _png_bytes()
        b64 = base64.b64encode(png).decode("ascii")
        calls: list[str] = []

        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.url.path)
            if request.url.path == "/v1/images/generations":
                return httpx.Response(200, json={"data": [{"b64_json": b64}]})
            if request.url.path == "/v1/images/edits":
                return httpx.Response(
                    200,
                    json={"data": [{"url": "https://cdn.example.com/out.png"}]},
                )
            if request.url.path == "/out.png":
                return httpx.Response(200, content=png, headers={"content-type": "image/png"})
            return httpx.Response(404)

        provider = OpenAIImageRelayProvider(
            ImageProviderConfig(base_url="https://relay.example.com/v1", api_key="img-key"),
            transport=httpx.MockTransport(handler),
        )

        t2i = provider.generate(ImageGenerationRequest(prompt="neon singer", aspect_ratio="16:9"))
        self.assertEqual(t2i.image_bytes, png)
        self.assertEqual(calls[-1], "/v1/images/generations")

        with tempfile.TemporaryDirectory() as tmp:
            ref_path = Path(tmp) / "ref.png"
            ref_path.write_bytes(png)
            i2i = provider.generate(
                ImageGenerationRequest(
                    prompt="edit singer",
                    aspect_ratio="16:9",
                    reference_images=[ImageReferenceInput(file_path=ref_path, mime_type="image/png")],
                )
            )
            self.assertEqual(i2i.image_bytes, png)
            self.assertIn("/v1/images/edits", calls)

    def test_minimax_h3_fail_fast_validation_and_dual_payloads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_img = Path(tmp) / "frame.png"
            p_img.write_bytes(_png_bytes())
            p_aud = Path(tmp) / "slice.mp3"
            p_aud.write_bytes(b"ID3dummy")

            # Mixing first_frame + reference_image must fail fast
            mixed = VideoGenerationRequest(
                mode="FL2VA",
                prompt="test",
                duration_s=8,
                media_inputs=[
                    VideoMediaInput(role="first_frame", file_path=p_img, mime_type="image/png"),
                    VideoMediaInput(role="reference_image", file_path=p_img, mime_type="image/png"),
                ],
            )
            self.assertTrue(len(validate_video_request(mixed)) > 0)

            # FL2VA with last_frame and trim_tail_frames > 2 must fail fast
            bad_trim = VideoGenerationRequest(
                mode="FL2VA",
                prompt="test",
                duration_s=6,
                trim_tail_frames=4,
                media_inputs=[
                    VideoMediaInput(role="first_frame", file_path=p_img, mime_type="image/png"),
                    VideoMediaInput(role="last_frame", file_path=p_img, mime_type="image/png"),
                ],
            )
            self.assertTrue(len(validate_video_request(bad_trim)) > 0)

            # Ref2VA with audio when supports_audio_url=False must fail fast
            ref_req = VideoGenerationRequest(
                mode="Ref2VA",
                prompt="test",
                duration_s=8,
                media_inputs=[
                    VideoMediaInput(role="reference_image", file_path=p_img, mime_type="image/png"),
                    VideoMediaInput(
                        role="reference_audio",
                        file_path=p_aud,
                        mime_type="audio/mpeg",
                        duration_ms=8000,
                        file_size_bytes=1024,
                    ),
                ],
            )
            self.assertTrue(len(validate_video_request(ref_req, supports_audio_url=False)) > 0)
            self.assertEqual(len(validate_video_request(ref_req, supports_audio_url=True)), 0)

            # Valid v2_content & flat_relay submission + polling
            captured_payloads: list[dict[str, object]] = []

            def handler(request: httpx.Request) -> httpx.Response:
                if request.method == "POST":
                    captured_payloads.append(json.loads(request.content.decode("utf-8")))
                    return httpx.Response(200, json={"task_id": "h3_task_99", "status": "queued"})
                if request.method == "GET" and request.url.path.endswith("/h3_task_99"):
                    return httpx.Response(
                        200,
                        json={
                            "status": "completed",
                            "content": {"url": "https://cdn.example.com/result.mp4"},
                        },
                    )
                if request.url.path == "/result.mp4":
                    return httpx.Response(200, content=b"MP4DATA")
                return httpx.Response(404)

            v2_provider = MiniMaxH3RelayProvider(
                VideoProviderConfig(
                    base_url="https://video.example.com",
                    api_key="vid-key",
                    payload_format="v2_content",
                ),
                transport=httpx.MockTransport(handler),
            )
            sub = v2_provider.submit_video(ref_req)
            self.assertEqual(sub.remote_task_id, "h3_task_99")
            self.assertEqual(sub.status, "submitted")
            self.assertIn("content", captured_payloads[0])

            flat_provider = MiniMaxH3RelayProvider(
                VideoProviderConfig(
                    base_url="https://video.example.com",
                    api_key="vid-key",
                    payload_format="flat_relay",
                    ratio_field="aspect_ratio",
                ),
                transport=httpx.MockTransport(handler),
            )
            flat_provider.submit_video(ref_req)
            self.assertIn("reference_image_urls", captured_payloads[1])
            self.assertIn("audio_urls", captured_payloads[1])
            self.assertIn("aspect_ratio", captured_payloads[1])

            status = v2_provider.query_video_task("h3_task_99")
            self.assertEqual(status.status, "completed")
            self.assertEqual(v2_provider.download_video(status.video_url or ""), b"MP4DATA")

            with self.assertRaises(ProviderValidationError):
                v2_provider.submit_video(mixed)

    def test_minimax_m4_sse_streaming_and_unclosed_think(self) -> None:
        unclosed = "<think>drafting json {ignored}\n{\"ok\": true, \"mode\": \"sse\"}"
        parsed_unclosed = extract_json_object(unclosed)
        self.assertEqual(parsed_unclosed["ok"], True)
        self.assertEqual(parsed_unclosed["mode"], "sse")

        sse_body = (
            ": keep-alive\n\n"
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"reasoning_content":"step 1"}}]}\n\n'
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"content":"{\\"status\\": "}}]}\n\n'
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"content":"\\"stream_ok\\", \\"count\\": 3}"}}]}\n\n'
            "data: [DONE]\n\n"
        )

        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            self.assertTrue(body.get("stream"))
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream; charset=utf-8"},
                content=sse_body.encode("utf-8"),
            )

        provider = MiniMaxM4LlmProvider(
            LlmProviderConfig(
                base_url="https://api.minimaxi.com/v1",
                api_key="test-stream-key",
                timeout_s=30.0,
            ),
            transport=httpx.MockTransport(handler),
        )
        resp = provider.chat(
            LlmChatRequest(
                messages=[LlmMessage(role="user", content="stream test")],
                json_mode=True,
                stream=True,
            )
        )
        self.assertEqual(resp.model, "MiniMax-M4")
        self.assertEqual(resp.reasoning_content, "step 1")
        parsed = extract_json_object(resp.content)
        self.assertEqual(parsed["status"], "stream_ok")
        self.assertEqual(parsed["count"], 3)

    def test_minimax_m4_iter_chat_yields_incremental_deltas_and_final_response(self) -> None:
        sse_body = (
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"reasoning_content":"think A"}}]}\n\n'
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"content":"{\\"ok\\": "}}]}\n\n'
            'data: {"model":"MiniMax-M4","choices":[{"delta":{"content":"true}"}}]}\n\n'
            "data: [DONE]\n\n"
        )

        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/event-stream; charset=utf-8"},
                content=sse_body.encode("utf-8"),
            )

        provider = MiniMaxM4LlmProvider(
            LlmProviderConfig(base_url="https://api.minimaxi.com/v1", api_key="test-stream-key"),
            transport=httpx.MockTransport(handler),
        )
        items = list(
            provider.iter_chat(
                LlmChatRequest(messages=[LlmMessage(role="user", content="stream")], json_mode=True)
            )
        )
        deltas = [item for item in items if isinstance(item, LlmStreamDelta)]
        finals = [item for item in items if isinstance(item, LlmChatResponse)]
        self.assertEqual([(d.channel, d.text) for d in deltas], [
            ("reasoning", "think A"),
            ("content", '{"ok": '),
            ("content", "true}"),
        ])
        self.assertEqual(len(finals), 1)
        self.assertEqual(finals[0].reasoning_content, "think A")
        self.assertEqual(finals[0].content, '{"ok": true}')


if __name__ == "__main__":
    unittest.main()
