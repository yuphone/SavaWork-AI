/**
 * 客户端更新纯规则（主进程 / 渲染进程共享，可单测）：
 * 双通道更新源地址解析与校验、版本号新旧比较、下载进度钳制。
 * 本文件不做网络与文件 IO，真正检查/下载在主进程 updater.ts。
 */
import type { UpdateChannel } from './settings'

/** 更新源环境变量集合：部署时注入，仓库与安装包内不写死任何企业地址 */
export interface UpdateFeedEnv {
  /** 企业内网更新源地址（SAVAWORK_UPDATE_URL_INTRANET） */
  intranet?: string | undefined
  /** 服务方公网更新源地址（SAVAWORK_UPDATE_URL_PUBLIC） */
  public?: string | undefined
  /** 通用更新源地址（SAVAWORK_UPDATE_URL），通道专属未配时兜底 */
  generic?: string | undefined
}

/**
 * 校验更新源地址是否可信可用：公网通道只许 https（防中间人替换更新包，
 * 签名校验之外再加一层）；内网通道允许 http（企业内网常无公网证书，
 * 靠内网隔离加包签名校验）；关闭自动更新时手动升级走内网口径。
 * 地址内嵌账号密码一律拒绝，避免凭据随配置扩散。
 * @param channel 当前更新通道
 * @param raw 待校验的原始地址，可为空
 * @returns 合法时返回规范化地址，非法或为空返回空字符串
 */
export function validateFeedUrl(channel: UpdateChannel, raw: string | undefined): string {
  const value = (raw ?? '').trim()
  if (!value) return ''
  let parsed: URL
  try {
    parsed = new URL(value)
  } catch {
    return ''
  }
  if (parsed.username || parsed.password) return ''
  if (channel === 'public') return parsed.protocol === 'https:' ? parsed.toString() : ''
  return parsed.protocol === 'https:' || parsed.protocol === 'http:' ? parsed.toString() : ''
}

/**
 * 按通道解析更新源：优先通道专属变量，其次通用变量；
 * 关闭自动更新（off）不自动检查，但用户手动点更新时仍走内网源。
 * @param channel 当前更新通道
 * @param env 部署注入的更新源环境变量
 * @returns 校验通过的更新源地址，未配置或不合法返回空字符串
 */
export function resolveFeedUrl(channel: UpdateChannel, env: UpdateFeedEnv): string {
  const raw =
    channel === 'public' ? (env.public ?? env.generic) : (env.intranet ?? env.generic)
  return validateFeedUrl(channel, raw)
}

/**
 * 解析语义化版本号为数字段数组：只取点分数字段，预发布后缀（-beta 等）
 * 不参与大小比较（正式通道不推预发布版，见 updater 的 allowPrerelease=false）。
 * @param version 版本号字符串，可带 v 前缀
 * @returns 数字段数组，无法解析返回空数组
 */
function versionParts(version: string): number[] {
  const core = version.trim().replace(/^v/i, '').split('-')[0] ?? ''
  if (!/^\d+(\.\d+)*$/.test(core)) return []
  return core.split('.').map((part) => Number.parseInt(part, 10))
}

/**
 * 判断候选版本是否严格新于当前版本：相等或更旧都不算更新，
 * 防止更新源回滚旧包时把降级误报成升级；任一版本号无法解析按不更新处理。
 * @param candidate 更新源给出的版本号
 * @param current 当前客户端版本号
 * @returns true 表示确有新版可升
 */
export function isNewerVersion(candidate: string, current: string): boolean {
  const a = versionParts(candidate)
  const b = versionParts(current)
  if (a.length === 0 || b.length === 0) return false
  const length = Math.max(a.length, b.length)
  for (let i = 0; i < length; i += 1) {
    const diff = (a[i] ?? 0) - (b[i] ?? 0)
    if (diff !== 0) return diff > 0
  }
  return false
}

/**
 * 钳制下载进度百分比到 0–100 整数：electron-updater 的 percent 可能为
 * 小数或异常值，界面进度条只接受合法整数。
 * @param percent 原始进度百分比
 * @returns 0–100 的整数百分比，非法输入返回 0
 */
export function clampProgressPercent(percent: number): number {
  if (!Number.isFinite(percent)) return 0
  return Math.min(100, Math.max(0, Math.round(percent)))
}
