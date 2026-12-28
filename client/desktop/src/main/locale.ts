/**
 * 主进程文案的语言选择：托盘菜单、关窗确认弹窗、诊断报告失败原因等
 * 由主进程直接展示/返回的文案，按用户界面语言偏好选中文或英文。
 *
 * 偏好存于设置（AppSettings.locale，由设置页切换时持久化）；
 * 'system' 时按操作系统语言判断，与渲染层 resolveLocale 规则一致：
 * 中文系统用简体中文，其余一律英文。渲染层界面文案在
 * src/renderer/i18n 语言包，这里只放主进程独有的少量文案，
 * 两处不共享，避免主进程打包渲染层语言包。
 */
import { app } from 'electron'
import { loadSettings } from './store'

/** 主进程文案键：托盘菜单、关窗弹窗、诊断失败原因 */
export type MainMessageKey =
  | 'trayOpen'
  | 'trayQuit'
  | 'closeTitle'
  | 'closeQuit'
  | 'closeToTray'
  | 'closeCancel'
  | 'diagnosticNoEndpoint'
  | 'diagnosticHttpError'
  | 'diagnosticNetworkError'
  | 'runCommandTitle'
  | 'runCommandMessage'
  | 'runCommandDetail'
  | 'runCommandConfirm'
  | 'overwriteTitle'
  | 'overwriteMessage'
  | 'overwriteConfirm'
  | 'localNetworkTitle'
  | 'localNetworkMessage'
  | 'localNetworkConfirm'

/** 主进程中英文文案表：两套语言键一一对应，{status} 为运行时插值占位 */
const MESSAGES: Record<'zh-CN' | 'en-US', Record<MainMessageKey, string>> = {
  'zh-CN': {
    trayOpen: '打开随应AI',
    trayQuit: '退出',
    closeTitle: '关闭随应AI？',
    closeQuit: '直接退出',
    closeToTray: '缩小进托盘',
    closeCancel: '取消',
    diagnosticNoEndpoint: '未配置诊断报告接收端，报告未发送。可先导出日志交给服务方。',
    diagnosticHttpError: '诊断接收端返回 {status}，报告未发送。',
    diagnosticNetworkError: '网络不可达，诊断报告未发送。可先导出日志交给服务方。',
    runCommandTitle: '运行本地命令？',
    runCommandMessage: '随应AI 请求在本机运行以下命令，请确认内容无误再允许。',
    runCommandDetail: '工作目录：{cwd}\n超时：{timeout} 秒后强制结束',
    runCommandConfirm: '允许执行',
    overwriteTitle: '覆盖已有文件？',
    overwriteMessage: '随应AI 请求覆盖工作区文件 {path}，原内容将被替换。',
    overwriteConfirm: '允许覆盖',
    localNetworkTitle: '访问本地网络？',
    localNetworkMessage: '随应AI 请求向以下本地网络地址发送数据，请确认。',
    localNetworkConfirm: '允许发送',
  },
  'en-US': {
    trayOpen: 'Open SavaWork',
    trayQuit: 'Quit',
    closeTitle: 'Close SavaWork?',
    closeQuit: 'Quit now',
    closeToTray: 'Minimize to tray',
    closeCancel: 'Cancel',
    diagnosticNoEndpoint:
      'No diagnostic report endpoint is configured, so the report was not sent. You can export the logs and send them to the provider instead.',
    diagnosticHttpError: 'The diagnostic endpoint returned {status}; the report was not sent.',
    diagnosticNetworkError:
      'Network unreachable, so the diagnostic report was not sent. You can export the logs and send them to the provider instead.',
    runCommandTitle: 'Run a local command?',
    runCommandMessage: 'SavaWork wants to run the following command on this computer. Check it before allowing.',
    runCommandDetail: 'Working directory: {cwd}\nTimeout: force-stop after {timeout}s',
    runCommandConfirm: 'Allow',
    overwriteTitle: 'Overwrite existing file?',
    overwriteMessage: 'SavaWork wants to overwrite workspace file {path}. The current content will be replaced.',
    overwriteConfirm: 'Overwrite',
    localNetworkTitle: 'Access local network?',
    localNetworkMessage: 'SavaWork wants to send data to the following local-network address. Please confirm.',
    localNetworkConfirm: 'Allow',
  },
}

/**
 * 解析主进程当前应使用的语言：设置里手动选过则用它，
 * 'system' 时按操作系统语言（app.getLocale）判断。
 * @returns 'zh-CN' 或 'en-US'
 */
export function mainLocale(): 'zh-CN' | 'en-US' {
  // pref：用户语言偏好（system/zh-CN/en-US），设置页切换时写入
  const pref = loadSettings().locale
  if (pref === 'zh-CN' || pref === 'en-US') return pref
  return app.getLocale().toLowerCase().startsWith('zh') ? 'zh-CN' : 'en-US'
}

/**
 * 取主进程文案并做具名插值（如 {status} 换成 HTTP 状态码）。
 * @param key 文案键，见 MainMessageKey
 * @param params 插值参数表，键对应文案中的 {键} 占位；无占位时可省略
 * @returns 当前语言下的完整文案
 */
export function mainT(key: MainMessageKey, params?: Record<string, string | number>): string {
  // text：当前语言文案原文，插值后返回
  let text = MESSAGES[mainLocale()][key]
  if (params) {
    for (const [name, value] of Object.entries(params)) {
      text = text.replaceAll(`{${name}}`, String(value))
    }
  }
  return text
}
