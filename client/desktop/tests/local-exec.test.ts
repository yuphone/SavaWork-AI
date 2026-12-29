/**
 * 本地能力执行纯规则测试：钉死工作区路径边界、本地网络地址限定与超时钳制。
 * 这三处是本地执行的安全地基——路径穿越放行等于任意文件读写，
 * 公网地址放行等于借本地网络能力绕过联网口径，故用测试锁死。
 */
import { describe, expect, it } from 'vitest'
import {
  clampCommandTimeoutSeconds,
  isLocalNetworkHost,
  isPrivateIpv4,
  normalizeWorkspaceRelativePath,
  parseLocalNetworkUrl,
  truncateText,
} from '../src/shared/local-exec'

// 工作区相对路径：合法相对路径规范化，绝对路径与穿越一律拒绝
describe('工作区相对路径规范化', () => {
  it('合法相对路径统一正斜杠，根目录为空串', () => {
    expect(normalizeWorkspaceRelativePath('')).toBe('')
    expect(normalizeWorkspaceRelativePath('.')).toBe('')
    expect(normalizeWorkspaceRelativePath('docs/a.md')).toBe('docs/a.md')
    expect(normalizeWorkspaceRelativePath('docs\\a.md')).toBe('docs/a.md')
    expect(normalizeWorkspaceRelativePath('./docs//a.md')).toBe('docs/a.md')
  })
  it('绝对路径与 .. 穿越一律拒绝', () => {
    expect(normalizeWorkspaceRelativePath('/etc/passwd')).toBeNull()
    expect(normalizeWorkspaceRelativePath('C:\\Windows\\a.txt')).toBeNull()
    expect(normalizeWorkspaceRelativePath('\\\\server\\share\\a.txt')).toBeNull()
    expect(normalizeWorkspaceRelativePath('../secret.txt')).toBeNull()
    expect(normalizeWorkspaceRelativePath('docs/../../secret.txt')).toBeNull()
    expect(normalizeWorkspaceRelativePath(123)).toBeNull()
  })
})

// 本地网络地址限定：私网/本机/.local 放行，公网与非法拒绝
describe('本地网络地址限定', () => {
  it('私网与回环 IPv4 放行，公网拒绝', () => {
    expect(isPrivateIpv4('192.168.1.10')).toBe(true)
    expect(isPrivateIpv4('10.66.0.2')).toBe(true)
    expect(isPrivateIpv4('172.16.0.5')).toBe(true)
    expect(isPrivateIpv4('127.0.0.1')).toBe(true)
    expect(isPrivateIpv4('8.8.8.8')).toBe(false)
    expect(isPrivateIpv4('172.32.0.5')).toBe(false)
    expect(isPrivateIpv4('999.1.1.1')).toBe(false)
  })
  it('localhost 与 .local 放行，公网域名拒绝', () => {
    expect(isLocalNetworkHost('localhost')).toBe(true)
    expect(isLocalNetworkHost('printer.local')).toBe(true)
    expect(isLocalNetworkHost('::1')).toBe(true)
    expect(isLocalNetworkHost('example.com')).toBe(false)
  })
  it('URL 只许 http/https 本地目标且不带内嵌凭据', () => {
    expect(parseLocalNetworkUrl('http://192.168.1.10:8080/api')).not.toBeNull()
    expect(parseLocalNetworkUrl('https://example.com/')).toBeNull()
    expect(parseLocalNetworkUrl('file:///etc/passwd')).toBeNull()
    expect(parseLocalNetworkUrl('http://user:pass@192.168.1.10/')).toBeNull()
    expect(parseLocalNetworkUrl('not a url')).toBeNull()
  })
})

// 命令超时钳制与输出截断：非法回落默认，超限截断并如实标记
describe('超时钳制与截断', () => {
  it('超时限制在 1 到 120 秒，非法回落 60', () => {
    expect(clampCommandTimeoutSeconds(undefined)).toBe(60)
    expect(clampCommandTimeoutSeconds(0)).toBe(1)
    expect(clampCommandTimeoutSeconds(9999)).toBe(120)
    expect(clampCommandTimeoutSeconds(30)).toBe(30)
  })
  it('截断如实标记', () => {
    expect(truncateText('abc', 10)).toEqual({ text: 'abc', truncated: false })
    expect(truncateText('abcdef', 3)).toEqual({ text: 'abc', truncated: true })
  })
})
