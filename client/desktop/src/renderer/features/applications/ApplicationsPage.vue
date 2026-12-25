<script setup lang="ts">
// 文件职责：「我的申请」页面，展示当前员工提交的权限申请及审批进度。
// 数据来自演示 store（demo.applies），本页只做「只看自己的申请」过滤、分页与状态着色，不产生写操作；
// 批准后在有效期内可查看对应资料，审批动作在管理端完成。
// 界面文案经 vue-i18n 取词（applications.* 片段）；申请目标、理由、时间是演示数据本身，不翻译；
// 状态是演示数据里的中文枚举值（多处按中文值比较），数据值不改，展示时经 statusLabel 映射取词。
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import Pager from '@/components/Pager.vue'
import { useDemoStore } from '@/lib/demo/store'

// 国际化取词函数：标题、表头、空状态与状态标签都经它按当前语言取词。
const { t } = useI18n()
// 演示数据 store：提供全部权限申请列表 applies，本页从中筛出当前员工的申请。
const demo = useDemoStore()
// page：当前页码，从 1 开始，与分页组件双向绑定；per：每页条数，默认 10 条（可选 10/20/30/50/100），同样与分页组件双向绑定。
const page = ref(1)
const per = ref(10)
// 计算属性：当前员工（演示账号张伟）提交的全部申请，是表格与分页总数的共同数据源；
// 正式版应按登录账号过滤，而不是写死姓名。此处按演示数据里的中文姓名过滤，属数据值比较，不翻译。
const mine = computed(() => demo.applies.filter((a) => a.who === '张伟'))
// 计算属性：当前页要渲染的申请行，即 mine 按 page/per 切片的结果；mine 或分页变化时自动重算。
const rows = computed(() => mine.value.slice((page.value - 1) * per.value, page.value * per.value))
// 按申请状态返回文字颜色：待审批为橙色、已批准（含有效期后缀）为绿色、其余（已驳回/已撤销）为红色。
// 参数 s：演示数据里的中文状态值；返回值：十六进制颜色字符串，供模板内联样式使用。
const color = (s: string) =>
  s === '待审批' ? '#d97706' : s.startsWith('已批准') ? '#16a34a' : '#dc2626'
// 把演示数据里的中文状态值映射为当前语言的展示文案，数据值本身不改（多处逻辑按中文值比较）。
// 参数 s：中文状态值，如「待审批」「已批准 · 长期」「已批准 · 至 2027-06-22」「已驳回」「已撤销」；
// 返回值：当前语言的状态标签；未识别的状态原样返回，避免把未知数据吞掉。
function statusLabel(s: string): string {
  if (s === '待审批') return t('applications.statusPending')
  if (s === '已批准 · 长期') return t('applications.statusApprovedLong')
  // 限期批准：截取「已批准 · 至 」之后的到期日期，插值进当前语言文案。
  if (s.startsWith('已批准 · 至 '))
    return t('applications.statusApprovedUntil', { date: s.slice('已批准 · 至 '.length) })
  if (s.startsWith('已批准')) return t('applications.statusApproved')
  if (s === '已驳回') return t('applications.statusRejected')
  if (s === '已撤销') return t('applications.statusRevoked')
  return s
}
</script>

<template>
  <!-- 页面主体：标题、说明、申请表格与分页 -->
  <section class="page">
    <h2>{{ t('applications.title') }}</h2>
    <p class="muted">{{ t('applications.subtitle') }}</p>
    <!-- 申请列表表格：申请查看对象、理由（超长截断、悬停看全文）、申请时间、状态 -->
    <table>
      <thead>
        <tr>
          <th style="width: 28%">{{ t('applications.colTarget') }}</th>
          <th style="width: 26%">{{ t('applications.colReason') }}</th>
          <th style="width: 24%">{{ t('applications.colTime') }}</th>
          <th>{{ t('applications.colStatus') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="a in rows" :key="a.target + a.time">
          <td>{{ a.target }}</td>
          <td class="muted reasonCell" :title="a.reason">
            {{ a.reason.length > 4 ? a.reason.slice(0, 4) + '…' : a.reason }}
          </td>
          <td class="muted">{{ a.time }}</td>
          <td :style="{ color: color(a.status), fontWeight: 700 }">{{ statusLabel(a.status) }}</td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="4" class="muted">{{ t('applications.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 分页控件：与 page/per 双向绑定，总数以本人申请条数为准 -->
    <Pager v-model:page="page" v-model:per="per" :total="mine.length" />
  </section>
</template>
