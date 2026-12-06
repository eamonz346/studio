# FEAT-12：FastAPI 应用装配、包入口与文档-代码联动治理

- **功能编号**：`FEAT-12`
- **所属模块**：Core / `studio`、`studio.api`、`tests/test_docs_and_headers.py`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了 Studio 后端 FastAPI 应用总装配入口以及代码头注释与 `features/` 功能文档的自动化双向联动治理机制：
- **FastAPI 应用装配与服务启动（`src/studio/api/app.py`、`src/studio/api/__init__.py`、`src/studio/__init__.py`）**：
  - `create_app(workspace_dir=...)` 初始化 `StudioDatabase`、`StudioRepository`、批量队列 `BatchQueueManager`（含启动时恢复中断队列）、挂载本地 CORS 中间件与 `assets` / `ai` / `subtitles` 三大子路由以及 Stage 1-3 音频接口，并通过 `run_server()` 提供 `studio-server` CLI 启动入口。
- **文档与文件头注释自动化双向守护测试（`tests/test_docs_and_headers.py`）**：
  - 自动校验全仓 `src/**/*.py`、`tests/**/*.py`、`frontend/vite.config.ts` 与 `frontend/src/**/*.{ts,tsx}` 全部代码文件的顶部多行职责注释完整性、`<= 100` 字符行宽、必填章节与 `关联功能文档` 路径有效性；
  - 自动校验 `features/*.md` 的命名、全局索引表登记、5 大固定章节完整性以及「功能文档第 4 节关联清单 <-> 代码文件头 `关联功能文档`」的 100% 双向对称性。

## 2. 设计背景与动机（为什么要加）

1. **统一服务生命周期与依赖装配**：将数据库迁移、中断队列恢复、CORS 策略与多领域路由集中在 `create_app()`，既支持生产 `uvicorn` 部署，也支持单元测试注入临时 `workspace_dir` 做隔离端到端测试。
2. **用自动化测试落地 `AGENTS.md` 第 7 节红线**：单纯依靠人工记忆很容易在新增文件或重构模块时遗漏文件头注释、忘记更新 `features/` 文档或出现路径拼写断链。将双向校验写进 `tests/test_docs_and_headers.py` 后，任何遗漏或断链都会在单元测试阶段立刻被拦截。

## 3. 具体实现方案（具体是怎么实现的）

1. **应用装配与包导出**：
   - `src/studio/__init__.py` 声明顶层包信息并导出基础子包入口。
   - `src/studio/api/__init__.py` 导出 `app`、`create_app` 与 `run_server`。
   - `src/studio/api/app.py` 在 `create_app` 中绑定 `app.state.workspace_dir`、`app.state.db` 与 `app.state.batch_queue_manager`，并在挂载静态/路由后恢复未完成队列。
2. **自动化治理测试（`tests/test_docs_and_headers.py`）**：
   - 使用 Python 标准库 `ast` 精准读取所有 `.py` 文件顶层 docstring（保证 docstring 位于首条语句且无语法误判）；
   - 解析所有 `.ts` / `.tsx` 文件首部 `/** ... */` JSDoc 注释块；
   - 解析每份 `features/NN-*.md` 在 `## 4. 关联代码文件清单（双向联动索引）` 中登记的 `- [\`path\`](../path)` 列表，与代码文件中提取出的 `features/NN-*.md` 引用集合进行双向比对（symmetric diff 必须为空）。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/__init__.py`](../src/studio/__init__.py)：Studio 音乐 MV AIGC 平台顶层 Python 包入口
- [`src/studio/api/__init__.py`](../src/studio/api/__init__.py)：`studio.api` 包导出入口，暴露 `app`、`create_app` 与 `run_server`
- [`src/studio/api/app.py`](../src/studio/api/app.py)：FastAPI 应用工厂 `create_app`、依赖装配、CORS 配置与服务启动入口
- [`tests/__init__.py`](../tests/__init__.py)：测试套件顶层包初始化文件
- [`tests/test_docs_and_headers.py`](../tests/test_docs_and_headers.py)：全仓代码文件头注释与 `features/` 功能文档双向联动自动化守护测试

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-12 文档并新增 `tests/test_docs_and_headers.py` 实现全仓文档与文件头双向校验 | - |
