/**
 * 个人模型 API 地址前端预校验测试：钉死「只许公网 https」的本地拦截口径——
 * 非 https、localhost、单标签主机名、内网后缀、非公网字面 IP（含 IPv4-mapped
 * IPv6、异形 IPv4 写法）保存/测试前就拦下，公网域名与公网 IP 放行交服务端终判。
 */
import { describe, expect, it } from 'vitest'
import { validatePersonalModelUrl } from '../src/renderer/lib/personalModelUrl'

describe('validatePersonalModelUrl 放行公网 https', () => {
  it('公网域名、带路径/端口、末尾根点、公网 IP 字面量均放行', () => {
    expect(validatePersonalModelUrl('https://api.example.com/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://dashscope.aliyuncs.com/compatible-mode/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://api.example.com:8443/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://api.example.com./v1')).toBeNull()
    expect(validatePersonalModelUrl('https://8.8.8.8/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://[2606:4700:4700::1111]/v1')).toBeNull()
    // 192.0.x 中只有协议专用/文档段拦截，其余公网段不误拦
    expect(validatePersonalModelUrl('https://192.0.3.1/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://198.51.101.1/v1')).toBeNull()
  })
})

describe('validatePersonalModelUrl 拦截非 https 与格式错误', () => {
  it('http/ws/ftp 归 notHttps，漏写协议头归 invalid', () => {
    expect(validatePersonalModelUrl('http://api.example.com/v1')).toBe('notHttps')
    expect(validatePersonalModelUrl('ws://api.example.com/v1')).toBe('notHttps')
    expect(validatePersonalModelUrl('ftp://api.example.com/v1')).toBe('notHttps')
    expect(validatePersonalModelUrl('api.example.com/v1')).toBe('invalid')
    expect(validatePersonalModelUrl('https://')).toBe('invalid')
  })
})

describe('validatePersonalModelUrl 拦截本机/内网主机名', () => {
  it('localhost 及其子域、单标签、内网后缀均归 localHost', () => {
    expect(validatePersonalModelUrl('https://localhost:11434/v1')).toBe('localHost')
    expect(validatePersonalModelUrl('https://foo.localhost/v1')).toBe('localHost')
    expect(validatePersonalModelUrl('https://intranet/v1')).toBe('localHost')
    expect(validatePersonalModelUrl('https://myserver:8080/v1')).toBe('localHost')
    for (const suffix of ['local', 'internal', 'lan', 'home', 'corp', 'intranet']) {
      expect(validatePersonalModelUrl(`https://api.example.${suffix}/v1`)).toBe('localHost')
    }
    // 末尾根点不能绕过后缀判定
    expect(validatePersonalModelUrl('https://api.example.local./v1')).toBe('localHost')
  })
})

describe('validatePersonalModelUrl 拦截非公网字面 IP', () => {
  it('IPv4 私有/回环/链路本地/共享/保留段归 privateIp', () => {
    for (const ip of [
      '10.0.0.1',
      '172.16.0.1',
      '172.31.255.255',
      '192.168.1.1',
      '127.0.0.1',
      '0.0.0.0',
      '169.254.169.254',
      '100.64.0.1',
      '100.127.255.255',
      '192.0.2.1',
      '198.51.100.1',
      '203.0.113.1',
      '224.0.0.1',
      '255.255.255.255',
    ]) {
      expect(validatePersonalModelUrl(`https://${ip}/v1`)).toBe('privateIp')
    }
    // 异形写法经 URL 解析器规范化后同样拦下
    expect(validatePersonalModelUrl('https://0x7f000001/v1')).toBe('privateIp')
    expect(validatePersonalModelUrl('https://2130706433/v1')).toBe('privateIp')
    expect(validatePersonalModelUrl('https://0177.0.0.1/v1')).toBe('privateIp')
    // 100.64/10 与 172.16/12 的段外相邻地址放行，不误拦
    expect(validatePersonalModelUrl('https://100.128.0.1/v1')).toBeNull()
    expect(validatePersonalModelUrl('https://172.32.0.1/v1')).toBeNull()
  })

  it('IPv6 回环/链路本地/唯一本地/映射内网 IPv4 归 privateIp', () => {
    for (const ip of [
      '::1',
      '::',
      'fe80::1',
      'febf::1',
      'fc00::1',
      'fd12:3456::1',
      'ff02::1',
      '2001:db8::1',
      '::ffff:127.0.0.1',
      '::ffff:192.168.0.1',
      '::10.0.0.1',
    ]) {
      expect(validatePersonalModelUrl(`https://[${ip}]/v1`)).toBe('privateIp')
    }
    // IPv4-mapped 公网地址放行
    expect(validatePersonalModelUrl('https://[::ffff:8.8.8.8]/v1')).toBeNull()
  })
})
