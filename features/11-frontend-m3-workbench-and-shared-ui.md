# FEAT-11：React + MUI Material Design 3 七阶段工作台与共享组件体系

- **功能编号**：`FEAT-11`
- **所属模块**：Frontend / `StudioApp`、`theme/m3Theme`、`components/shared`、`useAudioPlayback`
- **当前状态**：已实现
- **最后更新**：`2026-12-06`

## 1. 功能概述（加了什么功能）

构建了严格遵循 **Material Design 3（M3）** 与 **MUI-only 组件库红线** 的七阶段音乐 MV 制作前端工作台：
- **统一 M3 主题与工程构建（`m3Theme.ts`、`main.tsx`、`vite.config.ts`）**：定义浅色 tonal M3 色板、16dp 圆角体系、Typography 层级、Outlined Card / 圆角 Button 覆盖及 `/api` 300s 代理配置。
- **七阶段工作台主壳（`StudioApp.tsx`）**：集成顶部 AppBar（曲目切换、运行健康/供应商就绪状态胶囊、设置弹窗入口）、7 步进度 Stepper 与分段 Tabs，贯穿管理 Stage 1 预处理 -> Stage 2 时间戳提取 -> Stage 3 H3 分镜规划 -> Stage 4 素材库 -> Stage 5 编剧与提示词 -> Stage 6 生图生视频与批量队列 -> Stage 7 完整 MV 合成的跨阶段状态联动。
- **可复用共享 UI 组件库（`components/shared/`）**：
  - `SectionCard`：统一区块标题、副标题、右上角状态/操作槽位与 M3 卡片容器；
  - `MetricCard`：统一数值指标展示卡片（如总时长、BPM、总帧数、尾帧裁剪）；
  - `StatusChip`：统一状态枚举（`Ref2VA`/`FL2VA`/`I2VA`、`succeeded`/`failed`/`running`/`ready` 等）语义色胶囊；
  - `IssueAlertList`：统一展示 Stage 1 准入 `REJECT`/`WARN` 列表与修复建议；
  - `FilePickerField`：封装隐藏文件选择与 MUI Button/TextField 交互；
  - `AudioTransportBar`：统一音轨播放控制条与原曲/人声/伴奏源切换；
  - `ProviderConfigDialog`：全站供应商配置与冒烟测试弹窗。

## 2. 设计背景与动机（为什么要加）

1. **执行项目前端绝对红线**：`AGENTS.md` 第 2 节强制规定全仓前端必须且只能使用 MUI 构建交互控件、严格遵循 M3 Token 并对同类控件抽取复用，严禁手写原生 `<button>` / `<input>` / `<table>` 或重复包装相似卡片。
2. **统一长链路状态流转**：7 个阶段之间存在强依赖（如切换曲目后需同步加载该曲目的预处理结果、时间轴、分镜、剧本、任务账本与导出记录），由 `StudioApp` 集中编排并把纯净 Props 下发给各 Stage 子面板，可避免重复请求与状态撕裂。

## 3. 具体实现方案（具体是怎么实现的）

1. **主题与入口装配**：
   - `frontend/vite.config.ts` 配置开发服务器 `127.0.0.1:5173` 及 `/api -> http://127.0.0.1:8000` 反向代理（超时 300,000 ms 以支持长耗时 SSE 流式编剧与媒体上传）。
   - `frontend/src/main.tsx` 使用 `StrictMode` + `ThemeProvider(m3Theme)` + `CssBaseline` 挂载 `StudioApp`。
2. **工作台状态中枢（`frontend/src/StudioApp.tsx`）**：
   - 维护当前 `trackId`、全曲 `tracks` 列表、`trackState`（Stage 1-3 产物）、资产/标签库、剧本/分镜提示词、SSE 流式编剧日志、`jobs` 与 `batchQueues`、MV 合成就绪度与历史导出记录。
   - 严格遵守 Official Rules of React：`useAudioPlayback` 中对 `HTMLAudioElement` 事件监听和全局同步使用 `useEffect` 并返回清理函数，所有列表使用稳定唯一业务 ID 作 `key`。
3. **共享原语组件复用**：
   - 全部 7 个 Stage 面板均复用 `SectionCard`、`MetricCard`、`StatusChip`、`FilePickerField`、`IssueAlertList` 与 `AudioTransportBar`，保持一致的 8dp 间距网格、无障碍对比度与视觉语言。

## 4. 关联代码文件清单（双向联动索引）

- [`frontend/vite.config.ts`](../frontend/vite.config.ts)：Vite 构建与 `/api` 长超时反向代理配置
- [`frontend/src/main.tsx`](../frontend/src/main.tsx)：React 19 根入口，注入 MUI `ThemeProvider` 与 `CssBaseline`
- [`frontend/src/StudioApp.tsx`](../frontend/src/StudioApp.tsx)：七阶段音乐 MV 工作台主应用壳与全局跨阶段状态编排中心
- [`frontend/src/theme/m3Theme.ts`](../frontend/src/theme/m3Theme.ts)：Google Material Design 3 浅色 tonal MUI 主题与组件 Token 定义
- [`frontend/src/components/shared/SectionCard.tsx`](../frontend/src/components/shared/SectionCard.tsx)：共享区块容器卡片组件（标题、副标题、操作槽位与统一圆角边框）
- [`frontend/src/components/shared/MetricCard.tsx`](../frontend/src/components/shared/MetricCard.tsx)：共享核心指标数值卡片组件
- [`frontend/src/components/shared/StatusChip.tsx`](../frontend/src/components/shared/StatusChip.tsx)：共享语义状态胶囊徽章组件（支持模式、任务状态与供应商状态）
- [`frontend/src/components/shared/IssueAlertList.tsx`](../frontend/src/components/shared/IssueAlertList.tsx)：共享验证问题与修复建议 MUI Alert 列表组件
- [`frontend/src/components/shared/FilePickerField.tsx`](../frontend/src/components/shared/FilePickerField.tsx)：共享合规 MUI 文件选择输入框封装组件
- [`frontend/src/components/shared/AudioTransportBar.tsx`](../frontend/src/components/shared/AudioTransportBar.tsx)：共享音频播放/暂停、进度拖拽与音轨源切换控制条组件
- [`frontend/src/components/shared/ProviderConfigDialog.tsx`](../frontend/src/components/shared/ProviderConfigDialog.tsx)：共享全局供应商配置与冒烟测试对话框（从 AppBar 工具栏全局触发）
- [`frontend/src/hooks/useAudioPlayback.ts`](../frontend/src/hooks/useAudioPlayback.ts)：音频播放引擎同步 Hook 与时间戳/24fps 帧号格式化辅助函数

## 5. 变更记录（Changelog）

| 日期 | 变更类型 | 变更内容摘要 | 关联提交 / 事故 |
| --- | --- | --- | --- |
| `2026-12-06` | 新增 | 建立 FEAT-11 文档，梳理 React + MUI M3 七阶段工作台架构与共享组件复用体系 | - |
