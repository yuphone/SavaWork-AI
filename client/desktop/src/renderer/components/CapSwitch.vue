<script setup lang="ts">
/**
 * 胶囊开关：本地能力授权等「允许 / 关闭」场景的统一开关控件
 * （52×28、开启态橙色）。组件本身不持有状态：当前开/关由父级
 * 通过 on 传入，用户点击只发出 toggle 事件，是否真的切换
 * （如需先弹确认、写审计日志）由父级决定。
 */
defineProps<{
  /** 当前是否开启；true 显示橙色开启态，滑块靠右 */
  on: boolean
  /** 开关的无障碍名称，同时用作悬停提示，应写清控制的是哪项能力 */
  label: string
}>()
const emit = defineEmits<{
  /** 用户点击开关时发出，无参数；父级收到后翻转并回传新的 on */
  toggle: []
}>()
</script>

<template>
  <!-- 开关按钮：role/aria-checked 让读屏软件能读出开关状态 -->
  <button
    type="button"
    class="capSwitch"
    :class="{ on }"
    role="switch"
    :aria-checked="on"
    :aria-label="label"
    :title="label"
    @click="emit('toggle')"
  />
</template>

<style scoped lang="scss">
// 胶囊轨道：关闭为灰色，开启（.on）为品牌橙色
.capSwitch {
  width: 52px;
  height: 28px;
  border-radius: 999px;
  border: 0;
  background: #d1d5db;
  position: relative;
  cursor: pointer;
  flex: none;
  padding: 0;
  // 圆形滑块：用伪元素绘制，靠 left 位置区分开/关
  &::after {
    content: '';
    position: absolute;
    top: 3px;
    left: 3px;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    background: #fff;
    transition: left 0.18s;
    box-shadow: 0 1px 4px #0003;
  }
  &.on {
    background: var(--sw-accent);
  }
  // 开启时滑块滑到右侧
  &.on::after {
    left: 27px;
  }
  &:hover {
    background: #c3cad4;
  }
  &.on:hover {
    background: var(--sw-accent-hover);
  }
}
</style>
