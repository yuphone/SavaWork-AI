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
  'admin.stats_export',
  'admin.low_score_handle',
  'admin.conversation_view',
  'auth.setup_admin',
  'auth.register',
  'auth.login',
  'auth.refresh_reuse_detected',
  'auth.logout',
  'auth.reset_password',
  'auth.change_password',
  'auth.update_avatar',
  'auth.remove_device',
  'auth.delete_me',
  'permissions.role_create',
  'permissions.role_update',
  'permissions.role_delete',
  'permissions.role_members_set',
  'permissions.user_create',
  'permissions.user_update',
  'permissions.user_disable',
  'permissions.user_enable',
  'permissions.request_create',
  'permissions.request_approve',
  'permissions.request_reject',
  'permissions.grant_revoke',
  'knowledge.document_upload',
  'knowledge.document_upload_rejected',
  'knowledge.document_update',
  'knowledge.document_visibility_update',
  'knowledge.document_delete',
  'knowledge.document_version_update',
  'knowledge.document_reprocess',
  'knowledge.document_download',
  'knowledge.document_restore',
  'knowledge.document_purge',
  'knowledge.parse_started',
  'knowledge.parse_retry_scheduled',
  'knowledge.parse_failed',
  'knowledge.parse_succeeded',
  'knowledge.parse_discarded',
  'knowledge.parse_mismatch',
  'models.company_create',
  'models.company_update',
  'models.company_delete',
  'models.company_set_default',
  'models.personal_create',
  'models.personal_update',
  'models.personal_delete',
  'models.memory_update',
  'models.personal_settings_update',
  'models.settings_update',
  'chat.access_denied',
  'chat.conversation_delete',
  'chat.attachment_upload',
  'chat.attachment_reference',
  'chat.model_unavailable',
  'chat.route_unavailable',
  'chat.generation_stop_request',
  'chat.generation_stop',
  'chat.generation_failed',
  'chat.generation_recovered',
  'chat.message_regenerate',
  'chat.message_edit',
  'chat.message_low_score',
  'chat.tool_confirmation_decided',
  'chat.local_confirmation_decided',
  'chat.share_create',
  'chat.share_revoke',
  'chat.share_view',
  'chat.share_view_denied',
  'chat.conversation_export',
  'plugins.admin_create',
  'plugins.personal_create',
  'plugins.add',
  'plugins.remove',
  'plugins.enable',
  'plugins.disable',
  'plugins.admin_update',
  'plugins.personal_update',
  'plugins.admin_delete',
  'plugins.personal_delete',
  'plugins.admin_disable_personal',
  'plugins.admin_enable_personal',
  'plugins.oauth_start',
  'plugins.oauth_authorized',
  'plugins.oauth_failed',
  'plugins.oauth_disconnect',
  'plugins.refresh_tools',
  'plugins.tool_confirmation_created',
  'plugins.tool_confirmation_approved',
  'plugins.tool_confirmation_rejected',
  'plugins.skill_run',
  'plugins.skill_run_confirmation_created',
  'automation.create',
  'automation.update',
  'automation.delete',
  'automation.enable',
  'automation.pause',
  'automation.run_now',
  'automation.run_success',
  'automation.run_failed',
  'automation.auto_pause',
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
    'admin.stats_export': 'admin.audit.op_admin_stats_export',
    'admin.low_score_handle': 'admin.audit.op_admin_low_score_handle',
    'admin.conversation_view': 'admin.audit.op_admin_conversation_view',
    'auth.setup_admin': 'admin.audit.op_auth_setup_admin',
    'auth.register': 'admin.audit.op_auth_register',
    'auth.login': 'admin.audit.op_auth_login',
    'auth.refresh_reuse_detected': 'admin.audit.op_auth_refresh_reuse_detected',
    'auth.logout': 'admin.audit.op_auth_logout',
    'auth.reset_password': 'admin.audit.op_auth_reset_password',
    'auth.change_password': 'admin.audit.op_auth_change_password',
    'auth.update_avatar': 'admin.audit.op_auth_update_avatar',
    'auth.remove_device': 'admin.audit.op_auth_remove_device',
    'auth.delete_me': 'admin.audit.op_auth_delete_me',
    'permissions.role_create': 'admin.audit.op_permissions_role_create',
    'permissions.role_update': 'admin.audit.op_permissions_role_update',
    'permissions.role_delete': 'admin.audit.op_permissions_role_delete',
    'permissions.role_members_set': 'admin.audit.op_permissions_role_members_set',
    'permissions.user_create': 'admin.audit.op_permissions_user_create',
    'permissions.user_update': 'admin.audit.op_permissions_user_update',
    'permissions.user_disable': 'admin.audit.op_permissions_user_disable',
    'permissions.user_enable': 'admin.audit.op_permissions_user_enable',
    'permissions.request_create': 'admin.audit.op_permissions_request_create',
    'permissions.request_approve': 'admin.audit.op_permissions_request_approve',
    'permissions.request_reject': 'admin.audit.op_permissions_request_reject',
    'permissions.grant_revoke': 'admin.audit.op_permissions_grant_revoke',
    'knowledge.document_upload': 'admin.audit.op_knowledge_document_upload',
    'knowledge.document_upload_rejected': 'admin.audit.op_knowledge_document_upload_rejected',
    'knowledge.document_update': 'admin.audit.op_knowledge_document_update',
    'knowledge.document_visibility_update': 'admin.audit.op_knowledge_document_visibility_update',
    'knowledge.document_delete': 'admin.audit.op_knowledge_document_delete',
    'knowledge.document_version_update': 'admin.audit.op_knowledge_document_version_update',
    'knowledge.document_reprocess': 'admin.audit.op_knowledge_document_reprocess',
    'knowledge.document_download': 'admin.audit.op_knowledge_document_download',
    'knowledge.document_restore': 'admin.audit.op_knowledge_document_restore',
    'knowledge.document_purge': 'admin.audit.op_knowledge_document_purge',
    'knowledge.parse_started': 'admin.audit.op_knowledge_parse_started',
    'knowledge.parse_retry_scheduled': 'admin.audit.op_knowledge_parse_retry_scheduled',
    'knowledge.parse_failed': 'admin.audit.op_knowledge_parse_failed',
    'knowledge.parse_succeeded': 'admin.audit.op_knowledge_parse_succeeded',
    'knowledge.parse_discarded': 'admin.audit.op_knowledge_parse_discarded',
    'knowledge.parse_mismatch': 'admin.audit.op_knowledge_parse_mismatch',
    'models.company_create': 'admin.audit.op_models_company_create',
    'models.company_update': 'admin.audit.op_models_company_update',
    'models.company_delete': 'admin.audit.op_models_company_delete',
    'models.company_set_default': 'admin.audit.op_models_company_set_default',
    'models.personal_create': 'admin.audit.op_models_personal_create',
    'models.personal_update': 'admin.audit.op_models_personal_update',
    'models.personal_delete': 'admin.audit.op_models_personal_delete',
    'models.memory_update': 'admin.audit.op_models_memory_update',
    'models.personal_settings_update': 'admin.audit.op_models_personal_settings_update',
    'models.settings_update': 'admin.audit.op_models_settings_update',
    'chat.access_denied': 'admin.audit.op_chat_access_denied',
    'chat.conversation_delete': 'admin.audit.op_chat_conversation_delete',
    'chat.attachment_upload': 'admin.audit.op_chat_attachment_upload',
    'chat.attachment_reference': 'admin.audit.op_chat_attachment_reference',
    'chat.model_unavailable': 'admin.audit.op_chat_model_unavailable',
    'chat.route_unavailable': 'admin.audit.op_chat_route_unavailable',
    'chat.generation_stop_request': 'admin.audit.op_chat_generation_stop_request',
    'chat.generation_stop': 'admin.audit.op_chat_generation_stop',
    'chat.generation_failed': 'admin.audit.op_chat_generation_failed',
    'chat.generation_recovered': 'admin.audit.op_chat_generation_recovered',
    'chat.message_regenerate': 'admin.audit.op_chat_message_regenerate',
    'chat.message_edit': 'admin.audit.op_chat_message_edit',
    'chat.message_low_score': 'admin.audit.op_chat_message_low_score',
    'chat.tool_confirmation_decided': 'admin.audit.op_chat_tool_confirmation_decided',
    'chat.local_confirmation_decided': 'admin.audit.op_chat_local_confirmation_decided',
    'chat.share_create': 'admin.audit.op_chat_share_create',
    'chat.share_revoke': 'admin.audit.op_chat_share_revoke',
    'chat.share_view': 'admin.audit.op_chat_share_view',
    'chat.share_view_denied': 'admin.audit.op_chat_share_view_denied',
    'chat.conversation_export': 'admin.audit.op_chat_conversation_export',
    'plugins.admin_create': 'admin.audit.op_plugins_admin_create',
    'plugins.personal_create': 'admin.audit.op_plugins_personal_create',
    'plugins.add': 'admin.audit.op_plugins_add',
    'plugins.remove': 'admin.audit.op_plugins_remove',
    'plugins.enable': 'admin.audit.op_plugins_enable',
    'plugins.disable': 'admin.audit.op_plugins_disable',
    'plugins.admin_update': 'admin.audit.op_plugins_admin_update',
    'plugins.personal_update': 'admin.audit.op_plugins_personal_update',
    'plugins.admin_delete': 'admin.audit.op_plugins_admin_delete',
    'plugins.personal_delete': 'admin.audit.op_plugins_personal_delete',
    'plugins.admin_disable_personal': 'admin.audit.op_plugins_admin_disable_personal',
    'plugins.admin_enable_personal': 'admin.audit.op_plugins_admin_enable_personal',
    'plugins.oauth_start': 'admin.audit.op_plugins_oauth_start',
    'plugins.oauth_authorized': 'admin.audit.op_plugins_oauth_authorized',
    'plugins.oauth_failed': 'admin.audit.op_plugins_oauth_failed',
    'plugins.oauth_disconnect': 'admin.audit.op_plugins_oauth_disconnect',
    'plugins.refresh_tools': 'admin.audit.op_plugins_refresh_tools',
    'plugins.tool_confirmation_created': 'admin.audit.op_plugins_tool_confirmation_created',
    'plugins.tool_confirmation_approved': 'admin.audit.op_plugins_tool_confirmation_approved',
    'plugins.tool_confirmation_rejected': 'admin.audit.op_plugins_tool_confirmation_rejected',
    'plugins.skill_run': 'admin.audit.op_plugins_skill_run',
    'plugins.skill_run_confirmation_created': 'admin.audit.op_plugins_skill_run_confirmation_created',
    'automation.create': 'admin.audit.op_automation_create',
    'automation.update': 'admin.audit.op_automation_update',
    'automation.delete': 'admin.audit.op_automation_delete',
    'automation.enable': 'admin.audit.op_automation_enable',
    'automation.pause': 'admin.audit.op_automation_pause',
    'automation.run_now': 'admin.audit.op_automation_run_now',
    'automation.run_success': 'admin.audit.op_automation_run_success',
    'automation.run_failed': 'admin.audit.op_automation_run_failed',
    'automation.auto_pause': 'admin.audit.op_automation_auto_pause',
    // 历史编码别名：旧记录仍可显示中文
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

/* ---------- 操作日志对象字段人话格式化 ---------- */
// 背景：服务端 detail 是 key=value 拼串（如 scope=summary、tier=basic；pageCount=16），
// targetType/targetId 是英文类型加不透明标识，普通管理员看不懂。以下纯函数把对象字段
// 翻译成普通人可读文案：隐藏全部标识与版本号，枚举值转中文/英文说法，数值带单位；
// 原始值由 auditTargetRawText 保留，页面放 title 悬停查看，不丢审计定位信息。

/** 审计对象格式化所需的最小字段集（AuditLog 的子集，便于单测构造）。 */
export interface AuditTargetFields {
  /** 动作编码，如 knowledge.parse_succeeded；用于区分同键不同义与无名称兜底。 */
  action: string
  /** 操作对象类型，如 document、user、conversation；无对象时缺省或为 null。 */
  targetType?: string | null
  /** 操作对象标识（不透明）；人话文案不展示，仅原始值悬停保留。 */
  targetId?: string | null
  /** 操作对象名称，如资料名、会话标题；无名称时缺省或为 null。 */
  targetName?: string | null
  /** 补充说明拼串，key=value 以中文分号连接；无补充时缺省或为 null。 */
  detail?: string | null
}

/**
 * 对象类型的人话名称表：键为服务端 targetType 取值（共 19 种），
 * 值为中文与英文说法；无对象名称时作对象列的兜底主语，不拼标识。
 */
const AUDIT_TARGET_TYPE_LABELS: Record<string, { zh: string; en: string }> = {
  user: { zh: '员工账号', en: 'Employee account' },
  device: { zh: '登录设备', en: 'Signed-in device' },
  file: { zh: '文件', en: 'File' },
  conversation: { zh: '对话', en: 'Conversation' },
  message: { zh: '对话消息', en: 'Message' },
  attachment: { zh: '聊天附件', en: 'Chat attachment' },
  conversation_share: { zh: '分享链接', en: 'Share link' },
  automation: { zh: '定时任务', en: 'Scheduled task' },
  automation_run: { zh: '定时任务执行记录', en: 'Scheduled task run' },
  document: { zh: '资料', en: 'Document' },
  model: { zh: '模型配置', en: 'Model configuration' },
  memory: { zh: '个人记忆', en: 'Personal memory' },
  user_settings: { zh: '个人设置', en: 'Personal settings' },
  enterprise_settings: { zh: '企业设置', en: 'Company settings' },
  role: { zh: '角色', en: 'Role' },
  access_request: { zh: '权限申请', en: 'Access request' },
  access_grant: { zh: '个人授权', en: 'Personal access grant' },
  plugin: { zh: '插件/技能', en: 'Plugin/skill' },
  stats: { zh: '用量统计', en: 'Usage statistics' },
}

/**
 * detail 枚举值的人话说法表：外层键为 detail 键名，内层键为枚举原值，
 * 值为中文与英文说法；未收录的枚举值原样展示（自由文本如分类、原因照常显示）。
 */
const AUDIT_DETAIL_ENUM_LABELS: Record<string, Record<string, { zh: string; en: string }>> = {
  // scope：资料重新处理范围
  scope: {
    parse: { zh: '只重新解析', en: 'Re-parse only' },
    summary: { zh: '只补摘要', en: 'Summaries only' },
    both: { zh: '重新解析并补摘要', en: 'Re-parse and summaries' },
  },
  // tier：解析档位
  tier: {
    flash: { zh: '快速档', en: 'Fast tier' },
    basic: { zh: '基础档', en: 'Basic tier' },
    standard: { zh: '标准档', en: 'Standard tier' },
  },
  // kind：会话类型（chat/task）或插件来源（market/personal），取值不重叠可共表
  kind: {
    chat: { zh: '普通对话', en: 'Chat' },
    task: { zh: '任务对话', en: 'Task conversation' },
    market: { zh: '市场插件', en: 'Marketplace plugin' },
    personal: { zh: '个人插件', en: 'Personal plugin' },
  },
  // category：附件类别枚举；资料分类是自由文本，未收录时原样显示
  category: {
    executable: { zh: '可执行文件', en: 'Executable file' },
    image: { zh: '图片', en: 'Image' },
    office: { zh: 'Office 文档', en: 'Office document' },
    pdf: { zh: 'PDF', en: 'PDF' },
    code: { zh: '代码文件', en: 'Code file' },
    text: { zh: '文本文件', en: 'Text file' },
    other: { zh: '其他文件', en: 'Other file' },
  },
  // parseStatus：附件解析状态
  parseStatus: {
    ready: { zh: '已解析', en: 'Parsed' },
    pending_parse: { zh: '待解析', en: 'Awaiting parsing' },
    not_parsed: { zh: '未解析', en: 'Not parsed' },
    failed: { zh: '解析失败', en: 'Parsing failed' },
  },
  // visibility：分享可见范围
  visibility: {
    internal: { zh: '企业内部可见', en: 'Visible inside the company' },
    public: { zh: '公开链接', en: 'Public link' },
  },
  // mode：资料彻底删除方式
  mode: {
    manual: { zh: '手动彻底删除', en: 'Permanently deleted manually' },
    auto: { zh: '到期自动彻底删除', en: 'Permanently deleted after expiry' },
  },
  // modelType：模型类型
  modelType: {
    chat: { zh: '对话模型', en: 'Chat model' },
    embedding: { zh: '向量模型', en: 'Embedding model' },
    reranker: { zh: '重排序模型', en: 'Reranker model' },
    asr: { zh: '语音识别模型', en: 'Speech recognition model' },
  },
  // type：插件类型
  type: {
    mcp: { zh: 'MCP 连接器', en: 'MCP connector' },
    skill: { zh: '技能', en: 'Skill' },
  },
  // role：员工角色
  role: {
    admin: { zh: '管理员', en: 'Admin' },
    employee: { zh: '普通员工', en: 'Employee' },
  },
  // source：定时任务创建来源
  source: {
    api: { zh: '手动创建', en: 'Created manually' },
    chat: { zh: '聊天创建', en: 'Created from chat' },
  },
  // route：聊天路线
  route: {
    general: { zh: '普通聊天', en: 'General chat' },
    attachment: { zh: '附件分析', en: 'Attachment analysis' },
    knowledge: { zh: '企业知识库', en: 'Company knowledge base' },
    web: { zh: '联网搜索', en: 'Web search' },
    tool: { zh: '任务工具', en: 'Task tools' },
  },
  // availability：路线可用状态
  availability: {
    available: { zh: '可用', en: 'Available' },
    partially_available: { zh: '部分可用', en: 'Partially available' },
    not_available: { zh: '不可用', en: 'Unavailable' },
    needs_confirmation: { zh: '需要确认', en: 'Needs confirmation' },
  },
  // failureCode：资料解析失败代码
  failureCode: {
    FILE_CORRUPTED: { zh: '文件损坏', en: 'File corrupted' },
    FILE_ENCRYPTED: { zh: '文件加密打不开', en: 'File is encrypted' },
    FORMAT_UNSUPPORTED: { zh: '文件格式不支持', en: 'Unsupported file format' },
    FILE_TOO_LARGE: { zh: '文件过大', en: 'File too large' },
    PAGE_LIMIT_EXCEEDED: { zh: '页数超过上限', en: 'Page limit exceeded' },
    PARSE_TIMEOUT: { zh: '解析超时', en: 'Parsing timed out' },
    PARSE_SERVICE_UNAVAILABLE: { zh: '解析服务不可用', en: 'Parsing service unavailable' },
    DOWNLOAD_FAILED: { zh: '文件下载失败', en: 'File download failed' },
    RESOURCE_EXHAUSTED: { zh: '解析资源不足', en: 'Insufficient parsing resources' },
    UNKNOWN_INTERNAL: { zh: '解析服务内部错误', en: 'Internal parsing error' },
  },
  // errorCode：回答生成失败代码
  errorCode: {
    GENERATION_INTERRUPTED: { zh: '生成被中断', en: 'Generation interrupted' },
    GENERATION_FAILED: { zh: '生成失败', en: 'Generation failed' },
    MODEL_UNAVAILABLE: { zh: '模型不可用', en: 'Model unavailable' },
    MODEL_AUTH_FAILED: { zh: '模型密钥验证失败', en: 'Model credential rejected' },
    MODEL_CONNECTION_FAILED: { zh: '连不上模型服务', en: 'Cannot reach model service' },
    MODEL_EMPTY_RESPONSE: { zh: '模型没有返回内容', en: 'Model returned nothing' },
    MODEL_RATE_LIMITED: { zh: '模型调用太频繁被限流', en: 'Model rate limited' },
    MODEL_SERVICE_ERROR: { zh: '模型服务出错', en: 'Model service error' },
    MODEL_TIMEOUT: { zh: '模型响应超时', en: 'Model timed out' },
  },
  // reason：枚举型原因；自由文本原因（驳回理由、校验消息等）未收录时原样显示
  reason: {
    owner_disabled: { zh: '归属员工已停用', en: 'Owner account disabled' },
    not_owner: { zh: '不是本人操作被拒绝', en: 'Rejected: not the owner' },
    revoked: { zh: '分享已被撤销', en: 'Share revoked' },
    expired: { zh: '分享已过期', en: 'Share expired' },
    login_required: { zh: '需要登录才能查看', en: 'Sign-in required' },
    OAUTH_CONNECTION_FAILED: { zh: '第三方授权连接失败', en: 'Third-party authorization failed' },
    OAUTH_EXPIRED: { zh: '第三方授权已过期', en: 'Third-party authorization expired' },
    OAUTH_TIMEOUT: { zh: '第三方授权超时', en: 'Third-party authorization timed out' },
    OAUTH_TOKEN_FAILED: { zh: '第三方授权凭据获取失败', en: 'Third-party credential failed' },
  },
}

/**
 * detail 布尔值的人话说法表：键为 detail 键名，值为 true/false 两种说法；
 * 说法为空串表示该状态不值得展示（如未隔离），格式化时跳过。
 */
const AUDIT_DETAIL_BOOLEAN_LABELS: Record<
  string,
  { true: { zh: string; en: string }; false: { zh: string; en: string } }
> = {
  anonymous: {
    true: { zh: '匿名查看', en: 'Viewed anonymously' },
    false: { zh: '登录后查看', en: 'Viewed after sign-in' },
  },
  approved: {
    true: { zh: '已批准执行', en: 'Approved' },
    false: { zh: '已拒绝执行', en: 'Rejected' },
  },
  companyDesignated: {
    true: { zh: '公司指定模型', en: 'Company-designated model' },
    false: { zh: '非公司指定模型', en: 'Not company-designated' },
  },
  isDefault: {
    true: { zh: '设为默认', en: 'Set as default' },
    false: { zh: '非默认', en: 'Not default' },
  },
  ok: {
    true: { zh: '运行成功', en: 'Ran successfully' },
    false: { zh: '运行失败', en: 'Run failed' },
  },
  quarantined: {
    true: { zh: '隔离存放', en: 'Quarantined' },
    false: { zh: '', en: '' },
  },
  smartSearch: {
    true: { zh: '联网搜索开', en: 'Web search on' },
    false: { zh: '联网搜索关', en: 'Web search off' },
  },
}

/**
 * detail 中不展示的键集合：全部不透明标识（各 *Id）、资料与解析器版本号、
 * 与对象名重复的名称键、已由对象类型表达的 targetType；原始值仍在悬停里保留。
 */
const AUDIT_DETAIL_HIDDEN_KEYS: ReadonlySet<string> = new Set([
  'id',
  'conversationId',
  'automationId',
  'documentId',
  'modelId',
  'ownerUserId',
  'userId',
  'grantId',
  'taskId',
  'callId',
  'runId',
  'confirmationId',
  'originalMessageId',
  'payloadDocumentId',
  'version',
  'payloadVersion',
  'mineruVersion',
  'targetType',
  'name',
  'targetName',
  'conversationTitle',
])

/**
 * 把字节数格式化成人话大小（B/KB/MB/GB，保留一位小数去掉尾随 .0）。
 * @param bytes 字节数字符串（detail 原值）。
 * @returns 如「1.7 MB」；非数字时原样返回。
 */
function formatAuditBytes(bytes: string): string {
  // value：解析后的字节数；units：逐级换算单位；size：换算中的当前数值
  const value = Number(bytes)
  if (!Number.isFinite(value)) return bytes
  const units = ['B', 'KB', 'MB', 'GB']
  let size = value
  let unitIndex = 0
  while (size >= 1024 && unitIndex < units.length - 1) {
    size /= 1024
    unitIndex += 1
  }
  // text：一位小数文本，去掉无意义的 .0
  const text = size.toFixed(1).replace(/\.0$/, '')
  return `${text} ${units[unitIndex]}`
}

/**
 * 把毫秒耗时格式化成人话时长（秒/分钟，分钟带余秒）。
 * @param durationMs 毫秒数字符串（detail 原值）。
 * @param zh 是否中文界面。
 * @returns 如「耗时 30 秒」「耗时 3 分 29 秒」；非数字时原样返回。
 */
function formatAuditDuration(durationMs: string, zh: boolean): string {
  // ms：解析后的毫秒数；totalSeconds：四舍五入后的总秒数
  const ms = Number(durationMs)
  if (!Number.isFinite(ms)) return durationMs
  const totalSeconds = Math.round(ms / 1000)
  if (totalSeconds < 60) return zh ? `耗时 ${totalSeconds} 秒` : `Took ${totalSeconds}s`
  // minutes：整分钟数；seconds：余下的秒数，为 0 时不展示
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  if (zh) return seconds ? `耗时 ${minutes} 分 ${seconds} 秒` : `耗时 ${minutes} 分钟`
  return seconds ? `Took ${minutes}m ${seconds}s` : `Took ${minutes}m`
}

/**
 * 把 ISO 时间格式化成「YYYY-MM-DD HH:mm」人话时间（本地时区）。
 * @param iso ISO 8601 时间字符串（detail 原值）。
 * @returns 格式化时间；解析失败时原样返回。
 */
function formatAuditDateTime(iso: string): string {
  // date：解析后的时间对象；pad：两位数补零小工具
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  const pad = (n: number): string => String(n).padStart(2, '0')
  return (
    `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ` +
    `${pad(date.getHours())}:${pad(date.getMinutes())}`
  )
}

/**
 * 把单个 detail 键值翻译成人话片段；组合键（摘要完成/总数、统计起止日期）
 * 由调用方先行合并，这里只处理单键。
 * @param key detail 键名，如 scope、pageCount、ownerName。
 * @param value detail 原值字符串。
 * @param zh 是否中文界面。
 * @returns 人话片段；空串表示不展示（如未隔离、空标题）。
 */
function formatAuditDetailEntry(key: string, value: string, zh: boolean): string {
  // pick：按界面语言取说法的小工具，中文取 zh、英文取 en
  const pick = (label: { zh: string; en: string }): string => (zh ? label.zh : label.en)
  // 枚举类：查枚举说法表，未收录（自由文本）原样显示值
  const enumLabel = AUDIT_DETAIL_ENUM_LABELS[key]?.[value]
  if (enumLabel) {
    // 带标签的枚举补前缀说明，无歧义的（范围/档位/方式等）直接说结果
    if (key === 'route') return zh ? `路线：${pick(enumLabel)}` : `Route: ${pick(enumLabel)}`
    if (key === 'availability')
      return zh ? `可用状态：${pick(enumLabel)}` : `Availability: ${pick(enumLabel)}`
    if (key === 'failureCode' || key === 'errorCode')
      return zh ? `失败原因：${pick(enumLabel)}` : `Failure: ${pick(enumLabel)}`
    if (key === 'reason') return zh ? `原因：${pick(enumLabel)}` : `Reason: ${pick(enumLabel)}`
    if (key === 'role') return zh ? `角色：${pick(enumLabel)}` : `Role: ${pick(enumLabel)}`
    if (key === 'source') return zh ? `来源：${pick(enumLabel)}` : `Source: ${pick(enumLabel)}`
    if (key === 'parseStatus')
      return zh ? `解析状态：${pick(enumLabel)}` : `Parsing: ${pick(enumLabel)}`
    if (key === 'category') return zh ? `分类：${pick(enumLabel)}` : `Category: ${pick(enumLabel)}`
    return pick(enumLabel)
  }
  // 布尔类：查布尔说法表，说法为空串时跳过展示
  const booleanLabel = AUDIT_DETAIL_BOOLEAN_LABELS[key]
  if (booleanLabel && (value === 'true' || value === 'false')) {
    return pick(booleanLabel[value])
  }
  // 数值与文本类：逐键带单位或标签，未知键原样兜底不丢信息
  switch (key) {
    case 'ownerName':
      return zh ? `所属员工：${value}` : `Owner: ${value}`
    case 'email':
      return zh ? `邮箱：${value}` : `Email: ${value}`
    case 'filename':
      return value ? (zh ? `文件：${value}` : `File: ${value}`) : ''
    case 'toolName':
      return zh ? `工具：${value}` : `Tool: ${value}`
    case 'schedule':
      return zh ? `排期：${value}` : `Schedule: ${value}`
    case 'tierReason':
      return zh ? `选档原因：${value}` : `Tier reason: ${value}`
    case 'failureReason':
      return zh ? `失败原因：${value}` : `Failure: ${value}`
    case 'reason':
      return zh ? `原因：${value}` : `Reason: ${value}`
    case 'description':
      return zh ? `说明：${value}` : `Description: ${value}`
    case 'category':
      return zh ? `分类：${value}` : `Category: ${value}`
    case 'format':
      return zh ? `格式：${value.toUpperCase()}` : `Format: ${value.toUpperCase()}`
    case 'rowCount':
      return zh ? `导出 ${value} 行` : `${value} rows exported`
    case 'score':
      return zh ? `评分 ${value} 分` : `Score ${value}`
    case 'threshold':
      return zh ? `低分阈值 ${value} 分` : `Low-score threshold ${value}`
    case 'messageCount':
      return zh ? `消息 ${value} 条` : `${value} messages`
    case 'viewCount':
      return zh ? `查看 ${value} 次` : `${value} views`
    case 'count':
      return zh ? `附件 ${value} 个` : `${value} attachments`
    case 'size':
      return zh ? `文件大小 ${formatAuditBytes(value)}` : `Size ${formatAuditBytes(value)}`
    case 'releasedBytes':
      return zh ? `释放空间 ${formatAuditBytes(value)}` : `Freed ${formatAuditBytes(value)}`
    case 'pageCount':
      return zh ? `${value} 页` : `${value} pages`
    case 'elementCount':
      return zh ? `${value} 个元素` : `${value} elements`
    case 'durationMs':
      return formatAuditDuration(value, zh)
    case 'attemptCount':
    case 'attempts':
      return zh ? `第 ${value} 次尝试` : `Attempt ${value}`
    case 'memberCount':
      return zh ? `成员 ${value} 人` : `${value} members`
    case 'fileCount':
      return zh ? `文件 ${value} 个` : `${value} files`
    case 'artifactCount':
      return zh ? `产物 ${value} 个` : `${value} artifacts`
    case 'expiresInDays':
    case 'validDays':
      return zh ? `有效期 ${value} 天` : `Valid for ${value} days`
    case 'deletedAt':
      return zh
        ? `删除时间：${formatAuditDateTime(value)}`
        : `Deleted at: ${formatAuditDateTime(value)}`
    case 'nextRetryAt':
      return zh
        ? `下次重试：${formatAuditDateTime(value)}`
        : `Next retry: ${formatAuditDateTime(value)}`
    case 'from':
      return zh ? `统计起始：${value}` : `From: ${value}`
    case 'to':
      return zh ? `统计结束：${value}` : `To: ${value}`
    default:
      // 未知键（历史数据或服务端新增）：原样保留 key=value，不编造说法
      return `${key}=${value}`
  }
}

/**
 * 把操作日志对象字段格式化成普通人可读文案。
 * 规则：对象名优先作主语（无名时用对象类型人话，解析类动作用「资料解析」），
 * detail 逐键翻译后以逗号连接；标识与版本号不展示；都没有时显示「—」。
 * @param log 审计条目的对象相关字段。
 * @param locale 界面语言标识，如 zh-CN、en-US；非中文按英文。
 * @returns 人话文案，如「资料解析：基础档，16 页，耗时 30 秒，820 个元素，摘要 0/106」。
 */
export function formatAuditTarget(log: AuditTargetFields, locale: string): string {
  // zh：是否中文界面；separator：detail 片段连接符；colon：主语与详情连接符
  const zh = locale.toLowerCase().startsWith('zh')
  const separator = zh ? '，' : ', '
  const colon = zh ? '：' : ': '
  // entries：detail 解析出的键值对（保序）；自由文本值含分号时无等号片段并回上一值
  const entries: Array<{ key: string; value: string }> = []
  for (const segment of (log.detail ?? '').split(/[；;]/)) {
    // trimmed：去空白后的片段；eqIndex：首个等号位置，无等号为自由文本续段
    const trimmed = segment.trim()
    if (!trimmed) continue
    const eqIndex = trimmed.indexOf('=')
    if (eqIndex <= 0) {
      // 续段并回上一键值（如选档原因原文含分号）；无上一键时作无键文本保留
      if (entries.length) entries[entries.length - 1].value += `；${trimmed}`
      else entries.push({ key: '', value: trimmed })
      continue
    }
    entries.push({ key: trimmed.slice(0, eqIndex).trim(), value: trimmed.slice(eqIndex + 1).trim() })
  }
  // byKey：键到值的索引，供组合键（摘要完成/总数、统计起止）合并展示
  const byKey = new Map(entries.map((entry) => [entry.key, entry.value]))
  // parts：翻译后的人话片段；consumed：已被组合展示消费、不再单独展示的键
  const parts: string[] = []
  const consumed = new Set<string>()
  for (const entry of entries) {
    if (consumed.has(entry.key)) continue
    // 摘要进度组合：summaryDoneCount + summaryTotalCount 合并为「摘要 完成/总数」
    if (entry.key === 'summaryDoneCount' && byKey.has('summaryTotalCount')) {
      parts.push(
        zh
          ? `摘要 ${entry.value}/${byKey.get('summaryTotalCount')}`
          : `Summaries ${entry.value}/${byKey.get('summaryTotalCount')}`,
      )
      consumed.add('summaryTotalCount')
      continue
    }
    if (entry.key === 'summaryTotalCount' && byKey.has('summaryDoneCount')) continue
    // 统计范围组合：from + to 合并为「统计范围：起 至 止」
    if (entry.key === 'from' && byKey.has('to')) {
      parts.push(
        zh ? `统计范围：${entry.value} 至 ${byKey.get('to')}` : `Range: ${entry.value} to ${byKey.get('to')}`,
      )
      consumed.add('to')
      continue
    }
    if (entry.key === 'to' && byKey.has('from')) continue
    // 隐藏键与空值不展示；无键自由文本原样展示
    if (!entry.key) {
      parts.push(entry.value)
      continue
    }
    if (AUDIT_DETAIL_HIDDEN_KEYS.has(entry.key) || entry.key.endsWith('Id')) continue
    if (!entry.value) continue
    // text：本键翻译后的人话片段，空串表示不展示
    const text = formatAuditDetailEntry(entry.key, entry.value, zh)
    if (text) parts.push(text)
  }
  // head：对象主语——对象名优先；解析类动作无名时用「资料解析」；
  // 其余无名时用对象类型人话；都无则为空
  let head = (log.targetName ?? '').trim()
  if (!head && log.action.startsWith('knowledge.parse_')) {
    head = zh ? '资料解析' : 'Document parsing'
  }
  if (!head && log.targetType) {
    // typeLabel：对象类型人话名称，未收录类型原样兜底
    const typeLabel = AUDIT_TARGET_TYPE_LABELS[log.targetType]
    head = typeLabel ? (zh ? typeLabel.zh : typeLabel.en) : log.targetType
  }
  if (head && parts.length) return `${head}${colon}${parts.join(separator)}`
  if (head) return head
  if (parts.length) return parts.join(separator)
  return '—'
}

/**
 * 操作日志对象字段的原始值文本：对象名、类型加标识、detail 原拼串，
 * 页面放 title 悬停保留审计定位信息（人话文案隐藏的标识在此可查）。
 * @param log 审计条目的对象相关字段。
 * @returns 原始值文本；全空时返回空串（不挂悬停）。
 */
export function auditTargetRawText(log: AuditTargetFields): string {
  // parts：原始片段——对象名、类型与标识、detail 原文，非空才拼
  const parts = [
    (log.targetName ?? '').trim(),
    log.targetType ? `${log.targetType} ${log.targetId ?? ''}`.trim() : '',
    (log.detail ?? '').trim(),
  ].filter(Boolean)
  return parts.join(' · ')
}
