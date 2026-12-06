# INC-2026-12-06-003：ComfyUI 默认模板节点缺失、SaveVideo 解析遗漏及批量队列单图超时

- **发现时间**：`2026-12-06T08:15:00Z`（本地时间 `2026-12-06 00:15:00 PST`）
- **解决时间**：`2026-12-06T08:41:57Z`（修复上线并实测队列接单渲染成功）
- **严重程度**：P0（阻断阶段 6 全量 ComfyUI 视频生成）
- **涉及模块**：`src/studio/config.py`、`src/studio/providers/comfyui_video.py`、`tests/providers/test_comfyui_provider.py`、`tests/ai/test_batch_queue.py`
- **当前状态**：已解决

---

## 1. 影响范围与现象

- 用户基于已生成的 `track_be2ac55313`（29 镜）剧本首次触发阶段 6 一键批量队列 `queue_7ac8876c4794`（共 `71` 项：42 张关键帧 + 29 段视频，视频引擎选择远程 ComfyUI）。
- 关键帧图片并发正常出图，但全部 `29` 个视频子任务在提交 ComfyUI 时立即返回 HTTP 400 失败（如 `job_9bc582aad36b`、`job_c17107ebb512` 至 `job_5c304671bbf4`，集中发生在 `08:15:00Z ~ 08:36:15Z`）：
  ```text
  ComfyUI 提交任务失败 HTTP 400: {"error": {"type": "missing_node_type", "message": "Node 'EmptyLatentVideo' not found. The custom node may not be installed.", "details": "Node ID '#4'", "extra_info": {"node_id": "4", "class_type": "EmptyLatentVideo", "node_title": "EmptyLatentVideo"}}, "node_errors": {}}
  ```
- 期间另有 `1` 张图片任务 `job_6e2046802e08`（`shot_018`，`08:23:03Z ~ 08:25:05Z`）因中转站波动发生瞬时读超时：`OpenAI Image 中转站请求网络异常: The read operation timed out`。

---

## 2. 根因分析

1. **内置 ComfyUI 默认模板为通用占位图，未对齐实际服务端节点**：`DEFAULT_COMFYUI_VIDEO_WORKFLOW_JSON` 原先写为 `EmptyLatentVideo` + `VHS_VideoCombine` + `KSampler` 通用示例模板；经探测用户远程 ComfyUI（`http://comfy123456.zjzhiyin.cn/`，共 `1320` 个节点），该服务器未安装上述两个节点，而是部署了原生 **MiniMax H3（8 步 Turbo LoRA）** 工作流节点集（`MiniMaxH3ImageToVideo`、`SamplerCustomAdvanced`、`CreateVideo`、`SaveVideo` 等）。
2. **`SaveVideo` 输出结构适配缺失**：探测远程历史成功记录发现，ComfyUI 原生 `SaveVideo` 节点将生成的 `.mp4` 信息放在 `outputs[node_id]["images"]` 下（附带 `animated: [true]` 与 `metadata.kind == "video"`），而原有 `_extract_output_video_url()` 仅检查 `"videos"` 与 `"gifs"` 字段，导致即使提交成功也无法拉取视频地址。
3. **无尾帧场景需动态裁枝**：`MiniMaxH3ImageToVideo` 接受可选 `last_frame` 输入，但当分镜为 `Ref2VA` / `I2VA` 无尾帧时，固定 JSON 中空字符串 `LoadImage` 节点会报错，需在渲染阶段自动裁剪空媒体节点及其连线。
4. **修复窗口热重载保护约束**：后端使用 `uvicorn --reload --reload-dir src`，若在队列尚有图片运行期间修改 `src/` 代码会触发进程重启并中断在跑任务。

---

## 3. 处理方式与变更清单

1. **零中断等待策略**：全程未修改任何 `src/` 文件，通过后台定时探测等待 `queue_7ac8876c4794` 中所有进行中的关键帧图片全部自然生成并入库后再实施代码修复。
2. **替换为实测可用的 MiniMax H3 17 节点默认工作流**（`src/studio/config.py`）：
   - 对齐远程服务器实际模型路径与节点：`CLIPLoader(minimax)`、`VAELoader`、`UNETLoader({{model}})`、`MiniMaxH3MemoryEfficientSageAttentionPatch`、`ModelAttentionBackend`、`LoraLoaderModelOnly(minimax_h3_fl2v_turbo_8step)`、`LoadImage`、`ImageScaleToTotalPixels`、`MiniMaxH3ImageToVideo`、`BasicGuider`、`RandomNoise`、`KSamplerSelect`、`BasicScheduler`、`SamplerCustomAdvanced`、`VAEDecode`、`CreateVideo`、`SaveVideo`。
3. **完善 `ComfyUIVideoProvider` 适配**（`src/studio/providers/comfyui_video.py`）：
   - 新增 `compute_h3_frame_count(duration_s, fps)`，严格按 `17n + 5` 帧网格换算 `{{h3_frame_count}}`。
   - 新增 `_prune_empty_media_nodes()`，在 `last_frame == ""` 时自动移除空 `LoadImage`、上游 `ImageScaleToTotalPixels` 及 `MiniMaxH3ImageToVideo.last_frame` 悬空连线。
   - 扩展 `_extract_output_video_url()` 以兼容 `SaveVideo` 输出在 `"images"` 数组下的视频文件。
4. **配置热更新与队列重跑**：通过 `PUT /api/providers/config` 热更新 `workspace/provider_config.json` 中的 `workflow_template_json`（保留原认证信息），并调用 `POST /api/ai/queues/queue_7ac8876c4794/retry-failed` 重跑 `30` 个失败项（29 段视频 + 1 张瞬时超时图片）。

---

## 4. 验证结果

- 单元测试（`tests/providers/test_comfyui_provider.py` 等 `18 tests`）与 FastAPI 集成测试（`4 tests`）全部通过。
- 远程 ComfyUI `POST /api/providers/smoke-test`（`target=comfyui`, `mode=live_generate`）返回 `ok: true`，`17/17` 个工作流节点全部验证就绪。
- 实测队列 `queue_7ac8876c4794` 补跑结果：`shot_018` 图片（`job_533fe72122ba`）及 `shot_001`~`shot_005`（`job_a8ac7d1d3668` 等）多段视频连续生成成功并自动下载入库，队列无新错误。

---

## 5. 防复发措施

- 每次新接入或升级远程 ComfyUI 节点模板前，强制先通过阶段 `live_generate` 冒烟校验全量 `class_type` 与实际 `/history` 输出格式。
- 修复运行期后端缺陷前，必须先核查 `batch_queues` 与 `generation_jobs` 确认无活跃任务或等待当前批次安全落库后再触发热重载。
