/**
 * 模型/设置域 API 封装：企业模型、个人模型、个人记忆、个人设置与企业设置。
 *
 * 接口与字段按契约 docs/api/paths/models.yaml（模型/设置域接口，
 * 另含登录前可读的 GET /public/settings 公开设置），
 * 统一经 apiFetch 发出（自动带 access 令牌与 X-Client-Platform 来源端标记）。
 * 只支持 OpenAI 兼容协议，不设协议选择；所有 Key 服务端加密存储，
 * 接口永不回显明文，允许无 Key 本地模型。页面只调这里的函数，
 * 不各自拼路径；出错抛 ApiError，页面常驻错误条提示，
 * 400/403/409 文案以服务端 message/details 为准（见 permissions 的 apiErrorMessage）。
 */
import { apiFetch } from './client'

/** 模型来源（契约 Model.source）：company 企业统一配置、personal 员工个人添加。 */
export type ModelSource = 'company' | 'personal'

/**
 * 模型类型（契约 Model.modelType）：chat 对话模型可用于聊天生成；
 * embedding 语义向量模型只把文本转成向量，用于意图语义识别与知识检索；
 * reranker 重排序模型只对检索召回的候选片段按相关性重新排序，提升引用质量；
 * asr 语音识别模型只把聊天录音转写成文本（语言自动识别，录音转写后删除）。
 * embedding、reranker 与 asr 均不能出现在聊天模型选择、个人默认模型或员工模型列表中，
 * 只在管理员企业模型列表中管理。个人模型固定为 chat，
 * 只有管理员可添加企业 embedding / reranker / asr 模型；已有模型类型不可修改。
 */
export type ModelType = 'chat' | 'embedding' | 'reranker' | 'asr'

/** 模型条目（契约 Model）：企业模型与个人模型共用，source 区分；出参永不带 Key。 */
export interface ModelEntry {
  /** 模型唯一标识，mdl_ 前缀；编辑/删除/设默认与发消息引用都以此定位。 */
  id: string
  /** 展示名称，如「通义千问 Max」，聊天模型下拉与列表靠它展示。 */
  name: string
  /** 服务商处真实模型名，如 qwen-max。 */
  modelName: string
  /** 模型服务地址：管理员看企业模型、本人看个人模型时下发，员工看企业模型时不下发（缺省）。 */
  baseUrl?: string
  /** 来源：company 企业统一配置、personal 员工个人添加。 */
  source: ModelSource
  /** 模型类型：chat 对话模型、embedding 语义向量模型、reranker 重排序模型、asr 语音识别模型；个人模型恒为 chat。 */
  modelType: ModelType
  /** 向量维度：仅 embedding 模型有值，chat / reranker / asr 模型缺省或为 null。 */
  embeddingDimensions?: number | null
  /** 是否企业默认模型；个人模型恒为 false，个人偏好走 MySettings.defaultModelId。 */
  isDefault: boolean
  /** 是否启用中；停用的企业模型员工不可选，管理员全量列表仍可见。 */
  enabled: boolean
  /** 是否支持深度思考，决定聊天输入框深度思考开关是否可用。 */
  supportsDeepThinking: boolean
  /**
   * 是否公司指定模型（契约 Model.companyDesignated）：企业自主设置，
   * true 表示企业管理员决定该模型可处理公司内部资料，在线或私有化部署均可；
   * 个人模型恒为 false。聊天区据此显示或隐藏内部资料提示与在线标识。
   */
  companyDesignated: boolean
  /** 模型可用上下文窗口 token 数，未配置时省略；聊天压缩预算据此收紧。 */
  contextWindowTokens?: number
  /** 创建来源端：desktop 桌面端、web 网页端、mobile 手机端；服务端未下发时缺省。 */
  platform?: 'desktop' | 'web' | 'mobile'
}

/** 添加模型请求（契约 ModelRequest）：企业模型与个人模型共用，只 OpenAI 兼容协议。 */
export interface ModelRequest {
  /** 展示名称，1–50 字；同一范围内（企业模型之间、同一员工个人模型之间）不可重名。 */
  name: string
  /** 服务商处真实模型名，1–200 字，如 qwen-max。 */
  modelName: string
  /** 模型服务地址，≤1000 字；企业模型可内网地址，个人模型只许公网 https。 */
  baseUrl: string
  /** 访问 Key，可选；不传或空字符串为无 Key 本地模型，服务端加密存储不回显。 */
  apiKey?: string
  /**
   * 模型类型：管理员添加企业模型时选择 chat、embedding、reranker 或 asr；
   * 个人模型固定传 chat。连通测试也靠本字段区分对话、向量、重排序与语音识别接口。
   */
  modelType?: ModelType
  /** 向量维度：仅 embedding 模型填写，表单默认 1024，须与服务商实际输出维度一致。 */
  embeddingDimensions?: number
  /** 是否支持深度思考，缺省 false；embedding / reranker / asr 模型恒为 false。 */
  supportsDeepThinking?: boolean
  /**
   * 是否公司指定模型：企业自主设置，仅管理员添加企业模型时可设 true；
   * 个人模型不得传 true（服务端返回 400），个人表单不展示也不发送本字段。
   */
  companyDesignated?: boolean
  /** 模型可用上下文窗口 token 数，可选且至少 1024；未填时聊天按服务端默认预算处理。 */
  contextWindowTokens?: number
}

/**
 * 修改企业模型入参（PATCH /admin/models/{modelId}）：未传字段不改。
 * 后端不支持修改 modelType，编辑表单只展示类型、提交时不发送该字段。
 */
export interface UpdateAdminModelInput {
  /** 展示名称，1–50 字；不传不改。 */
  name?: string
  /** 服务商处真实模型名，1–200 字；不传不改。 */
  modelName?: string
  /** 模型服务地址，≤1000 字，可内网地址；不传不改。 */
  baseUrl?: string
  /** 新 Key：不传不改、传空字符串清除为无 Key、传非空整体更换。 */
  apiKey?: string
  /** 向量维度：仅 embedding 模型可改，不传不改；chat / reranker / asr 模型不发送。 */
  embeddingDimensions?: number
  /** 是否支持深度思考；不传不改，embedding / reranker / asr 模型恒为 false。 */
  supportsDeepThinking?: boolean
  /** 是否公司指定模型；企业自主设置，只有管理员可改，不传不改。 */
  companyDesignated?: boolean
  /** 模型可用上下文窗口 token 数，至少 1024；不传不改。 */
  contextWindowTokens?: number
  /** 是否启用；停用默认模型时服务端自动顺延下一个启用模型为默认。 */
  enabled?: boolean
}

/** 修改个人模型入参（PATCH /me/models/{modelId}）：未传字段不改，无启用状态字段。 */
export interface UpdatePersonalModelInput {
  /** 展示名称，1–50 字；不传不改。 */
  name?: string
  /** 服务商处真实模型名，1–200 字；不传不改。 */
  modelName?: string
  /** 模型服务地址，≤1000 字，只许公网 https；不传不改。 */
  baseUrl?: string
  /** 新 Key：不传不改、传空字符串清除为无 Key、传非空整体更换。 */
  apiKey?: string
  /** 是否支持深度思考；不传不改。 */
  supportsDeepThinking?: boolean
  /** 模型可用上下文窗口 token 数，至少 1024；不传不改。个人模型无公司指定字段，恒为非公司指定。 */
  contextWindowTokens?: number
}

/** 连通测试结果（契约 ModelTestResult）：测试不落库。 */
export interface ModelTestResult {
  /** 是否连通并成功返回。 */
  ok: boolean
  /** 往返耗时毫秒，连通时有；失败时可能缺省。 */
  latencyMs?: number
  /** 结果说明：失败时为归类后的人话原因（如 Key 无效、地址不可达），成功时可能缺省。 */
  message?: string
}

/** 个人记忆文本框（契约 MemoryText）：整段文本，可按行写多条。 */
export interface MemoryText {
  /** 记忆整段文本，≤10000 字；空字符串表示无记忆。 */
  content: string
  /** 最近更新时间，ISO 8601 带时区；无记录时为 null 或缺省。 */
  updatedAt?: string | null
}

/** 个人设置（契约 MySettings）：跨端同步的偏好，全部可选、只传要改的字段。 */
export interface MySettings {
  /** 我偏好的默认模型标识，不设则用企业默认；传空字符串清除偏好回落企业默认，不传保持不变。 */
  defaultModelId?: string
  /** 是否启用个人记忆，默认 true；关闭后 AI 不再读写记忆，手动保存非空记忆也被拦截。 */
  memoryEnabled?: boolean
  /** 是否接收任务完成通知，默认 true。 */
  notifyTaskDone?: boolean
  /** 是否接收审批结果通知，默认 true。 */
  notifyApproval?: boolean
}

/** 企业设置（契约 AdminSettings）：管理员全局开关，全部可选、只传要改的字段，变更记审计。 */
export interface AdminSettings {
  /** 企业名称，≤100 字，展示在登录页与界面标题。 */
  companyName?: string
  /** 是否开放员工自注册，默认 true；关闭后只能管理员建号，保存后立即生效。 */
  allowSelfRegister?: boolean
  /** 是否允许公开分享链接，默认 true；随聊天分享功能上线生效。 */
  allowPublicShare?: boolean
  /** 是否允许员工添加个人插件，默认 true；随插件功能上线生效。 */
  allowPersonalPlugins?: boolean
  /** 是否允许员工添加个人模型，默认 true；关闭后不能新增、已有个人模型停用下发，保存后立即生效。 */
  allowPersonalModels?: boolean
  /** 低分阈值，1–10 整数，默认 6；评分低于此值进复盘清单，随管理统计功能生效。 */
  lowScoreThreshold?: number
  /**
   * 每人定时任务上限，默认 20；管理员在企业设置里调整，
   * 保存后立即生效，员工新建定时任务超过上限时服务端拒绝。
   */
  automationLimitPerUser?: number
}

/**
 * 公开企业设置（契约 PublicSettings）：登录前可读，只下发企业名称与
 * 是否开放自注册两项，不含其余企业设置，登录页据此决定是否显示注册入口。
 */
export interface PublicSettings {
  /** 企业名称，≤100 字；未配置时缺省或为空串，登录页副标题据此展示。 */
  companyName?: string
  /** 是否开放员工自注册；false 时登录页隐藏注册入口，缺省按开放处理。 */
  allowSelfRegister?: boolean
}

/**
 * 我可用的模型列表（GET /models，登录用户）：启用的企业模型加我的个人模型，
 * 默认模型排第一。服务端即使下发 embedding / reranker / asr 模型，聊天 store 与个人设置
 * 也只保留 chat 模型，embedding / reranker / asr 只在管理员企业模型列表中管理，员工不显示。
 * 企业模型不下发 baseUrl，个人模型带本人 baseUrl；
 * 企业个人模型开关关闭时不下发个人模型。
 * @returns 模型条目列表，默认模型排第一。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function listModels(): Promise<ModelEntry[]> {
  // result：契约返回 { items } 包裹的模型列表
  const result = await apiFetch<{ items: ModelEntry[] }>('/models')
  return result.items
}

/**
 * 企业模型全量列表（GET /admin/models，管理员）：含停用项、带 baseUrl，
 * 供管理页企业模型子页面编辑与重新启用；Key 不回显。
 * @returns 企业模型条目列表，含停用项，默认模型排第一。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 服务端不可达。
 */
export async function listAdminModels(): Promise<ModelEntry[]> {
  // result：契约返回 { items } 包裹的企业模型列表
  const result = await apiFetch<{ items: ModelEntry[] }>('/admin/models')
  return result.items
}

/**
 * 添加企业模型（POST /admin/models，管理员）：只 OpenAI 兼容协议，
 * 可添加 chat 对话模型、embedding 语义向量模型、reranker 重排序模型或 asr 语音识别模型；
 * Key 可空（无 Key 本地模型）。默认模型按类型隔离：第一个企业 chat 模型自动
 * 设为聊天默认，embedding / reranker / asr 各自成为本类型默认，不参与聊天默认模型。
 * @param input 添加入参，见 ModelRequest。
 * @returns 已创建的企业模型。
 * @throws ApiError：409 企业模型名称已存在、400 参数不合法、403 非管理员。
 */
export async function createAdminModel(input: ModelRequest): Promise<ModelEntry> {
  return apiFetch<ModelEntry>('/admin/models', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 测试企业模型连通性（POST /admin/models/test，管理员）：用提交的地址与 Key
 * 按 modelType 验证：chat 发最小对话请求，embedding 发最小向量请求，
 * reranker 发最小重排序请求（一条查询加少量候选片段），asr 发最小语音转写请求；不落库。
 * 管理员可测内网地址，云元数据等危险目标仍被服务端拦截。
 * @param input 待测试的模型配置，见 ModelRequest。
 * @returns 测试结果：是否连通、耗时与失败原因。
 * @throws ApiError：400 参数不合法（如地址格式不对）、403 非管理员。
 */
export async function testAdminModel(input: ModelRequest): Promise<ModelTestResult> {
  return apiFetch<ModelTestResult>('/admin/models/test', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 修改企业模型（PATCH /admin/models/{modelId}，管理员）：改名称、模型名、地址、
 * Key、向量维度、深度思考、公司指定标记、上下文窗口、启用状态；模型类型不可改。
 * Key 不传不改、传空字符串清除。
 * 停用默认模型时服务端自动顺延下一个启用模型为默认。
 * @param modelId 企业模型标识。
 * @param patch 要改的字段，见 UpdateAdminModelInput。
 * @returns 修改后的企业模型。
 * @throws ApiError：409 名称已被占用、404 模型不存在、403 非管理员。
 */
export async function updateAdminModel(
  modelId: string,
  patch: UpdateAdminModelInput,
): Promise<ModelEntry> {
  return apiFetch<ModelEntry>(`/admin/models/${encodeURIComponent(modelId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除企业模型（DELETE /admin/models/{modelId}，管理员）：逻辑删除，Key 一并作废；
 * 当前默认模型须先指定新默认，否则服务端返回 409。
 * @param modelId 企业模型标识。
 * @throws ApiError：409 该模型是当前默认模型、404 模型不存在、403 非管理员。
 */
export async function deleteAdminModel(modelId: string): Promise<void> {
  await apiFetch<void>(`/admin/models/${encodeURIComponent(modelId)}`, {
    method: 'DELETE',
  })
}

/**
 * 设为企业默认模型（PUT /admin/models/{modelId}/default，管理员）：
 * 默认模型按类型隔离：chat 为新会话聊天默认（员工仍可自行切换），
 * embedding 为语义识别/检索向量默认，reranker 为检索重排序默认，asr 为聊天录音转写默认；只许启用模型。
 * @param modelId 企业模型标识。
 * @returns 设置后的企业模型（isDefault 为 true）。
 * @throws ApiError：409 停用模型不能设为默认、404 模型不存在、403 非管理员。
 */
export async function setDefaultAdminModel(modelId: string): Promise<ModelEntry> {
  return apiFetch<ModelEntry>(`/admin/models/${encodeURIComponent(modelId)}/default`, {
    method: 'PUT',
  })
}

/**
 * 添加个人模型（POST /me/models，登录用户）：员工用自己的 Key 添加，仅本人可用，
 * 固定为 chat 对话模型，只许公网 https 地址；Key 服务端加密存储不回显，可空。
 * @param input 添加入参，见 ModelRequest。
 * @returns 已创建的个人模型。
 * @throws ApiError：403 企业已关闭个人模型、409 个人模型名称已存在、400 地址不合规。
 */
export async function createPersonalModel(input: ModelRequest): Promise<ModelEntry> {
  return apiFetch<ModelEntry>('/me/models', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 测试个人模型连通性（POST /me/models/test，登录用户）：个人模型固定为 chat，
 * 向 OpenAI 兼容对话接口发最小请求验证，不落库；只许公网 https 地址。
 * @param input 待测试的模型配置，见 ModelRequest。
 * @returns 测试结果：是否连通、耗时与失败原因。
 * @throws ApiError：400 参数不合法或地址非公网 https。
 */
export async function testPersonalModel(input: ModelRequest): Promise<ModelTestResult> {
  return apiFetch<ModelTestResult>('/me/models/test', {
    method: 'POST',
    body: JSON.stringify(input),
  })
}

/**
 * 修改个人模型（PATCH /me/models/{modelId}，本人）：改名称、模型名、地址、Key、
 * 深度思考、上下文窗口；Key 不传不改、传空字符串清除。地址只许公网 https。
 * @param modelId 个人模型标识。
 * @param patch 要改的字段，见 UpdatePersonalModelInput。
 * @returns 修改后的个人模型。
 * @throws ApiError：409 名称已被占用、404 非本人或不存在（同响应，不暴露他人数据）。
 */
export async function updatePersonalModel(
  modelId: string,
  patch: UpdatePersonalModelInput,
): Promise<ModelEntry> {
  return apiFetch<ModelEntry>(`/me/models/${encodeURIComponent(modelId)}`, {
    method: 'PATCH',
    body: JSON.stringify(patch),
  })
}

/**
 * 删除个人模型（DELETE /me/models/{modelId}，本人）：逻辑删除，Key 一并作废；
 * 企业个人模型开关关闭不影响删除已有个人模型。
 * @param modelId 个人模型标识。
 * @throws ApiError：404 非本人或不存在（同响应，不暴露他人数据）。
 */
export async function deletePersonalModel(modelId: string): Promise<void> {
  await apiFetch<void>(`/me/models/${encodeURIComponent(modelId)}`, { method: 'DELETE' })
}

/**
 * 我的个人记忆文本框（GET /me/memory，本人）：单个文本框整段内容，
 * 本人可查看、编辑、保存、清空；无记录返回空字符串。
 * @returns 个人记忆文本与最近更新时间。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function getMyMemory(): Promise<MemoryText> {
  return apiFetch<MemoryText>('/me/memory')
}

/**
 * 保存个人记忆文本框（PUT /me/memory，本人）：整段保存，可按行写多条；
 * 空字符串清空。记忆开关关闭时保存非空内容返回 409，清空仍允许。
 * @param content 记忆整段文本，≤10000 字；空字符串表示清空。
 * @returns 保存后的个人记忆文本与更新时间。
 * @throws ApiError：409 个人记忆已关闭、400 超过字数上限。
 */
export async function updateMyMemory(content: string): Promise<MemoryText> {
  return apiFetch<MemoryText>('/me/memory', {
    method: 'PUT',
    body: JSON.stringify({ content }),
  })
}

/**
 * 我的个人设置（GET /me/settings，本人）：无记录时服务端返回契约默认值
 * （三个开关为 true、defaultModelId 为空）。
 * @returns 个人设置，见 MySettings。
 * @throws ApiError：401 登录失效、status 0 服务端不可达。
 */
export async function getMySettings(): Promise<MySettings> {
  return apiFetch<MySettings>('/me/settings')
}

/**
 * 修改个人设置（PUT /me/settings，本人）：只传要改的字段，未传保持不变；
 * defaultModelId 传空字符串清除偏好回落企业默认。
 * @param patch 要改的字段，见 MySettings。
 * @returns 修改后的个人设置。
 * @throws ApiError：400 defaultModelId 不是本人可用模型（details 指出）。
 */
export async function updateMySettings(patch: MySettings): Promise<MySettings> {
  return apiFetch<MySettings>('/me/settings', {
    method: 'PUT',
    body: JSON.stringify(patch),
  })
}

/**
 * 企业设置（GET /admin/settings，管理员）：无记录时服务端返回契约默认值。
 * @returns 企业设置，见 AdminSettings。
 * @throws ApiError：401 登录失效、403 非管理员、status 0 服务端不可达。
 */
export async function getAdminSettings(): Promise<AdminSettings> {
  return apiFetch<AdminSettings>('/admin/settings')
}

/**
 * 修改企业设置（PUT /admin/settings，管理员）：只传要改的字段，未传保持不变；
 * 变更记入审计。自注册与个人模型开关保存后立即生效，
 * 公开分享、个人插件与低分阈值随对应功能上线生效。
 * @param patch 要改的字段，见 AdminSettings。
 * @returns 修改后的企业设置。
 * @throws ApiError：400 参数不合法、403 非管理员。
 */
export async function updateAdminSettings(patch: AdminSettings): Promise<AdminSettings> {
  return apiFetch<AdminSettings>('/admin/settings', {
    method: 'PUT',
    body: JSON.stringify(patch),
  })
}

/**
 * 公开企业设置（GET /public/settings，未登录可读）：只返回企业名称与
 * 是否开放自注册，登录页挂载时拉取，关自注册时隐藏注册入口、
 * 企业名称展示在副标题处。调用前须先把服务端地址回填/注入 API 层，
 * 否则会打到默认地址；拉取失败由调用方按开放自注册处理，不误藏入口。
 * @returns 公开设置，见 PublicSettings。
 * @throws ApiError：status 0 服务端不可达等，登录页捕获后降级不提示。
 */
export async function getPublicSettings(): Promise<PublicSettings> {
  return apiFetch<PublicSettings>('/public/settings')
}
