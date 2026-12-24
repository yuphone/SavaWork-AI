/**
 * 本地日志规则（主进程 / 渲染进程共享的纯逻辑，可单测）：
 * 日志保留最近 30 天且总量上限 100MB 的滚动清理筛选，以及诊断报告脱敏。
 * 本文件不做文件 IO，真正删文件、读日志在主进程 store.ts。
 */

/** 日志保留天数：超过此天数的日志在启动清理时删除 */
export const LOG_RETENTION_DAYS = 30
/** 日志总量上限（字节）：100MB，超限时从最旧文件开始删到达标 */
export const LOG_MAX_TOTAL_BYTES = 100 * 1024 * 1024

/** 单个日志文件的元信息：清理筛选只需文件名、大小与修改时间，不读文件内容 */
export interface LogFileInfo {
  /** 日志文件名，如 app-20261224.log */
  name: string
  /** 文件大小（字节），用于总量上限计算 */
  size: number
  /** 最后修改时间（毫秒时间戳） */
  mtimeMs: number
}

/**
 * 计算应删除的日志文件：超过保留期的删除；总量超上限时按最旧优先继续删到达标。
 * 正在写入的当前日志（keepName）永不删除，避免删掉正在追加的文件。
 * @param files 现有日志文件元信息列表
 * @param nowMs 当前时间戳（毫秒），保留期以此为基准计算
 * @param keepName 永不删除的文件名（当天正在写的日志）
 * @param retentionDays 保留天数，默认 LOG_RETENTION_DAYS
 * @param maxTotalBytes 总量上限（字节），默认 LOG_MAX_TOTAL_BYTES
 * @returns 应删除的文件名列表（按修改时间从旧到新）
 */
export function selectLogsToDelete(
  files: readonly LogFileInfo[],
  nowMs: number,
  keepName?: string,
  retentionDays: number = LOG_RETENTION_DAYS,
  maxTotalBytes: number = LOG_MAX_TOTAL_BYTES,
): string[] {
  // 保留期截止时刻：修改时间早于此值的日志视为过期
  const cutoff = nowMs - retentionDays * 24 * 60 * 60 * 1000
  // 按修改时间从旧到新排序：过期与超量都优先删最旧的（不改动入参数组）
  const sorted = [...files].sort((a, b) => a.mtimeMs - b.mtimeMs)
  const toDelete: string[] = []
  // 当前日志总字节数，随删除递减，用于判断是否仍超上限
  let total = sorted.reduce((sum, f) => sum + f.size, 0)
  for (const f of sorted) {
    if (f.name === keepName) continue
    if (f.mtimeMs < cutoff || total > maxTotalBytes) {
      toDelete.push(f.name)
      total -= f.size
    }
  }
  return toDelete
}

/**
 * 诊断报告脱敏：日志外发前去掉邮箱、Bearer 令牌、API Key / JWT 样字符串，
 * 并把用户主目录路径替换为 ~，避免泄露账号与本机目录结构。
 * @param text 待脱敏的日志文本
 * @param homeDir 用户主目录路径；为空则不做路径替换
 * @returns 脱敏后的文本，敏感片段以 <email> / <token> / ~ 占位
 */
export function desensitizeLog(text: string, homeDir = ''): string {
  let out = text
    .replace(/[\w.+-]+@[\w-]+\.[\w.]+/g, '<email>')
    .replace(/\b(Bearer\s+)[\w.-]+/gi, '$1<token>')
    .replace(/\b(sk-[\w-]{8,}|eyJ[\w.-]{10,})/g, '<token>')
  if (homeDir) out = out.split(homeDir).join('~')
  return out
}
