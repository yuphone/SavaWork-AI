// 文件职责：设置域的 Pinia store，是渲染进程里本地设置与本地能力授权状态的唯一入口。
// 数据源在主进程（落盘、审计、快捷键注册都在那边），这里只保存主进程返回的快照供界面读取；
// 任何变更都经 desktop 桥走 IPC 交给主进程处理，再用返回的新快照整体刷新，避免界面与真实状态不一致。
import { defineStore } from 'pinia'
import { ref } from 'vue'
import type { LocalCapability } from '@shared/capabilities'
import type { AppSettings } from '@shared/settings'
import { setServerBase } from '@/lib/api/client'
import { desktop } from '@/lib/desktop'

/** 本地设置与授权状态：主进程为数据源，界面只读快照、变更走 IPC */
export const useSettingsStore = defineStore('settings', () => {
  // state：主进程返回的完整设置快照（工作目录、快捷键、服务端地址、更新通道、自动上报、各项本地能力开关等）；
  // 为 null 表示尚未加载完成，界面据此显示默认值/占位，加载后才以真实值为准。
  const settings = ref<AppSettings | null>(null)
  // state：当前客户端版本号，来自主进程快照，供通用设置里展示「当前版本」；空字符串表示尚未加载。
  const appVersion = ref('')
  // state：全局快捷键是否已在操作系统层注册成功；改完快捷键后据此判断是否与其它软件冲突并提示用户。
  const shortcutRegistered = ref(false)
  // 进行中的首次加载 Promise，用于去重：多个页面同时调用 load 时只发一次 IPC，避免重复请求与竞态覆盖。
  // 加载完成后不清空，配合 settings 非空判断，后续 load 直接返回。
  let loading: Promise<void> | null = null

  // 用主进程返回的快照整体刷新本地状态，是所有 action 的统一收尾，保证三份状态始终来自同一次主进程响应。
  // 参数 snap.settings：完整设置对象；snap.appVersion：客户端版本号；snap.shortcutRegistered：全局快捷键注册结果。
  // 无返回值。
  function apply(snap: { settings: AppSettings; appVersion: string; shortcutRegistered: boolean }) {
    settings.value = snap.settings
    // 服务端地址同步给 API 层：登录页/通用设置改完地址，后续请求立即走新地址
    setServerBase(snap.settings.serverUrl)
    appVersion.value = snap.appVersion
    shortcutRegistered.value = snap.shortcutRegistered
  }

  // 首次加载设置：已加载过则直接返回；并发调用共享同一个 loading Promise，只发一次 IPC。
  // 无参数；返回 Promise，resolve 时 settings/appVersion/shortcutRegistered 已就绪。
  async function load(): Promise<void> {
    if (settings.value) return
    loading ??= desktop.getSettings().then(apply)
    await loading
  }

  // 更新普通设置项（工作目录、快捷键、服务端地址、更新通道、自动上报等）。
  // 参数 patch：要修改的字段子集；类型上排除了 capabilities，能力开关必须走 setCapability 以便主进程逐项审计。
  // 返回 Promise，resolve 时本地快照已换成主进程落盘后的最新值。
  async function update(patch: Partial<Omit<AppSettings, 'capabilities'>>): Promise<void> {
    apply(await desktop.updateSettings(patch))
  }

  // 开启/关闭单项本地能力授权。参数 id：能力标识（见共享能力清单）；enabled：目标开关状态。
  // 主进程负责落盘、写审计日志并拦截未授权的 IPC 调用；返回 Promise，resolve 时快照已刷新。
  async function setCapability(id: LocalCapability, enabled: boolean): Promise<void> {
    apply(await desktop.setCapability(id, enabled))
  }

  // 一键切换默认授权模式，批量改写全部能力开关。参数 mode：readonly 只读 / default 默认 / full 完全授权。
  // 返回 Promise，resolve 时快照已刷新，界面据新开关组合反推当前模式高亮。
  async function setAuthMode(mode: 'readonly' | 'default' | 'full'): Promise<void> {
    apply(await desktop.setAuthMode(mode))
  }

  // 对外暴露的 state 与 action：settings/appVersion/shortcutRegistered 只读使用，变更一律走 load/update/setCapability/setAuthMode。
  return { settings, appVersion, shortcutRegistered, load, update, setCapability, setAuthMode }
})
