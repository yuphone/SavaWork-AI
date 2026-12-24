/**
 * 本地能力授权规则测试：守住「清单共 16 项、默认值、合并容错、三档模式联动」
 * 这几条安全约定。授权默认值一旦被误改（如命令执行默认开启），
 * 等于未经用户同意放开本地能力，故用测试钉死；三档模式与逐项开关的
 * 联动关系也是授权页展示「默认/只读/完全/自定义」的判定依据。
 */
import { describe, expect, it } from 'vitest'
import {
  applyAuthMode,
  authModeOf,
  CAPABILITY_META,
  defaultCapabilities,
  mergeCapabilities,
} from '../src/shared/capabilities'

// 清单完整性与出厂默认值：新增能力必须有意识地更新项数与默认开关
describe('本地能力清单与默认值', () => {
  // 高风险能力（执行命令、访问本地网络、开机自启、全局快捷键、读剪贴板）默认关闭，
  // 麦克风与工作区读写默认开启——这是已确认的默认权限口径，防回归误开
  it('共 16 项，麦克风默认开启，命令/本地网络/开机自启/快捷键/剪贴板读取默认关闭', () => {
    expect(CAPABILITY_META).toHaveLength(16)
    // caps：全新安装、用户从未调整时的默认授权状态
    const caps = defaultCapabilities()
    expect(caps.microphone).toBe(true)
    expect(caps['run-command']).toBe(false)
    expect(caps['local-network']).toBe(false)
    expect(caps['auto-launch']).toBe(false)
    expect(caps['global-shortcut']).toBe(false)
    expect(caps['clipboard-read']).toBe(false)
    expect(caps['read-workspace']).toBe(true)
    expect(caps['write-workspace']).toBe(true)
  })
  // 已保存的授权要能覆盖默认（用户关掉的麦克风重启后仍关）；
  // 未知键与非法值（旧版本残留、文件损坏）必须忽略/回落默认，不能让授权状态变脏
  it('已保存状态覆盖默认，未知键忽略、非法值回落默认', () => {
    // caps：混入未知键 bogus 与非法值 tray: 'yes' 的已保存状态合并结果
    const caps = mergeCapabilities({ microphone: false, bogus: true, tray: 'yes' })
    expect(caps.microphone).toBe(false)
    expect(caps.tray).toBe(true)
    // 完全没有已保存状态（首次启动传 null）时应得到纯默认
    expect(mergeCapabilities(null).microphone).toBe(true)
  })
})

// 三档模式（只读/默认/完全访问）与当前开关状态的互判：授权页靠它显示当前档位
describe('三档授权模式联动', () => {
  // 出厂默认状态必须被识别为「默认权限」档，否则授权页一打开就显示自定义、误导用户
  it('默认状态为默认权限', () => {
    expect(authModeOf(defaultCapabilities())).toBe('default')
  })
  // 切档只动模式涉及的开关：只读只关写入、完全访问开命令与本地网络，
  // 用户单独调过的无关开关（如麦克风）切档后必须保留；切回默认能完整还原
  it('只读只关写入，完全访问开命令与网络，其余开关不动', () => {
    // base：用户已手动关掉麦克风的默认状态，用来验证切档不覆盖无关开关
    const base = { ...defaultCapabilities(), microphone: false }
    // ro：切到只读后的状态
    const ro = applyAuthMode(base, 'readonly')
    expect(authModeOf(ro)).toBe('readonly')
    expect(ro.microphone).toBe(false)
    // full：再从只读切到完全访问后的状态
    const full = applyAuthMode(ro, 'full')
    expect(authModeOf(full)).toBe('full')
    expect(full['run-command']).toBe(true)
    expect(full['local-network']).toBe(true)
    expect(authModeOf(applyAuthMode(full, 'default'))).toBe('default')
  })
  // 逐项开关一旦偏离三档预设（无论是多开高风险项还是关掉基础项），
  // 都必须如实显示为自定义授权，不能冒充某一档
  it('逐项调整偏离预设为自定义授权', () => {
    // caps：默认基础上单独打开命令执行的偏离状态
    const caps = { ...defaultCapabilities(), 'run-command': true }
    expect(authModeOf(caps)).toBe('custom')
    // caps2：默认基础上单独关掉工作区读取的偏离状态
    const caps2 = { ...defaultCapabilities(), 'read-workspace': false }
    expect(authModeOf(caps2)).toBe('custom')
  })
})
