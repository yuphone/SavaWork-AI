/**
 * 通知 store：未读角标、SSE 实时订阅与系统通知联动的全局状态。
 *
 * 生命周期由 MainLayout 按登录态驱动：登录后 start()、退出/卸载 stop()。
 * 实时机制与聊天 SSE 同风格：apiFetchStream 带鉴权长连接逐块解析，
 * 断线按退避（1/2/5/10/30 秒封顶）自动重连并带 Last-Event-ID 补推；
 * 每轮连上后先拉一次未读数校准角标，防补推遗漏或重复计数。
 * 收到新通知时：未读数加一、侧栏角标与程序坞/任务栏角标同步、
 * 经 desktop.showNotification 弹系统通知（主进程按 notification
 * 本地能力授权拦截，未授权静默不发；浏览器预览为空操作）。
 * 同一条通知按 id 去重，断线补推与重连重复推送不重复弹窗、不重复计数。
 */
import { defineStore } from 'pinia'
import { ref } from 'vue'
import {
  getUnreadNotificationCount,
  subscribeNotificationStream,
  type AppNotification,
} from '@/lib/api/notifications'
import { desktop } from '@/lib/desktop'

/** 断线重连退避秒数序列：逐轮拉长、最后一档封顶，避免服务端故障时忙重连。 */
const RECONNECT_DELAYS_SECONDS = [1, 2, 5, 10, 30] as const
/** 已见通知 id 集合上限：只防近期补推重复，超限清空重记，避免长驻内存无限涨。 */
const SEEN_ID_LIMIT = 500

/** 通知全局状态：未读数供侧栏角标，incomingSeq 供通知页感知新通知刷新列表。 */
export const useNotificationsStore = defineStore('notifications', () => {
  /** 未读通知数：侧栏角标数字；0 时角标隐藏。权威值以服务端未读数接口为准校准。 */
  const unreadCount = ref(0)
  /**
   * 新通知到达序号：每收到一条此前未见的通知加一。
   * 通知页 watch 它即可在打开期间实时刷新列表，不必轮询。
   */
  const incomingSeq = ref(0)
  /** 最近一条新到达的通知；通知页可据此提示，尚无新通知时为 null。 */
  const latestIncoming = ref<AppNotification | null>(null)
  /** SSE 是否已连接：仅供内部判断与调试展示，断线重连期间为 false。 */
  const connected = ref(false)

  /** 当前订阅的取消控制器；stop() 时 abort 断开长连接，未启动时为 null。 */
  let abortController: AbortController | null = null
  /** 订阅代次：每次 start/stop 加一，旧一轮循环醒来发现代次变了即退出，防双连接。 */
  let generation = 0
  /** 最后收到的 SSE 事件编号，断线重连以 Last-Event-ID 承接补推。 */
  let lastEventId = ''
  /** 已见通知 id 集合：补推/重连重复推送去重，防重复弹窗与重复计数。 */
  const seenIds = new Set<string>()

  /**
   * 同步程序坞/任务栏角标为当前未读数（0 清除）。
   * 主进程按 notification 授权拦截，未授权不设置；失败静默，
   * 角标是锦上添花，不能拖垮通知主流程。
   */
  function syncBadge(): void {
    void desktop.setBadge(unreadCount.value).catch(() => undefined)
  }

  /**
   * 以服务端为准校准未读数：启动、每轮重连成功、标记已读/删除后调用。
   * 拉取失败保留旧值不报错（角标暂时不准好过弹错误打扰），
   * 下一轮重连或操作成功后会再次校准。
   */
  async function refreshUnreadCount(): Promise<void> {
    try {
      unreadCount.value = await getUnreadNotificationCount()
      syncBadge()
    } catch {
      // 校准失败保留旧角标，不打扰用户
    }
  }

  /**
   * 处理一条 SSE 推送的新通知：去重后未读加一、同步角标、
   * 弹系统通知并通知打开中的通知页刷新。已读状态的推送
   * （如其他端已读后同步）只登记去重，不计数不弹窗。
   * @param notification 服务端推送的通知本体。
   */
  function handleIncoming(notification: AppNotification): void {
    if (seenIds.has(notification.id)) return
    if (seenIds.size >= SEEN_ID_LIMIT) seenIds.clear()
    seenIds.add(notification.id)
    latestIncoming.value = notification
    incomingSeq.value += 1
    if (notification.read) return
    unreadCount.value += 1
    syncBadge()
    // 系统通知：标题用通知标题、正文用通知正文（无正文传空串）；
    // 是否真弹由主进程按 notification 本地能力授权决定
    void desktop
      .showNotification(notification.title, notification.body ?? '')
      .catch(() => undefined)
  }

  /**
   * 可被取消的等待：退避期间 stop() 触发 abort 时立即醒来退出，
   * 不让已退出的订阅循环在后台继续重连。
   * @param ms 等待毫秒数。
   * @param signal 本轮订阅的取消信号。
   * @returns 等满或被取消时 resolve（不抛错，调用方查 signal 状态决定去留）。
   */
  function abortableDelay(ms: number, signal: AbortSignal): Promise<void> {
    return new Promise((resolve) => {
      if (signal.aborted) {
        resolve()
        return
      }
      // timer：退避定时器句柄，取消时清掉
      const timer = setTimeout(resolve, ms)
      signal.addEventListener(
        'abort',
        () => {
          clearTimeout(timer)
          resolve()
        },
        { once: true },
      )
    })
  }

  /**
   * 订阅主循环：一轮长连接断开（服务端关闭、网络中断、401 等）
   * 后按退避重连，直到 stop() 或代次被新一轮 start 取代。
   * 每轮连接前先校准未读数；401 时校准同样失败、角标保留旧值，
   * 登录失效由路由守卫与退出流程 stop 本订阅，不在此处跳登录页。
   * @param gen 本轮代次，与 generation 不一致说明已被取代，立即退出。
   * @param signal 本轮取消信号。
   */
  async function subscribeLoop(gen: number, signal: AbortSignal): Promise<void> {
    // attempt：连续失败轮数，决定退避档位；成功连上收到事件后清零
    let attempt = 0
    while (gen === generation && !signal.aborted) {
      try {
        await refreshUnreadCount()
        if (gen !== generation || signal.aborted) return
        connected.value = true
        lastEventId = await subscribeNotificationStream(lastEventId, signal, (event) => {
          // 收到事件说明连接健康，退避档位清零
          attempt = 0
          handleIncoming(event.notification)
        })
      } catch {
        // 主动 abort（退出登录/卸载）不算故障，直接退出循环
        if (signal.aborted || gen !== generation) return
        // 其余失败（网络中断、服务端关闭、401）走退避重连
      }
      connected.value = false
      if (gen !== generation || signal.aborted) return
      // delaySeconds：本轮退避秒数，按失败轮数取档、最后一档封顶
      const delaySeconds =
        RECONNECT_DELAYS_SECONDS[Math.min(attempt, RECONNECT_DELAYS_SECONDS.length - 1)] ?? 30
      attempt += 1
      await abortableDelay(delaySeconds * 1000, signal)
    }
  }

  /**
   * 启动通知订阅（登录后由 MainLayout 调用）：重复调用先停旧一轮，
   * 保证同一时刻只有一条长连接。启动即校准未读数并开始长连接。
   */
  function start(): void {
    stop()
    generation += 1
    // gen：本轮代次，传给循环防旧轮次复活
    const gen = generation
    abortController = new AbortController()
    void subscribeLoop(gen, abortController.signal)
  }

  /**
   * 停止通知订阅（退出登录、主布局卸载时调用）：断开长连接、
   * 清未读角标与程序坞角标、清去重与断点，避免换账号串通知。
   */
  function stop(): void {
    generation += 1
    abortController?.abort()
    abortController = null
    connected.value = false
    unreadCount.value = 0
    latestIncoming.value = null
    lastEventId = ''
    seenIds.clear()
    syncBadge()
  }

  /**
   * 本地先行调整未读数（标记已读/删除未读时即时反馈），
   * 随后调用方再 refreshUnreadCount 以服务端为准校准。
   * @param delta 增减量（负数表示减少）；结果钳制不小于 0。
   */
  function adjustUnread(delta: number): void {
    unreadCount.value = Math.max(0, unreadCount.value + delta)
    syncBadge()
  }

  return {
    unreadCount,
    incomingSeq,
    latestIncoming,
    connected,
    start,
    stop,
    refreshUnreadCount,
    adjustUnread,
  }
})
