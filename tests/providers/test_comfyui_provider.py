"""ComfyUI 视频适配器鉴权模式、工作流模板渲染与产物解析单元测试。

核心功能与职责：
- 验证 `auto`/`basic`/`login_form`/`multi_user` 鉴权登录与敏感密码日志脱敏
- 验证 JSON 工作流占位符替换、空媒体节点自动剪枝与视频产物提取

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

from studio.config import ComfyUIProviderConfig, DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON, StudioSettings
from studio.providers.base import VideoGenerationRequest, VideoMediaInput
from studio.providers.comfyui_video import (
    ComfyUIVideoProvider,
    compute_h3_frame_count,
    render_comfyui_workflow,
)
from studio.providers.smoke_test import ProviderSmokeTestRequest, run_provider_smoke_test


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(120, 60, 200)).save(buf, format="PNG")
    return buf.getvalue()


class TestComfyUIVideoProvider(unittest.TestCase):
    def test_render_comfyui_workflow_preserves_numeric_types(self) -> None:
        tpl = json.dumps(
            {
                "1": {
                    "class_type": "EmptyLatentVideo",
                    "inputs": {
                        "width": "{{width}}",
                        "height": "{{height}}",
                        "length": "{{frame_count}}",
                        "text": "scene: {{prompt}}",
                    },
                }
            }
        )
        rendered = render_comfyui_workflow(
            tpl,
            {"width": 832, "height": 480, "frame_count": 96, "prompt": "neon dance"},
        )
        inputs = rendered["1"]["inputs"]  # type: ignore[index]
        self.assertIs(type(inputs["width"]), int)
        self.assertEqual(inputs["width"], 832)
        self.assertEqual(inputs["length"], 96)
        self.assertEqual(inputs["text"], "scene: neon dance")

    def test_h3_frame_grid_prunes_empty_last_frame_and_extracts_save_video(self) -> None:
        self.assertEqual(compute_h3_frame_count(5, 24), 124)
        self.assertEqual(compute_h3_frame_count(8, 24), 192)
        self.assertEqual(compute_h3_frame_count(10, 24), 243)
        self.assertEqual(compute_h3_frame_count(15, 24), 362)

        rendered = render_comfyui_workflow(
            DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON,
            {
                "prompt": "neon dancer",
                "duration_s": 8,
                "fps": 24,
                "frame_count": 192,
                "h3_frame_count": compute_h3_frame_count(8, 24),
                "width": 832,
                "height": 480,
                "seed": 7,
                "model": "MiniMax-H3/Comfy-Org/minimax_h3_fl2va_int8_convrot.safetensors",
                "first_frame": "first.png",
                "last_frame": "",
            },
        )
        self.assertNotIn("22", rendered)
        self.assertNotIn("22_scale", rendered)
        h3_inputs = rendered["17"]["inputs"]  # type: ignore[index]
        self.assertEqual(h3_inputs["first_frame"], ["1", 0])
        self.assertNotIn("last_frame", h3_inputs)
        self.assertEqual(h3_inputs["length"], 192)

        provider = ComfyUIVideoProvider(
            ComfyUIProviderConfig(
                base_url="https://comfy.example.com",
                auth_mode="basic",
                username="alice",
                password="pass",
            )
        )
        url = provider._extract_output_video_url(
            {
                "outputs": {
                    "27": {
                        "images": [
                            {
                                "filename": "MiniMax_H3_studio_00001_.mp4",
                                "subfolder": "video",
                                "type": "output",
                                "metadata": {"kind": "video"},
                            }
                        ],
                        "animated": [True],
                    }
                }
            }
        )
        self.assertEqual(
            url,
            "https://comfy.example.com/view?filename=MiniMax_H3_studio_00001_.mp4&subfolder=video&type=output",
        )

    def test_basic_auth_submit_queue_history_and_download(self) -> None:
        expected_auth = "Basic " + base64.b64encode(b"alice:pass12345").decode("ascii")
        history_calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal history_calls
            self.assertEqual(request.headers.get("Authorization"), expected_auth)
            if request.url.path == "/system_stats":
                return httpx.Response(200, json={"system": {"comfyui_version": "0.3.10"}, "devices": []})
            if request.url.path == "/upload/image":
                return httpx.Response(200, json={"name": "uploaded_frame.png"})
            if request.url.path == "/prompt":
                body = json.loads(request.content.decode("utf-8"))
                self.assertIn("prompt", body)
                return httpx.Response(200, json={"prompt_id": "comfy_job_01"})
            if request.url.path == "/history/comfy_job_01":
                history_calls += 1
                if history_calls == 1:
                    return httpx.Response(200, json={})
                return httpx.Response(
                    200,
                    json={
                        "comfy_job_01": {
                            "status": {"status_str": "success", "completed": True},
                            "outputs": {
                                "6": {
                                    "gifs": [
                                        {
                                            "filename": "mv_shot.mp4",
                                            "subfolder": "mv",
                                            "type": "output",
                                        }
                                    ]
                                }
                            },
                        }
                    },
                )
            if request.url.path == "/queue":
                return httpx.Response(
                    200,
                    json={"queue_running": [[0, "comfy_job_01"]], "queue_pending": []},
                )
            if request.url.path == "/view":
                return httpx.Response(200, content=b"COMFY_MP4_BYTES")
            return httpx.Response(404)

        provider = ComfyUIVideoProvider(
            ComfyUIProviderConfig(
                base_url="https://comfy.example.com",
                auth_mode="basic",
                username="alice",
                password="pass12345",
                model="wan2.1.safetensors",
            ),
            transport=httpx.MockTransport(handler),
        )

        with tempfile.TemporaryDirectory() as tmp:
            frame_path = Path(tmp) / "first.png"
            frame_path.write_bytes(_png_bytes())

            sub = provider.submit_video(
                VideoGenerationRequest(
                    mode="I2VA",
                    prompt="singer performing on neon stage",
                    duration_s=5,
                    resolution="480P",
                    aspect_ratio="16:9",
                    media_inputs=[
                        VideoMediaInput(
                            role="first_frame",
                            file_path=frame_path,
                            mime_type="image/png",
                        )
                    ],
                )
            )
            self.assertEqual(sub.remote_task_id, "comfy_job_01")
            self.assertEqual(sub.status, "submitted")

            running_status = provider.query_video_task("comfy_job_01")
            self.assertEqual(running_status.status, "running")

            done_status = provider.query_video_task("comfy_job_01")
            self.assertEqual(done_status.status, "completed")
            self.assertIn("/view?filename=mv_shot.mp4", done_status.video_url or "")

            video_bytes = provider.download_video(done_status.video_url or "")
            self.assertEqual(video_bytes, b"COMFY_MP4_BYTES")

    def test_auto_auth_falls_back_to_login_form_and_smoke_tests(self) -> None:
        logged_in_tokens: set[str] = set()

        def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/login" and request.method == "POST":
                return httpx.Response(
                    200,
                    json={"token": "session-tok-999"},
                )
            auth = request.headers.get("Authorization", "")
            if auth != "Bearer session-tok-999":
                return httpx.Response(401, text="Login required")

            logged_in_tokens.add(auth)
            if request.url.path == "/system_stats":
                return httpx.Response(
                    200,
                    json={
                        "system": {"comfyui_version": "0.3.12"},
                        "devices": [{"name": "NVIDIA RTX 4090"}],
                    },
                )
            if request.url.path == "/models/diffusion_models":
                return httpx.Response(200, json=["wan2.1_t2v.safetensors"])
            if request.url.path == "/models/checkpoints":
                return httpx.Response(200, json=[])
            if request.url.path == "/object_info":
                return httpx.Response(
                    200,
                    json={
                        "CLIPLoader": {},
                        "VAELoader": {},
                        "UNETLoader": {},
                        "MiniMaxH3MemoryEfficientSageAttentionPatch": {},
                        "ModelAttentionBackend": {},
                        "LoraLoaderModelOnly": {},
                        "LoadImage": {},
                        "ImageScaleToTotalPixels": {},
                        "MiniMaxH3ImageToVideo": {},
                        "BasicGuider": {},
                        "RandomNoise": {},
                        "KSamplerSelect": {},
                        "BasicScheduler": {},
                        "SamplerCustomAdvanced": {},
                        "VAEDecode": {},
                        "CreateVideo": {},
                        "SaveVideo": {},
                    },
                )
            return httpx.Response(404)

        settings = StudioSettings(
            comfyui=ComfyUIProviderConfig(
                base_url="https://comfy-login.example.com",
                auth_mode="auto",
                username="bob",
                password="bob-secret-password",
            )
        )
        transport = httpx.MockTransport(handler)

        conn_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="comfyui", mode="connectivity"),
            transport=transport,
        )
        self.assertTrue(conn_res.ok)
        self.assertEqual(conn_res.details["auth_strategy"], "login_form")
        self.assertEqual(conn_res.details["gpu"], "NVIDIA RTX 4090")
        self.assertEqual(conn_res.available_models, ["wan2.1_t2v.safetensors"])

        node_res = run_provider_smoke_test(
            settings,
            ProviderSmokeTestRequest(target="comfyui", mode="live_generate"),
            transport=transport,
        )
        self.assertTrue(node_res.ok)
        self.assertEqual(node_res.details["verified_nodes"], 17)

        # Missing custom node detection
        def missing_node_handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/system_stats":
                return httpx.Response(200, json={"system": {}, "devices": []})
            if request.url.path == "/object_info":
                return httpx.Response(200, json={"UNETLoader": {}})
            return httpx.Response(404)

        missing_res = run_provider_smoke_test(
            StudioSettings(
                comfyui=ComfyUIProviderConfig(
                    base_url="https://comfy.example.com",
                    auth_mode="basic",
                    username="bob",
                    password="bob-secret-password",
                )
            ),
            ProviderSmokeTestRequest(target="comfyui", mode="live_generate"),
            transport=httpx.MockTransport(missing_node_handler),
        )
        self.assertFalse(missing_res.ok)
        self.assertEqual(missing_res.error_type, "VALIDATION_ERROR")
        self.assertIn("SaveVideo", missing_res.summary)

        # Auth failure must redact password
        def fail_auth_handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(401, text="Bad password bob-secret-password")

        auth_err = run_provider_smoke_test(
            StudioSettings(
                comfyui=ComfyUIProviderConfig(
                    base_url="https://comfy.example.com",
                    auth_mode="basic",
                    username="bob",
                    password="bob-secret-password",
                )
            ),
            ProviderSmokeTestRequest(target="comfyui", mode="connectivity"),
            transport=httpx.MockTransport(fail_auth_handler),
        )
        self.assertFalse(auth_err.ok)
        self.assertEqual(auth_err.error_type, "AUTH_ERROR")
        self.assertNotIn("bob-secret-password", auth_err.summary)


if __name__ == "__main__":
    unittest.main()
