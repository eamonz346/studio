# FEAT-04：本地素材标签库、同义词检索与 SQLite 账本（Stage 4）

- **功能编号**：`FEAT-04`
- **所属模块**：Stage 4 / `studio.db`、`studio.api.routers.assets`、`AssetLibraryPanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了本地素材资产仓储、语义标签与同义词体系以及全流程持久化账本：
- **本地素材导入与自动探针**：支持导入图片、视频与音频资产，自动计算 SHA256（导入素材同指纹去重）、探测宽高/比例/时长/FPS/总帧数元数据并落盘至工作区目录。
- **规范标签（Canonical Tag）与同义词（Alias）管理**：支持按角色/场景/风格/道具/动作等类别建标签并绑定多个同义词别名（归一化查重防冲突），支持按媒体类型、来源（`imported` / `generated` / `derived`）、角色、标签或同义词关键词检索素材。
- **全链路 SQLite 账本**：统一存储 `media_assets`、`tags`、`tag_aliases`、`asset_tags`、`mv_scripts`、`shot_prompts`、`generation_jobs`、`batch_queues`、`batch_queue_items` 等实体（当前 Schema Version `3`）。
- **前端 Stage 4 素材库面板**：提供素材上传打标、多维度筛选、标签及同义词维护、资产预览与删除操作。

## 2. 设计背景与动机（为什么要加）

1. **低成本复用的核心资产底座**：MV 制作需要反复复用主角定妆照、固定舞台场景、道具和服装设定；通过规范标签与同义词别名库，Stage 5 编剧与 LLM 匹配器即可将自然语言剧本中的“红裙女主 / 女主 / 主唱”统一召回到同一参考图。
2. **避免临时 URL 失效与重复资产膨胀**：所有导入与 AI 生成的图片/视频均立即下载落盘并登记入库，通过 SHA256 去重避免同一底图重复导入。
3. **可追溯的任务与参数账本**：每次生图/生视频请求参数、提示词、来源资产、分镜选中状态和批量队列进度全部结构化持久化，支持断点刷新恢复和成本审计。

## 3. 具体实现方案（具体是怎么实现的）

1. **数据库连接与版本迁移（`src/studio/db/database.py`）**：
   - `StudioDatabase` 管理 SQLite WAL/外键连接池并维护 `schema_migrations` 表，幂等执行建表及版本 `1 -> 3` 的增量迁移（含 `shot_prompts` 选中资产列及 `batch_queues`/`batch_queue_items` 表）。
2. **媒体元数据探针（`src/studio/db/media_probe.py`）**：
   - `compute_sha256`、`simplify_aspect_ratio`、`probe_image_bytes`（基于 Pillow 解析图片宽高与比例）与 `probe_av_file`（基于 `ffprobe` 提取音视频毫秒时长、分辨率、分数帧率及帧数）。
3. **仓储层（`src/studio/db/repository.py`）**：
   - `StudioRepository` 封装素材 CRUD、SHA256 去重、文件安全落盘（`save_asset_bytes`）、标签/同义词创建与冲突检测、同义词联合检索（`search_assets_by_terms`）、MV 剧本与分镜提示词读写、生成任务账本更新及批量队列项状态流转。
4. **资产路由与前端面板（`src/studio/api/routers/assets.py` & `AssetLibraryPanel.tsx`）**：
   - 暴露 `/api/assets`（列表、导入、详情、更新、删除、二进制文件流）与 `/api/tags`（标签与别名增删）。
   - `AssetLibraryPanel.tsx` 基于 MUI Card/Grid/Chip/Dialog 实现素材浏览、上传打标、筛选及同义词快捷维护。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/db/database.py`](../src/studio/db/database.py)：SQLite 连接管理器、外键/WAL 配置与版本化 Schema 迁移引擎（Schema v3）
- [`src/studio/db/media_probe.py`](../src/studio/db/media_probe.py)：媒体元数据探针（SHA256 计算、Pillow 图片尺寸识别与 FFprobe 音视频帧率时长探测）
- [`src/studio/db/repository.py`](../src/studio/db/repository.py)：核心数据仓储层，封装资产/标签/同义词检索与剧本/任务/队列持久化操作
- [`src/studio/db/schemas.py`](../src/studio/db/schemas.py)：定义所有 SQLite 实体的 Pydantic v2 数据模型与更新请求契约
- [`src/studio/db/__init__.py`](../src/studio/db/__init__.py)：`studio.db` 包导出入口
- [`src/studio/api/routers/assets.py`](../src/studio/api/routers/assets.py)：FastAPI 素材导入、文件流服务、标签与同义词管理路由
- [`src/studio/api/routers/__init__.py`](../src/studio/api/routers/__init__.py)：FastAPI 子路由包初始化模块
- [`frontend/src/components/stages/AssetLibraryPanel.tsx`](../frontend/src/components/stages/AssetLibraryPanel.tsx)：Stage 4 素材与标签库前端工作台组件
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装素材、标签、同义词及工作流相关 API 请求客户端
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端资产、标签、剧本、队列与导出等全套 TypeScript 契约
- [`tests/db/test_repository.py`](../tests/db/test_repository.py)：验证 SQLite 建表、SHA256 去重、标签同义词检索与生成任务账本
- [`tests/ai/test_workflow_api.py`](../tests/ai/test_workflow_api.py)：集成测试 `/api/assets` 导入打标与下游剧本/生成联动

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-04 文档，记录 SQLite Schema v3、媒体探针、同义词标签库与 Stage 4 前后端实现 | - |
