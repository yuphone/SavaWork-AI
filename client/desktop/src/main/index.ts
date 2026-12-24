/**
 * 主进程入口：应用生命周期、主窗口与托盘的创建、单实例与关窗行为。
 * 本地能力授权在此落到实处：托盘驻留、麦克风权限、全局快捷键都按授权状态生效；
 * IPC 通道注册见 ipc.ts，设置与日志见 store.ts。
 */
import {
  app,
  BrowserWindow,
  dialog,
  globalShortcut,
  Menu,
  session,
  Tray,
  nativeImage,
} from 'electron'
import { join } from 'node:path'
import { appIcon } from './icon'
import { refreshShortcut, registerIpc } from './ipc'
import { mainT } from './locale'
import { cleanupLogs, loadSettings, logLine } from './store'

/** 主窗口实例：关闭后置 null，唤起/聚焦前都要先判空 */
let mainWindow: BrowserWindow | null = null
/** 系统托盘实例：托盘驻留授权开启时创建、关闭时销毁，为 null 表示当前无托盘 */
let tray: Tray | null = null
/** 是否正在真正退出：区分「点关窗弹确认」与「已确认退出」，避免退出时再被关窗拦截 */
let quitting = false

/** 唤起主窗口：最小化时先还原，再显示并聚焦（托盘点击、全局快捷键、重复启动共用） */
function showWindow(): void {
  if (!mainWindow) return
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
}

/**
 * 按托盘驻留授权创建/销毁托盘（启动时与开关变更时调用，重复调用安全）。
 * @param enabled true 创建托盘，false 销毁托盘
 */
function setTrayEnabled(enabled: boolean): void {
  if (enabled && !tray) createTray()
  if (!enabled && tray) {
    tray.destroy()
    tray = null
  }
}

/**
 * 创建系统托盘：图标为内嵌的 base64 PNG（SW 标志，避免打包时另带图标文件路径问题），
 * 右键菜单提供打开与退出，左键点击直接唤起主窗口。
 */
function createTray(): void {
  tray = new Tray(
    nativeImage
      .createFromDataURL(
        'data:image/png;base64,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',
      )
      .resize({ width: 18, height: 18 }),
  )
  tray.setToolTip('随应AI SavaWork')
  refreshTrayMenu()
  tray.on('click', () => {
    mainWindow?.show()
    mainWindow?.focus()
  })
}

/**
 * 按当前界面语言（重）建托盘右键菜单：创建托盘时与用户切换语言时调用，
 * 保证菜单文案与界面语言一致；无托盘时直接返回。
 */
function refreshTrayMenu(): void {
  if (!tray) return
  tray.setContextMenu(
    Menu.buildFromTemplate([
      {
        label: mainT('trayOpen'),
        click: () => {
          mainWindow?.show()
          mainWindow?.focus()
        },
      },
      { type: 'separator' },
      {
        label: mainT('trayQuit'),
        click: () => {
          quitting = true
          app.quit()
        },
      },
    ]),
  )
}

/** 创建主窗口：尺寸与标题栏形态、安全选项、关窗确认与页面加载都在这里定 */
function createWindow(): void {
  mainWindow = new BrowserWindow({
    // 默认窗口尺寸与最小尺寸：保证三栏布局在小屏上也不挤压变形
    width: 1280,
    height: 820,
    minWidth: 960,
    minHeight: 600,
    title: '随应AI SavaWork',
    // 窗口图标：SW 品牌标志（Windows/Linux 任务栏与窗口图标，替代 Electron 默认原子图标）
    icon: appIcon(),
    // 单层标题栏：macOS 用原生红黄绿嵌入自绘标题栏；Windows/Linux 无边框 + 自绘窗口按钮
    ...(process.platform === 'darwin'
      ? { titleBarStyle: 'hiddenInset' as const, trafficLightPosition: { x: 14, y: 15 } }
      : { frame: false }),
    // 安全基线：上下文隔离 + 沙箱 + 禁 Node 集成，渲染层只能经预加载的窄 API 调主进程
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  })

  // 关窗弹窗二选一，每次都弹，不设记住选择
  mainWindow.on('close', (event) => {
    if (quitting || !mainWindow) return
    event.preventDefault()
    // 托盘驻留未授权时不提供「缩小进托盘」
    const trayOn = loadSettings().capabilities.tray
    const choice = dialog.showMessageBoxSync(mainWindow, {
      type: 'question',
      // 弹窗图标：SW 品牌标志，不传 icon 时 macOS 会显示 Electron 默认原子图标
      icon: appIcon(),
      message: mainT('closeTitle'),
      buttons: trayOn
        ? [mainT('closeQuit'), mainT('closeToTray')]
        : [mainT('closeQuit'), mainT('closeCancel')],
      defaultId: 1,
      cancelId: 1,
    })
    if (choice === 0) {
      quitting = true
      app.quit()
    } else if (trayOn) {
      mainWindow.hide() // 驻留托盘，继续接收通知
    }
  })
  mainWindow.on('closed', () => {
    mainWindow = null
  })

  // 外链统一交系统浏览器，渲染进程不任意导航
  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))

  // 开发时加载 Vite 开发服务器（热更新），打包后加载本地构建产物
  const devUrl = process.env.VITE_DEV_SERVER_URL
  if (devUrl) void mainWindow.loadURL(devUrl)
  else void mainWindow.loadFile(join(__dirname, '../../dist/index.html'))
}

// 单实例：重复启动只唤起已有窗口
if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', () => {
    if (mainWindow) {
      if (mainWindow.isMinimized()) mainWindow.restore()
      mainWindow.show()
      mainWindow.focus()
    }
  })
  app.whenReady().then(() => {
    // macOS Dock 图标：开发模式下也换成 SW 标志（打包后由 build/icon.icns 决定，此处保持一致）
    if (process.platform === 'darwin') app.dock?.setIcon(appIcon())
    cleanupLogs() // 本地日志 30 天 / 100MB 滚动清理
    logLine('info', `app started v${app.getVersion()}`)
    // 注入给 IPC 层的回调：授权变更时反向操作托盘、快捷键触发时唤起窗口
    const hooks = { setTrayEnabled, showWindow, refreshTrayMenu }
    registerIpc(() => mainWindow, hooks)
    // 麦克风等媒体权限按本地能力授权放行，未授权一律拒绝
    session.defaultSession.setPermissionRequestHandler((_wc, permission, callback) => {
      callback(permission === 'media' && loadSettings().capabilities.microphone)
    })
    createWindow()
    setTrayEnabled(loadSettings().capabilities.tray)
    refreshShortcut(hooks)
    // macOS 点程序坞图标：无窗口时重建，有窗口时唤起（符合平台习惯）
    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow()
      else mainWindow?.show()
    })
  })
  // 退出前注销全部全局快捷键，避免残留占用组合键
  app.on('will-quit', () => globalShortcut.unregisterAll())
  // 全部窗口关闭后：仅在已确认退出时真正退出，驻留托盘时保持后台运行接收通知
  app.on('window-all-closed', () => {
    if (quitting) app.quit()
  })
}
