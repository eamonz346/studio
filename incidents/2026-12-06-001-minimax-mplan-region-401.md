# INC-2026-12-06-001：MiniMax M Plan 区域网关混用导致 HTTP 401 鉴权失败

- **发现时间**：`2026-12-06T06:57:33Z`（本地时间 `2026-12-05 22:57:33 PST`）
- **解决时间**：`2026-12-06T06:58:20Z`（架构防呆完善于前序配置改版完成时）
- **严重程度**：P1（阻断阶段 5 LLM 编剧请求）
- **涉及模块**：`src/studio/config.py`、`src/studio/providers/smoke_test.py`、`frontend/src/components/shared/ProviderConfigDialog.tsx`
- **当前状态**：已解决

---

## 1. 影响范围与现象

- 在音轨 `track_be2ac55313` 执行阶段 5「生成表演类剧本与提示词」时，任务 `job_97cac6e8f4a7`（`llm_script`、`MiniMax-M4`）于 `2026-12-06T06:57:47Z` 失败。
- 账本脱敏报错日志：
  ```text
  MiniMax M4 HTTP 401: {"type":"error","error":{"type":"authorized_error","message":"invalid api key (2049)","http_code":"401"},"request_id":"07643a6b8edbed343d3df4c9f549b595"}
  ```
- 配置弹窗仅依赖人工手填 Base URL 且缺乏前置强制冒烟测试，无法及时识别用户持有的 M Plan 账号属于中国区还是全球区。

---

## 2. 根因分析

1. MiniMax M Plan 中国区（`https://api.minimaxi.com/v1`）与全球区（`https://api.minimax.io/v1`）API 网关与密钥体系完全隔离，互不通用。
2. 默认 Base URL 指向全球区地址，使用中国区 M Plan Key 直接请求时触发 `invalid api key (2049)`。
3. 此前保存 API 配置时未强制先执行连通性与鉴权冒烟测试，也未针对 401 返回“区域与 Key 归属不一致”的可操作提示。

---

## 3. 处理方式与变更清单

1. **区分 M Plan 区域端点**：在 `ProviderConfigDialog.tsx` 中显式区分「中国区 (`api.minimaxi.com/v1`)」与「全球区 (`api.minimax.io/v1`)」预设，将 MiniMax M4 配置改用对应区域网关并重新保存生效。
2. **先测试后选参防呆流程**：重整 API 配置交互，填写 `base_url` 与密钥（或账号密码）后必须先运行 `POST /api/providers/smoke-test`，通过后再拉取模型列表选择参数，未通过时返回结构化 `error_type`（如 `AUTH_ERROR`）与针对性排查建议。
3. **401 专属提示**：在 `src/studio/providers/smoke_test.py` 中检测到 LLM `AUTH_ERROR` 时明确提示核对 MiniMax M Plan 中国区与全球区归属是否一致。

---

## 4. 验证结果

- `tests/providers/test_smoke_test.py` 验证了区域提示逻辑与结构化错误分类全部通过。
- 切换为中国区 `https://api.minimaxi.com/v1` 后实测冒烟测试与后续 `POST /api/chat/completions` 鉴权通过，不再出现 HTTP 401。

---

## 5. 防复发措施

- 保留「填写网关与凭证 → 冒烟测试校验 → 通过后选参保存」的强制交互流程，避免无效配置直接进入长耗时阶段任务。
