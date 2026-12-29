<script setup lang="ts">
/**
 * 通用模态弹框：半透明遮罩 + 居中面板，内容由默认插槽填充。
 * 组件不自带显隐状态，父级用 v-if 控制挂载/卸载；
 * 点击遮罩空白处发出 close 事件，是否关闭由父级决定
 * （如表单未保存时可拦截）。面板内的按钮行可套 .modalBtns 样式。
 */
defineProps<{
  /** 面板标题；不传则不渲染标题行，内容完全由插槽决定 */
  title?: string
  /** 面板宽度（像素）；不传默认 480，长表单可传更大值 */
  width?: number
}>()
const emit = defineEmits<{
  /** 用户点击遮罩空白处（面板外）时发出，无参数 */
  close: []
}>()
</script>

<template>
  <!-- 遮罩层：.self 修饰符保证只有点中遮罩本身才关闭，点面板内部不误关 -->
  <div class="mask" @click.self="emit('close')">
    <!-- 面板：标题（可选）+ 插槽内容 -->
    <div class="panel" :style="width ? { width: `${width}px` } : undefined">
      <h3 v-if="title">{{ title }}</h3>
      <slot />
    </div>
  </div>
</template>

<style scoped lang="scss">
// 遮罩：铺满窗口并把面板居中，z-index 保证盖住页面内容
.mask {
  position: fixed;
  inset: 0;
  background: rgba(15, 23, 42, 0.45);
  z-index: 60;
  display: flex;
  align-items: center;
  justify-content: center;
}
// 面板：固定宽度但不超过窗口，内容过高时内部滚动
.panel {
  background: #fff;
  border-radius: 16px;
  padding: 22px;
  width: 480px;
  max-width: 92vw;
  max-height: 88vh;
  overflow: auto;
  box-shadow: 0 24px 60px rgba(0, 0, 0, 0.25);
  h3 {
    margin-top: 0;
  }
  // 插槽内的表单控件统一撑满面板宽度，免得每个弹框各写一遍
  :deep(input[type='text']),
  :deep(input:not([type])),
  :deep(input[type='password']),
  :deep(textarea),
  :deep(select) {
    width: 100%;
  }
  :deep(textarea) {
    padding: 10px;
    border: 1px solid #d1d5db;
    border-radius: 8px;
  }
}
// 弹框底部按钮行：居中横排，供插槽内容套用
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>
