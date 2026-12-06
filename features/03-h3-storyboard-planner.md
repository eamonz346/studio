# FEAT-03：MiniMax H3 `17n+5` 帧网格与动态规划分镜（Stage 3）

- **功能编号**：`FEAT-03`
- **所属模块**：Stage 3 / `studio.audio.h3_grid`、`studio.audio.planner`、`StoryboardPlanPanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了面向 MiniMax H3 视频生成特性的 **Stage 3 时间帧网格数学引擎与动态规划分镜规划器**：
- **24fps 与 `17n+5` 帧网格数学库**：提供整数毫秒与 24fps 帧号双向换算、区间帧差防漂移计算、`4~15s` 请求秒数到实际输出帧数（`ceil` / `round` 模式）的精确查表与反向选档。
- **动态规划（DP）全曲切分器**：以 `AudioTimeline` 为输入，在尊重歌词完整性（不切断正在演唱的句子）和音乐节拍/乐段边界的前提下，全局寻优切分出全曲若干 `4~15s` 分镜窗口，自动决策每个分镜的推荐生成模式（`Ref2VA` / `FL2VA` / `I2VA`）、`h3_request_duration_s`、`trim_tail_frames` 与 `Ref2VA` 参考音频延展切片区间。
- **CLI、HTTP 接口与前端工作台**：提供 `studio-audio plan`、`POST /api/audio/plan` 与 `StoryboardPlanPanel` 分镜时间轴列表、节拍预览与点播试听跳转。

## 2. 设计背景与动机（为什么要加）

1. **解决 MiniMax H3 固有帧长网格导致的音画漂移**：MiniMax H3 输出固定为 `24 fps`，总帧数强制落在 `17n + 5` 网格（如 `5s -> 124 帧 (5.167s)`、仅 `8s -> 192 帧 (8.000s)` 零余帧、`15s -> 362 帧 (15.083s)`）。若直接用 `round(duration_ms / 1000)` 拼接，每段多出的 `2~16` 帧会迅速累积，导致整首歌后半段音画严重脱节。
2. **避免 `FL2VA` 首尾帧硬切变**：带 `last_frame` 的 `FL2VA` 会在视频末帧精准收敛到目标尾帧；如果尾部需要裁掉多帧，末尾画面动作将被截断。因此规划器必须识别并强制约束 `trim_tail_frames <= 2` 才允许推荐 `FL2VA`，否则自动降级为 `I2VA`。
3. **保护对口型演唱镜头音频完整性**：`Ref2VA` 需要向后覆盖完整 `h3_actual_duration_ms` 的参考音频切片，规划器需预先算出延展后的 `audio_slice_start_ms` / `audio_slice_end_ms`。

## 3. 具体实现方案（具体是怎么实现的）

1. **`17n + 5` 纯数学网格（`src/studio/audio/h3_grid.py`）**：
   - `ms_to_frames_24fps` 与 `frames_24fps_to_ms` 使用整数半舍五入避免浮点累计误差。
   - `reconcile_segment_frames(start_ms, end_ms)` 通过两端点累计帧号相减（`ms_to_frames_24fps(end_ms) - ms_to_frames_24fps(start_ms)`）确保所有分镜帧数之和严格等于整曲总帧数。
   - `compute_h3_duration_spec(duration_s, rounding_mode)` 计算 `block_n`、`actual_frames = 17 * n + 5`、`actual_duration_ms` 与余帧；`select_h3_duration_for_frames` 从 `4..15s` 中选出能覆盖目标帧数的最小合法时长。
2. **纯算法 DP 分镜切分器（`src/studio/audio/planner.py`）**：
   - `_build_candidates` 收集起止边界、乐段边界、间奏空档边界、吸附至附近节拍/重拍的歌词起止边界、气口窗与节拍网格点；通过 `_inside_active_lyric` 与 `hard_max_ms` 防护确保绝不切入正在演唱的歌词主体。
   - `plan_storyboard(timeline, config)` 使用正向动态规划搜索最佳切点序列：目标函数综合时长偏好偏离、余帧浪费惩罚（`excess_frame_penalty`）、锚点奖励（`_ANCHOR_BONUS`）、切分正在演唱歌词惩罚（`lyric_split_penalty`）及同切点并发规避。
   - 对选定窗口自动推导 `recommended_mode`（有歌词或用户启用时优先 `Ref2VA`，纯间奏且 `trim_tail_frames <= 2` 选用 `FL2VA`，其余用 `I2VA`）、`audio_slice_end_ms = min(duration_ms, music_start_ms + h3_actual_duration_ms)` 以及 `pacing_hint`（`slow` / `medium` / `fast`）。
3. **接口与前端面板**：
   - `src/studio/api/app.py` 的 `POST /api/audio/plan` 从工作区加载 `<track_id>.timeline.json`，运行 `plan_storyboard` 并落盘 `<track_id>.storyboard.json`。
   - `StoryboardPlanPanel.tsx` 展示总镜数、总目标帧数、累计裁剪尾帧数及每镜时间窗/模式/歌词/余帧明细，支持点击播放对应音乐片段。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/audio/h3_grid.py`](../src/studio/audio/h3_grid.py)：纯数学实现 24fps 帧号换算、端点帧差校准与 `17n+5` 时长查表选档
- [`src/studio/audio/planner.py`](../src/studio/audio/planner.py)：Stage 3 纯算法动态规划分镜切分器（候选锚点构建、歌词防切断、模式决策与音频切片窗计算）
- [`src/studio/audio/schemas.py`](../src/studio/audio/schemas.py)：定义 `H3DurationSpec`、`PlannerConfig`、`ShotPlanItem`、`StoryboardPlan` 等契约模型
- [`src/studio/audio/cli.py`](../src/studio/audio/cli.py)：提供 `studio-audio plan` 与 `studio-audio h3-table` 命令行工具
- [`src/studio/audio/__init__.py`](../src/studio/audio/__init__.py)：对外导出 `plan_storyboard` 与 `h3_grid` 纯函数接口
- [`src/studio/api/app.py`](../src/studio/api/app.py)：暴露 `POST /api/audio/plan` 端点并持久化分镜规划 JSON
- [`frontend/src/components/stages/StoryboardPlanPanel.tsx`](../frontend/src/components/stages/StoryboardPlanPanel.tsx)：Stage 3 前端分镜规划配置、汇总指标与分镜明细表组件
- [`frontend/src/api/audioApi.ts`](../frontend/src/api/audioApi.ts)：封装 `generateStoryboard` 接口调用
- [`frontend/src/types/audio.ts`](../frontend/src/types/audio.ts)：定义前端 `PlannerConfig`、`ShotPlanItem`、`StoryboardPlan`、`ShotMode` 类型
- [`tests/audio/test_h3_grid.py`](../tests/audio/test_h3_grid.py)：覆盖 `17n+5` 网格公式、`ceil`/`round` 查表与区间帧差守恒测试
- [`tests/audio/test_lyrics_and_planner.py`](../tests/audio/test_lyrics_and_planner.py)：覆盖 DP 分镜覆盖连续性、歌词防切断、`FL2VA` 尾帧约束与 `Ref2VA` 音频延展窗口测试
- [`tests/audio/test_api.py`](../tests/audio/test_api.py)：验证 `/api/audio/plan` 端点与持久化加载
- [`tests/audio/test_e2e_pipeline.py`](../tests/audio/test_e2e_pipeline.py)：验证 Stage 1-3 完整闭环与总帧数精确守恒
- [`tests/audio/__init__.py`](../tests/audio/__init__.py)：音频流水线测试子包初始化

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-03 文档，完整记录 `17n+5` 帧网格数学公式与 Stage 3 DP 分镜规划实现 | - |
