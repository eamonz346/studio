/**
 * Studio 前端 React 19 根渲染入口文件。
 *
 * 核心功能与职责：
 * - 在 `StrictMode` 下挂载根组件 `StudioApp`
 * - 全局注入 Google Material Design 3 主题 (`m3Theme`) 与 `CssBaseline`
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { CssBaseline, ThemeProvider } from "@mui/material";
import { StudioApp } from "./StudioApp";
import { m3Theme } from "./theme/m3Theme";

const rootElement = document.getElementById("root");
if (!rootElement) {
  throw new Error("Root container element '#root' was not found.");
}

createRoot(rootElement).render(
  <StrictMode>
    <ThemeProvider theme={m3Theme}>
      <CssBaseline />
      <StudioApp />
    </ThemeProvider>
  </StrictMode>
);
