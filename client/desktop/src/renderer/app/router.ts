/**
 * 全局路由表与登录守卫。
 *
 * 结构分两层：/login 是独立全屏页，不套主布局；其余页面都挂在
 * MainLayout（左侧菜单 + 内容区）之下作为子路由。页面组件一律
 * 动态 import 懒加载，首屏只加载聊天所需的代码，其余模块
 * （插件、自动化、管理、设置等）用到时才下载，避免拖慢启动。
 */
import { createRouter, createWebHashHistory } from 'vue-router'
import { useAuthStore } from '@/features/auth/store'
import MainLayout from './layouts/MainLayout.vue'

/**
 * 路由实例，在 main.ts 注册到应用。
 * 用 hash 历史模式：桌面端以本地文件方式加载页面，没有服务端
 * 做路径回退，hash 路由可避免刷新/直达子路径时找不到文件。
 */
export const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    // 登录页：未登录时的落点，不显示主布局的侧栏
    { path: '/login', component: () => import('@/features/auth/LoginPage.vue') },
    // 首次强制改密页：管理员建号首次登录的门禁页，不套主布局，改完才进主界面
    {
      path: '/change-password',
      component: () => import('@/features/auth/ForceChangePasswordPage.vue'),
    },
    {
      path: '/',
      component: MainLayout,
      children: [
        // 默认子路由：聊天页，应用打开后的首屏
        { path: '', component: () => import('@/features/chat/ChatPage.vue') },
        // 插件 / 连接器 / 技能
        { path: 'plugins', component: () => import('@/features/plugins/PluginsPage.vue') },
        // 自动化定时任务
        { path: 'automation', component: () => import('@/features/automation/AutomationPage.vue') },
        {
          // 我的申请
          path: 'applications',
          component: () => import('@/features/applications/ApplicationsPage.vue'),
        },
        {
          // 站内通知：列表、未读筛选、标记已读/删除与点击跳转
          path: 'notifications',
          component: () => import('@/features/notifications/NotificationsPage.vue'),
        },
        {
          // 管理后台；meta.admin 标记仅管理员可进，由下方守卫拦截
          path: 'admin',
          component: () => import('@/features/admin/AdminPage.vue'),
          meta: { admin: true },
        },
        // 设置（通用 / 个人信息 / 本地能力授权等以 query.tab 区分页签）
        { path: 'settings', component: () => import('@/features/settings/SettingsPage.vue') },
      ],
    },
  ],
})

/**
 * 全局前置守卫：每次导航前做权限检查。
 * 参数 to 为目标路由；返回路径字符串表示重定向，返回 true 放行。
 * 规则：未登录先尝试用 refresh 令牌恢复登录态，恢复不了访问非登录页
 * 一律去登录页；mustChangePassword 为真时一律拦到强制改密页（登录/恢复都算）；
 * 非管理员访问带 meta.admin 的页面退回聊天首页。
 * 注意这只是前端拦截，
 * 真正的权限校验仍在服务端。
 */
router.beforeEach(async (to) => {
  // 登录状态（当前用户、是否管理员）来自 auth store
  const auth = useAuthStore()
  // 启动恢复：未登录时先用主进程保管的 refresh 令牌静默恢复一次，
  // 恢复成功直达目标页，失败才送登录页；已尝试过则不再重试
  if (!auth.user) await auth.restore()
  if (to.path !== '/login' && !auth.user) return '/login'
  // 首次强制改密门禁：标记未清时除改密页外一律拦回改密页，改完才进主界面
  if (auth.mustChangePassword && to.path !== '/change-password') return '/change-password'
  // 不需要改密时访问改密页直接回首页，避免停在无意义的门禁页
  if (to.path === '/change-password' && auth.user && !auth.mustChangePassword) return '/'
  // 已登录再访问登录页直接回首页，避免登录态与界面不一致
  if (to.path === '/login' && auth.user) return '/'
  if (to.meta.admin && !auth.isAdmin) return '/'
  return true
})
