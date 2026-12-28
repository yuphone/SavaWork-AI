/**
 * 桌面能力层：渲染进程访问本地能力（窗口、剪贴板、设置、更新等）的统一入口。
 * Electron 内走 preload 暴露的窄 API（window.savawork，主进程按授权清单拦截）；
 * 浏览器预览无 preload 时用 localStorage 模拟同一契约（fallback），
 * 使界面行为一致、不崩，方便脱离 Electron 调试界面。
 * 页面只依赖导出的 desktop，不判断自己跑在哪种环境。
 */
import { applyAuthMode } from '@shared/capabilities'
import { i18n } from '@/i18n'
import type { DesktopApi, SettingsSnapshot } from '@shared/ipc'
import { mergeSettings, type AppSettings } from '@shared/settings'

/** 浏览器预览时设置存 localStorage 的键名；与 Electron 主进程的设置文件互不影响。 */
const WEB_SETTINGS_KEY = 'savawork.web-settings'

/**
 * 读取浏览器预览的本地设置：解析 localStorage 中的 JSON 并与默认值合并，
 * 缺失或非法字段由 mergeSettings 回落默认，保证拿到的永远是完整设置。
 * @returns 补齐默认值后的完整设置。
 */
function webLoad(): AppSettings {
  try {
    return mergeSettings(JSON.parse(localStorage.getItem(WEB_SETTINGS_KEY) ?? 'null'))
  } catch {
    // 存量数据损坏（非 JSON）时不抛错，直接用全默认设置让界面能打开
    return mergeSettings(undefined)
  }
}
/**
 * 保存浏览器预览的本地设置并组装成与 Electron 版一致的设置快照返回。
 * @param s 要保存的完整设置。
 * @returns 设置快照：版本号为占位值，shortcutRegistered 恒为 false
 *          （浏览器里没有全局快捷键注册这回事，如实上报未注册）。
 */
function webSave(s: AppSettings): SettingsSnapshot {
  localStorage.setItem(WEB_SETTINGS_KEY, JSON.stringify(s))
  return { settings: s, appVersion: '0.1.0', shortcutRegistered: false }
}

/**
 * 浏览器预览的兜底实现：逐项对齐 DesktopApi 契约。
 * 原则是「能模拟的真模拟、不能的如实返回失败」：设置与授权开关用 localStorage
 * 真存真读，剪贴板/外链/导出借浏览器能力实现且同样受授权开关约束；
 * 窗口控制、通知、角标、令牌保管等浏览器做不到的则空操作或返回失败，
 * 绝不假装成功，避免界面状态与真实情况脱节。
 */
const fallback: DesktopApi = {
  /** 运行平台标识：浏览器预览固定为 web，界面据此隐藏桌面专属控件（如自绘窗控按钮）。 */
  platform: 'web',
  /** 最小化窗口：浏览器无此能力，空操作（页面按钮在 web 下本应隐藏）。 */
  windowMinimize: async () => undefined,
  /** 最大化/还原窗口：同上，空操作。 */
  windowToggleMaximize: async () => undefined,
  /** 关闭窗口：同上，空操作，不尝试关浏览器标签页。 */
  windowClose: async () => undefined,
  /** 选择工作区文件夹：浏览器拿不到本地路径，返回 null 表示未选择。 */
  pickWorkspace: async () => null,
  /** 选择文件：同上返回空数组，表示未选任何文件。 */
  pickFiles: async () => [],
  /** 列工作区：浏览器无本地文件系统，如实返回失败不冒充空目录。 */
  listWorkspace: async () => ({ ok: false, entries: [], truncated: false, error: 'web preview has no workspace' }),
  /** 读工作区文件：同上如实失败。 */
  readWorkspaceFile: async () => ({ ok: false, error: 'web preview has no workspace' }),
  /** 写工作区文件：同上如实失败，绝不假装写入。 */
  writeWorkspaceFile: async (relativePath) => ({ ok: false, path: relativePath, error: 'web preview has no workspace' }),
  /** 运行本地命令：浏览器做不到且绝不模拟执行，如实返回未批准。 */
  runCommand: async () => ({ ok: false, approved: false, exitCode: null, stdout: '', stderr: '', truncated: false, timedOut: false, error: 'web preview cannot run commands' }),
  /** 访问本地网络：浏览器预览不发内网请求，如实失败。 */
  localNetworkRequest: async () => ({ ok: false, truncated: false, error: 'web preview cannot access local network' }),
  /** 系统通知：浏览器预览不弹，空操作，避免打扰调试。 */
  showNotification: async () => undefined,
  /** 任务栏/托盘角标：浏览器无此概念，空操作。 */
  setBadge: async () => undefined,
  /**
   * 打开外部链接：先查 open-external 授权，未授权返回 false 不打开；
   * 已授权用新标签页打开，返回 true。
   */
  openExternal: async (url) => {
    if (!webLoad().capabilities['open-external']) return false
    window.open(url, '_blank')
    return true
  },
  /**
   * 写入剪贴板：先查 clipboard-write 授权，未授权返回 false；
   * 已授权借浏览器剪贴板 API 写入，返回 true。
   */
  clipboardWrite: async (text) => {
    if (!webLoad().capabilities['clipboard-write']) return false
    await navigator.clipboard.writeText(text)
    return true
  },
  /**
   * 读取剪贴板：先查 clipboard-read 授权（默认关闭），未授权返回 null；
   * 已授权返回剪贴板文本（浏览器仍可能因权限弹窗拒绝，由调用方处理异常）。
   */
  clipboardRead: async () => {
    if (!webLoad().capabilities['clipboard-read']) return null
    return navigator.clipboard.readText()
  },
  /**
   * 导出文本文件：先查 download-export 授权，未授权返回 false；
   * 已授权把内容做成 Blob，借临时 <a download> 触发浏览器下载，返回 true。
   */
  exportText: async (filename, content) => {
    if (!webLoad().capabilities['download-export']) return false
    // a：临时下载链接元素，用完即弃，不挂到页面上
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([content], { type: 'text/plain;charset=utf-8' }))
    a.download = filename
    a.click()
    // 释放 Blob URL，避免每次导出都泄漏一份内存引用
    URL.revokeObjectURL(a.href)
    return true
  },
  /** 检查更新：浏览器预览无更新源，如实返回 unconfigured，界面据此不提示更新。 */
  checkUpdate: async () => ({ status: 'unconfigured', currentVersion: '0.1.0' }),
  /** 下载并安装更新：浏览器做不到，返回 false 表示未执行。 */
  downloadUpdate: async () => false,
  /** 订阅更新下载进度：浏览器预览永不下载，回调永不触发，取消订阅为空操作。 */
  onUpdateProgress: () => () => undefined,
  /** 本机设备名：浏览器拿不到主机名，如实返回 null，登录回退固定文案。 */
  getDeviceName: async () => null,
  /** 保存 refresh 令牌：浏览器预览无主进程加密保管，空操作，绝不把令牌存进 localStorage。 */
  setRefreshToken: async () => undefined,
  /** 清除 refresh 令牌：同上，本地本就没存，空操作。 */
  clearRefreshToken: async () => undefined,
  /**
   * 刷新会话：浏览器预览不保管 refresh 令牌，无法静默恢复登录态，
   * 如实返回 null 走重新登录（差距：浏览器预览每次刷新页面都要重新登录）。
   */
  refreshSession: async () => null,
  /**
   * 退出登录：浏览器预览没保管 refresh 令牌，无法带它调服务端吊销，
   * 空操作，渲染层清内存令牌与登录态即可（服务端令牌靠过期失效）。
   */
  logoutSession: async () => undefined,
  /** 读取设置快照：设置来自 localStorage，版本号占位，快捷键如实报未注册。 */
  getSettings: async () => ({
    settings: webLoad(),
    appVersion: '0.1.0',
    shortcutRegistered: false,
  }),
  /**
   * 更新部分设置（不含授权开关）：在现有设置上叠加 patch 后合并校验并保存，
   * 返回最新快照；非法字段由 mergeSettings 回落默认。
   */
  updateSettings: async (patch) => webSave(mergeSettings({ ...webLoad(), ...patch })),
  /**
   * 逐项开关一项本地能力：只改目标项、其余授权原样保留，保存后返回最新快照；
   * 改完可能偏离三档预设，界面据此显示为自定义授权。
   */
  setCapability: async (id, enabled) => {
    // s：改动前的当前设置，作为其余字段与授权的保留基底
    const s = webLoad()
    return webSave({ ...s, capabilities: { ...s.capabilities, [id]: enabled } })
  },
  /**
   * 切换三档授权模式（只读/默认/完全访问）：由 applyAuthMode 按预设联动相关开关，
   * 与模式无关的开关（如麦克风）保持用户原有选择，保存后返回最新快照。
   */
  setAuthMode: async (mode) => {
    // s：切换前的当前设置，applyAuthMode 只调整模式涉及的开关
    const s = webLoad()
    return webSave({ ...s, capabilities: applyAuthMode(s.capabilities, mode) })
  },
  /** 发送诊断报告：浏览器预览无接收端，如实返回未发送及原因，不假装上报成功。 */
  sendDiagnosticReport: async () => ({
    sent: false,
    // 失败原因会展示给用户，按当前界面语言取词
    reason: i18n.global.t('demo.webNoDiagReceiver'),
  }),
  /** 导出本地日志：浏览器预览无日志文件，返回 false 表示未导出。 */
  exportLogs: async () => false,
}

/**
 * 对外统一的桌面能力对象：Electron 内为 preload 注入的真实实现，
 * 浏览器预览为上面的 fallback；模块加载时一次性选定，运行中不切换。
 */
export const desktop: DesktopApi = window.savawork ?? fallback
