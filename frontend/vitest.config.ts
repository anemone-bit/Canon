import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'

// 单独一份：vitest 自带的 vite 版本与项目里的不是同一个，
// 混在 vite.config.ts 里会让 vue-tsc 在两套 Plugin 类型之间打架。
export default defineConfig({
  plugins: [vue()],
  test: {
    environment: 'jsdom',
    globals: true,
    include: ['src/**/*.spec.ts'],
  },
})
