import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 开发模式：纯浏览器 + Python 侧车，一条命令起齐（自动随机 token）：
//   uv run python scripts/dev.py
// 脚本每次启动随机生成 token，同时传给侧车和本代理；代理在服务端注入
// X-GG-Token 头。token 不进浏览器包、不让用户填、不打印。
// 手工分开起时，两边环境变量 GG_AGENT_TOKEN 给同一串即可（仍不用在网页填）。
// 侧车不在 8765 的话，用 GG_AGENT_SIDECAR_URL 指过去。
const sidecar = process.env.GG_AGENT_SIDECAR_URL || "http://127.0.0.1:8765";
const sidecarToken = process.env.GG_AGENT_TOKEN || "";

function proxyEntry() {
  return {
    target: sidecar,
    changeOrigin: false,
    configure: (proxy: { on: (ev: string, cb: (req: { setHeader: (k: string, v: string) => void }) => void) => void }) => {
      proxy.on("proxyReq", (proxyReq) => {
        if (sidecarToken) proxyReq.setHeader("X-GG-Token", sidecarToken);
      });
    },
  };
}

export default defineConfig({
  plugins: [react()],
  // 网页类壁纸 iframe 必须连侧车直连源（独立 origin），不能走同源 1420 代理
  define: {
    __GG_SIDECAR_ORIGIN__: JSON.stringify(new URL(sidecar).origin),
  },
  clearScreen: false,
  server: {
    host: "127.0.0.1",
    port: 1420,
    strictPort: true,
    proxy: {
      "/api": proxyEntry(),
      "/events": proxyEntry(),
      "/health": proxyEntry(),
      "/version": proxyEntry(),
    },
  },
  envPrefix: ["VITE_", "TAURI_"],
  build: {
    target: "es2021",
    minify: !process.env.TAURI_DEBUG ? "esbuild" : false,
    sourcemap: !!process.env.TAURI_DEBUG,
  },
});
