/**
 * 聊天/任务 store：服务端会话、消息历史与回答流的唯一状态来源。
 *
 * 职责：会话列表/搜索/新建/详情/重命名/删除、消息游标历史、发送、
 * 带鉴权 SSE 订阅与断线重连、停止、重新生成、修改问题、评分和摘要查看。
 * 页面只渲染这里的状态并转发用户动作，不直接拼接口地址、不处理令牌。
 * 切换会话只断开本地订阅，不停止服务端生成；切回时按生成中回答标识恢复。
 * 发送、重新生成、修改问题都带客户端幂等键，网络失败后原样重试复用同一键，
 * 避免重复落库与重复调用模型。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { ApiError } from '@/lib/api/client'
import {
  createConversation,
  isToolConfirmation,
  resolveToolConfirmation,
  toolConfirmationOf,
  deleteConversation,
  editMessage,
  getContextSummary,
  getConversation,
  listConversations,
  listMessages,
  rateMessage,
  regenerateMessage,
  renameConversation,
  sendMessage,
  stopMessage,
  subscribeMessageStream,
  type ChatMessage,
  type ContextSummaryDetail,
  type Conversation,
  type ConversationKind,
  type PermissionMode,
  type Confirmation,
  type RouteResult,
  type StreamEvent,
  type ToolConfirmation,
} from '@/lib/api/chat'
import { useAuthStore } from '@/features/auth/store'
import { useModelsStore } from './modelStore'

/** 会话条目别名：与契约 Conversation 同形，供会话列表组件引用。 */
export type Conv = Conversation
/** 消息别名：与契约 ChatMessage 同形，供聊天页引用。 */
export type Msg = ChatMessage

/** 发送选项：输入框工具行与模型选择组装后交给 store，再补幂等键组装契约请求。 */
export interface ChatSendOptions {
  /** 本次选用模型标识，来自可用模型列表。 */
  modelId: string
  /** 是否真实启用深度思考；仅模型支持时输入框才允许选中。 */
  deepThinking: boolean
  /** 是否选中智能搜索；选中才允许服务端联网。 */
  smartSearch: boolean
  /** 本地权限档位；第一版只记界面状态与审计。 */
  permissionMode: PermissionMode
  /** 工作区名称；本地路径不上传。 */
  workspaceName: string
  /** 已真实上传成功的附件标识列表。 */
  attachmentIds: string[]
  /** 修改问题时原用户消息标识；普通发送不传。 */
  editMessageId?: string | undefined
  /** 承接的待确认回答标识；点选确认选项时传。 */
  replyToMessageId?: string
  /** 选中的待确认选项标识；自由输入时不传。 */
  confirmationOptionId?: string
}

/** 未确认成功的发送/重新生成请求：同签名重试复用幂等键，避免重复落库。 */
interface PendingRequest {
  /** 请求签名：会话、动作、目标消息与请求内容拼成的稳定字符串。 */
  signature: string
  /** 客户端幂等键，8–64 字。 */
  clientRequestId: string
}

/**
 * 生成客户端幂等键：优先 crypto.randomUUID，旧环境回落时间戳加随机数；
 * 带 req_ 前缀且不超过契约 64 字上限。
 * @returns 本次请求唯一的幂等键。
 */
function makeClientRequestId(): string {
  /** uuid：随机 UUID 去连字符后的唯一串。 */
  const uuid =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID().replaceAll('-', '')
      : `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 18)}`
  return `req_${uuid.slice(0, 32)}`
}

/**
 * 可中断等待：SSE 退避期间切换/删除会话时立即结束，不让旧订阅继续重连。
 * @param ms 等待毫秒数。
 * @param signal 当前订阅取消信号。
 * @returns 等待完成或取消时 resolve，取消不抛错。
 */
function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve()
      return
    }
    /** timer：退避定时器句柄，取消时清除。 */
    const timer = setTimeout(resolve, ms)
    signal.addEventListener(
      'abort',
      () => {
        clearTimeout(timer)
        resolve()
      },
      { once: true },
    )
  })
}

/** 聊天 store 本体：ref 为 state、computed 为 getter、函数为 action。 */
export const useChatStore = defineStore('chat', () => {
  /** 会话列表：服务端按最近消息时间倒序，搜索时为 keyword 过滤结果。 */
  const convs = ref<Conversation[]>([])
  /** 当前打开会话详情；搜索过滤掉当前会话时仍保留，不丢消息流。 */
  const currentConversation = ref<Conversation | null>(null)
  /** 当前会话消息流：只含当前有效分支，按时间正序。 */
  const messages = ref<ChatMessage[]>([])
  /** 当前搜索关键词：服务端只按标题匹配。 */
  const keyword = ref('')
  /** 无当前会话时欢迎区待新建类型。 */
  const pendingKind = ref<ConversationKind>('chat')
  /** 会话列表加载中标记。 */
  const listLoading = ref(false)
  /** 当前会话消息加载中标记。 */
  const messagesLoading = ref(false)
  /** 更早历史加载中标记，防重复请求同一游标。 */
  const olderLoading = ref(false)
  /** 新建会话请求进行中标记，防重复创建空会话。 */
  const creating = ref(false)
  /** 发送/重新生成/修改问题请求进行中标记。 */
  const sending = ref(false)
  /** 停止生成请求进行中标记。 */
  const stopping = ref(false)
  /** 是否已完成首次初始化；重复进入只刷新列表。 */
  const initialized = ref(false)
  /** 是否还有更早消息。 */
  const hasMore = ref(false)
  /** 下一页游标，不透明字符串原样传回。 */
  const nextCursor = ref<string | undefined>(undefined)
  /** 当前生成阶段文案，来自 SSE progressLabel/route.statusLabel。 */
  const progressLabel = ref('')
  /** 当前生成路线，来自 SSE route。 */
  const currentRoute = ref<RouteResult | null>(null)
  /** 最近一次流订阅错误原始消息；不把回答误标失败。 */
  const streamError = ref('')
  /** 已提交结果的工具确认标识集合：提交后弹窗立即关闭，不等服务端事件校正。 */
  const resolvedToolConfirmations = ref<Set<string>>(new Set())
  /** 工具确认提交进行中标记：期间禁用弹窗按钮防重复提交。 */
  const toolConfirming = ref(false)
  /** 打开会话序号：快速切换只认最后一次结果。 */
  let openSeq = 0
  /** 当前 SSE 订阅取消控制器。 */
  let streamController: AbortController | null = null
  /** 当前 SSE 订阅序号：旧订阅迟到事件不写入新会话。 */
  let streamSeq = 0
  /** 每条回答最后收到的事件序号：重连断点与去重依据。 */
  const lastEventIds = new Map<string, number>()
  /** 未确认成功请求的幂等记录；成功后清空。 */
  let pendingRequest: PendingRequest | null = null

  /** 当前会话标识；无当前会话时为空串。 */
  const currentId = computed(() => currentConversation.value?.id ?? '')
  /** 当前模式：有会话按 kind，无会话按待新建类型。 */
  const mode = computed<ConversationKind>(
    () => currentConversation.value?.kind ?? pendingKind.value,
  )
  /** 当前生成中回答标识：优先会话详情，其次消息流 generating 回答。 */
  const generatingMessageId = computed(
    () =>
      currentConversation.value?.generatingMessageId ??
      messages.value.find((m) => m.role === 'assistant' && m.status === 'generating')?.id ??
      '',
  )
  /** 当前会话是否有回答生成中。 */
  const generating = computed(() => Boolean(generatingMessageId.value))
  /**
   * 当前待处理的高风险工具确认：消息流中最新一条带工具确认
   * 且尚未提交结果的回答。逐次确认——每次工具调用单独弹窗，
   * 不记住上次选择；普通澄清确认不进这里、仍消息内点选。
   */
  const pendingToolConfirmation = computed<{
    /** 带待确认内容的回答消息。 */
    message: ChatMessage
    /** 待确认内容原文。 */
    confirmation: Confirmation
    /** 工具确认明细（插件/工具/参数摘要/影响）。 */
    detail: ToolConfirmation
  } | null>(() => {
    // 从最新消息往前找第一条未处理的工具确认
    for (let i = messages.value.length - 1; i >= 0; i -= 1) {
      // message：当前检查的回答消息
      const message = messages.value[i]
      if (!message?.confirmation || !isToolConfirmation(message.confirmation)) continue
      // detail：工具确认明细
      const detail = toolConfirmationOf(message.confirmation)
      if (!detail || resolvedToolConfirmations.value.has(detail.confirmationId)) continue
      return { message, confirmation: message.confirmation, detail }
    }
    return null
  })
  /** 是否显示欢迎区：无当前会话，或当前会话尚无消息且不在加载。 */
  const showWelcome = computed(
    () => !messagesLoading.value && (!currentConversation.value || messages.value.length === 0),
  )

  /**
   * 按最近消息时间（无消息按创建时间）倒序排列，与服务端排序一致。
   * @param list 待排序会话列表，原地排序。
   * @returns 排序后的同一列表。
   */
  function sortConversations(list: Conversation[]): Conversation[] {
    return list.sort((a, b) =>
      (b.lastMessageAt ?? b.createdAt).localeCompare(a.lastMessageAt ?? a.createdAt),
    )
  }

  /**
   * 把会话写入列表与当前详情：存在则替换，不存在则插入并重排。
   * @param conversation 服务端返回的会话条目。
   */
  function upsertConversation(conversation: Conversation): void {
    /** index：列表中同标识会话下标。 */
    const index = convs.value.findIndex((c) => c.id === conversation.id)
    if (index >= 0) convs.value.splice(index, 1, conversation)
    else convs.value.push(conversation)
    sortConversations(convs.value)
    if (currentConversation.value?.id === conversation.id) {
      currentConversation.value = conversation
    }
  }

  /**
   * 把消息写入当前消息流：同标识替换终态校正，不存在则追加；不串其他会话。
   * @param message 服务端消息或 SSE 终态完整消息。
   */
  function upsertMessage(message: ChatMessage): void {
    if (message.conversationId !== currentId.value) return
    /** index：消息流中同标识消息下标。 */
    const index = messages.value.findIndex((m) => m.id === message.id)
    if (index >= 0) messages.value.splice(index, 1, message)
    else messages.value.push(message)
  }

  /** 断开当前 SSE 本地订阅：只 abort fetch，不停止服务端生成。 */
  function disconnectStream(): void {
    streamSeq += 1
    streamController?.abort()
    streamController = null
    progressLabel.value = ''
    currentRoute.value = null
  }

  /**
   * 拉取会话列表全部分页：每页 100 条顺序拉完，搜索词服务端过滤；
   * 失败保留旧列表并抛错。
   * @param searchKeyword 标题搜索词；不传沿用当前 keyword。
   * @returns 本次完整会话列表。
   * @throws ApiError：401 登录失效、status 0 不可达。
   */
  async function loadConversations(searchKeyword?: string): Promise<Conversation[]> {
    if (searchKeyword !== undefined) keyword.value = searchKeyword
    listLoading.value = true
    try {
      /** all：逐页累计的会话条目。 */
      const all: Conversation[] = []
      /** page：当前请求页码。 */
      let page = 1
      /** total：服务端总条数，首页后确定。 */
      let total = Number.POSITIVE_INFINITY
      while (all.length < total) {
        /** result：本页会话与分页信息。 */
        const result = await listConversations({ keyword: keyword.value, page, pageSize: 100 })
        total = result.total
        all.push(...result.items)
        if (!result.items.length) break
        page += 1
      }
      // 空会话前端兜底去重：同类型只显示最新一条，防旧列表残留
      const seenEmptyKinds = new Set<ConversationKind>()
      const deduped = sortConversations(all).filter((conversation) => {
        if (conversation.lastMessageAt) return true
        if (seenEmptyKinds.has(conversation.kind)) return false
        seenEmptyKinds.add(conversation.kind)
        return true
      })
      convs.value = deduped
      /** currentInList：结果中当前会话最新条目。 */
      const currentInList = convs.value.find((c) => c.id === currentId.value)
      if (currentInList) currentConversation.value = currentInList
      return convs.value
    } finally {
      listLoading.value = false
    }
  }

  /**
   * 打开会话：并行拉详情与最新消息页，恢复模型选择与生成中订阅。
   * @param conversation 列表中的会话条目。
   * @throws ApiError：404 非本人或不存在、401 登录失效。
   */
  async function openConv(conversation: Conversation): Promise<void> {
    /** seq：本次打开序号，切换后旧结果失效。 */
    const seq = ++openSeq
    disconnectStream()
    currentConversation.value = conversation
    pendingKind.value = conversation.kind
    messages.value = []
    hasMore.value = false
    nextCursor.value = undefined
    streamError.value = ''
    messagesLoading.value = true
    try {
      /** detail：会话详情；page：最新消息页。 */
      const [detail, page] = await Promise.all([
        getConversation(conversation.id),
        listMessages(conversation.id),
      ])
      if (seq !== openSeq) return
      upsertConversation(detail)
      currentConversation.value = detail
      messages.value = page.items
      hasMore.value = page.hasMore
      nextCursor.value = page.nextCursor
      if (detail.modelId) useModelsStore().select(detail.modelId)
      if (generatingMessageId.value) void subscribeLoop(generatingMessageId.value, detail.id)
    } finally {
      if (seq === openSeq) messagesLoading.value = false
    }
  }

  /**
   * 首次进入初始化：拉列表并打开最近会话；无会话只显示欢迎区不预创建。
   * 重复调用只刷新列表，切语言不丢当前会话与消息。
   * @throws ApiError：列表或首个会话拉取失败。
   */
  async function initialize(): Promise<void> {
    /** list：本次会话列表。 */
    const list = await loadConversations(initialized.value ? undefined : '')
    if (initialized.value) return
    initialized.value = true
    if (list.length) await openConv(list[0]!)
  }

  /**
   * 按标题搜索会话：服务端 keyword 查询，清空恢复完整列表。
   * @param searchKeyword 标题搜索词。
   * @throws ApiError：401 登录失效、status 0 不可达。
   */
  async function search(searchKeyword: string): Promise<void> {
    await loadConversations(searchKeyword)
  }

  /**
   * 加载更早一页消息拼到头部：游标原样传回，按标识去重。
   * @returns 是否实际加载了更早消息。
   * @throws ApiError：404 会话不存在、401 登录失效。
   */
  async function loadOlder(): Promise<boolean> {
    if (!currentId.value || !hasMore.value || olderLoading.value) return false
    /** conversationId：发起加载时的会话。 */
    const conversationId = currentId.value
    olderLoading.value = true
    try {
      /** page：更早一页消息。 */
      const page = await listMessages(conversationId, nextCursor.value)
      if (conversationId !== currentId.value) return false
      /** knownIds：当前消息标识集合。 */
      const knownIds = new Set(messages.value.map((m) => m.id))
      /** older：尚未展示的更早消息。 */
      const older = page.items.filter((m) => !knownIds.has(m.id))
      messages.value = [...older, ...messages.value]
      hasMore.value = page.hasMore
      nextCursor.value = page.nextCursor
      return older.length > 0
    } finally {
      olderLoading.value = false
    }
  }

  /**
   * 新建并打开空会话：服务端成功后插入列表并打开，创建中防重复。
   * @param kind 会话类型。
   * @returns 已创建并打开的会话。
   * @throws ApiError：409 重复点击、400 参数不合法、401 登录失效。
   */
  async function newConv(kind: ConversationKind): Promise<Conversation> {
    if (creating.value) throw new ApiError(409, 'CREATING', 'creating')
    creating.value = true
    try {
      /** conversation：服务端创建的空会话。 */
      const conversation = await createConversation(kind)
      // 重新拉完整列表，清掉服务端已逻辑删除的历史多余空会话残影
      await loadConversations('')
      upsertConversation(conversation)
      disconnectStream()
      openSeq += 1
      currentConversation.value = conversation
      pendingKind.value = kind
      messages.value = []
      hasMore.value = false
      nextCursor.value = undefined
      initialized.value = true
      return conversation
    } finally {
      creating.value = false
    }
  }

  /**
   * 重命名会话：服务端保存后同步列表与当前详情，失败抛错供恢复原标题。
   * @param conversation 待重命名会话。
   * @param title 新标题。
   * @returns 重命名后的会话。
   * @throws ApiError：400 标题不合法、404 不存在。
   */
  async function renameConv(conversation: Conversation, title: string): Promise<Conversation> {
    /** updated：服务端重命名后会话。 */
    const updated = await renameConversation(conversation.id, title.trim())
    upsertConversation(updated)
    return updated
  }

  /**
   * 删除会话：服务端逻辑删除；删当前会话后打开下一条或回欢迎区。
   * @param conversation 待删除会话。
   * @throws ApiError：404 不存在、401 登录失效。
   */
  async function deleteConv(conversation: Conversation): Promise<void> {
    /** wasCurrent：删除的是否为当前会话。 */
    const wasCurrent = conversation.id === currentId.value
    await deleteConversation(conversation.id)
    convs.value = convs.value.filter((c) => c.id !== conversation.id)
    if (!wasCurrent) return
    disconnectStream()
    openSeq += 1
    currentConversation.value = null
    messages.value = []
    hasMore.value = false
    nextCursor.value = undefined
    /** next：删除后下一条最近会话。 */
    const next = convs.value[0]
    if (next) await openConv(next)
  }

  /**
   * 取或生成幂等键：同签名失败重试复用，内容变化生成新键。
   * @param signature 请求签名。
   * @returns clientRequestId。
   */
  function clientRequestIdFor(signature: string): string {
    if (pendingRequest?.signature === signature) return pendingRequest.clientRequestId
    /** clientRequestId：新生成幂等键。 */
    const clientRequestId = makeClientRequestId()
    pendingRequest = { signature, clientRequestId }
    return clientRequestId
  }

  /**
   * 发送或修改问题：无当前会话先创建；成功后消息入流并订阅 SSE。
   * 修改问题时新问答替换原提问及其后旧分支展示。
   * @param content 提问正文，非空。
   * @param options 模型、工具行、附件与编辑/承接标识。
   * @throws ApiError：400 参数不合法、409 生成中冲突、404 会话不存在。
   */
  async function send(content: string, options: ChatSendOptions): Promise<void> {
    if (sending.value) return
    sending.value = true
    try {
      if (!currentConversation.value) await newConv(pendingKind.value)
      /** conversation：发送目标会话。 */
      const conversation = currentConversation.value!
      /** signature：幂等签名，含附件与承接标识。 */
      const signature = JSON.stringify({
        action: options.editMessageId ? 'edit' : 'send',
        conversationId: conversation.id,
        content,
        options,
      })
      /** request：契约发送请求。 */
      const request = {
        content,
        modelId: options.modelId,
        clientRequestId: clientRequestIdFor(signature),
        deepThinking: options.deepThinking,
        smartSearch: options.smartSearch,
        permissionMode: options.permissionMode,
        workspaceName: options.workspaceName,
        attachmentIds: options.attachmentIds,
        ...(options.replyToMessageId ? { replyToMessageId: options.replyToMessageId } : {}),
        ...(options.confirmationOptionId
          ? { confirmationOptionId: options.confirmationOptionId }
          : {}),
      }
      /** result：服务端用户消息、生成中回答与标识。 */
      const result = options.editMessageId
        ? await editMessage(options.editMessageId, request)
        : await sendMessage(conversation.id, request)
      pendingRequest = null
      if (options.editMessageId) {
        /** editIndex：原提问下标，新问答从此替换旧分支。 */
        const editIndex = messages.value.findIndex((m) => m.id === options.editMessageId)
        if (editIndex >= 0) {
          messages.value.splice(
            editIndex,
            messages.value.length - editIndex,
            result.userMessage,
            result.assistantMessage,
          )
        } else {
          upsertMessage(result.userMessage)
          upsertMessage(result.assistantMessage)
        }
      } else {
        upsertMessage(result.userMessage)
        upsertMessage(result.assistantMessage)
      }
      upsertConversation({
        ...conversation,
        modelId: options.modelId,
        generatingMessageId: result.assistantMessageId,
        lastMessageAt: result.userMessage.createdAt,
        updatedAt: result.userMessage.createdAt,
        ...(conversation.kind === 'task' ? { taskStatus: 'running' as const } : {}),
      })
      void subscribeLoop(result.assistantMessageId, conversation.id)
    } finally {
      sending.value = false
    }
  }

  /**
   * 重新生成回答：新回答原位替换旧回答并订阅新流。
   * @param message 要重新生成的回答。
   * @param options 当前模型与工具行选项。
   * @throws ApiError：409 生成中冲突、400 选项不合法、404 不存在。
   */
  async function regenerate(message: ChatMessage, options: ChatSendOptions): Promise<void> {
    if (sending.value || !currentConversation.value) return
    sending.value = true
    try {
      /** signature：重新生成幂等签名。 */
      const signature = JSON.stringify({ action: 'regenerate', messageId: message.id, options })
      /** result：服务端新建生成中回答。 */
      const result = await regenerateMessage(message.id, {
        clientRequestId: clientRequestIdFor(signature),
        modelId: options.modelId,
        deepThinking: options.deepThinking,
        smartSearch: options.smartSearch,
        permissionMode: options.permissionMode,
        workspaceName: options.workspaceName,
      })
      pendingRequest = null
      /** index：旧回答下标。 */
      const index = messages.value.findIndex((m) => m.id === message.id)
      if (index >= 0) messages.value.splice(index, 1, result.assistantMessage)
      else upsertMessage(result.assistantMessage)
      /** conversation：当前会话。 */
      const conversation = currentConversation.value
      upsertConversation({
        ...conversation,
        modelId: options.modelId,
        generatingMessageId: result.assistantMessageId,
        ...(conversation.kind === 'task' ? { taskStatus: 'running' as const } : {}),
      })
      void subscribeLoop(result.assistantMessageId, conversation.id)
    } finally {
      sending.value = false
    }
  }

  /**
   * 停止当前生成：服务端取消并保留已生成部分，终态校正本地。
   * @throws ApiError：404 回答不存在、401 登录失效。
   */
  async function stopGen(): Promise<void> {
    /** messageId：当前生成中回答标识。 */
    const messageId = generatingMessageId.value
    if (!messageId || stopping.value) return
    stopping.value = true
    try {
      /** stopped：服务端停止后终态消息。 */
      const stopped = await stopMessage(messageId)
      disconnectStream()
      upsertMessage(stopped)
      if (currentConversation.value) {
        /** conversation：当前会话。 */
        const conversation = currentConversation.value
        upsertConversation({
          ...conversation,
          generatingMessageId: undefined,
          ...(conversation.kind === 'task' ? { taskStatus: 'completed' as const } : {}),
        })
      }
      void refreshConversation()
    } finally {
      stopping.value = false
    }
  }

  /**
   * 给回答评分：0–10 分加可选反馈，服务端返回校正本地。
   * @param message 被评分回答。
   * @param score 评分 0–10。
   * @param feedback 可选纠错反馈。
   * @returns 评分后的消息。
   * @throws ApiError：409 不可评分、400 参数不合法、404 不存在。
   */
  async function rate(
    message: ChatMessage,
    score: number,
    feedback?: string,
  ): Promise<ChatMessage> {
    /** rated：服务端评分后消息。 */
    const rated = await rateMessage(message.id, score, feedback?.trim() || undefined)
    upsertMessage(rated)
    return rated
  }

  /**
   * 查看当前会话上下文摘要：本人只读。
   * @returns 摘要详情。
   * @throws ApiError：404 非本人或不存在、401 登录失效。
   */
  async function loadContextSummary(): Promise<ContextSummaryDetail> {
    if (!currentId.value) throw new ApiError(404, 'NOT_FOUND', 'conversation not found')
    return getContextSummary(currentId.value)
  }

  /** 静默刷新当前会话详情：终态/停止后校正标题、任务与摘要状态，失败不打扰。 */
  async function refreshConversation(): Promise<void> {
    /** conversationId：刷新目标会话。 */
    const conversationId = currentId.value
    if (!conversationId) return
    try {
      /** detail：服务端最新详情。 */
      const detail = await getConversation(conversationId)
      if (conversationId === currentId.value) upsertConversation(detail)
    } catch {
      // 静默刷新失败保留本地状态
    }
  }

  /**
   * 应用一条 SSE 事件：eventId 去重，delta 拼接、snapshot 校正、终态完整替换。
   * @param event 服务端回答流事件。
   * @returns 是否已到终态。
   */
  function applyStreamEvent(event: StreamEvent): boolean {
    /** previousEventId：该回答已应用最后序号。 */
    const previousEventId = lastEventIds.get(event.messageId) ?? 0
    if (event.eventId <= previousEventId) {
      return event.type === 'completed' || event.type === 'error'
    }
    lastEventIds.set(event.messageId, event.eventId)
    if (event.route) {
      currentRoute.value = event.route
      if (event.route.statusLabel) progressLabel.value = event.route.statusLabel
    }
    if (event.progressLabel) progressLabel.value = event.progressLabel
    /** index：事件对应回答下标。 */
    const index = messages.value.findIndex((m) => m.id === event.messageId)
    /** current：本地回答消息。 */
    const current = index >= 0 ? messages.value[index] : undefined
    if (current) {
      /** next：合并事件后的回答副本。 */
      const next: ChatMessage = { ...current }
      if (event.snapshotText !== undefined) next.content = event.snapshotText
      else if (event.type === 'delta' && event.text) next.content += event.text
      // 思考增量本地累积：仅服务端真实下发才有，普通模型不冒充
      if (event.reasoningText) {
        next.reasoningContent = (next.reasoningContent ?? '') + event.reasoningText
      }
      if (event.route) next.route = event.route
      if (event.sources) next.sources = event.sources
      if (event.confirmation) next.confirmation = event.confirmation
      // 工具确认明细单独下发时并入 confirmation，弹窗判定口径统一
      if (event.toolConfirmation) {
        next.confirmation = {
          prompt: next.confirmation?.prompt ?? '',
          options: next.confirmation?.options ?? [],
          kind: 'tool',
          toolConfirmation: event.toolConfirmation,
        }
      }
      // 工具调用过程累积展示：同工具同状态不重复追加
      if (event.toolCall) {
        const exists = (next.toolCalls ?? []).some(
          (call) =>
            call.toolName === event.toolCall?.toolName &&
            call.status === event.toolCall?.status &&
            call.summary === event.toolCall?.summary,
        )
        if (!exists) next.toolCalls = [...(next.toolCalls ?? []), event.toolCall]
      }
      if (event.type === 'error') {
        next.status = 'failed'
        next.errorCode = event.code ?? next.errorCode
        next.errorMessage = event.errorMessage ?? next.errorMessage
      }
      // 终态完整消息不带思考内容，保留本地累积供完成折叠展开
      messages.value.splice(
        index,
        1,
        event.message
          ? {
              ...event.message,
              // 思考内容为空时不带该字段（exactOptionalPropertyTypes 下不传 undefined）
              ...(next.reasoningContent ? { reasoningContent: next.reasoningContent } : {}),
            }
          : next,
      )
    } else if (event.message) {
      upsertMessage(event.message)
    }
    /** terminal：完成、出错或完整消息非生成中。 */
    const terminal =
      event.type === 'completed' ||
      event.type === 'error' ||
      (event.message !== undefined && event.message.status !== 'generating')
    if (terminal && currentConversation.value) {
      /** conversation：当前会话。 */
      const conversation = currentConversation.value
      /** failed：终态是否失败。 */
      const failed = event.type === 'error' || event.message?.status === 'failed'
      /** waiting：终态是否带待确认内容。 */
      const waiting = Boolean(event.confirmation ?? event.message?.confirmation)
      upsertConversation({
        ...conversation,
        generatingMessageId: undefined,
        lastMessageAt: event.message?.createdAt ?? conversation.lastMessageAt,
        ...(conversation.kind === 'task'
          ? {
              taskStatus: failed
                ? ('failed' as const)
                : waiting
                  ? ('waiting_confirmation' as const)
                  : ('completed' as const),
            }
          : {}),
      })
      progressLabel.value = ''
      void refreshConversation()
    }
    return terminal
  }

  /**
   * 订阅回答流并断线重连：退避 0.5/1/2/5 秒封顶，带 Last-Event-ID；
   * 401 先刷新令牌，404 不重试；流关闭未见终态先拉消息校正。
   * @param messageId 回答消息标识。
   * @param conversationId 回答所属会话标识。
   */
  async function subscribeLoop(messageId: string, conversationId: string): Promise<void> {
    disconnectStream()
    /** seq：本次订阅序号。 */
    const seq = ++streamSeq
    /** controller：本次订阅取消控制器。 */
    const controller = new AbortController()
    streamController = controller
    streamError.value = ''
    /** attempt：连续失败次数，决定退避。 */
    let attempt = 0
    /** refreshedAfter401：本轮是否已因 401 刷新令牌。 */
    let refreshedAfter401 = false
    while (!controller.signal.aborted && seq === streamSeq && conversationId === currentId.value) {
      /** terminalSeen：本轮是否收到终态。 */
      let terminalSeen = false
      try {
        await subscribeMessageStream(
          messageId,
          lastEventIds.get(messageId) ?? 0,
          controller.signal,
          (event) => {
            attempt = 0
            if (seq === streamSeq && conversationId === currentId.value) {
              terminalSeen = applyStreamEvent(event) || terminalSeen
            }
          },
        )
        if (terminalSeen || controller.signal.aborted || seq !== streamSeq) break
        /** page：最新消息页，确认终态是否已落库。 */
        const page = await listMessages(conversationId)
        if (seq !== streamSeq || conversationId !== currentId.value) break
        /** latest：服务端该回答最新形态。 */
        const latest = page.items.find((m) => m.id === messageId)
        if (latest) upsertMessage(latest)
        if (!latest || latest.status !== 'generating') {
          if (currentConversation.value?.generatingMessageId === messageId) {
            upsertConversation({ ...currentConversation.value, generatingMessageId: undefined })
          }
          progressLabel.value = ''
          void refreshConversation()
          break
        }
      } catch (err) {
        if (controller.signal.aborted || seq !== streamSeq) break
        if (err instanceof ApiError && err.status === 404) {
          streamError.value = err.message
          break
        }
        if (err instanceof ApiError && err.status === 401 && !refreshedAfter401) {
          refreshedAfter401 = true
          /** refreshed：令牌刷新是否成功。 */
          const refreshed = await useAuthStore().refresh()
          if (!refreshed) {
            streamError.value = err.message
            break
          }
          continue
        }
        streamError.value = err instanceof Error ? err.message : String(err)
      }
      attempt += 1
      /** delay：退避毫秒数，5 秒封顶。 */
      const delay = Math.min(5000, 500 * 2 ** Math.min(attempt - 1, 4))
      await abortableDelay(delay, controller.signal)
    }
    if (seq === streamSeq) {
      streamController = null
      progressLabel.value = ''
    }
  }

  /**
   * 提交高风险工具确认结果：允许才执行、拒绝不执行，逐次确认。
   * 先调扩展接口；服务端返回更新后消息时校正本地消息，
   * 回答仍在生成时恢复 SSE 订阅承接后续工具结果与正文。
   * 接口未实现（404/405）时抛错由页面回落旧确认选项承接，
   * 本函数不擅自改走发送，避免重复执行。
   * @param approved true 允许执行、false 拒绝。
   * @throws ApiError：确认不存在/已过期/接口未实现等，页面准确提示。
   */
  async function submitToolConfirmation(approved: boolean): Promise<void> {
    // pending：当前待处理工具确认，无则直接返回
    const pending = pendingToolConfirmation.value
    if (!pending || toolConfirming.value) return
    toolConfirming.value = true
    try {
      // updated：服务端返回的更新后回答，可能无响应体
      const updated = await resolveToolConfirmation(
        pending.message.id,
        pending.detail.confirmationId,
        approved,
      )
      // 标记已处理：弹窗立即关闭，不等事件校正
      resolvedToolConfirmations.value = new Set([
        ...resolvedToolConfirmations.value,
        pending.detail.confirmationId,
      ])
      if (updated) upsertMessage(updated)
      // 刷新会话列表：任务状态已终态，不再显示待确认
      await loadConversations()
      // 回答仍生成中：恢复订阅承接工具执行结果与后续正文
      if (currentId.value) {
        void subscribeLoop(pending.message.id, currentId.value)
      }
    } finally {
      toolConfirming.value = false
    }
  }

  return {
    convs,
    currentConversation,
    currentId,
    mode,
    pendingKind,
    messages,
    keyword,
    listLoading,
    messagesLoading,
    olderLoading,
    creating,
    sending,
    stopping,
    initialized,
    hasMore,
    progressLabel,
    currentRoute,
    streamError,
    generating,
    generatingMessageId,
    pendingToolConfirmation,
    toolConfirming,
    showWelcome,
    initialize,
    loadConversations,
    search,
    openConv,
    loadOlder,
    newConv,
    renameConv,
    deleteConv,
    send,
    regenerate,
    stopGen,
    rate,
    loadContextSummary,
    submitToolConfirmation,
    disconnectStream,
  }
})
