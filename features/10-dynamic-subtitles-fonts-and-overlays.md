# FEAT-10：音乐驱动动态双语字幕、开源字体库与透明叠层工作台

- **功能编号**：`FEAT-10`
- **所属模块**：Stage 2 & 7 / `studio.subtitles`、`studio.api.routers.subtitles`、字幕前端组件
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了全链路的音乐驱动动态双语字幕、开源字体治理与透明艺术字叠层功能：
- **6 大音乐动效字幕预设（`studio.subtitles.ass_compiler`）**：内置 `cinema_minimal`（电影极简）、`pop_karaoke`（流行逐字扫光 `\kf`）、`stage_chorus_boost`（舞台副歌爆发）、`kinetic_punch`（快歌卡点冲击）、`editorial_vertical`（竖屏杂志底条）与 `ink_calligraphy`（国风大字题词），支持副歌自动放大发光与重拍（Downbeat）微脉冲动效。
- **内联导演标记与智能排版（`markup` & `layout`）**：支持 `*强调*`、`~轻声~` 与 `/` 强制换行，严格转义 ASS 控制符防止注入；支持 CJK/ASCII 视觉宽度计算、平衡双行折行、9:16 竖屏防遮挡安全边距与行间时间不重叠钳位。
- **内置开源字体包 + 清单化构建期下载 + 自定义字体上传 + AI 艺术字渲染槽位（`fonts` & `font_downloader`）**：登记 5 款 `SIL OFL 1.1` 中文字体（思源黑体、思源宋体、霞鹜文楷、得意黑、马善政毛笔楷书），字体二进制不入 Git 库，改为在 `assets/fonts/builtin/manifest.json` 固定官方 URL 与 SHA-256，在构建/部署期通过 `studio-fonts`（或 `pnpm --dir frontend run fonts:sync`）自动拉取并校验；同时支持上传 SFNT 校验后的 `.ttf`/`.otf` 自定义字体（上限 30MB），并预留 `CustomGlyphFontRenderer` 序列帧渲染钩子。
- **按需批量双语翻译与歌词微调（`translator` & `LyricEditorDialog`）**：调用 LLM 按 `line_id` 严格映射批量翻译歌词，前端支持逐句编辑文本/时间/译文及词级比例重算。
- **外部透明叠层管理（`overlays`）**：支持上传安全校验后的透明 PNG ZIP 序列（防 ZIP Slip、防隐藏系统文件、自然排序）与透明/黑底屏幕混合视频，在前端叠加实时预览并在 Stage 7 合成烧录。

## 2. 设计背景与动机（为什么要加）

1. **解决中文音乐 MV 字幕同质化与排版错位问题**：普通 SRT 字幕缺乏歌词逐字卡拉 OK 扫光、副歌/主歌情绪反差与重拍节奏联动；竖屏 9:16 视频底部易被短视频 UI 遮挡，需要自动化排版引擎统一计算安全边距与平衡断行。
2. **字体版权、仓库瘦身与 Linux 容器缺失中文字体陷阱**：服务器常无预装中文字体导致 `libass` 乱码或方框，而 5 款字体二进制合计约 52 MB 直接进 Git 会拖慢仓库克隆。通过在 `.gitignore` 忽略 `*.ttf`/`*.otf`、用 `manifest.json` 固定官方下载源与 SHA-256 校验和并在构建/部署阶段按需拉取，既保持 Git 仓库轻量，又确保前端 `@font-face` 与后端 `stage_fonts_dir` 双向复用一致字体。
3. **兼容专业动态艺术字外包流程**：除矢量 ASS 字幕外，创作者常在 AE/第三方工具制作透明歌词特效；通过统一透明叠层包接口即可在工作台预览并一键合成。

## 3. 具体实现方案（具体是怎么实现的）

1. **核心纯函数子系统**：
   - `markup.py`：`parse_inline_markup` 解析 `*emphasis*` / `~whisper~` / `/` 为 `MarkupSpan` 列表；`escape_ass_text` 转义 `\`、`{`、`}`、`\n`。
   - `layout.py`：`text_visual_width` 与 `balance_wrap_text` 按视觉单位平衡切分双行并避免拆断英文单词；`compute_safe_margins` 为横/竖/方屏分配边距；`clamp_line_timings` 消除前后行重叠。
   - `ass_compiler.py`：`compile_ass_document` 读取 `AudioTimeline`（`lyrics`、`sections`、`beats`），无词级时间戳时通过 `synthesize_virtual_words` 平滑插值，结合 `SubtitleStyleConfig` 编译生成完整 `[Script Info]` / `[V4+ Styles]` / `[Events]` ASS 文档。
   - `exporters.py`：提供 `export_lrc`（含增强型逐字 LRC）、`export_srt`（支持主歌词/双语导出）与 `export_cmx3600_edl`。
2. **字体、翻译与叠层存储**：
   - `fonts.py`：`is_valid_sfnt_bytes` 校验 SFNT 魔数及 `name` 表，支持 `STUDIO_BUILTIN_FONTS_DIR` 覆盖字体目录，并提供 `stage_fonts_dir` 将字体统一复制到临时目录传给 FFmpeg `subtitles:fontsdir=...`。
   - `font_downloader.py`：解析 `assets/fonts/builtin/manifest.json`（含 `noto_sans_sc`、`noto_serif_sc`、`lxgw_wenkai`、`smiley_sans`、`ma_shan_zheng` 的官方 URL 与 SHA-256），支持 `STUDIO_FONT_MIRROR_PREFIX` GitHub 镜像加速与多源回退、ZIP 归档安全提取（防 Zip Slip）、SFNT+SHA-256 双重校验与 `.tmp` 原子落盘，暴露 `studio-fonts` CLI、前端 `fonts:sync` / `build:with-fonts` 脚本及 `studio-server` 启动期可选自动拉取（`STUDIO_AUTO_DOWNLOAD_FONTS`）。
   - `translator.py`：`translate_timeline_lyrics` 分批向 `LlmProvider` 发送带 `line_id` 的歌词并以 JSON 严格按 `line_id` 回填译文。
   - `overlays.py`：防路径穿越与超限解压 `prepare_png_zip_sequence` 并以 `natural_sort_key` 排序输出序列帧目录。
3. **API 与前端字幕工作台**：
   - `src/studio/api/routers/subtitles.py` 暴露 `/api/subtitles/presets`、`/fonts`、`/fonts/upload`、`/tracks/{id}/export`、`/preview-ass`、`/lyrics`（编辑并按比例重算 `words`）、`/translate` 及 `/overlays` 端点。
   - 前端 `SubtitleStudioSection.tsx`、`SubtitlePreviewOverlay.tsx` 与 `LyricEditorDialog.tsx` 实现实时播放器字幕叠层预览（随 `currentTimeMs` 逐字高亮、副歌放大与重拍脉冲）、字体上传、双语翻译及歌词编辑器。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/subtitles/schemas.py`](../src/studio/subtitles/schemas.py)：定义 `SubtitleStyleConfig`、`SubtitlePresetSpec`、`FontRecord`、`SubtitleOverlayRecord` 等契约模型
- [`src/studio/subtitles/markup.py`](../src/studio/subtitles/markup.py)：轻量级内联导演标记（`*`/`~`/`/`）解析器与严格 ASS 转义工具
- [`src/studio/subtitles/layout.py`](../src/studio/subtitles/layout.py)：视觉宽度计算、平衡双行折行、竖屏安全边距与歌词时间防重叠钳位模块
- [`src/studio/subtitles/fonts.py`](../src/studio/subtitles/fonts.py)：5 款内置开源字体注册表、SFNT 校验上传及 `CustomGlyphFontRenderer` 扩展槽位
- [`src/studio/subtitles/font_downloader.py`](../src/studio/subtitles/font_downloader.py)：内置开源字体清单校验、镜像回退、ZIP 安全解压与构建期 CLI 下载器
- [`src/studio/subtitles/translator.py`](../src/studio/subtitles/translator.py)：按 `line_id` 严格映射的按需批量 LLM 歌词双语翻译器
- [`src/studio/subtitles/ass_compiler.py`](../src/studio/subtitles/ass_compiler.py)：音乐驱动动态 ASS 字幕编译器（6 套预设、`\kf` 扫光、副歌增强与重拍脉冲）
- [`src/studio/subtitles/overlays.py`](../src/studio/subtitles/overlays.py)：外部透明 PNG ZIP 序列与 Alpha/黑底叠层视频存储及安全解压准备模块
- [`src/studio/subtitles/exporters.py`](../src/studio/subtitles/exporters.py)：LRC / 逐字 LRC / SRT / CMX3600 EDL 标准字幕与时间线导出器
- [`src/studio/subtitles/__init__.py`](../src/studio/subtitles/__init__.py)：`studio.subtitles` 包统一导出入口
- [`src/studio/api/routers/subtitles.py`](../src/studio/api/routers/subtitles.py)：FastAPI 字幕预设、字体、预览、歌词微调、翻译与叠层管理路由
- [`src/studio/api/routers/__init__.py`](../src/studio/api/routers/__init__.py)：FastAPI 子路由包初始化模块
- [`frontend/src/components/stages/SubtitleStudioSection.tsx`](../frontend/src/components/stages/SubtitleStudioSection.tsx)：动态字幕样式配置、字体/叠层管理、双语翻译与导出控制面板
- [`frontend/src/components/stages/SubtitlePreviewOverlay.tsx`](../frontend/src/components/stages/SubtitlePreviewOverlay.tsx)：随音乐时间轴实时同步渲染逐字高亮与动效的字幕预览叠层组件
- [`frontend/src/components/stages/LyricEditorDialog.tsx`](../frontend/src/components/stages/LyricEditorDialog.tsx)：歌词逐句文本、时间轴与译文交互式编辑对话框
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装字幕预设、字体、歌词保存、翻译与叠层上传前端 API
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端字幕样式、字体、叠层与歌词补丁等 TypeScript 类型
- [`tests/subtitles/test_markup_and_layout.py`](../tests/subtitles/test_markup_and_layout.py)：测试导演标记解析、ASS 防注入转义、平衡折行、安全边距与时间钳位
- [`tests/subtitles/test_exporters_and_ass_compiler.py`](../tests/subtitles/test_exporters_and_ass_compiler.py)：测试 LRC/SRT/EDL 导出与 6 套预设 ASS 编译输出
- [`tests/subtitles/test_fonts_and_translator.py`](../tests/subtitles/test_fonts_and_translator.py)：测试内置字体与 SFNT 上传校验、扩展渲染槽、批量翻译及字幕路由接口
- [`tests/subtitles/test_font_downloader.py`](../tests/subtitles/test_font_downloader.py)：离线模拟测试字体清单完整性、SHA-256/SFNT 校验、ZIP 解压与 CLI 行为
- [`tests/subtitles/__init__.py`](../tests/subtitles/__init__.py)：字幕引擎测试子包初始化

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-10 文档，记录动态 ASS 字幕引擎、开源字体库、双语翻译与透明叠层工作台 | - |
| `2026-12-06` | 优化 | 将 5 款内置开源字体二进制改为 `manifest.json` 清单化管理与构建期 SHA-256 校验下载，不随 Git 提交 | - |
