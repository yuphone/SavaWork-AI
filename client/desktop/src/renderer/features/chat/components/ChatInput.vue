<script setup lang="ts">
/**
 * 聊天输入框组件：消息流下方的输入区，含附件标签、自适应高度文本框与工具行。
 *
 * 职责：收集问题文本与本次发送选项（深度思考、智能搜索联网、真实附件），
 * 点发送或按 Enter 时调用 chat store 真实发送/修改问题，成功后才清空；
 * 任务模式下工具行额外出现工作区与权限选择。
 * 模型下拉接真实接口 GET /models，深度思考仅所选模型支持时可用；
 * 当前模型不是公司指定模型时常驻内部资料提示并显示在线标识，
 * 公司指定由企业自主设置，切换到指定模型后提示消失。
 * 上传文件、语音录入属本地能力，调用前先查设置里的授权开关，未授权只提示不执行。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import AppIcon from '@/components/AppIcon.vue'
import { useSettingsStore } from '@/features/settings/store'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import { useModelsStore } from '../modelStore'
import { useChatStore, type ChatSendOptions } from '../store'
import { uploadChatAttachment, type ChatAttachment, type PermissionMode } from '@/lib/api/chat'
import { transcribeVoice } from '@/lib/api/voice'
import {
  appendTranscript,
  formatVoiceDuration,
  pickVoiceMimeType,
  VOICE_MAX_DURATION_SECONDS,
} from '@/lib/voiceRecording'

/** 国际化取词函数与当前语言：界面文案经 t() 取词，切语言时重拉模型列表。 */
const { t, locale } = useI18n()
/** 全局 toast store：操作成功/失败反馈。 */
const demo = useDemoStore()
/** 可用模型 store：GET /models 列表与当前选中，默认个人偏好或企业默认。 */
const modelsStore = useModelsStore()
/** 设置 store：读取本地能力授权开关（选择文件、麦克风），未授权时拦截对应操作。 */
const settingsStore = useSettingsStore()
/** 聊天 store：当前模式、生成状态与真实发送/停止动作来源。 */
const chat = useChatStore()
/** 输入框当前文本，与文本框双向绑定；发送后清空。 */
const text = ref('')
/** 「深度思考」开关是否选中，发送时随 opts.deep 一起上报。 */
const deep = ref(false)
/** 「智能搜索」开关是否选中；选中才允许联网搜索，未选中只能查内部资料库。 */
const web = ref(false)
/** 任务模式的工作区选择（默认工作区/选择本地文件夹），仅任务模式显示。 */
const workspace = ref('默认工作区')
/** 任务模式权限档位（契约 permissionMode），切换时 toast 提示。 */
const permission = ref<PermissionMode>('default')
/**
 * 输入框附件本地状态：上传中先占位显示真实进度，成功后保存服务端附件，
 * 失败保留错误标签供移除；发送只带上传成功的 attachmentIds。
 */
interface PendingAttachment {
  /** 本地唯一键，上传完成前无服务端标识时作渲染 key。 */
  key: string
  /** 文件名，标签展示。 */
  name: string
  /** 文件大小字节，总量校验与展示用。 */
  size: number
  /** 上传百分比；未知总大小或已完成时为 null。 */
  percent: number | null
  /** 是否仍在上传；为 true 时禁止发送。 */
  uploading: boolean
  /** 服务端上传成功附件；上传中或失败时缺省。 */
  attachment?: ChatAttachment
  /** 上传失败可展示原因；成功时缺省。 */
  error?: string
}
/** 已添加附件状态列表，发送成功后清空，失败保留供重试。 */
const attachments = ref<PendingAttachment[]>([])
/** 正在修改的原用户消息标识；为 null 表示普通发送。 */
const editingMessageId = ref<string | null>(null)
/** 是否正在录音；为 true 时话筒按钮显示红色波纹，再点一次结束并转写。 */
const recording = ref(false)
/** 是否正在上传转写；为 true 时话筒禁用、不可发送，状态条显示转写中。 */
const transcribing = ref(false)
/** 本次已录秒数（整数），录音状态条按 m:ss 显示，达到上限自动结束。 */
const recordSeconds = ref(0)
/** 隐藏的文件选择 input 的 DOM 引用，点「上传文件」时程序化触发它打开系统文件选择框。 */
const fileInput = ref<HTMLInputElement | null>(null)
/** 文本框 DOM 引用，用于自适应高度与回填问题后聚焦。 */
const area = ref<HTMLTextAreaElement | null>(null)
/** 当前所选模型是否支持深度思考：不支持时深度思考按钮禁用并自动取消选中。 */
const deepSupported = computed(() => modelsStore.selected?.supportsDeepThinking ?? false)
/**
 * 拉取可用模型列表（挂载与切语言时）：失败 toast 服务端 message，
 * 下拉显示暂无可用模型，不假装有演示模型可选。
 */
async function loadModels(): Promise<void> {
  try {
    await modelsStore.load()
  } catch (err) {
    demo.toast(t('chat.modelLoadFailed', { message: apiErrorMessage(err, t) }))
  }
}
// 挂载即拉模型列表：默认选中个人偏好或企业默认（modelStore 内口径）
onMounted(() => void loadModels())
// 切语言重拉模型列表：错误文案按新语言刷新，选中仍可用时保留不空
watch(locale, () => void loadModels())
// 所选模型不支持深度思考时自动取消深度思考选中，避免带着不可用选项发送
watch(deepSupported, (supported) => {
  if (!supported) deep.value = false
})
/** 是否可发送：文本去空格后非空才允许，发送按钮据此置灰。 */
const canSend = computed(
  () =>
    text.value.trim().length > 0 &&
    Boolean(modelsStore.selectedId) &&
    !chat.generating &&
    !chat.sending &&
    !recording.value &&
    !transcribing.value &&
    !attachments.value.some((a) => a.uploading || a.error),
)
/** 当前模型是否为公司指定模型：企业自主设置，个人模型恒为 false。 */
const companyDesignated = computed(() => modelsStore.selected?.companyDesignated ?? false)
/** 输入框占位文案：任务模式引导描述任务，聊天模式说明发送快捷键与拖文件提问；随当前语言取词。 */
const placeholder = computed(() =>
  chat.mode === 'task' ? t('chat.placeholderTask') : t('chat.placeholderChat'),
)
/**
 * 把权限档位的数据值（中文枚举，逻辑与 v-model 以此为准）映射为当前语言的展示文案，
 * 供切换权限的 toast 使用；选项本身的展示文案在模板里直接 t() 取词。
 * @param v 权限数据值：「默认权限」/「完全访问」/「只读权限」。
 * @returns 当前语言下的权限档位名称。
 */
function permLabel(v: string): string {
  if (v === 'full') return t('chat.permFull')
  if (v === 'readonly') return t('chat.permReadonly')
  return t('chat.permDefault')
}

/** 自绘下拉菜单标识：模型/工作区/权限三处共用一套弹出列表，不用原生 select 列表。 */
type MenuKind = 'model' | 'workspace' | 'permission'
/** 当前展开的自绘下拉；为 null 时全部收起，同一时刻最多展开一个。 */
const openMenu = ref<MenuKind | null>(null)
/** 键盘高亮的选项下标（上下键移动、Enter 选中）；鼠标悬停时同步到悬停项。 */
const highlighted = ref(0)
/** 工具行 DOM 引用：点工具行之外关闭下拉时靠它判断点击位置。 */
const toolsRef = ref<HTMLElement | null>(null)
/** 下拉选项的统一形态：value 为数据值，label 为主文案，sub 为辅助文案（模型服务名称等）。 */
interface MenuOption {
  /** 选项数据值：模型标识或工作区/权限的中文枚举值。 */
  value: string
  /** 选项主文案：模型名或工作区/权限展示名。 */
  label: string
  /** 选项辅助文案：模型服务名称与个人标记；无辅助时为空串。 */
  sub: string
}
/** 工作区下拉选项：数据值保持中文枚举，展示文案随语言取词。 */
const workspaceOptions = computed<MenuOption[]>(() => [
  { value: '默认工作区', label: t('chat.workspaceDefault'), sub: '' },
  { value: '选择本地文件夹…', label: t('chat.workspacePick'), sub: '' },
])
/** 权限下拉选项：数据值保持中文枚举，展示文案随语言取词。 */
const permissionOptions = computed<MenuOption[]>(() => [
  { value: 'default', label: t('chat.permDefault'), sub: '' },
  { value: 'full', label: t('chat.permFull'), sub: '' },
  { value: 'readonly', label: t('chat.permReadonly'), sub: '' },
])
/** 模型下拉选项：模型名为主，服务名称辅助，个人模型再标来源。 */
const modelOptions = computed<MenuOption[]>(() =>
  modelsStore.items.map((md) => ({
    value: md.id,
    label: md.modelName,
    sub: [
      md.name,
      md.source === 'personal' ? t('chat.modelSourcePersonal') : '',
      md.companyDesignated ? t('chat.companyDesignatedModel') : t('chat.onlineModel'),
    ]
      .filter(Boolean)
      .join(' · '),
  })),
)
/**
 * 取某下拉的选项列表。
 * @param kind 下拉标识。
 * @returns 该下拉当前选项列表。
 */
function optionsOf(kind: MenuKind): MenuOption[] {
  if (kind === 'model') return modelOptions.value
  if (kind === 'workspace') return workspaceOptions.value
  return permissionOptions.value
}
/**
 * 取某下拉当前选中值。
 * @param kind 下拉标识。
 * @returns 当前选中数据值；模型无可用时为空串。
 */
function selectedOf(kind: MenuKind): string {
  if (kind === 'model') return modelsStore.selectedId
  if (kind === 'workspace') return workspace.value
  return permission.value
}
/**
 * 下拉按钮展示文案：模型显模型名（无可用模型显加载/暂无），工作区/权限显当前档位名。
 * @param kind 下拉标识。
 * @returns 按钮上显示的文案。
 */
function triggerLabel(kind: MenuKind): string {
  if (kind === 'model') {
    if (!modelsStore.items.length)
      return modelsStore.loading ? t('chat.modelLoading') : t('chat.modelNone')
    return modelsStore.selected?.modelName ?? t('chat.modelNone')
  }
  if (kind === 'workspace' && workspace.value.includes('/'))
    return workspace.value.split('/').filter(Boolean).pop() ?? workspace.value
  return optionsOf(kind).find((o) => o.value === selectedOf(kind))?.label ?? ''
}
/**
 * 展开或收起某下拉：展开时键盘高亮落在当前选中项；模型无可用选项时不展开。
 * @param kind 下拉标识。
 */
function toggleMenu(kind: MenuKind): void {
  if (openMenu.value === kind) {
    openMenu.value = null
    return
  }
  if (!optionsOf(kind).length) return
  openMenu.value = kind
  highlighted.value = Math.max(
    0,
    optionsOf(kind).findIndex((o) => o.value === selectedOf(kind)),
  )
}
/**
 * 选中某下拉的一项并收起：权限档位变化时 toast 提示（与原原生 select 的 change 口径一致）。
 * @param kind 下拉标识。
 * @param value 选中的数据值。
 */
function pickOption(kind: MenuKind, value: string): void {
  openMenu.value = null
  if (kind === 'model') {
    modelsStore.selectedId = value
  } else if (kind === 'workspace') {
    if (value === '选择本地文件夹…') {
      // 调主进程目录选择对话框：选定目录保存为工作区边界，取消则保持原选择
      void window.savawork.pickWorkspace().then((picked) => {
        if (picked) workspace.value = picked
      })
    } else {
      workspace.value = value
    }
  } else if (permission.value !== value) {
    permission.value = value as PermissionMode
    demo.toast(t('chat.permissionSwitchedToast', { permission: permLabel(value) }))
  }
}
/**
 * 下拉按钮键盘操作：上下键展开并移动高亮，Enter/空格在展开时选中高亮项，Esc 收起。
 * @param kind 下拉标识。
 * @param e 键盘事件。
 */
function onMenuKey(kind: MenuKind, e: KeyboardEvent): void {
  /** 该下拉选项总数，键盘移动时取模循环。 */
  const total = optionsOf(kind).length
  if (!total) return
  if (e.key === 'Escape') {
    openMenu.value = null
    return
  }
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault()
    if (openMenu.value !== kind) {
      toggleMenu(kind)
    } else {
      highlighted.value = (highlighted.value + (e.key === 'ArrowDown' ? 1 : -1) + total) % total
    }
    return
  }
  if ((e.key === 'Enter' || e.key === ' ') && openMenu.value === kind) {
    e.preventDefault()
    /** 高亮项数据值，存在才选中。 */
    const value = optionsOf(kind)[highlighted.value]?.value
    if (value) pickOption(kind, value)
  }
}
/**
 * 文档级点击监听：点工具行之外收起下拉（点按钮与选项本身在工具行内，不误关）。
 * @param e 文档点击事件。
 */
function onDocClick(e: MouseEvent): void {
  if (openMenu.value && toolsRef.value && !toolsRef.value.contains(e.target as Node)) {
    openMenu.value = null
  }
}
// 挂载注册点外关闭监听，卸载移除，避免监听泄漏
onMounted(() => document.addEventListener('click', onDocClick))
onBeforeUnmount(() => document.removeEventListener('click', onDocClick))

/** 文本框高度自适应：先复位再按内容高度撑开，上限 160px，超出后框内滚动。 */
function autogrow(): void {
  /** 文本框 DOM 元素，未挂载时直接返回。 */
  const el = area.value
  if (!el) return
  el.style.height = 'auto'
  el.style.height = `${Math.min(el.scrollHeight, 160)}px`
}
/**
 * 把文本填回输入框并聚焦：欢迎区固定推荐问题只填入不直接发送；
 * 修改问题时同时记录原消息标识，发送走 edit 接口生成新分支。
 * @param value 要填入的文本。
 * @param editMessageId 修改问题原消息标识；推荐问题填入时不传并清除编辑态。
 */
function setText(value: string, editMessageId?: string): void {
  text.value = value
  editingMessageId.value = editMessageId ?? null
  autogrow()
  area.value?.focus()
}
/** 取消修改问题：只清编辑态，保留输入框文本供普通发送。 */
function cancelEdit(): void {
  editingMessageId.value = null
}
/**
 * 组装当前发送选项：模型、深度思考、智能搜索、权限、工作区与已上传附件；
 * 深度思考在模型不支持时恒为 false，服务端仍再次校验。
 * @returns chat store 发送选项。
 */
function currentOptions(): ChatSendOptions {
  return {
    modelId: modelsStore.selectedId,
    deepThinking: deepSupported.value && deep.value,
    smartSearch: web.value,
    permissionMode: permission.value,
    workspaceName: workspace.value,
    attachmentIds: attachments.value
      .map((a) => a.attachment?.id)
      .filter((id): id is string => Boolean(id)),
    ...(editingMessageId.value ? { editMessageId: editingMessageId.value } : {}),
  }
}
/**
 * 点选待确认选项承接发送：以选项文案为新消息正文，带 replyToMessageId
 * 与 confirmationOptionId，模型与工具行沿用当前选择；失败 toast 且不假装已选。
 * @param replyToMessageId 待确认回答标识。
 * @param optionId 选项标识。
 * @param label 选项展示文案。
 */
async function submitConfirmation(
  replyToMessageId: string,
  optionId: string,
  label: string,
): Promise<void> {
  if (!modelsStore.selectedId) {
    demo.toast(t('chat.noModelSelected'))
    return
  }
  if (chat.generating) {
    demo.toast(t('chat.generatingSendBlocked'))
    return
  }
  try {
    await chat.send(label, {
      ...currentOptions(),
      attachmentIds: [],
      editMessageId: undefined,
      replyToMessageId,
      confirmationOptionId: optionId,
    })
  } catch (err) {
    demo.toast(t('chat.sendFailed', { message: apiErrorMessage(err, t) }))
  }
}
defineExpose({ setText, submitConfirmation, currentOptions })
/** 点「上传文件」：先查本地能力授权，未授权只提示；已授权打开系统文件选择框。 */
function pickFiles(): void {
  if (settingsStore.settings && !settingsStore.settings.capabilities['pick-files']) {
    demo.toast(t('chat.pickFilesDeniedToast'))
    return
  }
  fileInput.value?.click()
}
/**
 * 附件标签状态文案：上传进度、解析状态、静态解读与截断提示按服务端字段展示，
 * 图片/Office/PDF 暂未解析不假装已看懂，可执行文件明确不执行。
 * @param item 附件本地状态。
 * @returns 标签辅助文案。
 */
function attachmentStatus(item: PendingAttachment): string {
  if (item.error) return item.error
  if (item.uploading) {
    return item.percent === null
      ? t('chat.attachmentUploadingUnknown')
      : t('chat.attachmentUploading', { percent: item.percent })
  }
  /** attachment：服务端上传成功附件。 */
  const attachment = item.attachment
  if (!attachment) return ''
  /** parts：状态文案片段，解析状态加分析方式/截断说明。 */
  const parts: string[] = []
  if (attachment.parseStatus === 'ready') parts.push(t('chat.attachmentReady'))
  else if (attachment.parseStatus === 'pending_parse') parts.push(t('chat.attachmentPendingParse'))
  else if (attachment.parseStatus === 'not_parsed') parts.push(t('chat.attachmentNotParsed'))
  else parts.push(t('chat.attachmentFailed'))
  if (attachment.analysisMode === 'static_text') parts.push(t('chat.attachmentStaticText'))
  if (attachment.extractedTextTruncated) parts.push(t('chat.attachmentTruncated'))
  if (attachment.parseMessage) parts.push(attachment.parseMessage)
  return parts.join(' · ')
}
/**
 * 文件选择回调：先做数量与大小前端预检（服务端配置仍是最终校验），
 * 再逐个真实上传并显示进度；成功保存服务端附件，失败保留错误标签。
 * @param e 文件 input change 事件。
 */
async function onFiles(e: Event): Promise<void> {
  /** inp：触发事件的文件 input。 */
  const inp = e.target as HTMLInputElement
  /** files：本次选中文件列表。 */
  const files = [...(inp.files ?? [])]
  inp.value = ''
  await addFiles(files)
}
/** dragActive：文件拖到输入框上方时高亮边框，提示可松手添加。 */
const dragActive = ref(false)
/**
 * 拖拽进入/悬停：阻止浏览器默认打开文件行为并高亮输入框。
 * @param e 拖拽事件。
 */
function onDragOver(e: DragEvent): void {
  e.preventDefault()
  dragActive.value = true
}
/** 拖拽离开输入框：取消高亮。 */
function onDragLeave(): void {
  dragActive.value = false
}
/**
 * 文件拖放回调：取拖入文件走与点选相同的预检与上传。
 * @param e 拖放事件。
 */
async function onDrop(e: DragEvent): Promise<void> {
  e.preventDefault()
  dragActive.value = false
  await addFiles([...(e.dataTransfer?.files ?? [])])
}
/**
 * 添加附件文件：数量与大小前端预检后逐个真实上传，点选与拖放共用。
 * @param files 本次添加文件列表。
 */
async function addFiles(files: File[]): Promise<void> {
  if (!files.length) return
  if (attachments.value.length + files.length > 5) {
    demo.toast(t('chat.attachmentTooMany'))
    return
  }
  if (files.some((f) => f.size > 20 * 1024 * 1024)) {
    demo.toast(t('chat.attachmentTooLarge'))
    return
  }
  /** totalSize：已有加本次附件总字节数。 */
  const totalSize =
    attachments.value.reduce((sum, a) => sum + a.size, 0) +
    files.reduce((sum, f) => sum + f.size, 0)
  if (totalSize > 50 * 1024 * 1024) {
    demo.toast(t('chat.attachmentTotalTooLarge'))
    return
  }
  for (const file of files) {
    /** item：上传占位状态，进度回调原地更新。 */
    const item: PendingAttachment = {
      key: `${Date.now()}-${Math.random().toString(36).slice(2)}`,
      name: file.name,
      size: file.size,
      percent: 0,
      uploading: true,
    }
    attachments.value.push(item)
    // 取数组中的响应式条目更新进度：写原始对象不触发
    // 视图刷新，上传成功也一直显示上传中 0%（2026-12-29 实测）
    const reactiveItem = attachments.value[attachments.value.length - 1]
    try {
      reactiveItem.attachment = await uploadChatAttachment(file, (progress) => {
        reactiveItem.percent = progress.percent
      })
      reactiveItem.percent = null
    } catch (err) {
      reactiveItem.error = t('chat.attachmentUploadFailed', { message: apiErrorMessage(err, t) })
    } finally {
      reactiveItem.uploading = false
    }
  }
  if (attachments.value.some((a) => a.attachment)) {
    demo.toast(t('chat.filesAddedToast', { count: attachments.value.length }))
  }
}
/** 停止生成：调用服务端停止接口，成功 toast，失败显示服务端原因。 */
async function stopGenerating(): Promise<void> {
  try {
    await chat.stopGen()
    demo.toast(t('chat.stoppedToast'))
  } catch (err) {
    demo.toast(t('chat.stopFailed', { message: apiErrorMessage(err, t) }))
  }
}
/**
 * 确认发送：真实调用 chat store，成功后才清空文本、附件与编辑态；
 * 失败保留全部输入供原样重试（幂等键由 store 复用）。
 */
async function submit(): Promise<void> {
  if (!text.value.trim()) return
  if (!modelsStore.selectedId) {
    demo.toast(t('chat.noModelSelected'))
    return
  }
  if (chat.generating) {
    demo.toast(t('chat.generatingSendBlocked'))
    return
  }
  if (!canSend.value) return
  try {
    await chat.send(text.value.trim(), currentOptions())
    text.value = ''
    attachments.value = []
    editingMessageId.value = null
    autogrow()
  } catch (err) {
    demo.toast(t('chat.sendFailed', { message: apiErrorMessage(err, t) }))
  }
}
/** 当前录音器实例；未录音时为 null，再点话筒结束/取消时靠它 stop。 */
let mediaRecorder: MediaRecorder | null = null
/** 当前麦克风媒体流；录音结束/取消/卸载时逐轨 stop，释放麦克风占用。 */
let mediaStream: MediaStream | null = null
/** 本次录音分片，结束时拼成完整 Blob 上传转写；取消时直接丢弃不上传。 */
let voiceChunks: Blob[] = []
/** 录音计时器标识（setInterval），更新已录秒数并在达到上限时自动结束。 */
let recordTimer: ReturnType<typeof setInterval> | null = null
/** 本次录音开始时刻（Date.now 毫秒），已录秒数按真实流逝时间算，不靠计时器次数累加。 */
let recordStartedAt = 0
/** 是否丢弃本次录音：点取消或组件卸载时为 true，onstop 时不上传转写。 */
let discardRecording = false
/** 丢弃时是否静默：录音出错已单独提示、组件卸载无人看提示时为 true，不再弹已取消。 */
let silentDiscard = false
/** 是否因达到时长上限自动结束：onstop 转写前先明确提示已达上限。 */
let autoStoppedRecording = false
/** 是否正在申请麦克风权限（getUserMedia 等待中）：防连点重复申请多条流。 */
let startingRecording = false

/** 清理录音计时器：结束、取消、出错与卸载共用，重复调用无副作用。 */
function clearRecordTimer(): void {
  if (recordTimer !== null) {
    clearInterval(recordTimer)
    recordTimer = null
  }
}

/** 释放麦克风媒体流全部轨道并清空引用：录音一结束就释放，不占着麦克风。 */
function releaseMediaStream(): void {
  mediaStream?.getTracks().forEach((track) => track.stop())
  mediaStream = null
}

/**
 * 录音停止后的收尾（MediaRecorder onstop）：释放麦克风与计时器；
 * 取消的录音直接丢弃并提示；正常结束把分片拼成 webm/opus 等实际格式 Blob，
 * 上传 POST /voice/transcriptions 转写（语言服务端自动识别），
 * 成功把文本追加回填到输入框当前文字之后、不自动发送，并提示录音已删除；
 * 失败或未识别到语音时保留已有文字、明确 toast 原因，不假装已填入。
 */
async function onRecordingStop(): Promise<void> {
  clearRecordTimer()
  releaseMediaStream()
  recording.value = false
  /** recorder：本次录音器，取其实际 mimeType 作 Blob 类型；用完即清空引用。 */
  const recorder = mediaRecorder
  mediaRecorder = null
  /** chunks：本次录音分片快照，清空共享数组避免下一段录音串入。 */
  const chunks = voiceChunks
  voiceChunks = []
  if (discardRecording) {
    discardRecording = false
    autoStoppedRecording = false
    recordSeconds.value = 0
    if (!silentDiscard) demo.toast(t('chat.voiceCancelledToast'))
    silentDiscard = false
    return
  }
  if (autoStoppedRecording) {
    autoStoppedRecording = false
    demo.toast(t('chat.voiceMaxDurationToast', { max: VOICE_MAX_DURATION_SECONDS }))
  }
  /** audio：拼好的完整录音，类型为录音器实际编码格式（如 audio/webm;codecs=opus）。 */
  const audio = new Blob(chunks, { type: recorder?.mimeType || 'audio/webm' })
  recordSeconds.value = 0
  if (!audio.size) {
    demo.toast(t('chat.voiceEmptyToast'))
    return
  }
  transcribing.value = true
  try {
    /** result：服务端转写结果，text 追加回填，language 为自动识别语言。 */
    const result = await transcribeVoice(audio)
    if (!result.text.trim()) {
      demo.toast(t('chat.voiceEmptyToast'))
      return
    }
    // 追加到完成时刻的当前文字之后：录音/转写期间用户新打的字一并保留，不自动发送
    text.value = appendTranscript(text.value, result.text)
    autogrow()
    area.value?.focus()
    demo.toast(t('chat.voiceDoneToast'))
  } catch (err) {
    // 转写失败保留已有文字不动，明确提示服务端原因，用户可改打字或重试
    demo.toast(t('chat.voiceTranscribeFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    transcribing.value = false
  }
}

/**
 * 结束当前录音并转写：点话筒再点一次、或达到时长上限自动调用。
 * 只调 recorder.stop，真正的拼包上传在 onstop 里做（最后分片在 stop 后才到齐）。
 * @param auto 是否因达到时长上限自动结束，决定是否提示已达上限。
 */
function stopRecording(auto = false): void {
  if (!recording.value || !mediaRecorder) return
  autoStoppedRecording = auto
  clearRecordTimer()
  try {
    mediaRecorder.stop()
  } catch {
    // 录音器已异常停止时手动走收尾，避免状态卡在录音中、麦克风不释放
    void onRecordingStop()
  }
}

/** 取消当前录音：标记丢弃后停止，onstop 时不上传、不回填，只提示已取消。 */
function cancelRecording(): void {
  if (!recording.value) return
  discardRecording = true
  stopRecording()
}

/**
 * 话筒按钮开关逻辑（点击开始、再点结束）：转写中不响应；
 * 录音中再点为结束并转写；开始前先查「麦克风」本地能力授权，
 * 关闭时明确提示先开启、不申请系统权限；环境不支持 getUserMedia /
 * MediaRecorder 时明确提示不可用；系统麦克风权限被拒时明确提示检查权限。
 * 录音用 webm/opus 优先编码，状态条显示已录时长与取消按钮，
 * 达到 120 秒上限自动结束转写。
 */
async function voiceIn(): Promise<void> {
  if (transcribing.value || startingRecording) return
  if (recording.value) {
    stopRecording()
    return
  }
  if (settingsStore.settings && !settingsStore.settings.capabilities.microphone) {
    demo.toast(t('chat.micDeniedToast'))
    return
  }
  if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
    demo.toast(t('chat.voiceUnavailableToast'))
    return
  }
  startingRecording = true
  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true })
  } catch {
    // 系统权限被拒或无可用麦克风：已有文字不动，明确提示检查权限
    demo.toast(t('chat.voicePermissionDeniedToast'))
    return
  } finally {
    startingRecording = false
  }
  /** mimeType：本环境支持的录音编码，webm/opus 优先；空串时用浏览器默认格式。 */
  const mimeType = pickVoiceMimeType((candidate) => MediaRecorder.isTypeSupported(candidate))
  try {
    mediaRecorder = mimeType
      ? new MediaRecorder(mediaStream, { mimeType })
      : new MediaRecorder(mediaStream)
  } catch {
    releaseMediaStream()
    demo.toast(t('chat.voiceUnavailableToast'))
    return
  }
  voiceChunks = []
  discardRecording = false
  silentDiscard = false
  autoStoppedRecording = false
  mediaRecorder.ondataavailable = (event) => {
    if (event.data.size > 0) voiceChunks.push(event.data)
  }
  mediaRecorder.onstop = () => void onRecordingStop()
  mediaRecorder.onerror = () => {
    // 录音中途出错：丢弃本次录音、释放麦克风并明确提示，不上传残缺音频
    discardRecording = true
    silentDiscard = true
    demo.toast(t('chat.voiceUnavailableToast'))
    stopRecording()
  }
  recordSeconds.value = 0
  recordStartedAt = Date.now()
  recording.value = true
  // 250ms 分片：中途出错/取消时已有分片可控；计时器同频刷新秒数并查上限
  mediaRecorder.start(250)
  recordTimer = setInterval(() => {
    recordSeconds.value = Math.floor((Date.now() - recordStartedAt) / 1000)
    if (recordSeconds.value >= VOICE_MAX_DURATION_SECONDS) stopRecording(true)
  }, 250)
  demo.toast(t('chat.voiceRecordingToast'))
}

// 组件卸载时若还在录音：丢弃并释放麦克风与计时器，不上传、不留占用
onBeforeUnmount(() => {
  if (recording.value) {
    discardRecording = true
    silentDiscard = true
    stopRecording()
  }
  clearRecordTimer()
  releaseMediaStream()
})
</script>

<template>
  <div class="composer" :class="{ dragActive }" @dragover="onDragOver" @dragleave="onDragLeave" @drop="onDrop">
    <!-- 公司指定模型常驻提示：当前模型未被企业指定时显示，在线标识与提示同现 -->
    <div v-if="modelsStore.selected && !companyDesignated" class="designatedHint" role="note">
      <span class="onlineBadge">{{ t('chat.onlineModel') }}</span>
      {{ t('chat.companyDesignatedHint') }}
    </div>
    <!-- 修改问题状态条：说明发送后生成新分支，可取消回到普通发送 -->
    <div v-if="editingMessageId" class="editBar">
      <span>{{ t('chat.editingQuestion') }}</span>
      <button class="tbtn" @click="cancelEdit">{{ t('chat.editCancel') }}</button>
    </div>
    <!-- 附件标签条：真实上传进度与服务端解析状态，点 ✕ 移除单个 -->
    <div v-if="attachments.length" class="attachBar">
      <span v-for="(item, i) in attachments" :key="item.key" class="attachTag">
        <span class="attachName">{{ item.name }}</span>
        <span class="attachState">{{ attachmentStatus(item) }}</span>
        <a href="#" :title="t('chat.attachmentRemove')" @click.prevent="attachments.splice(i, 1)">✕</a>
      </span>
    </div>
    <!-- 隐藏的文件选择框，由「上传文件」按钮程序化触发 -->
    <input ref="fileInput" type="file" multiple style="display: none" @change="onFiles">
    <!-- 语音录音状态条：录音中显示已录时长/上限与取消（复用 editBar 与 tbtn 样式），
         转写中显示上传转写提示；转写文本追加回填不自动发送，录音转写后删除 -->
    <div v-if="recording || transcribing" class="voiceBar" role="status">
      <span v-if="recording">
        {{
          t('chat.voiceRecording', {
            duration: formatVoiceDuration(recordSeconds),
            max: formatVoiceDuration(VOICE_MAX_DURATION_SECONDS),
          })
        }}
        <span class="voiceHint">{{ t('chat.voiceRecordingHint') }}</span>
      </span>
      <span v-else>{{ t('chat.voiceTranscribing') }}</span>
      <button v-if="recording" class="tbtn" @click="cancelRecording">
        {{ t('chat.voiceCancel') }}
      </button>
    </div>
    <!-- 问题文本框：Enter 发送、Shift+Enter 换行，高度随内容自适应 -->
    <textarea
      ref="area"
      v-model="text"
      :placeholder="placeholder"
      @input="autogrow"
      @keydown.enter.exact.prevent="submit"
    />
    <!-- 工具行：任务模式的工作区/权限、深度思考、模型选择、上传、智能搜索、语音、停止生成与发送 -->
    <div ref="toolsRef" class="tools">
      <!-- 工作区/权限/模型三处自绘下拉（按钮+向上弹出列表），不用原生 select 列表；
           数据值保持中文枚举/模型标识不变，展示文案随语言取词，选中项橙色勾选 -->
      <div v-if="chat.mode === 'task'" class="menuWrap">
        <button
          class="tbtn menuBtn"
          :class="{ open: openMenu === 'workspace' }"
          :title="t('chat.workspace')"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'workspace'"
          @click="toggleMenu('workspace')"
          @keydown="onMenuKey('workspace', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('workspace') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'workspace' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'workspace'" class="menuList" role="listbox">
          <button
            v-for="(o, i) in workspaceOptions"
            :key="o.value"
            class="menuItem"
            :class="{ selected: o.value === workspace, highlighted: i === highlighted }"
            role="option"
            :aria-selected="o.value === workspace"
            @mouseenter="highlighted = i"
            @click="pickOption('workspace', o.value)"
          >
            <span class="menuCheck">{{ o.value === workspace ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
          </button>
        </div>
      </div>
      <div v-if="chat.mode === 'task'" class="menuWrap">
        <button
          class="tbtn menuBtn"
          :class="{ open: openMenu === 'permission' }"
          :title="t('chat.permission')"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'permission'"
          @click="toggleMenu('permission')"
          @keydown="onMenuKey('permission', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('permission') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'permission' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'permission'" class="menuList" role="listbox">
          <button
            v-for="(o, i) in permissionOptions"
            :key="o.value"
            class="menuItem"
            :class="{ selected: o.value === permission, highlighted: i === highlighted }"
            role="option"
            :aria-selected="o.value === permission"
            @mouseenter="highlighted = i"
            @click="pickOption('permission', o.value)"
          >
            <span class="menuCheck">{{ o.value === permission ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
          </button>
        </div>
      </div>
      <button
        class="tbtn"
        :class="{ on: deep }"
        :disabled="!deepSupported"
        :title="deepSupported ? t('chat.deepThink') : t('chat.deepThinkUnsupported')"
        @click="deep = !deep"
      >
        {{ t('chat.deepThink') }}
      </button>
      <!-- 模型下拉：自绘列表，选项只来自 GET /models，模型名为主、服务名称辅助、
           个人模型标来源；无可用模型时按钮禁用显占位 -->
      <div class="menuWrap">
        <button
          class="tbtn menuBtn modelBtn"
          :class="{ open: openMenu === 'model' }"
          :title="t('chat.modelLabel')"
          :disabled="!modelsStore.items.length"
          aria-haspopup="listbox"
          :aria-expanded="openMenu === 'model'"
          @click="toggleMenu('model')"
          @keydown="onMenuKey('model', $event)"
        >
          <span class="menuBtnLabel">{{ triggerLabel('model') }}</span>
          <svg
            class="chev"
            :class="{ up: openMenu === 'model' }"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <path d="M6 9l6 6 6-6" />
          </svg>
        </button>
        <div v-if="openMenu === 'model'" class="menuList modelList" role="listbox">
          <button
            v-for="(o, i) in modelOptions"
            :key="o.value"
            class="menuItem"
            :class="{
              selected: o.value === modelsStore.selectedId,
              highlighted: i === highlighted,
            }"
            role="option"
            :aria-selected="o.value === modelsStore.selectedId"
            @mouseenter="highlighted = i"
            @click="pickOption('model', o.value)"
          >
            <span class="menuCheck">{{ o.value === modelsStore.selectedId ? '✓' : '' }}</span>
            <span class="menuItemMain">{{ o.label }}</span>
            <span class="menuItemSub">{{ o.sub }}</span>
          </button>
        </div>
      </div>
      <button class="tbtn" @click="pickFiles">
        <AppIcon name="clip" /> {{ t('chat.upload') }}
      </button>
      <button
        class="tbtn"
        :class="{ on: web }"
        :title="t('chat.smartSearchTip')"
        @click="web = !web"
      >
        {{ t('chat.smartSearch') }}
      </button>
      <button
        class="tbtn voiceBtn"
        :class="{ rec: recording }"
        :disabled="transcribing"
        :title="recording ? t('chat.voiceStop') : t('chat.voiceInput')"
        :aria-pressed="recording"
        @click="voiceIn"
      >
        <AppIcon name="mic" />
      </button>
      <button v-if="chat.generating" class="tbtn" @click="stopGenerating">
        <AppIcon name="stop" /> {{ t('chat.stopGen') }}
      </button>
      <button
        class="send"
        :title="chat.generating ? t('chat.generatingSendBlocked') : t('chat.sendTitle')"
        :disabled="!canSend"
        @click="submit"
      >
        ↑
      </button>
    </div>
  </div>
</template>

<style scoped lang="scss">
.composer {
  margin: 0 20px 18px;
  background: #fff;
  border: 1px solid #e8e6e1;
  border-radius: 24px;
  padding: 18px 18px 12px;
  box-shadow: 0 12px 36px #1f293714;
  &.dragActive {
    border-color: #e8590c;
    box-shadow: 0 0 0 3px #e8590c33;
  }
  textarea {
    width: 100%;
    border: 0;
    resize: none;
    outline: none;
    min-height: 56px;
    max-height: 160px;
    line-height: 1.6;
    font-size: 15px;
    color: var(--sw-text-strong);
    background: transparent;
    &::placeholder {
      color: #b6bcc7;
    }
    &:focus {
      border: 0;
      box-shadow: none;
    }
  }
  .designatedHint {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 0 2px 10px;
    padding: 8px 10px;
    border: 1px solid #fed7aa;
    border-radius: 10px;
    background: #fff7ed;
    color: #9a3412;
    font-size: 12.5px;
    line-height: 1.5;
    .onlineBadge {
      flex: none;
      padding: 2px 7px;
      border-radius: 999px;
      background: #ffedd5;
      color: #9a3412;
      font-weight: 700;
    }
  }
  .editBar,
  .voiceBar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin: 0 2px 10px;
    padding: 8px 10px;
    border: 1px solid var(--sw-border);
    border-radius: 10px;
    background: var(--sw-sidebar-bg);
    color: var(--sw-muted);
    font-size: 12.5px;
    .tbtn {
      height: 28px;
      padding: 0 9px;
      border: 0;
      background: transparent;
      color: var(--sw-muted);
      border-radius: 8px;
      font-size: 12.5px;
      &:hover {
        background: #f3f1ed;
        color: var(--sw-text-strong);
      }
    }
  }
  // 录音状态条辅助说明：与主状态同行弱化显示（再点结束/自动识别/转写后删除）
  .voiceBar .voiceHint {
    color: var(--sw-faint);
    margin-left: 6px;
  }
  .attachBar {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
    padding: 2px 4px 8px;
  }
  .attachTag {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    background: #f3f1ed;
    border: 1px solid #e5e0d8;
    border-radius: 8px;
    padding: 4px 8px;
    font-size: 12.5px;
    .attachName {
      font-weight: 600;
    }
    .attachState {
      color: var(--sw-faint);
      font-size: 11.5px;
    }
    a {
      color: var(--sw-faint);
      text-decoration: none;
    }
  }
  .tools {
    display: flex;
    gap: 2px;
    align-items: center;
    // 正常宽度一行排完；窗口收窄/英文文案较长时允许折到第二行，不溢出输入框
    flex-wrap: wrap;
    white-space: nowrap;
    margin-top: 6px;
  }
  .tools .tbtn {
    height: 32px;
    padding: 0 10px;
    font-size: 12.5px;
    border: 0;
    background: transparent;
    color: var(--sw-muted);
    border-radius: 9px;
    line-height: 32px;
    flex: none;
    display: inline-flex;
    align-items: center;
    gap: 4px;
  }
  .tools .tbtn:hover {
    background: #f3f1ed;
    color: var(--sw-text-strong);
  }
  // 自绘下拉（模型/工作区/权限同口径）：按钮复用 tbtn 工具按钮样式，
  // 弹出列表向上展开（输入框在窗口底部，向下会溢出），白底圆角阴影与既有卡片同口径；
  // 选中项浅橙底+橙色勾选，悬停/键盘高亮浅底，不用原生 select 的蓝色高亮列表
  .menuWrap {
    position: relative;
    flex: 0 1 auto;
    min-width: 0;
  }
  .tools .menuBtn {
    max-width: 150px;
    .menuBtnLabel {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .chev {
      width: 12px;
      height: 12px;
      flex: none;
      transition: transform 0.15s;
      &.up {
        transform: rotate(180deg);
      }
    }
    // 展开态：浅底加深字色，与 tbtn 选中态同口径
    &.open {
      background: var(--sw-sidebar-hover);
      color: var(--sw-text-strong);
    }
  }
  // 模型名通常较长，按钮上限比工作区/权限放宽，超出仍省略
  .tools .modelBtn {
    max-width: 190px;
  }
  .menuList {
    position: absolute;
    bottom: calc(100% + 6px);
    left: 0;
    z-index: 50;
    min-width: 200px;
    max-width: 300px;
    max-height: 280px;
    overflow-y: auto;
    background: #fff;
    border: 1px solid var(--sw-border);
    border-radius: 12px;
    box-shadow: 0 12px 36px #1f293714;
    padding: 6px;
  }
  .tools .menuItem {
    display: flex;
    align-items: center;
    gap: 6px;
    width: 100%;
    height: auto;
    padding: 8px 10px;
    border: 0;
    border-radius: 8px;
    background: transparent;
    font-size: 13px;
    line-height: 1.4;
    color: var(--sw-text);
    text-align: left;
    justify-content: flex-start;
    white-space: nowrap;
    // 悬停/键盘高亮：浅底，与工具按钮 hover 同口径
    &:hover,
    &.highlighted {
      background: #f3f1ed;
    }
    // 选中项：浅橙底，勾选与主文案橙色系
    &.selected {
      background: var(--sw-accent-soft);
      .menuCheck {
        color: var(--sw-accent);
      }
      .menuItemMain {
        color: var(--sw-accent-hover);
        font-weight: 600;
      }
    }
    .menuCheck {
      width: 14px;
      flex: none;
      font-size: 12px;
      font-weight: 700;
    }
    .menuItemMain {
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .menuItemSub {
      color: var(--sw-faint);
      font-size: 12px;
      overflow: hidden;
      text-overflow: ellipsis;
    }
  }
  .tbtn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  .tbtn.on {
    background: var(--sw-sidebar-hover);
    color: var(--sw-text-strong);
    font-weight: 700;
  }
  .voiceBtn {
    position: relative;
  }
  .voiceBtn.rec {
    color: var(--sw-danger);
    background: #fef2f2;
  }
  .voiceBtn.rec::before,
  .voiceBtn.rec::after {
    content: '';
    position: absolute;
    inset: 2px;
    border: 1.5px solid #f87171;
    border-radius: 50%;
    animation: vpulse 1.4s ease-out infinite;
  }
  .voiceBtn.rec::after {
    animation-delay: 0.7s;
  }
  @keyframes vpulse {
    0% {
      transform: scale(0.55);
      opacity: 0.9;
    }
    100% {
      transform: scale(1.25);
      opacity: 0;
    }
  }
  .send {
    margin-left: auto;
    width: 36px;
    height: 36px;
    border-radius: 50%;
    padding: 0;
    font-size: 17px;
    line-height: 1;
    background: var(--sw-accent);
    border-color: var(--sw-accent);
    color: #fff;
    &:hover {
      background: var(--sw-accent-hover);
    }
    &:disabled {
      background: #d1d5db;
      border-color: #d1d5db;
      color: #fff;
      cursor: not-allowed;
      opacity: 1;
    }
  }
}
</style>
