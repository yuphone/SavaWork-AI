/**
 * 客户端自动更新（主进程专用）：基于 electron-updater 的双通道检查与下载安装。
 * 通道（企业内网 / 服务方公网 / 关闭）由用户设置决定，更新源地址由部署环境变量注入；
 * 不强制更新，下载与安装都由用户主动触发。
 */
import { app } from 'electron'
import { autoUpdater } from 'electron-updater'
import type { AppSettings, UpdateCheckResult } from '../shared/settings'
import { logLine } from './store'

/**
 * 客户端更新双通道（electron-updater）：
 * - 企业内网更新源：SAVAWORK_UPDATE_URL_INTRANET（或通用 SAVAWORK_UPDATE_URL）
 * - 服务方公网通道：SAVAWORK_UPDATE_URL_PUBLIC（或通用 SAVAWORK_UPDATE_URL）
 * - 关闭自动更新：不自动检查，用户仍可手动升级（走内网源地址）
 * 更新包签名校验由 electron-updater 完成（macOS 签名+公证、Windows 签名，
 * 见 electron-builder.yml）；校验不通过的包不会被安装。
 * 不强制更新；升级后 settings.json 原样保留，企业服务端地址不丢失。
 * 无更新源时检查返回 unconfigured，界面按「已是最新」处理，不报错刷屏。
 */

/** 已配置给 autoUpdater 的更新源地址缓存：地址未变时不重复 setFeedURL */
let configuredUrl = ''

/**
 * 按当前更新通道解析更新源地址：优先通道专属环境变量，其次通用变量。
 * @param settings 当前设置（取 updateChannel 决定走哪条通道）
 * @returns 更新源地址；未配置时为空字符串，调用方按「未配置」处理
 */
function feedUrl(settings: AppSettings): string {
  if (settings.updateChannel === 'public') {
    return process.env.SAVAWORK_UPDATE_URL_PUBLIC ?? process.env.SAVAWORK_UPDATE_URL ?? ''
  }
  return process.env.SAVAWORK_UPDATE_URL_INTRANET ?? process.env.SAVAWORK_UPDATE_URL ?? ''
}

/**
 * 把更新源与更新策略配置到 autoUpdater：不自动下载、不在退出时自动安装，
 * 一切由用户点「立即更新」触发。
 * @param settings 当前设置
 * @returns true 表示已有可用更新源；false 表示未配置更新源
 */
function configure(settings: AppSettings): boolean {
  const url = feedUrl(settings)
  if (!url) return false
  if (url !== configuredUrl) {
    autoUpdater.setFeedURL({ provider: 'generic', url })
    configuredUrl = url
  }
  autoUpdater.autoDownload = false // 不强制：用户点「立即更新」才下载
  autoUpdater.autoInstallOnAppQuit = false
  return true
}

/**
 * 检查是否有新版本（启动提醒与手动「检查更新」共用）。
 * 能力未授权、开发环境未打包、无更新源、网络失败都返回明确状态而非抛错，
 * 界面据此决定提醒或静默，避免无更新源时报错刷屏。
 * @param settings 当前设置（查 check-update 授权与更新通道）
 * @returns 检查结果：状态、当前版本，及有新版时的新版本号与更新说明
 */
export async function checkUpdate(settings: AppSettings): Promise<UpdateCheckResult> {
  const currentVersion = app.getVersion()
  if (!settings.capabilities['check-update']) return { status: 'disabled', currentVersion }
  if (!app.isPackaged || !configure(settings)) return { status: 'unconfigured', currentVersion }
  try {
    const r = await autoUpdater.checkForUpdates()
    const info = r?.updateInfo
    if (!info || info.version === currentVersion) return { status: 'none', currentVersion }
    // 更新说明可能是字符串或分段数组，统一拼成一段文本给界面展示
    const notes =
      typeof info.releaseNotes === 'string'
        ? info.releaseNotes
        : Array.isArray(info.releaseNotes)
          ? info.releaseNotes.map((n) => n.note ?? '').join('\n')
          : undefined
    return {
      status: 'available',
      currentVersion,
      version: info.version,
      ...(notes ? { notes } : {}),
    }
  } catch (err) {
    logLine('warn', `update check failed: ${String(err)}`)
    return { status: 'error', currentVersion }
  }
}

/**
 * 立即更新：下载更新包（签名校验由 electron-updater 完成，校验不过不安装）
 * 后退出并重启升级；设置文件在 userData 不受影响。
 * @param settings 当前设置（决定更新通道）
 * @returns true 表示已开始退出安装；false 表示未打包/无更新源/下载失败
 */
export async function downloadAndInstall(settings: AppSettings): Promise<boolean> {
  if (!app.isPackaged || !configure(settings)) return false
  try {
    await autoUpdater.downloadUpdate()
    autoUpdater.quitAndInstall()
    return true
  } catch (err) {
    logLine('error', `update download failed: ${String(err)}`)
    return false
  }
}
