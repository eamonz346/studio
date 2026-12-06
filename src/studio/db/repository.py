"""Studio 核心 SQLite 数据仓储层（资产、标签同义词、剧本、任务与队列）。

核心功能与职责：
- 管理媒体资产落盘存储、SHA256 去重查询与标签/同义词（Alias）归一化检索
- 持久化 MV 剧本、逐镜提示词选中状态、生成任务账本与 DAG 批量队列记录

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

import json
import mimetypes
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from studio.config import sanitize_payload_for_storage
from studio.db.database import StudioDatabase
from studio.db.media_probe import compute_sha256, probe_av_file, probe_image_bytes
from studio.db.schemas import (
    AssetOrigin,
    AssetRole,
    BatchQueueItemRecord,
    BatchQueueRecord,
    BatchQueueScope,
    BatchQueueStatus,
    BatchTaskKind,
    BatchTaskStatus,
    GenerationJobRecord,
    JobStatus,
    JobType,
    MediaAssetRecord,
    MediaAssetUpdateRequest,
    MediaType,
    MvCategory,
    MvScriptRecord,
    PerformanceSubtype,
    ShotPromptRecord,
    ShotPromptUpdateRequest,
    TagAliasRecord,
    TagCategory,
    TagRecord,
)

_PLURAL_DIRS: dict[MediaType, str] = {
    "image": "images",
    "video": "videos",
    "audio": "audio",
}

_DEFAULT_EXTENSIONS: dict[MediaType, str] = {
    "image": ".png",
    "video": ".mp4",
    "audio": ".mp3",
}

_DEFAULT_MIME_TYPES: dict[MediaType, str] = {
    "image": "image/png",
    "video": "video/mp4",
    "audio": "audio/mpeg",
}


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _normalize_term(value: str) -> str:
    return " ".join(value.strip().lower().split())


class StudioRepository:
    """High-level CRUD and search operations over StudioDatabase and workspace assets."""

    def __init__(self, db: StudioDatabase, workspace_dir: Path) -> None:
        self.db = db
        self.workspace_dir = workspace_dir

    # ------------------------------------------------------------------
    # Tags & Synonym Aliases
    # ------------------------------------------------------------------

    def _load_aliases_by_tag(
        self, conn: sqlite3.Connection, tag_ids: list[str]
    ) -> dict[str, list[TagAliasRecord]]:
        if not tag_ids:
            return {}
        placeholders = ",".join("?" for _ in tag_ids)
        rows = conn.execute(
            f"SELECT alias_id, tag_id, alias_name, normalized_alias "
            f"FROM tag_aliases WHERE tag_id IN ({placeholders}) ORDER BY alias_name ASC",
            tag_ids,
        ).fetchall()
        grouped: dict[str, list[TagAliasRecord]] = {tid: [] for tid in tag_ids}
        for row in rows:
            grouped[row["tag_id"]].append(
                TagAliasRecord(
                    alias_id=row["alias_id"],
                    tag_id=row["tag_id"],
                    alias_name=row["alias_name"],
                    normalized_alias=row["normalized_alias"],
                )
            )
        return grouped

    def _row_to_tag(
        self, row: sqlite3.Row, aliases: list[TagAliasRecord]
    ) -> TagRecord:
        return TagRecord(
            tag_id=row["tag_id"],
            canonical_name=row["canonical_name"],
            category=row["category"],
            description=row["description"],
            aliases=aliases,
            created_at=row["created_at"],
        )

    def create_tag(
        self,
        canonical_name: str,
        *,
        category: TagCategory = "general",
        description: str = "",
        aliases: list[str] | None = None,
    ) -> TagRecord:
        """Create a canonical tag or return existing one while adding any new aliases."""
        clean_name = canonical_name.strip()
        if not clean_name:
            raise ValueError("canonical_name cannot be empty.")
        now = _utc_now()
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT * FROM tags WHERE LOWER(canonical_name) = LOWER(?)",
                (clean_name,),
            ).fetchone()
            if existing is None:
                tag_id = f"tag_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO tags(tag_id, canonical_name, category, description, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (tag_id, clean_name, category, description.strip(), now),
                )
            else:
                tag_id = existing["tag_id"]

            for alias in aliases or []:
                self._insert_alias_conn(conn, tag_id, alias)

            row = conn.execute("SELECT * FROM tags WHERE tag_id = ?", (tag_id,)).fetchone()
            assert row is not None
            alias_map = self._load_aliases_by_tag(conn, [tag_id])
            return self._row_to_tag(row, alias_map.get(tag_id, []))

    def _insert_alias_conn(
        self, conn: sqlite3.Connection, tag_id: str, alias_name: str
    ) -> TagAliasRecord | None:
        clean_alias = alias_name.strip()
        if not clean_alias:
            return None
        normalized = _normalize_term(clean_alias)
        existing = conn.execute(
            "SELECT * FROM tag_aliases WHERE normalized_alias = ?",
            (normalized,),
        ).fetchone()
        if existing is not None:
            if existing["tag_id"] != tag_id:
                raise ValueError(
                    f"Alias '{clean_alias}' is already bound to another tag ({existing['tag_id']})."
                )
            return TagAliasRecord(
                alias_id=existing["alias_id"],
                tag_id=existing["tag_id"],
                alias_name=existing["alias_name"],
                normalized_alias=existing["normalized_alias"],
            )
        alias_id = f"alias_{uuid.uuid4().hex[:12]}"
        conn.execute(
            "INSERT INTO tag_aliases(alias_id, tag_id, alias_name, normalized_alias) "
            "VALUES (?, ?, ?, ?)",
            (alias_id, tag_id, clean_alias, normalized),
        )
        return TagAliasRecord(
            alias_id=alias_id,
            tag_id=tag_id,
            alias_name=clean_alias,
            normalized_alias=normalized,
        )

    def add_alias(self, tag_id: str, alias_name: str) -> TagRecord:
        """Add a synonym alias to an existing canonical tag."""
        with self.db.connect() as conn:
            tag_row = conn.execute("SELECT * FROM tags WHERE tag_id = ?", (tag_id,)).fetchone()
            if tag_row is None:
                raise KeyError(f"Tag '{tag_id}' not found.")
            self._insert_alias_conn(conn, tag_id, alias_name)
            alias_map = self._load_aliases_by_tag(conn, [tag_id])
            return self._row_to_tag(tag_row, alias_map.get(tag_id, []))

    def delete_alias(self, alias_id: str) -> bool:
        with self.db.connect() as conn:
            cur = conn.execute("DELETE FROM tag_aliases WHERE alias_id = ?", (alias_id,))
            return cur.rowcount > 0

    def delete_tag(self, tag_id: str) -> bool:
        with self.db.connect() as conn:
            cur = conn.execute("DELETE FROM tags WHERE tag_id = ?", (tag_id,))
            return cur.rowcount > 0

    def list_tags(self, category: TagCategory | None = None) -> list[TagRecord]:
        with self.db.connect() as conn:
            if category is not None:
                rows = conn.execute(
                    "SELECT * FROM tags WHERE category = ? ORDER BY canonical_name ASC",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM tags ORDER BY canonical_name ASC").fetchall()
            tag_ids = [r["tag_id"] for r in rows]
            alias_map = self._load_aliases_by_tag(conn, tag_ids)
            return [self._row_to_tag(r, alias_map.get(r["tag_id"], [])) for r in rows]

    def _resolve_or_create_tag_ids_conn(
        self,
        conn: sqlite3.Connection,
        tag_ids: list[str] | None,
        tag_names: list[str] | None,
    ) -> list[str]:
        resolved: list[str] = []
        seen: set[str] = set()

        for tid in tag_ids or []:
            row = conn.execute("SELECT tag_id FROM tags WHERE tag_id = ?", (tid,)).fetchone()
            if row is not None and tid not in seen:
                resolved.append(tid)
                seen.add(tid)

        now = _utc_now()
        for raw_name in tag_names or []:
            clean = raw_name.strip()
            if not clean:
                continue
            norm = _normalize_term(clean)
            # Match by canonical_name or alias
            by_canonical = conn.execute(
                "SELECT tag_id FROM tags WHERE LOWER(canonical_name) = ?",
                (norm,),
            ).fetchone()
            if by_canonical is not None:
                tid = by_canonical["tag_id"]
            else:
                by_alias = conn.execute(
                    "SELECT tag_id FROM tag_aliases WHERE normalized_alias = ?",
                    (norm,),
                ).fetchone()
                if by_alias is not None:
                    tid = by_alias["tag_id"]
                else:
                    tid = f"tag_{uuid.uuid4().hex[:12]}"
                    conn.execute(
                        "INSERT INTO tags(tag_id, canonical_name, category, description, created_at) "
                        "VALUES (?, ?, 'general', '', ?)",
                        (tid, clean, now),
                    )
            if tid not in seen:
                resolved.append(tid)
                seen.add(tid)
        return resolved

    def set_asset_tags(
        self,
        asset_id: str,
        *,
        tag_ids: list[str] | None = None,
        tag_names: list[str] | None = None,
    ) -> MediaAssetRecord:
        """Replace tag bindings for an asset (creating missing tags by name if needed)."""
        with self.db.connect() as conn:
            exists = conn.execute(
                "SELECT asset_id FROM media_assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if exists is None:
                raise KeyError(f"Asset '{asset_id}' not found.")
            resolved_ids = self._resolve_or_create_tag_ids_conn(conn, tag_ids, tag_names)
            conn.execute("DELETE FROM asset_tags WHERE asset_id = ?", (asset_id,))
            for tid in resolved_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) VALUES (?, ?)",
                    (asset_id, tid),
                )
            conn.execute(
                "UPDATE media_assets SET updated_at = ? WHERE asset_id = ?",
                (_utc_now(), asset_id),
            )
            asset = self._get_asset_conn(conn, asset_id)
            assert asset is not None
            return asset

    # ------------------------------------------------------------------
    # Media Assets (Imported References + Generated/Derived Outputs)
    # ------------------------------------------------------------------

    def _load_tags_for_assets(
        self, conn: sqlite3.Connection, asset_ids: list[str]
    ) -> dict[str, list[TagRecord]]:
        if not asset_ids:
            return {}
        placeholders = ",".join("?" for _ in asset_ids)
        rows = conn.execute(
            f"SELECT at.asset_id, t.* FROM asset_tags at "
            f"JOIN tags t ON t.tag_id = at.tag_id "
            f"WHERE at.asset_id IN ({placeholders}) "
            f"ORDER BY t.canonical_name ASC",
            asset_ids,
        ).fetchall()
        unique_tag_ids = list({r["tag_id"] for r in rows})
        alias_map = self._load_aliases_by_tag(conn, unique_tag_ids)
        grouped: dict[str, list[TagRecord]] = {aid: [] for aid in asset_ids}
        for row in rows:
            grouped[row["asset_id"]].append(
                self._row_to_tag(row, alias_map.get(row["tag_id"], []))
            )
        return grouped

    def _row_to_asset(
        self, row: sqlite3.Row, tags: list[TagRecord]
    ) -> MediaAssetRecord:
        asset_id = row["asset_id"]
        try:
            source_ids = json.loads(row["source_asset_ids_json"] or "[]")
        except json.JSONDecodeError:
            source_ids = []
        return MediaAssetRecord(
            asset_id=asset_id,
            media_type=row["media_type"],
            origin=row["origin"],
            role=row["role"],
            title=row["title"],
            description=row["description"],
            file_path=row["file_path"],
            file_url=f"/api/assets/{asset_id}/file",
            mime_type=row["mime_type"],
            sha256=row["sha256"],
            file_size_bytes=row["file_size_bytes"],
            width=row["width"],
            height=row["height"],
            aspect_ratio=row["aspect_ratio"],
            duration_ms=row["duration_ms"],
            fps=row["fps"],
            frame_count=row["frame_count"],
            track_id=row["track_id"],
            shot_id=row["shot_id"],
            provider=row["provider"],
            model=row["model"],
            prompt_used=row["prompt_used"],
            source_asset_ids=[str(item) for item in source_ids],
            tags=tags,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _get_asset_conn(
        self, conn: sqlite3.Connection, asset_id: str
    ) -> MediaAssetRecord | None:
        row = conn.execute(
            "SELECT * FROM media_assets WHERE asset_id = ?", (asset_id,)
        ).fetchone()
        if row is None:
            return None
        tags_map = self._load_tags_for_assets(conn, [asset_id])
        return self._row_to_asset(row, tags_map.get(asset_id, []))

    def resolve_asset_path(self, asset: MediaAssetRecord) -> Path:
        """Resolve an asset's relative POSIX path safely under workspace_dir."""
        path = (self.workspace_dir / asset.file_path).resolve()
        ws_root = self.workspace_dir.resolve()
        if ws_root not in path.parents and path != ws_root:
            raise ValueError("Resolved asset path escapes workspace root.")
        return path

    def save_asset_bytes(
        self,
        *,
        data: bytes,
        media_type: MediaType,
        origin: AssetOrigin,
        filename: str,
        title: str | None = None,
        description: str = "",
        role: AssetRole = "general",
        mime_type: str | None = None,
        track_id: str | None = None,
        shot_id: str | None = None,
        provider: str | None = None,
        model: str | None = None,
        prompt_used: str | None = None,
        source_asset_ids: list[str] | None = None,
        tag_ids: list[str] | None = None,
        tag_names: list[str] | None = None,
        deduplicate: bool = True,
    ) -> MediaAssetRecord:
        """Persist media bytes to workspace storage, probe metadata, and index in SQLite."""
        if not data:
            raise ValueError("Cannot store empty media payload.")

        sha256 = compute_sha256(data)
        suffix = Path(filename).suffix.lower() or _DEFAULT_EXTENSIONS[media_type]
        guessed_mime, _ = mimetypes.guess_type(f"file{suffix}")
        resolved_mime = mime_type or guessed_mime or _DEFAULT_MIME_TYPES[media_type]
        clean_title = (title or Path(filename).stem or "Untitled Asset").strip()

        with self.db.connect() as conn:
            if deduplicate and origin == "imported":
                existing = conn.execute(
                    "SELECT * FROM media_assets "
                    "WHERE sha256 = ? AND media_type = ? AND origin = 'imported' "
                    "LIMIT 1",
                    (sha256, media_type),
                ).fetchone()
                if existing is not None:
                    existing_id = existing["asset_id"]
                    existing_file = self.workspace_dir / existing["file_path"]
                    if existing_file.exists():
                        new_tag_ids = self._resolve_or_create_tag_ids_conn(
                            conn, tag_ids, tag_names
                        )
                        for tid in new_tag_ids:
                            conn.execute(
                                "INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) VALUES (?, ?)",
                                (existing_id, tid),
                            )
                        asset = self._get_asset_conn(conn, existing_id)
                        assert asset is not None
                        return asset

            asset_id = f"asset_{uuid.uuid4().hex[:12]}"
            rel_path = Path("assets") / _PLURAL_DIRS[media_type] / sha256[:2] / f"{asset_id}{suffix}"
            abs_path = self.workspace_dir / rel_path
            abs_path.parent.mkdir(parents=True, exist_ok=True)
            abs_path.write_bytes(data)

            width: int | None = None
            height: int | None = None
            aspect_ratio: str | None = None
            duration_ms: int | None = None
            fps: float | None = None
            frame_count: int | None = None

            if media_type == "image":
                width, height, aspect_ratio = probe_image_bytes(data)
            else:
                width, height, aspect_ratio, duration_ms, fps, frame_count = probe_av_file(
                    abs_path
                )

            now = _utc_now()
            conn.execute(
                """
                INSERT INTO media_assets(
                    asset_id, media_type, origin, role, title, description,
                    file_path, mime_type, sha256, file_size_bytes,
                    width, height, aspect_ratio, duration_ms, fps, frame_count,
                    track_id, shot_id, provider, model, prompt_used,
                    source_asset_ids_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_id,
                    media_type,
                    origin,
                    role,
                    clean_title,
                    description.strip(),
                    rel_path.as_posix(),
                    resolved_mime,
                    sha256,
                    len(data),
                    width,
                    height,
                    aspect_ratio,
                    duration_ms,
                    fps,
                    frame_count,
                    track_id,
                    shot_id,
                    provider,
                    model,
                    prompt_used,
                    json.dumps(source_asset_ids or [], ensure_ascii=False),
                    now,
                    now,
                ),
            )

            resolved_tag_ids = self._resolve_or_create_tag_ids_conn(conn, tag_ids, tag_names)
            for tid in resolved_tag_ids:
                conn.execute(
                    "INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) VALUES (?, ?)",
                    (asset_id, tid),
                )
            asset = self._get_asset_conn(conn, asset_id)
            assert asset is not None
            return asset

    def get_asset(self, asset_id: str) -> MediaAssetRecord | None:
        with self.db.connect() as conn:
            return self._get_asset_conn(conn, asset_id)

    def list_assets(
        self,
        *,
        media_type: MediaType | None = None,
        origin: AssetOrigin | None = None,
        role: AssetRole | None = None,
        track_id: str | None = None,
        shot_id: str | None = None,
        tag_id: str | None = None,
        query: str | None = None,
        limit: int = 200,
    ) -> list[MediaAssetRecord]:
        clauses: list[str] = []
        params: list[object] = []

        if media_type is not None:
            clauses.append("m.media_type = ?")
            params.append(media_type)
        if origin is not None:
            clauses.append("m.origin = ?")
            params.append(origin)
        if role is not None:
            clauses.append("m.role = ?")
            params.append(role)
        if track_id is not None:
            clauses.append("m.track_id = ?")
            params.append(track_id)
        if shot_id is not None:
            clauses.append("m.shot_id = ?")
            params.append(shot_id)
        if tag_id is not None:
            clauses.append(
                "EXISTS (SELECT 1 FROM asset_tags at WHERE at.asset_id = m.asset_id AND at.tag_id = ?)"
            )
            params.append(tag_id)
        if query and query.strip():
            like = f"%{query.strip().lower()}%"
            clauses.append(
                "("
                "LOWER(m.title) LIKE ? OR LOWER(m.description) LIKE ? OR "
                "EXISTS ("
                "  SELECT 1 FROM asset_tags at "
                "  JOIN tags t ON t.tag_id = at.tag_id "
                "  LEFT JOIN tag_aliases ta ON ta.tag_id = t.tag_id "
                "  WHERE at.asset_id = m.asset_id AND "
                "  (LOWER(t.canonical_name) LIKE ? OR ta.normalized_alias LIKE ?)"
                ")"
                ")"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT m.* FROM media_assets m {where_sql} ORDER BY m.created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))

        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            asset_ids = [r["asset_id"] for r in rows]
            tags_map = self._load_tags_for_assets(conn, asset_ids)
            return [self._row_to_asset(r, tags_map.get(r["asset_id"], [])) for r in rows]

    def find_assets_by_terms(
        self,
        terms: list[str],
        *,
        media_types: tuple[MediaType, ...] = ("image", "video"),
        limit: int = 20,
    ) -> list[MediaAssetRecord]:
        """Deterministic pre-recall of assets matching canonical tags, aliases, or titles."""
        normalized_terms = [_normalize_term(t) for t in terms if _normalize_term(t)]
        if not normalized_terms:
            return self.list_assets(limit=limit)

        candidates = [
            asset
            for asset in self.list_assets(limit=300)
            if asset.media_type in media_types
        ]
        scored: list[tuple[int, MediaAssetRecord]] = []
        for asset in candidates:
            haystack_terms: set[str] = {
                _normalize_term(asset.title),
                _normalize_term(asset.description),
                _normalize_term(asset.role),
            }
            for tag in asset.tags:
                haystack_terms.add(_normalize_term(tag.canonical_name))
                for alias in tag.aliases:
                    haystack_terms.add(alias.normalized_alias)

            score = 0
            for term in normalized_terms:
                if term in haystack_terms:
                    score += 3
                elif any(term in h or h in term for h in haystack_terms if h):
                    score += 1
            if score > 0:
                scored.append((score, asset))

        scored.sort(key=lambda pair: (pair[0], pair[1].created_at), reverse=True)
        return [asset for _score, asset in scored[:limit]]

    def update_asset(
        self, asset_id: str, patch: MediaAssetUpdateRequest
    ) -> MediaAssetRecord:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM media_assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Asset '{asset_id}' not found.")

            updates: list[str] = []
            params: list[object] = []
            if patch.title is not None:
                updates.append("title = ?")
                params.append(patch.title.strip())
            if patch.description is not None:
                updates.append("description = ?")
                params.append(patch.description.strip())
            if patch.role is not None:
                updates.append("role = ?")
                params.append(patch.role)

            updates.append("updated_at = ?")
            params.append(_utc_now())
            params.append(asset_id)

            conn.execute(
                f"UPDATE media_assets SET {', '.join(updates)} WHERE asset_id = ?",
                params,
            )

            if patch.tag_ids is not None or patch.tag_names is not None:
                resolved_ids = self._resolve_or_create_tag_ids_conn(
                    conn, patch.tag_ids, patch.tag_names
                )
                conn.execute("DELETE FROM asset_tags WHERE asset_id = ?", (asset_id,))
                for tid in resolved_ids:
                    conn.execute(
                        "INSERT OR IGNORE INTO asset_tags(asset_id, tag_id) VALUES (?, ?)",
                        (asset_id, tid),
                    )

            updated = self._get_asset_conn(conn, asset_id)
            assert updated is not None
            return updated

    def delete_asset(self, asset_id: str, *, delete_file: bool = True) -> bool:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT file_path FROM media_assets WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if row is None:
                return False
            rel_path = row["file_path"]
            conn.execute("DELETE FROM media_assets WHERE asset_id = ?", (asset_id,))
        if delete_file:
            target = (self.workspace_dir / rel_path).resolve()
            if target.exists() and target.is_file():
                target.unlink(missing_ok=True)
        return True

    # ------------------------------------------------------------------
    # MV Scripts & Shot Prompts
    # ------------------------------------------------------------------

    def _row_to_shot_prompt(self, row: sqlite3.Row) -> ShotPromptRecord:
        return ShotPromptRecord(
            shot_prompt_id=row["shot_prompt_id"],
            script_id=row["script_id"],
            track_id=row["track_id"],
            shot_id=row["shot_id"],
            shot_index=row["shot_index"],
            shot_mode=row["shot_mode"],
            performance_focus=row["performance_focus"],
            performance_action=row["performance_action"],
            camera_direction=row["camera_direction"],
            lighting_mood=row["lighting_mood"],
            image_prompt_first=row["image_prompt_first"],
            image_prompt_last=row["image_prompt_last"],
            studio_ir=json.loads(row["studio_ir_json"] or "{}"),
            video_prompt_compiled=row["video_prompt_compiled"],
            matched_assets=json.loads(row["matched_assets_json"] or "[]"),
            selected_first_frame_asset_id=row["selected_first_frame_asset_id"],
            selected_last_frame_asset_id=row["selected_last_frame_asset_id"],
            selected_video_asset_id=row["selected_video_asset_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_script(
        self, row: sqlite3.Row, shots: list[ShotPromptRecord]
    ) -> MvScriptRecord:
        return MvScriptRecord(
            script_id=row["script_id"],
            track_id=row["track_id"],
            mv_category=row["mv_category"],
            performance_subtype=row["performance_subtype"],
            creative_brief=row["creative_brief"],
            visual_bible=json.loads(row["visual_bible_json"] or "{}"),
            script_summary=json.loads(row["script_json"] or "{}"),
            llm_model=row["llm_model"],
            shots=shots,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def save_mv_script(
        self,
        *,
        track_id: str,
        mv_category: MvCategory,
        performance_subtype: PerformanceSubtype | None,
        creative_brief: str,
        visual_bible: dict[str, object],
        script_summary: dict[str, object],
        llm_model: str,
        shot_drafts: list[dict[str, object]],
    ) -> MvScriptRecord:
        """Persist a newly generated MV script and its shot prompts."""
        script_id = f"script_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO mv_scripts(
                    script_id, track_id, mv_category, performance_subtype,
                    creative_brief, visual_bible_json, script_json,
                    llm_model, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    script_id,
                    track_id,
                    mv_category,
                    performance_subtype,
                    creative_brief,
                    json.dumps(visual_bible, ensure_ascii=False),
                    json.dumps(script_summary, ensure_ascii=False),
                    llm_model,
                    now,
                    now,
                ),
            )

            for draft in shot_drafts:
                sp_id = f"sp_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    """
                    INSERT INTO shot_prompts(
                        shot_prompt_id, script_id, track_id, shot_id, shot_index,
                        shot_mode, performance_focus, performance_action,
                        camera_direction, lighting_mood,
                        image_prompt_first, image_prompt_last,
                        studio_ir_json, video_prompt_compiled, matched_assets_json,
                        selected_first_frame_asset_id, selected_last_frame_asset_id,
                        selected_video_asset_id, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sp_id,
                        script_id,
                        track_id,
                        str(draft["shot_id"]),
                        int(str(draft["shot_index"])),
                        str(draft["shot_mode"]),
                        str(draft.get("performance_focus", "")),
                        str(draft.get("performance_action", "")),
                        str(draft.get("camera_direction", "")),
                        str(draft.get("lighting_mood", "")),
                        str(draft.get("image_prompt_first", "")),
                        str(draft.get("image_prompt_last", "")),
                        json.dumps(draft.get("studio_ir", {}), ensure_ascii=False),
                        str(draft.get("video_prompt_compiled", "")),
                        json.dumps(draft.get("matched_assets", []), ensure_ascii=False),
                        draft.get("selected_first_frame_asset_id"),
                        draft.get("selected_last_frame_asset_id"),
                        draft.get("selected_video_asset_id"),
                        now,
                        now,
                    ),
                )

            script = self._get_mv_script_conn(conn, script_id)
            assert script is not None
            return script

    def _get_mv_script_conn(
        self, conn: sqlite3.Connection, script_id: str
    ) -> MvScriptRecord | None:
        row = conn.execute(
            "SELECT * FROM mv_scripts WHERE script_id = ?", (script_id,)
        ).fetchone()
        if row is None:
            return None
        shot_rows = conn.execute(
            "SELECT * FROM shot_prompts WHERE script_id = ? ORDER BY shot_index ASC",
            (script_id,),
        ).fetchall()
        shots = [self._row_to_shot_prompt(sr) for sr in shot_rows]
        return self._row_to_script(row, shots)

    def get_mv_script(self, script_id: str) -> MvScriptRecord | None:
        with self.db.connect() as conn:
            return self._get_mv_script_conn(conn, script_id)

    def list_mv_scripts(self, track_id: str | None = None) -> list[MvScriptRecord]:
        with self.db.connect() as conn:
            if track_id is not None:
                rows = conn.execute(
                    "SELECT * FROM mv_scripts WHERE track_id = ? ORDER BY created_at DESC",
                    (track_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM mv_scripts ORDER BY created_at DESC"
                ).fetchall()
            results: list[MvScriptRecord] = []
            for row in rows:
                shot_rows = conn.execute(
                    "SELECT * FROM shot_prompts WHERE script_id = ? ORDER BY shot_index ASC",
                    (row["script_id"],),
                ).fetchall()
                results.append(
                    self._row_to_script(row, [self._row_to_shot_prompt(sr) for sr in shot_rows])
                )
            return results

    def get_shot_prompt(self, shot_prompt_id: str) -> ShotPromptRecord | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM shot_prompts WHERE shot_prompt_id = ?",
                (shot_prompt_id,),
            ).fetchone()
            return self._row_to_shot_prompt(row) if row is not None else None

    def update_shot_prompt(
        self, shot_prompt_id: str, patch: ShotPromptUpdateRequest
    ) -> ShotPromptRecord:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM shot_prompts WHERE shot_prompt_id = ?",
                (shot_prompt_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"ShotPrompt '{shot_prompt_id}' not found.")

            updates: list[str] = []
            params: list[object] = []
            simple_fields = (
                "shot_mode",
                "performance_focus",
                "performance_action",
                "camera_direction",
                "lighting_mood",
                "image_prompt_first",
                "image_prompt_last",
                "video_prompt_compiled",
                "selected_first_frame_asset_id",
                "selected_last_frame_asset_id",
                "selected_video_asset_id",
            )
            for field in simple_fields:
                value = getattr(patch, field)
                if value is not None:
                    updates.append(f"{field} = ?")
                    params.append(value)
            if patch.studio_ir is not None:
                updates.append("studio_ir_json = ?")
                params.append(json.dumps(patch.studio_ir, ensure_ascii=False))
            if patch.matched_assets is not None:
                updates.append("matched_assets_json = ?")
                params.append(json.dumps(patch.matched_assets, ensure_ascii=False))

            updates.append("updated_at = ?")
            params.append(_utc_now())
            params.append(shot_prompt_id)

            conn.execute(
                f"UPDATE shot_prompts SET {', '.join(updates)} WHERE shot_prompt_id = ?",
                params,
            )
            updated = conn.execute(
                "SELECT * FROM shot_prompts WHERE shot_prompt_id = ?",
                (shot_prompt_id,),
            ).fetchone()
            assert updated is not None
            return self._row_to_shot_prompt(updated)

    # ------------------------------------------------------------------
    # Generation Jobs Ledger
    # ------------------------------------------------------------------

    def _row_to_job(self, row: sqlite3.Row) -> GenerationJobRecord:
        return GenerationJobRecord(
            job_id=row["job_id"],
            job_type=row["job_type"],
            provider=row["provider"],
            model=row["model"],
            status=row["status"],
            track_id=row["track_id"],
            shot_id=row["shot_id"],
            script_id=row["script_id"],
            remote_task_id=row["remote_task_id"],
            request_payload=json.loads(row["request_payload_json"] or "{}"),
            response_payload=json.loads(row["response_payload_json"] or "{}"),
            output_asset_id=row["output_asset_id"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )

    def create_job(
        self,
        *,
        job_type: JobType,
        provider: str,
        model: str,
        status: JobStatus = "pending",
        track_id: str | None = None,
        shot_id: str | None = None,
        script_id: str | None = None,
        remote_task_id: str | None = None,
        request_payload: dict[str, object] | None = None,
    ) -> GenerationJobRecord:
        job_id = f"job_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        sanitized_req = sanitize_payload_for_storage(request_payload or {})
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO generation_jobs(
                    job_id, job_type, provider, model, status,
                    track_id, shot_id, script_id, remote_task_id,
                    request_payload_json, response_payload_json,
                    output_asset_id, error_message,
                    created_at, updated_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}', NULL, NULL, ?, ?, NULL)
                """,
                (
                    job_id,
                    job_type,
                    provider,
                    model,
                    status,
                    track_id,
                    shot_id,
                    script_id,
                    remote_task_id,
                    json.dumps(sanitized_req, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            row = conn.execute(
                "SELECT * FROM generation_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            assert row is not None
            return self._row_to_job(row)

    def update_job(
        self,
        job_id: str,
        *,
        status: JobStatus | None = None,
        remote_task_id: str | None = None,
        response_payload: dict[str, object] | None = None,
        output_asset_id: str | None = None,
        error_message: str | None = None,
        mark_completed: bool = False,
    ) -> GenerationJobRecord:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM generation_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Job '{job_id}' not found.")

            now = _utc_now()
            updates: list[str] = ["updated_at = ?"]
            params: list[object] = [now]

            if status is not None:
                updates.append("status = ?")
                params.append(status)
            if remote_task_id is not None:
                updates.append("remote_task_id = ?")
                params.append(remote_task_id)
            if response_payload is not None:
                sanitized_resp = sanitize_payload_for_storage(response_payload)
                updates.append("response_payload_json = ?")
                params.append(json.dumps(sanitized_resp, ensure_ascii=False))
            if output_asset_id is not None:
                updates.append("output_asset_id = ?")
                params.append(output_asset_id)
            if error_message is not None:
                updates.append("error_message = ?")
                params.append(error_message)
            if mark_completed or status in ("completed", "failed"):
                updates.append("completed_at = ?")
                params.append(now)

            params.append(job_id)
            conn.execute(
                f"UPDATE generation_jobs SET {', '.join(updates)} WHERE job_id = ?",
                params,
            )
            updated = conn.execute(
                "SELECT * FROM generation_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            assert updated is not None
            return self._row_to_job(updated)

    def get_job(self, job_id: str) -> GenerationJobRecord | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM generation_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()
            return self._row_to_job(row) if row is not None else None

    def list_jobs(
        self,
        *,
        track_id: str | None = None,
        job_type: JobType | None = None,
        status: JobStatus | None = None,
        limit: int = 100,
    ) -> list[GenerationJobRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if track_id is not None:
            clauses.append("track_id = ?")
            params.append(track_id)
        if job_type is not None:
            clauses.append("job_type = ?")
            params.append(job_type)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM generation_jobs {where_sql} ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 500)))
        with self.db.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_job(r) for r in rows]

    # ------------------------------------------------------------------
    # Batch Task Queues
    # ------------------------------------------------------------------

    def _row_to_batch_item(self, row: sqlite3.Row) -> BatchQueueItemRecord:
        try:
            deps_raw = json.loads(row["depends_on_json"] or "[]")
        except ValueError:
            deps_raw = []
        deps = [str(x) for x in deps_raw] if isinstance(deps_raw, list) else []
        return BatchQueueItemRecord(
            item_id=row["item_id"],
            queue_id=row["queue_id"],
            position=int(row["position"]),
            shot_prompt_id=row["shot_prompt_id"],
            shot_id=row["shot_id"],
            shot_index=int(row["shot_index"]),
            task_kind=row["task_kind"],
            depends_on_item_ids=deps,
            status=row["status"],
            job_id=row["job_id"],
            output_asset_id=row["output_asset_id"],
            error_message=row["error_message"],
            attempts=int(row["attempts"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
        )

    def _build_batch_queue_record(
        self, row: sqlite3.Row, item_rows: list[sqlite3.Row]
    ) -> BatchQueueRecord:
        items = [self._row_to_batch_item(r) for r in item_rows]
        pending_count = sum(
            1 for item in items if item.status in ("queued", "waiting_dependency")
        )
        running_count = sum(1 for item in items if item.status in ("running", "polling"))
        completed_count = sum(1 for item in items if item.status == "completed")
        failed_count = sum(1 for item in items if item.status == "failed")
        skipped_count = sum(1 for item in items if item.status == "skipped")
        cancelled_count = sum(1 for item in items if item.status == "cancelled")

        row_keys = set(row.keys())
        return BatchQueueRecord(
            queue_id=row["queue_id"],
            script_id=row["script_id"],
            track_id=row["track_id"],
            scope=row["scope"],
            video_engine=row["video_engine"],
            resolution=row["resolution"],
            aspect_ratio=row["aspect_ratio"],
            auto_slice_track_audio=bool(row["auto_slice_track_audio"]),
            auto_assemble_mv=bool(row["auto_assemble_mv"]) if "auto_assemble_mv" in row_keys else False,
            skip_existing=bool(row["skip_existing"]),
            image_concurrency=int(row["image_concurrency"]),
            video_concurrency=int(row["video_concurrency"]),
            status=row["status"],
            total_items=len(items),
            pending_count=pending_count,
            running_count=running_count,
            completed_count=completed_count,
            failed_count=failed_count,
            skipped_count=skipped_count,
            cancelled_count=cancelled_count,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            completed_at=row["completed_at"],
            items=items,
        )

    def create_batch_queue(
        self,
        *,
        script_id: str,
        track_id: str,
        scope: BatchQueueScope,
        video_engine: str,
        resolution: str,
        aspect_ratio: str,
        auto_slice_track_audio: bool,
        auto_assemble_mv: bool = False,
        skip_existing: bool,
        image_concurrency: int,
        video_concurrency: int,
        status: BatchQueueStatus,
        item_drafts: list[dict[str, object]],
    ) -> BatchQueueRecord:
        queue_id = f"queue_{uuid.uuid4().hex[:12]}"
        now = _utc_now()
        completed_at = (
            now if status in ("completed", "completed_with_errors", "cancelled") else None
        )

        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO batch_queues(
                    queue_id, script_id, track_id, scope, video_engine,
                    resolution, aspect_ratio, auto_slice_track_audio,
                    auto_assemble_mv, skip_existing, image_concurrency,
                    video_concurrency, status, created_at, updated_at, completed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    queue_id,
                    script_id,
                    track_id,
                    scope,
                    video_engine,
                    resolution,
                    aspect_ratio,
                    1 if auto_slice_track_audio else 0,
                    1 if auto_assemble_mv else 0,
                    1 if skip_existing else 0,
                    image_concurrency,
                    video_concurrency,
                    status,
                    now,
                    now,
                    completed_at,
                ),
            )

            for idx, draft in enumerate(item_drafts):
                item_id = str(draft.get("item_id") or f"qitem_{uuid.uuid4().hex[:12]}")
                item_status = str(draft.get("status") or "queued")
                deps_raw = draft.get("depends_on_item_ids")
                deps_list = (
                    [str(x) for x in deps_raw] if isinstance(deps_raw, list) else []
                )
                item_completed_at = (
                    now
                    if item_status in ("completed", "failed", "skipped", "cancelled")
                    else None
                )
                conn.execute(
                    """
                    INSERT INTO batch_queue_items(
                        item_id, queue_id, position, shot_prompt_id, shot_id,
                        shot_index, task_kind, depends_on_json, status,
                        job_id, output_asset_id, error_message, attempts,
                        created_at, updated_at, completed_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item_id,
                        queue_id,
                        int(str(draft.get("position", idx))),
                        str(draft["shot_prompt_id"]),
                        str(draft["shot_id"]),
                        int(str(draft["shot_index"])),
                        str(draft["task_kind"]),
                        json.dumps(deps_list),
                        item_status,
                        draft.get("job_id"),
                        draft.get("output_asset_id"),
                        draft.get("error_message"),
                        0,
                        now,
                        now,
                        item_completed_at,
                    ),
                )

            q_row = conn.execute(
                "SELECT * FROM batch_queues WHERE queue_id = ?", (queue_id,)
            ).fetchone()
            item_rows = conn.execute(
                "SELECT * FROM batch_queue_items WHERE queue_id = ? ORDER BY position ASC",
                (queue_id,),
            ).fetchall()
            assert q_row is not None
            return self._build_batch_queue_record(q_row, item_rows)

    def get_batch_queue(self, queue_id: str) -> BatchQueueRecord | None:
        with self.db.connect() as conn:
            q_row = conn.execute(
                "SELECT * FROM batch_queues WHERE queue_id = ?", (queue_id,)
            ).fetchone()
            if q_row is None:
                return None
            item_rows = conn.execute(
                "SELECT * FROM batch_queue_items WHERE queue_id = ? ORDER BY position ASC",
                (queue_id,),
            ).fetchall()
            return self._build_batch_queue_record(q_row, item_rows)

    def list_batch_queues(
        self,
        *,
        track_id: str | None = None,
        script_id: str | None = None,
        status: BatchQueueStatus | None = None,
        limit: int = 30,
    ) -> list[BatchQueueRecord]:
        clauses: list[str] = []
        params: list[object] = []
        if track_id is not None:
            clauses.append("track_id = ?")
            params.append(track_id)
        if script_id is not None:
            clauses.append("script_id = ?")
            params.append(script_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM batch_queues {where_sql} ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))

        with self.db.connect() as conn:
            q_rows = conn.execute(sql, params).fetchall()
            if not q_rows:
                return []
            queue_ids = [str(r["queue_id"]) for r in q_rows]
            placeholders = ",".join("?" for _ in queue_ids)
            item_rows = conn.execute(
                f"SELECT * FROM batch_queue_items WHERE queue_id IN ({placeholders}) "
                f"ORDER BY position ASC",
                queue_ids,
            ).fetchall()
            grouped: dict[str, list[sqlite3.Row]] = {qid: [] for qid in queue_ids}
            for item_row in item_rows:
                grouped[str(item_row["queue_id"])].append(item_row)
            return [
                self._build_batch_queue_record(q_row, grouped.get(str(q_row["queue_id"]), []))
                for q_row in q_rows
            ]

    def update_batch_queue_status(
        self,
        queue_id: str,
        status: BatchQueueStatus,
        *,
        mark_completed: bool = False,
    ) -> BatchQueueRecord:
        with self.db.connect() as conn:
            existing = conn.execute(
                "SELECT queue_id FROM batch_queues WHERE queue_id = ?", (queue_id,)
            ).fetchone()
            if existing is None:
                raise KeyError(f"BatchQueue '{queue_id}' not found.")
            now = _utc_now()
            completed_at = (
                now
                if (mark_completed or status in ("completed", "completed_with_errors", "cancelled"))
                else None
            )
            conn.execute(
                "UPDATE batch_queues SET status = ?, updated_at = ?, completed_at = ? WHERE queue_id = ?",
                (status, now, completed_at, queue_id),
            )
            q_row = conn.execute(
                "SELECT * FROM batch_queues WHERE queue_id = ?", (queue_id,)
            ).fetchone()
            item_rows = conn.execute(
                "SELECT * FROM batch_queue_items WHERE queue_id = ? ORDER BY position ASC",
                (queue_id,),
            ).fetchall()
            assert q_row is not None
            return self._build_batch_queue_record(q_row, item_rows)

    def update_batch_queue_item(
        self,
        item_id: str,
        *,
        status: BatchTaskStatus | None = None,
        job_id: str | None = None,
        output_asset_id: str | None = None,
        error_message: str | None = None,
        clear_error: bool = False,
        increment_attempts: bool = False,
        mark_completed: bool = False,
    ) -> BatchQueueItemRecord:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM batch_queue_items WHERE item_id = ?", (item_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"BatchQueueItem '{item_id}' not found.")

            now = _utc_now()
            updates: list[str] = ["updated_at = ?"]
            params: list[object] = [now]

            if status is not None:
                updates.append("status = ?")
                params.append(status)
            if job_id is not None:
                updates.append("job_id = ?")
                params.append(job_id)
            if output_asset_id is not None:
                updates.append("output_asset_id = ?")
                params.append(output_asset_id)
            if clear_error:
                updates.append("error_message = NULL")
            elif error_message is not None:
                updates.append("error_message = ?")
                params.append(error_message)
            if increment_attempts:
                updates.append("attempts = attempts + 1")
            if mark_completed or status in ("completed", "failed", "skipped", "cancelled"):
                updates.append("completed_at = ?")
                params.append(now)
            elif status in ("queued", "waiting_dependency", "running", "polling"):
                updates.append("completed_at = NULL")

            params.append(item_id)
            conn.execute(
                f"UPDATE batch_queue_items SET {', '.join(updates)} WHERE item_id = ?",
                params,
            )
            updated = conn.execute(
                "SELECT * FROM batch_queue_items WHERE item_id = ?", (item_id,)
            ).fetchone()
            assert updated is not None
            return self._row_to_batch_item(updated)

    def recover_interrupted_batch_queues(self) -> int:
        """Pause any running queues interrupted by server restart and re-queue mid-flight items."""
        now = _utc_now()
        with self.db.connect() as conn:
            running_rows = conn.execute(
                "SELECT queue_id FROM batch_queues WHERE status = 'running'"
            ).fetchall()
            if not running_rows:
                return 0
            queue_ids = [str(r["queue_id"]) for r in running_rows]
            placeholders = ",".join("?" for _ in queue_ids)
            conn.execute(
                f"UPDATE batch_queues SET status = 'paused', updated_at = ? "
                f"WHERE queue_id IN ({placeholders})",
                [now, *queue_ids],
            )
            conn.execute(
                f"UPDATE batch_queue_items SET status = 'queued', error_message = NULL, updated_at = ? "
                f"WHERE queue_id IN ({placeholders}) AND status = 'running'",
                [now, *queue_ids],
            )
            return len(queue_ids)
