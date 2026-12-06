# 音乐 MV AIGC 制作系统 — 规范、约束、架构与设计思路

> 本文档为 `e:\studio` 仓库的核心架构与规范基线，配套强制代理规则见 [AGENTS.md](../AGENTS.md)。

---

## 1. 项目定位与全链路核心思路

本项目旨在构建一套专用于 **音乐 MV（Music Video）制作** 的低成本、高复用、音画精确同步的 AIGC 制作系统，整体围绕“**音频驱动分镜、资产标签复用、结构化 IR 编译、低成本生成 + 本地后处理增强**”五项核心思路展开：

```text
[1] 歌曲输入 (.mp3 / .wav / .flac + 可选歌词 LRC/SRT/TXT)
       │
       ▼
[2] 音频预处理与时间戳提取流水线 (Audio Pipeline — 第一步核心建设)
       │  Stage 1: 规则准入检查（不合规打回）-> 统一转 CBR MP3
       │  Stage 2: 开源模型提取节拍/重拍/乐段/能量/词句级中文歌词时间戳 -> AudioTimeline
       │  Stage 3: MiniMax H3 17n+5 帧网格动态规划 -> StoryboardPlan
       ▼
[3] 本地资产库 + LLM 上下文预处理器 (Asset Registry + LLM Context Preprocessor)
       │  允许调用 LLM：从分镜文案识别角色/场景/风格，匹配同义词标签，自动绑定参考图与参考音频切片
       ▼
[4] 双模型第三方中转生成层 (Pluggable Providers)
       ├─▶ 第三方 OpenAI Image 中转：生成角色定妆照、场景概念图、分镜首尾关键帧 (I2I / T2I)
       └─▶ 第三方 MiniMax H3 中转：FL2VA (首尾帧) 或 Ref2VA (全参考+对口型音频切片) 生成低清草稿/成片
       │
       ▼
[5] 外部后处理与 MV 合成流水线 (Post-Processing & Assembly)
          低清超分 (480P/768P -> 1080P/4K) + 24fps 插帧 + 抠图/动效歌词字幕 + 按帧裁尾与原曲回贴剪辑
```

### 成本与质量平衡策略

1. **生图用第三方 OpenAI Image 中转**：综合画面质量、语义遵循度与单张成本，采用支持 OpenAI Images 协议的第三方中转站生成高一致性分镜关键帧与角色/场景资产（早期 `MiniMax-H3-Image` 参数笔记已归档，不再作为默认主力）。
2. **生视频用第三方 MiniMax H3 中转**：利用 MiniMax H3 支持 4–15s 长片段、原生支持 `FL2VA` 首尾帧与 `Ref2VA` 多模态全参考（图+视频+音频）的能力，通过**低分辨率生成（如 `480P` / `768P`）+ 外部超分/插帧**大幅压低单支 MV 的试错与生成费用。
3. **预处理阶段允许调用 LLM**：参考图标签同义词识别、语义匹配、以及将分镜意图编译为符合 H3 规范的结构化 Prompt（替代闭源 `H3-Context-IR`），均可在预处理阶段调用 LLM 完成，同时支持人工在前端时间轴上预览确认后再发起付费生图/生视频。

---

## 2. 专项设计：音频三阶段流水线（预处理 → 时间戳提取 → `17n+5` 分镜规划）

由于本项目服务于**音乐 MV**，且未来生产环境部署于 **Linux 服务器**、曲目以 **中文歌曲（通常带有歌词文本）** 为主，音频处理必须拆分为职责清晰、可独立运行与校验的三个解耦阶段：**Stage 1 音频预处理与准入校验** → **Stage 2 开源模型时间戳提取** → **Stage 3 MiniMax H3 `17n + 5` 帧网格分镜规划**。

### 2.1 Stage 1：音频预处理（准入检查 + 统一转 CBR MP3）

预处理与时间戳提取严格解耦，基于 `ffprobe` / `ffmpeg` 执行（零 GPU 依赖，毫秒级响应）。不满足 `REJECT` 规则的输入直接结构化打回给用户，拒绝进入后续昂贵流程：

| 检查维度 | 规则条件 | 处理策略 | 说明 |
|---|---|---|---|
| **文件与音轨** | 文件不存在 / 0 字节 / 无法解码 / 无音频流 | **打回 (`REJECT`)** | 无法读取音频 |
| **视频容器误传** | 含真实视频流（排除 MP3/FLAC 专辑封面图 `attached_pic=1`） | **打回 (`REJECT`)** | 默认仅收音频文件 |
| **文件体积** | `> 150 MB` | **打回 (`REJECT`)** | 防止异常大文件 |
| **时长边界** | `< 4,000 ms` 或 `> 600,000 ms`（10 分钟） | **打回 (`REJECT`)** | 短于 H3 4s 下限或超成本上限 |
| **采样率与声道** | 采样率 `< 16,000 Hz` 或 声道数 `<= 0` | **打回 (`REJECT`)** | 高频缺失严重，对齐失效 |
| **低采样率提示** | `16,000 Hz ~ 44,099 Hz` | **警告 (`WARN`)** | 提示建议提供 `≥ 44.1 kHz` 音源 |
| **有损码率过低** | 有损编码且码率 `< 64 kbps` | **打回 (`REJECT`)** | 压缩失真严重 |
| **静音 / 死轨** | 整体响度 `< -55 LUFS`、峰值 `< -45 dBFS` 或 静音占比 `> 85%` | **打回 (`REJECT`)** | 空音轨/极微弱音轨 |
| **削波爆音** | True Peak `> +1.0 dBTP` | **警告 (`WARN`)** | 提示存在爆音，可能影响人声分离 |

- **标准化输出规格**：全部合规音频统一转为 **`44,100 Hz` / 双声道立体声 / `192 kbps CBR MP3`**（禁止 VBR，防止 seek 漂移；保留原始动态范围不做激进 `loudnorm`，以保留主/副歌能量差）。
- **单源时间基准原则**：步骤二提取时间戳、前端试听、H3 `Ref2VA` 参考音频切片以及帧号校准，全部以步骤一产出的标准 CBR MP3 为唯一时间基准，消除 LAME Encoder Delay（约 26ms）带来的累计偏移。

### 2.2 Stage 2：时间戳提取（Linux 优先 + 中文有歌词开源方案）

消费 Stage 1 产出的标准 MP3 与可选歌词文件（`.lrc` / `.srt` / 纯文本 `.txt`），在 Linux（Python `3.11`/`3.12` + CUDA）上按阶段串行调度开源模型（支持按显存阶段释放 cache，8 GB VRAM 可平稳运行），同时提供纯 NumPy/SciPy + FFmpeg 的跨平台离线基线作为开发/单测与兜底路径：

1. **人声/伴奏分离（必选前置）**：
   - 首选 **`python-audio-separator` + Mel-Band RoFormer**（中文人声分离干净度 SOTA，Windows/Linux 均无需复杂 C++ 编译）；可选 **`Demucs` (`htdemucs`)** 辅助提取 `drums` 轨做强卡点分析。
2. **节拍、小节首拍与宏观乐段**：
   - **节拍/重拍**：首选 **`Beat This!`**（`CPJKU/beat_this`，纯 PyTorch，摆脱旧版 `madmom`/`natten` 编译地狱），输出 Beat 与 Downbeat 序列并反推 BPM；配合 **`librosa`** 计算 50ms RMS 能量曲线与 Drop 峰值点。
   - **宏观乐段（MSA）**：首选 **`SongFormer`**（`ASLP-lab/SongFormer`），训练语料包含大量中文流行音乐，负责切分 `intro` / `verse` / `chorus` / `bridge` / `outro`。
3. **中文歌声歌词对齐（两级渐进策略）**：
   - **有歌词文本（主流场景）**：
     - **第一级（整曲全自动对齐）**：优先用 **`ctc-forced-aligner`**（Meta MMS，整曲长音频不易 OOM）或按 `.lrc`/静音分块后的 **`Qwen3-ForcedAligner-0.6B`**（单段上限 ≤ 175~180s，原生中英混唱字/词级时间戳）。
     - **第二级（可选精修）**：将逐句切出的音频与词文本送入 **`SOFA` / `SingAlign` (`HubertFA`)**，专治中文抒情歌长拖音、颤音与气口边界。
   - **无歌词文本（兜底）**：使用 **`FunASR`（中文主力）** 或 **`stable-ts` + `faster-whisper`** 自动转写并稳定词级时间戳。

### 2.3 Stage 3：MiniMax H3 `17n + 5` 帧网格与动态规划分镜（核心协同算法）

MiniMax H3 固定 **`24 fps`** 输出，且其视频 VAE 要求总帧数严格落在 **`17n + 5`** 网格上（经早期样片 `video_470304878101095.mp4` `ffprobe` 实测确认：`124` 帧 = `5.166667s`）。请求秒数 $D \in [4, 15]$ 时，服务端/推理端将理论帧数 $24D$ 对齐到合法帧数：

$$n(D) = \left\lceil \frac{24D - 5}{17} \right\rceil, \quad F_{\text{actual}}(D) = 17 \cdot n(D) + 5, \quad T_{\text{actual}}(D) = \frac{F_{\text{actual}}(D)}{24}$$

| 请求 `D` | 理论帧 (`24D`) | 向上取整 `n` | 实际输出帧 (`17n+5`) | 实际时长 | 余帧 (`ceil`) |
|---:|---:|---:|---:|---:|---:|
| `4s` | 96 | 6 | `107` | `4.458s (4458ms)` | `+11 帧` |
| `5s` | 120 | 7 | `124` | `5.167s (5167ms)` | `+4 帧` |
| `6s` | 144 | 9 | `158` | `6.583s (6583ms)` | `+14 帧` |
| `7s` | 168 | 10 | `175` | `7.292s (7292ms)` | `+7 帧` |
| **`8s`** | **192** | **11** | **`192`** | **`8.000s (8000ms)`** | **`0 帧`（唯一零余帧整数秒）** |
| `9s` | 216 | 13 | `226` | `9.417s (9417ms)` | `+10 帧` |
| `10s` | 240 | 14 | `243` | `10.125s (10125ms)` | `+3 帧` |
| `11s` | 264 | 16 | `277` | `11.542s (11542ms)` | `+13 帧` |
| `12s` | 288 | 17 | `294` | `12.250s (12250ms)` | `+6 帧` |
| `13s` | 312 | 19 | `328` | `13.667s (13667ms)` | `+16 帧` |
| `14s` | 336 | 20 | `345` | `14.375s (14375ms)` | `+9 帧` |
| `15s` | 360 | 21 | `362` | `15.083s (15083ms)` | `+2 帧` |

- **动态规划（DP）分镜切分策略**：
  1. **以音乐结构为第一性原理**：候选切点来自乐段边界、歌词句起止点与 Downbeat/Beat 网格（绝不切断正在演唱的歌词，短句 `< 4s` 向后合并，长段 `> 15s` 在停顿/小节重拍拆分）。
  2. **帧差最小化与浪费惩罚**：每一段目标帧数采用两端点累计帧差计算 `target_frames = round(end_ms * 24 / 1000) - round(start_ms * 24 / 1000)`，从上表选中最小的合法 `D` 使 `F_actual(D) >= target_frames`，并将多余尾部帧 `trim_tail_frames = F_actual(D) - target_frames` 纳入 DP 代价函数。
  3. **模式联动红线**：
     - **`Ref2VA`（对口型/演唱镜头）**：允许存在尾帧余量，但裁剪给 H3 的参考音频切片长度必须向后延展覆盖到 `h3_actual_duration_ms`（到达歌曲末尾则钳位到 EOF），最终合成时按 `trim_tail_frames` 精准裁掉尾帧。
     - **`FL2VA`（首尾帧过渡镜头）**：因 H3 会在第 `F_actual(D)` 帧精准收敛到 `last_frame`，禁止出现大段尾帧裁剪，因此仅当 `trim_tail_frames <= 2` 帧时才允许选用 `FL2VA`，否则自动降级为 `I2VA`（仅首帧）。

### 2.4 标准输出契约：`AudioTimeline` 与 `StoryboardPlan`

`AudioTimeline` 承载 Stage 2 全量解析结果，作为 Stage 3 与前端时间轴 UI 的唯一数据契约；Stage 3 输出的分镜规划核心字段如下：

```json
{
  "schema_version": "1.0",
  "track_id": "song_001",
  "rounding_mode": "ceil",
  "total_duration_ms": 214500,
  "total_target_frames_24fps": 5148,
  "shots": [
    {
      "shot_id": "shot_001",
      "index": 1,
      "music_start_ms": 15480,
      "music_end_ms": 23480,
      "target_duration_ms": 8000,
      "target_frames_24fps": 192,
      "h3_request_duration_s": 8,
      "h3_actual_frames": 192,
      "h3_actual_duration_ms": 8000,
      "trim_tail_frames": 0,
      "audio_slice_start_ms": 15480,
      "audio_slice_end_ms": 23480,
      "recommended_mode": "Ref2VA",
      "anchor_type": "downbeat_and_lyric",
      "section_label": "verse",
      "lyric_line_ids": ["line_01", "line_02"],
      "lyric_text": "夜色落进霓虹的街道 / 风吹过旧车站牌",
      "beat_offsets_ms": [0, 484, 968],
      "avg_energy": 0.54,
      "pacing_hint": "medium"
    }
  ]
}
```

---

## 3. 系统整体分层架构

```text
+------------------------------------------------------------------------------+
|  1. 交互表现层 (Frontend: React + TypeScript + MUI / Material Design 3)       |
|  - 音乐时间轴工作台（波形 / 节拍网格 / 乐段 / 词句级歌词 / 4~15s 分镜拖拽微调）   |
|  - 资产与标签库管理（角色 / 场景 / 风格图、同义词管理、引用预览）                  |
|  - 分镜生成与成片审阅（关键帧抽卡对比、H3 任务进度、低清/高清切换、成片预览）      |
|  * 红线：全部 UI 严格且仅使用 MUI 组件库，相似组件强制统一复用                     |
+--------------------------------------+---------------------------------------+
                                       │ REST / SSE
                                       ▼
+------------------------------------------------------------------------------+
|  2. 应用编排与预处理层 (Backend Core: Python >= 3.11 + FastAPI + Pydantic v2) |
|                                                                              |
|  [A] 音频解析引擎 (Audio Engine)                                              |
|      - 格式归一化 (FFmpeg) -> 人声分离 (可选) -> 节拍/乐段/能量提取             |
|      - 歌词对齐 (LRC 校准 / ASR) -> H3 17n+5 分镜规划器 -> StoryboardPlan     |
|                                                                              |
|  [B] 资产与标签中心 (Asset & Tag Registry)                                    |
|      - 本地素材仓储 (SHA256 去重、尺寸/比例/时长元数据索引)                      |
|      - 标签与同义词表（规范标签 canonical_tag + aliases + 描述）                |
|                                                                              |
|  [C] LLM 上下文与 IR 编译器 (LLM Preprocessor & Studio IR)                    |
|      - 调用 LLM 进行自然语言实体抽取与参考图同义词匹配（Dry-Run 可预览确认）       |
|      - 编译生成标准 StudioIR，按官方 H3 Skill 模板输出 Base / Ref2VA Prompt      |
|      - 自动分配 <Picture 1..9>、<Video 1..3>、<Audio 1..3> 占位符编号          |
+-----------------+--------------------------------------------+---------------+
                  │                                            │
                  ▼                                            ▼
+----------------------------------------+   +---------------------------------+
|  3. 供应商适配层 (Provider Adapters)    |   |  4. 本地账本与归档 (Ledger)      |
|  - ImageProvider: 第三方 OpenAI Image  |   |  - SQLite 任务/费用/参数追溯账本 |
|    中转站适配器（生图 / 图生图 / 关键帧） |   |  - 远端 URL 自动落盘本地归档      |
|  - VideoProvider: 第三方 MiniMax H3    |   |  - 音频切片与中间件缓存管理      |
|    中转站适配器（FL2VA / Ref2VA / 轮询） |   +---------------------------------+
|  - LLMProvider: 预处理同义词与 IR 编译   |
+-----------------+----------------------+
                  │
                  ▼
+------------------------------------------------------------------------------+
|  5. 后处理与 MV 合成层 (Post-Processing & Assembly Pipeline)                  |
|  - 视频超分（低清 480P/768P -> 1080P/4K） & 插帧（24fps -> 60fps）             |
|  - 透明抠图与动态歌词字幕层合成（对应 H3-Image 不支持透明背景限制）               |
|  - 基于整数毫秒帧表的多段剪辑拼接 + 原始无损歌曲音频回贴（FFmpeg）               |
+------------------------------------------------------------------------------+
```

---

## 4. 技术栈、项目规范与约束总览

### 4.1 前端规范与绝对红线（详见 [AGENTS.md](../AGENTS.md)）

| 约束项 | 规范要求 |
|---|---|
| **核心技术栈** | React + TypeScript（严格模式 `strict: true`） |
| **组件库红线** | **必须使用且只能使用 MUI (Material UI)**，严禁手写原生 `<button>/<input>/<select>/<dialog>/<table>` 或自定义 CSS 控件替代组件库；相似功能控件**必须复用同一共享组件** |
| **设计语言** | 严格遵循 **Google Material Design 3 (M3)**（Theme Token、Typography、8dp Grid、Elevation、Color Roles） |
| **TypeScript 规范** | 遵循 **Google TypeScript Style Guide**（无 `any`、无 `I` 前缀接口、Named Exports、不可变数据、`UpperCamelCase`/`lowerCamelCase`/`CONSTANT_CASE`） |
| **React 规范** | 遵循 **Official Rules of React**（组件与 Hook 纯函数、顶层调用 Hook、JSX 渲染而非函数调用、`useEffect` 仅用于外部系统同步并清理、稳定 `key`） |

### 4.2 后端、模型与数据约束

| 模块 | 硬性约束 |
|---|---|
| **后端语言与部署** | Python `>= 3.11`（Linux GPU 运行时锁定 `3.11`/`3.12`），`pydantic v2` 数据契约，`ruff` 检查，**Linux 服务器优先（严禁平台强耦合）** |
| **音频时间与帧基准** | 内部全链路使用**整数毫秒 `int`**，配合 H3 **`17n+5`（24fps）** 帧网格实现拼接零漂移 |
| **生图供应商** | 第三方中转站 **OpenAI Image API**（作为默认主力）；提示词模板、尺寸与比例在适配器内归一化 |
| **生视频供应商** | 第三方中转站 **MiniMax H3 API**；所有字段映射（如 `content[]` vs 扁平化字段、`ratio` vs `aspect_ratio`）必须收口在 `MiniMaxH3Adapter` 中 |
| **H3 请求硬约束** | 单段时长 `4 ~ 15s`；`FL2VA`（0/1/2 首尾帧）与 `Ref2VA`（≤9 图、≤3 视频、≤3 音频，音视频参考 2~15s）严禁混用；发起网络请求前必须 Fail-Fast 校验 |
| **密钥与安全** | 零硬编码 Key，统一通过 `.env` / 环境变量读取；本地不长期依赖临时返回 URL，下载即落盘 |

---

## 5. 演进路线

1. **规范与调研基线**：已落盘 [AGENTS.md](../AGENTS.md)、架构设计（本文档）与 [minimax-h3-research.md](./minimax-h3-research.md)。
2. **Step 1（当前执行中）**：实现**音频三阶段核心模块**（预处理准入打回与转 CBR MP3 → 开源/离线时间戳提取 → MiniMax H3 `17n+5` 分镜规划器）与全套单元测试。
3. **Step 2**：实现本地资产库、标签同义词管理与 **LLM 预处理/Studio IR 编译器**（集成官方 H3 Prompt Skill 模板）。
4. **Step 3**：接入**第三方 OpenAI Image 中转站**与**第三方 MiniMax H3 中转站**适配器、任务账本与前端 React + MUI 音乐时间轴工作台。
5. **Step 4**：接入低清超分、插帧、动态歌词渲染与无损原曲回贴合流流水线。
