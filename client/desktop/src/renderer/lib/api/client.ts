/**
 * 数据层入口：渲染进程与企业服务端之间的 REST + JSON 通道。
 * 令牌放请求头（Bearer），不用 Cookie 会话，避免桌面端跨源时依赖浏览器 Cookie 策略；
 * 服务端地址可由管理员预置或员工本地填写，故地址与令牌都在模块内集中持有，
 * 页面与业务代码只调用 apiFetch，不各自拼地址、加请求头。
 */

/**
 * 当前登录的短期访问令牌；未登录或已登出时为 null。
 * 只存内存、不落盘：刷新/重启后靠主进程保管的 refresh 令牌重新换取，
 * 降低令牌被本地文件窃取后长期冒用的风险。
 */
let accessToken: string | null = null
/**
 * 企业服务端根地址（如 https://ai.company.local），不带末尾斜杠，请求时再拼 /api/v1 前缀。
 * 启动时从 localStorage 恢复上次填写的地址，未填过则为空串（请求走相对路径）；
 * 持久化只存地址、不存令牌，地址本身不是凭据。
 */
let serverBase = localStorage.getItem('savawork.server') ?? ''

/**
 * 设置企业服务端根地址并持久化，下次启动自动恢复。
 * @param url 用户或管理员填写的地址；末尾斜杠会被去掉，防止拼路径时出现双斜杠。
 */
export function setServerBase(url: string): void {
  serverBase = url.replace(/\/$/, '')
  localStorage.setItem('savawork.server', serverBase)
}
/**
 * 读取当前服务端根地址，供登录页回填、设置页展示等场景使用。
 * @returns 已规范化（无末尾斜杠）的地址；从未设置过时为空串。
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
 * 统一的 API 请求函数：拼服务端地址与 /api/v1 前缀，默认 JSON 内容类型，
 * 已登录时自动带 Bearer 令牌；调用方传入的 headers 最后合并，可覆盖默认值。
 * @param path 接口路径，以 / 开头、相对于 /api/v1（如 /conversations）。
 * @param init 原生 fetch 选项（method、body、headers 等），缺省为无参 GET。
 * @returns 响应 JSON 解析后的数据，类型由调用方通过泛型 T 声明（契约类型）。
 * @throws 响应状态非 2xx 时抛出 Error，消息含状态码与路径，便于上层统一提示与排查。
 */
export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  // res：本次请求的原始响应，先判状态再解析，避免把错误页当数据返回
  const res = await fetch(`${serverBase}/api/v1${path}`, {
    ...init,
    headers: {
      'Content-Type': 'application/json',
      // 未登录时不带 Authorization 头，登录接口本身也能走同一通道
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
      ...init.headers,
    },
  })
  if (!res.ok) throw new Error(`API ${res.status}: ${path}`)
  return (await res.json()) as T
}
