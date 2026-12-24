/**
 * 骨架阶段的接口 mock 数据：正式服务端未接通前，用与契约占位类型（./types）
 * 形态一致的假数据撑起界面联调；接入真实 REST 后本文件整体删除，
 * 页面代码不应依赖这里的具体内容（id、标题等都只是示例）。
 */
import type { Conversation, ModelOption } from './types'

/**
 * 演示用会话列表：同时包含普通对话（chat）与任务（task）两种 kind，
 * 让左侧列表的分组/图标在无后端时也能完整呈现；更新时间取当前时刻，
 * 使列表时间显示为「今天」，不随演示日期变旧。
 */
export const mockConversations: Conversation[] = [
  { id: 'c1', kind: 'chat', title: '报销流程怎么走', updatedAt: new Date().toISOString() },
  { id: 'c2', kind: 'chat', title: '年假制度', updatedAt: new Date().toISOString() },
  { id: 't1', kind: 'task', title: '整理本周周报', updatedAt: new Date().toISOString() },
]
/**
 * 演示用可选模型列表：只放一个公司统一配置的默认模型（scope 为 company），
 * 对应「管理员统一配模型」的默认形态；员工个人 Key 的模型（personal）不在此 mock。
 */
export const mockModels: ModelOption[] = [{ id: 'm1', name: '公司默认模型', scope: 'company' }]
