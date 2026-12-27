/**
 * 企业资料解析与摘要状态的纯逻辑助手：资料库列表徽标、轮询判断、
 * 失败代码文案映射与重新处理可用性，口径按契约
 * docs/api/paths/knowledge.yaml（Document 新字段、parse-status、
 * reprocess 的 scope）与 docs/serve/mineru-integration-plan.md。
 *
 * 本文件不发请求、不取词：只返回状态判断与 i18n 键名，页面拿键名
 * 经 useI18n 取当前语言文案；纯函数便于单测（tests/document-status.test.ts）。
 */
import type {
  DocumentStatus,
  FailureCode,
  KnowledgeDocument,
  SummaryStatus,
} from './api/knowledge'

/**
 * 判断一份资料是否还需要轮询 parse-status：待解析、解析中要轮询；
 * 已就绪但图片表格摘要还在待生成/生成中也要轮询（徽标 x/y 实时刷新）；
 * 就绪且摘要完成/失败、解析失败都不再轮询（失败等管理员手动重新处理）。
 * @param status 解析状态（契约 Document.status）。
 * @param summaryStatus 摘要状态（契约 Document.summaryStatus）。
 * @returns true 表示仍在处理中、需要继续轮询。
 */
export function documentNeedsPolling(
  status: DocumentStatus,
  summaryStatus: SummaryStatus,
): boolean {
  if (status === 'pending_parse' || status === 'processing') return true
  return status === 'ready' && (summaryStatus === 'pending' || summaryStatus === 'generating')
}

/** 摘要徽标形态：generating 显示「摘要生成中 x/y」、failed 显示「摘要生成失败」；
 * 不需要徽标时为 null（摘要已完成徽标消失，见对接说明双透明口径）。 */
export type SummaryBadge =
  | {
      /** 徽标类型：摘要生成中，带已完成/总数进度。 */
      kind: 'generating'
      /** 摘要已完成元素数。 */
      done: number
      /** 需生成摘要的元素总数（图片加表格）。 */
      total: number
    }
  | {
      /** 徽标类型：摘要生成失败，管理员可只补摘要重新生成。 */
      kind: 'failed'
    }

/**
 * 计算资料的摘要徽标：只在资料已就绪（ready）时展示——解析未完成时
 * 摘要还没开始，状态徽标本身已说明进度，不叠加摘要徽标；
 * 就绪后摘要待生成/生成中显示 x/y（总数为 0 时不显示，无图片表格
 * 本就无摘要可生成），摘要失败显示失败徽标，摘要完成不显示。
 * @param doc 资料条目（只用 status 与摘要三字段）。
 * @returns 徽标形态；不需要展示时返回 null。
 */
export function summaryBadge(
  doc: Pick<KnowledgeDocument, 'status' | 'summaryStatus' | 'summaryDoneCount' | 'summaryTotalCount'>,
): SummaryBadge | null {
  if (doc.status !== 'ready') return null
  if (doc.summaryStatus === 'failed') return { kind: 'failed' }
  if (doc.summaryStatus === 'pending' || doc.summaryStatus === 'generating') {
    // total 为 0 说明没有图片表格元素，不画 x/0 的空徽标
    if (!doc.summaryTotalCount) return null
    return { kind: 'generating', done: doc.summaryDoneCount, total: doc.summaryTotalCount }
  }
  return null
}

/** 失败代码到语言包键名的映射（admin.lib.failure*）：十项与契约一一对应，
 * 中英文文案在 i18n/messages/admin.ts 同名键下维护。 */
const FAILURE_CODE_KEYS: Record<FailureCode, string> = {
  FILE_CORRUPTED: 'admin.lib.failureFileCorrupted',
  FILE_ENCRYPTED: 'admin.lib.failureFileEncrypted',
  FORMAT_UNSUPPORTED: 'admin.lib.failureFormatUnsupported',
  FILE_TOO_LARGE: 'admin.lib.failureFileTooLarge',
  PAGE_LIMIT_EXCEEDED: 'admin.lib.failurePageLimitExceeded',
  PARSE_TIMEOUT: 'admin.lib.failureParseTimeout',
  PARSE_SERVICE_UNAVAILABLE: 'admin.lib.failureParseServiceUnavailable',
  DOWNLOAD_FAILED: 'admin.lib.failureDownloadFailed',
  RESOURCE_EXHAUSTED: 'admin.lib.failureResourceExhausted',
  UNKNOWN_INTERNAL: 'admin.lib.failureUnknownInternal',
}

/** 可重试的失败代码（服务或资源问题）：解析超时、解析服务不可用、
 * 原文件下载失败、资源不足、未知内部错误；其余五项是文件本身问题，
 * 重新处理多半仍失败，须换文件（更新版本）。 */
const RETRYABLE_FAILURE_CODES: ReadonlySet<string> = new Set([
  'PARSE_TIMEOUT',
  'PARSE_SERVICE_UNAVAILABLE',
  'DOWNLOAD_FAILED',
  'RESOURCE_EXHAUSTED',
  'UNKNOWN_INTERNAL',
])

/**
 * 取失败代码对应的语言包键名：已知十项返回 admin.lib.failure* 键，
 * 未知代码或无代码返回 null，页面回落展示服务端 failureReason
 * 或通用失败文案，不把机器代码原样甩给管理员。
 * @param code 失败代码（契约 Document.failureCode），可空。
 * @returns 语言包键名；未知或为空时返回 null。
 */
export function failureCodeKey(code: string | null | undefined): string | null {
  if (!code) return null
  return FAILURE_CODE_KEYS[code as FailureCode] ?? null
}

/**
 * 判断失败是否值得直接重新处理：可重试五项返回 true；
 * 不可重试五项与未知代码返回 false（页面提示换文件或看原因）。
 * @param code 失败代码（契约 Document.failureCode），可空。
 * @returns true 表示可重试类失败。
 */
export function isRetryableFailure(code: string | null | undefined): boolean {
  return !!code && RETRYABLE_FAILURE_CODES.has(code)
}

/**
 * 判断能否整份重新解析（reprocess scope=parse）：已隔离资料不可
 * （服务端 409）；待解析队列中、解析中不可重复触发；就绪与失败
 * 都可（解析不理想时就绪资料也可整份重解析）。
 * @param doc 资料条目（只用 status 与 quarantined）。
 * @returns true 表示可触发整份重新解析。
 */
export function canReprocessParse(
  doc: Pick<KnowledgeDocument, 'status' | 'quarantined'>,
): boolean {
  if (doc.quarantined) return false
  return doc.status === 'ready' || doc.status === 'failed'
}

/**
 * 判断能否只补摘要（reprocess scope=summary）：已隔离不可；必须已
 * 解析就绪（没元素可补摘要时服务端无从下手）；摘要生成中不可重复
 * 触发（服务端 409）；没有图片表格元素（总数为 0）时无摘要可补，
 * 不展示入口；摘要待生成、失败、已完成都可重新生成。
 * @param doc 资料条目（只用 status、quarantined 与摘要两字段）。
 * @returns true 表示可触发只补摘要。
 */
export function canReprocessSummary(
  doc: Pick<KnowledgeDocument, 'status' | 'quarantined' | 'summaryStatus' | 'summaryTotalCount'>,
): boolean {
  if (doc.quarantined || doc.status !== 'ready') return false
  if (doc.summaryStatus === 'generating') return false
  return doc.summaryTotalCount > 0
}
