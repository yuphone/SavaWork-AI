<script setup lang="ts">
// 文件职责：「设置」页面，左侧导航切换五个分区：个人信息、添加模型、个人记忆数据管理、本地能力授权、通用设置。
// 真实设置（本地能力开关、工作目录、快捷键、服务端地址、更新通道、自动上报、界面语言）经 settings store 走 IPC 落到主进程；
// 个人信息走服务端账号域真实接口（改姓名、头像、改密码、常用设备、注销，经 auth store）；
// 模型列表、个人记忆、个人偏好（默认模型/通知开关）走模型/设置域真实接口（lib/api/models），
// 企业模型只读展示、个人模型可增删改；demo store 只剩全局 toast。
// 当前分区由路由 query.tab 决定，便于从其它页面直达指定分区（如直达本地能力授权）。
// 界面文案全部经 vue-i18n 的 t() 取自语言包 settings.*（见 i18n/messages/settings.ts），
// 共享层只提供能力/模式/通道的键，名称与说明按 id 在语言包取词，切换语言即时生效；
// 服务端数据内容（模型名、记忆文本等）不翻译。
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { AUTH_MODES, CAPABILITY_META, authModeOf, type CapabilityMeta } from '@shared/capabilities'
import { UPDATE_CHANNELS, type UpdateChannel } from '@shared/settings'
import CapSwitch from '@/components/CapSwitch.vue'
import Modal from '@/components/Modal.vue'
import ModelFormModal from '@/components/ModelFormModal.vue'
import { confirmDialog } from '@/components/confirm'
import UpdatePrompt from '@/components/UpdatePrompt.vue'
import { useAuthStore } from '@/features/auth/store'
import { LOCALE_STORAGE_KEY } from '@/i18n'
import { resolveLocale, type LocalePreference } from '@/i18n/locale'
import { desktop } from '@/lib/desktop'
import { ApiError, resolveAvatarUrl } from '@/lib/api/client'
import {
  createPersonalModel,
  deletePersonalModel,
  getAdminSettings,
  getMyMemory,
  getMySettings,
  listModels,
  testPersonalModel,
  updateMyMemory,
  updateMySettings,
  updatePersonalModel,
  type ModelEntry,
  type ModelRequest,
  type MySettings,
} from '@/lib/api/models'
import { apiErrorMessage } from '@/lib/api/permissions'
import { useModelsStore } from '@/features/chat/modelStore'
import type { Device } from '@/lib/api/types'
import { useDemoStore } from '@/lib/demo/store'
import { useSettingsStore } from './store'

// 当前路由：读 query.tab 决定默认打开哪个设置分区。
const route = useRoute()
// 路由实例：切换分区时 replace 更新 query.tab；退出登录时跳回登录页。
const router = useRouter()
// 登录态 store：提供当前用户信息（姓名、邮箱）与退出登录动作。
const auth = useAuthStore()
// 演示数据 store：本页只用其全局 toast 提示（模型/记忆已接真实接口）。
const demo = useDemoStore()
// 可用模型 store：与聊天输入框下拉同一份 GET /models 数据，个人模型增删改后刷新它同步下拉。
const modelsStore = useModelsStore()
// 设置 store：主进程设置的本地快照与全部变更入口（见同目录 store.ts）。
const store = useSettingsStore()
// 国际化取词函数与当前实际语言：t 按当前语言从语言包取文案（模板与 toast/确认框共用），
// locale 改值即全界面即时切换语言。
const { t, locale } = useI18n()
// 页面挂载后加载主进程设置快照；store 内部去重，重复进入页面不会重复发 IPC。
onMounted(() => {
  void store.load()
  if (tab.value === 'profile') void loadProfile()
  if (tab.value === 'model' || tab.value === 'general') void loadModelsAndSettings()
  if (tab.value === 'memory') void loadMemory()
})
// 当前设置分区，与路由 query.tab 双向绑定：读时缺省为 general（通用设置），写时 replace 路由而不新增历史记录，
// 这样刷新/分享链接能停留在同一分区，浏览器后退也不会在分区之间来回跳。
const tab = computed({
  get: () => (route.query.tab as string) || 'general',
  set: (v: string) => void router.replace({ path: '/settings', query: { tab: v } }),
})
// 左侧设置导航清单：key 为分区标识（与模板 v-if 分支及 query.tab 取值对应），label 为导航显示文案（语言包取词）；
// 用计算属性而非静态数组，切换语言时导航文案随之刷新。顺序即导航顺序。
const tabs = computed(() => [
  { key: 'profile', label: t('settings.tabs.profile') },
  { key: 'model', label: t('settings.tabs.model') },
  { key: 'memory', label: t('settings.tabs.memory') },
  { key: 'capability', label: t('settings.tabs.capability') },
  { key: 'general', label: t('settings.tabs.general') },
])
/** 加载个人信息分区数据：姓名回填服务端值，常用设备调真实接口；失败准确 toast 不假装空列表。 */
async function loadProfile(): Promise<void> {
  nameInput.value = auth.user?.name ?? ''
  devicesLoading.value = true
  try {
    devices.value = await auth.listDevices()
  } catch (err) {
    demo.toast(
      t('settings.profile.devicesLoadFailed', {
        message: err instanceof Error ? err.message : String(err),
      }),
    )
  } finally {
    devicesLoading.value = false
  }
}
// 切到个人信息分区时加载真实姓名与设备列表（tab 由路由 query 决定，声明在下方，watch 回调执行时已就绪）
watch(
  () => tab.value,
  (v) => {
    if (v === 'profile') void loadProfile()
    if (v === 'model' || v === 'general') void loadModelsAndSettings()
    if (v === 'memory') void loadMemory()
  },
)
// 切语言重拉当前分区真实数据：错误文案按新语言刷新、列表不空；
// 记忆文本有未保存改动时不覆盖草稿（loadMemory 内按脏标记判断）。
watch(locale, () => {
  if (tab.value === 'model' || tab.value === 'general') void loadModelsAndSettings()
  if (tab.value === 'memory') void loadMemory()
})
/** 保存姓名：非空校验后调 PATCH /me，成功以服务端返回为准并 toast，失败带消息提示。 */
async function saveName(): Promise<void> {
  // 去首尾空格后的姓名，作为实际保存值
  const name = nameInput.value.trim()
  if (!name) return demo.toast(t('settings.profile.enterName'))
  if (nameSaving.value) return
  nameSaving.value = true
  try {
    await auth.updateName(name)
    nameInput.value = auth.user?.name ?? name
    demo.toast(t('settings.profile.nameSaved'))
  } catch (err) {
    demo.toast(
      t('settings.profile.nameSaveFailed', {
        message: err instanceof Error ? err.message : String(err),
      }),
    )
  } finally {
    nameSaving.value = false
  }
}
/** 设备来源端展示文案：desktop/web/mobile 按语言包取词，未知值原样显示。参数 platform：契约来源端枚举。 */
function platformLabel(platform: Device['platform']): string {
  if (platform === 'desktop') return t('settings.profile.platformDesktop')
  if (platform === 'web') return t('settings.profile.platformWeb')
  if (platform === 'mobile') return t('settings.profile.platformMobile')
  return platform
}
/**
 * 设备副标题是否显示来源端：名称缺失时标题已用来源端兜底、名称是旧固定文案
 * （桌面客户端 / Desktop client）时再拼来源端会成「桌面客户端桌面端」，这两种不显示；
 * 真实机器名则显示来源端区分同名设备。参数 device：设备条目。
 */
function showPlatform(device: Device): boolean {
  const name = device.name?.trim()
  return !!name && name !== '桌面客户端' && name !== 'Desktop client'
}
/** 最近活跃时间展示：ISO 8601 转本地日期时间，解析失败原样显示。参数 iso：服务端时间字符串。 */
function formatActiveAt(iso: string): string {
  // 解析后的日期对象；无效时间回退原文，不显示 Invalid Date
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}
/**
 * 移除设备远程下线：确认后调 DELETE /me/devices/{deviceId}，
 * 成功重新加载列表；当前设备界面不给移除入口。参数 device：待移除设备条目。
 */
async function removeDevice(device: Device): Promise<void> {
  if (!(await confirmDialog({ message: t('settings.profile.deviceConfirmRemove'), danger: true })))
    return
  try {
    await auth.removeDevice(device.id)
    demo.toast(t('settings.profile.deviceRemoved'))
    await loadProfile()
  } catch (err) {
    demo.toast(
      t('settings.profile.deviceRemoveFailed', {
        message: err instanceof Error ? err.message : String(err),
      }),
    )
  }
}
// 头像展示地址：服务端返回的 avatarUrl 拼完整 URL 后展示；为空时显示姓名首字。
const avatarImg = computed(() => resolveAvatarUrl(auth.user?.avatarUrl))
// 头像上传进行中标记：禁用更换按钮防重复上传。
const avatarUploading = ref(false)
// 姓名编辑输入值：进入个人信息分区时以服务端姓名回填，点保存调 PATCH /me。
const nameInput = ref('')
// 姓名保存进行中标记：禁用保存按钮防重复提交。
const nameSaving = ref(false)
// 常用设备真实列表：进入个人信息分区时调 GET /me/devices 加载，移除后重新加载。
const devices = ref<Device[]>([])
// 设备列表加载进行中标记：加载时显示占位文案。
const devicesLoading = ref(false)
// 注销确认弹框是否打开：须输入当前密码确认，唯一管理员服务端返回 409。
const deleteOpen = ref(false)
// 注销确认的当前密码输入。
const deletePwd = ref('')
// 注销请求进行中标记：禁用确认按钮防重复提交。
const deleting = ref(false)
// 修改密码请求进行中标记：禁用提交按钮防重复提交。
const pwdSaving = ref(false)
// 修改密码弹框是否打开。
const pwdOpen = ref(false)
// 修改密码表单：当前密码输入。
const pwdOld = ref('')
// 修改密码表单：新密码输入，保存时校验至少 8 位且不同于当前密码。
const pwdNew = ref('')
// 修改密码表单：确认新密码输入，须与 pwdNew 一致。
const pwdNew2 = ref('')
// 模型/设置域常驻错误文案：模型、记忆、个人偏好加载/操作失败时显示服务端 message，
// 不靠几秒 toast；成功刷新后清除。为空不显示错误条。
const modelsError = ref('')
// 我可用的 chat 模型列表（GET /models 后过滤）：启用的企业对话模型加我的个人模型，
// 默认排第一；embedding / reranker / asr 只在管理员列表管理，员工个人设置与默认模型选择不显示。
const modelRows = ref<ModelEntry[]>([])
// 模型列表加载进行中标记：加载时表格显示占位文案。
const modelsLoading = ref(false)
// 企业是否允许添加个人模型：GET /models 不含此开关，进模型分区时尝试 GET /admin/settings
// （管理员能读到准确值）；员工读不到（403）时先按开启处理，添加被 403 后再置为关闭并说明。
const personalModelsAllowed = ref(true)
// 添加/编辑个人模型弹框是否打开。
const modelOpen = ref(false)
// 正在编辑的个人模型；为 null 表示新增模式，弹框标题与保存接口据此区分。
const editingModel = ref<ModelEntry | null>(null)
// 个人模型保存请求进行中标记：禁用弹框保存按钮防重复提交。
const modelSaving = ref(false)
// 个人模型保存失败文案：经 saveError 入参常驻显示在弹框内（重名 409 等），
// 不靠被弹框遮挡的页面错误条；打开弹框与再次提交时清空，为空不显示。
const modelSaveError = ref('')
// 个人设置（GET /me/settings）：默认模型偏好与三个开关；未加载时为 null，开关按契约默认值渲染。
const mySettings = ref<MySettings | null>(null)
// 个人记忆文本框当前内容：进入记忆分区时整段回填，编辑后点保存整段提交。
const memoryText = ref('')
// 个人记忆最近保存内容快照：与 memoryText 比对判断是否有未保存改动，切语言重拉不覆盖草稿。
const memorySavedText = ref('')
// 个人记忆最近更新时间（ISO 8601）；无记录时为 null，不显示更新时间行。
const memoryUpdatedAt = ref<string | null>(null)
// 个人记忆加载进行中标记：加载时文本框上方显示占位文案。
const memoryLoading = ref(false)
// 个人记忆保存/清空请求进行中标记：禁用保存与清空按钮防重复提交。
const memorySaving = ref(false)

// 处理头像文件选择：本地先校验图片类型与 5MB 上限，再调 PUT /me/avatar 上传，
// 成功以服务端返回的新头像地址刷新展示；失败准确 toast，不假装已更换。
// 参数 e：隐藏 file input 的 change 事件。返回 Promise。
async function pickAvatar(e: Event): Promise<void> {
  // 文件输入元素：取所选文件后清空 value，同一文件可再次选择触发 change
  const input = e.target as HTMLInputElement
  // 用户所选的第一个文件；未选（取消选择）时直接返回不做处理
  const f = input.files?.[0]
  input.value = ''
  if (!f) return
  if (!f.type.startsWith('image/')) return demo.toast(t('settings.profile.avatarNotImage'))
  if (f.size > 5 * 1024 * 1024) return demo.toast(t('settings.profile.avatarTooLarge'))
  if (avatarUploading.value) return
  avatarUploading.value = true
  try {
    await auth.uploadAvatar(f)
    demo.toast(t('settings.profile.avatarChanged'))
  } catch (err) {
    demo.toast(
      t('settings.profile.avatarUploadFailed', {
        message: err instanceof Error ? err.message : String(err),
      }),
    )
  } finally {
    avatarUploading.value = false
  }
}
// 选择默认工作目录：桌面端走主进程文件夹选择器（受 pick-workspace 能力授权拦截，未授权时提示去开启）；
// 浏览器预览没有主进程，退化为目录 input，取所选目录名拼成 ~/目录名 作为演示值。选定后经 store 落盘。
// 参数 e：触发事件，桌面端仅作占位、预览端用来取 files。返回 Promise。
async function pickDir(e: Event): Promise<void> {
  // Electron 走主进程文件夹选择（受 pick-workspace 授权拦截）；浏览器预览走目录 input
  if (desktop.platform !== 'web') {
    // 主进程弹出的文件夹选择结果：选定路径，或取消/未授权时为空。
    const dir = await desktop.pickWorkspace()
    if (dir) {
      await store.update({ workDir: dir })
      demo.toast(t('settings.general.workDirSet', { dir }))
    } else if (!store.settings?.capabilities['pick-workspace']) {
      demo.toast(
        t('settings.toast.notAuthorizedCap', { name: t('settings.caps.pick-workspace.name') }),
      )
    }
    return
  }
  // 浏览器预览端的隐藏目录 input 元素，从中取用户所选目录内的文件。
  const inp = e.target as HTMLInputElement
  // 目录内第一个文件；其 webkitRelativePath 首段即所选目录名，据此还原目录路径（浏览器拿不到真实绝对路径）。
  const f = inp.files?.[0] as (File & { webkitRelativePath?: string }) | undefined
  if (f?.webkitRelativePath) {
    const dir = '~/' + f.webkitRelativePath.split('/')[0]
    await store.update({ workDir: dir })
    demo.toast(t('settings.general.workDirSet', { dir }))
  }
}

// 以下为本地能力授权分区：三档默认模式 + 逐项开关，变更经 store 写主进程并记审计。
// —— 本地能力授权 ——
// 计算属性：当前全部本地能力开关的快照；设置未加载完时为 undefined，模板据此按全关渲染。
const caps = computed(() => store.settings?.capabilities)
// 计算属性：由当前开关组合反推出的默认授权模式（只读/默认/完全授权/自定义），用于高亮模式按钮与模式提示；
// 未加载时暂按 default 显示，加载后自动纠正。
const capMode = computed(() => (caps.value ? authModeOf(caps.value) : 'default'))
// 计算属性：授权页模式提示文案：三档预设时带模式名说明下方开关即该模式实际开启的能力，
// 逐项调整后与预设不一致（custom）时提示当前为自定义授权；设置未加载完时为空串不展示。
const capModeTip = computed(() => {
  if (!caps.value) return ''
  if (capMode.value === 'custom') return t('settings.authMode.tipCustom')
  return t('settings.authMode.tip', { name: t(`settings.authMode.${capMode.value}.name`) })
})
// 切换单项本地能力：开启带风险说明的能力前先弹确认框（确认文案按能力 id 从语言包取），
// 确认后经 store 落盘并 toast（注明已写审计）。参数 meta：能力元信息（id、默认开关、高风险标记）。返回 Promise。
async function toggleCap(meta: CapabilityMeta): Promise<void> {
  // 该能力当前是否开启；快照未就绪时按关闭处理，切换即为开启。
  const on = caps.value?.[meta.id] ?? false
  if (
    !on &&
    meta.hasRisk &&
    !(await confirmDialog({ message: t(`settings.caps.${meta.id}.risk`) }))
  )
    return
  await store.setCapability(meta.id, !on)
  demo.toast(
    t(on ? 'settings.capability.capOff' : 'settings.capability.capOn', {
      name: t(`settings.caps.${meta.id}.name`),
    }),
  )
}
// 一键切换默认授权模式，批量改写全部能力开关并 toast（模式名按 key 从语言包取）。
// 参数 mode：目标模式标识（readonly/default/full）。返回 Promise。
async function setMode(mode: 'readonly' | 'default' | 'full'): Promise<void> {
  await store.setAuthMode(mode)
  demo.toast(t('settings.capability.modeSwitched', { name: t(`settings.authMode.${mode}.name`) }))
}

// 以下为通用设置分区：语言、工作目录、全局快捷键、服务端地址、更新与诊断日志。
// —— 通用设置 ——
// 界面语言偏好：system 跟随系统 / zh-CN 简体中文 / en-US English；初始值先读本地存储（启动即时可用），
// 主进程设置加载后由下方 watch 同步一次，以主进程持久化值为准。
const localePref = ref<LocalePreference>(
  (localStorage.getItem(LOCALE_STORAGE_KEY) as LocalePreference | null) ?? 'system',
)
// 是否已把主进程持久化的语言偏好同步进 localePref：只同步一次，之后以用户在本页的选择为准。
let localeSynced = false
// 用户是否已在本页手动切换过语言：手动切换后主进程快照的迟到同步不得覆盖用户的选择。
let localeTouched = false
// 主进程设置加载后同步一次语言偏好：store 未加载（locale 为空）时什么都不做，不覆盖本地值；
// 主进程存的是明确语言或 system 时以它为准并即时应用到界面、回写 localStorage 保持两处一致。
// 例外：主进程为默认 system 而本地存储已有明确选择（旧版本只存 localStorage），
// 此时保留本地选择并补写主进程，避免已有偏好被默认值冲掉。
watch(
  () => store.settings?.locale,
  (v) => {
    if (!v || localeSynced || localeTouched) return
    localeSynced = true
    // 本地存储里已有的语言偏好原始值，用于判断是否属于「旧版本只存本地」的情形。
    const stored = localStorage.getItem(LOCALE_STORAGE_KEY) as LocalePreference | null
    if (v === 'system' && (stored === 'zh-CN' || stored === 'en-US')) {
      localePref.value = stored
      void store.update({ locale: stored })
      return
    }
    localePref.value = v
    localStorage.setItem(LOCALE_STORAGE_KEY, v)
    locale.value = resolveLocale(navigator.language, v)
  },
)
// 应用语言切换：偏好写入本地存储（下次启动即时读取）、经 store 持久化到主进程设置
// （供托盘菜单与关窗弹窗按同一语言显示），并按系统语言解析出实际 locale 立即生效；
// toast 在切换后取词，以新语言显示。无参数；无返回值。
function changeLocale(): void {
  localeTouched = true
  localStorage.setItem(LOCALE_STORAGE_KEY, localePref.value)
  locale.value = resolveLocale(navigator.language, localePref.value)
  void store.update({ locale: localePref.value })
  demo.toast(t('settings.general.languageSwitched'))
}
// 是否正在录制全局快捷键组合：为 true 时按钮文案变为「请按组合键…」，等用户按下组合键。
const recordingShortcut = ref(false)
// 开始录制全局快捷键：捕获阶段监听一次 keydown，凑齐至少两个键（修饰键+主键）后保存到主进程并尝试注册；
// 若能力已开启却注册失败，多半与其它软件冲突，toast 明确提示。无参数；无返回值。
function recordShortcut(): void {
  recordingShortcut.value = true
  // 录制期间的按键处理：阻止默认行为免得触发页面快捷键，收集修饰键与主键；只按修饰键时继续等待不保存。
  const handler = (e: KeyboardEvent): void => {
    e.preventDefault()
    // 本次组合键的按键名列表，顺序为 Ctrl/Alt/Shift/Cmd + 主键，最终以 + 连接成组合文案。
    const keys: string[] = []
    if (e.ctrlKey) keys.push('Ctrl')
    if (e.altKey) keys.push('Alt')
    if (e.shiftKey) keys.push('Shift')
    if (e.metaKey) keys.push('Cmd')
    if (!['Control', 'Alt', 'Shift', 'Meta'].includes(e.key)) {
      keys.push(e.key.length === 1 ? e.key.toUpperCase() : e.key)
    }
    if (keys.length < 2) return
    document.removeEventListener('keydown', handler, true)
    recordingShortcut.value = false
    // 拼好的组合键文案（如 Ctrl+Alt+S），保存到设置并作为 toast 展示。
    const combo = keys.join('+')
    void store.update({ shortcut: combo }).then(() => {
      if (store.settings?.capabilities['global-shortcut'] && !store.shortcutRegistered) {
        demo.toast(t('settings.general.shortcutConflict', { combo }))
      } else {
        demo.toast(t('settings.general.shortcutChanged', { combo }))
      }
    })
  }
  document.addEventListener('keydown', handler, true)
}
// 企业服务端地址输入框的本地值：与已保存值分离，用户点保存才落盘，避免边打字边改连接配置。
const serverAddr = ref('')
// 设置快照加载后把已保存的服务端地址回填进输入框；仅当输入框为空时回填，不覆盖用户正在编辑的内容。
watch(
  () => store.settings?.serverUrl,
  (v) => {
    if (v && !serverAddr.value) serverAddr.value = v
  },
  { immediate: true },
)
// 保存企业服务端地址：空值 toast 拦截；保存后下次打开应用自动连接该地址。无参数；返回 Promise。
async function saveServerAddr(): Promise<void> {
  // 去首尾空格后的地址输入，作为实际保存值。
  const v = serverAddr.value.trim()
  if (!v) return demo.toast(t('settings.general.enterServerAddr'))
  await store.update({ serverUrl: v })
  demo.toast(t('settings.general.serverAddrSaved'))
}
// 切换更新通道（企业内网源 / 服务方公网源 / 关闭自动更新）并落盘。
// 参数 e：下拉框 change 事件，取其 value 为通道标识。返回 Promise。
async function changeChannel(e: Event): Promise<void> {
  await store.update({ updateChannel: (e.target as HTMLSelectElement).value as UpdateChannel })
  demo.toast(t('settings.general.channelSwitched'))
}
// 待展示的新版本信息：version 版本号、notes 可选更新说明；为 null 时不显示更新提示弹框。
const updatePrompt = ref<{ version: string; notes?: string } | null>(null)
// 手动检查更新：有新版则弹出更新提示；未授权「检查更新」能力、检查出错、已是最新分别 toast 说明。无参数；返回 Promise。
async function checkUpdateNow(): Promise<void> {
  // 主进程检查更新的结果：status 区分有新版/未授权/出错/已最新，version 与 notes 仅有新版时有值。
  const r = await desktop.checkUpdate()
  if (r.status === 'available' && r.version) {
    updatePrompt.value = { version: r.version, ...(r.notes ? { notes: r.notes } : {}) }
  } else if (r.status === 'disabled') {
    demo.toast(t('settings.toast.notAuthorizedCap', { name: t('settings.caps.check-update.name') }))
  } else if (r.status === 'error') {
    demo.toast(t('settings.general.checkFailed'))
  } else {
    demo.toast(t('settings.general.upToDate'))
  }
}
// 手动发送脱敏诊断报告给服务方排查，并按主进程返回结果 toast。无参数；返回 Promise。
async function sendDiagnostic(): Promise<void> {
  // 发送结果：sent 是否已发出，reason 为未发出时的原因说明（主进程返回原文，直接展示给用户）。
  const r = await desktop.sendDiagnosticReport()
  demo.toast(
    r.sent
      ? t('settings.general.diagnosticSent')
      : (r.reason ?? t('settings.general.diagnosticNotSent')),
  )
}
// 切换「自动上报异常」开关（管理员同意后异常才自动上报），落盘后 toast。无参数；返回 Promise。
async function toggleAutoReport(): Promise<void> {
  // 目标开关状态：当前值的取反；快照未就绪时按当前关闭处理，即本次为开启。
  const on = !(store.settings?.autoReport ?? false)
  await store.update({ autoReport: on })
  demo.toast(t(on ? 'settings.general.autoReportOn' : 'settings.general.autoReportOff'))
}
// 导出本地日志（主进程弹保存对话框），按是否导出成功 toast。无参数；返回 Promise。
async function exportLogs(): Promise<void> {
  // 是否已导出：用户在保存对话框取消时为 false。
  const ok = await desktop.exportLogs()
  demo.toast(t(ok ? 'settings.general.logsExported' : 'settings.general.exportCancelled'))
}
// 提交修改密码：本地依次校验当前密码已填、新密码至少 8 位、两次一致、不同于当前密码，
// 再调 PUT /me/password；成功关弹框清空表单并 toast（其他设备令牌已失效），
// 401 准确提示当前密码不正确，其余失败带服务端消息。无参数；返回 Promise。
async function savePwd(): Promise<void> {
  if (!pwdOld.value) return demo.toast(t('settings.password.enterCurrent'))
  if (pwdNew.value.length < 8) return demo.toast(t('settings.password.tooShort'))
  if (pwdNew.value !== pwdNew2.value) return demo.toast(t('settings.password.mismatch'))
  if (pwdNew.value === pwdOld.value) return demo.toast(t('settings.password.sameAsOld'))
  if (pwdSaving.value) return
  pwdSaving.value = true
  try {
    await auth.changePassword(pwdOld.value, pwdNew.value)
    pwdOpen.value = false
    pwdOld.value = ''
    pwdNew.value = ''
    pwdNew2.value = ''
    demo.toast(t('settings.password.changed'))
  } catch (err) {
    if (err instanceof ApiError && err.status === 401)
      demo.toast(t('settings.password.currentWrong'))
    else
      demo.toast(
        t('settings.password.changeFailed', {
          message: err instanceof Error ? err.message : String(err),
        }),
      )
  } finally {
    pwdSaving.value = false
  }
}
// 打开注销确认弹框：文案写明停用保留数据、不删除数据，须输当前密码确认。无参数；无返回值。
function confirmDelete(): void {
  deletePwd.value = ''
  deleteOpen.value = true
}
// 提交注销：调 DELETE /me，成功清登录态回登录页；409 准确提示唯一管理员不能注销，
// 401 提示密码不正确。无参数；返回 Promise。
async function submitDelete(): Promise<void> {
  if (!deletePwd.value) return demo.toast(t('settings.password.enterCurrent'))
  if (deleting.value) return
  deleting.value = true
  try {
    await auth.deleteAccount(deletePwd.value)
    deleteOpen.value = false
    demo.toast(t('settings.profile.deleteDone'))
    void router.push('/login')
  } catch (err) {
    if (err instanceof ApiError && err.status === 409)
      demo.toast(t('settings.profile.deleteOnlyAdmin'))
    else if (err instanceof ApiError && err.status === 401)
      demo.toast(t('settings.profile.deletePasswordWrong'))
    else
      demo.toast(
        t('settings.profile.deleteFailed', {
          message: err instanceof Error ? err.message : String(err),
        }),
      )
  } finally {
    deleting.value = false
  }
}
// 退出登录：调服务端吊销当前设备令牌并清本地凭据与登录态，再跳回登录页。
// 无参数；返回 Promise，服务端不可达时本地照常退出、不卡界面。
async function logout(): Promise<void> {
  await auth.logout()
  void router.push('/login')
}
/**
 * 报告模型/设置域错误：常驻错误条 + toast 双提示，文案经 apiErrorMessage
 * （400/403/409 用服务端 message/details，如重名、个人模型已关闭、记忆已关闭）。
 * @param err 捕获到的错误。
 */
function reportModelsError(err: unknown): void {
  modelsError.value = apiErrorMessage(err, t)
  demo.toast(modelsError.value)
}

/**
 * 加载模型列表与个人设置（模型分区与通用设置个人偏好共用）：
 * 并行拉 GET /models 与 GET /me/settings；另尝试 GET /admin/settings 探知
 * 个人模型开关（管理员读得到准确值，员工 403 时按开启处理、添加被拒后再纠正，
 * 探知失败不报错误条）。失败走常驻错误条，不假装空列表。
 */
async function loadModelsAndSettings(): Promise<void> {
  modelsLoading.value = true
  try {
    // [rows, settings]：可用模型与个人设置并行拉取
    const [rows, settings] = await Promise.all([listModels(), getMySettings()])
    // 个人设置只展示 chat：embedding / reranker / asr 不可聊天、不可设为个人默认，统一在此过滤
    modelRows.value = rows.filter((md) => md.modelType === 'chat')
    mySettings.value = settings
    modelsError.value = ''
    // 探知个人模型开关（仅模型分区需要，减少员工端无谓的 403 请求）：
    // 成功以服务端值为准；失败（员工无权等）保持当前判断不报错
    if (tab.value !== 'model') return
    try {
      // adminSettings：企业设置，管理员可读，含 allowPersonalModels 开关
      const adminSettings = await getAdminSettings()
      personalModelsAllowed.value = adminSettings.allowPersonalModels ?? true
    } catch {
      // 员工读不到企业设置属预期：先按开启展示添加入口，添加时若 403 再隐藏并说明
    }
  } catch (err) {
    reportModelsError(err)
  } finally {
    modelsLoading.value = false
  }
}

/** 打开个人模型表单：model 为待编辑的个人模型，传 null 为新增。无返回值。 */
function openModelForm(model: ModelEntry | null): void {
  editingModel.value = model
  modelSaveError.value = ''
  modelOpen.value = true
}

/**
 * 保存个人模型表单（弹框 submit 事件）：新增调 POST /me/models，
 * 编辑调 PATCH /me/models/{modelId}（Key 留空不传不改、勾选清除传空字符串）。
 * 成功关弹框、重拉列表并刷新聊天模型 store 同步下拉；
 * 403（企业已关闭个人模型）时隐藏添加入口并说明；保存失败文案常驻显示在
 * 弹框内（modelSaveError），不关弹框、不靠被遮挡的页面错误条。
 * @param input 弹框组装的模型入参，见 ModelRequest。
 */
async function saveModel(input: ModelRequest): Promise<void> {
  if (modelSaving.value) return
  modelSaving.value = true
  modelSaveError.value = ''
  try {
    if (editingModel.value) {
      // patch：编辑入参副本；后端不支持改模型类型，个人模型又固定 chat，
      // 提交前剥掉 modelType，只保留可修改字段
      const patch = { ...input }
      delete patch.modelType
      await updatePersonalModel(editingModel.value.id, patch)
      demo.toast(t(input.apiKey ? 'settings.model.updatedWithKey' : 'settings.model.updated'))
    } else {
      await createPersonalModel(input)
      demo.toast(t('settings.model.saved'))
    }
    modelOpen.value = false
    editingModel.value = null
    await loadModelsAndSettings()
    // 刷新聊天模型下拉同一份数据，新增/改名后下拉同步
    await modelsStore.load().catch(() => undefined)
  } catch (err) {
    // 企业开关已关闭：隐藏添加入口，关弹框后分区内有说明文案
    if (err instanceof ApiError && err.status === 403) personalModelsAllowed.value = false
    // 保存失败只进弹框内常驻显示（重名 409 等服务端 message），不发页面错误条/toast 被弹框遮挡
    modelSaveError.value = apiErrorMessage(err, t)
  } finally {
    modelSaving.value = false
  }
}

/**
 * 删除个人模型：先弹应用内确认框，确认后调 DELETE /me/models/{modelId}，
 * 成功重拉列表并刷新聊天模型下拉；失败常驻服务端 message。
 * @param model 待删除的个人模型条目。
 */
async function delModel(model: ModelEntry): Promise<void> {
  if (
    !(await confirmDialog({
      message: t('settings.model.confirmDelete', { name: model.name }),
      danger: true,
    }))
  )
    return
  try {
    await deletePersonalModel(model.id)
    demo.toast(t('settings.model.deleted', { name: model.name }))
    await loadModelsAndSettings()
    await modelsStore.load().catch(() => undefined)
  } catch (err) {
    reportModelsError(err)
  }
}

/**
 * 加载个人记忆与个人设置（记忆分区）：并行拉 GET /me/memory 与 GET /me/settings
 * （memoryEnabled 开关在此分区）。文本框有未保存改动时不覆盖草稿，
 * 只刷新开关与更新时间；失败走常驻错误条。
 */
async function loadMemory(): Promise<void> {
  memoryLoading.value = true
  try {
    // [memory, settings]：记忆文本与个人设置并行拉取
    const [memory, settings] = await Promise.all([getMyMemory(), getMySettings()])
    mySettings.value = settings
    // 无未保存改动才回填文本框，切语言/重进分区不丢草稿
    if (memoryText.value === memorySavedText.value) {
      memoryText.value = memory.content
      memorySavedText.value = memory.content
    }
    memoryUpdatedAt.value = memory.updatedAt ?? null
    modelsError.value = ''
  } catch (err) {
    reportModelsError(err)
  } finally {
    memoryLoading.value = false
  }
}

/**
 * 保存个人记忆文本框：整段调 PUT /me/memory。记忆开关关闭且内容非空时
 * 本地先提示先开启（与服务端 409 同口径，不发请求）；成功更新快照与更新时间。
 */
async function saveMemory(): Promise<void> {
  if (memorySaving.value) return
  if (mySettings.value?.memoryEnabled === false && memoryText.value.trim()) {
    modelsError.value = t('settings.memory.disabledSaveHint')
    demo.toast(modelsError.value)
    return
  }
  memorySaving.value = true
  try {
    // saved：保存后的记忆文本与更新时间，以服务端返回为准
    const saved = await updateMyMemory(memoryText.value)
    memoryText.value = saved.content
    memorySavedText.value = saved.content
    memoryUpdatedAt.value = saved.updatedAt ?? null
    modelsError.value = ''
    demo.toast(t('settings.memory.saved'))
  } catch (err) {
    reportModelsError(err)
  } finally {
    memorySaving.value = false
  }
}

/** 清空个人记忆：确认后保存空字符串（开关关闭时也允许），成功清空文本框与快照。 */
async function clearMemory(): Promise<void> {
  if (memorySaving.value) return
  if (!(await confirmDialog({ message: t('settings.memory.confirmClear'), danger: true }))) return
  memorySaving.value = true
  try {
    // saved：清空后的记忆（内容为空字符串）
    const saved = await updateMyMemory('')
    memoryText.value = saved.content
    memorySavedText.value = saved.content
    memoryUpdatedAt.value = saved.updatedAt ?? null
    modelsError.value = ''
    demo.toast(t('settings.memory.cleared'))
  } catch (err) {
    reportModelsError(err)
  } finally {
    memorySaving.value = false
  }
}

/**
 * 修改个人设置单字段并提示已保存：默认模型、记忆开关、通知开关共用。
 * 只传要改的字段，成功以服务端返回的完整设置刷新本地状态；
 * 失败常驻服务端 message，本地状态保持原值（开关/下拉自动回弹）。
 * @param patch 要改的字段，见 MySettings。
 * @param toastKey 成功 toast 的语言包键。
 */
async function saveMySettings(patch: MySettings, toastKey: string): Promise<void> {
  try {
    mySettings.value = await updateMySettings(patch)
    modelsError.value = ''
    demo.toast(t(toastKey))
  } catch (err) {
    reportModelsError(err)
  }
}

/**
 * 切换个人记忆开关：调 PUT /me/settings 的 memoryEnabled，
 * 关闭不删已有内容；失败开关回弹并常驻提示。
 */
async function toggleMemoryEnabled(): Promise<void> {
  // on：目标开关状态，当前值的取反；未加载时按契约默认开启处理
  const on = !(mySettings.value?.memoryEnabled ?? true)
  await saveMySettings(
    { memoryEnabled: on },
    on ? 'settings.memory.enabledOn' : 'settings.memory.enabledOff',
  )
}

/**
 * 修改我的默认模型（通用设置个人偏好下拉）：选企业默认传空字符串清除偏好，
 * 选具体模型传其 id；保存成功后触发聊天模型 store 重拉同步选中态，
 * 保存与清除两条路径口径一致（store 内比对偏好变化后按
 * 「个人偏好→企业默认→第一项」重选）。
 * 不用 modelsStore.select 直接切：聊天模型列表可能还没加载，
 * select 会因目标不在列表里被忽略，同步就丢了；load 会先拉列表再按偏好选。
 * @param e 下拉 change 事件，value 为模型 id 或空串（企业默认）。
 */
async function changeDefaultModel(e: Event): Promise<void> {
  // modelId：所选模型标识，空串表示跟随企业默认
  const modelId = (e.target as HTMLSelectElement).value
  await saveMySettings({ defaultModelId: modelId }, 'settings.personal.defaultModelSaved')
  // 保存成功（本地设置已更新为所选值）才同步聊天下拉选中，避免失败时误切；
  // 同步拉取失败不回滚已保存的偏好，下次聊天重拉时 store 仍会按偏好变化重选
  if ((mySettings.value?.defaultModelId ?? '') === modelId) {
    await modelsStore.load().catch(() => undefined)
  }
}

/**
 * 切换通知开关（任务完成/审批结果）：调 PUT /me/settings 对应字段。
 * @param field 要切换的开关字段名。
 */
async function toggleNotify(field: 'notifyTaskDone' | 'notifyApproval'): Promise<void> {
  // on：目标开关状态，当前值的取反；未加载时按契约默认开启处理
  const on = !(mySettings.value?.[field] ?? true)
  await saveMySettings({ [field]: on }, 'settings.personal.saved')
}
</script>

<template>
  <!-- 页面主体：左侧设置导航 + 右侧分区内容，另含修改密码/模型表单/更新提示弹框 -->
  <section class="page">
    <h2>{{ t('settings.title') }}</h2>
    <div class="setWrap">
      <!-- 设置导航：五个分区按钮，选中态与当前 tab 对应，点击切换分区 -->
      <div class="setMenu">
        <button
          v-for="tb in tabs"
          :key="tb.key"
          :class="{ on: tab === tb.key }"
          @click="tab = tb.key"
        >
          {{ tb.label }}
        </button>
      </div>
      <!-- 设置内容区：按当前 tab 只渲染一个分区 -->
      <div class="setBody">
        <!-- 分区：个人信息（头像、登录账号、邮箱、常用设备，及改密/退出/注销入口） -->
        <template v-if="tab === 'profile'">
          <h3>{{ t('settings.profile.title') }}</h3>
          <div class="row">
            <span>{{ t('settings.profile.avatar') }}</span>
            <span style="display: flex; gap: 10px; align-items: center">
              <div
                class="avatar"
                :title="t('settings.profile.changeAvatarTitle')"
                @click="($refs.avatarPicker as HTMLInputElement).click()"
              >
                <img v-if="avatarImg" :src="avatarImg" :alt="t('settings.profile.avatar')">
                <span v-else>{{ auth.user?.name?.[0] ?? '张' }}</span>
              </div>
              <button
                class="ghostBtn"
                :disabled="avatarUploading"
                @click="($refs.avatarPicker as HTMLInputElement).click()"
              >
                {{ t('settings.profile.changeAvatar') }}
              </button>
              <input
                ref="avatarPicker"
                type="file"
                accept="image/*"
                style="display: none"
                @change="pickAvatar"
              >
            </span>
          </div>
          <!-- 真实用户信息来自服务端 /me：姓名可编辑保存（PATCH /me），邮箱、角色按登录账号展示 -->
          <div class="row">
            <span>{{ t('settings.profile.name') }}</span>
            <span style="display: flex; gap: 8px; align-items: center">
              <input v-model="nameInput" style="width: 240px">
              <button class="ghostBtn" :disabled="nameSaving" @click="saveName">
                {{ t('settings.actions.save') }}
              </button>
            </span>
          </div>
          <div class="row">
            <span>{{ t('settings.profile.email') }}</span><b>{{ auth.user?.email }}</b>
          </div>
          <div class="row">
            <span>{{ t('settings.profile.role') }}</span>
            <b>{{ t(auth.isAdmin ? 'shell.roleAdmin' : 'shell.roleEmployee') }}</b>
          </div>
          <!-- 常用设备真实列表（GET /me/devices）：真实机器名、来源端、最近活跃；
               当前设备按原型标注「（本机）」且不可移除，名称与来源端不重复拼接 -->
          <div class="row">
            <span>{{ t('settings.profile.commonDevice') }}</span>
          </div>
          <div v-if="devicesLoading" class="row">
            <span class="muted">{{ t('settings.profile.devicesEmpty') }}</span>
          </div>
          <div v-else-if="!devices.length" class="row">
            <span class="muted">{{ t('settings.profile.devicesEmpty') }}</span>
          </div>
          <div v-for="device in devices" :key="device.id" class="row">
            <span>
              <b>
                {{ device.name || platformLabel(device.platform)
                }}<template v-if="device.current">{{
                  t('settings.profile.deviceThisMachine')
                }}</template>
              </b>
              <span class="muted" style="font-size: 12px">
                <template v-if="showPlatform(device)">
                  {{ platformLabel(device.platform) }} ·
                </template>
                {{ formatActiveAt(device.lastActiveAt) }}
              </span>
            </span>
            <button v-if="!device.current" class="ghostBtn" @click="removeDevice(device)">
              {{ t('settings.profile.deviceRemove') }}
            </button>
          </div>
          <p style="display: flex; gap: 10px">
            <button class="ghostBtn" @click="pwdOpen = true">
              {{ t('settings.profile.changePassword') }}
            </button>
            <button class="ghostBtn" @click="logout">{{ t('common.logout') }}</button>
            <button class="ghostBtn danger" @click="confirmDelete">
              {{ t('settings.profile.deleteAccount') }}
            </button>
          </p>
        </template>
        <!-- 分区：添加模型（真实接口：企业模型只读标注来源，个人模型可编辑/删除；
             企业开关关闭个人模型时隐藏添加入口并说明） -->
        <template v-else-if="tab === 'model'">
          <div style="display: flex; justify-content: space-between; align-items: center">
            <h3 style="margin: 0">{{ t('settings.model.listTitle') }}</h3>
            <button v-if="personalModelsAllowed" class="primary" @click="openModelForm(null)">
              {{ t('settings.model.add') }}
            </button>
          </div>
          <p class="muted" style="font-size: 13px; line-height: 1.6">
            {{ t('settings.model.hint') }}
          </p>
          <!-- 模型/设置域持久错误条：加载/操作失败常驻提示（服务端 message），不靠几秒 toast -->
          <div v-if="modelsError" class="errorBar" role="alert">
            <span>{{ modelsError }}</span>
            <button class="ghostBtn" @click="loadModelsAndSettings">{{ t('common.retry') }}</button>
            <button class="ghostBtn" @click="modelsError = ''">{{ t('common.close') }}</button>
          </div>
          <p v-if="!personalModelsAllowed" class="muted" style="font-size: 13px; line-height: 1.6">
            {{ t('settings.model.personalDisabled') }}
          </p>
          <table style="margin-top: 14px">
            <thead>
              <tr>
                <th>{{ t('settings.model.colModel') }}</th>
                <th>{{ t('settings.model.colSource') }}</th>
                <th>{{ t('settings.model.colApiUrl') }}</th>
                <th>{{ t('settings.model.colDeepThinking') }}</th>
                <th style="text-align: right">{{ t('settings.model.colActions') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="md in modelRows" :key="md.id">
                <td>
                  <b>{{ md.name }}</b>
                  <span v-if="md.isDefault" class="badgeOn" style="margin-left: 6px">
                    {{ t('settings.model.defaultBadge') }}
                  </span>
                  <span v-if="md.companyDesignated" class="badgeOn" style="margin-left: 6px">
                    {{ t('chat.companyDesignatedModel') }}
                  </span>
                  <div class="muted" style="font-size: 12px">{{ md.modelName }}</div>
                </td>
                <!-- 来源列：企业模型灰色徽标明示「企业模型 · 只读」，个人模型普通文案可编辑 -->
                <td class="muted">
                  <span v-if="md.source === 'company'" class="badgeOff">
                    {{ t('settings.model.sourceCompanyReadOnly') }}
                  </span>
                  <template v-else>{{ t('settings.model.sourcePersonal') }}</template>
                </td>
                <!-- 企业模型地址不下发员工端，显示占位；个人模型显示本人地址 -->
                <td class="muted">{{ md.baseUrl || '—' }}</td>
                <td class="muted">
                  {{
                    md.supportsDeepThinking
                      ? t('settings.model.deepSupported')
                      : t('settings.model.deepUnsupported')
                  }}
                </td>
                <td style="text-align: right; white-space: nowrap">
                  <template v-if="md.source === 'personal'">
                    <button class="ghostBtn" @click="openModelForm(md)">
                      {{ t('settings.actions.edit') }}
                    </button>
                    <button class="ghostBtn danger" style="margin-left: 8px" @click="delModel(md)">
                      {{ t('settings.actions.delete') }}
                    </button>
                  </template>
                  <span v-else class="muted">{{ t('settings.model.readOnly') }}</span>
                </td>
              </tr>
              <tr v-if="!modelRows.length">
                <td colspan="5" class="muted">
                  {{
                    modelsLoading
                      ? t('settings.model.loading')
                      : modelsError || t('settings.model.empty')
                  }}
                </td>
              </tr>
            </tbody>
          </table>
        </template>
        <!-- 分区：个人记忆数据管理（真实接口：单文本框整段编辑保存/清空 + 记忆开关） -->
        <template v-else-if="tab === 'memory'">
          <h3>{{ t('settings.memory.title') }}</h3>
          <p class="muted">{{ t('settings.memory.desc') }}</p>
          <!-- 记忆分区持久错误条：与模型分区共用 modelsError -->
          <div v-if="modelsError" class="errorBar" role="alert">
            <span>{{ modelsError }}</span>
            <button class="ghostBtn" @click="loadMemory">{{ t('common.retry') }}</button>
            <button class="ghostBtn" @click="modelsError = ''">{{ t('common.close') }}</button>
          </div>
          <!-- 记忆开关行：关闭后 AI 不再读写记忆，保存非空被拦截、清空仍可 -->
          <div class="row">
            <span>
              {{ t('settings.memory.enabled') }}<br>
              <span class="muted" style="font-size: 12px">{{
                t('settings.memory.enabledDesc')
              }}</span>
            </span>
            <CapSwitch
              :on="mySettings?.memoryEnabled ?? true"
              :label="t('settings.memory.enabled')"
              @toggle="toggleMemoryEnabled"
            />
          </div>
          <p v-if="memoryLoading" class="muted">{{ t('settings.memory.loading') }}</p>
          <textarea v-model="memoryText" class="memText" maxlength="10000" />
          <p class="muted" style="font-size: 12px">
            {{ t('settings.memory.charCount', { count: memoryText.length }) }}
            <template v-if="memoryUpdatedAt">
              · {{ t('settings.memory.updatedAt', { time: formatActiveAt(memoryUpdatedAt) }) }}
            </template>
          </p>
          <p style="display: flex; gap: 10px; flex-wrap: wrap">
            <button class="primary" :disabled="memorySaving" @click="saveMemory">
              {{ memorySaving ? t('settings.memory.saving') : t('settings.actions.save') }}
            </button>
            <button
              class="ghostBtn"
              @click="
                demo.toast(t('settings.memory.previewToast', { text: memoryText.slice(0, 40) }))
              "
            >
              {{ t('settings.memory.preview') }}
            </button>
            <button class="ghostBtn danger" :disabled="memorySaving" @click="clearMemory">
              {{ t('settings.memory.clear') }}
            </button>
          </p>
        </template>
        <!-- 分区：本地能力授权（说明文案、三档默认模式、模式提示、逐项授权开关列表） -->
        <template v-else-if="tab === 'capability'">
          <h3>{{ t('settings.capability.title') }}</h3>
          <p class="muted" style="font-size: 13px; line-height: 1.6">
            {{ t('settings.capability.intro') }}
          </p>
          <div style="padding: 14px 0; border-bottom: 1px solid #f0f0f0">
            <div style="margin-bottom: 10px">{{ t('settings.capability.defaultMode') }}</div>
            <!-- 三档默认授权模式：左侧权限说明、右侧对应模式按钮（名称/说明按模式 key 取词），当前模式高亮 -->
            <div class="modeRows">
              <div v-for="m in AUTH_MODES" :key="m.key" class="modeRow">
                <span class="modeDesc">{{ t(`settings.authMode.${m.key}.desc`) }}</span>
                <button
                  class="ghostBtn modeBtn"
                  :class="{ on: capMode === m.key }"
                  @click="setMode(m.key)"
                >
                  {{ t(`settings.authMode.${m.key}.name`) }}
                </button>
              </div>
            </div>
          </div>
          <p class="muted" style="font-size: 12px">{{ capModeTip }}</p>
          <!-- 授权开关列表：逐项展示能力名称、说明（按能力 id 取词）与胶囊开关，切换走 toggleCap -->
          <div v-for="meta in CAPABILITY_META" :key="meta.id" class="capRow">
            <span>
              <span class="capName">{{ t(`settings.caps.${meta.id}.name`) }}</span>
              <div class="capDesc">{{ t(`settings.caps.${meta.id}.desc`) }}</div>
            </span>
            <CapSwitch
              :on="caps?.[meta.id] ?? false"
              :label="t(`settings.caps.${meta.id}.name`)"
              @toggle="toggleCap(meta)"
            />
          </div>
        </template>
        <!-- 分区：通用设置（语言、工作目录、全局快捷键、服务端地址、客户端更新、诊断与日志） -->
        <template v-else>
          <h3>{{ t('settings.general.title') }}</h3>
          <!-- 个人偏好（服务端个人设置）：默认模型选择与通知开关，改动即调 PUT /me/settings -->
          <h3 style="margin: 22px 0 4px">{{ t('settings.personal.title') }}</h3>
          <div v-if="modelsError" class="errorBar" role="alert">
            <span>{{ modelsError }}</span>
            <button class="ghostBtn" @click="loadModelsAndSettings">{{ t('common.retry') }}</button>
            <button class="ghostBtn" @click="modelsError = ''">{{ t('common.close') }}</button>
          </div>
          <div class="row">
            <span>
              {{ t('settings.personal.defaultModel') }}<br>
              <span class="muted" style="font-size: 12px">
                {{ t('settings.personal.defaultModelDesc') }}
              </span>
            </span>
            <select :value="mySettings?.defaultModelId ?? ''" @change="changeDefaultModel">
              <option value="">{{ t('settings.personal.followCompanyDefault') }}</option>
              <!-- 偏好模型已被停用/删除时明示失效，不假装跟随企业默认 -->
              <option
                v-if="
                  mySettings?.defaultModelId &&
                    !modelRows.some((md) => md.id === mySettings?.defaultModelId)
                "
                :value="mySettings.defaultModelId"
              >
                {{ t('settings.personal.defaultModelStale') }}
              </option>
              <!-- 选项以模型名为主、服务名称辅助标注，与聊天输入框下拉同口径 -->
              <option v-for="md in modelRows" :key="md.id" :value="md.id">
                {{ md.modelName }}（{{ md.name
                }}<template v-if="md.source === 'personal'">
                  · {{ t('settings.model.sourcePersonal') }}</template>）
              </option>
            </select>
          </div>
          <div class="row">
            <span>
              {{ t('settings.personal.notifyTaskDone') }}<br>
              <span class="muted" style="font-size: 12px">
                {{ t('settings.personal.notifyTaskDoneDesc') }}
              </span>
            </span>
            <CapSwitch
              :on="mySettings?.notifyTaskDone ?? true"
              :label="t('settings.personal.notifyTaskDone')"
              @toggle="toggleNotify('notifyTaskDone')"
            />
          </div>
          <div class="row">
            <span>
              {{ t('settings.personal.notifyApproval') }}<br>
              <span class="muted" style="font-size: 12px">
                {{ t('settings.personal.notifyApprovalDesc') }}
              </span>
            </span>
            <CapSwitch
              :on="mySettings?.notifyApproval ?? true"
              :label="t('settings.personal.notifyApproval')"
              @toggle="toggleNotify('notifyApproval')"
            />
          </div>
          <div class="row">
            <span>{{ t('settings.general.language') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.languageDesc') }}</span></span>
            <select v-model="localePref" @change="changeLocale">
              <option value="system">{{ t('settings.general.followSystem') }}</option>
              <option value="zh-CN">{{ t('settings.general.languageZh') }}</option>
              <option value="en-US">{{ t('settings.general.languageEn') }}</option>
            </select>
          </div>
          <div class="row">
            <span>{{ t('settings.general.workDir') }}</span>
            <span style="display: flex; gap: 8px; align-items: center">
              <input
                :value="store.settings?.workDir ?? ''"
                readonly
                style="background: #f9fafb; color: #374151"
              >
              <button
                class="ghostBtn"
                @click="
                  desktop.platform === 'web'
                    ? ($refs.dirPicker as HTMLInputElement).click()
                    : pickDir($event)
                "
              >
                {{ t('settings.general.chooseFolder') }}
              </button>
              <input
                ref="dirPicker"
                type="file"
                webkitdirectory
                style="display: none"
                @change="pickDir"
              >
            </span>
          </div>
          <div class="row">
            <span>{{ t('settings.general.shortcut') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.shortcutDesc') }}</span></span>
            <span style="display: flex; gap: 8px; align-items: center">
              <input
                :value="store.settings?.shortcut ?? 'Ctrl+Alt+S'"
                readonly
                style="
                  background: #f9fafb;
                  color: #374151;
                  width: 140px;
                  min-width: 140px;
                  text-align: center;
                "
              >
              <button class="ghostBtn" @click="recordShortcut">
                {{
                  recordingShortcut ? t('settings.general.pressKeys') : t('settings.general.modify')
                }}
              </button>
            </span>
          </div>
          <div class="row">
            <span>{{ t('settings.general.serverAddr') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.serverAddrDesc') }}</span></span>
            <span style="display: flex; gap: 8px; align-items: center">
              <input v-model="serverAddr" style="width: 240px">
              <button class="ghostBtn" @click="saveServerAddr">
                {{ t('settings.actions.save') }}
              </button>
            </span>
          </div>
          <h3 style="margin: 22px 0 4px">{{ t('settings.general.clientUpdate') }}</h3>
          <div class="row">
            <span>{{ t('settings.general.currentVersion') }}</span><b>v{{ store.appVersion || '0.1.0' }}</b>
          </div>
          <div class="row">
            <span>{{ t('settings.general.updateChannel') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.updateChannelDesc') }}</span></span>
            <select :value="store.settings?.updateChannel ?? 'intranet'" @change="changeChannel">
              <option v-for="c in UPDATE_CHANNELS" :key="c.key" :value="c.key">
                {{ t(`settings.updateChannel.${c.key}`) }}
              </option>
            </select>
          </div>
          <div class="row">
            <span>{{ t('settings.general.checkUpdate') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.checkUpdateDesc') }}</span></span>
            <button class="ghostBtn" @click="checkUpdateNow">
              {{ t('settings.general.checkUpdate') }}
            </button>
          </div>
          <h3 style="margin: 22px 0 4px">{{ t('settings.general.diagnostics') }}</h3>
          <div class="row">
            <span>{{ t('settings.general.sendDiagnostic') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.sendDiagnosticDesc') }}</span></span>
            <button class="ghostBtn" @click="sendDiagnostic">
              {{ t('settings.general.sendDiagnostic') }}
            </button>
          </div>
          <div class="row">
            <span>{{ t('settings.general.autoReport') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.autoReportDesc') }}</span></span>
            <CapSwitch
              :on="store.settings?.autoReport ?? false"
              :label="t('settings.general.autoReportLabel')"
              @toggle="toggleAutoReport"
            />
          </div>
          <div class="row">
            <span>{{ t('settings.general.localLogs') }}<br><span
              class="muted"
              style="font-size: 12px"
            >{{ t('settings.general.localLogsDesc') }}</span></span>
            <button class="ghostBtn" @click="exportLogs">
              {{ t('settings.general.exportLogs') }}
            </button>
          </div>
        </template>
      </div>
    </div>
    <!-- 新版本提示弹框：检查更新发现新版时出现 -->
    <UpdatePrompt
      v-if="updatePrompt"
      :version="updatePrompt.version"
      :notes="updatePrompt.notes"
      @close="updatePrompt = null"
    />
    <!-- 修改密码弹框：当前密码、新密码、确认新密码 -->
    <Modal v-if="pwdOpen" :title="t('settings.password.title')" @close="pwdOpen = false">
      <label class="flab">{{ t('settings.password.current') }}</label><input
        v-model="pwdOld"
        type="password"
      >
      <label class="flab">{{ t('settings.password.newWithHint') }}</label><input
        v-model="pwdNew"
        type="password"
      >
      <label class="flab">{{ t('settings.password.confirm') }}</label><input
        v-model="pwdNew2"
        type="password"
      >
      <div class="modalBtns">
        <button class="primary" :disabled="pwdSaving" @click="savePwd">
          {{ pwdSaving ? t('settings.password.changing') : t('settings.password.submit') }}
        </button>
        <button class="ghostBtn" @click="pwdOpen = false">
          {{ t('settings.actions.cancel') }}
        </button>
      </div>
    </Modal>
    <!-- 注销确认弹框：写明停用保留数据，输当前密码确认，唯一管理员服务端拒绝 -->
    <Modal
      v-if="deleteOpen"
      :title="t('settings.profile.deleteAccount')"
      @close="deleteOpen = false"
    >
      <p class="muted" style="line-height: 1.7">{{ t('settings.profile.confirmDelete') }}</p>
      <label class="flab">{{ t('settings.profile.deletePasswordLabel') }}</label>
      <input v-model="deletePwd" type="password">
      <div class="modalBtns">
        <button class="primary" :disabled="deleting" @click="submitDelete">
          {{ t('settings.profile.deleteSubmit') }}
        </button>
        <button class="ghostBtn" @click="deleteOpen = false">
          {{ t('settings.actions.cancel') }}
        </button>
      </div>
    </Modal>
    <!-- 添加/编辑个人模型弹框：共用 ModelFormModal（无协议选择，Key 留空不改，含真实测试连通） -->
    <ModelFormModal
      v-if="modelOpen"
      :title="editingModel ? t('settings.model.edit') : t('settings.model.add')"
      :initial="editingModel"
      label-prefix="settings.model"
      :test-fn="testPersonalModel"
      :saving="modelSaving"
      :save-error="modelSaveError"
      @close="modelOpen = false"
      @submit="saveModel"
    />
  </section>
</template>

<style scoped lang="scss">
section.page {
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.setWrap {
  display: flex;
  gap: 20px;
  align-items: stretch;
  flex: 1;
  min-height: 0;
}
.setMenu {
  width: 190px;
  flex: none;
  button {
    display: block;
    width: 100%;
    text-align: left;
    border: 0;
    background: transparent;
    padding: 9px 12px;
    border-radius: 9px;
    font-size: 14px;
    height: auto;
    justify-content: flex-start;
    &:hover {
      background: var(--sw-sidebar-hover);
    }
    &.on {
      background: var(--sw-selected);
      color: var(--sw-text-strong);
      font-weight: 700;
    }
  }
}
.setBody {
  flex: 1;
  overflow-y: auto;
  scrollbar-width: none;
  &::-webkit-scrollbar {
    display: none;
  }
  background: #fff;
  border-radius: 14px;
  padding: 24px;
  max-width: 720px;
  border: 1px solid #eef0f3;
  box-shadow: 0 2px 12px #1f29370a;
  min-width: 0;
  .row {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 14px 0;
    border-bottom: 1px solid #f0f0f0;
    gap: 16px;
    // 窄窗口或英文长说明时控件折到下一行，不挤压左侧文字
    flex-wrap: wrap;
    // 左侧名称+说明（span）可收缩折行，右侧控件保持同行右对齐
    > span:first-child {
      flex: 1 1 240px;
      min-width: 0;
    }
  }
  input,
  select {
    min-width: 240px;
    max-width: 100%;
  }
  // 下拉框加宽：英文选项（如 Enterprise intranet update source）240px 显示不全会被截断
  select {
    width: 300px;
  }
  .row button {
    white-space: nowrap;
    flex: none;
  }
  select {
    padding-right: 34px;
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
    cursor: pointer;
    overflow: hidden;
    img {
      width: 100%;
      height: 100%;
      object-fit: cover;
    }
  }
  table td {
    word-break: break-all;
  }
  // 模型表：来源/深度思考列定宽、操作列定宽，API 地址列自适应断行
  table th:nth-child(2) {
    width: 92px;
  }
  table th:nth-child(4) {
    width: 84px;
  }
  table th:nth-child(5) {
    width: 176px;
  }
  .memText {
    width: 100%;
    height: 220px;
    padding: 12px;
    border: 1px solid #d1d5db;
    border-radius: 10px;
    line-height: 1.7;
  }
}
.modalBtns {
  display: flex;
  gap: 10px;
  justify-content: center;
  margin-top: 20px;
}
// 持久错误条：浅红底红字，按钮复用既有 ghostBtn，靠右排列（与管理页 errorBar 同口径）
.errorBar {
  display: flex;
  align-items: center;
  gap: 10px;
  background: #fef2f2;
  border: 1px solid #fecaca;
  color: #b91c1c;
  border-radius: 10px;
  padding: 10px 14px;
  margin: 14px 0;
  font-size: 13px;
  flex-wrap: wrap;
  span {
    flex: 1;
    min-width: 200px;
  }
}
.modeRows {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.modeRow {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  .modeDesc {
    font-size: 13px;
    color: #374151;
    line-height: 1.5;
  }
  .modeBtn {
    min-width: 110px;
    flex: none;
    white-space: nowrap;
    &.on {
      background: var(--sw-selected);
      font-weight: 700;
      border-color: #d6d3cd;
    }
  }
}
.capRow {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 16px;
  padding: 12px 0;
  border-bottom: 1px solid #f0f0f0;
  .capName {
    font-weight: 600;
    font-size: 14px;
  }
  .capDesc {
    color: var(--sw-muted);
    font-size: 12px;
    margin-top: 3px;
    line-height: 1.5;
  }
}
</style>
