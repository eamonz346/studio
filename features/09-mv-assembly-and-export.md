# FEAT-09：完整 MV 合成、Clean Master 缓存与外部剪辑导出包（Stage 7）

- **功能编号**：`FEAT-09`
- **所属模块**：Stage 7 / `studio.ai.mv_assembler`、`studio.subtitles.exporters`、`MvExportPanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了流水线最终环节 **Stage 7 完整 MV 合成、音画精确同步回贴与外部 NLE 导出**：
- **合成就绪度检查（`get_mv_assembly_readiness`）**：核对分镜计划与 `shot_prompts` 中每镜选中视频资产是否齐全，统计总目标帧数、总裁剪尾帧与缺失镜次。
- **`17n+5` 精准裁尾与拼接（`build_mv_assembly_plan` & `assemble_full_mv`）**：按分镜目标 `target_frames_24fps` 使用 FFmpeg `trim=end_frame=...` 精确裁去 H3 多余尾帧（不足帧数时以 `tpad` 末帧定格补齐），统一缩放填充（Scale + Pad）至目标偶像素分辨率（`native` / `720p` / `1080p`）、固定 `24fps` 并按原曲或标准 MP3 音轨无损合流输出最终 MP4。
- **Clean Master 指纹缓存（`_compute_master_fingerprint`）**：将无字幕纯净成片按输入视频、音轨与分辨率指纹缓存（每曲最多保留 2 份）；用户仅调整字幕样式、字号、字体或透明叠层重新合成时，直接命中 Clean Master 跳过耗时视频重拼接。
- **外部工具导出一键打包（`export_mv_bundle`）**：打包输出 `.mp4`、`.ass`、`.lrc`、`.srt`、CMX3600 `.edl` 剪辑工程时间线、逐镜原始素材及 `manifest.json` 供 Premiere / DaVinci Resolve / 剪映等外部 NLE 精细精剪。

## 2. 设计背景与动机（为什么要加）

1. **闭环消除音画漂移**：所有前序阶段围绕 `24fps` 与 `17n+5` 计算的 `trim_tail_frames`，最终在 Stage 7 通过帧级裁剪落地，并彻底舍弃 AI 生成视频内置音轨，用 Stage 1 原曲或原始无损音轨回贴覆盖。
2. **字幕微调秒级出片**：用户确定成片画面后常会反复微调字幕样式、配色、字体或双语显示；若每次都重新解码缩放拼接 30 段视频耗时极长，Clean Master 缓存可将纯字幕重渲染压至秒级。
3. **兼容外部专业剪辑生态**：AIGC 平台不应锁死用户，提供标准 CMX3600 EDL、SRT/LRC 与原始分段片段 ZIP 包，方便无缝导入外部视频编辑器。

## 3. 具体实现方案（具体是怎么实现的）

1. **拼接计划与归一化滤镜（`src/studio/ai/mv_assembler.py`）**：
   - `resolve_output_dimensions` 依据源视频宽高比与预设（`native`/`720p`/`1080p`）计算偶像素尺寸（兼容横屏 16:9、竖屏 9:16、方屏 1:1）。
   - `build_clip_normalize_vf` 组装 `fps=24`、`scale`+`pad`（保持宽高比黑边填充）、`trim=end_frame=N` / `tpad=stop_mode=clone:stop_duration=...`、`setsar=1` 与 `format=yuv420p` 滤镜链。
2. **合成与缓存执行**：
   - `assemble_full_mv` 先计算 Clean Master 指纹并查询缓存目录；未命中时逐段归一化后通过 FFmpeg `concat` 无重编码快速流拼接生成 Clean Master。
   - 若开启字幕烧录（`burn_subtitles=True`），调用 `studio.subtitles.ass_compiler` 生成 `.ass` 并通过 `stage_fonts_dir` 将内置/自定义字体临时挂载给 FFmpeg `subtitles` 滤镜；若启用 `overlay_id`（透明度序列/视频叠层）或 `CustomGlyphFontRenderer` 钩子，使用 `overlay` / `blend=screen` 滤镜叠加后再与音轨（`original` 无损源音频优先回退标准 MP3，或 `preprocessed_mp3`）合流输出。
3. **NLE 导出与前端 Stage 7 面板**：
   - `src/studio/subtitles/exporters.py` 提供 `export_cmx3600_edl` 等标准格式导出；`src/studio/api/routers/ai.py` 暴露 `/api/ai/mv/readiness`、`/api/ai/mv/assemble`、`/api/ai/mv/bundle` 与 `/api/ai/mv/exports`。
   - 前端 `MvExportPanel.tsx` 展示分镜就绪度表、分辨率与音频源选择、字幕烧录/叠层选项、成片在线播放器以及 Clean Master 缓存命中提示与导出包下载入口。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/ai/mv_assembler.py`](../src/studio/ai/mv_assembler.py)：Stage 7 合成服务，负责就绪检查、帧级裁尾拼接、Clean Master 缓存、字幕/叠层合成与 ZIP 导出打包
- [`src/studio/ai/schemas.py`](../src/studio/ai/schemas.py)：定义 `MvAssembleRequest/Response`、`MvAssemblyPlan`、`MvAssemblyReadiness`、`MvBundleExportRequest` 等契约
- [`src/studio/ai/__init__.py`](../src/studio/ai/__init__.py)：导出 `assemble_full_mv`、`get_mv_assembly_readiness`、`export_mv_bundle` 等接口
- [`src/studio/subtitles/exporters.py`](../src/studio/subtitles/exporters.py)：导出 LRC、逐字 LRC、SRT 与 CMX3600 EDL 时间线文件（供成片导出包复用）
- [`src/studio/api/routers/ai.py`](../src/studio/api/routers/ai.py)：暴露 Stage 7 就绪度查询、合成、导出包及历史导出查询路由
- [`frontend/src/components/stages/MvExportPanel.tsx`](../frontend/src/components/stages/MvExportPanel.tsx)：Stage 7 成片合成设置、在线视频预览与外部工具导出包面板
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装 MV 合成、就绪检查与打包下载前端 API 方法
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端 `MvAssemblyPlan`、`MvAssembleRequest/Response` 等 TypeScript 类型
- [`tests/ai/test_mv_assembler.py`](../tests/ai/test_mv_assembler.py)：单元测试计划构建、Clean Master 缓存复用及 FFmpeg 合成集成验证
- [`tests/subtitles/test_exporters_and_ass_compiler.py`](../tests/subtitles/test_exporters_and_ass_compiler.py)：验证 CMX3600 EDL 及字幕文件导出格式准确性

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-09 文档，记录 Stage 7 帧级裁尾拼接、Clean Master 缓存与 NLE 导出实现 | - |
