<script setup lang="ts">
// 文件职责：「插件 / 连接器 / 技能市场」页面，以卡片网格展示可添加的 MCP 连接器与 Skill 技能。
// 目录为本页写死的演示清单，添加状态记在演示 store（demo.addedPlugins）里；正式版应从服务端拉取目录并走安装/授权流程。
// 界面文案经 vue-i18n 取词（plugins.* 片段）；目录条目只存稳定 id 与类别枚举，
// 名称与说明按 id 取词（plugins.items.<id>.name / .desc），添加状态也记 id，
// 这样切换语言后名称变化不会让「已添加」状态失效。
import { useI18n } from 'vue-i18n'
import { useDemoStore } from '@/lib/demo/store'

// 国际化取词函数：标题、说明、类别、目录条目与按钮都经它按当前语言取词。
const { t } = useI18n()
// 演示数据 store：记录已添加的插件 id addedPlugins，并提供 toast 提示。
const demo = useDemoStore()
// 市场目录（演示数据）：每项含 id 稳定标识（添加状态与取词都靠它）、
// kind 类别枚举（mcp 为 MCP 连接器、skill 为 Skill 技能，展示时映射取词）。
const items: { id: string; kind: 'mcp' | 'skill' }[] = [
  { id: 'wecom', kind: 'mcp' },
  { id: 'dingtalk', kind: 'mcp' },
  { id: 'database', kind: 'mcp' },
  { id: 'meetingNotes', kind: 'skill' },
  { id: 'weeklyReport', kind: 'skill' },
  { id: 'ppt', kind: 'skill' },
]
// 类别枚举到取词键的映射，模板展示类别时经它取当前语言文案。
const kindLabelKey: Record<'mcp' | 'skill', string> = {
  mcp: 'plugins.kindMcp',
  skill: 'plugins.kindSkill',
}
// 添加指定插件：把 id 记入 addedPlugins 使卡片按钮变为「已添加」并禁用，同时 toast 反馈。
// 参数 id：插件稳定标识，须与 items 中的 id 一致。无返回值。
function add(id: string): void {
  demo.addedPlugins.push(id)
  demo.toast(t('plugins.addedToast', { name: t(`plugins.items.${id}.name`) }))
}
</script>

<template>
  <!-- 页面主体：标题、说明与插件卡片网格 -->
  <section class="page">
    <h2>{{ t('plugins.title') }}</h2>
    <p class="muted">{{ t('plugins.subtitle') }}</p>
    <!-- 插件卡片网格：类别、名称、说明与添加按钮（已添加则禁用） -->
    <div class="grid">
      <div v-for="it in items" :key="it.id" class="mcard">
        <div class="muted">{{ t(kindLabelKey[it.kind]) }}</div>
        <h3>{{ t(`plugins.items.${it.id}.name`) }}</h3>
        <p class="muted">{{ t(`plugins.items.${it.id}.desc`) }}</p>
        <button class="primary" :disabled="demo.addedPlugins.includes(it.id)" @click="add(it.id)">
          {{ demo.addedPlugins.includes(it.id) ? t('plugins.added') : t('plugins.add') }}
        </button>
      </div>
    </div>
  </section>
</template>

<style scoped lang="scss">
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(240px, 1fr));
  gap: 16px;
}
.mcard {
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 16px;
  padding: 18px;
  box-shadow: 0 2px 12px #1f29370a;
  display: flex;
  flex-direction: column;
  h3 {
    margin: 6px 0;
  }
  p {
    margin: 0 0 14px;
    font-size: 14px;
    line-height: 1.6;
  }
  button {
    align-self: flex-end;
    margin-top: auto;
  }
}
</style>
