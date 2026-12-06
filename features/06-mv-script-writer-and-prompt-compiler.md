# FEAT-06：表演类 MV 分块流式编剧、资产匹配与 Studio IR 编译器（Stage 5）

- **功能编号**：`FEAT-06`
- **所属模块**：Stage 5 / `studio.ai.script_writer`、`studio.ai.asset_matcher`、`studio.ai.h3_prompt_compiler`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了 **Stage 5 表演类 MV AI 编剧、同义词素材匹配与 Studio IR 确定性编译** 功能：
- **可扩展 4 大类 MV 分类注册表（`mv_categories`）**：定义 `performance`（表演类：唱歌/跳舞/唱跳，当前已完整实现）及 `narrative` / `scenery` / `experimental` 预留插槽。
- **两阶段分块流式编剧引擎（`script_writer`）**：
  - 第 1 阶段由 MiniMax M4 根据 `StoryboardPlan` 全曲段落弧光、歌词与素材库生成全局视觉圣经（`PerformanceVisualBible`）；
  - 第 2 阶段按每批最多 `SCRIPT_SHOT_BATCH_SIZE = 6` 镜分块并发/顺序推进生成逐镜分镜剧本、首尾帧生图提示词与结构化 `StudioIr`，并通过 SSE（Server-Sent Events）实时向前端推送推理/正文字符流、阶段切换、分块落地、重试与完成事件。
- **LLM 提示词优化与同义词资产匹配（`asset_matcher`）**：从数据库检索候选素材及其规范标签/同义词，调用 LLM 执行实体召回与逐镜优化，按 H3 上限自动分配并编号 `<Picture 1..9>`、`<Video 1..3>`、`<Audio 1..3>` 及 `<Subject N>`。
- **确定性 Studio IR 编译器（`h3_prompt_compiler`）**：将 `StudioIr` 确定性编译为符合 MiniMax H3 官方语法的 `Base`（`FL2VA`/`I2VA`）或 6 段式 `Ref2VA`（含 `<d>[Lang] ...</d>` 演唱对口型标记与主/参考保留度）文本提示词，并在超长或缺失参考时输出结构化告警。

## 2. 设计背景与动机（为什么要加）

1. **解决全曲一次生成超长 JSON 超时与前台黑盒问题（`INC-2026-12-06-002`）**：整首歌曲通常包含 20~35 个镜头，单次非流式调用大模型易触发 read timeout 且用户等待期间无任何反馈。拆分为「全局视觉圣经 + 6 镜/批分块流式 SSE + 批内思维链降档（`high -> medium`）与自动重试」后，单次请求稳定可控且前端实时可视。
2. **用确定性 IR 编译替代手工拼接 H3 复杂模板**：将“创意语义（`StudioIr`）”与“模型语法（H3 6 段式结构化占位符）”分离，既便于人工在前端编辑单个镜头的首尾帧/动作/灯光文案后重新编译，又能防止手工写错 `<Picture N>` 或 `<d>` 标签格式。

## 3. 具体实现方案（具体是怎么实现的）

1. **分类守卫（`src/studio/ai/mv_categories.py`）**：`list_mv_categories()` 与 `ensure_category_implemented()` 校验 `performance` 已启用并对未开放分类抛出明确 `NotImplementedError`。
2. **编剧与 SSE 事件流（`src/studio/ai/script_writer.py`）**：
   - `validate_script_generation_prereqs` 在建立 SSE 连接前校验分类、分镜文件及 LLM 配置就绪状态。
   - `iter_generate_performance_mv_script` 依次产出 `ScriptStreamStartedEvent`、`ScriptStreamStageEvent`、`ScriptStreamDeltaEvent`（按 24 字符或 0.08s 节流聚合）、`ScriptStreamVisualBibleEvent`、`ScriptStreamRetryEvent`、`ScriptStreamShotsBatchEvent` 与 `ScriptStreamCompletedEvent`，并在结束后整本写入 `mv_scripts` 与 `shot_prompts` 表。
3. **资产匹配与 IR 编译（`src/studio/ai/asset_matcher.py` & `h3_prompt_compiler.py`）**：
   - `normalize_and_number_bindings` 验证资产 ID 有效性，强制裁剪至 `9 图 / 3 视频 / 3 音频` 上限并生成顺序占位符。
   - `compile_h3_prompt` 针对 `FL2VA`/`I2VA` 输出 `integrated_multimodal_description` + `overall_soundscape` + `non_diegetic_music`；针对 `Ref2VA` 输出 `subject_definitions` / `overall_summary` / `integrated_multimodal_description` / `overall_soundscape` / `non_diegetic_music` / `retention_strategy`，并将参考音频占位于 `[0.0s-D.0s]` 与 `<d>` 歌词行正确嵌入。
4. **前端流式进度与编剧界面**：
   - `src/studio/api/routers/ai.py` 暴露 `POST /api/ai/scripts/generate`、`POST /api/ai/scripts/generate/stream`（SSE）、`GET/PATCH` 脚本与分镜接口及 `POST /api/ai/prompts/optimize`。
   - 前端 `ScriptPromptPanel.tsx` 与 `ScriptStreamProgress.tsx` 实时渲染 SSE 分阶段进度条、流式推理/JSON 输出面板、视觉圣经卡片与单镜文本/参考素材编辑区。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/ai/mv_categories.py`](../src/studio/ai/mv_categories.py)：4 大 MV 分类元数据注册表与实现状态校验守卫
- [`src/studio/ai/script_writer.py`](../src/studio/ai/script_writer.py)：MiniMax M4 表演类 MV 分块流式编剧引擎、重试控制与 SQLite 落盘服务
- [`src/studio/ai/asset_matcher.py`](../src/studio/ai/asset_matcher.py)：候选素材召回、LLM 提示词优化及 `<Picture/Video/Audio N>` 顺序编号归一化模块
- [`src/studio/ai/h3_prompt_compiler.py`](../src/studio/ai/h3_prompt_compiler.py)：确定性 `StudioIr` -> MiniMax H3 Base/Ref2VA 语法编译器
- [`src/studio/ai/schemas.py`](../src/studio/ai/schemas.py)：定义 `PerformanceVisualBible`、`StudioIr`、SSE 流式事件与剧本接口 Pydantic v2 模型
- [`src/studio/ai/__init__.py`](../src/studio/ai/__init__.py)：`studio.ai` 包统一导出入口
- [`src/studio/api/routers/ai.py`](../src/studio/api/routers/ai.py)：暴露 MV 分类、同步/SSE 编剧、分镜提示词更新与提示词优化端点
- [`src/studio/api/routers/__init__.py`](../src/studio/api/routers/__init__.py)：FastAPI 子路由包初始化模块
- [`frontend/src/components/stages/ScriptPromptPanel.tsx`](../frontend/src/components/stages/ScriptPromptPanel.tsx)：Stage 5 编剧配置、视觉圣经展示与逐镜提示词编辑面板
- [`frontend/src/components/stages/ScriptStreamProgress.tsx`](../frontend/src/components/stages/ScriptStreamProgress.tsx)：Stage 5 SSE 流式编剧实时阶段进度与字符流查看组件
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装 `generatePerformanceScriptStream` SSE 消费与提示词编辑优化接口
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端 `MvScriptRecord`、`ShotPromptRecord`、`ScriptStreamEvent` 等类型
- [`tests/ai/test_h3_prompt_compiler.py`](../tests/ai/test_h3_prompt_compiler.py)：测试 MV 分类注册表及 `Base`/`Ref2VA` Studio IR 编译语法与告警
- [`tests/ai/test_script_writer_batching.py`](../tests/ai/test_script_writer_batching.py)：测试长分镜分块编剧、SSE 事件顺序、批内重试与落盘一致性
- [`tests/ai/test_workflow_api.py`](../tests/ai/test_workflow_api.py)：端到端 API 测试编剧、提示词优化与下游生成衔接

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-06 文档，记录分块流式编剧、同义词素材匹配与 Studio IR 编译实现 | `INC-2026-12-06-002` |
