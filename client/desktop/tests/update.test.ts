/**
 * 客户端更新纯规则测试：双通道更新源解析与校验、版本号新旧比较、
 * 下载进度钳制。公网通道误放 http、降级误报升级都是实际事故，逐条钉死。
 */
import { describe, expect, it } from 'vitest'
import { clampProgressPercent, isNewerVersion, resolveFeedUrl } from '../src/shared/update'

// 双通道解析：通道专属优先、通用兜底、关闭自动更新手动走内网
describe('更新源双通道解析', () => {
  // env：三类更新源都已配置的部署环境，各用例共用
  const env = {
    intranet: 'http://updates.company.local/savawork/',
    public: 'https://updates.savawork.example/desktop/',
    generic: 'https://generic.example/desktop/',
  }
  it('内网走内网源、公网走公网源、关闭走内网手动升级', () => {
    expect(resolveFeedUrl('intranet', env)).toBe(env.intranet)
    expect(resolveFeedUrl('public', env)).toBe(env.public)
    expect(resolveFeedUrl('off', env)).toBe(env.intranet)
  })
  it('通道专属未配时通用源兜底，都未配返回空', () => {
    expect(resolveFeedUrl('intranet', { generic: env.generic })).toBe(env.generic)
    expect(resolveFeedUrl('public', {})).toBe('')
  })
  it('公网通道只许 https，http 一律拒绝', () => {
    expect(resolveFeedUrl('public', { public: 'http://updates.example.com/' })).toBe('')
    // 通用源是 http 时公网通道同样拒绝，不能借兜底绕过
    expect(resolveFeedUrl('public', { generic: 'http://updates.example.com/' })).toBe('')
  })
  it('内网允许 http，非法地址与内嵌凭据拒绝', () => {
    expect(resolveFeedUrl('intranet', { intranet: 'not-a-url' })).toBe('')
    expect(resolveFeedUrl('intranet', { intranet: 'ftp://updates.company.local/' })).toBe('')
    expect(
      resolveFeedUrl('intranet', { intranet: 'http://user:pass@updates.company.local/' }),
    ).toBe('')
  })
})

// 版本比较：严格新于才算更新，相等/更旧/无法解析都不提醒不下载
describe('版本号新旧比较', () => {
  it('更高版本为新，相等与更旧不是更新', () => {
    expect(isNewerVersion('0.2.0', '0.1.0')).toBe(true)
    expect(isNewerVersion('0.1.1', '0.1.0')).toBe(true)
    expect(isNewerVersion('1.0.0', '0.9.9')).toBe(true)
    expect(isNewerVersion('0.1.0', '0.1.0')).toBe(false)
    // 更新源回滚旧包：不把降级误报成升级
    expect(isNewerVersion('0.0.9', '0.1.0')).toBe(false)
  })
  it('v 前缀与段数不同可比较，无法解析按不更新', () => {
    expect(isNewerVersion('v0.2', '0.1.0')).toBe(true)
    expect(isNewerVersion('0.1', '0.1.0')).toBe(false)
    expect(isNewerVersion('latest', '0.1.0')).toBe(false)
    expect(isNewerVersion('0.2.0', '')).toBe(false)
  })
})

// 进度钳制：界面进度条只接受 0–100 整数
describe('下载进度钳制', () => {
  it('小数取整、越界钳制、非法返回 0', () => {
    expect(clampProgressPercent(42.6)).toBe(43)
    expect(clampProgressPercent(120)).toBe(100)
    expect(clampProgressPercent(-5)).toBe(0)
    expect(clampProgressPercent(Number.NaN)).toBe(0)
  })
})
