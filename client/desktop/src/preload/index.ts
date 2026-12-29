/**
 * 预加载脚本：渲染进程与主进程之间的唯一桥梁。
 * 在 contextIsolation 下把 shared/ipc 定义的 DesktopApi 窄接口挂到 window.savawork，
 * 每个方法只转发到对应的 IPC 通道；绝不暴露 ipcRenderer 本体或 Node 能力，
 * 这样渲染层即使被注入脚本也只能调用清单内的能力，且仍受主进程授权校验。
 *
 * 沙箱限制（sandbox:true）：预加载脚本只能 require electron 等白名单模块，
 * 不能 require ../shared/ipc 这类本地文件，运行时引用会报 module not found。
 * 因此通道名在此内联为字符串字面量，必须与 src/shared/ipc.ts 的 IpcChannel
 * 逐一保持一致；shared/ipc 改通道名时同步改这里，反之亦然。
 * 类型用 import type 引入，编译后不产生运行时引用，沙箱下安全。
 */
import { contextBridge, ipcRenderer } from 'electron'
import type { DesktopApi } from '../shared/ipc'

/**
 * 暴露给渲染进程的 API 实现：与 DesktopApi 接口一一对应，
 * 参数原样透传给主进程校验，本层不做业务判断（授权判断在主进程）。
 * 通道名字面量与 shared/ipc 的 IpcChannel 对照见上方沙箱限制说明。
 */
const api: DesktopApi = {
  platform: process.platform,
  windowMinimize: () => ipcRenderer.invoke('window:minimize'),
  windowToggleMaximize: () => ipcRenderer.invoke('window:toggle-maximize'),
  windowClose: () => ipcRenderer.invoke('window:close'),
  pickWorkspace: () => ipcRenderer.invoke('desktop:pick-workspace'),
  pickFiles: () => ipcRenderer.invoke('desktop:pick-files'),
  listWorkspace: (relativePath) => ipcRenderer.invoke('desktop:workspace-list', relativePath),
  readWorkspaceFile: (relativePath) => ipcRenderer.invoke('desktop:workspace-read', relativePath),
  writeWorkspaceFile: (relativePath, content, overwrite) =>
    ipcRenderer.invoke('desktop:workspace-write', relativePath, content, overwrite),
  runCommand: (command, timeoutSeconds) =>
    ipcRenderer.invoke('desktop:run-command', command, timeoutSeconds),
  localNetworkRequest: (request) => ipcRenderer.invoke('desktop:local-network', request),
  showNotification: (title, body) =>
    ipcRenderer.invoke('desktop:show-notification', title, body),
  setBadge: (count) => ipcRenderer.invoke('desktop:set-badge', count),
  openExternal: (url) => ipcRenderer.invoke('desktop:open-external', url),
  clipboardWrite: (text) => ipcRenderer.invoke('desktop:clipboard-write', text),
  clipboardRead: () => ipcRenderer.invoke('desktop:clipboard-read'),
  exportText: (filename, content) =>
    ipcRenderer.invoke('desktop:export-text', filename, content),
  checkUpdate: () => ipcRenderer.invoke('desktop:check-update'),
  downloadUpdate: () => ipcRenderer.invoke('desktop:download-update'),
  // 订阅更新下载进度推送：只转发进度数据，返回取消订阅函数防监听泄漏
  onUpdateProgress: (callback) => {
    // listener：包装一层丢弃 IPC 事件对象，只把进度数据交给渲染层回调
    const listener = (_event: unknown, progress: Parameters<typeof callback>[0]): void =>
      callback(progress)
    ipcRenderer.on('desktop:update-progress', listener)
    return () => ipcRenderer.removeListener('desktop:update-progress', listener)
  },
  getDeviceName: () => ipcRenderer.invoke('desktop:device-name'),
  setRefreshToken: (token) => ipcRenderer.invoke('credential:set-refresh-token', token),
  clearRefreshToken: () => ipcRenderer.invoke('credential:clear-refresh-token'),
  refreshSession: () => ipcRenderer.invoke('credential:refresh-session'),
  logoutSession: (accessToken) =>
    ipcRenderer.invoke('credential:logout-session', accessToken),
  getSettings: () => ipcRenderer.invoke('settings:get'),
  updateSettings: (patch) => ipcRenderer.invoke('settings:update', patch),
  setCapability: (id, enabled) => ipcRenderer.invoke('capability:set', id, enabled),
  setAuthMode: (mode) => ipcRenderer.invoke('capability:set-mode', mode),
  sendDiagnosticReport: () => ipcRenderer.invoke('diagnostic:send'),
  exportLogs: () => ipcRenderer.invoke('diagnostic:export-logs'),
}

// 挂载到渲染进程的 window.savawork；类型声明见渲染层对 DesktopApi 的引用
contextBridge.exposeInMainWorld('savawork', api)
