<script setup lang="ts">
// 文件职责：「设置」页面，左侧导航切换五个分区：个人信息、添加模型、个人记忆数据管理、本地能力授权、通用设置。
// 真实设置（本地能力开关、工作目录、快捷键、服务端地址、更新通道、自动上报、界面语言）经 settings store 走 IPC 落到主进程；
// 个人信息走服务端账号域真实接口（改姓名、头像、改密码、常用设备、注销，经 auth store）；
// 模型列表、个人记忆目前仍是演示数据（demo store），只做界面交互演示。
// 当前分区由路由 query.tab 决定，便于从其它页面直达指定分区（如直达本地能力授权）。
// 界面文案全部经 vue-i18n 的 t() 取自语言包 settings.*（见 i18n/messages/settings.ts），
// 共享层只提供能力/模式/通道的键，名称与说明按 id 在语言包取词，切换语言即时生效；
// 演示数据内容（演示模型名、记忆文本、协议存储枚举值等）不翻译。
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useI18n } from 'vue-i18n'
import { AUTH_MODES, CAPABILITY_META, authModeOf, type CapabilityMeta } from '@shared/capabilities'
import { UPDATE_CHANNELS, type UpdateChannel } from '@shared/settings'
import CapSwitch from '@/components/CapSwitch.vue'
import Modal from '@/components/Modal.vue'
import { confirmDialog } from '@/components/confirm'
import UpdatePrompt from '@/components/UpdatePrompt.vue'
import { useAuthStore } from '@/features/auth/store'
import { LOCALE_STORAGE_KEY } from '@/i18n'
import { resolveLocale, type LocalePreference } from '@/i18n/locale'
import { desktop } from '@/lib/desktop'
import { ApiError, resolveAvatarUrl } from '@/lib/api/client'
import type { Device } from '@/lib/api/types'
import { useDemoStore } from '@/lib/demo/store'
import { useSettingsStore } from './store'

// 当前路由：读 query.tab 决定默认打开哪个设置分区。
const route = useRoute()
// 路由实例：切换分区时 replace 更新 query.tab；退出登录时跳回登录页。
const router = useRouter()
// 登录态 store：提供当前用户信息（姓名、邮箱）与退出登录动作。
const auth = useAuthStore()
// 演示数据 store：模型列表、个人记忆文本与全局 toast 提示。
const demo = useDemoStore()
// 设置 store：主进程设置的本地快照与全部变更入口（见同目录 store.ts）。
const store = useSettingsStore()
// 国际化取词函数与当前实际语言：t 按当前语言从语言包取文案（模板与 toast/确认框共用），
// locale 改值即全界面即时切换语言。
const { t, locale } = useI18n()
// 页面挂载后加载主进程设置快照；store 内部去重，重复进入页面不会重复发 IPC。
onMounted(() => {
  void store.load()
  if (tab.value === 'profile') void loadProfile()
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
  },
)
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
  if (!(await confirmDialog({ message: t('settings.profile.deviceConfirmRemove'), danger: true }))) return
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
// 添加/编辑模型弹框是否打开。
const modelOpen = ref(false)
// 正在编辑的模型在 demo.models 中的下标；-1 表示新增模式，弹框标题与保存逻辑据此区分。
const editIdx = ref(-1)
// 模型表单：服务名称，必填且不可与其它模型重名，保存后出现在聊天模型下拉框。
const mName = ref('')
// 模型表单：API 地址；留空保存时记为「—」表示未配置地址。
const mUrl = ref('')
// 模型表单：接口协议的存储枚举值（演示数据值，不随界面语言变化，展示时经 protoLabel 映射取词），默认 OpenAI 协议。
const mProto = ref('OpenAI 协议')
// 模型表单：API Key（密码框）；编辑时留空表示不修改已保存的 Key，填写则更换。演示版不落盘。
const mKey = ref('')

// 接口协议存储枚举值 → 当前语言展示文案的映射：只改展示、不改数据值，未知枚举原样显示。
// 参数 proto：模型记录里的协议存储值。返回展示文案。
function protoLabel(proto: string): string {
  if (proto === 'OpenAI 协议') return t('settings.model.protoOpenAI')
  if (proto === 'Anthropic 协议') return t('settings.model.protoAnthropic')
  if (proto === '私有化部署') return t('settings.model.protoPrivate')
  return proto
}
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
  if (!on && meta.hasRisk && !(await confirmDialog({ message: t(`settings.caps.${meta.id}.risk`) }))) return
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
// 打开模型表单：i>=0 为编辑第 i 个模型并回填其值，i=-1 为新增并清空表单。
// 回填时做演示数据归一化：私有化部署按 OpenAI 协议编辑，地址占位符（—/公司服务器）还原为空输入。无返回值。
function openModelForm(i: number): void {
  editIdx.value = i
  // 表单数据来源：编辑时取现有模型，新增时取空模板（协议为存储枚举值）。
  const md = i >= 0 ? demo.models[i]! : { name: '', proto: 'OpenAI 协议', url: '' }
  mName.value = md.name
  mProto.value = md.proto === '私有化部署' ? 'OpenAI 协议' : md.proto
  mUrl.value = md.url === '—' || md.url === '公司服务器' ? '' : md.url
  mKey.value = ''
  modelOpen.value = true
}
// 保存模型表单：名称必填且不可与其它模型重名；编辑时原地更新并同步聊天当前模型名，新增时追加进列表。
// 无参数（读表单字段）；无返回值。
function saveModel(): void {
  // 去首尾空格后的服务名称，作为实际保存与查重的值。
  const n = mName.value.trim()
  if (!n) return demo.toast(t('settings.model.enterName'))
  if (demo.models.some((x, i) => x.name === n && i !== editIdx.value))
    return demo.toast(t('settings.model.duplicateName'))
  // 组装好的模型记录：名称、协议（存储枚举值）、地址（地址留空记为 —）。
  const data = { name: n, proto: mProto.value, url: mUrl.value.trim() || '—' }
  if (editIdx.value >= 0) {
    // 编辑前的模型名：若聊天正用着这个模型，改名后需同步更新当前模型指向。
    const old = demo.models[editIdx.value]!.name
    demo.models[editIdx.value] = data
    if (demo.currentModel === old) demo.currentModel = n
    demo.toast(t(mKey.value ? 'settings.model.updatedWithKey' : 'settings.model.updated'))
  } else {
    demo.models.push(data)
    demo.toast(t('settings.model.saved'))
  }
  modelOpen.value = false
}
// 删除第 i 个模型：先弹应用内确认框；若删的正是聊天当前模型，自动切到列表第一个（无剩余则置空）。
// 参数 i：模型下标。返回 Promise，确认框等待期间挂起。
async function delModel(i: number): Promise<void> {
  // 待删除的模型名，用于确认文案、当前模型比对与 toast。
  const n = demo.models[i]!.name
  if (!(await confirmDialog({ message: t('settings.model.confirmDelete', { name: n }), danger: true }))) return
  demo.models.splice(i, 1)
  if (demo.currentModel === n) demo.currentModel = demo.models[0]?.name ?? ''
  demo.toast(t('settings.model.deleted', { name: n }))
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
        <!-- 分区：添加模型（模型列表表格 + 添加入口，编辑/删除逐行操作；协议列展示文案经 protoLabel 映射） -->
        <template v-else-if="tab === 'model'">
          <div style="display: flex; justify-content: space-between; align-items: center">
            <h3 style="margin: 0">{{ t('settings.model.listTitle') }}</h3>
            <button class="primary" @click="openModelForm(-1)">
              {{ t('settings.model.add') }}
            </button>
          </div>
          <table style="margin-top: 14px">
            <thead>
              <tr>
                <th>{{ t('settings.model.colModel') }}</th>
                <th>{{ t('settings.model.colProtocol') }}</th>
                <th>{{ t('settings.model.colApiUrl') }}</th>
                <th style="text-align: right">{{ t('settings.model.colActions') }}</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(md, i) in demo.models" :key="md.name">
                <td>
                  <b>{{ md.name }}</b>
                </td>
                <td class="muted">{{ protoLabel(md.proto) }}</td>
                <td class="muted">{{ md.url }}</td>
                <td style="text-align: right; white-space: nowrap">
                  <button @click="openModelForm(i)">{{ t('settings.actions.edit') }}</button>
                  <button style="margin-left: 8px" @click="delModel(i)">
                    {{ t('settings.actions.delete') }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </template>
        <!-- 分区：个人记忆数据管理（可直接编辑的记忆文本框，保存/预览） -->
        <template v-else-if="tab === 'memory'">
          <h3>{{ t('settings.memory.title') }}</h3>
          <p class="muted">{{ t('settings.memory.desc') }}</p>
          <textarea v-model="demo.memoryText" class="memText" />
          <p style="display: flex; gap: 10px">
            <button class="primary" @click="demo.toast(t('settings.memory.saved'))">
              {{ t('settings.actions.save') }}
            </button>
            <button
              class="ghostBtn"
              @click="
                demo.toast(
                  t('settings.memory.previewToast', { text: demo.memoryText.slice(0, 40) }),
                )
              "
            >
              {{ t('settings.memory.preview') }}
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
    <!-- 添加/编辑模型弹框：服务名称、API 地址、接口协议、API Key，含连通测试；
         协议下拉的 value 为存储枚举值、显示文案经 protoLabel 映射 -->
    <Modal
      v-if="modelOpen"
      :title="editIdx >= 0 ? t('settings.model.edit') : t('settings.model.add')"
      @close="modelOpen = false"
    >
      <label class="flab">{{ t('settings.model.formName') }}</label>
      <input v-model="mName" :placeholder="t('settings.model.formNamePlaceholder')">
      <label class="flab">{{ t('settings.model.formApiUrl') }}</label>
      <input v-model="mUrl" placeholder="https://…">
      <label class="flab">{{ t('settings.model.formProtocol') }}</label>
      <select v-model="mProto">
        <option value="OpenAI 协议">{{ protoLabel('OpenAI 协议') }}</option>
        <option value="Anthropic 协议">{{ protoLabel('Anthropic 协议') }}</option>
      </select>
      <label class="flab">{{ t('settings.model.formApiKey') }}</label>
      <input
        v-model="mKey"
        type="password"
        :placeholder="editIdx >= 0 ? t('settings.model.apiKeyPlaceholderEdit') : '••••••••'"
      >
      <div class="modalBtns">
        <button @click="demo.toast(t('settings.model.testOk'))">
          {{ t('settings.model.testConnection') }}
        </button>
        <button class="primary" @click="saveModel">{{ t('settings.actions.save') }}</button>
        <button @click="modelOpen = false">{{ t('settings.actions.cancel') }}</button>
      </div>
    </Modal>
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
  // 模型表：API URL 列加宽、操作列定宽，避免网址在域名中间断行（如 .co/m）
  table th:nth-child(3) {
    width: 36%;
  }
  table th:nth-child(4) {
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
