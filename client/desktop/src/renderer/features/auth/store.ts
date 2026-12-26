/**
 * 登录态 store：保存当前登录用户，并提供真实接口登录、启动恢复登录态与退出登录。
 *
 * 对接服务端账号域（契约 paths/auth.yaml）：
 * - 登录 POST /auth/login，access 令牌只存渲染进程内存（lib/api/client），
 *   refresh 令牌交主进程经操作系统加密保管，渲染层不落盘、不读原文；
 * - 启动恢复：主进程用保管的 refresh 令牌换新会话（desktop.refreshSession），
 *   再 GET /me 核对并刷新个人信息，失败按未登录处理、绝不假装已登录；
 * - access 临期自动刷新（提前 60 秒），刷新失败清登录态由路由守卫送回登录页；
 * - 退出：主进程带 refresh 令牌调 /auth/logout 吊销并清本地凭据，
 *   渲染层清内存令牌与登录态。
 * 管理员与员工入口按服务端返回的真实 role 显示（isAdmin）。
 */
import { defineStore } from 'pinia'
import { computed, ref } from 'vue'
import { apiFetch, getAccessToken, setAccessToken } from '@/lib/api/client'
import type {
  AuthSession,
  Device,
  SetupStatus,
  User,
  VerificationCodeResult,
} from '@/lib/api/types'
import { desktop } from '@/lib/desktop'
import { listAdminAccessRequests } from '@/lib/api/permissions'

/** 登录态：真实用户来自服务端，界面不放身份切换控件，评审靠真实账号登录。 */
export const useAuthStore = defineStore('auth', () => {
  /** 当前登录用户；为 null 表示未登录（应用启动未恢复、退出登录后均为此状态），路由守卫据此决定是否跳登录页。 */
  const user = ref<User | null>(null)
  /** 当前用户是否为管理员；企业资料库、管理入口等管理员专属界面据此显隐，未登录时为 false。 */
  const isAdmin = computed(() => user.value?.role === 'admin')
  /**
   * 是否必须先改密码：管理员建号首次登录为 true，路由守卫据此把人拦在
   * 强制改密页，改完（服务端清标记）才放行进主界面；未登录为 false。
   */
  const mustChangePassword = computed(() => user.value?.mustChangePassword === true)
  /** 待审批权限申请数（管理员角标）：真实接口拉取，非管理员或未登录为 0。 */
  const pendingApplyCount = ref(0)
  /** access 临期刷新定时器句柄；登录/刷新成功后重设定时，退出时清除，避免登出后还去刷新。 */
  let refreshTimer: ReturnType<typeof setTimeout> | null = null
  /** 进行中的启动恢复 Promise，用于去重：路由守卫多次触发只恢复一次，避免并发刷新轮换令牌互相作废。 */
  let restoring: Promise<boolean> | null = null
  /** 是否已尝试过启动恢复；尝试过且失败后不再反复重试，守卫直接送登录页。 */
  let restoreTried = false

  /**
   * 安排 access 临期自动刷新：到期前 60 秒经主进程换新会话并续排下一次。
   * @param expiresIn access 令牌有效期秒数（服务端返回，契约 1800）。
   */
  function scheduleRefresh(expiresIn: number): void {
    if (refreshTimer) clearTimeout(refreshTimer)
    // delay：刷新等待毫秒数，至少 5 秒，避免有效期异常短时忙循环
    const delay = Math.max(5, expiresIn - 60) * 1000
    refreshTimer = setTimeout(() => {
      void refresh()
    }, delay)
  }

  /**
   * 经主进程用 refresh 令牌换新会话并更新登录态（临期刷新与启动恢复共用）。
   * @returns true 表示会话有效、登录态已更新；false 表示无令牌/失效/服务端不可达。
   */
  async function refresh(): Promise<boolean> {
    // session：主进程换到的新会话，只含 access 令牌与用户，refresh 明文不回渲染层
    const session = await desktop.refreshSession()
    if (!session) {
      clearLocal()
      return false
    }
    setAccessToken(session.accessToken)
    user.value = session.user
    scheduleRefresh(session.expiresIn)
    return true
  }

  /** 清本地登录态：内存令牌、用户信息、刷新定时器一并清掉（不碰主进程凭据，由调用方决定）。 */
  function clearLocal(): void {
    if (refreshTimer) clearTimeout(refreshTimer)
    refreshTimer = null
    setAccessToken(null)
    user.value = null
    pendingApplyCount.value = 0
  }

  /**
   * 刷新待审批申请数（管理员侧栏/首页角标）：非管理员直接清零不发请求；
   * 拉取失败保留旧值不报错，进审批页时列表接口会准确提示。
   */
  async function refreshPendingApplyCount(): Promise<void> {
    if (!isAdmin.value) {
      pendingApplyCount.value = 0
      return
    }
    try {
      // result：只取待审批总数，条目本身不用
      const result = await listAdminAccessRequests({ status: 'pending', page: 1, pageSize: 10 })
      pendingApplyCount.value = result.total
    } catch {
      // 角标拉不到不打扰，保留旧值
    }
  }

  /**
   * 邮箱密码登录：调服务端 /auth/login（带 X-Client-Platform: desktop 来源端标记，
   * 由 apiFetch 统一加），成功后 access 令牌进内存、refresh 令牌交主进程加密保管。
   * @param email 登录邮箱（已去首尾空格）。
   * @param password 登录密码，明文只经请求体发给企业服务端，不落盘不记录。
   * @param deviceName 设备名回退文案；实际优先传主进程的真实本机名，拿不到才用它。
   * @returns refresh 令牌是否已交主进程保管成功；false 表示本次会话可用但重启后需重新登录
   *          （如系统加密存储不可用），调用方应明确提示、不静默。
   * @throws ApiError：401 邮箱或密码不正确、403 账号停用、429 锁定、status 0 服务端不可达。
   */
  async function login(email: string, password: string, deviceName: string): Promise<boolean> {
    // session：服务端返回的双令牌与真实用户信息；deviceName 优先真实本机名
    const session = await apiFetch<AuthSession>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password, deviceName: await resolveDeviceName(deviceName) }),
    })
    return applySession(session)
  }

  /**
   * 解析登录设备名：优先主进程给的真实本机名（os.hostname，如 MacBook Pro），
   * 拿不到（浏览器预览、主机名为空、IPC 异常）时回退调用方传的固定文案，
   * 保证设备列表总有可读名称、不传空串。
   * @param fallback 固定文案回退值，调用方按当前界面语言取词（如「桌面客户端」）。
   * @returns 实际发给服务端的 deviceName。
   */
  async function resolveDeviceName(fallback: string): Promise<string> {
    try {
      // name：主进程返回的本机名，可能为 null 或带首尾空格
      const name = (await desktop.getDeviceName())?.trim()
      return name || fallback
    } catch {
      return fallback
    }
  }

  /**
   * 落地一份新会话（登录、注册、初始化管理员共用）：access 令牌进内存、
   * 用户信息写入登录态、安排临期刷新、refresh 令牌交主进程加密保管。
   * @param session 服务端返回的双令牌与用户信息（契约 AuthSession）。
   * @returns refresh 令牌是否已交主进程保管成功；false 时本次会话可用但重启需重新登录。
   */
  async function applySession(session: AuthSession): Promise<boolean> {
    setAccessToken(session.accessToken)
    user.value = session.user
    scheduleRefresh(session.expiresIn)
    restoreTried = true
    try {
      await desktop.setRefreshToken(session.refreshToken)
      return true
    } catch {
      // 系统加密存储不可用时主进程拒绝明文保存：本次会话照常可用，重启需重新登录
      return false
    }
  }

  /**
   * 查询系统是否已初始化（GET /setup/status，无需登录）：
   * 未初始化时登录页引导部署者创建首个管理员，已初始化直接进登录表单。
   * @returns true 已初始化；false 尚未创建首个管理员。
   * @throws ApiError：status 0 服务端不可达，调用方按已初始化处理不误导创建。
   */
  async function setupStatus(): Promise<boolean> {
    // status：服务端初始化状态，initialized 为 false 时才显示创建管理员表单
    const status = await apiFetch<SetupStatus>('/setup/status')
    return status.initialized
  }

  /**
   * 初始化创建首个管理员（POST /setup/admin）：须带服务端启动日志打印的一次性初始化令牌，
   * 成功返回登录会话直接进入主界面；创建后此接口永久关闭。
   * @param setupToken 一次性初始化令牌。
   * @param email 管理员登录邮箱。
   * @param password 管理员密码，至少 8 位。
   * @param name 管理员显示姓名。
   * @param deviceName 设备名回退文案，同 login；契约暂未收此字段，服务端补上后即生效。
   * @returns refresh 令牌是否已交主进程保管成功，同 login。
   * @throws ApiError：403 初始化令牌不正确、409 系统已初始化、400 参数不合法。
   */
  async function setupAdmin(
    setupToken: string,
    email: string,
    password: string,
    name: string,
    deviceName: string,
  ): Promise<boolean> {
    // session：创建成功返回的登录会话，与登录走同一落地路径；deviceName 优先真实本机名
    const session = await apiFetch<AuthSession>('/setup/admin', {
      method: 'POST',
      body: JSON.stringify({
        setupToken,
        email,
        password,
        name,
        deviceName: await resolveDeviceName(deviceName),
      }),
    })
    return applySession(session)
  }

  /**
   * 发送邮箱验证码（POST /auth/verification-codes）：注册与忘记密码共用，
   * 6 位、10 分钟有效、同邮箱 60 秒内只能发一次。无论邮箱是否已注册服务端都返回成功，
   * 邮件服务未接通时用户实际收不到码，调用方须如实提示收不到联系管理员。
   * @param email 接收验证码的邮箱。
   * @param purpose 用途：register 注册，reset_password 忘记密码重置。
   * @returns 有效期与重发间隔秒数，前端据此做倒计时。
   * @throws ApiError：429 发送太频繁、400 邮箱格式不合法、status 0 服务端不可达。
   */
  async function sendVerificationCode(
    email: string,
    purpose: 'register' | 'reset_password',
  ): Promise<VerificationCodeResult> {
    return apiFetch<VerificationCodeResult>('/auth/verification-codes', {
      method: 'POST',
      body: JSON.stringify({ email, purpose }),
    })
  }

  /**
   * 员工自注册（POST /auth/register）：邮箱加验证码加密码，成功返回登录会话直接进入主界面，
   * 只有最基础权限。管理员关闭自注册时服务端返回 403。
   * @param email 注册邮箱，同时作为登录账号。
   * @param code 邮箱收到的 6 位验证码。
   * @param password 登录密码，至少 8 位。
   * @param name 显示姓名。
   * @param deviceName 设备名回退文案，同 login；契约暂未收此字段，服务端补上后即生效。
   * @returns refresh 令牌是否已交主进程保管成功，同 login。
   * @throws ApiError：400 验证码错误或已过期、403 自注册已关闭、409 邮箱已注册。
   */
  async function register(
    email: string,
    code: string,
    password: string,
    name: string,
    deviceName: string,
  ): Promise<boolean> {
    // session：注册成功返回的登录会话，与登录走同一落地路径；deviceName 优先真实本机名
    const session = await apiFetch<AuthSession>('/auth/register', {
      method: 'POST',
      body: JSON.stringify({
        email,
        code,
        password,
        name,
        deviceName: await resolveDeviceName(deviceName),
      }),
    })
    return applySession(session)
  }

  /**
   * 忘记密码重置（POST /auth/reset-password）：验证码校验通过后设置新密码，
   * 成功后全部设备令牌失效，须回登录页用新密码重新登录，本函数不自动登录。
   * @param email 账号邮箱。
   * @param code 邮箱收到的 6 位验证码（purpose 为 reset_password）。
   * @param newPassword 新密码，至少 8 位。
   * @throws ApiError：400 验证码错误或已过期、status 0 服务端不可达。
   */
  async function resetPassword(email: string, code: string, newPassword: string): Promise<void> {
    await apiFetch<void>('/auth/reset-password', {
      method: 'POST',
      body: JSON.stringify({ email, code, newPassword }),
    })
  }

  /**
   * 重新拉个人信息（GET /me）覆盖本地登录态：系统身份可能被其他管理员
   * 或自己刚改掉（降级/停用），界面显隐必须以服务端当前 role 为准，
   * 不能信登录时缓存的旧 role。拉取失败保留本地值并返回 null，调用方兜底。
   * @returns 服务端最新用户；失败为 null。
   */
  async function refreshMe(): Promise<User | null> {
    try {
      // me：服务端最新个人信息，含当前系统身份
      const me = await apiFetch<User>('/me')
      user.value = me
      return me
    } catch {
      return null
    }
  }

  /**
   * 本地同步自己的姓名与系统身份：编辑自己成功但 /me 拉取失败时兜底，
   * 避免界面仍按旧管理员身份显示管理入口。未登录时什么都不做。
   * @param name 服务端返回的最新姓名。
   * @param role 服务端返回的最新系统身份。
   */
  function applySelfIdentity(name: string, role: User['role']): void {
    if (user.value) user.value = { ...user.value, name, role }
    if (role !== 'admin') pendingApplyCount.value = 0
  }

  /**
   * 修改显示姓名（PATCH /me）：邮箱是账号标识不可改。成功后以服务端返回的
   * 个人信息覆盖本地登录态，界面称呼随即更新。
   * @param name 新的显示姓名，1-50 字。
   * @throws ApiError：400 姓名不合法、401 登录已失效。
   */
  async function updateName(name: string): Promise<void> {
    user.value = await apiFetch<User>('/me', {
      method: 'PATCH',
      body: JSON.stringify({ name }),
    })
  }

  /**
   * 修改密码（PUT /me/password）：校验当前密码后设置新密码，
   * 成功后其他设备令牌失效，当前设备保持登录，首次改密标记一并清除。
   * @param currentPassword 当前密码。
   * @param newPassword 新密码，至少 8 位。
   * @throws ApiError：401 当前密码不正确、400 新密码不合法。
   */
  async function changePassword(currentPassword: string, newPassword: string): Promise<void> {
    await apiFetch<void>('/me/password', {
      method: 'PUT',
      body: JSON.stringify({ currentPassword, newPassword }),
    })
    // 改密成功服务端已清首次改密标记：先本地清门禁，再拉 /me 以服务端最新信息为准
    if (user.value) user.value = { ...user.value, mustChangePassword: false }
    try {
      user.value = await apiFetch<User>('/me')
    } catch {
      // /me 拉取失败不推翻已成功的改密，本地已清标记，个人信息下次恢复时刷新
    }
  }

  /**
   * 更换头像（PUT /me/avatar，multipart 上传）：服务端校验图片格式与 5MB 上限，
   * 成功返回含新头像地址的个人信息，覆盖本地登录态后界面随即刷新。
   * @param file 用户选择的图片文件。
   * @throws ApiError：400 不是图片或超过大小上限、401 登录已失效。
   */
  async function uploadAvatar(file: File): Promise<void> {
    // form：multipart 表单，字段名 file 与契约一致；Content-Type 由浏览器自动带边界
    const form = new FormData()
    form.append('file', file)
    user.value = await apiFetch<User>('/me/avatar', { method: 'PUT', body: form })
  }

  /**
   * 常用设备列表（GET /me/devices）：各端登录设备按最近活跃倒序，
   * 来源端为登录时记录的 X-Client-Platform。
   * @returns 设备条目列表，current 标记当前设备。
   * @throws ApiError：401 登录已失效、status 0 服务端不可达。
   */
  async function listDevices(): Promise<Device[]> {
    // result：契约返回 { items } 包裹的设备列表
    const result = await apiFetch<{ items: Device[] }>('/me/devices')
    return result.items
  }

  /**
   * 移除设备远程下线（DELETE /me/devices/{deviceId}）：吊销该设备令牌，
   * 该设备下次请求即被要求重新登录。当前设备不可移除自己（界面不给入口）。
   * @param deviceId 设备标识，来自常用设备列表。
   * @throws ApiError：404 设备不存在、401 登录已失效。
   */
  async function removeDevice(deviceId: string): Promise<void> {
    await apiFetch<void>(`/me/devices/${encodeURIComponent(deviceId)}`, { method: 'DELETE' })
  }

  /**
   * 注销账号（DELETE /me）：逻辑删除，账号停用、全部令牌失效、不能再登录，
   * 对话与审计保留供管理员追溯，不删除数据。须输入当前密码确认；
   * 唯一管理员不可注销自己，服务端返回 409。成功后清本地登录态与主进程凭据，
   * 由调用方跳回登录页。
   * @param password 当前密码，确认是本人操作。
   * @throws ApiError：401 密码不正确、409 唯一管理员不可注销。
   */
  async function deleteAccount(password: string): Promise<void> {
    await apiFetch<void>('/me', { method: 'DELETE', body: JSON.stringify({ password }) })
    // 注销成功后服务端令牌已全部失效：本地清登录态，主进程清凭据（吊销请求失败也照常清）
    await logout()
  }

  /**
   * 启动恢复登录态：主进程 refresh 换会话后，再 GET /me 核对并刷新个人信息
   * （姓名、邮箱、角色以服务端最新为准）。并发调用共享同一次恢复。
   * @returns true 表示已恢复登录；false 表示需重新登录。
   */
  async function restore(): Promise<boolean> {
    if (user.value) return true
    if (restoreTried) return false
    restoring ??= (async () => {
      restoreTried = true
      if (!(await refresh())) return false
      try {
        // me：服务端最新个人信息，覆盖 refresh 返回的用户快照
        const me = await apiFetch<User>('/me')
        user.value = me
      } catch {
        // /me 失败（如刚换的令牌已被吊销）按未登录处理，不拿旧快照假装已登录
        clearLocal()
        return false
      }
      return true
    })()
    return restoring
  }

  /**
   * 退出登录：主进程带 refresh 令牌调服务端 /auth/logout 吊销当前设备令牌并清本地凭据，
   * 渲染层清内存令牌与登录态；之后由调用方负责跳回登录页。
   * 服务端不可达时本地照常退出（主进程保证清凭据），不卡在已登录界面。
   */
  async function logout(): Promise<void> {
    // token：当前 access 令牌，作退出请求的身份头；清本地前先取
    const token = getAccessToken()
    clearLocal()
    restoreTried = true
    await desktop.logoutSession(token)
  }

  return {
    user,
    isAdmin,
    mustChangePassword,
    pendingApplyCount,
    refreshPendingApplyCount,
    // refresh：SSE 等长连接遇 401 时先换新 access 令牌再重连，不把生成中回答误报失败
    refresh,
    refreshMe,
    applySelfIdentity,
    login,
    restore,
    logout,
    setupStatus,
    setupAdmin,
    sendVerificationCode,
    register,
    resetPassword,
    updateName,
    changePassword,
    uploadAvatar,
    listDevices,
    removeDevice,
    deleteAccount,
  }
})
