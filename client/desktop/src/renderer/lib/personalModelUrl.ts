/**
 * 个人模型 API 地址前端预校验：个人模型只许公网 https 地址（管理员配的企业模型
 * 可填内网，不走这里），保存与测试连通前先在本地拦下明显不合规的地址，
 * 错误常驻显示在模型弹框内，不必等服务端往返才知道填错了。
 * 这里只是预校验、口径尽量与服务端一致，服务端仍是最终校验：
 * 域名解析到内网地址等本地看不出的情况（DNS rebinding 等）由服务端拦截，
 * 本地放行不代表服务端一定接受。
 */

/**
 * 预校验失败原因分类：弹框按分类取中英文文案常驻提示。
 * - invalid：地址根本解析不成 URL（如漏写 https:// 前缀）。
 * - notHttps：协议不是 https（如 http、ws、ftp）。
 * - localHost：主机名指向本机/内网命名（localhost、单标签主机名、
 *   .local/.internal/.lan/.home/.corp/.intranet 等内网后缀）。
 * - privateIp：字面 IP 是内网/回环/链路本地/保留地址（IPv4 私有段、
 *   100.64/10 共享地址段、IPv6 ::1、fe80::/10、fc00::/7 等）。
 */
export type PersonalModelUrlError = 'invalid' | 'notHttps' | 'localHost' | 'privateIp'

/**
 * 内网/本地域名后缀清单（小写、带前导点）：命中任一即按本机/内网主机名拦截。
 * .local 是 mDNS 局域网命名，其余为企业内网常见私有后缀，公网模型服务不会用。
 */
const LOCAL_HOST_SUFFIXES = ['.local', '.internal', '.lan', '.home', '.corp', '.intranet'] as const

/**
 * 判断字面 IPv4 地址是否属于非公网段：私有、回环、链路本地、共享地址、
 * 文档/基准测试专用、组播与保留段都算，个人模型一律不许填。
 * 入参须是 URL 解析器规范化后的点分四段（如 0x7f000001、2130706433、
 * 0177.0.0.1 等异形写法已被解析器统一成 127.0.0.1），这里只按四段数值判。
 * @param host 规范化后的 IPv4 主机名，如 192.168.1.1。
 * @returns 是非公网地址为 true；不是合法点分四段（即普通域名）为 false。
 */
function isNonPublicIpv4(host: string): boolean {
  // parts：点分四段拆开的各段文本；不是恰好四段纯数字就不是 IPv4 字面量
  const parts = host.split('.')
  if (parts.length !== 4 || parts.some((part) => !/^\d+$/.test(part))) return false
  // octets：四段的数值（每段 0–255，URL 解析器已保证合法，这里仍做范围兜底）
  const octets = parts.map((part) => Number(part))
  if (octets.some((octet) => octet > 255)) return false
  // [a, b, c]：前三段数值，非公网段靠前三段即可判定（第四段不影响归属）
  const [a, b, c] = octets as [number, number, number, number]
  return (
    a === 0 || // 0.0.0.0/8：本机/未指定地址段
    a === 10 || // 10.0.0.0/8：私有段
    (a === 100 && b >= 64 && b <= 127) || // 100.64.0.0/10：运营商级 NAT 共享地址段
    a === 127 || // 127.0.0.0/8：回环段
    (a === 169 && b === 254) || // 169.254.0.0/16：链路本地段
    (a === 172 && b >= 16 && b <= 31) || // 172.16.0.0/12：私有段
    (a === 192 && b === 0 && (c === 0 || c === 2)) || // 192.0.0.0/24 协议专用、192.0.2.0/24 文档段
    (a === 192 && b === 88 && c === 99) || // 192.88.99.0/24：已废弃的 6to4 中继保留段
    (a === 192 && b === 168) || // 192.168.0.0/16：私有段
    (a === 198 && (b === 18 || b === 19)) || // 198.18.0.0/15：基准测试段
    (a === 198 && b === 51 && c === 100) || // 198.51.100.0/24：文档段（TEST-NET-2）
    (a === 203 && b === 0 && c === 113) || // 203.0.113.0/24：文档段（TEST-NET-3）
    a >= 224 // 224.0.0.0/4 组播段与 240.0.0.0/4 保留段（含广播地址）
  )
}

/**
 * 把 IPv6 字面量展开成 8 组 16 位数值，供按段判定非公网地址。
 * URL 解析器已把地址规范化为小写压缩形式（如 ::ffff:7f00:1），
 * 这里处理 :: 压缩与末尾内嵌点分 IPv4 两种写法，展开失败返回 null。
 * @param host 去掉方括号后的 IPv6 主机名，如 fe80::1、::ffff:7f00:1。
 * @returns 8 组数值（每组 0–65535）；无法展开时为 null。
 */
function expandIpv6(host: string): number[] | null {
  // normalized：内嵌点分 IPv4（如 ::ffff:127.0.0.1）先换算成两组十六进制，
  // 统一成纯冒号分组写法再展开，避免两种语法各写一套
  let normalized = host
  // lastColon：最后一个冒号位置，内嵌 IPv4 只可能出现在最后一段
  const lastColon = host.lastIndexOf(':')
  // tail：最后一段文本，含点号说明是内嵌点分 IPv4
  const tail = host.slice(lastColon + 1)
  if (tail.includes('.')) {
    // v4Parts：内嵌 IPv4 的四段数值，非法则整体展开失败
    const v4Parts = tail.split('.').map((part) => Number(part))
    if (v4Parts.length !== 4 || v4Parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
      return null
    }
    // [o1, o2, o3, o4]：内嵌 IPv4 四段，两两拼成两组 16 位数值
    const [o1, o2, o3, o4] = v4Parts as [number, number, number, number]
    normalized = `${host.slice(0, lastColon + 1)}${((o1 << 8) | o2).toString(16)}:${((o3 << 8) | o4).toString(16)}`
  }
  // halves：按 :: 压缩标记拆成左右两半；无压缩时只有一半且须恰好 8 组
  const halves = normalized.split('::')
  if (halves.length > 2) return null
  /**
   * 把冒号分隔的分组文本解析成数值数组，空串（压缩标记一侧无分组）返回空数组。
   * @param text 分组文本，如 fe80:0:0。
   * @returns 各组数值；任一组不是合法十六进制时为 null。
   */
  const parseGroups = (text: string): number[] | null => {
    if (text === '') return []
    // groups：逐组按十六进制解析的数值，任一组非法（NaN 或超 16 位）整体失败
    const groups = text.split(':').map((group) => parseInt(group, 16))
    return groups.some((group) => Number.isNaN(group) || group < 0 || group > 0xffff)
      ? null
      : groups
  }
  // left/right：压缩标记左右两侧的分组；无压缩时 right 为空数组占位
  const left = parseGroups(halves[0] ?? '')
  const right = halves.length === 2 ? parseGroups(halves[1] ?? '') : []
  if (left === null || right === null) return null
  if (halves.length === 1) return left.length === 8 ? left : null
  // zeros：:: 代表的连续全零组数，总组数补齐到 8；补不齐/超长说明地址非法
  const zeros = 8 - left.length - right.length
  if (zeros < 1) return null
  return [...left, ...Array<number>(zeros).fill(0), ...right]
}

/**
 * 判断字面 IPv6 地址是否属于非公网段：未指定、回环、链路本地、唯一本地、
 * 组播、文档段，以及内嵌非公网 IPv4 的映射/兼容地址都算。
 * @param host 去掉方括号后的 IPv6 主机名（URL 解析器规范化形式）。
 * @returns 是非公网地址为 true；展开失败（不应发生）按非公网拦截返回 true，
 * 宁可误拦让用户改填域名，也不放行看不懂的字面地址。
 */
function isNonPublicIpv6(host: string): boolean {
  // groups：展开后的 8 组数值；展开失败按拦截处理
  const groups = expandIpv6(host)
  if (groups === null) return true
  // [g0, g1, g2, g3, g4, g5, g6, g7]：8 组数值，逐段判定靠前几组与末尾内嵌段
  const [g0, g1, g2, g3, g4, g5, g6, g7] = groups as [
    number,
    number,
    number,
    number,
    number,
    number,
    number,
    number,
  ]
  // 前五组全零：未指定 ::、回环 ::1、IPv4 兼容/映射地址都在这一类，
  // 末尾 32 位按内嵌 IPv4 再判一次，防 ::ffff:127.0.0.1 绕过 IPv4 检查
  if (g0 === 0 && g1 === 0 && g2 === 0 && g3 === 0 && g4 === 0) {
    if (g5 === 0 && g6 === 0 && (g7 === 0 || g7 === 1)) return true // :: 与 ::1
    if (g5 === 0 || g5 === 0xffff) {
      // embeddedIpv4：末尾两组拼回的点分 IPv4 文本，复用 IPv4 非公网判定
      const embeddedIpv4 = `${g6 >> 8}.${g6 & 0xff}.${g7 >> 8}.${g7 & 0xff}`
      return isNonPublicIpv4(embeddedIpv4)
    }
    return false
  }
  return (
    (g0 & 0xffc0) === 0xfe80 || // fe80::/10：链路本地段
    (g0 & 0xfe00) === 0xfc00 || // fc00::/7：唯一本地段（fc/fd 开头）
    (g0 & 0xff00) === 0xff00 || // ff00::/8：组播段
    (g0 === 0x2001 && g1 === 0x0db8) // 2001:db8::/32：文档段
  )
}

/**
 * 预校验个人模型 API 地址：只许公网 https，依次拦解析失败、非 https、
 * 本机/内网主机名、非公网字面 IP。企业模型不调用本函数（可填内网）。
 * @param rawUrl 用户填写的 API 地址原文（调用方已去首尾空格且非空）。
 * @returns 失败原因分类（见 PersonalModelUrlError）；本地预校验通过为 null，
 * 服务端仍做最终校验（域名解析结果等本地看不出的情况由服务端拦截）。
 */
export function validatePersonalModelUrl(rawUrl: string): PersonalModelUrlError | null {
  // url：解析后的 URL 对象；解析抛错说明地址写法本身不成立（如漏写协议头）
  let url: URL
  try {
    url = new URL(rawUrl)
  } catch {
    return 'invalid'
  }
  // 只许 https：http 明文与 ws/ftp/file 等协议一律拦下
  if (url.protocol !== 'https:') return 'notHttps'
  // host：小写主机名并去掉末尾根点（example.com. 与 example.com 同义，
  // 不去掉会绕过后缀与单标签判定）；IPv6 字面量此时带方括号
  const host = url.hostname.toLowerCase().replace(/\.$/, '')
  if (!host) return 'invalid'
  // IPv6 字面量：去方括号后按段判定非公网，公网 IPv6 字面量放行
  if (host.startsWith('[') && host.endsWith(']')) {
    return isNonPublicIpv6(host.slice(1, -1)) ? 'privateIp' : null
  }
  // IPv4 字面量（含解析器规范化后的异形写法）：非公网段拦下，公网 IP 放行
  if (/^\d+\.\d+\.\d+\.\d+$/.test(host)) {
    return isNonPublicIpv4(host) ? 'privateIp' : null
  }
  // localhost 本身及其子域（foo.localhost 解析到回环）一律拦下
  if (host === 'localhost' || host.endsWith('.localhost')) return 'localHost'
  // 单标签主机名（无点号，如 intranet、myserver）：公网域名至少两段，
  // 单标签只能是内网/本机命名，拦下
  if (!host.includes('.')) return 'localHost'
  // 内网/本地域名后缀（.local/.internal/.lan/.home/.corp/.intranet）拦下
  if (LOCAL_HOST_SUFFIXES.some((suffix) => host.endsWith(suffix))) return 'localHost'
  return null
}
