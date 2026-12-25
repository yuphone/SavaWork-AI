<script setup lang="ts">
/**
 * 应用内确认弹窗本体：由根组件 App.vue 全局挂载一份。
 *
 * 展示状态来自 confirm.ts 服务的 activeConfirm，调用方只 await
 * confirmDialog(...)，不直接操作本组件。面板复用既有 Modal，
 * 按钮复用全局 primary/ghostBtn 一套（危险操作确认按钮加
 * danger），左上角带与登录页、托盘一致的橙色 SW 标志，
 * 替代 window.confirm 的 Electron 默认图标。
 */
import { computed, onBeforeUnmount, onMounted } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import { activeConfirm, settleConfirm } from '@/components/confirm'

// 国际化取词函数：标题与按钮的缺省文案走 common 语言包
const { t } = useI18n()
// 当前弹窗入参的快捷引用；为 null 时不渲染
const options = computed(() => activeConfirm.value?.options ?? null)
// 标题：调用方传了用调用方的，否则用语言包缺省标题
const title = computed(() => options.value?.title ?? t('common.confirmTitle'))
// 确认按钮文案：调用方传了用调用方的，否则用语言包 common.confirm
const confirmText = computed(() => options.value?.confirmText ?? t('common.confirm'))
// 取消按钮文案：调用方传了用调用方的，否则用语言包 common.cancel
const cancelText = computed(() => options.value?.cancelText ?? t('common.cancel'))

/**
 * 全局按键处理：弹窗打开时 Esc 视为取消、Enter 视为确认，
 * 与原生确认框的键盘习惯一致。参数 e：键盘事件。无返回值。
 */
function onKeydown(e: KeyboardEvent): void {
  if (!activeConfirm.value) return
  if (e.key === 'Escape') settleConfirm(false)
  else if (e.key === 'Enter') settleConfirm(true)
}
// 挂载时注册全局按键监听，卸载时移除，避免重复注册
onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => window.removeEventListener('keydown', onKeydown))
</script>

<template>
  <!-- 有待确认项时才渲染；点遮罩空白处视为取消 -->
  <Modal v-if="options" @close="settleConfirm(false)">
    <!-- 头部：橙色 SW 标志 + 标题 -->
    <div class="confirmHead">
      <div class="swMark">SW</div>
      <h3>{{ title }}</h3>
    </div>
    <!-- 正文：调用方传入的确认事项说明 -->
    <p class="confirmMsg">{{ options.message }}</p>
    <!-- 按钮行：取消 ghostBtn，确认 primary，危险操作确认按钮加 danger -->
    <div class="confirmBtns">
      <button class="ghostBtn" @click="settleConfirm(false)">{{ cancelText }}</button>
      <button
        :class="options.danger ? 'ghostBtn danger' : 'primary'"
        @click="settleConfirm(true)"
      >
        {{ confirmText }}
      </button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
// 头部：SW 标志与标题横排，垂直居中
.confirmHead {
  display: flex;
  align-items: center;
  gap: 12px;
  h3 {
    margin: 0;
  }
}
// SW 标志：橙底白字圆角方块，与登录页、托盘的橙色 SW 一致，仅按弹窗比例缩小
.swMark {
  width: 40px;
  height: 40px;
  flex: none;
  border-radius: 10px;
  background: var(--sw-accent);
  color: #fff;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 15px;
  font-weight: 900;
  letter-spacing: 1px;
}
// 正文：与标题、按钮留出间距，长文案正常换行
.confirmMsg {
  margin: 16px 0 0;
  line-height: 1.7;
  overflow-wrap: break-word;
}
// 按钮行：靠右横排，按钮本身复用全局 primary/ghostBtn 样式
.confirmBtns {
  display: flex;
  gap: 10px;
  justify-content: flex-end;
  margin-top: 22px;
}
</style>
