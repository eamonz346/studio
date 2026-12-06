# Studio 功能演进与文档联动中心（Features）

> 本目录依据 [AGENTS.md](../AGENTS.md) 第 7 节强制红线建立，用于全生命周期记录系统各功能模块的设计动机、实现方案、关联代码文件与变更历史，并与各代码文件头部的 `关联功能文档` 注释实现严格双向联动。

---

## 功能文档索引

| 功能编号 | 所属阶段 / 模块 | 功能名称 | 当前状态 | 详细文档 |
| --- | --- | --- | --- | --- |
| `FEAT-01` | Stage 1 / Audio | 音频预处理与准入校验 | 已实现 | [01-audio-preprocess.md](01-audio-preprocess.md) |
| `FEAT-02` | Stage 2 / Audio & Aligner | 音频时间戳提取与 FireRed 歌词对齐 | 已实现 | [02-timeline-and-lyric-alignment.md](02-timeline-and-lyric-alignment.md) |
| `FEAT-03` | Stage 3 / Audio Planner | MiniMax H3 `17n+5` 帧网格与动态规划分镜 | 已实现 | [03-h3-storyboard-planner.md](03-h3-storyboard-planner.md) |
| `FEAT-04` | Stage 4 / DB & Assets | 本地素材标签库、同义词检索与 SQLite 账本 | 已实现 | [04-asset-library-and-sqlite-ledger.md](04-asset-library-and-sqlite-ledger.md) |
| `FEAT-05` | Core / Providers | 多供应商配置持久化、适配器抽象与非破坏性冒烟测试 | 已实现 | [05-provider-config-and-adapters.md](05-provider-config-and-adapters.md) |
| `FEAT-06` | Stage 5 / AI Script | 表演类 MV 分块流式编剧、资产匹配与 Studio IR 编译器 | 已实现 | [06-mv-script-writer-and-prompt-compiler.md](06-mv-script-writer-and-prompt-compiler.md) |
| `FEAT-07` | Stage 6 / AI Single | 单镜关键帧生图、参考音频切片与多引擎视频生成 | 已实现 | [07-image-video-generation-service.md](07-image-video-generation-service.md) |
| `FEAT-08` | Stage 6 / AI Batch | DAG 依赖感知的一键批量生图/生视频队列 | 已实现 | [08-batch-generation-queue.md](08-batch-generation-queue.md) |
| `FEAT-09` | Stage 7 / Assembly | 完整 MV 合成、Clean Master 缓存与外部剪辑导出包 | 已实现 | [09-mv-assembly-and-export.md](09-mv-assembly-and-export.md) |
| `FEAT-10` | Stage 2 & 7 / Subtitles | 音乐驱动动态双语字幕、开源字体库与透明叠层工作台 | 已实现 | [10-dynamic-subtitles-fonts-and-overlays.md](10-dynamic-subtitles-fonts-and-overlays.md) |
| `FEAT-11` | Frontend / UI | React + MUI Material Design 3 七阶段工作台与共享组件体系 | 已实现 | [11-frontend-m3-workbench-and-shared-ui.md](11-frontend-m3-workbench-and-shared-ui.md) |
| `FEAT-12` | Core / Governance | FastAPI 应用装配、包入口与文档-代码联动治理 | 已实现 | [12-platform-app-bootstrap-and-governance.md](12-platform-app-bootstrap-and-governance.md) |

---

## 双向联动规范与自动校验机制

1. **新增与修改同步原则**：
   - 新增功能时，按 `NN-<kebab-case-slug>.md` 创建文档并在上表登记索引。
   - 后续修改任何既有功能（需求变更、重构、字段/接口调整、算法升级、关键 bug 修复），必须同步更新对应文档正文及 `## 5. 变更记录（Changelog）`。
2. **代码文件头注释要求**：
   - Python 文件必须在文件首行（`from __future__ import annotations` 之前）编写多行模块 docstring；TypeScript/TSX 文件必须在文件首行编写多行 JSDoc 注释 `/** ... */`。
   - 注释内容必须清晰说明该文件的用途、核心职责，并包含 `关联功能文档：` 列表，列出对应的 `features/NN-*.md`。
3. **第 4 节统一链接格式**：
   - 每份功能文档的 `## 4. 关联代码文件清单（双向联动索引）` 必须按如下格式逐条列出所有关联代码文件（路径相对仓库根目录，使用正斜杠）：
     ```markdown
     - [`src/studio/audio/h3_grid.py`](../src/studio/audio/h3_grid.py)：24fps 帧号换算与 `17n+5` 时长查表纯数学模块
     ```
4. **自动化防断链校验**：
   - 运行 `$env:PYTHONPATH='e:\studio\src'; python -m unittest tests.test_docs_and_headers -v`（Linux 为 `PYTHONPATH=src python -m unittest tests.test_docs_and_headers -v`）自动校验全仓代码头注释覆盖率、文档结构与双向对称性。

---

## 标准功能文档模板

```markdown
# FEAT-NN：<功能中文标题>

- **功能编号**：`FEAT-NN`
- **所属模块**：`...`
- **当前状态**：已实现 / 演进中
- **最后更新**：`YYYY-MM-DD`

## 1. 功能概述（加了什么功能）
...

## 2. 设计背景与动机（为什么要加）
...

## 3. 具体实现方案（具体是怎么实现的）
...

## 4. 关联代码文件清单（双向联动索引）
- [`<repo-relative-path>`](../<repo-relative-path>)：<该文件在本功能中的职责说明>

## 5. 变更记录（Changelog）
| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `YYYY-MM-DD` | 新增 | ... | - |
```
