# FEAT-01：音频预处理与准入校验（Stage 1）

- **功能编号**：`FEAT-01`
- **所属模块**：Stage 1 / `studio.audio.preprocess`、`studio.api.app`、`PreprocessPanel`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了音乐 MV 流水线第一步 **Stage 1 音频预处理与准入校验** 功能：
- 接收用户上传的任意常见格式歌曲音频（`.mp3`、`.wav`、`.flac`、`.m4a` 等）及可选歌词文本（`.lrc` / `.srt` / `.txt` 或粘贴歌词）。
- 基于 `ffprobe` 与 `ffmpeg`（`ebur128` + `volumedetect` + `silencedetect`）在零 GPU 依赖下执行毫秒级声学探测与规则准入评估。
- 对不满足质量基线的输入给出结构化打回原因（`REJECT`）或提示（`WARN`）及修复建议；对合规音频统一转码输出为 **`44,100 Hz`、双声道立体声、`192 kbps CBR MP3`**。
- 提供纯函数规则评估、CLI 子命令 `studio-audio preprocess`、HTTP 接口 `POST /api/audio/preprocess` 以及前端 Stage 1 `PreprocessPanel` 交互面板。

## 2. 设计背景与动机（为什么要加）

1. **避免劣质输入浪费下游算力与生成费用**：空音轨、极短片段（`< 4s`）、严重压缩失真（`< 64 kbps`）、超长文件或误传的视频文件如果直接进入后续人声分离、对齐、大模型编剧和 MiniMax H3 视频生成，会导致失败或产生高昂无效费用。
2. **消除时间基准漂移（Single Source of Truth）**：不同音源格式（如 VBR MP3、AAC）存在 LAME Encoder Delay（约 26ms）与 seek 精度差异。在 Stage 1 统一转码为无 VBR 的标准 CBR MP3 后，Stage 2 时间戳提取、Stage 3 分镜规划、前端试听与 Stage 6 `Ref2VA` 音频切片均锁定同一份标准音频，保证音画同步零漂移。
3. **保留动态范围**：转码阶段刻意不做激进 `loudnorm` 响度拉平，以完整保留主歌与副歌之间的原生能量落差供 Stage 2 分析。

## 3. 具体实现方案（具体是怎么实现的）

1. **声学指标探测与纯函数规则引擎（`src/studio/audio/preprocess.py`）**：
   - `_run_ffprobe_json` 读取容器格式、音频流编解码器、采样率、声道数、码率与精确毫秒时长；同时识别并忽略 `attached_pic=1` 的内嵌专辑封面，仅当存在真实视频流时置 `has_video_stream=True`。
   - 运行单次 `ffmpeg -af ebur128=peak=true,volumedetect,silencedetect=noise=-48dB:d=0.5` 到 `-f null -`，由纯函数 `parse_ffmpeg_acoustic_stats` 从 stderr 解析综合响度（LUFS）、采样峰值（dBFS）、真峰值（dBTP）及静音时长占比。
   - 纯函数 `evaluate_admission(probe, policy)` 按 `AudioAdmissionPolicy` 校验空文件、文件体积上限（默认 `150 MB`）、视频容器误传、时长边界（`4,000 ms ~ 600,000 ms`）、采样率（`< 16,000 Hz` 打回，`16,000 ~ 44,099 Hz` 警告）、有损码率（`< 64 kbps` 打回）、静音/死轨（`< -55 LUFS`、`< -45 dBFS` 或静音占比 `> 85%` 打回）以及削波爆音（`> +1.0 dBTP` 警告）。
2. **标准化转码与持久化（`transcode_to_standard_mp3` & `preprocess_audio`）**：
   - 使用 `subprocess.run(argv_list, shell=False)` 调用 `ffmpeg` 转码为 `44,100 Hz` / `2ch` / `libmp3lame -b:a 192k`，计算标准 MP3 与原始文件 SHA256，生成 `PreprocessResult` 并写入 `workspace/tracks/<track_id>/<track_id>.preprocess.json`。
3. **API 与前端联动**：
   - `src/studio/api/app.py` 暴露 `POST /api/audio/preprocess`、`GET /api/tracks`、`GET /api/tracks/{track_id}`、`GET /api/tracks/{track_id}/media` 与 `GET /api/health`。
   - 前端 `PreprocessPanel.tsx` 通过 `FilePickerField` 选曲并支持上传或粘贴歌词，调用 `uploadAndPreprocessAudio` 后通过 `IssueAlertList` 与 `MetricCard` 展示准入问题与音频指标。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/audio/preprocess.py`](../src/studio/audio/preprocess.py)：Stage 1 核心实现，包含 FFprobe/FFmpeg 声学探测、纯函数准入规则评估与 CBR MP3 转码
- [`src/studio/audio/schemas.py`](../src/studio/audio/schemas.py)：定义 `AudioAdmissionPolicy`、`RawAudioProbe`、`PreprocessedAudio`、`PreprocessResult`、`ValidationIssue` 等 Pydantic v2 契约
- [`src/studio/audio/cli.py`](../src/studio/audio/cli.py)：提供独立运行的 `studio-audio preprocess` 命令行子命令入口
- [`src/studio/audio/__init__.py`](../src/studio/audio/__init__.py)：`studio.audio` 包导出入口，对外暴露 `preprocess_audio`、`evaluate_admission` 与 Stage 1 契约类型
- [`src/studio/api/app.py`](../src/studio/api/app.py)：暴露 `POST /api/audio/preprocess`、曲目状态查询与音频流媒体访问 HTTP 路由
- [`frontend/src/components/stages/PreprocessPanel.tsx`](../frontend/src/components/stages/PreprocessPanel.tsx)：Stage 1 前端操作面板，负责音频/歌词上传、准入问题展示与指标卡片呈现
- [`frontend/src/api/audioApi.ts`](../frontend/src/api/audioApi.ts)：封装 `uploadAndPreprocessAudio`、`fetchTracks`、`fetchTrackState` 等 Stage 1-3 前端请求
- [`frontend/src/types/audio.ts`](../frontend/src/types/audio.ts)：定义前端对应的 `PreprocessResult`、`ValidationIssue`、`TrackSummary` 等 TypeScript 类型
- [`tests/audio/test_preprocess.py`](../tests/audio/test_preprocess.py)：覆盖纯函数规则评估、静音/削波/码率边界及 FFmpeg 真实转码集成测试
- [`tests/audio/test_api.py`](../tests/audio/test_api.py)：验证 `/api/audio/preprocess` 与曲目工作区端到端 HTTP 流程
- [`tests/audio/test_e2e_pipeline.py`](../tests/audio/test_e2e_pipeline.py)：验证 Stage 1 -> Stage 2 -> Stage 3 完整音频流水线打通
- [`tests/audio/__init__.py`](../tests/audio/__init__.py)：音频流水线测试子包初始化

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-01 文档，完整梳理 Stage 1 声学准入规则、CBR MP3 转码与前后端测试关联 | - |
