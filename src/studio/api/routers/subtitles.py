"""FastAPI 音乐驱动动态字幕、开源字体注册表、双语翻译与透明叠层管理路由。

核心功能与职责：
- 暴露字幕预设列表、内置/自定义字体查询与上传、LRC/SRT/EDL/ASS 导出及 ASS 预览端点
- 暴露逐句歌词编辑保存（含词级时间戳比例重算）、按需 LLM 双语翻译及透明叠层上传删除接口

关联功能文档：
- features/10-dynamic-subtitles-fonts-and-overlays.md
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse

from studio.audio.schemas import AudioTimeline, LyricLine, LyricWord
from studio.providers.base import ProviderConfigError, ProviderError
from studio.subtitles.ass_compiler import compile_ass_document, list_subtitle_presets
from studio.subtitles.exporters import export_lrc, export_srt
from studio.subtitles.fonts import (
    get_font_file_path,
    list_fonts,
    register_custom_font,
    resolve_font,
)
from studio.subtitles.markup import strip_inline_markup
from studio.subtitles.overlays import (
    delete_track_overlay,
    list_track_overlays,
    save_track_overlay,
)
from studio.subtitles.schemas import (
    ExternalOverlayKind,
    FontRecord,
    LyricsUpdateRequest,
    LyricTranslateRequest,
    LyricTranslateResponse,
    SubtitleAssPreviewRequest,
    SubtitleAssPreviewResponse,
    SubtitleExportFormat,
    SubtitleOverlayRecord,
    SubtitlePosition,
    SubtitlePresetId,
    SubtitlePresetSpec,
    SubtitleStyleConfig,
)
from studio.subtitles.translator import translate_timeline_lyrics

router = APIRouter(tags=["subtitles"])

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _validate_safe_id(value: str, label: str) -> str:
    if not _SAFE_ID_RE.match(value):
        raise HTTPException(status_code=400, detail=f"Invalid {label} format.")
    return value


def _timeline_path(workspace_dir: Path, track_id: str) -> Path:
    return workspace_dir / "tracks" / track_id / f"{track_id}.timeline.json"


def _load_timeline_or_404(workspace_dir: Path, track_id: str) -> AudioTimeline:
    tl_path = _timeline_path(workspace_dir, track_id)
    if not tl_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"未找到音轨 '{track_id}' 的阶段 2 时间轴文件。",
        )
    return AudioTimeline.model_validate_json(tl_path.read_text(encoding="utf-8"))


def _rescale_words(
    words: list[LyricWord],
    old_start: int,
    old_end: int,
    new_start: int,
    new_end: int,
) -> list[LyricWord]:
    if not words:
        return []
    old_dur = max(1, old_end - old_start)
    new_dur = max(1, new_end - new_start)
    scaled: list[LyricWord] = []
    for w in words:
        r0 = max(0.0, min(1.0, (w.start_ms - old_start) / old_dur))
        r1 = max(r0, min(1.0, (w.end_ms - old_start) / old_dur))
        ws = new_start + round(r0 * new_dur)
        we = max(ws, new_start + round(r1 * new_dur))
        scaled.append(LyricWord(word=w.word, start_ms=ws, end_ms=we))
    return scaled


@router.get("/api/subtitles/presets", response_model=list[SubtitlePresetSpec])
def api_list_subtitle_presets() -> list[SubtitlePresetSpec]:
    return list_subtitle_presets()


@router.get("/api/subtitles/fonts", response_model=list[FontRecord])
def api_list_subtitle_fonts(request: Request) -> list[FontRecord]:
    return list_fonts(request.app.state.workspace_dir)


@router.get("/api/subtitles/fonts/{font_id}/file")
def api_get_subtitle_font_file(request: Request, font_id: str) -> FileResponse:
    safe_font_id = _validate_safe_id(font_id, "font_id")
    found = get_font_file_path(request.app.state.workspace_dir, safe_font_id)
    if found is None:
        raise HTTPException(status_code=404, detail=f"Font '{safe_font_id}' not found.")
    rec, path = found
    media_type = "font/otf" if path.suffix.lower() == ".otf" else "font/ttf"
    return FileResponse(path=path, media_type=media_type, filename=rec.filename)


@router.post("/api/subtitles/fonts/upload", response_model=FontRecord)
async def api_upload_custom_font(
    request: Request,
    file: UploadFile = File(...),
    display_name: str | None = Form(None),
) -> FontRecord:
    data = await file.read()
    try:
        return register_custom_font(
            request.app.state.workspace_dir,
            filename=file.filename or "custom_font.ttf",
            data=data,
            display_name=display_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/subtitles/tracks/{track_id}/export")
def api_export_track_subtitles(
    request: Request,
    track_id: str,
    format: SubtitleExportFormat = "ass",
    include_translation: bool = False,
    preset: SubtitlePresetId = "stage_chorus_boost",
    font_id: str = "noto_sans_sc",
    position: SubtitlePosition = "bottom",
    offset_ms: int = -60,
    width: int = 1280,
    height: int = 720,
) -> Response:
    safe_id = _validate_safe_id(track_id, "track_id")
    ws = request.app.state.workspace_dir
    timeline = _load_timeline_or_404(ws, safe_id)
    safe_offset = max(-500, min(500, offset_ms))

    if format == "lrc":
        content = export_lrc(
            timeline,
            word_level=False,
            include_translation=include_translation,
            offset_ms=safe_offset,
            title=safe_id,
        )
        filename = f"{safe_id}.lrc"
        media_type = "text/plain; charset=utf-8"
    elif format == "lrc_word":
        content = export_lrc(
            timeline,
            word_level=True,
            include_translation=include_translation,
            offset_ms=safe_offset,
            title=safe_id,
        )
        filename = f"{safe_id}_word.lrc"
        media_type = "text/plain; charset=utf-8"
    elif format == "srt":
        content = export_srt(
            timeline,
            include_translation=include_translation,
            offset_ms=safe_offset,
        )
        filename = f"{safe_id}.srt"
        media_type = "application/x-subrip; charset=utf-8"
    else:
        font_rec, _font_path, _warnings = resolve_font(ws, font_id)
        cfg = SubtitleStyleConfig(
            render_mode="ass_burn_in",
            preset=preset,
            font_id=font_id,
            position=position,
            offset_ms=safe_offset,
            show_translation=include_translation,
        )
        content = compile_ass_document(
            timeline,
            width=max(320, min(3840, width)),
            height=max(320, min(3840, height)),
            config=cfg,
            font_family_name=font_rec.family_name,
            song_title=safe_id,
        )
        filename = f"{safe_id}.ass"
        media_type = "text/plain; charset=utf-8"

    return Response(
        content=content.encode("utf-8"),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post(
    "/api/subtitles/tracks/{track_id}/preview-ass",
    response_model=SubtitleAssPreviewResponse,
)
def api_preview_ass(
    request: Request,
    track_id: str,
    payload: SubtitleAssPreviewRequest,
) -> SubtitleAssPreviewResponse:
    safe_id = _validate_safe_id(track_id, "track_id")
    ws = request.app.state.workspace_dir
    timeline = _load_timeline_or_404(ws, safe_id)
    font_rec, _font_path, warnings = resolve_font(ws, payload.config.font_id)
    ass_content = compile_ass_document(
        timeline,
        width=payload.width,
        height=payload.height,
        config=payload.config,
        font_family_name=font_rec.family_name,
        song_title=payload.song_title or safe_id,
    )
    return SubtitleAssPreviewResponse(
        ass_content=ass_content,
        resolved_font_id=font_rec.font_id,
        resolved_font_family=font_rec.family_name,
        warnings=warnings,
    )


@router.put("/api/subtitles/tracks/{track_id}/lyrics", response_model=AudioTimeline)
def api_update_track_lyrics(
    request: Request,
    track_id: str,
    payload: LyricsUpdateRequest,
) -> AudioTimeline:
    safe_id = _validate_safe_id(track_id, "track_id")
    ws = request.app.state.workspace_dir
    tl_path = _timeline_path(ws, safe_id)
    timeline = _load_timeline_or_404(ws, safe_id)

    existing_map = {line.line_id: line for line in timeline.lyrics}
    updated_lines: list[LyricLine] = []
    seen_ids: set[str] = set()

    for patch in payload.lines:
        if patch.end_ms < patch.start_ms:
            raise HTTPException(
                status_code=400,
                detail=f"歌词行 '{patch.line_id}' 结束时间不能小于开始时间。",
            )
        prev = existing_map.get(patch.line_id)
        raw_markup = (
            patch.markup_text.strip()
            if patch.markup_text is not None and patch.markup_text.strip()
            else None
        )
        clean_text = (
            strip_inline_markup(raw_markup)
            if raw_markup is not None
            else patch.text.strip()
        )
        if not clean_text:
            continue

        if prev is not None and prev.text == clean_text:
            words = _rescale_words(
                prev.words,
                prev.start_ms,
                prev.end_ms,
                patch.start_ms,
                patch.end_ms,
            )
        else:
            words = []

        updated_lines.append(
            LyricLine(
                line_id=patch.line_id,
                start_ms=patch.start_ms,
                end_ms=max(patch.start_ms + 120, patch.end_ms),
                text=clean_text,
                has_vocal=prev.has_vocal if prev is not None else True,
                confidence=prev.confidence if prev is not None else 1.0,
                words=words,
                translated_text=(
                    patch.translated_text.strip()
                    if patch.translated_text is not None and patch.translated_text.strip()
                    else None
                ),
                translation_lang=(
                    patch.translation_lang
                    if patch.translation_lang is not None
                    else (prev.translation_lang if prev is not None else None)
                ),
                markup_text=raw_markup,
            )
        )
        seen_ids.add(patch.line_id)

    updated_lines.sort(key=lambda item: (item.start_ms, item.end_ms))
    timeline.lyrics = updated_lines
    tl_path.write_text(timeline.model_dump_json(indent=2), encoding="utf-8")
    return timeline


@router.post(
    "/api/subtitles/tracks/{track_id}/translate",
    response_model=LyricTranslateResponse,
)
def api_translate_track_lyrics(
    request: Request,
    track_id: str,
    payload: LyricTranslateRequest,
) -> LyricTranslateResponse:
    safe_id = _validate_safe_id(track_id, "track_id")
    ws = request.app.state.workspace_dir
    tl_path = _timeline_path(ws, safe_id)
    timeline = _load_timeline_or_404(ws, safe_id)

    try:
        result = translate_timeline_lyrics(
            timeline,
            llm_provider=request.app.state.llm_provider,
            target_lang=payload.target_lang,
            overwrite_existing=payload.overwrite_existing,
            song_context=payload.song_context,
        )
    except ProviderConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ProviderError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    tl_path.write_text(timeline.model_dump_json(indent=2), encoding="utf-8")
    return result


@router.get(
    "/api/subtitles/tracks/{track_id}/overlays",
    response_model=list[SubtitleOverlayRecord],
)
def api_list_track_overlays(request: Request, track_id: str) -> list[SubtitleOverlayRecord]:
    safe_id = _validate_safe_id(track_id, "track_id")
    return list_track_overlays(request.app.state.workspace_dir, safe_id)


@router.post(
    "/api/subtitles/tracks/{track_id}/overlays/upload",
    response_model=SubtitleOverlayRecord,
)
async def api_upload_track_overlay(
    request: Request,
    track_id: str,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    kind: ExternalOverlayKind | None = Form(None),
    fps_hint: float | None = Form(None),
) -> SubtitleOverlayRecord:
    safe_id = _validate_safe_id(track_id, "track_id")
    data = await file.read()
    try:
        return save_track_overlay(
            request.app.state.workspace_dir,
            track_id=safe_id,
            filename=file.filename or "overlay.zip",
            data=data,
            title=title,
            kind_override=kind,
            fps_hint=fps_hint,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/subtitles/tracks/{track_id}/overlays/{overlay_id}")
def api_delete_track_overlay(
    request: Request, track_id: str, overlay_id: str
) -> dict[str, bool]:
    safe_track = _validate_safe_id(track_id, "track_id")
    safe_ov = _validate_safe_id(overlay_id, "overlay_id")
    deleted = delete_track_overlay(request.app.state.workspace_dir, safe_track, safe_ov)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Overlay '{safe_ov}' not found.")
    return {"deleted": True}
