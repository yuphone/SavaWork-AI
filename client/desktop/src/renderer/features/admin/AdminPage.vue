<script setup lang="ts">
// 文件职责：管理员「管理」页面（仅管理员可见），单页内按 sec 切换多个子页面：管理首页（用量统计入口）、
// 企业资料库、企业模型、企业设置、低分回答、操作记录（审计）、员工对话、管人（角色与员工）、权限审批。
// 管人、权限审批已接权限域真实接口（lib/api/permissions），企业资料库已接知识库域
// 真实接口（lib/api/knowledge），企业模型与企业设置已接模型/设置域真实接口
// （lib/api/models），用量统计/CSV 导出、低分复盘、操作审计已接管理统计域
// 真实接口（lib/api/admin），含应答审计员工对话列表与详情。
// 初始子页面由路由 query.sec 决定，便于从其它入口直达（如直达资料库）。
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import CapSwitch from '@/components/CapSwitch.vue'
import AdminPluginsPanel from '@/features/plugins/AdminPluginsPanel.vue'
import Modal from '@/components/Modal.vue'
import ModelFormModal from '@/components/ModelFormModal.vue'
import Pager from '@/components/Pager.vue'
import { useDemoStore } from '@/lib/demo/store'
import { useAuthStore } from '@/features/auth/store'
import { confirmDialog } from '@/components/confirm'
import { formatDateOnly, formatDateTime } from '@/lib/format'
import { ApiError, type TransferProgress } from '@/lib/api/client'
import {
  apiErrorMessage,
  approveAccessRequest,
  createAdminUser,
  createRole,
  deleteRole,
  disableAdminUser,
  enableAdminUser,
  listAdminAccessRequests,
  listAdminUsers,
  listAllAdminUsers,
  listGrants,
  listRoles,
  rejectAccessRequest,
  revokeGrant,
  setRoleMembers,
  updateAdminUser,
  updateRole,
  type AccessRequest,
  type AccessTargetType,
  type AdminUser,
  type DeptRole,
  type Grant,
} from '@/lib/api/permissions'
import {
  ALLOWED_DOCUMENT_ACCEPT,
  MAX_DOCUMENT_SIZE,
  isAllowedDocumentFile,
  deleteDocument,
  downloadDocument,
  getDocumentParseStatus,
  listDocumentCategories,
  listDocuments,
  listRecycleBin,
  purgeDocument,
  reprocessDocument,
  restoreDocument,
  updateDocument,
  updateDocumentContent,
  uploadDocument,
  type DocumentStatus,
  type KnowledgeDocument,
  type ParseTier,
  type RecycleBinDocument,
  type ReprocessScope,
  type VisibilityScope,
  type VisibilityType,
} from '@/lib/api/knowledge'
import {
  createAdminModel,
  deleteAdminModel,
  getAdminSettings,
  listAdminModels,
  setDefaultAdminModel,
  testAdminModel,
  updateAdminModel,
  updateAdminSettings,
  type ModelEntry,
  type ModelRequest,
} from '@/lib/api/models'
import {
  AUDIT_ACTION_OPTIONS,
  auditActionLabelKey,
  auditTargetRawText,
  formatAuditTarget,
  defaultStatsDateRange,
  exportStatsCsv,
  getStatsOverview,
  handleLowScoreMessage,
  isValidDateRange,
  getAdminConversation,
  listAdminConversations,
  listAuditLogs,
  listLowScoreMessages,
  listStatsByUser,
  statsExportFilename,
  type AdminConversation,
  type AdminMessage,
  type AdminPlatform,
  type AuditLog,
  type LowScoreMessage,
  type LowScoreStatus,
  type StatsOverview,
  type StatsUserSort,
  type UserStats,
} from '@/lib/api/admin'
import { useModelsStore } from '@/features/chat/modelStore'
import {
  canReprocessParse,
  canReprocessSummary,
  documentNeedsPolling,
  failureCodeKey,
  isRetryableFailure,
  summaryBadge,
} from '@/lib/documentStatus'

// 共享 store：toast 等共享状态与动作（各管理子页面已接真实接口）。
const demo = useDemoStore()
// 登录态 store：待审批角标数与刷新（侧栏/管理首页共用同一计数）。
const auth = useAuthStore()
// 可用模型 store：企业模型增删改/停用/设默认后刷新它，聊天输入框下拉同步。
const modelsStore = useModelsStore()
// 国际化取词函数：界面框架文案统一走 admin 语言包（通用词走 common），切语言即时生效。
const { t, locale } = useI18n()
// 路由跳转：自己降级/停用或身份已被改掉时离开管理页，不停留在无权空列表
const router = useRouter()
// 当前路由：读 query.sec 决定进入管理页时先打开哪个子页面。
const route = useRoute()
// 当前子页面标识：home 管理首页 / stats 用量统计 / lib 资料库 / models 企业模型 / plugins 插件管理 /
// entSettings 企业设置 / low 低分回答 / audit 操作记录 / emp 员工对话列表 / empConv 员工对话详情 /
// people 管人 / apply 权限审批（模板 v-else 兜底）；缺省 home。
const sec = ref((route.query.sec as string) || 'home')
// 切换到指定子页面：资料库/管人/权限审批切入时拉真实接口数据。参数 s：子页面标识（见 sec 说明）。无返回值。
function show(s: string): void {
  sec.value = s
  // 切入资料库先回资料列表视图（回收站经工具栏入口再打开），不残留上次的回收站视图
  if (s === 'lib') {
    recycleOpen.value = false
    void loadLibrary(true)
  }
  if (s === 'home') void loadHomeStats()
  if (s === 'stats') void loadStats()
  if (s === 'low') void loadLowScores()
  if (s === 'audit') void loadAuditLogs()
  if (s === 'emp') void loadEmpConvs()
  if (s === 'models') void loadAdminModels()
  if (s === 'entSettings') void loadEntSettings()
  if (s === 'people') void loadPeople()
  if (s === 'apply') {
    void loadApplies()
    void loadGrants()
  }
}
// 语言切换后重拉当前子页面数据：避免旧语言错误文案残留或列表停在空状态，
// 失败会走持久错误条提示，不静默空列表。
watch(locale, () => {
  if (sec.value === 'stats') void loadStats()
  if (sec.value === 'low') void loadLowScores()
  if (sec.value === 'audit') void loadAuditLogs()
  if (sec.value === 'emp') void loadEmpConvs()
  if (sec.value === 'lib') void loadLibrary()
  if (sec.value === 'models') void loadAdminModels()
  // 企业设置表单有未保存改动时不重拉覆盖（loadEntSettings 内按脏标记判断）
  if (sec.value === 'entSettings') void loadEntSettings()
  if (sec.value === 'people') void loadPeople()
  if (sec.value === 'apply') {
    void loadApplies()
    void loadGrants()
  }
})
// 进入管理页时：拉待审批数供首页角标，直达资料库/管人/审批子页面时一并拉数据。
onMounted(() => {
  void loadPendingCount()
  void loadHomeStats()
  if (sec.value === 'stats') void loadStats()
  if (sec.value === 'low') void loadLowScores()
  if (sec.value === 'audit') void loadAuditLogs()
  if (sec.value === 'emp') void loadEmpConvs()
  if (sec.value === 'lib') void loadLibrary(true)
  if (sec.value === 'models') void loadAdminModels()
  if (sec.value === 'entSettings') void loadEntSettings()
  if (sec.value === 'people') void loadPeople()
  if (sec.value === 'apply') {
    void loadApplies()
    void loadGrants()
  }
})

// 以下为枚举展示映射：演示数据值被筛选与逻辑比较依赖，保持中文原值不变，
// 仅在展示层按值取当前语言文案；未收录的值原样返回。
// 审计动作的展示名：已知动作编码取当前语言文案，未收录的原样展示编码（不丢信息）。
// 参数 action：契约动作编码（如 document.delete）；返回值：展示文案。
function auditActionLabel(action: string): string {
  const key = auditActionLabelKey(action)
  return key ? t(key) : action
}
// 来源端的展示名：desktop 桌面端、web 网页端、mobile 手机端。
// 参数 platform：契约来源端枚举；返回值：展示文案。
function platformLabel(platform: AdminPlatform): string {
  if (platform === 'web') return t('admin.stats.platformWeb')
  if (platform === 'mobile') return t('admin.stats.platformMobile')
  return t('admin.stats.platformDesktop')
}
// 员工账号状态的展示名：active 在职、disabled 已停用。
// 参数 status：契约状态枚举；返回值：展示文案。
function staffStatusLabel(status: AdminUser['status']): string {
  return status === 'disabled' ? t('admin.people.statusDisabled') : t('admin.people.statusActive')
}
// 权限申请状态的展示名：用结构化字段组装（已批准带到期日/长期、已驳回带理由）。
// 参数 a：申请条目；返回值：展示文案。
function applyStatusLabel(a: AccessRequest): string {
  if (a.status === 'pending') return t('admin.apply.statusPending')
  if (a.status === 'approved') {
    return a.expiresAt
      ? t('admin.apply.statusApprovedUntil', { date: formatDateOnly(a.expiresAt) })
      : t('admin.apply.statusApprovedLong')
  }
  return a.rejectReason
    ? t('admin.apply.statusRejectedReason', { reason: a.rejectReason })
    : t('admin.apply.statusRejected')
}
// 申请/授权对象类型的展示名：资料/数据库/其他。
// 参数 type：契约 targetType 枚举；返回值：展示文案。
function targetTypeLabel(type: AccessTargetType): string {
  if (type === 'document') return t('admin.apply.targetDocument')
  if (type === 'database') return t('admin.apply.targetDatabase')
  return t('admin.apply.targetOther')
}
// 员工对话类型的展示名：「聊天/任务」取词，其余原样展示。
// 参数 kind：对话类型数据值；返回值：展示文案。
function convKindLabel(kind: string): string {
  if (kind === 'chat') return t('admin.emp.kindChat')
  if (kind === 'task') return t('admin.emp.kindTask')
  return kind
}
// 授权有效期的展示名：契约四档 7 天/30 天/90 天/长期。
// 参数 v：有效期档位（'7'/'30'/'90'/'long'）；返回值：展示文案。
function validityLabel(v: string): string {
  const map: Record<string, string> = {
    '7': 'admin.apply.validity7d',
    '30': 'admin.apply.validity30d',
    '90': 'admin.apply.validity90d',
    long: 'admin.apply.validityLong',
  }
  const key = map[v]
  return key ? t(key) : v
}
// 对话发送者的展示名：AI 发送者数据值「随应AI」按品牌名取词，员工姓名原样展示。
// 参数 name：发送者数据值；返回值：展示文案。
function senderLabel(name: string): string {
  return name === '随应AI' ? t('app.name') : name
}
// 对话头像首字：AI 取品牌名首字，员工取姓名首字，随语言切换。
// 参数 name：发送者数据值；返回值：单个字符（无名时为空串）。
function avatarChar(name: string): string {
  return senderLabel(name)[0] ?? ''
}

// 以下为企业资料库子页面（真实接口）：列表筛选分页、上传必选可见范围四档、
// 多文件逐个上传、改名/改分类/改范围、更新版本、重新处理、下载、逻辑删除。
// 失败走持久错误条显示服务端 message，不静默空列表；审计由服务端记录。
/* ---------- 企业资料库 ---------- */
// 资料库筛选条件：libSearch 名称关键词；libStatus 处理状态（空为全部）；
// libCategory 分类（空为全部）；libScope 可见范围类型（空为全部）。
const libSearch = ref('')
const libStatus = ref<'' | DocumentStatus>('')
const libCategory = ref('')
const libScope = ref<'' | VisibilityType>('')
// 资料库分页与列表：libPage 当前页码（从 1 起）；libPer 每页条数默认 10（可选 10/20/30/50/100）；
// libRows 本页资料；libTotal 符合筛选的总份数；libLoading 加载中标记。
const libPage = ref(1)
const libPer = ref(10)
const libRows = ref<KnowledgeDocument[]>([])
const libTotal = ref(0)
const libLoading = ref(false)
// 已有分类去重列表（GET /documents/categories）：筛选下拉与上传/编辑分类输入共用。
const libCategories = ref<string[]>([])
// 资料库持久错误文案：加载/操作失败常驻页面顶部错误条（toast 只有几秒易错过），
// 成功刷新后清除；空列表时表格内也显示它，不静默装作无数据。
const libError = ref('')
// 正在执行行内操作（更新版本/重新处理/下载/删除）的资料标识，防重复点击；空串表示无。
const libBusyId = ref('')
// 资料库行内传输进度（下载/更新版本上传）：kind 区分文案，name 为资料名，
// loaded/total/percent 为接口层实测进度；total/percent 为 null 表示服务端未给
// 总大小，界面只显示已传输大小与转圈动画，不编造百分比。无传输时为 null 不占位。
const libTransfer = ref<{
  /** 传输类型：download 下载、update 更新版本上传。 */
  kind: 'download' | 'update'
  /** 正在传输的资料名称，进度条文案用。 */
  name: string
  /** 已传输字节数。 */
  loaded: number
  /** 总字节数，未知为 null。 */
  total: number | null
  /** 完成百分比 0-100，未知为 null。 */
  percent: number | null
} | null>(null)
/**
 * 生成行内传输进度回调：把接口层进度快照写入 libTransfer 供进度条渲染。
 * @param kind 传输类型（download/update），决定进度条文案。
 * @param name 资料名称。
 * @returns 传给 downloadDocument/updateDocumentContent 的进度回调。
 */
function libTransferCallback(kind: 'download' | 'update', name: string) {
  return (progress: TransferProgress): void => {
    libTransfer.value = { kind, name, ...progress }
  }
}
/**
 * 报告资料库错误：持久错误条 + toast 双提示，403 先核对身份是否已变更。
 * 404 也优先展示服务端 message（如资料不存在或无权），不被本地笼统文案盖掉。
 * @param err 捕获到的错误，文案经 apiErrorMessage（400/403/409 用服务端 message/details）。
 */
async function reportLibError(err: unknown): Promise<void> {
  if (await leaveIfNoLongerAdmin(err)) return
  libError.value =
    err instanceof ApiError && err.status === 404 && err.message && !/^API \d+:/.test(err.message)
      ? err.message
      : apiErrorMessage(err, t)
  demo.toast(libError.value)
}
/**
 * 拉资料库数据：本页资料列表，必要时一并刷新角色/员工名单与分类
 * （可见范围名单映射展示名、分类下拉要用，复用管人页的 roles/allUsers）。
 * @param refreshMeta true 时刷新角色、全部员工与分类；操作后内部刷新传 false 只拉列表与分类。
 */
async function loadLibrary(refreshMeta = false): Promise<void> {
  libLoading.value = true
  try {
    // 并行拉取：列表必拉；分类每次刷新（上传/改分类后即时跟随）；
    // 角色/员工名单仅进页面时刷新，避免每次翻页都逐页拉全部员工
    const [result, categories, meta] = await Promise.all([
      listDocuments({
        ...(libStatus.value ? { status: libStatus.value } : {}),
        ...(libCategory.value ? { category: libCategory.value } : {}),
        ...(libScope.value ? { visibilityType: libScope.value } : {}),
        ...(libSearch.value.trim() ? { keyword: libSearch.value.trim() } : {}),
        page: libPage.value,
        pageSize: libPer.value,
      }),
      listDocumentCategories(),
      refreshMeta ? Promise.all([listRoles(), listAllAdminUsers()]) : Promise.resolve(null),
    ])
    libRows.value = result.items
    libTotal.value = result.total
    libCategories.value = categories
    if (meta) {
      roles.value = meta[0]
      allUsers.value = meta[1]
    }
    libError.value = ''
    // 本页有待解析/解析中/摘要生成中的资料时启动轮询刷新徽标，全部完成自动停
    syncLibPolling()
    // 删除等操作后本页被删空但还有数据：回退一页重拉，不停留在空页
    if (!result.items.length && result.total > 0 && libPage.value > 1) {
      libPage.value -= 1
      await loadLibrary()
    }
  } catch (err) {
    await reportLibError(err)
  } finally {
    libLoading.value = false
  }
}
// 资料分页变化重新拉本页（仅在资料库子页面时，避免其他子页面误触发）。
watch([libPage, libPer], () => {
  if (sec.value === 'lib') void loadLibrary()
})
// 搜索输入防抖定时器：停止输入 300 毫秒后才查，避免逐字发请求；
// 手动点搜索/回车/改筛选时清掉待触发的这次，避免重复拉取。
let libSearchTimer: ReturnType<typeof setTimeout> | null = null
/** 资料筛选变化：回第一页并拉取（已在第一页时直接拉）。 */
function libFilterChanged(): void {
  if (libSearchTimer) {
    clearTimeout(libSearchTimer)
    libSearchTimer = null
  }
  if (libPage.value !== 1) libPage.value = 1
  else void loadLibrary()
}
// 搜索词变化自动查（防抖）：输入即查，删空也查——清空后回第一页恢复完整列表，
// 不必再点搜索按钮；仅资料库子页面时触发，避免其他子页面误拉。
watch(libSearch, () => {
  if (sec.value !== 'lib') return
  if (libSearchTimer) clearTimeout(libSearchTimer)
  libSearchTimer = setTimeout(() => {
    libSearchTimer = null
    libFilterChanged()
  }, 300)
})
// 资料处理状态展示文案：待解析/处理中/已入库可引用/处理失败。
// 参数 status：契约状态枚举；返回值：展示文案。
function libStatusLabel(status: DocumentStatus): string {
  const map: Record<DocumentStatus, string> = {
    pending_parse: 'admin.lib.statePendingParse',
    processing: 'admin.lib.stateProcessing',
    ready: 'admin.lib.stateReady',
    failed: 'admin.lib.stateFailed',
  }
  return t(map[status])
}
// 资料状态徽标颜色（el-tag 类型）：待解析灰、解析中橙、就绪绿、失败红，
// 与隔离标记同用 el-tag 一套，不自创徽标样式。
// 参数 status：契约状态枚举；返回值：el-tag 的 type 值。
function libStatusTagType(status: DocumentStatus): 'info' | 'warning' | 'success' | 'danger' {
  const map: Record<DocumentStatus, 'info' | 'warning' | 'success' | 'danger'> = {
    pending_parse: 'info',
    processing: 'warning',
    ready: 'success',
    failed: 'danger',
  }
  return map[status]
}
// 摘要徽标文案：就绪后摘要生成中显示「摘要生成中 x/y」、失败显示失败徽标，
// 摘要完成或未就绪不显示（判断口径见 lib/documentStatus 的 summaryBadge）。
// 参数 doc：资料条目；返回值：徽标文案，无徽标时为空串。
function libSummaryBadgeLabel(doc: KnowledgeDocument): string {
  // badge：摘要徽标形态（生成中带进度/失败/无）
  const badge = summaryBadge(doc)
  if (!badge) return ''
  return badge.kind === 'failed'
    ? t('admin.lib.summaryFailed')
    : t('admin.lib.summaryGenerating', { done: badge.done, total: badge.total })
}
// 失败原因展示文案：优先按 failureCode 映射中英文（十项口径见契约），
// 未知代码回落服务端 failureReason，都没有回落通用失败文案；
// 服务端原因与映射文案不同时附在后面供管理员排查，不丢信息。
// 参数 doc：资料条目；返回值：失败行文案（非失败状态不调用）。
function libFailureLabel(doc: KnowledgeDocument): string {
  // key：失败代码对应的语言包键名，未知代码为 null
  const key = failureCodeKey(doc.failureCode)
  // mapped：按代码映射的本地文案，无映射时为空串
  const mapped = key ? t(key) : ''
  // reason：服务端给出的失败原因原文
  const reason = doc.failureReason?.trim() ?? ''
  if (mapped && reason && reason !== mapped) return `${mapped}（${reason}）`
  return mapped || reason || t('admin.lib.stateFailed')
}
// 失败可否重新处理提示：可重试五项提示可重新处理，不可重试五项提示换文件；
// 无代码或未知代码不提示，避免误导。
// 参数 doc：资料条目；返回值：提示文案，无提示时为空串。
function libFailureHint(doc: KnowledgeDocument): string {
  if (!failureCodeKey(doc.failureCode)) return ''
  return isRetryableFailure(doc.failureCode)
    ? t('admin.lib.failureRetryableHint')
    : t('admin.lib.failureNotRetryableHint')
}
// 解析详情小字：实际档位、页数、元素数，解析完成后展示；无档位不展示，
// 无分页格式（页数为 0 或缺省）只报档位与元素数，不报假页数。
// 参数 doc：资料条目；返回值：详情文案，无详情时为空串。
function libParseMetaLabel(doc: KnowledgeDocument): string {
  if (!doc.parseTier) return ''
  // tierKeys：档位到语言包键名（快速/基础/标准）
  const tierKeys: Record<ParseTier, string> = {
    flash: 'admin.lib.tierFlash',
    basic: 'admin.lib.tierBasic',
    standard: 'admin.lib.tierStandard',
  }
  // tier：档位展示文案；elements：元素总数，缺省按 0 展示
  const tier = t(tierKeys[doc.parseTier])
  const elements = doc.elementCount ?? 0
  return doc.pageCount
    ? t('admin.lib.parseMeta', { tier, pages: doc.pageCount, elements })
    : t('admin.lib.parseMetaNoPages', { tier, elements })
}
// 资料库轮询定时器：本页有待解析/解析中/摘要生成中资料时每 3 秒逐份查
// parse-status 刷新徽标，全部完成、离开资料库子页面或组件卸载时停。
let libPollTimer: ReturnType<typeof setInterval> | null = null
// 轮询单飞标记：一轮未查完不发下一轮，避免慢请求叠加。
let libPolling = false
/**
 * 按本页资料状态同步轮询开关：有需要轮询的资料且在资料库子页面时启动
 * （已启动不重复建定时器），否则停掉。loadLibrary 与每轮轮询后调用。
 */
function syncLibPolling(): void {
  // need：本页是否存在待解析/解析中/摘要生成中的资料（隔离资料不解析不轮询）
  const need =
    sec.value === 'lib' &&
    libRows.value.some((doc) => !doc.quarantined && documentNeedsPolling(doc.status, doc.summaryStatus))
  if (need && !libPollTimer) {
    libPollTimer = setInterval(() => void pollLibParseStatus(), 3000)
  } else if (!need && libPollTimer) {
    clearInterval(libPollTimer)
    libPollTimer = null
  }
}
/**
 * 轮询一轮解析进度：对本页仍在处理中的资料逐份查 parse-status，
 * 把状态、摘要进度、失败代码与解析详情合并回行数据（徽标随之刷新）；
 * 单份查询失败静默跳过等下一轮，不刷错误条打扰管理员，列表手动刷新
 * 仍会如实报错。一轮结束后重新判断是否还要继续轮询。
 */
async function pollLibParseStatus(): Promise<void> {
  if (libPolling || sec.value !== 'lib') return
  libPolling = true
  try {
    // targets：本轮要查的资料（处理中且未隔离）
    const targets = libRows.value.filter(
      (doc) => !doc.quarantined && documentNeedsPolling(doc.status, doc.summaryStatus),
    )
    await Promise.all(
      targets.map(async (doc) => {
        try {
          // progress：该资料当前解析与摘要进度（契约 DocumentParseStatus）
          const progress = await getDocumentParseStatus(doc.id)
          // 行可能已被刷新替换：按标识找回当前行再合并，不写过期对象
          const row = libRows.value.find((item) => item.id === doc.id)
          if (!row) return
          row.status = progress.status
          row.summaryStatus = progress.summaryStatus
          row.summaryDoneCount = progress.summaryDoneCount
          row.summaryTotalCount = progress.summaryTotalCount
          row.failureCode = progress.failureCode ?? null
          row.failureReason = progress.failureReason ?? null
          row.parseTier = progress.parseTier ?? row.parseTier ?? null
          row.pageCount = progress.pageCount ?? row.pageCount ?? null
          row.elementCount = progress.elementCount ?? row.elementCount ?? null
          row.version = progress.version
        } catch {
          // 单份进度查询失败（网络抖动/资料刚被删）静默等下一轮或手动刷新
        }
      }),
    )
  } finally {
    libPolling = false
    syncLibPolling()
  }
}
// 离开资料库子页面停轮询，切回时 loadLibrary 会按状态重新启动。
watch(sec, () => syncLibPolling())
// 组件卸载清理轮询与搜索防抖定时器，不留后台请求。
onUnmounted(() => {
  if (libPollTimer) clearInterval(libPollTimer)
  libPollTimer = null
  if (libSearchTimer) clearTimeout(libSearchTimer)
  libSearchTimer = null
})
// 可见范围类型展示文案：全公司/指定部门角色/指定人/仅管理员，筛选与弹框单选共用。
// 参数 type：契约可见范围类型；返回值：展示文案。
function visibilityTypeLabel(type: VisibilityType): string {
  if (type === 'company') return t('admin.scopeAll')
  if (type === 'admin_only') return t('admin.scopeAdminOnly')
  if (type === 'roles') return t('admin.lib.scopeRoles')
  return t('admin.lib.scopeUsers')
}
// 资料可见范围展示文案：roles 显示角色名拼接（已删角色标注）、users 显示指定人姓名拼接，
// company/admin_only 显示档位名；名单为空时回落档位名，不报错。
// 参数 doc：资料条目；返回值：可见范围列文案。
function visibilityText(doc: KnowledgeDocument): string {
  // scope：资料可见范围结构
  const scope = doc.visibility
  if (scope.type === 'roles' && scope.roleIds?.length) {
    return scope.roleIds
      .map((id) => roleNameById.value.get(id) ?? t('admin.lib.deletedRole'))
      .join(t('admin.people.memberSeparator'))
  }
  if (scope.type === 'users' && scope.userIds?.length) {
    // nameById：员工标识到姓名映射，指定人名单展示用
    const nameById = new Map(allUsers.value.map((u) => [u.id, u.name]))
    return scope.userIds
      .map((id) => nameById.get(id) ?? t('admin.lib.deletedUser'))
      .join(t('admin.people.memberSeparator'))
  }
  return visibilityTypeLabel(scope.type)
}
// 文件大小展示文案：字节换算为 B/KB/MB/GB，保留一位小数（整数不带小数）。
// 参数 size：文件大小字节数；返回值：展示文案。
function formatFileSize(size: number): string {
  if (size < 1024) return `${size} B`
  // units：逐级单位，逐级除 1024 直到数值小于 1024 或到 GB 为止
  const units = ['KB', 'MB', 'GB']
  // value：换算中的数值；unitIndex：当前单位下标
  let value = size / 1024
  let unitIndex = 0
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024
    unitIndex += 1
  }
  return `${value >= 100 ? Math.round(value) : value.toFixed(1)} ${units[unitIndex]}`
}
// 资料类型展示文案：取文件扩展名大写，无扩展名显示占位横线。
// 参数 name：资料名称；返回值：类型列文案。
function docTypeLabel(name: string): string {
  // dot：最后一个点的位置，点在开头或不存在都算无扩展名
  const dot = name.lastIndexOf('.')
  if (dot <= 0 || dot === name.length - 1) return '—'
  return name.slice(dot + 1).toUpperCase()
}
/**
 * 校验可见范围表单并组装契约结构：未选档位、roles/users 名单为空时 toast 拦截。
 * @param type 所选档位（空串表示未选，上传必选）。
 * @param roleIds roles 档勾选的部门角色标识列表。
 * @param userIds users 档勾选的员工标识列表。
 * @returns 组装好的 VisibilityScope；校验不通过返回 null（已 toast 原因）。
 */
function buildVisibility(
  type: '' | VisibilityType,
  roleIds: string[],
  userIds: string[],
): VisibilityScope | null {
  if (!type) {
    demo.toast(t('admin.lib.scopeRequiredToast'))
    return null
  }
  if (type === 'roles') {
    if (!roleIds.length) {
      demo.toast(t('admin.lib.scopeRolesRequiredToast'))
      return null
    }
    return { type, roleIds: [...roleIds] }
  }
  if (type === 'users') {
    if (!userIds.length) {
      demo.toast(t('admin.lib.scopeUsersRequiredToast'))
      return null
    }
    return { type, userIds: [...userIds] }
  }
  // company/admin_only 不带名单，旧名单由服务端整体替换清空
  return { type }
}
// 勾选/取消名单中的一项（角色/员工多选共用）：勾上加入、取消移除，不重复。
// 参数 list：当前勾选标识列表（响应式数组本身）；id：被操作的标识；checked：勾选后状态。无返回值。
function toggleId(list: string[], id: string, checked: boolean): void {
  if (checked && !list.includes(id)) list.push(id)
  if (!checked) {
    // index：取消项在列表中的位置，找到才移除
    const index = list.indexOf(id)
    if (index >= 0) list.splice(index, 1)
  }
}
// 按关键词过滤员工候选（指定人多选共用）：姓名或邮箱包含关键词即命中，空关键词全量。
// 参数 keyword：搜索关键词；返回值：候选员工列表（含停用，恢复后范围生效）。
function userCandidates(keyword: string): AdminUser[] {
  // kw：去空格小写后的关键词，邮箱匹配不分大小写
  const kw = keyword.trim().toLowerCase()
  if (!kw) return allUsers.value
  return allUsers.value.filter(
    (u) => u.name.includes(keyword.trim()) || u.email.toLowerCase().includes(kw),
  )
}
/**
 * 删除一份资料：先弹应用内确认框（删除后 AI 无法再检索、进回收站保留 30 天），
 * 确认后调真实接口删除进回收站，成功 toast 并刷新列表；
 * 失败走持久错误条显示服务端 message。
 * @param doc 要删除的资料条目。
 */
async function delLib(doc: KnowledgeDocument): Promise<void> {
  if (
    !(await confirmDialog({ message: t('admin.lib.delConfirm', { name: doc.name }), danger: true }))
  )
    return
  libBusyId.value = doc.id
  try {
    await deleteDocument(doc.id)
    demo.toast(t('admin.lib.delToast', { name: doc.name }))
    await loadLibrary()
  } catch (err) {
    await reportLibError(err)
  } finally {
    libBusyId.value = ''
  }
}

/* ---------- 企业资料库回收站 ---------- */
// 回收站视图开关：true 时资料库子页面切换为回收站视图（隐藏资料列表工具栏/筛选/表格），
// 入口在资料库工具栏，资料库本身仅管理员可见，回收站随之仅管理员可见。
const recycleOpen = ref(false)
// 回收站分页与列表：recyclePage 当前页码（从 1 起）；recyclePer 每页条数默认 10
// （可选 10/20/30/50/100，与资料列表同一套 Pager）；recycleRows 本页已删除资料；
// recycleTotal 回收站总份数；recycleLoading 加载中标记。
const recyclePage = ref(1)
const recyclePer = ref(10)
const recycleRows = ref<RecycleBinDocument[]>([])
const recycleTotal = ref(0)
const recycleLoading = ref(false)
// 正在恢复/立即物理删除的回收站资料标识，防重复点击；空串表示无。
const recycleBusyId = ref('')
/**
 * 拉回收站列表：按当前页码与每页条数取已删除资料（每条带删除时间、
 * 到期自动物理删除时间与剩余天数倒计时）；失败走资料库持久错误条
 * 显示服务端 message，不静默装作回收站为空。
 * 本页被恢复/物理删空但还有数据时回退一页重拉，不停留在空页。
 */
async function loadRecycleBin(): Promise<void> {
  recycleLoading.value = true
  try {
    // result：本页回收站条目与总份数（PageResult）
    const result = await listRecycleBin({ page: recyclePage.value, pageSize: recyclePer.value })
    recycleRows.value = result.items
    recycleTotal.value = result.total
    libError.value = ''
    if (!result.items.length && result.total > 0 && recyclePage.value > 1) {
      recyclePage.value -= 1
      await loadRecycleBin()
    }
  } catch (err) {
    await reportLibError(err)
  } finally {
    recycleLoading.value = false
  }
}
/**
 * 打开回收站视图：切到回收站并回第一页拉列表（已在第一页直接拉，
 * 不在第一页靠分页 watch 拉，避免重复请求）。
 */
function openRecycleBin(): void {
  recycleOpen.value = true
  if (recyclePage.value !== 1) recyclePage.value = 1
  else void loadRecycleBin()
}
// 回收站分页变化重新拉本页（仅回收站视图打开时，避免资料列表翻页误触发）。
watch([recyclePage, recyclePer], () => {
  if (recycleOpen.value) void loadRecycleBin()
})
// 语言切换后回收站打开着则重拉：清掉旧语言错误文案，倒计时文案随语言刷新。
watch(locale, () => {
  if (recycleOpen.value) void loadRecycleBin()
})
/**
 * 回收站自动物理删除倒计时文案：剩余天数 + 到期时间，每行必显；
 * 没手动立即删除的到期自动物理删除，remainingDays 为 0 时明示今日到期、
 * 即将自动删除，剩余 1 天英文用单数说法。
 * @param item 回收站条目（remainingDays/expiresAt 以服务端为准）。
 * @returns 倒计时展示文案。
 */
function recycleCountdownLabel(item: RecycleBinDocument): string {
  // expires：到期自动物理删除时间，本地时区展示
  const expires = formatDateTime(item.expiresAt)
  if (item.remainingDays <= 0) return t('admin.lib.recycleDueToday', { expires })
  if (item.remainingDays === 1) {
    return t('admin.lib.recycleCountdownOne', { days: item.remainingDays, expires })
  }
  return t('admin.lib.recycleCountdown', { days: item.remainingDays, expires })
}
/**
 * 从回收站恢复一份资料：成功 toast 并同时刷新回收站与资料列表
 * （恢复的资料回到资料库）；失败走持久错误条显示服务端 message。
 * @param item 要恢复的回收站条目。
 */
async function restoreRecycle(item: RecycleBinDocument): Promise<void> {
  recycleBusyId.value = item.id
  try {
    await restoreDocument(item.id)
    demo.toast(t('admin.lib.restoreToast', { name: item.name }))
    await Promise.all([loadRecycleBin(), loadLibrary()])
  } catch (err) {
    await reportLibError(err)
  } finally {
    recycleBusyId.value = ''
  }
}
/**
 * 立即物理删除回收站一份资料：先弹应用内确认框明示不可恢复、
 * 将释放全部版本合计空间，确认后不等 30 天到期立即彻底删除；
 * 成功 toast 并同时刷新回收站与资料列表，失败走持久错误条。
 * @param item 要立即物理删除的回收站条目。
 */
async function purgeRecycle(item: RecycleBinDocument): Promise<void> {
  // size：全部版本合计大小格式化文案，确认与成功提示共用（释放空间口径）
  const size = formatFileSize(item.totalSize)
  if (
    !(await confirmDialog({
      message: t('admin.lib.purgeConfirm', { name: item.name, size }),
      confirmText: t('admin.lib.purge'),
      danger: true,
    }))
  )
    return
  recycleBusyId.value = item.id
  try {
    await purgeDocument(item.id)
    demo.toast(t('admin.lib.purgeToast', { name: item.name, size }))
    await Promise.all([loadRecycleBin(), loadLibrary()])
  } catch (err) {
    await reportLibError(err)
  } finally {
    recycleBusyId.value = ''
  }
}
/**
 * 更新资料版本：打开文件选择选一个新文件，校验 200MB 上限后调 PUT content；
 * 名称与类型都可换、名称随新文件，成功后版本加一、状态变待解析并刷新列表。
 * @param doc 要更新版本的资料条目。
 */
function updateLib(doc: KnowledgeDocument): void {
  // input：临时文件选择框，选完即弃；行内按钮触发，不占页面布局
  const input = document.createElement('input')
  input.type = 'file'
  // 一期资料库白名单：选文件先过滤为 TXT/Word/PPT/PDF/Excel/Markdown，提交前再校验扩展名
  input.accept = ALLOWED_DOCUMENT_ACCEPT
  input.onchange = () => {
    // file：用户所选的新版本文件，未选（取消）直接返回
    const file = input.files?.[0]
    if (!file) return
    void submitUpdateLib(doc, file)
  }
  input.click()
}
/**
 * 提交更新版本文件：大小超限前端先拦，成功 toast 新版本号并刷新，失败错误条提示。
 * @param doc 要更新版本的资料条目。
 * @param file 新版本原文件。
 */
async function submitUpdateLib(doc: KnowledgeDocument, file: File): Promise<void> {
  // 一期白名单校验：扩展名不合规直接提示，不发请求（服务端隔离只作防改后缀兜底）
  if (!isAllowedDocumentFile(file.name)) {
    libError.value = `${file.name}：${t('admin.lib.fileTypeNotAllowed')}`
    demo.toast(libError.value)
    return
  }
  if (file.size > MAX_DOCUMENT_SIZE) {
    libError.value = `${file.name}：${t('admin.lib.fileTooLarge')}`
    demo.toast(libError.value)
    return
  }
  libBusyId.value = doc.id
  // 先亮出进度条（0 字节），接口层随后逐次回调真实发送进度
  libTransfer.value = { kind: 'update', name: file.name, loaded: 0, total: file.size, percent: 0 }
  try {
    // updated：更新后的资料，版本号与新名称以服务端为准
    const updated = await updateDocumentContent(
      doc.id,
      file,
      libTransferCallback('update', file.name),
    )
    // 新版本文件被隔离时 toast 明示隔离影响，不误报待解析
    demo.toast(
      updated.quarantined
        ? t('admin.lib.updateQuarantinedToast', { name: updated.name, version: updated.version })
        : t('admin.lib.updateToast', { name: updated.name, version: updated.version }),
    )
    await loadLibrary()
  } catch (err) {
    await reportLibError(err)
  } finally {
    libBusyId.value = ''
    libTransfer.value = null
  }
}
/**
 * 重新处理资料：先弹应用内确认框说清影响（复用既有 confirmDialog 风格），
 * 确认后按 scope 触发——parse 整份重新解析回待解析，summary 只补图片
 * 表格摘要不重解析；已在队列/处理中/摘要生成中/已隔离服务端 409，
 * 错误条显示服务端 message。成功后刷新列表，轮询自动跟进徽标进度。
 * @param doc 要重新处理的资料条目。
 * @param scope 重新处理范围：parse 整份重新解析、summary 只补摘要。
 */
async function retryLib(doc: KnowledgeDocument, scope: ReprocessScope): Promise<void> {
  // confirmKey/toastKey：按范围取确认与成功文案键名
  const confirmKey =
    scope === 'summary' ? 'admin.lib.retrySummaryConfirm' : 'admin.lib.retryParseConfirm'
  if (!(await confirmDialog({ message: t(confirmKey, { name: doc.name }) }))) return
  libBusyId.value = doc.id
  try {
    await reprocessDocument(doc.id, scope)
    demo.toast(
      t(scope === 'summary' ? 'admin.lib.retrySummaryToast' : 'admin.lib.retryParseToast', {
        name: doc.name,
      }),
    )
    await loadLibrary()
  } catch (err) {
    await reportLibError(err)
  } finally {
    libBusyId.value = ''
  }
}
/**
 * 下载资料原文件：带令牌取 blob 再借临时 a 标签保存，文件名用资料名；
 * 失败走持久错误条显示服务端 message（如无权 404）。
 * @param doc 要下载的资料条目。
 */
async function downloadLib(doc: KnowledgeDocument): Promise<void> {
  libBusyId.value = doc.id
  // 先亮出进度条：总大小未知（等响应头 Content-Length），先转圈显示已下载大小
  libTransfer.value = { kind: 'download', name: doc.name, loaded: 0, total: null, percent: null }
  try {
    // blob：当前版本原文件内容；url：临时对象地址，触发保存后立即释放
    const blob = await downloadDocument(doc.id, libTransferCallback('download', doc.name))
    const url = URL.createObjectURL(blob)
    // a：临时下载链接，download 属性定保存文件名
    const a = document.createElement('a')
    a.href = url
    a.download = doc.name
    a.click()
    URL.revokeObjectURL(url)
    demo.toast(t('admin.lib.downloadToast', { name: doc.name }))
  } catch (err) {
    await reportLibError(err)
  } finally {
    libBusyId.value = ''
    libTransfer.value = null
  }
}
/**
 * 资料库行内下拉菜单命令分发：鼠标移上「操作」展开菜单，点选后按命令执行
 * 编辑/设置范围（同一弹框）、更新版本、重新处理、下载或删除。
 * @param command 菜单项命令标识（edit/scope/update/retryParse/retrySummary/download/delete）。
 * @param doc 该行资料条目。
 */
function libAction(command: string, doc: KnowledgeDocument): void {
  if (command === 'edit' || command === 'scope') openEditDoc(doc)
  else if (command === 'update') updateLib(doc)
  else if (command === 'retryParse') void retryLib(doc, 'parse')
  else if (command === 'retrySummary') void retryLib(doc, 'summary')
  else if (command === 'download') void downloadLib(doc)
  else if (command === 'delete') void delLib(doc)
}
// 以下为「编辑资料」弹框（改名、改分类、设置可见范围同一弹框）：
// 四档单选，选 roles 出角色多选、选 users 出员工多选，打开时按现有范围回填。
/* 编辑资料弹框 */
// 编辑弹框是否打开；docEditItem 为正在编辑的资料（保存定位与标题用）。
const docEditOpen = ref(false)
const docEditItem = ref<KnowledgeDocument | null>(null)
// 编辑表单：名称、分类（留空保存即清空分类）、可见范围档位与两类名单、指定人搜索词。
const docEditName = ref('')
const docEditCategory = ref('')
const docEditScopeType = ref<VisibilityType>('company')
const docEditRoleIds = ref<string[]>([])
const docEditUserIds = ref<string[]>([])
const docEditUserSearch = ref('')
// 保存中标记，防重复提交。
const savingDoc = ref(false)
// 计算属性：编辑弹框指定人候选，按搜索词过滤全部员工。
const docEditCandidates = computed(() => userCandidates(docEditUserSearch.value))
/**
 * 打开编辑资料弹框并回填名称、分类与现有可见范围。
 * @param doc 要编辑的资料条目。
 */
function openEditDoc(doc: KnowledgeDocument): void {
  docEditItem.value = doc
  docEditName.value = doc.name
  docEditCategory.value = doc.category ?? ''
  docEditScopeType.value = doc.visibility.type
  docEditRoleIds.value = [...(doc.visibility.roleIds ?? [])]
  docEditUserIds.value = [...(doc.visibility.userIds ?? [])]
  docEditUserSearch.value = ''
  docEditOpen.value = true
}
/**
 * 保存编辑资料：校验名称非空、分类长度与可见范围名单后调 PATCH
 * （分类传空字符串清空），成功关弹框、toast 并刷新列表与分类。
 */
async function saveEditDoc(): Promise<void> {
  // doc：正在编辑的资料，弹框打开时必有
  const doc = docEditItem.value
  if (!doc) return
  if (!docEditName.value.trim()) return demo.toast(t('admin.lib.nameRequiredToast'))
  if (docEditCategory.value.trim().length > 100)
    return demo.toast(t('admin.lib.categoryTooLongToast'))
  // visibility：组装好的可见范围，校验不通过已 toast 并返回 null
  const visibility = buildVisibility(
    docEditScopeType.value,
    docEditRoleIds.value,
    docEditUserIds.value,
  )
  if (!visibility) return
  savingDoc.value = true
  try {
    // updated：保存后的资料，名称以服务端为准
    const updated = await updateDocument(doc.id, {
      name: docEditName.value.trim(),
      category: docEditCategory.value.trim(),
      visibility,
    })
    docEditOpen.value = false
    demo.toast(t('admin.lib.docSavedToast', { name: updated.name }))
    await loadLibrary()
  } catch (err) {
    await reportLibError(err)
  } finally {
    savingDoc.value = false
  }
}
// 以下为「上传资料」弹框：多文件选择、必选可见范围四档、可填分类，
// 提交时逐个文件依次调单文件接口，成功保留、失败逐个提示不整批回滚。
/* 上传资料弹框 */
// 上传弹框是否打开。
const uploadOpen = ref(false)
// 已选择待上传的文件列表（File 对象本身，逐个上传用）。
const upFiles = ref<File[]>([])
// 上传表单：分类（可输入新分类）、可见范围档位（空串未选、必选）与两类名单、指定人搜索词。
const upCategory = ref('')
const upScopeType = ref<'' | VisibilityType>('')
const upRoleIds = ref<string[]>([])
const upUserIds = ref<string[]>([])
const upUserSearch = ref('')
// 上传中标记，防重复提交，提交期间禁用按钮与关闭。
const uploading = ref(false)
// 逐个文件上传进度与结果：提交时按所选文件逐个建条目，上传中实时更新
// 已发送字节与百分比，结束标成功/失败（失败带原因保留展示，不整批回滚）。
interface UploadItemProgress {
  /** 对应 File 对象：叉掉失败条目时按引用同步移出待重试列表。 */
  file: File
  /** 文件名。 */
  name: string
  /** 文件大小（字节），逐文件行内展示用。 */
  size: number
  /** 已发送字节数（接口层实测，钳制不超过文件大小）。 */
  loaded: number
  /** 完成百分比 0-100。 */
  percent: number
  /** 状态：waiting 等待、uploading 上传中、done 成功、failed 失败。 */
  status: 'waiting' | 'uploading' | 'done' | 'failed'
  /** 失败原因（服务端 message 为准），非失败为空串。 */
  message: string
  /** 是否被服务端隔离（可执行等文件）：成功但隔离时明示隔离影响。 */
  quarantined: boolean
}
const upProgress = ref<UploadItemProgress[]>([])
// 计算属性：已处理文件数（成功+失败），多文件顶部文字报个数用，不再画总进度条。
const upDoneCount = computed(
  () =>
    upProgress.value.filter((item) => item.status === 'done' || item.status === 'failed').length,
)
// 计算属性：上传弹框指定人候选，按搜索词过滤全部员工。
const upCandidates = computed(() => userCandidates(upUserSearch.value))
// 打开上传弹框并清空上次的文件、分类、范围与结果，避免残留误提交。无参数；无返回值。
function openUpload(): void {
  upFiles.value = []
  upCategory.value = ''
  upScopeType.value = ''
  upRoleIds.value = []
  upUserIds.value = []
  upUserSearch.value = ''
  upProgress.value = []
  uploadOpen.value = true
}
// 记录用户所选文件（多选）。参数 e：隐藏 file input 的 change 事件。无返回值。
function pickFiles(e: Event): void {
  upFiles.value = [...((e.target as HTMLInputElement).files ?? [])]
  upProgress.value = []
}
// 叉掉已选列表中单个文件（未提交时）：只移出选择列表，不关弹框。
// 参数 index：已选列表下标。无返回值。
function removePickedFile(index: number): void {
  upFiles.value = upFiles.value.filter((_, i) => i !== index)
}
// 叉掉进度列表中单个条目（上传结束后的成功/失败条目）：不关弹框；
// 失败条目同时按 File 引用移出待重试列表，重新提交不再重试它；
// 成功条目只是关掉结果展示，已上传资料不回滚不删除。
// 上传中不显示叉按钮（接口层无取消通道），避免中断正在传的文件与下标错位。
// 参数 index：进度列表下标。无返回值。
function removeProgressItem(index: number): void {
  // item：要移除的进度条目，取不到直接返回
  const item = upProgress.value[index]
  if (!item || uploading.value) return
  if (item.status === 'failed') {
    upFiles.value = upFiles.value.filter((file) => file !== item.file)
  }
  upProgress.value = upProgress.value.filter((_, i) => i !== index)
}
/**
 * 提交上传：校验必选可见范围与分类长度后，逐个文件依次上传（同一范围与分类）；
 * 超 200MB 的文件前端先拦记为失败，其余照常上传；全部成功且无隔离
 * 关弹框回第一页，有隔离或部分失败保留弹框逐个显示结果与隔离说明，
 * 成功文件不回滚、失败文件留在选择列表可重试。
 */
async function submitUpload(): Promise<void> {
  if (!upFiles.value.length) return demo.toast(t('admin.lib.noFiles'))
  if (upCategory.value.trim().length > 100) return demo.toast(t('admin.lib.categoryTooLongToast'))
  // visibility：组装好的可见范围，校验不通过已 toast 并返回 null
  const visibility = buildVisibility(upScopeType.value, upRoleIds.value, upUserIds.value)
  if (!visibility) return
  uploading.value = true
  // 逐个文件建进度条目（等待状态），随后依次上传实时更新
  upProgress.value = upFiles.value.map((file) => ({
    file,
    name: file.name,
    size: file.size,
    loaded: 0,
    percent: 0,
    status: 'waiting' as const,
    message: '',
    quarantined: false,
  }))
  // failedFiles：上传失败的文件，保留在选择列表供改范围/分类后重试
  const failedFiles: File[] = []
  // okCount：成功份数，汇总 toast 用
  let okCount = 0
  // quarantinedCount：成功但被隔离份数，有隔离时保留弹框明示影响
  let quarantinedCount = 0
  try {
    for (const [index, file] of upFiles.value.entries()) {
      // item：该文件的进度条目，上传过程与结果都写回它
      const item = upProgress.value[index]
      // 进度条目与文件同序建好，取不到属异常情况，跳过该文件不中断其余
      if (!item) continue
      // 一期白名单逐个校验：不合规记失败保留展示可叉掉，其余文件照常上传
      if (!isAllowedDocumentFile(file.name)) {
        item.status = 'failed'
        item.message = t('admin.lib.fileTypeNotAllowed')
        failedFiles.push(file)
        continue
      }
      if (file.size > MAX_DOCUMENT_SIZE) {
        item.status = 'failed'
        item.message = t('admin.lib.fileTooLarge')
        failedFiles.push(file)
        continue
      }
      item.status = 'uploading'
      try {
        // created：已创建资料，quarantined 为 true 表示文件被隔离存放
        const created = await uploadDocument(file, visibility, upCategory.value, (progress) => {
          // 已发送字节钳制到文件大小内（multipart 边界开销不算进文件进度）
          item.loaded = Math.min(progress.loaded, file.size)
          item.percent =
            progress.percent ?? (file.size ? Math.round((item.loaded / file.size) * 100) : 0)
        })
        item.loaded = file.size
        item.percent = 100
        item.status = 'done'
        // 隔离标记写回条目，行内明示已隔离与影响，不误报待解析
        item.quarantined = created.quarantined
        if (created.quarantined) quarantinedCount += 1
        okCount += 1
      } catch (err) {
        // 单个文件失败不中断其余文件，原因逐个记录展示（服务端 message 为准）
        item.status = 'failed'
        item.message = apiErrorMessage(err, t)
        failedFiles.push(file)
        if (await leaveIfNoLongerAdmin(err)) return
      }
    }
    if (!failedFiles.length && !quarantinedCount) {
      uploadOpen.value = false
      libPage.value = 1
      demo.toast(t('admin.lib.uploadToast', { count: okCount }))
    } else if (!failedFiles.length) {
      // 全部成功但有隔离文件：保留弹框展示隔离说明，清空选择防重复提交，
      // 用户看完点取消关闭，列表里也有已隔离标记
      upFiles.value = []
      libPage.value = 1
      demo.toast(
        t('admin.lib.uploadQuarantinedToast', { count: okCount, quarantined: quarantinedCount }),
      )
    } else {
      upFiles.value = failedFiles
      demo.toast(t('admin.lib.uploadPartialToast', { ok: okCount, fail: failedFiles.length }))
    }
    // 无论成败都刷新列表与分类：成功文件已入库，失败不回滚
    if (okCount > 0) await loadLibrary()
  } finally {
    uploading.value = false
  }
}

// 以下为用量统计子页面（真实接口）：近 30 天默认区间，总览卡片、按来源端/模型/天拆分、
// 按员工分页统计与 CSV 导出（导出由服务端记审计）。失败走持久错误条，不静默空数据。
/* ---------- 用量统计 ---------- */
// 统计日期范围：statsFrom/statsTo 起止日期（YYYY-MM-DD，含两端），默认最近 30 天含今天。
const statsRange = defaultStatsDateRange()
const statsFrom = ref(statsRange.from)
const statsTo = ref(statsRange.to)
// 用量总览数据：管理首页摘要与统计子页面共用同一份，未加载时为 null。
const statsOverview = ref<StatsOverview | null>(null)
// 按员工统计：statsUserRows 本页条目、statsUserTotal 总人数、statsSort 排序方式、
// statsUserPage/statsUserPer 分页（每页可选 10/20/30/50/100，默认 10）。
const statsUserRows = ref<UserStats[]>([])
const statsUserTotal = ref(0)
const statsSort = ref<StatsUserSort>('messages')
const statsUserPage = ref(1)
const statsUserPer = ref(10)
// 统计加载/导出进行中标记与持久错误文案：加载时显示占位，导出时禁用按钮防重复下载，
// 失败常驻错误条显示服务端 message，成功刷新后清除。
const statsLoading = ref(false)
const statsExporting = ref(false)
const statsError = ref('')
// 明细选项卡：model 按模型 / daily 按天趋势 / user 按员工，默认按模型。
const statsTab = ref<'model' | 'daily' | 'user'>('model')
// 按模型/按天前端分页：页码与每页条数（默认 10），总页数<=1 不显示控件。
const statsModelPage = ref(1)
const statsModelPer = ref(10)
const statsDailyPage = ref(1)
const statsDailyPer = ref(10)
/** 按模型当前页切片。 */
const statsModelRows = computed(() => (statsOverview.value?.byModel ?? []).slice((statsModelPage.value - 1) * statsModelPer.value, statsModelPage.value * statsModelPer.value))
/** 按天当前页切片。 */
const statsDailyRows = computed(() => (statsOverview.value?.daily ?? []).slice((statsDailyPage.value - 1) * statsDailyPer.value, statsDailyPage.value * statsDailyPer.value))
/**
 * 数字展示格式：按当前语言加千分位（如 1,286），无值时显示「—」不编造 0。
 * @param value 要展示的数字，可为 null/undefined（无数据）。
 * @returns 格式化后的字符串。
 */
function fmtNum(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : value.toLocaleString(locale.value)
}
/**
 * 平均评分展示格式：保留一位小数，无评分时显示「—」。
 * @param value 平均评分（0–10），可为 null/undefined（无评分）。
 * @returns 形如 8.4 的字符串，或「—」。
 */
function fmtRating(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : value.toFixed(1)
}
/**
 * 报告统计/低分/审计错误：写入对应子页面持久错误条并 toast，
 * 403 先核对身份是否已变更（已不是管理员则离开管理页）。
 * @param err 捕获到的错误，文案经 apiErrorMessage（403/409 用服务端 message）。
 * @param target 错误条归属：stats 用量统计、low 低分复盘、audit 操作记录。
 */
async function reportStatsError(
  err: unknown,
  target: 'stats' | 'low' | 'audit',
): Promise<void> {
  if (await leaveIfNoLongerAdmin(err)) return
  // message：要常驻展示的错误文案
  const message = apiErrorMessage(err, t)
  if (target === 'stats') statsError.value = message
  else if (target === 'low') lowError.value = message
  else auditError.value = message
  demo.toast(message)
}
/**
 * 拉用量统计：总览与按员工本页并行拉取，任一失败走持久错误条。
 * 日期范围不合法（起始晚于结束）时直接提示、不发请求。
 */
async function loadStats(): Promise<void> {
  if (!isValidDateRange(statsFrom.value, statsTo.value)) {
    statsError.value = t('admin.stats.dateInvalid')
    return
  }
  statsLoading.value = true
  try {
    // [overview, users]：总览与按员工统计并行结果，区间与排序以当前筛选为准
    const [overview, users] = await Promise.all([
      getStatsOverview({ from: statsFrom.value, to: statsTo.value }),
      listStatsByUser({
        from: statsFrom.value,
        to: statsTo.value,
        sort: statsSort.value,
        page: statsUserPage.value,
        pageSize: statsUserPer.value,
      }),
    ])
    statsOverview.value = overview
    statsUserRows.value = users.items
    statsUserTotal.value = users.total
    statsError.value = ''
  } catch (err) {
    await reportStatsError(err, 'stats')
  } finally {
    statsLoading.value = false
  }
}
/** 统计筛选变化（日期/排序）：回第一页并拉取，已在第一页时直接拉。 */
function statsFilterChanged(): void {
  if (statsUserPage.value !== 1) statsUserPage.value = 1
  else void loadStats()
}
// 按员工统计分页变化重新拉本页（仅在统计子页面时，避免其他子页面误触发）。
watch([statsUserPage, statsUserPer], () => {
  if (sec.value === 'stats') void loadStats()
})
/**
 * 管理首页用量摘要：静默拉近 30 天总览填首页说明行；
 * 失败不打扰首页（说明行回落通用文案），进统计子页面时再走错误条准确提示。
 */
async function loadHomeStats(): Promise<void> {
  try {
    // range：近 30 天默认区间，与统计子页面初始区间一致
    const range = defaultStatsDateRange()
    statsOverview.value = await getStatsOverview(range)
  } catch {
    // 首页摘要拉不到不报错：保留通用说明，统计子页面加载时会给出准确错误
  }
}
// 计算属性：管理首页用量说明行，有总览数据时显示真实数字，否则通用文案。
const homeUsageDesc = computed(() =>
  statsOverview.value
    ? t('admin.home.usageDescLive', {
        messages: fmtNum(statsOverview.value.messageCount),
        rating: fmtRating(statsOverview.value.averageRating),
        low: fmtNum(statsOverview.value.lowScoreCount),
        users: fmtNum(statsOverview.value.activeUsers),
      })
    : t('admin.home.usageDesc'),
)
/**
 * 导出用量 CSV：按当前统计区间调服务端导出（format=csv，服务端记审计），
 * 带鉴权下载 blob 后触发浏览器保存，文件名带区间便于区分多个报表。
 */
async function exportStatsReport(): Promise<void> {
  if (statsExporting.value) return
  if (!isValidDateRange(statsFrom.value, statsTo.value)) {
    statsError.value = t('admin.stats.dateInvalid')
    return
  }
  statsExporting.value = true
  try {
    // blob：服务端生成的 CSV 文件内容；url：其临时下载地址，用完即释放
    const blob = await exportStatsCsv({ from: statsFrom.value, to: statsTo.value })
    const url = URL.createObjectURL(blob)
    // a：临时下载链接元素，指向 blob 并指定带区间的文件名，点击后即下载
    const a = document.createElement('a')
    a.href = url
    a.download = statsExportFilename(statsFrom.value, statsTo.value)
    a.click()
    URL.revokeObjectURL(url)
    statsError.value = ''
    demo.toast(t('admin.home.exportDoneToast'))
  } catch (err) {
    await reportStatsError(err, 'stats')
  } finally {
    statsExporting.value = false
  }
}

// 以下为低分回答复盘子页面（真实接口）：按处理状态与时间段分页查看原文与纠错反馈，
// 处理后标记已复盘并可记处理说明，服务端留审计。阈值由企业设置决定，不写死分数。
/* ---------- 低分回答复盘 ---------- */
// 低分筛选条件：lowStatus 处理状态（pending 待复盘/handled 已复盘，默认待复盘）；
// lowFrom/lowTo 时间段起止日期（YYYY-MM-DD，空为不限）。
const lowStatus = ref<LowScoreStatus>('pending')
const lowFrom = ref('')
const lowTo = ref('')
// 低分列表与分页：lowRows 本页条目、lowTotal 总条数、lowPage/lowPer 分页（默认每页 10）。
const lowRows = ref<LowScoreMessage[]>([])
const lowTotal = ref(0)
const lowPage = ref(1)
const lowPer = ref(10)
// 低分加载进行中标记与持久错误文案：失败常驻错误条，不静默空列表。
const lowLoading = ref(false)
const lowError = ref('')
// 复盘弹框状态：lowHandleOpen 是否打开；lowHandleItem 正在复盘的条目；
// lowHandleNote 处理说明（可选，≤500 字）；lowHandling 提交中标记防重复。
const lowHandleOpen = ref(false)
const lowHandleItem = ref<LowScoreMessage | null>(null)
const lowHandleNote = ref('')
const lowHandling = ref(false)
/** 拉低分回答本页：带状态/日期/分页调真实接口；日期不合法时提示且不发请求。 */
async function loadLowScores(): Promise<void> {
  if (!isValidDateRange(lowFrom.value, lowTo.value)) {
    lowError.value = t('admin.stats.dateInvalid')
    return
  }
  lowLoading.value = true
  try {
    // result：本页低分回答与总数
    const result = await listLowScoreMessages({
      status: lowStatus.value,
      from: lowFrom.value || undefined,
      to: lowTo.value || undefined,
      page: lowPage.value,
      pageSize: lowPer.value,
    })
    lowRows.value = result.items
    lowTotal.value = result.total
    lowError.value = ''
  } catch (err) {
    await reportStatsError(err, 'low')
  } finally {
    lowLoading.value = false
  }
}
/** 低分筛选变化：回第一页并拉取，已在第一页时直接拉。 */
function lowFilterChanged(): void {
  if (lowPage.value !== 1) lowPage.value = 1
  else void loadLowScores()
}
// 低分分页变化重新拉本页（仅在低分子页面时）。
watch([lowPage, lowPer], () => {
  if (sec.value === 'low') void loadLowScores()
})
/**
 * 打开复盘弹框：记录目标条目并清空处理说明，等管理员确认。
 * @param item 要标记已复盘的低分回答条目。
 */
function openLowHandle(item: LowScoreMessage): void {
  lowHandleItem.value = item
  lowHandleNote.value = ''
  lowHandleOpen.value = true
}
/**
 * 确认标记已复盘：带处理说明调接口，成功关弹框、toast 并刷新本页
 * （待复盘列表中该条随即消失）；失败保留弹框与输入，错误条提示。
 */
async function confirmLowHandle(): Promise<void> {
  if (!lowHandleItem.value || lowHandling.value) return
  lowHandling.value = true
  try {
    await handleLowScoreMessage(lowHandleItem.value.messageId, lowHandleNote.value)
    lowHandleOpen.value = false
    lowHandleItem.value = null
    demo.toast(t('admin.low.handledToast'))
    await loadLowScores()
  } catch (err) {
    await reportStatsError(err, 'low')
  } finally {
    lowHandling.value = false
  }
}

// 以下为操作记录（审计日志）子页面（真实接口）：按操作人、动作、来源端、时间段
// 分页查询，只读不可删。操作人下拉复用管人页全部员工名单（allUsers）。
/* ---------- 操作记录 ---------- */
// 审计筛选条件：auditUserId 操作人标识（空为全部）；auditAction 动作编码（空为全部）；
// auditPlatform 来源端（空为全部）；auditFrom/auditTo 时间段起止日期（空为不限）。
const auditUserId = ref('')
// 操作人下拉输入筛选：auditOperatorKeyword 输入关键词；auditOperatorOpen 下拉展开标记；
// 选中后输入框显示操作人姓名，清空输入即恢复全部操作人。
const auditOperatorKeyword = ref('')
const auditOperatorOpen = ref(false)
/**
 * 操作人候选：按输入关键词模糊过滤姓名或邮箱（复用 userCandidates），
 * 空关键词全量；返回值：候选员工列表。
 */
const auditOperatorCandidates = computed(() => userCandidates(auditOperatorKeyword.value))
/**
 * 选中操作人：记标识、输入框回填姓名、收起下拉并按新筛选重查。
 * 参数 user：选中的员工；传 null 表示全部操作人。无返回值。
 */
function pickAuditOperator(user: AdminUser | null): void {
  auditUserId.value = user?.id ?? ''
  auditOperatorKeyword.value = user?.name ?? ''
  auditOperatorOpen.value = false
  auditFilterChanged()
}
/**
 * 操作人输入变化：展开下拉实时过滤；输入清空时同步取消已选操作人并重查。无返回值。
 */
function auditOperatorInput(): void {
  auditOperatorOpen.value = true
  if (!auditOperatorKeyword.value.trim() && auditUserId.value) {
    auditUserId.value = ''
    auditFilterChanged()
  }
}
const auditAction = ref('')
const auditPlatform = ref<'' | AdminPlatform>('')
const auditFrom = ref('')
const auditTo = ref('')
// 审计列表与分页：auditRows 本页条目、auditTotal 总条数、auditPage/auditPer 分页（默认每页 10）。
const auditRows = ref<AuditLog[]>([])
const auditTotal = ref(0)
const auditPage = ref(1)
const auditPer = ref(10)
// 审计加载进行中标记与持久错误文案：失败常驻错误条，不静默空列表。
const auditLoading = ref(false)
const auditError = ref('')
// 动作筛选下拉选项：已知动作编码清单，展示名经 auditActionLabel 取词。
const auditActionOptions = AUDIT_ACTION_OPTIONS
/**
 * 拉审计日志本页：员工名单未加载时先补拉（操作人下拉要用），再带筛选分页调接口；
 * 日期不合法时提示且不发请求。
 */
async function loadAuditLogs(): Promise<void> {
  if (!isValidDateRange(auditFrom.value, auditTo.value)) {
    auditError.value = t('admin.stats.dateInvalid')
    return
  }
  auditLoading.value = true
  try {
    // 操作人下拉名单：管人页未打开过时 allUsers 为空，这里补拉一次
    if (!allUsers.value.length) allUsers.value = await listAllAdminUsers()
    // result：本页审计条目与总数
    const result = await listAuditLogs({
      userId: auditUserId.value || undefined,
      action: auditAction.value || undefined,
      platform: auditPlatform.value || undefined,
      from: auditFrom.value || undefined,
      to: auditTo.value || undefined,
      page: auditPage.value,
      pageSize: auditPer.value,
    })
    auditRows.value = result.items
    auditTotal.value = result.total
    auditError.value = ''
  } catch (err) {
    await reportStatsError(err, 'audit')
  } finally {
    auditLoading.value = false
  }
}
/** 审计筛选变化：回第一页并拉取，已在第一页时直接拉。 */
function auditFilterChanged(): void {
  if (auditPage.value !== 1) auditPage.value = 1
  else void loadAuditLogs()
}
// 审计分页变化重新拉本页（仅在审计子页面时）。
watch([auditPage, auditPer], () => {
  if (sec.value === 'audit') void loadAuditLogs()
})
/**
 * 审计对象展示文案：经 formatAuditTarget 把英文类型、标识与 key=value 补充说明
 * 翻译成普通人可读说法（标识与版本号不展示），随界面语言切换。
 * @param log 审计条目。
 * @returns 展示文案，如「资料解析：基础档，16 页，耗时 30 秒，820 个元素，摘要 0/106」。
 */
function auditTargetText(log: AuditLog): string {
  return formatAuditTarget(log, locale.value)
}

/**
 * 审计对象原始值悬停文案：人话文案隐藏的标识与 detail 原文放 title 保留，
 * 便于审计定位；全空时返回 undefined 不挂悬停。
 * @param log 审计条目。
 * @returns 原始值文本或 undefined。
 */
function auditTargetTitle(log: AuditLog): string | undefined {
  // raw：对象名、类型加标识与 detail 原文的拼串
  const raw = auditTargetRawText(log)
  return raw || undefined
}

// 以下为应答审计子页面（真实接口）：管理员查看全企业对话，含已删除会话；
// 打开详情服务端记审计 admin.conversation_view。失败走持久错误条，不静默空列表。
/* ---------- 应答审计 ---------- */
// 筛选条件：empName 关键词（标题/员工姓名/邮箱）；empFrom/empTo 日期段（空为不限）。
const empName = ref('')
const empFrom = ref('')
const empTo = ref('')
// 列表与分页：empRows 本页会话、empTotal 总数、empPage/empPer 分页（默认每页 10）。
const empRows = ref<AdminConversation[]>([])
const empTotal = ref(0)
const empPage = ref(1)
const empPer = ref(10)
// 加载标记与持久错误文案：失败常驻错误条，不静默装作无数据。
const empLoading = ref(false)
const empError = ref('')
/** 拉应答审计会话本页：带关键词、日期与分页调接口；日期不合法时提示不发请求。 */
async function loadEmpConvs(): Promise<void> {
  if (!isValidDateRange(empFrom.value, empTo.value)) {
    empError.value = t('admin.stats.dateInvalid')
    return
  }
  empLoading.value = true
  try {
    // result：本页会话与总数
    const result = await listAdminConversations({
      keyword: empName.value.trim() || undefined,
      from: empFrom.value || undefined,
      to: empTo.value || undefined,
      page: empPage.value,
      pageSize: empPer.value,
    })
    empRows.value = result.items
    empTotal.value = result.total
    empError.value = ''
  } catch (err) {
    empError.value = apiErrorMessage(err, t)
  } finally {
    empLoading.value = false
  }
}
/** 筛选变化：回第一页并拉取，已在第一页时直接拉。 */
function empFilterChanged(): void {
  if (empPage.value !== 1) empPage.value = 1
  else void loadEmpConvs()
}
// 分页变化重新拉本页（仅在应答审计子页面时）。
watch([empPage, empPer], () => {
  if (sec.value === 'emp') void loadEmpConvs()
})
// 详情状态：empConvWho 员工姓名、empConvName 标题、empMsgs 消息、加载与错误标记。
const empConvWho = ref('')
const empConvName = ref('')
const empMsgs = ref<AdminMessage[]>([])
const empConvLoading = ref(false)
const empConvError = ref('')
/**
 * 打开对话详情：按会话 id 拉真实消息（服务端记查看审计）并切详情页。
 * @param row 会话条目。
 */
async function openEmpConv(row: AdminConversation): Promise<void> {
  empConvWho.value = row.owner.name
  empConvName.value = row.title
  empMsgs.value = []
  empConvError.value = ''
  show('empConv')
  empConvLoading.value = true
  try {
    // detail：会话与消息列表
    const detail = await getAdminConversation(row.id)
    empMsgs.value = detail.items
  } catch (err) {
    empConvError.value = apiErrorMessage(err, t)
  } finally {
    empConvLoading.value = false
  }
}

// 以下为管人子页面（真实接口）：部门角色增删改与成员整体替换、员工建号/编辑/停用恢复。
// 把别人设为管理员在编辑员工的系统身份处改；唯一管理员停用/降级服务端 409，文案以服务端为准。
/* ---------- 管人 ---------- */
// 管人页当前页签：role 角色管理 / staff 员工管理。
const peopleTab = ref<'role' | 'staff'>('role')
// 部门角色列表（GET /roles 全量），成员人数含停用员工。
const roles = ref<DeptRole[]>([])
// 全部员工名单（逐页拉完）：角色成员展示与设置成员多选要用，含停用分类展示。
const allUsers = ref<AdminUser[]>([])
// 管人数据加载中标记，表格空状态区分加载中与真无数据。
const peopleLoading = ref(false)
// 管人页持久错误文案：加载/操作失败时常驻页面顶部错误条（toast 只有几秒易错过），
// 成功刷新后清除；空列表时表格内也显示它，不静默装作无数据。
const peopleError = ref('')
// 新建角色的名称与说明输入值；creatingRole 为提交中标记防重复提交。
const newRole = ref('')
const newRoleDesc = ref('')
const creatingRole = ref(false)
// 员工列表筛选：staffSearch 姓名/邮箱关键词；staffStatus 状态筛选（空为全部）；
// staffRoleId 部门角色筛选（空为全部）。
const staffSearch = ref('')
const staffStatus = ref<'' | AdminUser['status']>('')
const staffRoleId = ref('')
// 员工列表分页：staffPage 当前页码（从 1 起）；staffPer 每页条数默认 10；
// staffRows 本页员工；staffTotal 符合筛选的总人数；staffLoading 加载中标记。
const staffPage = ref(1)
const staffPer = ref(10)
const staffRows = ref<AdminUser[]>([])
const staffTotal = ref(0)
const staffLoading = ref(false)
// 计算属性：角色标识到角色名的映射，员工部门角色列与筛选回显共用。
const roleNameById = computed(() => new Map(roles.value.map((r) => [r.id, r.name])))
// 取某角色的成员员工（含停用），供角色表成员列分类展示。
// 参数 roleId：角色标识；返回值：成员员工数组。
const membersOf = (roleId: string) => allUsers.value.filter((u) => u.roleIds.includes(roleId))
// 角色成员展示文案：正常成员直接列名，停用成员名后标「已停用」分类展示，无成员给空提示。
// 参数 role：角色条目；返回值：成员列文案。
function memberText(role: DeptRole): string {
  // mem：该角色全部成员（含停用）
  const mem = membersOf(role.id)
  if (!mem.length) return t('admin.people.noMembers')
  return mem
    .map((u) =>
      u.status === 'disabled' ? `${u.name}（${t('admin.people.memberDisabledTag')}）` : u.name,
    )
    .join(t('admin.people.memberSeparator'))
}
// 员工所属部门角色展示文案：角色名以分隔符拼接，无角色显示「无」。
// 参数 u：员工条目；返回值：部门角色列文案。
function deptRoleNames(u: AdminUser): string {
  // names：员工角色标识映射出的角色名（已删角色查不到名则跳过）
  const names = u.roleIds.map((id) => roleNameById.value.get(id)).filter(Boolean)
  return names.length
    ? names.join(t('admin.people.memberSeparator'))
    : t('admin.people.noDeptRoles')
}
// 系统身份展示文案：admin 管理员、employee 员工。
// 参数 role：契约系统身份枚举；返回值：展示文案。
function identityLabel(role: AdminUser['role']): string {
  return role === 'admin' ? t('admin.people.identityAdmin') : t('admin.people.identityEmployee')
}

/**
 * 403 后核对自己当前身份：身份可能刚被自己或他人改掉，本地缓存 role 已过期。
 * 拉 /me 以服务端为准；已不是管理员则提示并离开管理页，避免停留在无权空列表。
 * @param err 捕获到的错误。
 * @returns true 表示已确认不再是管理员并已跳转，调用方不用再报普通错误。
 */
async function leaveIfNoLongerAdmin(err: unknown): Promise<boolean> {
  if (!(err instanceof ApiError) || err.status !== 403) return false
  // me：服务端当前个人信息，role 以此为准不信本地缓存
  const me = await auth.refreshMe()
  if (!me || me.role === 'admin') return false
  demo.toast(t('admin.people.noLongerAdminToast'))
  await router.push('/')
  return true
}
/**
 * 报告管人页错误：持久错误条 + toast 双提示，403 先核对身份是否已变更。
 * @param err 捕获到的错误，文案经 apiErrorMessage（403/409 用服务端 message）。
 */
async function reportPeopleError(err: unknown): Promise<void> {
  if (await leaveIfNoLongerAdmin(err)) return
  peopleError.value = apiErrorMessage(err, t)
  demo.toast(peopleError.value)
}
/** 拉角色列表与全部员工名单（成员展示/多选用）；失败走持久错误条，不抛给操作流程。 */
async function loadRolesAndUsers(): Promise<void> {
  try {
    // [roleList, userList]：角色全量与员工全量并行拉取
    const [roleList, userList] = await Promise.all([listRoles(), listAllAdminUsers()])
    roles.value = roleList
    allUsers.value = userList
    peopleError.value = ''
  } catch (err) {
    // 刷新失败只报刷新错误，不抛回操作流程把已成功的操作误报成失败
    await reportPeopleError(err)
  }
}
/** 拉员工列表本页：带筛选与分页参数调真实接口；失败按状态码 toast。 */
async function loadStaff(): Promise<void> {
  staffLoading.value = true
  try {
    // result：本页员工与总数
    const result = await listAdminUsers({
      ...(staffStatus.value ? { status: staffStatus.value } : {}),
      ...(staffRoleId.value ? { roleId: staffRoleId.value } : {}),
      ...(staffSearch.value.trim() ? { keyword: staffSearch.value.trim() } : {}),
      page: staffPage.value,
      pageSize: staffPer.value,
    })
    staffRows.value = result.items
    staffTotal.value = result.total
    peopleError.value = ''
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    staffLoading.value = false
  }
}
/** 进入管人页拉全部数据：角色、全部员工、员工本页；任一失败 toast 准确提示。 */
async function loadPeople(): Promise<void> {
  peopleLoading.value = true
  try {
    await loadRolesAndUsers()
  } finally {
    peopleLoading.value = false
  }
  // 已确认不再是管理员并跳转时不再拉员工列表，避免二次 403 覆盖提示
  if (auth.isAdmin) await loadStaff()
}
// 员工分页变化重新拉本页（仅在管人子页面时，避免其他子页面误触发）。
watch([staffPage, staffPer], () => {
  if (sec.value === 'people') void loadStaff()
})
/** 员工筛选变化：回第一页并拉取（已在第一页时直接拉）。 */
function staffFilterChanged(): void {
  if (staffPage.value !== 1) staffPage.value = 1
  else void loadStaff()
}

/** 新建角色：名称为空先拦截；成功清空输入并刷新角色与成员名单，409 重名提示服务端文案。 */
async function addRole(): Promise<void> {
  // v：去首尾空格后的新角色名
  const v = newRole.value.trim()
  if (!v) return demo.toast(t('admin.people.enterRoleToast'))
  if (creatingRole.value) return
  creatingRole.value = true
  try {
    await createRole(v, newRoleDesc.value)
    newRole.value = ''
    newRoleDesc.value = ''
    demo.toast(t('admin.people.roleCreatedToast', { role: v }))
    await loadRolesAndUsers()
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    creatingRole.value = false
  }
}
// 编辑角色弹框状态：roleEditOpen 是否打开；roleEditItem 正在编辑的角色；
// roleEditName/roleEditDesc 名称与说明编辑值；savingRole 提交中标记。
const roleEditOpen = ref(false)
const roleEditItem = ref<DeptRole | null>(null)
const roleEditName = ref('')
const roleEditDesc = ref('')
const savingRole = ref(false)
/**
 * 打开编辑角色弹框并回填名称与说明。
 * @param role 要编辑的角色条目。
 */
function openEditRole(role: DeptRole): void {
  roleEditItem.value = role
  roleEditName.value = role.name
  roleEditDesc.value = role.description ?? ''
  roleEditOpen.value = true
}
/** 保存角色改名/说明：只改角色本身，成员与资料范围按 ID 引用不受影响；重名 409 提示服务端文案。 */
async function saveEditRole(): Promise<void> {
  // item：正在编辑的角色（打开弹框时已赋值）
  const item = roleEditItem.value
  if (!item) return
  // name：去首尾空格后的新名称，空名拦截
  const name = roleEditName.value.trim()
  if (!name) return demo.toast(t('admin.people.enterRoleToast'))
  if (savingRole.value) return
  savingRole.value = true
  try {
    await updateRole(item.id, { name, description: roleEditDesc.value.trim() })
    roleEditOpen.value = false
    demo.toast(t('admin.people.roleSavedToast', { role: name }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    savingRole.value = false
  }
}
/**
 * 删除角色：有成员也允许删，确认框提示成员人数（含停用）与权限影响；
 * 逻辑删除，成员失去该角色的资料可见权限。
 * @param role 要删除的角色条目。
 */
async function delRole(role: DeptRole): Promise<void> {
  if (
    !(await confirmDialog({
      message: t('admin.people.delRoleConfirmCount', { role: role.name, count: role.memberCount }),
      danger: true,
    }))
  )
    return
  try {
    await deleteRole(role.id)
    demo.toast(t('admin.people.roleDeletedToast', { role: role.name }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  }
}
// 设置成员弹框状态：membersOpen 是否打开；membersRole 目标角色；membersSel 勾选的员工标识；
// membersSearch 成员搜索关键词；savingMembers 提交中标记。
const membersOpen = ref(false)
const membersRole = ref<DeptRole | null>(null)
const membersSel = ref<string[]>([])
const membersSearch = ref('')
const savingMembers = ref(false)
// 计算属性：成员多选候选名单，按姓名/邮箱关键词过滤全部员工（含停用，标注状态）。
const memberCandidates = computed(() => {
  // kw：去首尾空格的小写关键词，姓名与邮箱都可搜
  const kw = membersSearch.value.trim().toLowerCase()
  if (!kw) return allUsers.value
  return allUsers.value.filter(
    (u) => u.name.toLowerCase().includes(kw) || u.email.toLowerCase().includes(kw),
  )
})
/**
 * 打开设置成员弹框：以当前成员（含停用）预勾选，保存时整体替换。
 * @param role 目标角色条目。
 */
function openMembers(role: DeptRole): void {
  membersRole.value = role
  membersSel.value = membersOf(role.id).map((u) => u.id)
  membersSearch.value = ''
  membersOpen.value = true
}
/**
 * 勾选/取消一个成员。
 * @param userId 员工标识。
 * @param checked 勾选后状态。
 */
function toggleMember(userId: string, checked: boolean): void {
  membersSel.value = checked
    ? [...membersSel.value, userId]
    : membersSel.value.filter((id) => id !== userId)
}
/** 保存角色成员：整体替换提交，成功刷新角色人数、成员名单与员工本页。 */
async function saveMembers(): Promise<void> {
  // role：目标角色（打开弹框时已赋值）
  const role = membersRole.value
  if (!role || savingMembers.value) return
  savingMembers.value = true
  try {
    await setRoleMembers(role.id, membersSel.value)
    membersOpen.value = false
    demo.toast(
      t('admin.people.membersSavedToast', { role: role.name, count: membersSel.value.length }),
    )
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    savingMembers.value = false
  }
}

// 创建员工弹框状态：staffCreateOpen 是否打开；createName/createEmail/createPassword
// 姓名/邮箱/初始密码；createIdentity 系统身份；createRoleIds 部门角色多选；creatingStaff 提交中标记。
const staffCreateOpen = ref(false)
const createName = ref('')
const createEmail = ref('')
const createPassword = ref('')
const createIdentity = ref<AdminUser['role']>('employee')
const createRoleIds = ref<string[]>([])
const creatingStaff = ref(false)
/** 打开创建员工弹框并清空表单，避免残留误提交。 */
function openCreateStaff(): void {
  createName.value = ''
  createEmail.value = ''
  createPassword.value = ''
  createIdentity.value = 'employee'
  createRoleIds.value = []
  staffCreateOpen.value = true
}
/**
 * 勾选/取消创建表单的一个部门角色。
 * @param roleId 角色标识。
 * @param checked 勾选后状态。
 */
function toggleCreateRole(roleId: string, checked: boolean): void {
  createRoleIds.value = checked
    ? [...createRoleIds.value, roleId]
    : createRoleIds.value.filter((id) => id !== roleId)
}
/**
 * 提交创建员工：本地校验姓名、邮箱、初始密码长度后调真实接口；
 * 成功员工首次登录强制改密，409 邮箱已注册提示服务端文案。
 */
async function submitCreateStaff(): Promise<void> {
  if (!createName.value.trim()) return demo.toast(t('admin.people.enterStaffName'))
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(createEmail.value.trim()))
    return demo.toast(t('admin.people.enterStaffEmail'))
  if (createPassword.value.length < 8) return demo.toast(t('auth.passwordMin'))
  if (creatingStaff.value) return
  creatingStaff.value = true
  try {
    await createAdminUser({
      email: createEmail.value.trim(),
      name: createName.value.trim(),
      password: createPassword.value,
      role: createIdentity.value,
      roleIds: createRoleIds.value,
    })
    staffCreateOpen.value = false
    demo.toast(t('admin.people.staffCreatedToast', { name: createName.value.trim() }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    creatingStaff.value = false
  }
}

// 编辑员工弹框状态：staffEditOpen 是否打开；staffEditItem 正在编辑的员工；
// editName 姓名；editIdentity 系统身份（把别人设为管理员改这里）；
// editRoleIds 部门角色多选；savingStaff 提交中标记。
const staffEditOpen = ref(false)
const staffEditItem = ref<AdminUser | null>(null)
const editName = ref('')
const editIdentity = ref<AdminUser['role']>('employee')
const editRoleIds = ref<string[]>([])
const savingStaff = ref(false)
/**
 * 打开编辑员工弹框并回填姓名、系统身份与部门角色。
 * @param u 要编辑的员工条目。
 */
function openEditStaff(u: AdminUser): void {
  staffEditItem.value = u
  editName.value = u.name
  editIdentity.value = u.role
  editRoleIds.value = [...u.roleIds]
  staffEditOpen.value = true
}
/**
 * 勾选/取消编辑表单的一个部门角色。
 * @param roleId 角色标识。
 * @param checked 勾选后状态。
 */
function toggleEditRole(roleId: string, checked: boolean): void {
  editRoleIds.value = checked
    ? [...editRoleIds.value, roleId]
    : editRoleIds.value.filter((id) => id !== roleId)
}
/**
 * 保存员工修改：姓名、系统身份、部门角色整体提交；
 * 唯一管理员降级自己服务端 409，文案以服务端为准准确提示。
 */
async function submitEditStaff(): Promise<void> {
  // item：正在编辑的员工（打开弹框时已赋值）
  const item = staffEditItem.value
  if (!item) return
  if (!editName.value.trim()) return demo.toast(t('admin.people.enterStaffName'))
  if (savingStaff.value) return
  savingStaff.value = true
  try {
    // updated：服务端返回的修改后员工，自己身份以此与 /me 为准
    const updated = await updateAdminUser(item.id, {
      name: editName.value.trim(),
      role: editIdentity.value,
      roleIds: editRoleIds.value,
    })
    staffEditOpen.value = false
    // 编辑的是自己：先同步本地登录态再决定去留，多管理员时降级自己是成功操作，
    // 不能再拉管理员列表把随后的 403 误报成降级失败
    if (auth.user && item.id === auth.user.id) {
      // me：服务端当前个人信息；拉不到用接口返回的身份兜底
      const me = await auth.refreshMe()
      if (!me) auth.applySelfIdentity(updated.name, updated.role)
      if (!auth.isAdmin) {
        demo.toast(t('admin.people.selfDemotedToast'))
        await router.push('/')
        return
      }
    }
    demo.toast(t('admin.people.staffSavedToast', { name: editName.value.trim() }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  } finally {
    savingStaff.value = false
  }
}
/**
 * 停用员工：确认后调真实接口，立即不能登录、全部设备下线；
 * 唯一管理员停用自己服务端 409，文案以服务端为准。
 * @param u 要停用的员工条目。
 */
async function disableStaff(u: AdminUser): Promise<void> {
  if (
    !(await confirmDialog({
      message: t('admin.people.disableConfirm', { name: u.name }),
      danger: true,
    }))
  )
    return
  try {
    await disableAdminUser(u.id)
    // 停用的是自己（多管理员时允许）：服务端已吊销全部令牌，
    // 直接清本地登录态回登录页，不再拉管理员列表误报失败
    if (auth.user && u.id === auth.user.id) {
      demo.toast(t('admin.people.selfDisabledToast'))
      await auth.logout()
      await router.push('/login')
      return
    }
    demo.toast(t('admin.people.disableToast', { name: u.name }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  }
}
/**
 * 恢复员工：确认后调真实接口，部门角色与个人授权原样保留。
 * @param u 要恢复的员工条目。
 */
async function enableStaff(u: AdminUser): Promise<void> {
  if (!(await confirmDialog({ message: t('admin.people.enableConfirm', { name: u.name }) }))) return
  try {
    await enableAdminUser(u.id)
    demo.toast(t('admin.people.enableToast', { name: u.name }))
    await loadRolesAndUsers()
    await loadStaff()
  } catch (err) {
    await reportPeopleError(err)
  }
}

// 以下为权限审批子页面（真实接口）：申请列表批准（选有效期）/驳回（填理由），
// 个人授权列表与撤销；全部留服务端审计，重复审批/重复撤销 409 文案以服务端为准。
/* ---------- 权限审批 ---------- */
// 审批列表状态筛选：契约缺省 pending，页面显式传所选状态，默认看待审批。
const applyStatus = ref<AccessRequest['status']>('pending')
// 审批列表分页：applyPage 当前页码（从 1 起）；applyPer 每页条数默认 10；
// applyRows 本页申请；applyTotal 符合筛选总数；applyLoading 加载中标记。
const applyPage = ref(1)
const applyPer = ref(10)
const applyRows = ref<AccessRequest[]>([])
const applyTotal = ref(0)
const applyLoading = ref(false)
// 审批页持久错误文案：同管人页，加载/操作失败常驻错误条，成功刷新后清除。
const applyError = ref('')
/**
 * 报告审批页错误：持久错误条 + toast 双提示，403 先核对身份是否已变更。
 * @param err 捕获到的错误，文案经 apiErrorMessage（403/409 用服务端 message）。
 */
async function reportApplyError(err: unknown): Promise<void> {
  if (await leaveIfNoLongerAdmin(err)) return
  applyError.value = apiErrorMessage(err, t)
  demo.toast(applyError.value)
}
/** 拉待审批总数供首页角标：走 auth store 与侧栏共用同一计数。 */
async function loadPendingCount(): Promise<void> {
  await auth.refreshPendingApplyCount()
}
/** 拉申请列表本页：按状态筛选与分页调真实接口；失败按状态码 toast。 */
async function loadApplies(): Promise<void> {
  applyLoading.value = true
  try {
    // result：本页申请与总数
    const result = await listAdminAccessRequests({
      status: applyStatus.value,
      page: applyPage.value,
      pageSize: applyPer.value,
    })
    applyRows.value = result.items
    applyTotal.value = result.total
    applyError.value = ''
  } catch (err) {
    await reportApplyError(err)
  } finally {
    applyLoading.value = false
  }
}
// 申请分页变化重新拉本页（仅在审批子页面时）。
watch([applyPage, applyPer], () => {
  if (sec.value === 'apply') void loadApplies()
})
/** 申请状态筛选变化：回第一页并拉取（已在第一页时直接拉）。 */
function applyFilterChanged(): void {
  if (applyPage.value !== 1) applyPage.value = 1
  else void loadApplies()
}
// 按申请状态返回文字颜色：待审批橙色、已批准绿色、已驳回红色。
// 参数 s：契约状态枚举；返回值：十六进制颜色字符串。
const statusColor = (s: AccessRequest['status']) =>
  s === 'pending' ? '#d97706' : s === 'approved' ? '#16a34a' : '#dc2626'
// 批准弹框状态：approveOpen 是否打开；approveItem 正在批准的申请；
// validity 所选授权有效期档位（'7'/'30'/'90'/'long'，默认 7 天）；approving 提交中标记。
const approveOpen = ref(false)
const approveItem = ref<AccessRequest | null>(null)
const validity = ref<'7' | '30' | '90' | 'long'>('7')
const approving = ref(false)
// 驳回弹框状态：rejectOpen 是否打开；rejectItem 正在驳回的申请；
// rejectReason 驳回理由（必填，将通知员工）；rejecting 提交中标记。
const rejectOpen = ref(false)
const rejectItem = ref<AccessRequest | null>(null)
const rejectReason = ref('')
const rejecting = ref(false)
/**
 * 打开批准弹框并把有效期重置为默认 7 天。
 * @param a 要批准的申请条目。
 */
function openApprove(a: AccessRequest): void {
  approveItem.value = a
  validity.value = '7'
  approveOpen.value = true
}
/**
 * 确认批准：按所选有效期调真实接口（长期不传 validDays），
 * 成功关弹框、刷新申请列表/授权列表/待审批角标；重复审批 409 提示服务端文案。
 */
async function confirmApprove(): Promise<void> {
  // a：正在批准的申请（打开弹框时已赋值）
  const a = approveItem.value
  if (!a || approving.value) return
  approving.value = true
  try {
    await approveAccessRequest(
      a.id,
      validity.value === 'long' ? undefined : (Number(validity.value) as 7 | 30 | 90),
    )
    approveOpen.value = false
    demo.toast(
      t('admin.apply.approveToast', {
        who: a.applicant.name,
        validity: validityLabel(validity.value),
      }),
    )
    await loadApplies()
    await loadGrants()
    await loadPendingCount()
  } catch (err) {
    await reportApplyError(err)
  } finally {
    approving.value = false
  }
}
/**
 * 打开驳回弹框并清空理由。
 * @param a 要驳回的申请条目。
 */
function openReject(a: AccessRequest): void {
  rejectItem.value = a
  rejectReason.value = ''
  rejectOpen.value = true
}
/**
 * 确认驳回：理由必填调真实接口，成功关弹框并刷新列表与角标；
 * 重复审批 409 提示服务端文案。
 */
async function confirmReject(): Promise<void> {
  // a：正在驳回的申请（打开弹框时已赋值）
  const a = rejectItem.value
  if (!a || rejecting.value) return
  rejecting.value = true
  try {
    await rejectAccessRequest(a.id, rejectReason.value.trim())
    rejectOpen.value = false
    demo.toast(t('admin.apply.rejectToast', { who: a.applicant.name }))
    await loadApplies()
    await loadPendingCount()
  } catch (err) {
    await reportApplyError(err)
  } finally {
    rejecting.value = false
  }
}

// 个人授权列表状态：grantStatus 状态筛选（空为全部）；grantPage/grantPer 分页；
// grantRows 本页授权；grantTotal 符合筛选总数；grantLoading 加载中标记。
const grantStatus = ref<'' | Grant['status']>('')
const grantPage = ref(1)
const grantPer = ref(10)
const grantRows = ref<Grant[]>([])
const grantTotal = ref(0)
const grantLoading = ref(false)
/** 拉个人授权列表本页：按状态筛选与分页调真实接口；失败按状态码 toast。 */
async function loadGrants(): Promise<void> {
  grantLoading.value = true
  try {
    // result：本页授权与总数
    const result = await listGrants({
      ...(grantStatus.value ? { status: grantStatus.value } : {}),
      page: grantPage.value,
      pageSize: grantPer.value,
    })
    grantRows.value = result.items
    grantTotal.value = result.total
    applyError.value = ''
  } catch (err) {
    await reportApplyError(err)
  } finally {
    grantLoading.value = false
  }
}
// 授权分页变化重新拉本页（仅在审批子页面时）。
watch([grantPage, grantPer], () => {
  if (sec.value === 'apply') void loadGrants()
})
/** 授权状态筛选变化：回第一页并拉取（已在第一页时直接拉）。 */
function grantFilterChanged(): void {
  if (grantPage.value !== 1) grantPage.value = 1
  else void loadGrants()
}
// 授权状态展示文案：有效/已过期/已撤销。
// 参数 s：契约授权状态枚举；返回值：展示文案。
function grantStatusLabel(s: Grant['status']): string {
  if (s === 'active') return t('admin.apply.grantActive')
  if (s === 'expired') return t('admin.apply.grantExpired')
  return t('admin.apply.grantRevoked')
}
// 授权状态文字颜色：有效绿色、已过期橙色、已撤销红色。
// 参数 s：契约授权状态枚举；返回值：十六进制颜色字符串。
const grantStatusColor = (s: Grant['status']) =>
  s === 'active' ? '#16a34a' : s === 'expired' ? '#d97706' : '#dc2626'
/**
 * 撤销个人授权：应用内确认后调真实接口立即失效，成功刷新授权列表；
 * 已撤销/已过期再撤销服务端 409，文案以服务端为准（界面只对有效授权给按钮）。
 * @param g 要撤销的授权条目。
 */
async function revokeGrantItem(g: Grant): Promise<void> {
  if (
    !(await confirmDialog({
      message: t('admin.apply.revokeConfirm', { who: g.user.name, target: g.targetName }),
      danger: true,
    }))
  )
    return
  try {
    await revokeGrant(g.id)
    demo.toast(t('admin.apply.revokeToast', { who: g.user.name }))
    await loadGrants()
  } catch (err) {
    await reportApplyError(err)
  }
}

// —— 企业模型子页面（真实接口 lib/api/models）：全量含停用、增删改、停用启用、设默认、测试 ——
// 企业模型全量列表（含停用项、chat / embedding / reranker / asr、带 baseUrl，默认排第一）。
const adminModelRows = ref<ModelEntry[]>([])
// 企业模型列表加载进行中标记：加载时表格显示占位文案。
const adminModelsLoading = ref(false)
// 企业模型子页面常驻错误文案：加载/操作失败显示服务端 message，成功刷新后清除；为空不显示。
const adminModelsError = ref('')
// 添加/编辑企业模型弹框是否打开。
const adminModelOpen = ref(false)
// 正在编辑的企业模型；为 null 表示新增模式。
const editingAdminModel = ref<ModelEntry | null>(null)
// 企业模型保存请求进行中标记：禁用弹框保存按钮防重复提交。
const adminModelSaving = ref(false)
// 企业模型保存失败文案：经 saveError 入参常驻显示在弹框内（重名 409 等），
// 不靠被弹框遮挡的页面错误条；打开弹框与再次提交时清空，为空不显示。
const adminModelSaveError = ref('')
// 正在执行行内操作（停用/启用/设默认/删除）的模型标识：禁用该行操作下拉防重复点击；为空表示无。
const adminModelBusyId = ref('')

/**
 * 报告企业模型/企业设置错误：持久错误条 + toast 双提示，403 先核对身份是否已变更
 * （与管人页同口径，已不是管理员则离开管理页）。
 * @param err 捕获到的错误，文案经 apiErrorMessage（400/403/409 用服务端 message）。
 * @param target 错误条归属：models 企业模型子页面、entSettings 企业设置子页面。
 */
async function reportModelsAdminError(
  err: unknown,
  target: 'models' | 'entSettings',
): Promise<void> {
  if (await leaveIfNoLongerAdmin(err)) return
  // message：按状态码组装的可展示错误文案
  const message = apiErrorMessage(err, t)
  if (target === 'models') adminModelsError.value = message
  else entSettingsError.value = message
  demo.toast(message)
}

/** 拉企业模型全量列表（含停用）；失败走持久错误条，不假装空列表。 */
async function loadAdminModels(): Promise<void> {
  adminModelsLoading.value = true
  try {
    adminModelRows.value = await listAdminModels()
    adminModelsError.value = ''
  } catch (err) {
    await reportModelsAdminError(err, 'models')
  } finally {
    adminModelsLoading.value = false
  }
}

/** 刷新聊天可用模型 store：企业模型变更后下拉同步（停用/删除消失、默认切换）；失败不掩盖已成功的操作。 */
async function refreshChatModels(): Promise<void> {
  await modelsStore.load().catch(() => undefined)
}

/** 打开企业模型表单：model 为待编辑模型，传 null 为新增。无返回值。 */
function openAdminModelForm(model: ModelEntry | null): void {
  editingAdminModel.value = model
  adminModelSaveError.value = ''
  adminModelOpen.value = true
}

/**
 * 保存企业模型表单（弹框 submit 事件）：新增调 POST /admin/models（第一个自动默认），
 * 编辑调 PATCH /admin/models/{modelId}（Key 留空不传不改、勾选清除传空字符串）。
 * 成功关弹框、重拉全量列表并刷新聊天下拉；保存失败文案常驻显示在弹框内
 * （adminModelSaveError），不关弹框、不靠被遮挡的页面错误条。
 * @param input 弹框组装的模型入参，见 ModelRequest。
 */
async function saveAdminModel(input: ModelRequest): Promise<void> {
  if (adminModelSaving.value) return
  adminModelSaving.value = true
  adminModelSaveError.value = ''
  try {
    if (editingAdminModel.value) {
      // patch：编辑入参副本；后端不支持修改 modelType，表单只展示类型，
      // 提交前剥掉该字段，向量维度等可改字段仍正常发送
      const patch = { ...input }
      delete patch.modelType
      await updateAdminModel(editingAdminModel.value.id, patch)
      demo.toast(t(input.apiKey ? 'admin.models.updatedWithKey' : 'admin.models.updated'))
    } else {
      await createAdminModel(input)
      demo.toast(t('admin.models.saved'))
    }
    adminModelOpen.value = false
    editingAdminModel.value = null
    await loadAdminModels()
    await refreshChatModels()
  } catch (err) {
    // 身份已不是管理员则离开管理页（与 reportModelsAdminError 同口径）；否则
    // 保存失败只进弹框内常驻显示（重名 409 等），不发页面错误条/toast 被弹框遮挡
    if (!(await leaveIfNoLongerAdmin(err))) {
      adminModelSaveError.value = apiErrorMessage(err, t)
    }
  } finally {
    adminModelSaving.value = false
  }
}

/**
 * 企业模型行操作下拉分发：编辑/测试连通打开表单弹框（测试在弹框内用表单值测），
 * 设默认、停用/启用、删除调对应接口后重拉列表并刷新聊天下拉；
 * 停用与删除先弹应用内确认框，删默认模型等 409 常驻服务端 message。
 * @param command 操作命令：edit/test/default/disable/enable/delete。
 * @param model 目标企业模型条目。
 */
async function adminModelAction(command: string, model: ModelEntry): Promise<void> {
  if (command === 'edit' || command === 'test') {
    openAdminModelForm(model)
    return
  }
  if (adminModelBusyId.value) return
  if (
    command === 'disable' &&
    !(await confirmDialog({
      message: t('admin.models.confirmDisable', { name: model.name }),
      danger: true,
    }))
  )
    return
  if (
    command === 'delete' &&
    !(await confirmDialog({
      message: t('admin.models.confirmDelete', { name: model.name }),
      danger: true,
    }))
  )
    return
  adminModelBusyId.value = model.id
  try {
    if (command === 'default') {
      await setDefaultAdminModel(model.id)
      demo.toast(t('admin.models.defaultSetToast', { name: model.name }))
    } else if (command === 'disable' || command === 'enable') {
      await updateAdminModel(model.id, { enabled: command === 'enable' })
      demo.toast(
        t(command === 'enable' ? 'admin.models.enabledToast' : 'admin.models.disabledToast', {
          name: model.name,
        }),
      )
    } else if (command === 'delete') {
      await deleteAdminModel(model.id)
      demo.toast(t('admin.models.deleted', { name: model.name }))
    } else {
      return
    }
    await loadAdminModels()
    await refreshChatModels()
  } catch (err) {
    await reportModelsAdminError(err, 'models')
  } finally {
    adminModelBusyId.value = ''
  }
}

// —— 企业设置子页面（真实接口）：企业名称、四开关、低分阈值、每人定时任务上限，保存记审计 ——
// 企业设置常驻错误文案：加载/保存失败显示服务端 message，成功后清除；为空不显示。
const entSettingsError = ref('')
// 企业设置加载进行中标记：加载时表单上方显示占位文案。
const entSettingsLoading = ref(false)
// 企业设置保存请求进行中标记：禁用保存按钮防重复提交。
const entSettingsSaving = ref(false)
// 企业设置表单：企业名称，≤100 字。
const entCompanyName = ref('')
// 企业设置表单：是否开放员工自注册（保存后立即生效）。
const entAllowSelfRegister = ref(true)
// 企业设置表单：是否允许公开分享链接（随聊天分享功能上线生效）。
const entAllowPublicShare = ref(true)
// 企业设置表单：是否允许员工添加个人插件（随插件功能上线生效）。
const entAllowPersonalPlugins = ref(true)
// 企业设置表单：是否允许员工添加个人模型（保存后立即生效）。
const entAllowPersonalModels = ref(true)
// 企业设置表单：低分阈值，1–10 整数。
const entLowScoreThreshold = ref(6)
// 企业设置表单：每人定时任务上限，1–1000 整数，默认 20（保存后立即生效）。
const entAutomationLimitPerUser = ref(20)
// 企业设置最近加载/保存的表单快照（JSON）：与当前表单比对判断未保存改动，切语言重拉不覆盖。
const entSettingsSnapshot = ref('')

/**
 * 当前企业设置表单的 JSON 快照：字段顺序固定，与 entSettingsSnapshot 比对判脏。
 * @returns 表单快照字符串。
 */
function entSettingsFormSnapshot(): string {
  return JSON.stringify({
    companyName: entCompanyName.value,
    allowSelfRegister: entAllowSelfRegister.value,
    allowPublicShare: entAllowPublicShare.value,
    allowPersonalPlugins: entAllowPersonalPlugins.value,
    allowPersonalModels: entAllowPersonalModels.value,
    lowScoreThreshold: entLowScoreThreshold.value,
    automationLimitPerUser: entAutomationLimitPerUser.value,
  })
}

/**
 * 加载企业设置回填表单：无记录时服务端返回契约默认值。
 * 表单有未保存改动时不覆盖（切语言重拉场景），只在干净时回填并更新快照；
 * 错误条「重新加载」传 force 强制回填，放弃未保存改动。
 * @param force 是否强制回填（默认 false，脏表单时跳过）。
 */
async function loadEntSettings(force = false): Promise<void> {
  // 表单已改未保存且非强制：保留用户输入，不被重拉冲掉
  if (
    !force &&
    entSettingsSnapshot.value &&
    entSettingsFormSnapshot() !== entSettingsSnapshot.value
  )
    return
  entSettingsLoading.value = true
  try {
    // settings：服务端企业设置，缺省字段按契约默认值兜底
    const settings = await getAdminSettings()
    entCompanyName.value = settings.companyName ?? ''
    entAllowSelfRegister.value = settings.allowSelfRegister ?? true
    entAllowPublicShare.value = settings.allowPublicShare ?? true
    entAllowPersonalPlugins.value = settings.allowPersonalPlugins ?? true
    entAllowPersonalModels.value = settings.allowPersonalModels ?? true
    entLowScoreThreshold.value = settings.lowScoreThreshold ?? 6
    entAutomationLimitPerUser.value = settings.automationLimitPerUser ?? 20
    entSettingsSnapshot.value = entSettingsFormSnapshot()
    entSettingsError.value = ''
  } catch (err) {
    await reportModelsAdminError(err, 'entSettings')
  } finally {
    entSettingsLoading.value = false
  }
}

/**
 * 保存企业设置：整表调 PUT /admin/settings（变更记审计），
 * 成功以服务端返回回填并更新快照，toast 说明立即生效项；
 * 个人模型开关变化后刷新聊天下拉（关后个人模型停用下发）。
 * 失败常驻服务端 message，表单保留用户输入。
 */
async function saveEntSettings(): Promise<void> {
  if (entSettingsSaving.value) return
  // 每人定时任务上限先本地校验 1–1000 整数，不合法常驻错误条提示、不发请求
  if (
    !Number.isInteger(entAutomationLimitPerUser.value) ||
    entAutomationLimitPerUser.value < 1 ||
    entAutomationLimitPerUser.value > 1000
  ) {
    entSettingsError.value = t('admin.entSettings.automationLimitPerUserInvalid')
    return
  }
  entSettingsSaving.value = true
  try {
    // settings：保存后的企业设置，以服务端返回为准回填
    const settings = await updateAdminSettings({
      companyName: entCompanyName.value.trim(),
      allowSelfRegister: entAllowSelfRegister.value,
      allowPublicShare: entAllowPublicShare.value,
      allowPersonalPlugins: entAllowPersonalPlugins.value,
      allowPersonalModels: entAllowPersonalModels.value,
      lowScoreThreshold: entLowScoreThreshold.value,
      automationLimitPerUser: entAutomationLimitPerUser.value,
    })
    entCompanyName.value = settings.companyName ?? ''
    entAllowSelfRegister.value = settings.allowSelfRegister ?? true
    entAllowPublicShare.value = settings.allowPublicShare ?? true
    entAllowPersonalPlugins.value = settings.allowPersonalPlugins ?? true
    entAllowPersonalModels.value = settings.allowPersonalModels ?? true
    entLowScoreThreshold.value = settings.lowScoreThreshold ?? 6
    entAutomationLimitPerUser.value = settings.automationLimitPerUser ?? 20
    entSettingsSnapshot.value = entSettingsFormSnapshot()
    entSettingsError.value = ''
    demo.toast(t('admin.entSettings.saved'))
    await refreshChatModels()
  } catch (err) {
    await reportModelsAdminError(err, 'entSettings')
  } finally {
    entSettingsSaving.value = false
  }
}

</script>

<template>
  <!-- 管理首页 -->
  <section v-if="sec === 'home'" class="page adminHome">
    <!-- 用量统计与各管理功能入口表：每行一个功能，右侧按钮进入对应子页面，权限审批带待处理角标 -->
    <table>
      <thead>
        <tr>
          <th style="width: 170px">{{ t('admin.home.colFeature') }}</th>
          <th>{{ t('admin.home.colContent') }}</th>
          <!-- 操作列加宽：英文按钮文案（如 View conversations）较长，150px 会被裁切 -->
          <th style="width: 196px; text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr>
          <td>
            <b>{{ t('admin.home.usageTitle') }}</b>
          </td>
          <td class="muted">{{ homeUsageDesc }}</td>
          <td style="text-align: right">
            <button @click="show('stats')">{{ t('admin.home.viewStats') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.lowTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.lowDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('low')">{{ t('admin.home.viewAnswers') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.empTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.empDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('emp')">{{ t('admin.home.viewConvs') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.auditTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.auditDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('audit')">{{ t('admin.home.viewRecords') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.applyTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.applyDesc') }}</td>
          <td style="text-align: right">
            <span class="badgeWrap">
              <button @click="show('apply')">{{ t('admin.home.viewApplies') }}</button>
              <span v-if="auth.pendingApplyCount" class="cornerBadge">{{
                auth.pendingApplyCount
              }}</span>
            </span>
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 权限管理分组：人员管理与资料管理入口 -->
    <div class="permTitle">{{ t('admin.home.permTitle') }}</div>
    <!-- 权限管理入口表：人员管理、资料管理 -->
    <table>
      <tbody>
        <tr>
          <td style="width: 170px">
            <b>{{ t('admin.home.peopleTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.peopleDesc') }}</td>
          <!-- 操作列与上方功能表一致加宽，英文按钮（如 Document settings）不被裁切 -->
          <td style="width: 196px; text-align: right">
            <button @click="show('people')">{{ t('admin.home.peopleBtn') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.libTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.libDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('lib')">{{ t('admin.home.libBtn') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 模型与企业设置分组：企业模型、企业设置入口 -->
    <div class="permTitle">{{ t('admin.home.modelSettingsTitle') }}</div>
    <table>
      <tbody>
        <tr>
          <td style="width: 170px">
            <b>{{ t('admin.home.modelsTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.modelsDesc') }}</td>
          <td style="width: 196px; text-align: right">
            <button @click="show('models')">{{ t('admin.home.modelsBtn') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('admin.home.entSettingsTitle') }}</b>
          </td>
          <td class="muted">{{ t('admin.home.entSettingsDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('entSettings')">{{ t('admin.home.entSettingsBtn') }}</button>
          </td>
        </tr>
        <tr>
          <td>
            <b>{{ t('plugins.adminHomeTitle') }}</b>
          </td>
          <td class="muted">{{ t('plugins.adminHomeDesc') }}</td>
          <td style="text-align: right">
            <button @click="show('plugins')">{{ t('plugins.adminHomeBtn') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
  </section>

  <!-- 插件管理（真实接口）：上架/上下架/删除、个人插件清单单独停用、个人插件全局开关 -->
  <section v-else-if="sec === 'plugins'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('plugins.adminTitle') }}</h2>
    <AdminPluginsPanel />
  </section>

  <!-- 企业资料库（真实接口）：列表筛选分页、上传、编辑范围、更新版本、重新处理、下载、删除 -->
  <section v-else-if="sec === 'lib'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.lib.title') }}</h2>
    <!-- 资料库持久错误条：加载/操作失败常驻提示（服务端 message），不靠几秒 toast -->
    <div v-if="libError" class="errorBar" role="alert">
      <span>{{ libError }}</span>
      <button @click="loadLibrary(true)">{{ t('common.retry') }}</button>
      <button @click="libError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 资料库工具栏：搜索框、状态/分类/可见范围筛选、搜索按钮同一行；
         回收站/上传资料入口保持右上（回收站视图打开时隐藏） -->
    <div v-if="!recycleOpen" class="libBar">
      <span class="filterRow" style="margin: 0">
        <!-- 搜索框：按资料名称模糊搜索，回车与搜索按钮同触发 -->
        <input
          v-model="libSearch"
          :placeholder="t('admin.lib.searchPlaceholder')"
          style="width: 260px"
          @keydown.enter="libFilterChanged"
        >
        <!-- 处理状态筛选下拉 -->
        <select v-model="libStatus" @change="libFilterChanged">
          <option value="">{{ t('admin.lib.allStatuses') }}</option>
          <option value="pending_parse">{{ t('admin.lib.statePendingParse') }}</option>
          <option value="processing">{{ t('admin.lib.stateProcessing') }}</option>
          <option value="ready">{{ t('admin.lib.stateReady') }}</option>
          <option value="failed">{{ t('admin.lib.stateFailed') }}</option>
        </select>
        <!-- 分类筛选下拉 -->
        <select v-model="libCategory" @change="libFilterChanged">
          <option value="">{{ t('admin.lib.allCategories') }}</option>
          <option v-for="c in libCategories" :key="c" :value="c">{{ c }}</option>
        </select>
        <!-- 可见范围筛选下拉 -->
        <select v-model="libScope" @change="libFilterChanged">
          <option value="">{{ t('admin.lib.allScopes') }}</option>
          <option value="company">{{ visibilityTypeLabel('company') }}</option>
          <option value="roles">{{ visibilityTypeLabel('roles') }}</option>
          <option value="users">{{ visibilityTypeLabel('users') }}</option>
          <option value="admin_only">{{ visibilityTypeLabel('admin_only') }}</option>
        </select>
        <!-- 搜索按钮：放在可见范围下拉右边 -->
        <button @click="libFilterChanged">{{ t('common.search') }}</button>
      </span>
      <!-- 入口按钮组：回收站复用 ghostBtn、上传复用 primary，不自创样式 -->
      <span style="display: flex; gap: 10px">
        <button class="ghostBtn" @click="openRecycleBin">{{ t('admin.lib.recycleBtn') }}</button>
        <button class="primary" @click="openUpload">{{ t('admin.lib.uploadBtn') }}</button>
      </span>
    </div>
    <!-- 行内传输进度条：下载/更新版本时显示；有总大小显示百分比，
         无总大小转圈并只报已传输大小，不假造进度 -->
    <div v-if="!recycleOpen && libTransfer" class="transferBar" role="status">
      <span class="transferName">
        {{
          libTransfer.kind === 'download'
            ? t('admin.lib.downloading', { name: libTransfer.name })
            : t('admin.lib.updatingVersion', { name: libTransfer.name })
        }}
      </span>
      <span v-if="libTransfer.percent === null" class="transferSpinner" aria-hidden="true" />
      <el-progress
        class="transferProgress"
        :percentage="libTransfer.percent ?? 100"
        :indeterminate="libTransfer.percent === null"
        :duration="2"
        color="#ea580c"
      />
      <span class="muted">
        {{
          libTransfer.total
            ? t('admin.lib.transferredOf', {
              loaded: formatFileSize(libTransfer.loaded),
              total: formatFileSize(libTransfer.total),
            })
            : t('admin.lib.transferredOnly', { loaded: formatFileSize(libTransfer.loaded) })
        }}
      </span>
    </div>
    <!-- 资料列表表格：资料、分类、可见范围、状态、版本、大小、上传人、更新时间与行内操作；
         更新时间列定宽不折行，表格设最小宽度窄窗口横向滚动不塌陷 -->
    <table v-if="!recycleOpen" class="libTable">
      <colgroup>
        <col>
        <col style="width: 92px">
        <col style="width: 150px">
        <col style="width: 156px">
        <col style="width: 58px">
        <col style="width: 80px">
        <col style="width: 92px">
        <col style="width: 152px">
        <col style="width: 104px">
      </colgroup>
      <thead>
        <tr>
          <th>{{ t('admin.lib.colDoc') }}</th>
          <th>{{ t('admin.lib.colCategory') }}</th>
          <th>{{ t('admin.lib.colScope') }}</th>
          <th>{{ t('admin.lib.colState') }}</th>
          <th>{{ t('admin.lib.colVersion') }}</th>
          <th>{{ t('admin.lib.colSize') }}</th>
          <th>{{ t('admin.lib.colUploader') }}</th>
          <th class="nowrapCell">{{ t('admin.lib.colUpdated') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="x in libRows" :key="x.id">
          <td>
            {{ x.name }}
            <span class="muted">({{ docTypeLabel(x.name) }})</span>
          </td>
          <td>{{ x.category || t('admin.lib.noCategory') }}</td>
          <td>
            <b>{{ visibilityText(x) }}</b>
          </td>
          <td>
            <!-- 隔离资料状态列明示：已隔离标记 + 影响说明，不冒充待解析 -->
            <template v-if="x.quarantined">
              <el-tag type="danger" size="small">{{ t('admin.lib.quarantinedTag') }}</el-tag>
              <div class="muted libQuarantineHint">{{ t('admin.lib.quarantinedHint') }}</div>
            </template>
            <template v-else>
              <!-- 状态徽标：待解析/解析中/就绪/失败，el-tag 与隔离标记同一套 -->
              <span class="libStateTags">
                <el-tag :type="libStatusTagType(x.status)" size="small">
                  {{ libStatusLabel(x.status) }}
                </el-tag>
                <!-- 摘要徽标：就绪后摘要生成中 x/y 或摘要失败，完成自动消失 -->
                <el-tag
                  v-if="libSummaryBadgeLabel(x)"
                  :type="x.summaryStatus === 'failed' ? 'danger' : 'warning'"
                  size="small"
                >
                  {{ libSummaryBadgeLabel(x) }}
                </el-tag>
              </span>
              <!-- 解析详情：实际档位、页数、元素数（解析完成后） -->
              <div v-if="libParseMetaLabel(x)" class="muted libParseMeta">
                {{ libParseMetaLabel(x) }}
              </div>
              <!-- 失败原因：按 failureCode 映射文案 + 服务端原因 + 可否重新处理提示 -->
              <template v-if="x.status === 'failed'">
                <div class="muted libFailureReason">{{ libFailureLabel(x) }}</div>
                <div v-if="libFailureHint(x)" class="muted libFailureReason">
                  {{ libFailureHint(x) }}
                </div>
              </template>
            </template>
          </td>
          <td>v{{ x.version }}</td>
          <td>{{ formatFileSize(x.size) }}</td>
          <td>{{ x.uploadedBy.name }}</td>
          <td class="nowrapCell">{{ formatDateTime(x.updatedAt) }}</td>
          <!-- 操作收进下拉菜单：鼠标移上「操作」展开，按钮复用既有 ghostBtn 样式 -->
          <td style="text-align: right">
            <el-dropdown
              trigger="hover"
              placement="bottom-end"
              :disabled="libBusyId === x.id"
              @command="(command: string) => libAction(command, x)"
            >
              <button class="ghostBtn libActionBtn" :disabled="libBusyId === x.id">
                {{ t('admin.lib.actions') }} ▾
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="edit">{{ t('common.edit') }}</el-dropdown-item>
                  <el-dropdown-item command="scope">
                    {{ t('admin.lib.setScope') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="update">
                    {{ t('admin.lib.updateVersion') }}
                  </el-dropdown-item>
                  <!-- 整份重新解析：就绪/失败可触发，待解析/解析中/隔离不展示 -->
                  <el-dropdown-item v-if="canReprocessParse(x)" command="retryParse">
                    {{ t('admin.lib.retryParse') }}
                  </el-dropdown-item>
                  <!-- 只补摘要：已就绪且有图片表格、摘要未在生成中时展示 -->
                  <el-dropdown-item v-if="canReprocessSummary(x)" command="retrySummary">
                    {{ t('admin.lib.retrySummary') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="download">
                    {{ t('admin.lib.download') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="delete" divided class="libDangerItem">
                    {{ t('common.delete') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </td>
        </tr>
        <tr v-if="!libRows.length">
          <td colspan="9" class="muted">
            {{ libLoading ? t('admin.lib.loading') : libError || t('admin.lib.empty') }}
          </td>
        </tr>
      </tbody>
    </table>
    <Pager
      v-if="!recycleOpen"
      v-model:page="libPage"
      v-model:per="libPer"
      :total="libTotal"
      :unit="t('admin.lib.unit')"
    />
    <!-- 企业资料库回收站视图：删除保留 30 天自动物理删除，每行倒计时（剩余天数 + 到期时间），
         可恢复或手动立即物理删除；按钮复用 ghostBtn（立即删除加 danger），分页复用 Pager -->
    <template v-if="recycleOpen">
      <div class="libBar">
        <b>{{ t('admin.lib.recycleTitle') }}</b>
        <button class="ghostBtn" @click="recycleOpen = false">
          {{ t('admin.lib.recycleBack') }}
        </button>
      </div>
      <p class="muted" style="margin: 0 0 12px; font-size: 13px; line-height: 1.6">
        {{ t('admin.lib.recycleHint') }}
      </p>
      <table class="libTable">
        <colgroup>
          <col>
          <col style="width: 92px">
          <col style="width: 152px">
          <col style="width: 280px">
          <col style="width: 220px">
        </colgroup>
        <thead>
          <tr>
            <th>{{ t('admin.lib.colDoc') }}</th>
            <th>{{ t('admin.lib.colSize') }}</th>
            <th class="nowrapCell">{{ t('admin.lib.colDeletedAt') }}</th>
            <th>{{ t('admin.lib.colCountdown') }}</th>
            <th style="text-align: right">{{ t('admin.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="x in recycleRows" :key="x.id">
            <td>
              {{ x.name }}
              <span class="muted">({{ docTypeLabel(x.name) }})</span>
              <!-- 分类、版本与上传人小字：恢复前核对是哪一份资料 -->
              <div class="muted libParseMeta">
                {{ x.category || t('admin.lib.noCategory') }} · v{{ x.version }} ·
                {{ x.uploadedBy.name }}
              </div>
            </td>
            <!-- 大小列展示全部版本合计 totalSize，即立即物理删除释放的空间 -->
            <td>{{ formatFileSize(x.totalSize) }}</td>
            <td class="nowrapCell">{{ formatDateTime(x.deletedAt) }}</td>
            <!-- 自动物理删除倒计时：剩余天数 + 到期时间，0 天明示今日到期即将自动删除 -->
            <td>{{ recycleCountdownLabel(x) }}</td>
            <td style="text-align: right">
              <span style="display: flex; gap: 8px; justify-content: flex-end">
                <button
                  class="ghostBtn"
                  :disabled="recycleBusyId === x.id"
                  @click="restoreRecycle(x)"
                >
                  {{ t('admin.lib.restore') }}
                </button>
                <button
                  class="ghostBtn danger"
                  :disabled="recycleBusyId === x.id"
                  @click="purgeRecycle(x)"
                >
                  {{ t('admin.lib.purge') }}
                </button>
              </span>
            </td>
          </tr>
          <tr v-if="!recycleRows.length">
            <td colspan="5" class="muted">
              {{ recycleLoading ? t('admin.lib.loading') : libError || t('admin.lib.recycleEmpty') }}
            </td>
          </tr>
        </tbody>
      </table>
      <Pager
        v-model:page="recyclePage"
        v-model:per="recyclePer"
        :total="recycleTotal"
        :unit="t('admin.lib.unit')"
      />
    </template>
  </section>

  <!-- 企业模型（真实接口）：全量含停用、添加/编辑/停用启用/删除/设默认/测试连通 -->
  <section v-else-if="sec === 'models'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.models.title') }}</h2>
    <!-- 企业模型持久错误条：加载/操作失败常驻提示（服务端 message，如删默认模型 409） -->
    <div v-if="adminModelsError" class="errorBar" role="alert">
      <span>{{ adminModelsError }}</span>
      <button class="ghostBtn" @click="loadAdminModels">{{ t('common.retry') }}</button>
      <button class="ghostBtn" @click="adminModelsError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 企业模型工具栏：不展示整段说明，添加按钮保持右上对齐 -->
    <div class="libBar" style="justify-content: flex-end">
      <button
        class="primary"
        style="flex: none; margin-left: 16px"
        @click="openAdminModelForm(null)"
      >
        {{ t('admin.models.add') }}
      </button>
    </div>
    <table class="adminModelTable">
      <thead>
        <tr>
          <th>{{ t('admin.models.colModel') }}</th>
          <th>{{ t('admin.models.colApiUrl') }}</th>
          <th>{{ t('admin.models.colState') }}</th>
          <th>{{ t('admin.models.colDeepThinking') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="x in adminModelRows" :key="x.id">
          <td>
            <b>{{ x.name }}</b>
            <span v-if="x.isDefault" class="badgeOn" style="margin-left: 6px">
              {{ t('admin.models.defaultBadge') }}
            </span>
            <span v-if="x.companyDesignated" class="badgeOn" style="margin-left: 6px">
              {{ t('chat.companyDesignatedModel') }}
            </span>
            <!-- 类型徽标：chat 对话 / embedding 向量 / reranker 重排序 / asr 语音识别，复用既有徽标样式 -->
            <span
              :class="x.modelType === 'chat' ? 'badgeOff' : 'badgeOn'"
              style="margin-left: 6px"
            >
              {{
                x.modelType === 'embedding'
                  ? t('admin.models.modelTypeEmbedding')
                  : x.modelType === 'reranker'
                    ? t('admin.models.modelTypeReranker')
                    : x.modelType === 'asr'
                      ? t('admin.models.modelTypeAsr')
                      : t('admin.models.modelTypeChat')
              }}
            </span>
            <span
              v-if="x.modelType === 'embedding' && x.embeddingDimensions"
              class="badgeOff"
              style="margin-left: 6px"
            >
              {{ x.embeddingDimensions }}
            </span>
            <div class="muted" style="font-size: 12px">{{ x.modelName }}</div>
          </td>
          <td class="muted">{{ x.baseUrl || '—' }}</td>
          <td>
            <span :class="x.enabled ? 'badgeOn' : 'badgeOff'">
              {{ x.enabled ? t('admin.models.stateEnabled') : t('admin.models.stateDisabled') }}
            </span>
          </td>
          <!-- 深度思考只对 chat 有意义；embedding / reranker / asr 显示占位，避免误读为聊天模型 -->
          <td class="muted">
            {{
              x.modelType !== 'chat'
                ? '—'
                : x.supportsDeepThinking
                  ? t('admin.models.deepSupported')
                  : t('admin.models.deepUnsupported')
            }}
          </td>
          <!-- 操作收进下拉菜单：与资料库同口径，鼠标移上「操作」展开，按钮复用 ghostBtn -->
          <td style="text-align: right">
            <el-dropdown
              trigger="hover"
              placement="bottom-end"
              :disabled="adminModelBusyId === x.id"
              @command="(command: string) => adminModelAction(command, x)"
            >
              <button class="ghostBtn libActionBtn" :disabled="adminModelBusyId === x.id">
                {{ t('admin.models.actions') }} ▾
              </button>
              <template #dropdown>
                <el-dropdown-menu>
                  <el-dropdown-item command="edit">{{
                    t('admin.models.actionEdit')
                  }}</el-dropdown-item>
                  <!-- 测试入口文案按类型区分：embedding / reranker / asr 不误导为对话连通测试 -->
                  <el-dropdown-item command="test">{{
                    x.modelType === 'embedding'
                      ? t('admin.models.testEmbeddingConnection')
                      : x.modelType === 'reranker'
                        ? t('admin.models.testRerankerConnection')
                        : x.modelType === 'asr'
                          ? t('admin.models.testAsrConnection')
                          : t('admin.models.actionTest')
                  }}</el-dropdown-item>
                  <!-- 默认模型按类型隔离：chat 聊天默认、embedding 向量默认、reranker 重排序默认、asr 语音转写默认 -->
                  <el-dropdown-item
                    command="default"
                    :disabled="x.isDefault || !x.enabled"
                  >
                    {{ t('admin.models.actionSetDefault') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-if="x.enabled" command="disable">
                    {{ t('admin.models.actionDisable') }}
                  </el-dropdown-item>
                  <el-dropdown-item v-else command="enable">
                    {{ t('admin.models.actionEnable') }}
                  </el-dropdown-item>
                  <el-dropdown-item command="delete" divided class="libDangerItem">
                    {{ t('admin.models.actionDelete') }}
                  </el-dropdown-item>
                </el-dropdown-menu>
              </template>
            </el-dropdown>
          </td>
        </tr>
        <tr v-if="!adminModelRows.length">
          <td colspan="5" class="muted">
            {{
              adminModelsLoading
                ? t('admin.models.loading')
                : adminModelsError || t('admin.models.empty')
            }}
          </td>
        </tr>
      </tbody>
    </table>
  </section>

  <!-- 企业设置（真实接口）：企业名称、四开关、低分阈值、每人定时任务上限，保存提示立即生效项 -->
  <section v-else-if="sec === 'entSettings'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.entSettings.title') }}</h2>
    <!-- 企业设置持久错误条：加载/保存失败常驻提示（服务端 message） -->
    <div v-if="entSettingsError" class="errorBar" role="alert">
      <span>{{ entSettingsError }}</span>
      <button class="ghostBtn" @click="loadEntSettings(true)">{{ t('common.retry') }}</button>
      <button class="ghostBtn" @click="entSettingsError = ''">{{ t('common.close') }}</button>
    </div>
    <p class="muted" style="font-size: 13px; line-height: 1.6">{{ t('admin.entSettings.hint') }}</p>
    <p v-if="entSettingsLoading" class="muted">{{ t('admin.entSettings.loading') }}</p>
    <div class="entSettingsForm">
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.companyName') }}
          <span class="muted entDesc">{{ t('admin.entSettings.companyNameDesc') }}</span>
        </span>
        <input
          v-model="entCompanyName"
          maxlength="100"
          :placeholder="t('admin.entSettings.companyNamePlaceholder')"
          style="width: 300px; max-width: 100%"
        >
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.allowSelfRegister') }}
          <span class="badgeOn" style="margin-left: 6px">{{
            t('admin.entSettings.effectiveNow')
          }}</span>
          <span class="muted entDesc">{{ t('admin.entSettings.allowSelfRegisterDesc') }}</span>
        </span>
        <CapSwitch
          :on="entAllowSelfRegister"
          :label="t('admin.entSettings.allowSelfRegister')"
          @toggle="entAllowSelfRegister = !entAllowSelfRegister"
        />
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.allowPersonalModels') }}
          <span class="badgeOn" style="margin-left: 6px">{{
            t('admin.entSettings.effectiveNow')
          }}</span>
          <span class="muted entDesc">{{ t('admin.entSettings.allowPersonalModelsDesc') }}</span>
        </span>
        <CapSwitch
          :on="entAllowPersonalModels"
          :label="t('admin.entSettings.allowPersonalModels')"
          @toggle="entAllowPersonalModels = !entAllowPersonalModels"
        />
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.allowPublicShare') }}
          <span class="badgeOff" style="margin-left: 6px">
            {{ t('admin.entSettings.effectiveLater') }}
          </span>
          <span class="muted entDesc">{{ t('admin.entSettings.allowPublicShareDesc') }}</span>
        </span>
        <CapSwitch
          :on="entAllowPublicShare"
          :label="t('admin.entSettings.allowPublicShare')"
          @toggle="entAllowPublicShare = !entAllowPublicShare"
        />
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.allowPersonalPlugins') }}
          <span class="badgeOff" style="margin-left: 6px">
            {{ t('admin.entSettings.effectiveLater') }}
          </span>
          <span class="muted entDesc">{{ t('admin.entSettings.allowPersonalPluginsDesc') }}</span>
        </span>
        <CapSwitch
          :on="entAllowPersonalPlugins"
          :label="t('admin.entSettings.allowPersonalPlugins')"
          @toggle="entAllowPersonalPlugins = !entAllowPersonalPlugins"
        />
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.lowScoreThreshold') }}
          <span class="badgeOff" style="margin-left: 6px">
            {{ t('admin.entSettings.effectiveLater') }}
          </span>
          <span class="muted entDesc">{{ t('admin.entSettings.lowScoreThresholdDesc') }}</span>
        </span>
        <select v-model.number="entLowScoreThreshold" style="width: 120px">
          <option v-for="n in 10" :key="n" :value="n">{{ n }}</option>
        </select>
      </div>
      <div class="entRow">
        <span>
          {{ t('admin.entSettings.automationLimitPerUser') }}
          <span class="badgeOn" style="margin-left: 6px">{{
            t('admin.entSettings.effectiveNow')
          }}</span>
          <span class="muted entDesc">{{
            t('admin.entSettings.automationLimitPerUserDesc')
          }}</span>
        </span>
        <input
          v-model.number="entAutomationLimitPerUser"
          type="number"
          min="1"
          max="1000"
          step="1"
          style="width: 120px"
          :aria-label="t('admin.entSettings.automationLimitPerUser')"
        >
      </div>
      <p style="margin-top: 18px">
        <button class="primary" :disabled="entSettingsSaving" @click="saveEntSettings">
          {{ entSettingsSaving ? t('admin.entSettings.saving') : t('admin.entSettings.save') }}
        </button>
      </p>
    </div>
  </section>

  <!-- 用量统计（真实接口）：总览、按来源端/模型/天/员工拆分与 CSV 导出 -->
  <section v-else-if="sec === 'stats'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.stats.title') }}</h2>
    <!-- 统计持久错误条：加载/导出失败常驻提示，不靠几秒 toast -->
    <div v-if="statsError" class="errorBar" role="alert">
      <span>{{ statsError }}</span>
      <button @click="loadStats">{{ t('common.retry') }}</button>
      <button @click="statsError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 统计筛选行：时间段、查询与导出 CSV（按钮复用既有 primary/普通按钮样式） -->
    <div class="filterRow">
      <label class="muted">{{ t('admin.dateRange') }}</label>
      <input v-model="statsFrom" type="date"><span class="muted">{{ t('admin.dateTo') }}</span>
      <input v-model="statsTo" type="date">
      <button class="primary" :disabled="statsLoading" @click="statsFilterChanged">
        {{ t('admin.stats.query') }}
      </button>
      <button :disabled="statsExporting" @click="exportStatsReport">
        {{ statsExporting ? t('admin.stats.exporting') : t('admin.stats.exportCsv') }}
      </button>
      <span v-if="statsLoading" class="muted">{{ t('admin.stats.loading') }}</span>
    </div>
    <!-- 总览卡片：活跃员工、新建会话、消息总数、Token 用量、平均评分、低分回答 -->
    <div v-if="statsOverview" class="statsCards">
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.activeUsers') }}</div>
        <b>{{ fmtNum(statsOverview.activeUsers) }}</b>
      </div>
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.conversationCount') }}</div>
        <b>{{ fmtNum(statsOverview.conversationCount) }}</b>
      </div>
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.messageCount') }}</div>
        <b>{{ fmtNum(statsOverview.messageCount) }}</b>
      </div>
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.totalTokens') }}</div>
        <b>{{ fmtNum(statsOverview.totalTokens) }}</b>
      </div>
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.averageRating') }}</div>
        <b>{{ fmtRating(statsOverview.averageRating) }}</b>
      </div>
      <div class="statsCard">
        <div class="muted">{{ t('admin.stats.lowScoreCount') }}</div>
        <b>{{ fmtNum(statsOverview.lowScoreCount) }}</b>
      </div>
    </div>
    <!-- 按来源端三卡片：桌面/网页/手机消息数，复用总览卡片样式 -->
    <div v-if="statsOverview" class="permTitle">{{ t('admin.stats.byPlatformTitle') }}</div>
    <div v-if="statsOverview" class="statsCards platformCards">
      <div v-for="row in statsOverview.byPlatform" :key="row.platform" class="statsCard">
        <div class="muted">{{ platformLabel(row.platform) }}</div>
        <b>{{ fmtNum(row.messageCount) }}</b>
      </div>
    </div>
    <!-- 明细选项卡：按模型/按天趋势/按员工切换，复用 ghostBtn 页签样式 -->
    <div class="statsTabs" role="tablist">
      <button class="ghostBtn tabBtn" :class="{ tabOn: statsTab === 'model' }" role="tab" @click="statsTab = 'model'">{{ t('admin.stats.byModelTitle') }}</button>
      <button class="ghostBtn tabBtn" :class="{ tabOn: statsTab === 'daily' }" role="tab" @click="statsTab = 'daily'">{{ t('admin.stats.dailyTitle') }}</button>
      <button class="ghostBtn tabBtn" :class="{ tabOn: statsTab === 'user' }" role="tab" @click="statsTab = 'user'">{{ t('admin.stats.byUserTitle') }}</button>
    </div>
    <!-- 按模型拆分表（选项卡） -->
    <table v-if="statsOverview && statsTab === 'model'">
      <thead>
        <tr>
          <th>{{ t('admin.stats.colModel') }}</th>
          <th>{{ t('admin.stats.colAnswers') }}</th>
          <th>{{ t('admin.stats.colTokens') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in statsModelRows" :key="row.modelId">
          <td>
            <b>{{ row.modelName }}</b>
          </td>
          <td>{{ fmtNum(row.messageCount) }}</td>
          <td>{{ fmtNum(row.tokens) }}</td>
        </tr>
        <tr v-if="!statsOverview.byModel.length">
          <td colspan="3" class="muted">{{ t('admin.stats.emptyModels') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 按模型分页：总页数>1 才显示，固定右下 -->
    <div v-if="statsOverview && statsTab === 'model' && statsOverview.byModel.length > statsModelPer" class="statsPager"><Pager v-model:page="statsModelPage" v-model:per="statsModelPer" :total="statsOverview.byModel.length" /></div>
    <!-- 按天趋势表（选项卡） -->
    <table v-if="statsOverview && statsTab === 'daily'">
      <thead>
        <tr>
          <th>{{ t('admin.stats.colDate') }}</th>
          <th>{{ t('admin.stats.colMessages') }}</th>
          <th>{{ t('admin.stats.colActiveUsers') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in statsDailyRows" :key="row.date">
          <td>{{ row.date }}</td>
          <td>{{ fmtNum(row.messageCount) }}</td>
          <td>{{ fmtNum(row.activeUsers) }}</td>
        </tr>
        <tr v-if="!statsOverview.daily.length">
          <td colspan="3" class="muted">{{ t('admin.stats.emptyDaily') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 按天分页：总页数>1 才显示，固定右下 -->
    <div v-if="statsOverview && statsTab === 'daily' && statsOverview.daily.length > statsDailyPer" class="statsPager"><Pager v-model:page="statsDailyPage" v-model:per="statsDailyPer" :total="statsOverview.daily.length" /></div>
    <!-- 按员工统计（选项卡）：排序下拉、分页表 -->
    <template v-if="statsTab === 'user'">
    <div class="filterRow">
      <label class="muted">{{ t('admin.stats.sortLabel') }}</label>
      <select v-model="statsSort" @change="statsFilterChanged">
        <option value="messages">{{ t('admin.stats.sortMessages') }}</option>
        <option value="tokens">{{ t('admin.stats.sortTokens') }}</option>
        <option value="rating">{{ t('admin.stats.sortRating') }}</option>
      </select>
      <span class="muted">{{ t('admin.totalItems', { count: statsUserTotal }) }}</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.stats.colConversations') }}</th>
          <th>{{ t('admin.stats.colMessages') }}</th>
          <th>{{ t('admin.stats.colTokens') }}</th>
          <th>{{ t('admin.stats.averageRating') }}</th>
          <th>{{ t('admin.stats.colLastActive') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="row in statsUserRows" :key="row.user.id">
          <td>
            <b>{{ row.user.name }}</b>
            <div class="muted">{{ row.user.email }}</div>
          </td>
          <td>{{ fmtNum(row.conversationCount) }}</td>
          <td>{{ fmtNum(row.messageCount) }}</td>
          <td>{{ fmtNum(row.tokens) }}</td>
          <td>{{ fmtRating(row.averageRating) }}</td>
          <td class="muted" style="white-space: nowrap">
            {{ row.lastActiveAt ? formatDateTime(row.lastActiveAt) : '—' }}
          </td>
        </tr>
        <tr v-if="!statsUserRows.length && !statsLoading">
          <td colspan="6" class="muted">{{ t('admin.stats.emptyUsers') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 按员工分页：总页数>1 才显示，表格下方右对齐 -->
    <div v-if="statsUserTotal > statsUserPer" class="statsPager"><Pager v-model:page="statsUserPage" v-model:per="statsUserPer" :total="statsUserTotal" /></div>
    </template>
  </section>

  <!-- 低分回答复盘（真实接口） -->
  <section v-else-if="sec === 'low'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.low.title') }}</h2>
    <!-- 低分持久错误条：加载/复盘失败常驻提示 -->
    <div v-if="lowError" class="errorBar" role="alert">
      <span>{{ lowError }}</span>
      <button @click="loadLowScores">{{ t('common.retry') }}</button>
      <button @click="lowError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 低分筛选行：处理状态、时间段与条数统计 -->
    <div class="filterRow">
      <select v-model="lowStatus" @change="lowFilterChanged">
        <option value="pending">{{ t('admin.low.statusPending') }}</option>
        <option value="handled">{{ t('admin.low.statusHandled') }}</option>
      </select>
      <label class="muted">{{ t('admin.dateRange') }}</label>
      <input v-model="lowFrom" type="date" @change="lowFilterChanged">
      <span class="muted">{{ t('admin.dateTo') }}</span>
      <input v-model="lowTo" type="date" @change="lowFilterChanged">
      <span class="muted">{{ t('admin.totalItems', { count: lowTotal }) }}</span>
      <span v-if="lowLoading" class="muted">{{ t('admin.low.loading') }}</span>
    </div>
    <!-- 低分回答表格：员工、问题、回答、纠错反馈、评分、时间与复盘动作 -->
    <table class="lowTable">
      <thead>
        <tr>
          <th style="width: 90px">{{ t('admin.colEmployee') }}</th>
          <th style="width: 18%">{{ t('admin.low.colQuestion') }}</th>
          <th>{{ t('admin.low.colAnswer') }}</th>
          <th style="width: 16%">{{ t('admin.low.colFeedback') }}</th>
          <th style="width: 76px">{{ t('admin.low.scoreLabel') }}</th>
          <th style="width: 150px">{{ t('admin.colTime') }}</th>
          <th style="width: 150px; text-align: right">{{ t('admin.low.colHandle') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in lowRows" :key="r.messageId">
          <td>
            {{ r.user.name }}
            <div class="muted">{{ r.conversationTitle }}</div>
          </td>
          <td>{{ r.question }}</td>
          <td class="muted">{{ r.answer }}</td>
          <td class="muted">{{ r.feedback || '—' }}</td>
          <td :style="{ color: r.score <= 3 ? '#dc2626' : '#ea580c', fontWeight: 700 }">
            {{ t('admin.low.scoreValue', { score: r.score }) }}
          </td>
          <td class="muted" style="white-space: nowrap">{{ formatDateTime(r.createdAt) }}</td>
          <!-- 待复盘显示标记按钮（复用既有普通按钮样式）；已复盘显示处理人与说明 -->
          <td style="text-align: right">
            <button v-if="r.status === 'pending'" @click="openLowHandle(r)">
              {{ t('admin.low.handleBtn') }}
            </button>
            <span v-else class="muted">
              {{ t('admin.low.statusHandled') }}
              <span v-if="r.handledBy">· {{ r.handledBy }}</span>
              <div v-if="r.handleNote">{{ r.handleNote }}</div>
              <div v-if="r.handledAt">{{ formatDateTime(r.handledAt) }}</div>
            </span>
          </td>
        </tr>
        <tr v-if="!lowRows.length && !lowLoading">
          <td colspan="7" class="muted">{{ t('admin.low.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <!-- 低分分页：总页数大于 1 才显示，表格下方右对齐不压行 -->
    <div v-if="lowTotal > lowPer" class="statsPager"><Pager v-model:page="lowPage" v-model:per="lowPer" :total="lowTotal" /></div>
  </section>

  <!-- 操作记录（真实接口审计） -->
  <section v-else-if="sec === 'audit'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.audit.title') }}</h2>
    <!-- 审计持久错误条：加载失败常驻提示 -->
    <div v-if="auditError" class="errorBar" role="alert">
      <span>{{ auditError }}</span>
      <button @click="loadAuditLogs">{{ t('common.retry') }}</button>
      <button @click="auditError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 操作记录筛选行：操作人、动作、来源端、时间段与条数统计 -->
    <div class="filterRow">
      <!-- 操作人可输入筛选下拉：输入姓名/邮箱关键字实时过滤候选，点选生效 -->
      <span class="operatorPicker">
        <input
          v-model="auditOperatorKeyword"
          :placeholder="t('admin.audit.allOperators')"
          @focus="auditOperatorOpen = true"
          @input="auditOperatorInput"
          @blur="auditOperatorOpen = false"
        >
        <span v-if="auditOperatorOpen" class="operatorMenu">
          <button type="button" @mousedown.prevent="pickAuditOperator(null)">{{ t('admin.audit.allOperators') }}</button>
          <button
            v-for="u in auditOperatorCandidates"
            :key="u.id"
            type="button"
            :class="{ cur: u.id === auditUserId }"
            @mousedown.prevent="pickAuditOperator(u)"
          >
            {{ u.name }}<span class="muted"> {{ u.email }}</span>
          </button>
          <span v-if="!auditOperatorCandidates.length" class="muted operatorEmpty">{{ t('admin.audit.empty') }}</span>
        </span>
      </span>
      <select v-model="auditAction" @change="auditFilterChanged">
        <option value="">{{ t('admin.audit.allOps') }}</option>
        <option v-for="o in auditActionOptions" :key="o" :value="o">
          {{ auditActionLabel(o) }}
        </option>
      </select>
      <select v-model="auditPlatform" @change="auditFilterChanged">
        <option value="">{{ t('admin.audit.allPlatforms') }}</option>
        <option value="desktop">{{ t('admin.stats.platformDesktop') }}</option>
        <option value="web">{{ t('admin.stats.platformWeb') }}</option>
        <option value="mobile">{{ t('admin.stats.platformMobile') }}</option>
      </select>
      <input v-model="auditFrom" type="date" @change="auditFilterChanged">
      <span class="muted">{{ t('admin.dateTo') }}</span>
      <input v-model="auditTo" type="date" @change="auditFilterChanged">
      <span class="muted">{{ t('admin.totalItems', { count: auditTotal }) }}</span>
      <span v-if="auditLoading" class="muted">{{ t('admin.audit.loading') }}</span>
    </div>
    <!-- 操作记录表格：时间、操作人、操作、对象、来源端（只读审计） -->
    <table>
      <thead>
        <tr>
          <th style="width: 18%">{{ t('admin.colTime') }}</th>
          <th style="width: 14%">{{ t('admin.audit.colOperator') }}</th>
          <th style="width: 20%">{{ t('admin.audit.colOp') }}</th>
          <th>{{ t('admin.audit.colTarget') }}</th>
          <th style="width: 10%">{{ t('admin.audit.colPlatform') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="x in auditRows" :key="x.id">
          <td class="muted" style="white-space: nowrap">{{ formatDateTime(x.createdAt) }}</td>
          <td>{{ x.actor.name }}</td>
          <td>
            <b>{{ auditActionLabel(x.action) }}</b>
          </td>
          <td :title="auditTargetTitle(x)">{{ auditTargetText(x) }}</td>
          <td class="muted">{{ platformLabel(x.platform) }}</td>
        </tr>
        <tr v-if="!auditRows.length && !auditLoading">
          <td colspan="5" class="muted">{{ t('admin.audit.empty') }}</td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="auditPage" v-model:per="auditPer" :total="auditTotal" />
  </section>

  <!-- 应答审计（真实接口） -->
  <section v-else-if="sec === 'emp'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.emp.title') }}</h2>
    <!-- 持久错误条：加载失败常驻提示，不静默空列表 -->
    <div v-if="empError" class="errorBar" role="alert">
      <span>{{ empError }}</span>
      <button @click="loadEmpConvs">{{ t('common.retry') }}</button>
      <button @click="empError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 筛选行：关键词、时间段、查询与条数统计 -->
    <div class="filterRow">
      <input
        v-model="empName"
        :placeholder="t('admin.searchEmployeePlaceholder')"
        style="width: 200px"
        @keydown.enter="empFilterChanged"
      >
      <label class="muted">{{ t('admin.dateRange') }}</label>
      <input v-model="empFrom" type="date"><span class="muted">{{ t('admin.dateTo') }}</span><input v-model="empTo" type="date">
      <button class="ghostBtn" @click="empFilterChanged">{{ t('admin.emp.query') }}</button>
      <span v-if="empTotal > 0" class="muted">{{ t('admin.totalItems', { count: empTotal }) }}</span>
      <span v-if="empLoading" class="muted">{{ t('admin.emp.loading') }}</span>
    </div>
    <!-- 对话列表：员工、标题、类型、消息数、最后消息时间与查看入口 -->
    <table v-if="empRows.length">
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.emp.colConvTitle') }}</th>
          <th>{{ t('admin.colType') }}</th>
          <th>{{ t('admin.emp.colMsgCount') }}</th>
          <th>{{ t('admin.emp.colLastTime') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="r in empRows" :key="r.id">
          <td>{{ r.owner.name }}</td>
          <td>{{ r.title }}<span v-if="r.deleted" class="muted">（{{ t('admin.emp.deleted') }}）</span></td>
          <td>{{ convKindLabel(r.kind) }}</td>
          <td>{{ r.messageCount }}</td>
          <td class="muted" style="white-space: nowrap">{{ formatDateTime(r.lastMessageAt || r.updatedAt) }}</td>
          <td style="text-align: right">
            <button @click="openEmpConv(r)">{{ t('admin.view') }}</button>
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 空状态居中：无数据且不在加载时显示 -->
    <div v-else-if="!empLoading" class="emptyCenter muted">{{ t('admin.emp.empty') }}</div>
    <!-- 分页：总页数大于 1 才显示，表格下方右对齐不压行 -->
    <div v-if="empTotal > empPer" class="statsPager"><Pager v-model:page="empPage" v-model:per="empPer" :total="empTotal" /></div>
  </section>
  <section v-else-if="sec === 'empConv'" class="page">
    <button class="backBtn" :title="t('admin.emp.backToList')" @click="show('emp')">‹</button>
    <h2>{{ t('admin.emp.convTitle', { who: empConvWho, title: empConvName }) }}</h2>
    <div v-if="empConvError" class="errorBar" role="alert">
      <span>{{ empConvError }}</span>
      <button @click="empConvError = ''">{{ t('common.close') }}</button>
    </div>
    <div v-if="empConvLoading" class="emptyCenter muted">{{ t('admin.emp.loading') }}</div>
    <div v-else-if="!empMsgs.length && !empConvError" class="emptyCenter muted">{{ t('admin.emp.emptyMsgs') }}</div>
    <!-- 对话详情消息流：员工消息靠右、随应AI 回复靠左 -->
    <div v-else style="max-width: 760px">
      <div v-for="msg in empMsgs" :key="msg.id" class="msg" :class="{ me: msg.role === 'user' }">
        <div class="mav">{{ avatarChar(msg.role === 'assistant' ? '随应AI' : empConvWho) }}</div>
        <div class="msgCol">
          <div class="who">{{ msg.role === 'assistant' ? senderLabel('随应AI') : empConvWho }} · {{ formatDateTime(msg.createdAt) }}</div>
          <div class="body">{{ msg.content }}</div>
        </div>
      </div>
    </div>
  </section>

  <!-- 管人（真实接口）：角色管理与员工管理 -->
  <section v-else-if="sec === 'people'" class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.people.title') }}</h2>
    <!-- 管人持久错误条：加载/操作失败常驻提示（如角色已存在、唯一管理员），不靠几秒 toast -->
    <div v-if="peopleError" class="errorBar" role="alert">
      <span>{{ peopleError }}</span>
      <button @click="loadPeople">{{ t('common.retry') }}</button>
      <button @click="peopleError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 管人页签：角色 / 员工管理 -->
    <div class="peopleTabs">
      <button :class="{ on: peopleTab === 'role' }" @click="peopleTab = 'role'">
        {{ t('admin.people.tabRole') }}
      </button>
      <button :class="{ on: peopleTab === 'staff' }" @click="peopleTab = 'staff'">
        {{ t('admin.people.tabStaff') }}
      </button>
    </div>
    <!-- 角色页签：新建角色（名称+说明）+ 角色表（说明、成员分类展示、人数含停用、编辑/设置成员/删除） -->
    <div v-if="peopleTab === 'role'">
      <div style="display: flex; gap: 10px; margin-bottom: 14px; flex-wrap: wrap">
        <input
          v-model="newRole"
          :placeholder="t('admin.people.newRolePlaceholder')"
          style="width: 240px"
          @keydown.enter="addRole"
        >
        <input
          v-model="newRoleDesc"
          :placeholder="t('admin.people.newRoleDescPlaceholder')"
          style="width: 280px"
          @keydown.enter="addRole"
        >
        <button class="primary" :disabled="creatingRole" @click="addRole">
          {{ t('admin.people.createRoleBtn') }}
        </button>
      </div>
      <table>
        <thead>
          <tr>
            <th style="width: 16%">{{ t('admin.people.colRole') }}</th>
            <th style="width: 20%">{{ t('admin.people.colDescription') }}</th>
            <th>{{ t('admin.people.colMembers') }}</th>
            <th style="width: 70px">{{ t('admin.people.colCount') }}</th>
            <th style="text-align: right">{{ t('admin.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in roles" :key="r.id">
            <td>
              <b>{{ r.name }}</b>
            </td>
            <td class="muted">{{ r.description || '—' }}</td>
            <!-- 成员分类展示：停用成员名后标已停用，人数含停用 -->
            <td class="muted">{{ memberText(r) }}</td>
            <td>{{ r.memberCount }}</td>
            <td style="text-align: right; white-space: nowrap">
              <button @click="openEditRole(r)">{{ t('common.edit') }}</button>
              <button style="margin-left: 6px" @click="openMembers(r)">
                {{ t('admin.people.setMembersBtn') }}
              </button>
              <button style="margin-left: 6px" @click="delRole(r)">
                {{ t('common.delete') }}
              </button>
            </td>
          </tr>
          <tr v-if="!roles.length">
            <td colspan="5" class="muted">
              {{
                peopleLoading
                  ? t('admin.people.loading')
                  : peopleError || t('admin.people.noMembers')
              }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <!-- 员工页签：搜索/状态/部门角色筛选 + 创建员工 + 员工表（身份、部门角色多选展示、停用/恢复）与分页 -->
    <div v-else>
      <div class="filterRow">
        <input
          v-model="staffSearch"
          :placeholder="t('admin.people.searchStaffPlaceholder')"
          style="width: 240px"
          @keydown.enter="staffFilterChanged"
        >
        <button @click="staffFilterChanged">{{ t('common.search') }}</button>
        <select v-model="staffStatus" @change="staffFilterChanged">
          <option value="">{{ t('admin.people.allStatus') }}</option>
          <option value="active">{{ t('admin.people.statusActive') }}</option>
          <option value="disabled">{{ t('admin.people.statusDisabled') }}</option>
        </select>
        <select v-model="staffRoleId" @change="staffFilterChanged">
          <option value="">{{ t('admin.people.allRoles') }}</option>
          <option v-for="r in roles" :key="r.id" :value="r.id">{{ r.name }}</option>
        </select>
        <span class="muted">{{ t('admin.totalItems', { count: staffTotal }) }}</span>
        <button class="primary" style="margin-left: auto" @click="openCreateStaff">
          {{ t('admin.people.createStaffBtn') }}
        </button>
      </div>
      <table class="staffTable">
        <thead>
          <tr>
            <th style="width: 100px">{{ t('admin.colEmployee') }}</th>
            <th style="width: 210px">{{ t('admin.people.colEmail') }}</th>
            <th style="width: 100px">{{ t('admin.people.colIdentity') }}</th>
            <th>{{ t('admin.people.colDeptRoles') }}</th>
            <th style="width: 90px">{{ t('admin.colStatus') }}</th>
            <th style="text-align: right">{{ t('admin.colAction') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr
            v-for="u in staffRows"
            :key="u.id"
            :style="{ color: u.status === 'disabled' ? 'var(--muted)' : undefined }"
          >
            <td>{{ u.name }}</td>
            <td class="muted">{{ u.email }}</td>
            <td>
              <b>{{ identityLabel(u.role) }}</b>
            </td>
            <td>{{ deptRoleNames(u) }}</td>
            <td>
              <span :style="{ color: u.status === 'disabled' ? '#dc2626' : '#16a34a' }">{{
                staffStatusLabel(u.status)
              }}</span>
            </td>
            <td style="text-align: right; white-space: nowrap">
              <button @click="openEditStaff(u)">{{ t('common.edit') }}</button>
              <button
                v-if="u.status === 'disabled'"
                style="margin-left: 6px"
                @click="enableStaff(u)"
              >
                {{ t('admin.people.enableBtn') }}
              </button>
              <button v-else style="margin-left: 6px" @click="disableStaff(u)">
                {{ t('admin.people.disableBtn') }}
              </button>
            </td>
          </tr>
          <tr v-if="!staffRows.length">
            <td colspan="6" class="muted">
              {{
                staffLoading
                  ? t('admin.people.loading')
                  : peopleError || t('admin.people.emptyStaff')
              }}
            </td>
          </tr>
        </tbody>
      </table>
      <Pager
        v-model:page="staffPage"
        v-model:per="staffPer"
        :total="staffTotal"
        :unit="t('admin.people.unit')"
      />
    </div>
  </section>

  <!-- 权限审批（真实接口）：申请列表 + 个人授权列表 -->
  <section v-else class="page">
    <button class="backBtn" :title="t('admin.backToAdmin')" @click="show('home')">‹</button>
    <h2>{{ t('admin.apply.title') }}</h2>
    <!-- 审批持久错误条：加载/操作失败常驻提示，成功刷新后清除 -->
    <div v-if="applyError" class="errorBar" role="alert">
      <span>{{ applyError }}</span>
      <button
        @click="
          () => {
            void loadApplies()
            void loadGrants()
          }
        "
      >
        {{ t('common.retry') }}
      </button>
      <button @click="applyError = ''">{{ t('common.close') }}</button>
    </div>
    <!-- 权限审批筛选行：状态下拉（待审批/已批准/已驳回）与条数统计 -->
    <div class="filterRow">
      <select v-model="applyStatus" @change="applyFilterChanged">
        <option value="pending">{{ t('admin.apply.statusPending') }}</option>
        <option value="approved">{{ t('admin.apply.statusApproved') }}</option>
        <option value="rejected">{{ t('admin.apply.statusRejected') }}</option>
      </select>
      <!-- 申请条数：0 条不显示，大于 0 才显示 -->
      <span v-if="applyTotal > 0" class="muted">{{ t('admin.totalItems', { count: applyTotal }) }}</span>
    </div>
    <!-- 权限申请表格：员工、申请查看、类型、理由、时间、状态与审批操作（批准/驳回） -->
    <table class="applyTable">
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.apply.colTarget') }}</th>
          <th>{{ t('admin.apply.colTargetType') }}</th>
          <th>{{ t('admin.apply.colReason') }}</th>
          <th>{{ t('admin.apply.colApplyTime') }}</th>
          <th>{{ t('admin.colStatus') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="a in applyRows" :key="a.id">
          <td>{{ a.applicant.name }}</td>
          <td>{{ a.targetName }}</td>
          <td>{{ targetTypeLabel(a.targetType) }}</td>
          <td class="muted reasonCell" :title="a.reason">
            {{ a.reason.length > 4 ? a.reason.slice(0, 4) + '…' : a.reason }}
          </td>
          <td class="muted">{{ formatDateTime(a.createdAt) }}</td>
          <td :style="{ color: statusColor(a.status), fontWeight: 700, whiteSpace: 'normal' }">
            {{ applyStatusLabel(a) }}
          </td>
          <td style="text-align: right">
            <template v-if="a.status === 'pending'">
              <button class="primary" @click="openApprove(a)">
                {{ t('admin.apply.approveBtn') }}
              </button>
              <button style="margin-left: 6px" @click="openReject(a)">
                {{ t('admin.apply.rejectBtn') }}
              </button>
            </template>
            <span v-else class="muted">{{ t('admin.apply.handled') }}</span>
          </td>
        </tr>
        <tr v-if="!applyRows.length">
          <td colspan="7" class="muted">
            {{ applyLoading ? t('admin.apply.loading') : applyError || t('admin.apply.empty') }}
          </td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="applyPage" v-model:per="applyPer" :total="applyTotal" />

    <!-- 个人授权：批准产生的授权列表，有效的可撤销，已过期/已撤销只展示状态 -->
    <div class="permTitle" style="padding-left: 0">{{ t('admin.apply.grantsTitle') }}</div>
    <div class="filterRow">
      <select v-model="grantStatus" @change="grantFilterChanged">
        <option value="">{{ t('admin.apply.grantAllStatus') }}</option>
        <option value="active">{{ t('admin.apply.grantActive') }}</option>
        <option value="expired">{{ t('admin.apply.grantExpired') }}</option>
        <option value="revoked">{{ t('admin.apply.grantRevoked') }}</option>
      </select>
      <!-- 授权条数：0 条不显示，大于 0 才显示 -->
      <span v-if="grantTotal > 0" class="muted">{{ t('admin.totalItems', { count: grantTotal }) }}</span>
    </div>
    <table>
      <thead>
        <tr>
          <th>{{ t('admin.colEmployee') }}</th>
          <th>{{ t('admin.apply.colTarget') }}</th>
          <th>{{ t('admin.apply.colTargetType') }}</th>
          <th>{{ t('admin.apply.colGrantedAt') }}</th>
          <th>{{ t('admin.apply.colExpiresAt') }}</th>
          <th>{{ t('admin.colStatus') }}</th>
          <th style="text-align: right">{{ t('admin.colAction') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="g in grantRows" :key="g.id">
          <td>{{ g.user.name }}</td>
          <td>{{ g.targetName }}</td>
          <td>{{ targetTypeLabel(g.targetType) }}</td>
          <td class="muted">{{ formatDateTime(g.grantedAt) }}</td>
          <td class="muted">
            {{ g.expiresAt ? formatDateOnly(g.expiresAt) : t('admin.apply.longTerm') }}
          </td>
          <td :style="{ color: grantStatusColor(g.status), fontWeight: 700 }">
            {{ grantStatusLabel(g.status) }}
          </td>
          <td style="text-align: right">
            <button v-if="g.status === 'active'" @click="revokeGrantItem(g)">
              {{ t('admin.apply.revokeBtn') }}
            </button>
            <span v-else class="muted">{{ t('admin.apply.handled') }}</span>
          </td>
        </tr>
        <tr v-if="!grantRows.length">
          <td colspan="7" class="muted">
            {{
              grantLoading ? t('admin.apply.loading') : applyError || t('admin.apply.emptyGrants')
            }}
          </td>
        </tr>
      </tbody>
    </table>
    <Pager v-model:page="grantPage" v-model:per="grantPer" :total="grantTotal" />
  </section>

  <!-- 弹框 -->
  <!-- 已有分类下拉建议：上传与编辑分类输入共用，也可直接输入新分类 -->
  <datalist id="docCategoryOptions">
    <option v-for="c in libCategories" :key="c" :value="c" />
  </datalist>
  <!-- 编辑资料弹框：改名、改分类（留空清空）、设置可见范围四档单选加名单多选 -->
  <Modal v-if="docEditOpen && docEditItem" @close="docEditOpen = false">
    <b>{{ t('admin.lib.editModalTitle', { name: docEditItem.name }) }}</b>
    <label class="flab">{{ t('admin.lib.editNameLabel') }}</label>
    <input v-model="docEditName">
    <label class="flab">{{ t('admin.lib.editCategoryLabel') }}</label>
    <input
      v-model="docEditCategory"
      list="docCategoryOptions"
      :placeholder="t('admin.lib.categoryPlaceholder')"
    >
    <p style="margin: 12px 0 8px">
      <b>{{ t('admin.lib.colScope') }}</b>
      <span style="color: #dc2626">{{ t('admin.lib.requiredMark') }}</span>
    </p>
    <div class="checkRow">
      <label v-for="o in ['company', 'roles', 'users', 'admin_only'] as const" :key="o">
        <input v-model="docEditScopeType" type="radio" :value="o">
        {{ visibilityTypeLabel(o) }}
      </label>
    </div>
    <div v-if="docEditScopeType === 'roles'" style="margin-top: 10px">
      <div v-if="roles.length" class="checkRow">
        <label v-for="r in roles" :key="r.id">
          <input
            type="checkbox"
            :checked="docEditRoleIds.includes(r.id)"
            @change="toggleId(docEditRoleIds, r.id, ($event.target as HTMLInputElement).checked)"
          >
          {{ r.name }}
        </label>
      </div>
      <p v-else class="muted">{{ t('admin.lib.noRolesYet') }}</p>
    </div>
    <div v-if="docEditScopeType === 'users'" style="margin-top: 10px">
      <input
        v-model="docEditUserSearch"
        :placeholder="t('admin.lib.userSearchPlaceholder')"
        style="width: 100%"
      >
      <div class="memberList">
        <label v-for="u in docEditCandidates" :key="u.id" class="memberRow">
          <input
            type="checkbox"
            :checked="docEditUserIds.includes(u.id)"
            @change="toggleId(docEditUserIds, u.id, ($event.target as HTMLInputElement).checked)"
          >
          <span>{{ u.name }}</span>
          <span class="muted">{{ u.email }}</span>
          <span v-if="u.status === 'disabled'" style="color: #dc2626">
            {{ t('admin.people.memberDisabledTag') }}
          </span>
        </label>
        <p v-if="!docEditCandidates.length" class="muted">{{ t('admin.lib.noUsersYet') }}</p>
      </div>
    </div>
    <div class="modalBtns">
      <button class="primary" :disabled="savingDoc" @click="saveEditDoc">
        {{ t('common.save') }}
      </button>
      <button @click="docEditOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 上传资料弹框：多文件逐个上传 + 必选可见范围四档 + 可填分类，失败逐个提示 -->
  <Modal v-if="uploadOpen" @close="uploading ? undefined : (uploadOpen = false)">
    <b>{{ t('admin.lib.uploadModalTitle') }}</b>
    <p class="muted" style="margin: 6px 0 12px">{{ t('admin.lib.uploadHint') }}</p>
    <p>
      <label class="uploadPick">{{ t('admin.lib.pickFiles')
      }}<input
        type="file"
        multiple
        :accept="ALLOWED_DOCUMENT_ACCEPT"
        style="display: none"
        @change="pickFiles"
      ></label>
      <span class="muted" style="margin-left: 8px">{{
        upFiles.length
          ? t('admin.lib.filesChosen', { count: upFiles.length })
          : t('admin.lib.noFiles')
      }}</span>
    </p>
    <!-- 所选文件列表（尚未提交时）：文件名与大小 -->
    <div v-if="!upProgress.length" class="upPickedList">
      <div v-for="(f, i) in upFiles" :key="f.name + f.size + i" class="upItemLine">
        <span class="upItemName" :title="f.name">📄 {{ f.name }}</span>
        <span class="muted upItemSize">({{ formatFileSize(f.size) }})</span>
        <!-- 叉掉单个已选文件：复用 ghostBtn 收窄内边距，不关弹框 -->
        <button
          class="ghostBtn upRemoveBtn"
          :title="t('admin.lib.removeFile')"
          :aria-label="t('admin.lib.removeFile')"
          @click="removePickedFile(i)"
        >
          ×
        </button>
      </div>
    </div>
    <!-- 上传进度：只保留逐个文件进度条（单文件一条、多文件每文件一条），
         不再画总进度条；多文件顶部只用文字报已完成个数。
         每行文件名省略、大小与状态短文案不折行；失败原因与隔离说明
         整行展示在进度条下方，不与文件名挤在同一行。成功不回滚 -->
    <div v-else class="upProgressBox">
      <div v-if="upProgress.length > 1" class="muted">
        {{ t('admin.lib.uploadCompletedCount', { done: upDoneCount, total: upProgress.length }) }}
      </div>
      <div v-for="(item, i) in upProgress" :key="item.name + i" class="upItem">
        <div class="upItemLine">
          <span class="upItemName" :title="item.name">📄 {{ item.name }}</span>
          <span class="muted upItemSize">({{ formatFileSize(item.size) }})</span>
          <span
            class="upItemState"
            :style="{
              color:
                item.status === 'done'
                  ? item.quarantined
                    ? '#dc2626'
                    : '#16a34a'
                  : item.status === 'failed'
                    ? '#dc2626'
                    : undefined,
            }"
          >
            {{
              item.status === 'waiting'
                ? t('admin.lib.uploadWaiting')
                : item.status === 'uploading'
                  ? `${item.percent}%`
                  : item.status === 'done'
                    ? item.quarantined
                      ? t('admin.lib.uploadOkQuarantined')
                      : t('admin.lib.uploadOk')
                    : t('admin.lib.uploadFailedShort')
            }}
          </span>
          <!-- 叉掉单个结果条目（成功/失败）：上传中不显示，避免中断正在传的文件；
               失败条目叉掉后不再重试，成功条目叉掉只是关掉展示 -->
          <button
            v-if="!uploading"
            class="ghostBtn upRemoveBtn"
            :title="t('admin.lib.removeFile')"
            :aria-label="t('admin.lib.removeFile')"
            @click="removeProgressItem(i)"
          >
            ×
          </button>
        </div>
        <el-progress
          :percentage="item.percent"
          :status="item.status === 'failed' ? 'exception' : item.status === 'done' ? 'success' : ''"
          :show-text="false"
          :stroke-width="6"
          color="#ea580c"
        />
        <!-- 失败原因整行：长文案自然换行，不挤压文件名与大小 -->
        <div v-if="item.status === 'failed'" class="upItemNote" style="color: #dc2626">
          {{ t('admin.lib.uploadFailed', { reason: item.message }) }}
        </div>
        <!-- 隔离影响整行：上传成功但已隔离时明示，不误以为待解析 -->
        <div v-else-if="item.status === 'done' && item.quarantined" class="upItemNote muted">
          {{ t('admin.lib.quarantinedHint') }}
        </div>
      </div>
    </div>
    <label class="flab">{{ t('admin.lib.colCategory') }}</label>
    <input
      v-model="upCategory"
      list="docCategoryOptions"
      :placeholder="t('admin.lib.categoryPlaceholder')"
    >
    <!-- 可见范围标签：必选红字后跟灰色小字说明，没权限资料不进 AI 上下文 -->
    <p style="margin: 12px 0 8px">
      <b>{{ t('admin.lib.colScope') }}</b>
      <span style="color: #dc2626">{{ t('admin.lib.requiredMark') }}</span>
      <span class="muted" style="font-size: 12px; margin-left: 6px">{{
        t('admin.lib.uploadScopeHint')
      }}</span>
    </p>
    <div class="checkRow">
      <label v-for="o in ['company', 'roles', 'users', 'admin_only'] as const" :key="o">
        <input v-model="upScopeType" type="radio" :value="o">
        {{ visibilityTypeLabel(o) }}
      </label>
    </div>
    <div v-if="upScopeType === 'roles'" style="margin-top: 10px">
      <div v-if="roles.length" class="checkRow">
        <label v-for="r in roles" :key="r.id">
          <input
            type="checkbox"
            :checked="upRoleIds.includes(r.id)"
            @change="toggleId(upRoleIds, r.id, ($event.target as HTMLInputElement).checked)"
          >
          {{ r.name }}
        </label>
      </div>
      <p v-else class="muted">{{ t('admin.lib.noRolesYet') }}</p>
    </div>
    <div v-if="upScopeType === 'users'" style="margin-top: 10px">
      <input
        v-model="upUserSearch"
        :placeholder="t('admin.lib.userSearchPlaceholder')"
        style="width: 100%"
      >
      <div class="memberList">
        <label v-for="u in upCandidates" :key="u.id" class="memberRow">
          <input
            type="checkbox"
            :checked="upUserIds.includes(u.id)"
            @change="toggleId(upUserIds, u.id, ($event.target as HTMLInputElement).checked)"
          >
          <span>{{ u.name }}</span>
          <span class="muted">{{ u.email }}</span>
          <span v-if="u.status === 'disabled'" style="color: #dc2626">
            {{ t('admin.people.memberDisabledTag') }}
          </span>
        </label>
        <p v-if="!upCandidates.length" class="muted">{{ t('admin.lib.noUsersYet') }}</p>
      </div>
    </div>
    <div class="modalBtns">
      <button class="primary" :disabled="uploading || !upFiles.length" @click="submitUpload">
        {{ uploading ? t('admin.lib.uploading') : t('admin.lib.submitUpload') }}
      </button>
      <button :disabled="uploading" @click="uploadOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 编辑角色弹框：改名称与说明，成员与资料范围按 ID 引用不受影响 -->
  <Modal v-if="roleEditOpen" @close="roleEditOpen = false">
    <b>{{ t('admin.people.editRoleTitle') }}</b>
    <label class="flab">{{ t('admin.people.roleNameLabel') }}</label>
    <input v-model="roleEditName">
    <label class="flab">{{ t('admin.people.roleDescLabel') }}</label>
    <input v-model="roleEditDesc" :placeholder="t('admin.people.roleDescPlaceholder')">
    <div class="modalBtns">
      <button class="primary" :disabled="savingRole" @click="saveEditRole">
        {{ t('common.save') }}
      </button>
      <button @click="roleEditOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 设置成员弹框：员工多选整体替换，停用员工单独标注 -->
  <Modal v-if="membersOpen && membersRole" @close="membersOpen = false">
    <b>{{ t('admin.people.membersModalTitle', { role: membersRole.name }) }}</b>
    <p class="muted" style="margin: 6px 0 10px">{{ t('admin.people.membersHint') }}</p>
    <input
      v-model="membersSearch"
      :placeholder="t('admin.people.searchStaffPlaceholder')"
      style="width: 100%"
    >
    <div class="memberList">
      <label v-for="u in memberCandidates" :key="u.id" class="memberRow">
        <input
          type="checkbox"
          :checked="membersSel.includes(u.id)"
          @change="toggleMember(u.id, ($event.target as HTMLInputElement).checked)"
        >
        <span>{{ u.name }}</span>
        <span class="muted">{{ u.email }}</span>
        <span v-if="u.status === 'disabled'" style="color: #dc2626">
          {{ t('admin.people.memberDisabledTag') }}
        </span>
      </label>
      <p v-if="!memberCandidates.length" class="muted">{{ t('admin.people.emptyStaff') }}</p>
    </div>
    <div class="modalBtns">
      <button class="primary" :disabled="savingMembers" @click="saveMembers">
        {{ t('common.save') }}
      </button>
      <button @click="membersOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 创建员工弹框：姓名、邮箱、初始密码、系统身份、部门角色多选 -->
  <Modal v-if="staffCreateOpen" @close="staffCreateOpen = false">
    <b>{{ t('admin.people.createStaffTitle') }}</b>
    <label class="flab">{{ t('admin.people.staffNameLabel') }}</label>
    <input v-model="createName" :placeholder="t('auth.namePlaceholder')">
    <label class="flab">{{ t('admin.people.staffEmailLabel') }}</label>
    <input
      v-model="createEmail"
      type="email"
      :placeholder="t('admin.people.staffEmailPlaceholder')"
    >
    <label class="flab">{{ t('admin.people.initialPasswordLabel') }}</label>
    <input
      v-model="createPassword"
      type="password"
      :placeholder="t('admin.people.initialPasswordHint')"
    >
    <label class="flab">{{ t('admin.people.identityLabel') }}</label>
    <select v-model="createIdentity">
      <option value="employee">{{ t('admin.people.identityEmployee') }}</option>
      <option value="admin">{{ t('admin.people.identityAdmin') }}</option>
    </select>
    <p class="muted" style="margin: 6px 0 0; font-size: 12px">
      {{ t('admin.people.identityHint') }}
    </p>
    <label class="flab">{{ t('admin.people.deptRolesLabel') }}</label>
    <div v-if="roles.length" class="checkRow">
      <label v-for="r in roles" :key="r.id">
        <input
          type="checkbox"
          :checked="createRoleIds.includes(r.id)"
          @change="toggleCreateRole(r.id, ($event.target as HTMLInputElement).checked)"
        >
        {{ r.name }}
      </label>
    </div>
    <p v-else class="muted">{{ t('admin.people.noRolesYet') }}</p>
    <div class="modalBtns">
      <button class="primary" :disabled="creatingStaff" @click="submitCreateStaff">
        {{ t('admin.people.createStaffBtn') }}
      </button>
      <button @click="staffCreateOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 编辑员工弹框：姓名、系统身份（设管理员处）、部门角色多选；邮箱不可改只展示 -->
  <Modal v-if="staffEditOpen && staffEditItem" @close="staffEditOpen = false">
    <b>{{ t('admin.people.editStaffTitle') }}</b>
    <p class="muted" style="margin: 6px 0 0">{{ staffEditItem.email }}</p>
    <label class="flab">{{ t('admin.people.staffNameLabel') }}</label>
    <input v-model="editName">
    <label class="flab">{{ t('admin.people.identityLabel') }}</label>
    <select v-model="editIdentity">
      <option value="employee">{{ t('admin.people.identityEmployee') }}</option>
      <option value="admin">{{ t('admin.people.identityAdmin') }}</option>
    </select>
    <p class="muted" style="margin: 6px 0 0; font-size: 12px">
      {{ t('admin.people.identityHint') }}
    </p>
    <label class="flab">{{ t('admin.people.deptRolesLabel') }}</label>
    <div v-if="roles.length" class="checkRow">
      <label v-for="r in roles" :key="r.id">
        <input
          type="checkbox"
          :checked="editRoleIds.includes(r.id)"
          @change="toggleEditRole(r.id, ($event.target as HTMLInputElement).checked)"
        >
        {{ r.name }}
      </label>
    </div>
    <p v-else class="muted">{{ t('admin.people.noRolesYet') }}</p>
    <div class="modalBtns">
      <button class="primary" :disabled="savingStaff" @click="submitEditStaff">
        {{ t('common.save') }}
      </button>
      <button @click="staffEditOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 批准申请弹框：确认申请信息并选择授权有效期（契约 7/30/90 天/长期） -->
  <Modal v-if="approveOpen && approveItem" @close="approveOpen = false">
    <b>{{ t('admin.apply.approveModalTitle') }}</b>
    <p style="margin: 10px 0">
      {{
        t('admin.apply.applyLineSimple', {
          who: approveItem.applicant.name,
          target: approveItem.targetName,
        })
      }}
    </p>
    <p class="muted">{{ t('admin.apply.reasonLine', { reason: approveItem.reason }) }}</p>
    <p style="margin: 14px 0 8px">
      <b>{{ t('admin.apply.validityLabel') }}</b>
    </p>
    <div class="checkRow">
      <label v-for="o in ['7', '30', '90', 'long'] as const" :key="o">
        <input v-model="validity" type="radio" :value="o"> {{ validityLabel(o) }}
      </label>
    </div>
    <p class="muted" style="margin-top: 10px">{{ t('admin.apply.approveHint') }}</p>
    <div class="modalBtns">
      <button class="primary" :disabled="approving" @click="confirmApprove">
        {{ t('admin.apply.confirmApprove') }}
      </button>
      <button @click="approveOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 驳回申请弹框：必填驳回理由，将通知员工 -->
  <Modal v-if="rejectOpen && rejectItem" @close="rejectOpen = false">
    <b>{{ t('admin.apply.rejectModalTitle') }}</b>
    <p style="margin: 10px 0">
      {{
        t('admin.apply.applyLineSimple', {
          who: rejectItem.applicant.name,
          target: rejectItem.targetName,
        })
      }}
    </p>
    <p style="margin: 12px 0 8px">
      <b>{{ t('admin.apply.rejectReasonLabel') }}</b>
      <span style="color: #dc2626">{{ t('admin.apply.rejectRequired') }}</span>
    </p>
    <textarea v-model="rejectReason" rows="3" :placeholder="t('admin.apply.rejectPlaceholder')" />
    <div class="modalBtns">
      <button class="primary" :disabled="!rejectReason.trim() || rejecting" @click="confirmReject">
        {{ t('admin.apply.confirmReject') }}
      </button>
      <button @click="rejectOpen = false">{{ t('common.cancel') }}</button>
    </div>
  </Modal>
  <!-- 低分复盘弹框：确认问答摘要并填写处理说明，确认后标记已复盘并留审计 -->
  <Modal v-if="lowHandleOpen && lowHandleItem" @close="lowHandleOpen = false">
    <b>{{ t('admin.low.handleTitle') }}</b>
    <p style="margin: 10px 0">
      {{ lowHandleItem.user.name }} · {{ t('admin.low.scoreValue', { score: lowHandleItem.score }) }}
    </p>
    <p class="muted">{{ lowHandleItem.question }}</p>
    <p class="muted">{{ lowHandleItem.answer }}</p>
    <p v-if="lowHandleItem.feedback" class="muted">{{ lowHandleItem.feedback }}</p>
    <label class="flab">{{ t('admin.low.handleNoteLabel') }}</label>
    <textarea
      v-model="lowHandleNote"
      rows="3"
      maxlength="500"
      :placeholder="t('admin.low.handleNotePlaceholder')"
    />
    <div class="modalBtns">
      <button class="primary" :disabled="lowHandling" @click="confirmLowHandle">
        {{ lowHandling ? t('admin.low.handling') : t('admin.low.handleConfirm') }}
      </button>
      <button :disabled="lowHandling" @click="lowHandleOpen = false">
        {{ t('common.cancel') }}
      </button>
    </div>
  </Modal>
  <!-- 添加/编辑企业模型弹框：共用 ModelFormModal（无协议选择，Key 留空不改，含真实测试连通） -->
  <ModelFormModal
    v-if="adminModelOpen"
    :title="editingAdminModel ? t('admin.models.edit') : t('admin.models.add')"
    :initial="editingAdminModel"
    label-prefix="admin.models"
    :test-fn="testAdminModel"
    :saving="adminModelSaving"
    :save-error="adminModelSaveError"
    @close="adminModelOpen = false"
    @submit="saveAdminModel"
  />
</template>

<style scoped lang="scss">
// 资料库表格：最小宽度保证列不塌陷，窄窗口由页面横向滚动
.libTable {
  // 状态列加宽容纳隔离说明后，表格最小宽度同步加大，窄窗口横向滚动不塌陷
  min-width: 1064px;
}
// 状态列徽标行：状态徽标与摘要徽标横排、窄列内自动折行，间距与既有标签一致
.libStateTags {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}
// 解析详情与失败原因小字：整段换行，不撑破定宽状态列（同隔离说明口径）
.libParseMeta,
.libFailureReason {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
// 状态列隔离影响说明：小字整段换行，不撑破定宽列
.libQuarantineHint {
  margin-top: 4px;
  font-size: 12px;
  line-height: 1.5;
}
// 不折行单元格（更新时间等）：定宽列内完整一行显示
.nowrapCell {
  white-space: nowrap;
  overflow-wrap: normal;
  word-break: keep-all;
}
// 操作下拉触发按钮：复用 ghostBtn，收窄内边距落在操作列内
.libActionBtn {
  padding: 8px 14px;
  white-space: nowrap;
}
// 下拉菜单删除项：红色危险色，与既有 danger 口径一致
.libDangerItem {
  color: var(--sw-danger) !important;
}
// 行内传输进度条（下载/更新版本）：名称、进度条、已传输大小横排
.transferBar {
  display: flex;
  align-items: center;
  gap: 12px;
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 12px;
  font-size: 13px;
  .transferName {
    max-width: 320px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .transferProgress {
    flex: 1;
    min-width: 160px;
  }
}
// 无总大小时的转圈动画：只表示传输中，不代表百分比
.transferSpinner {
  width: 16px;
  height: 16px;
  flex: none;
  border-radius: 50%;
  border: 2px solid var(--sw-accent-border);
  border-top-color: var(--sw-accent);
  animation: transferSpin 0.8s linear infinite;
}
@keyframes transferSpin {
  to {
    transform: rotate(360deg);
  }
}
// 上传弹框已选文件列表（未提交）：长文件名省略、大小不折行
.upPickedList {
  margin: 8px 0;
  font-size: 13px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
// 上传弹框进度区：多文件顶部完成个数文字 + 逐个文件进度条（无总进度条）
.upProgressBox {
  margin: 8px 0;
  font-size: 13px;
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 320px;
  overflow: auto;
}
.upItem {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}
// 逐文件行：文件名占满剩余宽并省略，大小与状态短文案定宽不折行、不被挤压
.upItemLine {
  display: flex;
  gap: 8px;
  align-items: baseline;
  min-width: 0;
  .upItemName {
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .upItemSize,
  .upItemState {
    flex: none;
    white-space: nowrap;
  }
}
// 叉掉单个文件按钮：复用 ghostBtn，收窄内边距贴在行尾不挤压文件名
.upRemoveBtn {
  flex: none;
  padding: 2px 10px;
  line-height: 1.4;
}
// 失败原因/隔离说明整行：长文案自然换行，不与文件名同行挤压
.upItemNote {
  font-size: 12px;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.adminHome td button {
  min-width: 128px;
  // 英文长文案按钮收窄左右内边距，保证完整落在操作列内
  padding: 8px 12px;
}
// 用量总览卡片行：六张指标卡横排折行，窄窗口自动换行不溢出
.statsCards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(140px, 1fr));
  gap: 12px;
  margin-bottom: 8px;
}
// 单张指标卡：白底细边框与既有卡片口径一致，数字大字加粗
.statsCard {
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 10px;
  padding: 14px;
  b {
    display: block;
    margin-top: 6px;
    font-size: 22px;
  }
}
// 低分回答表：操作按钮折行时上下留一点间距，不贴在一起
.lowTable td:last-child button {
  margin-bottom: 4px;
}
// 员工角色表：角色下拉限宽，英文长角色名（如 Regular employees）在框内截断显示，
// 避免把右侧离职/复职按钮挤出表格
.staffTable td select {
  // 不超过所在单元格宽度，极窄窗口下随列宽收缩
  max-width: min(200px, 100%);
  // 窄窗口折行堆叠时与下方按钮留间距
  margin-bottom: 4px;
}
// 来源端三卡片：固定三列
.platformCards { grid-template-columns: repeat(3, 1fr); }
// 明细选项卡行与选中态：浅橙底橙边，与其他页页签一致
.statsTabs { display: flex; gap: 10px; margin: 26px 0 12px; }
.statsTabs .tabOn { background: var(--sw-selected); border-color: var(--sw-accent); color: var(--sw-text); font-weight: 600; }
// 统计三表分页：表格下方正常排布、右对齐，不用 fixed，
// 避免压住表格最后一行；与上方表格、页面底部留间距
.statsPager { display: flex; justify-content: flex-end; margin-top: 14px; padding-bottom: 24px; }
/* 操作人可输入筛选下拉：自绘菜单与页面下拉风格一致，选中浅橙底 */
.operatorPicker { position: relative; display: inline-block; }
.operatorPicker input { width: 180px; }
.operatorMenu { position: absolute; left: 0; top: calc(100% + 4px); z-index: 30; min-width: 240px; max-height: 280px; overflow-y: auto; display: flex; flex-direction: column; background: #fff; border: 1px solid #e5e0d8; border-radius: 10px; box-shadow: 0 8px 24px rgba(0,0,0,.12); padding: 4px; }
.operatorMenu button { text-align: left; border: 0; background: transparent; padding: 8px 10px; border-radius: 8px; cursor: pointer; font-size: 13px; }
.operatorMenu button:hover { background: #faf3ec; }
.operatorMenu button.cur { background: #fdf0e4; color: var(--sw-accent); font-weight: 700; }
.operatorEmpty { padding: 8px 10px; font-size: 13px; }
/* 空状态居中：内容区中心显示无数据提示 */
.emptyCenter { min-height: 50vh; display: flex; align-items: center; justify-content: center; }
.permTitle {
  font-weight: 700;
  color: #374151;
  padding: 26px 14px 10px;
  font-size: 14px;
}
.badgeWrap {
  position: relative;
  display: inline-block;
}
.cornerBadge {
  position: absolute;
  top: -9px;
  right: -9px;
  background: var(--sw-danger);
  color: #fff;
  border-radius: 999px;
  padding: 0 7px;
  font-size: 11px;
  font-weight: 700;
  line-height: 18px;
}
.libBar {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 10px;
}
// 持久错误条：浅红底红字，按钮复用全局既有按钮样式，靠右排列
.errorBar {
  display: flex;
  align-items: center;
  gap: 10px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  border-radius: 10px;
  padding: 10px 14px;
  margin-bottom: 14px;
  font-size: 13px;
  span {
    flex: 1;
  }
}
.peopleTabs {
  display: flex;
  gap: 0;
  margin-bottom: 14px;
  border-bottom: 2px solid #e5e7eb;
  button {
    padding: 9px 22px;
    border: 0;
    border-radius: 0;
    background: none;
    font-size: 14px;
    height: auto;
    color: var(--sw-muted);
    box-shadow: inset 0 -2px 0 transparent;
    &.on {
      font-weight: 600;
      color: var(--sw-accent);
      box-shadow: inset 0 -2px 0 var(--sw-accent);
    }
  }
}
.roleRename {
  width: 140px;
  padding: 3px 8px;
  height: auto;
  border: 1px solid var(--sw-accent);
  border-radius: 6px;
  font-size: 14px;
  font-weight: 700;
}
.applyTable th:nth-child(1) {
  width: 8%;
}
.applyTable th:nth-child(2) {
  width: 10%;
}
.applyTable th:nth-child(3) {
  width: 15%;
}
.applyTable th:nth-child(4) {
  width: 12%;
}
.applyTable th:nth-child(5) {
  width: 14%;
}
.applyTable th:nth-child(6) {
  width: 18%;
}
.applyTable th:nth-child(7) {
  width: 23%;
}
.checkRow {
  display: flex;
  gap: 16px;
  flex-wrap: wrap;
  label {
    cursor: pointer;
  }
}
// 设置成员多选列表：限高滚动，每行勾选框+姓名+邮箱+停用标注
.memberList {
  max-height: 300px;
  overflow: auto;
  margin-top: 10px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.memberRow {
  display: flex;
  gap: 8px;
  align-items: center;
  cursor: pointer;
  font-size: 13px;
}
.uploadPick {
  display: inline-flex;
  align-items: center;
  padding: 8px 16px;
  border-radius: 8px;
  cursor: pointer;
  background: var(--sw-accent);
  color: #fff;
  height: 36px;
}
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
// 企业模型表：状态/深度思考列定宽、操作列定宽，API 地址列自适应断行
.adminModelTable {
  th:nth-child(3) {
    width: 110px;
  }
  th:nth-child(4) {
    width: 100px;
  }
  th:nth-child(5) {
    width: 120px;
  }
}
// 企业设置表单卡：与设置页分区卡同口径（白底圆角边框），行间分隔线
.entSettingsForm {
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 14px;
  box-shadow: 0 2px 12px #1f29370a;
  padding: 8px 24px 18px;
  max-width: 760px;
  .entRow {
    display: flex;
    justify-content: space-between;
    align-items: center;
    gap: 16px;
    flex-wrap: wrap;
    padding: 14px 0;
    border-bottom: 1px solid #f0f0f0;
    > span:first-child {
      flex: 1 1 280px;
      min-width: 0;
    }
  }
  .entDesc {
    display: block;
    font-size: 12px;
    line-height: 1.5;
    margin-top: 3px;
  }
  // 数字输入（每人定时任务上限）：与全局文本输入同一边框圆角口径
  input[type='number'] {
    font-size: 14px;
    color: var(--sw-text);
    border: 1px solid var(--sw-border-strong);
    border-radius: 10px;
    padding: 8px 14px;
    line-height: 1;
    height: 36px;
    background: #fff;
  }
}
.msg {
  display: flex;
  gap: 10px;
  margin: 0 0 18px;
  line-height: 1.7;
  align-items: flex-start;
  &.me {
    flex-direction: row-reverse;
    .who {
      text-align: right;
    }
    .mav {
      background: var(--sw-blue);
    }
    .body {
      background: var(--sw-sidebar-hover);
      border-color: var(--sw-selected);
    }
  }
  .mav {
    width: 36px;
    height: 36px;
    flex: none;
    border-radius: 50%;
    background: var(--sw-accent);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
    font-size: 14px;
  }
  .msgCol {
    max-width: 78%;
    min-width: 0;
  }
  .who {
    font-size: 12px;
    color: var(--sw-faint);
    margin-bottom: 4px;
  }
  .body {
    background: #f7f6f3;
    border: 1px solid #f0eee9;
    border-radius: 16px;
    padding: 12px 15px;
    white-space: pre-wrap;
  }
}
</style>
