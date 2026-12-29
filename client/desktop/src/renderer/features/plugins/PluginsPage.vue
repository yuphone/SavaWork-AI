<script setup lang="ts">
/**
 * 插件页：顶部三页签切换——MCP 连接器（市场）、Skills 技能
 * （市场）、我的插件（已添加市场插件加个人插件，按类型分组）。
 * 数据接真实接口（lib/api/plugins）：市场搜索分页、添加/启停/
 * 移除、个人 MCP 添加（API Key / OAuth 两种鉴权、含内网地址、
 * 连通测试、授权跳转与状态轮询）、个人技能创建/上传/编辑
 * （脚本服务端沙箱执行）、个人插件删除。
 * 个人插件全局开关关闭时添加入口禁用并说明原因（开关状态以
 * 列表响应下发为准，未下发不编造）；已有个人插件停用与恢复
 * 由服务端执行，本页如实展示状态。
 * 按钮一律复用既有 primary/ghostBtn 样式，下拉用自绘
 * PluginDropdown；文案经 vue-i18n 取词（plugins.* 片段），
 * 插件名/说明/工具名是服务端数据本身，原样展示不翻译。
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import Modal from '@/components/Modal.vue'
import Pager from '@/components/Pager.vue'
import CapSwitch from '@/components/CapSwitch.vue'
import { confirmDialog } from '@/components/confirm'
import { useDemoStore } from '@/lib/demo/store'
import { apiErrorMessage } from '@/lib/api/permissions'
import {
  addMarketPlugin,
  buildPersonalMcpRequest,
  buildPersonalSkillRequest,
  createPersonalMcp,
  createPersonalSkill,
  deletePersonalPlugin,
  getPersonalMcpOAuthStatus,
  groupMyPlugins,
  isAllowedSkillFile,
  isHighRiskTool,
  listMarketPlugins,
  listMyPlugins,
  normalizeRiskLevel,
  pluginStatusKind,
  pluginTools,
  removeMyPlugin,
  resolveAllowPersonalPlugins,
  restartPersonalMcpOAuth,
  setPluginEnabled,
  skillNameFromFileName,
  startPersonalMcpOAuth,
  testPersonalMcp,
  updatePersonalPlugin,
  uploadPersonalSkill,
  validateMcpForm,
  validateSkillForm,
  type PersonalMcpFormInput,
  type PluginAuthType,
  type PluginEntry,
  type PluginFormError,
  type PluginType,
  type SkillFormInput,
} from '@/lib/api/plugins'
import PluginDropdown from './PluginDropdown.vue'

// 国际化取词函数：页签、卡片、表单、弹窗与 toast 都经它取词
const { t } = useI18n()
// 演示 store：只借全局 toast 反馈操作结果与加载失败
const demo = useDemoStore()

// tab：当前页签，mcp 市场 MCP、skill 市场技能、mine 我的插件
const tab = ref<'mcp' | 'skill' | 'mine'>('mcp')
// keyword：市场名称搜索关键词，点搜索或回车后才发请求
const keyword = ref('')
// page/per：市场分页当前页与每页条数（可选 10/20/30/50/100，默认 10）
const page = ref(1)
const per = ref(10)
// marketItems/marketTotal：当前市场页签本页条目与总条数
const marketItems = ref<PluginEntry[]>([])
const marketTotal = ref(0)
// myItems：我的插件全部条目（市场已添加加个人插件）
const myItems = ref<PluginEntry[]>([])
// loading：列表加载进行中标记，空状态区分加载中与真无数据
const loading = ref(false)
// busyId：正在添加/启停/移除/删除的插件标识，期间禁用该卡按钮防重复点击
const busyId = ref('')
// allowPersonal：个人插件全局开关下发值，null 表示服务端未下发、不编造状态
const allowPersonal = ref<boolean | null>(null)
// personalDisabled：开关明确关闭时禁用个人添加入口并展示原因
const personalDisabled = computed(() => allowPersonal.value === false)
// minePage/minePer：我的插件分页当前页与每页条数（与市场同口径，默认 10）
const minePage = ref(1)
const minePer = ref(10)
// myPageItems：我的插件当前页切片，分页在前端完成（接口一次返回全部）
const myPageItems = computed(() =>
  myItems.value.slice((minePage.value - 1) * minePer.value, minePage.value * minePer.value),
)
// myGroups：我的插件当前页按 MCP/Skills 分组展示
const myGroups = computed(() => groupMyPlugins(myPageItems.value))

/**
 * 拉取当前市场页签列表：按类型、关键词与分页调真实接口；
 * 响应带个人插件开关时顺手更新。失败 toast 准确提示，
 * 不拿旧数据假装最新。
 */
async function loadMarket(): Promise<void> {
  if (tab.value === 'mine') return
  loading.value = true
  try {
    // result：本页市场条目、总数与可选开关下发字段
    const result = await listMarketPlugins({
      type: tab.value,
      keyword: keyword.value,
      page: page.value,
      pageSize: per.value,
    })
    // 删空/下架后当前页无条目但总数不为零：回退最后一页重拉
    if (!result.items.length && result.total > 0 && page.value > 1) {
      page.value = Math.max(1, Math.ceil(result.total / per.value))
      return
    }
    marketItems.value = result.items
    marketTotal.value = result.total
    // allow：开关下发值，未下发保持原值
    const allow = resolveAllowPersonalPlugins(result)
    if (allow !== null) allowPersonal.value = allow
  } catch (err) {
    demo.toast(t('plugins.loadFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    loading.value = false
  }
}

/**
 * 拉取我的插件：已添加市场插件加个人插件，含启停与管控状态；
 * 响应带个人插件开关时顺手更新。
 */
async function loadMine(): Promise<void> {
  loading.value = true
  try {
    // result：我的插件条目与可选开关下发字段
    const result = await listMyPlugins()
    myItems.value = result.items
    // allow：开关下发值，未下发保持原值
    const allow = resolveAllowPersonalPlugins(result)
    if (allow !== null) allowPersonal.value = allow
  } catch (err) {
    demo.toast(t('plugins.loadFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    loading.value = false
  }
}

/** 按当前页签刷新列表。无参数、无返回值。 */
function refresh(): void {
  if (tab.value === 'mine') void loadMine()
  else void loadMarket()
}

// 切页签回第一页并拉对应列表；分页变化重拉市场列表
watch(tab, () => {
  page.value = 1
  minePage.value = 1
  refresh()
})
watch([page, per], () => {
  if (tab.value !== 'mine') void loadMarket()
})
// 进入页面先拉 MCP 市场；我的插件在切页签时拉，个人开关随响应更新
onMounted(() => {
  void loadMarket()
})

/**
 * 插件状态徽标文案：按 pluginStatusKind 归类取词，
 * 管控停用/下架/OAuth 状态优先于个人启停展示。
 * @param plugin 插件条目。
 * @returns 当前语言状态文案。
 */
function statusLabel(plugin: PluginEntry): string {
  // kind：状态归类代码
  const kind = pluginStatusKind(plugin)
  if (kind === 'disabledByAdmin') return t('plugins.statusDisabledByAdmin')
  if (kind === 'unlisted') return t('plugins.statusUnlisted')
  if (kind === 'oauthPending') return t('plugins.statusOauthPending')
  if (kind === 'oauthExpired') return t('plugins.statusOauthExpired')
  if (kind === 'enabled') return t('plugins.statusEnabled')
  if (kind === 'addedDisabled') return t('plugins.statusAddedDisabled')
  return t('plugins.statusNotAdded')
}

/**
 * 插件来源文案：公司上架或个人添加。
 * @param plugin 插件条目。
 * @returns 当前语言来源文案。
 */
function sourceLabel(plugin: PluginEntry): string {
  return plugin.source === 'personal' ? t('plugins.sourcePersonal') : t('plugins.sourceAdmin')
}

/**
 * 工具风险文案：只读可直接执行，写入/高风险逐次确认，
 * 未标注如实显示不假装只读。
 * @param riskLevel 服务端下发风险等级原值，可缺省。
 * @returns 当前语言风险文案。
 */
function riskLabel(riskLevel: string | undefined): string {
  // level：归一化风险等级
  const level = normalizeRiskLevel(riskLevel)
  if (level === 'read') return t('plugins.riskRead')
  if (level === 'write') return t('plugins.riskWrite')
  if (level === 'high') return t('plugins.riskHigh')
  return t('plugins.riskUnknown')
}

/**
 * 添加市场插件：成功后刷新当前列表与我的插件口径，
 * 409 已添加等失败按服务端 message 提示。
 * @param plugin 市场插件条目。
 */
async function addPlugin(plugin: PluginEntry): Promise<void> {
  busyId.value = plugin.id
  try {
    await addMarketPlugin(plugin.id)
    demo.toast(t('plugins.addedToast', { name: plugin.name }))
    refresh()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 启用/停用插件：停用后 AI 不再调用；被管理员停用/下架/
 * 全局关闭期间的启用由服务端判定，失败准确提示。
 * @param plugin 插件条目。
 * @param enabled true 启用、false 停用。
 */
async function toggleEnabled(plugin: PluginEntry, enabled: boolean): Promise<void> {
  busyId.value = plugin.id
  try {
    await setPluginEnabled(plugin.id, enabled)
    demo.toast(
      enabled
        ? t('plugins.enabledToast', { name: plugin.name })
        : t('plugins.disabledToast', { name: plugin.name }),
    )
    refresh()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 移除已添加的市场插件：先确认，成功后刷新列表。
 * @param plugin 市场插件条目。
 */
async function removePlugin(plugin: PluginEntry): Promise<void> {
  // ok：用户是否确认移除
  const ok = await confirmDialog({
    message: t('plugins.removeConfirm', { name: plugin.name }),
    danger: true,
  })
  if (!ok) return
  busyId.value = plugin.id
  try {
    await removeMyPlugin(plugin.id)
    demo.toast(t('plugins.removedToast', { name: plugin.name }))
    refresh()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

/**
 * 删除个人插件：先确认（密钥一并作废），成功后刷新我的插件。
 * @param plugin 个人插件条目。
 */
async function deletePersonal(plugin: PluginEntry): Promise<void> {
  // ok：用户是否确认删除
  const ok = await confirmDialog({
    message: t('plugins.deletePersonalConfirm', { name: plugin.name }),
    danger: true,
  })
  if (!ok) return
  busyId.value = plugin.id
  try {
    await deletePersonalPlugin(plugin.id)
    demo.toast(t('plugins.deletedToast', { name: plugin.name }))
    refresh()
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

// detailPlugin：正在查看工具清单/技能说明的插件，为 null 时弹窗关闭
const detailPlugin = ref<PluginEntry | null>(null)
// detailTools：详情弹窗工具清单归一化结果
const detailTools = computed(() => (detailPlugin.value ? pluginTools(detailPlugin.value) : []))

/**
 * 表单校验原因到文案的映射。
 * @param error 校验失败原因。
 * @returns 当前语言提示文案。
 */
function formErrorLabel(error: PluginFormError): string {
  const keys: Record<PluginFormError, string> = {
    name: 'plugins.errorName',
    description: 'plugins.errorDescription',
    endpoint: 'plugins.errorEndpoint',
    apiKey: 'plugins.errorApiKey',
    skillContent: 'plugins.errorSkillContent',
    scriptLanguage: 'plugins.errorScriptLanguage',
    version: 'plugins.errorVersion',
  }
  return t(keys[error])
}

// ---- 个人 MCP 表单 ----
/** 空的个人 MCP 表单快照，打开添加弹窗时重置用。 */
function emptyMcpForm(): PersonalMcpFormInput {
  return {
    name: '',
    description: '',
    endpointUrl: '',
    authType: 'api_key',
    apiKey: '',
    oauthAuthorizationUrl: '',
    oauthTokenUrl: '',
    oauthClientId: '',
    oauthClientSecret: '',
    oauthScopes: '',
  }
}
// mcpFormOpen：个人 MCP 表单弹窗是否打开
const mcpFormOpen = ref(false)
// mcpEditingId：正在编辑的个人 MCP 标识，添加时为空串
const mcpEditingId = ref('')
// mcpForm：个人 MCP 表单快照
const mcpForm = ref<PersonalMcpFormInput>(emptyMcpForm())
// mcpFormError：表单校验或提交失败文案，空串表示无错误
const mcpFormError = ref('')
// mcpTesting/mcpSaving：连通测试与保存进行中标记
const mcpTesting = ref(false)
const mcpSaving = ref(false)
// mcpTestResult：最近一次连通测试结果文案，空串表示未测
const mcpTestResult = ref('')
// authOptions：鉴权方式自绘下拉选项（文案随语言）
const authOptions = computed(() => [
  { value: 'none', label: t('plugins.authNone') },
  { value: 'api_key', label: t('plugins.authApiKey') },
  { value: 'oauth', label: t('plugins.authOauth') },
])

/** 打开添加个人 MCP 弹窗并重置表单。无参数、无返回值。 */
function openAddMcp(): void {
  mcpEditingId.value = ''
  mcpForm.value = emptyMcpForm()
  mcpFormError.value = ''
  mcpTestResult.value = ''
  mcpFormOpen.value = true
}

/**
 * 打开编辑个人 MCP 弹窗：回填名称/说明/地址/鉴权，
 * 密钥不回显（留空表示不改）。
 * @param plugin 个人 MCP 条目。
 */
function openEditMcp(plugin: PluginEntry): void {
  mcpEditingId.value = plugin.id
  mcpForm.value = {
    ...emptyMcpForm(),
    name: plugin.name,
    description: plugin.description ?? '',
    endpointUrl: plugin.endpointUrl ?? '',
    authType: (plugin.authType as PluginAuthType) || 'none',
  }
  mcpFormError.value = ''
  mcpTestResult.value = ''
  mcpFormOpen.value = true
}

/**
 * 测试个人 MCP 连通性：先本地校验，再调测试接口列工具；
 * OAuth 鉴权只能验地址可达，结果文案以服务端为准。
 */
async function testMcp(): Promise<void> {
  // error：本地校验首个失败原因，编辑时允许密钥留空
  const error = validateMcpForm(mcpForm.value, { allowEmptyApiKey: Boolean(mcpEditingId.value) })
  if (error) {
    mcpFormError.value = formErrorLabel(error)
    return
  }
  mcpFormError.value = ''
  mcpTesting.value = true
  try {
    // result：连通测试结果
    const result = await testPersonalMcp(buildPersonalMcpRequest(mcpForm.value))
    if (result.ok) {
      // names：工具名称清单，明细优先、名称兜底
      const names = result.tools?.map((tool) => tool.name) ?? result.toolNames ?? []
      mcpTestResult.value = names.length
        ? t('plugins.testOk', { tools: names.join('、') })
        : t('plugins.testOkNoTools')
    } else {
      mcpTestResult.value = t('plugins.testFailed', { message: result.message ?? '' })
    }
  } catch (err) {
    mcpTestResult.value = t('plugins.testFailed', { message: apiErrorMessage(err, t) })
  } finally {
    mcpTesting.value = false
  }
}

// oauthPluginId：正在等待 OAuth 授权的个人插件标识，空串表示无
const oauthPluginId = ref('')
// oauthLink：授权跳转地址，弹窗内可点开（浏览器未自动打开时兜底）
const oauthLink = ref('')
// oauthPollTimer：授权状态轮询定时器句柄
let oauthPollTimer: ReturnType<typeof setInterval> | null = null
// oauthPollCount：已轮询次数，封顶后停轮询等用户手动查看
let oauthPollCount = 0

/** 停止 OAuth 状态轮询。无参数、无返回值。 */
function stopOAuthPolling(): void {
  if (oauthPollTimer) clearInterval(oauthPollTimer)
  oauthPollTimer = null
  oauthPollCount = 0
}

/**
 * 查询一次 OAuth 授权状态：已授权刷新我的插件并提示，
 * 失败/过期提示重新授权，待授权继续等。
 * @param pluginId 个人 MCP 插件标识。
 * @param silent 轮询时静默（待授权不打扰），手动查看时传 false。
 */
async function checkOAuthStatus(pluginId: string, silent = false): Promise<void> {
  try {
    // result：当前授权状态
    const result = await getPersonalMcpOAuthStatus(pluginId)
    if (result.status === 'authorized') {
      stopOAuthPolling()
      oauthPluginId.value = ''
      demo.toast(t('plugins.oauthStatusAuthorized'))
      if (tab.value === 'mine') void loadMine()
    } else if (result.status === 'failed' || result.status === 'expired') {
      stopOAuthPolling()
      demo.toast(t('plugins.oauthStatusFailed', { message: result.message ?? '' }))
      if (tab.value === 'mine') void loadMine()
    } else if (!silent) {
      demo.toast(t('plugins.oauthStatusPending'))
    }
  } catch (err) {
    if (!silent) {
      demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
    }
  }
}

/**
 * 打开 OAuth 授权页并开始轮询状态：浏览器打开授权地址，
 * 每 3 秒查一次、最多约 2 分钟，之后用户可手动查看状态。
 * @param authorizationUrl 授权跳转地址。
 * @param pluginId 待授权个人插件标识，可缺省。
 */
function openOAuth(authorizationUrl: string, pluginId?: string): void {
  oauthLink.value = authorizationUrl
  oauthPluginId.value = pluginId ?? ''
  window.open(authorizationUrl, '_blank')
  demo.toast(t('plugins.oauthOpenedToast'))
  stopOAuthPolling()
  if (!pluginId) return
  oauthPollTimer = setInterval(() => {
    oauthPollCount += 1
    if (oauthPollCount > 40) {
      stopOAuthPolling()
      return
    }
    void checkOAuthStatus(pluginId, true)
  }, 3000)
}

/**
 * 保存个人 MCP：OAuth 鉴权走发起授权接口并打开浏览器；
 * 其余鉴权添加或编辑后刷新我的插件并切到我的插件页签。
 */
async function saveMcp(): Promise<void> {
  // error：本地校验首个失败原因，编辑时允许密钥留空
  const error = validateMcpForm(mcpForm.value, { allowEmptyApiKey: Boolean(mcpEditingId.value) })
  if (error) {
    mcpFormError.value = formErrorLabel(error)
    return
  }
  mcpFormError.value = ''
  mcpSaving.value = true
  try {
    // request：组装后的请求体
    const request = buildPersonalMcpRequest(mcpForm.value)
    if (mcpForm.value.authType === 'oauth' && !mcpEditingId.value) {
      // started：OAuth 发起结果，含授权跳转地址
      const started = await startPersonalMcpOAuth(request)
      mcpFormOpen.value = false
      tab.value = 'mine'
      openOAuth(started.authorizationUrl, started.pluginId ?? started.plugin?.id)
      void loadMine()
      return
    }
    if (mcpEditingId.value) {
      await updatePersonalPlugin(mcpEditingId.value, request)
      demo.toast(t('plugins.updatedToast', { name: request.name }))
      // 编辑后改成 OAuth 且尚未授权：直接重新发起授权
      if (mcpForm.value.authType === 'oauth') {
        // started：重新授权发起结果
        const started = await restartPersonalMcpOAuth(mcpEditingId.value)
        openOAuth(started.authorizationUrl, mcpEditingId.value)
      }
    } else {
      await createPersonalMcp(request)
      demo.toast(t('plugins.createdToast', { name: request.name }))
    }
    mcpFormOpen.value = false
    tab.value = 'mine'
    void loadMine()
  } catch (err) {
    mcpFormError.value = apiErrorMessage(err, t)
  } finally {
    mcpSaving.value = false
  }
}

/**
 * 已有个人 MCP 重新授权：发起后打开浏览器并轮询状态。
 * @param plugin 个人 MCP 条目。
 */
async function reauthorize(plugin: PluginEntry): Promise<void> {
  busyId.value = plugin.id
  try {
    // started：重新授权发起结果
    const started = await restartPersonalMcpOAuth(plugin.id)
    openOAuth(started.authorizationUrl, plugin.id)
  } catch (err) {
    demo.toast(t('plugins.actionFailed', { message: apiErrorMessage(err, t) }))
  } finally {
    busyId.value = ''
  }
}

// ---- 个人技能表单与上传 ----
/** 空的技能表单快照，打开创建弹窗时重置用。 */
function emptySkillForm(): SkillFormInput {
  return {
    name: '',
    description: '',
    version: '',
    skillContent: '',
    scriptLanguage: '',
    scriptContent: '',
  }
}
// skillFormOpen：个人技能表单弹窗是否打开
const skillFormOpen = ref(false)
// skillEditingId：正在编辑的个人技能标识，创建时为空串
const skillEditingId = ref('')
// skillForm：个人技能表单快照
const skillForm = ref<SkillFormInput>(emptySkillForm())
// skillFormError：表单校验或提交失败文案
const skillFormError = ref('')
// skillSaving：技能保存进行中标记
const skillSaving = ref(false)
// scriptLanguageOptions：脚本语言自绘下拉选项
const scriptLanguageOptions = computed(() => [
  { value: '', label: t('plugins.scriptLanguageNone') },
  { value: 'python', label: t('plugins.scriptPython') },
  { value: 'javascript', label: t('plugins.scriptJavascript') },
])

/** 打开创建个人技能弹窗并重置表单。无参数、无返回值。 */
function openAddSkill(): void {
  skillEditingId.value = ''
  skillForm.value = emptySkillForm()
  skillFormError.value = ''
  skillFormOpen.value = true
}

/**
 * 打开编辑个人技能弹窗：回填名称/说明/版本/正文/脚本，
 * 服务端未下发正文时留空由用户补填，不编造内容。
 * @param plugin 个人技能条目。
 */
function openEditSkill(plugin: PluginEntry): void {
  skillEditingId.value = plugin.id
  skillForm.value = {
    name: plugin.name,
    description: plugin.description ?? '',
    version: plugin.version ?? '',
    skillContent: plugin.skillContent ?? '',
    scriptLanguage: plugin.scriptLanguage ?? '',
    scriptContent: plugin.scriptContent ?? '',
  }
  skillFormError.value = ''
  skillFormOpen.value = true
}

/** 保存个人技能：创建或编辑后刷新我的插件并切页签。 */
/** 脚本语言自动识别：按脚本内容特征判断，用户不用选。 */
function detectScriptLanguage(content: string): string {
  const text = content.trim()
  if (!text) return ''
  if (/^(import |from |def |class |print\(|#)/m.test(text)) return 'python'
  if (/^(const |let |var |function |console\.|\/\/)/m.test(text)) return 'javascript'
  return 'python'
}

async function saveSkill(): Promise<void> {
  // 脚本语言自动识别，不让用户选（2026-12-29 用户要求）
  skillForm.value.scriptLanguage = detectScriptLanguage(skillForm.value.scriptContent)
  // error：本地校验首个失败原因
  const error = validateSkillForm(skillForm.value)
  if (error) {
    skillFormError.value = formErrorLabel(error)
    return
  }
  skillFormError.value = ''
  skillSaving.value = true
  try {
    // request：组装后的请求体
    const request = buildPersonalSkillRequest(skillForm.value)
    if (skillEditingId.value) {
      // patch：编辑入参，脚本清空时显式传空串表示去掉脚本
      await updatePersonalPlugin(skillEditingId.value, {
        ...request,
        scriptContent: request.scriptContent ?? '',
        scriptLanguage: request.scriptLanguage ?? '',
      })
      demo.toast(t('plugins.updatedToast', { name: request.name }))
    } else {
      await createPersonalSkill(request)
      demo.toast(t('plugins.createdToast', { name: request.name }))
    }
    skillFormOpen.value = false
    tab.value = 'mine'
    void loadMine()
  } catch (err) {
    skillFormError.value = apiErrorMessage(err, t)
  } finally {
    skillSaving.value = false
  }
}

// uploadOpen：上传技能包弹窗是否打开
const uploadOpen = ref(false)
// uploadFile：已选择的技能文件，未选时为 null
const uploadFile = ref<File | null>(null)
// uploadName/uploadDescription/uploadVersion：上传附带元信息
const uploadName = ref('')
const uploadDescription = ref('')
const uploadVersion = ref('')
// uploadError：上传校验或提交失败文案
const uploadError = ref('')
// uploadPercent：上传进度百分比，未开始时为 null
const uploadPercent = ref<number | null>(null)
// uploading：上传进行中标记
const uploading = ref(false)
// uploadInputEl：隐藏文件选择框引用，点选择文件按钮触发
const uploadInputEl = ref<HTMLInputElement | null>(null)

/** 打开上传技能包弹窗并重置。无参数、无返回值。 */
function openUpload(): void {
  uploadFile.value = null
  uploadName.value = ''
  uploadDescription.value = ''
  uploadVersion.value = ''
  uploadError.value = ''
  uploadPercent.value = null
  uploadOpen.value = true
}

/**
 * 文件选择变化：校验扩展名，合法时预填技能名草稿。
 * @param event 文件选择框 change 事件。
 */
function onUploadFileChange(event: Event): void {
  // file：用户选择的文件
  const file = (event.target as HTMLInputElement).files?.[0] ?? null
  uploadFile.value = file
  uploadError.value = ''
  if (!file) return
  if (!isAllowedSkillFile(file.name)) {
    uploadError.value = t('plugins.uploadFileInvalid')
    return
  }
  if (!uploadName.value.trim()) uploadName.value = skillNameFromFileName(file.name)
}

/** 上传个人技能包：带真实进度，成功后刷新我的插件。 */
async function submitUpload(): Promise<void> {
  if (!uploadFile.value) {
    uploadError.value = t('plugins.uploadNoFile')
    return
  }
  if (!isAllowedSkillFile(uploadFile.value.name)) {
    uploadError.value = t('plugins.uploadFileInvalid')
    return
  }
  uploadError.value = ''
  uploading.value = true
  uploadPercent.value = 0
  try {
    // created：上传创建的技能条目
    const created = await uploadPersonalSkill(
      uploadFile.value,
      { name: uploadName.value, description: uploadDescription.value, version: uploadVersion.value },
      (progress) => {
        uploadPercent.value = progress.percent
      },
    )
    demo.toast(t('plugins.createdToast', { name: created.name }))
    uploadOpen.value = false
    tab.value = 'mine'
    void loadMine()
  } catch (err) {
    uploadError.value = apiErrorMessage(err, t)
  } finally {
    uploading.value = false
  }
}

// 页面卸载停 OAuth 轮询，防定时器泄漏
onBeforeUnmount(stopOAuthPolling)
</script>

<template>
  <!-- 插件页主体：标题、三页签、市场/我的插件列表与各类弹窗 -->
  <section class="page">
    <h2>{{ t('plugins.title') }}</h2>

    <!-- 顶部三页签：MCP 连接器 / Skills 技能 / 我的插件，按钮复用 ghostBtn、选中态浅橙 -->
    <div class="tabRow" role="tablist">
      <button
        class="ghostBtn tabBtn"
        :class="{ on: tab === 'mcp' }"
        role="tab"
        :aria-selected="tab === 'mcp'"
        @click="tab = 'mcp'"
      >
        {{ t('plugins.tabMcp') }}
      </button>
      <button
        class="ghostBtn tabBtn"
        :class="{ on: tab === 'skill' }"
        role="tab"
        :aria-selected="tab === 'skill'"
        @click="tab = 'skill'"
      >
        {{ t('plugins.tabSkill') }}
      </button>
      <button
        class="ghostBtn tabBtn"
        :class="{ on: tab === 'mine' }"
        role="tab"
        :aria-selected="tab === 'mine'"
        @click="tab = 'mine'"
      >
        {{ t('plugins.tabMine') }}
      </button>
      <!-- 市场页签工具：搜索框、搜索、刷新与页签同一排 -->
      <template v-if="tab !== 'mine'">
        <input
          v-model="keyword"
          class="tabSearch"
          type="text"
          :placeholder="t('plugins.searchPlaceholder')"
          @keyup.enter="page = 1; loadMarket()"
        />
        <button class="primary" @click="page = 1; loadMarket()">{{ t('plugins.search') }}</button>
        <button class="ghostBtn" :disabled="loading" @click="loadMarket()">
          {{ t('plugins.refresh') }}
        </button>
      </template>
      <!-- 我的插件工具：添加个人 MCP、创建个人技能、上传技能包、刷新与页签同一排 -->
      <template v-else>
        <button class="primary" :disabled="personalDisabled" @click="openAddMcp">
          {{ t('plugins.addPersonalMcp') }}
        </button>
        <button class="primary" :disabled="personalDisabled" @click="openAddSkill">
          {{ t('plugins.addPersonalSkill') }}
        </button>
        <button class="ghostBtn" :disabled="personalDisabled" @click="openUpload">
          {{ t('plugins.uploadPersonalSkill') }}
        </button>
        <button class="ghostBtn" :disabled="loading" @click="loadMine()">
          {{ t('plugins.refresh') }}
        </button>
      </template>
    </div>

    <div v-if="tab === 'mine' && personalDisabled" class="noticeBar" role="note">
      {{ t('plugins.personalDisabledNotice') }}
    </div>
    <!-- OAuth 待授权提示：授权页链接兜底与手动查看状态 -->
    <div v-if="oauthPluginId" class="noticeBar" role="note">
      <span>{{ t('plugins.oauthStatusPending') }}</span>
      <a v-if="oauthLink" :href="oauthLink" target="_blank" rel="noreferrer">{{ oauthLink }}</a>
      <button class="ghostBtn" @click="checkOAuthStatus(oauthPluginId)">
        {{ t('plugins.checkOauthStatus') }}
      </button>
    </div>

    <p v-if="loading" class="muted">{{ t('plugins.loading') }}</p>

    <!-- 市场卡片网格 -->
    <template v-if="tab !== 'mine'">
      <!-- 空状态居中：无数据提示放内容区中心 -->
      <p v-if="!loading && !marketItems.length" class="muted emptyCenter">
        {{ tab === 'mcp' ? t('plugins.emptyMarketMcp') : t('plugins.emptyMarketSkill') }}
      </p>
      <div class="grid">
        <div v-for="plugin in marketItems" :key="plugin.id" class="mcard">
          <div class="cardHead">
            <span class="muted">
              {{ plugin.type === 'mcp' ? t('plugins.kindMcp') : t('plugins.kindSkill') }} ·
              {{ sourceLabel(plugin) }}
            </span>
            <span v-if="plugin.recommended" class="badgeOn">{{ t('plugins.recommended') }}</span>
          </div>
          <h3>{{ plugin.name }}</h3>
          <p class="muted">{{ plugin.description || '' }}</p>
          <div class="muted metaText">
            <span :class="plugin.enabledByMe && plugin.addedByMe ? 'badgeOn' : 'badgeOff'">
              {{ statusLabel(plugin) }}
            </span>
            <span v-if="plugin.version" class="metaItem">
              {{ t('plugins.versionLabel', { version: plugin.version }) }}
            </span>
            <span v-if="plugin.hasScript" class="metaItem">{{ t('plugins.hasScript') }}</span>
          </div>
          <div class="cardActions">
            <button class="ghostBtn" @click="detailPlugin = plugin">
              {{ plugin.type === 'mcp' ? t('plugins.viewTools') : t('plugins.viewSkill') }}
            </button>
            <button
              v-if="!plugin.addedByMe"
              class="primary"
              :disabled="busyId === plugin.id"
              @click="addPlugin(plugin)"
            >
              {{ t('plugins.add') }}
            </button>
            <template v-else>
              <CapSwitch
                :on="plugin.enabledByMe"
                :label="plugin.name"
                @toggle="toggleEnabled(plugin, !plugin.enabledByMe)"
              />
              <button
                class="ghostBtn"
                :disabled="busyId === plugin.id"
                @click="removePlugin(plugin)"
              >
                {{ t('plugins.remove') }}
              </button>
            </template>
          </div>
        </div>
      </div>
      <!-- 分页固定右下角：总页数大于 1 才显示 -->
      <div v-if="marketTotal > per" class="pagerDock">
        <Pager v-model:page="page" v-model:per="per" :total="marketTotal" />
      </div>
    </template>

    <!-- 我的插件：按 MCP / Skills 分组 -->
    <template v-else>
      <!-- 空状态居中：与市场两页一致放内容区中心 -->
      <p v-if="!loading && !myItems.length" class="muted emptyCenter">{{ t('plugins.emptyMine') }}</p>
      <template v-for="group in [
        { key: 'mcp' as PluginType, items: myGroups.mcp },
        { key: 'skill' as PluginType, items: myGroups.skill },
      ]" :key="group.key">
        <div v-if="group.items.length" class="grid">
          <div v-for="plugin in group.items" :key="plugin.id" class="mcard">
            <div class="cardHead">
              <span class="muted">
                {{ plugin.type === 'mcp' ? t('plugins.kindMcp') : t('plugins.kindSkill') }} ·
                {{ sourceLabel(plugin) }}
              </span>
              <span v-if="plugin.recommended" class="badgeOn">{{ t('plugins.recommended') }}</span>
            </div>
            <h3>{{ plugin.name }}</h3>
            <p class="muted">{{ plugin.description || '' }}</p>
            <div class="muted metaText">
              <span :class="plugin.enabledByMe && !plugin.disabledByAdmin ? 'badgeOn' : 'badgeOff'">
                {{ statusLabel(plugin) }}
              </span>
              <span v-if="plugin.version" class="metaItem">
                {{ t('plugins.versionLabel', { version: plugin.version }) }}
              </span>
              <span v-if="plugin.hasScript" class="metaItem">{{ t('plugins.hasScript') }}</span>
              <span v-if="plugin.endpointHost" class="metaItem">
                {{ t('plugins.endpointHostLabel', { host: plugin.endpointHost }) }}
              </span>
            </div>
            <div class="cardActions">
              <button class="ghostBtn" @click="detailPlugin = plugin">
                {{ plugin.type === 'mcp' ? t('plugins.viewTools') : t('plugins.viewSkill') }}
              </button>
              <CapSwitch
                :on="plugin.enabledByMe"
                :label="plugin.name"
                @toggle="toggleEnabled(plugin, !plugin.enabledByMe)"
              />
              <button
                v-if="plugin.source === 'personal' && plugin.authType === 'oauth'"
                class="ghostBtn"
                :disabled="busyId === plugin.id"
                @click="reauthorize(plugin)"
              >
                {{ t('plugins.reauthorize') }}
              </button>
              <button
                v-if="plugin.source === 'personal' && plugin.type === 'mcp'"
                class="ghostBtn"
                :disabled="busyId === plugin.id"
                @click="openEditMcp(plugin)"
              >
                {{ t('plugins.edit') }}
              </button>
              <button
                v-if="plugin.source === 'personal' && plugin.type === 'skill'"
                class="ghostBtn"
                :disabled="busyId === plugin.id"
                @click="openEditSkill(plugin)"
              >
                {{ t('plugins.edit') }}
              </button>
              <button
                v-if="plugin.source === 'personal'"
                class="ghostBtn danger"
                :disabled="busyId === plugin.id"
                @click="deletePersonal(plugin)"
              >
                {{ t('plugins.delete') }}
              </button>
              <button
                v-else
                class="ghostBtn"
                :disabled="busyId === plugin.id"
                @click="removePlugin(plugin)"
              >
                {{ t('plugins.remove') }}
              </button>
            </div>
          </div>
        </div>
      </template>
      <!-- 分页固定右下角：总页数大于 1 才显示，与市场页统一 -->
      <div v-if="myItems.length > minePer" class="pagerDock">
        <Pager v-model:page="minePage" v-model:per="minePer" :total="myItems.length" />
      </div>
    </template>

    <!-- 工具清单 / 技能说明详情弹窗 -->
    <Modal
      v-if="detailPlugin"
      :title="detailPlugin.type === 'mcp' ? t('plugins.toolsTitle') : t('plugins.skillContentTitle')"
      @close="detailPlugin = null"
    >
      <h3 class="detailName">{{ detailPlugin.name }}</h3>
      <p v-if="detailPlugin.description" class="muted">{{ detailPlugin.description }}</p>
      <p v-if="detailPlugin.version" class="muted metaText">
        {{ t('plugins.versionLabel', { version: detailPlugin.version }) }}
        <span v-if="detailPlugin.hasScript"> · {{ t('plugins.hasScript') }}</span>
      </p>
      <template v-if="detailPlugin.type === 'mcp'">
        <p v-if="!detailTools.length" class="muted">{{ t('plugins.toolsEmpty') }}</p>
        <table v-else>
          <tbody>
            <tr v-for="tool in detailTools" :key="tool.name">
              <td>
                <b>{{ tool.name }}</b>
                <div v-if="tool.description" class="muted metaText">{{ tool.description }}</div>
              </td>
              <td style="width: 170px; text-align: right">
                <span :class="isHighRiskTool(tool) ? 'badgeOff' : 'badgeOn'">
                  {{ riskLabel(tool.riskLevel) }}
                </span>
              </td>
            </tr>
          </tbody>
        </table>
      </template>
      <template v-else>
        <pre v-if="detailPlugin.skillContent" class="skillContent">{{ detailPlugin.skillContent }}</pre>
        <p v-else class="muted">{{ t('plugins.skillContentEmpty') }}</p>
      </template>
      <div class="modalBtns">
        <button class="primary" @click="detailPlugin = null">{{ t('plugins.close') }}</button>
      </div>
    </Modal>

    <!-- 个人 MCP 添加/编辑弹窗 -->
    <Modal
      v-if="mcpFormOpen"
      :title="mcpEditingId ? t('plugins.mcpFormTitleEdit') : t('plugins.mcpFormTitleAdd')"
      @close="mcpFormOpen = false"
    >
      <label class="flab">{{ t('plugins.fieldName') }}</label>
      <input v-model="mcpForm.name" type="text" :placeholder="t('plugins.fieldNamePlaceholder')" />
      <label class="flab">{{ t('plugins.fieldDescription') }}</label>
      <input
        v-model="mcpForm.description"
        type="text"
        :placeholder="t('plugins.fieldDescriptionPlaceholder')"
      />
      <label class="flab">{{ t('plugins.fieldEndpoint') }}</label>
      <input v-model="mcpForm.endpointUrl" type="text" :placeholder="t('plugins.fieldEndpointPlaceholder')" />
      <p class="muted metaText">{{ t('plugins.fieldEndpointHint') }}</p>
      <label class="flab">{{ t('plugins.fieldAuthType') }}</label>
      <PluginDropdown
        :model-value="mcpForm.authType"
        :options="authOptions"
        :label="t('plugins.fieldAuthType')"
        @update:model-value="mcpForm.authType = $event as PluginAuthType"
      />
      <template v-if="mcpForm.authType === 'api_key'">
        <label class="flab">{{ t('plugins.fieldApiKey') }}</label>
        <input
          v-model="mcpForm.apiKey"
          type="password"
          :placeholder="
            mcpEditingId ? t('plugins.fieldApiKeyEditPlaceholder') : t('plugins.fieldApiKeyPlaceholder')
          "
        />
      </template>
      <template v-if="mcpForm.authType === 'oauth'">
        <p class="muted metaText">{{ t('plugins.oauthHint') }}</p>
        <label class="flab">{{ t('plugins.fieldOauthAuthorizationUrl') }}</label>
        <input v-model="mcpForm.oauthAuthorizationUrl" type="text" />
        <label class="flab">{{ t('plugins.fieldOauthTokenUrl') }}</label>
        <input v-model="mcpForm.oauthTokenUrl" type="text" />
        <label class="flab">{{ t('plugins.fieldOauthClientId') }}</label>
        <input v-model="mcpForm.oauthClientId" type="text" />
        <label class="flab">{{ t('plugins.fieldOauthClientSecret') }}</label>
        <input v-model="mcpForm.oauthClientSecret" type="password" />
        <label class="flab">{{ t('plugins.fieldOauthScopes') }}</label>
        <input v-model="mcpForm.oauthScopes" type="text" />
      </template>
      <p v-if="mcpTestResult" class="muted metaText" role="status">{{ mcpTestResult }}</p>
      <p v-if="mcpFormError" class="formError" role="alert">{{ mcpFormError }}</p>
      <!-- 按钮行居中：本弹窗单独类，不影响全局右对齐 -->
      <div class="modalBtns mcpBtns">
        <button class="ghostBtn" :disabled="mcpTesting || mcpSaving" @click="testMcp">
          {{ mcpTesting ? t('plugins.testing') : t('plugins.testConnection') }}
        </button>
        <button class="ghostBtn" :disabled="mcpSaving" @click="mcpFormOpen = false">
          {{ t('plugins.cancel') }}
        </button>
        <button class="primary" :disabled="mcpSaving" @click="saveMcp">
          {{ mcpForm.authType === 'oauth' && !mcpEditingId ? t('plugins.saveAndAuthorize') : t('plugins.save') }}
        </button>
      </div>
    </Modal>

    <!-- 个人技能创建/编辑弹窗 -->
    <Modal
      v-if="skillFormOpen"
      :width="640"
      :title="skillEditingId ? t('plugins.skillFormTitleEdit') : t('plugins.skillFormTitleAdd')"
      @close="skillFormOpen = false"
    >
      <label class="flab">{{ t('plugins.fieldName') }}</label>
      <input v-model="skillForm.name" type="text" :placeholder="t('plugins.fieldNamePlaceholder')" />
      <label class="flab">{{ t('plugins.fieldDescription') }}</label>
      <input
        v-model="skillForm.description"
        type="text"
        :placeholder="t('plugins.skillDescriptionPlaceholder')"
      />
      <label class="flab">{{ t('plugins.fieldVersion') }}</label>
      <input v-model="skillForm.version" type="text" :placeholder="t('plugins.fieldVersionPlaceholder')" />
      <label class="flab">{{ t('plugins.fieldSkillContent') }}</label>
      <textarea
        v-model="skillForm.skillContent"
        rows="8"
        :placeholder="t('plugins.fieldSkillContentPlaceholder')"
      />
      <label class="flab">{{ t('plugins.fieldScriptContent') }}</label>
      <textarea
        v-model="skillForm.scriptContent"
        rows="6"
        :placeholder="t('plugins.fieldScriptPlaceholder')"
      />
      <p v-if="skillFormError" class="formError" role="alert">{{ skillFormError }}</p>
      <!-- 取消/保存居中：复用居中按钮行样式 -->
      <div class="modalBtns mcpBtns">
        <button class="ghostBtn" :disabled="skillSaving" @click="skillFormOpen = false">
          {{ t('plugins.cancel') }}
        </button>
        <button class="primary" :disabled="skillSaving" @click="saveSkill">
          {{ t('plugins.save') }}
        </button>
      </div>
    </Modal>

    <!-- 上传个人技能包弹窗 -->
    <Modal v-if="uploadOpen" :title="t('plugins.uploadTitle')" @close="uploadOpen = false">
      <p class="muted metaText">{{ t('plugins.uploadHint') }}</p>
      <div class="filterRow">
        <button class="ghostBtn" :disabled="uploading" @click="uploadInputEl?.click()">
          {{ t('plugins.uploadChooseFile') }}
        </button>
        <span class="muted metaText">{{ uploadFile ? uploadFile.name : t('plugins.uploadNoFile') }}</span>
        <input
          ref="uploadInputEl"
          type="file"
          accept=".md,.markdown,.txt,.py,.js,.zip,.tar.gz,.tgz"
          style="display: none"
          @change="onUploadFileChange"
        />
      </div>
      <label class="flab">{{ t('plugins.fieldName') }}</label>
      <input v-model="uploadName" type="text" :placeholder="t('plugins.fieldNamePlaceholder')" />
      <label class="flab">{{ t('plugins.fieldDescription') }}</label>
      <input
        v-model="uploadDescription"
        type="text"
        :placeholder="t('plugins.fieldDescriptionPlaceholder')"
      />
      <label class="flab">{{ t('plugins.fieldVersion') }}</label>
      <input v-model="uploadVersion" type="text" :placeholder="t('plugins.fieldVersionPlaceholder')" />
      <p v-if="uploading && uploadPercent !== null" class="muted metaText">
        {{ t('plugins.uploading', { percent: uploadPercent }) }}
      </p>
      <p v-if="uploadError" class="formError" role="alert">{{ uploadError }}</p>
      <div class="modalBtns">
        <button class="ghostBtn" :disabled="uploading" @click="uploadOpen = false">
          {{ t('plugins.cancel') }}
        </button>
        <button class="primary" :disabled="uploading" @click="submitUpload">
          {{ t('plugins.uploadSubmit') }}
        </button>
      </div>
    </Modal>
  </section>
</template>

<style scoped lang="scss">
// 页签行：三页签与当前页工具控件同一排横排，选中态浅橙底
.tabRow {
  display: flex;
  gap: 10px;
  margin: 14px 0;
  flex-wrap: wrap;
  align-items: center;
}
// 页签行内搜索框：宽度与原工具行一致，不撑满整行
.tabSearch {
  width: 220px;
}
// 空状态居中：占内容区高度，文字水平垂直居中
.emptyCenter {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 50vh;
  text-align: center;
}
// 个人 MCP 弹窗按钮行：测试连通性/取消/保存居中，
// 按钮间距 12px，与上方表单、下方弹窗底边留合理边距；
// 覆盖全局 .modalBtns 右对齐，仅本弹窗生效
.mcpBtns {
  justify-content: center;
  gap: 12px;
  margin-top: 20px;
  margin-bottom: 4px;
}
// 分页固定右下角：悬浮于内容之上，底色与页面一致防文字重叠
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
.tabBtn.on {
  background: #fff3e8;
  border-color: var(--sw-accent);
  font-weight: 600;
}
// 卡片网格：与原演示市场同一布局
.grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 16px;
}
.mcard {
  background: #fff;
  border: 1px solid #eef0f3;
  border-radius: 16px;
  padding: 18px;
  box-shadow: 0 2px 12px #1f29370a;
  display: flex;
  flex-direction: column;
  h3 {
    margin: 6px 0;
  }
  p {
    margin: 0 0 10px;
    font-size: 14px;
    line-height: 1.6;
  }
}
// 卡片头：类型/来源与推荐徽标两端对齐
.cardHead {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  font-size: 13px;
}
// 卡片操作行：靠底横排，按钮复用 primary/ghostBtn
.cardActions {
  display: flex;
  gap: 8px;
  align-items: center;
  flex-wrap: wrap;
  margin-top: auto;
  padding-top: 12px;
}
// 元信息小字：版本/脚本/域名等
.metaText {
  font-size: 13px;
  line-height: 1.6;
}
.metaItem {
  margin-left: 8px;
}
// 提示条：全局开关关闭、OAuth 待授权等常驻说明
.noticeBar {
  display: flex;
  gap: 10px;
  align-items: center;
  flex-wrap: wrap;
  background: #fff3e8;
  border: 1px solid #f3d9c2;
  border-radius: 12px;
  padding: 10px 14px;
  margin-bottom: 12px;
  font-size: 13px;
  a {
    color: var(--sw-accent);
    word-break: break-all;
  }
}
// 表单错误文案
.formError {
  color: var(--sw-danger);
  font-size: 13px;
}
// 详情弹窗插件名与技能正文
.detailName {
  margin-top: 0;
}
.skillContent {
  white-space: pre-wrap;
  word-break: break-word;
  background: #fbfbfc;
  border: 1px solid #eef0f3;
  border-radius: 12px;
  padding: 14px;
  font-size: 13px;
  line-height: 1.7;
  max-height: 46vh;
  overflow: auto;
}
</style>
