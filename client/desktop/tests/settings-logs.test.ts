/**
 * 设置、更新提醒与日志规则测试：覆盖四组与用户体验/隐私直接相关的约定——
 * 设置默认值与非法值回落、更新提醒的触发条件、日志滚动清理上限、
 * 诊断日志脱敏。默认值被误改（如快捷键冲突、自动上报默认开）或
 * 脱敏漏项（邮箱/令牌随诊断报告外发）都是实际事故，故逐条钉死。
 */
import { describe, expect, it } from 'vitest'
import { desensitizeLog, selectLogsToDelete } from '../src/shared/logs'
import { mergeSettings, shouldRemindUpdate } from '../src/shared/settings'

// 设置合并：无存量时给全默认，有存量时合法保留、非法回落
describe('设置合并与默认值', () => {
  // 出厂默认值即产品约定：快捷键避开与另存为冲突的组合、更新默认走企业内网通道、
  // 诊断自动上报默认关闭（须管理员同意才上报）
  it('默认快捷键 Ctrl+Alt+S、服务端地址与更新通道有默认值', () => {
    // s：首次启动、无任何已保存设置时的合并结果
    const s = mergeSettings(undefined)
    expect(s.shortcut).toBe('Ctrl+Alt+S')
    expect(s.serverUrl).toBe('http://118.25.113.146:8000')
    expect(s.updateChannel).toBe('intranet')
    expect(s.autoReport).toBe(false)
  })
  // 已保存设置逐字段校验：合法的自定义值保留，非法枚举/类型逐项回落默认，
  // 不能因一个字段损坏就整份设置失效或把非法值带进运行状态
  it('非法字段回落默认，合法字段保留', () => {
    // s：快捷键合法、更新通道与自动上报非法的混合存量合并结果
    const s = mergeSettings({ shortcut: 'Ctrl+Shift+K', updateChannel: 'bogus', autoReport: 'x' })
    expect(s.shortcut).toBe('Ctrl+Shift+K')
    expect(s.updateChannel).toBe('intranet')
    expect(s.autoReport).toBe(false)
  })
})

// 更新提醒：有新版才提醒，且尊重用户「跳过此版/关闭更新」的选择，不反复打扰
describe('更新提醒规则', () => {
  // avail：检查到新版 0.2.0（当前 0.1.0）的典型结果，各用例共用
  const avail = { status: 'available' as const, currentVersion: '0.1.0', version: '0.2.0' }
  // 只有「确有新版」才提醒；已是最新、无更新源（未配置）都不得弹窗打扰
  it('有新版才提醒', () => {
    expect(shouldRemindUpdate(avail, { updateChannel: 'intranet', skippedVersion: '' })).toBe(true)
    expect(
      shouldRemindUpdate(
        { status: 'none', currentVersion: '0.1.0' },
        { updateChannel: 'intranet', skippedVersion: '' },
      ),
    ).toBe(false)
    expect(
      shouldRemindUpdate(
        { status: 'unconfigured', currentVersion: '0.1.0' },
        { updateChannel: 'public', skippedVersion: '' },
      ),
    ).toBe(false)
  })
  // 跳过的是当前新版则不再提醒，跳过的是旧版本则新版照常提醒（不能一跳永逸）；
  // 更新通道关闭时即使有新版也不自动提醒
  it('跳过此版本后不再提醒，关闭自动更新不自动提醒', () => {
    expect(shouldRemindUpdate(avail, { updateChannel: 'intranet', skippedVersion: '0.2.0' })).toBe(
      false,
    )
    expect(shouldRemindUpdate(avail, { updateChannel: 'intranet', skippedVersion: '0.1.9' })).toBe(
      true,
    )
    expect(shouldRemindUpdate(avail, { updateChannel: 'off', skippedVersion: '' })).toBe(false)
  })
})

// 日志滚动清理：本地日志保留 30 天、总量不超 100MB，防止长期运行撑爆磁盘
describe('日志滚动清理', () => {
  // day：一天的毫秒数，下方用它构造相对时间，避免写魔法数字
  const day = 24 * 60 * 60 * 1000
  // now：固定基准时刻（第 100 天），各文件修改时间相对它偏移
  const now = 100 * day
  // 超过 30 天的旧日志删除；但正在写入的当前日志即使时间戳异常旧也必须保留，
  // 删了会丢正在记录的诊断信息；未超期的保留
  it('删除超过 30 天的，保留当前日志', () => {
    // files：31 天前的旧日志、40 天前但为当前日志、1 天前的新日志
    const files = [
      { name: 'app-old.log', size: 10, mtimeMs: now - 31 * day },
      { name: 'app-today.log', size: 10, mtimeMs: now - 40 * day },
      { name: 'audit-new.log', size: 10, mtimeMs: now - day },
    ]
    expect(selectLogsToDelete(files, now, 'app-today.log')).toEqual(['app-old.log'])
  })
  // 未超期但总量超 100MB 时，从最旧开始删、删到不超限即停，
  // 尽量保留较新日志供排查问题，不能一超限就全删
  it('总量超 100MB 时最旧优先删到不超限', () => {
    // mb：1MB 的字节数，用它构造文件大小
    const mb = 1024 * 1024
    // files：60+60+10=130MB 超限，删最旧的 a.log 后剩 70MB 即达标
    const files = [
      { name: 'a.log', size: 60 * mb, mtimeMs: now - 3 * day },
      { name: 'b.log', size: 60 * mb, mtimeMs: now - 2 * day },
      { name: 'c.log', size: 10 * mb, mtimeMs: now - day },
    ]
    expect(selectLogsToDelete(files, now)).toEqual(['a.log'])
  })
})

// 诊断脱敏：报告外发前必须抹掉个人与凭据信息，漏一项即隐私/安全事故
describe('诊断日志脱敏', () => {
  // 一行日志同时埋邮箱、Bearer 令牌、主目录路径、sk- 密钥四类敏感信息，
  // 验证脱敏后四类都不残留原文
  it('去掉邮箱、令牌与主目录路径', () => {
    // out：脱敏后的日志文本，第二个参数为主目录路径（路径中含用户名，须一并抹掉）
    const out = desensitizeLog(
      'user zhangwei@company.com Bearer abc.def.ghi path /Users/zhangwei/app sk-1234567890',
      '/Users/zhangwei',
    )
    expect(out).not.toContain('zhangwei@company.com')
    expect(out).not.toContain('abc.def.ghi')
    expect(out).not.toContain('/Users/zhangwei')
    expect(out).not.toContain('sk-1234567890')
  })
})
