"""Studio FastAPI 应用工厂及 Stage 1-3 音频流水线 HTTP 端点。

核心功能与职责：
- 初始化 `StudioDatabase`、`StudioRepository`、批量队列 `BatchQueueManager` 与三大子路由
- 暴露 `/api/health`、`/api/tracks`、Stage 1 预处理、Stage 2 提取、Stage 3 分镜与音轨流接口
- 配置本地前端跨域策略并提供 `studio-server` Uvicorn 启动入口

关联功能文档：
- features/01-audio-preprocess.md
- features/02-timeline-and-lyric-alignment.md
- features/03-h3-storyboard-planner.md
- features/12-platform-app-bootstrap-and-governance.md
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import re
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel

from studio.ai.batch_queue import BatchQueueManager
from studio.api.routers.ai import router as ai_router
from studio.api.routers.assets import router as assets_router
from studio.api.routers.subtitles import router as subtitles_router
from studio.audio.extractors import ExtractorPreset, extract_audio_timeline
from studio.audio.planner import plan_storyboard
from studio.audio.preprocess import preprocess_audio
from studio.audio.schemas import (
    AudioAdmissionPolicy,
    AudioTimeline,
    PlannerConfig,
    PreprocessResult,
    StoryboardPlan,
)
from studio.config import StudioSettings, load_settings
from studio.db.database import StudioDatabase
from studio.db.repository import StudioRepository
from studio.providers.base import (
    ImageProvider,
    LlmProvider,
    ProviderConfigError,
    ProviderError,
    VideoProvider,
)
from studio.providers.comfyui_video import ComfyUIVideoProvider
from studio.providers.minimax_h3 import MiniMaxH3RelayProvider
from studio.providers.minimax_m4 import MiniMaxM4LlmProvider
from studio.providers.openai_image import OpenAIImageRelayProvider
from studio.subtitles.font_downloader import (
    check_builtin_fonts,
    ensure_builtin_fonts,
    is_env_truthy,
)

_SAFE_TRACK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_LRC_TIMESTAMP_HINT_RE = re.compile(r"\[\d{1,3}:\d{2}")


class HealthResponse(BaseModel):
    """Backend runtime health and capability inventory."""

    status: str
    ffmpeg_available: bool
    ffprobe_available: bool
    db_ready: bool = True
    ml_backends: dict[str, bool]


class TrackSummary(BaseModel):
    """Summary entry for an audio track stored in the local workspace."""

    track_id: str
    duration_ms: int
    sample_rate_hz: int
    bitrate_kbps: int
    has_timeline: bool
    has_storyboard: bool
    updated_at: str


class TrackStateResponse(BaseModel):
    """Persisted Stage 1-3 artifacts for a single track."""

    track_id: str
    preprocess: PreprocessResult | None = None
    timeline: AudioTimeline | None = None
    storyboard: StoryboardPlan | None = None
    saved_lyrics_filename: str | None = None
    has_vocals: bool = False
    has_instrumental: bool = False


class PlanRequest(BaseModel):
    """Stage 3 storyboard generation payload."""

    track_id: str
    config: PlannerConfig = PlannerConfig()


def _validate_track_id(track_id: str) -> str:
    if not _SAFE_TRACK_ID_RE.match(track_id):
        raise HTTPException(status_code=400, detail="Invalid track_id format.")
    return track_id


def _get_workspace_dir(app: FastAPI) -> Path:
    configured: Path | None = getattr(app.state, "workspace_dir", None)
    if configured is not None:
        return configured
    env_dir = os.environ.get("STUDIO_WORKSPACE_DIR", "workspace")
    return Path(env_dir)


def _track_dir(workspace_dir: Path, track_id: str) -> Path:
    return workspace_dir / "tracks" / track_id


def _find_saved_lyrics(track_dir: Path) -> Path | None:
    candidates = [
        p
        for prefix in ("lyrics_uploaded.*", "lyrics_pasted.*")
        for p in track_dir.glob(prefix)
        if p.is_file()
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_mtime)


def _clear_saved_lyrics(track_dir: Path) -> None:
    for prefix in ("lyrics_uploaded.*", "lyrics_pasted.*"):
        for p in track_dir.glob(prefix):
            p.unlink(missing_ok=True)


def create_app(
    workspace_dir: Path | None = None,
    *,
    settings: StudioSettings | None = None,
    llm_provider: LlmProvider | None = None,
    image_provider: ImageProvider | None = None,
    video_provider: VideoProvider | None = None,
    comfyui_video_provider: VideoProvider | None = None,
) -> FastAPI:
    """Create and configure the Studio FastAPI application."""
    resolved_settings = settings or load_settings(workspace_dir=workspace_dir)
    resolved_workspace = (
        workspace_dir if workspace_dir is not None else resolved_settings.workspace_dir
    )
    resolved_workspace.mkdir(parents=True, exist_ok=True)
    resolved_db_path = (
        resolved_workspace / "studio.db"
        if workspace_dir is not None and settings is None
        else resolved_settings.db_path
    )

    database = StudioDatabase(resolved_db_path)
    database.initialize()
    repo = StudioRepository(database, resolved_workspace)

    application = FastAPI(
        title="Studio Music MV AI Workbench API",
        version="0.2.0",
        description=(
            "Audio preprocessing, timestamp extraction, H3 17n+5 planning, "
            "SQLite asset/tag registry, and MiniMax M4 / OpenAI Image / MiniMax H3 workflows."
        ),
    )
    application.state.workspace_dir = resolved_workspace
    application.state.settings = resolved_settings
    application.state.db = database
    application.state.repo = repo
    application.state.llm_provider = llm_provider or MiniMaxM4LlmProvider(resolved_settings.llm)
    application.state.image_provider = image_provider or OpenAIImageRelayProvider(
        resolved_settings.image
    )
    application.state.video_provider = video_provider or MiniMaxH3RelayProvider(
        resolved_settings.video
    )
    application.state.comfyui_video_provider = comfyui_video_provider or ComfyUIVideoProvider(
        resolved_settings.comfyui
    )
    application.state.batch_queue_manager = BatchQueueManager(
        workspace_dir=resolved_workspace,
        repo=repo,
        get_image_provider=lambda: application.state.image_provider,
        get_video_provider=lambda engine: (
            application.state.comfyui_video_provider
            if engine == "comfyui"
            else application.state.video_provider
        ),
        get_video_config=lambda: application.state.settings.video,
    )

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:5173",
            "http://127.0.0.1:5173",
        ],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.include_router(assets_router)
    application.include_router(ai_router)
    application.include_router(subtitles_router)

    @application.get("/api/health", response_model=HealthResponse)
    def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            ffmpeg_available=shutil.which("ffmpeg") is not None,
            ffprobe_available=shutil.which("ffprobe") is not None,
            db_ready=database.db_path.exists(),
            ml_backends={
                "audio_separator": importlib.util.find_spec("audio_separator") is not None,
                "beat_this": importlib.util.find_spec("beat_this") is not None,
                "transformers": importlib.util.find_spec("transformers") is not None,
                "qwen_asr": importlib.util.find_spec("qwen_asr") is not None,
                "ctc_forced_aligner": importlib.util.find_spec("ctc_forced_aligner") is not None,
                "lyric_aligner_remote": application.state.settings.lyric_aligner.is_configured,
            },
        )

    @application.get("/api/audio/tracks", response_model=list[TrackSummary])
    def list_tracks() -> list[TrackSummary]:
        ws = _get_workspace_dir(application)
        tracks_root = ws / "tracks"
        if not tracks_root.exists():
            return []

        summaries: list[TrackSummary] = []
        for entry in tracks_root.iterdir():
            if not entry.is_dir():
                continue
            track_id = entry.name
            pre_path = entry / f"{track_id}.preprocess.json"
            if not pre_path.exists():
                continue
            try:
                pre = PreprocessResult.model_validate_json(pre_path.read_text(encoding="utf-8"))
            except ValueError:
                continue
            if not pre.accepted or pre.audio is None:
                continue
            mtime = datetime.fromtimestamp(pre_path.stat().st_mtime, tz=UTC).isoformat()
            summaries.append(
                TrackSummary(
                    track_id=track_id,
                    duration_ms=pre.audio.duration_ms,
                    sample_rate_hz=pre.audio.sample_rate_hz,
                    bitrate_kbps=pre.audio.bitrate_kbps,
                    has_timeline=(entry / f"{track_id}.timeline.json").exists(),
                    has_storyboard=(entry / f"{track_id}.storyboard.json").exists(),
                    updated_at=mtime,
                )
            )
        summaries.sort(key=lambda item: item.updated_at, reverse=True)
        return summaries

    @application.get("/api/audio/tracks/{track_id}/state", response_model=TrackStateResponse)
    def get_track_state(track_id: str) -> TrackStateResponse:
        safe_id = _validate_track_id(track_id)
        t_dir = _track_dir(_get_workspace_dir(application), safe_id)
        if not t_dir.exists():
            raise HTTPException(status_code=404, detail=f"Track '{safe_id}' not found.")

        pre_path = t_dir / f"{safe_id}.preprocess.json"
        tl_path = t_dir / f"{safe_id}.timeline.json"
        sb_path = t_dir / f"{safe_id}.storyboard.json"

        pre = (
            PreprocessResult.model_validate_json(pre_path.read_text(encoding="utf-8"))
            if pre_path.exists()
            else None
        )
        tl = (
            AudioTimeline.model_validate_json(tl_path.read_text(encoding="utf-8"))
            if tl_path.exists()
            else None
        )
        sb = (
            StoryboardPlan.model_validate_json(sb_path.read_text(encoding="utf-8"))
            if sb_path.exists()
            else None
        )
        saved_lyrics = _find_saved_lyrics(t_dir)
        stems_dir = t_dir / "stems"
        return TrackStateResponse(
            track_id=safe_id,
            preprocess=pre,
            timeline=tl,
            storyboard=sb,
            saved_lyrics_filename=saved_lyrics.name if saved_lyrics else None,
            has_vocals=(stems_dir / "vocals.wav").exists(),
            has_instrumental=(stems_dir / "instrumental.wav").exists(),
        )

    @application.get("/api/audio/tracks/{track_id}/media")
    def get_track_media(track_id: str) -> FileResponse:
        safe_id = _validate_track_id(track_id)
        mp3_path = _track_dir(_get_workspace_dir(application), safe_id) / f"{safe_id}.mp3"
        if not mp3_path.exists():
            raise HTTPException(status_code=404, detail=f"Standard MP3 for '{safe_id}' not found.")
        return FileResponse(path=mp3_path, media_type="audio/mpeg", filename=f"{safe_id}.mp3")

    @application.get("/api/audio/tracks/{track_id}/stems/{stem_name}")
    def get_track_stem(track_id: str, stem_name: str) -> FileResponse:
        safe_id = _validate_track_id(track_id)
        if stem_name not in {"vocals", "instrumental"}:
            raise HTTPException(
                status_code=400,
                detail="stem_name must be 'vocals' or 'instrumental'.",
            )
        stem_path = (
            _track_dir(_get_workspace_dir(application), safe_id)
            / "stems"
            / f"{stem_name}.wav"
        )
        if not stem_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Stem '{stem_name}' not found for track '{safe_id}'.",
            )
        return FileResponse(
            path=stem_path,
            media_type="audio/wav",
            filename=f"{safe_id}_{stem_name}.wav",
        )

    @application.post("/api/audio/preprocess", response_model=PreprocessResult)
    async def api_preprocess(
        file: UploadFile = File(...),
        target_cbr_bitrate_kbps: int = Form(192),
        allow_video_container: bool = Form(False),
    ) -> PreprocessResult:
        if target_cbr_bitrate_kbps not in (128, 192, 256, 320):
            raise HTTPException(
                status_code=400,
                detail="target_cbr_bitrate_kbps must be one of 128, 192, 256, 320.",
            )

        ws = _get_workspace_dir(application)
        track_id = f"track_{uuid.uuid4().hex[:10]}"
        t_dir = _track_dir(ws, track_id)
        t_dir.mkdir(parents=True, exist_ok=True)

        orig_name = Path(file.filename or "upload.bin").name
        suffix = Path(orig_name).suffix.lower() or ".bin"
        source_path = t_dir / f"source{suffix}"

        content = await file.read()
        source_path.write_bytes(content)

        policy = AudioAdmissionPolicy(
            allow_video_container=allow_video_container,
            target_cbr_bitrate_kbps=target_cbr_bitrate_kbps,
        )
        result = preprocess_audio(
            input_path=source_path,
            output_dir=t_dir,
            policy=policy,
            track_id=track_id,
        )
        if not result.accepted:
            shutil.rmtree(t_dir, ignore_errors=True)
        return result

    @application.post("/api/audio/extract", response_model=AudioTimeline)
    async def api_extract(
        track_id: str = Form(...),
        preset: ExtractorPreset = Form("auto"),
        lyrics_text: str | None = Form(None),
        lyrics_file: UploadFile | None = File(None),
        clear_lyrics: bool = Form(False),
        force_remote_refresh: bool = Form(False),
        short_gap_threshold_ms: int = Form(1500),
        interlude_threshold_ms: int = Form(4000),
    ) -> AudioTimeline:
        if not (200 <= short_gap_threshold_ms <= interlude_threshold_ms):
            raise HTTPException(
                status_code=400,
                detail="short_gap_threshold_ms must be between 200 and interlude_threshold_ms.",
            )
        if interlude_threshold_ms < 4000:
            raise HTTPException(
                status_code=400,
                detail="interlude_threshold_ms must be >= 4000 (MiniMax H3 minimum shot length).",
            )
        safe_id = _validate_track_id(track_id)
        t_dir = _track_dir(_get_workspace_dir(application), safe_id)
        mp3_path = t_dir / f"{safe_id}.mp3"
        if not mp3_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Preprocessed MP3 not found for track_id '{safe_id}'.",
            )

        lyrics_path: Path | None = None
        if clear_lyrics:
            _clear_saved_lyrics(t_dir)
        elif lyrics_file is not None and lyrics_file.filename:
            raw_lyrics = await lyrics_file.read()
            if raw_lyrics.strip():
                _clear_saved_lyrics(t_dir)
                ext = Path(lyrics_file.filename).suffix.lower()
                if ext not in (".lrc", ".srt", ".txt"):
                    ext = ".txt"
                lyrics_path = t_dir / f"lyrics_uploaded{ext}"
                lyrics_path.write_bytes(raw_lyrics)
        elif lyrics_text is not None and lyrics_text.strip():
            _clear_saved_lyrics(t_dir)
            ext = ".lrc" if _LRC_TIMESTAMP_HINT_RE.search(lyrics_text) else ".txt"
            lyrics_path = t_dir / f"lyrics_pasted{ext}"
            lyrics_path.write_text(lyrics_text, encoding="utf-8")
        else:
            lyrics_path = _find_saved_lyrics(t_dir)

        try:
            return await asyncio.to_thread(
                extract_audio_timeline,
                audio_mp3_path=mp3_path,
                track_id=safe_id,
                lyrics_path=lyrics_path,
                preset=preset,
                work_dir=t_dir,
                short_gap_threshold_ms=short_gap_threshold_ms,
                interlude_threshold_ms=interlude_threshold_ms,
                lyric_aligner_config=application.state.settings.lyric_aligner,
                force_remote_refresh=force_remote_refresh,
            )
        except ProviderConfigError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @application.post("/api/audio/plan", response_model=StoryboardPlan)
    def api_plan(payload: PlanRequest) -> StoryboardPlan:
        safe_id = _validate_track_id(payload.track_id)
        t_dir = _track_dir(_get_workspace_dir(application), safe_id)
        tl_path = t_dir / f"{safe_id}.timeline.json"
        if not tl_path.exists():
            raise HTTPException(
                status_code=404,
                detail=f"Timeline not found for track_id '{safe_id}'. Run extraction first.",
            )

        timeline = AudioTimeline.model_validate_json(tl_path.read_text(encoding="utf-8"))
        plan = plan_storyboard(timeline, config=payload.config)
        sb_path = t_dir / f"{safe_id}.storyboard.json"
        sb_path.write_text(plan.model_dump_json(indent=2), encoding="utf-8")
        return plan

    return application


app = create_app()


def run_server() -> None:
    """Start Uvicorn server for local or Linux deployment."""
    try:
        font_report = check_builtin_fonts()
    except FileNotFoundError:
        font_report = None

    if font_report is not None and not font_report.all_ready:
        missing = [
            item.filename for item in font_report.items if item.status == "failed"
        ]
        if (
            is_env_truthy("STUDIO_AUTO_DOWNLOAD_FONTS")
            and not is_env_truthy("STUDIO_SKIP_FONT_DOWNLOAD")
        ):
            print(
                "[studio-server] Missing built-in fonts "
                f"({', '.join(missing)}); downloading via manifest..."
            )
            sync_report = ensure_builtin_fonts()
            for item in sync_report.items:
                if item.status == "failed":
                    print(f"[studio-server] Font {item.filename} failed: {item.error}")
        else:
            print(
                "[studio-server] Missing built-in fonts "
                f"({', '.join(missing)}). Run `studio-fonts` to download them, "
                "or set STUDIO_AUTO_DOWNLOAD_FONTS=true."
            )

    uvicorn.run("studio.api.app:app", host="127.0.0.1", port=8000, reload=False)
