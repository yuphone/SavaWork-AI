<script setup lang="ts">
/**
 * 应用根组件：窗口外壳（自绘标题栏 + 路由内容区 + 底部状态栏），
 * 以及全局浮层——新版本提醒弹框、应用内确认弹窗与 toast 提示。
 *
 * 标题栏按平台分工：macOS 用原生红黄绿按钮（主进程 hiddenInset
 * 嵌入标题栏左侧），这里只留出位置；Windows/Linux 为无边框窗口，
 * 最小化/最大化/关闭按钮在此自绘并经 desktop 桥接调主进程。
 * 侧栏收起/展开开关也放在标题栏，登录页没有侧栏故隐藏。
 * 启动时在此检查一次更新：有新版每次打开提醒一次，
 * 无新版不打扰，用户跳过的版本不再提醒。
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute } from 'vue-router'
import { useDemoStore } from '@/lib/demo/store'
import { useChatStore } from '@/features/chat/store'
import { useModelsStore } from '@/features/chat/modelStore'
import { shouldRemindUpdate } from '@shared/settings'
import UpdatePrompt from '@/components/UpdatePrompt.vue'
import ConfirmDialog from '@/components/ConfirmDialog.vue'
import { useSettingsStore } from '@/features/settings/store'
import { desktop } from '@/lib/desktop'
// 国际化取词函数：标题栏与状态栏文案走 shell/common 语言包，随语言切换刷新
const { t } = useI18n()
// 演示数据 store：侧栏收起状态与全局 toast 文案（当前模型已接真实接口）
const demo = useDemoStore()
// 可用模型 store：状态栏当前模型名与聊天输入框下拉同一份 GET /models 数据
const modelsStore = useModelsStore()
// 聊天 store：模板末尾隐藏引用其 mode 以保持响应式订阅
const chat = useChatStore()
// 当前路由：用于判断是否在登录页
const route = useRoute()
// 登录页没有侧栏，不显示侧栏缩放开关
const showSideToggle = computed(() => route.path !== '/login')
// 沙箱 preload 里 process.platform 可能拿不到，用 UA 兜底判断 macOS
const isMac = desktop.platform === 'darwin' || /Macintosh|Mac OS X/.test(navigator.userAgent)
// 是否自绘窗口控制按钮：仅 Windows/Linux 需要，macOS 用原生红黄绿
const showWinBtns = desktop.platform === 'win32' || desktop.platform === 'linux'
// 设置 store：状态栏的工作区路径、版本号，以及更新提醒的判断依据
const settingsStore = useSettingsStore()
/**
 * 待展示的新版本信息；null 表示不弹提醒。
 * version 为新版本号，notes 为更新说明（更新源未提供时缺省）。
 */
const updatePrompt = ref<{ version: string; notes?: string } | null>(null)
// 启动检查更新：有新版每次打开提醒一次、无新版不打扰、跳过的版本不再提醒
onMounted(async () => {
  // 先加载设置（更新通道、已跳过版本），再检查更新并决定是否提醒
  await settingsStore.load()
  // r 为主进程返回的检查结果（状态、版本号、更新说明）
  const r = await desktop.checkUpdate()
  if (settingsStore.settings && shouldRemindUpdate(r, settingsStore.settings) && r.version) {
    updatePrompt.value = { version: r.version, ...(r.notes ? { notes: r.notes } : {}) }
  }
})
</script>

<template>
  <!-- 窗口外壳：纵向排布标题栏、内容区、状态栏 -->
  <div class="win">
    <!-- 自绘标题栏：整条可拖动窗口（样式里 -webkit-app-region: drag），按钮除外 -->
    <div class="titlebar" :class="{ mac: isMac }">
      <!-- 侧栏收起/展开开关：图标左侧填充块表示当前为展开态 -->
      <button
        v-if="showSideToggle"
        class="sideToggle"
        :title="t('shell.toggleSidebar')"
        :aria-label="t('shell.toggleSidebar')"
        @click="demo.sidebarMini = !demo.sidebarMini"
      >
        <svg
          width="18"
          height="18"
          viewBox="0 0 24 24"
          fill="none"
          stroke="#374151"
          stroke-width="1.8"
        >
          <rect x="3" y="4" width="18" height="16" rx="3" />
          <path
            v-if="!demo.sidebarMini"
            d="M6 4h3.5v16H6a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3z"
            fill="#374151"
            stroke="none"
          />
        </svg>
      </button>
      <b>{{ t('shell.brandFull') }}</b>
      <!-- Windows/Linux 自绘窗口按钮：最小化 / 最大化还原 / 关闭 -->
      <span v-if="showWinBtns" class="winBtns">
        <button :title="t('shell.minimize')" :aria-label="t('shell.minimize')" @click="desktop.windowMinimize()">
          &#8722;
        </button>
        <button
          :title="t('shell.maximizeRestore')"
          :aria-label="t('shell.maximizeRestore')"
          @click="desktop.windowToggleMaximize()"
        >
          &#9633;
        </button>
        <button class="close" :title="t('common.close')" :aria-label="t('common.close')" @click="desktop.windowClose()">
          &#10005;
        </button>
      </span>
    </div>
    <!-- 路由内容区：登录页或主布局在此渲染 -->
    <div class="winBody"><RouterView /></div>
    <!-- 底部状态栏：连接状态、工作区、当前模型、快捷键提示与版本号 -->
    <div class="statusbar">
      <span>{{ t('shell.statusConnected') }}</span>
      <span>{{ t('shell.statusWorkspace', { path: settingsStore.settings?.workDir ?? '~/SavaWork' }) }}</span>
      <span>{{ t('shell.statusModel', { model: modelsStore.selectedName || t('chat.modelNone') }) }}</span>
      <span style="margin-left: auto">{{ t('shell.statusShortcuts') }}</span>
      <span>v{{ settingsStore.appVersion || '0.1.0' }}</span>
    </div>
    <!-- 新版本提醒弹框：检查到应提醒的新版时出现，关闭后本次不再弹 -->
    <UpdatePrompt
      v-if="updatePrompt"
      :version="updatePrompt.version"
      :notes="updatePrompt.notes"
      @close="updatePrompt = null"
    />
    <!-- 应用内确认弹窗：全局一份，confirmDialog 服务驱动，替代原生确认框 -->
    <ConfirmDialog />
    <!-- 全局 toast：右下角短暂提示，文案由 demo store 控制显隐 -->
    <div v-if="demo.toastText" class="toast">{{ demo.toastText }}</div>
    <!-- 隐藏占位：引用 chat.mode 保持订阅，不实际展示 -->
    <span v-show="false">{{ chat.mode }}</span>
  </div>
</template>

<style scoped lang="scss">
// 窗口外壳：占满窗口高度，纵向排布且不让整体滚动
.win {
  height: 100%;
  background: #fff;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
// 自绘标题栏：整条可拖动窗口，按钮区域不可拖动以便点击
.titlebar {
  height: 42px;
  background: #f5f4f1;
  border-bottom: 1px solid #eceae6;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 0 14px;
  font-size: 13px;
  color: #374151;
  flex: none;
  -webkit-app-region: drag;
  &.mac {
    padding-left: 84px;
  } /* 给原生红黄绿留位，不再自绘假圆点 */
  button {
    -webkit-app-region: no-drag;
  }
  // Windows/Linux 窗口按钮组：靠右，关闭按钮悬停变红
  .winBtns {
    margin-left: auto;
    display: inline-flex;
    gap: 2px;
    button {
      border: 0;
      background: transparent;
      width: 42px;
      height: 30px;
      border-radius: 6px;
      font-size: 13px;
      color: #4b5563;
      cursor: pointer;
      &:hover {
        background: #e8e6e1;
      }
      &.close:hover {
        background: #e81123;
        color: #fff;
      }
    }
  }
}
// 侧栏收起/展开开关：无边框图标按钮
.sideToggle {
  border: 0;
  background: transparent;
  cursor: pointer;
  padding: 5px;
  height: auto;
  border-radius: 7px;
  display: flex;
  align-items: center;
  &:hover {
    background: #dfe3e8;
  }
}
// 路由内容区：撑满标题栏与状态栏之间的剩余高度
.winBody {
  flex: 1;
  min-height: 0;
  display: flex;
}
// 底部状态栏：固定高度、弱化文字色
.statusbar {
  height: 26px;
  background: #f5f4f1;
  color: #8a94a6;
  border-top: 1px solid #eceae6;
  font-size: 12px;
  display: flex;
  align-items: center;
  gap: 18px;
  padding: 0 12px;
  flex: none;
}
// 全局 toast：固定在右下角的深色提示条
.toast {
  position: fixed;
  right: 22px;
  bottom: 40px;
  background: #111827;
  color: #fff;
  padding: 12px 17px;
  border-radius: 10px;
  z-index: 99;
  font-size: 13px;
  box-shadow: 0 10px 30px rgba(0, 0, 0, 0.25);
}
</style>
