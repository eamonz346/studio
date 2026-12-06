# INC-2026-12-06-002：MiniMax M4 阶段 5 剧本生成读取超时与前台无进度状态

- **发现时间**：`2026-12-06T06:58:22Z`（本地时间 `2026-12-05 22:58:22 PST`）
- **解决时间**：`2026-12-06T07:46:47Z`（端到端 SSE 流式与分批编剧上线验收）
- **严重程度**：P0（完全阻断 29 镜完整 MV 剧本生成）
- **涉及模块**：`src/studio/providers/base.py`、`src/studio/providers/minimax_m4.py`、`src/studio/ai/script_writer.py`、`src/studio/ai/asset_matcher.py`、`src/studio/ai/schemas.py`、`src/studio/api/routers/ai.py`、`frontend/vite.config.ts`、`frontend/src/api/studioApi.ts`、`frontend/src/components/stages/ScriptStreamProgress.tsx`、`frontend/src/components/stages/ScriptPromptPanel.tsx`、`frontend/src/StudioApp.tsx`
- **当前状态**：已解决

---

## 1. 影响范围与现象

- 对 `track_be2ac55313`（总时长 `224.2s`，Stage 3 规划共 `29` 个镜头）执行阶段 5 剧本生成时，连续 5 次在 `60s ~ 180s` 后失败：
  - `job_3272dc5f75d7`（`06:58:22Z` ~ `07:00:25Z`）
  - `job_f53dcd3be508`（`07:00:30Z` ~ `07:02:33Z`）
  - `job_49f356cf1930`（`07:14:21Z` ~ `07:17:22Z`）
  - `job_a0e2d3b197d1`（`07:22:15Z` ~ `07:23:19Z`）
  - `job_ad44c5a02526`（`07:23:43Z` ~ `07:24:43Z`）
  - 另有一条任务 `job_f8b71f4b4212`（`07:33:26Z`）因非流式阻塞期间服务重启遗留为 `running` 状态。
- 错误信息统一表现为：`MiniMax M4 请求网络异常: The read operation timed out`（后端返回 HTTP `502 Bad Gateway`）。
- 用户界面在请求发出后仅显示阻塞转圈，无法得知后台处于哪一步或是否卡死。

---

## 2. 根因分析

1. **单次全量输出过大导致响应超窗**：`29` 个镜头的 `visual_bible`、`matched_bindings`、`image_prompt_first/last` 与多段 `StudioIr` JSON 一次性生成耗时远超原先 `60s` 的非流式 read timeout。
2. **上游未启用流式读取（SSE）**：非流式 HTTP 请求在模型持续思考和吐字期间没有任何数据返回，极易在网关或客户端侧触发空闲读超时。
3. **前后端链路缺少流式进度反馈**：后端接口为同步 JSON 返回，Vite 开发代理也未针对长耗时流式响应调高超时上限。
4. **未闭合 `<think>` 干扰解析**：流式分片或长推理输出偶现未闭合 `<think>` 或前置思考文本，原有 JSON 提取逻辑需增强容错。

---

## 3. 处理方式与变更清单

1. **上游 LLM SSE 流式解析与超长读超时底线**：
   - 在 `src/studio/providers/base.py` 新增 `LlmStreamDelta`（区分 `reasoning` 与 `content`）。
   - 在 `src/studio/providers/minimax_m4.py` 实现 `iter_chat()` 消费上游 SSE 分片、实时 yield token 增量、将 read timeout 下限抬高至 `max(config.timeout_s, 120.0)`，并在 `extract_json_object()` 增强未闭合 `<think>` 与 `raw_decode` 容错。
2. **分阶段、分批编剧架构（>6 镜自动拆批）**：
   - 在 `src/studio/ai/script_writer.py` 将长分镜（`len(shots) > 6`）拆为阶段 1（`Visual Bible` + 总纲）与阶段 2（每批最多 `6` 镜，携带 `previous_shot_continuity` 连续性摘要，支持单批重试 2 次并限制 `high` 推理档位）。
3. **端到端 SSE 推送接口与前端实时监控面板**：
   - 新增 `POST /api/ai/scripts/generate/stream` 与 `ScriptStreamProgress.tsx`，实时展示阶段进度条、已完成镜数、耗时秒数、可切换「模型 JSON 输出 / 思考过程」滚动窗口、每批分镜实时预览卡片及「停止生成」取消按钮（断流 `GeneratorExit` 时自动把 job 标记取消）。
   - 在 `frontend/vite.config.ts` 将 `/api` 代理 `timeout` 与 `proxyTimeout` 设为 `300000` ms。

---

## 4. 验证结果

- `tests/providers/test_providers.py` 与 `tests/ai/test_script_writer_batching.py`（含 15 镜分批 + `iter_chat` 增量流式事件序列单测）与 7 个单元测试文件共 `23 tests` 全部通过。
- `tests/ai/test_workflow_api.py` 端到端验证 `POST /api/ai/scripts/generate/stream` 返回合法 `text/event-stream` 事件流与持久化剧本，`4 tests` 全部通过。
- `pnpm run typecheck; pnpm run build` 通过；`track_be2ac55313` 29 镜剧本实测成功生成并落库。

---

## 5. 防复发措施

- 长输出 LLM 任务强制默认启用 `stream=True` 并拆分合理批次规模（`SCRIPT_SHOT_BATCH_SIZE = 6`）。
- 所有长耗时生成流程必须向前端暴露细粒度阶段进度事件与取消机制，杜绝黑盒等待。
