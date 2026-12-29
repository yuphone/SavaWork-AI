"""聊天任务域出入参模型（chat）。

请求与响应结构按契约 docs/api/paths/chat.yaml 第一版 14 接口
加语音转写接口
定义，字段小驼峰、ID 字符串、时间 ISO 8601 带时区。分享与
导出出入参在本文件末尾定义；动态推荐问题仍为后续能力，
本文件不定义其出入参。未评分 rating、未调用模型 modelId 等
可空字段由接口层 exclude_none 省略，0 分与未评分严格区分。
"""

# typing.Literal：契约枚举字段的取值约束
from typing import Literal

# pydantic 基础模型、配置、字段定义与字段校验器
from pydantic import BaseModel, ConfigDict, Field, field_validator

# 会话类型枚举：chat 聊天、task 任务
ConversationKind = Literal["chat", "task"]
# 任务状态枚举，只反映回答进度
TaskStatus = Literal[
    "pending", "running", "waiting_confirmation", "completed", "failed"
]
# 上下文摘要状态枚举，none 表示尚未压缩
ContextSummaryState = Literal["none", "generating", "ready", "stale", "failed"]
# 意图路线枚举：五路可组合
RouteName = Literal["general", "attachment", "knowledge", "web", "tool"]
# 未开通路线枚举
UnavailableRouteName = Literal["knowledge", "web", "tool"]
# 路线可用性枚举
RouteAvailability = Literal[
    "available", "partially_available", "not_available", "needs_confirmation"
]
# 消息角色枚举，契约只下发 user 与 assistant
MessageRole = Literal["user", "assistant"]
# 回答状态枚举
MessageStatus = Literal["generating", "completed", "stopped", "failed", "waiting_confirmation"]
# 来源端枚举
PlatformName = Literal["desktop", "web", "mobile"]
# 附件类别枚举
AttachmentCategory = Literal[
    "text", "code", "image", "office", "pdf", "executable", "other"
]
# 附件解析状态枚举
AttachmentParseStatus = Literal["ready", "pending_parse", "not_parsed", "failed"]
# 附件分析方式枚举
AttachmentAnalysisMode = Literal["text", "static_text", "vision", "mineru", "none"]
# 本地权限档位枚举，第一版只记状态与审计
PermissionMode = Literal["readonly", "default", "full"]
# SSE 事件类型枚举，固定七种
StreamEventType = Literal[
    "started", "delta", "sources", "tool_progress",
    "waiting_confirmation", "completed", "error",
]
# SSE 阶段代码枚举
StreamStage = Literal[
    "routing", "compacting_context", "analyzing_attachment",
    "searching_knowledge", "searching_web", "tool",
    "waiting_model", "generating", "unavailable",
]


class _CamelModel(BaseModel):
    """小驼峰出入参基类：字段名即契约小驼峰名，按字段名填充。"""

    # 允许按字段名构造，序列化默认用字段名（小驼峰）
    model_config = ConfigDict(populate_by_name=True)


def _strip_text(
    # 待校验文本
    value: str,
) -> str:
    """校验文本去首尾空格后非空。

    入参：value 客户端文本。返回值：去首尾空格后的文本。
    异常：全是空格抛 ValueError，由全局校验处理转 400 details。
    """
    # 去首尾空格，避免空格标题或空问题绕过 minLength
    stripped = value.strip()
    # 去空格后为空视为没填
    if not stripped:
        raise ValueError("不能为空")
    # 返回归一化文本
    return stripped


class CreateConversationIn(_CamelModel):
    """新建会话入参，对应 POST /conversations。"""

    # 会话类型：chat 聊天，task 任务
    kind: ConversationKind
    # 会话标题，可不填，首条提问后自动生成，最长 100 字
    title: str | None = Field(default=None, max_length=100)

    @field_validator("title")
    @classmethod
    def check_title(
        cls,
        # 标题原始值，可为空表示未传
        value: str | None,
    ) -> str | None:
        """校验可选标题：传了去空格，空字符串按未填处理。

        入参：value 标题。返回值：归一化标题或 None。
        """
        # 未传原样返回
        if value is None:
            return None
        # 去空格后为空按未填，首条提问再自动生成
        return value.strip() or None


class RenameConversationIn(_CamelModel):
    """重命名会话入参，对应 PATCH /conversations/{conversationId}。"""

    # 新标题，1 到 100 字，去空格后不能为空
    title: str = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def check_title(
        cls,
        # 新标题原始值
        value: str,
    ) -> str:
        """校验新标题非空，入参 value，出参去空格标题。"""
        # 复用统一文本校验
        return _strip_text(value)


class ContextSummaryStatusOut(_CamelModel):
    """上下文摘要状态出参，嵌在会话列表与详情中，不含正文。"""

    # 状态：none/generating/ready/stale/failed
    status: ContextSummaryState
    # 当前摘要版本，尚未压缩时省略
    version: int | None = Field(default=None, ge=1)
    # 摘要覆盖到的最后一条消息标识，尚未压缩时省略
    coveredThroughMessageId: str | None = None
    # 摘要最近生成或失效时间，ISO 8601 带时区
    updatedAt: str | None = None


class ConversationOut(_CamelModel):
    """会话条目出参，对应契约 Conversation。"""

    # 会话唯一标识
    id: str
    # 类型：chat 聊天，task 任务
    kind: ConversationKind
    # 会话标题；空会话未自动生成前返回空字符串，满足契约必填
    title: str
    # 任务执行状态，仅 kind 为 task 时返回
    taskStatus: TaskStatus | None = None
    # 最近一次发送选用的模型标识，尚未发送时省略
    modelId: str | None = None
    # 当前生成中回答标识，无生成中回答时省略
    generatingMessageId: str | None = None
    # 最近一条当前分支消息时间，空会话省略
    lastMessageAt: str | None = None
    # 上下文摘要状态，只带状态和覆盖范围
    contextSummary: ContextSummaryStatusOut
    # 创建时间，ISO 8601 带时区
    createdAt: str
    # 最近更新时间，ISO 8601 带时区
    updatedAt: str
    # 创建来源端
    createdPlatform: PlatformName


class ConversationListOut(_CamelModel):
    """会话页码分页出参，对应 GET /conversations。"""

    # 本页会话条目
    items: list[ConversationOut]
    # 符合条件总条数
    total: int
    # 当前页码，从 1 开始
    page: int
    # 每页条数，五档之一
    pageSize: int


class StructuredContextSummaryOut(_CamelModel):
    """结构化上下文摘要正文，只记录已确认内容。"""

    # 当前目标，尚不明确时为空字符串
    goal: str
    # 已确认决定列表
    confirmedDecisions: list[str]
    # 明确约束与偏好列表
    constraintsAndPreferences: list[str]
    # 关键实体和事实列表
    keyEntitiesAndFacts: list[str]
    # 已完成事项列表
    completedItems: list[str]
    # 未完成事项与待确认问题列表
    openItems: list[str]


class ContextSummaryDetailOut(_CamelModel):
    """本人查看的上下文摘要详情，第一版只读。"""

    # 会话标识
    conversationId: str
    # 摘要状态
    status: ContextSummaryState
    # 当前摘要版本，尚未压缩时省略
    version: int | None = Field(default=None, ge=1)
    # 结构化摘要正文，仅摘要可用时返回
    summary: StructuredContextSummaryOut | None = None
    # 摘要覆盖起始消息标识，尚未压缩时省略
    coveredFromMessageId: str | None = None
    # 摘要覆盖截止消息标识，尚未压缩时省略
    coveredThroughMessageId: str | None = None
    # 摘要覆盖的当前分支消息条数
    coveredMessageCount: int | None = Field(default=None, ge=0)
    # 生成摘要的模型标识，尚未生成时省略
    modelId: str | None = None
    # 摘要生成完成时间，尚未生成时省略
    generatedAt: str | None = None
    # 摘要最近生成或失效时间
    updatedAt: str | None = None


class RouteResultOut(_CamelModel):
    """意图路由结果出参，五路可组合，未开通路线明确标记。"""

    # 主路线
    primary: RouteName
    # 全部命中路线，第一项通常与 primary 一致
    routes: list[RouteName] = Field(min_length=1)
    # 路由置信度，0 到 1
    confidence: float = Field(ge=0, le=1)
    # 可用性
    availability: RouteAvailability
    # 本次命中但第一版尚未开通的路线
    unavailableRoutes: list[UnavailableRouteName] | None = None
    # 判断依据代码，只存代码不暴露内部提示词
    reasonCodes: list[str] | None = None
    # 界面状态文案
    statusLabel: str | None = None


class ConfirmationOptionOut(_CamelModel):
    """待确认选项出参，用户点选后以新消息承接。"""

    # 选项标识，如 answer_general、attachment_only
    id: str
    # 选项展示文案
    label: str
    # 选项补充说明，可选
    description: str | None = None


class ToolConfirmationOut(_CamelModel):
    """高风险工具待确认明细，逐次确认展示影响范围。"""

    # 待确认调用标识，确认接口路径参数
    confirmationId: str
    # 插件标识
    pluginId: str | None = None
    # 插件名称展示
    pluginName: str | None = None
    # 工具名称
    toolName: str
    # 风险等级 read/high，高风险才待确认
    riskLevel: str | None = None
    # 参数脱敏摘要文本，敏感值已打码
    argumentsSummary: str | None = None
    # 影响说明人话
    impact: str | None = None
    # 确认过期时间，ISO 8601 带时区
    expiresAt: str | None = None


class ToolCallInfoOut(_CamelModel):
    """回答关联工具调用展示信息，进度与历史共用。"""

    # 插件名称
    pluginName: str | None = None
    # 工具名称
    toolName: str
    # 调用状态 running/succeeded/failed/rejected/expired
    status: str | None = None
    # 结果或失败摘要
    summary: str | None = None


class LocalActionOut(_CamelModel):
    """本地工作区动作出参，桌面端点执行后经桥接在本机执行。"""

    # 本地工具名 local_list/local_read/local_write/local_run
    tool: str
    # 工具参数：relativePath/content/command，路径相对工作区
    arguments: dict[str, str] = {}


class ConfirmationOut(_CamelModel):
    """待确认内容出参，只问一个问题并给可点选项。

    kind=clarification 为路线澄清，kind=tool 为高风险
    工具逐次确认并带 toolConfirmation 明细，kind=local
    为本地工作区动作并带 localAction 明细、消息内提示
    点执行/取消不弹窗。
    """

    # 向用户提出的问题或确认说明
    prompt: str
    # 可选项列表，工具确认含 approve_tool/reject_tool，
    # 本地动作含 approve_local/reject_local
    options: list[ConfirmationOptionOut]
    # 确认类别，缺省 clarification 兼容旧前端
    kind: Literal["clarification", "tool", "local"] | None = None
    # 高风险工具确认明细，kind=tool 时有
    toolConfirmation: ToolConfirmationOut | None = None
    # 本地工作区动作明细，kind=local 时有
    localAction: LocalActionOut | None = None


class SourceOut(_CamelModel):
    """回答出处出参，第一版普通聊天不发送虚假出处。"""

    # 来源类型：document 企业资料，web 联网网页
    kind: Literal["document", "web"]
    # 来源标题
    title: str
    # 企业资料标识，kind 为 document 时有
    documentId: str | None = None
    # 出处所在页码，分页文档才有
    page: int | None = Field(default=None, ge=1)
    # 来源链接，kind 为 web 时有
    url: str | None = None
    # 引用片段快照，不得含无权内容
    snippet: str | None = None


class ChatAttachmentOut(_CamelModel):
    """聊天附件出参，提取文本正文不通过本结构下发。"""

    # 附件唯一标识，发送消息时以 attachmentIds 引用
    id: str
    # 文件名，含扩展名
    name: str
    # 文件大小，字节
    size: int = Field(ge=0)
    # 服务端识别的 MIME 类型
    mimeType: str | None = None
    # 附件类别
    category: AttachmentCategory
    # 解析状态
    parseStatus: AttachmentParseStatus
    # 分析方式
    analysisMode: AttachmentAnalysisMode
    # 是否隔离，可执行文件为 true，只静态解读绝不执行
    quarantined: bool
    # 是否已有可供模型分析的提取文本
    extractedTextAvailable: bool | None = None
    # 提取文本是否因超过上限被截断
    extractedTextTruncated: bool | None = None
    # 未绑定附件过期时间，绑定后省略
    expiresAt: str | None = None
    # 解析失败或暂未解析的可展示原因
    parseMessage: str | None = None
    # 已绑定会话标识，尚未发送时省略
    conversationId: str | None = None
    # 已绑定用户消息标识，尚未发送时省略
    messageId: str | None = None
    # 上传时间，ISO 8601 带时区
    createdAt: str | None = None


class MessageOut(_CamelModel):
    """消息出参，用户提问与 AI 回答共用。"""

    # 消息唯一标识
    id: str
    # 所属会话标识
    conversationId: str
    # 发送方：user 员工本人，assistant AI
    role: MessageRole
    # 消息正文 Markdown 文本，渲染时转义不执行
    content: str
    # 回答状态，仅 assistant 有
    status: MessageStatus | None = None
    # 父消息标识，回答指向提问、重生成指向原回答、改问指向原提问
    parentMessageId: str | None = None
    # 是否已被新分支替代，默认历史只返回 false
    isSuperseded: bool = False
    # 实际生成模型标识，未调用模型时省略
    modelId: str | None = None
    # 本次是否真实启用深度思考
    deepThinking: bool | None = None
    # 本次发送时智能搜索开关状态，选中不等于已经联网
    smartSearch: bool | None = None
    # 意图路由结果，用户消息可省略
    route: RouteResultOut | None = None
    # 待用户选择或确认内容
    confirmation: ConfirmationOut | None = None
    # 本回答关联工具调用，插件工具执行后下发
    toolCalls: list[ToolCallInfoOut] | None = None
    # 回答引用出处，第一版普通聊天不伪造
    sources: list[SourceOut] | None = None
    # 提问附件，仅 user 消息有
    attachments: list[ChatAttachmentOut] | None = None
    # 员工评分 0 到 10，未评分时省略
    rating: int | None = Field(default=None, ge=0, le=10)
    # 可选纠错反馈，未填写时省略
    feedback: str | None = Field(default=None, max_length=500)
    # 失败错误码，仅 failed 回答有
    errorCode: str | None = None
    # 可展示失败原因，仅 failed 回答有
    errorMessage: str | None = None
    # 发送时间，ISO 8601 带时区
    createdAt: str
    # 来源端，AI 回答记为触发提问的端
    platform: PlatformName


class MessageListOut(_CamelModel):
    """消息游标分页出参，页内按时间正序。"""

    # 本页消息
    items: list[MessageOut]
    # 下一页游标，无更多时省略
    nextCursor: str | None = None
    # 是否还有更早消息
    hasMore: bool = False


class SendMessageIn(_CamelModel):
    """发送与修改问题入参，对应 SendMessageRequest。"""

    # 提问正文，至少一个非空格字符
    content: str = Field(min_length=1)
    # 选用的模型标识，服务端再次校验可用性，不静默换模型
    modelId: str = Field(min_length=1)
    # 客户端幂等键，本次发送唯一，网络重试原样复用
    clientRequestId: str = Field(min_length=8, max_length=64)
    # 深度思考开关，仅模型支持时可开启
    deepThinking: bool = False
    # 智能搜索开关，true 表示允许联网，第一版未开通明确提示
    smartSearch: bool = False
    # 本地权限档位，只记界面状态与审计
    permissionMode: PermissionMode = "default"
    # 工作区名称，只记名称供展示与审计，不上传本地路径
    workspaceName: str | None = Field(default=None, max_length=200)
    # 提问附件标识列表，契约最多 5 个且不重复，服务端配置再校验
    attachmentIds: list[str] | None = Field(default=None, max_length=5)
    # 承接的待确认回答标识
    replyToMessageId: str | None = None
    # 选中的待确认选项标识
    confirmationOptionId: str | None = Field(default=None, max_length=64)

    @field_validator("content", "modelId", "clientRequestId")
    @classmethod
    def check_required_text(
        cls,
        # 必填文本原始值
        value: str,
    ) -> str:
        """校验必填文本非空，入参 value，出参去空格文本。"""
        # 复用统一文本校验
        return _strip_text(value)

    @field_validator("attachmentIds")
    @classmethod
    def check_attachment_ids(
        cls,
        # 附件标识列表，可为空表示无附件
        value: list[str] | None,
    ) -> list[str] | None:
        """校验附件标识不重复且非空。

        入参：value 附件标识列表。返回值：归一化列表或 None。
        异常：含空标识或重复标识抛 ValueError 转 400。
        """
        # 未传原样返回
        if value is None:
            return None
        # 逐个去空格
        cleaned = [item.strip() for item in value]
        # 空标识不合法
        if any(not item for item in cleaned):
            raise ValueError("附件标识不能为空")
        # 重复标识不合法，与契约 uniqueItems 一致
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("附件标识不能重复")
        # 返回归一化列表
        return cleaned


class RegenerateMessageIn(_CamelModel):
    """重新生成入参，幂等键必填，发送选项可选覆盖。"""

    # 客户端幂等键，本次重新生成唯一
    clientRequestId: str = Field(min_length=8, max_length=64)
    # 换一个模型重新生成，不传沿用原模型
    modelId: str | None = None
    # 是否深度思考，不传沿用原回答选项
    deepThinking: bool | None = None
    # 是否允许智能搜索，不传沿用原回答选项
    smartSearch: bool | None = None
    # 本地权限档位，不传沿用原回答选项
    permissionMode: PermissionMode | None = None
    # 工作区名称，不传沿用原回答选项
    workspaceName: str | None = Field(default=None, max_length=200)

    @field_validator("clientRequestId")
    @classmethod
    def check_client_request_id(
        cls,
        # 幂等键原始值
        value: str,
    ) -> str:
        """校验幂等键非空，入参 value，出参去空格幂等键。"""
        # 复用统一文本校验
        return _strip_text(value)


class SendMessageOut(_CamelModel):
    """发送与修改问题出参，202 返回已落库问答。"""

    # 已落库的用户提问消息
    userMessage: MessageOut
    # 已创建的生成中回答消息
    assistantMessage: MessageOut
    # 本次回答消息标识，订阅流与停止以此定位
    assistantMessageId: str


class RegenerateMessageOut(_CamelModel):
    """重新生成出参，202 返回新回答。"""

    # 新创建的生成中回答消息
    assistantMessage: MessageOut
    # 新回答消息标识
    assistantMessageId: str


class RatingIn(_CamelModel):
    """评分入参，纠错反馈可选不强制。"""

    # 评分，0 到 10 分
    score: int = Field(ge=0, le=10)
    # 纠错反馈文字，可选，最长 500 字
    feedback: str | None = Field(default=None, max_length=500)

    @field_validator("feedback")
    @classmethod
    def check_feedback(
        cls,
        # 反馈原始值，可为空
        value: str | None,
    ) -> str | None:
        """归一化反馈：去首尾空格，空字符串按未填写。

        入参：value 反馈。返回值：归一化反馈或 None。
        """
        # 未传原样返回
        if value is None:
            return None
        # 去空格后为空按未填写
        return value.strip() or None


class RetrievalDiagnosticsOut(_CamelModel):
    """检索诊断出参：只含阶段与各阶段计数。

    安全取舍：不下发候选标题与元素标识，避免暴露未
    被引用资料的存在性；终态事件 diagnostics 字段
    带本结构，未做检索或无诊断时省略。
    """

    # 检索阶段代码，如 prefiltered/gate/ok
    stage: str | None = None
    # 召回融合候选条数
    recallCount: int | None = Field(default=None, ge=0)
    # 回查候选条数
    lookupCount: int | None = Field(default=None, ge=0)
    # 单文档配额后候选条数
    quotaCount: int | None = Field(default=None, ge=0)
    # 预过滤后候选条数
    prefilterCount: int | None = Field(default=None, ge=0)
    # 精排候选条数
    rerankCount: int | None = Field(default=None, ge=0)
    # 最终命中条数，邻居扩展后口径
    hitCount: int | None = Field(default=None, ge=0)
    # 邻居补齐命中条数
    neighborCount: int | None = Field(default=None, ge=0)


class StreamEventOut(_CamelModel):
    """SSE 事件出参，data 为本结构 JSON，SSE id 与 eventId 一致。"""

    # 事件序号，同一回答内从 1 递增
    eventId: int = Field(ge=1)
    # 回答消息标识
    messageId: str
    # 事件类型，固定七种
    type: StreamEventType
    # 意图路由结果，开始、进度、待确认、完成可带
    route: RouteResultOut | None = None
    # 阶段代码
    stage: StreamStage | None = None
    # 阶段展示文案
    progressLabel: str | None = None
    # 正文增量，仅 delta 事件有
    text: str | None = None
    # 正文快照，事件过期重连时校正本地拼接
    snapshotText: str | None = None
    # 出处列表，仅 sources 事件有，第一版不发送
    sources: list[SourceOut] | None = None
    # 待确认内容，仅 waiting_confirmation 事件有
    confirmation: ConfirmationOut | None = None
    # 高风险工具确认明细，waiting_confirmation 同步下发
    toolConfirmation: ToolConfirmationOut | None = None
    # 当前工具调用进度，tool_progress 事件下发
    toolCall: ToolCallInfoOut | None = None
    # 完整消息，completed 与 error 事件带最终形态
    message: MessageOut | None = None
    # 错误码，仅 error 事件有
    code: str | None = None
    # 可展示错误提示，仅 error 事件有
    errorMessage: str | None = None
    # 是否可重新生成或切换模型重试，仅 error 事件有
    retryable: bool | None = None
    # 检索诊断，仅终态事件有，只含阶段与各阶段计数，
    # 不含候选标题/元素标识，防暴露未引用资料存在性
    diagnostics: RetrievalDiagnosticsOut | None = None


class VoiceTranscriptionOut(_CamelModel):
    """语音转写出参，对应 POST /voice/transcriptions。

    前端把 text 追加回填输入框已有文字之后，不自动发送，
    可修改后手动发送；text 为空表示没听清，前端明示不编造。
    """

    # 转写文本，去首尾空格；纯静音或无语音时为空字符串
    text: str
    # 识别语言代码，如 zh/en；自动识别结果，服务未返回时省略
    language: str | None = None
    # 录音时长秒数，服务未返回时省略
    durationSeconds: float | None = None


# 分享可见范围枚举：internal 企业内部须登录、public 公开链接无需登录
ShareVisibility = Literal["internal", "public"]
# 分享状态枚举：active 有效、expired 已过期、revoked 已撤销
ShareStatus = Literal["active", "expired", "revoked"]
# 分享有效期天数枚举：1、7、30，不传长期有效
ShareExpiresInDays = Literal[1, 7, 30]
# 导出格式枚举
ExportFormat = Literal["markdown", "pdf", "docx"]


class CreateShareIn(_CamelModel):
    """创建分享入参，对应 POST /conversations/{conversationId}/shares。"""

    # 可见范围：internal 企业内部，public 公开链接
    visibility: ShareVisibility
    # 有效期天数，可选 1、7、30，不传长期有效仍可手动撤销
    expiresInDays: ShareExpiresInDays | None = None


class ShareOut(_CamelModel):
    """分享出参，创建响应与分享列表共用。

    url 只在创建响应出现：库里只存令牌 sha256 哈希，
    列表拼不出完整链接故省略该字段，丢了只能撤销重建。
    """

    # 分享唯一标识，撤销时以此定位
    id: str
    # 被分享的会话标识
    conversationId: str
    # 可见范围：internal 企业内部，public 公开链接
    visibility: ShareVisibility
    # 分享链接完整地址，仅创建响应有，列表省略
    url: str | None = None
    # 状态：active 有效、expired 已过期、revoked 已撤销
    status: ShareStatus
    # 过期时间，长期有效时省略
    expiresAt: str | None = None
    # 创建时间，ISO 8601 带时区
    createdAt: str
    # 创建来源端
    platform: PlatformName
    # 累计查看次数
    viewCount: int = Field(default=0, ge=0)


class ShareListOut(_CamelModel):
    """本会话分享列表出参，含已过期与已撤销条目。"""

    # 分享条目列表，创建时间倒序
    items: list[ShareOut]


# 分享快照出处出参与回答出处同结构，复用 SourceOut 不重复定义
ShareSourceOut = SourceOut


class ShareMessageOut(_CamelModel):
    """分享快照单条消息出参，只含查看所需字段。

    不下发评分、路由、附件等内部字段；出处含标题、链接、
    页码与引用片段，与创建时刻冻结内容一致。
    """

    # 发送方：user 员工本人，assistant AI
    role: MessageRole
    # 消息正文 Markdown 文本，渲染时转义不执行
    content: str
    # 发送时间，ISO 8601 带时区
    createdAt: str
    # 回答引用出处，无出处省略
    sources: list[ShareSourceOut] | None = None


class ShareViewOut(_CamelModel):
    """打开分享链接查看出参，对应 GET /shares/view/{shareToken}。

    public 无需登录，internal 须登录本企业账号；
    返回创建时刻冻结的对话快照，之后的新消息不出现。
    """

    # 会话标题快照
    title: str
    # 可见范围：internal 企业内部，public 公开链接
    visibility: ShareVisibility
    # 快照消息列表，按时间正序
    messages: list[ShareMessageOut]
    # 分享创建时间，ISO 8601 带时区
    sharedAt: str
    # 过期时间，长期有效时省略
    expiresAt: str | None = None


class ToolConfirmationDecisionIn(_CamelModel):
    """高风险工具确认决定入参，逐次确认不批量放行。"""

    # true 批准执行，false 拒绝不执行
    approved: bool
