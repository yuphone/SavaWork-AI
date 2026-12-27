/**
 * 知识库/资料域 API 封装：企业资料上传、可见范围、版本、重新处理、下载与回收站。
 *
 * 接口与字段按契约 docs/api/paths/knowledge.yaml，统一经 apiFetch 发出
 * （自动带 access 令牌与 X-Client-Platform 来源端标记）；上传走 apiUpload 报真实进度，下载走 apiFetchBlob
 * 带令牌取文件流（a 标签直链带不了 Authorization 头）。
 * 页面只调这里的函数，不各自拼路径；出错抛 ApiError，页面常驻错误条提示，
 * 400/403/404/409 文案以服务端 message/details 为准（见 permissions 的 apiErrorMessage）。
 */
import { apiFetch, apiFetchBlob, apiUpload, type TransferProgressCallback } from './client'
import type { PageResult } from './permissions'

/** 单文件大小上限（字节）：200MB，与契约及服务端上限一致；超限前端先拦逐个提示。 */
export const MAX_DOCUMENT_SIZE = 200 * 1024 * 1024

/** 一期资料库允许上传的文件扩展名（小写不带点）：TXT、Word、PPT、PDF、Excel、Markdown 六类；
 * 同一类多种扩展名都收（Word .doc/.docx、PPT .ppt/.pptx、Excel .xls/.xlsx、Markdown .md/.markdown）。
 * 前端一期限制：选文件 accept 与提交前逐个校验都用本清单；服务端暂不改白名单，
 * 其可执行隔离只作防改后缀兜底。聊天框发文件询问不在此限（可执行文件允许发送、文本解读不执行）。 */
export const ALLOWED_DOCUMENT_EXTENSIONS = [
  'txt', 'doc', 'docx', 'ppt', 'pptx', 'pdf', 'xls', 'xlsx', 'md', 'markdown',
] as const
/** 文件选择框 accept 属性值：由允许扩展名清单生成，选文件时先过滤一层。 */
export const ALLOWED_DOCUMENT_ACCEPT = ALLOWED_DOCUMENT_EXTENSIONS.map((ext) => `.${ext}`).join(',')
/**
 * 判断文件名扩展名是否在一期资料库白名单内（大小写不敏感，无扩展名不通过）。
 * @param filename 文件名。
 * @returns true 允许上传，false 不合规须逐个提示失败。
 */
export function isAllowedDocumentFile(filename: string): boolean {
  // ext：小写扩展名（不带点），无点或点在末尾时为空串
  const ext = filename.includes('.') ? filename.split('.').pop()!.toLowerCase() : ''
  return (ALLOWED_DOCUMENT_EXTENSIONS as readonly string[]).includes(ext)
}

/** 可见范围类型（契约 VisibilityScope.type）：四档互斥，一份资料同一时刻只有一档。 */
export type VisibilityType = 'company' | 'roles' | 'users' | 'admin_only'

/** 可见范围（契约 VisibilityScope）：决定谁能在问答中引用、查看与下载这份资料。 */
export interface VisibilityScope {
  /** 范围类型：company 全公司、roles 指定部门角色、users 指定人、admin_only 仅管理员。 */
  type: VisibilityType
  /** 部门角色标识列表，type 为 roles 时必填且非空（任一角色成员可见）。 */
  roleIds?: string[]
  /** 员工标识列表，type 为 users 时必填且非空（名单内本人可见）。 */
  userIds?: string[]
}

/** 资料处理状态（契约 Document.status）：pending_parse 待解析为本期上传后状态。 */
export type DocumentStatus = 'pending_parse' | 'processing' | 'ready' | 'failed'

/** 图片与表格摘要状态（契约 Document.summaryStatus）：解析 ready 后后台异步补，
 * pending 待生成、generating 生成中、done 已完成、failed 生成失败；
 * 无图片表格的资料直接为 done、总数为 0。 */
export type SummaryStatus = 'pending' | 'generating' | 'done' | 'failed'

/** 实际解析档位（契约 Document.parseTier）：flash 快速、basic 基础、standard 标准；
 * 预检自动选档、管理员封顶，员工不选档；TXT/Markdown 原生解析为 flash。 */
export type ParseTier = 'flash' | 'basic' | 'standard'

/** 解析失败代码（契约 Document.failureCode）：共十项，前五项不可重试
 * （文件本身问题，换文件才行），后五项可重试（服务或资源问题）；
 * 前端按代码映射中英文文案，映射表见 lib/documentStatus。 */
export type FailureCode =
  | 'FILE_CORRUPTED'
  | 'FILE_ENCRYPTED'
  | 'FORMAT_UNSUPPORTED'
  | 'FILE_TOO_LARGE'
  | 'PAGE_LIMIT_EXCEEDED'
  | 'PARSE_TIMEOUT'
  | 'PARSE_SERVICE_UNAVAILABLE'
  | 'DOWNLOAD_FAILED'
  | 'RESOURCE_EXHAUSTED'
  | 'UNKNOWN_INTERNAL'

/** 重新处理范围（契约 reprocess 入参 scope）：parse 整份重新解析（缺省）、
 * summary 只补图片表格摘要不重解析、both 两者都做。 */
export type ReprocessScope = 'parse' | 'summary' | 'both'

/** 企业资料条目（契约 Document）：文件信息、处理状态与可见范围。 */
export interface KnowledgeDocument {
  /** 资料唯一标识，doc_ 前缀；详情/修改/删除/下载以此定位。 */
  id: string
  /** 资料名称，含扩展名；更新版本时随新文件变。 */
  name: string
  /** 当前版本文件大小，字节。 */
  size: number
  /** 分类，如制度、产品、财务；未分类时为 null 或缺省。 */
  category?: string | null
  /** 处理状态：pending_parse 待解析、processing 处理中、ready 可引用、failed 处理失败。 */
  status: DocumentStatus
  /** 失败原因，status 为 failed 时有，给管理员看并可重新处理。 */
  failureReason?: string | null
  /** 失败代码，status 为 failed 时有，机器可读共十项（见 FailureCode）；
   * 前端按代码映射中英文文案，failureReason 作补充说明。 */
  failureCode?: FailureCode | string | null
  /** 实际解析档位，解析完成后有（见 ParseTier）；未解析时缺省或为 null。 */
  parseTier?: ParseTier | null
  /** 解析出页数，解析完成后有；无分页格式为 0 或缺省。 */
  pageCount?: number | null
  /** 解析元素总数（标题、段落、表格、图片、公式），解析完成后有。 */
  elementCount?: number | null
  /** 图片与表格摘要状态（契约必填）：ready 后后台异步补，生成完资料库徽标消失。 */
  summaryStatus: SummaryStatus
  /** 摘要已完成元素数，与 summaryTotalCount 组成「摘要生成中 x/y」徽标。 */
  summaryDoneCount: number
  /** 需生成摘要的元素总数（图片加表格），解析完成后确定。 */
  summaryTotalCount: number
  /** 当前版本解析完成时间，ISO 8601 带时区；未解析完成时缺省或为 null。 */
  parsedAt?: string | null
  /** 是否隔离（契约 Document.quarantined）：true 为可执行等文件隔离存放，
   * 不解析、不进 AI 上下文，仅管理员可查看与下载，重新处理不可用。 */
  quarantined: boolean
  /** 切分片段数，解析完成后有，反映资料被拆成多少可检索片段。 */
  chunkCount?: number | null
  /** 版本号，从 1 起，每次更新版本加一。 */
  version: number
  /** 可见范围完整结构（含 roleIds/userIds 名单），前端映射角色/员工名展示。 */
  visibility: VisibilityScope
  /** 上传人引用。 */
  uploadedBy: {
    /** 上传人标识。 */
    id: string
    /** 上传人当前姓名（改名后展示新名）。 */
    name: string
  }
  /** 上传时间，ISO 8601 带时区。 */
  uploadedAt: string
  /** 最近更新时间（改信息、更新版本、改范围都刷新），ISO 8601 带时区。 */
  updatedAt: string
  /** 上传来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform: 'desktop' | 'web' | 'mobile'
}

/**
 * 把查询参数拼成 query string：空值（undefined/空串）不带，避免服务端把空串当筛选值。
 * @param params 参数表，值可为字符串、数字或空。
 * @returns 以 ? 开头的查询串；无有效参数时为空串。
 */
function query(params: Record<string, string | number | undefined>): string {
  // search：URLSearchParams 负责编码关键词、分类等含特殊字符的值
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  // text：拼好的参数串（不带问号），为空表示无参数
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** 资料列表查询参数（GET /documents，管理员）。 */
export interface DocumentQuery {
  /** 按处理状态筛选；不传为全部状态。 */
  status?: DocumentStatus
  /** 按分类筛选；不传为全部分类。 */
  category?: string
  /** 按可见范围类型筛选；不传为全部范围。 */
  visibilityType?: VisibilityType
  /** 名称搜索关键词；不传为不搜索。 */
  keyword?: string
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}

/**
 * 资料列表（GET /documents，管理员）：状态、分类、可见范围筛选与名称搜索，页码分页，
 * 默认按更新时间倒序；已逻辑删除的资料不出现。员工无此入口，不暴露全公司文档名。
 * @param params 查询参数，见 DocumentQuery。
 * @returns 本页资料与分页信息。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 服务端不可达。
 */
export async function listDocuments(params: DocumentQuery): Promise<PageResult<KnowledgeDocument>> {
  return apiFetch<PageResult<KnowledgeDocument>>(`/documents${query({ ...params })}`)
}

/**
 * 上传资料（POST /documents，管理员）：单文件接口，多文件由页面逐个依次调用，
 * 成功保留、失败逐个提示不整批回滚。一期只允许 TXT/Word/PPT/PDF/Excel/Markdown（前端白名单校验），单文件上限 200MB（页面先校验大小），
 * 可执行文件服务端隔离存放不执行（返回 quarantined 为 true、不排解析任务）；
 * 正常文件上传后状态为 pending_parse 待解析并排解析任务。
 * @param file 要上传的原文件。
 * @param visibility 可见范围（必填）：roles/users 档名单必须非空，页面先校验、服务端再校验。
 * @param category 分类，可选；空串按未分类处理不传，填写即建新分类。
 * @param onProgress 可选上传进度回调（浏览器实测已发送字节），页面逐文件显示进度条。
 * @returns 已创建的资料，version 为 1、status 为 pending_parse；
 *          隔离文件 quarantined 为 true，页面须明示隔离影响。
 * @throws ApiError：400 未选范围/名单不合法/超大小（details 指出问题）、403 非管理员。
 */
export async function uploadDocument(
  file: File,
  visibility: VisibilityScope,
  category?: string,
  onProgress?: TransferProgressCallback,
): Promise<KnowledgeDocument> {
  // form：multipart 表单；visibility 按契约是 JSON 字符串，category 可选
  const form = new FormData()
  form.append('file', file)
  form.append('visibility', JSON.stringify(visibility))
  if (category?.trim()) form.append('category', category.trim())
  return apiUpload<KnowledgeDocument>('/documents', form, 'POST', onProgress)
}

/**
 * 资料分类列表（GET /documents/categories，管理员）：已有分类去重列表，
 * 供上传与筛选选择，也可输入新分类。
 * @returns 分类名称列表。
 * @throws ApiError：401 登录失效、403 非管理员。
 */
export async function listDocumentCategories(): Promise<string[]> {
  // result：契约返回 { items } 包裹的分类名列表
  const result = await apiFetch<{ items: string[] }>('/documents/categories')
  return result.items
}

/**
 * 资料详情（GET /documents/{documentId}）：管理员或有可见权限的员工可看；
 * 无权与不存在同为 404，不暴露资料存在。
 * @param documentId 资料标识。
 * @returns 资料详情。
 * @throws ApiError：404 不存在或无权查看、401 登录失效。
 */
export async function getDocument(documentId: string): Promise<KnowledgeDocument> {
  return apiFetch<KnowledgeDocument>(`/documents/${encodeURIComponent(documentId)}`)
}

/** 修改资料入参（PATCH /documents/{documentId}）：未传字段不改。 */
export interface UpdateDocumentInput {
  /** 资料名称，1-500 字；不传不改。 */
  name?: string
  /** 分类：传空字符串清空、不传不动（契约口径）。 */
  category?: string
  /** 可见范围：整体替换名单，改完立即按新范围判权；不传不改。 */
  visibility?: VisibilityScope
}

/**
 * 修改资料信息（PATCH /documents/{documentId}，管理员）：改名称、分类或可见范围。
 * @param documentId 资料标识。
 * @param patch 要改的字段，见 UpdateDocumentInput。
 * @returns 修改后的资料。
 * @throws ApiError：400 名单不合法（details 指出问题 ID）、404 资料不存在、403 非管理员。
 */
export async function updateDocument(
  documentId: string,
  patch: UpdateDocumentInput,
): Promise<KnowledgeDocument> {
  return apiFetch<KnowledgeDocument>(`/documents/${encodeURIComponent(documentId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除资料（DELETE /documents/{documentId}，管理员）：删除进回收站，
 * 删除后用户与 AI 不可见不可检索；回收站保留 30 天，期间可恢复，
 * 到期自动物理删除，也可手动立即物理删除（见 listRecycleBin/restoreDocument/purgeDocument）；
 * 重复删除返回 404。
 * @param documentId 资料标识。
 * @throws ApiError：404 资料不存在或已删除、403 非管理员。
 */
export async function deleteDocument(documentId: string): Promise<void> {
  await apiFetch<void>(`/documents/${encodeURIComponent(documentId)}`, { method: 'DELETE' })
}

/**
 * 更新资料版本（PUT /documents/{documentId}/content，管理员）：上传新文件替换内容，
 * 版本号加一，名称与文件类型都可换、名称随新文件变，状态回待解析并重新排解析任务；
 * 旧版本逻辑保留可追溯。一期只允许 TXT/Word/PPT/PDF/Excel/Markdown（前端白名单校验），单文件上限 200MB（页面先校验大小）。
 * @param documentId 资料标识。
 * @param file 新版本原文件。
 * @param onProgress 可选上传进度回调，页面在资料库上方显示进度条。
 * @returns 更新后的资料（新版本号、待解析状态）。
 * @throws ApiError：400 超大小、404 资料不存在、403 非管理员。
 */
export async function updateDocumentContent(
  documentId: string,
  file: File,
  onProgress?: TransferProgressCallback,
): Promise<KnowledgeDocument> {
  // form：multipart 表单，只带新版本文件，字段名 file 与契约一致
  const form = new FormData()
  form.append('file', file)
  return apiUpload<KnowledgeDocument>(
    `/documents/${encodeURIComponent(documentId)}/content`,
    form,
    'PUT',
    onProgress,
  )
}

/**
 * 重新处理资料（POST /documents/{documentId}/reprocess，管理员）：
 * scope 为 parse/both 时状态回待解析重新解析，scope 为 summary 时不重解析、
 * 只对图片与表格元素重新生成摘要（资料保持 ready、摘要状态回 generating）；
 * 已在待解析队列、处理中、摘要生成中（scope 为 summary 时）或已隔离返回 409，
 * 文案以服务端 message 为准。自动重试不占手动次数，手动不限次数。
 * @param documentId 资料标识。
 * @param scope 重新处理范围，缺省 parse 整份重新解析。
 * @returns 重新处理已开始的资料（新状态以服务端为准）。
 * @throws ApiError：409 已在队列/处理中/摘要生成中/已隔离、404 资料不存在、403 非管理员。
 */
export async function reprocessDocument(
  documentId: string,
  scope: ReprocessScope = 'parse',
): Promise<KnowledgeDocument> {
  return apiFetch<KnowledgeDocument>(`/documents/${encodeURIComponent(documentId)}/reprocess`, {
    method: 'POST',
    body: JSON.stringify({ scope }),
  })
}

/** 资料解析与摘要进度（契约 DocumentParseStatus）：当前版本的解析任务与摘要状态汇总，
 * 供资料库列表徽标与详情轮询使用。 */
export interface DocumentParseStatus {
  /** 资料唯一标识。 */
  documentId: string
  /** 当前版本号，从 1 起。 */
  version: number
  /** 解析状态：pending_parse 待解析、processing 处理中、ready 可引用、failed 处理失败。 */
  status: DocumentStatus
  /** 实际解析档位，开始解析后有：flash、basic、standard。 */
  parseTier?: ParseTier | null
  /** 解析出页数，解析完成后有。 */
  pageCount?: number | null
  /** 解析元素总数，解析完成后有。 */
  elementCount?: number | null
  /** 本版本解析已尝试次数，含自动重试；手动重新处理产生新任务后重新计数。 */
  attemptCount: number
  /** 失败代码，status 为 failed 时有，口径同 Document.failureCode。 */
  failureCode?: FailureCode | string | null
  /** 失败原因，status 为 failed 时有，给管理员看。 */
  failureReason?: string | null
  /** 图片与表格摘要状态：pending、generating、done、failed。 */
  summaryStatus: SummaryStatus
  /** 摘要已完成元素数。 */
  summaryDoneCount: number
  /** 需生成摘要的元素总数（图片加表格）。 */
  summaryTotalCount: number
  /** 本次解析开始时间，ISO 8601 带时区；未开始时缺省或为 null。 */
  startedAt?: string | null
  /** 本次解析完成或失败时间，ISO 8601 带时区；未结束时缺省或为 null。 */
  finishedAt?: string | null
  /** 最近更新时间，ISO 8601 带时区。 */
  updatedAt?: string | null
}

/**
 * 查询资料解析与摘要进度（GET /documents/{documentId}/parse-status）：
 * 管理员或对该资料有可见权限的员工可看，无权返回 404 不暴露资料存在；
 * 资料库列表在解析中/摘要生成中时轮询本接口刷新徽标，完成后停。
 * @param documentId 资料标识。
 * @returns 当前版本解析状态、档位、页数、元素数、尝试次数、失败原因与摘要进度。
 * @throws ApiError：404 不存在或无权查看、401 登录失效。
 */
export async function getDocumentParseStatus(
  documentId: string,
): Promise<DocumentParseStatus> {
  return apiFetch<DocumentParseStatus>(
    `/documents/${encodeURIComponent(documentId)}/parse-status`,
  )
}

/**
 * 下载资料原文件（GET /documents/{documentId}/download）：
 * 管理员或有可见权限的员工可下载，隔离资料仅管理员可下载（非管理员 404），
 * 服务端记审计（含来源端）；
 * 带 Authorization 头取 blob，页面再触发保存（直链带不了令牌）。
 * @param documentId 资料标识。
 * @param onProgress 可选下载进度回调；服务端无 Content-Length 时 percent 为 null，
 *                   页面只显示已下载大小与不确定进度动画。
 * @returns 当前版本原文件内容 blob，保存文件名由页面用资料名。
 * @throws ApiError：404 不存在或无权查看、401 登录失效、500 存储文件不可读。
 */
export async function downloadDocument(
  documentId: string,
  onProgress?: TransferProgressCallback,
): Promise<Blob> {
  return apiFetchBlob(`/documents/${encodeURIComponent(documentId)}/download`, {}, onProgress)
}

/** 回收站条目（契约 RecycleBinDocument）：已删除进回收站的资料，
 * 保留 30 天后自动物理删除，期间管理员可恢复或手动立即物理删除。 */
export interface RecycleBinDocument {
  /** 资料唯一标识，doc_ 前缀；恢复/立即物理删除以此定位。 */
  id: string
  /** 资料名称，含扩展名（删除时当前版本的名称）。 */
  name: string
  /** 当前版本文件大小，字节。 */
  size: number
  /** 全部版本合计大小，字节；立即物理删除后释放的空间以此为准，界面大小列展示此值。 */
  totalSize: number
  /** 分类，如制度、产品、财务；未分类时为 null 或缺省。 */
  category?: string | null
  /** 删除前的处理状态：pending_parse 待解析、processing 处理中、ready 可引用、failed 处理失败。 */
  status: DocumentStatus
  /** 当前版本号，从 1 起。 */
  version: number
  /** 上传人引用。 */
  uploadedBy: {
    /** 上传人标识。 */
    id: string
    /** 上传人当前姓名（改名后展示新名）。 */
    name: string
  }
  /** 删除进回收站的时间，ISO 8601 带时区。 */
  deletedAt: string
  /** 到期自动物理删除的时间（删除后 30 天），ISO 8601 带时区；倒计时展示此时间。 */
  expiresAt: string
  /** 距自动物理删除的剩余天数，服务端计算；0 表示今日到期、即将自动删除。 */
  remainingDays: number
}

/** 回收站列表查询参数（GET /documents/recycle-bin，管理员）。 */
export interface RecycleBinQuery {
  /** 页码，从 1 开始。 */
  page: number
  /** 每页条数，可选 10/20/30/50/100。 */
  pageSize: number
}

/**
 * 回收站列表（GET /documents/recycle-bin，管理员）：已删除资料页码分页，
 * 每条带删除时间、到期自动物理删除时间与剩余天数（倒计时）；
 * 没手动立即删除的，保留 30 天到期后由服务端自动物理删除。
 * @param params 查询参数，见 RecycleBinQuery。
 * @returns 本页回收站条目与分页信息。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 服务端不可达。
 */
export async function listRecycleBin(
  params: RecycleBinQuery,
): Promise<PageResult<RecycleBinDocument>> {
  return apiFetch<PageResult<RecycleBinDocument>>(`/documents/recycle-bin${query({ ...params })}`)
}

/**
 * 从回收站恢复资料（POST /documents/{documentId}/restore，管理员）：
 * 恢复后资料回到资料库、按原可见范围重新可检索，倒计时取消。
 * @param documentId 资料标识。
 * @returns 恢复后的资料（状态与版本以服务端为准）。
 * @throws ApiError：404 资料不在回收站（已恢复/已物理删除/不存在）、403 非管理员。
 */
export async function restoreDocument(documentId: string): Promise<KnowledgeDocument> {
  return apiFetch<KnowledgeDocument>(`/documents/${encodeURIComponent(documentId)}/restore`, {
    method: 'POST',
  })
}

/**
 * 立即物理删除回收站资料（DELETE /documents/{documentId}/purge，管理员）：
 * 不等 30 天到期，资料及全部版本彻底删除、释放 totalSize 空间，不可恢复。
 * @param documentId 资料标识。
 * @throws ApiError：404 资料不在回收站（已恢复/已物理删除/不存在）、403 非管理员。
 */
export async function purgeDocument(documentId: string): Promise<void> {
  await apiFetch<void>(`/documents/${encodeURIComponent(documentId)}/purge`, { method: 'DELETE' })
}
