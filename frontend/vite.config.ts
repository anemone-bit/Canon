import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 产物直接落进 Python 包里，随包分发；部署机不装 Node。
export default defineConfig(({ command }) => ({
  plugins: [vue()],
  // 构建产物由后端挂在 /static/dist/ 下（spa.py），index.html 里的资源引用
  // 必须带这个前缀；但开发服务器不必继承它——dev 直接用 /，
  // 开发地址就是 localhost:5173/，和生产看到的地址形态一致。
  base: command === 'build' ? '/static/dist/' : '/',
  resolve: {
    alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) },
  },
  build: {
    outDir: fileURLToPath(new URL('../src/canon/web/static/dist', import.meta.url)),
    emptyOutDir: true,
    // cytoscape 与 mermaid 都是懒加载分块，不进主 bundle。
    chunkSizeWarningLimit: 1200,
  },
  server: {
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8000',
      '/asset': 'http://127.0.0.1:8000',
    },
  },
}))
