<script setup lang="ts">
/**
 * 聊天页：登录后的主界面，左侧服务端会话列表 + 右侧消息流与输入框。
 *
 * 职责：初始化真实会话、游标历史与生成恢复；渲染 Markdown 回答、出处、
 * 路线/阶段、待确认选项、附件状态、评分与可选反馈；固定推荐问题只填入
 * 输入框；顶栏分享（企业内部/公开链接两档、有效期、列表撤销）与导出
 * （Markdown/PDF/DOCX 下载）；上下文摘要本人只读查看。
 * 会话数据与生成动作在 chat store，分享/导出直接调用 api/chat 封装，
 * 本页只做展示、滚动与交互转发，不拼路径、不处理令牌。
 */
import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import { useAuthStore } from '@/features/auth/store'
import { useDemoStore } from '@/lib/demo/store'
import { desktop } from '@/lib/desktop'
import { renderMarkdown } from '@/lib/markdown'
import { apiErrorMessage } from '@/lib/api/permissions'
import { ApiError, apiFetchBlob } from '@/lib/api/client'
import { normalizeRiskLevel } from '@/lib/api/plugins'
import {
  createShare,
  isToolConfirmation,
  exportConversation,
  listShares,
  revokeShare,
  resolveLocalConfirmation,
  type ChatAttachment,
  type ChatMessage,
  type ConfirmationOption,
  type ContextSummaryDetail,
  type ExportFormat,
  type Share,
  type ShareExpiresInDays,
  type ShareVisibility,
} from '@/lib/api/chat'
import ChatInput from './components/ChatInput.vue'
import ConversationList from './components/ConversationList.vue'
import { useChatStore } from './store'
import { isThinkingOpen, isThinkingVisible } from './thinking'
import { useModelsStore } from './modelStore'

/** 国际化取词函数与当前语言：切换语言刷新列表文案但不丢会话与消息。 */
const { t, locale } = useI18n()
/** 聊天 store：服务端会话、消息、生成与全部动作来源。 */
const chat = useChatStore()
/** 全局 toast store：操作反馈。 */
const demo = useDemoStore()
/** 可用模型 store：失败消息切换模型与当前模型状态。 */
const modelsStore = useModelsStore()
/** 登录态 store：当前用户姓名首字头像。 */
const auth = useAuthStore()
/** 消息列表滚动容器引用：自动滚动与上滚加载保持位置。 */
const msgsEl = ref<HTMLElement | null>(null)
/** 输入框组件引用：推荐问题填入、修改问题与确认选项承接。 */
const inputRef = ref<InstanceType<typeof ChatInput> | null>(null)
/** 是否贴近消息底部：贴近时流式增量自动滚动，用户上看历史时不强制拉回。 */
const nearBottom = ref(true)
/** 评分反馈草稿：按消息标识保存，点分后展开可选填写。 */
const feedbackDrafts = ref<Record<string, string>>({})
/** 思考区块手动展开状态：未切换时生成中展开、完成自动折叠。 */
const thinkingOpen = ref<Record<string, boolean>>({})
/** 正在展开反馈输入的回答标识集合。 */
const feedbackOpen = ref<Record<string, boolean>>({})
/** 上下文摘要弹窗是否打开。 */
const summaryOpen = ref(false)
/** 上下文摘要加载中标记。 */
const summaryLoading = ref(false)
/** 上下文摘要详情；未加载或加载失败时为 null。 */
const summary = ref<ContextSummaryDetail | null>(null)
/** 分享入口开关：网页端分享页未上线前隐藏，链接为相对地址无法打开；上线后改 true。 */
const SHARE_ENABLED = false
/** 分享弹窗是否打开。 */
const shareOpen = ref(false)
/** 分享弹窗绑定的会话标识：打开时捕获，异步返回时核对，避免串到已切换的会话。 */
const shareConversationId = ref<string | null>(null)
/** 已有分享列表加载中标记。 */
const shareLoading = ref(false)
/** 正在创建分享链接标记：期间禁用选项与创建按钮，防重复创建。 */
const shareCreating = ref(false)
/** 分享可见范围选择：默认企业内部（须登录），公开链接由用户显式改选。 */
const shareVisibility = ref<ShareVisibility>('internal')
/** 分享有效期选择（天）：1/7/30，0 表示长期有效（创建时不传 expiresInDays）；默认 7 天。 */
const shareExpires = ref<ShareExpiresInDays | 0>(7)
/** 本次刚创建的分享：创建成功后在弹窗内显示链接供复制，未创建时为 null。 */
const createdShare = ref<Share | null>(null)
/** 本会话已有分享列表：含已过期与已撤销条目，状态如实展示。 */
const shares = ref<Share[]>([])
/** 正在撤销的分享标识：期间只禁用该条撤销按钮；无撤销进行中时为 null。 */
const revokingShareId = ref<string | null>(null)
/** 产物图片全屏预览状态：src 为已鉴权换取的本地图片地址，alt 为产物文件名；为 null 时不显示预览层。 */
const previewImage = ref<{ src: string; alt: string } | null>(null)
/** 导出弹窗是否打开。 */
const exportOpen = ref(false)
/** 导出格式选择：markdown/pdf/docx，默认 Markdown。 */
const exportFormat = ref<ExportFormat>('markdown')
/** 正在导出下载标记：期间禁用格式选项与导出按钮，防重复下载。 */
const exporting = ref(false)
/**
 * 分享有效期选项：值 0 表示长期有效，标签随当前语言。
 * @returns 有效期选项列表，顺序 1 天、7 天、30 天、长期有效。
 */
const shareExpiryOptions = computed<{ value: ShareExpiresInDays | 0; label: string }[]>(() => [
  { value: 1, label: t('chat.shareExpires1Day') },
  { value: 7, label: t('chat.shareExpires7Days') },
  { value: 30, label: t('chat.shareExpires30Days') },
  { value: 0, label: t('chat.shareExpiresNever') },
])
/**
 * 导出格式选项：值与契约 format 枚举一致，标签带扩展名方便辨认。
 * @returns 导出格式选项列表，顺序 Markdown、PDF、Word。
 */
const exportFormatOptions = computed<{ value: ExportFormat; label: string }[]>(() => [
  { value: 'markdown', label: t('chat.exportMarkdown') },
  { value: 'pdf', label: t('chat.exportPdf') },
  { value: 'docx', label: t('chat.exportDocx') },
])
/** 欢迎区固定推荐问题：点击只填入输入框，不直接发送、不调动态推荐接口。 */
const chips = computed(() => [t('chat.chip1'), t('chat.chip2'), t('chat.chip3'), t('chat.chip4')])

/**
 * 初始化聊天页：拉服务端会话并打开最近一条、恢复生成订阅；
 * 失败 toast 服务端原因，不展示演示会话。
 */
async function initialize(): Promise<void> {
  try {
    await chat.initialize()
    await scrollToBottom()
  } catch (err) {
    demo.toast(t('chat.loadFailed', { message: apiErrorMessage(err, t) }))
  }
}

/**
 * 产物图片内嵌与链接下载拦截：Markdown 里的产物路径是相对
 * API 地址，直接点击会让 Electron 导航白屏；图片带鉴权取
 * blob 换本地地址显示，链接点击带鉴权下载。
 */
async function hydrateArtifacts(): Promise<void> {
  await nextTick()
  const root = msgsEl.value
  if (!root) return
  root.querySelectorAll<HTMLImageElement>('img').forEach((img) => {
    let path = img.getAttribute('src') || ''
    // markdown 渲染可能改写 src，按 alt 文件名找产物链接兜底
    if (!path.includes('/plugins/artifacts/')) {
      const link = Array.from(root.querySelectorAll<HTMLAnchorElement>('a[href*="/plugins/artifacts/"]')).find((a) => a.textContent?.trim() === img.alt)
      path = link?.getAttribute('href') || ''
    }
    if (!path.includes('/plugins/artifacts/')) return
    // 产物图标记类名：样式占满消息正文宽度并可点击放大，见 .artifactImage；
    // 只设 max-width 时小图不会被放大，图表在聊天区看不清，故必须由类名设 width:100%
    img.classList.add('artifactImage')
    // 所属消息同步标记：v-html 内的图片没有 scoped 属性，:has 选不中，
    // 故给消息容器加类名，由 .hasArtifactImage 让消息列占满宽度
    img.closest('.msg')?.classList.add('hasArtifactImage')
    if (!path || img.dataset.hydrated) return
    img.dataset.hydrated = '1'
    void apiFetchBlob(path.replace(/^\/api\/v1/, '')).then((blob) => { const reader = new FileReader(); reader.onload = () => { img.src = String(reader.result || '') }; reader.readAsDataURL(blob) }).catch(() => { delete img.dataset.hydrated })
  })
}
watch(() => chat.messages, () => { void hydrateArtifacts() }, { deep: true })
// 产物图兜底轮询：流式渲染时序下 watch 可能错过图片节点
setInterval(() => { void hydrateArtifacts() }, 2000)
/** 消息区点击：产物链接拦截下载，其余链接阻止应用内导航。 */
async function onMsgsClick(e: MouseEvent): Promise<void> {
  // 产物图片点击放大：取当前已显示的本地地址进全屏预览层，不重新请求、不触发链接下载
  const img = (e.target as HTMLElement).closest<HTMLImageElement>('img.artifactImage')
  if (img?.src) {
    e.preventDefault()
    previewImage.value = { src: img.src, alt: img.alt || 'chart.png' }
    return
  }
  const anchor = (e.target as HTMLElement).closest('a')
  if (!anchor) return
  const href = anchor.getAttribute('href') || ''
  if (href.startsWith('/api/v1/plugins/artifacts/')) {
    e.preventDefault()
    try {
      const blob = await apiFetchBlob(href.replace(/^\/api\/v1/, ''))
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = anchor.textContent?.trim() || 'artifact'
      link.click()
      URL.revokeObjectURL(url)
    } catch { demo.toast(t('chat.attachmentUploadFailed', { message: '' })) }
  } else if (href.startsWith('http')) {
    e.preventDefault()
    window.open(href, '_blank')
  }
}

onMounted(() => void initialize())
// 切语言只刷新会话列表与模型文案，store 保留当前会话和消息不丢
watch(locale, () => void initialize())
// 消息正文变化时贴近底部才自动滚动；用户上看历史不强制拉回
watch(
  () => chat.messages.map((m) => `${m.id}:${m.content.length}:${m.reasoningContent?.length ?? 0}:${m.status ?? ''}`).join('|'),
  async () => {
    if (nearBottom.value) await scrollToBottom()
  },
)
/** 滚到消息底部：等 DOM 更新后设置滚动位置。 */
async function scrollToBottom(): Promise<void> {
  await nextTick()
  if (msgsEl.value) msgsEl.value.scrollTop = msgsEl.value.scrollHeight
}
/**
 * 消息区滚动回调：记录是否贴近底部；滚到顶部且有更早消息时游标加载，
 * 加载后按新增高度补偿 scrollTop，保持阅读位置不跳动。
 */
async function onMessagesScroll(): Promise<void> {
  /** el：消息滚动容器。 */
  const el = msgsEl.value
  if (!el) return
  nearBottom.value = el.scrollHeight - el.scrollTop - el.clientHeight < 120
  if (el.scrollTop > 40 || !chat.hasMore || chat.olderLoading) return
  /** beforeHeight：加载前内容总高度。 */
  const beforeHeight = el.scrollHeight
  try {
    /** loaded：是否实际加载了更早消息。 */
    const loaded = await chat.loadOlder()
    if (loaded) {
      await nextTick()
      el.scrollTop += el.scrollHeight - beforeHeight
    }
  } catch (err) {
    demo.toast(t('chat.loadFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 点击固定推荐问题：只填入输入框并聚焦，用户确认后再发送。
 * @param question 推荐问题文案。
 */
function fillQuestion(question: string): void {
  inputRef.value?.setText(question)
}
/**
 * 切换到另一个可用模型：失败消息入口，成功 toast 新模型名。
 */
function switchModel(): void {
  /** next：切换后的模型条目。 */
  const next = modelsStore.switchToAnother()
  demo.toast(
    next ? t('chat.switchedModelToast', { model: next.modelName }) : t('chat.noOtherModelToast'),
  )
}
/**
 * 切换思考区块展开状态：记录用户手动选择，覆盖自动折叠默认。
 * @param msg 回答消息。
 */
function toggleThinking(msg: ChatMessage): void {
  thinkingOpen.value[msg.id] = !isThinkingOpen(msg, thinkingOpen.value[msg.id])
}
/**
 * 判断回答是否可评分：已完成，或已停止且有正文；生成中/失败不可评分。
 * @param msg 回答消息。
 * @returns 是否显示评分行。
 */
function canRate(msg: ChatMessage): boolean {
  return (
    msg.role === 'assistant' &&
    (msg.status === 'completed' || (msg.status === 'stopped' && Boolean(msg.content.trim())))
  )
}
/**
 * 给回答评分并展开可选反馈：先保存分数，低分重点引导但不强制填写。
 * @param msg 被评分回答。
 * @param score 分数 0–10。
 */
async function rate(msg: ChatMessage, score: number): Promise<void> {
  feedbackOpen.value[msg.id] = true
  if (feedbackDrafts.value[msg.id] === undefined) {
    feedbackDrafts.value[msg.id] = msg.feedback ?? ''
  }
  try {
    await chat.rate(msg, score, feedbackDrafts.value[msg.id])
    demo.toast(t('chat.ratedToast', { score }))
  } catch (err) {
    demo.toast(t('chat.rateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 保存评分反馈：沿用当前分数提交可选一句话纠错，未评分时不提交。
 * @param msg 已评分回答。
 */
async function saveFeedback(msg: ChatMessage): Promise<void> {
  if (msg.rating === undefined) return
  try {
    await chat.rate(msg, msg.rating, feedbackDrafts.value[msg.id] ?? '')
    demo.toast(t('chat.feedbackSaved'))
  } catch (err) {
    demo.toast(t('chat.rateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 复制回答正文到剪贴板；未授权本地能力时提示开启。
 * @param msg 要复制的回答。
 */
async function copyAns(msg: ChatMessage): Promise<void> {
  /** ok：剪贴板是否写入成功。 */
  const ok = await desktop.clipboardWrite(msg.content)
  demo.toast(ok ? t('chat.copiedToast') : t('chat.clipboardDeniedToast'))
}
/**
 * 重新生成指定回答：沿用输入框当前模型与工具行选项，新回答原位替换。
 * @param msg 要重新生成的回答。
 */
async function regen(msg: ChatMessage): Promise<void> {
  /** options：输入框当前发送选项；组件未挂载时无法组装。 */
  const options = inputRef.value?.currentOptions()
  if (!options?.modelId) {
    demo.toast(t('chat.noModelSelected'))
    return
  }
  try {
    await chat.regenerate(msg, options)
  } catch (err) {
    demo.toast(t('chat.regenerateFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 修改指定问题：原问题填回输入框并记录原消息，发送走 edit 接口。
 * @param msg 要修改的用户消息。
 */
function editQ(msg: ChatMessage): void {
  inputRef.value?.setText(msg.content, msg.id)
  demo.toast(t('chat.filledBackToast'))
}
/**
 * 点选待确认选项：本地动作（approve_local/reject_local）不弹窗、
 * 消息内提示点选后经桌面桥接在本机工作区执行；其余选项经
 * 输入框当前模型与工具行承接发送。
 * @param msg 带待确认内容的回答。
 * @param option 被点选选项。
 */
async function chooseConfirmation(msg: ChatMessage, option: ConfirmationOption): Promise<void> {
  // 取消本地动作：只提示，不执行、不发送
  if (option.id === 'reject_local') {
    // 回写取消终态并刷新列表，任务不再待确认
    await resolveLocalConfirmation(msg.id, false).catch(() => undefined)
    await chat.loadConversations()
    demo.toast('已取消本地操作')
    return
  }
  // 执行本地动作：按 localAction 调桥接，成功回传结果消息
  if (option.id === 'approve_local') {
    await runLocalAction(msg)
    return
  }
  await inputRef.value?.submitConfirmation(msg.id, option.id, option.label)
}

/**
 * 执行本地工作区动作：desktop 即 window.savawork 桥接
 * （浏览器预览为如实失败的 fallback）。写文件 overwrite=true，
 * 主进程仍按授权与覆盖规则拦截；运行命令主进程逐次确认。
 * 成功后发一条结果消息让模型确认完成并可继续下一步，
 * 失败只 toast 原因、不冒充成功。
 * @param msg 带 localAction 的待确认回答。
 */
async function runLocalAction(msg: ChatMessage): Promise<void> {
  /** action：服务端下发的本地动作明细。 */
  const action = msg.confirmation?.localAction
  if (!action) {
    demo.toast('本地操作失败：缺少动作明细')
    return
  }
  /** args：动作参数，缺失字段按空串处理。 */
  const args = action.arguments ?? {}
  try {
    /** resultText：回传模型与提示用户的结果摘要。 */
    let resultText = ''
    if (action.tool === 'local_list') {
      /** result：列目录结果。 */
      const result = await desktop.listWorkspace(args.relativePath ?? '')
      if (!result.ok) throw new Error(result.error || '列目录失败')
      resultText =
        `已列出本地工作区目录「${args.relativePath || '根目录'}」，共 ${result.entries.length} 项：` +
        result.entries.map((entry) => entry.path).join('、')
    } else if (action.tool === 'local_read') {
      /** result：读文件结果。 */
      const result = await desktop.readWorkspaceFile(args.relativePath ?? '')
      if (!result.ok) throw new Error(result.error || '读文件失败')
      resultText =
        `已读取本地文件「${args.relativePath ?? ''}」，内容如下：\n` +
        (result.content ?? '').slice(0, 4000)
    } else if (action.tool === 'local_write') {
      /** result：写文件结果，overwrite=true 允许覆盖已存在文件。 */
      const result = await desktop.writeWorkspaceFile(
        args.relativePath ?? '',
        args.content ?? '',
        true,
      )
      if (!result.ok) throw new Error(result.error || '写文件失败')
      resultText = `已在本地工作区写入文件「${result.path}」（${result.bytesWritten ?? 0} 字节）。`
    } else {
      /** result：运行命令结果。 */
      const result = await desktop.runCommand(args.command ?? '')
      if (!result.approved) throw new Error(result.error || '命令未获批准，未执行')
      resultText =
        `已在本地工作区运行命令「${args.command ?? ''}」，退出码 ${result.exitCode ?? '无'}。` +
        (result.stdout ? `\n输出：\n${result.stdout.slice(0, 4000)}` : '') +
        (result.stderr ? `\n错误输出：\n${result.stderr.slice(0, 2000)}` : '')
    }
    // 回写执行终态并刷新列表；不回传聊天消息防重复触发工具
    await resolveLocalConfirmation(msg.id, true).catch(() => undefined)
    await chat.loadConversations()
    demo.toast(resultText.slice(0, 200))
  } catch (err) {
    demo.toast(`本地操作失败：${err instanceof Error ? err.message : '未知错误'}`)
  }
}

// dismissedToolConfirmationId：用户点「稍后再说」暂时关掉的工具确认标识；
// 新的工具确认到达时自动重新弹窗，逐次确认不因关过一次就漏掉下一次
const dismissedToolConfirmationId = ref('')
// visibleToolConfirmation：当前应弹窗展示的高风险工具确认，未被暂时关掉时有值
const visibleToolConfirmation = computed(() => {
  // pending：store 中待处理工具确认
  const pending = chat.pendingToolConfirmation
  if (!pending) return null
  return pending.detail.confirmationId === dismissedToolConfirmationId.value ? null : pending
})
// 新工具确认到达时清掉暂时关闭标记，确保每次都弹窗
watch(
  () => chat.pendingToolConfirmation?.detail.confirmationId,
  (id) => {
    if (id && id !== dismissedToolConfirmationId.value) dismissedToolConfirmationId.value = ''
  },
)

/**
 * 工具风险文案：写入/高风险逐次确认，未标注如实展示。
 * @param riskLevel 服务端下发风险等级原值，可缺省。
 * @returns 当前语言风险文案。
 */
function toolRiskLabel(riskLevel: string | undefined): string {
  // level：归一化风险等级
  const level = normalizeRiskLevel(riskLevel)
  if (level === 'read') return t('plugins.riskRead')
  if (level === 'write') return t('plugins.riskWrite')
  if (level === 'high') return t('plugins.riskHigh')
  return t('plugins.riskUnknown')
}

/**
 * 提交高风险工具确认：优先走扩展确认接口，允许才执行；
 * 服务端未实现该接口（404/405）且下发了允许/拒绝选项时，
 * 回落旧确认选项承接发送，两条口径只走一条不重复执行。
 * @param approved true 允许执行、false 拒绝。
 */
async function decideToolConfirmation(approved: boolean): Promise<void> {
  // pending：当前待处理工具确认
  const pending = chat.pendingToolConfirmation
  if (!pending) return
  try {
    await chat.submitToolConfirmation(approved)
    demo.toast(
      approved ? t('plugins.toolConfirmApprovedToast') : t('plugins.toolConfirmRejectedToast'),
    )
  } catch (err) {
    // fallbackOption：旧口径允许/拒绝选项
    const fallbackOption = pending.confirmation.options.find(
      (option) => option.id === (approved ? 'approve_tool' : 'reject_tool'),
    )
    if (err instanceof ApiError && (err.status === 404 || err.status === 405) && fallbackOption) {
      dismissedToolConfirmationId.value = pending.detail.confirmationId
      await chooseConfirmation(pending.message, fallbackOption)
      return
    }
    if (err instanceof ApiError && err.status === 409) {
      dismissedToolConfirmationId.value = pending.detail.confirmationId
      demo.toast(t('plugins.toolConfirmExpired'))
      return
    }
    demo.toast(t('plugins.toolConfirmFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 附件状态文案：解析状态、静态解读、截断与服务端说明组合展示。
 * @param attachment 服务端附件。
 * @returns 标签辅助文案。
 */
function attachmentStatus(attachment: ChatAttachment): string {
  /** parts：状态文案片段。 */
  const parts: string[] = []
  if (attachment.parseStatus === 'ready') parts.push(t('chat.attachmentReady'))
  else if (attachment.parseStatus === 'pending_parse') parts.push(t('chat.attachmentPendingParse'))
  else if (attachment.parseStatus === 'not_parsed') parts.push(t('chat.attachmentNotParsed'))
  else parts.push(t('chat.attachmentFailed'))
  if (attachment.analysisMode === 'static_text') parts.push(t('chat.attachmentStaticText'))
  if (attachment.analysisMode === 'vision') parts.push(t('chat.attachmentVision'))
  if (attachment.analysisMode === 'mineru') parts.push(t('chat.attachmentMineru'))
  if (attachment.extractedTextTruncated) parts.push(t('chat.attachmentTruncated'))
  if (attachment.parseMessage) parts.push(attachment.parseMessage)
  return parts.join(' · ')
}
/**
 * 路线文案：五路名称按当前语言展示，未开通状态由服务端 statusLabel 优先。
 * @param msg 回答消息。
 * @returns 路线展示文案；无路线为空串。
 */
function routeLabel(msg: ChatMessage): string {
  if (!msg.route) return ''
  // 待确认消息正文已经说明状态，不再重复显示路线小字
  if (msg.confirmation) return ''
  // statusLabel 是发送时的进度快照（如正在执行任务），
  // 只在生成中/待确认时展示；回答已完成仍显示会残留
  // 正在执行等过期状态，完成态改展示下方路线名称
  if (
    msg.route.statusLabel &&
    (msg.status === 'generating' || msg.status === 'waiting_confirmation')
  ) {
    // 正文已包含同一状态文案时不重复展示
    return msg.content?.includes(msg.route.statusLabel)
      ? ''
      : msg.route.statusLabel
  }
  if (msg.route.primary === 'attachment') return t('chat.routeAttachment')
  if (msg.route.primary === 'knowledge') return t('chat.routeKnowledge')
  if (msg.route.primary === 'web') return t('chat.routeWeb')
  if (msg.route.primary === 'tool') return t('chat.routeTool')
  return t('chat.routeGeneral')
}
/**
 * 摘要未完成不完整提示文案：回答用到图片/表格摘要尚未生成完的资料时
 * 明示回答可能不完整，不冒充完整（MinerU 对接双透明口径）。
 * 判定看回答级 summaryIncomplete 或任一出处级 summaryIncomplete；
 * 出处带资料名时点名提示。知识库检索未接入、服务端未下发字段时
 * 返回空串，界面不显示，不假装有提示机制已生效。
 * @param msg 回答消息。
 * @returns 提示文案；无需提示时为空串。
 */
function summaryIncompleteLabel(msg: ChatMessage): string {
  if (msg.role !== 'assistant') return ''
  // names：摘要未完成出处资料名，去重后点名展示
  const names = [
    ...new Set((msg.sources ?? []).filter((src) => src.summaryIncomplete).map((src) => src.title)),
  ]
  if (!msg.summaryIncomplete && !names.length) return ''
  return names.length
    ? t('chat.summaryIncompleteNoticeNamed', { names: names.join(t('chat.sourceSeparator')) })
    : t('chat.summaryIncompleteNotice')
}
/**
 * 任务状态文案：以服务端 taskStatus 为准，只反映回答进度。
 * @returns 当前任务状态文案。
 */
function taskStatusLabel(): string {
  /** status：当前会话任务状态。 */
  const status = chat.currentConversation?.taskStatus
  if (chat.generating || status === 'running') return t('chat.taskRunning')
  if (status === 'waiting_confirmation') return t('chat.taskWaiting')
  if (status === 'completed') return t('chat.taskCompleted')
  if (status === 'failed') return t('chat.taskFailed')
  return t('chat.taskPendingState')
}
/**
 * 打开上下文摘要弹窗并拉本人只读详情：未压缩等状态也如实展示。
 */
async function openSummary(): Promise<void> {
  summaryOpen.value = true
  summaryLoading.value = true
  summary.value = null
  try {
    summary.value = await chat.loadContextSummary()
  } catch (err) {
    demo.toast(t('chat.summaryLoadFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    summaryLoading.value = false
  }
}
/**
 * 摘要状态文案：正文不可用时按状态说明，不编造摘要。
 * @returns 状态说明；摘要可用时为空串。
 */
function summaryStateLabel(): string {
  if (!summary.value) return ''
  if (summary.value.status === 'none') return t('chat.summaryNone')
  if (summary.value.status === 'generating') return t('chat.summaryGenerating')
  if (summary.value.status === 'stale') return t('chat.summaryStale')
  if (summary.value.status === 'failed') return t('chat.summaryFailed')
  return ''
}
/**
 * 打开分享弹窗：无消息时先提示不打开空分享；打开后重置为企业内部/7 天
 * 并拉本会话已有分享列表。捕获当前会话标识，异步结果只回填同一会话。
 */
async function openShare(): Promise<void> {
  /** conversation：当前会话，顶栏按钮只在有会话时显示，这里再兜底判空。 */
  const conversation = chat.currentConversation
  if (!conversation) return
  if (!chat.messages.length) {
    demo.toast(t('chat.shareEmptyConversation'))
    return
  }
  shareConversationId.value = conversation.id
  shareVisibility.value = 'internal'
  shareExpires.value = 7
  createdShare.value = null
  shares.value = []
  shareOpen.value = true
  shareLoading.value = true
  try {
    /** items：服务端返回的本会话分享列表，含已过期与已撤销。 */
    const items = await listShares(conversation.id)
    // 等待期间弹窗已关或已切到别的会话时丢弃结果，不串话
    if (shareOpen.value && shareConversationId.value === conversation.id) {
      shares.value = items
    }
  } catch (err) {
    demo.toast(t('chat.shareListFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    if (shareConversationId.value === conversation.id) shareLoading.value = false
  }
}
/**
 * 创建分享链接：按所选可见范围与有效期创建对话快照分享，成功后在弹窗内
 * 显示链接供复制，并把新条目放到已有分享列表最前。
 */
async function onCreateShare(): Promise<void> {
  /** conversationId：打开弹窗时捕获的会话标识。 */
  const conversationId = shareConversationId.value
  if (!conversationId || shareCreating.value) return
  shareCreating.value = true
  try {
    /** share：服务端已创建的分享，含完整链接 url。 */
    const share = await createShare(conversationId, {
      visibility: shareVisibility.value,
      // 0 表示长期有效：不传 expiresInDays，契约口径为长期（仍可手动撤销）
      ...(shareExpires.value ? { expiresInDays: shareExpires.value } : {}),
    })
    if (shareConversationId.value !== conversationId) return
    createdShare.value = share
    shares.value = [share, ...shares.value.filter((item) => item.id !== share.id)]
  } catch (err) {
    // 403 多为管理员已关闭公开分享，apiErrorMessage 带服务端原因如实提示
    demo.toast(t('chat.shareCreateFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    shareCreating.value = false
  }
}
/**
 * 复制分享链接到剪贴板；未授权本地能力时提示开启（与复制回答同一通道）。
 * @param share 要复制链接的分享条目。
 */
async function copyShareLink(share: Share): Promise<void> {
  /** ok：剪贴板是否写入成功。 */
  const ok = share.url ? await desktop.clipboardWrite(share.url) : false
  demo.toast(ok ? t('chat.shareLinkCopied') : t('chat.clipboardDeniedToast'))
}
/**
 * 撤销一条分享：服务端撤销后链接立即失效，成功后本地把该条状态改已撤销
 * （含刚创建链接区），不整表重拉。
 * @param share 要撤销的分享条目，只对 active 条目显示撤销按钮。
 */
async function onRevokeShare(share: Share): Promise<void> {
  if (revokingShareId.value) return
  revokingShareId.value = share.id
  try {
    await revokeShare(share.id)
    shares.value = shares.value.map((item) =>
      item.id === share.id ? { ...item, status: 'revoked' } : item,
    )
    if (createdShare.value?.id === share.id) {
      createdShare.value = { ...createdShare.value, status: 'revoked' }
    }
    demo.toast(t('chat.shareRevokedToast'))
  } catch (err) {
    demo.toast(t('chat.shareRevokeFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    revokingShareId.value = null
  }
}
/**
 * 分享可见范围文案。
 * @param visibility 可见范围：internal 企业内部、public 公开链接。
 * @returns 当前语言的可见范围名称。
 */
function shareVisibilityLabel(visibility: ShareVisibility): string {
  return visibility === 'public' ? t('chat.sharePublic') : t('chat.shareInternal')
}
/**
 * 分享状态文案。
 * @param share 分享条目。
 * @returns 当前语言的状态名称：有效/已过期/已撤销。
 */
function shareStatusLabel(share: Share): string {
  if (share.status === 'expired') return t('chat.shareStatusExpired')
  if (share.status === 'revoked') return t('chat.shareStatusRevoked')
  return t('chat.shareStatusActive')
}
/**
 * 分享时间文案：按当前语言格式化服务端 ISO 时间，解析不了原样返回不编造。
 * @param iso ISO 8601 带时区时间字符串。
 * @returns 本地化日期时间文案。
 */
function formatShareDate(iso: string): string {
  /** date：解析后的日期对象。 */
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(locale.value)
}
/**
 * 打开导出弹窗：无消息时先提示不导出空对话；格式重置为 Markdown。
 */
function openExport(): void {
  if (!chat.currentConversation) return
  if (!chat.messages.length) {
    demo.toast(t('chat.exportEmptyConversation'))
    return
  }
  exportFormat.value = 'markdown'
  exportOpen.value = true
}
/**
 * 导出文件名：会话标题去掉路径与文件系统非法字符并限长，
 * 扩展名按格式取 md/pdf/docx；标题为空时用品牌名兜底。
 * @param title 会话标题。
 * @param format 导出格式。
 * @returns 带扩展名的保存文件名。
 */
function exportFileName(title: string, format: ExportFormat): string {
  /** ext：格式对应的文件扩展名，markdown 落盘为 .md。 */
  const ext = format === 'markdown' ? 'md' : format
  /** base：清洗后的文件名前缀，去非法字符与首尾空格点、限长 80 字。 */
  const base = title
    .replace(/[\\/:*?"<>|\u0000-\u001f]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^[. ]+|[. ]+$/g, '')
    .slice(0, 80)
  return `${base || 'SavaWork'}.${ext}`
}
/**
 * 导出并下载当前对话：经 api/chat 带鉴权取文件 blob，再用浏览器 a 标签
 * download 保存（Electron 渲染进程同样可用，落盘位置由主进程下载处理决定）；
 * 成功关弹窗并 toast，失败保留弹窗可换格式重试。
 */
async function onExportConversation(): Promise<void> {
  /** conversation：导出开始时的当前会话，标题用于保存文件名。 */
  const conversation = chat.currentConversation
  if (!conversation || exporting.value) return
  exporting.value = true
  try {
    /** blob：服务端导出的文件内容。 */
    const blob = await exportConversation(conversation.id, exportFormat.value)
    /** objectUrl：blob 的临时本地地址，点完下载后释放。 */
    const objectUrl = URL.createObjectURL(blob)
    /** link：临时下载锚点，download 属性指定保存文件名。 */
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = exportFileName(conversation.title, exportFormat.value)
    document.body.appendChild(link)
    link.click()
    link.remove()
    // 延后释放临时地址，确保浏览器/Electron 已接管下载
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
    exportOpen.value = false
    demo.toast(t('chat.exportedToast'))
  } catch (err) {
    demo.toast(t('chat.exportFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    exporting.value = false
  }
}
</script>

<template>
  <!-- 顶栏：模式标语、本人摘要/分享/导出入口与用户头像；无当前会话时三入口都不显示 -->
  <header class="chatHeader">
    <span class="modeTip">{{ chat.mode === 'chat' ? t('chat.title') : t('chat.taskTitle') }}</span>
    <div class="spacer" />
    <button v-if="chat.currentConversation" class="headBtn" @click="openSummary">
      {{ t('chat.summaryView') }}
    </button>
    <button v-if="SHARE_ENABLED && chat.currentConversation" class="headBtn" @click="openShare">
      {{ t('chat.shareChat') }}
    </button>
    <button v-if="chat.currentConversation" class="headBtn" @click="openExport">
      {{ t('chat.exportChat') }}
    </button>
    <div class="avatar">{{ auth.user?.name?.[0] ?? t('chat.userAvatarFallback') }}</div>
  </header>
  <section class="chatSec">
    <ConversationList />
    <div class="chatMain">
      <div ref="msgsEl" class="msgs" @scroll="onMessagesScroll" @click="onMsgsClick">
        <div v-if="chat.messagesLoading" class="msgsState">{{ t('chat.messagesLoading') }}</div>
        <div v-else-if="chat.hasMore" class="msgsState">
          {{ chat.olderLoading ? t('chat.loadingOlder') : t('chat.loadOlder') }}
        </div>
        <!-- 欢迎区：固定推荐问题点击只填入输入框 -->
        <div v-if="chat.showWelcome" class="welcome">
          <h1>{{ t('chat.welcomeTitle') }}</h1>
          <p>{{ t('chat.welcomeDesc') }}</p>
          <div class="chips">
            <button v-for="c in chips" :key="c" class="chip" @click="fillQuestion(c)">
              {{ c }}
            </button>
          </div>
        </div>
        <div
          v-for="msg in chat.messages"
          :key="msg.id"
          class="msg"
          :class="{ me: msg.role === 'user' }"
        >
          <div class="mav">
            {{
              msg.role === 'user'
                ? (auth.user?.name?.[0] ?? t('chat.userAvatarFallback'))
                : t('chat.aiAvatar')
            }}
          </div>
          <div class="msgCol">
            <div class="who">{{ msg.role === 'user' ? t('chat.meName') : t('chat.aiName') }}</div>
            <div class="body">
              <!-- 思考过程：真实深度思考才显示，生成中展开、完成自动折叠留入口 -->
              <div v-if="isThinkingVisible(msg)" class="thinkingBox">
                <button class="ghostBtn thinkingHead" @click="toggleThinking(msg)">
                  {{
                    msg.status === 'generating' ? t('chat.thinking') : t('chat.thinkingDone')
                  }}
                  ·
                  {{
                    isThinkingOpen(msg, thinkingOpen[msg.id])
                      ? t('chat.thinkingCollapse')
                      : t('chat.thinkingExpand')
                  }}
                </button>
                <div
                  v-if="isThinkingOpen(msg, thinkingOpen[msg.id]) && msg.reasoningContent"
                  class="thinkingBody"
                >
                  {{ msg.reasoningContent }}
                </div>
              </div>
              <!-- Markdown 安全渲染：renderMarkdown 已转义原始 HTML 并消毒，代码只显示不执行 -->
              <!-- eslint-disable-next-line vue/no-v-html -->
              <div v-if="msg.content" class="mdBody" v-html="renderMarkdown(msg.content)" />
              <div v-else-if="msg.status === 'generating'" class="genState">
                {{ chat.progressLabel || t('chat.generating') }}
              </div>
              <!-- 用户附件真实状态 -->
              <div v-if="msg.attachments?.length" class="msgAttachments">
                <span v-for="att in msg.attachments" :key="att.id" class="msgAttachment">
                  {{ att.name }} · {{ attachmentStatus(att) }}
                </span>
              </div>
              <!-- 路线/阶段状态：未开通路线如实展示，不伪造出处或交付 -->
              <div v-if="msg.role === 'assistant' && routeLabel(msg)" class="routeState">
                {{ routeLabel(msg) }}
              </div>
              <div
                v-if="msg.status === 'generating' && msg.content && chat.progressLabel"
                class="genState"
              >
                {{ chat.progressLabel }}
              </div>
              <!-- 出处：服务端真实下发才显示 -->
              <div v-if="msg.sources?.length" class="src">
                {{ t('chat.sourcesTitle') }}：
                <span v-for="(src, i) in msg.sources" :key="`${src.title}-${i}`">
                  {{ src.title }}<template v-if="src.page"> · {{ src.page }}</template>
                  <template v-if="i < msg.sources.length - 1">；</template>
                </span>
              </div>
              <!-- 摘要未完成不完整提示：服务端下发标记才显示，无数据不占位 -->
              <div v-if="summaryIncompleteLabel(msg)" class="summaryIncompleteNotice" role="note">
                {{ summaryIncompleteLabel(msg) }}
              </div>
              <!-- 工具调用过程：服务端下发才显示，明示用了哪个插件哪个工具 -->
              <div v-if="msg.toolCalls?.length" class="toolCalls">
                <div v-for="(call, i) in msg.toolCalls" :key="`${call.toolName}-${i}`">
                  {{ call.pluginName ? `${call.pluginName} · ` : '' }}{{ call.toolName }}
                  <span v-if="call.summary" class="muted"> · {{ call.summary }}</span>
                </div>
              </div>
              <!-- 高风险工具确认入口：弹窗被暂时关掉时可从这里重新打开 -->
              <div v-if="msg.confirmation && isToolConfirmation(msg.confirmation)" class="confirmation">
                <div class="confirmationPrompt">
                  {{ msg.confirmation.prompt || t('plugins.toolConfirmTitle') }}
                </div>
                <div class="confirmationBtns">
                  <button class="primary" @click="dismissedToolConfirmationId = ''">
                    {{ t('plugins.toolConfirmTitle') }}
                  </button>
                </div>
              </div>
              <!-- 待确认选项：普通澄清点选承接发送，也可自由输入 -->
              <div v-else-if="msg.confirmation" class="confirmation">
                <!-- 正文与待确认问题相同时只显示一次，避免同一句话出现两遍 -->
                <div
                  v-if="(msg.content || '').trim() !== (msg.confirmation.prompt || '').trim()"
                  class="confirmationPrompt"
                >
                  {{ msg.confirmation.prompt || t('chat.confirmationTitle') }}
                </div>
                <div class="confirmationBtns">
                  <button
                    v-for="option in msg.confirmation.options"
                    :key="option.id"
                    class="ghostBtn"
                    :disabled="chat.generating || chat.sending"
                    :title="option.description"
                    @click="chooseConfirmation(msg, option)"
                  >
                    {{ option.label }}
                  </button>
                </div>
              </div>
              <!-- 失败状态：保留问题与失败原因，提供重新生成/切换模型 -->
              <div v-if="msg.status === 'failed'" class="errBox">
                <div>{{ msg.errorMessage || t('chat.answerFailed') }}</div>
                <div class="errBtns">
                  <button class="primary" @click="regen(msg)">{{ t('chat.retry') }}</button>
                  <button class="ghostBtn" @click="switchModel">{{ t('chat.switchModel') }}</button>
                </div>
              </div>
            </div>
            <div v-if="msg.role === 'user'" class="msgActions">
              <button class="actBtn" :disabled="chat.generating" @click="editQ(msg)">
                {{ t('chat.editQuestion') }}
              </button>
            </div>
            <div v-else-if="msg.status !== 'generating'" class="msgFoot">
              <span class="footBtns">
                <button class="actBtn ico" :title="t('chat.copyAnswer')" @click="copyAns(msg)">
                  ⧉
                </button>
                <button
                  class="actBtn ico"
                  :title="t('chat.regenerate')"
                  :disabled="chat.generating || chat.sending"
                  @click="regen(msg)"
                >
                  ↻
                </button>
              </span>
              <span v-if="canRate(msg)" class="rate">
                {{ t('chat.rateLabel') }}
                <button
                  v-for="i in 11"
                  :key="i - 1"
                  :class="{ sel: msg.rating === i - 1 }"
                  @click="rate(msg, i - 1)"
                >
                  {{ i - 1 }}
                </button>
              </span>
            </div>
            <!-- 可选纠错反馈：点分后展开，低分重点引导但不强制 -->
            <div v-if="canRate(msg) && feedbackOpen[msg.id]" class="feedbackRow">
              <input
                v-model="feedbackDrafts[msg.id]"
                maxlength="500"
                :placeholder="t('chat.feedbackPlaceholder')"
              >
              <button class="ghostBtn" @click="saveFeedback(msg)">
                {{ t('chat.feedbackSave') }}
              </button>
            </div>
          </div>
        </div>
      </div>
      <!-- 任务状态条：一行展示动态状态与五步执行流程，不冒充工具交付 -->
      <div v-if="chat.mode === 'task'" class="taskBar">
        {{ t('chat.statusLabel') }}<span style="color: #1d4ed8">{{ taskStatusLabel() }}</span>
        <template v-if="chat.progressLabel"> · {{ chat.progressLabel }}</template>
        <span class="steps">{{ t('chat.taskSteps') }}</span>
      </div>
      <ChatInput ref="inputRef" />
    </div>
  </section>
  <!-- 上下文摘要只读弹窗：本人查看结构化正文，第一版不提供编辑 -->
  <Modal v-if="summaryOpen" :title="t('chat.summaryTitle')" @close="summaryOpen = false">
    <div v-if="summaryLoading" class="summaryState">{{ t('chat.summaryLoading') }}</div>
    <template v-else-if="summary">
      <p v-if="summary.version" class="summaryMeta">
        {{
          t('chat.summaryMeta', {
            version: summary.version,
            count: summary.coveredMessageCount ?? 0,
          })
        }}
      </p>
      <div v-if="summary.summary" class="summaryBody">
        <h4>{{ t('chat.summaryGoal') }}</h4>
        <p>{{ summary.summary.goal || t('chat.summaryEmptyItem') }}</p>
        <h4>{{ t('chat.summaryDecisions') }}</h4>
        <ul>
          <li v-for="item in summary.summary.confirmedDecisions" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.confirmedDecisions.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryConstraints') }}</h4>
        <ul>
          <li v-for="item in summary.summary.constraintsAndPreferences" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.constraintsAndPreferences.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryFacts') }}</h4>
        <ul>
          <li v-for="item in summary.summary.keyEntitiesAndFacts" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.keyEntitiesAndFacts.length">
            {{ t('chat.summaryEmptyItem') }}
          </li>
        </ul>
        <h4>{{ t('chat.summaryCompleted') }}</h4>
        <ul>
          <li v-for="item in summary.summary.completedItems" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.completedItems.length">{{ t('chat.summaryEmptyItem') }}</li>
        </ul>
        <h4>{{ t('chat.summaryOpen') }}</h4>
        <ul>
          <li v-for="item in summary.summary.openItems" :key="item">{{ item }}</li>
          <li v-if="!summary.summary.openItems.length">{{ t('chat.summaryEmptyItem') }}</li>
        </ul>
      </div>
      <div v-else class="summaryState">{{ summaryStateLabel() }}</div>
    </template>
    <div class="modalBtns">
      <button class="primary" @click="summaryOpen = false">{{ t('common.close') }}</button>
    </div>
  </Modal>
  <!-- 分享弹窗：选可见范围与有效期创建快照链接，创建后显示链接复制，下方已有分享可撤销；
       选项选中用 primary、未选中用 ghostBtn，复用既有按钮样式不自创 -->
  <Modal v-if="shareOpen" :title="t('chat.shareTitle')" @close="shareOpen = false">
    <p class="modalDesc">{{ t('chat.shareDesc') }}</p>
    <h4 class="optionLabel">{{ t('chat.shareVisibility') }}</h4>
    <div class="optionBtns">
      <button
        :class="shareVisibility === 'internal' ? 'primary' : 'ghostBtn'"
        :disabled="shareCreating"
        @click="shareVisibility = 'internal'"
      >
        {{ t('chat.shareInternal') }}
      </button>
      <button
        :class="shareVisibility === 'public' ? 'primary' : 'ghostBtn'"
        :disabled="shareCreating"
        @click="shareVisibility = 'public'"
      >
        {{ t('chat.sharePublic') }}
      </button>
    </div>
    <p class="modalDesc">
      {{ shareVisibility === 'public' ? t('chat.sharePublicDesc') : t('chat.shareInternalDesc') }}
    </p>
    <h4 class="optionLabel">{{ t('chat.shareExpires') }}</h4>
    <div class="optionBtns">
      <button
        v-for="option in shareExpiryOptions"
        :key="option.value"
        :class="shareExpires === option.value ? 'primary' : 'ghostBtn'"
        :disabled="shareCreating"
        @click="shareExpires = option.value"
      >
        {{ option.label }}
      </button>
    </div>
    <!-- 创建成功链接区：只读输入框展示完整链接，复制走本地能力剪贴板通道 -->
    <div v-if="createdShare" class="shareCreatedBox">
      <h4 class="optionLabel">{{ t('chat.shareCreated') }}</h4>
      <div class="feedbackRow">
        <input readonly :value="createdShare.url" @focus="($event.target as HTMLInputElement).select()">
        <button
          class="ghostBtn"
          :disabled="createdShare.status !== 'active'"
          @click="copyShareLink(createdShare)"
        >
          {{ t('chat.shareCopyLink') }}
        </button>
      </div>
    </div>
    <!-- 已有分享列表：含已过期/已撤销如实展示状态，只有有效条目可复制与撤销 -->
    <h4 class="optionLabel">{{ t('chat.shareListTitle') }}</h4>
    <div v-if="shareLoading" class="shareState">{{ t('chat.shareListLoading') }}</div>
    <div v-else-if="!shares.length" class="shareState">{{ t('chat.shareListEmpty') }}</div>
    <div v-else class="shareList">
      <div v-for="share in shares" :key="share.id" class="shareItem">
        <div class="shareItemMain">
          <div class="shareItemMeta">
            {{
              t('chat.shareMeta', {
                visibility: shareVisibilityLabel(share.visibility),
                status: shareStatusLabel(share),
                date: formatShareDate(share.createdAt),
              })
            }}
          </div>
          <div class="shareItemSub">
            {{
              share.expiresAt
                ? t('chat.shareExpiresAt', { date: formatShareDate(share.expiresAt) })
                : t('chat.shareNeverExpires')
            }}
          </div>
        </div>
        <div v-if="share.status === 'active'" class="shareItemBtns">
          <button v-if="share.url" class="ghostBtn" @click="copyShareLink(share)">
            {{ t('chat.shareCopyLink') }}
          </button>
          <button
            class="ghostBtn"
            :disabled="revokingShareId === share.id"
            @click="onRevokeShare(share)"
          >
            {{ t('chat.shareRevoke') }}
          </button>
        </div>
      </div>
    </div>
    <div class="modalBtns">
      <button class="ghostBtn" @click="shareOpen = false">{{ t('common.close') }}</button>
      <button class="primary" :disabled="shareCreating" @click="onCreateShare">
        {{ shareCreating ? t('chat.shareCreating') : t('chat.shareCreate') }}
      </button>
    </div>
  </Modal>
  <!-- 产物图片全屏预览：点击消息内产物图打开，点遮罩或关闭按钮关闭；图片按窗口等比放大看清数值 -->
  <div v-if="previewImage" class="imagePreview" @click="previewImage = null">
    <img class="imagePreviewImg" :src="previewImage.src" :alt="previewImage.alt" />
    <button class="ghostBtn imagePreviewClose" @click.stop="previewImage = null">
      {{ t('common.close') }}
    </button>
  </div>
  <!-- 导出弹窗：选 Markdown/PDF/DOCX 后带鉴权下载保存，选项样式同分享弹窗 -->
  <Modal v-if="exportOpen" :title="t('chat.exportTitle')" @close="exportOpen = false">
    <p class="modalDesc">{{ t('chat.exportDesc') }}</p>
    <h4 class="optionLabel">{{ t('chat.exportFormat') }}</h4>
    <div class="optionBtns">
      <button
        v-for="option in exportFormatOptions"
        :key="option.value"
        :class="exportFormat === option.value ? 'primary' : 'ghostBtn'"
        :disabled="exporting"
        @click="exportFormat = option.value"
      >
        {{ option.label }}
      </button>
    </div>
    <div class="modalBtns">
      <button class="ghostBtn" @click="exportOpen = false">{{ t('common.close') }}</button>
      <button class="primary" :disabled="exporting" @click="onExportConversation">
        {{ exporting ? t('chat.exporting') : t('chat.exportDownload') }}
      </button>
    </div>
  </Modal>
  <!-- 高风险工具确认弹窗：写入/发送/删除/审批/付款类逐次确认，允许才执行 -->
  <Modal
    v-if="visibleToolConfirmation"
    :title="t('plugins.toolConfirmTitle')"
    @close="dismissedToolConfirmationId = visibleToolConfirmation.detail.confirmationId"
  >
    <p class="modalDesc">{{ t('plugins.toolConfirmDesc') }}</p>
    <p v-if="visibleToolConfirmation.confirmation.prompt" class="toolConfirmPrompt">
      {{ visibleToolConfirmation.confirmation.prompt }}
    </p>
    <table>
      <tbody>
        <tr v-if="visibleToolConfirmation.detail.pluginName">
          <td style="width: 110px" class="muted">{{ t('plugins.toolConfirmPlugin') }}</td>
          <td>{{ visibleToolConfirmation.detail.pluginName }}</td>
        </tr>
        <tr>
          <td style="width: 110px" class="muted">{{ t('plugins.toolConfirmTool') }}</td>
          <td>{{ visibleToolConfirmation.detail.toolName }}</td>
        </tr>
        <tr>
          <td style="width: 110px" class="muted">{{ t('plugins.toolConfirmRisk') }}</td>
          <td>{{ toolRiskLabel(visibleToolConfirmation.detail.riskLevel) }}</td>
        </tr>
        <tr v-if="visibleToolConfirmation.detail.argumentsSummary">
          <td style="width: 110px" class="muted">{{ t('plugins.toolConfirmArguments') }}</td>
          <td class="toolConfirmArgs">{{ visibleToolConfirmation.detail.argumentsSummary }}</td>
        </tr>
        <tr v-if="visibleToolConfirmation.detail.impact">
          <td style="width: 110px" class="muted">{{ t('plugins.toolConfirmImpact') }}</td>
          <td>{{ visibleToolConfirmation.detail.impact }}</td>
        </tr>
      </tbody>
    </table>
    <div class="modalBtns">
      <button
        class="ghostBtn"
        :disabled="chat.toolConfirming"
        @click="dismissedToolConfirmationId = visibleToolConfirmation.detail.confirmationId"
      >
        {{ t('plugins.toolConfirmLater') }}
      </button>
      <button
        class="ghostBtn danger"
        :disabled="chat.toolConfirming"
        @click="decideToolConfirmation(false)"
      >
        {{ t('plugins.toolConfirmReject') }}
      </button>
      <button
        class="primary"
        :disabled="chat.toolConfirming"
        @click="decideToolConfirmation(true)"
      >
        {{ t('plugins.toolConfirmAllow') }}
      </button>
    </div>
  </Modal>
</template>

<style scoped lang="scss">
.chatHeader {
  height: 54px;
  background: #fff;
  border-bottom: 1px solid #f0f1f4;
  flex: none;
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 0 20px;
  .modeTip {
    color: var(--sw-muted);
    font-size: 14px;
  }
  .spacer {
    flex: 1;
  }
  .headBtn {
    border: 1px solid #e5e7eb;
    background: #fff;
    border-radius: 8px;
    padding: 7px 11px;
    height: auto;
    font-size: 13px;
  }
  .avatar {
    width: 32px;
    height: 32px;
    border-radius: 50%;
    background: #ffedd5;
    color: var(--sw-accent);
    display: flex;
    align-items: center;
    justify-content: center;
    font-weight: 800;
  }
}
.chatSec {
  display: flex;
  flex-direction: row;
  flex: 1;
  min-height: 0;
  background: #fff;
}
.chatMain {
  flex: 1;
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.msgs {
  flex: 1;
  overflow: auto;
  padding: 20px 16px;
  background: #fff;
}
.welcome {
  margin: 28px 4px 0;
  h1 {
    font-size: 22px;
    color: var(--sw-text-strong);
  }
  p {
    color: var(--sw-muted);
  }
  .chips {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 22px;
  }
  .chip {
    background: var(--sw-sidebar-bg);
    border: 1px solid var(--sw-border);
    color: #374151;
    border-radius: 999px;
    padding: 8px 15px;
    height: auto;
    &:hover {
      border-color: #d8d5cf;
      color: var(--sw-text-strong);
      background: var(--sw-sidebar-hover);
    }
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
  // 含产物图的消息（如 Excel 图表）：消息列占满除头像外的全部宽度，
  // 图表才有足够横向空间看清坐标与数值；普通文字消息仍保持 78% 不变
  &.hasArtifactImage .msgCol {
    flex: 1;
    max-width: calc(100% - 46px);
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
    word-break: break-word;
  }
  .src {
    font-size: 12px;
    color: var(--sw-blue);
    margin-top: 9px;
  }
  .thinkingBox {
    margin-bottom: 8px;
  }
  .thinkingHead {
    font-size: 12px;
    padding: 4px 10px;
  }
  .thinkingBody {
    margin-top: 6px;
    padding: 8px 10px;
    border-left: 3px solid var(--sw-border);
    color: var(--sw-muted);
    font-size: 13px;
    white-space: pre-wrap;
    word-break: break-word;
  }
  .applyBtn {
    margin-top: 8px;
  }
  .errBtns {
    margin-top: 8px;
    display: flex;
    gap: 8px;
  }
  .msgActions {
    margin-top: 6px;
  }
  .msgFoot {
    display: flex;
    align-items: center;
    gap: 24px;
    margin-top: 6px;
  }
  .footBtns {
    display: flex;
    gap: 6px;
  }
  .actBtn {
    border: 0;
    background: transparent;
    color: #9aa3b2;
    font-size: 12px;
    padding: 5px 10px;
    border-radius: 8px;
    height: auto;
    &:hover {
      background: #f3f1ed;
      color: #374151;
    }
    &.ico {
      font-size: 15px;
      padding: 4px 7px;
      color: #8a94a6;
      &:hover {
        color: var(--sw-text-strong);
      }
    }
  }
  .rate {
    font-size: 12px;
    color: #b6bcc7;
    button {
      width: 22px;
      height: 20px;
      padding: 0;
      font-size: 11px;
      color: #9aa3b2;
      border: 1px solid var(--sw-border);
      background: transparent;
      border-radius: 6px;
      margin-left: 2px;
      &:hover {
        background: #f3f1ed;
        color: #374151;
      }
      &.sel {
        background: #374151;
        border-color: #374151;
        color: #fff;
      }
    }
  }
}
.taskBar {
  margin: 0 16px 10px;
  background: #eff6ff;
  border: 1px solid #bfdbfe;
  border-radius: 12px;
  padding: 12px 16px;
  font-size: 13px;
  /* 执行步骤与状态同行展示，左侧留间隔区分两段文案 */
  .steps {
    margin-left: 12px;
    color: #374151;
  }
}
.msgsState {
  text-align: center;
  color: var(--sw-faint);
  font-size: 12.5px;
  padding: 4px 0 14px;
}
.mdBody {
  white-space: normal;
  // 正文内普通图片：不超出消息宽度，高度等比
  :deep(img) {
    max-width: 100%;
    height: auto;
  }
  // 产物图片（技能生成的图表等）：占满消息正文宽度放大显示，
  // 白底加边框与圆角同消息附件标签，点击进全屏预览（zoom-in 光标提示可点）
  :deep(img.artifactImage) {
    display: block;
    width: 100%;
    height: auto;
    margin: 10px 0;
    background: #fff;
    border: 1px solid #e5e0d8;
    border-radius: 10px;
    cursor: zoom-in;
  }
  :deep(p) {
    margin: 0 0 8px;
    &:last-child {
      margin-bottom: 0;
    }
  }
  :deep(pre) {
    overflow-x: auto;
    background: #fff;
    border: 1px solid #f0eee9;
    border-radius: 10px;
    padding: 10px 12px;
  }
  :deep(code) {
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: 12.5px;
  }
}
.genState,
.routeState {
  color: var(--sw-faint);
  font-size: 12.5px;
  margin-top: 8px;
}
// 摘要未完成不完整提示：出处下方小字警示，与路线状态同字号、橙色提醒不抢正文
.summaryIncompleteNotice {
  color: var(--sw-accent);
  font-size: 12.5px;
  margin-top: 8px;
  line-height: 1.5;
}
.msgAttachments {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
  .msgAttachment {
    background: #fff;
    border: 1px solid #e5e0d8;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 12px;
    color: var(--sw-muted);
  }
}
.toolCalls {
  margin-top: 10px;
  font-size: 12.5px;
  color: var(--sw-muted);
  line-height: 1.7;
}
.toolConfirmPrompt {
  font-weight: 600;
  line-height: 1.6;
}
.toolConfirmArgs {
  white-space: pre-wrap;
  word-break: break-word;
}
.confirmation {
  margin-top: 12px;
  .confirmationPrompt {
    font-weight: 600;
    margin-bottom: 8px;
  }
  .confirmationBtns {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
}
.errBox {
  margin-top: 10px;
  color: #b91c1c;
}
.feedbackRow {
  display: flex;
  gap: 8px;
  margin-top: 8px;
  input {
    flex: 1;
    min-width: 0;
    padding: 7px 10px;
    height: auto;
    border: 1px solid #e5e7eb;
    border-radius: 8px;
    background: #fff;
  }
}
.summaryState,
.summaryMeta {
  color: var(--sw-muted);
  line-height: 1.7;
}
.summaryBody {
  max-height: 55vh;
  overflow-y: auto;
  line-height: 1.7;
  h4 {
    margin: 16px 0 6px;
    font-size: 14px;
  }
  p,
  ul {
    margin: 0;
  }
  ul {
    padding-left: 20px;
  }
}
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
// 分享/导出弹窗说明文字：与摘要状态同色同行高
.modalDesc {
  color: var(--sw-muted);
  line-height: 1.7;
  margin: 0 0 4px;
}
// 分享/导出弹窗分组标题：与摘要正文 h4 同字号间距
.optionLabel {
  margin: 16px 0 6px;
  font-size: 14px;
}
// 选项按钮行：与待确认选项按钮行同布局，按钮本身复用 primary/ghostBtn
.optionBtns {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
// 创建成功链接区：与上方选项拉开间距，输入框复用 feedbackRow 样式
.shareCreatedBox {
  margin-top: 4px;
}
// 已有分享列表状态（加载中/暂无）：与摘要状态同色
.shareState {
  color: var(--sw-muted);
  line-height: 1.7;
}
// 已有分享列表：条目纵向排列，列表过长时弹窗内滚动
.shareList {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 32vh;
  overflow-y: auto;
}
// 分享条目：边框与圆角同消息附件标签，左侧信息、右侧复制/撤销按钮
.shareItem {
  display: flex;
  align-items: center;
  gap: 10px;
  border: 1px solid #e5e0d8;
  border-radius: 8px;
  padding: 8px 10px;
  .shareItemMain {
    flex: 1;
    min-width: 0;
  }
  .shareItemMeta {
    font-size: 13px;
    line-height: 1.5;
  }
  .shareItemSub {
    font-size: 12px;
    color: var(--sw-muted);
    line-height: 1.5;
  }
  .shareItemBtns {
    display: flex;
    gap: 8px;
    flex: none;
  }
}
// 产物图片全屏预览层：固定铺满窗口，深色遮罩衬托白底图表，点击任意处关闭
.imagePreview {
  position: fixed;
  inset: 0;
  z-index: 1000;
  background: rgba(17, 24, 39, 0.82);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  box-sizing: border-box;
  cursor: zoom-out;
  // 预览图片：按窗口等比放大到最大可视尺寸，不裁剪、不变形
  .imagePreviewImg {
    max-width: 96vw;
    max-height: 92vh;
    width: auto;
    height: auto;
    background: #fff;
    border-radius: 10px;
  }
  // 关闭按钮：右上角悬浮，复用 ghostBtn 样式，只补定位与白底保证深色遮罩上可见
  .imagePreviewClose {
    position: absolute;
    top: 16px;
    right: 16px;
    background: #fff;
  }
}
</style>
