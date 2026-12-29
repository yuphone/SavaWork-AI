<script setup lang="ts">
/**
 * 站内通知页：通知列表（全部/只看未读筛选、页码分页）、
 * 标记已读/全部已读/删除，点击按 targetType/targetId 跳转到
 * 审批/我的申请/自动化/插件/低分复盘/会话等已有页面。
 *
 * 数据接真实接口（lib/api/notifications），未读角标与 SSE 实时推送
 * 在 notifications store：本页 watch incomingSeq，打开期间有新通知
 * 到达即刷新当前列表，不轮询。按钮一律复用既有 ghostBtn/primary
 * 样式，不自创；界面文案经 vue-i18n 取词（notifications.* 片段），
 * 通知标题/正文是服务端数据本身，原样展示不翻译。
 */
import { onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import Pager from '@/components/Pager.vue'
import { useAuthStore } from '@/features/auth/store'
import { useChatStore } from '@/features/chat/store'
import { useNotificationsStore } from './store'
import { formatDateTime } from '@/lib/format'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import {
  deleteNotification,
  listNotifications,
  markAllNotificationsRead,
  markNotificationRead,
  resolveNotificationTarget,
  type AppNotification,
} from '@/lib/api/notifications'

// 国际化取词函数：标题、筛选、按钮、空状态与类型标签都经它按当前语言取词
const { t } = useI18n()
// 路由实例：点击通知跳转到目标页面
const router = useRouter()
// 登录态 store：是否管理员决定审批/低分等管理员页跳转
const auth = useAuthStore()
// 聊天 store：通知目标是会话时定位并打开该会话
const chat = useChatStore()
// 通知 store：未读角标校准与新通知到达感知
const notifications = useNotificationsStore()
// 演示 store：只借全局 toast 反馈操作结果与加载失败
const demo = useDemoStore()

// page：当前页码，从 1 开始，与分页组件双向绑定；per：每页条数，默认 10 条（可选 10/20/30/50/100）
const page = ref(1)
const per = ref(10)
// unreadOnly：未读筛选开关，false 看全部、true 只看未读
const unreadOnly = ref(false)
// rows：当前页通知条目，来自服务端分页响应
const rows = ref<AppNotification[]>([])
// total：符合筛选的通知总条数，分页器据此算总页数
const total = ref(0)
// loading：加载进行中标记，空状态区分加载中与真无数据
const loading = ref(false)
// busyId：正在标记已读/删除的通知标识，期间禁用该行按钮防重复点击；无操作时为空串
const busyId = ref('')
// markingAll：全部标为已读进行中标记，期间禁用该按钮防重复提交
const markingAll = ref(false)

/**
 * 拉取通知列表：按未读筛选与分页参数调真实接口，失败按状态码 toast
 * 准确提示，不拿旧数据假装最新（失败时保留上一页展示并明确报错）。
 * 删空当前页最后一页时回退一页重拉，避免停在空白页。
 */
async function load(): Promise<void> {
  loading.value = true
  try {
    // result：本页通知与总数
    const result = await listNotifications({
      unreadOnly: unreadOnly.value,
      page: page.value,
      pageSize: per.value,
    })
    // 当前页已无条目但总数不为零（删光本页/全部已读后只看未读）：
    // 回退到最后一页重拉，page 变化会经 watch 再次触发 load
    if (!result.items.length && result.total > 0 && page.value > 1) {
      page.value = Math.max(1, Math.ceil(result.total / per.value))
      return
    }
    rows.value = result.items
    total.value = result.total
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    loading.value = false
  }
}
// 分页变化重新拉取；筛选变化先回第一页，避免停留在已不存在的页码
watch([page, per], () => void load())
watch(unreadOnly, () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
// 打开期间有新通知经 SSE 到达：刷新当前列表（停在第一页时新通知直接可见，
// 其余页总数随之更新），不打断正在进行的操作
watch(
  () => notifications.incomingSeq,
  () => void load(),
)
onMounted(() => {
  void load()
  // 进通知页顺手校准未读角标，与服务端保持一致
  void notifications.refreshUnreadCount()
})

/**
 * 通知类型标签文案：已知类型映射到语言包词条，
 * 服务端新增的未知类型回落「系统通知」，不把英文枚举直接显示给用户。
 * @param type 通知类型（契约枚举或未来新值）。
 * @returns 当前语言的类型标签。
 */
function typeLabel(type: string): string {
  // key：类型到语言包键的映射，缺失即未知类型
  const key: Record<string, string> = {
    access_request: 'notifications.typeAccessRequest',
    access_approved: 'notifications.typeAccessApproved',
    access_rejected: 'notifications.typeAccessRejected',
    grant_expired: 'notifications.typeGrantExpired',
    grant_revoked: 'notifications.typeGrantRevoked',
    automation_done: 'notifications.typeAutomationDone',
    automation_failed: 'notifications.typeAutomationFailed',
    task_done: 'notifications.typeTaskDone',
    plugin_disabled: 'notifications.typePluginDisabled',
    system: 'notifications.typeSystem',
    low_score_review: 'notifications.typeLowScoreReview',
  }
  return t(key[type] ?? 'notifications.typeSystem')
}

/**
 * 标记单条已读并同步本地状态：行内已读标记、未读角标即时减一，
 * 随后以服务端未读数校准。只看未读筛选下该行随即从列表消失
 * （重拉当前页）。失败 toast 准确提示，本地状态不假装已读。
 * @param item 要标记的通知。
 * @returns 是否标记成功（点击跳转时据此决定是否继续）。
 */
async function markRead(item: AppNotification): Promise<boolean> {
  if (item.read) return true
  busyId.value = item.id
  try {
    // updated：服务端标记后的通知，以它为准更新行状态
    const updated = await markNotificationRead(item.id)
    item.read = updated.read
    notifications.adjustUnread(-1)
    void notifications.refreshUnreadCount()
    if (unreadOnly.value) void load()
    return true
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
    return false
  } finally {
    busyId.value = ''
  }
}

/**
 * 全部标为已读：成功后角标清零、重拉当前页，toast 反馈；
 * 无未读时按钮已禁用，不会走到这里。失败 toast 准确提示。
 */
async function markAllRead(): Promise<void> {
  if (markingAll.value) return
  markingAll.value = true
  try {
    await markAllNotificationsRead()
    // 本地行状态与角标即时同步，随后服务端校准
    for (const item of rows.value) item.read = true
    notifications.adjustUnread(-notifications.unreadCount)
    void notifications.refreshUnreadCount()
    demo.toast(t('notifications.markedAllRead'))
    void load()
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    markingAll.value = false
  }
}

/**
 * 删除单条通知：服务端逻辑删除；删未读时角标即时减一并校准，
 * 随后重拉当前页（删空本页时 load 内回退页码）。失败 toast 准确提示。
 * @param item 要删除的通知。
 */
async function remove(item: AppNotification): Promise<void> {
  busyId.value = item.id
  try {
    await deleteNotification(item.id)
    if (!item.read) {
      notifications.adjustUnread(-1)
      void notifications.refreshUnreadCount()
    }
    demo.toast(t('notifications.deleted'))
    void load()
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    busyId.value = ''
  }
}

/**
 * 点击通知：先标记已读，再按 targetType/targetId（无则按 type 回落）
 * 跳转到已有页面。会话目标经 chat store 定位打开（列表里找不到时
 * 先刷新会话列表再找，仍找不到回聊天首页并如实提示）；
 * 无跳转目标（系统通知等）只标记已读并 toast 说明，不假装打开了页面。
 * @param item 被点击的通知。
 */
async function open(item: AppNotification): Promise<void> {
  // target：解析出的跳转目标，null 表示无处可跳
  const target = resolveNotificationTarget(item, auth.isAdmin)
  // 标记已读失败也继续跳转：看内容优先，已读状态下次校准
  await markRead(item)
  if (!target) {
    demo.toast(t('notifications.noTarget'))
    return
  }
  if (target.kind === 'route') {
    await router.push(
      target.query ? { path: target.path, query: target.query } : { path: target.path },
    )
    return
  }
  // 会话目标：先回聊天页，再定位打开目标会话
  await router.push('/')
  try {
    // list：最新会话列表（清空标题搜索词拉全量），目标会话可能不在已加载列表中，先刷新再找
    const list = await chat.loadConversations('')
    // conversation：目标会话条目；找不到（已删除/无权）时为 undefined
    const conversation = list.find((c) => c.id === target.conversationId)
    if (conversation) await chat.openConv(conversation)
    else demo.toast(t('notifications.noTarget'))
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  }
}
</script>

<template>
  <!-- 页面主体：标题、说明、筛选与全部已读、通知列表与分页 -->
  <section class="page">
    <h2>{{ t('notifications.title') }}</h2>
    <!-- 筛选与操作行：全部/只看未读、全部标为已读、刷新；按钮复用 ghostBtn/primary 既有样式 -->
    <div class="filterRow">
      <select v-model="unreadOnly">
        <option :value="false">{{ t('notifications.filterAll') }}</option>
        <option :value="true">{{ t('notifications.filterUnread') }}</option>
      </select>
      <button
        class="primary"
        :disabled="markingAll || !notifications.unreadCount"
        @click="markAllRead"
      >
        {{ t('notifications.markAllRead') }}
      </button>
      <button class="ghostBtn" :disabled="loading" @click="load">
        {{ t('notifications.refresh') }}
      </button>
    </div>
    <!-- 通知列表：类型标签、标题与正文（点击跳转）、时间、已读状态与行内操作 -->
    <table>
      <thead>
        <tr>
          <th style="width: 14%">{{ t('notifications.colType') }}</th>
          <th>{{ t('notifications.colContent') }}</th>
          <th style="width: 18%">{{ t('notifications.colTime') }}</th>
          <th style="width: 22%">{{ t('notifications.colStatus') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in rows" :key="item.id" :class="{ unreadRow: !item.read }">
          <!-- 类型标签：未读用绿色徽标、已读用灰色徽标（既有 badgeOn/badgeOff） -->
          <td>
            <span :class="item.read ? 'badgeOff' : 'badgeOn'">{{ typeLabel(item.type) }}</span>
          </td>
          <!-- 标题与正文：整格可点，标记已读后跳转目标页面 -->
          <td class="titleCell" @click="open(item)">
            <div class="titleText">
              <span v-if="!item.read" class="unreadDot" :title="t('notifications.unread')"></span>
              {{ item.title }}
            </div>
            <div v-if="item.body" class="muted bodyText">{{ item.body }}</div>
          </td>
          <td class="muted">{{ formatDateTime(item.createdAt) }}</td>
          <!-- 状态与行内操作：未读可标为已读，任意通知可删除 -->
          <td>
            <div class="rowActions">
              <span class="muted">{{ item.read ? t('notifications.read') : t('notifications.unread') }}</span>
              <button
                v-if="!item.read"
                class="ghostBtn"
                :disabled="busyId === item.id"
                @click="markRead(item)"
              >
                {{ t('notifications.markRead') }}
              </button>
              <button
                class="ghostBtn danger"
                :disabled="busyId === item.id"
                @click="remove(item)"
              >
                {{ t('common.delete') }}
              </button>
            </div>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="4" class="muted">
            {{
              loading
                ? t('notifications.loading')
                : unreadOnly
                  ? t('notifications.emptyUnread')
                  : t('notifications.empty')
            }}
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 分页控件：固定右下角，总页数大于 1（total > per）才显示，单页不占位 -->
    <div v-if="total > per" class="pagerDock">
      <Pager v-model:page="page" v-model:per="per" :total="total" />
    </div>
  </section>
</template>

<style scoped lang="scss">
// 未读行：标题加粗，与已读行区分（颜色沿用全局文字色，不自创色板）
.unreadRow .titleText {
  font-weight: 700;
  color: var(--sw-text-strong);
}
// 标题格：可点击跳转，悬停提示可点
.titleCell {
  cursor: pointer;
}
// 标题行：未读圆点与标题同行对齐
.titleText {
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-wrap: break-word;
}
// 未读圆点：品牌色小圆点，纯标记不承载文字
.unreadDot {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--sw-accent);
}
// 正文：标题下方弱化展示，长文断行不撑破表格
.bodyText {
  margin-top: 4px;
  overflow-wrap: break-word;
}
// 分页停靠：固定页面右下角（避开底部状态栏），与插件/定时任务页一致
.pagerDock {
  position: fixed;
  right: 24px;
  bottom: 36px;
  z-index: 5;
}
// 行内操作：状态文字与按钮同行、允许折行，按钮样式复用全局 ghostBtn
.rowActions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
</style>
