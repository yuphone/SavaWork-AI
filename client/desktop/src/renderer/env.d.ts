/**
 * 渲染进程的环境类型声明：补齐 Vite 客户端类型，并声明 preload
 * 注入到 window 上的桌面端 API，使渲染进程调用 window.savawork
 * 时有完整类型提示与检查。
 */
/// <reference types="vite/client" />
import type { DesktopApi } from '@shared/ipc'

declare global {
  /** 扩展浏览器全局 Window 接口，挂载 Electron preload 暴露的桥接对象 */
  interface Window {
    /**
     * 桌面端 API（窗口控制、文件选择、更新、设置等，见 @shared/ipc 的 DesktopApi）。
     * 声明为可选：纯浏览器预览环境没有 preload 注入，此时为 undefined，
     * 调用方需先判空或走 lib/desktop 的兜底封装。
     */
    savawork?: DesktopApi
  }
}
