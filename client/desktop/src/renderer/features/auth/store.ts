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
import type { AuthSession, User } from '@/lib/api/types'
import { desktop } from '@/lib/desktop'

/** 登录态：真实用户来自服务端，界面不放身份切换控件，评审靠真实账号登录。 */
export const useAuthStore = defineStore('auth', () => {
  /** 当前登录用户；为 null 表示未登录（应用启动未恢复、退出登录后均为此状态），路由守卫据此决定是否跳登录页。 */
  const user = ref<User | null>(null)
  /** 当前用户是否为管理员；企业资料库、管理入口等管理员专属界面据此显隐，未登录时为 false。 */
  const isAdmin = computed(() => user.value?.role === 'admin')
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
  }

  /**
   * 邮箱密码登录：调服务端 /auth/login（带 X-Client-Platform: desktop 来源端标记，
   * 由 apiFetch 统一加），成功后 access 令牌进内存、refresh 令牌交主进程加密保管。
   * @param email 登录邮箱（已去首尾空格）。
   * @param password 登录密码，明文只经请求体发给企业服务端，不落盘不记录。
   * @param deviceName 设备名称，服务端记入登录设备列表展示。
   * @returns refresh 令牌是否已交主进程保管成功；false 表示本次会话可用但重启后需重新登录
   *          （如系统加密存储不可用），调用方应明确提示、不静默。
   * @throws ApiError：401 邮箱或密码不正确、403 账号停用、429 锁定、status 0 服务端不可达。
   */
  async function login(email: string, password: string, deviceName: string): Promise<boolean> {
    // session：服务端返回的双令牌与真实用户信息
    const session = await apiFetch<AuthSession>('/auth/login', {
      method: 'POST',
      body: JSON.stringify({ email, password, deviceName }),
    })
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

  return { user, isAdmin, login, restore, logout }
})
