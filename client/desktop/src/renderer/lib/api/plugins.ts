/**
 * 插件域 API 封装：MCP 连接器与 Skills 技能的市场、我的插件、
 * 个人 MCP（API Key / OAuth 两种鉴权、含内网地址）、个人 Skills
 * （创建/上传/编辑，脚本在服务端沙箱执行）、管理员上架/上下架/
 * 删除、全企业个人插件清单与单独停用。
 *
 * 接口口径分两层，页面只调这里的函数、不各自拼路径：
 * 1. 契约既有接口（docs/api/paths/plugins.yaml）：市场列表、我的
 *    插件、添加/移除/启停、个人 MCP 添加与连通测试、个人插件
 *    删除、管理员上架/修改上下架/删除、个人清单与单独停用。
 * 2. 九项拍板新增、契约尚未补齐的扩展接口（后端须按此对齐，
 *    字段名以本文件为准）：管理员全量列表 GET /admin/plugins
 *    （含已下架；服务端未实现时自动回落市场列表）、个人 Skills
 *    POST /plugins/personal/skills 与上传
 *    POST /plugins/personal/skills/upload（multipart，字段 file）、
 *    个人插件编辑 PATCH /plugins/personal/{pluginId}、OAuth 发起
 *    POST /plugins/personal/oauth/start 与状态查询
 *    GET /plugins/personal/{pluginId}/oauth/status、已有个人 MCP
 *    重新授权 POST /plugins/personal/{pluginId}/oauth/start、
 *    管理员恢复个人插件 POST /admin/plugins/personal/{pluginId}/enable。
 *
 * 密钥（API Key、OAuth client secret）只随请求上送、服务端加密
 * 存储，接口不回显明文/密文/掩码，前端也不落盘、不回填。
 * 个人插件全局开关关闭时已有个人插件立即停用、重开恢复，
 * 由服务端执行；前端据列表响应可能下发的 allowPersonalPlugins
 * 字段禁用添加入口并说明原因，未下发时不编造状态、照常展示
 * 入口，服务端 403 时按其 message 准确提示。
 */
import { apiFetch, apiUpload, ApiError, type TransferProgressCallback } from './client'
import type { PageResult } from './permissions'

/** 插件类型（契约 Plugin.type）：mcp MCP 连接器、skill Skills 技能。 */
export type PluginType = 'mcp' | 'skill'
/** 插件来源（契约 Plugin.source）：admin 管理员上架、personal 员工个人添加。 */
export type PluginSource = 'admin' | 'personal'
/**
 * MCP 鉴权方式（拍板第 6 项两种都要）：none 无鉴权、
 * api_key API Key / Bearer 头、oauth OAuth 授权跳转。
 */
export type PluginAuthType = 'none' | 'api_key' | 'oauth'
/**
 * OAuth 授权状态：none 未走 OAuth、pending 已发起待用户在浏览器
 * 完成授权、authorized 已授权可用、expired 授权已过期需重新授权、
 * failed 授权失败。未知新状态原样保留、界面回落通用文案。
 */
export type PluginOAuthStatus = 'none' | 'pending' | 'authorized' | 'expired' | 'failed'
/**
 * 工具风险等级（拍板第 3 项）：read 只读可直接执行，
 * write/high 为写入/发送/删除/审批/付款类，逐次弹窗确认。
 * 服务端也可能下发 low/medium 等别名，归一化见 normalizeRiskLevel。
 */
export type PluginRiskLevel = 'read' | 'write' | 'high'

/** MCP 工具条目：连通测试与插件卡片展示能力范围用。 */
export interface PluginTool {
  /** 工具名称，MCP 服务声明的原名。 */
  name: string
  /** 工具说明，服务端下发时有；缺省只显示名称。 */
  description?: string
  /** 风险等级；未下发时按未知处理，界面不假装只读。 */
  riskLevel?: PluginRiskLevel | (string & {})
}

/** 插件添加人（契约 Plugin.owner）：个人插件在管理员清单里有。 */
export interface PluginOwner {
  /** 添加人标识。 */
  id: string
  /** 添加人姓名。 */
  name: string
}

/**
 * 插件条目（契约 Plugin 加九项拍板扩展字段）：市场、我的、
 * 管理员清单共用，source/type 区分来源与类型。扩展字段全部
 * 可选：服务端未下发时界面按缺省口径展示，不编造。
 */
export interface PluginEntry {
  /** 插件唯一标识，添加/启停/移除/编辑/删除都以此定位。 */
  id: string
  /** 插件名称。 */
  name: string
  /** 插件说明；未填写时缺省或为 null。 */
  description?: string | null
  /** 类型：mcp MCP 连接器、skill Skills 技能。 */
  type: PluginType
  /** 来源：admin 管理员上架、personal 员工个人添加。 */
  source: PluginSource
  /** 是否管理员推荐，市场排前面带标记；个人插件恒为 false。 */
  recommended: boolean
  /** 该插件提供的工具名称列表，展示能力范围；技能可缺省。 */
  toolNames?: string[]
  /** 工具明细（含说明与风险等级）；服务端下发时优先于 toolNames 展示。 */
  tools?: PluginTool[]
  /** 我是否已添加；个人插件恒为 true。 */
  addedByMe: boolean
  /** 我是否启用中；被管理员停用/下架/全局关闭时服务端应下发 false。 */
  enabledByMe: boolean
  /** 添加人，个人插件在管理员清单里有。 */
  owner?: PluginOwner
  /** 是否已被管理员单独停用，个人插件被停用时为 true。 */
  disabledByAdmin?: boolean
  /** 是否上架中（管理员视角）；false 为已下架，员工市场不下发下架项。 */
  listed?: boolean
  /** 技能版本号，如 1.2.0；管理员更新后员工自动用新版（拍板第 8 项），卡片显示此版本。 */
  version?: string | null
  /** 技能说明正文（工作流步骤与模板）；仅本人个人技能或管理员编辑时下发，市场卡片可不带。 */
  skillContent?: string | null
  /** 技能是否带脚本；脚本在服务端沙箱执行（拍板第 7 项，批量 Excel/图表类）。 */
  hasScript?: boolean
  /** 脚本语言，如 python/javascript；带脚本时有。 */
  scriptLanguage?: string | null
  /** 脚本正文；仅本人个人技能编辑或管理员编辑时下发，市场卡片不带。 */
  scriptContent?: string | null
  /** MCP 鉴权方式；未下发时按未知处理，不假装无鉴权。 */
  authType?: PluginAuthType | (string & {})
  /** OAuth 授权状态，authType 为 oauth 时有。 */
  oauthStatus?: PluginOAuthStatus | (string & {})
  /** MCP 服务地址；仅本人个人插件与管理员视角下发，市场卡片不带完整地址。 */
  endpointUrl?: string | null
  /** MCP 服务地址域名；管理员个人清单只展示域名、不含密钥时用。 */
  endpointHost?: string | null
  /** 创建时间，ISO 8601 带时区。 */
  createdAt?: string
  /** 最近更新时间，ISO 8601 带时区；技能自动升级后据此提示已更新。 */
  updatedAt?: string
  /** 创建来源端：desktop 桌面端、web 网页端、mobile 手机端。 */
  platform?: 'desktop' | 'web' | 'mobile'
}

/**
 * 插件列表响应：分页信息加可选的个人插件全局开关下发字段。
 * allowPersonalPlugins 未下发时界面不编造开关状态。
 */
export interface PluginListResult extends PageResult<PluginEntry> {
  /** 是否允许员工添加个人插件（企业设置下发）；未下发时缺省。 */
  allowPersonalPlugins?: boolean
}

/** 我的插件响应：条目列表加可选的个人插件全局开关下发字段。 */
export interface MyPluginsResult {
  /** 我已添加的市场插件加我自己的个人插件。 */
  items: PluginEntry[]
  /** 是否允许员工添加个人插件；未下发时缺省。 */
  allowPersonalPlugins?: boolean
}

/** OAuth 配置入参：发起授权跳转所需，clientSecret 只上送不回显。 */
export interface PluginOAuthInput {
  /** OAuth 授权端点地址；服务端可按 MCP 服务发现时可不填。 */
  authorizationUrl?: string
  /** OAuth 令牌端点地址；服务端可按 MCP 服务发现时可不填。 */
  tokenUrl?: string
  /** OAuth client_id；动态注册时可不填。 */
  clientId?: string
  /** OAuth client_secret，只上送、服务端加密存储不回显。 */
  clientSecret?: string
  /** 申请的权限范围（空格分隔或逗号分隔，服务端归一化）。 */
  scopes?: string
}

/**
 * 添加/编辑个人 MCP 请求：远程 HTTP（Streamable HTTP，兼容旧
 * SSE，拍板第 1 项），个人地址可填内网（拍板第 2 项）。
 * authType 为 api_key 时 apiKey 随请求上送；为 oauth 时先走
 * startPersonalMcpOAuth 发起授权，不经本请求落密钥。
 */
export interface PersonalMcpRequest {
  /** 插件名称，自己起，仅本人可见，1–50 字。 */
  name: string
  /** 插件说明，可选，≤500 字。 */
  description?: string
  /** MCP 服务地址，http/https 均可（含内网地址）；URL 内嵌凭据服务端拒绝。 */
  endpointUrl: string
  /** 鉴权方式：none/api_key/oauth；缺省按有无 apiKey 推断的口径由服务端定，前端显式传。 */
  authType: PluginAuthType
  /** 访问密钥，authType 为 api_key 时填；服务端加密存储不回显。编辑时不传表示不改、传空串清除。 */
  apiKey?: string
  /** OAuth 配置，authType 为 oauth 时填。 */
  oauth?: PluginOAuthInput
}

/**
 * 创建/编辑个人 Skills 请求（拍板第 5 项开放个人技能）：
 * 说明正文必填，脚本可选、服务端沙箱执行（批量处理 Excel、
 * 生成图表等），脚本不得访问沙箱外文件与网络由服务端管控。
 */
export interface PersonalSkillRequest {
  /** 技能名称，1–50 字。 */
  name: string
  /** 技能说明（卡片一句话），可选，≤500 字。 */
  description?: string
  /** 版本号，如 1.0.0；不填服务端默认 1.0.0。 */
  version?: string
  /** 技能说明正文：适用场景、执行步骤、输出模板。 */
  skillContent: string
  /** 脚本语言，如 python/javascript；带脚本时必填。 */
  scriptLanguage?: string
  /** 脚本正文；不带脚本时不传。 */
  scriptContent?: string
}

/**
 * 管理员上架请求：MCP 填 endpointUrl 与鉴权，Skill 填说明
 * 正文与可选脚本；可设推荐。密钥服务端加密存储不回显。
 */
export interface AdminPluginRequest {
  /** 插件名称，1–50 字。 */
  name: string
  /** 插件说明，员工在市场里看到，≤500 字。 */
  description?: string
  /** 类型：mcp MCP 服务、skill 技能包。 */
  type: PluginType
  /** MCP 服务地址，type 为 mcp 时必填；管理员可填内网地址。 */
  endpointUrl?: string
  /** MCP 鉴权方式，type 为 mcp 时填。 */
  authType?: PluginAuthType
  /** MCP 访问密钥，可选，服务端加密存储不回显。 */
  apiKey?: string
  /** OAuth 配置，authType 为 oauth 时填。 */
  oauth?: PluginOAuthInput
  /** 是否推荐，推荐的在市场排前面并带标记。 */
  recommended?: boolean
  /** 技能版本号，type 为 skill 时填；更新版本后员工自动用新版。 */
  version?: string
  /** 技能说明正文，type 为 skill 时必填。 */
  skillContent?: string
  /** 脚本语言，技能带脚本时填。 */
  scriptLanguage?: string
  /** 脚本正文，技能带脚本时填，服务端沙箱执行。 */
  scriptContent?: string
}

/**
 * 管理员修改上架插件入参（PATCH /admin/plugins/{id}）：
 * 未传字段不改；listed 为 false 即下架（员工不能再添加、
 * 已添加自动停用）。改技能正文/版本即发布新版，员工自动升级。
 */
export interface UpdateAdminPluginInput {
  /** 插件名称，1–50 字；不传不改。 */
  name?: string
  /** 插件说明；不传不改。 */
  description?: string
  /** 是否推荐；不传不改。 */
  recommended?: boolean
  /** 是否上架，false 为下架、true 为重新上架；不传不改。 */
  listed?: boolean
  /** MCP 服务地址；不传不改。 */
  endpointUrl?: string
  /** MCP 鉴权方式；不传不改。 */
  authType?: PluginAuthType
  /** MCP 访问密钥：不传不改、传空字符串清除、传非空整体更换。 */
  apiKey?: string
  /** OAuth 配置；不传不改。 */
  oauth?: PluginOAuthInput
  /** 技能版本号；不传不改。 */
  version?: string
  /** 技能说明正文；不传不改。 */
  skillContent?: string
  /** 脚本语言；不传不改。 */
  scriptLanguage?: string
  /** 脚本正文；不传不改、传空字符串表示去掉脚本。 */
  scriptContent?: string
}

/**
 * 个人插件编辑入参（PATCH /plugins/personal/{id}，扩展接口）：
 * 个人 MCP 改名称/说明/地址/鉴权，个人技能改名称/说明/版本/
 * 正文/脚本；未传字段不改，类型不可改。
 */
export interface UpdatePersonalPluginInput {
  /** 插件名称，1–50 字；不传不改。 */
  name?: string
  /** 插件说明；不传不改。 */
  description?: string
  /** MCP 服务地址（个人 MCP）；不传不改。 */
  endpointUrl?: string
  /** MCP 鉴权方式（个人 MCP）；不传不改。 */
  authType?: PluginAuthType
  /** 访问密钥：不传不改、传空字符串清除、传非空整体更换。 */
  apiKey?: string
  /** OAuth 配置；不传不改。 */
  oauth?: PluginOAuthInput
  /** 技能版本号（个人技能）；不传不改。 */
  version?: string
  /** 技能说明正文（个人技能）；不传不改。 */
  skillContent?: string
  /** 脚本语言（个人技能）；不传不改。 */
  scriptLanguage?: string
  /** 脚本正文（个人技能）；不传不改、传空字符串表示去掉脚本。 */
  scriptContent?: string
}

/** MCP 连通测试结果（契约 testPersonalPlugin）：测试不落库。 */
export interface PluginTestResult {
  /** 是否连通并完成协议握手。 */
  ok: boolean
  /** 连通时该服务提供的工具名称列表。 */
  toolNames?: string[]
  /** 连通时工具明细（含风险等级）；服务端下发时有。 */
  tools?: PluginTool[]
  /** 不通时的原因提示（人话）；连通时可能缺省。 */
  message?: string
  /** 往返耗时毫秒；服务端下发时有。 */
  latencyMs?: number
}

/** OAuth 发起结果（扩展接口）：前端打开 authorizationUrl 完成授权。 */
export interface PluginOAuthStartResult {
  /** 已创建/待授权的个人插件标识；服务端先建待授权记录时有。 */
  pluginId?: string
  /** 授权跳转地址，前端在系统浏览器打开。 */
  authorizationUrl: string
  /** 本次授权状态标识；状态查询可带上核对，服务端下发时有。 */
  state?: string
  /** 授权链接过期时间，ISO 8601 带时区；服务端下发时有。 */
  expiresAt?: string
  /** 插件条目快照；服务端下发时有，含 oauthStatus。 */
  plugin?: PluginEntry
}

/** OAuth 状态查询结果（扩展接口）：授权回调完成后轮询此接口确认。 */
export interface PluginOAuthStatusResult {
  /** 当前授权状态。 */
  status: PluginOAuthStatus | (string & {})
  /** 状态说明（失败原因等，人话）；无则缺省。 */
  message?: string
  /** 插件条目快照；服务端下发时有。 */
  plugin?: PluginEntry
}

/** 市场/管理员列表查询参数。 */
export interface ListPluginsParams {
  /** 按类型筛选；缺省看全部。 */
  type?: PluginType
  /** 名称搜索关键词；缺省不筛。 */
  keyword?: string
  /** 页码，从 1 开始；缺省 1。 */
  page?: number
  /** 每页条数，可选 10/20/30/50/100；缺省 10。 */
  pageSize?: number
}

/**
 * 个人 MCP 表单快照：页面表单状态与纯校验函数共用同一形态，
 * 校验与组装请求都在本文件完成、页面只负责收集输入。
 */
export interface PersonalMcpFormInput {
  /** 插件名称原始输入。 */
  name: string
  /** 插件说明原始输入。 */
  description: string
  /** MCP 服务地址原始输入。 */
  endpointUrl: string
  /** 所选鉴权方式。 */
  authType: PluginAuthType
  /** API Key 原始输入；authType 非 api_key 时忽略。 */
  apiKey: string
  /** OAuth 授权端点原始输入；authType 非 oauth 时忽略。 */
  oauthAuthorizationUrl: string
  /** OAuth 令牌端点原始输入；authType 非 oauth 时忽略。 */
  oauthTokenUrl: string
  /** OAuth client_id 原始输入；authType 非 oauth 时忽略。 */
  oauthClientId: string
  /** OAuth client_secret 原始输入；authType 非 oauth 时忽略。 */
  oauthClientSecret: string
  /** OAuth 权限范围原始输入；authType 非 oauth 时忽略。 */
  oauthScopes: string
}

/**
 * 个人/上架技能表单快照：页面表单状态与纯校验函数共用。
 * 脚本为空表示纯说明型技能；填了脚本必须选语言。
 */
export interface SkillFormInput {
  /** 技能名称原始输入。 */
  name: string
  /** 技能一句话说明原始输入。 */
  description: string
  /** 版本号原始输入；空表示服务端默认。 */
  version: string
  /** 技能说明正文原始输入。 */
  skillContent: string
  /** 脚本语言；无脚本时为空串。 */
  scriptLanguage: string
  /** 脚本正文原始输入；空表示不带脚本。 */
  scriptContent: string
}

/**
 * 表单校验失败原因：name 名称为空或超 50 字、description 说明
 * 超 500 字、endpoint 地址不是合法 http/https 或内嵌凭据、
 * apiKey 选了 API Key 鉴权却没填（编辑时允许留空表示不改，
 * 由调用方传 allowEmptyApiKey）、skillContent 技能正文为空、
 * scriptLanguage 填了脚本没选语言、version 版本号格式不对。
 * 页面按原因映射到当前语言提示文案。
 */
export type PluginFormError =
  | 'name'
  | 'description'
  | 'endpoint'
  | 'apiKey'
  | 'skillContent'
  | 'scriptLanguage'
  | 'version'

/**
 * 校验 MCP 服务地址：只许 http/https（含内网地址，拍板第 2 项
 * 个人也可填内网），拒绝 URL 内嵌凭据（user:pass@host）。
 * 这只是前端格式校验，内网探测等安全管控以服务端为准。
 * @param raw 用户填写的地址原始输入。
 * @returns 合法返回 true。
 */
export function isValidMcpEndpoint(raw: string): boolean {
  // text：去空白后的地址，空串直接不合法
  const text = raw.trim()
  if (!text) return false
  try {
    // url：解析后的地址对象，协议与凭据都以它为准
    const url = new URL(text)
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return false
    if (!url.hostname) return false
    // 内嵌凭据拒绝：密钥应走 apiKey/OAuth 字段加密存储，不进 URL
    if (url.username || url.password) return false
    return true
  } catch {
    return false
  }
}

/**
 * 校验版本号格式：点分数字（如 1、1.2、1.2.0），可带
 * -beta 等后缀；空串视为未填、合法（服务端给默认）。
 * @param raw 版本号原始输入。
 * @returns 合法或未填返回 true。
 */
export function isValidPluginVersion(raw: string): boolean {
  // text：去空白后的版本号
  const text = raw.trim()
  if (!text) return true
  return /^\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$/.test(text)
}

/**
 * 校验个人/上架 MCP 表单：名称、说明长度、地址格式，
 * 以及选 API Key 鉴权时密钥必填（编辑场景可放行留空）。
 * @param input 表单快照。
 * @param options.allowEmptyApiKey 编辑已有插件时传 true：留空表示不改原密钥。
 * @returns 首个失败原因；全部合法返回 null。
 */
export function validateMcpForm(
  input: PersonalMcpFormInput,
  options: { allowEmptyApiKey?: boolean } = {},
): PluginFormError | null {
  // name：去空白后的名称，1–50 字（契约口径）
  const name = input.name.trim()
  if (!name || name.length > 50) return 'name'
  if (input.description.trim().length > 500) return 'description'
  if (!isValidMcpEndpoint(input.endpointUrl)) return 'endpoint'
  if (input.authType === 'api_key' && !input.apiKey.trim() && !options.allowEmptyApiKey) {
    return 'apiKey'
  }
  return null
}

/**
 * 校验技能表单：名称、说明长度、版本号格式、正文必填，
 * 填了脚本必须选脚本语言。
 * @param input 表单快照。
 * @returns 首个失败原因；全部合法返回 null。
 */
export function validateSkillForm(input: SkillFormInput): PluginFormError | null {
  // name：去空白后的名称，1–50 字（契约口径）
  const name = input.name.trim()
  if (!name || name.length > 50) return 'name'
  if (input.description.trim().length > 500) return 'description'
  if (!isValidPluginVersion(input.version)) return 'version'
  if (!input.skillContent.trim()) return 'skillContent'
  if (input.scriptContent.trim() && !input.scriptLanguage.trim()) return 'scriptLanguage'
  return null
}

/**
 * 由 MCP 表单组装请求体：字段去空白，可选字段为空时不带
 * （避免把空串当清除指令误发）；apiKey 只在 api_key 鉴权且
 * 非空时带，oauth 配置只在 oauth 鉴权时带且只带非空项。
 * @param input 表单快照（应先经 validateMcpForm 校验）。
 * @returns 可直接上送的请求体。
 */
export function buildPersonalMcpRequest(input: PersonalMcpFormInput): PersonalMcpRequest {
  // oauth：只收非空的 OAuth 配置项，全空时不带 oauth 字段
  const oauth: PluginOAuthInput = {}
  if (input.oauthAuthorizationUrl.trim()) oauth.authorizationUrl = input.oauthAuthorizationUrl.trim()
  if (input.oauthTokenUrl.trim()) oauth.tokenUrl = input.oauthTokenUrl.trim()
  if (input.oauthClientId.trim()) oauth.clientId = input.oauthClientId.trim()
  if (input.oauthClientSecret.trim()) oauth.clientSecret = input.oauthClientSecret.trim()
  if (input.oauthScopes.trim()) oauth.scopes = input.oauthScopes.trim()
  return {
    name: input.name.trim(),
    ...(input.description.trim() ? { description: input.description.trim() } : {}),
    endpointUrl: input.endpointUrl.trim(),
    authType: input.authType,
    ...(input.authType === 'api_key' && input.apiKey.trim()
      ? { apiKey: input.apiKey.trim() }
      : {}),
    ...(input.authType === 'oauth' && Object.keys(oauth).length ? { oauth } : {}),
  }
}

/**
 * 由技能表单组装个人技能请求体：字段去空白，可选字段为空
 * 时不带；脚本为空表示纯说明型，不带脚本字段。
 * @param input 表单快照（应先经 validateSkillForm 校验）。
 * @returns 可直接上送的请求体。
 */
export function buildPersonalSkillRequest(input: SkillFormInput): PersonalSkillRequest {
  return {
    name: input.name.trim(),
    ...(input.description.trim() ? { description: input.description.trim() } : {}),
    ...(input.version.trim() ? { version: input.version.trim() } : {}),
    skillContent: input.skillContent.trim(),
    ...(input.scriptContent.trim()
      ? { scriptLanguage: input.scriptLanguage.trim(), scriptContent: input.scriptContent }
      : {}),
  }
}

/**
 * 归一化工具风险等级：服务端别名（low/readonly/read_only 等）
 * 映射到 read/write/high 三档；无法识别返回 null，界面按
 * 未知展示、不假装只读（高风险确认口径宁严勿松）。
 * @param raw 服务端下发的风险等级原值，可缺省。
 * @returns 归一化等级；未知或未下发返回 null。
 */
export function normalizeRiskLevel(
  raw: string | null | undefined,
): PluginRiskLevel | null {
  // value：小写去空白后的原值，统一别名比较口径
  const value = (raw ?? '').trim().toLowerCase()
  if (['read', 'readonly', 'read_only', 'low', 'safe'].includes(value)) return 'read'
  if (['write', 'medium', 'mutating', 'update', 'create'].includes(value)) return 'write'
  if (['high', 'critical', 'danger', 'destructive', 'delete', 'send', 'approve', 'pay'].includes(value)) {
    return 'high'
  }
  return null
}

/**
 * 判断工具是否高风险（须逐次弹窗确认）：write/high 两档都算，
 * 未知等级不算高风险展示、但也不冒充只读（见 normalizeRiskLevel）。
 * @param tool 工具条目。
 * @returns 风险等级为 write 或 high 时返回 true。
 */
export function isHighRiskTool(tool: PluginTool): boolean {
  // level：归一化后的风险等级
  const level = normalizeRiskLevel(tool.riskLevel)
  return level === 'write' || level === 'high'
}

/**
 * 插件工具清单归一化：优先用 tools 明细，缺省时由 toolNames
 * 组装只有名称的条目；两者都无返回空数组，界面显示暂无清单，
 * 不编造工具。
 * @param plugin 插件条目。
 * @returns 工具条目列表。
 */
export function pluginTools(plugin: PluginEntry): PluginTool[] {
  if (plugin.tools?.length) return plugin.tools
  return (plugin.toolNames ?? []).map((name) => ({ name }))
}

/**
 * 插件当前状态归类（卡片徽标与按钮可用性共用同一判定）：
 * disabledByAdmin 被管理员单独停用、unlisted 已下架、
 * oauthPending 待完成 OAuth 授权、oauthExpired 授权过期、
 * enabled 已添加且启用、addedDisabled 已添加但停用、
 * notAdded 未添加。判定顺序即优先级：管控停用压过个人启停。
 * @param plugin 插件条目。
 * @returns 状态归类代码，页面映射到当前语言文案。
 */
export type PluginStatusKind =
  | 'disabledByAdmin'
  | 'unlisted'
  | 'oauthPending'
  | 'oauthExpired'
  | 'enabled'
  | 'addedDisabled'
  | 'notAdded'

/**
 * 计算插件状态归类，口径见 PluginStatusKind 说明。
 * @param plugin 插件条目。
 * @returns 状态归类代码。
 */
export function pluginStatusKind(plugin: PluginEntry): PluginStatusKind {
  if (plugin.disabledByAdmin) return 'disabledByAdmin'
  if (plugin.listed === false) return 'unlisted'
  if (plugin.oauthStatus === 'pending') return 'oauthPending'
  if (plugin.oauthStatus === 'expired' || plugin.oauthStatus === 'failed') return 'oauthExpired'
  if (!plugin.addedByMe) return 'notAdded'
  return plugin.enabledByMe ? 'enabled' : 'addedDisabled'
}

/**
 * 我的插件按类型分组：MCP 与 Skills 分开看（页面 tab 口径），
 * 组内保持服务端顺序（推荐/最近添加排序以服务端为准）。
 * @param items 我的插件条目列表。
 * @returns mcp 与 skill 两组条目。
 */
export function groupMyPlugins(items: PluginEntry[]): {
  /** 我的 MCP 连接器（市场已添加加个人 MCP）。 */
  mcp: PluginEntry[]
  /** 我的 Skills 技能（市场已添加加个人技能）。 */
  skill: PluginEntry[]
} {
  return {
    mcp: items.filter((item) => item.type === 'mcp'),
    skill: items.filter((item) => item.type === 'skill'),
  }
}

/**
 * 解析个人插件全局开关下发值：列表响应带 allowPersonalPlugins
 * 时以它为准；未下发返回 null，界面不编造开关状态（照常展示
 * 添加入口，关闭时服务端 403 并给出原因）。
 * @param result 列表响应（市场或我的插件），可为 null。
 * @returns true 允许、false 已关闭、null 未下发未知。
 */
export function resolveAllowPersonalPlugins(
  result: { allowPersonalPlugins?: boolean } | null | undefined,
): boolean | null {
  return typeof result?.allowPersonalPlugins === 'boolean' ? result.allowPersonalPlugins : null
}

/**
 * 技能上传文件是否可接受：说明文件（md/txt/markdown）、脚本
 * （py/js）与技能包压缩包（zip/tar.gz）可上传，服务端解析
 * 入库；其余扩展名拒绝并提示，避免传错文件假装成功。
 * @param fileName 文件名，含扩展名。
 * @returns 可接受返回 true。
 */
export function isAllowedSkillFile(fileName: string): boolean {
  // lower：小写文件名，扩展名比较不分大小写
  const lower = fileName.trim().toLowerCase()
  return /\.(md|markdown|txt|py|js|zip|tgz)$/.test(lower) || lower.endsWith('.tar.gz')
}

/**
 * 由上传文件名推技能名草稿：去掉扩展名、分隔符换空格，
 * 供上传表单预填名称，用户可改；推不出时返回空串。
 * @param fileName 文件名，含扩展名。
 * @returns 名称草稿。
 */
export function skillNameFromFileName(fileName: string): string {
  // base：去掉目录与扩展名后的文件名主体
  const base = fileName
    .split(/[\\/]/)
    .pop()
    ?.replace(/\.tar\.gz$/i, '')
    .replace(/\.[^.]+$/, '')
    .replace(/[-_]+/g, ' ')
    .trim()
  return base ?? ''
}

/**
 * 组装列表查询串：只带已给参数，关键词去空白后为空不带。
 * @param params 查询参数。
 * @returns 以 ? 开头的查询串；无参数时为空串。
 */
function buildListQuery(params: ListPluginsParams): string {
  // query：URL 查询参数组装器，自动编码关键词
  const query = new URLSearchParams()
  if (params.type) query.set('type', params.type)
  if (params.keyword?.trim()) query.set('keyword', params.keyword.trim())
  query.set('page', String(params.page ?? 1))
  query.set('pageSize', String(params.pageSize ?? 10))
  return `?${query.toString()}`
}

/**
 * 插件市场列表（GET /plugins）：管理员上架且上架中的插件，
 * 推荐排前面；type 筛 MCP/Skills，keyword 搜名称，页码分页。
 * 每条带我是否已添加、是否启用。
 * @param params 类型/关键词/分页参数。
 * @returns 分页结果，可能带个人插件全局开关下发字段。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function listMarketPlugins(
  params: ListPluginsParams = {},
): Promise<PluginListResult> {
  return apiFetch<PluginListResult>(`/plugins${buildListQuery(params)}`)
}

/**
 * 我的插件（GET /plugins/mine）：已添加的市场插件加自己的
 * 个人插件，含启用、被管理员停用与 OAuth 状态。
 * @returns 条目列表，可能带个人插件全局开关下发字段。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function listMyPlugins(): Promise<MyPluginsResult> {
  return apiFetch<MyPluginsResult>('/plugins/mine')
}

/**
 * 添加市场插件（POST /plugins/{pluginId}/add）：添加后默认启用。
 * @param pluginId 市场插件标识。
 * @returns 添加后的插件条目。
 * @throws ApiError：409 已添加过、404 不存在或已下架。
 */
export async function addMarketPlugin(pluginId: string): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(`/plugins/${encodeURIComponent(pluginId)}/add`, {
    method: 'POST',
  })
}

/**
 * 移除已添加插件（DELETE /plugins/{pluginId}）：逻辑删除保留
 * 记录，市场插件本身不受影响；个人插件删除走
 * deletePersonalPlugin（密钥一并作废）。
 * @param pluginId 插件标识。
 * @throws ApiError：404 未添加或不存在。
 */
export async function removeMyPlugin(pluginId: string): Promise<void> {
  await apiFetch<void>(`/plugins/${encodeURIComponent(pluginId)}`, { method: 'DELETE' })
}

/**
 * 启用或停用插件（PUT /plugins/{pluginId}/enabled）：
 * 停用后 AI 不再调用，添加关系保留；被管理员停用/下架/
 * 全局关闭期间启用以服务端判定为准，失败按其 message 提示。
 * @param pluginId 插件标识。
 * @param enabled true 启用、false 停用。
 * @returns 更新后的插件条目。
 * @throws ApiError：400 参数不合法、404 不存在、403 被管控停用。
 */
export async function setPluginEnabled(
  pluginId: string,
  enabled: boolean,
): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(`/plugins/${encodeURIComponent(pluginId)}/enabled`, {
    method: 'PUT',
    body: JSON.stringify({ enabled }),
  })
}

/**
 * 测试个人 MCP 连通性（POST /plugins/personal/test）：
 * 添加前先测地址与鉴权能否连通并列出工具，不落库；
 * OAuth 鉴权时服务端只能验地址可达，授权完成后才有工具清单，
 * 结果文案以服务端 message 为准、不假装已授权。
 * @param input 待测试的个人 MCP 配置。
 * @returns 测试结果：是否连通、工具清单与失败原因。
 * @throws ApiError：400 地址不合规、403 个人插件已全局关闭。
 */
export async function testPersonalMcp(input: PersonalMcpRequest): Promise<PluginTestResult> {
  return apiFetch<PluginTestResult>('/plugins/personal/test', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 添加个人 MCP 插件（POST /plugins/personal）：仅本人可用、
 * 不进市场不共享，添加后默认启用；全局开关关闭时 403。
 * authType 为 oauth 时应先走 startPersonalMcpOAuth，
 * 本接口主要承接 none/api_key 两种鉴权。
 * @param input 个人 MCP 配置。
 * @returns 已添加并启用的插件条目。
 * @throws ApiError：403 管理员已关闭个人插件、400 地址不合规。
 */
export async function createPersonalMcp(input: PersonalMcpRequest): Promise<PluginEntry> {
  return apiFetch<PluginEntry>('/plugins/personal', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 发起个人 MCP OAuth 授权（POST /plugins/personal/oauth/start，
 * 扩展接口）：服务端建待授权记录并返回授权跳转地址，前端在
 * 系统浏览器打开，用户授权后服务端回调落令牌，前端轮询
 * getPersonalMcpOAuthStatus 确认状态。
 * @param input 个人 MCP 配置（authType 应为 oauth）。
 * @returns 授权跳转地址与待授权插件标识。
 * @throws ApiError：403 个人插件已全局关闭、400 配置不合规。
 */
export async function startPersonalMcpOAuth(
  input: PersonalMcpRequest,
): Promise<PluginOAuthStartResult> {
  return apiFetch<PluginOAuthStartResult>('/plugins/personal/oauth/start', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 已有个人 MCP 重新发起 OAuth 授权
 * （POST /plugins/personal/{pluginId}/oauth/start，扩展接口）：
 * 授权过期/失败或待授权未完成时用，不新建插件记录。
 * @param pluginId 个人 MCP 插件标识。
 * @returns 授权跳转地址。
 * @throws ApiError：404 非本人或不存在、403 个人插件已全局关闭。
 */
export async function restartPersonalMcpOAuth(
  pluginId: string,
): Promise<PluginOAuthStartResult> {
  return apiFetch<PluginOAuthStartResult>(
    `/plugins/personal/${encodeURIComponent(pluginId)}/oauth/start`,
    { method: 'POST' },
  )
}

/**
 * 查询个人 MCP OAuth 授权状态
 * （GET /plugins/personal/{pluginId}/oauth/status，扩展接口）：
 * 浏览器授权期间前端定时轮询，authorized 后刷新我的插件。
 * @param pluginId 个人 MCP 插件标识。
 * @returns 当前授权状态与可选插件快照。
 * @throws ApiError：404 非本人或不存在。
 */
export async function getPersonalMcpOAuthStatus(
  pluginId: string,
): Promise<PluginOAuthStatusResult> {
  return apiFetch<PluginOAuthStatusResult>(
    `/plugins/personal/${encodeURIComponent(pluginId)}/oauth/status`,
  )
}

/**
 * 创建个人 Skills 技能（POST /plugins/personal/skills，
 * 扩展接口）：仅本人可用、不进市场；带脚本时脚本在服务端
 * 沙箱执行。全局开关关闭时 403。
 * @param input 个人技能配置。
 * @returns 已创建并启用的技能条目。
 * @throws ApiError：403 管理员已关闭个人插件、400 内容不合规。
 */
export async function createPersonalSkill(
  input: PersonalSkillRequest,
): Promise<PluginEntry> {
  return apiFetch<PluginEntry>('/plugins/personal/skills', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 上传个人 Skills 技能包（POST /plugins/personal/skills/upload，
 * 扩展接口，multipart）：文件字段名固定 file，可附 name/
 * description/version 表单字段；服务端解析说明与脚本入库，
 * 解析失败明确报错不假装成功。带真实上传进度回调。
 * @param file 技能文件（md/txt/py/js/zip/tar.gz）。
 * @param meta 可选名称/说明/版本覆盖值，空值不带。
 * @param onProgress 可选上传进度回调。
 * @returns 已创建并启用的技能条目。
 * @throws ApiError：403 个人插件已全局关闭、400 文件不合规。
 */
export async function uploadPersonalSkill(
  file: File,
  meta: { name?: string; description?: string; version?: string } = {},
  onProgress?: TransferProgressCallback,
): Promise<PluginEntry> {
  // form：multipart 表单，文件字段名与契约上传口径一致为 file
  const form = new FormData()
  form.append('file', file)
  if (meta.name?.trim()) form.append('name', meta.name.trim())
  if (meta.description?.trim()) form.append('description', meta.description.trim())
  if (meta.version?.trim()) form.append('version', meta.version.trim())
  return apiUpload<PluginEntry>('/plugins/personal/skills/upload', form, 'POST', onProgress)
}

/**
 * 编辑个人插件（PATCH /plugins/personal/{pluginId}，扩展接口）：
 * 个人 MCP 与个人技能共用，未传字段不改、类型不可改；
 * 密钥不传不改、传空串清除。
 * @param pluginId 个人插件标识。
 * @param patch 要改的字段。
 * @returns 修改后的插件条目。
 * @throws ApiError：404 非本人或不存在、400 内容不合规。
 */
export async function updatePersonalPlugin(
  pluginId: string,
  patch: UpdatePersonalPluginInput,
): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(`/plugins/personal/${encodeURIComponent(pluginId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除个人插件（DELETE /plugins/personal/{pluginId}）：
 * 逻辑删除，密钥一并作废，记录保留审计。
 * @param pluginId 个人插件标识。
 * @throws ApiError：404 非本人或不存在。
 */
export async function deletePersonalPlugin(pluginId: string): Promise<void> {
  await apiFetch<void>(`/plugins/personal/${encodeURIComponent(pluginId)}`, {
    method: 'DELETE',
  })
}

/**
 * 管理员插件全量列表（GET /admin/plugins，扩展接口）：
 * 含已下架项，供上架管理上下架/删除；服务端尚未实现此
 * 接口（404/405）时回落市场列表——此时已下架项看不到，
 * 界面据回落标记提示管理员，不假装全量。
 * @param params 类型/关键词/分页参数。
 * @returns 分页结果；fellBack 为 true 表示回落的市场列表。
 * @throws ApiError：403 非管理员、status 0 服务端不可达。
 */
export async function listAdminPlugins(
  params: ListPluginsParams = {},
): Promise<PluginListResult & { fellBack: boolean }> {
  try {
    // result：管理员全量列表（含已下架）
    const result = await apiFetch<PluginListResult>(`/admin/plugins${buildListQuery(params)}`)
    return { ...result, fellBack: false }
  } catch (err) {
    // 404/405 视为服务端未实现扩展接口，回落市场列表继续管理上架中插件
    if (err instanceof ApiError && (err.status === 404 || err.status === 405)) {
      // market：市场列表回落结果
      const market = await listMarketPlugins(params)
      return { ...market, fellBack: true }
    }
    throw err
  }
}

/**
 * 管理员上架插件（POST /admin/plugins）：MCP 或 Skill 进市场，
 * 可设推荐；配置与密钥服务端加密存储不回显。
 * @param input 上架配置。
 * @returns 已上架的插件条目。
 * @throws ApiError：400 配置不合规、403 非管理员、409 重名。
 */
export async function createAdminPlugin(input: AdminPluginRequest): Promise<PluginEntry> {
  return apiFetch<PluginEntry>('/admin/plugins', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 管理员修改上架插件（PATCH /admin/plugins/{pluginId}）：
 * 改名称/说明/推荐/上下架/地址鉴权/技能版本正文；
 * 下架后员工不能再添加、已添加自动停用。
 * @param pluginId 上架插件标识。
 * @param patch 要改的字段。
 * @returns 修改后的插件条目。
 * @throws ApiError：404 不存在、403 非管理员、409 重名。
 */
export async function updateAdminPlugin(
  pluginId: string,
  patch: UpdateAdminPluginInput,
): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(`/admin/plugins/${encodeURIComponent(pluginId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 管理员删除上架插件（DELETE /admin/plugins/{pluginId}）：
 * 逻辑删除并下架，员工已添加的自动停用，记录保留审计。
 * @param pluginId 上架插件标识。
 * @throws ApiError：404 不存在、403 非管理员。
 */
export async function deleteAdminPlugin(pluginId: string): Promise<void> {
  await apiFetch<void>(`/admin/plugins/${encodeURIComponent(pluginId)}`, {
    method: 'DELETE',
  })
}

/**
 * 全企业个人插件清单（GET /admin/plugins/personal，管理员）：
 * 员工自加的个人 MCP 与个人技能，含添加人，不含密钥；
 * 页码分页，可按类型筛选（type 为扩展查询参数，
 * 服务端未支持时忽略、前端再按类型过滤展示）。
 * @param params 类型/分页参数。
 * @returns 分页结果。
 * @throws ApiError：403 非管理员。
 */
export async function listAdminPersonalPlugins(
  params: ListPluginsParams = {},
): Promise<PluginListResult> {
  return apiFetch<PluginListResult>(`/admin/plugins/personal${buildListQuery(params)}`)
}

/**
 * 管理员单独停用某个人插件
 * （POST /admin/plugins/personal/{pluginId}/disable）：
 * 立即停用并通知添加人，记录保留审计。
 * @param pluginId 个人插件标识。
 * @returns 停用后的插件条目。
 * @throws ApiError：404 不存在、403 非管理员。
 */
export async function disableAdminPersonalPlugin(pluginId: string): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(
    `/admin/plugins/personal/${encodeURIComponent(pluginId)}/disable`,
    { method: 'POST' },
  )
}

/**
 * 管理员恢复被单独停用的个人插件
 * （POST /admin/plugins/personal/{pluginId}/enable，扩展接口）：
 * 恢复后按添加人原启停状态可用；全局开关关闭期间仍不可用，
 * 以服务端判定为准。
 * @param pluginId 个人插件标识。
 * @returns 恢复后的插件条目。
 * @throws ApiError：404 不存在或接口未实现、403 非管理员。
 */
export async function enableAdminPersonalPlugin(pluginId: string): Promise<PluginEntry> {
  return apiFetch<PluginEntry>(
    `/admin/plugins/personal/${encodeURIComponent(pluginId)}/enable`,
    { method: 'POST' },
  )
}
