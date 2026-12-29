/**
 * 管理统计域纯逻辑测试：默认日期范围（最近 30 天含今天、跨月跨年）、
 * 日期范围校验、CSV 导出文件名、审计动作编码到语言包键映射
 * （已知编码取词、未知编码回落原样展示）与查询串拼装（空筛选不传）。
 */
import { describe, expect, it } from 'vitest'
import {
  AUDIT_ACTION_OPTIONS,
  auditActionLabelKey,
  buildAdminQuery,
  defaultStatsDateRange,
  isValidDateRange,
  statsExportFilename,
} from '../src/renderer/lib/api/admin'

describe('defaultStatsDateRange', () => {
  it('最近 30 天含今天：结束为基准日，起始往前 29 天', () => {
    // range：以 2026-12-28 为基准日的默认统计区间
    const range = defaultStatsDateRange(new Date(2026, 11, 28))
    expect(range).toEqual({ from: '2026-11-29', to: '2026-12-28' })
  })

  it('跨年时起始日期落到上一年', () => {
    // range：以 2027-01-05 为基准日的默认统计区间
    const range = defaultStatsDateRange(new Date(2027, 0, 5))
    expect(range).toEqual({ from: '2026-12-07', to: '2027-01-05' })
  })
})

describe('isValidDateRange', () => {
  it('起始不晚于结束、或任一为空（不限）时合法', () => {
    expect(isValidDateRange('2026-12-01', '2026-12-28')).toBe(true)
    expect(isValidDateRange('2026-12-28', '2026-12-28')).toBe(true)
    expect(isValidDateRange('', '2026-12-28')).toBe(true)
    expect(isValidDateRange('2026-12-01', '')).toBe(true)
    expect(isValidDateRange('', '')).toBe(true)
  })

  it('起始晚于结束时不合法，页面应提示且不发请求', () => {
    expect(isValidDateRange('2026-12-28', '2026-12-01')).toBe(false)
  })
})

describe('statsExportFilename', () => {
  it('带统计区间的 CSV 文件名', () => {
    expect(statsExportFilename('2026-11-29', '2026-12-28')).toBe(
      'savawork-usage-2026-11-29_2026-12-28.csv',
    )
  })

  it('区间不完整时文件名不带区间', () => {
    expect(statsExportFilename('', '')).toBe('savawork-usage.csv')
    expect(statsExportFilename('2026-11-29', '')).toBe('savawork-usage.csv')
  })
})

describe('auditActionLabelKey', () => {
  it('已知动作编码映射到语言包键', () => {
    expect(auditActionLabelKey('document.delete')).toBe('admin.audit.opDeleteDoc')
    expect(auditActionLabelKey('access.approve')).toBe('admin.audit.opApprove')
    expect(auditActionLabelKey('stats.export')).toBe('admin.audit.opExport')
    expect(auditActionLabelKey('low_score.handle')).toBe('admin.audit.opHandleLow')
  })

  it('筛选下拉的每个动作编码都有文案映射', () => {
    for (const action of AUDIT_ACTION_OPTIONS) {
      expect(auditActionLabelKey(action), action).not.toBeNull()
    }
  })

  it('未知新动作编码返回 null，界面原样展示编码不丢信息', () => {
    expect(auditActionLabelKey('future.action')).toBeNull()
  })
})

describe('buildAdminQuery', () => {
  it('空串与 undefined 的筛选不传，数字转字符串', () => {
    // query：含空筛选的查询串，只保留有效参数
    const query = buildAdminQuery({
      from: '2026-12-01',
      to: '',
      action: undefined,
      page: 2,
      pageSize: 20,
    })
    expect(query).toBe('from=2026-12-01&page=2&pageSize=20')
  })

  it('无有效参数时返回空串', () => {
    expect(buildAdminQuery({ from: '', to: undefined })).toBe('')
  })
})
