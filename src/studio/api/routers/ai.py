"""FastAPI AI 工作流路由（供应商配置/冒烟测试、编剧、生图/生视频、批量队列与 MV 合成）。

核心功能与职责：
- 暴露 `/api/providers/*` 配置读写与非破坏性冒烟测试端点
- 暴露 `/api/ai/scripts/*`（含 SSE 流式编剧）、提示词优化、单镜生成、DAG 队列及 Stage 7 合成导出

关联功能文档：
- features/05-provider-config-and-adapters.md
- features/06-mv-script-writer-and-prompt-compiler.md
- features/07-image-video-generation-service.md
- features/08-batch-generation-queue.md
- features/09-mv-assembly-and-export.md
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import shutil
import tempfile

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from starlette.background import BackgroundTask

from studio.ai.asset_matcher import optimize_prompt_and_match_assets
from studio.ai.generation_service import (
    generate_image_asset,
    poll_video_generation,
    submit_video_generation,
)
from studio.ai.mv_assembler import (
    assemble_full_mv,
    build_postprod_bundle_zip,
    preview_mv_assembly_readiness,
)
from studio.ai.mv_categories import MvCategorySpec, list_mv_categories
from studio.ai.schemas import (
    BatchQueueCreateRequest,
    ImageGenerateApiRequest,
    ImageGenerateApiResponse,
    MvAssembleRequest,
    MvAssembleResponse,
    MvAssemblyReadiness,
    OutputResolutionPreset,
    PromptOptimizeRequest,
    PromptOptimizeResult,
    ScriptGenerateRequest,
    ScriptGenerateResponse,
    VideoGenerateApiRequest,
    VideoGenerateApiResponse,
)
from studio.ai.script_writer import (
    generate_performance_mv_script,
    iter_generate_performance_mv_script,
    validate_script_generation_prereqs,
)
from studio.config import (
    ProvidersConfigPublicResponse,
    ProvidersConfigSaveResponse,
    ProvidersConfigUpdateRequest,
    ProvidersStatusResponse,
    apply_provider_update,
    build_providers_public_config,
    build_providers_status,
    save_provider_overrides,
)
from studio.db.schemas import (
    BatchQueueRecord,
    GenerationJobRecord,
    JobStatus,
    JobType,
    MediaAssetRecord,
    MvScriptRecord,
    ShotPromptRecord,
    ShotPromptUpdateRequest,
)
from studio.providers.base import ProviderConfigError, ProviderError, ProviderValidationError
from studio.providers.comfyui_video import ComfyUIVideoProvider
from studio.providers.minimax_h3 import MiniMaxH3RelayProvider
from studio.providers.minimax_m4 import MiniMaxM4LlmProvider
from studio.providers.openai_image import OpenAIImageRelayProvider
from studio.providers.smoke_test import (
    ProviderSmokeTestRequest,
    ProviderSmokeTestResult,
    run_provider_smoke_test,
)

router = APIRouter(tags=["ai"])


def _handle_provider_exc(exc: Exception) -> HTTPException:
    if isinstance(exc, NotImplementedError):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, (ProviderConfigError, ProviderValidationError)):
        return HTTPException(status_code=400, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ProviderError):
        return HTTPException(status_code=502, detail=str(exc))
    return HTTPException(status_code=500, detail=str(exc))


@router.get("/api/providers/status", response_model=ProvidersStatusResponse)
def get_providers_status(request: Request) -> ProvidersStatusResponse:
    return build_providers_status(request.app.state.settings)


@router.get("/api/providers/config", response_model=ProvidersConfigPublicResponse)
def get_providers_config(request: Request) -> ProvidersConfigPublicResponse:
    return build_providers_public_config(request.app.state.settings)


@router.put("/api/providers/config", response_model=ProvidersConfigSaveResponse)
def update_providers_config(
    request: Request, payload: ProvidersConfigUpdateRequest
) -> ProvidersConfigSaveResponse:
    updated_settings = apply_provider_update(request.app.state.settings, payload)
    save_provider_overrides(request.app.state.workspace_dir, updated_settings)
    request.app.state.settings = updated_settings
    request.app.state.llm_provider = MiniMaxM4LlmProvider(updated_settings.llm)
    request.app.state.image_provider = OpenAIImageRelayProvider(updated_settings.image)
    request.app.state.video_provider = MiniMaxH3RelayProvider(updated_settings.video)
    request.app.state.comfyui_video_provider = ComfyUIVideoProvider(updated_settings.comfyui)
    return ProvidersConfigSaveResponse(
        config=build_providers_public_config(updated_settings),
        status=build_providers_status(updated_settings),
    )


@router.post("/api/providers/smoke-test", response_model=ProviderSmokeTestResult)
def smoke_test_provider(
    request: Request, payload: ProviderSmokeTestRequest
) -> ProviderSmokeTestResult:
    transport = getattr(request.app.state, "smoke_test_transport", None)
    return run_provider_smoke_test(
        request.app.state.settings,
        payload,
        transport=transport,
    )


@router.get("/api/ai/categories", response_model=list[MvCategorySpec])
def get_mv_categories() -> list[MvCategorySpec]:
    return list_mv_categories()


@router.post("/api/ai/scripts/generate", response_model=ScriptGenerateResponse)
def api_generate_script(
    request: Request, payload: ScriptGenerateRequest
) -> ScriptGenerateResponse:
    try:
        return generate_performance_mv_script(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
            llm_provider=request.app.state.llm_provider,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/scripts/generate/stream")
def api_generate_script_stream(
    request: Request, payload: ScriptGenerateRequest
) -> StreamingResponse:
    try:
        validate_script_generation_prereqs(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            llm_provider=request.app.state.llm_provider,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc

    def event_stream() -> Iterator[str]:
        for event in iter_generate_performance_mv_script(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
            llm_provider=request.app.state.llm_provider,
            emit_error_event=True,
        ):
            yield f"event: {event.type}\ndata: {event.model_dump_json()}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/ai/scripts", response_model=list[MvScriptRecord])
def api_list_scripts(
    request: Request, track_id: str | None = None
) -> list[MvScriptRecord]:
    return request.app.state.repo.list_mv_scripts(track_id=track_id)


@router.get("/api/ai/scripts/{script_id}", response_model=MvScriptRecord)
def api_get_script(request: Request, script_id: str) -> MvScriptRecord:
    script = request.app.state.repo.get_mv_script(script_id)
    if script is None:
        raise HTTPException(status_code=404, detail=f"Script '{script_id}' not found.")
    return script


@router.patch("/api/ai/shot-prompts/{shot_prompt_id}", response_model=ShotPromptRecord)
def api_update_shot_prompt(
    request: Request, shot_prompt_id: str, patch: ShotPromptUpdateRequest
) -> ShotPromptRecord:
    try:
        return request.app.state.repo.update_shot_prompt(shot_prompt_id, patch)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/api/ai/prompts/optimize", response_model=PromptOptimizeResult)
def api_optimize_prompt(
    request: Request, payload: PromptOptimizeRequest
) -> PromptOptimizeResult:
    try:
        return optimize_prompt_and_match_assets(
            request=payload,
            repo=request.app.state.repo,
            llm_provider=request.app.state.llm_provider,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/images/generate", response_model=ImageGenerateApiResponse)
def api_generate_image(
    request: Request, payload: ImageGenerateApiRequest
) -> ImageGenerateApiResponse:
    try:
        return generate_image_asset(
            request=payload,
            repo=request.app.state.repo,
            image_provider=request.app.state.image_provider,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/videos/generate", response_model=VideoGenerateApiResponse)
def api_generate_video(
    request: Request, payload: VideoGenerateApiRequest
) -> VideoGenerateApiResponse:
    selected_provider = (
        request.app.state.comfyui_video_provider
        if payload.video_engine == "comfyui"
        else request.app.state.video_provider
    )
    try:
        return submit_video_generation(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
            video_provider=selected_provider,
            video_config=request.app.state.settings.video,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/videos/jobs/{job_id}/poll", response_model=VideoGenerateApiResponse)
def api_poll_video_job(request: Request, job_id: str) -> VideoGenerateApiResponse:
    job = request.app.state.repo.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    selected_provider = (
        request.app.state.comfyui_video_provider
        if job.provider == "comfyui"
        else request.app.state.video_provider
    )
    try:
        return poll_video_generation(
            job_id=job_id,
            repo=request.app.state.repo,
            video_provider=selected_provider,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.get("/api/ai/jobs", response_model=list[GenerationJobRecord])
def api_list_jobs(
    request: Request,
    track_id: str | None = None,
    job_type: JobType | None = None,
    status: JobStatus | None = None,
    limit: int = 100,
) -> list[GenerationJobRecord]:
    return request.app.state.repo.list_jobs(
        track_id=track_id,
        job_type=job_type,
        status=status,
        limit=limit,
    )


@router.get("/api/ai/jobs/{job_id}", response_model=GenerationJobRecord)
def api_get_job(request: Request, job_id: str) -> GenerationJobRecord:
    job = request.app.state.repo.get_job(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found.")
    return job


@router.post("/api/ai/queues", response_model=BatchQueueRecord)
def api_create_batch_queue(
    request: Request, payload: BatchQueueCreateRequest
) -> BatchQueueRecord:
    try:
        return request.app.state.batch_queue_manager.enqueue_script_batch(payload)
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.get("/api/ai/queues", response_model=list[BatchQueueRecord])
def api_list_batch_queues(
    request: Request,
    track_id: str | None = None,
    script_id: str | None = None,
    limit: int = 30,
) -> list[BatchQueueRecord]:
    return request.app.state.repo.list_batch_queues(
        track_id=track_id,
        script_id=script_id,
        limit=limit,
    )


@router.get("/api/ai/queues/{queue_id}", response_model=BatchQueueRecord)
def api_get_batch_queue(request: Request, queue_id: str) -> BatchQueueRecord:
    queue = request.app.state.repo.get_batch_queue(queue_id)
    if queue is None:
        raise HTTPException(status_code=404, detail=f"BatchQueue '{queue_id}' not found.")
    return queue


@router.post("/api/ai/queues/{queue_id}/pause", response_model=BatchQueueRecord)
def api_pause_batch_queue(request: Request, queue_id: str) -> BatchQueueRecord:
    try:
        return request.app.state.batch_queue_manager.pause_queue(queue_id)
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/queues/{queue_id}/resume", response_model=BatchQueueRecord)
def api_resume_batch_queue(request: Request, queue_id: str) -> BatchQueueRecord:
    try:
        return request.app.state.batch_queue_manager.resume_queue(queue_id)
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/queues/{queue_id}/cancel", response_model=BatchQueueRecord)
def api_cancel_batch_queue(request: Request, queue_id: str) -> BatchQueueRecord:
    try:
        return request.app.state.batch_queue_manager.cancel_queue(queue_id)
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/queues/{queue_id}/retry-failed", response_model=BatchQueueRecord)
def api_retry_failed_batch_queue(request: Request, queue_id: str) -> BatchQueueRecord:
    try:
        return request.app.state.batch_queue_manager.retry_failed(queue_id)
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.get("/api/ai/mv/readiness", response_model=MvAssemblyReadiness)
def api_get_mv_assembly_readiness(
    request: Request,
    script_id: str,
    output_resolution: OutputResolutionPreset = "native",
) -> MvAssemblyReadiness:
    try:
        return preview_mv_assembly_readiness(
            script_id=script_id,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
            output_resolution=output_resolution,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/mv/assemble", response_model=MvAssembleResponse)
def api_assemble_full_mv(
    request: Request, payload: MvAssembleRequest
) -> MvAssembleResponse:
    try:
        return assemble_full_mv(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
        )
    except Exception as exc:
        raise _handle_provider_exc(exc) from exc


@router.post("/api/ai/mv/bundle")
def api_export_postprod_bundle(
    request: Request, payload: MvAssembleRequest
) -> FileResponse:
    tmp_dir = Path(tempfile.mkdtemp(prefix="studio_bundle_dl_"))
    zip_path = tmp_dir / f"{payload.script_id}_postprod_bundle.zip"
    try:
        bundle_path, plan = build_postprod_bundle_zip(
            request=payload,
            workspace_dir=request.app.state.workspace_dir,
            repo=request.app.state.repo,
            dest_zip_path=zip_path,
        )
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise _handle_provider_exc(exc) from exc

    return FileResponse(
        path=bundle_path,
        media_type="application/zip",
        filename=f"{plan.track_id}_postprod_bundle.zip",
        background=BackgroundTask(shutil.rmtree, tmp_dir, True),
    )


@router.get("/api/ai/mv/exports", response_model=list[MediaAssetRecord])
def api_list_mv_exports(
    request: Request,
    track_id: str | None = None,
    limit: int = 30,
) -> list[MediaAssetRecord]:
    return request.app.state.repo.list_assets(
        media_type="video",
        role="full_mv",
        track_id=track_id,
        limit=limit,
    )
