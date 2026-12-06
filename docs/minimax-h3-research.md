# MiniMax H3 官方仓库调研：API 参数、Context-IR、Prompt Skill 与 Tokenizer

> 本文档结合 `MiniMax-AI/MiniMax-H3` 官方开源仓库与 MiniMax H3 V2 API 公开资料整理，作为第三方 MiniMax H3 中转站适配与音乐 MV 提示词编译的依据。

---

## 1. 官方仓库与模型家族概览

- **官方仓库**：`https://github.com/MiniMax-AI/MiniMax-H3`（33B 参数级全模态音视频联合生成模型，支持原生 32kHz 立体声音频与 24fps 视频同步生成）。
- **两大核心任务变体（Checkpoints）**：
  1. **`FL2VA`（First/Last-Frame-to-Audio-Video）**：
     - 覆盖文生视频（`T2VA`）、首帧图生视频（`I2VA`）、尾帧生成（`L2VA`）以及首尾帧插值过渡（`FL2VA`），支持 `0 / 1 / 2` 张关键帧。
     - **实测/社区特性**：视觉与音频基础生成质量通常高于纯 `Ref2VA`，适合“由第三方 OpenAI Image 生成高精首尾帧，再交由 H3 做过渡与运镜”的 MV 叙事镜头。
  2. **`Ref2VA`（Reference-to-Audio-Video）**：
     - 支持多模态全参考条件输入：**最多 9 张参考图、3 段参考视频（每段 2–15s）、3 段参考音频（每段 2–15s）**。
     - 适合保持多角色/场景一致、动作迁移、以及传入裁剪好的人声/歌曲切片（`reference_audio`）进行对口型或节拍同步表演。
- **官方权重目录结构**（本地部署或查 tokenizer 配置时参考）：
  ```text
  <TASK>/  (FL2VA/ 或 Ref2VA/)
  ├── model_index.json
  ├── processor/
  ├── tokenizer/
  ├── text_encoder/
  ├── transformer/
  ├── visual_vae/
  └── audio_vae/
  ```

---

## 2. MiniMax H3 视频生成 API 参数与约束

> **注意**：本项目生产环境将通过**第三方中转站**调用 MiniMax H3。官方 V2 接口采用 `content[]` 多模态数组结构，而部分第三方中转站会将其扁平化为 `image_url` / `last_image_url` / `reference_image_urls` / `video_urls` 等字段。所有请求必须在 `MiniMaxH3Adapter` 层统一转换与校验。

### 2.1 核心端点（官方 V2 规范）

| 用途 | 方法与路径 | 说明 |
|---|---|---|
| 创建视频生成任务 | `POST /v2/video_generation`（部分中转站为 `/v2/videos/generations`） | 异步接口，返回 `task_id` |
| 查询单个任务状态 | `GET /v2/query/video_generation/{task_id}` | 轮询 `status`（`queued` / `generating` / `completed` 或 `succeeded` / `error`），成片 URL 位于 `content.url` |
| 查询任务列表 | `GET /v2/query/video_generation` | 查询最近 7 天任务记录 |
| `H3-Context-IR` 预处理 | `POST /v2/h3_context_ir` 或带 `task_type="h3_context_ir"` | 异步解析多模态输入，返回结构化增强提示词 `content.prompt` |

### 2.2 请求体参数清单（`application/json`）

| 参数名 | 类型 / 必填 | 取值与约束 | 说明 |
|---|---|---|---|
| `model` | string / 必填 | `"MiniMax-H3"`（中转站可能映射为 `minimax/h3` 等） | 指定 H3 视频模型 |
| `prompt` / `content` | string 或 array / 必填 | 官方推荐 `content` 多模态数组，含 `type`: `"text"` / `"image_url"` / `"video_url"` / `"audio_url"` | 文本描述 + 多模态参考条目 |
| `content[].role` | string / 多模态时必填 | `"first_frame"`、`"last_frame"`、`"reference_image"`、`"reference_video"`、`"reference_audio"` | **互斥规则**：`first_frame`/`last_frame` 严禁与 `reference_*` 在同一次请求中混用 |
| `duration` | integer / 必填 | `4 ~ 15`（秒） | 输出视频时长（音乐 MV 分镜切片必须落在此区间内） |
| `resolution` | string / 可选 | `"480P"`、`"768P"`、`"1080P"` / `"2K"`（视渠道/套餐支持情况而定） | **成本建议**：草稿与常规分镜优先 `"480P"` 或 `"768P"`，再走外部超分 |
| `ratio`（或 `aspect_ratio`） | string / 可选 | `"adaptive"`、`"21:9"`、`"16:9"`、`"4:3"`、`"1:1"`、`"3:4"`、`"9:16"` | 纯文生视频需指定明确比例（默认 `16:9`）；图生/参考模式可用 `"adaptive"` 自适应输入比例 |
| `seed` | integer / 可选 | 整数 | 随机种子（部分中转站或本地部署支持，用于复现镜头） |

### 2.3 多模态输入物理限制

| 模态类型 | 数量上限 | 尺寸 / 时长 / 格式限制 |
|---|---|---|
| `reference_image` | 最多 **9 张** | 常见图片格式（JPG / PNG / WebP），按顺序对应 Prompt 中的 `<Picture 1>` ~ `<Picture 9>` |
| `reference_video` | 最多 **3 段** | 每段时长 **2 ~ 15 秒**，按顺序对应 `<Video 1>` ~ `<Video 3>` |
| `reference_audio` | 最多 **3 段** | WAV / MP3 格式，单文件 **≤ 15 MB**，时长 **2 ~ 15 秒**，对应 `<Audio 1>` ~ `<Audio 3>` |
| 输出固定规格 | — | 固定 **24 fps**；总帧数遵循 **`17n + 5`** 网格；原生音频为 **32 kHz 立体声**（内部音频潜空间时钟 `40 Hz`） |

### 2.4 `17n + 5` 时间潜空间帧网格（实测验证与分镜影响）

MiniMax H3 的视频 VAE 解码帧数必须落在 **$17n + 5$** 网格上（$n \in \mathbb{N}$），经早期 H3 样片 `video_470304878101095.mp4` `ffprobe` 实测：`1344×768`，`24 fps`，总帧数恰好为 **`124` 帧（`5.166667s`）**，对应 $D = 5\text{s} \Rightarrow n = \lceil (120 - 5)/17 \rceil = 7 \Rightarrow 17 \times 7 + 5 = 124$。

| 请求 `D` (秒) | 理论帧 (`24D`) | `ceil` 取整 `n` | `ceil` 输出帧 (`17n+5`) | `ceil` 时长 | `round` 输出帧（差异项） |
|---:|---:|---:|---:|---:|---|
| `4` | 96 | 6 | `107` | `4.458s` | `90` (`3.750s`, n=5) |
| `5` | 120 | 7 | `124` | `5.167s` | 同 `ceil` (`124`) |
| `6` | 144 | 9 | `158` | `6.583s` | `141` (`5.875s`, n=8) |
| `7` | 168 | 10 | `175` | `7.292s` | 同 `ceil` (`175`) |
| **`8`** | **192** | **11** | **`192`** | **`8.000s`** | **同 `ceil` (`192`, 零余帧)** |
| `9` | 216 | 13 | `226` | `9.417s` | `209` (`8.708s`, n=12) |
| `10` | 240 | 14 | `243` | `10.125s` | 同 `ceil` (`243`) |
| `11` | 264 | 16 | `277` | `11.542s` | `260` (`10.833s`, n=15) |
| `12` | 288 | 17 | `294` | `12.250s` | 同 `ceil` (`294`) |
| `13` | 312 | 19 | `328` | `13.667s` | `311` (`12.958s`, n=18) |
| `14` | 336 | 20 | `345` | `14.375s` | `328` (`13.667s`, n=19) |
| `15` | 360 | 21 | `362` | `15.083s` | 同 `ceil` (`362`) |

- **中转站核验要点**：接入新第三方中转站时，用一次 `duration=6` 的测试即可确认该渠道底层使用的是 `ceil`（`158` 帧）还是 `round`（`141` 帧），并在适配器中配置 `rounding_mode`。
- **对 MV 分镜与剪辑的影响**：
  1. `Ref2VA` 切片音频必须给足 `F_actual(D) / 24` 秒时长，成片拼接时再按 `trim_tail_frames` 裁掉尾部余帧以严格踩拍。
  2. `FL2VA` 会把 `last_frame` 收敛在末尾第 `F_actual(D)` 帧，因此仅在 `trim_tail_frames <= 2` 帧时使用，避免切镜时还没过渡到尾帧。

### 2.5 第三方中转站常见字段差异（适配清单）

部分第三方聚合 API 或中转站会简化官方 `content[]` 结构，常见平替字段如下（在 `MiniMaxH3Adapter` 中做渠道映射配置）：
- `image_url` -> 等价于 `role: "first_frame"`
- `last_image_url` -> 等价于 `role: "last_frame"`
- `reference_image_urls` -> 等价于一组 `role: "reference_image"`
- `video_urls` -> 等价于一组 `role: "reference_video"`
- `aspect_ratio` vs `ratio`：不同中转站命名可能不同，需按渠道配置映射。

---

## 3. `H3-Context-IR` 闭源机制与自建预处理方案

针对 MiniMax H3 预处理链路的两个核心问题：
1. **“开发者可参照提示词指导构建自己的预处理系统”在哪里？**
   - 官方已将自建预处理所需的提示词编写规范开源在 `MiniMax-AI/MiniMax-H3` 仓库的 **`skills/h3-prompt-writing/`** 目录下，核心包含：
     - `SKILL.md`（总控规范与路由逻辑）
     - `references/base-en.txt`（Base 模式：`T2VA / I2VA / FL2VA / L2VA` 规范）
     - `references/ref-en.txt`（全参考模式：`Ref2VA` 规范）
2. **闭源 `H3-Context-IR` 与自建 LLM 预处理系统的关系**：
   - 官方 `H3-Context-IR`（`task_type: "h3_context_ir"`）是一个闭源服务端预处理任务：把原始文本+图+音+视频解析成 H3 Base 模型偏好的结构化文本并存入 `content.prompt`。
   - **在本项目中的落地方案**：
     - **主路径（自建 LLM 预处理器）**：在预处理阶段直接调用 LLM，结合本地参考图标签库（同义词匹配）与 `h3-prompt-writing` 规范，直接编译输出标准结构化 Prompt（即本项目自己的 `StudioIR -> H3 Prompt`），**完全可控、可做 `<Picture N>` 资产复用、不依赖闭源 IR 端点（很多第三方中转站也未必透传 `h3_context_ir`）**。
     - **辅助路径（Context-IR 桥接观测）**：若第三方通道支持 `h3_context_ir`，可先抓取其返回样本用于逆向校准我们的本地编译模板，或在返回文本基础上替换本地资产占位符。

---

## 4. 官方 `h3-prompt-writing` Skill 结构化语法拆解

> 官方指南明确区分 **Base 模式** 与 **Ref2VA 全参考模式**，两种模式的段落结构与保留关键字不同，编译 Prompt 时严禁混用。

### 4.1 Base 模式结构（`base-en.txt` — 适用 `T2VA / I2VA / FL2VA / L2VA`）

严格包含以下 **3 个顶层字段**（顺序固定）：

1. **`integrated_multimodal_description:`**
   - 开头先定义整体视觉风格（Master Visual Style，放在第一个镜头前）。
   - 按时间轴分段描写镜头变化，使用 `[0s-2.5s]`、`[2.5s-6.0s]` 等子时间片标记。
   - 若包含人物开口说话/演唱，使用说话人标签 `(S1)` 与专用对话标签 `<d>[Language] 台词内容</d>`，例如：
     `The singer with a warm alto voice (S1) sings with natural lip sync: <d>[Mandarin] 夜色落进霓虹的街道。</d>`
2. **`overall_soundscape:`**
   - 描写画面内的环境声与物理拟音（如雨声、脚步声、地铁呼啸、衣料摩擦）。
3. **`non_diegetic_music:`**
   - 描写画外配乐；**在音乐 MV 制作中**，因为最终成片会回贴原始无损歌曲音频，纯视觉/过渡镜头建议填 `N/A`（避免模型浪费注意力去编造冲突背景音乐）。

### 4.2 全参考模式结构（`ref-en.txt` — 适用 `Ref2VA`）

严格包含以下 **6 个顶层字段**（顺序固定）：

1. **`subject_definitions:`**
   - 将上传的多模态资产绑定为可追踪语义实体：`<Subject N>`、`<Picture N>`、`<Video N>`、`<Audio N>`，并显式写明其角色（外貌、服饰、音色来源或动作来源）。
2. **`summary:`**
   - 以方括号任务前缀开头（如 `[reference generation]`），概括本镜头的目标主体与核心动作关系。
3. **`retention_analysis:`**
   - 声明每个参考素材的“保留程度”，必须使用官方规范枚举词：
     - **视觉素材保留度**：`fully_preserved`（完全保留身份/外观）、`partially_preserved`（部分保留）、`attribute_transfer`（属性迁移，如仅迁移画风/材质/服装）、`weak_reference`（弱参考）。
     - **音频素材保留度**：`fully_copy`（完整沿用参考音频）、`partially_copy`（部分沿用）、`reference`（音色/节奏参考）、`weak_reference`（弱参考）。
4. **`detailed_description:`**
   - 开头写整体画风，随后按时间轴顺序描写镜头推进与构图变化，并显式引用 `<Subject N>` / `<Picture N>`（例如在 `0.00 seconds` 收敛对齐 `<Picture 1>`）。
5. **`overall_soundscape:`**
   - 环境音与物理音效说明（纯对唱镜头可写 `Quiet studio ambience` 或 `N/A`）。
6. **`non_diegetic_music:`**
   - 画外背景音乐说明（MV 中当音频已作为 `<Audio 1>` 传入或后期回贴原曲时填 `N/A`）。

### 4.3 音乐 MV 场景 Ref2VA 编译示例（参考样式）

```text
subject_definitions:
<Subject 1> is the female vocalist shown in <Picture 1>, wearing the silver cyberpunk jacket.
<Picture 2> defines the rain-slicked neon subway station environment.
<Audio 1> is the clean vocal and beat slice from 00:15.48 to 00:23.22.

summary:
[reference generation] <Subject 1> performs emotionally in the rainy neon station defined by <Picture 2>, lip-syncing and moving to the rhythm of <Audio 1>.

retention_analysis:
<Subject 1> (appears in [Shot 1], [Shot 2]): fully_preserved
<Picture 2>: fully_preserved
<Audio 1>: fully_copy

detailed_description:
Cinematic anamorphic 35mm film style, moody cyan and magenta neon reflections, shallow depth of field.
[0.0s-3.8s] Medium close-up of <Subject 1> standing under the flickering station sign of <Picture 2>, singing closely aligned with <Audio 1>, subtle handheld push-in as rain falls across the background lights.
[3.8s-7.7s] Cut to low-angle waist shot on the beat drop, <Subject 1> turns toward the camera while continuing to sing with expressive hand gestures, neon reflections shimmering on the silver jacket.

overall_soundscape:
Subtle distant rain and faint subway platform ambience underneath the vocal.

non_diegetic_music:
N/A
```

---

## 5. 官方仓库内置高相关 Skill：`music-video-subtitle-generator`

`MiniMax-AI/MiniMax-H3` 的 `skills/` 目录下内置了多个官方场景 Skill，其中 **`skills/music-video-subtitle-generator/`** 与本项目高度契合（且官方同时提供了英文 `SKILL.md` 与中文 `SKILL.cn.md`）：

- **核心能力定位**：
  - 节拍与人声时间点分析（Beat & vocal timing analysis）
  - 角色、场景、文字视觉参考分离（Character / Scene / Text reference separation）
  - 随音乐律动的歌词空间排版（Beat-reactive lyric typography）
  - 长曲目向连续分镜的拆解与转场衔接（Sequential shot decomposition & stitching）
- **其他内置参考 Skill**：`minimalist-product-ad-generator`、`3d-animation-short-generator`、`papercraft-stop-motion-explainer`、`brand-promo-video-generator`、`co-op-game-intro-generator`、`paper-collage-explainer-generator`、`handdrawn-live-video-generator`。
- **按需拉取官方原文命令**（供后续建设 `docs/skills/` 时使用）：
  ```bash
  npx skills add https://github.com/MiniMax-AI/MiniMax-H3 --skill h3-prompt-writing
  npx skills add https://github.com/MiniMax-AI/MiniMax-H3 --skill music-video-subtitle-generator
  ```

---

## 6. Tokenizer 与特殊 Token 调研

- **Tokenizer 基座**：MiniMax H3 的文本处理基于 Qwen 系列 tokenizer 扩展配置，随模型权重存放在 `FL2VA/tokenizer/` 与 `Ref2VA/tokenizer/`。
- **已知关键特殊标记与结构符**：
  - `<d>[Language] ...</d>`：用于标注带语种与口型/字幕对齐信息的说话或演唱片段；
  - `<Picture N>`、`<Video N>`、`<Audio N>`、`<Subject N>`：多模态参考索引标记，必须与传入的参考素材顺序一一对应；
  - `(S1)` / `(S2)`：多说话人/演唱者区分标识。
- **本地长度预算建议**：在未拉取 `tokenizer/` 离线文件前，预处理阶段应限制单个 H3 Prompt 长度并做字符/词数上限报警；后续如需精确截断计算，可直接从 `MiniMaxAI/MiniMax-H3` 拉取 `tokenizer/` 目录做离线 `AutoTokenizer` 计数。

---

## 7. 面向音乐 MV 的 MiniMax H3 选型与避坑清单

1. **何时用 `FL2VA` vs `Ref2VA`**：
   - **纯叙事、风景、转场、情绪空镜** -> 用第三方 OpenAI Image 生成精准首帧/尾帧 -> 调 **`FL2VA`**（画质稳定性高，不受参考图融合损耗），`non_diegetic_music` 设为 `N/A`。
   - **歌手对口型表演、舞蹈卡点、多角色同框一致性** -> 调 **`Ref2VA`**，传入角色/场景图（`<Picture N>`）+ 音频解析模块裁出的 `2~15s` 对应原声片段（`<Audio 1>`，保留度 `fully_copy`）。
2. **音频永远只作为“动作/口型节拍引导”**：
   - H3 原生输出为 32kHz 立体声，经分段生成拼接后音质与连贯性远不如母带原曲；最终 MV 合成时必须静音/剥离片段音轨，以 **原始无损歌曲音频** 按整数毫秒时间轴统一回贴。
3. **第三方中转站前置容错**：
   - 提交前务必检查中转站实际接受的是 `content[]` 数组还是扁平字段、是否支持 `audio_url`（若部分中转站暂未透传 `audio_url`，需在任务分派层标记该通道能力并在 UI 降级提示使用 `FL2VA` 节奏提示词）。
