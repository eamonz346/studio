"""Stage 6 一键批量生产 DAG 队列自动化测试套件。

核心功能与职责：
- 验证 `image -> video -> mv_assemble` DAG 依赖规划与已存在资产跳过逻辑
- 验证并发执行、前置失败级联阻塞、暂停/恢复/取消及失败项重试流程

关联功能文档：
- features/08-batch-generation-queue.md
"""

from __future__ import annotations

import io
import tempfile
import threading
import unittest
from pathlib import Path

from PIL import Image

from studio.ai.batch_queue import BatchQueueManager, build_batch_queue_items_plan
from studio.ai.schemas import BatchQueueCreateRequest, MvAssembleRequest, MvAssembleResponse, MvAssemblyPlan
from studio.audio.schemas import ShotPlanItem, StoryboardPlan
from studio.config import VideoProviderConfig
from studio.db.database import StudioDatabase
from studio.db.repository import StudioRepository
from studio.db.schemas import MvScriptRecord, ShotPromptUpdateRequest
from studio.providers.base import (
    ImageGenerationRequest,
    ImageGenerationResult,
    ProviderError,
    VideoGenerationRequest,
    VideoTaskStatus,
    VideoTaskSubmission,
)


def _make_png() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), color=(80, 140, 240)).save(buf, format="PNG")
    return buf.getvalue()


class FakeBatchImageProvider:
    provider_name = "openai_image_relay"
    model_name = "gpt-image-1"

    def __init__(self, *, fail_first_match: str | None = None) -> None:
        self._lock = threading.Lock()
        self._fail_first_match = fail_first_match
        self._failed_once = False
        self.events: list[str] = []

    def generate(self, request: ImageGenerationRequest) -> ImageGenerationResult:
        with self._lock:
            self.events.append(f"image:{request.prompt}")
            if (
                self._fail_first_match
                and self._fail_first_match in request.prompt
                and not self._failed_once
            ):
                self._failed_once = True
                raise ProviderError("transient upstream image failure")
        return ImageGenerationResult(
            provider=self.provider_name,
            model=self.model_name,
            image_bytes=_make_png(),
            mime_type="image/png",
            revised_prompt=request.prompt,
        )


class FakeBatchVideoProvider:
    provider_name = "minimax_h3_relay"
    model_name = "MiniMax-H3"

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counter = 0
        self._poll_counts: dict[str, int] = {}
        self.submitted_requests: list[VideoGenerationRequest] = []
        self.events: list[str] = []

    def submit_video(self, request: VideoGenerationRequest) -> VideoTaskSubmission:
        with self._lock:
            self._counter += 1
            task_id = f"remote_vid_{self._counter}"
            self._poll_counts[task_id] = 0
            self.submitted_requests.append(request)
            self.events.append(f"video_submit:{request.mode}:{request.prompt}")
        return VideoTaskSubmission(
            provider=self.provider_name,
            model=self.model_name,
            remote_task_id=task_id,
            status="submitted",
            raw_response={"task_id": task_id},
        )

    def query_video_task(self, remote_task_id: str) -> VideoTaskStatus:
        with self._lock:
            count = self._poll_counts.get(remote_task_id, 0) + 1
            self._poll_counts[remote_task_id] = count
        if count < 2:
            return VideoTaskStatus(remote_task_id=remote_task_id, status="running")
        return VideoTaskStatus(
            remote_task_id=remote_task_id,
            status="completed",
            video_url=f"https://cdn.example.com/{remote_task_id}.mp4",
        )

    def download_video(self, url: str) -> bytes:
        return b"\x00\x00\x00\x18ftypmp42BATCHFAKE"


def _seed_workspace_script(workspace: Path) -> tuple[StudioRepository, MvScriptRecord]:
    track_id = "track_q01"
    track_dir = workspace / "tracks" / track_id
    track_dir.mkdir(parents=True, exist_ok=True)
    sb = StoryboardPlan(
        track_id=track_id,
        rounding_mode="ceil",
        total_duration_ms=16000,
        total_target_frames_24fps=384,
        total_h3_generated_frames=384,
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
                recommended_mode="FL2VA",
                anchor_type="bar_downbeat",
                section_label="verse",
            ),
            ShotPlanItem(
                shot_id="shot_002",
                index=2,
                music_start_ms=8000,
                music_end_ms=16000,
                target_duration_ms=8000,
                target_frames_24fps=192,
                h3_request_duration_s=8,
                h3_actual_frames=192,
                h3_actual_duration_ms=8000,
                trim_tail_frames=0,
                audio_slice_start_ms=8000,
                audio_slice_end_ms=16000,
                recommended_mode="Ref2VA",
                anchor_type="downbeat_and_lyric",
                section_label="chorus",
            ),
        ],
    )
    (track_dir / f"{track_id}.storyboard.json").write_text(
        sb.model_dump_json(indent=2), encoding="utf-8"
    )

    db = StudioDatabase(workspace / "studio.db")
    db.initialize()
    repo = StudioRepository(db, workspace)
    script = repo.save_mv_script(
        track_id=track_id,
        mv_category="performance",
        performance_subtype="singing_and_dancing",
        creative_brief="Batch queue test",
        visual_bible={"visual_style": "Neon stage"},
        script_summary={"title": "Test"},
        llm_model="MiniMax-M4",
        shot_drafts=[
            {
                "shot_id": "shot_001",
                "shot_index": 1,
                "shot_mode": "FL2VA",
                "performance_focus": "choreography",
                "performance_action": "Dance intro",
                "camera_direction": "Push in",
                "lighting_mood": "Cyan",
                "image_prompt_first": "SHOT1_FIRST_PROMPT",
                "image_prompt_last": "SHOT1_LAST_PROMPT",
                "studio_ir": {},
                "video_prompt_compiled": "SHOT1_VIDEO_PROMPT",
                "matched_assets": [],
            },
            {
                "shot_id": "shot_002",
                "shot_index": 2,
                "shot_mode": "Ref2VA",
                "performance_focus": "singing_closeup",
                "performance_action": "Chorus vocal",
                "camera_direction": "Orbit",
                "lighting_mood": "Magenta",
                "image_prompt_first": "SHOT2_FIRST_PROMPT",
                "image_prompt_last": "",
                "studio_ir": {},
                "video_prompt_compiled": "SHOT2_VIDEO_PROMPT",
                "matched_assets": [],
            },
        ],
    )
    return repo, script


class TestBatchQueue(unittest.TestCase):
    def test_pure_plan_builds_image_before_video_dag_and_skips_existing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo, script = _seed_workspace_script(workspace)

            drafts = build_batch_queue_items_plan(
                script=script,
                existing_asset_ids=set(),
                scope="images_and_videos",
                skip_existing=True,
            )
            # shot_001 FL2VA (first, last, video) + shot_002 Ref2VA (first, video) = 5 items
            self.assertEqual(
                [(d["shot_id"], d["task_kind"], d["status"]) for d in drafts],
                [
                    ("shot_001", "image_first", "queued"),
                    ("shot_001", "image_last", "queued"),
                    ("shot_001", "video", "waiting_dependency"),
                    ("shot_002", "image_first", "queued"),
                    ("shot_002", "video", "waiting_dependency"),
                ],
            )
            self.assertEqual(len(drafts[2]["depends_on_item_ids"]), 2)
            self.assertEqual(len(drafts[4]["depends_on_item_ids"]), 1)

            # Skip existing first frame on shot_001
            existing_asset = repo.save_asset_bytes(
                data=_make_png(),
                media_type="image",
                origin="generated",
                filename="existing.png",
                title="existing",
            )
            repo.update_shot_prompt(
                script.shots[0].shot_prompt_id,
                ShotPromptUpdateRequest(selected_first_frame_asset_id=existing_asset.asset_id),
            )
            updated_script = repo.get_mv_script(script.script_id)
            assert updated_script is not None
            drafts_skip = build_batch_queue_items_plan(
                script=updated_script,
                existing_asset_ids={existing_asset.asset_id},
                scope="images_and_videos",
                skip_existing=True,
            )
            self.assertEqual(drafts_skip[0]["status"], "skipped")
            self.assertEqual(drafts_skip[0]["output_asset_id"], existing_asset.asset_id)
            # shot_001 video now only depends on image_last
            self.assertEqual(drafts_skip[2]["depends_on_item_ids"], [drafts_skip[1]["item_id"]])

    def test_batch_queue_manager_happy_path_and_dependency_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo, script = _seed_workspace_script(workspace)
            img_provider = FakeBatchImageProvider()
            vid_provider = FakeBatchVideoProvider()
            manager = BatchQueueManager(
                workspace_dir=workspace,
                repo=repo,
                get_image_provider=lambda: img_provider,
                get_video_provider=lambda _engine: vid_provider,
                get_video_config=lambda: VideoProviderConfig(supports_audio_url=False),
                video_poll_interval_s=0.02,
                coordinator_tick_s=0.02,
            )
            self.addCleanup(manager.shutdown)

            queue = manager.enqueue_script_batch(
                BatchQueueCreateRequest(
                    script_id=script.script_id,
                    scope="images_and_videos",
                    video_engine="minimax_h3_relay",
                    resolution="480P",
                    aspect_ratio="16:9",
                    auto_slice_track_audio=False,
                    skip_existing=True,
                    image_concurrency=2,
                    video_concurrency=1,
                )
            )
            try:
                finished = manager.wait_for_queue(queue.queue_id, timeout_s=8.0)
            finally:
                manager.shutdown()
            self.assertEqual(finished.status, "completed")
            self.assertEqual(finished.completed_count, 5)
            self.assertEqual(finished.failed_count, 0)

            refreshed_script = repo.get_mv_script(script.script_id)
            assert refreshed_script is not None
            s1, s2 = refreshed_script.shots
            self.assertIsNotNone(s1.selected_first_frame_asset_id)
            self.assertIsNotNone(s1.selected_last_frame_asset_id)
            self.assertIsNotNone(s1.selected_video_asset_id)
            self.assertIsNotNone(s2.selected_first_frame_asset_id)
            self.assertIsNotNone(s2.selected_video_asset_id)

            # Verify FL2VA received first_frame & last_frame, while Ref2VA used reference_image only
            fl_req = next(r for r in vid_provider.submitted_requests if r.mode == "FL2VA")
            ref_req = next(r for r in vid_provider.submitted_requests if r.mode == "Ref2VA")
            self.assertEqual({m.role for m in fl_req.media_inputs}, {"first_frame", "last_frame"})
            self.assertEqual({m.role for m in ref_req.media_inputs}, {"reference_image"})

    def test_batch_queue_failure_cascade_retry_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo, script = _seed_workspace_script(workspace)
            img_provider = FakeBatchImageProvider(fail_first_match="SHOT1_FIRST_PROMPT")
            vid_provider = FakeBatchVideoProvider()
            manager = BatchQueueManager(
                workspace_dir=workspace,
                repo=repo,
                get_image_provider=lambda: img_provider,
                get_video_provider=lambda _engine: vid_provider,
                get_video_config=lambda: VideoProviderConfig(supports_audio_url=False),
                video_poll_interval_s=0.02,
                coordinator_tick_s=0.02,
            )
            self.addCleanup(manager.shutdown)

            queue = manager.enqueue_script_batch(
                BatchQueueCreateRequest(
                    script_id=script.script_id,
                    scope="images_and_videos",
                    video_engine="minimax_h3_relay",
                    auto_slice_track_audio=False,
                    skip_existing=True,
                )
            )
            try:
                first_run = manager.wait_for_queue(queue.queue_id, timeout_s=8.0)
                self.assertEqual(first_run.status, "completed_with_errors")
                self.assertEqual(first_run.failed_count, 2)  # SHOT1 image_first + SHOT1 video cascade
                self.assertEqual(first_run.completed_count, 3)

                retried = manager.retry_failed(queue.queue_id)
                self.assertEqual(retried.status, "running")
                second_run = manager.wait_for_queue(queue.queue_id, timeout_s=8.0)
                self.assertEqual(second_run.status, "completed")
                self.assertEqual(second_run.completed_count, 5)
                self.assertEqual(second_run.failed_count, 0)

                # Cancel a new non-skip queue cleanly
                q2 = manager.enqueue_script_batch(
                    BatchQueueCreateRequest(
                        script_id=script.script_id,
                        scope="images_and_videos",
                        video_engine="minimax_h3_relay",
                        skip_existing=False,
                    )
                )
                paused = manager.pause_queue(q2.queue_id)
                self.assertIn(paused.status, ("paused", "completed"))
                cancelled = manager.cancel_queue(q2.queue_id)
                self.assertEqual(cancelled.status, "cancelled")
            finally:
                manager.shutdown()

    def test_batch_queue_auto_assemble_mv_dag_and_execution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo, script = _seed_workspace_script(workspace)
            img_provider = FakeBatchImageProvider()
            vid_provider = FakeBatchVideoProvider()
            assembled_calls: list[str] = []

            def fake_assemble_mv(
                *,
                request: MvAssembleRequest,
                workspace_dir: Path,
                repo: StudioRepository,
            ) -> MvAssembleResponse:
                assembled_calls.append(request.script_id)
                job = repo.create_job(
                    job_type="mv_assemble",
                    provider="ffmpeg",
                    model="libx264+aac",
                    status="completed",
                    track_id=script.track_id,
                    script_id=request.script_id,
                )
                asset = repo.save_asset_bytes(
                    data=b"\x00\x00\x00\x18ftypmp42FULLMV",
                    media_type="video",
                    origin="derived",
                    filename="full_mv.mp4",
                    role="full_mv",
                    track_id=script.track_id,
                    deduplicate=False,
                )
                return MvAssembleResponse(
                    job=job,
                    asset=asset,
                    plan=MvAssemblyPlan(
                        script_id=request.script_id,
                        track_id=script.track_id,
                        output_width=832,
                        output_height=480,
                        total_shots=2,
                        ready_shots=2,
                        total_target_frames=384,
                        total_source_frames=384,
                        total_trimmed_frames=0,
                        expected_duration_ms=16000,
                    ),
                    audio_source_used="original",
                    burned_lyrics=False,
                )

            manager = BatchQueueManager(
                workspace_dir=workspace,
                repo=repo,
                get_image_provider=lambda: img_provider,
                get_video_provider=lambda _engine: vid_provider,
                get_video_config=lambda: VideoProviderConfig(supports_audio_url=False),
                assemble_mv_fn=fake_assemble_mv,
                video_poll_interval_s=0.02,
                coordinator_tick_s=0.02,
            )
            try:
                queue = manager.enqueue_script_batch(
                    BatchQueueCreateRequest(
                        script_id=script.script_id,
                        scope="images_and_videos",
                        video_engine="minimax_h3_relay",
                        auto_slice_track_audio=False,
                        auto_assemble_mv=True,
                        skip_existing=True,
                    )
                )
                self.assertEqual(queue.items[-1].task_kind, "mv_assemble")
                self.assertEqual(queue.items[-1].status, "waiting_dependency")
                self.assertEqual(len(queue.items[-1].depends_on_item_ids), 2)

                finished = manager.wait_for_queue(queue.queue_id, timeout_s=8.0)
                self.assertEqual(finished.status, "completed")
                self.assertEqual(finished.completed_count, 6)
                self.assertEqual(finished.items[-1].task_kind, "mv_assemble")
                self.assertEqual(finished.items[-1].status, "completed")
                self.assertIsNotNone(finished.items[-1].output_asset_id)
                self.assertEqual(assembled_calls, [script.script_id])
            finally:
                manager.shutdown()


if __name__ == "__main__":
    unittest.main()
