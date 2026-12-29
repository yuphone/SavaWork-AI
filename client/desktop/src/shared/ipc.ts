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
  workspaceList: 'desktop:workspace-list',
  workspaceRead: 'desktop:workspace-read',
  workspaceWrite: 'desktop:workspace-write',
  runCommand: 'desktop:run-command',
  localNetwork: 'desktop:local-network',
  showNotification: 'desktop:show-notification',
  setBadge: 'desktop:set-badge',
  openExternal: 'desktop:open-external',
  clipboardWrite: 'desktop:clipboard-write',
  clipboardRead: 'desktop:clipboard-read',
  exportText: 'desktop:export-text',
  checkUpdate: 'desktop:check-update',
  deviceName: 'desktop:device-name',
  downloadUpdate: 'desktop:download-update',
  // 更新下载进度推送（主进程单向 send，非 invoke）：界面订阅刷新进度条
  updateProgress: 'desktop:update-progress',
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


/** 工作区目录条目：路径一律为相对工作区的正斜杠路径，不暴露工作区外绝对路径 */
export interface WorkspaceEntry {
  /** 文件或文件夹名（最后一段） */
  name: string
  /** 相对工作区的路径，继续列目录/读文件时原样传回 */
  path: string
  /** 是否为文件夹 */
  isDirectory: boolean
  /** 文件大小（字节），文件夹为 0 */
  sizeBytes: number
  /** 最后修改时间（ISO 8601 字符串） */
  modifiedAt: string
}

/** 列工作区目录结果：失败如实带原因，不用空数组冒充空目录 */
export interface WorkspaceListResult {
  /** 是否成功 */
  ok: boolean
  /** 目录条目（ok 时），按文件夹在前、名称排序 */
  entries: WorkspaceEntry[]
  /** 条目超过上限被截断时为 true */
  truncated: boolean
  /** 失败原因（未授权/路径越界/不存在等），成功时缺省 */
  error?: string
}

/** 读工作区文件结果：只读文本，二进制与超限明确报错 */
export interface WorkspaceReadResult {
  /** 是否成功 */
  ok: boolean
  /** 文件文本内容（ok 时） */
  content?: string
  /** 失败原因，成功时缺省 */
  error?: string
}

/** 写工作区文件结果：新建或覆盖（覆盖须调用方显式声明并经用户确认） */
export interface WorkspaceWriteResult {
  /** 是否成功写入 */
  ok: boolean
  /** 相对工作区的目标路径 */
  path: string
  /** 实际写入字节数（ok 时） */
  bytesWritten?: number
  /** 失败原因（未授权/越界/已存在未声明覆盖/用户取消覆盖等） */
  error?: string
}

/** 运行本地命令结果：approved 为 false 表示用户在确认弹窗点了取消、命令未执行 */
export interface RunCommandResult {
  /** 命令是否执行完成且退出码为 0 */
  ok: boolean
  /** 用户是否在确认弹窗点了允许执行 */
  approved: boolean
  /** 进程退出码，未执行或被信号结束时为 null */
  exitCode: number | null
  /** 标准输出（超限截断） */
  stdout: string
  /** 标准错误（超限截断） */
  stderr: string
  /** 输出是否被截断 */
  truncated: boolean
  /** 是否因超时被强制结束 */
  timedOut: boolean
  /** 失败原因（未授权/用户取消/启动失败等） */
  error?: string
}

/** 本地网络请求参数：只许访问内网/本机地址，非 GET 请求执行前弹窗确认 */
export interface LocalNetworkRequest {
  /** 目标 URL（http/https 且主机为私网/本机/.local） */
  url: string
  /** 请求方法，只支持 GET 与 POST，缺省 GET */
  method?: 'GET' | 'POST'
  /** 请求头（键值对），主进程过滤危险头后发送 */
  headers?: Record<string, string>
  /** 请求体文本（POST 时），不进审计日志 */
  body?: string
}

/** 本地网络请求结果：HTTP 状态如实返回，响应体超限截断并标记 */
export interface LocalNetworkResult {
  /** 是否成功拿到响应（HTTP 4xx/5xx 也算拿到响应，ok 仍为 true） */
  ok: boolean
  /** HTTP 状态码（ok 时） */
  status?: number
  /** 响应体文本（超限截断） */
  body?: string
  /** 响应体是否被截断 */
  truncated: boolean
  /** 失败原因（未授权/地址不许/用户取消/网络错误等） */
  error?: string
}

/** 更新下载进度：主进程经 updateProgress 通道推送，界面进度条展示用 */
export interface UpdateProgress {
  /** 下载百分比，0–100 整数 */
  percent: number
  /** 已下载字节数 */
  transferredBytes: number
  /** 更新包总字节数，未知时为 0 */
  totalBytes: number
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

  /** 列工作区目录（相对路径，空串为根目录）；未授权 read-workspace 或越界时 ok=false */
  listWorkspace(relativePath: string): Promise<WorkspaceListResult>
  /** 读工作区文本文件（相对路径）；未授权/越界/二进制/超限时 ok=false */
  readWorkspaceFile(relativePath: string): Promise<WorkspaceReadResult>
  /**
   * 写工作区文本文件（相对路径，自动建父目录）；文件已存在时须 overwrite=true
   * 且用户弹窗确认覆盖，否则拒绝。未授权 write-workspace 时 ok=false。
   */
  writeWorkspaceFile(
    relativePath: string,
    content: string,
    overwrite?: boolean,
  ): Promise<WorkspaceWriteResult>
  /**
   * 运行本地命令（工作目录为工作区）：未授权 run-command 直接拒绝；
   * 已授权也逐次弹窗显示完整命令，用户点允许才执行，默认按钮为取消。
   */
  runCommand(command: string, timeoutSeconds?: number): Promise<RunCommandResult>
  /**
   * 访问本地网络：只许私网/本机/.local 地址，公网一律拒绝；
   * 未授权 local-network 直接拒绝，POST 执行前弹窗确认。
   */
  localNetworkRequest(request: LocalNetworkRequest): Promise<LocalNetworkResult>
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
   * 订阅更新下载进度：回调收到百分比与字节数；返回取消订阅函数，
   * 组件卸载时必须调用防泄漏。浏览器预览永不回调。
   */
  onUpdateProgress(callback: (progress: UpdateProgress) => void): () => void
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
