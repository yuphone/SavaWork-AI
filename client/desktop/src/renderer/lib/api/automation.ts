/**
 * 自动化域 API 封装：定时任务列表、新建、修改、启停、删除、
 * 立即执行与执行记录。
 *
 * 接口与字段按契约 docs/api/paths/automation.yaml（7 个接口），
 * 统一经 apiFetch 发出（自动带 access 令牌与 X-Client-Platform
 * 来源端标记）。页面只调这里的函数，不各自拼路径；出错抛
 * ApiError，页面按状态码准确提示（见 permissions 的
 * apiErrorMessage，立即执行撞上正在执行的 409 单独提示）。
 *
 * 排期口径：frequency 为 interval 时每 intervalMinutes 分钟执行
 * 一次；daily 每天、weekdays 工作日（周一至周五）、weekly 每周
 * 指定 weekdays（1 周一到 7 周日，可多选）、monthly 每月
 * dayOfMonth 号，均在 time 时刻执行。interval 时仍带上 time
 * （表单保留的时刻值），契约允许带、服务端归一化时忽略清空，
 * 只按 intervalMinutes 排期，不会误拦间隔任务。
 */
import { apiFetch, ApiError } from './client'
import type { ModelEntry } from './models'
import type { PageResult } from './permissions'

/**
 * 排期频率（契约 Schedule.frequency）：interval 每隔 N 分钟、
 * daily 每天、weekdays 工作日、weekly 每周指定星期几、
 * monthly 每月指定几号。
 */
export type AutomationFrequency = 'interval' | 'daily' | 'weekdays' | 'weekly' | 'monthly'

/** 排期（契约 Schedule）：人话方式选频率与时间，不暴露 cron 表达式。 */
export interface AutomationSchedule {
  /** 频率：interval/daily/weekdays/weekly/monthly，见 AutomationFrequency。 */
  frequency: AutomationFrequency
  /**
   * 执行时刻，24 小时制 HH:mm，按企业所在时区；daily/weekdays/
   * weekly/monthly 必填，interval 时为表单保留值、服务端忽略清空。
   * 服务端未下发时缺省或为 null。
   */
  time?: string | null
  /** 间隔分钟数，frequency 为 interval 时必填，5–10080（如 30 表示每 30 分钟一次）。 */
  intervalMinutes?: number | null
  /** 每周哪几天，frequency 为 weekly 时必填；1 周一到 7 周日，可多选。 */
  weekdays?: number[] | null
  /** 每月几号，frequency 为 monthly 时必填，1–31；无此日期的月份在月末执行。 */
  dayOfMonth?: number | null
}

/** 定时任务条目（契约 Automation）：以创建者本人权限执行，结果只推给本人。 */
export interface Automation {
  /** 任务唯一标识，编辑/启停/删除/立即运行/查记录都以此定位。 */
  id: string
  /** 任务名称，如「每日销售简报」，1–100 字。 */
  name: string
  /** 每次执行时发给 AI 的指令。 */
  prompt: string
  /** 排期，结构见 AutomationSchedule。 */
  schedule: AutomationSchedule
  /** 执行用的模型标识，引用模型列表中的 chat 模型。 */
  modelId: string
  /** 是否联网搜索；false 只搜内部资料。服务端未下发时缺省，按 false 处理。 */
  smartSearch?: boolean
  /** 是否启用中；暂停期间到点不执行。 */
  enabled: boolean
  /** 下次执行时间，ISO 8601 带时区；暂停或未排期时缺省或为 null。 */
  nextRunAt?: string | null
  /** 上次执行开始时间，ISO 8601 带时区；从未执行时缺省或为 null。 */
  lastRunAt?: string | null
  /**
   * 上次执行状态：running 执行中、success 成功、failed 失败；
   * 从未执行时缺省或为 null。未知新状态原样保留、界面回落通用文案。
   */
  lastStatus?: AutomationRunStatus | (string & {}) | null
  /** 创建时间，ISO 8601 带时区。 */
  createdAt: string
  /** 创建来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: 'desktop' | 'web' | 'mobile'
}

/** 一次执行的状态（契约 AutomationRun.status）：running 执行中、success 成功、failed 失败。 */
export type AutomationRunStatus = 'running' | 'success' | 'failed'

/** 一次执行记录（契约 AutomationRun）：结果落到任务会话，点开看全文。 */
export interface AutomationRun {
  /** 执行记录唯一标识。 */
  id: string
  /** 所属定时任务标识。 */
  automationId: string
  /** 状态：running 执行中、success 成功、failed 失败；未知新状态原样保留。 */
  status: AutomationRunStatus | (string & {})
  /** 结果会话标识，执行开始后生成，点开看完整结果；未生成时缺省或为 null。 */
  conversationId?: string | null
  /** 结果摘要，列表展示一句话结论；执行中或无摘要时缺省或为 null。 */
  resultSummary?: string | null
  /** 失败原因，status 为 failed 时有；其余情况缺省或为 null。 */
  errorMessage?: string | null
  /** 开始时间，ISO 8601 带时区。 */
  startedAt: string
  /** 结束时间，ISO 8601 带时区；执行中缺省或为 null。 */
  finishedAt?: string | null
}

/** 新建定时任务请求（契约 AutomationRequest）：创建后默认启用。 */
export interface AutomationRequest {
  /** 任务名称，1–100 字，如「每日销售简报」。 */
  name: string
  /** 每次执行时发给 AI 的指令，如「汇总昨天的销售数据并指出异常」。 */
  prompt: string
  /** 排期，结构见 AutomationSchedule。 */
  schedule: AutomationSchedule
  /** 执行用的模型标识，须为本人可用的 chat 模型。 */
  modelId: string
  /** 是否联网搜索，缺省 false 只搜内部资料。 */
  smartSearch?: boolean
}

/**
 * 修改定时任务入参（PATCH /automations/{id}）：未传字段不改；
 * 改排期后下次执行时间由服务端重新计算。
 */
export interface UpdateAutomationInput {
  /** 任务名称，1–100 字；不传不改。 */
  name?: string
  /** 执行指令；不传不改。 */
  prompt?: string
  /** 排期，整组替换；不传不改。 */
  schedule?: AutomationSchedule
  /** 执行用的模型标识；不传沿用原模型。 */
  modelId?: string
  /** 是否联网搜索；不传不改。 */
  smartSearch?: boolean
}

/** 定时任务列表查询参数（契约 GET /automations）。 */
export interface ListAutomationsParams {
  /** 按启用状态筛选：true 只看启用、false 只看暂停；缺省看全部。 */
  enabled?: boolean
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/**
 * 定时任务列表响应：分页信息加可选的每人上限字段。
 * 上限字段名以服务端实现为准，这里兼容 limit /
 * automationLimitPerUser / limitPerUser 三种下发名，
 * 都没有时界面只显示已有数量、不编造上限（见 resolveAutomationLimit）。
 */
export interface AutomationListResult extends PageResult<Automation> {
  /** 每人定时任务上限（服务端下发名之一）；未下发时缺省。 */
  limit?: number | null
  /** 每人定时任务上限（与企业设置字段同名时的下发名）；未下发时缺省。 */
  automationLimitPerUser?: number | null
  /** 每人定时任务上限（服务端下发名之三）；未下发时缺省。 */
  limitPerUser?: number | null
}

/**
 * 新建/编辑表单的排期与必填字段快照：页面表单状态与纯校验函数
 * 共用同一形态，校验与组装排期都在本文件完成、页面只负责收集输入。
 */
export interface AutomationFormInput {
  /** 任务名称（未去空白的原始输入）。 */
  name: string
  /** 执行指令（未去空白的原始输入）。 */
  prompt: string
  /** 所选模型标识；未选时为空串。 */
  modelId: string
  /** 所选频率。 */
  frequency: AutomationFrequency
  /** 执行时刻 HH:mm；interval 时为保留值、仍须是合法时刻才随请求带出。 */
  time: string
  /** 间隔分钟数；frequency 为 interval 时校验 5–10080 的整数（与服务端下限一致）。 */
  intervalMinutes: number
  /** 每周哪几天（1 周一到 7 周日）；frequency 为 weekly 时至少选一天。 */
  weekdays: number[]
  /** 每月几号；frequency 为 monthly 时校验 1–31 的整数。 */
  dayOfMonth: number
}

/**
 * 表单校验失败原因：name 名称为空或超 100 字、prompt 指令为空、
 * model 未选模型、time 时刻不合法、interval 间隔分钟数不合法、
 * weekdays 每周未选星期几、dayOfMonth 每月几号不合法。
 * 页面按原因映射到当前语言提示文案。
 */
export type AutomationFormError =
  'name' | 'prompt' | 'model' | 'time' | 'interval' | 'weekdays' | 'dayOfMonth'

/**
 * 排期展示结构：页面据此取词拼文案，纯函数只负责把服务端排期
 * 归一化（星期去重排序、缺省值兜底），不直接产出语言文案。
 */
export interface ScheduleSummary {
  /** 频率，与排期一致；未知频率回落 daily 形态展示时刻。 */
  frequency: AutomationFrequency
  /** 执行时刻 HH:mm；服务端未给时为空串。 */
  time: string
  /** 间隔分钟数；非 interval 或未给时为 0。 */
  intervalMinutes: number
  /** 每周哪几天，已去重、过滤越界值并按周一到周日排序。 */
  weekdays: number[]
  /** 每月几号；非 monthly 或未给时为 0。 */
  dayOfMonth: number
}

/**
 * 判断时刻字符串是否为合法 24 小时制 HH:mm（契约 Schedule.time
 * 的 pattern 口径：时 00–23、分 00–59，两位零填充）。
 * @param time 待校验的时刻文本。
 * @returns 合法返回 true。
 */
export function isValidScheduleTime(time: string): boolean {
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(time)
}

/**
 * 归一化星期几多选：只保留 1–7 的整数、去重并按周一到周日排序，
 * 表单勾选顺序与服务端下发顺序都不影响展示与提交口径。
 * @param weekdays 原始星期几数组（可含重复或越界值）。
 * @returns 归一化后的星期几数组。
 */
export function normalizeWeekdays(weekdays: number[]): number[] {
  // valid：过滤后的合法星期几集合，Set 天然去重
  const valid = new Set(weekdays.filter((d) => Number.isInteger(d) && d >= 1 && d <= 7))
  return [...valid].sort((a, b) => a - b)
}

/**
 * 校验新建/编辑表单：名称 1–100 字、指令非空、已选模型，
 * 再按频率校验各自的排期字段（interval 查间隔分钟数、
 * weekly 查星期几多选、monthly 查几号，其余查时刻）。
 * interval 时时刻是保留值、不合法也不拦（组装时回落 09:00 带出）。
 * @param input 表单快照，见 AutomationFormInput。
 * @returns 失败原因（见 AutomationFormError）；全部合法返回 null。
 */
export function validateAutomationForm(
  input: AutomationFormInput,
): AutomationFormError | null {
  // name：去空白后的任务名称，空或超契约 100 字上限都拦
  const name = input.name.trim()
  if (!name || name.length > 100) return 'name'
  if (!input.prompt.trim()) return 'prompt'
  if (!input.modelId) return 'model'
  if (input.frequency === 'interval') {
    // 间隔分钟数须为 5–10080（一周）的整数，与服务端下限 5 对齐，避免提交后才被 400 拦
    if (
      !Number.isInteger(input.intervalMinutes) ||
      input.intervalMinutes < 5 ||
      input.intervalMinutes > 10080
    ) {
      return 'interval'
    }
    return null
  }
  if (!isValidScheduleTime(input.time)) return 'time'
  if (input.frequency === 'weekly' && normalizeWeekdays(input.weekdays).length === 0) {
    return 'weekdays'
  }
  if (
    input.frequency === 'monthly' &&
    (!Number.isInteger(input.dayOfMonth) || input.dayOfMonth < 1 || input.dayOfMonth > 31)
  ) {
    return 'dayOfMonth'
  }
  return null
}

/**
 * 由表单快照组装提交用的排期：只带当前频率需要的字段
 * （weekly 带归一化 weekdays、monthly 带 dayOfMonth、
 * interval 带 intervalMinutes），time 始终带出——interval 时
 * 表单时刻不合法则回落 09:00；契约允许 interval 带 time，
 * 服务端归一化忽略清空，只按 intervalMinutes 排期。
 * 调用前应先经 validateAutomationForm 校验通过。
 * @param input 表单快照，见 AutomationFormInput。
 * @returns 可直接放进新建/修改请求的排期对象。
 */
export function buildSchedule(input: AutomationFormInput): AutomationSchedule {
  // time：始终带出的时刻，interval 且表单值不合法时回落 09:00
  const time = isValidScheduleTime(input.time) ? input.time : '09:00'
  switch (input.frequency) {
    case 'interval':
      return { frequency: 'interval', time, intervalMinutes: input.intervalMinutes }
    case 'weekly':
      return { frequency: 'weekly', time, weekdays: normalizeWeekdays(input.weekdays) }
    case 'monthly':
      return { frequency: 'monthly', time, dayOfMonth: input.dayOfMonth }
    case 'weekdays':
      return { frequency: 'weekdays', time }
    default:
      return { frequency: 'daily', time }
  }
}

/**
 * 把服务端排期归一化为展示结构：星期去重排序、缺省字段兜底，
 * 未知频率回落 daily 形态（只展示时刻），不把英文枚举直接给用户。
 * @param schedule 服务端下发的排期。
 * @returns 展示结构，见 ScheduleSummary。
 */
export function summarizeSchedule(schedule: AutomationSchedule): ScheduleSummary {
  // known：契约内频率集合，之外的未知值按 daily 展示
  const known: AutomationFrequency[] = [
    'interval',
    'daily',
    'weekdays',
    'weekly',
    'monthly',
  ]
  return {
    frequency: known.includes(schedule.frequency) ? schedule.frequency : 'daily',
    time: schedule.time ?? '',
    intervalMinutes: schedule.intervalMinutes ?? 0,
    weekdays: normalizeWeekdays(schedule.weekdays ?? []),
    dayOfMonth: schedule.dayOfMonth ?? 0,
  }
}

/**
 * 从列表响应里解析每人定时任务上限：依次看 limit、
 * automationLimitPerUser、limitPerUser 三个可能的下发名，
 * 取第一个为正整数的值；都没有（服务端未下发）返回 null，
 * 界面据此只显示已有数量、不编造上限。
 * @param result 列表响应（或任何带上述可选字段的对象）。
 * @returns 上限个数；未下发或不合法时为 null。
 */
export function resolveAutomationLimit(
  result: Partial<
    Pick<AutomationListResult, 'limit' | 'automationLimitPerUser' | 'limitPerUser'>
  >,
): number | null {
  // candidates：三个可能的上限下发名，按优先级排列
  const candidates = [result.limit, result.automationLimitPerUser, result.limitPerUser]
  for (const value of candidates) {
    if (typeof value === 'number' && Number.isInteger(value) && value > 0) return value
  }
  return null
}

/**
 * 从模型列表里筛出定时任务可选的模型：只留启用的 chat 对话模型，
 * embedding/reranker/asr 不能执行任务、停用模型不可选，
 * 与聊天模型选择同一口径；顺序保持服务端下发顺序（默认模型在前）。
 * @param models listModels 返回的模型条目列表。
 * @returns 可选的 chat 模型列表。
 */
export function selectableChatModels(models: ModelEntry[]): ModelEntry[] {
  return models.filter((m) => m.modelType === 'chat' && m.enabled)
}

/**
 * 判断错误是否为「任务正在执行中」的 409 冲突：立即运行撞上
 * 正在执行的同一任务时服务端返回 409，页面据此给准确提示，
 * 不笼统报失败。
 * @param err 捕获到的错误，通常为 ApiError。
 * @returns 是 409 冲突返回 true。
 */
export function isAutomationRunningConflict(err: unknown): boolean {
  return err instanceof ApiError && err.status === 409
}

/**
 * 拉取我的定时任务列表（GET /automations）：页码分页，可按启用
 * 状态筛选。服务端按登录人过滤，只返回本人创建的任务。
 * @param params 筛选与分页参数，缺省看全部第 1 页 10 条。
 * @returns 本页任务、分页信息与可选的每人上限字段。
 * @throws ApiError：401 登录失效、status 0 网络不可达。
 */
export async function listAutomations(
  params: ListAutomationsParams = {},
): Promise<AutomationListResult> {
  // query：拼好的查询串，enabled 只在显式筛选时传，避免无谓参数
  const query = new URLSearchParams({
    page: String(params.page ?? 1),
    pageSize: String(params.pageSize ?? 10),
    ...(params.enabled === undefined ? {} : { enabled: String(params.enabled) }),
  })
  return apiFetch<AutomationListResult>(`/automations?${query.toString()}`)
}

/**
 * 新建定时任务（POST /automations）：创建后默认启用，
 * 到点以本人权限执行并推送结果；超过每人上限时服务端拒绝。
 * @param input 新建入参，见 AutomationRequest。
 * @returns 已创建的定时任务（含下次执行时间）。
 * @throws ApiError：400 参数不合法或超上限、401 登录失效、status 0 网络不可达。
 */
export async function createAutomation(input: AutomationRequest): Promise<Automation> {
  return apiFetch<Automation>('/automations', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 修改定时任务（PATCH /automations/{id}）：只传要改的字段，
 * 改排期后下次执行时间由服务端重新计算。
 * @param automationId 定时任务标识。
 * @param patch 要改的字段，见 UpdateAutomationInput。
 * @returns 修改后的定时任务。
 * @throws ApiError：400 参数不合法、404 非本人或不存在、status 0 网络不可达。
 */
export async function updateAutomation(
  automationId: string,
  patch: UpdateAutomationInput,
): Promise<Automation> {
  return apiFetch<Automation>(`/automations/${encodeURIComponent(automationId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除定时任务（DELETE /automations/{id}）：服务端逻辑删除，
 * 列表不再出现，历史执行记录保留可查。
 * @param automationId 定时任务标识。
 * @throws ApiError：404 非本人或不存在、status 0 网络不可达。
 */
export async function deleteAutomation(automationId: string): Promise<void> {
  await apiFetch<void>(`/automations/${encodeURIComponent(automationId)}`, {
    method: 'DELETE',
  })
}

/**
 * 启用或暂停定时任务（PUT /automations/{id}/enabled）：
 * 暂停期间到点不执行，恢复后服务端重算下次执行时间。
 * @param automationId 定时任务标识。
 * @param enabled true 启用、false 暂停。
 * @returns 更新后的定时任务。
 * @throws ApiError：404 非本人或不存在、status 0 网络不可达。
 */
export async function setAutomationEnabled(
  automationId: string,
  enabled: boolean,
): Promise<Automation> {
  return apiFetch<Automation>(
    `/automations/${encodeURIComponent(automationId)}/enabled`,
    {
      method: 'PUT',
      body: JSON.stringify({ enabled }),
    },
  )
}

/**
 * 立即执行一次（POST /automations/{id}/run）：不等排期马上跑，
 * 结果照常生成任务会话并推送，不影响原排期。
 * @param automationId 定时任务标识。
 * @returns 已开始的执行记录（含结果会话标识）。
 * @throws ApiError：409 该任务正在执行中不能重复触发、
 *   404 非本人或不存在、status 0 网络不可达。
 */
export async function runAutomationNow(automationId: string): Promise<AutomationRun> {
  return apiFetch<AutomationRun>(`/automations/${encodeURIComponent(automationId)}/run`, {
    method: 'POST',
  })
}

/**
 * 拉取执行记录列表（GET /automations/{id}/runs）：按时间倒序、
 * 页码分页，含状态、结果摘要与结果会话标识。
 * @param automationId 定时任务标识。
 * @param params 分页参数，缺省第 1 页 10 条。
 * @returns 本页执行记录与分页信息。
 * @throws ApiError：404 非本人或不存在、status 0 网络不可达。
 */
export async function listAutomationRuns(
  automationId: string,
  params: { page?: number; pageSize?: number } = {},
): Promise<PageResult<AutomationRun>> {
  // query：分页查询串，缺省第 1 页 10 条
  const query = new URLSearchParams({
    page: String(params.page ?? 1),
    pageSize: String(params.pageSize ?? 10),
  })
  return apiFetch<PageResult<AutomationRun>>(
    `/automations/${encodeURIComponent(automationId)}/runs?${query.toString()}`,
  )
}
