/**
 * 界面语言测试：守住「默认随系统、手动偏好优先、只支持中英两种」与
 * 「语言包中英一一对应、切换 locale 文案即时变化、偏好可持久化」的约定。
 * 曾出现切换 English 界面不变的事故（文案硬编码、未走语言包），
 * 故除判定规则外，还钉死语言包完整性与切换生效两件事。
 */
import { describe, expect, it } from 'vitest'
import { LOCAL_CAPABILITIES } from '../src/shared/capabilities'
import { mergeSettings } from '../src/shared/settings'
import { i18n } from '../src/renderer/i18n'
import { resolveLocale } from '../src/renderer/i18n/locale'
import admin from '../src/renderer/i18n/messages/admin'
import auth from '../src/renderer/i18n/messages/auth'
import chat from '../src/renderer/i18n/messages/chat'
import pages from '../src/renderer/i18n/messages/pages'
import notifications from '../src/renderer/i18n/messages/notifications'
import plugins from '../src/renderer/i18n/messages/plugins'
import settings from '../src/renderer/i18n/messages/settings'
import shell from '../src/renderer/i18n/messages/shell'

/** 全部语言包片段：与 i18n/index.ts 的合并清单保持一致 */
const FRAGMENTS = [shell, auth, pages, chat, settings, admin, notifications, plugins] as const

/**
 * 把文案树展开为「点路径 -> 文案」的扁平表，供中英 key 对照。
 * @param tree 文案树（叶子为字符串，中间节点为分组对象）
 * @param prefix 当前路径前缀，递归时拼接
 * @param out 累积结果表，递归共用
 * @returns 扁平化后的 key 到文案映射
 */
function flatten(
  tree: Record<string, unknown>,
  prefix = '',
  out = new Map<string, string>(),
): Map<string, string> {
  for (const [key, value] of Object.entries(tree)) {
    // path：当前节点的完整点路径，如 settings.caps.microphone.name
    const path = prefix ? `${prefix}.${key}` : key
    if (value && typeof value === 'object') flatten(value as Record<string, unknown>, path, out)
    else out.set(path, String(value))
  }
  return out
}

/**
 * 合并全部片段得到某语言的完整扁平文案表。
 * @param locale 目标语言（'zh-CN' 或 'en-US'）
 * @returns 该语言全部 key 到文案的映射
 */
function mergedFlat(locale: 'zh-CN' | 'en-US'): Map<string, string> {
  // merged：逐片段合并顶层命名空间后再扁平化
  const merged: Record<string, unknown> = {}
  for (const fragment of FRAGMENTS) Object.assign(merged, fragment[locale])
  return flatten(merged)
}

// resolveLocale 的两个输入：系统语言与本地保存的手动偏好，验证优先级与回落
describe('resolveLocale 默认随系统语言', () => {
  // 无手动偏好时随系统：一切中文变体（简/繁）归到简体中文包，
  // 非中文系统（含暂不支持的日文）统一回落英文
  it('中文系统用中文，其他用英文', () => {
    expect(resolveLocale('zh-CN')).toBe('zh-CN')
    expect(resolveLocale('zh-TW')).toBe('zh-CN')
    expect(resolveLocale('en-US')).toBe('en-US')
    expect(resolveLocale('ja-JP')).toBe('en-US')
  })
  // 用户手动切换过的偏好压过系统语言（双向都成立）；
  // 偏好值非法/不支持（如 fr-FR）时忽略它、回落到按系统判定，不让界面无语言可用
  it('手动切换的本地偏好优先于系统语言', () => {
    expect(resolveLocale('zh-CN', 'en-US')).toBe('en-US')
    expect(resolveLocale('en-US', 'zh-CN')).toBe('zh-CN')
    expect(resolveLocale('zh-CN', 'fr-FR')).toBe('zh-CN')
    // 'system' 偏好即跟随系统，不锁死某种语言
    expect(resolveLocale('en-US', 'system')).toBe('en-US')
    expect(resolveLocale('zh-CN', 'system')).toBe('zh-CN')
  })
})

// 语言包完整性：中英 key 必须一一对应，否则英文界面会回退显示中文或键名
describe('语言包中英一一对应', () => {
  // zh/en：两套完整文案表，key 集合与插值占位符都必须一致
  const zh = mergedFlat('zh-CN')
  const en = mergedFlat('en-US')
  it('key 集合完全一致且数量充足', () => {
    expect([...zh.keys()].sort()).toEqual([...en.keys()].sort())
    // 全界面文案已抽取，key 数应为数百级，防止有人把语言包掏空
    expect(zh.size).toBeGreaterThan(500)
  })
  it('插值占位符两边一致', () => {
    // placeholders：提取文案中的 {name} 占位名集合
    const placeholders = (text: string) =>
      [...text.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort()
    for (const [key, text] of zh) {
      expect(placeholders(en.get(key) ?? ''), key).toEqual(placeholders(text))
    }
  })
  it('16 项本地能力中英名称与说明齐全', () => {
    for (const id of LOCAL_CAPABILITIES) {
      expect(zh.get(`settings.caps.${id}.name`), id).toBeTruthy()
      expect(zh.get(`settings.caps.${id}.desc`), id).toBeTruthy()
      expect(en.get(`settings.caps.${id}.name`), id).toBeTruthy()
      expect(en.get(`settings.caps.${id}.desc`), id).toBeTruthy()
    }
    // 高风险两项另有开启确认文案
    expect(zh.get('settings.caps.run-command.risk')).toBeTruthy()
    expect(en.get('settings.caps.local-network.risk')).toBeTruthy()
  })
})

// 切换生效：改 locale 后同一 key 取到的文案随之变化（防硬编码文案回归）
describe('切换 locale 文案即时变化', () => {
  it('zh 与 en 取到不同文案且为预期译文', () => {
    // 直接用应用内真实 i18n 实例（语言包已合并注册），切换其 locale 验证取词变化
    i18n.global.locale.value = 'zh-CN'
    expect(i18n.global.t('shell.navSettings')).toBe('设置')
    expect(i18n.global.t('settings.caps.microphone.name')).toBe('麦克风')
    i18n.global.locale.value = 'en-US'
    expect(i18n.global.t('shell.navSettings')).toBe('Settings')
    expect(i18n.global.t('settings.caps.microphone.name')).toBe('Microphone')
    // 插值文案在英文下同样组装正确
    expect(i18n.global.t('settings.authMode.tip', { name: 'Read only' })).toContain('Read only')
    i18n.global.locale.value = 'zh-CN'
  })
})

// 文案可编译：vue-i18n 消息语法里 @、| 等是特殊符，未转义会让渲染抛错整页空白
// （曾有占位符含 name@company.com 未转义，点「注册」整页变白），故逐条真实取词验证
describe('全部文案可编译渲染', () => {
  it('中英每个 key 经 t() 取词不抛错', () => {
    for (const locale of ['zh-CN', 'en-US'] as const) {
      i18n.global.locale.value = locale
      for (const [key, text] of mergedFlat(locale)) {
        // params：为文案里的每个 {name} 占位符填入示例值，避免缺参干扰编译验证
        const params: Record<string, string> = {}
        for (const m of text.matchAll(/\{(\w+)\}/g)) if (m[1]) params[m[1]] = 'x'
        expect(() => i18n.global.t(key, params), `${locale} ${key}`).not.toThrow()
        expect(i18n.global.t(key, params), `${locale} ${key}`).toBeTruthy()
      }
    }
    i18n.global.locale.value = 'zh-CN'
  })
})

// 偏好持久化：语言偏好随设置落盘，非法值回落跟随系统
describe('语言偏好持久化', () => {
  it('默认跟随系统，合法偏好保留、非法回落', () => {
    expect(mergeSettings(undefined).locale).toBe('system')
    expect(mergeSettings({ locale: 'en-US' }).locale).toBe('en-US')
    expect(mergeSettings({ locale: 'zh-CN' }).locale).toBe('zh-CN')
    expect(mergeSettings({ locale: 'fr-FR' }).locale).toBe('system')
  })
})
