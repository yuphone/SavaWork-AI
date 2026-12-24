/**
 * ESLint 配置（flat config）：JS + TypeScript + Vue 三套推荐规则叠加。
 * 合并质量门要求 lint 全过，规则调整须在此统一修改，不要在代码里零散 disable。
 */
import js from '@eslint/js'
import tseslint from 'typescript-eslint'
import pluginVue from 'eslint-plugin-vue'

export default tseslint.config(
  // 忽略构建产物与依赖目录，只检查源码
  { ignores: ['dist/**', 'dist-electron/**', 'node_modules/**'] },
  // JavaScript 官方推荐规则
  js.configs.recommended,
  // TypeScript 推荐规则（typescript-eslint）
  ...tseslint.configs.recommended,
  // Vue 3 推荐规则（flat 版）
  ...pluginVue.configs['flat/recommended'],
  {
    // .vue 单文件组件专属配置
    files: ['**/*.vue'],
    // .vue 内的 <script lang="ts"> 用 TypeScript 解析器解析
    languageOptions: { parserOptions: { parser: tseslint.parser } },
    rules: {
      // 允许单词组件名（如 App、Login）：桌面应用页面组件无需多词命名防冲突
      'vue/multi-word-component-names': 'off',
      // 属性换行交给 Prettier 排版，ESLint 不再重复约束（下同）
      'vue/max-attributes-per-line': 'off',
      'vue/singleline-html-element-content-newline': 'off',
      'vue/multiline-html-element-content-newline': 'off',
    },
  },
)
