/**
 * Studio 前端 Vite 开发服务器与构建配置文件。
 *
 * 核心功能与职责：
 * - 配置 React 插件与本地开发主机端口 (`127.0.0.1:5173`)
 * - 代理 `/api` 请求至后端 FastAPI (`127.0.0.1:8000`) 并设置 300s 长超时支持流式编剧
 *
 * 关联功能文档：
 * - features/11-frontend-m3-workbench-and-shared-ui.md
 */

import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": {
        target: "http://127.0.0.1:8000",
        changeOrigin: true,
        timeout: 300000,
        proxyTimeout: 300000,
      },
    },
  },
});
