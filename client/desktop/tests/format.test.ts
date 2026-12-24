/**
 * 列表时间格式化测试：钉死「今天/昨天/完整日期」三种展示形态与零填充格式，
 * 防止改格式化逻辑时悄悄改变列表时间文案。用固定基准时刻注入 now，
 * 使断言不随运行日期变化、任何时候跑结果一致。
 */
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { i18n } from '../src/renderer/i18n'
import { formatListTime } from '../src/renderer/lib/format'

// formatListTime 的三种相对日分支各一条用例，覆盖全部返回形态
describe('formatListTime', () => {
  // 相对日文案随界面语言变化：用例固定中文断言，跑前切到中文、跑后恢复，
  // 避免测试结果随运行机器的系统语言漂移
  beforeAll(() => {
    i18n.global.locale.value = 'zh-CN'
  })
  afterAll(() => {
    i18n.global.locale.value = 'en-US'
  })
  // now：固定基准时刻 2026-12-24 15:00（月份参数 11 表示 12 月），各用例相对它构造日期
  const now = new Date(2026, 11, 24, 15, 0, 0)
  // 同一自然日只标「今天」加时分秒，列表里扫一眼知是今日动态
  it('今天带时分秒', () => {
    expect(formatListTime(new Date(2026, 11, 24, 14, 32, 8), now)).toBe('今天 14:32:08')
  })
  // 前一自然日标「昨天」，且按自然日而非 24 小时内判定
  it('昨天带时分秒', () => {
    expect(formatListTime(new Date(2026, 11, 23, 16, 20, 35), now)).toBe('昨天 16:20:35')
  })
  // 英文界面下相对日说法随语言切换（Today/Yesterday），时分秒格式不变
  it('英文界面相对日随语言', () => {
    i18n.global.locale.value = 'en-US'
    expect(formatListTime(new Date(2026, 11, 24, 14, 32, 8), now)).toBe('Today 14:32:08')
    expect(formatListTime(new Date(2026, 11, 23, 16, 20, 35), now)).toBe('Yesterday 16:20:35')
    i18n.global.locale.value = 'zh-CN'
  })
  // 更早的给完整年月日，并验证月/日/时分秒零填充（09:15:42 而非 9:15:42）
  it('更久为完整日期时分秒', () => {
    expect(formatListTime(new Date(2026, 11, 21, 9, 15, 42), now)).toBe('2026-12-21 09:15:42')
  })
})
