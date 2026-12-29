/**
 * 本地能力执行纯规则（主进程 / 渲染进程共享，可单测、无文件与网络 IO）：
 * 工作区相对路径规范化、本地网络地址限定、命令与输出上限钳制。
 * 真正的文件读写、命令运行与网络请求在主进程 main/local-exec.ts，
 * 本文件只负责「许不许、怎么算」的确定性判断，方便用测试钉死安全边界。
 */

/** 工作区单文件读取上限（字节）：文本类交付物足够，超限明确报错不截断冒充全文 */
export const WORKSPACE_READ_MAX_BYTES = 2 * 1024 * 1024
/** 工作区单文件写入上限（字节）：防止一次写入撑爆磁盘或把大二进制塞进文本通道 */
export const WORKSPACE_WRITE_MAX_BYTES = 5 * 1024 * 1024
/** 工作区目录列表单次返回上限（条）：超大目录只返回前若干条并标记截断 */
export const WORKSPACE_LIST_MAX_ENTRIES = 500
/** 本地命令默认超时（秒）：超时强制结束进程组，避免命令挂死占用 */
export const COMMAND_DEFAULT_TIMEOUT_SECONDS = 60
/** 本地命令超时上限（秒）：调用方传更大值也会被钳制到这里 */
export const COMMAND_MAX_TIMEOUT_SECONDS = 120
/** 本地命令标准输出/错误各自保留上限（字符）：超限截断并标记，防日志与上下文爆炸 */
export const COMMAND_OUTPUT_MAX_CHARS = 100_000
/** 本地网络响应体保留上限（字符）：超限截断并标记 */
export const LOCAL_NETWORK_BODY_MAX_CHARS = 200_000
/** 本地网络请求超时（毫秒）：内网服务无响应时明确失败，不无限等待 */
export const LOCAL_NETWORK_TIMEOUT_MS = 15_000

/**
 * 规范化工作区相对路径：只接受工作区内的相对路径。
 * 拒绝绝对路径（POSIX / 开头、Windows 盘符、UNC）、空字节与 .. 穿越段；
 * 反斜杠统一转正斜杠，. 与空段丢弃。返回空字符串表示工作区根目录本身。
 * 注意：这里只做词面校验，符号链接指向工作区外的情形由主进程真实路径复核。
 * @param input 调用方传入的相对路径，可为任意值（IPC 入参不可信）
 * @returns 规范化后的相对路径（正斜杠分隔）；非法时返回 null
 */
export function normalizeWorkspaceRelativePath(input: unknown): string | null {
  if (typeof input !== 'string') return null
  // raw：去掉首尾空白后的原始路径，空字节直接拒绝（防截断绕过）
  const raw = input.trim()
  if (raw.includes('\0')) return null
  if (raw === '' || raw === '.') return ''
  // 绝对路径一律拒绝：调用方只能用相对工作区的路径，不能指定任意位置
  if (raw.startsWith('/') || raw.startsWith('\\') || /^[a-zA-Z]:[\\/]/.test(raw)) return null
  // segments：逐段检查后的合法路径段；出现 .. 说明想穿越出工作区，整单拒绝
  const segments: string[] = []
  for (const seg of raw.replaceAll('\\', '/').split('/')) {
    if (seg === '' || seg === '.') continue
    if (seg === '..') return null
    segments.push(seg)
  }
  return segments.join('/')
}

/**
 * 判断 IPv4 地址是否为私网/本机/链路本地地址（本地网络能力的允许范围）。
 * 允许：10/8、172.16/12、192.168/16、127/8 回环、169.254/16 链路本地、100.64/10 运营商级 NAT（组网工具常用）。
 * @param host 待判断的主机名或 IP 字符串
 * @returns 是私网/本机 IPv4 时为 true，公网或非法格式为 false
 */
export function isPrivateIpv4(host: string): boolean {
  // parts：四段十进制数，任一段非法或越界即不是合法 IPv4
  const parts = host.split('.')
  if (parts.length !== 4) return false
  const nums = parts.map((p) => (/^\d{1,3}$/.test(p) ? Number(p) : NaN))
  if (nums.some((n) => Number.isNaN(n) || n > 255)) return false
  const [a, b] = nums as [number, number, number, number]
  if (a === 10 || a === 127) return true
  if (a === 172 && b >= 16 && b <= 31) return true
  if (a === 192 && b === 168) return true
  if (a === 169 && b === 254) return true
  if (a === 100 && b >= 64 && b <= 127) return true
  return false
}

/**
 * 判断主机是否为本地网络目标：localhost、.local 内网域名、私网/本机 IP。
 * 公网域名一律不算——本地网络能力只访问内网，联网搜索走服务端智能搜索，不走这里。
 * IPv6 只放行回环 ::1、唯一本地 fc00::/7 与链路本地 fe80::/10。
 * @param hostname URL 解析出的主机名（已小写、IPv6 不带方括号）
 * @returns 属于本地网络范围时为 true
 */
export function isLocalNetworkHost(hostname: string): boolean {
  // host：统一小写并去掉末尾点（example.local. 与 example.local 等价）
  const host = hostname.toLowerCase().replace(/\.$/, '')
  if (host === 'localhost' || host.endsWith('.local')) return true
  if (isPrivateIpv4(host)) return true
  // IPv6：回环、唯一本地（fc/fd 开头）、链路本地（fe8/fe9/fea/feb 开头）
  if (host === '::1') return true
  if (/^f[cd][0-9a-f]{0,2}:/.test(host)) return true
  if (/^fe[89ab][0-9a-f]?:/.test(host)) return true
  return false
}

/**
 * 校验本地网络请求 URL：只许 http/https、目标必须是本地网络地址、
 * 不许 URL 内嵌账号密码（凭据应走请求头且不进审计日志）。
 * @param input 调用方传入的 URL 字符串，可为任意值
 * @returns 校验通过的 URL 对象；不通过返回 null
 */
export function parseLocalNetworkUrl(input: unknown): URL | null {
  if (typeof input !== 'string' || !input.trim()) return null
  let url: URL
  try {
    url = new URL(input.trim())
  } catch {
    return null
  }
  if (url.protocol !== 'http:' && url.protocol !== 'https:') return null
  if (url.username || url.password) return null
  if (!isLocalNetworkHost(url.hostname)) return null
  return url
}

/**
 * 钳制命令超时秒数：非法值回落默认，合法值限制在 1 秒到上限之间。
 * @param input 调用方传入的超时秒数，可为任意值
 * @returns 实际生效的超时秒数（整数）
 */
export function clampCommandTimeoutSeconds(input: unknown): number {
  if (typeof input !== 'number' || !Number.isFinite(input)) {
    return COMMAND_DEFAULT_TIMEOUT_SECONDS
  }
  return Math.min(COMMAND_MAX_TIMEOUT_SECONDS, Math.max(1, Math.floor(input)))
}

/**
 * 截断过长文本并报告是否截断：命令输出与网络响应体共用，防止超大内容
 * 撑爆 IPC 与模型上下文；截断必须如实标记，不冒充完整内容。
 * @param text 原始文本
 * @param maxChars 保留上限（字符）
 * @returns 截断后文本与是否发生截断
 */
export function truncateText(
  text: string,
  maxChars: number,
): { text: string; truncated: boolean } {
  if (text.length <= maxChars) return { text, truncated: false }
  return { text: text.slice(0, maxChars), truncated: true }
}
