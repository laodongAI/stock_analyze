import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { fileURLToPath, URL } from "node:url";

// 构建产物输出到 backend/server/dist，FastAPI GET / 直接 serve（未构建时回退旧前端）
export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  server: {
    port: 5173,
    proxy: { "/api/v1/risk/policies": { target: "http://127.0.0.1:8000" }, "/api/v1/risk/watch": { target: "http://127.0.0.1:8000", ws:true }, "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
  build: {
    outDir: "../backend/server/dist", emptyOutDir: true, chunkSizeWarningLimit: 1500,
    // vendor 分包（性能优化）：echarts/element-plus 独立 chunk，业务代码改动
    // 不再使千KB级 vendor 失效——回访用户命中浏览器缓存
    rollupOptions: {
      output: {
        manualChunks: {
          echarts: ["echarts/core", "echarts/charts", "echarts/components", "echarts/renderers"],
          "element-plus": ["element-plus"],
        },
      },
    },
  },
});
