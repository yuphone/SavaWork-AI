/**
 * 聊天/任务域 API 封装：会话、消息历史、两步 SSE、停止、重新生成、
 * 修改问题、评分、附件上传、本人上下文摘要查看、分享链接与对话导出。
 *
 * 接口与字段严格按契约 docs/api/paths/chat.yaml；普通 JSON 请求统一经
 * apiFetch，附件经 apiUpload 报告真实上传进度，回答流经 apiFetchStream
 * 使用带 Authorization 与 X-Client-Platform 头的 fetch 读取，导出文件经
 * apiFetchBlob 带鉴权下载。页面与 store 只调用这里的函数，不各自拼路径、
 * 不直接处理令牌。动态推荐问题仍是后续能力，本文件不封装对应接口。
 */
import {
  apiFetch,
  apiFetchBlob,
  apiFetchStream,
  apiUpload,
  type TransferProgressCallback,
} from './client'

/** 会话类型（契约 Conversation.kind）：chat 聊天、task 任务。 */
export type ConversationKind = 'chat' | 'task'
/** 任务执行状态（契约 Conversation.taskStatus）：只反映回答进度，不代表外部工具已执行。 */
export type TaskStatus = 'pending' | 'running' | 'waiting_confirmation' | 'completed' | 'failed'
/** 上下文摘要状态（契约 ContextSummaryStatus.status）。 */
export type ContextSummaryState = 'none' | 'generating' | 'ready' | 'stale' | 'failed'
/** 消息发送方（契约 Message.role）：user 员工本人、assistant 随应AI。 */
export type MessageRole = 'user' | 'assistant'
/** 回答状态（契约 Message.status）：生成中、已完成、已停止、失败。 */
export type MessageStatus = 'generating' | 'completed' | 'stopped' | 'failed'
/** 意图路线（契约 RouteResult.primary/routes）：五路可组合。 */
export type ChatRoute = 'general' | 'attachment' | 'knowledge' | 'web' | 'tool'
/** 路线可用性（契约 RouteResult.availability）。 */
export type RouteAvailability =
  'available' | 'partially_available' | 'not_available' | 'needs_confirmation'
/** 附件类别（契约 ChatAttachment.category）。 */
export type AttachmentCategory =
  'text' | 'code' | 'image' | 'office' | 'pdf' | 'executable' | 'other'
/** 附件解析状态（契约 ChatAttachment.parseStatus）。 */
export type AttachmentParseStatus = 'ready' | 'pending_parse' | 'not_parsed' | 'failed'
/** 附件分析方式（契约 ChatAttachment.analysisMode）。 */
export type AttachmentAnalysisMode = 'text' | 'static_text' | 'vision' | 'mineru' | 'none'
/** 本地权限档位（契约 SendMessageRequest.permissionMode）：第一版只记界面状态与审计。 */
export type PermissionMode = 'readonly' | 'default' | 'full'
/** 回答流事件类型（契约 StreamEvent.type）：固定七种。 */
export type StreamEventType =
  'started' | 'delta' | 'sources' | 'tool_progress' | 'waiting_confirmation' | 'completed' | 'error'
/** 回答流阶段代码（契约 StreamEvent.stage）。 */
export type StreamStage =
  | 'routing'
  | 'compacting_context'
  | 'analyzing_attachment'
  | 'waiting_model'
  | 'generating'
  | 'unavailable'

/** 分享可见范围（契约 Share.visibility）：internal 企业内部须登录，public 公开链接无需登录。 */
export type ShareVisibility = 'internal' | 'public'
/** 分享状态（契约 Share.status）：active 有效、expired 已过期、revoked 已撤销。 */
export type ShareStatus = 'active' | 'expired' | 'revoked'
/** 分享有效期天数（契约 createShare.expiresInDays）：只许 1、7、30，不传为长期有效。 */
export type ShareExpiresInDays = 1 | 7 | 30
/** 对话导出格式（契约 exportConversation.format）：Markdown、PDF、DOCX。 */
export type ExportFormat = 'markdown' | 'pdf' | 'docx'

/** 上下文摘要状态（契约 ContextSummaryStatus）：列表与详情只带状态和覆盖范围，不含正文。 */
export interface ContextSummaryStatus {
  /** 状态：none 尚未压缩、generating 正在压缩、ready 可用、stale 已失效、failed 失败。 */
  status: ContextSummaryState
  /** 当前摘要版本；尚未压缩时省略。 */
  version?: number
  /** 摘要覆盖到的最后一条消息标识；尚未压缩时省略。 */
  coveredThroughMessageId?: string
  /** 摘要最近生成或失效时间，ISO 8601 带时区。 */
  updatedAt?: string
}

/** 会话条目（契约 Conversation）：聊天与任务共用，kind 区分。 */
export interface Conversation {
  /** 会话唯一标识，打开、重命名、删除与拉消息都以此定位。 */
  id: string
  /** 类型：chat 聊天、task 任务。 */
  kind: ConversationKind
  /** 会话标题，列表展示；首条提问后可自动生成，可重命名。 */
  title: string
  /** 任务执行状态，仅 kind 为 task 时返回。 */
  taskStatus?: TaskStatus
  /** 最近一次发送选用的模型标识；尚未发送时省略。 */
  modelId?: string
  /** 当前生成中回答标识；无生成中回答时省略，刷新后据此恢复订阅。 */
  generatingMessageId?: string | undefined
  /** 最近一条当前分支消息时间；空会话省略。 */
  lastMessageAt?: string | undefined
  /** 上下文摘要状态，不含正文。 */
  contextSummary: ContextSummaryStatus
  /** 创建时间，ISO 8601 带时区。 */
  createdAt: string
  /** 最近更新时间，ISO 8601 带时区。 */
  updatedAt: string
  /** 创建来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  createdPlatform: 'desktop' | 'web' | 'mobile'
}

/** 结构化上下文摘要正文（契约 StructuredContextSummary）：只记录已确认内容。 */
export interface StructuredContextSummary {
  /** 当前目标；尚不明确时为空字符串。 */
  goal: string
  /** 已确认决定列表。 */
  confirmedDecisions: string[]
  /** 明确约束与偏好列表。 */
  constraintsAndPreferences: string[]
  /** 关键实体和事实列表。 */
  keyEntitiesAndFacts: string[]
  /** 已完成事项列表。 */
  completedItems: string[]
  /** 未完成事项与待确认问题列表。 */
  openItems: string[]
}

/** 本人查看的上下文摘要详情（契约 ContextSummaryDetail）：第一版只读。 */
export interface ContextSummaryDetail {
  /** 会话标识。 */
  conversationId: string
  /** 状态：none/generating/ready/stale/failed。 */
  status: ContextSummaryState
  /** 当前摘要版本；尚未压缩时省略。 */
  version?: number
  /** 结构化摘要正文；仅摘要可用时返回。 */
  summary?: StructuredContextSummary
  /** 摘要覆盖起始消息标识；尚未压缩时省略。 */
  coveredFromMessageId?: string
  /** 摘要覆盖截止消息标识；尚未压缩时省略。 */
  coveredThroughMessageId?: string
  /** 摘要覆盖的当前分支消息条数。 */
  coveredMessageCount?: number
  /** 生成摘要的模型标识；尚未生成时省略。 */
  modelId?: string
  /** 摘要生成完成时间，ISO 8601 带时区；尚未生成时省略。 */
  generatedAt?: string
  /** 摘要最近生成或失效时间，ISO 8601 带时区。 */
  updatedAt?: string
}

/** 意图路由结果（契约 RouteResult）：五路可组合，未开通路线明确标记。 */
export interface RouteResult {
  /** 主路线。 */
  primary: ChatRoute
  /** 全部命中路线，含组合意图。 */
  routes: ChatRoute[]
  /** 路由置信度，0 到 1。 */
  confidence: number
  /** 可用性：可处理、部分未开通、未开通、需用户选择。 */
  availability: RouteAvailability
  /** 本次命中但第一版尚未开通的路线。 */
  unavailableRoutes?: ('knowledge' | 'web' | 'tool')[]
  /** 判断依据代码，只供状态映射与排查，不直接展示内部提示词。 */
  reasonCodes?: string[]
  /** 界面状态文案，如“正在分析附件”“企业知识库问答尚未开通”。 */
  statusLabel?: string
}

/** 待确认选项（契约 Confirmation.options[]）。 */
export interface ConfirmationOption {
  /** 选项标识，如 answer_general；承接发送时原样传 confirmationOptionId。 */
  id: string
  /** 选项展示文案；点选时也作为承接消息正文。 */
  label: string
  /** 选项补充说明，可选。 */
  description?: string
}

/**
 * 高风险工具确认明细（插件域拍板第 3 项，契约扩展字段）：
 * 写入/发送/删除/审批/付款类工具逐次弹窗确认，只读直接执行。
 * 服务端在 waiting_confirmation 事件与消息 confirmation 中
 * 下发本结构；参数只给摘要、敏感值由服务端脱敏，不下发明文密钥。
 */
export interface ToolConfirmation {
  /** 本次确认标识，提交允许/拒绝时原样传回；逐次确认不复用。 */
  confirmationId: string
  /** 插件标识；服务端下发时有。 */
  pluginId?: string
  /** 插件名称，弹窗展示让用户知道是哪个连接器/技能。 */
  pluginName?: string
  /** 工具名称，MCP 工具原名或技能脚本名。 */
  toolName: string
  /** 风险等级原值（write/high 等）；弹窗按归一化文案展示。 */
  riskLevel?: string
  /** 参数摘要（脱敏后的人话/键值摘要）；无参数时缺省。 */
  argumentsSummary?: string
  /** 影响说明，如将发送给谁、写入哪里；服务端下发时有。 */
  impact?: string
  /** 确认过期时间，ISO 8601 带时区；过期后须重新发起。 */
  expiresAt?: string
}

/** 工具调用过程条目（契约扩展）：回答中明示用了哪个插件哪个工具。 */
export interface ToolCallInfo {
  /** 插件名称；服务端下发时有。 */
  pluginName?: string
  /** 工具名称。 */
  toolName: string
  /** 调用状态原值（running/success/failed/rejected 等）；未知原样保留。 */
  status?: string
  /** 结果摘要；失败时为失败原因摘要。 */
  summary?: string
}

/**
 * 本地工作区动作（kind 为 local 时下发）：服务端不碰本机文件，
 * 桌面端点「执行」后经主进程桥接在所选工作区执行。
 */
export interface LocalAction {
  /** 本地工具名：列目录/读文件/写文件/运行命令。 */
  tool: 'local_list' | 'local_read' | 'local_write' | 'local_run'
  /** 工具参数：路径相对工作区，content 为写入全文，command 为完整命令。 */
  arguments: {
    /** 相对工作区路径，列目录时空串为根目录。 */
    relativePath?: string
    /** 写入文件的完整文本，local_write 时有。 */
    content?: string
    /** 要运行的完整命令，local_run 时有。 */
    command?: string
  }
}

/** 待确认内容（契约 Confirmation）：模糊问题澄清、未开通路线选择或高风险工具确认。 */
export interface Confirmation {
  /** 向用户提出的问题或确认说明。 */
  prompt: string
  /** 可选项；也可自由输入。高风险工具确认时选项可为允许/拒绝两项。 */
  options: ConfirmationOption[]
  /**
   * 确认类型（契约扩展）：clarification 普通澄清、
   * tool 高风险工具确认、local 本地工作区动作（消息内
   * 提示点执行/取消，不弹窗）；未下发时按 toolConfirmation
   * 是否存在与选项标识推断（见 isToolConfirmation）。
   */
  kind?: 'clarification' | 'tool' | 'local'
  /** 高风险工具确认明细，kind 为 tool 时有。 */
  toolConfirmation?: ToolConfirmation
  /** 本地工作区动作明细，kind 为 local 时有。 */
  localAction?: LocalAction
}

/**
 * 判断待确认内容是否为高风险工具确认：显式 kind 为 tool、
 * 带 toolConfirmation 明细、或选项含允许/拒绝工具标识时算。
 * 普通澄清确认不弹窗、仍走消息内选项承接，避免打扰。
 * @param confirmation 待确认内容，可缺省。
 * @returns 是高风险工具确认返回 true。
 */
export function isToolConfirmation(
  confirmation: Confirmation | null | undefined,
): boolean {
  if (!confirmation) return false
  if (confirmation.kind === 'tool' || confirmation.toolConfirmation) return true
  // ids：选项标识集合，兼容服务端只下发选项的旧口径
  const ids = new Set(confirmation.options.map((option) => option.id))
  return ids.has('approve_tool') || ids.has('reject_tool')
}

/**
 * 取高风险工具确认明细：服务端只下发选项时用 prompt 与
 * 选项组装最小明细（confirmationId 用选项标识承接），
 * 弹窗不空白、不编造插件与参数。
 * @param confirmation 待确认内容。
 * @returns 工具确认明细；非工具确认返回 null。
 */
export function toolConfirmationOf(
  confirmation: Confirmation | null | undefined,
): ToolConfirmation | null {
  if (!isToolConfirmation(confirmation) || !confirmation) return null
  if (confirmation.toolConfirmation) return confirmation.toolConfirmation
  return {
    confirmationId: 'approve_tool',
    toolName: confirmation.prompt,
  }
}

/** 回答出处（契约 Source）：第一版普通聊天不伪造出处。 */
export interface MessageSource {
  /** 来源类型：document 企业资料、web 联网网页。 */
  kind: 'document' | 'web'
  /** 来源标题，展示在回答下方供核对。 */
  title: string
  /** 企业资料标识，kind 为 document 时有。 */
  documentId?: string
  /** 出处所在页码，分页文档才有。 */
  page?: number
  /** 来源链接，kind 为 web 时有。 */
  url?: string
  /** 引用片段快照，可选。 */
  snippet?: string
  /** 该资料图片/表格摘要是否尚未生成完：true 时回答下明示可能不完整，
   * 不冒充完整（MinerU 对接双透明口径）；摘要完成或非资料出处时省略/false。 */
  summaryIncomplete?: boolean
}

/** 提问附件（契约 ChatAttachment）：先上传后绑定，不自动进入企业知识库。 */
export interface ChatAttachment {
  /** 附件唯一标识，发送消息时以 attachmentIds 引用。 */
  id: string
  /** 文件名，含扩展名。 */
  name: string
  /** 文件大小，字节。 */
  size: number
  /** 服务端识别的 MIME 类型。 */
  mimeType?: string
  /** 附件类别。 */
  category: AttachmentCategory
  /** 解析状态：ready 可分析、pending_parse 待解析、not_parsed 暂未解析、failed 失败。 */
  parseStatus: AttachmentParseStatus
  /** 分析方式：text 文本提取、static_text 静态文本解读、none 第一版不分析。 */
  analysisMode: AttachmentAnalysisMode
  /** 是否隔离：可执行文件为 true，只静态解读，绝不执行。 */
  quarantined: boolean
  /** 是否已有可供模型分析的提取文本；正文不通过接口下发。 */
  extractedTextAvailable?: boolean
  /** 提取文本是否因超过上限被截断；为 true 时须提示只分析前一部分。 */
  extractedTextTruncated?: boolean
  /** 未绑定附件过期时间；绑定后省略。 */
  expiresAt?: string
  /** 解析失败或暂未解析的可展示原因。 */
  parseMessage?: string
  /** 已绑定会话标识；上传后尚未发送时省略。 */
  conversationId?: string
  /** 已绑定用户消息标识；上传后尚未发送时省略。 */
  messageId?: string
  /** 上传时间，ISO 8601 带时区。 */
  createdAt?: string
}

/** 会话中的一条消息（契约 Message）：用户提问与 AI 回答共用。 */
export interface ChatMessage {
  /** 消息唯一标识，评分、重新生成、修改问题与订阅流都以此定位。 */
  id: string
  /** 所属会话标识。 */
  conversationId: string
  /** 发送方：user 员工本人、assistant 随应AI。 */
  role: MessageRole
  /** 消息正文，Markdown 文本；渲染时转义显示不执行其中代码。 */
  content: string
  /** 回答状态，仅 assistant 有。 */
  status?: MessageStatus
  /** 父消息标识：回答指向提问，重新生成指向原回答，修改提问指向原提问。 */
  parentMessageId?: string
  /** 是否已被新分支替代；默认历史只返回 false。 */
  isSuperseded: boolean
  /** 实际生成模型标识，仅 assistant 有；未调用模型时省略。 */
  modelId?: string
  /** 本次是否真实启用深度思考。 */
  deepThinking?: boolean
  /** 本地累积的真实思考内容，仅深度思考流式下发，不落库；刷新后省略。 */
  reasoningContent?: string
  /** 本次发送时智能搜索开关状态；选中不等于已经联网。 */
  smartSearch?: boolean
  /** 意图路由结果；用户消息和尚未路由的生成中回答可省略。 */
  route?: RouteResult
  /** 待用户选择或确认内容；高风险工具确认时 kind 为 tool。 */
  confirmation?: Confirmation
  /** 本次回答的工具调用过程（契约扩展）；未调用工具时缺省。 */
  toolCalls?: ToolCallInfo[]
  /** 回答引用出处；第一版普通聊天不伪造。 */
  sources?: MessageSource[]
  /** 本次回答是否用到摘要未完成资料：true 时回答下明示
   * 「该资料图片/表格摘要生成中，回答可能不完整」；未用到或
   * 知识库检索未接入时省略/false，界面不显示提示。 */
  summaryIncomplete?: boolean
  /** 提问时上传的附件，仅 user 消息有。 */
  attachments?: ChatAttachment[]
  /** 员工评分 0 到 10 分，未评分时省略；0 分与未评分严格区分。 */
  rating?: number
  /** 可选纠错反馈，未填写时省略。 */
  feedback?: string
  /** 失败错误码，仅 failed 回答有。 */
  errorCode?: string | undefined
  /** 可展示失败原因，仅 failed 回答有。 */
  errorMessage?: string | undefined
  /** 发送时间，ISO 8601 带时区。 */
  createdAt: string
  /** 来源端：desktop/web/mobile；AI 回答记为触发提问的端。 */
  platform: 'desktop' | 'web' | 'mobile'
}

/** 会话列表响应（契约 GET /conversations）：页码分页信息加本页条目。 */
export interface ConversationPage {
  /** 符合筛选条件的总条数。 */
  total: number
  /** 当前页码，从 1 开始。 */
  page: number
  /** 本页每页条数。 */
  pageSize: number
  /** 本页会话条目，按最近消息时间倒序。 */
  items: Conversation[]
}

/** 消息历史响应（契约 GET /conversations/{id}/messages）：游标分页，页内正序。 */
export interface MessagePage {
  /** 下一页游标；hasMore 为 false 时省略，前端原样传回且不解析。 */
  nextCursor?: string
  /** 是否还有更早消息。 */
  hasMore: boolean
  /** 本页消息，页内按时间正序。 */
  items: ChatMessage[]
}

/** 发送/修改问题请求（契约 SendMessageRequest）。 */
export interface SendMessageRequest {
  /** 提问正文，至少一个字符。 */
  content: string
  /** 选用的模型标识，来自模型列表。 */
  modelId: string
  /** 客户端幂等键，本次发送唯一；网络重试必须原样复用。 */
  clientRequestId: string
  /** 深度思考开关；仅模型支持时可开启。 */
  deepThinking?: boolean
  /** 智能搜索开关；true 表示允许联网搜索。 */
  smartSearch?: boolean
  /** 本地权限档位；第一版只记界面状态与审计。 */
  permissionMode?: PermissionMode
  /** 工作区名称；本地路径不上传，只记名称。 */
  workspaceName?: string
  /** 提问附件标识列表，一条消息最多 5 个。 */
  attachmentIds?: string[]
  /** 承接的待确认回答标识。 */
  replyToMessageId?: string
  /** 选中的待确认选项标识。 */
  confirmationOptionId?: string
}

/** 发送/修改问题响应：已落库用户消息、生成中回答与回答标识。 */
export interface SendMessageResult {
  /** 已落库的用户提问消息。 */
  userMessage: ChatMessage
  /** 已创建的生成中回答消息。 */
  assistantMessage: ChatMessage
  /** 本次回答消息标识，订阅流与停止生成都以此定位。 */
  assistantMessageId: string
}

/** 重新生成请求（契约 RegenerateMessageRequest）：幂等键必填，选项可选覆盖。 */
export interface RegenerateMessageRequest {
  /** 客户端幂等键，本次重新生成唯一；网络重试必须原样复用。 */
  clientRequestId: string
  /** 换一个模型重新生成，不传沿用原模型。 */
  modelId?: string
  /** 是否深度思考，不传沿用原回答选项。 */
  deepThinking?: boolean
  /** 是否允许智能搜索，不传沿用原回答选项。 */
  smartSearch?: boolean
  /** 本地权限档位，不传沿用原回答选项。 */
  permissionMode?: PermissionMode
  /** 工作区名称，不传沿用原回答选项。 */
  workspaceName?: string
}

/** 重新生成响应：新生成中回答与新回答标识。 */
export interface RegenerateMessageResult {
  /** 新创建的生成中回答消息。 */
  assistantMessage: ChatMessage
  /** 新回答消息标识。 */
  assistantMessageId: string
}

/** 回答流事件（契约 StreamEvent）：SSE 每条事件 data 的 JSON 结构。 */
export interface StreamEvent {
  /** 事件序号，同一回答内从 1 递增；断线重连以 Last-Event-ID 承接。 */
  eventId: number
  /** 回答消息标识。 */
  messageId: string
  /** 事件类型：固定七种。 */
  type: StreamEventType
  /** 意图路由结果，started/tool_progress/waiting_confirmation/completed 可带。 */
  route?: RouteResult
  /** 阶段代码。 */
  stage?: StreamStage
  /** 阶段展示文案。 */
  progressLabel?: string
  /** 正文增量，仅 delta 事件有。 */
  text?: string
  /** 思考增量原文，仅深度思考真实推理时有，前端拼接后折叠展示。 */
  reasoningText?: string
  /** 正文快照，事件过期重连时校正本地拼接结果。 */
  snapshotText?: string
  /** 出处列表，仅 sources 事件有。 */
  sources?: MessageSource[]
  /** 待确认内容，仅 waiting_confirmation 事件有。 */
  confirmation?: Confirmation
  /** 高风险工具确认明细（契约扩展），waiting_confirmation 时也可直接下发。 */
  toolConfirmation?: ToolConfirmation
  /** 工具调用过程（契约扩展），tool_progress 事件下发当前调用。 */
  toolCall?: ToolCallInfo
  /** 完整消息，completed 与 error 事件带落库后的最终形态。 */
  message?: ChatMessage
  /** 错误码，仅 error 事件有。 */
  code?: string
  /** 可展示错误提示，仅 error 事件有。 */
  errorMessage?: string
  /** 是否可重新生成或切换模型重试，仅 error 事件有。 */
  retryable?: boolean
}

/** 创建分享请求（契约 POST /conversations/{id}/shares 请求体）。 */
export interface CreateShareRequest {
  /** 可见范围：internal 企业内部（打开须登录本企业账号），public 公开链接（无需登录）。 */
  visibility: ShareVisibility
  /** 有效期天数，只许 1、7、30；不传为长期有效（仍可手动撤销）。 */
  expiresInDays?: ShareExpiresInDays
}

/** 分享链接条目（契约 Share）：分享的是创建时刻的对话快照，之后的新消息不出现在分享里。 */
export interface Share {
  /** 分享唯一标识，撤销时以此定位。 */
  id: string
  /** 被分享的会话标识。 */
  conversationId: string
  /** 可见范围：internal 企业内部（须登录），public 公开链接（可发客户）。 */
  visibility: ShareVisibility
  /** 分享链接完整地址，直接复制发送。 */
  url: string
  /** 状态：active 有效、expired 已过期、revoked 已撤销。 */
  status: ShareStatus
  /** 过期时间，ISO 8601 带时区；长期有效时省略。 */
  expiresAt?: string
  /** 创建时间，ISO 8601 带时区。 */
  createdAt: string
  /** 创建来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: 'desktop' | 'web' | 'mobile'
}

/**
 * 会话列表查询入参（GET /conversations）：kind/keyword 可选，
 * page 从 1 开始，pageSize 只许契约枚举 10/20/30/50/100。
 */
export interface ListConversationsInput {
  /** 按类型筛选，不传返回全部。 */
  kind?: ConversationKind
  /** 标题搜索关键词。 */
  keyword?: string
  /** 页码，从 1 开始。 */
  page?: number
  /** 每页条数。 */
  pageSize?: 10 | 20 | 30 | 50 | 100
}

/**
 * 把会话列表查询入参拼成查询串：只带实际传入的字段，
 * keyword 去首尾空格后为空时不带，避免服务端按空词过滤出意外结果。
 * @param input 会话列表查询入参。
 * @returns 以 ? 开头的查询串；无参数时为空串。
 */
function conversationQuery(input: ListConversationsInput): string {
  /** params：实际要发送的查询参数集合。 */
  const params = new URLSearchParams()
  if (input.kind) params.set('kind', input.kind)
  /** keyword：去首尾空格后的标题搜索词。 */
  const keyword = input.keyword?.trim()
  if (keyword) params.set('keyword', keyword)
  if (input.page) params.set('page', String(input.page))
  if (input.pageSize) params.set('pageSize', String(input.pageSize))
  /** query：编码后的查询串本体，不含问号。 */
  const query = params.toString()
  return query ? `?${query}` : ''
}

/**
 * 会话列表（GET /conversations）：当前用户会话按最近消息时间倒序，
 * 已逻辑删除的不出现；keyword 只按标题搜索。
 * @param input 类型、关键词与分页入参。
 * @returns 页码分页信息与本页会话。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function listConversations(
  input: ListConversationsInput = {},
): Promise<ConversationPage> {
  return apiFetch<ConversationPage>(`/conversations${conversationQuery(input)}`)
}

/**
 * 新建会话（POST /conversations）：创建空会话，标题缺省由首条提问截断生成。
 * @param kind 会话类型：chat 聊天、task 任务。
 * @param title 可选标题，最长 100 字；不传由服务端后续生成。
 * @returns 已创建会话。
 * @throws ApiError：400 参数不合法、401 登录失效。
 */
export async function createConversation(
  kind: ConversationKind,
  title?: string,
): Promise<Conversation> {
  return apiFetch<Conversation>('/conversations', {
    method: 'POST',
    body: JSON.stringify({ kind, ...(title ? { title } : {}) }),
  })
}

/**
 * 会话详情（GET /conversations/{conversationId}）：含任务状态、最近模型、
 * 生成中回答标识与上下文摘要状态，供刷新后恢复界面。
 * @param conversationId 会话标识。
 * @returns 会话详情。
 * @throws ApiError：404 非本人或不存在、401 登录失效。
 */
export async function getConversation(conversationId: string): Promise<Conversation> {
  return apiFetch<Conversation>(`/conversations/${encodeURIComponent(conversationId)}`)
}

/**
 * 重命名会话（PATCH /conversations/{conversationId}）：标题去空格后 1–100 字由调用方先校验，
 * 服务端再次校验。
 * @param conversationId 会话标识。
 * @param title 新标题。
 * @returns 重命名后的会话。
 * @throws ApiError：400 标题不合法、404 非本人或不存在。
 */
export async function renameConversation(
  conversationId: string,
  title: string,
): Promise<Conversation> {
  return apiFetch<Conversation>(`/conversations/${encodeURIComponent(conversationId)}`, {
    method: 'PATCH',
    body: JSON.stringify({ title }),
  })
}

/**
 * 删除会话（DELETE /conversations/{conversationId}）：服务端逻辑删除，
 * 有回答生成中时先停止再删除。
 * @param conversationId 会话标识。
 * @throws ApiError：404 非本人或不存在、401 登录失效。
 */
export async function deleteConversation(conversationId: string): Promise<void> {
  await apiFetch<void>(`/conversations/${encodeURIComponent(conversationId)}`, {
    method: 'DELETE',
  })
}

/**
 * 查看本人会话上下文摘要（GET /conversations/{id}/context-summary）：
 * 第一版只读；未压缩、生成中、失效或失败时仍返回状态，正文可省略。
 * @param conversationId 会话标识。
 * @returns 摘要状态与可用时的结构化正文。
 * @throws ApiError：404 非本人或不存在、401 登录失效。
 */
export async function getContextSummary(conversationId: string): Promise<ContextSummaryDetail> {
  return apiFetch<ContextSummaryDetail>(
    `/conversations/${encodeURIComponent(conversationId)}/context-summary`,
  )
}

/**
 * 消息历史（GET /conversations/{id}/messages）：首次不传 cursor 返回最新一页，
 * 上滚时原样传回 nextCursor 取更早消息；只返回当前有效分支。
 * @param conversationId 会话标识。
 * @param cursor 上一页返回的游标；首次省略。
 * @param limit 每页条数，契约 1–200、缺省 50。
 * @returns 游标分页信息与本页消息（页内正序）。
 * @throws ApiError：404 非本人或不存在、401 登录失效。
 */
export async function listMessages(
  conversationId: string,
  cursor?: string,
  limit = 50,
): Promise<MessagePage> {
  /** params：游标分页查询参数，cursor 原样传回不解析。 */
  const params = new URLSearchParams({ limit: String(limit) })
  if (cursor) params.set('cursor', cursor)
  return apiFetch<MessagePage>(
    `/conversations/${encodeURIComponent(conversationId)}/messages?${params.toString()}`,
  )
}

/**
 * 发送消息（POST /conversations/{id}/messages，两步 SSE 第一步）：
 * 服务端保存用户消息、绑定附件并创建生成中回答，返回 202；
 * 调用方随后订阅 assistantMessageId 的回答流。
 * @param conversationId 会话标识。
 * @param input 提问、模型、幂等键与发送选项，见 SendMessageRequest。
 * @returns 用户消息、生成中回答与回答标识。
 * @throws ApiError：400 参数/模型/附件不合法、404 会话不存在、409 同会话已有回答生成中。
 */
export async function sendMessage(
  conversationId: string,
  input: SendMessageRequest,
): Promise<SendMessageResult> {
  return apiFetch<SendMessageResult>(
    `/conversations/${encodeURIComponent(conversationId)}/messages`,
    { method: 'POST', body: JSON.stringify(input) },
  )
}

/**
 * 停止生成（POST /messages/{messageId}/stop）：服务端取消生成任务并保留已生成部分；
 * 接口幂等，已完成/已停止/已失败时返回当前消息。
 * @param messageId 正在生成的回答消息标识。
 * @returns 停止后的消息。
 * @throws ApiError：404 非本人或不存在、401 登录失效。
 */
export async function stopMessage(messageId: string): Promise<ChatMessage> {
  return apiFetch<ChatMessage>(`/messages/${encodeURIComponent(messageId)}/stop`, {
    method: 'POST',
  })
}

/**
 * 重新生成回答（POST /messages/{messageId}/regenerate）：
 * 新回答替代旧回答展示，旧回答保留追溯；调用方订阅新回答流。
 * @param messageId 要重新生成的回答消息标识。
 * @param input 幂等键与可选覆盖选项。
 * @returns 新生成中回答与新回答标识。
 * @throws ApiError：409 原回答或同会话其他回答生成中、400 选项不合法、404 不存在。
 */
export async function regenerateMessage(
  messageId: string,
  input: RegenerateMessageRequest,
): Promise<RegenerateMessageResult> {
  return apiFetch<RegenerateMessageResult>(
    `/messages/${encodeURIComponent(messageId)}/regenerate`,
    { method: 'POST', body: JSON.stringify(input) },
  )
}

/**
 * 修改问题再发（POST /messages/{messageId}/edit）：新问答替代原问答分支，
 * 原问答保留追溯；调用方订阅新回答流。
 * @param messageId 要修改的用户提问消息标识。
 * @param input 修改后提问、模型、幂等键与发送选项。
 * @returns 修改后用户消息、生成中回答与回答标识。
 * @throws ApiError：409 同会话已有回答生成中、400 参数不合法、404 不存在。
 */
export async function editMessage(
  messageId: string,
  input: SendMessageRequest,
): Promise<SendMessageResult> {
  return apiFetch<SendMessageResult>(`/messages/${encodeURIComponent(messageId)}/edit`, {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 给回答评分（PUT /messages/{messageId}/rating）：0–10 分，
 * 纠错反馈可选且不强制；重复评分以最后一次为准。
 * @param messageId 被评分的回答消息标识。
 * @param score 评分，0 到 10 分。
 * @param feedback 可选纠错反馈，最长 500 字；不传或空串表示未填写。
 * @returns 评分后的消息。
 * @throws ApiError：409 当前状态不可评分、400 分数/反馈不合法、404 不存在。
 */
export async function rateMessage(
  messageId: string,
  score: number,
  feedback?: string,
): Promise<ChatMessage> {
  return apiFetch<ChatMessage>(`/messages/${encodeURIComponent(messageId)}/rating`, {
    method: 'PUT',
    body: JSON.stringify({ score, ...(feedback ? { feedback } : {}) }),
  })
}

/**
 * 上传提问附件（POST /chat/attachments）：先上传后绑定，附件只归上传者，
 * 不自动进入企业知识库；发送消息带 attachmentIds 时服务端再校验并绑定。
 * @param file 用户选择的文件；第一版文本类可分析，图片/Office/PDF 暂未解析，
 * 可执行文件只静态解读绝不执行。
 * @param onProgress 可选真实上传进度回调。
 * @returns 上传成功附件，含类别、解析状态、分析方式与截断标记。
 * @throws ApiError：400 类型不支持或超过大小上限、401 登录失效、status 0 网络不可达。
 */
export async function uploadChatAttachment(
  file: File,
  onProgress?: TransferProgressCallback,
): Promise<ChatAttachment> {
  /** form：multipart 表单，契约字段名固定为 file。 */
  const form = new FormData()
  form.append('file', file)
  return apiUpload<ChatAttachment>('/chat/attachments', form, 'POST', onProgress)
}

/**
 * 解析一个 SSE 事件块（以空行分隔的 id/event/data 行组）：
 * 注释行（以冒号开头的心跳）忽略；多行 data 以换行拼接后按 JSON 解析；
 * event 行只作校验参考，业务类型以 data.type 为准。无 data 或 JSON 不合法返回 null，
 * 不让一条坏事件拖垮整条流。
 * @param block 单个 SSE 事件块文本，不含末尾空行。
 * @returns 解析出的 StreamEvent；心跳、空块或坏数据为 null。
 */
export function parseSseBlock(block: string): StreamEvent | null {
  /** dataLines：本事件块全部 data 行内容，按 SSE 规范以换行拼接。 */
  const dataLines: string[] = []
  for (const line of block.split(/\r?\n/)) {
    // 心跳注释行与空行不承载业务事件
    if (!line || line.startsWith(':')) continue
    if (line.startsWith('data:')) {
      // data 后单个空格是规范分隔符，去掉它保留 JSON 本体
      dataLines.push(line.slice(5).replace(/^ /, ''))
    }
  }
  if (!dataLines.length) return null
  try {
    /** event：data JSON 解析结果，按契约 StreamEvent 形态使用。 */
    const event = JSON.parse(dataLines.join('\n')) as StreamEvent
    // 最小形态校验：缺事件序号、消息标识或类型的数据不进入业务层
    if (
      typeof event.eventId !== 'number' ||
      typeof event.messageId !== 'string' ||
      typeof event.type !== 'string'
    ) {
      return null
    }
    return event
  } catch {
    return null
  }
}

/**
 * 订阅回答流一轮（GET /messages/{messageId}/stream，两步 SSE 第二步）：
 * 带鉴权 fetch 读取 text/event-stream，逐块解析并回调事件；
 * 断线重连由调用方按退避再次调用本函数并传 lastEventId 续推。
 * 本函数只跑一轮连接：流正常关闭、终态事件后关闭或网络中断都会返回/抛错，
 * 是否重连由 store 按消息终态与主动 abort 状态决定。
 * @param messageId 回答消息标识。
 * @param lastEventId 已收到的最后事件序号；大于 0 时以 Last-Event-ID 头传给服务端续推。
 * @param signal 主动断开订阅的取消信号；断开不等于停止服务端生成。
 * @param onEvent 每条业务事件的回调，按 eventId 递增顺序调用。
 * @returns 本轮最后收到的事件序号；未收到任何事件时为传入的 lastEventId。
 * @throws ApiError：401 登录失效、404 非本人或不存在、status 0 网络不可达或主动 abort。
 */
export async function subscribeMessageStream(
  messageId: string,
  lastEventId: number,
  signal: AbortSignal,
  onEvent: (event: StreamEvent) => void,
): Promise<number> {
  /** response：已校验 2xx 的 SSE 原始响应，响应体逐块读取。 */
  const response = await apiFetchStream(`/messages/${encodeURIComponent(messageId)}/stream`, {
    signal,
    headers: lastEventId > 0 ? { 'Last-Event-ID': String(lastEventId) } : {},
  })
  if (!response.body) return lastEventId
  /** reader：响应体流读取器。 */
  const reader = response.body.getReader()
  /** decoder：UTF-8 增量解码器，跨块多字节字符不乱码。 */
  const decoder = new TextDecoder()
  /** buffer：尚未凑齐空行分隔的 SSE 文本残片。 */
  let buffer = ''
  /** latest：本轮已确认的最后事件序号，返回给调用方作重连断点。 */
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
      /** event：解析出的业务事件，心跳或坏数据为 null。 */
      const event = parseSseBlock(block)
      if (event) {
        latest = Math.max(latest, event.eventId)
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
    /** event：残片解析出的最后一条业务事件。 */
    const event = parseSseBlock(buffer)
    if (event) {
      latest = Math.max(latest, event.eventId)
      onEvent(event)
    }
  }
  return latest
}

/**
 * 创建分享链接（POST /conversations/{id}/shares）：分享创建时刻的对话快照，
 * 服务端创建时重新判权并记审计（含来源端与可见范围）；internal 打开须登录
 * 本企业账号且只能看其本来有权看的内容，public 无需登录。
 * @param conversationId 被分享的会话标识。
 * @param input 可见范围与可选有效期天数，见 CreateShareRequest。
 * @returns 已创建分享，含可直接复制发送的完整链接 url。
 * @throws ApiError：400 参数不合法、401 登录失效、403 管理员已关闭公开分享、
 * 404 非本人或会话不存在。
 */
export async function createShare(
  conversationId: string,
  input: CreateShareRequest,
): Promise<Share> {
  return apiFetch<Share>(`/conversations/${encodeURIComponent(conversationId)}/shares`, {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 本会话的分享列表（GET /conversations/{id}/shares）：含已过期与已撤销条目，
 * 界面据 status 展示状态、只对 active 条目提供复制与撤销。
 * @param conversationId 会话标识。
 * @returns 分享条目列表（已解包契约响应的 items 数组）。
 * @throws ApiError：401 登录失效、404 非本人或会话不存在。
 */
export async function listShares(conversationId: string): Promise<Share[]> {
  /** result：契约响应体，条目在 items 数组里。 */
  const result = await apiFetch<{ items: Share[] }>(
    `/conversations/${encodeURIComponent(conversationId)}/shares`,
  )
  return result.items ?? []
}

/**
 * 撤销分享（DELETE /shares/{shareId}）：撤销后链接立即失效，
 * 服务端记录逻辑删除保留审计。
 * @param shareId 要撤销的分享标识。
 * @throws ApiError：401 登录失效、404 非本人或分享不存在。
 */
export async function revokeShare(shareId: string): Promise<void> {
  await apiFetch<void>(`/shares/${encodeURIComponent(shareId)}`, { method: 'DELETE' })
}

/**
 * 导出对话（GET /conversations/{id}/export?format=...）：服务端导出前重新判权
 * 并记审计（含来源端与格式），返回文件流；经 apiFetchBlob 带 Authorization 与
 * X-Client-Platform 头下载，保存文件名由调用方决定（a 标签直链带不了鉴权头）。
 * @param conversationId 要导出的会话标识。
 * @param format 导出格式：markdown、pdf 或 docx。
 * @param onProgress 可选真实下载进度回调。
 * @returns 导出文件内容 blob，类型沿用服务端 Content-Type。
 * @throws ApiError：400 格式不合法、401 登录失效、404 非本人或会话不存在、
 * status 0 服务端不可达。
 */
export async function exportConversation(
  conversationId: string,
  format: ExportFormat,
  onProgress?: TransferProgressCallback,
): Promise<Blob> {
  return apiFetchBlob(
    `/conversations/${encodeURIComponent(conversationId)}/export?format=${encodeURIComponent(format)}`,
    {},
    onProgress,
  )
}

/**
 * 提交高风险工具确认结果
 * （POST /messages/{messageId}/tool-confirmations/{confirmationId}，
 * 插件域扩展接口）：用户点允许才执行该工具、拒绝则不执行，
 * 逐次确认不记住选择。服务端若仍走旧的确认选项承接口径
 * （404/405），调用方回落 confirmationOptionId 发送，
 * 两条口径只走一条、不重复执行。
 * @param messageId 带待确认内容的回答消息标识。
 * @param confirmationId 本次确认标识，服务端下发原样传回。
 * @param approved true 允许执行、false 拒绝。
 * @returns 服务端返回的更新后回答消息；无响应体时为 undefined。
 * @throws ApiError：404 确认不存在/已过期或接口未实现、
 *         409 已处理、401 登录失效。
 */
export async function resolveToolConfirmation(
  messageId: string,
  confirmationId: string,
  approved: boolean,
): Promise<ChatMessage | undefined> {
  return apiFetch<ChatMessage | undefined>(
    `/messages/${encodeURIComponent(messageId)}/tool-confirmations/${encodeURIComponent(confirmationId)}`,
    {
      method: 'POST',
      body: JSON.stringify({ approved }),
    },
  )
}

/**
 * 本地工具执行后回写终态（POST /messages/{messageId}/local-confirmation）：
 * 桌面端已执行或取消后调用，服务端清确认并把任务状态置 completed，
 * 左侧列表不再停在待确认。
 * @param messageId 带本地待确认的回答消息标识。
 * @param approved true 本地已执行、false 已取消。
 * @returns 服务端返回的更新后回答消息。
 */
export async function resolveLocalConfirmation(
  messageId: string,
  approved: boolean,
): Promise<ChatMessage | undefined> {
  return apiFetch<ChatMessage | undefined>(
    `/messages/${encodeURIComponent(messageId)}/local-confirmation`,
    { method: 'POST', body: JSON.stringify({ approved }) },
  )
}
