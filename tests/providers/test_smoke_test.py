"""五大 AI 供应商非破坏性冒烟测试、错误归类与模型发现单元测试。

核心功能与职责：
- 验证 `/models` 探活与模型能力（audio/video/image/other）分类准确性
- 验证缺失配置、DNS/TLS/鉴权失败等结构化 `error_type` 诊断输出与密钥脱敏

关联功能文档：
- features/05-provider-config-and-adapters.md
"""

from __future__ import annotations

import base64
import io
import json
import unittest

import httpx
from PIL import Image

from studio.config import (
    ImageProviderConfig,
    ImageProviderConfigUpdate,
    LlmProviderConfig,
    LlmProviderConfigUpdate,
    ProvidersConfigUpdateRequest,
    StudioSettings,
    VideoProviderConfig,
)
from studio.providers.smoke_test import (
    ProviderSmokeTestRequest,
    classify_model_capability,
    run_provider_smoke_test,
)


def _png_b64() -> str:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(80, 120, 240)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class TestProviderSmokeTest(unittest.TestCase):
    def test_precheck_missing_config_and_invalid_url(self) -> None:
        missing = run_provider_smoke_test(
            StudioSettings(llm=LlmProviderConfig(base_url="https://api.minimax.io/v1", api_key="")),
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
        )
        self.assertFalse(missing.ok)
        self.assertEqual(missing.error_type, "MISSING_CONFIG")
        self.assertIsNotNone(missing.error_label)
        self.assertIsNotNone(missing.suggestion)

        bad_url = run_provider_smoke_test(
            StudioSettings(image=ImageProviderConfig(base_url="not-a-valid-url", api_key="key123")),
            ProviderSmokeTestRequest(target="image", mode="connectivity"),
        )
        self.assertFalse(bad_url.ok)
        self.assertEqual(bad_url.error_type, "INVALID_URL")

    def test_network_exception_classifications(self) -> None:
        settings = StudioSettings(
            llm=LlmProviderConfig(base_url="https://api.minimax.io/v1", api_key="secret-k")
        )

        def timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timed out reading response", request=request)

        timeout_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
            transport=httpx.MockTransport(timeout_handler),
        )
        self.assertFalse(timeout_res.ok)
        self.assertEqual(timeout_res.error_type, "TIMEOUT")

        def dns_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("[Errno 11001] getaddrinfo failed", request=request)

        dns_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
            transport=httpx.MockTransport(dns_handler),
        )
        self.assertFalse(dns_res.ok)
        self.assertEqual(dns_res.error_type, "DNS_ERROR")

        def ssl_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("SSL: CERTIFICATE_VERIFY_FAILED", request=request)

        ssl_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
            transport=httpx.MockTransport(ssl_handler),
        )
        self.assertFalse(ssl_res.ok)
        self.assertEqual(ssl_res.error_type, "SSL_ERROR")

        def refused_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("Connection refused", request=request)

        refused_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
            transport=httpx.MockTransport(refused_handler),
        )
        self.assertFalse(refused_res.ok)
        self.assertEqual(refused_res.error_type, "CONNECTION_REFUSED")

    def test_llm_models_discovery_fallback_and_error_types(self) -> None:
        base_settings = StudioSettings(
            llm=LlmProviderConfig(base_url="https://api.minimax.io/v1", api_key="")
        )

        # Case 1: /models returns 200 JSON -> discovers available_models cleanly
        def models_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={"data": [{"id": "MiniMax-M4"}, {"id": "MiniMax-Text-01"}]},
                )
            return httpx.Response(404)

        ok_models = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="llm",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(api_key="unsaved-llm-secret")
                ),
            ),
            transport=httpx.MockTransport(models_handler),
        )
        self.assertTrue(ok_models.ok)
        self.assertEqual(ok_models.available_models, ["MiniMax-M4", "MiniMax-Text-01"])
        self.assertEqual(base_settings.llm.api_key, "")

        # Case 2: /models returns 404 -> falls back to /chat/completions
        def fallback_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(404, text="not found")
            if request.url.path == "/v1/chat/completions":
                return httpx.Response(
                    200,
                    json={
                        "model": "MiniMax-M4",
                        "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                    },
                )
            return httpx.Response(404)

        ok_fallback = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="llm",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(api_key="unsaved-llm-secret")
                ),
            ),
            transport=httpx.MockTransport(fallback_handler),
        )
        self.assertTrue(ok_fallback.ok)
        self.assertEqual(ok_fallback.details["reply_preview"], "OK")

        # Case 3: 401 AUTH_ERROR with secret redaction
        def auth_err_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="Unauthorized for token unsaved-llm-secret")

        err_auth = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="llm",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(api_key="unsaved-llm-secret")
                ),
            ),
            transport=httpx.MockTransport(auth_err_handler),
        )
        self.assertFalse(err_auth.ok)
        self.assertEqual(err_auth.error_type, "AUTH_ERROR")
        self.assertNotIn("unsaved-llm-secret", err_auth.summary)

        # Case 4: HTML 200 -> INVALID_RESPONSE
        def html_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, text="<html>Login Page</html>")

        err_html = run_provider_smoke_test(
            base_settings,
            ProviderSmokeTestRequest(
                target="llm",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    llm=LlmProviderConfigUpdate(api_key="unsaved-llm-secret")
                ),
            ),
            transport=httpx.MockTransport(html_handler),
        )
        self.assertFalse(err_html.ok)
        self.assertEqual(err_html.error_type, "INVALID_RESPONSE")

    def test_image_connectivity_live_and_error_types(self) -> None:
        settings = StudioSettings(
            image=ImageProviderConfig(
                base_url="https://relay.img.test/v1",
                api_key="img-secret-xyz",
                model="gpt-image-1",
            )
        )
        b64 = _png_b64()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "gpt-image-1"}, {"id": "dall-e-3"}]})
            if request.url.path == "/v1/images/generations":
                return httpx.Response(200, json={"data": [{"b64_json": b64}]})
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        conn_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="image", mode="connectivity"),
            transport=transport,
        )
        self.assertTrue(conn_res.ok)
        self.assertEqual(conn_res.available_models, ["gpt-image-1", "dall-e-3"])

        live_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="image", mode="live_generate"),
            transport=transport,
        )
        self.assertTrue(live_res.ok)
        self.assertEqual(live_res.details["width"], 64)

        def rate_limit_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, text="rate limit exceeded")

        rl_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(
                target="image",
                mode="connectivity",
                override=ProvidersConfigUpdateRequest(
                    image=ImageProviderConfigUpdate(model="custom-img")
                ),
            ),
            transport=httpx.MockTransport(rate_limit_handler),
        )
        self.assertFalse(rl_res.ok)
        self.assertEqual(rl_res.error_type, "RATE_LIMITED")
        self.assertEqual(rl_res.http_status, 429)

    def test_video_connectivity_live_and_error_types(self) -> None:
        settings = StudioSettings(
            video=VideoProviderConfig(
                base_url="https://relay.h3.test",
                api_key="h3-secret-xyz",
                model="MiniMax-H3",
            )
        )

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET" and request.url.path == "/v2/query/video_generation":
                return httpx.Response(200, json={"data": [{"id": "MiniMax-H3"}]})
            if request.method == "POST" and request.url.path == "/v2/video_generation":
                body = json.loads(request.content.decode("utf-8"))
                self.assertEqual(body["duration"], 4)
                self.assertEqual(body["resolution"], "480P")
                return httpx.Response(200, json={"task_id": "smoke_h3_1", "status": "queued"})
            if request.method == "GET" and request.url.path == "/v2/query/video_generation/smoke_h3_1":
                return httpx.Response(200, json={"status": "generating"})
            return httpx.Response(404)

        transport = httpx.MockTransport(handler)
        conn_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="video", mode="connectivity"),
            transport=transport,
        )
        self.assertTrue(conn_res.ok)
        self.assertEqual(conn_res.available_models, ["MiniMax-H3"])

        live_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="video", mode="live_generate"),
            transport=transport,
        )
        self.assertTrue(live_res.ok)
        self.assertEqual(live_res.details["remote_task_id"], "smoke_h3_1")

        def server_err_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, text="upstream down")

        srv_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="video", mode="connectivity"),
            transport=httpx.MockTransport(server_err_handler),
        )
        self.assertFalse(srv_res.ok)
        self.assertEqual(srv_res.error_type, "SERVER_ERROR")
        self.assertEqual(srv_res.http_status, 503)

    def test_other_models_audio_categorization_and_mplan_cn_hint(self) -> None:
        self.assertEqual(classify_model_capability("whisper-1"), "audio")
        self.assertEqual(classify_model_capability("gpt-4o-transcribe"), "audio")
        self.assertEqual(classify_model_capability("tts-1-hd"), "audio")
        self.assertEqual(classify_model_capability("MiniMax-H3"), "video")
        self.assertEqual(classify_model_capability("flux-pro"), "image")

        settings = StudioSettings(
            video=VideoProviderConfig(
                base_url="https://relay.other.test/v1",
                api_key="other-secret",
                model="whisper-1",
            )
        )

        def models_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/v1/models":
                return httpx.Response(
                    200,
                    json={
                        "data": [
                            {"id": "whisper-1"},
                            {"id": "tts-1"},
                            {"id": "gpt-4o-transcribe"},
                            {"id": "MiniMax-H3"},
                        ]
                    },
                )
            return httpx.Response(404)

        res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="video", mode="connectivity"),
            transport=httpx.MockTransport(models_handler),
        )
        self.assertTrue(res.ok)
        self.assertEqual(res.details["audio_models_count"], 3)
        self.assertEqual(res.details["video_models_count"], 1)
        self.assertIn("音频处理 3 个", res.summary)

        # MiniMax M Plan China host + 401 should mention region mismatch
        def cn_auth_err(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.host, "api.minimaxi.com")
            return httpx.Response(401, text="invalid api key")

        cn_err = run_provider_smoke_test(
            StudioSettings(
                llm=LlmProviderConfig(
                    base_url="https://api.minimaxi.com/v1",
                    api_key="cn-wrong-key",
                )
            ),
            ProviderSmokeTestRequest(target="llm", mode="connectivity"),
            transport=httpx.MockTransport(cn_auth_err),
        )
        self.assertFalse(cn_err.ok)
        self.assertEqual(cn_err.error_type, "AUTH_ERROR")
        self.assertIn("api.minimaxi.com", cn_err.suggestion or "")


if __name__ == "__main__":
    unittest.main()
