/**
 * 本地设置与更新提醒规则（主进程 / 渲染进程共享的纯逻辑，可单测）：
 * 设置结构与默认值、落盘内容的合并校验、更新通道与启动提醒规则。
 * 本文件不做文件 IO，读写 settings.json 在主进程 store.ts。
 */
import { mergeCapabilities, type CapabilityMap } from './capabilities'

/** 客户端更新通道：企业内网更新源 / 服务方公网通道 / 关闭自动更新（手动升级） */
export type UpdateChannel = 'intranet' | 'public' | 'off'

/** 更新通道选项清单（仅键，显示名在语言包 settings.updateChannel.<key>），供通用设置的通道下拉框渲染 */
export const UPDATE_CHANNELS: readonly { key: UpdateChannel }[] = [
  { key: 'intranet' },
  { key: 'public' },
  { key: 'off' },
]

/** 界面语言偏好：system 跟随系统语言，或直接指定简体中文 / 英文；主进程托盘与关窗弹窗文案也据此选择语言 */
export type LocalePreference = 'system' | 'zh-CN' | 'en-US'

/** 应用本地设置全集：落盘于 userData/settings.json，登录页与通用设置共用同一份 */
export interface AppSettings {
  /** 企业服务端地址：登录页与通用设置共用同一配置 */
  serverUrl: string
  /** 默认工作目录 */
  workDir: string
  /** 全局快捷键组合（Electron accelerator 写法） */
  shortcut: string
  /** 客户端更新通道（内网 / 公网 / 关闭自动更新） */
  updateChannel: UpdateChannel
  /** 已跳过的更新版本，该版本不再提醒 */
  skippedVersion: string
  /** 自动上报异常（管理员同意后开启） */
  autoReport: boolean
  /** 界面语言偏好：默认跟随系统，手动切换后持久化于此（渲染层 localStorage 同步一份供启动即时读取） */
  locale: LocalePreference
  /** 16 项本地能力的授权开关状态，只能经授权通道修改并写审计 */
  capabilities: CapabilityMap
}

/**
 * 设置默认值：首次启动或落盘内容非法时回落到这里。
 * 服务端地址默认为开发联调服务器（登录页与通用设置可改，正式部署由管理员预置企业地址）、
 * 快捷键避开 Ctrl+Shift+S（与另存为冲突）用 Ctrl+Alt+S、
 * 自动上报默认关（须管理员同意后开启）。
 */
export const DEFAULT_SETTINGS: AppSettings = {
  serverUrl: 'http://118.25.113.146:8000',
  workDir: '~/SavaWork',
  shortcut: 'Ctrl+Alt+S',
  updateChannel: 'intranet',
  skippedVersion: '',
  autoReport: false,
  locale: 'system',
  capabilities: mergeCapabilities(undefined),
}

/** 合法更新通道取值集合：校验落盘内容时用，非法值回落默认通道 */
const CHANNELS: readonly string[] = ['intranet', 'public', 'off']

/**
 * 合并已保存设置：逐字段校验类型与取值，未知/非法字段回落默认，绝不信任落盘内容
 * （文件可能被手改、损坏或来自旧版本）。
 * @param saved 从 settings.json 解析出的未知结构，可为任意值
 * @returns 完整合法的设置对象，可直接使用
 */
export function mergeSettings(saved: unknown): AppSettings {
  // 以默认值为底稿逐字段覆盖；capabilities 需深拷贝式重建，避免与默认值共享引用被改串
  const s: AppSettings = { ...DEFAULT_SETTINGS, capabilities: mergeCapabilities(undefined) }
  if (!saved || typeof saved !== 'object') return s
  const raw = saved as Record<string, unknown>
  if (typeof raw.serverUrl === 'string' && raw.serverUrl.trim()) {
    // 旧版占位示例地址不是真实服务器，视为未配置、回落默认联调地址
    s.serverUrl =
      raw.serverUrl.trim() === 'https://ai.company.local'
        ? DEFAULT_SETTINGS.serverUrl
        : raw.serverUrl.trim()
  }
  if (typeof raw.workDir === 'string' && raw.workDir.trim()) s.workDir = raw.workDir.trim()
  if (typeof raw.shortcut === 'string' && raw.shortcut.trim()) s.shortcut = raw.shortcut.trim()
  if (typeof raw.updateChannel === 'string' && CHANNELS.includes(raw.updateChannel)) {
    s.updateChannel = raw.updateChannel as UpdateChannel
  }
  if (typeof raw.skippedVersion === 'string') s.skippedVersion = raw.skippedVersion
  if (typeof raw.autoReport === 'boolean') s.autoReport = raw.autoReport
  if (raw.locale === 'system' || raw.locale === 'zh-CN' || raw.locale === 'en-US') {
    s.locale = raw.locale
  }
  s.capabilities = mergeCapabilities(raw.capabilities)
  return s
}

/**
 * 更新检查结果状态：已是最新 / 有新版 / 能力未授权 / 未配置更新源（含开发环境）/ 检查失败。
 * 区分 disabled 与 unconfigured 是为了界面能给出准确提示而非笼统报错。
 */
export type UpdateCheckStatus = 'none' | 'available' | 'disabled' | 'unconfigured' | 'error'

/** 一次更新检查的结果：主进程 updater 产生、经 IPC 返回界面决定是否提醒 */
export interface UpdateCheckResult {
  /** 检查结论状态，见 UpdateCheckStatus */
  status: UpdateCheckStatus
  /** 当前版本 */
  currentVersion: string
  /** 新版本号（status=available 时） */
  version?: string
  /** 更新说明 */
  notes?: string
}

/**
 * 启动时是否弹出更新提醒：有新版才提醒、每次打开至多一次（由调用方保证只查一次）、
 * 跳过此版本后该版本不再提醒、关闭自动更新通道不自动提醒。
 * @param result 本次更新检查结果
 * @param settings 当前设置的更新通道与已跳过版本
 * @returns true 表示应弹出「立即更新 / 稍后 / 跳过此版」提醒
 */
export function shouldRemindUpdate(
  result: UpdateCheckResult,
  settings: Pick<AppSettings, 'updateChannel' | 'skippedVersion'>,
): boolean {
  if (result.status !== 'available' || !result.version) return false
  if (settings.updateChannel === 'off') return false
  if (settings.skippedVersion && settings.skippedVersion === result.version) return false
  return true
}
