# Studio 事故归档目录（Incidents）

> 本目录依据 [AGENTS.md](../AGENTS.md) 第 5.1 条强制红线建立，用于归档开发与运行过程中出现的各类故障与异常，记录发现时间、影响范围、根因分析、处理方式与防复发措施。

---

## 事故索引

| 事故编号 | 发现时间（UTC） | 模块 / 供应商 | 简述 | 状态 | 详细报告 |
| --- | --- | --- | --- | --- | --- |
| `INC-2026-12-06-001` | `2026-12-06T06:57:33Z` | MiniMax M4 / API 配置 | M Plan 中国区与全球区 Base URL / Key 隔离导致 HTTP 401 (`invalid api key 2049`) | 已解决 | [2026-12-06-001-minimax-mplan-region-401.md](2026-12-06-001-minimax-mplan-region-401.md) |
| `INC-2026-12-06-002` | `2026-12-06T06:58:22Z` | MiniMax M4 / 阶段 5 编剧 | 全曲 29 镜单次非流式编剧超时 (`The read operation timed out`) 与前台无进度黑盒 | 已解决 | [2026-12-06-002-minimax-m4-script-timeout.md](2026-12-06-002-minimax-m4-script-timeout.md) |
| `INC-2026-12-06-003` | `2026-12-06T08:15:00Z` | ComfyUI / 阶段 6 批量队列 | ComfyUI 默认模板节点缺失 (`EmptyLatentVideo`)、`SaveVideo` 解析与单图瞬时超时 | 已解决 | [2026-12-06-003-comfyui-workflow-mismatch-and-queue-errors.md](2026-12-06-003-comfyui-workflow-mismatch-and-queue-errors.md) |

---

## 标准事故报告模板

新增事故文件命名：`YYYY-MM-DD-<三位序号>-<简短英文主题>.md`

```markdown
# INC-YYYY-MM-DD-XXX：<中文标题>

- **发现时间**：`YYYY-MM-DDTHH:MM:SSZ`（本地时间 `...`）
- **解决时间**：`YYYY-MM-DDTHH:MM:SSZ`
- **严重程度**：P0 / P1 / P2
- **涉及模块**：...
- **当前状态**：已解决 / 观察中 / 未解决

## 1. 影响范围与现象
- ...

## 2. 根因分析
- ...

## 3. 处理方式与变更清单
- ...

## 4. 验证结果
- ...

## 5. 防复发措施
- ...
```
