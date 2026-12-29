/**
 * 通知域纯逻辑测试：SSE 事件块解析（心跳忽略、坏事件隔离、事件编号承接）
 * 与点击跳转目标解析（targetType 优先、type 回落、管理员页权限分流、
 * low_score_review 与未知新类型不报错）。
 */
import { describe, expect, it } from 'vitest'
import {
  parseNotificationSseBlock,
  resolveNotificationTarget,
  type AppNotification,
} from '../src/renderer/lib/api/notifications'

/**
 * 组装一条最小通知供跳转解析测试：只给 type/targetType/targetId，
 * 其余字段填固定占位值。
 * @param partial 要覆盖的字段（type、targetType、targetId 等）。
 * @returns 完整的通知条目。
 */
function makeNotification(partial: Partial<AppNotification>): AppNotification {
  return {
    id: 'ntf_1',
    type: 'system',
    title: '测试通知',
    read: false,
    createdAt: '2026-12-28T00:00:00Z',
    ...partial,
  }
}

describe('parseNotificationSseBlock', () => {
  it('忽略心跳注释块与 heartbeat 事件块', () => {
    expect(parseNotificationSseBlock(': heartbeat')).toBeNull()
    expect(parseNotificationSseBlock('event: heartbeat\ndata: {}')).toBeNull()
  })

  it('解析 notification 事件并带出事件编号', () => {
    /** event：带 id 行的通知事件解析结果。 */
    const event = parseNotificationSseBlock(
      'id: 42\nevent: notification\ndata: {"id":"ntf_9","type":"access_request","title":"新申请","targetType":"access_request","targetId":"req_1","read":false,"createdAt":"2026-12-28T00:00:00Z"}',
    )
    expect(event?.eventId).toBe('42')
    expect(event?.notification).toMatchObject({ id: 'ntf_9', type: 'access_request' })
  })

  it('坏 JSON 与缺关键字段的事件返回 null，不拖垮整条流', () => {
    expect(parseNotificationSseBlock('data: {bad')).toBeNull()
    expect(parseNotificationSseBlock('data: {"type":"system"}')).toBeNull()
  })

  it('未知新类型（如 low_score_review）原样通过解析', () => {
    /** event：低分复盘类型通知解析结果。 */
    const event = parseNotificationSseBlock(
      'data: {"id":"ntf_2","type":"low_score_review","title":"低分待复盘","read":false,"createdAt":"2026-12-28T00:00:00Z"}',
    )
    expect(event?.notification.type).toBe('low_score_review')
  })
})

describe('resolveNotificationTarget', () => {
  it('会话目标打开聊天并定位会话', () => {
    expect(
      resolveNotificationTarget(
        makeNotification({ type: 'task_done', targetType: 'conversation', targetId: 'conv_1' }),
        false,
      ),
    ).toEqual({ kind: 'conversation', conversationId: 'conv_1' })
  })

  it('权限申请：管理员去审批子页面，员工去我的申请', () => {
    /** item：新权限申请通知。 */
    const item = makeNotification({ type: 'access_request', targetType: 'access_request', targetId: 'req_1' })
    expect(resolveNotificationTarget(item, true)).toEqual({
      kind: 'route',
      path: '/admin',
      query: { sec: 'apply' },
    })
    expect(resolveNotificationTarget(item, false)).toEqual({
      kind: 'route',
      path: '/applications',
    })
  })

  it('无 targetType 时按类型回落：批准/驳回/授权变化去我的申请，自动化去自动化页', () => {
    expect(resolveNotificationTarget(makeNotification({ type: 'access_approved' }), false)).toEqual({
      kind: 'route',
      path: '/applications',
    })
    expect(resolveNotificationTarget(makeNotification({ type: 'grant_revoked' }), false)).toEqual({
      kind: 'route',
      path: '/applications',
    })
    expect(resolveNotificationTarget(makeNotification({ type: 'automation_failed' }), false)).toEqual({
      kind: 'route',
      path: '/automation',
    })
    expect(resolveNotificationTarget(makeNotification({ type: 'plugin_disabled' }), false)).toEqual({
      kind: 'route',
      path: '/plugins',
    })
  })

  it('低分复盘：管理员去低分子页面，员工无跳转', () => {
    /** item：低分复盘通知。 */
    const item = makeNotification({ type: 'low_score_review' })
    expect(resolveNotificationTarget(item, true)).toEqual({
      kind: 'route',
      path: '/admin',
      query: { sec: 'low' },
    })
    expect(resolveNotificationTarget(item, false)).toBeNull()
  })

  it('系统通知与未知新类型无跳转，只标记已读', () => {
    expect(resolveNotificationTarget(makeNotification({ type: 'system' }), true)).toBeNull()
    expect(resolveNotificationTarget(makeNotification({ type: 'future_type' }), true)).toBeNull()
  })
})
