<script setup lang="ts">
/**
 * 登录后主布局：左侧菜单栏 + 右侧内容区（子路由在此渲染）。
 *
 * 菜单分三段：上段是所有人可见的常用入口（新建任务/聊天、插件、
 * 自动化、我的申请、通知，通知带未读数角标）；中段「管理」仅管理员可见，带待处理数角标；
 * 下段靠底的是当前用户（进个人信息）与设置。侧栏可收起为
 * 图标列（mini 态，由标题栏开关切换），收起时只留图标、
 * 悬停靠 title 提示名称。设置页用 query.tab 区分页签，
 * 因此用户行与设置行的选中态要连同 tab 一起判断。
 */
import { onMounted, onUnmounted, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import AppIcon from '@/components/AppIcon.vue'
import { useAuthStore } from '@/features/auth/store'
import { useNotificationsStore } from '@/features/notifications/store'
import { useDemoStore } from '@/lib/demo/store'

// 国际化取词函数：品牌、菜单与角色文案走 shell 语言包，随语言切换刷新
const { t } = useI18n()
// 当前路由：判断菜单选中态
const route = useRoute()
// 路由实例：菜单点击时跳转
const router = useRouter()
// 登录状态：是否管理员、当前用户姓名
const auth = useAuthStore()
// 演示数据 store：侧栏收起状态
const demo = useDemoStore()
// 通知 store：未读角标数字与 SSE 实时订阅（登录后启动、退出后停止）
const notifications = useNotificationsStore()
// 进主布局时刷新管理员待审批角标（真实接口计数）
onMounted(() => void auth.refreshPendingApplyCount())
// 通知订阅随登录态启停：登录（或恢复登录态）后启动 SSE 长连接并校准未读角标，
// 退出登录后立即断开并清角标，避免换账号串通知；immediate 覆盖进布局时已登录的情况
watch(
  () => auth.user?.id,
  (userId) => {
    if (userId) notifications.start()
    else notifications.stop()
  },
  { immediate: true },
)
// 主布局卸载（退出到登录页等）时断开通知长连接，不留后台连接
onUnmounted(() => notifications.stop())

/**
 * 上段常用菜单项：path 为目标路由，icon 为 AppIcon 图标名，
 * labelKey 为 shell 语言包中的文案键（模板里经 t() 取词，
 * 展开时显示为菜单文字、收起时作悬停提示），
 * 存键名而非写死文案，切换语言时菜单随之刷新。
 */
const nav = [
  { path: '/', icon: 'plus', labelKey: 'shell.navNewChat' },
  { path: '/plugins', icon: 'grid', labelKey: 'shell.navPlugins' },
  { path: '/automation', icon: 'clock', labelKey: 'shell.navAutomation' },
  { path: '/applications', icon: 'mail', labelKey: 'shell.navApplications' },
]
/**
 * 菜单跳转。
 * @param path 目标路由路径
 */
function go(path: string): void {
  void router.push(path)
}
/**
 * 判断菜单项是否处于当前页（决定高亮）。
 * 首页 '/' 必须精确匹配，否则所有路径都以 '/' 开头会全亮；
 * 其余项用前缀匹配，子页面下父菜单仍保持高亮。
 * @param path 菜单项的路由路径
 * @returns 是否高亮该菜单项
 */
function isOn(path: string): boolean {
  return path === '/' ? route.path === '/' : route.path.startsWith(path)
}
</script>

<template>
  <!-- 主布局骨架：左菜单 + 右内容 -->
  <div class="shell">
    <!-- 左侧菜单栏：mini 类为收起的图标列形态 -->
    <aside class="sidebar" :class="{ mini: demo.sidebarMini }">
      <!-- 品牌区：收起时只显示「随」字，标语随之隐藏 -->
      <div class="logo">{{ demo.sidebarMini ? t('shell.brandShort') : t('shell.brand') }}</div>
      <div v-show="!demo.sidebarMini" class="slogan">{{ t('shell.slogan') }}</div>
      <!-- 上段常用菜单：收起时隐藏文字只留图标 -->
      <button
        v-for="n in nav"
        :key="n.path"
        class="nav"
        :class="{ on: isOn(n.path) }"
        :title="t(n.labelKey)"
        @click="go(n.path)"
      >
        <AppIcon :name="n.icon" /><span v-show="!demo.sidebarMini">{{ t(n.labelKey) }}</span>
      </button>
      <!-- 通知入口：所有人可见；有未读通知时显示未读数角标（与管理角标同一样式） -->
      <button
        class="nav"
        :class="{ on: isOn('/notifications') }"
        :title="t('shell.navNotifications')"
        @click="go('/notifications')"
      >
        <AppIcon name="bell" />
        <span v-show="!demo.sidebarMini">{{ t('shell.navNotifications') }}</span>
        <span v-if="notifications.unreadCount" class="navBadge">
          {{ notifications.unreadCount > 99 ? '99+' : notifications.unreadCount }}
        </span>
      </button>
      <!-- 管理入口：仅管理员可见；有待处理事项时显示数量角标 -->
      <button
        v-if="auth.isAdmin"
        class="nav"
        :class="{ on: isOn('/admin') }"
        :title="t('shell.navAdmin')"
        @click="go('/admin')"
      >
        <AppIcon name="shield" />
        <span v-show="!demo.sidebarMini">{{ t('shell.navAdmin') }}</span>
        <span v-if="auth.pendingApplyCount" class="navBadge">{{ auth.pendingApplyCount }}</span>
      </button>
      <!-- 当前用户行：靠 margin-top:auto 沉底，点击进设置-个人信息页签 -->
      <button
        class="nav userRow"
        :class="{ on: route.path === '/settings' && route.query.tab === 'profile' }"
        :title="
          t('shell.userWithRole', {
            name: auth.user?.name ?? '',
            role: t(auth.isAdmin ? 'shell.roleAdmin' : 'shell.roleEmployee'),
          })
        "
        @click="router.push({ path: '/settings', query: { tab: 'profile' } })"
      >
        <AppIcon name="user" />
        <span v-show="!demo.sidebarMini">{{
          t('shell.userWithRole', {
            name: auth.user?.name ?? '',
            role: t(auth.isAdmin ? 'shell.roleAdmin' : 'shell.roleEmployee'),
          })
        }}</span>
      </button>
      <!-- 设置入口：进设置-通用页签；停留在个人信息页签时不高亮本行 -->
      <button
        class="nav"
        :class="{ on: route.path === '/settings' && route.query.tab !== 'profile' }"
        :title="t('shell.navSettings')"
        @click="router.push({ path: '/settings', query: { tab: 'general' } })"
      >
        <AppIcon name="gear" /><span v-show="!demo.sidebarMini">{{ t('shell.navSettings') }}</span>
      </button>
    </aside>
    <!-- 右侧内容区：子路由页面在此渲染 -->
    <main class="main"><RouterView /></main>
  </div>
</template>

<style scoped lang="scss">
// 布局骨架：横向排布，占满窗口
.shell {
  display: flex;
  height: 100%;
  width: 100%;
  min-width: 0;
}
// 左侧菜单栏：展开宽 210px，收起（.mini）变 64px 图标列，宽度变化带过渡
.sidebar {
  width: 210px;
  flex: none;
  transition: width 0.2s;
  overflow: hidden;
  font-size: 13px;
  background: var(--sw-sidebar-bg);
  color: #374151;
  border-right: 1px solid var(--sw-border);
  padding: 18px 12px;
  display: flex;
  flex-direction: column;
  gap: 6px;
  // 品牌字与标语
  .logo {
    font-size: 22px;
    font-weight: 800;
    color: var(--sw-text-strong);
    padding: 4px 10px 2px;
    white-space: nowrap;
  }
  .slogan {
    font-size: 12px;
    color: #9aa3b2;
    padding: 0 10px 16px;
    // 英文标语较长，允许折行完整显示，不再单行截断（中文仍一行）
    line-height: 1.45;
    overflow-wrap: break-word;
  }
  // 菜单项：无边框按钮，悬停浅底、选中（.on）深底加粗
  .nav {
    border: 0;
    background: transparent;
    color: var(--sw-text);
    text-align: left;
    padding: 9px 12px;
    border-radius: 10px;
    font-size: 14px;
    height: auto;
    display: flex;
    align-items: center;
    gap: 8px;
    justify-content: flex-start;
    white-space: nowrap;
    // 菜单文字过长（如英文 Plugins / Connectors / Skills）时省略号截断，
    // 完整名称在按钮 title 悬停提示里；图标不被挤压变形
    span {
      min-width: 0;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    :deep(svg) {
      flex: none;
    }
    &:hover {
      background: var(--sw-sidebar-hover);
      color: var(--sw-text-strong);
    }
    &.on {
      background: var(--sw-selected);
      color: var(--sw-text-strong);
      font-weight: 700;
    }
  }
  // 用户行沉底，与上方菜单拉开距离
  .userRow {
    margin-top: auto;
    padding: 12px 10px;
    font-size: 13px;
  }
  // 待处理数角标：红色胶囊
  .navBadge {
    // 角标不参与文字截断、始终完整显示
    flex: none;
    background: var(--sw-danger);
    color: #fff;
    border-radius: 999px;
    padding: 0 7px;
    font-size: 11px;
    font-weight: 700;
    line-height: 18px;
  }
  // 收起态：图标居中，角标改为悬浮在图标右上角
  &.mini {
    width: 64px;
    padding: 18px 8px;
    align-items: center;
    .logo {
      font-size: 20px;
      padding: 4px 0 10px;
      text-align: center;
    }
    .nav {
      justify-content: center;
      padding: 11px 0;
      width: 44px;
    }
    .navBadge {
      position: absolute;
      margin: -18px -30px 0 0;
    }
  }
}
// 右侧内容区：撑满剩余宽度，横向不溢出
.main {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
  background: #fff;
  overflow-x: hidden;
}
</style>
