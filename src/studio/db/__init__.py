"""Studio SQLite 媒体资产、标签同义词、MV 剧本与生成任务账本持久化包。

核心功能与职责：
- 统一导出 `StudioDatabase`、`StudioRepository` 及全套资产/任务/队列数据契约

关联功能文档：
- features/04-asset-library-and-sqlite-ledger.md
"""

from studio.db.database import StudioDatabase
from studio.db.repository import StudioRepository
from studio.db.schemas import (
    AssetOrigin,
    AssetRole,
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
    TagAliasCreateRequest,
    TagAliasRecord,
    TagCategory,
    TagCreateRequest,
    TagRecord,
)

__all__ = [
    "AssetOrigin",
    "AssetRole",
    "GenerationJobRecord",
    "JobStatus",
    "JobType",
    "MediaAssetRecord",
    "MediaAssetUpdateRequest",
    "MediaType",
    "MvCategory",
    "MvScriptRecord",
    "PerformanceSubtype",
    "ShotPromptRecord",
    "ShotPromptUpdateRequest",
    "StudioDatabase",
    "StudioRepository",
    "TagAliasCreateRequest",
    "TagAliasRecord",
    "TagCategory",
    "TagCreateRequest",
    "TagRecord",
]
