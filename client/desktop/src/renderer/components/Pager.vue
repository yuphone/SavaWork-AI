<script setup lang="ts">
/**
 * 列表分页器：显示总条数、每页条数选择与页码按钮。
 * 受控组件：当前页与每页条数由父级持有（配合 v-model:page /
 * v-model:per 使用），组件只通过 update 事件通知变更，
 * 不自己改数据，父级据此重新取数或切片。
 */
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
// 国际化取词函数：分页文案走 shell 语言包，随语言切换刷新
const { t } = useI18n()
const props = defineProps<{
  /** 数据总条数，用于算总页数与展示「共 N 条」 */
  total: number
  /** 当前页码，从 1 开始 */
  page: number
  /** 每页条数：全站统一可选 10/20/30/50/100，父级默认传 10 */
  per: number
  /** 条数单位文案，如「条」「个」，由调用方按当前语言传入；不传时用语言包默认单位（shell.pagerUnitDefault） */
  unit?: string
}>()
const emit = defineEmits<{
  /** 请求切换到指定页码（上一页/下一页/点页码时发出） */
  'update:page': [number]
  /** 请求修改每页条数（下拉选择时发出，随后还会把页码重置为 1） */
  'update:per': [number]
}>()
/** 总页数：向上取整，且至少为 1，避免无数据时显示「第 1 / 0 页」 */
const pages = computed(() => Math.max(1, Math.ceil(props.total / props.per)))
/**
 * 是否显示整行分页：全站统一口径——总数为 0 时不显示
 * 「共 0 条·每页…」整行；总数大于 0 且总页数大于 1
 * 才显示，总页数小于等于 1 时同样不显示。规则收进
 * 组件本身，各页外层已有的 total > per 判断与此一致，
 * 不会互相破坏。
 */
const visible = computed(() => props.total > 0 && pages.value > 1)
</script>

<template>
  <!-- 总数为 0 或总页数小于等于 1 时整行不渲染 -->
  <div v-if="visible" class="pager">
    <!-- 总条数与每页条数选择 -->
    <span class="muted">{{ t('shell.pagerTotal', { total, unit: unit ?? t('shell.pagerUnitDefault') }) }}</span>
    <!-- 改每页条数后回到第 1 页，避免停留在已不存在的页码上 -->
    <select :value="per" @change="emit('update:per', Number(($event.target as HTMLSelectElement).value)); emit('update:page', 1)">
      <option v-for="n in [10, 20, 30, 50, 100]" :key="n" :value="n">{{ t('shell.pagerPerOption', { n }) }}</option>
    </select>
    <!-- 当前页 / 总页数与翻页按钮；首尾页时对应按钮禁用 -->
    <span class="muted">{{ t('shell.pagerPageInfo', { page, pages }) }}</span>
    <button :disabled="page <= 1" @click="emit('update:page', page - 1)">{{ t('shell.pagerPrev') }}</button>
    <button
      v-for="i in pages"
      :key="i"
      :class="{ cur: i === page }"
      @click="emit('update:page', i)"
    >
      {{ i }}
    </button>
    <button :disabled="page >= pages" @click="emit('update:page', page + 1)">{{ t('shell.pagerNext') }}</button>
  </div>
</template>

<style scoped lang="scss">
// 分页器整体右对齐，窄屏时允许换行
.pager {
  display: flex;
  gap: 8px;
  align-items: center;
  justify-content: flex-end;
  margin-top: 12px;
  font-size: 13px;
  flex-wrap: wrap;
}
.pager select {
  padding: 6px 28px 6px 10px;
  height: 36px;
}
// 当前页码高亮为品牌色
.pager button.cur {
  font-weight: 700;
  border-color: var(--sw-accent);
  color: var(--sw-accent);
}
</style>
