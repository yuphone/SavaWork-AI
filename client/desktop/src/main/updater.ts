/**
 * 客户端自动更新（主进程专用）：基于 electron-updater 的双通道检查、
 * 下载与安装。通道（企业内网 / 服务方公网 / 关闭）由用户设置决定，
 * 更新源地址由部署环境变量注入；不强制更新，下载与安装都由用户主动触发，
 * 下载进度经回调推给界面展示。签名校验由 electron-updater 完成
 * （macOS 签名加公证、Windows 代码签名，配置见 electron-builder.yml 与
 * docs/serve/client-update.md），校验不通过的包不会被安装。
 */
import { app } from 'electron'
import { autoUpdater } from 'electron-updater'
import type { AppSettings, UpdateCheckResult } from '../shared/settings'
import { clampProgressPercent, isNewerVersion, resolveFeedUrl } from '../shared/update'
import { logLine } from './store'

/** 更新下载进度：百分比与已下载/总字节数，界面进度条展示用 */
export interface UpdateDownloadProgress {
  /** 下载百分比，0–100 整数 */
  percent: number
  /** 已下载字节数 */
  transferredBytes: number
  /** 更新包总字节数，未知时为 0 */
  totalBytes: number
}

/** 已配置给 autoUpdater 的更新源地址缓存：地址未变时不重复 setFeedURL */
let configuredUrl = ''
/** 是否正在下载更新：防用户连点重复触发下载与安装 */
let downloading = false

/**
 * 把更新源与更新策略配置到 autoUpdater：不自动下载、不在退出时自动安装、
 * 不降级、不推预发布版，一切由用户点「立即更新」触发。
 * @param settings 当前设置（取 updateChannel 决定走哪条通道）
 * @returns true 表示已有可用更新源；false 表示未配置或地址不合法
 */
function configure(settings: AppSettings): boolean {
  const url = resolveFeedUrl(settings.updateChannel, {
    intranet: process.env.SAVAWORK_UPDATE_URL_INTRANET,
    public: process.env.SAVAWORK_UPDATE_URL_PUBLIC,
    generic: process.env.SAVAWORK_UPDATE_URL,
  })
  if (!url) return false
  if (url !== configuredUrl) {
    autoUpdater.setFeedURL({ provider: 'generic', url })
    configuredUrl = url
  }
  autoUpdater.autoDownload = false // 不强制：用户点「立即更新」才下载
  autoUpdater.autoInstallOnAppQuit = false
  autoUpdater.allowDowngrade = false // 更新源回滚旧包不降级
  autoUpdater.allowPrerelease = false // 正式通道不推 beta 等预发布版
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
    // 严格新于当前版本才算有更新：相等或更新源回滚旧版都按已是最新处理
    if (!info || !isNewerVersion(info.version, currentVersion)) {
      return { status: 'none', currentVersion }
    }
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
 * 立即更新：先复查确有新版，再下载更新包（签名校验由 electron-updater
 * 完成，校验不过不安装），下载进度经回调推送，完成后退出并重启升级；
 * 设置文件在 userData 不受影响，企业服务端地址保留。
 * @param settings 当前设置（决定更新通道与 check-update 授权）
 * @param onProgress 下载进度回调，可选；界面据此刷新进度条
 * @returns true 表示已开始退出安装；false 表示未授权/未打包/无更新源/
 *          无新版/已在下载/下载失败，界面据此提示手动升级
 */
export async function downloadAndInstall(
  settings: AppSettings,
  onProgress?: (progress: UpdateDownloadProgress) => void,
): Promise<boolean> {
  if (!settings.capabilities['check-update']) return false
  if (!app.isPackaged || !configure(settings) || downloading) return false
  downloading = true
  // 进度监听：下载期间把百分比与字节数推给界面，结束必注销防泄漏
  const handleProgress = (p: { percent: number; transferred: number; total: number }): void => {
    onProgress?.({
      percent: clampProgressPercent(p.percent),
      transferredBytes: p.transferred,
      totalBytes: p.total,
    })
  }
  autoUpdater.on('download-progress', handleProgress)
  try {
    // 下载前复查：通道可能刚切换、无新版时不下载不安装
    const r = await autoUpdater.checkForUpdates()
    if (!r?.updateInfo || !isNewerVersion(r.updateInfo.version, app.getVersion())) return false
    await autoUpdater.downloadUpdate()
    onProgress?.({ percent: 100, transferredBytes: 0, totalBytes: 0 })
    autoUpdater.quitAndInstall()
    return true
  } catch (err) {
    logLine('error', `update download failed: ${String(err)}`)
    return false
  } finally {
    autoUpdater.removeListener('download-progress', handleProgress)
    downloading = false
  }
}
