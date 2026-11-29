import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// 构建产物直接落到 Python 包内，由 FastAPI 的 StaticFiles 托管，
// 这样一个 uvicorn 进程就能同时提供接口与界面，无需另开前端服务。
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/diffguard/web",
    emptyOutDir: true,
  },
  server: {
    port: 5173,
    proxy: {
      "/review": "http://127.0.0.1:8000",
      "/health": "http://127.0.0.1:8000",
    },
  },
});
