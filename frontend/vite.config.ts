import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发模式：纯浏览器 + Python 侧车。先起侧车：
//   GG_AGENT_WORKSPACE=~/GG-Agent GG_AGENT_PORT=8765 GG_AGENT_TOKEN=<自己定> python -m gg_agent.server
// 再 npm run dev。下面的代理把 /api、/events 转到侧车，页面里不用管跨源；
// token 在页面顶部/设置页填，或启动 Vite 时给 VITE_GG_TOKEN。
// 侧车不在 8765 的话，用 GG_AGENT_SIDECAR_URL 指过去。
const sidecar = process.env.GG_AGENT_SIDECAR_URL || "http://127.0.0.1:8765";

export default defineConfig({
  plugins: [react()],
  clearScreen: false,
  server: {
    host: "127.0.0.1",
    port: 1420,
    strictPort: true,
    proxy: {
      "/api": { target: sidecar, changeOrigin: false },
      "/events": { target: sidecar, changeOrigin: false },
      "/health": { target: sidecar, changeOrigin: false },
      "/version": { target: sidecar, changeOrigin: false },
    },
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    target: "es2021",
    minify: !process.env.TAURI_DEBUG ? "esbuild" : false,
    sourcemap: !!process.env.TAURI_DEBUG,
  },
});
