<script setup lang="ts">
/**
 * 插件域自绘下拉：替代原生 select，避免蓝色高亮与页面风格不一致
 * （与聊天模型/工作区/权限三处自绘菜单同一口径：选中浅橙底
 * 加橙色勾选）。按钮复用既有 ghostBtn 样式，不自创按钮样式；
 * 选项由父级传入已取词文案，本组件不持有业务状态。
 * 点击外部或按 Esc 关闭；选中后发出 update:modelValue 并关闭。
 */
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'

/** 下拉选项：value 为稳定枚举值，label 为当前语言展示文案。 */
export interface PluginDropdownOption {
  /** 选项稳定值，选中时原样回传父级。 */
  value: string
  /** 选项展示文案，父级按当前语言取词后传入。 */
  label: string
}

const props = defineProps<{
  /** 当前选中值，须与 options 中某一项 value 一致。 */
  modelValue: string
  /** 全部选项，顺序即展示顺序。 */
  options: PluginDropdownOption[]
  /** 无障碍名称，说明这个下拉控制什么。 */
  label: string
  /** 是否禁用；禁用时不可展开。 */
  disabled?: boolean
}>()
const emit = defineEmits<{
  /** 用户选中新选项时发出，参数为选项 value。 */
  'update:modelValue': [string]
}>()

// open：菜单是否展开
const open = ref(false)
// rootEl：组件根元素引用，判断点击是否落在组件外
const rootEl = ref<HTMLElement | null>(null)
// selectedLabel：当前选中项文案；值不在选项中时回落原值展示，不空白
const selectedLabel = computed(
  () => props.options.find((option) => option.value === props.modelValue)?.label ?? props.modelValue,
)

/**
 * 选中一个选项：回传 value 并关闭菜单。
 * @param value 选项稳定值。
 */
function choose(value: string): void {
  emit('update:modelValue', value)
  open.value = false
}

/**
 * 文档级点击处理：点在组件外时关闭菜单。
 * @param event 文档点击事件。
 */
function onDocumentClick(event: MouseEvent): void {
  if (rootEl.value && !rootEl.value.contains(event.target as Node)) open.value = false
}

/**
 * 文档级按键处理：Esc 关闭菜单。
 * @param event 文档按键事件。
 */
function onDocumentKeydown(event: KeyboardEvent): void {
  if (event.key === 'Escape') open.value = false
}

// 挂载后监听文档点击/按键实现点外关闭，卸载时移除防泄漏
onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onDocumentKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onDocumentKeydown)
})
</script>

<template>
  <!-- 自绘下拉根：按钮复用 ghostBtn，菜单绝对定位在按钮下方 -->
  <div ref="rootEl" class="pluginDropdown">
    <button
      type="button"
      class="ghostBtn dropdownBtn"
      :disabled="disabled"
      :aria-label="label"
      :aria-expanded="open"
      aria-haspopup="listbox"
      @click="open = !open"
    >
      <span>{{ selectedLabel }}</span>
      <span class="dropdownCaret" aria-hidden="true">▾</span>
    </button>
    <!-- 选项菜单：选中项浅橙底加橙色勾选，与聊天自绘菜单一致 -->
    <div v-if="open" class="dropdownMenu" role="listbox" :aria-label="label">
      <button
        v-for="option in options"
        :key="option.value"
        type="button"
        class="dropdownItem"
        :class="{ selected: option.value === modelValue }"
        role="option"
        :aria-selected="option.value === modelValue"
        @click="choose(option.value)"
      >
        <span>{{ option.label }}</span>
        <span v-if="option.value === modelValue" class="dropdownCheck" aria-hidden="true">✓</span>
      </button>
    </div>
  </div>
</template>

<style scoped lang="scss">
// 下拉根：相对定位承载绝对定位菜单，宽度随内容
.pluginDropdown {
  position: relative;
  display: inline-block;
}
// 下拉按钮：复用 ghostBtn 本体，只补内部横排间距
.dropdownBtn {
  gap: 8px;
  min-width: 140px;
  justify-content: space-between;
}
// 下拉箭头：弱化颜色，不抢正文
.dropdownCaret {
  color: var(--sw-muted);
  font-size: 12px;
}
// 选项菜单：白底圆角浮层，盖住下方卡片
.dropdownMenu {
  position: absolute;
  top: calc(100% + 6px);
  left: 0;
  z-index: 40;
  min-width: 100%;
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 12px;
  box-shadow: 0 12px 32px #1f29371f;
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
// 选项行：无边框左对齐，悬停浅灰；高度与全局按钮一致
.dropdownItem {
  border: 0;
  justify-content: space-between;
  gap: 12px;
  white-space: nowrap;
  // 选中项：浅橙底加橙色勾选（与聊天自绘菜单同一口径）
  &.selected {
    background: #fff3e8;
    font-weight: 600;
  }
}
// 选中勾选：品牌橙色
.dropdownCheck {
  color: var(--sw-accent);
  font-weight: 700;
}
</style>
