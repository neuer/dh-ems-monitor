import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [vue()],
  build: {
    // ECharts 已经模块化并只在趋势组件路由懒加载；当前块约 520 KiB
    // （gzip 175 KiB）。阈值保留 30 KiB 余量，未来增长仍会重新告警。
    chunkSizeWarningLimit: 550,
    // 本地/CI 排障用 hidden sourcemap：生成 .map 但产物不引用它。
    // 生产镜像构建时 deploy/nginx/Dockerfile 会在打包后删除全部 .map，
    // nginx 另对 *.map 请求一律 404 兜底，源码不会随产物外泄。
    sourcemap: "hidden",
  },
  server: {
    proxy: {
      "/api": {
        // 容器内 dev 默认指向 compose 服务名;宿主机直跑 `npm run dev` 时
        // 用 VITE_API_TARGET 指向暴露的 API 端口(如 http://127.0.0.1:38000)。
        target: process.env.VITE_API_TARGET || "http://api:8000",
        changeOrigin: true,
        ws: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.spec.js", "tests/**/*.spec.mjs"],
  },
});
