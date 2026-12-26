/**
 * 聊天 SSE 事件块解析测试：钉死心跳忽略、多行 data 拼接、坏事件隔离，
 * 以及 delta/completed/error 三类关键事件的最小形态校验。
 */
import { describe, expect, it } from 'vitest'
import { parseSseBlock } from '../src/renderer/lib/api/chat'

describe('parseSseBlock', () => {
  it('忽略心跳注释块', () => {
    expect(parseSseBlock(': heartbeat')).toBeNull()
  })

  it('解析 delta 并拼接多行 data', () => {
    /** event：多行 data 解析结果。 */
    const event = parseSseBlock(
      'id: 3\nevent: delta\ndata: {"eventId":3,"messageId":"m1",\ndata: "type":"delta","text":"你好"}',
    )
    expect(event).toMatchObject({ eventId: 3, messageId: 'm1', type: 'delta', text: '你好' })
  })

  it('坏 JSON 与缺字段事件返回 null，不拖垮整条流', () => {
    expect(parseSseBlock('data: {bad')).toBeNull()
    expect(parseSseBlock('data: {"type":"delta"}')).toBeNull()
  })

  it('解析 completed 与 error 终态事件', () => {
    expect(
      parseSseBlock(
        'data: {"eventId":4,"messageId":"m1","type":"completed","message":{"id":"m1","role":"assistant","content":"完成","createdAt":"2026-12-26T00:00:00Z"}}',
      )?.type,
    ).toBe('completed')
    expect(
      parseSseBlock(
        'data: {"eventId":5,"messageId":"m1","type":"error","errorMessage":"模型不可用"}',
      ),
    ).toMatchObject({ type: 'error', errorMessage: '模型不可用' })
  })
})
