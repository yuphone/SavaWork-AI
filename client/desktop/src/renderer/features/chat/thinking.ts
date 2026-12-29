/**
 * 思考过程展示纯逻辑：生成中展开、完成自动折叠，普通模型不冒充。
 *
 * 思考内容只来自服务端真实下发的 reasoningText 本地累积；
 * 未真实启用深度思考且无思考内容时不显示任何思考区块。
 */
import type { ChatMessage } from '@/lib/api/chat'

/**
 * 判断是否显示思考区块。
 * @param msg 回答消息。
 * @returns 有真实思考内容，或深度思考生成中时为 true。
 */
export function isThinkingVisible(msg: ChatMessage): boolean {
  return (
    msg.role === 'assistant' &&
    (Boolean(msg.reasoningContent?.trim()) ||
      (msg.status === 'generating' && Boolean(msg.deepThinking)))
  )
}

/**
 * 思考区块默认展开状态：生成中展开，终态（完成/停止/失败）折叠。
 * @param msg 回答消息。
 * @param override 用户手动切换状态，未切换时 undefined。
 * @returns 是否展开。
 */
export function isThinkingOpen(msg: ChatMessage, override?: boolean): boolean {
  if (override !== undefined) return override
  return msg.status === 'generating'
}
