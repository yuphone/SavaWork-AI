/**
 * 管理统计域纯逻辑测试：默认日期范围（最近 30 天含今天、跨月跨年）、
 * 日期范围校验、CSV 导出文件名、审计动作编码到语言包键映射
 * （已知编码取词、未知编码回落原样展示）与查询串拼装（空筛选不传）。
 */
import { describe, expect, it } from 'vitest'
import {
  AUDIT_ACTION_OPTIONS,
  auditActionLabelKey,
  auditTargetRawText,
  buildAdminQuery,
  formatAuditTarget,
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

describe('formatAuditTarget', () => {
  it('资料重新处理只补摘要，不露英文键', () => {
    expect(
      formatAuditTarget(
        {
          action: 'knowledge.document_reprocess',
          targetType: 'document',
          targetId: 'doc_1',
          targetName: 'FX3U系列硬件手册.pdf',
          detail: 'scope=summary',
        },
        'zh-CN',
      ),
    ).toBe('FX3U系列硬件手册.pdf：只补摘要')
  })

  it('查看员工对话显示所属员工与消息数，去掉用户标识', () => {
    expect(
      formatAuditTarget(
        {
          action: 'admin.conversation_view',
          targetType: 'conversation',
          targetName: '新任务',
          detail: 'ownerUserId=usr_1；ownerName=张管理；messageCount=0',
        },
        'zh-CN',
      ),
    ).toBe('新任务：所属员工：张管理，消息 0 条')
  })

  it('解析成功显示档位页数耗时元素与摘要进度，去掉标识与版本号', () => {
    expect(
      formatAuditTarget(
        {
          action: 'knowledge.parse_succeeded',
          targetType: 'document',
          targetId: 'doc_1',
          detail:
            'taskId=tsk_1；version=1；tier=basic；mineruVersion=4.5.4；pageCount=16；' +
            'elementCount=820；durationMs=29918；summaryDoneCount=0；summaryTotalCount=106',
        },
        'zh-CN',
      ),
    ).toBe('资料解析：基础档，16 页，820 个元素，耗时 30 秒，摘要 0/106')
  })

  it('解析开始的选档原因含分号不截断，尝试次数人话', () => {
    expect(
      formatAuditTarget(
        {
          action: 'knowledge.parse_started',
          targetType: 'document',
          detail:
            'tier=basic；tierReason=混合版或信号不足 PDF；文字信号偏弱，保守建议 basic 档；attemptCount=2',
        },
        'zh-CN',
      ),
    ).toBe('资料解析：基础档，选档原因：混合版或信号不足 PDF；文字信号偏弱，保守建议 basic 档，第 2 次尝试')
  })

  it('无名称无详情时用对象类型人话兜底，不拼标识', () => {
    expect(
      formatAuditTarget({ action: 'auth.login', targetType: 'user', targetId: 'usr_1' }, 'zh-CN'),
    ).toBe('员工账号')
    expect(formatAuditTarget({ action: 'x' }, 'zh-CN')).toBe('—')
  })

  it('英文界面给英文说法，未知键原样保留', () => {
    expect(
      formatAuditTarget(
        { action: 'knowledge.document_reprocess', targetName: 'a.pdf', detail: 'scope=both' },
        'en-US',
      ),
    ).toBe('a.pdf: Re-parse and summaries')
    expect(
      formatAuditTarget({ action: 'x', targetName: 'a', detail: 'futureKey=1' }, 'zh-CN'),
    ).toBe('a：futureKey=1')
  })

  it('原始值悬停保留标识与 detail 原文', () => {
    expect(
      auditTargetRawText({
        action: 'knowledge.parse_succeeded',
        targetType: 'document',
        targetId: 'doc_1',
        detail: 'tier=basic',
      }),
    ).toBe('document doc_1 · tier=basic')
  })
})
