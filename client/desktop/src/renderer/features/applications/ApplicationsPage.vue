<script setup lang="ts">
// 文件职责：「我的申请」页面，展示当前员工提交的权限申请及审批进度。
// 数据接真实接口 GET /access-requests/mine（服务端按登录人过滤），页码分页，
// 状态文案用结构化字段组装（待审批/已批准至某日/已批准长期/已驳回加理由）。
// 不加主动提交申请表单（已拍板）：申请只能从聊天碰到无权资料时发起，
// 本页只看进度，避免把全公司文档名称暴露给无权员工。
// 界面文案经 vue-i18n 取词（applications.* 片段）；申请目标、理由是数据本身，不翻译。
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Pager from '@/components/Pager.vue'
import { formatDateOnly, formatDateTime } from '@/lib/format'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage, listMyAccessRequests, type AccessRequest } from '@/lib/api/permissions'

// 国际化取词函数：标题、表头、空状态与状态标签都经它按当前语言取词。
const { t } = useI18n()
// 演示 store：只借全局 toast 反馈加载失败，不再提供申请数据。
const demo = useDemoStore()
// page：当前页码，从 1 开始，与分页组件双向绑定；per：每页条数，默认 10 条（可选 10/20/30/50/100）。
const page = ref(1)
const per = ref(10)
// statusFilter：状态筛选，空串为全部，其余为契约状态枚举 pending/approved/rejected。
const statusFilter = ref<'' | AccessRequest['status']>('')
// statusTabs：状态页签按钮定义，顺序为全部、待审批、已批准、已驳回；
// value 为点击后写入 statusFilter 的筛选值，labelKey 为按钮文案的 i18n 键。
const statusTabs: Array<{ value: '' | AccessRequest['status']; labelKey: string }> = [
  { value: '', labelKey: 'applications.allStatus' },
  { value: 'pending', labelKey: 'applications.statusPending' },
  { value: 'approved', labelKey: 'applications.statusApproved' },
  { value: 'rejected', labelKey: 'applications.statusRejected' },
]
// rows：当前页申请条目，来自服务端分页响应。
const rows = ref<AccessRequest[]>([])
// total：符合筛选的申请总条数，分页器据此算总页数。
const total = ref(0)
// loading：加载进行中标记，表格空状态区分加载中与真无数据。
const loading = ref(false)

/**
 * 拉取我的申请：按状态筛选与分页参数调真实接口，失败按状态码 toast 准确提示，
 * 不拿旧数据假装最新（失败时保留上一页展示并明确报错）。
 */
async function load(): Promise<void> {
  loading.value = true
  try {
    // result：本页申请与总数
    const result = await listMyAccessRequests({
      ...(statusFilter.value ? { status: statusFilter.value } : {}),
      page: page.value,
      pageSize: per.value,
    })
    rows.value = result.items
    total.value = result.total
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    loading.value = false
  }
}
// 分页或筛选变化重新拉取；筛选变化先回第一页，避免停留在已不存在的页码。
watch([page, per], () => void load())
watch(statusFilter, () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
onMounted(() => void load())

// 按申请状态返回文字颜色：待审批橙色、已批准绿色、已驳回红色。
// 参数 s：契约状态枚举；返回值：十六进制颜色字符串，供模板内联样式使用。
const color = (s: AccessRequest['status']) =>
  s === 'pending' ? '#d97706' : s === 'approved' ? '#16a34a' : '#dc2626'
/**
 * 状态展示文案：用结构化字段组装——已批准带到期日或长期、已驳回带理由。
 * @param a 申请条目。
 * @returns 当前语言的状态标签。
 */
function statusLabel(a: AccessRequest): string {
  if (a.status === 'pending') return t('applications.statusPending')
  if (a.status === 'approved') {
    return a.expiresAt
      ? t('applications.statusApprovedUntil', { date: formatDateOnly(a.expiresAt) })
      : t('applications.statusApprovedLong')
  }
  return a.rejectReason
    ? t('applications.statusRejectedReason', { reason: a.rejectReason })
    : t('applications.statusRejected')
}
</script>

<template>
  <!-- 页面主体：标题、状态页签、申请表格与分页；只看进度，无提交表单 -->
  <section class="page">
    <h2>{{ t('applications.title') }}</h2>
    <!-- 状态页签行：全部/待审批/已批准/已驳回，复用 ghostBtn、选中态浅橙底橙边 -->
    <div class="tabRow" role="tablist">
      <button
        v-for="tabItem in statusTabs"
        :key="tabItem.value"
        class="ghostBtn tabBtn"
        :class="{ on: statusFilter === tabItem.value }"
        role="tab"
        :aria-selected="statusFilter === tabItem.value"
        @click="statusFilter = tabItem.value"
      >
        {{ t(tabItem.labelKey) }}
      </button>
    </div>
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
        <tr v-for="a in rows" :key="a.id">
          <td>{{ a.targetName }}</td>
          <td class="muted reasonCell" :title="a.reason">
            {{ a.reason.length > 4 ? a.reason.slice(0, 4) + '…' : a.reason }}
          </td>
          <td class="muted">{{ formatDateTime(a.createdAt) }}</td>
          <td :style="{ color: color(a.status), fontWeight: 700 }">{{ statusLabel(a) }}</td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="4" class="muted">
            {{ loading ? t('applications.loading') : t('applications.empty') }}
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 分页控件：固定右下角，总页数大于 1（total > per）才显示 -->
    <div v-if="total > per" class="pagerDock">
      <Pager v-model:page="page" v-model:per="per" :total="total" />
    </div>
  </section>
</template>

<style scoped lang="scss">
// 状态页签行：四页签横排，与插件市场页签行同口径
.tabRow {
  display: flex;
  gap: 10px;
  margin: 14px 0;
  flex-wrap: wrap;
  align-items: center;
}
// 页签选中态：浅橙底、橙色边框、加粗，与插件市场一致
.tabBtn.on {
  background: #fff3e8;
  border-color: var(--sw-accent);
  font-weight: 600;
}
// 分页固定右下角：悬浮于内容之上，底色与页面一致防文字重叠
.pagerDock {
  position: fixed;
  right: 24px;
  bottom: 36px;
  z-index: 20;
  background: var(--sw-bg, #faf9f7);
  padding: 6px 10px;
  border-radius: 12px;
  box-shadow: 0 2px 12px #1f293714;
}
</style>
