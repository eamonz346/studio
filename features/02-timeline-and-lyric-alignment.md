# FEAT-02：音频时间戳提取与 FireRed 歌词对齐（Stage 2）

- **功能编号**：`FEAT-02`
- **所属模块**：Stage 2 / `studio.audio.extractors`、`studio.audio.lyrics_io`、`studio.providers.lyric_aligner`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了音乐 MV 流水线 **Stage 2 音频时间戳提取与词句级歌词对齐** 功能：
- 解析 `.lrc`、`.srt` 与纯文本 `.txt` 歌词，自动识别双语歌词行（译文合并为 `translation`）、过滤制作人员名单行并保留原始行序与时间精度。
- 支持多预设提取管线（`auto`、`fast_builtin`、`linux_gpu_full`、`remote_firered`）：
  - 提取节拍（Beat）、小节首拍（Downbeat）、BPM 及 50ms RMS 能量曲线；
  - 切分宏观乐段（`intro` / `verse` / `chorus` / `bridge` / `outro`）并计算歌词间奏/前奏/尾奏空档（`GapSegment`）；
  - 集成远程 **Lyric Aligner FireRed v0.2.0** 微服务，支持人声/伴奏分轨缓存与中英混唱字/词级 Forced Alignment，同时提供 Linux 本地 ML 后端及无外部依赖的纯 NumPy/SciPy 离线基线兜底。
- 提供音频/分轨试听播放 Hook 与时间轴/歌词可视化工作台（`TimelineExtractPanel` + `AudioTransportBar`）。

## 2. 设计背景与动机（为什么要加）

1. **音乐驱动分镜的时间事实源**：Stage 3 动态规划切镜、Stage 5 表演口型歌词分配、Stage 6 `Ref2VA` 参考音频裁切以及动态字幕引擎全部依赖统一的整数毫秒级 `AudioTimeline` 事实契约。
2. **跨平台开发与 Linux GPU 生产兼容**：本地 Windows 开发与单元测试需要零 GPU 的快速确定性离线基线（`fast_builtin`），而生产环境需要远程 FireRed 微服务（`remote_firered`）或 Linux CUDA 模型栈（`Mel-Band RoFormer` / `Beat This!` / `SongFormer` / `ctc-forced-aligner`）以获得高精度人声分轨与字级对齐。
3. **节省重复人声分离开销（Mode-B 路由与缓存）**：若已有音频与歌词指纹命中缓存，或上游已完成分轨，可直接复用人声与伴奏 stem 文件而不重复调用 GPU 服务。

## 3. 具体实现方案（具体是怎么实现的）

1. **歌词解析器（`src/studio/audio/lyrics_io.py`）**：
   - `parse_lrc`、`parse_srt`、`parse_plain_lyrics`、`load_lyrics_file` 以纯函数方式处理多时间戳行、毫秒分数补齐、非演唱制作信息过滤与双语配对合并。
2. **多后端时间戳提取引擎（`src/studio/audio/extractors.py`）**：
   - 通过 `VocalSeparatorBackend`、`BeatAndEnergyBackend`、`StructureBackend`、`LyricAlignmentBackend` 四个 Protocol 解耦各子任务，并在模型阶段间调用 `_release_cuda_cache()` 释放显存。
   - 内置 `fast_builtin` 基线：利用 `decode_mono_pcm` + SciPy `butter`/`sosfilt` 频带能量包络检测鼓点与 Beat/Downbeat、计算 50ms 窗口 `EnergyCurve`、按能量/时长启发式切分 `SectionSegment`，并使用 `refine_lyric_boundaries_with_audio` 与 `distribute_word_timestamps` 将词句边界吸附至人声活跃窗口。
   - 对接 FireRed 远程客户端：支持上传音频与歌词执行 `/v1/separate` 与 `/v1/align` 任务轮询、下载人声/伴奏 stem（`vocals.wav` / `accompaniment.wav`）与 `AudioTimeline` 输出，配合 `compute_firered_cache_fingerprint` 进行指纹缓存复用，并将所有时间统一钳位为单调非降整数毫秒。
3. **FireRed 客户端（`src/studio/providers/lyric_aligner.py`）**：
   - 封装 `LyricAlignerClient`（健康检查、分轨提交、对齐提交、轮询、产物下载），实现 SSRF/URL 安全解析、可选 Bearer/X-API-Key 鉴权头、日志密钥脱敏以及原位原子文件落盘（`_atomic_write_bytes`）。
4. **API 与前端试听/时间轴界面**：
   - `src/studio/api/app.py` 提供 `POST /api/audio/extract-timeline` 与 `GET /api/tracks/{track_id}/stems/{stem}`（支持切换原曲 / 人声 / 伴奏）。
   - 前端 `useAudioPlayback.ts` 管理 HTMLAudioElement 播放/暂停/Seek 外部同步并支持 24fps 帧号格式化；`TimelineExtractPanel.tsx` 展示乐段分布、节拍统计、能量曲线、歌词列表并集成动态字幕工作台入口。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/audio/extractors.py`](../src/studio/audio/extractors.py)：Stage 2 核心提取引擎，调度人声分离、节拍/能量提取、结构分段、歌词对齐与 FireRed 模式路由
- [`src/studio/audio/lyrics_io.py`](../src/studio/audio/lyrics_io.py)：纯函数 LRC / SRT / TXT 歌词解析与双语合并模块
- [`src/studio/audio/schemas.py`](../src/studio/audio/schemas.py)：定义 `AudioTimeline`、`BeatEvent`、`SectionSegment`、`LyricLine`、`LyricWord`、`EnergyCurve`、`GapSegment` 契约
- [`src/studio/audio/cli.py`](../src/studio/audio/cli.py)：提供 `studio-audio extract` 命令行入口
- [`src/studio/audio/__init__.py`](../src/studio/audio/__init__.py)：对外导出 `extract_audio_timeline`、`load_lyrics_file` 与 Stage 2 契约
- [`src/studio/providers/lyric_aligner.py`](../src/studio/providers/lyric_aligner.py)：Lyric Aligner FireRed v0.2.0 微服务 HTTP 客户端、指纹缓存与纯解析函数
- [`src/studio/api/app.py`](../src/studio/api/app.py)：暴露 `POST /api/audio/extract-timeline` 与分轨音频流访问端点
- [`frontend/src/components/stages/TimelineExtractPanel.tsx`](../frontend/src/components/stages/TimelineExtractPanel.tsx)：Stage 2 时间戳提取控制、结果总览、歌词交互跳转与字幕子面板宿主
- [`frontend/src/hooks/useAudioPlayback.ts`](../frontend/src/hooks/useAudioPlayback.ts)：音频播放器状态同步 Hook 与毫秒/SMPTE/24fps 帧号格式化工具
- [`frontend/src/components/shared/AudioTransportBar.tsx`](../frontend/src/components/shared/AudioTransportBar.tsx)：共享音频播放控制条（播放/暂停、进度条、原曲/人声/伴奏源切换）
- [`frontend/src/api/audioApi.ts`](../frontend/src/api/audioApi.ts)：封装 `extractTimeline` 与 `getTrackStemUrl` 等前端接口调用
- [`frontend/src/types/audio.ts`](../frontend/src/types/audio.ts)：定义前端 `AudioTimeline`、`ExtractorPreset`、`AudioPreviewSource` 等类型
- [`tests/providers/test_lyric_aligner.py`](../tests/providers/test_lyric_aligner.py)：测试 FireRed 客户端协议、Mode-B 缓存路由、鉴权脱敏与词级时间戳钳位
- [`tests/audio/test_lyrics_and_planner.py`](../tests/audio/test_lyrics_and_planner.py)：测试 LRC/SRT/TXT 解析规则及 Stage 2-3 衔接
- [`tests/audio/test_api.py`](../tests/audio/test_api.py)：测试 `/api/audio/extract-timeline` 接口与 stem 访问
- [`tests/audio/test_e2e_pipeline.py`](../tests/audio/test_e2e_pipeline.py)：端到端验证预处理 -> 时间戳提取 -> 分镜规划联动
- [`tests/audio/__init__.py`](../tests/audio/__init__.py)：音频流水线测试子包初始化

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-02 文档，完整记录 Stage 2 歌词解析、离线/Linux/FireRed 提取管线与前端试听联动 | - |
