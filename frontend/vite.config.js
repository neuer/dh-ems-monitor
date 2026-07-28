import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [vue()],
  build: {
    // ECharts 已经模块化并只在趋势组件路由懒加载；当前块约 520 KiB
    // （gzip 175 KiB）。阈值保留 30 KiB 余量，未来增长仍会重新告警。
    chunkSizeWarningLimit: 550,
    // 生产排障用 hidden sourcemap：生成 .map 文件但产物不引用它。
    sourcemap: "hidden",
  },
  server: {
    proxy: {
      "/api": {
        target: "http://api:8000",
        changeOrigin: true,
        ws: true,
      },
    },
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.spec.js"],
  },
});
