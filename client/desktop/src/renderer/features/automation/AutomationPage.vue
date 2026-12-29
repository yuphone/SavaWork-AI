<script setup lang="ts">
/**
 * 自动化定时任务页：我的定时任务列表（全部/启用/暂停筛选、页码分页）、
 * 新建/编辑弹框（名称、指令、频率含每隔 N 分钟与每天时刻、模型、
 * 联网搜索开关）、暂停/恢复、删除确认、立即运行（不弹窗、直接
 * 打开结果会话，撞上正在执行时 409 准确提示）与执行记录页
 * （整页打开可返回，状态、结果摘要、打开结果会话）。
 *
 * 数据接真实接口（lib/api/automation），模型选择复用 listModels
 * 并只留启用的 chat 模型；每人上限以列表接口下发的上限字段为准，
 * 接口没下发时只显示已有数量、不编造上限。按钮一律复用既有
 * ghostBtn/primary 样式，不自创；界面文案经 vue-i18n 取词
 * （automation.* 片段），任务名/指令/结果摘要是用户与服务端数据
 * 本身，原样展示不翻译。
 */
import { computed, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import Pager from '@/components/Pager.vue'
import CapSwitch from '@/components/CapSwitch.vue'
import { confirmDialog } from '@/components/confirm'
import { useChatStore } from '@/features/chat/store'
import { formatDateTime } from '@/lib/format'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import { listModels, type ModelEntry } from '@/lib/api/models'
import {
  buildSchedule,
  createAutomation,
  deleteAutomation,
  isAutomationRunningConflict,
  listAutomationRuns,
  listAutomations,
  normalizeWeekdays,
  resolveAutomationLimit,
  runAutomationNow,
  selectableChatModels,
  setAutomationEnabled,
  summarizeSchedule,
  updateAutomation,
  validateAutomationForm,
  type Automation,
  type AutomationFormError,
  type AutomationFrequency,
  type AutomationRun,
} from '@/lib/api/automation'

// 国际化取词函数：标题、筛选、表头、按钮、弹框与 toast 都经它按当前语言取词
const { t } = useI18n()
// 路由实例：执行记录里打开结果会话时先回聊天页
const router = useRouter()
// 聊天 store：定位并打开执行结果会话（与通知页同一打开方式）
const chat = useChatStore()
// 演示 store：只借全局 toast 反馈操作结果与加载失败
const demo = useDemoStore()

// page：当前页码，从 1 开始，与分页组件双向绑定；per：每页条数，默认 10 条（可选 10/20/30/50/100）
const page = ref(1)
const per = ref(10)
// filter：启用状态筛选，all 全部、enabled 只看启用、paused 只看暂停
const filter = ref<'all' | 'enabled' | 'paused'>('all')
// rows：当前页定时任务条目，来自服务端分页响应
const rows = ref<Automation[]>([])
// total：符合筛选的任务总条数，分页器据此算总页数
const total = ref(0)
// loading：列表加载进行中标记，空状态区分加载中与真无数据
const loading = ref(false)
// busyId：正在启停/立即运行/删除的任务标识，期间禁用该行按钮防重复点击；无操作时为空串
const busyId = ref('')
// usageTotal：我已创建的定时任务总数（不带筛选口径），未拉到时为 null 不显示数量提示
const usageTotal = ref<number | null>(null)
// usageLimit：每人定时任务上限，来自列表接口下发字段；接口没下发时为 null，只显示数量不编造上限
const usageLimit = ref<number | null>(null)
// models：可选的 chat 模型列表（listModels 过滤后），表单下拉与行内模型名共用
const models = ref<ModelEntry[]>([])
// modelsLoaded：模型列表是否已成功拉取过，打开表单时据此决定是否补拉
const modelsLoaded = ref(false)

/**
 * 拉取定时任务列表：按启用筛选与分页参数调真实接口，失败按状态码
 * toast 准确提示，不拿旧数据假装最新（失败时保留上一页展示并明确
 * 报错）。删空当前页最后一页时回退一页重拉，避免停在空白页。
 * 响应带上限字段时顺手更新上限提示。
 */
async function load(): Promise<void> {
  loading.value = true
  try {
    // result：本页任务、总数与可选的每人上限字段
    const result = await listAutomations({
      ...(filter.value === 'all' ? {} : { enabled: filter.value === 'enabled' }),
      page: page.value,
      pageSize: per.value,
    })
    // 当前页已无条目但总数不为零（删光本页/筛选变化）：回退到最后一页重拉
    if (!result.items.length && result.total > 0 && page.value > 1) {
      page.value = Math.max(1, Math.ceil(result.total / per.value))
      return
    }
    rows.value = result.items
    total.value = result.total
    // limit：接口下发的每人上限，未下发时保持原值（不编造）
    const limit = resolveAutomationLimit(result)
    if (limit !== null) usageLimit.value = limit
    // 不带筛选时总数即已用数量，顺手校准数量提示
    if (filter.value === 'all') usageTotal.value = result.total
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    loading.value = false
  }
}

/**
 * 拉取已用数量与每人上限：单独按不带筛选口径查一次总数，
 * 筛选状态下数量提示也不失真。失败静默保留旧提示——列表本身
 * 的加载失败已由 load 报错，这里不重复打扰。
 */
async function refreshUsage(): Promise<void> {
  try {
    // result：不带筛选的列表响应，只取总数与上限字段
    const result = await listAutomations({ page: 1, pageSize: 10 })
    usageTotal.value = result.total
    usageLimit.value = resolveAutomationLimit(result)
  } catch {
    // 数量提示是辅助信息，拉不到就不更新，不覆盖已有提示
  }
}

/**
 * 拉取可选模型：listModels 后只留启用的 chat 模型
 * （embedding/reranker/asr 不能执行任务）。失败 toast 提示，
 * 表单打开时还会再补拉一次。
 */
async function loadModels(): Promise<void> {
  try {
    models.value = selectableChatModels(await listModels())
    modelsLoaded.value = true
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  }
}

/**
 * 手动刷新：重拉当前列表并校准已用数量与上限提示。无参数、无返回值。
 */
function refreshAll(): void {
  void load()
  void refreshUsage()
}

// 分页变化重新拉取；筛选变化先回第一页，避免停留在已不存在的页码
watch([page, per], () => void load())
watch(filter, () => {
  if (page.value !== 1) page.value = 1
  else void load()
})
onMounted(() => {
  void load()
  void refreshUsage()
  void loadModels()
})

/**
 * 排期展示文案：按频率取词拼装（每 N 分钟/每天时刻/工作日时刻/
 * 每周星期几时刻/每月几号时刻），星期几名称经语言包映射、
 * 连接符也随语言（中文顿号、英文逗号）。
 * @param item 定时任务条目。
 * @returns 当前语言的排期文案。
 */
function scheduleLabel(item: Automation): string {
  // summary：归一化后的排期展示结构
  const summary = summarizeSchedule(item.schedule)
  switch (summary.frequency) {
    case 'interval':
      return t('automation.scheduleInterval', { minutes: summary.intervalMinutes })
    case 'weekdays':
      return t('automation.scheduleWeekdays', { time: summary.time })
    case 'weekly': {
      // days：星期几名称按当前语言连接，如「周一、周三」或 "Mon, Wed"
      const days = summary.weekdays
        .map((d) => t(`automation.weekday${d}`))
        .join(t('automation.weekdayJoiner'))
      return t('automation.scheduleWeekly', { days, time: summary.time })
    }
    case 'monthly':
      return t('automation.scheduleMonthly', {
        day: summary.dayOfMonth,
        time: summary.time,
      })
    default:
      return t('automation.scheduleDaily', { time: summary.time })
  }
}

/**
 * 行内模型展示名：在可选模型列表里按标识查名称；
 * 模型已被删除/停用查不到时回落「未知模型」，不把标识当名称展示。
 * @param modelId 任务引用的模型标识。
 * @returns 模型展示名或未知模型文案。
 */
function modelLabel(modelId: string): string {
  return models.value.find((m) => m.id === modelId)?.name ?? t('automation.modelUnknown')
}

/**
 * 上次执行状态文案：success 成功、failed 失败、running 执行中；
 * 未知新状态回落执行中口径之外的通用说法，不显示英文枚举。
 * @param status 上次执行状态（可缺省）。
 * @returns 当前语言的状态文案；从未执行返回空串。
 */
function lastStatusLabel(status: Automation['lastStatus']): string {
  if (!status) return ''
  if (status === 'success') return t('automation.runStatusSuccess')
  if (status === 'failed') return t('automation.runStatusFailed')
  return t('automation.runStatusRunning')
}

/**
 * 执行记录状态文案：与上次执行状态同一套词条；
 * 未知新状态回落「执行中」，不显示英文枚举、也不误报失败。
 * @param status 执行记录状态。
 * @returns 当前语言的状态文案。
 */
function runStatusLabel(status: AutomationRun['status']): string {
  if (status === 'success') return t('automation.runStatusSuccess')
  if (status === 'failed') return t('automation.runStatusFailed')
  return t('automation.runStatusRunning')
}

// —— 新建/编辑弹框 ——
// formOpen：新建/编辑弹框是否打开
const formOpen = ref(false)
// editingId：正在编辑的任务标识；为空串表示新建
const editingId = ref('')
// saving：表单提交进行中标记，期间禁用保存按钮防重复提交
const saving = ref(false)
// formError：弹框内常驻校验/提交错误文案，为空不显示
const formError = ref('')
// 表单字段：名称、指令、频率、时刻、间隔分钟数、星期几多选、每月几号、模型、联网搜索开关
const formName = ref('')
const formPrompt = ref('')
const formFrequency = ref<AutomationFrequency>('daily')
const formTime = ref('09:00')
const formIntervalMinutes = ref(30)
const formWeekdays = ref<number[]>([1])
const formDayOfMonth = ref(1)
const formModelId = ref('')
const formSmartSearch = ref(false)
// frequencyOptions：频率下拉选项，value 为频率枚举、labelKey 为取词键
const frequencyOptions: { value: AutomationFrequency; labelKey: string }[] = [
  { value: 'interval', labelKey: 'automation.freqInterval' },
  { value: 'daily', labelKey: 'automation.freqDaily' },
  { value: 'weekdays', labelKey: 'automation.freqWeekdays' },
  { value: 'weekly', labelKey: 'automation.freqWeekly' },
  { value: 'monthly', labelKey: 'automation.freqMonthlyOption' },
]
// weekdayOptions：星期几多选按钮的取值 1（周一）到 7（周日），文案经 automation.weekdayN 取词
const weekdayOptions = [1, 2, 3, 4, 5, 6, 7]
// formModelMissing：编辑时原模型不在可选列表中（已删除/停用），下拉额外保留一项提示改选
const formModelMissing = computed(
  () => !!formModelId.value && !models.value.some((m) => m.id === formModelId.value),
)

/**
 * 打开新建弹框：表单回到默认值（每天 09:00、默认模型、联网关），
 * 模型列表没拉到过时先补拉，默认选第一个可选 chat 模型
 * （服务端把默认模型排在最前）。
 */
async function openCreate(): Promise<void> {
  editingId.value = ''
  formName.value = ''
  formPrompt.value = ''
  formFrequency.value = 'daily'
  formTime.value = '09:00'
  formIntervalMinutes.value = 30
  formWeekdays.value = [1]
  formDayOfMonth.value = 1
  formSmartSearch.value = false
  formError.value = ''
  if (!modelsLoaded.value) await loadModels()
  formModelId.value = models.value[0]?.id ?? ''
  formOpen.value = true
}

/**
 * 打开编辑弹框：用任务现有值回填表单（含排期各字段与联网开关），
 * 原模型不在可选列表时保留其标识并在下拉里提示不可用、引导改选。
 * @param item 要编辑的定时任务。
 */
async function openEdit(item: Automation): Promise<void> {
  if (!modelsLoaded.value) await loadModels()
  // summary：归一化排期，缺省字段用表单默认值兜底回填
  const summary = summarizeSchedule(item.schedule)
  editingId.value = item.id
  formName.value = item.name
  formPrompt.value = item.prompt
  formFrequency.value = summary.frequency
  formTime.value = summary.time || '09:00'
  formIntervalMinutes.value = summary.intervalMinutes || 30
  formWeekdays.value = summary.weekdays.length ? summary.weekdays : [1]
  formDayOfMonth.value = summary.dayOfMonth || 1
  formModelId.value = item.modelId
  formSmartSearch.value = item.smartSearch ?? false
  formError.value = ''
  formOpen.value = true
}

/**
 * 勾选/取消某个星期几：多选集合增删后归一化排序，
 * 按钮选中态据 formWeekdays 是否包含该值渲染。
 * @param day 星期几，1 周一到 7 周日。
 */
function toggleWeekday(day: number): void {
  formWeekdays.value = normalizeWeekdays(
    formWeekdays.value.includes(day)
      ? formWeekdays.value.filter((d) => d !== day)
      : [...formWeekdays.value, day],
  )
}

/**
 * 表单校验失败原因到提示文案的映射：每种原因一句人话，
 * 显示在弹框内常驻错误区，不靠几秒 toast。
 * @param error 校验失败原因，见 AutomationFormError。
 * @returns 当前语言的提示文案。
 */
function formErrorLabel(error: AutomationFormError): string {
  // key：原因到语言包键的映射
  const key: Record<AutomationFormError, string> = {
    name: 'automation.enterTaskName',
    prompt: 'automation.enterPrompt',
    model: 'automation.selectModel',
    time: 'automation.invalidTime',
    interval: 'automation.invalidInterval',
    weekdays: 'automation.selectWeekdays',
    dayOfMonth: 'automation.invalidDayOfMonth',
  }
  return t(key[error])
}

/**
 * 提交新建/编辑表单：先纯校验（失败在弹框内提示、不发请求），
 * 再按 editingId 分流调新建或修改接口；成功关弹框、toast、
 * 重拉列表与已用数量。服务端拒绝（如超每人上限、模型不可用）
 * 把准确原因留在弹框内，表单输入不丢。
 */
async function saveForm(): Promise<void> {
  if (saving.value) return
  // input：当前表单快照，校验与组装排期共用
  const input = {
    name: formName.value,
    prompt: formPrompt.value,
    modelId: formModelId.value,
    frequency: formFrequency.value,
    time: formTime.value,
    intervalMinutes: formIntervalMinutes.value,
    weekdays: formWeekdays.value,
    dayOfMonth: formDayOfMonth.value,
  }
  // error：校验失败原因，合法时为 null
  const error = validateAutomationForm(input)
  if (error) {
    formError.value = formErrorLabel(error)
    return
  }
  saving.value = true
  formError.value = ''
  try {
    // payload：新建与修改共用的请求体（名称/指令去空白，排期整组提交）
    const payload = {
      name: formName.value.trim(),
      prompt: formPrompt.value.trim(),
      schedule: buildSchedule(input),
      modelId: formModelId.value,
      smartSearch: formSmartSearch.value,
    }
    if (editingId.value) {
      await updateAutomation(editingId.value, payload)
      demo.toast(t('automation.taskUpdated', { name: payload.name }))
    } else {
      await createAutomation(payload)
      demo.toast(t('automation.taskCreated', { name: payload.name }))
    }
    formOpen.value = false
    void load()
    void refreshUsage()
  } catch (err) {
    formError.value = apiErrorMessage(err, t)
  } finally {
    saving.value = false
  }
}

/**
 * 暂停/恢复任务：调启停接口后以服务端返回更新行状态并 toast；
 * 恢复后下次执行时间以服务端重算结果为准。失败 toast 准确提示，
 * 本地状态不假装已切换。
 * @param item 要启停的定时任务。
 */
async function toggleEnabled(item: Automation): Promise<void> {
  busyId.value = item.id
  try {
    // updated：服务端启停后的任务，以它为准更新行
    const updated = await setAutomationEnabled(item.id, !item.enabled)
    Object.assign(item, updated)
    demo.toast(
      t(updated.enabled ? 'automation.taskEnabled' : 'automation.taskPaused', {
        name: updated.name,
      }),
    )
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    busyId.value = ''
  }
}

/**
 * 立即运行一次：不弹窗，成功后直接打开本次执行的结果会话
 * 看生成过程与结果，同时重拉列表更新上次/下次时间；
 * 撞上正在执行的同一任务时服务端返回 409，给准确提示
 * 「正在执行中，不能重复触发」，不笼统报失败。
 * @param item 要立即运行的定时任务。
 */
async function runNow(item: Automation): Promise<void> {
  busyId.value = item.id
  try {
    // run：本次执行记录，结果会话由执行进程随后创建回填
    const run = await runAutomationNow(item.id)
    demo.toast(t('automation.runStarted', { name: item.name }))
    void load()
    await openRunResult(item, run)
  } catch (err) {
    demo.toast(
      isAutomationRunningConflict(err)
        ? t('automation.runConflict')
        : apiErrorMessage(err, t),
    )
  } finally {
    busyId.value = ''
  }
}

/**
 * 删除任务：先弹应用内确认框（危险操作样式），确认后调删除接口，
 * 成功 toast 并重拉列表与已用数量（删空本页时 load 内回退页码）。
 * @param item 要删除的定时任务。
 */
async function remove(item: Automation): Promise<void> {
  // ok：用户是否在确认框点了删除
  const ok = await confirmDialog({
    message: t('automation.deleteConfirm', { name: item.name }),
    danger: true,
  })
  if (!ok) return
  busyId.value = item.id
  try {
    await deleteAutomation(item.id)
    demo.toast(t('automation.deleted'))
    void load()
    void refreshUsage()
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    busyId.value = ''
  }
}

// —— 执行记录页 ——
// runsOpen：是否正显示执行记录页（整页切换，不弹窗），返回按钮置回 false
const runsOpen = ref(false)
// runsTask：正在看记录的任务（标题与拉取定位用），未打开时为 null
const runsTask = ref<Automation | null>(null)
// runRows：当前页执行记录条目
const runRows = ref<AutomationRun[]>([])
// runTotal：该任务执行记录总条数，弹框分页器据此算总页数
const runTotal = ref(0)
// runPage/runPer：执行记录分页，与记录页分页组件双向绑定
const runPage = ref(1)
const runPer = ref(10)
// runsLoading：执行记录加载进行中标记，空状态区分加载中与真无记录
const runsLoading = ref(false)

/**
 * 拉取当前任务的执行记录：按记录页分页调接口，失败 toast 准确提示。
 * 未选任务（记录页未打开）时直接返回。
 */
async function loadRuns(): Promise<void> {
  if (!runsTask.value) return
  runsLoading.value = true
  try {
    // result：本页执行记录与总数
    const result = await listAutomationRuns(runsTask.value.id, {
      page: runPage.value,
      pageSize: runPer.value,
    })
    runRows.value = result.items
    runTotal.value = result.total
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  } finally {
    runsLoading.value = false
  }
}
// 执行记录分页变化重新拉取（记录页打开期间才有意义，loadRuns 内已判空）
watch([runPage, runPer], () => {
  if (runsOpen.value) void loadRuns()
})

/**
 * 打开某任务的执行记录页：整页切换、回到第一页并拉取记录，返回按钮回任务列表。
 * @param item 要看记录的定时任务。
 */
async function openRuns(item: Automation): Promise<void> {
  runsTask.value = item
  runRows.value = []
  runTotal.value = 0
  runPage.value = 1
  runsOpen.value = true
  await loadRuns()
}

/**
 * 立即运行后打开本次结果会话：结果会话由执行进程创建后
 * 回填到执行记录，短轮询等它出现再跳转打开，不弹窗；
 * 等待超时如实提示去执行记录打开，不假装已跳转。
 * @param item 本次运行的定时任务。
 * @param run 本次执行记录（可能尚无结果会话标识）。
 */
async function openRunResult(item: Automation, run: AutomationRun): Promise<void> {
  if (run.conversationId) {
    await openResultConversation(run)
    return
  }
  // 最多等约 15 秒：执行进程建会话通常在 1 秒内回填
  for (let attempt = 0; attempt < 60; attempt += 1) {
    await new Promise((resolve) => setTimeout(resolve, 250))
    try {
      // result：最新执行记录页，定位本次记录
      const result = await listAutomationRuns(item.id, { page: 1, pageSize: 10 })
      // current：本次执行记录的最新状态
      const current = result.items.find((entry) => entry.id === run.id)
      if (current?.conversationId) {
        await openResultConversation(current)
        return
      }
      // 已失败且无结果会话：停等，提示看执行记录
      if (current?.status === 'failed') break
    } catch {
      // 轮询失败不打断等待，下一轮再试
    }
  }
  demo.toast(t('automation.runResultPending'))
}

/**
 * 打开执行结果会话：回聊天页，刷新会话列表后定位
 * 打开目标会话（结果会话可能不在已加载列表中，先刷新再找；
 * 仍找不到如实提示，不假装打开了）。与通知页同一打开方式。
 * @param run 带结果会话标识的执行记录。
 */
async function openResultConversation(run: AutomationRun): Promise<void> {
  if (!run.conversationId) return
  runsOpen.value = false
  await router.push('/')
  try {
    // list：最新会话列表（清空标题搜索词拉全量）
    const list = await chat.loadConversations('')
    // conversation：目标结果会话条目；找不到（已删除/无权）时为 undefined
    const conversation = list.find((c) => c.id === run.conversationId)
    if (!conversation) {
      demo.toast(t('automation.conversationNotFound'))
      return
    }
    await chat.openConv(conversation)
    // 结果会话先建、指令消息随后写入：刚跳转时消息可能
    // 还没落库，页面会空白。短轮询重开同一会话等消息
    // 出现，生成中回答出现后 openConv 自动订阅流式输出；
    // 用户切走其他会话立即停等，不抢页面。
    for (let attempt = 0; attempt < 60 && chat.messages.length === 0; attempt += 1) {
      if (chat.currentId !== conversation.id) break
      await new Promise((resolve) => setTimeout(resolve, 500))
      if (chat.currentId !== conversation.id) break
      await chat.openConv(conversation)
    }
  } catch (err) {
    demo.toast(apiErrorMessage(err, t))
  }
}
</script>

<template>
  <!-- 任务列表页：标题、说明、筛选与新建、任务表格、分页、新建/编辑弹框；执行记录整页切换不弹窗 -->
  <section v-if="!runsOpen" class="page">
    <h2>{{ t('automation.title') }}</h2>
    <!-- 筛选与操作行：全部/启用/暂停、新建、刷新与已用数量提示；按钮复用 ghostBtn/primary 既有样式 -->
    <div class="filterRow">
      <select v-model="filter">
        <option value="all">{{ t('automation.filterAll') }}</option>
        <option value="enabled">{{ t('automation.filterEnabled') }}</option>
        <option value="paused">{{ t('automation.filterPaused') }}</option>
      </select>
      <button class="primary" @click="openCreate">
        {{ t('automation.newTaskButton') }}
      </button>
      <button class="ghostBtn" :disabled="loading" @click="refreshAll">
        {{ t('automation.refresh') }}
      </button>
      <!-- 已用数量：接口下发上限时显示「已用 x / 上限 y」，没下发只显示已有数量 -->
      <span v-if="usageTotal !== null" class="muted">
        {{
          usageLimit !== null
            ? t('automation.usageWithLimit', { used: usageTotal, limit: usageLimit })
            : t('automation.usageCount', { used: usageTotal })
        }}
      </span>
    </div>
    <!-- 定时任务表格：任务（含指令摘要/模型/联网标记）、排期与下次执行、状态与上次执行、行内操作 -->
    <table>
      <thead>
        <tr>
          <th style="width: 30%">{{ t('automation.colTask') }}</th>
          <th style="width: 22%">{{ t('automation.colTime') }}</th>
          <th style="width: 20%">{{ t('automation.colStatus') }}</th>
          <th style="text-align: right">{{ t('automation.colActions') }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in rows" :key="item.id">
          <!-- 任务格：名称、指令摘要、模型名与联网搜索标记 -->
          <td>
            <b>{{ item.name }}</b>
            <div class="muted promptText">{{ item.prompt }}</div>
            <div class="muted metaText">
              {{ modelLabel(item.modelId) }}
              <span v-if="item.smartSearch" class="badgeOn" style="margin-left: 6px">
                {{ t('automation.smartSearch') }}
              </span>
            </div>
          </td>
          <!-- 时间格：排期文案与下次执行时间（暂停/未排期时不显示下次） -->
          <td>
            <div>{{ scheduleLabel(item) }}</div>
            <div v-if="item.enabled && item.nextRunAt" class="muted metaText">
              {{ t('automation.nextRun', { time: formatDateTime(item.nextRunAt) }) }}
            </div>
          </td>
          <!-- 状态格：启用/暂停徽标与上次执行时间、状态 -->
          <td>
            <span :class="item.enabled ? 'badgeOn' : 'badgeOff'">
              {{ item.enabled ? t('automation.enabled') : t('automation.paused') }}
            </span>
            <div v-if="item.lastRunAt" class="muted metaText">
              {{ t('automation.lastRun', { time: formatDateTime(item.lastRunAt) }) }}
              <template v-if="lastStatusLabel(item.lastStatus)">
                · {{ lastStatusLabel(item.lastStatus) }}
              </template>
            </div>
            <div v-else class="muted metaText">{{ t('automation.neverRun') }}</div>
          </td>
          <!-- 操作格：立即运行、执行记录、编辑、暂停/恢复、删除，复用 ghostBtn 样式 -->
          <td style="text-align: right">
            <div class="rowActions">
              <button
                class="ghostBtn"
                :disabled="busyId === item.id"
                @click="runNow(item)"
              >
                {{ t('automation.runNow') }}
              </button>
              <button
                class="ghostBtn"
                :disabled="busyId === item.id"
                @click="openRuns(item)"
              >
                {{ t('automation.records') }}
              </button>
              <button
                class="ghostBtn"
                :disabled="busyId === item.id"
                @click="openEdit(item)"
              >
                {{ t('common.edit') }}
              </button>
              <button
                class="ghostBtn"
                :disabled="busyId === item.id"
                @click="toggleEnabled(item)"
              >
                {{ item.enabled ? t('automation.pause') : t('automation.enable') }}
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
            {{ loading ? t('automation.loading') : t('automation.empty') }}
          </td>
        </tr>
      </tbody>
    </table>
    <!-- 分页控件：固定右下角，总页数大于 1（总数超过每页条数）才显示，单页不占位 -->
    <div v-if="total > per" class="pagerDock">
      <Pager v-model:page="page" v-model:per="per" :total="total" />
    </div>

    <!-- 新建/编辑弹框：名称、指令、频率与排期细节、模型、联网搜索开关 -->
    <Modal
      v-if="formOpen"
      :title="editingId ? t('automation.editTaskTitle') : t('automation.newTaskTitle')"
      @close="formOpen = false"
    >
      <label class="flab">{{ t('automation.taskName') }}</label>
      <input
        v-model="formName"
        maxlength="100"
        :placeholder="t('automation.taskNamePlaceholder')"
      >
      <label class="flab">{{ t('automation.promptLabel') }}</label>
      <textarea
        v-model="formPrompt"
        rows="4"
        :placeholder="t('automation.promptPlaceholder')"
      />
      <label class="flab">{{ t('automation.execTime') }}</label>
      <div class="scheduleRow">
        <select v-model="formFrequency" style="width: auto">
          <option v-for="opt in frequencyOptions" :key="opt.value" :value="opt.value">
            {{ t(opt.labelKey) }}
          </option>
        </select>
        <!-- 每隔 N 分钟：间隔分钟数输入 -->
        <template v-if="formFrequency === 'interval'">
          <input
            v-model.number="formIntervalMinutes"
            type="number"
            min="5"
            max="10080"
            step="1"
            style="width: 110px"
            :aria-label="t('automation.intervalMinutes')"
          >
          <span class="muted">{{ t('automation.intervalUnit') }}</span>
        </template>
        <!-- 其余频率：每天执行时刻 -->
        <input v-else v-model="formTime" type="time" style="width: auto">
        <!-- 每月：几号输入 -->
        <template v-if="formFrequency === 'monthly'">
          <input
            v-model.number="formDayOfMonth"
            type="number"
            min="1"
            max="31"
            step="1"
            style="width: 90px"
            :aria-label="t('automation.dayOfMonth')"
          >
          <span class="muted">{{ t('automation.dayOfMonthUnit') }}</span>
        </template>
      </div>
      <!-- 每周：星期几多选按钮，选中态橙色边框（与分页当前页同一选中口径） -->
      <div v-if="formFrequency === 'weekly'" class="weekdayRow">
        <button
          v-for="day in weekdayOptions"
          :key="day"
          type="button"
          class="ghostBtn weekdayBtn"
          :class="{ selected: formWeekdays.includes(day) }"
          :aria-pressed="formWeekdays.includes(day)"
          @click="toggleWeekday(day)"
        >
          {{ t(`automation.weekday${day}`) }}
        </button>
      </div>
      <label class="flab">{{ t('automation.modelLabel') }}</label>
      <select v-model="formModelId">
        <option value="" disabled>{{ t('automation.modelPlaceholder') }}</option>
        <!-- 编辑时原模型已不可用：保留一项提示改选，不静默换模型 -->
        <option v-if="formModelMissing" :value="formModelId">
          {{ t('automation.modelUnavailable') }}
        </option>
        <option v-for="m in models" :key="m.id" :value="m.id">{{ m.name }}</option>
      </select>
      <p v-if="modelsLoaded && !models.length" class="muted metaText">
        {{ t('automation.noChatModel') }}
      </p>
      <!-- 联网搜索开关：胶囊开关复用 CapSwitch，说明文字弱化展示 -->
      <div class="switchRow">
        <span>
          {{ t('automation.smartSearch') }}
          <span class="muted switchDesc">{{ t('automation.smartSearchDesc') }}</span>
        </span>
        <CapSwitch
          :on="formSmartSearch"
          :label="t('automation.smartSearch')"
          @toggle="formSmartSearch = !formSmartSearch"
        />
      </div>
      <!-- 表单错误常驻区：校验失败与服务端拒绝原因都显示在这里 -->
      <p v-if="formError" class="formError" role="alert">{{ formError }}</p>
      <div class="modalBtns">
        <button class="primary" :disabled="saving" @click="saveForm">
          {{ editingId ? t('common.save') : t('automation.create') }}
        </button>
        <button :disabled="saving" @click="formOpen = false">
          {{ t('common.cancel') }}
        </button>
      </div>
    </Modal>

  </section>

  <!-- 执行记录页：整页打开，返回按钮回任务列表；状态、开始/结束时间、结果摘要或失败原因、打开结果会话 -->
  <section v-else class="page">
    <div class="filterRow">
      <button class="ghostBtn" @click="runsOpen = false">
        {{ t('automation.backToList') }}
      </button>
    </div>
    <h2>{{ t('automation.recordsTitle', { name: runsTask?.name ?? '' }) }}</h2>
      <table>
        <thead>
          <tr>
            <th style="width: 18%">{{ t('automation.colRunStatus') }}</th>
            <th style="width: 30%">{{ t('automation.colRunTime') }}</th>
            <th>{{ t('automation.colRunResult') }}</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="run in runRows" :key="run.id">
            <!-- 状态徽标：成功绿色、执行中/失败灰色（既有 badgeOn/badgeOff） -->
            <td>
              <span :class="run.status === 'success' ? 'badgeOn' : 'badgeOff'">
                {{ runStatusLabel(run.status) }}
              </span>
            </td>
            <!-- 时间格：开始时间与结束时间（执行中无结束时间） -->
            <td class="muted">
              <div>{{ formatDateTime(run.startedAt) }}</div>
              <div v-if="run.finishedAt" class="metaText">
                {{
                  t('automation.runFinishedAt', { time: formatDateTime(run.finishedAt) })
                }}
              </div>
            </td>
            <!-- 结果格：失败原因优先，其次结果摘要；有结果会话时可打开看全文 -->
            <td>
              <div v-if="run.status === 'failed' && run.errorMessage" class="promptText">
                {{ run.errorMessage }}
              </div>
              <div v-else-if="run.resultSummary" class="promptText">
                {{ run.resultSummary }}
              </div>
              <div v-else class="muted">{{ t('automation.noResultSummary') }}</div>
              <button
                v-if="run.conversationId"
                class="ghostBtn"
                style="margin-top: 8px"
                @click="openResultConversation(run)"
              >
                {{ t('automation.openResult') }}
              </button>
            </td>
          </tr>
          <tr v-if="!runRows.length">
            <td colspan="3" class="muted">
              {{ runsLoading ? t('automation.loading') : t('automation.recordsEmpty') }}
            </td>
          </tr>
        </tbody>
      </table>
    <!-- 执行记录分页：同任务列表，固定右下角且总页数大于 1 才显示 -->
    <div v-if="runTotal > runPer" class="pagerDock">
      <Pager v-model:page="runPage" v-model:per="runPer" :total="runTotal" />
    </div>
  </section>
</template>

<style scoped lang="scss">
// 分页浮层：固定页面右下角，与插件市场页 pagerDock 同一口径
.pagerDock {
  position: fixed;
  right: 24px;
  bottom: 36px;
  z-index: 20;
  background: var(--sw-bg, #faf9f7);
  padding: 6px 10px;
  border-radius: 12px;
  box-shadow: 0 2px 12px #1f293714;
}
// 指令/结果摘要：名称下方弱化展示，长文断行不撑破表格
.promptText {
  margin-top: 4px;
  overflow-wrap: break-word;
}
// 次要元信息行（模型名、下次/上次时间）：小一号弱化展示
.metaText {
  margin-top: 4px;
  font-size: 12px;
}
// 行内操作：按钮右对齐同行、允许折行，按钮样式复用全局 ghostBtn
.rowActions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  flex-wrap: wrap;
}
// 排期行：频率下拉与时刻/间隔/几号输入同行对齐、允许折行
.scheduleRow {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
// 数字输入（间隔分钟数/每月几号）：与全局文本输入同一边框圆角口径
.scheduleRow input[type='number'] {
  font-size: 14px;
  color: var(--sw-text);
  border: 1px solid var(--sw-border-strong);
  border-radius: 10px;
  padding: 8px 14px;
  line-height: 1;
  height: 36px;
  background: #fff;
}
// 星期几多选行：按钮横排允许折行
.weekdayRow {
  display: flex;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 10px;
}
// 星期几按钮选中态：品牌色边框与文字（与分页当前页、聊天自绘菜单同一选中口径）
.weekdayBtn.selected {
  font-weight: 700;
  border-color: var(--sw-accent);
  color: var(--sw-accent);
}
// 联网搜索开关行：说明在左、胶囊开关在右
.switchRow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 16px;
}
// 开关说明：标签下方弱化小字
.switchDesc {
  display: block;
  margin-top: 2px;
  font-size: 12px;
}
// 表单错误常驻文案：危险色提示，不靠 toast 一闪而过
.formError {
  margin-top: 14px;
  color: var(--sw-danger);
  overflow-wrap: break-word;
}
// 弹框底部按钮行：居中横排（与既有弹框同一口径）
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
</style>
