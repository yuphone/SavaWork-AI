/**
 * 渲染进程入口：创建 Vue 应用并挂载到 index.html 的 #app 节点。
 *
 * 这里只做全局插件装配，不写业务逻辑：状态管理（Pinia）、路由、
 * 国际化、Element Plus 组件库、服务端数据缓存（TanStack Query）
 * 都在此统一注册，各功能模块直接取用，不再重复初始化。
 * 全局样式与 Element Plus 样式也在此引入，保证首屏渲染前样式就绪。
 *
 * Element Plus 自带文案（分页、日期选择等）经 ElConfigProvider 随
 * 界面语言切换：根组件监听 i18n 当前语言，中文传 zhCn、英文传 en，
 * 用户在设置里切换语言时组件文案即时跟随，不需重启。
 */
import { VueQueryPlugin } from '@tanstack/vue-query'
import ElementPlus, { ElConfigProvider } from 'element-plus'
import 'element-plus/dist/index.css'
import en from 'element-plus/es/locale/lang/en'
import zhCn from 'element-plus/es/locale/lang/zh-cn'
import { createPinia } from 'pinia'
import { computed, createApp, defineComponent, h, type Component } from 'vue'
import App from './App.vue'
import { router } from './app/router'
import { i18n } from './i18n'
import './styles/global.scss'

/**
 * 根组件：用 ElConfigProvider 包裹 App，把 Element Plus 语言
 * 与界面语言绑定；界面语言变化时 computed 自动重算、组件文案即时切换。
 */
const AppRoot = defineComponent({
  name: 'AppRoot',
  setup() {
    // Element Plus 当前语言包：界面中文用 zhCn，其余用 en（与 i18n 解析规则一致）
    const elLocale = computed(() => (i18n.global.locale.value === 'zh-CN' ? zhCn : en))
    // ElConfigProvider 的 props 类型与 h() 泛型在 exactOptionalPropertyTypes 下不兼容，按 Component 传入（运行时行为不变）
    return () =>
      h(ElConfigProvider as Component, { locale: elLocale.value }, { default: () => h(App) })
  },
})

// 链式注册插件后挂载根组件；先状态与路由，再国际化、UI 与数据层
createApp(AppRoot)
  .use(createPinia())
  .use(router)
  .use(i18n)
  .use(ElementPlus)
  .use(VueQueryPlugin)
  .mount('#app')
