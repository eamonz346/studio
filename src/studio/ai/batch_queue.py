"""持久化、DAG 依赖感知的一键批量生图/生视频与自动合片调度引擎。

核心功能与职责：
- 根据 MV 剧本与已选资产构建 `image_first/image_last -> video -> mv_assemble` 依赖计划
- 使用后台线程池控制生图与生视频并发度，支持跳过已生成项、暂停、恢复、取消与失败重试
- 服务重启后通过 `recover_interrupted_queues` 安全恢复中断遗留任务状态

关联功能文档：
- features/08-batch-generation-queue.md
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import time
import uuid

from studio.ai.generation_service import (
    generate_image_asset,
    poll_video_generation,
    submit_video_generation,
)
from studio.ai.mv_assembler import assemble_full_mv
from studio.ai.schemas import (
    BatchQueueCreateRequest,
    ImageGenerateApiRequest,
    MvAssembleRequest,
    MvAssembleResponse,
    VideoEngine,
    VideoGenerateApiRequest,
)
from studio.audio.schemas import ShotMode, ShotPlanItem, StoryboardPlan
from studio.config import VideoProviderConfig
from studio.db.repository import StudioRepository
from studio.db.schemas import (
    BatchQueueItemRecord,
    BatchQueueRecord,
    BatchQueueScope,
    MvScriptRecord,
    ShotPromptRecord,
)
from studio.providers.base import ImageProvider, ProviderValidationError, VideoProvider


def build_batch_queue_items_plan(
    *,
    script: MvScriptRecord,
    existing_asset_ids: set[str],
    scope: BatchQueueScope,
    skip_existing: bool,
    auto_assemble_mv: bool = False,
) -> list[dict[str, object]]:
    """Build deterministic DAG-ordered image -> video (-> optional mv_assemble) queue drafts."""
    ordered_shots = sorted(script.shots, key=lambda s: s.shot_index)
    include_images = scope in ("images_only", "images_and_videos")
    include_videos = scope in ("videos_only", "images_and_videos")

    drafts: list[dict[str, object]] = []
    video_dep_ids: list[str] = []
    position = 0

    for sp in ordered_shots:
        shot_dep_ids: list[str] = []

        if include_images:
            first_id = f"qitem_{uuid.uuid4().hex[:12]}"
            existing_first = sp.selected_first_frame_asset_id
            if skip_existing and existing_first and existing_first in existing_asset_ids:
                drafts.append(
                    {
                        "item_id": first_id,
                        "position": position,
                        "shot_prompt_id": sp.shot_prompt_id,
                        "shot_id": sp.shot_id,
                        "shot_index": sp.shot_index,
                        "task_kind": "image_first",
                        "depends_on_item_ids": [],
                        "status": "skipped",
                        "output_asset_id": existing_first,
                    }
                )
            else:
                drafts.append(
                    {
                        "item_id": first_id,
                        "position": position,
                        "shot_prompt_id": sp.shot_prompt_id,
                        "shot_id": sp.shot_id,
                        "shot_index": sp.shot_index,
                        "task_kind": "image_first",
                        "depends_on_item_ids": [],
                        "status": "queued",
                        "output_asset_id": None,
                    }
                )
                shot_dep_ids.append(first_id)
            position += 1

            if sp.shot_mode == "FL2VA" and sp.image_prompt_last.strip():
                last_id = f"qitem_{uuid.uuid4().hex[:12]}"
                existing_last = sp.selected_last_frame_asset_id
                if skip_existing and existing_last and existing_last in existing_asset_ids:
                    drafts.append(
                        {
                            "item_id": last_id,
                            "position": position,
                            "shot_prompt_id": sp.shot_prompt_id,
                            "shot_id": sp.shot_id,
                            "shot_index": sp.shot_index,
                            "task_kind": "image_last",
                            "depends_on_item_ids": [],
                            "status": "skipped",
                            "output_asset_id": existing_last,
                        }
                    )
                else:
                    drafts.append(
                        {
                            "item_id": last_id,
                            "position": position,
                            "shot_prompt_id": sp.shot_prompt_id,
                            "shot_id": sp.shot_id,
                            "shot_index": sp.shot_index,
                            "task_kind": "image_last",
                            "depends_on_item_ids": [],
                            "status": "queued",
                            "output_asset_id": None,
                        }
                    )
                    shot_dep_ids.append(last_id)
                position += 1

        if include_videos:
            video_id = f"qitem_{uuid.uuid4().hex[:12]}"
            existing_video = sp.selected_video_asset_id
            if skip_existing and existing_video and existing_video in existing_asset_ids:
                drafts.append(
                    {
                        "item_id": video_id,
                        "position": position,
                        "shot_prompt_id": sp.shot_prompt_id,
                        "shot_id": sp.shot_id,
                        "shot_index": sp.shot_index,
                        "task_kind": "video",
                        "depends_on_item_ids": list(shot_dep_ids),
                        "status": "skipped",
                        "output_asset_id": existing_video,
                    }
                )
            else:
                drafts.append(
                    {
                        "item_id": video_id,
                        "position": position,
                        "shot_prompt_id": sp.shot_prompt_id,
                        "shot_id": sp.shot_id,
                        "shot_index": sp.shot_index,
                        "task_kind": "video",
                        "depends_on_item_ids": list(shot_dep_ids),
                        "status": "waiting_dependency" if shot_dep_ids else "queued",
                        "output_asset_id": None,
                    }
                )
                video_dep_ids.append(video_id)
            position += 1

    if include_videos and auto_assemble_mv:
        drafts.append(
            {
                "item_id": f"qitem_{uuid.uuid4().hex[:12]}",
                "position": position,
                "shot_prompt_id": "__full_mv__",
                "shot_id": "full_mv",
                "shot_index": len(ordered_shots) + 1,
                "task_kind": "mv_assemble",
                "depends_on_item_ids": list(video_dep_ids),
                "status": "waiting_dependency" if video_dep_ids else "queued",
                "output_asset_id": None,
            }
        )

    return drafts


class BatchQueueManager:
    """Background worker coordinator executing dependency-ordered image & video queues."""

    def __init__(
        self,
        *,
        workspace_dir: Path,
        repo: StudioRepository,
        get_image_provider: Callable[[], ImageProvider],
        get_video_provider: Callable[[VideoEngine], VideoProvider],
        get_video_config: Callable[[], VideoProviderConfig],
        assemble_mv_fn: Callable[..., MvAssembleResponse] | None = None,
        video_poll_interval_s: float = 3.0,
        coordinator_tick_s: float = 0.5,
        max_video_poll_seconds: float = 1200.0,
    ) -> None:
        self._workspace_dir = workspace_dir
        self._repo = repo
        self._get_image_provider = get_image_provider
        self._get_video_provider = get_video_provider
        self._get_video_config = get_video_config
        self._assemble_mv_fn = assemble_mv_fn or assemble_full_mv
        self._video_poll_interval_s = max(0.01, video_poll_interval_s)
        self._coordinator_tick_s = max(0.01, coordinator_tick_s)
        self._max_video_poll_seconds = max(10.0, max_video_poll_seconds)

        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=8, thread_name_prefix="studio_batch")
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._in_flight_items: set[str] = set()
        self._last_poll_ts: dict[str, float] = {}
        self._poll_started_ts: dict[str, float] = {}
        self._poll_error_counts: dict[str, int] = {}
        self._thread: threading.Thread | None = None

        self._repo.recover_interrupted_batch_queues()

    def _ensure_coordinator_started(self) -> None:
        with self._lock:
            if self._stop_event.is_set():
                return
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._coordinator_loop,
                    name="studio_batch_coordinator",
                    daemon=True,
                )
                self._thread.start()

    def _wake(self) -> None:
        self._wake_event.set()

    def enqueue_script_batch(self, request: BatchQueueCreateRequest) -> BatchQueueRecord:
        script = self._repo.get_mv_script(request.script_id)
        if script is None:
            raise KeyError(f"Script '{request.script_id}' not found.")
        if not script.shots:
            raise ProviderValidationError(f"剧本 '{request.script_id}' 不包含任何分镜，无法入队。")

        if request.scope in ("images_only", "images_and_videos"):
            img_provider = self._get_image_provider()
            ensure_img = getattr(img_provider, "_ensure_configured", None)
            if callable(ensure_img):
                ensure_img()

        if request.scope in ("videos_only", "images_and_videos"):
            vid_provider = self._get_video_provider(request.video_engine)
            ensure_vid = getattr(vid_provider, "_ensure_configured", None)
            if callable(ensure_vid):
                ensure_vid()

        existing_asset_ids: set[str] = set()
        if request.skip_existing:
            candidate_ids = {
                aid
                for sp in script.shots
                for aid in (
                    sp.selected_first_frame_asset_id,
                    sp.selected_last_frame_asset_id,
                    sp.selected_video_asset_id,
                )
                if aid
            }
            for aid in candidate_ids:
                if self._repo.get_asset(aid) is not None:
                    existing_asset_ids.add(aid)

        item_drafts = build_batch_queue_items_plan(
            script=script,
            existing_asset_ids=existing_asset_ids,
            scope=request.scope,
            skip_existing=request.skip_existing,
            auto_assemble_mv=request.auto_assemble_mv,
        )
        if not item_drafts:
            raise ProviderValidationError("当前范围未生成任何可执行任务。")

        all_skipped = all(str(d.get("status")) == "skipped" for d in item_drafts)
        initial_status = "completed" if all_skipped else "running"

        queue = self._repo.create_batch_queue(
            script_id=script.script_id,
            track_id=script.track_id,
            scope=request.scope,
            video_engine=request.video_engine,
            resolution=request.resolution,
            aspect_ratio=request.aspect_ratio,
            auto_slice_track_audio=request.auto_slice_track_audio,
            auto_assemble_mv=request.auto_assemble_mv,
            skip_existing=request.skip_existing,
            image_concurrency=request.image_concurrency,
            video_concurrency=request.video_concurrency,
            status=initial_status,
            item_drafts=item_drafts,
        )

        if initial_status == "running":
            self._ensure_coordinator_started()
            self._wake()

        return queue

    def pause_queue(self, queue_id: str) -> BatchQueueRecord:
        queue = self._repo.get_batch_queue(queue_id)
        if queue is None:
            raise KeyError(f"BatchQueue '{queue_id}' not found.")
        if queue.status in ("running", "pending"):
            return self._repo.update_batch_queue_status(queue_id, "paused")
        return queue

    def resume_queue(self, queue_id: str) -> BatchQueueRecord:
        queue = self._repo.get_batch_queue(queue_id)
        if queue is None:
            raise KeyError(f"BatchQueue '{queue_id}' not found.")
        if queue.status == "paused":
            resumed = self._repo.update_batch_queue_status(queue_id, "running")
            self._ensure_coordinator_started()
            self._wake()
            return resumed
        return queue

    def cancel_queue(self, queue_id: str) -> BatchQueueRecord:
        queue = self._repo.get_batch_queue(queue_id)
        if queue is None:
            raise KeyError(f"BatchQueue '{queue_id}' not found.")
        for item in queue.items:
            if item.status in ("queued", "waiting_dependency"):
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="cancelled",
                    mark_completed=True,
                )
        return self._repo.update_batch_queue_status(queue_id, "cancelled", mark_completed=True)

    def retry_failed(self, queue_id: str) -> BatchQueueRecord:
        queue = self._repo.get_batch_queue(queue_id)
        if queue is None:
            raise KeyError(f"BatchQueue '{queue_id}' not found.")

        failed_ids = {item.item_id for item in queue.items if item.status == "failed"}
        if not failed_ids:
            return queue

        items_by_id = {item.item_id: item for item in queue.items}
        for item in queue.items:
            if item.status != "failed":
                continue
            needs_wait = False
            for dep_id in item.depends_on_item_ids:
                dep_item = items_by_id.get(dep_id)
                if dep_item is None:
                    continue
                if dep_id in failed_ids or dep_item.status not in ("completed", "skipped"):
                    needs_wait = True
                    break
            self._repo.update_batch_queue_item(
                item.item_id,
                status="waiting_dependency" if needs_wait else "queued",
                clear_error=True,
            )

        restarted = self._repo.update_batch_queue_status(queue_id, "running")
        self._ensure_coordinator_started()
        self._wake()
        return restarted

    def wait_for_queue(self, queue_id: str, timeout_s: float = 10.0) -> BatchQueueRecord:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            queue = self._repo.get_batch_queue(queue_id)
            if queue is None:
                raise KeyError(f"BatchQueue '{queue_id}' not found.")
            if queue.status in ("completed", "completed_with_errors", "cancelled", "paused"):
                return queue
            time.sleep(0.02)
        queue = self._repo.get_batch_queue(queue_id)
        assert queue is not None
        return queue

    def shutdown(self, *, wait: bool = True) -> None:
        self._stop_event.set()
        self._wake()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)
        self._executor.shutdown(wait=wait, cancel_futures=True)

    def _coordinator_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._tick_running_queues()
            except Exception:
                pass
            self._wake_event.wait(timeout=self._coordinator_tick_s)
            self._wake_event.clear()

    def _tick_running_queues(self) -> None:
        running_queues = self._repo.list_batch_queues(status="running", limit=50)
        for queue in running_queues:
            if self._stop_event.is_set():
                return
            self._process_single_queue(queue)

    def _process_single_queue(self, queue: BatchQueueRecord) -> None:
        items_by_id = {item.item_id: item for item in queue.items}
        changed_deps = False

        # 1. Promote or fail waiting_dependency items
        for item in queue.items:
            if item.status != "waiting_dependency":
                continue
            dep_items = [items_by_id[did] for did in item.depends_on_item_ids if did in items_by_id]
            if any(dep.status in ("failed", "cancelled") for dep in dep_items):
                dep_fail_msg = (
                    "前置分镜视频未全部成功，已跳过完整 MV 合成。"
                    if item.task_kind == "mv_assemble"
                    else "前置关键帧生成失败，已跳过该镜头视频生成。"
                )
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="failed",
                    error_message=dep_fail_msg,
                    mark_completed=True,
                )
                changed_deps = True
            elif all(dep.status in ("completed", "skipped") for dep in dep_items):
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="queued",
                    clear_error=True,
                )
                changed_deps = True

        if changed_deps:
            refreshed = self._repo.get_batch_queue(queue.queue_id)
            if refreshed is None or refreshed.status != "running":
                return
            queue = refreshed

        with self._lock:
            in_flight_snapshot = set(self._in_flight_items)

        active_image_count = sum(
            1
            for item in queue.items
            if item.task_kind in ("image_first", "image_last")
            and (item.status == "running" or item.item_id in in_flight_snapshot)
        )
        active_video_count = sum(
            1
            for item in queue.items
            if item.task_kind == "video"
            and (item.status in ("running", "polling") or item.item_id in in_flight_snapshot)
        )

        # 2. Dispatch queued image items
        image_slots = max(0, queue.image_concurrency - active_image_count)
        if image_slots > 0:
            queued_images = [
                item
                for item in queue.items
                if item.task_kind in ("image_first", "image_last")
                and item.status == "queued"
                and item.item_id not in in_flight_snapshot
            ]
            for item in queued_images[:image_slots]:
                if self._claim_item(item.item_id):
                    self._repo.update_batch_queue_item(
                        item.item_id,
                        status="running",
                        clear_error=True,
                        increment_attempts=True,
                    )
                    self._executor.submit(self._run_image_item, queue, item)

        # 3. Dispatch queued video items
        video_slots = max(0, queue.video_concurrency - active_video_count)
        if video_slots > 0:
            queued_videos = [
                item
                for item in queue.items
                if item.task_kind == "video"
                and item.status == "queued"
                and item.item_id not in in_flight_snapshot
            ]
            for item in queued_videos[:video_slots]:
                if self._claim_item(item.item_id):
                    self._repo.update_batch_queue_item(
                        item.item_id,
                        status="running",
                        clear_error=True,
                        increment_attempts=True,
                    )
                    self._executor.submit(self._run_video_submit_item, queue, item)

        # 4. Poll active video tasks when poll interval has elapsed
        now = time.monotonic()
        polling_items = [
            item
            for item in queue.items
            if item.task_kind == "video"
            and item.status == "polling"
            and item.item_id not in in_flight_snapshot
        ]
        for item in polling_items:
            with self._lock:
                last_poll = self._last_poll_ts.get(item.item_id, 0.0)
            if (now - last_poll) >= self._video_poll_interval_s:
                if self._claim_item(item.item_id):
                    self._executor.submit(self._run_video_poll_item, queue, item)

        # 4.5. Dispatch queued mv_assemble item when all video dependencies are satisfied
        active_assemble = any(
            item.task_kind == "mv_assemble"
            and (item.status == "running" or item.item_id in in_flight_snapshot)
            for item in queue.items
        )
        if not active_assemble:
            queued_assembles = [
                item
                for item in queue.items
                if item.task_kind == "mv_assemble"
                and item.status == "queued"
                and item.item_id not in in_flight_snapshot
            ]
            for item in queued_assembles[:1]:
                if self._claim_item(item.item_id):
                    self._repo.update_batch_queue_item(
                        item.item_id,
                        status="running",
                        clear_error=True,
                        increment_attempts=True,
                    )
                    self._executor.submit(self._run_mv_assemble_item, queue, item)

        # 5. Finalize queue when all tasks are terminal and nothing is in flight
        refreshed = self._repo.get_batch_queue(queue.queue_id)
        if refreshed is None or refreshed.status != "running":
            return
        with self._lock:
            in_flight_for_queue = any(
                item.item_id in self._in_flight_items for item in refreshed.items
            )
        has_unfinished = any(
            item.status in ("queued", "waiting_dependency", "running", "polling")
            for item in refreshed.items
        )
        if not has_unfinished and not in_flight_for_queue:
            final_status = (
                "completed_with_errors" if refreshed.failed_count > 0 else "completed"
            )
            self._repo.update_batch_queue_status(
                refreshed.queue_id, final_status, mark_completed=True
            )

    def _claim_item(self, item_id: str) -> bool:
        with self._lock:
            if item_id in self._in_flight_items:
                return False
            self._in_flight_items.add(item_id)
            return True

    def _release_item(self, item_id: str) -> None:
        with self._lock:
            self._in_flight_items.discard(item_id)
        self._wake()

    def _clear_poll_tracking(self, item_id: str) -> None:
        with self._lock:
            self._last_poll_ts.pop(item_id, None)
            self._poll_started_ts.pop(item_id, None)
            self._poll_error_counts.pop(item_id, None)

    def _load_storyboard_shot(
        self, track_id: str, shot_id: str
    ) -> ShotPlanItem | None:
        sb_path = self._workspace_dir / "tracks" / track_id / f"{track_id}.storyboard.json"
        if not sb_path.exists():
            return None
        plan = StoryboardPlan.model_validate_json(sb_path.read_text(encoding="utf-8"))
        for shot in plan.shots:
            if shot.shot_id == shot_id:
                return shot
        return None

    def _run_image_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            sp = self._repo.get_shot_prompt(item.shot_prompt_id)
            if sp is None:
                raise ProviderValidationError(f"未找到分镜提示词 {item.shot_prompt_id}")

            is_last = item.task_kind == "image_last"
            prompt = (
                sp.image_prompt_last.strip() or sp.image_prompt_first.strip()
                if is_last
                else sp.image_prompt_first.strip()
            )
            if not prompt:
                raise ProviderValidationError(f"分镜 {sp.shot_id} 缺少生图提示词。")

            ref_asset_ids: list[str] = []
            for binding in sp.matched_assets:
                if binding.get("media_type") != "image":
                    continue
                aid = str(binding.get("asset_id") or "").strip()
                if aid and aid not in ref_asset_ids and self._repo.get_asset(aid) is not None:
                    ref_asset_ids.append(aid)

            resp = generate_image_asset(
                request=ImageGenerateApiRequest(
                    prompt=prompt,
                    aspect_ratio=queue.aspect_ratio,
                    reference_asset_ids=ref_asset_ids,
                    title=f"#{sp.shot_index} {sp.shot_id} {'尾帧' if is_last else '首帧'}",
                    role="keyframe_last" if is_last else "keyframe_first",
                    track_id=sp.track_id,
                    shot_id=sp.shot_id,
                    shot_prompt_id=sp.shot_prompt_id,
                    bind_slot="last_frame" if is_last else "first_frame",
                ),
                repo=self._repo,
                image_provider=self._get_image_provider(),
            )
            self._repo.update_batch_queue_item(
                item.item_id,
                status="completed",
                job_id=resp.job.job_id,
                output_asset_id=resp.asset.asset_id,
                clear_error=True,
                mark_completed=True,
            )
        except Exception as exc:
            self._repo.update_batch_queue_item(
                item.item_id,
                status="failed",
                error_message=str(exc)[:600],
                mark_completed=True,
            )
        finally:
            self._release_item(item.item_id)

    def _run_mv_assemble_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            resp = self._assemble_mv_fn(
                request=MvAssembleRequest(script_id=queue.script_id),
                workspace_dir=self._workspace_dir,
                repo=self._repo,
            )
            self._repo.update_batch_queue_item(
                item.item_id,
                status="completed",
                job_id=resp.job.job_id,
                output_asset_id=resp.asset.asset_id,
                clear_error=True,
                mark_completed=True,
            )
        except Exception as exc:
            self._repo.update_batch_queue_item(
                item.item_id,
                status="failed",
                error_message=str(exc)[:600],
                mark_completed=True,
            )
        finally:
            self._release_item(item.item_id)

    def _resolve_video_request(
        self,
        *,
        queue: BatchQueueRecord,
        sp: ShotPromptRecord,
    ) -> VideoGenerateApiRequest:
        sb_shot = self._load_storyboard_shot(sp.track_id, sp.shot_id)
        duration_s = sb_shot.h3_request_duration_s if sb_shot is not None else 8
        duration_s = max(4, min(15, duration_s))
        trim_tail_frames = sb_shot.trim_tail_frames if sb_shot is not None else None

        mode: ShotMode = (
            sp.shot_mode  # type: ignore[assignment]
            if sp.shot_mode in ("FL2VA", "I2VA", "Ref2VA")
            else "Ref2VA"
        )
        prompt = sp.video_prompt_compiled.strip() or sp.image_prompt_first.strip()
        if not prompt:
            raise ProviderValidationError(f"分镜 {sp.shot_id} 缺少视频提示词。")

        first_id = (
            sp.selected_first_frame_asset_id
            if sp.selected_first_frame_asset_id
            and self._repo.get_asset(sp.selected_first_frame_asset_id) is not None
            else None
        )
        last_id = (
            sp.selected_last_frame_asset_id
            if sp.selected_last_frame_asset_id
            and self._repo.get_asset(sp.selected_last_frame_asset_id) is not None
            else None
        )

        video_engine: VideoEngine = (
            "comfyui" if queue.video_engine == "comfyui" else "minimax_h3_relay"
        )
        video_cfg = self._get_video_config()

        if video_engine == "comfyui":
            return VideoGenerateApiRequest(
                video_engine="comfyui",
                track_id=sp.track_id,
                shot_id=sp.shot_id,
                shot_prompt_id=sp.shot_prompt_id,
                mode=mode,
                prompt=prompt,
                duration_s=duration_s,
                resolution=queue.resolution,
                aspect_ratio=queue.aspect_ratio,
                trim_tail_frames=trim_tail_frames,
                first_frame_asset_id=first_id,
                last_frame_asset_id=last_id if mode == "FL2VA" else None,
                reference_asset_ids=[],
                auto_slice_track_audio=False,
            )

        if mode == "Ref2VA":
            image_refs: list[str] = []
            video_refs: list[str] = []
            for binding in sp.matched_assets:
                aid = str(binding.get("asset_id") or "").strip()
                mtype = str(binding.get("media_type") or "")
                if not aid or self._repo.get_asset(aid) is None:
                    continue
                if mtype == "image" and aid not in image_refs and len(image_refs) < 9:
                    image_refs.append(aid)
                elif mtype == "video" and aid not in video_refs and len(video_refs) < 3:
                    video_refs.append(aid)

            if first_id and first_id not in image_refs and len(image_refs) < 9:
                image_refs.append(first_id)

            can_slice_audio = (
                queue.auto_slice_track_audio
                and video_cfg.supports_audio_url
                and sb_shot is not None
            )
            return VideoGenerateApiRequest(
                video_engine="minimax_h3_relay",
                track_id=sp.track_id,
                shot_id=sp.shot_id,
                shot_prompt_id=sp.shot_prompt_id,
                mode="Ref2VA",
                prompt=prompt,
                duration_s=duration_s,
                resolution=queue.resolution,
                aspect_ratio=queue.aspect_ratio,
                trim_tail_frames=trim_tail_frames,
                first_frame_asset_id=None,
                last_frame_asset_id=None,
                reference_asset_ids=[*image_refs, *video_refs],
                auto_slice_track_audio=can_slice_audio,
            )

        return VideoGenerateApiRequest(
            video_engine="minimax_h3_relay",
            track_id=sp.track_id,
            shot_id=sp.shot_id,
            shot_prompt_id=sp.shot_prompt_id,
            mode=mode,
            prompt=prompt,
            duration_s=duration_s,
            resolution=queue.resolution,
            aspect_ratio=queue.aspect_ratio,
            trim_tail_frames=trim_tail_frames,
            first_frame_asset_id=first_id,
            last_frame_asset_id=last_id if mode == "FL2VA" else None,
            reference_asset_ids=[],
            auto_slice_track_audio=False,
        )

    def _run_video_submit_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            sp = self._repo.get_shot_prompt(item.shot_prompt_id)
            if sp is None:
                raise ProviderValidationError(f"未找到分镜提示词 {item.shot_prompt_id}")

            req = self._resolve_video_request(queue=queue, sp=sp)
            engine: VideoEngine = (
                "comfyui" if queue.video_engine == "comfyui" else "minimax_h3_relay"
            )
            resp = submit_video_generation(
                request=req,
                workspace_dir=self._workspace_dir,
                repo=self._repo,
                video_provider=self._get_video_provider(engine),
                video_config=self._get_video_config(),
            )
            if resp.job.status == "completed":
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="completed",
                    job_id=resp.job.job_id,
                    output_asset_id=resp.asset.asset_id if resp.asset else resp.job.output_asset_id,
                    clear_error=True,
                    mark_completed=True,
                )
            elif resp.job.status == "failed":
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="failed",
                    job_id=resp.job.job_id,
                    error_message=resp.job.error_message or "视频任务提交失败。",
                    mark_completed=True,
                )
            else:
                now = time.monotonic()
                with self._lock:
                    self._last_poll_ts[item.item_id] = now
                    self._poll_started_ts[item.item_id] = now
                    self._poll_error_counts[item.item_id] = 0
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="polling",
                    job_id=resp.job.job_id,
                    clear_error=True,
                )
        except Exception as exc:
            self._repo.update_batch_queue_item(
                item.item_id,
                status="failed",
                error_message=str(exc)[:600],
                mark_completed=True,
            )
        finally:
            self._release_item(item.item_id)

    def _run_mv_assemble_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            resp = self._assemble_mv_fn(
                request=MvAssembleRequest(script_id=queue.script_id),
                workspace_dir=self._workspace_dir,
                repo=self._repo,
            )
            self._repo.update_batch_queue_item(
                item.item_id,
                status="completed",
                job_id=resp.job.job_id,
                output_asset_id=resp.asset.asset_id,
                clear_error=True,
                mark_completed=True,
            )
        except Exception as exc:
            self._repo.update_batch_queue_item(
                item.item_id,
                status="failed",
                error_message=str(exc)[:600],
                mark_completed=True,
            )
        finally:
            self._release_item(item.item_id)

    def _run_video_poll_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            if not item.job_id:
                raise ProviderValidationError("队列视频子任务缺少 job_id，无法轮询。")

            now = time.monotonic()
            with self._lock:
                started = self._poll_started_ts.setdefault(item.item_id, now)
            if (now - started) > self._max_video_poll_seconds:
                self._clear_poll_tracking(item.item_id)
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="failed",
                    error_message="视频轮询超时，请手动在任务账本中检查状态。",
                    mark_completed=True,
                )
                return

            engine: VideoEngine = (
                "comfyui" if queue.video_engine == "comfyui" else "minimax_h3_relay"
            )
            resp = poll_video_generation(
                job_id=item.job_id,
                repo=self._repo,
                video_provider=self._get_video_provider(engine),
            )
            if resp.job.status == "completed":
                self._clear_poll_tracking(item.item_id)
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="completed",
                    output_asset_id=resp.asset.asset_id if resp.asset else resp.job.output_asset_id,
                    clear_error=True,
                    mark_completed=True,
                )
            elif resp.job.status == "failed":
                self._clear_poll_tracking(item.item_id)
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="failed",
                    error_message=resp.job.error_message or "视频生成失败。",
                    mark_completed=True,
                )
            else:
                with self._lock:
                    self._last_poll_ts[item.item_id] = time.monotonic()
                    self._poll_error_counts[item.item_id] = 0
        except Exception as exc:
            with self._lock:
                err_count = self._poll_error_counts.get(item.item_id, 0) + 1
                self._poll_error_counts[item.item_id] = err_count
                self._last_poll_ts[item.item_id] = time.monotonic()
            if err_count >= 3:
                self._clear_poll_tracking(item.item_id)
                self._repo.update_batch_queue_item(
                    item.item_id,
                    status="failed",
                    error_message=f"轮询连续失败 3 次: {exc}"[:600],
                    mark_completed=True,
                )
        finally:
            self._release_item(item.item_id)

    def _run_mv_assemble_item(
        self, queue: BatchQueueRecord, item: BatchQueueItemRecord
    ) -> None:
        try:
            resp = self._assemble_mv_fn(
                request=MvAssembleRequest(script_id=queue.script_id),
                workspace_dir=self._workspace_dir,
                repo=self._repo,
            )
            self._repo.update_batch_queue_item(
                item.item_id,
                status="completed",
                job_id=resp.job.job_id,
                output_asset_id=resp.asset.asset_id,
                clear_error=True,
                mark_completed=True,
            )
        except Exception as exc:
            self._repo.update_batch_queue_item(
                item.item_id,
                status="failed",
                error_message=str(exc)[:600],
                mark_completed=True,
            )
        finally:
            self._release_item(item.item_id)
