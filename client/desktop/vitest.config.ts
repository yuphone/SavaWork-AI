/**
 * Vitest 单元测试配置：只测 shared 层纯逻辑（能力、设置、日志规则等），
 * 不启动 Electron；别名与 vite.config.ts 保持一致，保证导入路径写法相同。
 */
import { fileURLToPath, URL } from 'node:url'
import { defineConfig } from 'vitest/config'

export default defineConfig({
  resolve: {
    // 路径别名与构建配置一致，测试里可用 @ / @shared 导入源码
    alias: {
      '@': fileURLToPath(new URL('./src/renderer', import.meta.url)),
      '@shared': fileURLToPath(new URL('./src/shared', import.meta.url)),
    },
  },
  // Node 环境运行（纯逻辑无需 DOM）；只收集 tests 目录下的 .test.ts
  test: { environment: 'node', include: ['tests/**/*.test.ts'] },
})
