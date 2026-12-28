/**
 * 插件域纯逻辑测试：MCP 地址校验（含内网、拒内嵌凭据）、
 * 个人 MCP/技能表单校验与请求组装（API Key/OAuth/脚本）、
 * 工具风险归一化与高风险判定、插件状态归类（管控停用优先）、
 * 我的插件分组、全局开关下发解析、技能上传文件判定，
 * 以及聊天高风险工具确认识别（普通澄清不误判）。
 */
import { describe, expect, it } from 'vitest'
import {
  buildPersonalMcpRequest,
  buildPersonalSkillRequest,
  groupMyPlugins,
  isAllowedSkillFile,
  isHighRiskTool,
  isValidMcpEndpoint,
  isValidPluginVersion,
  normalizeRiskLevel,
  pluginStatusKind,
  pluginTools,
  resolveAllowPersonalPlugins,
  skillNameFromFileName,
  validateMcpForm,
  validateSkillForm,
  type PersonalMcpFormInput,
  type PluginEntry,
  type SkillFormInput,
} from '../src/renderer/lib/api/plugins'
import { isToolConfirmation, toolConfirmationOf } from '../src/renderer/lib/api/chat'

/**
 * 组装一份合法个人 MCP 表单快照，各用例只覆盖要测字段。
 * @param partial 要覆盖的表单字段。
 * @returns 完整表单快照。
 */
function makeMcpForm(partial: Partial<PersonalMcpFormInput> = {}): PersonalMcpFormInput {
  return {
    name: '我的连接器',
    description: '',
    endpointUrl: 'https://example.com/mcp',
    authType: 'api_key',
    apiKey: 'sk-test',
    oauthAuthorizationUrl: '',
    oauthTokenUrl: '',
    oauthClientId: '',
    oauthClientSecret: '',
    oauthScopes: '',
    ...partial,
  }
}

/**
 * 组装一份合法技能表单快照，各用例只覆盖要测字段。
 * @param partial 要覆盖的表单字段。
 * @returns 完整表单快照。
 */
function makeSkillForm(partial: Partial<SkillFormInput> = {}): SkillFormInput {
  return {
    name: '周报生成',
    description: '汇总一周工作生成周报',
    version: '1.0.0',
    skillContent: '先汇总本周工作，再按模板生成周报。',
    scriptLanguage: '',
    scriptContent: '',
    ...partial,
  }
}

/**
 * 组装一条最小插件条目，各用例只覆盖要测字段。
 * @param partial 要覆盖的条目字段。
 * @returns 完整插件条目。
 */
function makePlugin(partial: Partial<PluginEntry> = {}): PluginEntry {
  return {
    id: 'plg_1',
    name: '企业微信通知',
    type: 'mcp',
    source: 'admin',
    recommended: false,
    addedByMe: false,
    enabledByMe: false,
    ...partial,
  }
}

// MCP 地址：个人含内网（拍板第 2 项），内嵌凭据拒绝
describe('isValidMcpEndpoint 个人 MCP 地址', () => {
  it('公网 https 与内网 http 都合法', () => {
    expect(isValidMcpEndpoint('https://example.com/mcp')).toBe(true)
    expect(isValidMcpEndpoint('http://192.168.1.10:8080/mcp')).toBe(true)
    expect(isValidMcpEndpoint('http://localhost:3000/mcp')).toBe(true)
    expect(isValidMcpEndpoint('http://erp.internal/mcp')).toBe(true)
  })
  it('非 http/https、空串与内嵌凭据不合法', () => {
    expect(isValidMcpEndpoint('')).toBe(false)
    expect(isValidMcpEndpoint('ftp://example.com/mcp')).toBe(false)
    expect(isValidMcpEndpoint('example.com/mcp')).toBe(false)
    expect(isValidMcpEndpoint('https://user:pass@example.com/mcp')).toBe(false)
  })
})

// 版本号：点分数字，空表示服务端默认
describe('isValidPluginVersion 技能版本', () => {
  it('合法与未填', () => {
    expect(isValidPluginVersion('')).toBe(true)
    expect(isValidPluginVersion('1')).toBe(true)
    expect(isValidPluginVersion('1.2.0')).toBe(true)
    expect(isValidPluginVersion('2.0.0-beta.1')).toBe(true)
  })
  it('非法格式', () => {
    expect(isValidPluginVersion('v1')).toBe(false)
    expect(isValidPluginVersion('1..2')).toBe(false)
    expect(isValidPluginVersion('最新')).toBe(false)
  })
})

// 个人 MCP 表单：名称/地址/API Key 必填口径，编辑可留空密钥
describe('validateMcpForm 个人 MCP 表单', () => {
  it('合法表单通过', () => {
    expect(validateMcpForm(makeMcpForm())).toBeNull()
    expect(validateMcpForm(makeMcpForm({ authType: 'none', apiKey: '' }))).toBeNull()
    expect(validateMcpForm(makeMcpForm({ authType: 'oauth', apiKey: '' }))).toBeNull()
  })
  it('逐项失败原因', () => {
    expect(validateMcpForm(makeMcpForm({ name: ' ' }))).toBe('name')
    expect(validateMcpForm(makeMcpForm({ name: 'x'.repeat(51) }))).toBe('name')
    expect(validateMcpForm(makeMcpForm({ description: 'x'.repeat(501) }))).toBe('description')
    expect(validateMcpForm(makeMcpForm({ endpointUrl: 'not-a-url' }))).toBe('endpoint')
    expect(validateMcpForm(makeMcpForm({ apiKey: '' }))).toBe('apiKey')
  })
  it('编辑时密钥留空表示不改、放行', () => {
    expect(validateMcpForm(makeMcpForm({ apiKey: '' }), { allowEmptyApiKey: true })).toBeNull()
  })
})

// 请求组装：可选字段为空不带，鉴权字段按方式带
describe('buildPersonalMcpRequest 请求组装', () => {
  it('API Key 鉴权带密钥不带 oauth', () => {
    const req = buildPersonalMcpRequest(makeMcpForm({ name: ' 连接器 ' }))
    expect(req.name).toBe('连接器')
    expect(req.apiKey).toBe('sk-test')
    expect(req.oauth).toBeUndefined()
    expect(req.description).toBeUndefined()
  })
  it('OAuth 鉴权只带非空配置不带密钥', () => {
    const req = buildPersonalMcpRequest(
      makeMcpForm({
        authType: 'oauth',
        oauthClientId: 'cid',
        oauthScopes: 'read write',
      }),
    )
    expect(req.apiKey).toBeUndefined()
    expect(req.oauth).toEqual({ clientId: 'cid', scopes: 'read write' })
  })
  it('无鉴权不带密钥与 oauth', () => {
    const req = buildPersonalMcpRequest(makeMcpForm({ authType: 'none' }))
    expect(req.apiKey).toBeUndefined()
    expect(req.oauth).toBeUndefined()
  })
})

// 技能表单：正文必填，带脚本必须选语言（沙箱批量 Excel/图表）
describe('validateSkillForm 与 buildPersonalSkillRequest', () => {
  it('纯说明型与带脚本型都合法', () => {
    expect(validateSkillForm(makeSkillForm())).toBeNull()
    expect(
      validateSkillForm(
        makeSkillForm({ scriptLanguage: 'python', scriptContent: 'print("hi")' }),
      ),
    ).toBeNull()
  })
  it('逐项失败原因', () => {
    expect(validateSkillForm(makeSkillForm({ skillContent: ' ' }))).toBe('skillContent')
    expect(validateSkillForm(makeSkillForm({ version: 'v1' }))).toBe('version')
    expect(validateSkillForm(makeSkillForm({ scriptContent: 'print(1)' }))).toBe(
      'scriptLanguage',
    )
  })
  it('组装时无脚本不带脚本字段、带脚本完整带出', () => {
    const plain = buildPersonalSkillRequest(makeSkillForm())
    expect(plain.scriptContent).toBeUndefined()
    expect(plain.version).toBe('1.0.0')
    const scripted = buildPersonalSkillRequest(
      makeSkillForm({ scriptLanguage: 'python', scriptContent: 'print(1)' }),
    )
    expect(scripted.scriptLanguage).toBe('python')
    expect(scripted.scriptContent).toBe('print(1)')
  })
})

// 风险归一化：只读直接执行，写入/高风险逐次确认，未知不冒充只读
describe('normalizeRiskLevel 与 isHighRiskTool', () => {
  it('别名归一化', () => {
    expect(normalizeRiskLevel('read')).toBe('read')
    expect(normalizeRiskLevel('readonly')).toBe('read')
    expect(normalizeRiskLevel('low')).toBe('read')
    expect(normalizeRiskLevel('write')).toBe('write')
    expect(normalizeRiskLevel('medium')).toBe('write')
    expect(normalizeRiskLevel('high')).toBe('high')
    expect(normalizeRiskLevel('delete')).toBe('high')
    expect(normalizeRiskLevel('send')).toBe('high')
  })
  it('未知与未下发返回 null', () => {
    expect(normalizeRiskLevel(undefined)).toBeNull()
    expect(normalizeRiskLevel('')).toBeNull()
    expect(normalizeRiskLevel('whatever')).toBeNull()
  })
  it('高风险判定', () => {
    expect(isHighRiskTool({ name: 'query', riskLevel: 'read' })).toBe(false)
    expect(isHighRiskTool({ name: 'send_msg', riskLevel: 'write' })).toBe(true)
    expect(isHighRiskTool({ name: 'pay', riskLevel: 'high' })).toBe(true)
    expect(isHighRiskTool({ name: 'mystery' })).toBe(false)
  })
})

// 状态归类：管理员停用/下架/OAuth 压过个人启停
describe('pluginStatusKind 状态归类', () => {
  it('管控状态优先', () => {
    expect(
      pluginStatusKind(makePlugin({ addedByMe: true, enabledByMe: true, disabledByAdmin: true })),
    ).toBe('disabledByAdmin')
    expect(pluginStatusKind(makePlugin({ listed: false }))).toBe('unlisted')
    expect(
      pluginStatusKind(makePlugin({ addedByMe: true, oauthStatus: 'pending' })),
    ).toBe('oauthPending')
    expect(
      pluginStatusKind(makePlugin({ addedByMe: true, oauthStatus: 'expired' })),
    ).toBe('oauthExpired')
  })
  it('个人启停与未添加', () => {
    expect(pluginStatusKind(makePlugin())).toBe('notAdded')
    expect(pluginStatusKind(makePlugin({ addedByMe: true, enabledByMe: true }))).toBe('enabled')
    expect(pluginStatusKind(makePlugin({ addedByMe: true, enabledByMe: false }))).toBe(
      'addedDisabled',
    )
  })
})

// 工具清单归一化与我的插件分组
describe('pluginTools 与 groupMyPlugins', () => {
  it('tools 明细优先、toolNames 兜底、都无为空', () => {
    expect(
      pluginTools(makePlugin({ tools: [{ name: 'a' }], toolNames: ['b'] })).map((t) => t.name),
    ).toEqual(['a'])
    expect(pluginTools(makePlugin({ toolNames: ['a', 'b'] })).map((t) => t.name)).toEqual([
      'a',
      'b',
    ])
    expect(pluginTools(makePlugin())).toEqual([])
  })
  it('按 MCP/Skills 分组保序', () => {
    const groups = groupMyPlugins([
      makePlugin({ id: '1', type: 'skill' }),
      makePlugin({ id: '2', type: 'mcp' }),
      makePlugin({ id: '3', type: 'skill' }),
    ])
    expect(groups.mcp.map((p) => p.id)).toEqual(['2'])
    expect(groups.skill.map((p) => p.id)).toEqual(['1', '3'])
  })
})

// 全局开关下发解析：未下发不编造
describe('resolveAllowPersonalPlugins 全局开关', () => {
  it('下发值原样、未下发为 null', () => {
    expect(resolveAllowPersonalPlugins({ allowPersonalPlugins: true })).toBe(true)
    expect(resolveAllowPersonalPlugins({ allowPersonalPlugins: false })).toBe(false)
    expect(resolveAllowPersonalPlugins({})).toBeNull()
    expect(resolveAllowPersonalPlugins(null)).toBeNull()
  })
})

// 技能上传文件判定与名称草稿
describe('isAllowedSkillFile 与 skillNameFromFileName', () => {
  it('说明/脚本/技能包可上传，其余拒绝', () => {
    expect(isAllowedSkillFile('weekly-report.md')).toBe(true)
    expect(isAllowedSkillFile('notes.TXT')).toBe(true)
    expect(isAllowedSkillFile('batch_excel.py')).toBe(true)
    expect(isAllowedSkillFile('skill.zip')).toBe(true)
    expect(isAllowedSkillFile('skill.tar.gz')).toBe(true)
    expect(isAllowedSkillFile('photo.png')).toBe(false)
    expect(isAllowedSkillFile('run.exe')).toBe(false)
  })
  it('文件名推名称草稿', () => {
    expect(skillNameFromFileName('weekly-report.md')).toBe('weekly report')
    expect(skillNameFromFileName('/tmp/batch_excel.py')).toBe('batch excel')
    expect(skillNameFromFileName('skill.tar.gz')).toBe('skill')
  })
})

// 聊天高风险工具确认识别：显式明细/选项标识算，普通澄清不误判
describe('isToolConfirmation 工具确认识别', () => {
  it('kind 为 tool 或带明细算工具确认', () => {
    expect(
      isToolConfirmation({
        prompt: '确认发送？',
        options: [],
        kind: 'tool',
        toolConfirmation: { confirmationId: 'cfm_1', toolName: 'send_msg' },
      }),
    ).toBe(true)
    expect(
      toolConfirmationOf({
        prompt: '确认发送？',
        options: [],
        toolConfirmation: { confirmationId: 'cfm_1', toolName: 'send_msg', pluginName: '企业微信' },
      })?.pluginName,
    ).toBe('企业微信')
  })
  it('只有允许/拒绝选项的旧口径也算', () => {
    const confirmation = {
      prompt: '确认执行？',
      options: [
        { id: 'approve_tool', label: '允许' },
        { id: 'reject_tool', label: '拒绝' },
      ],
    }
    expect(isToolConfirmation(confirmation)).toBe(true)
    expect(toolConfirmationOf(confirmation)?.confirmationId).toBe('approve_tool')
  })
  it('普通澄清与空值不算', () => {
    expect(
      isToolConfirmation({
        prompt: '按通用知识回答吗？',
        options: [{ id: 'answer_general', label: '按通用知识回答' }],
      }),
    ).toBe(false)
    expect(isToolConfirmation(undefined)).toBe(false)
    expect(toolConfirmationOf(undefined)).toBeNull()
  })
})
