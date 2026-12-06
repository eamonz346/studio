"""FastAPI 本地素材资产（导入/生成/衍生）与标签同义词管理路由。

核心功能与职责：
- 暴露 `/api/assets` 媒体上传导入（SHA256 去重+自动探针）、筛选查询、详情更新、删除与文件流
- 暴露 `/api/tags` 规范标签与同义词别名（Alias）增删管理端点

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

import json

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from studio.db.repository import StudioRepository
from studio.db.schemas import (
    AssetOrigin,
    AssetRole,
    MediaAssetRecord,
    MediaAssetUpdateRequest,
    MediaType,
    TagAliasCreateRequest,
    TagCategory,
    TagCreateRequest,
    TagRecord,
)

router = APIRouter(tags=["assets"])


def _get_repo(request: Request) -> StudioRepository:
    return request.app.state.repo


def _parse_str_list(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return []
    stripped = raw.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [str(item).strip() for item in parsed if str(item).strip()]
        except json.JSONDecodeError:
            pass
    return [part.strip() for part in stripped.replace("，", ",").split(",") if part.strip()]


def _infer_media_type(filename: str, content_type: str | None) -> MediaType:
    lowered_name = filename.lower()
    if content_type:
        if content_type.startswith("image/"):
            return "image"
        if content_type.startswith("video/"):
            return "video"
        if content_type.startswith("audio/"):
            return "audio"
    if lowered_name.endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
        return "image"
    if lowered_name.endswith((".mp4", ".mov", ".webm", ".mkv")):
        return "video"
    if lowered_name.endswith((".mp3", ".wav", ".flac", ".m4a", ".ogg")):
        return "audio"
    raise HTTPException(
        status_code=400,
        detail="无法识别的媒体格式，仅支持常见图片 (PNG/JPG/WebP)、视频 (MP4/MOV/WebM) 或音频。",
    )


@router.get("/api/assets", response_model=list[MediaAssetRecord])
def list_assets(
    request: Request,
    media_type: MediaType | None = None,
    origin: AssetOrigin | None = None,
    role: AssetRole | None = None,
    track_id: str | None = None,
    shot_id: str | None = None,
    tag_id: str | None = None,
    q: str | None = None,
    limit: int = 200,
) -> list[MediaAssetRecord]:
    repo = _get_repo(request)
    return repo.list_assets(
        media_type=media_type,
        origin=origin,
        role=role,
        track_id=track_id,
        shot_id=shot_id,
        tag_id=tag_id,
        query=q,
        limit=limit,
    )


@router.post("/api/assets/import", response_model=MediaAssetRecord)
async def import_asset(
    request: Request,
    file: UploadFile = File(...),
    title: str | None = Form(None),
    description: str = Form(""),
    role: AssetRole = Form("general"),
    media_type: MediaType | None = Form(None),
    tag_ids: str | None = Form(None),
    tag_names: str | None = Form(None),
    track_id: str | None = Form(None),
    shot_id: str | None = Form(None),
) -> MediaAssetRecord:
    repo = _get_repo(request)
    orig_name = file.filename or "reference.bin"
    resolved_type = media_type or _infer_media_type(orig_name, file.content_type)
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="上传文件为空。")

    try:
        return repo.save_asset_bytes(
            data=raw_bytes,
            media_type=resolved_type,
            origin="imported",
            filename=orig_name,
            title=title,
            description=description,
            role=role,
            mime_type=file.content_type,
            track_id=track_id or None,
            shot_id=shot_id or None,
            tag_ids=_parse_str_list(tag_ids),
            tag_names=_parse_str_list(tag_names),
            deduplicate=True,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/assets/{asset_id}", response_model=MediaAssetRecord)
def get_asset(request: Request, asset_id: str) -> MediaAssetRecord:
    repo = _get_repo(request)
    asset = repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
    return asset


@router.patch("/api/assets/{asset_id}", response_model=MediaAssetRecord)
def update_asset(
    request: Request, asset_id: str, patch: MediaAssetUpdateRequest
) -> MediaAssetRecord:
    repo = _get_repo(request)
    try:
        return repo.update_asset(asset_id, patch)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/assets/{asset_id}")
def delete_asset(request: Request, asset_id: str) -> dict[str, bool]:
    repo = _get_repo(request)
    deleted = repo.delete_asset(asset_id, delete_file=True)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
    return {"deleted": True}


@router.get("/api/assets/{asset_id}/file")
def get_asset_file(request: Request, asset_id: str) -> FileResponse:
    repo = _get_repo(request)
    asset = repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail=f"Asset '{asset_id}' not found.")
    file_path = repo.resolve_asset_path(asset)
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Stored media file is missing on disk.")
    return FileResponse(path=file_path, media_type=asset.mime_type, filename=file_path.name)


@router.get("/api/tags", response_model=list[TagRecord])
def list_tags(request: Request, category: TagCategory | None = None) -> list[TagRecord]:
    return _get_repo(request).list_tags(category=category)


@router.post("/api/tags", response_model=TagRecord)
def create_tag(request: Request, payload: TagCreateRequest) -> TagRecord:
    try:
        return _get_repo(request).create_tag(
            payload.canonical_name,
            category=payload.category,
            description=payload.description,
            aliases=payload.aliases,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/tags/{tag_id}")
def delete_tag(request: Request, tag_id: str) -> dict[str, bool]:
    deleted = _get_repo(request).delete_tag(tag_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Tag '{tag_id}' not found.")
    return {"deleted": True}


@router.post("/api/tags/{tag_id}/aliases", response_model=TagRecord)
def add_tag_alias(
    request: Request, tag_id: str, payload: TagAliasCreateRequest
) -> TagRecord:
    try:
        return _get_repo(request).add_alias(tag_id, payload.alias_name)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/api/tags/aliases/{alias_id}")
def delete_tag_alias(request: Request, alias_id: str) -> dict[str, bool]:
    deleted = _get_repo(request).delete_alias(alias_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Alias '{alias_id}' not found.")
    return {"deleted": True}
