/**
 * 管理统计域 API 封装：用量总览、按员工统计、CSV 导出、低分回答复盘、操作审计与应答审计。
 *
 * 接口与字段按契约 docs/api/paths/admin.yaml，统一经 apiFetch / apiFetchBlob
 * 发出（自动带 access 令牌与 X-Client-Platform 来源端标记）。全部接口仅管理员
 * 可调用；页面只调这里的函数，不各自拼路径。出错抛 ApiError，页面按状态码
 * 准确提示（见 permissions 的 apiErrorMessage），不静默空列表。
 */
import { apiFetch, apiFetchBlob } from './client'
import type { PageResult } from './permissions'

/** 来源端枚举（契约 platform）：desktop 桌面端、web 网页端、mobile 手机端。 */
export type AdminPlatform = 'desktop' | 'web' | 'mobile'

/** 按员工统计的排序方式（契约 sort）：messages 消息数、tokens 用量、rating 平均评分。 */
export type StatsUserSort = 'messages' | 'tokens' | 'rating'

/** 低分回答处理状态（契约 status）：pending 待复盘、handled 已复盘。 */
export type LowScoreStatus = 'pending' | 'handled'

/** 统计日期范围参数（契约 from/to，含起止当天，格式 YYYY-MM-DD）。 */
export interface StatsDateRange {
  /** 起始日期（含当天）；缺省时服务端取最近 30 天。 */
  from?: string
  /** 结束日期（含当天）；缺省时服务端取今天。 */
  to?: string
}

/** 用量总览（契约 StatsOverview）：总量加按来源端、按模型、按天三种拆分。 */
export interface StatsOverview {
  /** 时间范围内活跃员工数。 */
  activeUsers: number
  /** 时间范围内新建会话数。 */
  conversationCount: number
  /** 消息总数（提问加回答）。 */
  messageCount: number
  /** 模型用量总 token 数。 */
  totalTokens: number
  /** 平均评分（0–10）；无评分时缺省或为 null，界面显示「—」。 */
  averageRating?: number | null
  /** 低分回答数（低于企业低分阈值，默认 6 分）；服务端未给时缺省。 */
  lowScoreCount?: number | null
  /** 按来源端拆分：每项为来源端与其消息数。 */
  byPlatform: {
    /** 来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
    platform: AdminPlatform
    /** 该来源端的消息数。 */
    messageCount: number
  }[]
  /** 按模型拆分：每项为模型与其回答数、token 用量。 */
  byModel: {
    /** 模型标识。 */
    modelId: string
    /** 模型名称，展示用。 */
    modelName: string
    /** 该模型的回答数。 */
    messageCount: number
    /** 该模型的 token 用量。 */
    tokens: number
  }[]
  /** 按天趋势：每项为日期、当天消息数与当天活跃员工数。 */
  daily: {
    /** 日期，格式 YYYY-MM-DD。 */
    date: string
    /** 当天消息数。 */
    messageCount: number
    /** 当天活跃员工数。 */
    activeUsers: number
  }[]
}

/** 按员工统计查询参数（契约 GET /admin/stats/users）。 */
export interface ListStatsByUserParams extends StatsDateRange {
  /** 排序方式；缺省按消息数倒序（messages）。 */
  sort?: StatsUserSort
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/** 单个员工的用量统计（契约 UserStats）。 */
export interface UserStats {
  /** 员工基本信息。 */
  user: {
    /** 员工标识。 */
    id: string
    /** 员工姓名。 */
    name: string
    /** 员工邮箱。 */
    email: string
  }
  /** 该员工的会话数。 */
  conversationCount: number
  /** 该员工的消息数。 */
  messageCount: number
  /** 该员工的 token 用量。 */
  tokens: number
  /** 该员工回答的平均评分；无评分时缺省或为 null。 */
  averageRating?: number | null
  /** 最近活跃时间，ISO 8601 带时区；无活动时缺省或为 null。 */
  lastActiveAt?: string | null
}

/** 低分回答列表查询参数（契约 GET /admin/low-score-messages）。 */
export interface ListLowScoreParams extends StatsDateRange {
  /** 按处理状态筛选；缺省 pending 待复盘。 */
  status?: LowScoreStatus
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/** 低分回答条目（契约 LowScoreMessage）：问答原文、评分、纠错反馈与复盘状态。 */
export interface LowScoreMessage {
  /** 回答消息标识，标记已复盘时以此定位。 */
  messageId: string
  /** 所属会话标识，可跳转看完整对话。 */
  conversationId: string
  /** 会话标题，展示用。 */
  conversationTitle: string
  /** 提问员工。 */
  user: {
    /** 员工标识。 */
    id: string
    /** 员工姓名。 */
    name: string
  }
  /** 原提问全文。 */
  question: string
  /** 低分回答全文。 */
  answer: string
  /** 评分，0 到 10 分。 */
  score: number
  /** 员工纠错反馈；有则展示，缺省或为 null 表示未填写。 */
  feedback?: string | null
  /** 处理状态：pending 待复盘、handled 已复盘。 */
  status: LowScoreStatus
  /** 处理说明（已复盘时有），如已补充资料、已修正知识库。 */
  handleNote?: string | null
  /** 处理人姓名（已复盘时有）。 */
  handledBy?: string | null
  /** 处理时间（已复盘时有），ISO 8601 带时区。 */
  handledAt?: string | null
  /** 回答时间，ISO 8601 带时区。 */
  createdAt: string
}

/** 审计日志列表查询参数（契约 GET /admin/audit-logs）。 */
export interface ListAuditLogsParams extends StatsDateRange {
  /** 按操作人筛选（员工标识）；缺省看全部操作人。 */
  userId?: string
  /** 按动作编码筛选，如 document.delete、access.approve；缺省看全部动作。 */
  action?: string
  /** 按来源端筛选；缺省看全部来源端。 */
  platform?: AdminPlatform
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/** 审计日志条目（契约 AuditLog）：谁、在哪个端、做了什么，只追加不修改。 */
export interface AuditLog {
  /** 日志唯一标识。 */
  id: string
  /** 操作人；系统自动动作时姓名为「系统」。 */
  actor: {
    /** 操作人标识。 */
    id: string
    /** 操作人姓名。 */
    name: string
  }
  /** 动作编码，如 auth.login、document.delete、access.approve、share.create。 */
  action: string
  /** 操作对象类型，如 document、user、role、share；无对象时缺省或为 null。 */
  targetType?: string | null
  /** 操作对象标识；无对象时缺省或为 null。 */
  targetId?: string | null
  /** 操作对象名称，展示用，如资料名；无对象时缺省或为 null。 */
  targetName?: string | null
  /** 补充说明，如批准有效期、分享可见范围；无补充时缺省或为 null。 */
  detail?: string | null
  /** 来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: AdminPlatform
  /** 操作时间，ISO 8601 带时区。 */
  createdAt: string
}

/**
 * 审计动作筛选下拉的已知动作编码清单：契约示例与管理域常见动作。
 * 服务端将来新增动作时不在此清单内，列表里仍原样展示编码，不报错；
 * 管理员可用日期/操作人/来源端缩小范围。
 */
export const AUDIT_ACTION_OPTIONS: readonly string[] = [
  'auth.login',
  'document.create',
  'document.update',
  'document.delete',
  'document.reprocess',
  'access.approve',
  'access.reject',
  'access.revoke',
  'role.create',
  'role.update',
  'role.delete',
  'user.disable',
  'user.enable',
  'share.create',
  'stats.export',
  'settings.update',
  'low_score.handle',
]

/**
 * 把日期格式化为本地 YYYY-MM-DD（统计日期参数口径，按管理员本地日历日）。
 * @param date 要格式化的日期。
 * @returns 形如 2026-12-28 的日期字符串。
 */
function formatLocalDate(date: Date): string {
  // year/month/day：本地年月日，月与日补零到两位
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

/**
 * 默认统计日期范围：最近 30 天（含今天），与契约 from/to 缺省口径一致，
 * 界面先填好让管理员看清统计区间，而不是靠服务端缺省猜。
 * @param today 基准日（今天），缺省取当前时间；测试可注入固定日期。
 * @returns 起止日期字符串，from 为 29 天前、to 为基准日。
 */
export function defaultStatsDateRange(today: Date = new Date()): Required<StatsDateRange> {
  // end：结束日（基准日本地日期）；start：起始日（往前推 29 天，含两端共 30 天）
  const end = new Date(today.getFullYear(), today.getMonth(), today.getDate())
  const start = new Date(end)
  start.setDate(start.getDate() - 29)
  return { from: formatLocalDate(start), to: formatLocalDate(end) }
}

/**
 * 校验统计日期范围：起止都填时起始不得晚于结束；任一为空视为不限、合法。
 * 日期为 YYYY-MM-DD，字符串比较即日期比较，不需转 Date。
 * @param from 起始日期，空串表示不限。
 * @param to 结束日期，空串表示不限。
 * @returns 合法返回 true；起始晚于结束返回 false，页面应提示且不发请求。
 */
export function isValidDateRange(from: string, to: string): boolean {
  return !from || !to || from <= to
}

/**
 * 组装用量 CSV 导出文件名：带统计区间，管理员下载多个报表时能区分。
 * @param from 起始日期，空串时文件名不带区间。
 * @param to 结束日期，空串时文件名不带区间。
 * @returns 形如 savawork-usage-2026-11-29_2026-12-28.csv 的文件名。
 */
export function statsExportFilename(from: string, to: string): string {
  return from && to ? `savawork-usage-${from}_${to}.csv` : 'savawork-usage.csv'
}

/**
 * 审计动作编码到语言包键的映射：已知编码取当前语言文案，
 * 未收录的编码返回 null，界面原样展示编码（服务端新增动作不丢信息）。
 * @param action 审计动作编码，如 document.delete。
 * @returns 语言包键（如 admin.audit.opDeleteDoc）；未收录返回 null。
 */
export function auditActionLabelKey(action: string): string | null {
  // map：动作编码 → 语言包键，复用既有 op* 文案，新增动作补对应键
  const map: Record<string, string> = {
    'auth.login': 'admin.audit.opLogin',
    'document.create': 'admin.audit.opUpload',
    'document.update': 'admin.audit.opUpdateDoc',
    'document.delete': 'admin.audit.opDeleteDoc',
    'document.reprocess': 'admin.audit.opRetryDoc',
    'access.approve': 'admin.audit.opApprove',
    'access.reject': 'admin.audit.opReject',
    'access.revoke': 'admin.audit.opRevoke',
    'role.create': 'admin.audit.opCreateRole',
    'role.update': 'admin.audit.opRenameRole',
    'role.delete': 'admin.audit.opDeleteRole',
    'user.disable': 'admin.audit.opQuit',
    'user.enable': 'admin.audit.opRehire',
    'share.create': 'admin.audit.opShare',
    'stats.export': 'admin.audit.opExport',
    'settings.update': 'admin.audit.opSettings',
    'low_score.handle': 'admin.audit.opHandleLow',
  }
  return map[action] ?? null
}

/**
 * 把查询参数对象拼成查询串：值为 undefined 或空串的项不传，
 * 避免把「不限」误传成空筛选条件给服务端。
 * @param params 参数名到参数值的映射，数字会被转成字符串。
 * @returns 不带问号的查询串；无有效参数时为空串。
 */
export function buildAdminQuery(
  params: Record<string, string | number | undefined>,
): string {
  // query：逐项加入有效参数的查询串构造器（自动做 URL 编码）
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') query.set(key, String(value))
  }
  return query.toString()
}

/**
 * 拉取用量总览（GET /admin/stats/overview）：总量与按来源端/模型/天拆分。
 * @param range 统计日期范围，缺省服务端取最近 30 天。
 * @returns 用量总览数据。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 网络不可达。
 */
export async function getStatsOverview(range: StatsDateRange = {}): Promise<StatsOverview> {
  // query：日期范围查询串，空值不传
  const query = buildAdminQuery({ from: range.from, to: range.to })
  return apiFetch<StatsOverview>(`/admin/stats/overview${query ? `?${query}` : ''}`)
}

/**
 * 拉取按员工统计（GET /admin/stats/users）：页码分页，可按消息数/用量/评分排序。
 * @param params 日期范围、排序与分页参数，缺省第 1 页 10 条按消息数倒序。
 * @returns 本页员工统计与分页信息（items/total/page/pageSize）。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 网络不可达。
 */
export async function listStatsByUser(
  params: ListStatsByUserParams = {},
): Promise<PageResult<UserStats>> {
  // query：日期、排序与分页查询串，排序缺省不传（服务端默认 messages）
  const query = buildAdminQuery({
    from: params.from,
    to: params.to,
    sort: params.sort,
    page: params.page ?? 1,
    pageSize: params.pageSize ?? 10,
  })
  return apiFetch<PageResult<UserStats>>(`/admin/stats/users?${query}`)
}

/**
 * 导出用量统计 CSV（GET /admin/stats/export?format=csv）：带鉴权下载文件流，
 * 导出动作由服务端记入审计。契约缺省格式为 xlsx，这里显式传 csv，
 * 与管理页「导出 CSV」按钮口径一致。
 * @param range 统计日期范围，缺省服务端取最近 30 天。
 * @returns CSV 文件内容 blob，保存文件名由调用方经 statsExportFilename 决定。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 网络不可达。
 */
export async function exportStatsCsv(range: StatsDateRange = {}): Promise<Blob> {
  // query：日期范围加 format=csv 的查询串
  const query = buildAdminQuery({ from: range.from, to: range.to, format: 'csv' })
  return apiFetchBlob(`/admin/stats/export?${query}`)
}

/**
 * 拉取低分回答列表（GET /admin/low-score-messages）：评分低于企业阈值的回答，
 * 含提问、纠错反馈与处理状态，页码分页。
 * @param params 处理状态、日期范围与分页参数，缺省待复盘第 1 页 10 条。
 * @returns 本页低分回答与分页信息（items/total/page/pageSize）。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 网络不可达。
 */
export async function listLowScoreMessages(
  params: ListLowScoreParams = {},
): Promise<PageResult<LowScoreMessage>> {
  // query：状态、日期与分页查询串
  const query = buildAdminQuery({
    status: params.status ?? 'pending',
    from: params.from,
    to: params.to,
    page: params.page ?? 1,
    pageSize: params.pageSize ?? 10,
  })
  return apiFetch<PageResult<LowScoreMessage>>(`/admin/low-score-messages?${query}`)
}

/**
 * 标记低分回答已复盘（POST /admin/low-score-messages/{messageId}/handle）：
 * 可记处理说明（如已补充资料、已修正知识库），处理留审计。
 * @param messageId 低分回答消息标识。
 * @param note 处理说明，可选，最长 500 字；空串时不传该字段。
 * @returns 处理后的低分回答条目（status 为 handled）。
 * @throws ApiError：401 登录失效、403 非管理员、404 消息不存在、status 0 网络不可达。
 */
export async function handleLowScoreMessage(
  messageId: string,
  note?: string,
): Promise<LowScoreMessage> {
  // trimmed：去掉首尾空白的处理说明，空说明不占请求体字段
  const trimmed = note?.trim()
  return apiFetch<LowScoreMessage>(
    `/admin/low-score-messages/${encodeURIComponent(messageId)}/handle`,
    {
      method: 'POST',
      body: JSON.stringify(trimmed ? { note: trimmed } : {}),
    },
  )
}

/**
 * 拉取操作审计日志（GET /admin/audit-logs）：全企业关键操作记录，
 * 支持按操作人、动作、来源端与时间筛选，页码分页，只读不可删。
 * @param params 筛选与分页参数，缺省全部第 1 页 10 条。
 * @returns 本页审计条目与分页信息（items/total/page/pageSize）。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 网络不可达。
 */
export async function listAuditLogs(
  params: ListAuditLogsParams = {},
): Promise<PageResult<AuditLog>> {
  // query：操作人、动作、来源端、日期与分页查询串，空筛选不传
  const query = buildAdminQuery({
    userId: params.userId,
    action: params.action,
    platform: params.platform,
    from: params.from,
    to: params.to,
    page: params.page ?? 1,
    pageSize: params.pageSize ?? 10,
  })
  return apiFetch<PageResult<AuditLog>>(`/admin/audit-logs?${query}`)
}

/** 应答审计会话条目（契约 AdminConversation）。 */
export interface AdminConversation {
  /** 会话唯一标识。 */
  id: string
  /** 类型：chat 聊天、task 任务。 */
  kind: 'chat' | 'task'
  /** 会话标题。 */
  title: string
  /** 会话归属员工。 */
  owner: {
    /** 员工标识。 */
    id: string
    /** 员工姓名。 */
    name: string
    /** 员工邮箱。 */
    email: string
  }
  /** 是否已被员工逻辑删除。 */
  deleted: boolean
  /** 当前分支未删除消息数。 */
  messageCount: number
  /** 最后消息时间，ISO 8601；无消息时缺省。 */
  lastMessageAt?: string | null
  /** 创建时间，ISO 8601。 */
  createdAt: string
  /** 最近更新时间，ISO 8601。 */
  updatedAt: string
  /** 创建来源端。 */
  createdPlatform: AdminPlatform
}

/** 应答审计消息条目（契约 AdminMessage）。 */
export interface AdminMessage {
  /** 消息唯一标识。 */
  id: string
  /** 所属会话标识。 */
  conversationId: string
  /** 发送方：user 员工、assistant 随应AI。 */
  role: 'user' | 'assistant'
  /** 消息正文。 */
  content: string
  /** 回答状态，仅 assistant 有。 */
  status?: string | null
  /** 员工评分 0–10，未评分时缺省。 */
  rating?: number | null
  /** 员工纠错反馈。 */
  feedback?: string | null
  /** 实际生成模型标识。 */
  modelId?: string | null
  /** 消息时间，ISO 8601。 */
  createdAt: string
}

/** 应答审计会话列表查询参数（契约 GET /admin/conversations）。 */
export interface ListAdminConversationsParams extends StatsDateRange {
  /** 按员工标识筛选。 */
  userId?: string
  /** 关键词，匹配标题、员工姓名或邮箱。 */
  keyword?: string
  /** 按类型筛选。 */
  kind?: 'chat' | 'task'
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/**
 * 应答审计会话列表（管理员）：含已删除会话，分页。
 * @param params 筛选与分页参数。
 * @returns 分页会话条目。
 */
export async function listAdminConversations(
  params: ListAdminConversationsParams = {},
): Promise<PageResult<AdminConversation>> {
  // query：筛选、日期与分页查询串，空筛选不传
  const query = buildAdminQuery({
    userId: params.userId,
    keyword: params.keyword,
    kind: params.kind,
    from: params.from,
    to: params.to,
    page: params.page ?? 1,
    pageSize: params.pageSize ?? 10,
  })
  return apiFetch<PageResult<AdminConversation>>(`/admin/conversations?${query}`)
}

/**
 * 应答审计会话详情（管理员）：查看动作服务端记审计。
 * @param conversationId 会话标识。
 * @returns 会话与消息列表。
 */
export async function getAdminConversation(
  conversationId: string,
): Promise<{ conversation: AdminConversation; items: AdminMessage[] }> {
  return apiFetch(`/admin/conversations/${encodeURIComponent(conversationId)}`)
}
