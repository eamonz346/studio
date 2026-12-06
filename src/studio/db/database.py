"""Studio SQLite 数据库连接管理与版本化 Schema 迁移引擎。

核心功能与职责：
- 配置外键约束与 WAL 模式并发访问，维护 `schema_migrations` 版本表
- 幂等建表并执行版本 `1 -> 3` 增量迁移，覆盖资产、标签、剧本、任务与批量队列

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_VERSION = 3

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS media_assets (
    asset_id TEXT PRIMARY KEY,
    media_type TEXT NOT NULL CHECK(media_type IN ('image', 'video', 'audio')),
    origin TEXT NOT NULL CHECK(origin IN ('imported', 'generated', 'derived')),
    role TEXT NOT NULL DEFAULT 'general',
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL,
    mime_type TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    file_size_bytes INTEGER NOT NULL,
    width INTEGER,
    height INTEGER,
    aspect_ratio TEXT,
    duration_ms INTEGER,
    fps REAL,
    frame_count INTEGER,
    track_id TEXT,
    shot_id TEXT,
    provider TEXT,
    model TEXT,
    prompt_used TEXT,
    source_asset_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_media_assets_sha256 ON media_assets(sha256);
CREATE INDEX IF NOT EXISTS idx_media_assets_media_type ON media_assets(media_type);
CREATE INDEX IF NOT EXISTS idx_media_assets_origin ON media_assets(origin);
CREATE INDEX IF NOT EXISTS idx_media_assets_role ON media_assets(role);
CREATE INDEX IF NOT EXISTS idx_media_assets_track_id ON media_assets(track_id);
CREATE INDEX IF NOT EXISTS idx_media_assets_shot_id ON media_assets(shot_id);
CREATE INDEX IF NOT EXISTS idx_media_assets_created_at ON media_assets(created_at DESC);

CREATE TABLE IF NOT EXISTS tags (
    tag_id TEXT PRIMARY KEY,
    canonical_name TEXT NOT NULL UNIQUE,
    category TEXT NOT NULL DEFAULT 'general',
    description TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tag_aliases (
    alias_id TEXT PRIMARY KEY,
    tag_id TEXT NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
    alias_name TEXT NOT NULL,
    normalized_alias TEXT NOT NULL UNIQUE
);

CREATE INDEX IF NOT EXISTS idx_tag_aliases_tag_id ON tag_aliases(tag_id);

CREATE TABLE IF NOT EXISTS asset_tags (
    asset_id TEXT NOT NULL REFERENCES media_assets(asset_id) ON DELETE CASCADE,
    tag_id TEXT NOT NULL REFERENCES tags(tag_id) ON DELETE CASCADE,
    PRIMARY KEY (asset_id, tag_id)
);

CREATE INDEX IF NOT EXISTS idx_asset_tags_tag_id ON asset_tags(tag_id);

CREATE TABLE IF NOT EXISTS mv_scripts (
    script_id TEXT PRIMARY KEY,
    track_id TEXT NOT NULL,
    mv_category TEXT NOT NULL,
    performance_subtype TEXT,
    creative_brief TEXT NOT NULL DEFAULT '',
    visual_bible_json TEXT NOT NULL DEFAULT '{}',
    script_json TEXT NOT NULL DEFAULT '{}',
    llm_model TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mv_scripts_track_id ON mv_scripts(track_id);

CREATE TABLE IF NOT EXISTS shot_prompts (
    shot_prompt_id TEXT PRIMARY KEY,
    script_id TEXT NOT NULL REFERENCES mv_scripts(script_id) ON DELETE CASCADE,
    track_id TEXT NOT NULL,
    shot_id TEXT NOT NULL,
    shot_index INTEGER NOT NULL,
    shot_mode TEXT NOT NULL,
    performance_focus TEXT NOT NULL DEFAULT '',
    performance_action TEXT NOT NULL DEFAULT '',
    camera_direction TEXT NOT NULL DEFAULT '',
    lighting_mood TEXT NOT NULL DEFAULT '',
    image_prompt_first TEXT NOT NULL DEFAULT '',
    image_prompt_last TEXT NOT NULL DEFAULT '',
    studio_ir_json TEXT NOT NULL DEFAULT '{}',
    video_prompt_compiled TEXT NOT NULL DEFAULT '',
    matched_assets_json TEXT NOT NULL DEFAULT '[]',
    selected_first_frame_asset_id TEXT,
    selected_last_frame_asset_id TEXT,
    selected_video_asset_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_shot_prompts_script_id ON shot_prompts(script_id);
CREATE INDEX IF NOT EXISTS idx_shot_prompts_track_shot ON shot_prompts(track_id, shot_id);

CREATE TABLE IF NOT EXISTS generation_jobs (
    job_id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL,
    track_id TEXT,
    shot_id TEXT,
    script_id TEXT,
    remote_task_id TEXT,
    request_payload_json TEXT NOT NULL DEFAULT '{}',
    response_payload_json TEXT NOT NULL DEFAULT '{}',
    output_asset_id TEXT,
    error_message TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_generation_jobs_track_id ON generation_jobs(track_id);
CREATE INDEX IF NOT EXISTS idx_generation_jobs_status ON generation_jobs(status);
CREATE INDEX IF NOT EXISTS idx_generation_jobs_created_at ON generation_jobs(created_at DESC);

CREATE TABLE IF NOT EXISTS batch_queues (
    queue_id TEXT PRIMARY KEY,
    script_id TEXT NOT NULL,
    track_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    video_engine TEXT NOT NULL,
    resolution TEXT NOT NULL,
    aspect_ratio TEXT NOT NULL,
    auto_slice_track_audio INTEGER NOT NULL DEFAULT 1,
    auto_assemble_mv INTEGER NOT NULL DEFAULT 0,
    skip_existing INTEGER NOT NULL DEFAULT 1,
    image_concurrency INTEGER NOT NULL DEFAULT 2,
    video_concurrency INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_batch_queues_track_id ON batch_queues(track_id);
CREATE INDEX IF NOT EXISTS idx_batch_queues_script_id ON batch_queues(script_id);
CREATE INDEX IF NOT EXISTS idx_batch_queues_created_at ON batch_queues(created_at DESC);

CREATE TABLE IF NOT EXISTS batch_queue_items (
    item_id TEXT PRIMARY KEY,
    queue_id TEXT NOT NULL REFERENCES batch_queues(queue_id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    shot_prompt_id TEXT NOT NULL,
    shot_id TEXT NOT NULL,
    shot_index INTEGER NOT NULL,
    task_kind TEXT NOT NULL,
    depends_on_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL,
    job_id TEXT,
    output_asset_id TEXT,
    error_message TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    completed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_batch_queue_items_queue_pos ON batch_queue_items(queue_id, position ASC);
"""


class StudioDatabase:
    """Thread-safe per-call SQLite connection manager with WAL mode and FK enforcement."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create tables, migrate existing columns, and record current schema version idempotently."""
        with self.connect() as conn:
            conn.executescript(_SCHEMA_SQL)
            queue_cols = {
                str(row["name"])
                for row in conn.execute("PRAGMA table_info(batch_queues)").fetchall()
            }
            if "auto_assemble_mv" not in queue_cols:
                conn.execute(
                    "ALTER TABLE batch_queues ADD COLUMN auto_assemble_mv INTEGER NOT NULL DEFAULT 0"
                )
            existing = conn.execute(
                "SELECT version FROM schema_migrations WHERE version = ?",
                (SCHEMA_VERSION,),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "INSERT INTO schema_migrations(version, applied_at) "
                    "VALUES (?, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))",
                    (SCHEMA_VERSION,),
                )
