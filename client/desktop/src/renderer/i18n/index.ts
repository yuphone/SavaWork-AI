/**
 * 国际化实例装配：把各功能组的语言包片段合并注册到 vue-i18n，
 * 并按「本地偏好优先、否则跟随系统语言」决定启动语言。
 * 语言解析规则本身在 ./locale，这里只负责读环境并创建实例。
 *
 * 语言包按功能组拆在 ./messages/ 下（shell/auth/pages/chat/settings/admin/notifications/plugins），
 * 每组片段同时给出 zh-CN 与 en-US 两套同结构文案；新增文案时在所属组
 * 片段里中英同步添加，界面用 t('组.键') 取词，禁止硬编码文案。
 */
import { createI18n } from 'vue-i18n'
import admin from './messages/admin'
import auth from './messages/auth'
import chat from './messages/chat'
import notifications from './messages/notifications'
import pages from './messages/pages'
import plugins from './messages/plugins'
import settings from './messages/settings'
import shell from './messages/shell'
import { resolveLocale } from './locale'

/**
 * 语言偏好在 localStorage 中的键名。
 * 设置页切换语言时写入此键（同时持久化到主进程设置供托盘/弹窗选语言），
 * 下次启动读出；导出供写入方共用，避免两处各写一份字符串导致键名不一致。
 */
export const LOCALE_STORAGE_KEY = 'savawork.locale'

/** 全部语言包片段清单：合并顺序即覆盖顺序，后组同名键覆盖前组（common 只在 shell 组定义） */
const FRAGMENTS = [shell, auth, pages, chat, settings, admin, notifications, plugins] as const

/**
 * 语言包文案树：叶子为文案字符串，中间节点为分组对象（与 vue-i18n 的 LocaleMessage 结构一致）。
 * 片段文件均按此结构导出，合并结果直接供 createI18n 使用。
 */
export type MessageTree = { [key: string]: string | MessageTree }

/**
 * 合并某一语言的全部片段为一份完整语言包。
 * @param locale 目标语言（'zh-CN' 或 'en-US'）
 * @returns 该语言的完整文案表，供 createI18n 的 messages 使用
 */
function mergeMessages(locale: 'zh-CN' | 'en-US'): MessageTree {
  // merged：逐片段浅合并顶层命名空间（shell/common/auth/chat/settings/admin 等）
  const merged: MessageTree = {}
  for (const fragment of FRAGMENTS) Object.assign(merged, fragment[locale])
  return merged
}

/**
 * 全局 i18n 实例，在 main.ts 注册到应用。
 * legacy: false 使用 Composition API 模式（useI18n）；
 * fallbackLocale 为简体中文：某词条在当前语言包缺失时回退中文，
 * 而不是把键名直接显示给用户。
 */
export const i18n = createI18n({
  legacy: false,
  // 启动语言：本地偏好优先、否则跟随系统；typeof 守卫使本模块在无 DOM 的测试环境也能安全导入
  locale: resolveLocale(
    typeof navigator === 'undefined' ? '' : navigator.language,
    typeof localStorage === 'undefined' ? null : localStorage.getItem(LOCALE_STORAGE_KEY),
  ),
  fallbackLocale: 'zh-CN',
  messages: { 'zh-CN': mergeMessages('zh-CN'), 'en-US': mergeMessages('en-US') },
})
