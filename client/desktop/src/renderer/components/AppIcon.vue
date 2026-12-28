<script setup lang="ts">
/**
 * 线性 SVG 图标组件：全应用共用一套图标，按名称取用，
 * 统一 24×24 画布、stroke 1.7、圆角线帽，颜色继承父级文字色
 * （currentColor），因此菜单选中/悬停变色时图标自动跟随。
 * 新增图标时在 paths 里加一条同风格的 path 即可。
 */

/**
 * 图标名 → SVG 内部图形标记的映射表。
 * 键名即调用方传的 name；值是拼进 <svg> 的 path/rect/circle 片段，
 * 全部为本地写死的常量，不含任何外部输入。
 */
const paths: Record<string, string> = {
  // 加号：新建任务 / 聊天
  plus: '<path d="M12 5v14M5 12h14"/>',
  // 四宫格：插件 / 连接器 / 技能
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  // 时钟：自动化定时任务
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  // 信封：我的申请
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3.5 6.5 8.5 6 8.5-6"/>',
  // 盾牌：管理
  shield:
    '<path d="M12 3l7 2.5V11c0 4.8-3 8.2-7 10-4-1.8-7-5.2-7-10V5.5z"/><path d="m9 11.5 2 2 4-4.5"/>',
  // 人像：当前用户 / 个人信息
  user: '<circle cx="12" cy="8" r="3.6"/><path d="M4.5 20c1.4-3.4 4.2-5 7.5-5s6.1 1.6 7.5 5"/>',
  // 齿轮：设置
  gear: '<circle cx="12" cy="12" r="3.2"/><path d="M12 2.8v3M12 18.2v3M2.8 12h3M18.2 12h3M5.5 5.5l2.1 2.1M16.4 16.4l2.1 2.1M18.5 5.5l-2.1 2.1M7.6 16.4l-2.1 2.1"/>',
  // 回形针：上传文件
  clip: '<path d="m20 11.5-8.2 8.2a5 5 0 0 1-7-7L13 4.5a3.3 3.3 0 0 1 4.7 4.7l-8.2 8.2a1.7 1.7 0 0 1-2.4-2.4l7.4-7.4"/>',
  // 话筒：语音输入
  mic: '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21"/>',
  // 方块：停止生成 / 停止录音
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  // 铃铛：站内通知入口
  bell: '<path d="M18 9a6 6 0 1 0-12 0c0 6-2.5 7-2.5 7h17S18 15 18 9"/><path d="M10 20a2.2 2.2 0 0 0 4 0"/>',
}
defineProps<{
  /** 图标名，须是 paths 中的键；传了不存在的名字时渲染为空，不报错 */
  name: string
}>()
</script>

<template>
  <!-- 图标本体：按 name 取 path 片段注入 svg；片段为本地常量，无注入风险，故关掉 v-html 的 lint 提醒 -->
  <!-- eslint-disable vue/no-v-html 图标 path 为本地常量 -->
  <svg
    class="nic"
    viewBox="0 0 24 24"
    fill="none"
    stroke="currentColor"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
    v-html="paths[name] ?? ''"
  />
  <!-- eslint-enable vue/no-v-html -->
</template>

<style scoped>
/* 图标固定 17×17 且不被 flex 压缩，保证菜单行内对齐 */
.nic {
  width: 17px;
  height: 17px;
  flex: none;
}
</style>
