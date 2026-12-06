# FEAT-07：单镜关键帧生图、参考音频切片与多引擎视频生成（Stage 6 单镜工作台）

- **功能编号**：`FEAT-07`
- **所属模块**：Stage 6 / `studio.ai.generation_service`、`studio.api.routers.ai`、`GenerationStudioPanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了 **Stage 6 单镜关键帧生图、Ref2VA 参考音频自动裁切与双引擎视频生成/轮询** 服务：
- **单镜关键帧生图（`generate_image_asset`）**：调用 `ImageProvider`（OpenAI Image 中转站）生成分镜首帧或尾帧概念图，支持绑定参考图（I2I），自动落盘为 `generated` 资产并可自动绑定为该镜头的 `selected_first_frame_asset_id` / `selected_last_frame_asset_id`。
- **Ref2VA 参考音频精准裁切（`slice_track_audio_for_shot`）**：根据 Stage 3 规划的 `[audio_slice_start_ms, audio_slice_end_ms]` 从 Stage 1 标准 CBR MP3 中无损重编码切出精确长度片段并归档为 `derived` 音频资产。
- **双引擎视频任务提交与轮询（`submit_video_generation` & `poll_video_generation`）**：支持 `minimax_h3`（第三方中转站，含 `FL2VA`/`I2VA`/`Ref2VA` 及 Fail-Fast 参数校验）与 `comfyui`（远程节点工作流）双引擎切换，自动创建 `generation_jobs` 账本记录，支持异步轮询直到视频下载落盘并绑定 `selected_video_asset_id`。

## 2. 设计背景与动机（为什么要加）

1. **低成本单镜试错闭环**：在启动全曲数十个镜头一键批量渲染前，创作者需要在工作台针对重点镜头逐一抽卡首尾帧、调整提示词或参考图，并在 `480P`/`768P` 低档位下验证动作与口型效果。
2. **自动化多模态资产组装**：手动截取音频对口型片段极易出错；由服务端直接读取 `StoryboardPlan` 中的延展切片窗自动裁切并拼接 `<Picture N>` / `<Audio N>`，可严格满足 H3 参考时长与顺序约束。
3. **支持云端中转与本地算力灵活切换**：同一套单镜工作台与任务账本无缝兼容 `minimax_h3` 与 `comfyui` 两种视频引擎。

## 3. 具体实现方案（具体是怎么实现的）

1. **关键帧生图编排（`src/studio/ai/generation_service.py`）**：
   - `generate_image_asset` 解析 `reference_asset_ids` 校验图片类型，创建 `generation_jobs` 记录，调用 `image_provider.generate_image` 获取图片字节，存入 `MediaAssetRecord`，并在 `slot` 为 `first_frame`/`last_frame` 且 `bind_to_shot=True` 时更新 `shot_prompts`。
2. **参考音频自动切片**：
   - `slice_track_audio_for_shot` 使用 `ffmpeg -ss ... -t ... -acodec libmp3lame -b:a 192k`（`shell=False`）裁切出 `reference_audio` 衍生资产。
3. **视频生成与轮询落盘**：
   - `_lookup_shot_audio_window` 从 `<track_id>.storyboard.json` 检索 `audio_slice_start_ms`、`audio_slice_end_ms`、`trim_tail_frames` 等信息；若处于 `Ref2VA` 模式且启用 `auto_slice_audio`，自动裁切并追加至 `media_inputs`。
   - `submit_video_generation` 在 `minimax_h3` 引擎下先执行 `validate_video_request` 进行 Fail-Fast 拦截，随后提交远端任务并记录 `remote_task_id`；`poll_video_generation` 查询远端状态，成功时下载视频字节经 `ffprobe` 探针落盘并回填 `shot_prompts.selected_video_asset_id`。
4. **前端单镜工作台**：
   - `GenerationStudioPanel.tsx` 提供分镜选择、视频引擎切换（MiniMax H3 / ComfyUI）、分辨率与比例设置、首/尾帧生图与选图、参考音频切片开关、视频任务提交轮询及内置一键批量队列页签。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/ai/generation_service.py`](../src/studio/ai/generation_service.py)：Stage 6 单镜生图、Ref2VA 参考音频切片、双引擎视频提交与轮询落盘编排服务
- [`src/studio/ai/schemas.py`](../src/studio/ai/schemas.py)：定义 `ImageGenerateApiRequest/Response`、`VideoGenerateApiRequest/Response`、`VideoEngine` 等契约
- [`src/studio/ai/__init__.py`](../src/studio/ai/__init__.py)：导出 `generate_image_asset`、`submit_video_generation`、`poll_video_generation` 等核心函数
- [`src/studio/api/routers/ai.py`](../src/studio/api/routers/ai.py)：暴露 `/api/ai/images/generate`、`/api/ai/videos/generate`、`/api/ai/videos/jobs/{job_id}/poll` 与任务账本查询端点
- [`src/studio/api/routers/__init__.py`](../src/studio/api/routers/__init__.py)：FastAPI 子路由包初始化模块
- [`frontend/src/components/stages/GenerationStudioPanel.tsx`](../frontend/src/components/stages/GenerationStudioPanel.tsx)：Stage 6 单镜生成工作台（含生图/视频生成控制、轮询状态及批量队列宿主）
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装单镜生图、生视频、轮询及任务列表前端 API
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端生成请求/响应与 `GenerationJobRecord` 类型
- [`tests/ai/test_workflow_api.py`](../tests/ai/test_workflow_api.py)：端到端验证单镜生图、参考音频自动切片、视频提交轮询与任务账本持久化

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-07 文档，记录单镜生图、自动音频切片及双引擎视频提交轮询实现 | - |
