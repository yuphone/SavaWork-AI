/**
 * Vite 构建配置：渲染进程（Vue 3）的开发服务器与打包。
 * 主进程/预加载由 tsc 单独编译（见 tsconfig.main.json），不在本配置内。
 */
import { fileURLToPath, URL } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig } from 'vite'

export default defineConfig({
  // Vue 单文件组件编译插件
  plugins: [vue()],
  // 相对路径引用资源：打包后经 file:// 加载本地文件，绝对路径会找不到资源
  base: './',
  resolve: {
    // 路径别名：@ 指渲染层源码、@shared 指三进程共享代码，避免深层相对路径
    alias: {
      '@': fileURLToPath(new URL('./src/renderer', import.meta.url)),
      '@shared': fileURLToPath(new URL('./src/shared', import.meta.url)),
    },
  },
  // 构建产物输出到 dist（主进程打包后从此加载）；chunk 体积告警阈值放宽到 1200KB
  build: { outDir: 'dist', chunkSizeWarningLimit: 1200 },
})
