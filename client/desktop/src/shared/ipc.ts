/**
 * IPC 契约（主进程 / 预加载 / 渲染进程共享，仅类型与常量、无业务实现）：
 * 通道名清单、跨进程传递的数据结构，以及渲染层可调用的 DesktopApi 接口。
 * 三方都以本文件为准，避免通道名或参数形状各写一份导致对不上。
 */
import type { LocalCapability } from './capabilities'
import type { AppSettings, UpdateCheckResult } from './settings'

export { LOCAL_CAPABILITIES, type LocalCapability } from './capabilities'
export type { AppSettings, UpdateChannel, UpdateCheckResult } from './settings'

/**
 * IPC 通道名清单：主进程只注册这里列出的通道，清单外能力没有通道、界面层无从调用。
 * 通道名按域加前缀（desktop / credential / settings / capability / diagnostic / window）。
 */
export const IpcChannel = {
  pickWorkspace: 'desktop:pick-workspace',
  pickFiles: 'desktop:pick-files',
  showNotification: 'desktop:show-notification',
  setBadge: 'desktop:set-badge',
  openExternal: 'desktop:open-external',
  clipboardWrite: 'desktop:clipboard-write',
  clipboardRead: 'desktop:clipboard-read',
  exportText: 'desktop:export-text',
  checkUpdate: 'desktop:check-update',
  deviceName: 'desktop:device-name',
  downloadUpdate: 'desktop:download-update',
  credentialSet: 'credential:set-refresh-token',
  credentialClear: 'credential:clear-refresh-token',
  credentialRefresh: 'credential:refresh-session',
  credentialLogout: 'credential:logout-session',
  settingsGet: 'settings:get',
  settingsUpdate: 'settings:update',
  capabilitySet: 'capability:set',
  capabilityMode: 'capability:set-mode',
  sendDiagnostic: 'diagnostic:send',
  exportLogs: 'diagnostic:export-logs',
  windowMinimize: 'window:minimize',
  windowToggleMaximize: 'window:toggle-maximize',
  windowClose: 'window:close',
} as const

/** 设置快照：设置变更类 IPC 的统一返回，界面拿到即可整体刷新，无需再单独查询 */
export interface SettingsSnapshot {
  /** 当前完整设置（含 16 项能力授权状态） */
  settings: AppSettings
  /** 客户端版本号，通用设置「关于」与诊断信息展示用 */
  appVersion: string
  /** 全局快捷键是否已成功注册（能力开启且组合键未被占用） */
  shortcutRegistered: boolean
}

/**
 * 主进程用保管的 refresh token 换到的新会话：只回 access token 与用户信息，
 * 轮换后的新 refresh token 仍只存主进程、永不回渲染层（保持只进不出）。
 */
export interface RefreshedSession {
  /** 新的短期访问令牌，渲染层放内存使用。 */
  accessToken: string
  /** accessToken 有效期秒数，渲染层据此安排下一次提前刷新。 */
  expiresIn: number
  /** 当前登录用户（与契约 User 同形），恢复登录态与界面显隐用。 */
  user: {
    /** 用户唯一标识，服务端生成。 */
    id: string
    /** 登录邮箱，账号标识。 */
    email: string
    /** 显示姓名。 */
    name: string
    /** 账号角色：admin 管理员，employee 普通员工。 */
    role: 'admin' | 'employee'
    /** 注册来源端，可能缺省。 */
    registeredPlatform?: 'desktop' | 'web' | 'mobile'
    /** 头像地址，未设置时为 null 或缺省。 */
    avatarUrl?: string | null
  }
}

/** 诊断报告发送结果：成功与否必须如实返回，未发送时给出明确原因、不假装成功 */
export interface DiagnosticResult {
  /** 报告是否已成功发送到诊断接收端 */
  sent: boolean
  /** 未发送时的明确原因，不假装成功 */
  reason?: string
}

/**
 * 渲染进程可调用的桌面能力接口（经预加载脚本挂在 window.savawork 上）。
 * 每项本地能力调用都会在主进程先查授权：未授权时按各方法注释返回
 * null / 空数组 / false 并拒绝执行，不弹窗、不静默执行。
 */
export interface DesktopApi {
  /** 运行平台：darwin / win32 / linux，浏览器预览为 web */
  platform: string
  /** 最小化主窗口（自绘标题栏按钮用，窗口控制不属于需授权的本地能力） */
  windowMinimize(): Promise<void>
  /** 最大化 / 还原主窗口（自绘标题栏按钮用） */
  windowToggleMaximize(): Promise<void>
  /** 关闭主窗口：主进程会弹「直接退出 / 缩小进托盘」二选一确认 */
  windowClose(): Promise<void>
  /** 选择工作区文件夹；未授权 pick-workspace 时返回 null */
  pickWorkspace(): Promise<string | null>
  /** 选择文件；未授权 pick-files 时返回空数组 */
  pickFiles(): Promise<string[]>
  /** 发送系统通知；未授权 notification 时静默不发 */
  showNotification(title: string, body: string): Promise<void>
  /** 设置任务栏/程序坞角标数字（0 表示清除）；未授权 notification 时不设置 */
  setBadge(count: number): Promise<void>
  /** 打开外链；未授权 open-external 或非 http(s) 时返回 false */
  openExternal(url: string): Promise<boolean>
  /** 剪贴板写入；未授权时返回 false */
  clipboardWrite(text: string): Promise<boolean>
  /** 剪贴板读取；未授权时返回 null */
  clipboardRead(): Promise<string | null>
  /** 下载/导出文本文件；未授权或用户取消时返回 false */
  exportText(filename: string, content: string): Promise<boolean>
  /** 检查客户端更新，返回状态与新版本信息（是否提醒由界面按规则判断） */
  checkUpdate(): Promise<UpdateCheckResult>
  /** 立即更新：下载并重启升级；无更新源/失败时返回 false */
  downloadUpdate(): Promise<boolean>
  /**
   * 本机设备名（主进程 os.hostname，去掉 .local 后缀）：登录时作 deviceName
   * 记入服务端设备列表，显示真实机器名而非固定文案。取不到时返回 null，
   * 调用方回退固定文案。仅机器名、不含其他系统信息，不属于 16 项本地能力授权。
   */
  getDeviceName(): Promise<string | null>
  /** 把 refresh token 交主进程加密保存（渲染层只写不读，读不到原文） */
  setRefreshToken(token: string): Promise<void>
  /** 清除主进程保存的 refresh token（退出登录时调用） */
  clearRefreshToken(): Promise<void>
  /**
   * 用主进程保管的 refresh token 向服务端换新会话（启动恢复登录态、access 临期刷新）。
   * 主进程按设置里的服务端地址发请求并保管轮换后的新 refresh token；
   * 无令牌、令牌失效或服务端不可达时返回 null，界面走重新登录，不假装已登录。
   */
  refreshSession(): Promise<RefreshedSession | null>
  /**
   * 退出登录：主进程带保管的 refresh token 调服务端吊销（accessToken 作身份头），
   * 无论服务端是否可达都清除本地凭据；渲染层随后清内存令牌与登录态。
   * @param accessToken 当前短期访问令牌，未登录或已过期时传 null。
   */
  logoutSession(accessToken: string | null): Promise<void>
  /** 读取当前设置快照（设置 + 版本号 + 快捷键注册状态） */
  getSettings(): Promise<SettingsSnapshot>
  /** 更新部分设置（不含 capabilities，授权走 setCapability），返回最新快照 */
  updateSettings(patch: Partial<Omit<AppSettings, 'capabilities'>>): Promise<SettingsSnapshot>
  /** 逐项开关一项本地能力：主进程写审计并即时生效副作用，返回最新快照 */
  setCapability(id: LocalCapability, enabled: boolean): Promise<SettingsSnapshot>
  /** 套用三档授权预设（只联动读/写/命令/网络四项），返回最新快照 */
  setAuthMode(mode: 'readonly' | 'default' | 'full'): Promise<SettingsSnapshot>
  /** 发送脱敏后的诊断报告；未配置接收端或网络失败时返回明确原因 */
  sendDiagnosticReport(): Promise<DiagnosticResult>
  /** 导出全部本地日志到用户选择的文件；取消选择时返回 false */
  exportLogs(): Promise<boolean>
}
