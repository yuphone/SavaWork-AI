/**
 * 通知域 API 封装：站内通知列表、未读数、标记已读、删除与 SSE 实时推送。
 *
 * 接口与字段按契约 docs/api/paths/notifications.yaml，统一经 apiFetch /
 * apiFetchStream 发出（自动带 access 令牌与 X-Client-Platform 来源端标记，
 * 与聊天 SSE 同一通道，避免 EventSource 无法携带 Authorization 头）。
 * 页面与 store 只调这里的函数，不各自拼路径；出错抛 ApiError，
 * 页面按状态码准确提示（见 permissions 的 apiErrorMessage）。
 */
import { apiFetch, apiFetchStream } from './client'
import type { PageResult } from './permissions'

/**
 * 通知类型（契约 Notification.type，另含服务端可能新增的 low_score_review
 * 低分复盘）：access_request 新权限申请（给管理员）、access_approved 申请
 * 已批准、access_rejected 申请已驳回、grant_expired 授权到期、
 * grant_revoked 授权被撤销、automation_done 定时任务完成、
 * automation_failed 定时任务失败、task_done 任务完成、
 * plugin_disabled 插件被管理员停用、system 系统通知、
 * low_score_review 低分回答待复盘（给管理员）。
 * 服务端将来再加新类型时前端不报错：类型字段按 string 接收，
 * 界面文案映射不到时回落「系统通知」标签、跳转回落无目标。
 */
export type NotificationType =
  | 'access_request'
  | 'access_approved'
  | 'access_rejected'
  | 'grant_expired'
  | 'grant_revoked'
  | 'automation_done'
  | 'automation_failed'
  | 'task_done'
  | 'plugin_disabled'
  | 'system'
  | 'low_score_review'

/** 站内通知条目（契约 Notification）：标题加正文，带跳转目标，点开直达相关页面。 */
export interface AppNotification {
  /** 通知唯一标识，标记已读/删除以此定位。 */
  id: string
  /** 通知类型，决定类型标签文案与无 targetType 时的跳转回落；未知新类型原样保留。 */
  type: NotificationType | (string & {})
  /** 通知标题，一句话说清发生了什么（服务端文案，原样展示不翻译）。 */
  title: string
  /** 通知正文补充说明，可选；缺省或为 null 时界面不渲染正文行。 */
  body?: string | null
  /**
   * 跳转目标类型，如 conversation 会话、access_request 申请、automation
   * 定时任务、document 资料、low_score_review 低分复盘；无跳转时缺省或为 null。
   */
  targetType?: string | null
  /** 跳转目标标识，点开通知时定位到对应页面；无跳转时缺省或为 null。 */
  targetId?: string | null
  /** 是否已读：未读在列表中加粗并带未读标记，角标只数未读。 */
  read: boolean
  /** 通知时间，ISO 8601 带时区，界面格式化为本地时间展示。 */
  createdAt: string
}

/** 通知列表查询参数（契约 GET /notifications）。 */
export interface ListNotificationsParams {
  /** 只看未读；缺省 false 看全部。 */
  unreadOnly?: boolean
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/**
 * 拉取我的通知列表（GET /notifications）：按时间倒序、页码分页，
 * 可只看未读。服务端按登录人过滤，只返回本人通知。
 * @param params 筛选与分页参数，缺省看全部第 1 页 10 条。
 * @returns 本页通知与分页信息（items/total/page/pageSize）。
 * @throws ApiError：401 登录失效、status 0 网络不可达。
 */
export async function listNotifications(
  params: ListNotificationsParams = {},
): Promise<PageResult<AppNotification>> {
  // query：拼好的查询串，unreadOnly 只在为真时传，避免无谓参数
  const query = new URLSearchParams({
    page: String(params.page ?? 1),
    pageSize: String(params.pageSize ?? 10),
    ...(params.unreadOnly ? { unreadOnly: 'true' } : {}),
  })
  return apiFetch<PageResult<AppNotification>>(`/notifications?${query.toString()}`)
}

/**
 * 拉取未读通知数（GET /notifications/unread-count）：侧栏角标与
 * 程序坞/任务栏角标的权威数字，SSE 增量之后也以它校准。
 * @returns 未读条数（非负整数）。
 * @throws ApiError：401 登录失效、status 0 网络不可达。
 */
export async function getUnreadNotificationCount(): Promise<number> {
  // result：契约响应 { count }，只取数字本身给调用方
  const result = await apiFetch<{ count: number }>('/notifications/unread-count')
  // 服务端异常返回非数字时按 0 处理，不把 NaN 显示到角标上
  return typeof result?.count === 'number' && result.count > 0 ? result.count : 0
}

/**
 * 标记单条通知已读（POST /notifications/{id}/read）。
 * @param notificationId 通知标识。
 * @returns 标记后的通知（read 为 true）。
 * @throws ApiError：401 登录失效、404 非本人或不存在、status 0 网络不可达。
 */
export async function markNotificationRead(
  notificationId: string,
): Promise<AppNotification> {
  return apiFetch<AppNotification>(
    `/notifications/${encodeURIComponent(notificationId)}/read`,
    { method: 'POST' },
  )
}

/**
 * 全部标为已读（POST /notifications/read-all）：当前登录人的全部未读一并标记。
 * @throws ApiError：401 登录失效、status 0 网络不可达。
 */
export async function markAllNotificationsRead(): Promise<void> {
  await apiFetch<void>('/notifications/read-all', { method: 'POST' })
}

/**
 * 删除通知（DELETE /notifications/{id}）：服务端逻辑删除，列表不再出现。
 * @param notificationId 通知标识。
 * @throws ApiError：401 登录失效、404 非本人或不存在、status 0 网络不可达。
 */
export async function deleteNotification(notificationId: string): Promise<void> {
  await apiFetch<void>(`/notifications/${encodeURIComponent(notificationId)}`, {
    method: 'DELETE',
  })
}

/**
 * 一条通知 SSE 事件：eventId 为服务端事件编号（断线重连以 Last-Event-ID
 * 承接，服务端补推其后通知）；notification 为契约 Notification 本体。
 * 服务端未给 id 行时 eventId 为空串，重连不带断点、靠未读数校准兜底。
 */
export interface NotificationStreamEvent {
  /** SSE id 行原文；服务端未给时为空串。 */
  eventId: string
  /** 推送的通知本体。 */
  notification: AppNotification
}

/**
 * 解析一个通知 SSE 事件块（以空行分隔的 id/event/data 行组），
 * 口径与聊天 parseSseBlock 一致：注释行（心跳）忽略；多行 data 以换行
 * 拼接后按 JSON 解析；event 为 heartbeat 的块忽略；无 data、JSON 不合法
 * 或缺 id/title/read/createdAt 等关键字段时返回 null，
 * 不让一条坏事件拖垮整条长连接。
 * @param block 单个 SSE 事件块文本，不含末尾空行。
 * @returns 解析出的事件；心跳、空块或坏数据为 null。
 */
export function parseNotificationSseBlock(block: string): NotificationStreamEvent | null {
  /** dataLines：本事件块全部 data 行内容，按 SSE 规范以换行拼接。 */
  const dataLines: string[] = []
  /** eventId：id 行原文，缺省空串。 */
  let eventId = ''
  /** eventName：event 行原文，heartbeat 心跳块据此忽略。 */
  let eventName = ''
  for (const line of block.split(/\r?\n/)) {
    // 心跳注释行与空行不承载业务事件
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('data:')) {
      // data 后单个空格是规范分隔符，去掉它保留 JSON 本体
      dataLines.push(line.slice(5).replace(/^ /, ''))
    } else if (line.startsWith('id:')) {
      eventId = line.slice(3).trim()
    } else if (line.startsWith('event:')) {
      eventName = line.slice(6).trim()
    }
  }
  // 心跳事件只保活，不进业务层；无 data 的块同理
  if (eventName === 'heartbeat' || !dataLines.length) return null
  try {
    /** notification：data JSON 解析结果，按契约 Notification 形态使用。 */
    const notification = JSON.parse(dataLines.join('\n')) as AppNotification
    // 最小形态校验：缺标识、类型、标题、已读标记或时间的推送不进入业务层
    if (
      typeof notification.id !== 'string' ||
      !notification.id ||
      typeof notification.type !== 'string' ||
      typeof notification.title !== 'string' ||
      typeof notification.read !== 'boolean' ||
      typeof notification.createdAt !== 'string'
    ) {
      return null
    }
    return { eventId, notification }
  } catch {
    return null
  }
}

/**
 * 订阅通知流一轮（GET /notifications/stream）：带鉴权 fetch 读取
 * text/event-stream，逐块解析并回调新通知；与聊天 subscribeMessageStream
 * 同风格——本函数只跑一轮连接，流关闭或网络中断即返回/抛错，
 * 是否重连、退避多久由 notifications store 决定。
 * @param lastEventId 已收到的最后事件编号；非空时以 Last-Event-ID 头传给服务端补推错过的通知。
 * @param signal 主动断开订阅的取消信号（退出登录/布局卸载时触发）。
 * @param onEvent 每条新通知事件的回调，按服务端推送顺序调用。
 * @returns 本轮最后收到的事件编号；未收到带编号事件时为传入的 lastEventId。
 * @throws ApiError：401 登录失效、status 0 网络不可达或主动 abort。
 */
export async function subscribeNotificationStream(
  lastEventId: string,
  signal: AbortSignal,
  onEvent: (event: NotificationStreamEvent) => void,
): Promise<string> {
  /** response：已校验 2xx 的 SSE 原始响应，响应体逐块读取。 */
  const response = await apiFetchStream('/notifications/stream', {
    signal,
    headers: lastEventId ? { 'Last-Event-ID': lastEventId } : {},
  })
  if (!response.body) return lastEventId
  /** reader：响应体流读取器。 */
  const reader = response.body.getReader()
  /** decoder：UTF-8 增量解码器，跨块多字节字符不乱码。 */
  const decoder = new TextDecoder()
  /** buffer：尚未凑齐空行分隔的 SSE 文本残片。 */
  let buffer = ''
  /** latest：本轮已确认的最后事件编号，返回给调用方作重连断点。 */
  let latest = lastEventId
  /**
   * 处理 buffer 中全部完整事件块：以空行（\n\n 或 \r\n\r\n）切分，
   * 残片留在 buffer 等下一块；每条业务事件更新 latest 并回调。
   */
  const drain = (): void => {
    for (;;) {
      /** match：下一个事件块分隔符位置与长度。 */
      const match = /\r?\n\r?\n/.exec(buffer)
      if (!match) return
      /** block：分隔符之前的完整事件块。 */
      const block = buffer.slice(0, match.index)
      buffer = buffer.slice(match.index + match[0].length)
      /** event：解析出的通知事件，心跳或坏数据为 null。 */
      const event = parseNotificationSseBlock(block)
      if (event) {
        if (event.eventId) latest = event.eventId
        onEvent(event)
      }
    }
  }
  for (;;) {
    /** chunk：本轮读取结果，done 表示服务端已关闭流。 */
    const chunk = await reader.read()
    if (chunk.done) break
    if (chunk.value) {
      buffer += decoder.decode(chunk.value, { stream: true })
      drain()
    }
  }
  // 流关闭后冲刷解码器与残片：最后一块可能没有尾随空行
  buffer += decoder.decode()
  if (buffer.trim()) {
    /** event：残片解析出的最后一条通知事件。 */
    const event = parseNotificationSseBlock(buffer)
    if (event) {
      if (event.eventId) latest = event.eventId
      onEvent(event)
    }
  }
  return latest
}

/**
 * 通知点击跳转目标：conversation 表示打开聊天页并定位到该会话
 * （由页面经 chat store 打开，不拼路由参数）；route 表示普通路由跳转
 * （path 加可选 query，如管理页子页面 sec）；null 表示无跳转，
 * 点击只标记已读（如系统通知）。
 */
export type NotificationTarget =
  | { kind: 'conversation'; conversationId: string }
  | { kind: 'route'; path: string; query?: Record<string, string> }
  | null

/**
 * 解析通知的点击跳转目标：优先按 targetType/targetId 定位，
 * 没有目标字段时按通知 type 回落到对应功能页。
 * 管理员专属页（审批 sec=apply、低分 sec=low、资料库 sec=lib）
 * 只对管理员返回，普通员工回落到自己能看的页面（我的申请）或无跳转，
 * 避免点开被路由守卫弹回首页。纯函数，可单测。
 * @param notification 被点击的通知。
 * @param isAdmin 当前用户是否管理员。
 * @returns 跳转目标；无处可跳时为 null。
 */
export function resolveNotificationTarget(
  notification: AppNotification,
  isAdmin: boolean,
): NotificationTarget {
  // targetType/targetId：服务端给的跳转目标，空串按无目标处理
  const targetType = notification.targetType || ''
  const targetId = notification.targetId || ''

  // 会话类目标：打开聊天并定位会话（任务完成通知的目标通常也是会话）
  if ((targetType === 'conversation' || targetType === 'task') && targetId) {
    return { kind: 'conversation', conversationId: targetId }
  }
  // 权限申请目标：管理员去审批子页面，员工去我的申请看进度
  if (targetType === 'access_request' || targetType === 'accessRequest') {
    return isAdmin
      ? { kind: 'route', path: '/admin', query: { sec: 'apply' } }
      : { kind: 'route', path: '/applications' }
  }
  // 自动化定时任务目标：去自动化页
  if (targetType === 'automation') return { kind: 'route', path: '/automation' }
  // 低分复盘目标：管理员去低分子页面，员工无此页不跳
  if (targetType === 'low_score_review' || targetType === 'lowScoreReview') {
    return isAdmin ? { kind: 'route', path: '/admin', query: { sec: 'low' } } : null
  }
  // 资料目标：资料库只对管理员可见，员工不跳（资料经聊天引用查看）
  if (targetType === 'document') {
    return isAdmin ? { kind: 'route', path: '/admin', query: { sec: 'lib' } } : null
  }
  // 插件目标：去插件页
  if (targetType === 'plugin') return { kind: 'route', path: '/plugins' }

  // 无 targetType 时按通知类型回落
  switch (notification.type) {
    case 'access_request':
      // 新申请是给管理员的；万一员工收到则去我的申请，不进管理页
      return isAdmin
        ? { kind: 'route', path: '/admin', query: { sec: 'apply' } }
        : { kind: 'route', path: '/applications' }
    case 'access_approved':
    case 'access_rejected':
    case 'grant_expired':
    case 'grant_revoked':
      // 申请结果与授权变化：去我的申请看进度与有效期
      return { kind: 'route', path: '/applications' }
    case 'automation_done':
    case 'automation_failed':
      return { kind: 'route', path: '/automation' }
    case 'task_done':
      // 任务完成但没给会话标识：回聊天首页，结果推送在聊天里
      return { kind: 'route', path: '/' }
    case 'plugin_disabled':
      return { kind: 'route', path: '/plugins' }
    case 'low_score_review':
      return isAdmin ? { kind: 'route', path: '/admin', query: { sec: 'low' } } : null
    default:
      // system 与未知新类型：无跳转，点击只标记已读
      return null
  }
}
