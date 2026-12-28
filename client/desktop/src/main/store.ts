/**
 * 本地持久化（主进程专用）：应用设置、运行日志与授权审计的落盘读写。
 * 设置文件与日志目录都在 userData 下；纯规则（合并默认值、清理筛选、脱敏）
 * 放在 shared 层便于单测，本文件只负责真正的文件 IO。
 */
import { app } from 'electron'
import {
  appendFileSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  statSync,
  unlinkSync,
  writeFileSync,
} from 'node:fs'
import { homedir } from 'node:os'
import { join } from 'node:path'
import { desensitizeLog, selectLogsToDelete, type LogFileInfo } from '../shared/logs'
import { mergeSettings, type AppSettings } from '../shared/settings'

/**
 * 本地持久化：设置存 userData/settings.json；日志与审计存 userData/logs/。
 * 日志默认只存本地、不外传；保留最近 30 天且总量上限 100MB，超限删最旧。
 */

/** 设置的内存缓存：首次读取后常驻，避免每次查授权都读盘；保存时同步刷新 */
let cached: AppSettings | null = null

/** 设置文件路径：userData/settings.json，升级时原样保留、企业服务端地址不丢失 */
function settingsPath(): string {
  return join(app.getPath('userData'), 'settings.json')
}

/**
 * 日志目录路径（userData/logs），不存在则递归创建。
 * @returns 日志目录绝对路径，运行日志与审计日志都写在这里
 */
export function logsDir(): string {
  const dir = join(app.getPath('userData'), 'logs')
  mkdirSync(dir, { recursive: true })
  return dir
}

/**
 * 读取当前设置：优先返回内存缓存，首次从 settings.json 解析。
 * 文件缺失/损坏/字段非法时回落默认值（见 mergeSettings），保证能启动。
 * @returns 合并校验后的完整设置对象
 */
export function loadSettings(): AppSettings {
  if (cached) return cached
  // 落盘内容不可信，先按 unknown 读入再交给 mergeSettings 逐字段校验
  let raw: unknown
  try {
    raw = JSON.parse(readFileSync(settingsPath(), 'utf8'))
  } catch {
    raw = undefined // 首次启动或文件损坏：回落默认，不崩
  }
  cached = mergeSettings(raw)
  return cached
}

/**
 * 保存设置：先合并校验再写盘并刷新缓存，写盘失败只记日志、不抛错打断界面。
 * @param next 拟保存的完整设置（调用方负责先与当前值合并）
 * @returns 实际生效的设置（校验后版本，可能与入参不同）
 */
export function saveSettings(next: AppSettings): AppSettings {
  cached = mergeSettings(next)
  try {
    writeFileSync(settingsPath(), JSON.stringify(cached, null, 2), 'utf8')
  } catch (err) {
    logLine('error', `settings save failed: ${String(err)}`)
  }
  return cached
}

/**
 * 按天滚动的日志文件名，如 app-20261224.log / audit-20261224.log。
 * 按天切分便于 30 天保留期清理，也便于人工定位某天的问题。
 * @param prefix 文件名前缀，区分运行日志（app）与授权审计（audit）
 * @returns 当天对应的日志文件名（本地日期）
 */
function todayName(prefix: string): string {
  const d = new Date()
  // 月/日补零到两位，保证文件名按字典序即按日期序
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${prefix}-${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}.log`
}

/**
 * 追加一行运行日志到当天的 app 日志文件，格式：ISO 时间 [级别] 内容。
 * 日志默认只存本地、不外传；写失败静默吞掉，绝不影响主流程。
 * @param level 日志级别
 * @param message 日志内容（不得写入令牌等敏感信息）
 */
export function logLine(level: 'info' | 'warn' | 'error', message: string): void {
  try {
    appendFileSync(
      join(logsDir(), todayName('app')),
      `${new Date().toISOString()} [${level}] ${message}\n`,
      'utf8',
    )
  } catch {
    // 日志写失败不影响主流程
  }
}

/**
 * 授权变更审计：每次本地能力开关变化逐行 JSON 落盘到当天 audit 日志，
 * 记录时间、能力、新状态与变更来源（逐项切换 / 三档模式），供事后追溯。
 * @param capability 能力标识，如 tray、run-command
 * @param enabled 变更后的开关状态
 * @param via 变更来源，如 toggle 或 mode:full
 */
export function auditCapability(capability: string, enabled: boolean, via: string): void {
  try {
    appendFileSync(
      join(logsDir(), todayName('audit')),
      `${JSON.stringify({ time: new Date().toISOString(), capability, enabled, via })}\n`,
      'utf8',
    )
  } catch {
    // 审计写失败不阻断授权变更本身，但记一条错误日志
    logLine('error', `audit write failed: ${capability}`)
  }
}

/**
 * 日志滚动清理（启动时调用）：保留最近 30 天且总量上限 100MB，超限删最旧，
 * 当天正在写的 app 日志永不删除；具体筛选规则见 shared/logs 的 selectLogsToDelete。
 * @param nowMs 当前时间戳（毫秒），可注入以便测试
 */
export function cleanupLogs(nowMs: number = Date.now()): void {
  try {
    const dir = logsDir()
    // 收集全部 .log 文件的大小与修改时间，交给纯规则函数决定删哪些
    const files: LogFileInfo[] = readdirSync(dir)
      .filter((name) => name.endsWith('.log'))
      .map((name) => {
        const st = statSync(join(dir, name))
        return { name, size: st.size, mtimeMs: st.mtimeMs }
      })
    for (const name of selectLogsToDelete(files, nowMs, todayName('app'))) {
      unlinkSync(join(dir, name))
    }
  } catch (err) {
    logLine('warn', `log cleanup failed: ${String(err)}`)
  }
}

/**
 * 汇总全部本地日志为一段文本（导出日志、诊断报告用），按文件名排序、逐文件加分隔头。
 * @returns 拼接后的日志全文；无日志时为空字符串。注意：未脱敏，不得直接外发
 */
export function readAllLogs(): string {
  const dir = logsDir()
  if (!existsSync(dir)) return ''
  return readdirSync(dir)
    .filter((name) => name.endsWith('.log'))
    .sort()
    .map((name) => `===== ${name} =====\n${readFileSync(join(dir, name), 'utf8')}`)
    .join('\n')
}

/**
 * 取日志尾部并脱敏，供诊断报告发送：只取最近一段控制体积，
 * 并去掉邮箱、令牌样字符串与用户主目录路径。
 * @param maxChars 最多取的字符数（从尾部截取，默认 20 万）
 * @returns 脱敏后的日志文本，可安全外发
 */
export function desensitizedLogTail(maxChars = 200_000): string {
  const all = readAllLogs()
  return desensitizeLog(all.slice(-maxChars), homedir())
}

/** 一次本地能力执行的审计记录：只记能力/动作/成败与摘要，绝不记文件内容、请求体与请求头 */
export interface LocalExecutionAudit {
  /** 能力标识，如 read-workspace、run-command */
  capability: string
  /** 动作名，如 list/read/write/run/request */
  action: string
  /** 是否成功（用户取消与拒绝均为 false） */
  ok: boolean
  /** 摘要：相对路径/命令原文（截断）/目标 origin 与状态码等 */
  detail: string
}

/**
 * 本地能力执行审计：每次读/写/命令/本地网络执行逐行 JSON 落盘到当天 audit 日志，
 * 与授权变更审计同文件，供事后追溯「何时执行了什么、成功还是被取消」。
 * @param record 本次执行记录，detail 不得含文件内容与凭据
 */
export function auditLocalExecution(record: LocalExecutionAudit): void {
  try {
    appendFileSync(
      join(logsDir(), todayName('audit')),
      `${JSON.stringify({ time: new Date().toISOString(), kind: 'execution', ...record })}\n`,
      'utf8',
    )
  } catch {
    logLine('error', `execution audit write failed: ${record.capability}/${record.action}`)
  }
}
