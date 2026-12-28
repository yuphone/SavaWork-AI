<script setup lang="ts">
/**
 * 发现新版本弹框：应用启动检查到新版时由 App.vue 挂载，
 * 给用户三个选择——立即更新 / 稍后再说 / 跳过此版本。
 * 三种选择都会先关闭弹框并给一条 toast 反馈；「稍后再说」
 * 不落任何状态，下次打开应用会再提醒；「跳过此版本」把版本号
 * 写进设置，之后同一版本不再提醒（判断在 @shared/settings）。
 */
import { onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import { desktop } from '@/lib/desktop'
import { useDemoStore } from '@/lib/demo/store'
import { useSettingsStore } from '@/features/settings/store'

const props = defineProps<{
  /** 新版本号（不带 v 前缀），用于标题展示与「跳过此版本」的记录 */
  version: string
  /** 更新说明；更新源未提供时为 undefined，模板里有兜底文案 */
  notes?: string | undefined
}>()
const emit = defineEmits<{
  /** 请求关闭弹框（三种选择及点遮罩时发出），父级据此卸载组件 */
  close: []
}>()
// 国际化取词函数：弹框与 toast 文案走 shell 语言包，随语言切换刷新
const { t } = useI18n()
// demo store 提供全局 toast 提示
const demo = useDemoStore()
// 设置 store：写入「跳过的版本号」并持久化
const store = useSettingsStore()

// 下载进度百分比：null 表示尚未开始下载，0–100 表示下载中（进度条展示）
const downloadPercent = ref<number | null>(null)
// 取消进度订阅函数：下载结束或组件卸载时调用，防监听泄漏
let unsubscribeProgress: (() => void) | null = null
onBeforeUnmount(() => unsubscribeProgress?.())

/**
 * 立即更新：弹框内显示下载进度条并禁用三个按钮防重复触发，
 * 调主进程下载更新包；下载成功后由主进程重启升级（弹框随应用退出），
 * 失败（无更新源、网络问题等）恢复按钮并补一条失败提示。
 */
async function updateNow(): Promise<void> {
  if (downloadPercent.value !== null) return
  downloadPercent.value = 0
  unsubscribeProgress = desktop.onUpdateProgress((progress) => {
    downloadPercent.value = progress.percent
  })
  const ok = await desktop.downloadUpdate()
  unsubscribeProgress?.()
  unsubscribeProgress = null
  if (!ok) {
    downloadPercent.value = null
    demo.toast(t('shell.toastUpdateDownloadFailed'))
  }
}
/** 稍后再说：仅关弹框，不记录状态，下次启动检查到新版仍会提醒 */
function later(): void {
  emit('close')
  demo.toast(t('shell.toastUpdateLater'))
}
/**
 * 跳过此版本：把当前新版本号写入设置后再关弹框，
 * 之后启动检查到同一版本不再弹框，更高版本仍会提醒。
 */
async function skip(): Promise<void> {
  await store.update({ skippedVersion: props.version })
  emit('close')
  demo.toast(t('shell.toastUpdateSkipped', { version: props.version }))
}
</script>

<template>
  <!-- 复用通用弹框；点遮罩关闭等同「稍后再说」，下次打开再提醒 -->
  <Modal :title="t('shell.updateTitle', { version })" @close="emit('close')">
    <!-- 更新说明：无说明时用兜底文案，并告知签名校验与服务端地址保留 -->
    <p class="muted" style="line-height: 1.7">
      {{ t('shell.updateNotes', { notes: notes || t('shell.updateNotesFallback') }) }}<br>
      {{ t('shell.updateSignedNote') }}
    </p>
    <!-- 下载进度：点立即更新后显示，百分比随主进程推送刷新 -->
    <div v-if="downloadPercent !== null" class="progressWrap">
      <div class="progressBar">
        <div class="progressFill" :style="{ width: `${downloadPercent}%` }" />
      </div>
      <p class="muted progressText">
        {{ t('shell.updateDownloading', { percent: downloadPercent }) }}
      </p>
    </div>
    <!-- 三个操作：立即更新为主按钮，另两个为次级按钮；下载中全部禁用防重复触发 -->
    <div class="modalBtns">
      <button class="primary" :disabled="downloadPercent !== null" @click="updateNow">
        {{ t('shell.updateNow') }}
      </button>
      <button class="ghostBtn" :disabled="downloadPercent !== null" @click="later">
        {{ t('shell.updateLater') }}
      </button>
      <button class="ghostBtn" :disabled="downloadPercent !== null" @click="skip">
        {{ t('shell.updateSkip') }}
      </button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
// 下载进度区：进度条与百分比文案，颜色跟随主题变量
.progressWrap {
  margin-top: 16px;
}
.progressBar {
  height: 8px;
  border-radius: 4px;
  background: var(--sw-selected);
  overflow: hidden;
}
.progressFill {
  height: 100%;
  background: var(--sw-accent);
  transition: width 0.3s ease;
}
.progressText {
  margin-top: 8px;
  text-align: center;
}
// 底部按钮行：居中横排
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>
