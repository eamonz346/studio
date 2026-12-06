# FEAT-08：DAG 依赖感知的一键批量生图/生视频队列（Stage 6 批量引擎）

- **功能编号**：`FEAT-08`
- **所属模块**：Stage 6 / `studio.ai.batch_queue`、`BatchQueuePanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了持久化、可暂停/恢复/取消、带 DAG 有向无环图依赖调度的 **Stage 6 一键批量生产队列**：
- **自动编排 DAG 队列计划（`build_batch_queue_items_plan`）**：支持三种执行范围（`images_only`、`videos_only`、`images_and_videos`），自动为每个分镜生成 `image_first`、`image_last`（仅 `FL2VA` 且有尾帧提示词）、`video`（依赖同镜首尾帧任务），并可选在末尾追加 `mv_assemble` 全片合成节点（依赖所有视频节点）。
- **断点跳过与幂等复用**：支持 `skip_existing=True` 自动跳过已存在且有效绑定的关键帧或视频资产（标记为 `skipped`），只补齐缺失镜次。
- **并发调度与状态机控制（`BatchQueueManager`）**：基于持久化 SQLite 表 `batch_queues` / `batch_queue_items` 运行后台调度线程池，支持独立配置生图并发与生视频并发、错误重试（含重试全部失败项 `retry-failed`）、暂停（`pause`）、恢复（`resume`）及取消（`cancel`）。
- **前端批量监控面板（`BatchQueuePanel`）**：支持创建批量任务、实时轮询队列整体进度与逐项状态表、错误详情展示及一键操作控制。

## 2. 设计背景与动机（为什么要加）

1. **避免多镜生产的手工逐个点击**：一支 MV 通常包含 15~35 个镜头，涉及几十张首尾帧和数十段视频；手工逐个点生图、等完再点生视频效率极低。
2. **保护依赖顺序与状态可恢复**：视频生成（尤其是 `FL2VA` / `I2VA`）必须等待同一分镜的 `image_first`/`image_last` 完成后才能启动；同时在服务重启、中转站限流或 ComfyUI 单次超时（参见 `INC-2026-12-06-003`）时，必须保留已完成资产并在修复配置后一键 `retry-failed` 继续跑完剩余项。

## 3. 具体实现方案（具体是怎么实现的）

1. **DAG 规划器（`src/studio/ai/batch_queue.py`）**：
   - `build_batch_queue_items_plan` 按 `shot_index` 排序遍历分镜，建立 `depends_on_item_ids` 依赖边：存在未跳过前置依赖的视频任务初始化为 `waiting_dependency`，无阻塞前置的初始化为 `queued`。
   - 若开启 `auto_assemble_mv=True`，在队列末尾添加 `task_kind="mv_assemble"` 节点，依赖所有非跳过或已存在的视频任务。
2. **持久化队列执行器（`BatchQueueManager`）**：
   - 内部通过 `ThreadPoolExecutor` 与信号锁控制生图与生视频并发度；每轮扫描满足所有前置依赖状态为 `succeeded`/`skipped` 的项解锁为 `queued` 并派发执行。
   - 若某前置关键帧失败或取消，自动级联阻塞/失败下游依赖项；提供 `pause_queue`、`resume_queue`、`cancel_queue` 与 `retry_failed_items`（重置失败及级联阻塞项并重新拉起调度）。
   - 服务启动时通过 `recover_interrupted_queues` 将意外中断遗留的 `running` 项恢复为可重试状态。
3. **API 与前端队列监控**：
   - `src/studio/api/routers/ai.py` 提供 `POST /api/ai/queues`、`GET /api/ai/queues`、`GET /api/ai/queues/{queue_id}` 及 `pause`/`resume`/`cancel`/`retry-failed` 动作端点。
   - 前端 `BatchQueuePanel.tsx` 集成在 Stage 6 工作台内，展示范围选择、并发参数、进度条、各分镜任务项明细及一键重试/暂停/取消控件。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/ai/batch_queue.py`](../src/studio/ai/batch_queue.py)：DAG 队列计划生成器与持久化多线程并发调度器 `BatchQueueManager`
- [`src/studio/ai/schemas.py`](../src/studio/ai/schemas.py)：定义 `BatchQueueCreateRequest`、`BatchQueueScope` 及队列状态扩展契约
- [`src/studio/ai/__init__.py`](../src/studio/ai/__init__.py)：导出 `BatchQueueManager` 与 `build_batch_queue_items_plan`
- [`src/studio/api/routers/ai.py`](../src/studio/api/routers/ai.py)：暴露批量队列创建、查询、暂停、恢复、取消与失败重试 HTTP 路由
- [`frontend/src/components/stages/BatchQueuePanel.tsx`](../frontend/src/components/stages/BatchQueuePanel.tsx)：Stage 6 一键批量生产配置、实时状态监控与控制操作面板
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装批量队列 CRUD 与生命周期控制接口调用
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端 `BatchQueueRecord`、`BatchQueueItemRecord` 与状态枚举类型
- [`tests/ai/test_batch_queue.py`](../tests/ai/test_batch_queue.py)：测试 DAG 拓扑排序、依赖阻塞与级联取消、断点跳过、暂停恢复、重试及自动合成衔接

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-08 文档，记录 DAG 批量队列规划、并发调度、生命周期控制与前端监控面板 | `INC-2026-12-06-003` |
