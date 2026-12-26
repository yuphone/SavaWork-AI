/**
 * 数据层入口：渲染进程与企业服务端之间的 REST + JSON 通道。
 * 令牌放请求头（Bearer），不用 Cookie 会话，避免桌面端跨源时依赖浏览器 Cookie 策略；
 * 服务端地址由设置（登录页/通用设置共用同一配置）注入，页面与业务代码只调用
 * apiFetch/apiFetchStream，不各自拼地址、加请求头。每请求带 X-Client-Platform: desktop 来源端标记，
 * 服务端据此记注册来源、登录设备与审计（契约通用约定）。
 */
import { DEFAULT_SETTINGS } from '@shared/settings'

/**
 * 当前登录的短期访问令牌；未登录或已登出时为 null。
 * 只存内存、不落盘：刷新/重启后靠主进程保管的 refresh 令牌重新换取，
 * 降低令牌被本地文件窃取后长期冒用的风险。
 */
let accessToken: string | null = null
/**
 * 企业服务端根地址（如 http://118.25.113.146:8000），不带末尾斜杠，请求时再拼 /api/v1 前缀。
 * 默认取设置默认值（开发联调地址，唯一配置处在 shared/settings），
 * 设置加载或登录页保存地址后经 setServerBase 覆盖；持久化在主进程设置文件，不存令牌。
 */
let serverBase = DEFAULT_SETTINGS.serverUrl

/**
 * 设置企业服务端根地址（设置快照到达、登录页保存地址时调用）。
 * @param url 用户或管理员填写的地址；末尾斜杠会被去掉，防止拼路径时出现双斜杠。
 */
export function setServerBase(url: string): void {
  serverBase = url.trim().replace(/\/$/, '')
}
/**
 * 读取当前服务端根地址，供登录页回填、错误提示展示等场景使用。
 * @returns 已规范化（无末尾斜杠）的地址。
 */
export function getServerBase(): string {
  return serverBase
}
/**
 * 注入或清除访问令牌：登录/刷新成功后传入新令牌，登出时传 null。
 * @param token 短期 access token；传 null 表示回到未登录状态，后续请求不再带 Authorization 头。
 */
export function setAccessToken(token: string | null): void {
  accessToken = token
}
/**
 * 读取当前访问令牌：退出登录时要带它调服务端吊销 refresh 令牌，其余场景不应取用。
 * @returns 当前 access token；未登录时为 null。
 */
export function getAccessToken(): string | null {
  return accessToken
}

/**
 * 接口错误：服务端出错统一返回 Error 结构（code/message/requestId，校验错误带 details），
 * 本类把 HTTP 状态码与服务端 code/message 一并带出，上层按状态码给准确提示
 * （如 401 邮箱或密码不正确、403 账号停用、429 锁定），不笼统报「失败」。
 * status 为 0 表示网络层失败（服务端不可达、地址写错、端口未开），message 为底层错误说明。
 */
export class ApiError extends Error {
  /** HTTP 状态码；0 表示请求根本没到达服务端（网络不可达）。 */
  status: number
  /** 服务端错误码（契约 Error.code）；网络失败或响应非契约结构时为空串。 */
  code: string
  /** 字段级校验明细（契约 Error.details，400 时有）：每项含 field 字段名与 message 说明。 */
  details: { field?: string; message?: string }[]
  /**
   * @param status HTTP 状态码，网络失败传 0。
   * @param code 服务端错误码，无则传空串。
   * @param message 可展示或可记录的错误说明。
   * @param details 字段级校验明细，无则缺省空数组。
   */
  constructor(
    status: number,
    code: string,
    message: string,
    details: { field?: string; message?: string }[] = [],
  ) {
    super(message)
    this.status = status
    this.code = code
    this.details = details
  }
}

/**
 * 文件传输进度（上传/下载共用）：loaded 为已传输字节数；
 * total 为总字节数，服务端未给 Content-Length 或浏览器无法确定时为 null；
 * percent 为 0-100 整数百分比，total 未知时为 null，界面此时只显示已传输大小
 * 与不确定进度动画，不编造百分比。
 */
export interface TransferProgress {
  /** 已传输字节数（上传为已发送、下载为已接收）。 */
  loaded: number
  /** 总字节数；未知时为 null。 */
  total: number | null
  /** 完成百分比（0-100 整数）；total 未知时为 null。 */
  percent: number | null
}

/** 传输进度回调：传输过程中多次调用，参数为当前进度快照。 */
export type TransferProgressCallback = (progress: TransferProgress) => void

/**
 * 由已传输/总字节数组装进度快照：total 无效（null/0/负数）时百分比为 null，
 * 百分比钳制在 0-100，避免 multipart 边界等开销让数值越界。
 * @param loaded 已传输字节数。
 * @param total 总字节数，未知传 null。
 * @returns 进度快照。
 */
function makeProgress(loaded: number, total: number | null): TransferProgress {
  if (!total || total <= 0) return { loaded, total: null, percent: null }
  return { loaded, total, percent: Math.min(100, Math.max(0, Math.round((loaded / total) * 100))) }
}

/**
 * 发出 API 请求并校验状态：拼服务端地址与 /api/v1 前缀，默认 JSON 内容类型，
 * 带来源端标记 X-Client-Platform: desktop，已登录时自动带 Bearer 令牌；
 * 调用方传入的 headers 最后合并，可覆盖默认值。JSON 与文件流两种响应共用，
 * 出错统一按契约 Error 结构解析，口径不分叉。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /auth/login、/documents/{id}/download）。
 * @param init 原生 fetch 选项（method、body、headers 等），缺省为无参 GET。
 * @returns 状态为 2xx 的原始响应，响应体由调用方按 JSON 或 blob 解析。
 * @throws ApiError：非 2xx 时带状态码与服务端 code/message/details；网络不可达时 status 为 0。
 */
async function apiRequest(path: string, init: RequestInit = {}): Promise<Response> {
  // res：本次请求的原始响应，先判状态再解析，避免把错误页当数据返回
  let res: Response
  try {
    res = await fetch(`${serverBase}/api/v1${path}`, {
      ...init,
      headers: {
        // FormData（头像/资料上传）不手动设 Content-Type，浏览器自动带 multipart 边界
        ...(init.body instanceof FormData ? {} : { 'Content-Type': 'application/json' }),
        // 来源端标记：契约要求每请求带，服务端记入注册来源/登录设备/审计
        'X-Client-Platform': 'desktop',
        // 未登录时不带 Authorization 头，登录接口本身也能走同一通道
        ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
        ...init.headers,
      },
    })
  } catch (err) {
    // fetch 本身抛错 = 没连上服务端（地址错、端口未开、服务端未监听公网等）
    throw new ApiError(0, '', err instanceof Error ? err.message : String(err))
  }
  if (!res.ok) {
    // 尽量按契约 Error 结构解析 code/message，解析不出也保留状态码供上层判断
    let code = ''
    let message = `API ${res.status}: ${path}`
    // details：字段级校验明细，400 时逐条提示给用户
    let details: { field?: string; message?: string }[] = []
    try {
      // body：服务端错误响应体，预期为 { code, message, requestId, details }
      const body = (await res.json()) as {
        code?: string
        message?: string
        details?: { field?: string; message?: string }[]
      }
      if (body.code) code = body.code
      if (body.message) message = body.message
      if (Array.isArray(body.details)) details = body.details
    } catch {
      // 错误响应不是 JSON（如网关错误页）时用上面的默认消息，不掩盖状态码
    }
    throw new ApiError(res.status, code, message, details)
  }
  return res
}

/**
 * 统一的 API 请求函数（JSON 响应）：请求与错误口径见 apiRequest。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /auth/login、/me）。
 * @param init 原生 fetch 选项（method、body、headers 等），缺省为无参 GET。
 * @returns 响应 JSON 解析后的数据，类型由调用方通过泛型 T 声明（契约类型）；
 *          204 无内容响应返回 undefined（如退出登录、删除资料）。
 * @throws ApiError：同 apiRequest。
 */
export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  // res：已校验 2xx 的原始响应
  const res = await apiRequest(path, init)
  // 204 无内容（如退出登录）：没有响应体可解析
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

/**
 * 发出带鉴权的流式 API 请求（SSE）：与 apiFetch 共用 apiRequest 的地址、
 * Bearer 令牌、来源端标记与契约错误解析口径，只把已校验 2xx 的原始响应
 * 交给调用方逐块读取，避免用 EventSource 时无法携带 Authorization 头。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /messages/{id}/stream）。
 * @param init 原生 fetch 选项，可带 signal 主动断开订阅、Last-Event-ID 断点续推头。
 * @returns 状态为 2xx 的原始响应，调用方负责读取并关闭响应体。
 * @throws ApiError：非 2xx 或网络不可达时同 apiRequest；主动 abort 时也可能抛错，调用方按 signal 状态区分。
 */
export async function apiFetchStream(path: string, init: RequestInit = {}): Promise<Response> {
  return apiRequest(path, {
    ...init,
    headers: {
      // SSE 明确声明只接受事件流；调用方传入的 Last-Event-ID 等头随后合并覆盖默认值
      Accept: 'text/event-stream',
      ...init.headers,
    },
  })
}

/**
 * 下载文件流的 API 请求函数：与 apiFetch 同一通道（带令牌与来源端标记），
 * 响应体按 blob 返回，供资料下载等鉴权后出文件的接口使用；
 * a 标签直链带不了 Authorization 头，不能替代。
 * 传 onProgress 时逐块读取响应流并回调真实进度：服务端给了 Content-Length
 * 显示百分比，没给只报已下载字节（percent 为 null），不假造进度。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /documents/{id}/download）。
 * @param init 原生 fetch 选项，缺省为无参 GET。
 * @param onProgress 可选进度回调，下载开始先回调一次 0 字节，之后每收到一块回调。
 * @returns 响应文件内容 blob，保存文件名由调用方决定。
 * @throws ApiError：同 apiRequest（404 无权/不存在时 message 为服务端说明）。
 */
export async function apiFetchBlob(
  path: string,
  init: RequestInit = {},
  onProgress?: TransferProgressCallback,
): Promise<Blob> {
  // res：已校验 2xx 的原始响应，错误时已在 apiRequest 内抛 ApiError
  const res = await apiRequest(path, init)
  if (!onProgress) return res.blob()
  // total：服务端声明的总字节数（Content-Length），未声明或非法时为 null
  const lengthHeader = Number(res.headers.get('Content-Length'))
  const total = Number.isFinite(lengthHeader) && lengthHeader > 0 ? lengthHeader : null
  onProgress(makeProgress(0, total))
  // 无可读流（极少数环境）时退回整包读取，完成后报满格/已下载大小
  if (!res.body) {
    const blob = await res.blob()
    onProgress(makeProgress(blob.size, total ?? blob.size))
    return blob
  }
  // reader：响应流读取器，逐块累计已下载字节并回调进度
  const reader = res.body.getReader()
  // chunks：已收到的分块，读完拼成完整 blob
  const chunks: BlobPart[] = []
  // loaded：已下载字节数累计
  let loaded = 0
  for (;;) {
    const { done, value } = await reader.read()
    if (done) break
    if (value) {
      chunks.push(value)
      loaded += value.byteLength
      onProgress(makeProgress(loaded, total))
    }
  }
  // blob：拼好的完整文件内容，类型沿用服务端 Content-Type
  const blob = new Blob(chunks, { type: res.headers.get('Content-Type') ?? '' })
  onProgress(makeProgress(loaded, total ?? loaded))
  return blob
}

/**
 * 上传表单并报告真实进度：fetch 拿不到上传进度，改用 XMLHttpRequest 的
 * upload progress 事件（已发送字节/总字节均为浏览器实测，不估算）。
 * 请求头口径与 apiRequest 一致：来源端标记必带、已登录带 Bearer、
 * Content-Type 不手动设（浏览器自动带 multipart 边界）。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /documents）。
 * @param form multipart 表单（文件与业务字段）。
 * @param method HTTP 方法：新建 POST、更新版本 PUT。
 * @param onProgress 可选进度回调，发送中多次回调，成功时回调 100%。
 * @returns 响应 JSON 解析后的数据（类型由泛型 T 声明）；204 返回 undefined。
 * @throws ApiError：非 2xx 按契约 Error 解析；网络不可达 status 为 0。
 */
export function apiUpload<T>(
  path: string,
  form: FormData,
  method: 'POST' | 'PUT' = 'POST',
  onProgress?: TransferProgressCallback,
): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    // xhr：本次上传请求，进度事件挂在 xhr.upload 上
    const xhr = new XMLHttpRequest()
    xhr.open(method, `${serverBase}/api/v1${path}`)
    xhr.setRequestHeader('X-Client-Platform', 'desktop')
    if (accessToken) xhr.setRequestHeader('Authorization', `Bearer ${accessToken}`)
    if (onProgress) {
      xhr.upload.onprogress = (event) => {
        // lengthComputable 为真才有总字节，否则只报已发送大小
        onProgress(makeProgress(event.loaded, event.lengthComputable ? event.total : null))
      }
    }
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        if (onProgress) {
          // 成功即视为发完：以最后总字节报 100%，无总字节时只报已发送量
          onProgress({ loaded: formFileSize(form), total: formFileSize(form), percent: 100 })
        }
        if (xhr.status === 204 || !xhr.responseText) {
          resolve(undefined as T)
          return
        }
        try {
          resolve(JSON.parse(xhr.responseText) as T)
        } catch {
          reject(new ApiError(xhr.status, '', `API ${xhr.status}: ${path}`))
        }
        return
      }
      // 非 2xx：尽量按契约 Error 结构解析，与 apiRequest 同口径
      let code = ''
      let message = `API ${xhr.status}: ${path}`
      let details: { field?: string; message?: string }[] = []
      try {
        const body = JSON.parse(xhr.responseText) as {
          code?: string
          message?: string
          details?: { field?: string; message?: string }[]
        }
        if (body.code) code = body.code
        if (body.message) message = body.message
        if (Array.isArray(body.details)) details = body.details
      } catch {
        // 错误响应不是 JSON 时保留状态码与默认消息
      }
      reject(new ApiError(xhr.status, code, message, details))
    }
    xhr.onerror = () => reject(new ApiError(0, '', 'network error'))
    xhr.onabort = () => reject(new ApiError(0, '', 'aborted'))
    xhr.send(form)
  })
}

/**
 * 估算表单中文件字段的总字节数：上传成功回调满格进度时作 loaded/total，
 * 只用于收尾展示，发送过程中的进度一律以浏览器实测事件为准。
 * @param form multipart 表单。
 * @returns 表单内 File 字段大小之和（字节）。
 */
function formFileSize(form: FormData): number {
  // size：文件字段大小累计
  let size = 0
  form.forEach((value) => {
    if (value instanceof File) size += value.size
  })
  return size
}

/**
 * 把服务端返回的头像地址拼成可直接展示的完整 URL：
 * 已是 http(s) 绝对地址原样返回；相对路径（如 /files/xxx 或 files/xxx）
 * 按当前企业服务端根地址拼接。未设置头像（null/空）返回空串，界面显示姓名首字。
 * @param avatarUrl 契约 User.avatarUrl，可能为相对路径、绝对地址或空。
 * @returns 可放进 img src 的完整地址；无头像时为空串。
 */
export function resolveAvatarUrl(avatarUrl: string | null | undefined): string {
  if (!avatarUrl) return ''
  if (/^https?:\/\//i.test(avatarUrl)) return avatarUrl
  return `${serverBase}/${avatarUrl.replace(/^\/+/, '')}`
}
