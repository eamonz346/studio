"""Stage 4-6 AI 工作流端到端 FastAPI 集成测试套件。

核心功能与职责：
- 验证本地素材库上传打标、同义词检索与 SQLite 账本持久化接口
- 验证表演类 MV 编剧、提示词优化匹配、单镜生图、音频切片及视频提交轮询链路

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
- features/06-mv-script-writer-and-prompt-compiler.md
- features/07-image-video-generation-service.md
"""

from __future__ import annotations

import base64
import io
import json
import tempfile
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from PIL import Image

from studio.api.app import create_app
from studio.audio.schemas import ShotPlanItem, StoryboardPlan
from studio.config import ImageProviderConfig, LlmProviderConfig, StudioSettings, VideoProviderConfig
from studio.providers.base import (
    ImageGenerationRequest,
    ImageGenerationResult,
    LlmChatRequest,
    LlmChatResponse,
    VideoGenerationRequest,
    VideoTaskStatus,
    VideoTaskSubmission,
)


def _make_png(color: tuple[int, int, int] = (50, 120, 220)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (128, 72), color=color).save(buf, format="PNG")
    return buf.getvalue()


class FakeM4LlmProvider:
    provider_name = "minimax_m4"
    model_name = "MiniMax-M4"

    def chat(self, request: LlmChatRequest) -> LlmChatResponse:
        user_msg = request.messages[-1].content
        parsed = json.loads(user_msg)
        if "storyboard_shots" in parsed:
            assets = parsed.get("available_reference_assets", [])
            asset_id = assets[0]["asset_id"] if assets else ""
            bindings = (
                [
                    {
                        "asset_id": asset_id,
                        "subject_tag": "<Subject 1>",
                        "role_hint": "lead singer",
                        "retention": "fully_preserved",
                        "reason": "matched synonym",
                    }
                ]
                if asset_id
                else []
            )
            shots_out = []
            for s in parsed["storyboard_shots"]:
                shots_out.append(
                    {
                        "shot_id": s["shot_id"],
                        "shot_index": s["shot_index"],
                        "performance_focus": "singing_closeup",
                        "performance_action": "主唱舞台深情演唱",
                        "camera_direction": "缓慢推镜",
                        "lighting_mood": "蓝紫霓虹轮廓光",
                        "image_prompt_first": "Lead singer under neon concert rim light, 35mm, no text",
                        "image_prompt_last": "",
                        "matched_bindings": bindings,
                        "summary": "Performer sings chorus on neon stage.",
                        "overall_soundscape": "Stage ambience",
                        "segments": [
                            {
                                "start_s": 0.0,
                                "end_s": float(s["duration_s"]),
                                "description": "<Subject 1> sings with expressive emotion",
                                "dialogue_language": "Mandarin",
                                "dialogue_text": s.get("lyric_text") or None,
                            }
                        ],
                    }
                )
            content = json.dumps(
                {
                    "visual_bible": {
                        "visual_style": "35mm anamorphic concert film",
                        "performer_profile": "Female vocalist in silver jacket",
                        "wardrobe_and_styling": "Metallic stage jacket",
                        "stage_environment": "Neon rain stage",
                        "lighting_palette": "Cyan and magenta rim lights",
                        "camera_language": "Steady push-in and low-angle sweep",
                    },
                    "script_summary": {"title": "Neon Performance"},
                    "shots": shots_out,
                },
                ensure_ascii=False,
            )
            return LlmChatResponse(model="MiniMax-M4", content=f"<think>plan</think>\n{content}")

        # Prompt optimization response
        assets = parsed.get("available_assets", [])
        bindings = (
            [
                {
                    "asset_id": assets[0]["asset_id"],
                    "subject_tag": "<Subject 1>",
                    "role_hint": "lead singer",
                    "retention": "fully_preserved",
                    "reason": "synonym match",
                }
            ]
            if assets
            else []
        )
        opt_content = json.dumps(
            {
                "optimized_image_prompt": "Ultra crisp 35mm stage portrait of <Subject 1>, no text",
                "matched_bindings": bindings,
                "studio_ir": {
                    "master_visual_style": "35mm anamorphic stage",
                    "summary": "Optimized performance shot",
                    "overall_soundscape": "Stage ambience",
                    "non_diegetic_music": "N/A",
                    "segments": [
                        {
                            "start_s": 0.0,
                            "end_s": float(parsed.get("duration_s", 8)),
                            "description": "<Subject 1> dances on beat",
                            "dialogue_language": None,
                            "dialogue_text": None,
                        }
                    ],
                },
            },
            ensure_ascii=False,
        )
        return LlmChatResponse(model="MiniMax-M4", content=opt_content)


class FakeOpenAIImageProvider:
    provider_name = "openai_image_relay"
    model_name = "gpt-image-1"

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        return ImageGenerationResult(
            provider=self.provider_name,
            model=self.model_name,
            image_bytes=_make_png((250, 90, 60)),
            mime_type="image/png",
            revised_prompt=f"revised: {request.prompt[:40]}",
        )


class FakeMiniMaxH3Provider:
    provider_name = "minimax_h3_relay"
    model_name = "MiniMax-H3"

    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        return VideoTaskSubmission(
            provider=self.provider_name,
            model=self.model_name,
            remote_task_id="fake_h3_001",
            status="submitted",
            raw_request={"mode": request.mode, "duration": request.duration_s},
            raw_response={"task_id": "fake_h3_001", "status": "queued"},
        )

    def query_video_task(self, remote_task_id: str) -> VideoTaskStatus:
        return VideoTaskStatus(
            remote_task_id=remote_task_id,
            status="completed",
            video_url="https://cdn.example.com/fake_h3_001.mp4",
            raw_response={"status": "completed"},
        )

    def download_video(self, url: str) -> bytes:
        return b"\x00\x00\x00\x18ftypmp42FAKEVIDEO"


class TestWorkflowApi(unittest.TestCase):
    def test_full_performance_mv_workflow_and_sqlite_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            track_id = "track_demo01"
            track_dir = ws / "tracks" / track_id
            track_dir.mkdir(parents=True, exist_ok=True)
            sb = StoryboardPlan(
                track_id=track_id,
                rounding_mode="ceil",
                total_duration_ms=8000,
                total_target_frames_24fps=192,
                total_h3_generated_frames=192,
                total_trim_tail_frames=0,
                shots=[
                    ShotPlanItem(
                        shot_id="shot_001",
                        index=1,
                        music_start_ms=0,
                        music_end_ms=8000,
                        target_duration_ms=8000,
                        target_frames_24fps=192,
                        h3_request_duration_s=8,
                        h3_actual_frames=192,
                        h3_actual_duration_ms=8000,
                        trim_tail_frames=0,
                        audio_slice_start_ms=0,
                        audio_slice_end_ms=8000,
                        recommended_mode="Ref2VA",
                        anchor_type="downbeat_and_lyric",
                        section_label="chorus",
                        lyric_text="夜色落进霓虹的街道",
                    )
                ],
            )
            (track_dir / f"{track_id}.storyboard.json").write_text(
                sb.model_dump_json(indent=2), encoding="utf-8"
            )

            settings = StudioSettings(
                workspace_dir=ws,
                db_path=ws / "studio.db",
                llm=LlmProviderConfig(api_key="test-key"),
                image=ImageProviderConfig(base_url="https://img.test", api_key="test-key"),
                video=VideoProviderConfig(base_url="https://vid.test", api_key="test-key"),
            )
            app = create_app(
                workspace_dir=ws,
                settings=settings,
                llm_provider=FakeM4LlmProvider(),
                image_provider=FakeOpenAIImageProvider(),
                video_provider=FakeMiniMaxH3Provider(),
            )
            client = TestClient(app)

            # 1. Create canonical tag + synonym alias and import reference image
            tag_resp = client.post(
                "/api/tags",
                json={
                    "canonical_name": "女歌手",
                    "category": "character",
                    "aliases": ["主唱", "lead vocalist"],
                },
            )
            self.assertEqual(tag_resp.status_code, 200)

            imp_resp = client.post(
                "/api/assets/import",
                data={"title": "主唱参考图", "role": "character", "tag_names": "主唱"},
                files={"file": ("singer.png", _make_png(), "image/png")},
            )
            self.assertEqual(imp_resp.status_code, 200)
            ref_asset = imp_resp.json()
            self.assertEqual(ref_asset["origin"], "imported")
            self.assertEqual(ref_asset["tags"][0]["canonical_name"], "女歌手")

            # Verify binary download endpoint
            file_resp = client.get(ref_asset["file_url"])
            self.assertEqual(file_resp.status_code, 200)

            # 2. Unimplemented MV category must fail cleanly (400)
            bad_cat = client.post(
                "/api/ai/scripts/generate",
                json={"track_id": track_id, "mv_category": "narrative"},
            )
            self.assertEqual(bad_cat.status_code, 400)

            # 3. Generate Performance MV script via MiniMax M4
            script_resp = client.post(
                "/api/ai/scripts/generate",
                json={
                    "track_id": track_id,
                    "mv_category": "performance",
                    "performance_subtype": "singing_and_dancing",
                    "creative_brief": "霓虹唱跳舞台",
                    "preferred_asset_ids": [ref_asset["asset_id"]],
                },
            )
            self.assertEqual(script_resp.status_code, 200)
            script_body = script_resp.json()["script"]
            self.assertEqual(len(script_body["shots"]), 1)
            sp = script_body["shots"][0]
            self.assertIn("subject_definitions:", sp["video_prompt_compiled"])
            self.assertEqual(sp["matched_assets"][0]["asset_id"], ref_asset["asset_id"])

            # 4. Optimize prompt & match assets
            opt_resp = client.post(
                "/api/ai/prompts/optimize",
                json={
                    "raw_prompt": "霓虹舞台上的主唱特写",
                    "shot_mode": "Ref2VA",
                    "duration_s": 8,
                    "shot_prompt_id": sp["shot_prompt_id"],
                },
            )
            self.assertEqual(opt_resp.status_code, 200)
            self.assertIn("Ultra crisp 35mm", opt_resp.json()["optimized_image_prompt"])

            # 5. Generate Image via OpenAI Image relay & bind to first_frame
            img_resp = client.post(
                "/api/ai/images/generate",
                json={
                    "prompt": opt_resp.json()["optimized_image_prompt"],
                    "aspect_ratio": "16:9",
                    "reference_asset_ids": [ref_asset["asset_id"]],
                    "track_id": track_id,
                    "shot_id": "shot_001",
                    "shot_prompt_id": sp["shot_prompt_id"],
                    "bind_slot": "first_frame",
                },
            )
            self.assertEqual(img_resp.status_code, 200)
            gen_img = img_resp.json()["asset"]
            self.assertEqual(gen_img["origin"], "generated")
            self.assertEqual(
                img_resp.json()["updated_shot_prompt"]["selected_first_frame_asset_id"],
                gen_img["asset_id"],
            )

            # 6. Submit MiniMax H3 video generation & poll to completion
            vid_submit = client.post(
                "/api/ai/videos/generate",
                json={
                    "track_id": track_id,
                    "shot_id": "shot_001",
                    "shot_prompt_id": sp["shot_prompt_id"],
                    "mode": "Ref2VA",
                    "prompt": opt_resp.json()["video_prompt_compiled"],
                    "duration_s": 8,
                    "resolution": "480P",
                    "aspect_ratio": "16:9",
                    "reference_asset_ids": [ref_asset["asset_id"]],
                    "auto_slice_track_audio": False,
                },
            )
            self.assertEqual(vid_submit.status_code, 200)
            vid_job_id = vid_submit.json()["job"]["job_id"]

            vid_poll = client.post(f"/api/ai/videos/jobs/{vid_job_id}/poll")
            self.assertEqual(vid_poll.status_code, 200)
            vid_poll_body = vid_poll.json()
            self.assertEqual(vid_poll_body["job"]["status"], "completed")
            self.assertEqual(vid_poll_body["asset"]["media_type"], "video")
            self.assertEqual(vid_poll_body["asset"]["origin"], "generated")
            self.assertEqual(
                vid_poll_body["updated_shot_prompt"]["selected_video_asset_id"],
                vid_poll_body["asset"]["asset_id"],
            )

            # 7. Verify all 3 assets (imported ref + generated image + generated video) exist in SQLite
            all_assets = client.get("/api/assets").json()
            self.assertEqual(len(all_assets), 3)
            all_jobs = client.get("/api/ai/jobs").json()
            self.assertEqual(len(all_jobs), 4)

            # Ensure base64/secrets never leaked into jobs or providers status
            status_resp = client.get("/api/providers/status").json()
            self.assertTrue(status_resp["llm"]["configured"])
            self.assertNotIn("test-key", json.dumps(status_resp))
            self.assertNotIn("test-key", json.dumps(all_jobs))

    def test_provider_config_endpoints_mask_persist_and_hot_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            settings = StudioSettings(
                workspace_dir=ws,
                db_path=ws / "studio.db",
                llm=LlmProviderConfig(api_key=""),
                image=ImageProviderConfig(base_url="", api_key=""),
                video=VideoProviderConfig(base_url="", api_key=""),
            )
            app = create_app(workspace_dir=ws, settings=settings)
            client = TestClient(app)

            initial = client.get("/api/providers/config")
            self.assertEqual(initial.status_code, 200)
            self.assertFalse(initial.json()["llm"]["api_key_set"])
            self.assertEqual(initial.json()["llm"]["api_key_masked"], "")

            save_resp = client.put(
                "/api/providers/config",
                json={
                    "llm": {
                        "base_url": "https://api.minimax.io/v1",
                        "api_key": "mm-secret-99887766",
                        "model": "MiniMax-M4",
                    },
                    "image": {
                        "base_url": "https://relay.img.example/v1",
                        "api_key": "img-secret-55667788",
                        "model": "gpt-image-1",
                    },
                    "video": {
                        "base_url": "https://relay.h3.example",
                        "api_key": "h3-secret-11223344",
                        "payload_format": "flat_relay",
                        "ratio_field": "aspect_ratio",
                        "supports_audio_url": False,
                    },
                },
            )
            self.assertEqual(save_resp.status_code, 200)
            saved_body = save_resp.json()
            self.assertTrue(saved_body["status"]["llm"]["configured"])
            self.assertTrue(saved_body["status"]["image"]["configured"])
            self.assertTrue(saved_body["status"]["video"]["configured"])
            self.assertTrue(saved_body["config"]["llm"]["api_key_set"])
            self.assertEqual(saved_body["config"]["llm"]["api_key_masked"], "mm-***7766")
            self.assertNotIn("mm-secret-99887766", json.dumps(saved_body))
            self.assertNotIn("img-secret-55667788", json.dumps(saved_body))
            self.assertNotIn("h3-secret-11223344", json.dumps(saved_body))

            # Hot-reloaded providers on app.state must reflect new config
            self.assertEqual(app.state.llm_provider.config.api_key, "mm-secret-99887766")
            self.assertEqual(app.state.video_provider.config.payload_format, "flat_relay")
            self.assertTrue((ws / "provider_config.json").exists())

            # Updating without api_key preserves key; clear_api_key clears it
            preserve_resp = client.put(
                "/api/providers/config",
                json={"llm": {"model": "MiniMax-M4"}, "image": {"clear_api_key": True}},
            )
            self.assertEqual(preserve_resp.status_code, 200)
            self.assertTrue(preserve_resp.json()["config"]["llm"]["api_key_set"])
            self.assertFalse(preserve_resp.json()["config"]["image"]["api_key_set"])
            self.assertFalse(preserve_resp.json()["status"]["image"]["configured"])

            # Smoke test endpoint using injected MockTransport and unsaved override
            def smoke_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path.endswith("/chat/completions"):
                    return httpx.Response(
                        200,
                        json={
                            "model": "MiniMax-M4",
                            "choices": [{"message": {"role": "assistant", "content": "OK"}}],
                        },
                    )
                if request.url.path.endswith("/models"):
                    return httpx.Response(200, json={"data": [{"id": "gpt-image-1"}]})
                return httpx.Response(404)

            app.state.smoke_test_transport = httpx.MockTransport(smoke_handler)
            llm_smoke = client.post(
                "/api/providers/smoke-test",
                json={"target": "llm", "mode": "connectivity"},
            )
            self.assertEqual(llm_smoke.status_code, 200)
            self.assertTrue(llm_smoke.json()["ok"])

            img_smoke = client.post(
                "/api/providers/smoke-test",
                json={
                    "target": "image",
                    "mode": "connectivity",
                    "override": {"image": {"api_key": "temp-img-key"}},
                },
            )
            self.assertEqual(img_smoke.status_code, 200)
            self.assertTrue(img_smoke.json()["ok"])
            self.assertEqual(img_smoke.json()["available_models"], ["gpt-image-1"])
            # Unsaved override must NOT persist cleared image key
            self.assertFalse(client.get("/api/providers/config").json()["image"]["api_key_set"])

            # Missing key returns structured error_type
            missing_smoke = client.post(
                "/api/providers/smoke-test",
                json={"target": "image", "mode": "connectivity"},
            )
            self.assertEqual(missing_smoke.status_code, 200)
            self.assertFalse(missing_smoke.json()["ok"])
            self.assertEqual(missing_smoke.json()["error_type"], "MISSING_CONFIG")

            # ComfyUI config save, masking, smoke test, and video submit/poll
            comfy_save = client.put(
                "/api/providers/config",
                json={
                    "comfyui": {
                        "base_url": "https://comfy.example.com",
                        "auth_mode": "basic",
                        "username": "alice",
                        "password": "comfy-secret-password",
                        "model": "wan2.1.safetensors",
                    }
                },
            )
            self.assertEqual(comfy_save.status_code, 200)
            self.assertTrue(comfy_save.json()["status"]["comfyui"]["configured"])
            self.assertTrue(comfy_save.json()["config"]["comfyui"]["password_set"])
            self.assertNotIn("comfy-secret-password", json.dumps(comfy_save.json()))

            def comfy_handler(request: httpx.Request) -> httpx.Response:
                if request.url.path == "/system_stats":
                    return httpx.Response(
                        200,
                        json={"system": {"comfyui_version": "0.3.10"}, "devices": [{"name": "RTX 4090"}]},
                    )
                if request.url.path == "/models/diffusion_models":
                    return httpx.Response(200, json=["wan2.1.safetensors"])
                if request.url.path == "/models/checkpoints":
                    return httpx.Response(200, json=[])
                if request.url.path == "/prompt":
                    return httpx.Response(200, json={"prompt_id": "comfy_api_01"})
                if request.url.path == "/history/comfy_api_01":
                    return httpx.Response(
                        200,
                        json={
                            "comfy_api_01": {
                                "status": {"status_str": "success", "completed": True},
                                "outputs": {
                                    "6": {"gifs": [{"filename": "out.mp4", "subfolder": "", "type": "output"}]}
                                },
                            }
                        },
                    )
                if request.url.path == "/view":
                    return httpx.Response(200, content=b"COMFY_MP4")
                return httpx.Response(404)

            comfy_transport = httpx.MockTransport(comfy_handler)
            app.state.smoke_test_transport = comfy_transport
            comfy_smoke = client.post(
                "/api/providers/smoke-test",
                json={"target": "comfyui", "mode": "connectivity"},
            )
            self.assertEqual(comfy_smoke.status_code, 200)
            self.assertTrue(comfy_smoke.json()["ok"])
            self.assertEqual(comfy_smoke.json()["available_models"], ["wan2.1.safetensors"])

            app.state.comfyui_video_provider._transport = comfy_transport
            comfy_submit = client.post(
                "/api/ai/videos/generate",
                json={
                    "video_engine": "comfyui",
                    "mode": "I2VA",
                    "prompt": "singer on stage",
                    "duration_s": 5,
                    "resolution": "480P",
                    "aspect_ratio": "16:9",
                },
            )
            self.assertEqual(comfy_submit.status_code, 200)
            comfy_job_id = comfy_submit.json()["job"]["job_id"]
            self.assertEqual(comfy_submit.json()["job"]["provider"], "comfyui")

            comfy_poll = client.post(f"/api/ai/videos/jobs/{comfy_job_id}/poll")
            self.assertEqual(comfy_poll.status_code, 200)
            self.assertEqual(comfy_poll.json()["job"]["status"], "completed")
            self.assertEqual(comfy_poll.json()["asset"]["provider"], "comfyui")

    def test_script_generate_stream_sse_endpoint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp) / "workspace"
            track_id = "track_sse01"
            track_dir = ws / "tracks" / track_id
            track_dir.mkdir(parents=True, exist_ok=True)
            sb = StoryboardPlan(
                track_id=track_id,
                rounding_mode="ceil",
                total_duration_ms=8000,
                total_target_frames_24fps=192,
                total_h3_generated_frames=192,
                total_trim_tail_frames=0,
                shots=[
                    ShotPlanItem(
                        shot_id="shot_001",
                        index=1,
                        music_start_ms=0,
                        music_end_ms=8000,
                        target_duration_ms=8000,
                        target_frames_24fps=192,
                        h3_request_duration_s=8,
                        h3_actual_frames=192,
                        h3_actual_duration_ms=8000,
                        trim_tail_frames=0,
                        audio_slice_start_ms=0,
                        audio_slice_end_ms=8000,
                        recommended_mode="Ref2VA",
                        anchor_type="downbeat_and_lyric",
                        section_label="chorus",
                        lyric_text="霓虹在夜空闪烁",
                    )
                ],
            )
            (track_dir / f"{track_id}.storyboard.json").write_text(
                sb.model_dump_json(indent=2), encoding="utf-8"
            )

            settings = StudioSettings(
                workspace_dir=ws,
                db_path=ws / "studio.db",
                llm=LlmProviderConfig(api_key="test-key"),
                image=ImageProviderConfig(base_url="https://img.test", api_key="test-key"),
                video=VideoProviderConfig(base_url="https://vid.test", api_key="test-key"),
            )
            app = create_app(
                workspace_dir=ws,
                settings=settings,
                llm_provider=FakeM4LlmProvider(),
                image_provider=FakeOpenAIImageProvider(),
                video_provider=FakeMiniMaxH3Provider(),
            )
            client = TestClient(app)

            bad_cat = client.post(
                "/api/ai/scripts/generate/stream",
                json={"track_id": track_id, "mv_category": "narrative"},
            )
            self.assertEqual(bad_cat.status_code, 400)

            with client.stream(
                "POST",
                "/api/ai/scripts/generate/stream",
                json={
                    "track_id": track_id,
                    "mv_category": "performance",
                    "performance_subtype": "singing_and_dancing",
                    "creative_brief": "SSE 流式剧本测试",
                },
            ) as resp:
                self.assertEqual(resp.status_code, 200)
                self.assertTrue(resp.headers["content-type"].startswith("text/event-stream"))
                raw_sse = "".join(resp.iter_text())

            events = []
            for frame in raw_sse.split("\n\n"):
                data_lines = [
                    line[5:].strip()
                    for line in frame.split("\n")
                    if line.startswith("data:")
                ]
                if data_lines:
                    events.append(json.loads("\n".join(data_lines)))

            event_types = [e["type"] for e in events]
            self.assertIn("started", event_types)
            self.assertIn("stage", event_types)
            self.assertIn("delta", event_types)
            self.assertIn("visual_bible", event_types)
            self.assertIn("shots_batch", event_types)
            self.assertEqual(event_types[-1], "completed")
            completed_script = events[-1]["script"]
            self.assertEqual(len(completed_script["shots"]), 1)
            self.assertIn("subject_definitions:", completed_script["shots"][0]["video_prompt_compiled"])

            # 8. Enqueue one-click batch generation queue via API and check list/get/pause/cancel
            app.state.batch_queue_manager.shutdown()
            create_q = client.post(
                "/api/ai/queues",
                json={
                    "script_id": completed_script["script_id"],
                    "scope": "images_and_videos",
                    "video_engine": "minimax_h3_relay",
                    "resolution": "480P",
                    "aspect_ratio": "16:9",
                    "skip_existing": True,
                },
            )
            self.assertEqual(create_q.status_code, 200)
            q_body = create_q.json()
            queue_id = q_body["queue_id"]
            self.assertEqual(q_body["total_items"], 2)  # image_first + Ref2VA video

            list_q = client.get(f"/api/ai/queues?track_id={track_id}")
            self.assertEqual(list_q.status_code, 200)
            self.assertTrue(any(item["queue_id"] == queue_id for item in list_q.json()))

            paused_q = client.post(f"/api/ai/queues/{queue_id}/pause")
            self.assertEqual(paused_q.status_code, 200)

            cancel_q = client.post(f"/api/ai/queues/{queue_id}/cancel")
            self.assertEqual(cancel_q.status_code, 200)
            self.assertEqual(cancel_q.json()["status"], "cancelled")

            # 9. Check Stage 7 MV assembly readiness & exports endpoints
            readiness_resp = client.get(
                f"/api/ai/mv/readiness?script_id={completed_script['script_id']}"
            )
            self.assertEqual(readiness_resp.status_code, 200)
            readiness_body = readiness_resp.json()
            self.assertFalse(readiness_body["ready"])
            self.assertEqual(readiness_body["plan"]["missing_shot_ids"], ["shot_001"])

            exports_resp = client.get(f"/api/ai/mv/exports?track_id={track_id}")
            self.assertEqual(exports_resp.status_code, 200)
            self.assertEqual(exports_resp.json(), [])
            app.state.batch_queue_manager.shutdown()


if __name__ == "__main__":
    unittest.main()
