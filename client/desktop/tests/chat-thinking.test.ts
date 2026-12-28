/**
 * 思考折叠纯逻辑测试：普通模型不冒充、生成中展开、完成自动折叠、
 * 用户手动切换优先，停止/失败同样折叠留展开入口。
 */
import { describe, expect, it } from 'vitest'
import { isThinkingOpen, isThinkingVisible } from '../src/renderer/features/chat/thinking'
import type { ChatMessage } from '../src/renderer/lib/api/chat'

/** 构造回答消息：只填思考逻辑需要的字段。 */
function msg(partial: Partial<ChatMessage>): ChatMessage {
  return {
    id: 'm1',
    conversationId: 'c1',
    role: 'assistant',
    content: '',
    isSuperseded: false,
    createdAt: '2026-12-28T00:00:00Z',
    platform: 'desktop',
    ...partial,
  }
}

describe('thinking fold', () => {
  it('普通模型无思考内容不显示', () => {
    expect(isThinkingVisible(msg({ status: 'generating' }))).toBe(false)
    expect(isThinkingVisible(msg({ status: 'completed', content: '答' }))).toBe(false)
  })

  it('深度思考生成中显示且默认展开', () => {
    const m = msg({ status: 'generating', deepThinking: true, reasoningContent: '想' })
    expect(isThinkingVisible(m)).toBe(true)
    expect(isThinkingOpen(m)).toBe(true)
  })

  it('完成/停止/失败自动折叠，用户手动展开优先', () => {
    for (const status of ['completed', 'stopped', 'failed'] as const) {
      const m = msg({ status, deepThinking: true, reasoningContent: '想' })
      expect(isThinkingVisible(m)).toBe(true)
      expect(isThinkingOpen(m)).toBe(false)
      expect(isThinkingOpen(m, true)).toBe(true)
    }
  })
})
