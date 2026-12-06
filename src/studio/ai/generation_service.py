"""Stage 6 单镜关键帧生图、Ref2VA 参考音频切片与双引擎视频生成编排服务。

核心功能与职责：
- 调用 `ImageProvider` 生成首/尾关键帧并落盘入库，支持自动绑定至 `shot_prompts`
- 基于 Stage 3 延展窗口裁切 192k MP3 参考音频切片，并组装多模态参考输入
- 调度 MiniMax H3（含 Fail-Fast 前置校验）与 ComfyUI 提交/轮询，完成后落盘绑定视频

关联功能文档：
- features/07-image-video-generation-service.md
"""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

from studio.ai.schemas import (
    ImageGenerateApiRequest,
    ImageGenerateApiResponse,
    VideoGenerateApiRequest,
    VideoGenerateApiResponse,
)
from studio.audio.schemas import StoryboardPlan
from studio.config import VideoProviderConfig
from studio.db.repository import StudioRepository
from studio.db.schemas import MediaAssetRecord, ShotPromptUpdateRequest
from studio.providers.base import (
    ImageGenerationRequest,
    ImageProvider,
    ImageReferenceInput,
    ProviderError,
    ProviderValidationError,
    VideoGenerationRequest,
    VideoMediaInput,
    VideoProvider,
)
from studio.providers.minimax_h3 import validate_video_request


def slice_track_audio_for_shot(
    *,
    workspace_dir: Path,
    track_id: str,
    start_ms: int,
    end_ms: int,
    shot_id: str,
    repo: StudioRepository,
) -> MediaAssetRecord:
    """Slice exact [start_ms, end_ms] MP3 audio for Ref2VA lip-sync/choreography and persist in DB."""
    if end_ms <= start_ms:
        raise ProviderValidationError("音频切片 end_ms 必须大于 start_ms。")
    if shutil.which("ffmpeg") is None:
        raise ProviderError("未检测到 ffmpeg，无法裁切 Ref2VA 参考音频切片。")

    source_mp3 = workspace_dir / "tracks" / track_id / f"{track_id}.mp3"
    if not source_mp3.exists():
        raise ProviderValidationError(f"未找到预处理标准音轨: {track_id}.mp3")

    duration_ms = end_ms - start_ms
    with tempfile.TemporaryDirectory() as tmp_dir:
        out_path = Path(tmp_dir) / f"{track_id}_{shot_id}_{start_ms}_{end_ms}.mp3"
        argv = [
            "ffmpeg",
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-ss",
            f"{start_ms / 1000:.3f}",
            "-t",
            f"{duration_ms / 1000:.3f}",
            "-i",
            str(source_mp3),
            "-acodec",
            "libmp3lame",
            "-b:a",
            "192k",
            str(out_path),
        ]
        proc = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
            timeout=30,
        )
        if proc.returncode != 0 or not out_path.exists():
            raise ProviderError(f"ffmpeg 裁切音频失败: {proc.stderr.strip()}")
        sliced_bytes = out_path.read_bytes()

    return repo.save_asset_bytes(
        data=sliced_bytes,
        media_type="audio",
        origin="derived",
        filename=f"{track_id}_{shot_id}_slice.mp3",
        title=f"{shot_id} 参考音频切片 ({start_ms}ms-{end_ms}ms)",
        description=f"Auto-sliced from {track_id} for MiniMax H3 Ref2VA",
        role="reference_audio",
        mime_type="audio/mpeg",
        track_id=track_id,
        shot_id=shot_id,
        deduplicate=False,
    )


def generate_image_asset(
    *,
    request: ImageGenerateApiRequest,
    repo: StudioRepository,
    image_provider: ImageProvider,
) -> ImageGenerateApiResponse:
    """Call OpenAI Image relay, save generated image to SQLite, and optionally bind to shot."""
    ref_inputs: list[ImageReferenceInput] = []
    for aid in request.reference_asset_ids:
        asset = repo.get_asset(aid)
        if asset is None:
            raise ProviderValidationError(f"参考图资产不存在: {aid}")
        if asset.media_type != "image":
            raise ProviderValidationError(f"OpenAI Image 参考资产必须是图片: {aid}")
        ref_inputs.append(
            ImageReferenceInput(
                asset_id=asset.asset_id,
                file_path=repo.resolve_asset_path(asset),
                mime_type=asset.mime_type,
            )
        )

    job = repo.create_job(
        job_type="image_generate",
        provider=image_provider.provider_name,
        model=image_provider.model_name,
        status="running",
        track_id=request.track_id,
        shot_id=request.shot_id,
        request_payload={
            "prompt": request.prompt,
            "aspect_ratio": request.aspect_ratio,
            "size": request.size,
            "reference_asset_ids": request.reference_asset_ids,
        },
    )

    try:
        result = image_provider.generate(
            ImageGenerationRequest(
                prompt=request.prompt,
                aspect_ratio=request.aspect_ratio,
                size=request.size,
                quality=request.quality,
                reference_images=ref_inputs,
            )
        )
    except Exception as exc:
        repo.update_job(job.job_id, status="failed", error_message=str(exc))
        raise

    ext = ".png" if "png" in result.mime_type else ".jpg"
    asset = repo.save_asset_bytes(
        data=result.image_bytes,
        media_type="image",
        origin="generated",
        filename=f"{job.job_id}{ext}",
        title=request.title or (f"{request.shot_id} 关键帧" if request.shot_id else "AI 生成图片"),
        description=result.revised_prompt or "",
        role=request.role,
        mime_type=result.mime_type,
        track_id=request.track_id,
        shot_id=request.shot_id,
        provider=result.provider,
        model=result.model,
        prompt_used=request.prompt,
        source_asset_ids=request.reference_asset_ids,
        tag_names=request.tag_names,
        deduplicate=False,
    )

    updated_shot = None
    if request.shot_prompt_id and request.bind_slot in ("first_frame", "last_frame"):
        patch = (
            ShotPromptUpdateRequest(selected_first_frame_asset_id=asset.asset_id)
            if request.bind_slot == "first_frame"
            else ShotPromptUpdateRequest(selected_last_frame_asset_id=asset.asset_id)
        )
        updated_shot = repo.update_shot_prompt(request.shot_prompt_id, patch)

    completed_job = repo.update_job(
        job.job_id,
        status="completed",
        output_asset_id=asset.asset_id,
        response_payload={
            "asset_id": asset.asset_id,
            "revised_prompt": result.revised_prompt,
        },
        mark_completed=True,
    )

    return ImageGenerateApiResponse(
        job=completed_job,
        asset=asset,
        updated_shot_prompt=updated_shot,
    )


def _lookup_shot_audio_window(
    workspace_dir: Path, track_id: str, shot_id: str
) -> tuple[int, int] | None:
    sb_path = workspace_dir / "tracks" / track_id / f"{track_id}.storyboard.json"
    if not sb_path.exists():
        return None
    plan = StoryboardPlan.model_validate_json(sb_path.read_text(encoding="utf-8"))
    for shot in plan.shots:
        if shot.shot_id == shot_id:
            return shot.audio_slice_start_ms, shot.audio_slice_end_ms
    return None


def submit_video_generation(
    *,
    request: VideoGenerateApiRequest,
    workspace_dir: Path,
    repo: StudioRepository,
    video_provider: VideoProvider,
    video_config: VideoProviderConfig,
) -> VideoGenerateApiResponse:
    """Validate H3 constraints (Fail-Fast), submit video job, and record in ledger."""
    media_inputs: list[VideoMediaInput] = []

    def _to_media_input(asset_id: str, role: str) -> VideoMediaInput:
        asset = repo.get_asset(asset_id)
        if asset is None:
            raise ProviderValidationError(f"视频参考资产不存在: {asset_id}")
        return VideoMediaInput(
            role=role,  # type: ignore[arg-type]
            asset_id=asset.asset_id,
            file_path=repo.resolve_asset_path(asset),
            mime_type=asset.mime_type,
            duration_ms=asset.duration_ms,
            file_size_bytes=asset.file_size_bytes,
        )

    if request.first_frame_asset_id:
        media_inputs.append(_to_media_input(request.first_frame_asset_id, "first_frame"))
    if request.last_frame_asset_id:
        media_inputs.append(_to_media_input(request.last_frame_asset_id, "last_frame"))

    for ref_id in request.reference_asset_ids:
        asset = repo.get_asset(ref_id)
        if asset is None:
            raise ProviderValidationError(f"参考素材不存在: {ref_id}")
        if asset.media_type == "image":
            role = "reference_image"
        elif asset.media_type == "video":
            role = "reference_video"
        else:
            role = "reference_audio"
        media_inputs.append(
            VideoMediaInput(
                role=role,  # type: ignore[arg-type]
                asset_id=asset.asset_id,
                file_path=repo.resolve_asset_path(asset),
                mime_type=asset.mime_type,
                duration_ms=asset.duration_ms,
                file_size_bytes=asset.file_size_bytes,
            )
        )

    if (
        request.mode == "Ref2VA"
        and request.auto_slice_track_audio
        and not any(m.role == "reference_audio" for m in media_inputs)
    ):
        if not request.track_id or not request.shot_id:
            raise ProviderValidationError("自动裁切参考音频需要提供 track_id 与 shot_id。")
        start_ms = request.audio_slice_start_ms
        end_ms = request.audio_slice_end_ms
        if start_ms is None or end_ms is None:
            window = _lookup_shot_audio_window(workspace_dir, request.track_id, request.shot_id)
            if window is None:
                raise ProviderValidationError(
                    f"未找到 {request.shot_id} 的音频切片窗口，请先完成阶段 3 分镜规划。"
                )
            start_ms, end_ms = window
        audio_asset = slice_track_audio_for_shot(
            workspace_dir=workspace_dir,
            track_id=request.track_id,
            start_ms=start_ms,
            end_ms=end_ms,
            shot_id=request.shot_id,
            repo=repo,
        )
        media_inputs.append(
            VideoMediaInput(
                role="reference_audio",
                asset_id=audio_asset.asset_id,
                file_path=repo.resolve_asset_path(audio_asset),
                mime_type=audio_asset.mime_type,
                duration_ms=audio_asset.duration_ms or (end_ms - start_ms),
                file_size_bytes=audio_asset.file_size_bytes,
            )
        )

    provider_req = VideoGenerationRequest(
        mode=request.mode,
        prompt=request.prompt,
        duration_s=request.duration_s,
        resolution=request.resolution,
        aspect_ratio=request.aspect_ratio,
        seed=request.seed,
        trim_tail_frames=request.trim_tail_frames,
        media_inputs=media_inputs,
    )

    # Pre-flight H3 validation when targeting MiniMax H3 relay
    if video_provider.provider_name == "minimax_h3_relay":
        violations = validate_video_request(
            provider_req,
            supports_audio_url=video_config.supports_audio_url,
        )
        if violations:
            raise ProviderValidationError(" ".join(violations))

    script_id: str | None = None
    if request.shot_prompt_id:
        sp = repo.get_shot_prompt(request.shot_prompt_id)
        if sp is not None:
            script_id = sp.script_id

    job = repo.create_job(
        job_type="video_generate",
        provider=video_provider.provider_name,
        model=video_provider.model_name,
        status="pending",
        track_id=request.track_id,
        shot_id=request.shot_id,
        script_id=script_id,
        request_payload={
            "mode": request.mode,
            "duration_s": request.duration_s,
            "resolution": request.resolution,
            "aspect_ratio": request.aspect_ratio,
            "prompt": request.prompt,
            "shot_prompt_id": request.shot_prompt_id,
            "media_asset_ids": [m.asset_id for m in media_inputs if m.asset_id],
        },
    )

    try:
        submission = video_provider.submit_video(provider_req)
    except Exception as exc:
        repo.update_job(job.job_id, status="failed", error_message=str(exc))
        raise

    updated_job = repo.update_job(
        job.job_id,
        status=submission.status,
        remote_task_id=submission.remote_task_id,
        response_payload=submission.raw_response,
    )
    return VideoGenerateApiResponse(job=updated_job)


def poll_video_generation(
    *,
    job_id: str,
    repo: StudioRepository,
    video_provider: VideoProvider,
) -> VideoGenerateApiResponse:
    """Poll MiniMax H3 relay task; download and archive video locally when completed."""
    job = repo.get_job(job_id)
    if job is None:
        raise KeyError(f"Job '{job_id}' not found.")

    if job.status == "completed" and job.output_asset_id:
        existing_asset = repo.get_asset(job.output_asset_id)
        return VideoGenerateApiResponse(job=job, asset=existing_asset)

    if not job.remote_task_id:
        raise ProviderValidationError(f"Job '{job_id}' 缺少 remote_task_id，无法轮询。")

    task_status = video_provider.query_video_task(job.remote_task_id)
    if task_status.status == "failed":
        failed_job = repo.update_job(
            job_id,
            status="failed",
            response_payload=task_status.raw_response,
            error_message=task_status.error_message or "MiniMax H3 视频生成失败。",
            mark_completed=True,
        )
        return VideoGenerateApiResponse(job=failed_job)

    if task_status.status in ("submitted", "running"):
        running_job = repo.update_job(
            job_id,
            status=task_status.status,
            response_payload=task_status.raw_response,
        )
        return VideoGenerateApiResponse(job=running_job)

    # Completed: download MP4 locally and persist into SQLite
    if not task_status.video_url:
        raise ProviderError("MiniMax H3 任务显示 completed，但响应中缺少视频下载地址。")

    video_bytes = video_provider.download_video(task_status.video_url)
    source_ids_raw = job.request_payload.get("media_asset_ids")
    source_ids = (
        [str(x) for x in source_ids_raw] if isinstance(source_ids_raw, list) else []
    )
    asset = repo.save_asset_bytes(
        data=video_bytes,
        media_type="video",
        origin="generated",
        filename=f"{job.job_id}.mp4",
        title=f"{job.shot_id or job.job_id} H3 成片",
        description=f"MiniMax H3 ({job.request_payload.get('mode', '')})",
        role="shot_video",
        mime_type="video/mp4",
        track_id=job.track_id,
        shot_id=job.shot_id,
        provider=video_provider.provider_name,
        model=video_provider.model_name,
        prompt_used=str(job.request_payload.get("prompt") or ""),
        source_asset_ids=source_ids,
        deduplicate=False,
    )

    updated_shot = None
    shot_prompt_id = job.request_payload.get("shot_prompt_id")
    if isinstance(shot_prompt_id, str) and shot_prompt_id:
        existing_sp = repo.get_shot_prompt(shot_prompt_id)
        if existing_sp is not None:
            updated_shot = repo.update_shot_prompt(
                shot_prompt_id,
                ShotPromptUpdateRequest(selected_video_asset_id=asset.asset_id),
            )

    completed_job = repo.update_job(
        job_id,
        status="completed",
        output_asset_id=asset.asset_id,
        response_payload=task_status.raw_response,
        mark_completed=True,
    )
    return VideoGenerateApiResponse(
        job=completed_job,
        asset=asset,
        updated_shot_prompt=updated_shot,
    )
