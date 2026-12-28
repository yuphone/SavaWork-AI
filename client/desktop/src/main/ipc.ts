/**
 * IPC 通道注册（主进程专用）：把 shared/ipc 清单内的通道逐一挂到 ipcMain，
 * 是渲染层调用本地能力的唯一入口。所有入参在主进程校验、每项能力调用前先查授权，
 * 未授权直接拒绝；授权变更在此写审计并即时生效副作用（托盘/自启/快捷键）。
 */
import {
  app,
  clipboard,
  dialog,
  globalShortcut,
  ipcMain,
  Notification,
  shell,
  type BrowserWindow,
} from 'electron'
import { writeFileSync } from 'node:fs'
import { hostname } from 'node:os'
import { applyAuthMode, LOCAL_CAPABILITIES, type LocalCapability } from '../shared/capabilities'
import {
  IpcChannel,
  type DiagnosticResult,
  type RefreshedSession,
  type SettingsSnapshot,
} from '../shared/ipc'
import type { AppSettings } from '../shared/settings'
import { clearRefreshToken, getRefreshToken, setRefreshToken } from './credentials'
import {
  auditCapability,
  desensitizedLogTail,
  loadSettings,
  logLine,
  readAllLogs,
  saveSettings,
} from './store'
import { appIcon } from './icon'
import { mainT } from './locale'
import { checkUpdate, downloadAndInstall } from './updater'
import {
  listWorkspace,
  localNetworkRequest,
  readWorkspaceFile,
  runCommand,
  writeWorkspaceFile,
} from './local-exec'

/** 主进程入口（index.ts）注入的回调：IPC 层需要反向操作窗口与托盘时经此调用，避免循环依赖 */
export interface IpcHooks {
  /** 托盘驻留开关变化时创建/销毁托盘 */
  setTrayEnabled(enabled: boolean): void
  /** 唤起主窗口（全局快捷键） */
  showWindow(): void
  /** 界面语言变更后按新语言重建托盘菜单文案 */
  refreshTrayMenu(): void
}

/** 全局快捷键当前是否注册成功（组合键可能被其他应用占用），随设置快照返回界面提示 */
let shortcutRegistered = false
/** 当前已注册的快捷键组合：注销时必须用注册时的原组合，用户改键后靠它注销旧键 */
let registeredAccelerator = ''

/**
 * 组装设置快照：当前设置 + 客户端版本 + 快捷键注册状态。
 * 设置类 IPC 统一返回快照，界面一次拿到全部状态整体刷新。
 */
function snapshot(): SettingsSnapshot {
  return { settings: loadSettings(), appVersion: app.getVersion(), shortcutRegistered }
}

/**
 * 按授权状态注册/注销全局快捷键：先注销旧组合，再按当前设置重新注册；
 * 能力未开启时不注册。启动、改键、开关能力时都调用，保证状态始终一致。
 * @param hooks 主进程回调（快捷键触发时唤起主窗口）
 */
export function refreshShortcut(hooks: IpcHooks): void {
  const s = loadSettings()
  if (registeredAccelerator) {
    globalShortcut.unregister(registeredAccelerator)
    registeredAccelerator = ''
    shortcutRegistered = false
  }
  if (!s.capabilities['global-shortcut']) return
  try {
    shortcutRegistered = globalShortcut.register(s.shortcut, () => hooks.showWindow())
    if (shortcutRegistered) registeredAccelerator = s.shortcut
    else logLine('warn', `global shortcut register failed (occupied?): ${s.shortcut}`)
  } catch (err) {
    shortcutRegistered = false
    logLine('warn', `global shortcut register error: ${String(err)}`)
  }
}

/**
 * 授权副作用：开机自启 / 托盘驻留 / 全局快捷键三项随开关即时生效，
 * 不必重启应用；其余能力是调用时查授权，无需副作用处理。
 * @param id 刚变更的能力标识
 * @param enabled 变更后的开关状态
 * @param hooks 主进程回调（创建/销毁托盘、唤起窗口）
 */
function applyCapabilitySideEffects(id: LocalCapability, enabled: boolean, hooks: IpcHooks): void {
  if (id === 'auto-launch') app.setLoginItemSettings({ openAtLogin: enabled })
  if (id === 'tray') hooks.setTrayEnabled(enabled)
  if (id === 'global-shortcut') refreshShortcut(hooks)
}

/** 可执行文件扩展名：打开外链/文件时命中则拒绝，避免借外链直接运行程序 */
const EXECUTABLE_EXT = /\.(exe|msi|dmg|pkg|app|bat|cmd|sh|ps1|com|scr|jar)$/i

/**
 * 注册全部 IPC 通道（白名单）：只注册清单内通道，入参在主进程校验；
 * 每项本地能力调用前先查授权状态，未授权直接拒绝（不执行、不弹窗）。
 * 清单外能力（如摄像头、定位、读其他应用数据）没有通道，界面层无从调用。
 * @param getWindow 取当前主窗口的函数（窗口可能尚未创建或已关闭，返回 null 时各通道安全降级）
 * @param hooks 主进程回调（托盘开关、唤起窗口）
 */
export function registerIpc(getWindow: () => BrowserWindow | null, hooks: IpcHooks): void {
  // 授权查询捷径：每次调用都读最新设置，开关变更后立即生效、无需重启
  const allowed = (id: LocalCapability) => loadSettings().capabilities[id]

  // 窗口控制：自绘标题栏的最小化/最大化/关闭，不属于需授权的本地能力
  ipcMain.handle(IpcChannel.windowMinimize, () => getWindow()?.minimize())
  ipcMain.handle(IpcChannel.windowToggleMaximize, () => {
    const win = getWindow()
    if (!win) return
    if (win.isMaximized()) win.unmaximize()
    else win.maximize()
  })
  ipcMain.handle(IpcChannel.windowClose, () => getWindow()?.close())

  // 选择工作区文件夹：未授权返回 null，界面据此提示去授权页开启
  ipcMain.handle(IpcChannel.pickWorkspace, async () => {
    if (!allowed('pick-workspace')) return null
    const win = getWindow()
    if (!win) return null
    const r = await dialog.showOpenDialog(win, { properties: ['openDirectory'] })
    // picked：用户选定的工作区目录，选定即保存为 workDir，后续读写/命令都以它为边界
    const picked = r.canceled ? null : (r.filePaths[0] ?? null)
    if (picked) saveSettings({ ...loadSettings(), workDir: picked })
    return picked
  })
  // 选择文件（可多选）：未授权返回空数组
  ipcMain.handle(IpcChannel.pickFiles, async () => {
    if (!allowed('pick-files')) return []
    const win = getWindow()
    if (!win) return []
    const r = await dialog.showOpenDialog(win, { properties: ['openFile', 'multiSelections'] })
    return r.canceled ? [] : r.filePaths
  })

  // 读工作区：列目录与读文件共用 read-workspace 授权，边界校验在 local-exec 内
  ipcMain.handle(IpcChannel.workspaceList, (_e, relativePath: unknown) =>
    allowed('read-workspace')
      ? listWorkspace(relativePath)
      : { ok: false, entries: [], truncated: false, error: 'read-workspace not authorized' },
  )
  ipcMain.handle(IpcChannel.workspaceRead, (_e, relativePath: unknown) =>
    allowed('read-workspace')
      ? readWorkspaceFile(relativePath)
      : { ok: false, error: 'read-workspace not authorized' },
  )
  // 写工作区：write-workspace 授权 + 已存在文件覆盖须声明并弹窗确认
  ipcMain.handle(
    IpcChannel.workspaceWrite,
    (_e, relativePath: unknown, content: unknown, overwrite: unknown) =>
      allowed('write-workspace')
        ? writeWorkspaceFile(getWindow(), relativePath, content, overwrite)
        : {
            ok: false,
            path: typeof relativePath === 'string' ? relativePath : '',
            error: 'write-workspace not authorized',
          },
  )
  // 运行本地命令：run-command 授权（默认关）+ 逐次弹窗确认，缺一不执行
  ipcMain.handle(IpcChannel.runCommand, (_e, command: unknown, timeoutSeconds: unknown) =>
    allowed('run-command')
      ? runCommand(getWindow(), command, timeoutSeconds)
      : {
          ok: false,
          approved: false,
          exitCode: null,
          stdout: '',
          stderr: '',
          truncated: false,
          timedOut: false,
          error: 'run-command not authorized',
        },
  )
  // 访问本地网络：local-network 授权（默认关）+ 只许私网/本机地址，POST 弹窗确认
  ipcMain.handle(IpcChannel.localNetwork, (_e, request: unknown) =>
    allowed('local-network')
      ? localNetworkRequest(getWindow(), request)
      : { ok: false, truncated: false, error: 'local-network not authorized' },
  )
  // 系统通知：入参类型校验后、且已授权才真正弹出
  ipcMain.handle(IpcChannel.showNotification, (_e, title: unknown, body: unknown) => {
    if (typeof title !== 'string' || typeof body !== 'string') return
    // 通知图标统一用 SW 品牌标志，避免露出 Electron 默认图标
    if (allowed('notification')) new Notification({ title, body, icon: appIcon() }).show()
  })
  // 角标数字：与通知共用 notification 授权；非法数字按 0（清除角标）处理
  ipcMain.handle(IpcChannel.setBadge, (_e, count: unknown) => {
    if (!allowed('notification')) return
    const n =
      typeof count === 'number' && Number.isFinite(count) ? Math.max(0, Math.floor(count)) : 0
    getWindow()?.setOverlayIcon(null, n > 0 ? String(n) : '')
  })
  // 打开外链：只放行 http/https 且非可执行文件，其余协议（如 file://）一律拒绝
  ipcMain.handle(IpcChannel.openExternal, async (_e, url: unknown) => {
    if (!allowed('open-external') || typeof url !== 'string') return false
    let parsed: URL
    try {
      parsed = new URL(url)
    } catch {
      return false
    }
    if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') return false
    if (EXECUTABLE_EXT.test(parsed.pathname)) return false // 可执行文件不直接运行
    await shell.openExternal(parsed.toString())
    return true
  })
  // 剪贴板写入（复制回答）：只写不读，与读取分开授权
  ipcMain.handle(IpcChannel.clipboardWrite, (_e, text: unknown) => {
    if (!allowed('clipboard-write') || typeof text !== 'string') return false
    clipboard.writeText(text)
    return true
  })
  // 剪贴板读取（粘贴提问）：默认关闭，未授权返回 null
  ipcMain.handle(IpcChannel.clipboardRead, () => {
    if (!allowed('clipboard-read')) return null
    return clipboard.readText()
  })
  // 下载/导出文本：由用户在保存对话框选路径，主进程才写文件
  ipcMain.handle(IpcChannel.exportText, async (_e, filename: unknown, content: unknown) => {
    if (!allowed('download-export')) return false
    if (typeof filename !== 'string' || typeof content !== 'string') return false
    const win = getWindow()
    if (!win) return false
    const r = await dialog.showSaveDialog(win, { defaultPath: filename })
    if (r.canceled || !r.filePath) return false
    writeFileSync(r.filePath, content, 'utf8')
    return true
  })

  // 客户端更新：检查与立即更新都以当前设置为准（通道、授权在 updater 内判断）
  ipcMain.handle(IpcChannel.checkUpdate, () => checkUpdate(loadSettings()))
  // 本机设备名：os.hostname 去掉 macOS 的 .local 后缀，登录作 deviceName 记入服务端；
  // 仅机器名、不含其他系统信息，不属于 16 项本地能力授权（同窗口控制不设门）；取不到返回 null
  ipcMain.handle(IpcChannel.deviceName, (): string | null => {
    const name = hostname().replace(/\.local$/i, '').trim()
    return name || null
  })
  // 立即更新：下载进度经 updateProgress 通道单向推送给当前窗口刷新进度条
  ipcMain.handle(IpcChannel.downloadUpdate, () =>
    downloadAndInstall(loadSettings(), (progress) =>
      getWindow()?.webContents.send(IpcChannel.updateProgress, progress),
    ),
  )

  // 凭据：refresh token 只进不出——可写入/清除，没有读取通道，渲染层拿不到原文
  ipcMain.handle(IpcChannel.credentialSet, (_e, token: unknown) => {
    if (typeof token !== 'string' || !token) throw new Error('invalid token')
    setRefreshToken(token)
  })
  ipcMain.handle(IpcChannel.credentialClear, () => clearRefreshToken())
  // 刷新会话：主进程拿保管的 refresh token 调服务端换新双令牌，新 refresh 继续只存主进程，
  // 只把 access token 与用户信息回渲染层；无令牌/失效/不可达一律返回 null 走重新登录。
  // 服务端地址取设置 serverUrl（与登录页共用配置），来源端标记 desktop 与契约一致。
  ipcMain.handle(IpcChannel.credentialRefresh, async (): Promise<RefreshedSession | null> => {
    // token：主进程保管的 refresh token 明文，只在本函数内短暂存在、不回渲染层
    const token = getRefreshToken()
    if (!token) return null
    try {
      // res：刷新接口响应，成功返回契约 AuthSession（双令牌+用户）
      const res = await fetch(
        `${loadSettings().serverUrl.replace(/\/$/, '')}/api/v1/auth/refresh`,
        {
          method: 'POST',
          headers: { 'content-type': 'application/json', 'X-Client-Platform': 'desktop' },
          body: JSON.stringify({ refreshToken: token }),
        },
      )
      if (!res.ok) {
        // 令牌失效/过期/已被吊销：清掉本地凭据，避免每次启动重复拿死令牌去试
        clearRefreshToken()
        logLine('warn', `refresh session rejected: HTTP ${res.status}`)
        return null
      }
      // session：服务端返回的新会话，refreshToken 为轮换后的新令牌
      const session = (await res.json()) as {
        accessToken: string
        refreshToken: string
        expiresIn: number
        user: RefreshedSession['user']
      }
      setRefreshToken(session.refreshToken)
      return { accessToken: session.accessToken, expiresIn: session.expiresIn, user: session.user }
    } catch (err) {
      // 服务端不可达时保留本地令牌（可能只是临时断网），本次按未登录处理
      logLine('warn', `refresh session failed: ${String(err)}`)
      return null
    }
  })
  // 退出登录：带保管的 refresh token 调服务端吊销当前设备令牌；
  // 无论服务端是否可达都清除本地凭据，保证本机退出是确定的。
  ipcMain.handle(IpcChannel.credentialLogout, async (_e, accessToken: unknown) => {
    // token：要吊销的 refresh token；本地没有时只清凭据、不发请求
    const token = getRefreshToken()
    try {
      if (token) {
        await fetch(`${loadSettings().serverUrl.replace(/\/$/, '')}/api/v1/auth/logout`, {
          method: 'POST',
          headers: {
            'content-type': 'application/json',
            'X-Client-Platform': 'desktop',
            ...(typeof accessToken === 'string' && accessToken
              ? { Authorization: `Bearer ${accessToken}` }
              : {}),
          },
          body: JSON.stringify({ refreshToken: token }),
        })
      }
    } catch (err) {
      // 服务端不可达时吊销没送达，如实记日志；本地凭据照常清除
      logLine('warn', `logout request failed: ${String(err)}`)
    } finally {
      clearRefreshToken()
    }
  })

  // 设置读取：返回快照（设置 + 版本 + 快捷键状态）
  ipcMain.handle(IpcChannel.settingsGet, (): SettingsSnapshot => snapshot())
  // 设置更新：逐字段校验后合并保存；capabilities 不在此通道修改，授权必须走下方通道写审计
  ipcMain.handle(IpcChannel.settingsUpdate, (_e, patch: unknown): SettingsSnapshot => {
    const cur = loadSettings()
    // 入参不可信：非对象按空补丁处理，再逐字段按类型取舍
    const p = (patch && typeof patch === 'object' ? patch : {}) as Partial<AppSettings>
    const next = saveSettings({
      ...cur,
      ...(typeof p.serverUrl === 'string' ? { serverUrl: p.serverUrl } : {}),
      ...(typeof p.workDir === 'string' ? { workDir: p.workDir } : {}),
      ...(typeof p.shortcut === 'string' ? { shortcut: p.shortcut } : {}),
      ...(p.updateChannel ? { updateChannel: p.updateChannel } : {}),
      ...(typeof p.skippedVersion === 'string' ? { skippedVersion: p.skippedVersion } : {}),
      ...(typeof p.autoReport === 'boolean' ? { autoReport: p.autoReport } : {}),
      ...(p.locale === 'system' || p.locale === 'zh-CN' || p.locale === 'en-US'
        ? { locale: p.locale }
        : {}),
      capabilities: cur.capabilities, // 授权只能走 capability 通道并写审计
    })
    if (next.shortcut !== cur.shortcut) refreshShortcut(hooks)
    if (next.locale !== cur.locale) hooks.refreshTrayMenu()
    return snapshot()
  })
  // 逐项授权开关：校验能力在清单内，变更才保存+写审计+生效副作用，返回最新快照
  ipcMain.handle(
    IpcChannel.capabilitySet,
    (_e, id: unknown, enabled: unknown): SettingsSnapshot => {
      if (typeof id !== 'string' || typeof enabled !== 'boolean') return snapshot()
      if (!(LOCAL_CAPABILITIES as readonly string[]).includes(id)) return snapshot()
      const cap = id as LocalCapability
      const cur = loadSettings()
      if (cur.capabilities[cap] !== enabled) {
        saveSettings({ ...cur, capabilities: { ...cur.capabilities, [cap]: enabled } })
        auditCapability(cap, enabled, 'toggle')
        applyCapabilitySideEffects(cap, enabled, hooks)
      }
      return snapshot()
    },
  )
  // 三档授权预设：只联动四项，逐项对比变化并分别写审计、生效副作用
  ipcMain.handle(IpcChannel.capabilityMode, (_e, mode: unknown): SettingsSnapshot => {
    if (mode !== 'readonly' && mode !== 'default' && mode !== 'full') return snapshot()
    const cur = loadSettings()
    const nextCaps = applyAuthMode(cur.capabilities, mode)
    saveSettings({ ...cur, capabilities: nextCaps })
    for (const id of LOCAL_CAPABILITIES) {
      if (cur.capabilities[id] !== nextCaps[id]) {
        auditCapability(id, nextCaps[id], `mode:${mode}`)
        applyCapabilitySideEffects(id, nextCaps[id], hooks)
      }
    }
    return snapshot()
  })

  // 诊断报告：脱敏日志尾部 POST 到部署配置的接收端；未配置/失败如实返回原因
  ipcMain.handle(IpcChannel.sendDiagnostic, async (): Promise<DiagnosticResult> => {
    const endpoint = process.env.SAVAWORK_DIAGNOSTIC_URL
    if (!endpoint) {
      return { sent: false, reason: mainT('diagnosticNoEndpoint') }
    }
    try {
      const res = await fetch(endpoint, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({
          app: 'savawork-desktop',
          version: app.getVersion(),
          platform: process.platform,
          serverUrl: loadSettings().serverUrl,
          log: desensitizedLogTail(),
        }),
      })
      if (!res.ok)
        return { sent: false, reason: mainT('diagnosticHttpError', { status: res.status }) }
      logLine('info', 'diagnostic report sent')
      return { sent: true }
    } catch (err) {
      logLine('warn', `diagnostic send failed: ${String(err)}`)
      return { sent: false, reason: mainT('diagnosticNetworkError') }
    }
  })
  // 导出全部本地日志到用户选择的文件（未脱敏原文，仅供用户自行交给服务方）
  ipcMain.handle(IpcChannel.exportLogs, async () => {
    const win = getWindow()
    if (!win) return false
    const r = await dialog.showSaveDialog(win, { defaultPath: 'savawork-logs.txt' })
    if (r.canceled || !r.filePath) return false
    writeFileSync(r.filePath, readAllLogs(), 'utf8')
    return true
  })
}
