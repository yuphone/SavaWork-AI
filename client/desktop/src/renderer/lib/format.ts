/**
 * 时间文本格式化工具：列表与审计日志等处共用的本地时间展示格式。
 * 全部按本地时区输出、零填充到两位，保证同一列时间等宽对齐、肉眼可比；
 * 日期数字格式本身即产品约定（相对日/完整日期），相对日说法
 * （今天/昨天）按当前界面语言经 i18n 取词。
 */
import { i18n } from '@/i18n'

/**
 * 格式化列表时间：今天/昨天只标相对日加时分秒，更久显示完整日期加时分秒，
 * 让员工扫列表时先分清新旧、再看具体时刻。
 * @param d 要展示的时刻（如会话更新时间）。
 * @param now 判定「今天/昨天」的基准时刻，缺省为当前时间；可注入以便测试固定日期。
 * @returns 形如「今天 14:32:08」「昨天 16:20:35」或「2026-12-21 09:15:42」的文本。
 */
export function formatListTime(d: Date, now = new Date()): string {
  // pad：把一位数补零到两位（时/分/秒/月/日统一等宽）
  const pad = (n: number) => String(n).padStart(2, '0')
  // hms：目标时刻的时分秒部分，三种展示形态共用
  const hms = `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
  // day：把时刻截断到本地零点的时间戳，使相差天数按自然日而非 24 小时滚动计算
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime()
  // diff：基准日与目标日相差的自然天数；86400000 为一天的毫秒数，
  // 用 round 吸收夏令时切换日 23/25 小时带来的偏差
  const diff = Math.round((day(now) - day(d)) / 86400000)
  if (diff === 0) return `${i18n.global.t('chat.timeToday')} ${hms}`
  if (diff === 1) return `${i18n.global.t('chat.timeYesterday')} ${hms}`
  // 更久（含未来日期等异常情况）一律给完整日期，避免相对说法误导
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${hms}`
}

/**
 * 生成当前时刻的完整时间戳文本，供审计日志、消息时间等需要留痕的场景使用。
 * @returns 形如「2026-12-24 15:20:11」的本地时间文本（年月日 时分秒，均零填充）。
 */
export function nowStamp(): string {
  // d：调用瞬间的当前时刻，只取一次，保证日期与时分秒来自同一瞬间、不跨秒错位
  const d = new Date()
  // pad：把一位数补零到两位，与 formatListTime 保持同一等宽约定
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`
}

/**
 * 格式化 ISO 8601 时间为本地年月日时分展示（服务端 UTC 存储、界面本地时区显示）；
 * 解析失败原样返回，不吞数据。
 * @param iso 服务端 ISO 8601 带时区时间。
 * @returns 形如「2026-12-25 14:32」的本地时间文本。
 */
export function formatDateTime(iso: string): string {
  // d：解析后的本地时刻
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  // pad：一位数补零，保证列内等宽对齐
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

/**
 * 格式化 ISO 8601 时间为本地日期展示（授权到期日等）；解析失败原样返回。
 * @param iso 服务端 ISO 8601 带时区时间。
 * @returns 形如「2027-01-19」的本地日期文本。
 */
export function formatDateOnly(iso: string): string {
  return formatDateTime(iso).slice(0, 10)
}
