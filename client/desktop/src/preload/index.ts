/**
 * 预加载脚本：渲染进程与主进程之间的唯一桥梁。
 * 在 contextIsolation 下把 shared/ipc 定义的 DesktopApi 窄接口挂到 window.savawork，
 * 每个方法只转发到对应的 IPC 通道；绝不暴露 ipcRenderer 本体或 Node 能力，
 * 这样渲染层即使被注入脚本也只能调用清单内的能力，且仍受主进程授权校验。
 */
import { contextBridge, ipcRenderer } from 'electron'
import { IpcChannel, type DesktopApi } from '../shared/ipc'

/**
 * 暴露给渲染进程的 API 实现：与 DesktopApi 接口一一对应，
 * 参数原样透传给主进程校验，本层不做业务判断（授权判断在主进程）。
 */
const api: DesktopApi = {
  platform: process.platform,
  windowMinimize: () => ipcRenderer.invoke(IpcChannel.windowMinimize),
  windowToggleMaximize: () => ipcRenderer.invoke(IpcChannel.windowToggleMaximize),
  windowClose: () => ipcRenderer.invoke(IpcChannel.windowClose),
  pickWorkspace: () => ipcRenderer.invoke(IpcChannel.pickWorkspace),
  pickFiles: () => ipcRenderer.invoke(IpcChannel.pickFiles),
  showNotification: (title, body) => ipcRenderer.invoke(IpcChannel.showNotification, title, body),
  setBadge: (count) => ipcRenderer.invoke(IpcChannel.setBadge, count),
  openExternal: (url) => ipcRenderer.invoke(IpcChannel.openExternal, url),
  clipboardWrite: (text) => ipcRenderer.invoke(IpcChannel.clipboardWrite, text),
  clipboardRead: () => ipcRenderer.invoke(IpcChannel.clipboardRead),
  exportText: (filename, content) => ipcRenderer.invoke(IpcChannel.exportText, filename, content),
  checkUpdate: () => ipcRenderer.invoke(IpcChannel.checkUpdate),
  downloadUpdate: () => ipcRenderer.invoke(IpcChannel.downloadUpdate),
  setRefreshToken: (token) => ipcRenderer.invoke(IpcChannel.credentialSet, token),
  clearRefreshToken: () => ipcRenderer.invoke(IpcChannel.credentialClear),
  refreshSession: () => ipcRenderer.invoke(IpcChannel.credentialRefresh),
  logoutSession: (accessToken) => ipcRenderer.invoke(IpcChannel.credentialLogout, accessToken),
  getSettings: () => ipcRenderer.invoke(IpcChannel.settingsGet),
  updateSettings: (patch) => ipcRenderer.invoke(IpcChannel.settingsUpdate, patch),
  setCapability: (id, enabled) => ipcRenderer.invoke(IpcChannel.capabilitySet, id, enabled),
  setAuthMode: (mode) => ipcRenderer.invoke(IpcChannel.capabilityMode, mode),
  sendDiagnosticReport: () => ipcRenderer.invoke(IpcChannel.sendDiagnostic),
  exportLogs: () => ipcRenderer.invoke(IpcChannel.exportLogs),
}

// 挂载到渲染进程的 window.savawork；类型声明见渲染层对 DesktopApi 的引用
contextBridge.exposeInMainWorld('savawork', api)
