/**
 * 企业资料解析与摘要状态助手测试：钉死轮询判断、摘要徽标、失败代码
 * 映射与重新处理可用性口径（契约 docs/api/paths/knowledge.yaml），
 * 防止改徽标/轮询逻辑时悄悄偏离契约（如摘要完成徽标不消失、
 * 解析中重复触发重新处理）。
 */
import { describe, expect, it } from 'vitest'
import {
  canReprocessParse,
  canReprocessSummary,
  documentNeedsPolling,
  failureCodeKey,
  isRetryableFailure,
  summaryBadge,
} from '../src/renderer/lib/documentStatus'

// 轮询判断：待解析/解析中必轮询，就绪看摘要，失败与完成停
describe('documentNeedsPolling', () => {
  it('待解析与解析中需要轮询', () => {
    expect(documentNeedsPolling('pending_parse', 'pending')).toBe(true)
    expect(documentNeedsPolling('processing', 'pending')).toBe(true)
  })
  it('就绪但摘要待生成/生成中继续轮询，摘要完成/失败停', () => {
    expect(documentNeedsPolling('ready', 'pending')).toBe(true)
    expect(documentNeedsPolling('ready', 'generating')).toBe(true)
    expect(documentNeedsPolling('ready', 'done')).toBe(false)
    expect(documentNeedsPolling('ready', 'failed')).toBe(false)
  })
  it('解析失败不轮询，等管理员手动重新处理', () => {
    expect(documentNeedsPolling('failed', 'pending')).toBe(false)
  })
})

// 摘要徽标：只在就绪后展示，生成中带 x/y，完成消失，总数为 0 不画空徽标
describe('summaryBadge', () => {
  // doc：构造资料状态片段的助手，缺省为就绪且摘要生成中 20/62
  const doc = (patch: Partial<Parameters<typeof summaryBadge>[0]>) => ({
    status: 'ready' as const,
    summaryStatus: 'generating' as const,
    summaryDoneCount: 20,
    summaryTotalCount: 62,
    ...patch,
  })
  it('就绪且摘要生成中显示 x/y 进度', () => {
    expect(summaryBadge(doc({}))).toEqual({ kind: 'generating', done: 20, total: 62 })
    expect(summaryBadge(doc({ summaryStatus: 'pending', summaryDoneCount: 0 }))).toEqual({
      kind: 'generating',
      done: 0,
      total: 62,
    })
  })
  it('摘要完成徽标消失，摘要失败显示失败徽标', () => {
    expect(summaryBadge(doc({ summaryStatus: 'done', summaryDoneCount: 62 }))).toBeNull()
    expect(summaryBadge(doc({ summaryStatus: 'failed' }))).toEqual({ kind: 'failed' })
  })
  it('未就绪不叠加摘要徽标，总数为 0 不画空徽标', () => {
    expect(summaryBadge(doc({ status: 'processing' }))).toBeNull()
    expect(summaryBadge(doc({ summaryTotalCount: 0, summaryDoneCount: 0 }))).toBeNull()
  })
})

// 失败代码映射：十项各有语言包键，未知代码回落 null；可重试五项判定
describe('failureCodeKey / isRetryableFailure', () => {
  it('十项失败代码都有映射键', () => {
    // codes：契约十项失败代码全量
    const codes = [
      'FILE_CORRUPTED',
      'FILE_ENCRYPTED',
      'FORMAT_UNSUPPORTED',
      'FILE_TOO_LARGE',
      'PAGE_LIMIT_EXCEEDED',
      'PARSE_TIMEOUT',
      'PARSE_SERVICE_UNAVAILABLE',
      'DOWNLOAD_FAILED',
      'RESOURCE_EXHAUSTED',
      'UNKNOWN_INTERNAL',
    ]
    for (const code of codes) expect(failureCodeKey(code)).toMatch(/^admin\.lib\.failure/)
  })
  it('未知代码与空值返回 null，不原样展示机器代码', () => {
    expect(failureCodeKey('SOMETHING_NEW')).toBeNull()
    expect(failureCodeKey(null)).toBeNull()
    expect(failureCodeKey(undefined)).toBeNull()
  })
  it('服务与资源类五项可重试，文件本身问题五项不可重试', () => {
    expect(isRetryableFailure('PARSE_TIMEOUT')).toBe(true)
    expect(isRetryableFailure('RESOURCE_EXHAUSTED')).toBe(true)
    expect(isRetryableFailure('FILE_ENCRYPTED')).toBe(false)
    expect(isRetryableFailure('FILE_CORRUPTED')).toBe(false)
    expect(isRetryableFailure(null)).toBe(false)
  })
})

// 重新处理可用性：整份解析看状态与隔离，只补摘要还看摘要状态与元素总数
describe('canReprocessParse / canReprocessSummary', () => {
  it('整份重新解析：就绪/失败可，待解析/解析中/隔离不可', () => {
    expect(canReprocessParse({ status: 'ready', quarantined: false })).toBe(true)
    expect(canReprocessParse({ status: 'failed', quarantined: false })).toBe(true)
    expect(canReprocessParse({ status: 'pending_parse', quarantined: false })).toBe(false)
    expect(canReprocessParse({ status: 'processing', quarantined: false })).toBe(false)
    expect(canReprocessParse({ status: 'failed', quarantined: true })).toBe(false)
  })
  it('只补摘要：就绪且有图片表格、摘要未生成中才可', () => {
    // base：就绪、未隔离、摘要失败、62 个待摘要元素的资料片段
    const base = {
      status: 'ready' as const,
      quarantined: false,
      summaryStatus: 'failed' as const,
      summaryTotalCount: 62,
    }
    expect(canReprocessSummary(base)).toBe(true)
    expect(canReprocessSummary({ ...base, summaryStatus: 'done' })).toBe(true)
    expect(canReprocessSummary({ ...base, summaryStatus: 'generating' })).toBe(false)
    expect(canReprocessSummary({ ...base, summaryTotalCount: 0 })).toBe(false)
    expect(canReprocessSummary({ ...base, status: 'processing' })).toBe(false)
    expect(canReprocessSummary({ ...base, quarantined: true })).toBe(false)
  })
})
