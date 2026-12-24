/**
 * 界面语言的取值与解析规则（纯逻辑，不依赖 vue-i18n 实例，
 * 便于单独测试）：应用只支持简体中文与英文两种语言，
 * 默认跟随系统语言，用户在设置里手动选过则以本地偏好为准。
 */

/** 应用实际使用的界面语言：简体中文 / 英文 */
export type AppLocale = 'zh-CN' | 'en-US'

/** 支持的语言清单，供设置页渲染语言选项；readonly 防止运行时被改动 */
export const SUPPORTED_LOCALES: readonly AppLocale[] = ['zh-CN', 'en-US']

/**
 * 用户的语言偏好：'system' 表示跟随系统语言，
 * 或直接指定某种语言。默认随系统，手动切换后以本地偏好为准。
 */
export type LocalePreference = 'system' | AppLocale

/**
 * 解析启动时应使用的界面语言。
 * @param systemLanguage 系统/浏览器语言标记，如 navigator.language（'zh-CN'、'en-US' 等）
 * @param stored 本地保存的偏好（localStorage 读出的原始值，可能为空或非法值）
 * @returns 最终语言：存过明确语言则用它；存的是 'system'、未存或非法值时
 *          按系统语言判断，中文系统用简体中文，其余一律英文
 */
export function resolveLocale(systemLanguage: string, stored?: string | null): AppLocale {
  if (stored === 'zh-CN' || stored === 'en-US') return stored
  // stored 为 'system' 或未设置：默认跟随系统语言
  return systemLanguage.toLowerCase().startsWith('zh') ? 'zh-CN' : 'en-US'
}
