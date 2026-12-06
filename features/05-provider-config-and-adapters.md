# FEAT-05：多供应商配置持久化、适配器抽象与非破坏性冒烟测试

- **功能编号**：`FEAT-05`
- **所属模块**：Core / `studio.config`、`studio.providers`、`ProviderConfigDialog`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

实现了多 AI 供应商的统一运行时配置持久化、协议抽象适配器及零浪费冒烟诊断能力：
- **配置管理与动态覆盖（`studio.config`）**：支持从 `.env` 加载基线配置并与 `workspace/provider_config.json` 运行时热覆盖合并；支持密钥脱敏展示（`mask_api_key`）、空字符串保留原密钥及清空覆盖（`clear_*_api_key`）。
- **四大协议适配器**：
  - `MiniMaxM4LlmProvider`：基于 OpenAI Chat Completions 兼容协议与 SSE 流式输出的编剧/提示词优化 LLM 适配器；
  - `OpenAIImageRelayProvider`：第三方 OpenAI Image 中转站适配器（支持文生图 `/images/generations` 与参考图编辑 `/images/edits`）；
  - `MiniMaxH3RelayProvider`：第三方 MiniMax H3 中转站适配器（支持 `v2_content` / `flat_relay` 格式、`data_uri` / `public_url` 传输与 `validate_video_request` Fail-Fast 前置校验）；
  - `ComfyUIVideoProvider`：远程 ComfyUI 节点工作流视频生成适配器（支持 `auto`/`basic`/`login_form`/`multi_user` 鉴权、JSON 模板变量注入、空媒体节点自动剪枝、`SaveVideo`/`VHS_VideoCombine` 产物解析）。
- **非破坏性冒烟测试与模型探测（`studio.providers.smoke_test`）**：支持 `connectivity`（仅鉴权与 `/models` 探测，按能力分类 `audio`/`video`/`image`/`other`）与 `live_generate` 两种模式，返回结构化 `error_type`（`MISSING_CONFIG`、`DNS_ERROR`、`CONNECTION_REFUSED`、`SSL_ERROR`、`AUTH_FAILED` 等）与中文诊断建议。

## 2. 设计背景与动机（为什么要加）

1. **隔离第三方中转站与本地工作流差异**：不同中转站对 MiniMax H3 的字段命名（如 `content[]` vs 扁平字段、`ratio` vs `aspect_ratio`、`audio_url` 支持度）和区域端点（中国区 `api.minimaxi.com` vs 全球区 `api.minimax.io`，参见 `INC-2026-12-06-001`）存在差异，必须由适配器层统一收口。
2. **避免前端重启与明文密钥泄露**：用户在 UI 弹窗修改供应商 URL、Key、模型或 ComfyUI 工作流模板后需要立即生效并持久化到本地，同时返回给前端与日志的数据必须脱敏。
3. **上线/切换配置前快速排错**：通过 `smoke_test` 的零付费连通性探测与结构化错误分类，避免在批量任务中才暴露 401/404/节点缺失（参见 `INC-2026-12-06-003`）。

## 3. 具体实现方案（具体是怎么实现的）

1. **配置契约与热合并（`src/studio/config.py`）**：
   - 定义 `LlmProviderConfig`、`ImageProviderConfig`、`VideoProviderConfig`、`ComfyUIProviderConfig`、`LyricAlignerProviderConfig` 与 `StudioSettings`；提供 `load_settings()`、`save_provider_overrides()`、`apply_provider_update()` 与 `build_providers_status()`。
   - 内置适配官方 MiniMax H3 `17n+5` 的 `DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON`。
2. **抽象接口与异常体系（`src/studio/providers/base.py`）**：
   - 定义 `LlmProvider`、`ImageProvider`、`VideoProvider` Protocol 及 `ProviderError` / `ProviderConfigError` / `ProviderValidationError` 分级异常。
3. **各适配器实现**：
   - `minimax_m4.py`：实现同步 `chat_completion` 与增量 `stream_chat_completion`（解析 OpenAI SSE `delta.content` 与 `reasoning_content`），并提供 `extract_json_object` 容错提取模型返回的 JSON。
   - `openai_image.py`：映射纵横比到标准 OpenAI Image 分辨率并兼容 `b64_json` 与临时下载 URL 落盘。
   - `minimax_h3.py`：执行 `validate_video_request`（4~15s、禁止 `FL2VA`/`Ref2VA` 混用、上限 9 图/3 视频/3 音频、音视频参考 2~15s、音频 ≤15MB、带 `last_frame` 时 `trim_tail_frames <= 2`），再组装创建与轮询请求。
   - `comfyui_video.py`：通过 `render_comfyui_workflow` 注入 `{{first_frame}}`、`{{last_frame}}`、`{{audio}}`、`{{frame_count}}`、`{{width}}`、`{{height}}` 等占位符并用 `_prune_empty_media_nodes` 自动剪除未传媒体对应的 `LoadImage`/`LoadAudio` 及下游缩放连线；内置登录表单/Cookie 认证与多产物格式提取。
4. **API 与前端配置弹窗**：
   - `src/studio/api/routers/ai.py` 提供 `GET /api/providers/status`、`GET /api/providers/config`、`PUT /api/providers/config`、`POST /api/providers/smoke-test`。
   - 前端 `ProviderConfigDialog.tsx` 以分标签页形式管理 LLM、Image、H3 Video、ComfyUI 与 FireRed Lyric Aligner 配置并一键运行连通性测试与模型选择。

## 4. 关联代码文件清单（双向联动索引）

- [`src/studio/config.py`](../src/studio/config.py)：全系统供应商配置加载、运行时 JSON 覆盖持久化、状态检测与密钥脱敏模块
- [`src/studio/providers/base.py`](../src/studio/providers/base.py)：`LlmProvider` / `ImageProvider` / `VideoProvider` 抽象协议、请求响应契约与错误层级定义
- [`src/studio/providers/minimax_m4.py`](../src/studio/providers/minimax_m4.py)：MiniMax M4 OpenAI 兼容文本/流式 LLM 适配器与 JSON 提取器
- [`src/studio/providers/openai_image.py`](../src/studio/providers/openai_image.py)：第三方 OpenAI Image 中转站适配器（支持文生图与参考图编辑）
- [`src/studio/providers/minimax_h3.py`](../src/studio/providers/minimax_h3.py)：第三方 MiniMax H3 视频中转站适配器与 Fail-Fast 参数校验器
- [`src/studio/providers/comfyui_video.py`](../src/studio/providers/comfyui_video.py)：远程 ComfyUI 视频生成适配器（多鉴权登录、模板变量渲染与空节点剪枝）
- [`src/studio/providers/smoke_test.py`](../src/studio/providers/smoke_test.py)：五大外部服务的非破坏性冒烟测试、结构化错误归类与模型能力发现模块
- [`src/studio/providers/__init__.py`](../src/studio/providers/__init__.py)：`studio.providers` 包导出入口
- [`src/studio/api/routers/ai.py`](../src/studio/api/routers/ai.py)：暴露 `/api/providers/status`、`/api/providers/config` 与 `/api/providers/smoke-test` HTTP 端点
- [`frontend/src/components/shared/ProviderConfigDialog.tsx`](../frontend/src/components/shared/ProviderConfigDialog.tsx)：多供应商配置、模型选择与冒烟诊断前端对话框组件
- [`frontend/src/api/studioApi.ts`](../frontend/src/api/studioApi.ts)：封装供应商配置读写与冒烟测试前端 API 方法
- [`frontend/src/types/studio.ts`](../frontend/src/types/studio.ts)：定义前端供应商配置、状态与冒烟测试结果 TypeScript 类型
- [`tests/providers/test_provider_config.py`](../tests/providers/test_provider_config.py)：测试运行时配置覆盖保存、密钥脱敏与保留原密钥逻辑
- [`tests/providers/test_providers.py`](../tests/providers/test_providers.py)：测试 MiniMax M4、OpenAI Image 与 MiniMax H3 校验及请求映射
- [`tests/providers/test_comfyui_provider.py`](../tests/providers/test_comfyui_provider.py)：测试 ComfyUI 登录鉴权模式、模板变量替换、空节点剪枝与产物提取
- [`tests/providers/test_smoke_test.py`](../tests/providers/test_smoke_test.py)：测试各供应商连通性探测、模型分类与错误归类

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-05 文档，汇总多供应商适配器、ComfyUI 模板渲染及冒烟测试实现 | `INC-2026-12-06-001`, `INC-2026-12-06-003` |
